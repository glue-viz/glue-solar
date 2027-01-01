"""
What every analysis action shares: the check that data is an IRIS raster window (`check`), the wavelength pixels of a
range and the unit of its values (`window`, `unit`), the reader of its values a slab at a time (`read`, `slab_rows`,
`slabs`) and irispy's cube of them (`cube`), the dataset its maps go in (`dataset`), its dialog (`form`, `accepted`),
and the worker that computes it in the background, adds its result and opens its maps (`start`, `wait`, `view`).
"""

import gc
import itertools
from functools import partial

import numpy as np
from glue.config import colormaps
from glue.core.data import Data
from glue.core.link_helpers import LinkSame
from glue.core.util import disambiguate
from glue_qt.utils.decorators import messagebox_on_error
from glue_qt.utils.threading import Worker
from matplotlib.cm import RdBu_r
from qtpy import QtCore, QtWidgets

import astropy.units as u
from astropy.nddata import StdDevUncertainty
from astropy.wcs.wcsapi.wrappers import SlicedLowLevelWCS

from glue_solar import describe
from glue_solar.glue_patches import _application, refresh_layer_actions
from glue_solar.quicklook import QuicklookImageViewer, _show, add_result, coordinator, zoom_to
from glue_solar.sources.loaders.iris import (
    _HPC,
    _RUNNING,
    AXIS_NAMES,
    SAMPLED_EXPOSURE,
    WCS_LOCK,
    _GlueWCS,
    keep_hpc_linked,
    per_second,
)
from glue_solar.sources.loaders.lazy import at_ceiling

# Samples per irispy call, which copies its input about seven times as float64, and per read of a mean spectrum
SLAB = 2**21
# irispy picks the wavelengths within the velocity range again, rounding its own way: a crop wider by this many
# Angstrom keeps every one it picks
HAIR = 1e-6


def check(data):
    """
    Raise why ``data`` is not an IRIS raster window of one scan, (raster step, slit, wavelength), or a stack of its
    scans, (scan, raster step, slit, wavelength).
    """
    if describe.role(data) != "raster" or data.ndim not in (3, 4) or describe.spectral_axes(data) != {data.ndim - 1}:
        raise ValueError(f"{data.label} is not an IRIS raster window.")


def window(data, ends, lines, continuum=None):
    """
    The wavelength pixels of ``data`` from the first to the last within ``ends``, a ``(lower, upper)`` pair in Angstrom
    ``lines`` says in words, or a ``continuum`` window, `HAIR` wider, and the unit of the values irispy is given
    (`read`); raises why for data that has none within ``ends``, or a continuum window that overlaps them or has none.
    """
    check(data)
    wavelengths, _ = describe.wavelengths(data)
    span = f"{data.label} ({wavelengths[0]:.2f} to {wavelengths[-1]:.2f} Å)"

    def within(low, high):
        return np.flatnonzero((wavelengths >= low - HAIR) & (wavelengths <= high + HAIR))

    inside = within(*ends)
    if not inside.size:
        raise ValueError(f"No wavelength of {span} lies within {lines}.")
    taken = [inside[0], inside[-1]]
    for low, high in continuum or ():
        if low <= ends[1] and high >= ends[0]:
            raise ValueError(f"The continuum window {low}-{high} Å overlaps {lines}.")
        window = within(low, high)
        if not window.size:
            raise ValueError(f"No wavelength of {span} lies within the continuum window {low}-{high} Å.")
        taken += [window[0], window[-1]]
    return slice(min(taken), max(taken) + 1), unit(data)


def unit(data, rate=None):
    """The unit of the values of ``data`` that irispy is given, per second with ``rate``, as `read` takes it."""
    from irispy.utils.constants import DN_UNIT  # with the first use rather than at glue's launch

    cid = data.main_components[0]
    with u.add_enabled_units(DN_UNIT.values()):  # astropy's registry, global: on the calling thread
        unit = u.Unit(data.get_component(cid).units)
    if rate is None:
        rate = data.find_component_id(f"{cid.label} DN / s") is not None
    return unit / u.s if rate else unit


def read(data, rows, wavelengths, rate=None):
    """
    The values of ``data`` at ``rows``, the scan of a stack, raster steps and slit pixels, and ``wavelengths`` that
    irispy is given, each step's exposure time in s, and which are saturated, as the window's mask marks them from the
    DN (`at_ceiling`):
    with ``rate``, None for whether the window has the loader's ``<label> DN / s``, its DN over each step's exposure
    time, from the DN read here, in float64, else its scaled float32 and None; NaN where missing, on any thread.
    """
    cid = data.main_components[0]
    values = data[cid, (*rows, wavelengths)]  # scaled float32 of these steps and wavelengths only
    if rate is None:
        rate = data.find_component_id(f"{cid.label} DN / s") is not None
    if not rate:
        return values, None, at_ceiling(values)
    exposure, view = data.find_component_id(SAMPLED_EXPOSURE), (*rows, wavelengths)
    if exposure is None:  # one a step
        exposure, view = data.id["Exposure time"], (*rows[:-1], slice(0, 1), slice(0, 1))
    # glue's derived component reads the values again
    seconds = data[exposure, view].astype(np.float32)
    return per_second(values.astype(float), seconds), seconds, at_ceiling(values)


def cube(data, values, rows, wavelengths, unit, saturated, sigma=None, shift=0):
    """
    irispy's cube of ``values`` in ``unit``, of ``data`` at ``rows`` and ``wavelengths``, NaN, -Inf and ``saturated``
    masked, and ``saturated`` in ``meta['saturated']`` too, where irispy finds saturation (#239); with ``sigma``, each
    value's standard deviation (`_sigma`), and with ``shift``, each wavelength that of the pixel ``shift`` pixels
    further along.
    """
    from irispy.spectrograph import SpectrogramCube
    from ndcube.wcs.wrappers import ResampledLowLevelWCS

    view = SlicedLowLevelWCS(data.coords._wcs, (*rows, wavelengths))
    if shift:  # the wavelength is the first pixel axis
        view = ResampledLowLevelWCS(view, 1, (shift, 0, 0))
    uncertainty = None if sigma is None else StdDevUncertainty(sigma)
    mask = np.isnan(values) | np.isneginf(values) | saturated
    return SpectrogramCube(
        values, view, uncertainty=uncertainty, unit=unit, mask=mask, meta={"saturated": saturated}
    )


def slab_rows(data, crop, factor=1, scans=False):
    """
    The ``rows`` of each slab of ``data`` at ``crop``: raster steps of one scan, about `SLAB` / ``factor`` samples; with
    ``scans``, the whole scans of a stack that fit in one slab together, each still at its own coordinates.
    """
    steps = max(1, SLAB // (data.shape[-2] * (crop.stop - crop.start) * factor))
    together = steps // data.shape[-3] if scans and data.ndim == 4 else 0
    if together > 1:
        scans = range(0, data.shape[0], together)
        return [(slice(scan, min(scan + together, data.shape[0])), slice(None), slice(None)) for scan in scans]
    # each scan of a stack, as its own WCS and exposure times give it
    starts = itertools.product(np.ndindex(data.shape[:-3]), range(0, data.shape[-3], steps))
    return [(*scan, slice(start, start + steps), slice(None)) for scan, start in starts]


def slabs(data, crop, factor=1):
    """``(rows, values, seconds, saturated)``, `read` at ``crop``, for each of `slab_rows`; on any thread."""
    for rows in slab_rows(data, crop, factor):
        yield rows, *read(data, rows, crop)
        # ndcube's cubes are reference cycles, and irispy's hold the slab's values: else every slab's stay until
        # Python's collector runs
        gc.collect(0)


def dataset(data, label):
    """
    A new dataset ``label`` on the scans of a stack, raster steps and slit pixels of ``data``, following its pointing
    offset, with its observation's meta.
    """
    maps = Data(label=label)
    with WCS_LOCK:
        # the raster's own steps and slit pixels, each scan's: its wavelength does not move them
        maps.coords = _GlueWCS(SlicedLowLevelWCS(data.coords._wcs, (..., 0)))
    maps.coords.follow(data)
    # the observation's, for the quicklook's grouping and transparent NaN, without INSTRUME, which makes a raster
    maps.meta = {key: data.meta[key] for key in ("OBSID", "STARTOBS") if key in data.meta}
    return maps


def with_times(maps, data):
    """
    ``maps``, a finished `dataset` of ``data``, with the ``Time`` of each step, if ``data`` has times, by whatever name
    the user gave them, last: glue shows a dataset's first.
    """
    time = next((cid for cid in data.main_components if data.get_kind(cid) == "datetime"), None)
    if time is not None:
        times = data.get_component(time)
        maps.add_component(type(times)(times.data[..., 0]), "Time")  # one a step, broadcast as those of ``data``
    return maps


def accepted(dialog, form, read=None):
    """
    Add OK and Cancel to ``form``, run ``dialog`` and say whether OK was pressed; or with ``read``, return what it gives
    of the values typed, None for Cancel: an error it raises shows over the dialog, which stays open as it is.
    """
    taken = []

    @messagebox_on_error("Could not apply the settings")
    def ok():
        taken.append(read())
        dialog.accept()

    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    buttons.accepted.connect(ok if read else dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    accepted = dialog.exec() == QtWidgets.QDialog.Accepted
    dialog.deleteLater()  # else each run keeps a hidden dialog under the main window
    if read:
        return taken[0] if taken else None
    return accepted


def form(title):
    """A dialog ``title`` on glue's window and its form, for `accepted`."""
    dialog = QtWidgets.QDialog(QtWidgets.QApplication.activeWindow())
    dialog.setWindowTitle(title)
    return dialog, QtWidgets.QFormLayout(dialog)


def _signed(name):
    """Whether the map ``name`` says which way by its sign: a velocity, not its width or error, or a red less blue wing."""
    return ("velocity" in name or "blue" in name) and not any(word in name for word in ("width", "fwhm", "error"))


def readable(layer, seen=()):
    """
    Give each map chosen as the attribute of ``layer`` 99 % limits, but 95 % to those of line fits, their velocities
    aside, as a fit of noise can be thousands of km / s wide and as bright; those of a signed one (`_signed`) as far
    each side of 0 at any percentage, blue toward us or where the blue wing is brighter, and those of bursts' labels
    and quality flags from 0 to 1, any but 0 white; those then changed stay, as glue keeps each attribute's, and those
    of the maps ``seen``.
    """
    seen, helper = set(seen), layer.attribute_lim_helper
    set_limits = helper.set

    def even(cache=True, **values):
        # those glue takes at a percentage, each end cut alone; a change typed sets 'Custom' alone
        if values.get("percentile", "Custom") != "Custom" and _signed(layer.attribute.label):
            furthest = max(-values["lower"], values["upper"])
            values.update(lower=-furthest, upper=furthest)
        set_limits(cache=cache, **values)

    def dress(cid):
        signed = _signed(cid.label)
        if cid not in seen:
            seen.add(cid)
            layer.percentile = 95 if "fit_model" in layer.layer.meta and not signed else 99
            if not signed and layer.layer.get_component(cid).data.dtype.kind in "iu":  # nearly all 0, so are 99 %
                layer.v_min, layer.v_max = 0, 1
        if signed:
            layer.cmap = RdBu_r
        elif layer.cmap == RdBu_r:  # a session's is another object
            layer.cmap = layer.layer.style.preferred_cmap or colormaps.members[0][1]  # as glue

    helper.set = even
    dress(layer.attribute)
    layer.add_callback("attribute", dress)


def _open(app, data, tab):
    """glue's ``new_data_viewer`` of ``data`` in ``tab``, but that the tab shown stays."""
    if tab is app.current_tab:
        return app.new_data_viewer(QuicklookImageViewer, data=data)
    viewer = QuicklookImageViewer(app.session)
    viewer.register_to_hub(app.session.hub)
    viewer.add_data(data)
    sub = viewer.mdi_wrap()  # and on as glue-qt's ``add_widget``, which then turns to the tab
    sub.closed.connect(app._update_viewer_in_focus)
    tab.addSubWindow(sub)
    tab.setActiveSubWindow(sub)
    viewer.show()
    return viewer


def view(data_collection, result, tab=None, names=None):
    """
    Open each map of ``result``, a dataset or a list, in a `QuicklookImageViewer` in ``tab``, which it was started from,
    or, closed since or not given, in the current tab, at its first component, and line moments at their velocity beside
    it, or at each of the components ``names`` beside each other, below a quicklook's panels (`add_result`): readable
    (`readable`), at the scan or frame the data it is made from are at, with a color bar and its subsets, of the
    quicklooks' Points the tab's or the followed one alone and no row or column at one, longitude along x and the image
    filling the axes as on a quicklook's map; a table, such as the burst events, opens none. Its pixels are linked to
    those of the dataset it is made from: through the helioprojective links alone, glue inverts the WCS for the Point, 5
    exposures off and 0.2 s more a step on 4000255147's sit-and-stare. Return the last viewer opened, or None.
    """
    app, viewer = _application(data_collection), None
    if app is None:  # a script's, without a window
        return
    coord = coordinator(data_collection)
    point = coord.group
    if tab is app.current_tab or all(tab is not app.tab(i) for i in range(app.tab_count)):
        tab = app.current_tab
    elif hasattr(tab, "_solar_quicklook"):
        point = tab._solar_quicklook.group
    for data in result if isinstance(result, list) else [result]:
        if data.ndim < 2:
            continue
        made_from = getattr(data.coords, "follows", ())[:1]  # none for a line ratio of maps without coordinates
        source = next((other for other in data_collection if other.uuid in made_from), None)
        if source is not None:  # its leading axes are the map's
            pairs = zip(source.pixel_component_ids, data.pixel_component_ids)
            data_collection.add_link([LinkSame(*pair) for pair in pairs])
        if names:
            cids = [data.id[name] for name in names]
        else:
            cids = [data.main_components[0], *(cid for cid in data.main_components[1:] if cid.label == "velocity")]
        opened = []
        for cid in cids:
            viewer = _open(app, data, tab)
            for group in data_collection.subset_groups:  # one Point alone, as on the quicklook's panels, and no cut
                if group is not point and (group in coord._owners or hasattr(group, "_solar_cut")):
                    _show(viewer, group, False)
            state = viewer.state
            for world in data.world_component_ids:
                if world.label == AXIS_NAMES[_HPC[0]]:  # glue puts a raster's slit along x
                    state.x_att_world = world
            if source is not None:
                shown = (state.x_att.axis, state.y_att.axis)  # and the others where the data's are, such as its scan
                # another window of the point's file or stack is at the point's scan, and may have no slider of it
                at = getattr(coord.point, "reference_data", None)
                at = at if describe.same_file(at, source) else source
                state.slices = tuple(0 if a in shown else coord._index(at, a) for a in range(data.ndim))
                # a raster's: its few steps are a sliver at square pixels
                state.aspect = "auto"
                state.reset_limits()
            else:  # a DKIST mosaic, whole at its square pixels
                ends = (np.array([-0.5, data.shape[att.axis] - 0.5]) for att in (state.x_att, state.y_att))
                zoom_to(viewer, *ends, 0)
            state.layers[0].attribute = cid
            readable(state.layers[0])
            viewer.toolbar.tools["solar:color_bar"].activate()
            opened.append(viewer)
            if len(cids) > 1:  # beside each other, in a tab without a quicklook too
                # glue's side panel widens for the layer options of the map just opened: the room is what it leaves
                QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.LayoutRequest)
                room = viewer.parent().mdiArea().viewport().size()
                width = min(room.width() // len(cids), 600)
                for n, beside in enumerate(opened):
                    beside.viewer_size = (width, 400)
                    beside.move(n * width, max(room.height() - 400, 0))
            add_result(viewer)
    return viewer


def _add(data_collection, app, said, add, to_view, tab, result):
    if result is None or _application(data_collection) is not app:  # a run canceled, or its window closed meanwhile
        return
    if add is None:
        for data in result if isinstance(result, list) else [result]:  # each run of an analysis its own name
            data.label = disambiguate(data.label, [other.label for other in data_collection])
        data_collection.append(result)  # a list too
        keep_hpc_linked(data_collection)
    else:
        add(result)
    if to_view:
        view(data_collection, result, tab, None if to_view is True else to_view)
    message = said(result) if said else None
    status = status_bar(data_collection)
    if message and status is not None:  # in place of what it says while it is computed
        status.showMessage(message)


def status_bar(data_collection):
    """The status bar of the glue window of ``data_collection``, or None."""
    app = _application(data_collection)
    return None if app is None else app.statusBar()


def clear(data_collection, text):
    status = status_bar(data_collection)  # none once its window closed meanwhile
    if status is not None and status.currentMessage() == text:  # unless something else has said more since
        status.clearMessage()


def reraise(data_collection, app, exc_info):
    if _application(data_collection) is app:  # else its window closed meanwhile
        raise exc_info[1]


def start(data_collection, text, title, function, *args, said=None, add=None, view=False):
    """
    Compute ``function(*args)`` on glue-qt's `Worker`, while glue's status bar says ``text``, and add it, a dataset or
    a list, to ``data_collection``, or give it to ``add``, on the main thread, with ``view``, an analysis's, opening its
    maps, or the components it lists, in the tab now shown (`view`), the status bar then saying ``said(result)``, if
    anything; or show its error in glue-qt's error box ``title``; then refresh the right-click entries
    (`refresh_layer_actions`). A run that outlives its glue window, closed or replaced by another session's, adds and
    shows nothing.
    """
    worker = Worker(function, *args)
    app, status = _application(data_collection), status_bar(data_collection)
    worker.result.connect(partial(_add, data_collection, app, said, add, view, getattr(app, "current_tab", None)))
    # glue-qt's decorator, as its GLUE_TESTING bypass is in it alone
    worker.error.connect(messagebox_on_error(title)(partial(reraise, data_collection, app)))
    if status is not None:  # until the dataset is added or the error shown
        status.showMessage(text)
        worker.finished.connect(partial(clear, data_collection, text))
    _RUNNING.add(worker)

    def finished():  # queued: the message cleared, the result added by then
        _RUNNING.discard(worker)
        refresh_layer_actions(data_collection)  # the entries its result or error changes

    # one slot, the last: one queued after the discard could run once the worker is collected, its slots freed (segfault)
    worker.finished.connect(finished)
    worker.start()


def wait(function):
    """Turn the event loop, but for the user's input, until every run of ``function`` (`start`) ended and was handled."""
    flags = QtCore.QEventLoop.WaitForMoreEvents | QtCore.QEventLoop.ExcludeUserInputEvents
    while any(worker.func is function for worker in _RUNNING):
        QtWidgets.QApplication.processEvents(flags)
