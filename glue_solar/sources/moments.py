"""
'IRIS: line maps…': irispy's moment maps of a line in a raster window or a stack of its scans, its Doppler image
(`~glue_solar.sources.doppler`) and red-blue asymmetry (`~glue_solar.sources.red_blue`), as new datasets; and
'IRIS: subtract mean spectrum': a raster window's values less its mean spectrum, as a glue derived component.
"""

from functools import partial

import numpy as np
from glue.core.component import Component
from glue.core.units import UnitConverter
from glue_qt.utils.decorators import messagebox_on_error
from glue_qt.viewers.profile import ProfileViewer
from qtpy import QtWidgets

import astropy.units as u
from astropy import constants

from glue_solar import describe
from glue_solar.glue_patches import _application, layer_action
from glue_solar.lines import _wavelength, main_lines, rest_wavelength
from glue_solar.sources import analysis, doppler, red_blue
from glue_solar.sources.loaders.iris import _RUNNING, _BroadcastComponent, per_second

__all__ = ["line_maps_iris", "line_moments", "mean_spectrum_iris", "subtract_mean_spectrum"]

# The velocity range the dialog takes at first, in km / s from the line center: ±0.5 Å at Si IV 1402.77
VELOCITY_RANGE = (-107.0, 107.0)


def _ends(center, velocity_range):
    """
    The wavelengths, in Angstrom, at ``velocity_range``, a ``(lower, upper)`` pair in km / s from ``center``, as irispy's
    ``calculate_moments`` takes them, and the words for the range; raises why for velocities that do not increase.
    """
    low, high = velocity_range
    if not low < high:
        raise ValueError(f"The velocity range, from {low:g} to {high:g} km / s, does not increase.")
    c = constants.c.to_value(u.km / u.s)
    words = f"the velocity range, {low:g} to {high:g} km / s from {center} Å"
    return (center * (1 + low / c), center * (1 + high / c)), words


def _sigma(values, unit, seconds):
    """
    The standard deviation of each of ``values`` in ``unit`` (`analysis.read`), as irispy's reader computes it with
    ``uncertainty=True``: its ``calculate_uncertainty`` of their DN, the photon and read noise, over each step's
    exposure time with ``seconds``.
    """
    from irispy.utils import calculate_uncertainty
    from irispy.utils.constants import DN_UNIT, READOUT_NOISE

    detector = "FUV" if (unit if seconds is None else unit * u.s) == DN_UNIT["FUV"] else "NUV"
    if seconds is None:
        return calculate_uncertainty(values, READOUT_NOISE[detector], DN_UNIT[detector])
    return per_second(calculate_uncertainty(values * seconds, READOUT_NOISE[detector], DN_UNIT[detector]), seconds)


def _window(data, center, velocity_range, continuum, errors):
    """The `analysis.window` of `line_moments`; raises why for what it cannot take."""
    if errors and "rebinned" in data.meta:  # 'IRIS: rebin…'
        raise ValueError(f"{data.label} is rebinned: irispy would give each bin the noise of one sample.")
    return analysis.window(data, *_ends(center, velocity_range), continuum)


def _moments(data, center, velocity_range, continuum, crop, unit, errors=False):
    """
    `line_moments` given ``crop`` of the wavelength pixels and ``unit`` the unit of the values irispy is given; on any
    thread.
    """
    from irispy.utils.moments import calculate_moments
    from irispy.utils.spectrograph import subtract_background

    maps, saturated = {}, 0
    degree = 1 if len(continuum or ()) > 1 else 0  # a constant for one continuum window, a straight line for more
    # a slab takes about 100 bytes per sample, 150 with a continuum or errors: half the steps then, generously, keeps
    # a small window's cold peak under 3x
    for rows, values, seconds, clipped in analysis.slabs(data, crop, 2 if continuum or errors else 1):
        # irispy's uncertainty of the values, which its background leaves as they are
        cube = analysis.cube(data, values, rows, crop, unit, clipped, _sigma(values, unit, seconds) if errors else None)
        if continuum:  # NaN where irispy fits no background, but for saturated samples
            cube = subtract_background(cube, continuum * u.AA, degree=degree)
        slab = calculate_moments(cube, rest_wavelength=center * u.AA, velocity_range=velocity_range * u.km / u.s)
        saturated += int(slab.pop("saturated").data.sum())
        for name, moment in slab.items():
            # irispy sums masked samples as 0, and masks a pixel with none in the velocity range, or with a saturated
            # sample there: NaN there
            maps.setdefault(name, []).append((np.where(moment.mask, np.nan, moment.data), moment.unit))
            if errors:  # NaN too where irispy leaves them undefined
                maps.setdefault(f"{name} error", []).append(
                    (np.where(moment.mask, np.nan, moment.uncertainty.array), moment.unit)
                )
    moments = analysis.dataset(data, f"{data.label} moments {center}")
    moments.meta.update(moments_center=center, moments_velocity_range=tuple(velocity_range))
    if continuum:
        moments.meta.update(moments_continuum=tuple(map(tuple, continuum)), moments_continuum_degree=degree)
    if saturated:  # for the status bar and scripts; maps without keep the meta they had
        moments.meta["moments_saturated"] = saturated
    for name, parts in maps.items():
        values, unit = np.concatenate([values for values, _ in parts]).reshape(data.shape[:-1]), parts[0][1]
        if unit.is_equivalent(u.AA):  # irispy's centroid and width are in nm
            values, unit = unit.to(u.AA, values), u.AA
        moments.add_component(Component(values, units=str(unit)), name)
    return analysis.with_times(moments, data)


def line_moments(data, center, velocity_range=VELOCITY_RANGE, continuum=None, errors=False):
    """
    irispy's moments of a line in ``data``, an IRIS raster window of one scan or a stack of its scans, about
    ``center`` within ``velocity_range``, as one dataset on the window's scans, raster steps and slit pixels, each
    scan's at its own coordinates; with ``continuum`` windows, of the line less irispy's background fitted to them: a
    constant to one window, a straight line to more.

    irispy is given the window's ``<label> DN / s`` where it has one, else its values, with NaN, -Inf and the samples
    the window's mask marks saturated, at the Level 2 ceiling, 16182 DN, masked. Its components are irispy's:
    ``intensity`` in that unit, ``centroid`` and ``width`` in Angstrom, and ``velocity`` and ``velocity_width`` in
    km / s, relative to ``center``; all are NaN where every sample within the velocity range is missing, no background
    could be fitted, or a sample there is saturated. ``Time``, last, is that of each raster step. ``meta`` holds the
    observation's ``OBSID`` and ``STARTOBS``, ``moments_center`` and ``moments_velocity_range``, with a continuum
    ``moments_continuum`` and ``moments_continuum_degree``, the degree of the background, and with saturated pixels
    ``moments_saturated``, how many.

    With ``errors``, each map ``<name>`` has ``<name> error``, irispy's standard deviation of it, in its unit,
    propagated to first order from that of each sample its reader gives with ``uncertainty=True``: the photon and read
    noise of its DN, over the step's exposure time for DN / s, taken as independent (a background's error is left
    out). irispy leaves it NaN where it is undefined: the intensity's where no sample is left, the centroid's and the
    velocity's where fewer than two are, and the widths' where the width is 0.

    Parameters
    ----------
    data : `~glue.core.data.Data`
        An IRIS raster window of one scan, (raster step, slit, wavelength), or a stack of its scans, (scan, raster
        step, slit, wavelength).
    center : float
        The line center, in Angstrom.
    velocity_range : tuple of float
        The ``(lower, upper)`` Doppler velocities of the wavelengths taken, in km / s from ``center``.
    continuum : sequence of tuple of float, optional
        The ``(lower, upper)`` wavelengths of each continuum window, in Angstrom, ends included, outside the velocity
        range.
    errors : bool
        Whether to add each map's error.

    Raises
    ------
    ValueError
        For other data than an IRIS raster window or stack, a velocity range that does not increase or has no
        wavelength of the window, a continuum window with none or overlapping the velocity range, or ``errors`` of
        rebinned data, as irispy would give each bin the noise of one sample.
    """
    window = _window(data, center, velocity_range, continuum, errors)
    return _moments(data, center, velocity_range, continuum, *window, errors)


def _rest_field(data, name):
    """A line edit ``name`` holding the `rest_wavelength` of ``data``, if any, its tooltip saying where it is from."""
    rest = rest_wavelength(data)
    field = QtWidgets.QLineEdit("" if rest is None else str(rest), objectName=name)
    if data.meta.get("rest_wavelength") is not None:
        field.setToolTip(f"{data.label}'s, set with 'Set rest wavelength…'")
    elif rest is not None:
        field.setToolTip(f"{next(line for line, wave in main_lines() if wave == rest)}, of the main IRIS lines")
    return field


def _profile_range(data, data_collection):
    """
    The wavelengths, from and to, in Angstrom, of the range shown on a Profile of ``data`` against its wavelength,
    glue-qt's Fit and Collapse range, or None.
    """
    app = _application(data_collection)
    for viewer in (viewer for tab in getattr(app, "viewers", ()) for viewer in tab):
        state = viewer.state
        if not isinstance(viewer, ProfileViewer) or state.reference_data is not data:
            continue
        mode = viewer.toolbar.tools["profile-analysis"]._profile_tools.rng_mode
        if state.x_att is data.world_component_ids[-1] and mode.active and None not in mode.state.x_range:
            ends = UnitConverter().to_native(data, state.x_att, np.array(mode.state.x_range), state.x_display_unit)
            return tuple(float(end) for end in sorted(ends))
    return None


def _ask(data, drawn=None):
    """
    The `_jobs` of the maps ticked for ``data``, of ``moments``, ``doppler`` and ``red_blue``, about the rest wavelength
    typed, at first its `rest_wavelength`, in Angstrom, the line moments' in the velocity range about it, in km / s,
    less any continuum windows, in Angstrom, and with error maps if ticked; or None for Cancel. The velocities stop at
    the window's wavelengths about a center within them, at first or typed. With ``drawn``, a Profile range, the
    velocity range reaches its ends, cut to the window, from a center within it.
    """
    dialog, form = analysis.form(f"IRIS: line maps of {data.label}")
    center = _rest_field(data, "rest")  # never the window's TWAVE
    form.addRow("Rest wavelength [Å]:", center)
    moments = QtWidgets.QCheckBox("Line moments", objectName="moments", checked=True)
    form.addRow(moments)
    wavelengths, _ = describe.wavelengths(data)
    first, last, c = wavelengths[0], wavelengths[-1], constants.c.to_value(u.km / u.s)
    boxes = []
    for name, value in zip(("from", "to"), VELOCITY_RANGE):
        box = QtWidgets.QDoubleSpinBox(objectName=name, decimals=3, minimum=-1e4, maximum=1e4, suffix=" km / s")
        box.setValue(value)
        form.addRow(f"Velocities {name}:", box)
        boxes.append(box)

    def limit(text):
        """
        Stop the boxes at the window's first and last wavelengths about ``text``, a center within them, rounded outwards
        to the thousandth of a km / s they show: irispy then takes every wavelength a wider range would.
        """
        try:
            typed = float(text)
        except ValueError:
            return
        if first <= typed <= last:
            ends = (np.array([first, last]) / typed - 1) * c * 1000  # as `_ends` inverts them
            for box in boxes:
                box.setRange(np.floor(ends[0]) / 1000, np.ceil(ends[1]) / 1000)

    limit(center.text())  # the rest wavelength it starts at
    center.editingFinished.connect(lambda: limit(center.text()))  # not as typed: 1399 on the way to 1399.77 would cut
    if drawn is not None:
        low, high = drawn
        shown = f"{low:.3f} to {high:.3f} Å"
        if low < first or high > last:
            low, high = max(low, first), min(high, last)
            shown += f", cut to the window: {low:.3f} to {high:.3f} Å" if low <= high else ", outside the window"
        form.addRow("Velocities to the Profile range:", QtWidgets.QLabel(shown, objectName="drawn"))

        def reach(text):
            try:
                typed = float(text)
            except ValueError:
                return
            if low <= typed <= high:
                limit(text)
                for box, end in zip(boxes, drawn):  # the boxes stop an end beyond the window at it
                    box.setValue((end / typed - 1) * c)  # as `_ends` inverts it

        reach(center.text())
        center.textChanged.connect(reach)
    continuum = QtWidgets.QLineEdit(objectName="continuum", placeholderText="none, or such as 1401.5-1402, 1404-1405")
    form.addRow("Continuum windows [Å]:", continuum)
    errors = QtWidgets.QCheckBox("Error maps", objectName="errors")  # off: irispy then takes about 1.7 times as long
    errors.setToolTip("Add each map's error, from irispy's photon and read noise of each sample")
    form.addRow(errors)
    for widget in (*boxes, continuum, errors):  # the line moments' alone
        moments.toggled.connect(widget.setEnabled)
    # at their scripting functions' defaults
    taken, wings = red_blue.WAVELENGTHS, red_blue.VELOCITIES
    ticks = [moments]
    for name, label, tooltip in (
        ("doppler", "Doppler image", f"Red less blue wing at {', '.join(f'{v:g}' for v in doppler.VELOCITIES)} km / s"),
        (
            "red_blue",
            "Red-blue asymmetry",
            f"irispy's, from {taken[0]:g} Å below to {taken[1]:g} Å above the rest wavelength, the wings {wings[0]:g} "
            f"to {wings[1]:g} km / s from the peak",
        ),
    ):
        ticks.append(QtWidgets.QCheckBox(label, objectName=name, toolTip=tooltip))
        form.addRow(ticks[-1])

    def read():
        ticked = [box.objectName() for box in ticks if box.isChecked()]
        if not ticked:
            raise ValueError("Tick a map to add.")
        text = center.text().strip()
        rest = _wavelength(text, data)
        limit(text)  # as when its editing finished
        text, windows = continuum.text().strip() if moments.isChecked() else "", None
        if text:
            parts = text.replace("–", "-").replace(";", ",").split(",")
            try:
                windows = [tuple(sorted((float(low), float(high)))) for low, high in (part.split("-") for part in parts)]
            except ValueError:
                raise ValueError(
                    f"'{text}' is not a list of continuum windows in Angstrom, such as 1401.5-1402, 1404-1405."
                ) from None
        return _jobs(data, rest, tuple(box.value() for box in boxes), windows, errors.isChecked(), ticked)

    return analysis.accepted(dialog, form, read)


def _jobs(data, rest, velocity_range, continuum, errors, ticked):
    """What computes each map ``ticked`` in `_ask`, on any thread; raises why for the first that cannot be."""
    jobs = []
    if "moments" in ticked:
        window = _window(data, rest, velocity_range, continuum, errors)
        jobs.append(partial(_moments, data, rest, velocity_range, continuum, *window, errors))
    if "doppler" in ticked:
        wings = doppler._wings(data, rest, doppler.VELOCITIES)
        jobs.append(partial(doppler._doppler, data, rest, doppler.VELOCITIES, False, wings, analysis.unit(data)))
    if "red_blue" in ticked:
        line = rest, red_blue.WAVELENGTHS, red_blue.VELOCITIES, red_blue.STEP
        jobs.append(partial(red_blue._red_blue, data, *line, *red_blue._taken(data, rest, red_blue.WAVELENGTHS)))
    return jobs


def _saturated(moments):
    """What glue's status bar says of the saturated pixels of ``moments``, or None for none."""
    count = moments.meta.get("moments_saturated")
    if count:
        pixels = f"{count} pixels" if count > 1 else "1 pixel"
        return f"{moments.label}: {pixels} saturated within the velocity range {'are' if count > 1 else 'is'} NaN"
    return None


@layer_action(
    "IRIS: line maps…",
    single=True,
    data=True,
    check=analysis.check,
    tooltip="Add irispy's line moments, a Doppler image or red-blue asymmetry of a line in this raster window or stack",
)
@messagebox_on_error("Could not compute line maps")
def line_maps_iris(data, data_collection):
    """
    Add the maps of ``data`` ticked: its `line_moments` for the values typed, and its
    `~glue_solar.sources.doppler.doppler_image` and `~glue_solar.sources.red_blue.red_blue_asymmetry` at their defaults:
    each checked before the dialog closes, then computed in turn in the background.
    """
    analysis.check(data)  # before asking
    jobs = _ask(data, _profile_range(data, data_collection))
    if jobs is None:
        return

    def compute():
        return [job() for job in jobs]

    text, title = f"Computing line maps of {data.label}…", "Could not compute line maps"
    # the moments first, if ticked: the other maps have no saturated count
    analysis.start(data_collection, text, title, compute, said=lambda maps: _saturated(maps[0]), view=True)


def _mean_spectrum(data):
    """
    The mean of the values of ``data`` (`analysis.read`) over every axis but wavelength, its last, missing and saturated
    ones left out, NaN where every one is, summed in float64 a slab at a time, and how many saturated samples it left
    out; on any thread.
    """
    total, count, saturated = np.zeros(data.shape[-1]), np.zeros(data.shape[-1]), 0
    for _, values, _, clipped in analysis.slabs(data, slice(0, data.shape[-1])):
        valid = ~np.isnan(values) & ~clipped
        total += values.sum((0, 1), dtype=float, where=valid)
        count += valid.sum((0, 1))
        saturated += int(clipped.sum())
    with np.errstate(invalid="ignore"):  # 0 / 0
        return total / count, saturated


def _check_mean(data):
    """Raise why ``data`` is not an IRIS raster window or stack whose mean spectrum can be subtracted."""
    if describe.role(data) != "raster" or describe.spectral_axes(data) != {data.ndim - 1}:
        raise ValueError(f"{data.label} is not an IRIS raster window.")
    if data.find_component_id(f"{data.main_components[0].label} minus mean spectrum") is not None:
        raise ValueError(f"{data.label} has its mean spectrum subtracted already.")
    if any(worker.func is _mean_spectrum and worker.args[0] is data for worker in _RUNNING):
        raise ValueError(f"The mean spectrum of {data.label} is being computed.")


def _subtract(data, mean):
    """Add the components of `subtract_mean_spectrum` to ``data``, given ``mean``, its `_mean_spectrum`."""
    cid = data.main_components[0]
    values = data.find_component_id(f"{cid.label} DN / s") or cid  # as `analysis.read`
    units = data.get_component(values).units
    mean = np.broadcast_to(mean, data.shape)  # a view: one spectrum held
    difference = values - data.add_component(_BroadcastComponent(mean, units=units), f"{cid.label} mean spectrum")
    data.add_component_link(difference, f"{cid.label} minus mean spectrum").units = units
    return difference.get_to_id()


def subtract_mean_spectrum(data):
    """
    Add ``<label> mean spectrum`` to ``data``, an IRIS raster window or a stack of its scans: the mean of its
    ``<label> DN / s``, where it has one, else of its values, at each wavelength over every raster step or exposure,
    slit pixel and scan, missing and saturated samples left out, NaN where every sample is; and
    ``<label> minus mean spectrum``, the same values less it, a glue derived component.

    Returns
    -------
    `~glue.core.component_id.ComponentID`
        The derived component's.

    Raises
    ------
    ValueError
        For other data than an IRIS raster window or stack, or one that has the components already or its mean spectrum
        being computed.
    """
    _check_mean(data)
    return _subtract(data, _mean_spectrum(data)[0])


def _said(data, mean):
    """
    What glue's status bar says of the saturated samples `_mean_spectrum` left out of ``mean``, or for none, where the
    difference is, as no viewer shows it by itself.
    """
    count = mean[1]
    if count:
        samples = f"{count} saturated samples are" if count > 1 else "1 saturated sample is"
        return f"{data.label}: {samples} left out of the mean spectrum"
    return f"{data.label}: pick '{data.main_components[0].label} minus mean spectrum' as a layer's attribute to see it"


@layer_action(
    "IRIS: subtract mean spectrum",
    single=True,
    data=True,
    check=_check_mean,
    tooltip="Add this raster window's DN / s less its mean spectrum over every pixel and scan",
)
@messagebox_on_error("Could not subtract the mean spectrum")
def mean_spectrum_iris(data, data_collection):
    """
    Add the `subtract_mean_spectrum` components to ``data``, the mean computed in the background.
    """
    _check_mean(data)
    text, title = f"Computing the mean spectrum of {data.label}…", "Could not subtract the mean spectrum"
    said, add = partial(_said, data), lambda mean: _subtract(data, mean[0])  # on the main thread
    analysis.start(data_collection, text, title, _mean_spectrum, data, said=said, add=add)
