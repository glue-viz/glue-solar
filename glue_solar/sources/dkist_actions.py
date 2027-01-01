"""
The data actions of DKIST datasets: 'Mosaic…' of DKIST mosaics, 'Frame quality…' and 'Download these frames…'.
"""

import inspect
import os
import warnings
from functools import partial
from pathlib import Path

import numpy as np
from glue.core.component import Component
from glue.core.component_link import ComponentLink
from glue.core.coordinates import Coordinates
from glue.core.data import Data
from glue.core.link_helpers import LinkSame
from glue.core.units import UnitConverter
from glue.viewers.image.viewer import MatplotlibImageMixin
from glue_qt.utils.decorators import messagebox_on_error
from glue_qt.viewers.profile import ProfileViewer
from qtpy import QtCore, QtWidgets

import astropy.units as u
from astropy.coordinates import SpectralCoord, StokesCoord
from astropy.time import Time
from astropy.wcs.utils import fit_wcs_from_points
from astropy.wcs.wcsapi import HighLevelWCSWrapper, SlicedLowLevelWCS

from glue_solar import describe
from glue_solar.glue_patches import _application, layer_action
from glue_solar.quicklook import PERCENTILE, add_result, coordinator
from glue_solar.sources import analysis
from glue_solar.sources.dkist import _ARRIVING, QUALITY, _frame_axis, _note_missing, _time_axes
from glue_solar.sources.loaders.iris import keep_hpc_linked

__all__ = ["download_dkist", "frame_quality_dkist", "mosaic_dkist"]


def _check_mosaic(data):
    """Raise why ``data`` has no mosaic: it is no tile of a DKIST mosaic."""
    if len(getattr(data, "_mosaic", ())) < 2:
        raise ValueError(f"{data.label} is no tile of a DKIST mosaic.")


def _slice_shown(tiles, data_collection):
    """
    The indices of the axes but the last two of ``tiles``, a DKIST mosaic's, at which the first Image viewer of one of
    them along those two shows it, such as its frame, or Stokes parameter, repeat and wavelength; else their first.
    """
    app = _application(data_collection)
    for viewer in (viewer for tab in getattr(app, "viewers", ()) for viewer in tab):
        state, tile = viewer.state, viewer.state.reference_data
        if isinstance(viewer, MatplotlibImageMixin) and tile in tiles:
            if (state.y_att, state.x_att) == tuple(tile.pixel_component_ids[-2:]):
                return tuple(int(getattr(s, "center", s)) for s in state.slices[:-2])
    return (0,) * (tiles[0].ndim - 2)


def _mosaic_image(tiles, at):
    """
    ``tiles``, a DKIST mosaic's, at the indices ``at`` of their axes but the last two, such as a frame, or a Stokes
    parameter, repeat and wavelength, stitched into one image by reproject: on ``find_optimal_celestial_wcs``'s
    grid, at their finest pixel, their mean where they overlap (``reproject_and_coadd``, with ``reproject_interp``:
    ``reproject_exact`` took 4 times as long on DL-NIRSP's tiles), NaN where none is; only that slice of each read.
    Labeled by, and its meta holding, its time, the tiles' mean (``DATE-AVG``), wavelength (``WAVELNTH``, nm) and
    Stokes parameter (``STOKES``), those the tiles have.
    """
    from reproject import reproject_interp  # with the first mosaic rather than at glue's launch
    from reproject.mosaicking import find_optimal_celestial_wcs, reproject_and_coadd

    view = (*at, slice(None), slice(None))
    images = [np.asarray(tile[tile.main_components[0], view], dtype=np.float32) for tile in tiles]
    sliced = [HighLevelWCSWrapper(SlicedLowLevelWCS(tile.coords, view)) for tile in tiles]
    wcs, shape = find_optimal_celestial_wcs(list(zip(images, sliced)), negative_lon_cdelt="auto")
    # each tile's coordinates there as a FITS WCS fitted at 3 by 3 pixels, in the mosaic's frame, the first tile's:
    # reproject would evaluate the tile's gWCS at every pixel, holding `DKISTWCS`'s lock against the viewers, and
    # transform it from its own frame, of its dataset's mean time: 55 s for LOQEPP's 9 tiles, 27 s so
    # shortcut: the observer's move between the tiles' times left out, at most 0.5 pixel on LOQEPP and 1.6 on CARJML's
    # 4 minutes, less than the Sun turns meanwhile; fit each tile in its own frame if it matters
    fitted = []
    for image, tile_wcs in zip(images, sliced):
        y, x = (grid.ravel() for grid in np.mgrid[0 : image.shape[0] - 1 : 3j, 0 : image.shape[1] - 1 : 3j])
        fitted.append(fit_wcs_from_points((x, y), tile_wcs.pixel_to_world(x, y), origin=0, projection=wcs))
    values = np.zeros(shape, np.float32)
    reproject_and_coadd(
        list(zip(images, fitted)),
        wcs,
        shape_out=shape,
        reproject_function=reproject_interp,
        output_array=values,
        blank_pixel_value=np.nan,
        roundtrip_coords=False,
    )
    world = [
        tile.coords.pixel_to_world((image.shape[1] - 1) / 2, (image.shape[0] - 1) / 2, *at[::-1])
        for tile, image in zip(tiles, images)
    ]
    times = Time([value for values in world for value in values if isinstance(value, Time)])
    meta, named = {"DATE-AVG": times.mean().isot}, []
    for value in world[0]:
        if isinstance(value, StokesCoord):
            meta["STOKES"] = str(value.symbol)
            named.append(meta["STOKES"])
        elif isinstance(value, SpectralCoord):
            meta["WAVELNTH"] = float(value.to_value(u.nm))
            named.append(f"{meta['WAVELNTH']:.3f} nm")
    label = " ".join([f"{tiles[0].label.rsplit(' (', 1)[0]} mosaic", *named, meta["DATE-AVG"][:19]])
    image = Data(label=label, coords=wcs)
    cid = tiles[0].main_components[0]
    image.add_component(Component(values, units=tiles[0].get_component(cid).units), cid.label)
    image.meta.update(meta)
    return image


class _At:
    """
    ``value`` at every pixel: a DKIST tile's time, or index along its axis, at the slice its mosaic's image shows
    (`_mosaic_links`). Saved in sessions.
    """

    __name__ = "at_slice"  # glue's name of a link function, as its own link helpers set it
    __signature__ = inspect.signature(lambda pixel: None)  # one input to glue and its link editor, not self too

    def __init__(self, value):
        self.value = float(value)

    def __call__(self, pixel):
        return np.full(np.shape(pixel), self.value)

    def __gluestate__(self, context):
        return {"value": self.value}

    @classmethod
    def __setgluestate__(cls, rec, context):
        return cls(rec["value"])


def _mosaic_links(image, tiles, at):
    """
    The links that give each of ``tiles``, at every pixel of ``image``, their mosaic at their indices ``at``
    (`_mosaic_image`), its time there and its index along that time's axis (`_At`): glue reaches a tile's pixel
    from every world value its place varies with, so a point on the mosaic reaches it through 'Link helioprojective
    coordinates' only with its time; and the index, as glue otherwise takes the tile's frame as soon from another
    tile's link to it (`dkist.wcs_autolink`), the frame nearest that tile's time, seconds apart.
    """
    pixels, links = [image.pixel_component_ids[0]], []
    for tile in tiles:
        wcs, (ny, nx) = tile.coords, tile.shape[-2:]
        world = wcs.pixel_to_world_values((nx - 1) / 2, (ny - 1) / 2, *at[::-1])
        for axis in range(tile.ndim - 2):
            k = wcs.world_n_dim - 1 - axis  # glue's world axis of array axis ``axis`` (`DKISTWCS`)
            if wcs.world_axis_physical_types[k] == "time":
                links.append(ComponentLink(pixels, tile.world_component_ids[axis], using=_At(world[k])))
                links.append(ComponentLink(pixels, tile.pixel_component_ids[axis], using=_At(at[axis])))
    return links


def _add_mosaic(data_collection, tiles, at, tab, image):
    """
    Add ``image``, the mosaic of ``tiles`` at ``at``, linked to them and to other data by 'Link helioprojective
    coordinates', and to each tile's time there (`_mosaic_links`), and open it in an Image viewer in ``tab`` at 99.5 %
    limits, as a quicklook's panels, where glue's Min/Max, of a few hot pixels, showed it flat.
    """
    data_collection.append(image)
    data_collection.add_link(_mosaic_links(image, tiles, at))
    note = keep_hpc_linked(data_collection, others=[*tiles, image])
    viewer = analysis.view(data_collection, image, tab)
    if viewer is not None:  # its window open still
        viewer.state.layers[0].percentile = PERCENTILE
        if note:  # in place of what it says while the mosaic is made
            analysis.status_bar(data_collection).showMessage(note)


@layer_action(
    "Mosaic…",
    single=True,
    data=True,
    check=_check_mosaic,
    tooltip="Add this DKIST mosaic's tiles stitched into one image at the frame, wavelength and Stokes parameter shown",
)
@messagebox_on_error("Could not make the mosaic")
def mosaic_dkist(data, data_collection):
    """
    Add the loaded tiles of the DKIST mosaic of ``data`` reprojected into one image in the background, at the frame,
    Stokes parameter, repeat and wavelength an Image viewer shows them at, linked to them and to other data by 'Link
    helioprojective coordinates', and open it in an Image viewer.
    """
    _check_mosaic(data)
    tiles = [tile for tile in data._mosaic if tile in data_collection]
    at = _slice_shown(tiles, data_collection)
    text = f"Reprojecting the tiles of {data.label.rsplit(' (', 1)[0]}…"
    tab = getattr(_application(data_collection), "current_tab", None)
    add = partial(_add_mosaic, data_collection, tiles, at, tab)
    analysis.start(data_collection, text, "Could not make the mosaic", _mosaic_image, tiles, at, add=add)


def _check_frames(data):
    """Raise why ``data`` has no frame quality: it is no DKIST dataset with its frames' quality in its headers."""
    if not getattr(data, "_quality", None):
        raise ValueError(f"{data.label} is no DKIST dataset with its frames' seeing or exposure in its headers.")


class _FrameTimes(Coordinates):
    """
    A DKIST dataset's frames' times, ``seconds`` since its first frame, at ``start``, by row of its frame quality and
    linear between them: its world axis (`_frame_quality`). Saved in sessions.
    """

    def __init__(self, seconds, start):
        super().__init__(n_dim=1)
        self.seconds, self.start = np.asarray(seconds, dtype=float), start

    world_axis_units = property(lambda self: ["s"])
    world_axis_names = property(lambda self: [f"time since {self.start}"])
    axis_correlation_matrix = property(lambda self: np.ones((1, 1), bool))

    def pixel_to_world_values(self, pixel):
        return np.interp(pixel, np.arange(len(self.seconds)), self.seconds)

    def world_to_pixel_values(self, world):
        return np.interp(world, self.seconds, np.arange(len(self.seconds)))

    def __gluestate__(self, context):
        return {"seconds": self.seconds.tolist(), "start": self.start}

    @classmethod
    def __setgluestate__(cls, rec, context):
        return cls(rec["seconds"], rec["start"])


def _frame_quality(data):
    """
    The frame quality of ``data``, a DKIST dataset, from its headers alone: a dataset of a row per FITS file in
    time order, its columns of `QUALITY` (`dkist._data`), ``AO_LOCK`` 1 while locked, and its ``Time``, against its time
    in s since its first frame (`_FrameTimes`).
    """
    times = data._frames[0].ravel()
    order = np.argsort(times, kind="stable")
    times = times[order]
    seconds = (times - times[0]) / np.timedelta64(1, "s")
    frames = Data(label=f"{data.label} frame quality", coords=_FrameTimes(seconds, str(times[0])[:19]))
    for key, values in data._quality.items():
        frames.add_component(Component(values.ravel()[order], units=QUALITY[key]), key)
    frames.add_component(times, "Time")  # last: glue's Profile viewer shows the first, and cannot show a time
    return frames


class _FrameCurves(QtCore.QObject):
    """
    Keep ``frames``, the frame quality of DKIST dataset ``data`` (`_frame_quality`), in Profile viewer ``profile`` and
    the time sliders of the Image viewers of ``data``, or of a tile of its mosaic, following each other by time:
    a line at the row nearest the frame the last moved shows; a click on the curves, with no toolbar mode on, moves each
    to its frame nearest that row's time, at its own Stokes parameter; the frames whose AO was not locked shaded and
    the y axis named by the attribute shown. Not saved in sessions.
    """

    def __init__(self, profile, frames, data):
        super().__init__(profile)
        self.profile, self.frames, self.times = profile, frames, frames[frames.id["Time"]]
        self.datasets, self.viewer = list(getattr(data, "_mosaic", ())) or [data], None
        # in glue's crosshair color
        self.line = profile.axes.axvline(0, color="#d32d26", lw=1, zorder=99, visible=False, gid="solar:frame")
        self.unlocked = None
        profile.figure.canvas.mpl_connect("button_press_event", self._clicked)
        for prop in ("reference_data", "x_att", "x_display_unit", "y_display_unit", "normalize", "layers"):
            profile.state.add_callback(prop, self.refresh)
        self.moves = {}  # each Image viewer watched -> its slices callback (`_watch`)
        watched = coordinator(profile.session.data_collection)
        watched.watch_viewers(self._watch)
        self.destroyed.connect(partial(self._detach, watched, self._watch, self.moves))  # with its Profile viewer
        self.refresh()

    @staticmethod
    def _detach(watched, watch, moves):
        """Stop ``watch`` and ``moves``, its callbacks, following the Image viewers, which may stay open."""
        watched.unwatch_viewers(watch)
        for viewer in list(moves):
            _FrameCurves._leave(moves, viewer)

    @staticmethod
    def _leave(moves, viewer):
        """Take the callback in ``moves`` off ``viewer``: echo would keep it, and so the viewer and curves, for good."""
        if viewer in moves:
            viewer.state.remove_callback("slices", moves.pop(viewer))

    def _watch(self, viewer):
        if viewer not in self.moves:  # once, though a quicklook panel turned on again registers again
            self.moves[viewer] = partial(self._moved, viewer)
            viewer.state.add_callback("slices", self.moves[viewer])
            viewer.destroyed.connect(partial(self._leave, self.moves, viewer))  # closed
        self._moved(viewer)

    def _index(self, viewer):
        """
        The frame ``viewer`` shows, its index over the frame axes of its data, the dataset or a tile of its mosaic;
        None for other data, a frame axis shown, or a closed viewer.
        """
        state, data = viewer.state, viewer.state.reference_data
        if viewer._closed or data not in self.datasets or data._frames is None or None in (state.x_att, state.y_att):
            return None
        lead = data._frames[0].ndim
        if min(state.x_att.axis, state.y_att.axis) < lead or len(state.slices) != data.ndim:
            return None
        return tuple(int(getattr(s, "center", s)) for s in state.slices[:lead])

    def _rows(self):
        """The rows' x in the Profile viewer's unit, or None while it shows other data."""
        state = self.profile.state
        if self.profile._closed or state.reference_data is not self.frames or state.x_att is None:
            return None
        return UnitConverter().to_unit(self.frames, state.x_att, self.frames[state.x_att], state.x_display_unit)

    def _moved(self, viewer, *_):
        index = self._index(viewer)
        rows = self._rows()
        if index is None or rows is None:
            return
        self.viewer = viewer
        [row], _ = describe.nearest([viewer.state.reference_data._frames[0][index]], self.times)
        self.line.set_xdata([rows[row]] * 2)
        self.line.set_visible(True)
        self.profile.figure.canvas.draw_idle()

    def refresh(self, *_):
        """Place the line, shading and y axis name again, as for another x attribute or unit."""
        rows, state = self._rows(), self.profile.state
        if self.unlocked is not None:
            self.unlocked.remove()
            self.unlocked = None
        self.line.set_visible(False)
        if rows is None:
            return
        lock = self.frames.find_component_id("AO_LOCK")
        if lock is not None:
            self.unlocked = self.profile.axes.fill_between(
                rows,
                0,
                1,
                where=self.frames[lock] == 0,
                step="mid",
                transform=self.profile.axes.get_xaxis_transform(),
                color="0.5",
                alpha=0.25,
                lw=0,
                gid="solar:ao_unlocked",
            )
        layer = next((layer for layer in state.layers if layer.layer is self.frames and layer.visible), None)
        if layer is not None and layer.attribute is not None and not state.normalize:
            unit = state.y_display_unit or self.frames.get_component(layer.attribute).units
            state.y_axislabel = f"{layer.attribute.label} [{unit}]" if unit else layer.attribute.label
        if self.viewer is not None:
            self._moved(self.viewer)
        self.profile.figure.canvas.draw_idle()

    def _clicked(self, event):
        rows = self._rows()
        if rows is None or event.button != 1 or event.inaxes is not self.profile.axes:
            return
        if self.profile.toolbar.active_tool is not None:  # a selection, zoom or pan
            return
        when = self.times[np.argmin(abs(rows - event.xdata))]
        viewers = (viewer for tab in self.profile.session.application.viewers for viewer in tab)
        for viewer in (viewer for viewer in viewers if isinstance(viewer, MatplotlibImageMixin)):
            index = self._index(viewer)
            if index is None:
                continue
            data = viewer.state.reference_data
            times = data._frames[0]
            axes = sorted(_time_axes(data) & set(range(times.ndim)))  # its frame axes of time, not of Stokes
            along = times[tuple(slice(None) if axis in axes else at for axis, at in enumerate(index))]
            [frame], _ = describe.nearest([when], along.ravel())
            slices = list(viewer.state.slices)
            for axis, at in zip(axes, np.unravel_index(frame, along.shape)):
                slices[axis] = int(at)
            viewer.state.slices = tuple(slices)


@layer_action(
    "Frame quality…",
    single=True,
    data=True,
    check=_check_frames,
    tooltip="Plot the seeing, AO lock, exposure, light level and elevation of this DKIST dataset's frames against time",
)
@messagebox_on_error("Could not show the frame quality")
def frame_quality_dkist(data, data_collection):
    """
    Add the frame quality of ``data``, a DKIST dataset or a tile of a mosaic, from its headers, linked to it by
    ``Time``, or take the one added before, and open it in a Profile viewer that follows the time sliders of its Image
    viewers and moves them: the seeing, ``ATMOS_R0``, else the light level, ``LIGHTLVL``, the frames whose AO was not
    locked shaded; the others are the layer's attributes.
    """
    _check_frames(data)
    # the one added before, as a session restores it without its curves' line and clicks
    label = f"{data.label} frame quality"
    frames = next((d for d in data_collection if d.label == label and isinstance(d.coords, _FrameTimes)), None)
    if frames is None:
        frames = _frame_quality(data)
        data_collection.append(frames)
        time = data.find_component_id("Time")
        if time is not None:
            data_collection.add_link(LinkSame(frames.id["Time"], time))
    profile = _application(data_collection).new_data_viewer(ProfileViewer, data=frames)
    _FrameCurves(profile, frames, data)
    add_result(profile)


# How often, in ms, 'Download these frames…' looks for its files (`_watch_download`)
DOWNLOAD_POLL = 5000
# How many looks in a row finding no file arrived or grown end its watch, as of a transfer that failed: ten minutes
DOWNLOAD_STALLED = 120


def _check_download(data):
    """Raise why ``data`` has no frames to download: it is no DKIST dataset from an ASDF file, or has all its files."""
    if getattr(data, "_dataset", None) is None:
        raise ValueError(f"{data.label} is no DKIST dataset opened from its ASDF file.")
    data._look()  # the files that arrived since by another transfer are not offered
    if all(tile._present.all() for tile in data._mosaic):
        raise ValueError(f"Every FITS file of {data.label} is in {data._dataset.files.basepath}.")


def _shown_at(tiles, data_collection):
    """
    The slider indices, one per array axis, of the first Image viewer of one of ``tiles``, a DKIST dataset or a
    mosaic's tiles, such as its Stokes parameter and repeat; else their first.
    """
    app = _application(data_collection)
    for viewer in (viewer for tab in getattr(app, "viewers", ()) for viewer in tab):
        if isinstance(viewer, MatplotlibImageMixin) and viewer.state.reference_data in tiles:
            return tuple(int(getattr(s, "center", s)) for s in viewer.state.slices)
    return (0,) * tiles[0].ndim


def _wanted(tile, index):
    """
    Whether each FITS file of ``tile``, a DKIST dataset, is at ``index`` along its files' axes and missing, not on its
    way in a download started before (`_ARRIVING`).
    """
    wanted = np.zeros(tile._present.shape, bool)
    wanted[index] = True
    if _ARRIVING:
        files = tile._dataset.files
        arriving = np.vectorize(lambda name: str(Path(files.basepath) / name) in _ARRIVING, otypes=[bool])
        wanted &= ~arriving(files.fileuri_array).reshape(wanted.shape)
    return wanted & ~tile._present


def _download_summary(tiles, index):
    """
    How many FITS files of ``tiles`` at ``index`` are missing (`_wanted`), their size, from their dataset's mean, as its
    ASDF file gives no file's own (8 % low for TXIPCV's Stokes I, of larger files than Q, U and V's), and times, and how
    many are there already.
    """
    wanted = [_wanted(tile, index) for tile in tiles]
    count, there = sum(int(w.sum()) for w in wanted), sum(int(np.sum(tile._present[index])) for tile in tiles)
    text = f"{count} file{'' if count == 1 else 's'} to download"
    inventory = tiles[0]._dataset.meta["inventory"]
    if inventory.get("datasetSize") and inventory.get("frameCount"):  # in GiB, as dkist reads it
        size = (inventory["datasetSize"] * u.GiB * count / inventory["frameCount"]).to(u.MB)
        text += f", about {size.to(u.GB) if size >= 1 * u.GB else size:.1f}"
    times = [tile._frames[0][w] for tile, w in zip(tiles, wanted) if tile._frames is not None]
    times = np.concatenate(times) if times else []
    if len(times):
        start, end = (np.datetime_as_string(time, "s") for time in (times.min(), times.max()))
        text += f", {start}" + (f" to {end}" if end != start else "")
    return text + (f" ({there} more already there)" if there else "")


def _ask_download(tiles, at):
    """
    The index along the FITS files' axes of ``tiles``, a DKIST dataset or a mosaic's loaded tiles, of those to
    download, asked in a dialog: along each axis ``at``, its viewer's slider, such as its Stokes parameter and
    repeat, or all of it where ticked; along its steps or frames the range typed, all at first. It says how many files
    are missing and their size (`_download_summary`) as they change; None for Cancel.
    """
    data = tiles[0]
    dialog, form = analysis.form(f"Download frames of {data.label.rsplit(' (', 1)[0]}")
    frame, wcs, boxes, summary = _frame_axis(data), data.coords, {}, QtWidgets.QLabel(objectName="summary")

    def index():
        return tuple(
            slice(boxes[axis][0].value(), boxes[axis][1].value() + 1)
            if axis == frame
            else (slice(None) if boxes[axis].isChecked() else at[axis])
            for axis in boxes
        )

    def update():
        summary.setText(_download_summary(tiles, index()))

    for axis, size in enumerate(data._present.shape):
        name, k = wcs._names[data.ndim - 1 - axis], wcs.world_n_dim - 1 - axis  # glue's world axis (`DKISTWCS`)
        if axis == frame:
            boxes[axis] = QtWidgets.QSpinBox(objectName="first"), QtWidgets.QSpinBox(objectName="last")
            row = QtWidgets.QHBoxLayout()
            for box, value in zip(boxes[axis], (0, size - 1)):
                box.setMaximum(size - 1)
                box.setValue(value)
                box.valueChanged.connect(update)
                row.addWidget(box)
            first, last = boxes[axis]
            first.valueChanged.connect(last.setMinimum)  # which raises a last step before it
            form.addRow(f"{name} ({size}):", row)
            continue
        value = str(at[axis])
        if wcs.world_axis_physical_types[k] == "phys.polarization.stokes":
            pixel = [at[axis] if p == data.ndim - 1 - axis else 0 for p in range(data.ndim)]
            value = str(StokesCoord(wcs.pixel_to_world_values(*pixel)[k]).symbol)
        boxes[axis] = QtWidgets.QCheckBox(f"all {size}", objectName=name)
        boxes[axis].toggled.connect(update)
        form.addRow(f"{name} {value}:", boxes[axis])
    form.addRow("Into:", QtWidgets.QLabel(str(data._dataset.files.basepath)))
    form.addRow(summary)
    update()
    return index() if analysis.accepted(dialog, form) else None


def _watch_download(data_collection, label, pending):
    """
    Look every `DOWNLOAD_POLL` ms until all of ``pending``, FITS files of DKIST datasets by path, each a dataset and the
    file's index, are in their folder, glue's status bar saying how many are: a file of the same size and time
    at two looks is whole, as Globus may write it in place; until then it reads as missing (`_ARRIVING`). Each whole
    file is marked present (``_present``), and its frame drawn, the color limits of its dataset, a mosaic's tiles all,
    taken again from the frames present, in every viewer; once all are, glue's Error Console says how many of the
    dataset's files are still missing, if any. After `DOWNLOAD_STALLED` looks in a row at which no file arrived or
    grew, as of a transfer that failed, the watch ends, the Error Console saying so, and those left read as they are,
    for 'Download these frames…' to offer them again.
    """
    # shortcut: a transfer stalled one look mid-file reads as whole; Globus's task status if that happens
    app, total, seen, idle = _application(data_collection), len(pending), {}, 0
    datasets, folder = next(iter(pending.values()))[0]._mosaic, Path(next(iter(pending))).parent
    _ARRIVING.update(pending)
    timer = QtCore.QTimer(app)  # gone with glue's window, its files then read as they are, as a session restores them
    timer.destroyed.connect(lambda *_: _ARRIVING.difference_update(pending))

    def look():
        nonlocal idle
        arrived, before = set(), dict(seen)
        for path, (tile, index) in list(pending.items()):
            try:
                stat = os.stat(path)
            except OSError:  # not yet there
                continue
            if seen.get(path) == (stat.st_size, stat.st_mtime_ns):
                tile._present[index] = True
                _ARRIVING.discard(path)
                arrived.add(tile)
                del pending[path]
            seen[path] = stat.st_size, stat.st_mtime_ns
        idle = 0 if arrived or seen != before else idle + 1
        if idle >= DOWNLOAD_STALLED:
            timer.stop()
            _ARRIVING.difference_update(pending)
            warnings.warn(
                f"{label}: {len(pending)} of {total} files have not arrived and no more are arriving: the Globus "
                "transfer may have failed. 'Download these frames…' offers them again.",
                stacklevel=2,
            )
        if not arrived:
            return
        for tile in arrived:
            tile._samples.clear()  # its color limits' sample, a mosaic's tiles' too
            tile.__dict__.pop("_noise_cached", None)  # its Stokes parameters' noise
        for viewer in (viewer for tab in app.viewers for viewer in tab):
            for artist in viewer.layers:
                if artist.layer.data in datasets:  # a tile, or a subset of one: the sample is its mosaic's
                    limits = getattr(artist.state, "attribute_lim_helper", None)  # an Image layer's
                    if limits is not None:
                        limits.update_values(force=True)  # but limits typed (glue's 'Custom')
                if artist.layer.data in arrived:
                    artist.update()  # glue's NumericalDataChangedMessage would reset the viewer's sliders
            if "solar:frame_time" in viewer.toolbar.tools:  # an Image viewer, which says what is missing
                viewer.toolbar.tools["solar:frame_time"]._refresh()
        app.statusBar().showMessage(f"{label}: {total - len(pending)} of {total} files downloaded")
        if not pending:
            timer.stop()
            _note_missing(datasets, label, folder)

    timer.timeout.connect(look)
    timer.start(DOWNLOAD_POLL)
    app.statusBar().showMessage(f"{label}: 0 of {total} files downloaded")


def _transfer(parts, folder):
    """
    Start one Globus transfer, from the DKIST data center into ``folder``, of the FITS files of ``parts``, each a
    dkist Dataset sliced to them and their names, and return: by dkist's own helper given those files alone, as
    ``FileManager.download`` adds the ASDF file, browse movie and quality report to every transfer, from the dataset's
    place, as dkist finds it again; by ``FileManager.download`` of each sliced dataset if that private API moved.
    """
    try:
        from dkist.net import conf
        from dkist.net.globus.transfer import _orchestrate_transfer_task as transfer

        source = Path(conf.dataset_path.format(**parts[0][0].files._inventory))  # as dkist's file_manager.py
        inspect.signature(transfer).bind([], recursive=False, destination_path=folder, wait=False)
    except (ImportError, AttributeError, TypeError):
        for dataset, _ in parts:
            dataset.files.download(path=folder, wait=False)
        return
    files = [source / name for _, names in parts for name in names]
    transfer(files, recursive=False, destination_path=folder, wait=False)


@layer_action(
    "Download these frames…",
    single=True,
    data=True,
    check=_check_download,
    tooltip="Download by Globus this DKIST dataset's FITS files at the Stokes parameter and repeat shown, steps or "
    "frames chosen",
)
@messagebox_on_error("Could not start the download")
def download_dkist(data, data_collection):
    """
    Start a Globus transfer in the background of the missing FITS files of ``data``, a DKIST dataset, or of its
    mosaic's loaded tiles, chosen in a dialog at the Stokes parameter, repeat and measurement of its first Image
    viewer, into its ASDF file's folder; those files alone, not dkist's ASDF file, movie and quality report. Their
    frames fill in as they arrive.
    """
    _check_download(data)
    tiles = [tile for tile in data._mosaic if tile in data_collection]
    label, folder = data.label.rsplit(" (", 1)[0], Path(data._dataset.files.basepath)
    if not any(_wanted(tile, ()).any() for tile in tiles):  # those missing of tiles removed from glue, or on their way
        raise ValueError(f"Every FITS file of {label} in glue is in {folder} or on its way.")
    index = _ask_download(tiles, _shown_at(tiles, data_collection))
    if index is None:
        return
    pending, parts = {}, []
    for tile in tiles:
        names = np.asarray(tile._dataset.files.fileuri_array).reshape(tile._present.shape)
        missing = [tuple(int(i) for i in at) for at in np.argwhere(_wanted(tile, index))]
        pending.update({str(folder / names[at]): (tile, at) for at in missing})
        if missing:  # dkist's dataset sliced to them, for its own download if need be (`_transfer`)
            parts.append((tile._dataset[index] if index else tile._dataset, [str(names[at]) for at in missing]))
    if not pending:  # a range of no step, or of files all there
        raise ValueError(f"No FITS file of {label} to download at this choice: each is in {folder} or on its way.")

    def send():
        _transfer(parts, folder)
        return pending

    add = partial(_watch_download, data_collection, label)
    text = f"{label}: starting the Globus transfer of {len(pending)} files…"
    analysis.start(data_collection, text, "Could not start the download", send, add=add)
