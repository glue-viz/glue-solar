"""
The path tools of glue's Image viewer: a path's diagram (`PathData`), the data along a path drawn on an image
(`PathTool`), typed, opened from a table or placed on other data by its sky coordinates, its crosshair on the image
(`PathCrosshairTool`), and the speed of a track on it (`SlopeTool`).
"""

import os

import numpy as np
from glue.config import viewer_tool
from glue.core import Data
from glue.core.component import DaskComponent
from glue.core.coordinates import Coordinates
from glue.core.data import BaseCartesianData
from glue.core.fixed_resolution_buffer import invalidate_cache, translate_pixel
from glue.core.hub import HubListener
from glue.core.message import DataCollectionAddMessage, DataCollectionDeleteMessage, NumericalDataChangedMessage
from glue.core.state import loader, saver
from glue.plugins.tools.path_slicer.common import open_slice_viewer_for
from glue.plugins.tools.path_slicer.matplotlib_mode import (
    _PATH_ALPHA_ACTIVE,
    _PATH_ALPHA_INACTIVE,
    _PATH_COLOR,
    BasePathSlicerCrosshairMode,
    BasePathSlicerMode,
)
from glue.plugins.tools.path_slicer.path_sliced_data import PathSlicedData, sample_points
from glue.plugins.tools.path_slicer.path_sliced_data_links import (
    PathRelativeLink,
    link_path_sliced_pair_paths,
    link_path_sliced_to_parent,
)
from glue.viewers.matplotlib.toolbar_mode import PathMode
from glue_qt.utils.decorators import messagebox_on_error
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.table import TableViewer
from matplotlib import rcParams
from matplotlib.lines import Line2D
from qtpy import QtWidgets

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.table import Table
from astropy.wcs.wcsapi import HighLevelWCSWrapper

from glue_solar import describe
from glue_solar.coordinates import HPC, axes_of
from glue_solar.lines import _icon
from glue_solar.quicklook import PERCENTILE, add_result, band_stretch
from glue_solar.sources import analysis
from glue_solar.sources.loaders.iris import one_observer


class _DiagramCoordinates(Coordinates):
    """
    A path diagram's glue-core ``PathSlicedCoordinates`` ``coords`` without the helioprojective angles, which they keep
    for a cube whose pointing moves, such as an SST cube's drift, beside the world axis per pixel axis glue takes
    (#339); the angles NaN on the way back.
    """

    def __init__(self, coords):
        self._coords = coords
        self._kept = [i for i, kind in enumerate(coords.world_axis_physical_types) if kind not in HPC]
        super().__init__(pixel_n_dim=coords.pixel_n_dim, world_n_dim=len(self._kept))

    def pixel_to_world_values(self, *pixel):
        world = self._coords.pixel_to_world_values(*pixel)
        return tuple(world[i] for i in self._kept)

    def world_to_pixel_values(self, *world):
        full = [np.nan] * self._coords.world_n_dim
        for i, values in zip(self._kept, world, strict=True):
            full[i] = values
        return self._coords.world_to_pixel_values(*full)

    @property
    def world_axis_units(self):
        return [self._coords.world_axis_units[i] for i in self._kept]

    @property
    def world_axis_physical_types(self):
        return [self._coords.world_axis_physical_types[i] for i in self._kept]

    @property
    def world_axis_names(self):  # glue-core's, one per pixel axis
        return self._coords.world_axis_names

    @property
    def axis_correlation_matrix(self):
        return self._coords.axis_correlation_matrix[self._kept]


class PathData(PathSlicedData):
    """
    glue-core's ``PathSlicedData`` of `PathTool`'s samples as given, each at its nearest pixel where glue-core
    truncates: NaN and NaT off the data, where glue-core gives 0 and casts times to float, its own world
    coordinates (`_DiagramCoordinates` where the pointing moves, none where glue-core's fail otherwise) and a session
    record (#151, #191, #218). ``slices`` is its parent's index along each axis where the path was drawn, whose pointing
    gives the path's place on the sky: that of a slit-jaw image moves between its frames.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.slices = [0] * self.original_data.ndim
        if self._coords is not None and self._coords.world_n_dim != self._coords.pixel_n_dim:
            coords = _DiagramCoordinates(self._coords)
            self._coords = coords if coords.world_n_dim == coords.pixel_n_dim else None

    def component_ids(self):
        # glue-core's session saver lists every dataset's, which only Data has: a diagram has none of its own
        return []

    def __gluestate__(self, context):
        return {
            "original_data": context.id(self.original_data),
            "cids": [context.id(self.cid_x), context.id(self.cid_y)],
            "x": context.do(self.x),
            "y": context.do(self.y),
            "label": self.label,
            "slices": self.slices,
            "pixel_component_ids": [context.id(cid) for cid in self.pixel_component_ids],
            "world_component_ids": [context.id(cid) for cid in self.world_component_ids],
            "subsets": [context.id(subset) for subset in self.subsets],
        }

    @classmethod
    def __setgluestate__(cls, rec, context):
        data = context.object(rec["original_data"])
        (cid_x, cid_y), x, y = map(context.object, rec["cids"]), context.object(rec["x"]), context.object(rec["y"])
        path = cls(data, cid_x, x, cid_y, y, label=rec["label"])
        path.slices = rec.get("slices", path.slices)  # none in an older session
        # its own components as saved, which its links, subsets and viewers name and may have restored first, as
        # glue's Data loader sets them
        pixel = [context.object(name) for name in rec["pixel_component_ids"]]
        world = [context.object(name) for name in rec["world_component_ids"]]
        for cid in pixel + world:
            cid.parent = path
        path._pixel_component_ids = pixel
        if world:  # in place of those made from the coordinates, with their values
            made = path.world_component_ids
            path._world_components = {cid: path._world_components[old] for cid, old in zip(world, made, strict=True)}
            path._world_component_ids = world
        for subset in rec["subsets"]:
            path.add_subset(context.object(subset))
        return path

    def set_xy(self, x, y, spacing=1):
        # the samples as they are, which glue-core would sample again as vertices; the rest is glue-core's
        self.x, self.y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        invalidate_cache(self)
        if getattr(self.original_data, "hub", None) is not None:
            self.original_data.hub.broadcast(NumericalDataChangedMessage(self))

    def drawn(self):
        """The view of the diagram's cells along the path at ``slices``."""
        return (*self._without_sliced(self.slices), slice(None))

    def _cells(self, view):
        """
        The index along each axis, the path's last, of the cells ``view`` selects, in NumPy's indexing, which drops an
        axis an integer selects, where glue-core's ``_get_pix_coords`` keeps it.
        """
        cells = np.ix_(*map(np.arange, self.shape))
        if view is not None and view is not Ellipsis:
            cells = [np.broadcast_to(cell, self.shape)[view] for cell in cells]
        return np.broadcast_arrays(*cells)

    def _pixels(self, cells, x, y):
        """The parent's pixel along each of its axes at ``cells``, of a path at ``x, y``."""
        *kept, path = cells
        kept = iter(kept)
        return [
            x[path] if axis == self.cid_x.axis else y[path] if axis == self.cid_y.axis else next(kept)
            for axis in range(self.original_data.ndim)
        ]

    def _get_pix_coords(self, view=None):
        # the nearest pixel, floor(position + 0.5), as scipy's map_coordinates rounds
        pixel = [np.floor(position + 0.5) for position in self._pixels(self._cells(view), self.x, self.y)]
        keep = np.all([(p >= 0) & (p < n) for p, n in zip(pixel, self.original_data.shape, strict=True)], axis=0)
        return [p[keep].astype(int) for p in pixel], keep, keep.shape

    def get_data(self, cid, view=None):
        if cid in self.pixel_component_ids or cid in self.world_component_ids:
            return BaseCartesianData.get_data(self, cid, view)
        pixel, keep, shape = self._get_pix_coords(view=view)
        component = self.original_data._components.get(cid)
        if type(component) is DaskComponent:  # glue-core gives dask the arrays, which only its vindex takes
            values = component.data.vindex[tuple(pixel)].compute()
        else:
            values = np.asarray(self.original_data.get_data(cid, view=tuple(pixel)))
        if values.dtype.kind == "M":
            result = np.full(shape, "NaT", values.dtype)
        else:
            result = np.full(shape, np.nan, np.result_type(values.dtype, np.float32))
        result[keep] = values
        return result[()]


# glue-core saves the link between two diagrams' paths as a ComponentLink through its own methods, which no
# session opens: save the diagrams it links instead
@saver(PathRelativeLink)
def _save_path_link(link, context):
    return {"paths": [context.id(link._slice_from), context.id(link._slice_to)]}


@loader(PathRelativeLink)
def _load_path_link(rec, context):
    return PathRelativeLink(*map(context.object, rec["paths"]))


def _placed(viewer, data, x, y):
    """
    The two pixel components of ``data`` the path ``x, y`` on the viewer's axes runs along, each with the path's
    positions (NaN off ``data``), and the index along each other axis at its first sample there (`PathData`'s
    ``slices``), through glue's links at the viewer's slices, or None; a stack's scan is not along it.
    """
    state = viewer.state
    if data is state.reference_data:
        return [(state.x_att, x), (state.y_att, y)], [int(getattr(s, "center", s)) for s in state.slices]
    pixel = [np.full(x.shape, float(getattr(s, "center", s))) for s in state.slices]
    pixel[state.x_att.axis], pixel[state.y_att.axis] = x, y
    placed, slices = [], [0] * data.ndim
    first = 1 if any(cid.label == "Scan" for cid in data.world_component_ids) else 0
    for cid in data.pixel_component_ids:
        try:
            values, axes = translate_pixel(state.reference_data, pixel, cid)
        except Exception:  # noqa: BLE001 - IncompatibleAttribute, or glue's bare Exception for other components
            continue
        values = np.broadcast_to(values, x.shape).astype(float)
        if cid.axis >= first and {state.x_att.axis, state.y_att.axis} & set(axes):
            placed.append((cid, values))
        elif (found := values[np.isfinite(values)]).size:
            slices[cid.axis] = int(np.clip(found[0] + 0.5, 0, data.shape[cid.axis] - 1))
    return (placed, slices) if len(placed) == 2 else None


def _diagrams(collection, placed, made=()):
    """
    glue-core's ``create_trace`` of samples: a `PathData` of each of ``placed`` (`_placed`), linked to its parent and
    sample by sample to the others, numbered past its parent's diagrams in ``collection`` and ``made``.
    """
    trace = []
    for data, (((cid_x, x), (cid_y, y)), slices) in placed:
        count = sum(path.original_data is data for path in {*made, *(d for d in collection if isinstance(d, PathData))})
        path = PathData(data, cid_x, x, cid_y, y, label=f"{data.label} [slice {count + 1}]")
        path.slices = slices
        path.style.preferred_cmap = data.style.preferred_cmap
        collection.append(path)
        link_path_sliced_to_parent(collection, path)
        for other in trace:  # sample by sample
            link_path_sliced_pair_paths(collection, path, other)
        trace.append(path)
    return trace


def _open_diagram(viewer, path):
    """
    Open the diagram ``path`` in a new viewer (`add_result`), and return it: at 99.5 % limits and with the stretch
    ``viewer`` shows its data with, else a quicklook's, as at glue's Min/Max, of a few hot pixels, it was all but black.
    """
    opened, data = open_slice_viewer_for(viewer, ImageViewer, [path]), path.original_data
    look = opened.state.layers[0]
    look.percentile = PERCENTILE
    look.stretch = next((s.stretch for s in viewer.state.layers if s.layer is data), band_stretch(data))
    add_result(opened)
    return opened


def _drawn(state, collection):
    """The `PathData` diagrams in ``collection`` of the Image viewer's reference data on the axes it shows, oldest first."""
    shown = {getattr(state.x_att, "axis", None), getattr(state.y_att, "axis", None)}
    return [
        data
        for data in collection
        if isinstance(data, PathData) and data.original_data is state.reference_data and set(data.sliced_dims) == shown
    ]


@viewer_tool
class PathTool(BasePathSlicerMode, HubListener):
    """
    glue-core's path slicer for 3D and 4D data (#151, #165): sampled once a reference-data pixel and placed in each
    other dataset shown through glue's links (`_placed`), a new set of diagrams at each Enter; every viewer of an image
    draws the paths of its diagrams in the collection (#175), where glue-core draws only its own viewer's.
    """

    icon = _icon("solar_path_diagram")  # glue_path is glue's "Show position on original path"
    tool_id = "solar:path"
    action_text = "Path diagram"
    tool_tip = "Draw a path, then press Enter for the data along it (Esc clears the path)"
    status_tip = "CLICK the vertices of a path, then press ENTER for the data along it, or ESC to clear it"
    shortcut = "L"
    slice_viewer_cls = ImageViewer

    def __init__(self, viewer, **kwargs):
        super().__init__(viewer, **kwargs)
        for prop in ("x_att", "y_att"):
            viewer.state.add_callback(prop, self._refresh_overlays)
        hub = viewer.session.hub
        for message in (DataCollectionAddMessage, DataCollectionDeleteMessage):
            hub.subscribe(self, message, handler=self._refresh_overlays, filter=lambda m: isinstance(m.data, PathData))
        # also for a viewer torn down without closing its tools
        viewer.figure.canvas.destroyed.connect(lambda *_: hub.unsubscribe_all(self))

    def _on_reference_data_change(self, *args):
        # Data only: a stack's diagram is 3D too, but a PathData, which _open_or_update has nothing to sample in
        if self.viewer is not None and (reference := self.viewer.state.reference_data) is not None:
            self.enabled = isinstance(reference, Data) and reference.ndim >= 3
        self._refresh_overlays()

    def _refresh_overlays(self, *_):
        # glue-core's overlays, of the paths in the collection (_drawn), where glue-core draws its own traces in the
        # viewer they were drawn in
        if self.viewer is None:  # closed
            return
        state = self.viewer.state
        drawn = _drawn(state, self.viewer.session.data_collection)
        gone = [self._overlays.pop(path) for path in set(self._overlays) - set(drawn)]
        for line in gone:
            line.remove()
        for path in drawn:
            if path not in self._overlays:
                self._overlays[path] = self.viewer.axes.add_line(Line2D([], [], color=_PATH_COLOR, lw=2, zorder=100))
            along = {path.cid_x.axis: path.x, path.cid_y.axis: path.y}
            self._overlays[path].set_data(along[state.x_att.axis], along[state.y_att.axis])
            self._overlays[path].set_alpha(_PATH_ALPHA_ACTIVE if path is drawn[-1] else _PATH_ALPHA_INACTIVE)
        if gone or drawn:
            self.viewer.figure.canvas.draw_idle()

    def _finish_roi(self, event):
        # glue-core's path ROI blits the patch it has just removed, None, if it cached a background, which raises
        # before the path is extracted; without one it redraws
        self._roi_tool._background_cache = None
        super()._finish_roi(event)

    def _open_or_update(self, vx, vy):
        try:
            x, y = sample_points(vx, vy)
        except ValueError:  # fewer than two vertices, or under a pixel long
            return
        self._extract(x, y)

    def _extract(self, x, y):
        # PathData of the samples x, y placed in each dataset. Every Enter makes a new set: glue-qt 0.4.2 has no menu
        # to pick a path to update instead (glue-viz/glue-qt#66, draft, adds one)
        state = self.viewer.state
        datasets = [layer.layer for layer in state.layers if isinstance(layer.layer, Data)]
        # the reference data's first, which the crosshair follows
        datasets.sort(key=lambda data: data is not state.reference_data)
        placed = [(data, at) for data in datasets if (at := _placed(self.viewer, data, x, y)) is not None]
        made = [path for old in self._traces for path in old]
        trace = _diagrams(self.viewer.session.data_collection, placed, made)
        self._slice_viewers = [viewer for viewer in self._slice_viewers if not viewer._closed]  # or it keeps them
        trace[0].parent_viewer = self.viewer
        self._traces.append(trace)
        # the reference data's only: glue cannot show the others on its axes, such as a raster window's wavelength
        # on a slit-jaw image's frames, and lists them disabled
        self._slice_viewer = _open_diagram(self.viewer, trace[0])
        self._slice_viewers.append(self._slice_viewer)

    def _close_slice_viewers(self):
        # as the viewer closes, without the prompt of glue-qt's close, which glue-core gives: Cancel would leave
        # a diagram without the viewer it was drawn in
        for slice_viewer in self._slice_viewers:
            slice_viewer.close(warn=False)
        self._slice_viewers.clear()
        self._slice_viewer = None


@viewer_tool
class PathCrosshairTool(BasePathSlicerCrosshairMode):
    """
    glue-core's diagram crosshair, also moving the parent viewer's other sliders to the diagram's y index, rounded
    within each axis, where glue-core truncates and passes a stack's last scan (#262).
    """

    tool_id = "solar:path_crosshair"

    def _on_move(self, mode):
        x, y, path = self._event_xdata, self._event_ydata, self.data
        if not self._active or path is None or x is None or y is None:
            return
        index = round(np.clip(x, 0, path.shape[-1] - 1))
        self._crosshair.set_data([path.x[index]], [path.y[index]])
        source = path.parent_viewer.state
        if source.reference_data is path.original_data and self.viewer.state.y_att.axis < path.ndim - 1:
            source.slices = tuple(
                s if axis in path.sliced_dims else int(np.clip(np.round(y), 0, n - 1))
                for axis, (s, n) in enumerate(zip(source.slices, path.original_data.shape, strict=True))
            )
        path.parent_viewer.figure.canvas.draw_idle()


def sky_at(coords, pixels):
    """
    The sky coordinates ``coords`` give at ``pixels``, a pixel or array of each axis in numpy order; None if none. An
    SST cube's angles, which astropy gives as quantities (`_TabularWCS.has_celestial`), go in a SkyCoord of the default
    frame: the callers take only angles and separations.
    """
    world = HighLevelWCSWrapper(coords).pixel_to_world(*pixels[::-1])
    sky = next((w for w in (world if isinstance(world, list) else [world]) if isinstance(w, SkyCoord)), None)
    types = list(coords.world_axis_physical_types)
    if sky is None and set(HPC) <= set(types):
        values, units = coords.pixel_to_world_values(*pixels[::-1]), coords.world_axis_units
        sky = SkyCoord(*(u.Quantity(values[types.index(kind)], units[types.index(kind)]) for kind in HPC))
    return sky


def _path_sky(path, row):
    """
    The sky coordinates of the samples of the `PathData` diagram ``path`` on its parent's coordinates at ``row``, an
    index of each other axis of the diagram and ``slice(None)``; None if they give none.
    """
    return sky_at(path.original_data.coords, path._pixels(path._cells(row), path.x, path.y))


def _path_table(path):
    """
    The samples of ``path`` as a table: ``x`` and ``y``, and on the parent's coordinates where it was drawn (`PathData`'s
    ``slices``) ``lon``, ``lat``, ``distance`` and ``distance_km``; its meta keep what `PathTool` remakes the diagram from.
    """
    data = path.original_data
    meta = {"data": data.label, "axes": list(path.sliced_dims), "slices": path.slices}
    table = Table({"x": path.x, "y": path.y}, meta=meta)
    sky = None if data.coords is None else _path_sky(path, path.drawn())
    if sky is not None:
        table["lon"] = sky.spherical.lon.wrap_at(180 * u.deg).to(u.arcsec)
        table["lat"] = sky.spherical.lat.to(u.arcsec)
        table["distance"] = np.append(0, np.cumsum(sky[:-1].separation(sky[1:]).arcsec)) * u.arcsec
        if observer := describe.observer_distance(data):
            table["distance_km"] = table["distance"].to(u.rad).value * observer / 1000 * u.km
    return table


@messagebox_on_error("Could not save the path")
def save_path(viewer):
    """Save the path of the Image viewer's `PathData` diagram as an ECSV table (`_path_table`)."""
    start = os.path.expanduser(rcParams["savefig.directory"])
    name, _ = QtWidgets.QFileDialog.getSaveFileName(viewer, "Save path as ECSV", start, "ECSV table (*.ecsv)")
    if name:
        _path_table(viewer.state.reference_data).write(name, format="ascii.ecsv", overwrite=True)


@messagebox_on_error("Could not open the path")
def open_path(tool):
    """
    Open a path `save_path` saved on the viewer of `PathTool` ``tool``, which shows the dataset it was drawn on, at the
    frame or scan it was drawn on, where the pointing moves between them, and make its diagrams as Enter does.
    """
    start = os.path.expanduser(rcParams["savefig.directory"])
    name, _ = QtWidgets.QFileDialog.getOpenFileName(tool.viewer, "Open path from ECSV", start, "ECSV table (*.ecsv)")
    if not name:
        return
    table, state = Table.read(name, format="ascii.ecsv"), tool.viewer.state
    along = dict(zip(table.meta["axes"], (table["x"], table["y"]), strict=True))
    if {state.x_att.axis, state.y_att.axis} != set(along):
        raise ValueError(f"The path is on pixel axes {table.meta['axes']} of {table.meta['data']}: show those.")
    data, slices = state.reference_data, table.meta.get("slices", ())  # none in an older table
    if len(slices) == data.ndim:
        moving = axes_of(data, *HPC) - set(along)
        state.slices = tuple(
            min(slices[axis], n - 1) if axis in moving else shown
            for axis, (shown, n) in enumerate(zip(state.slices, data.shape, strict=True))
        )
    tool._extract(np.asarray(along[state.x_att.axis]), np.asarray(along[state.y_att.axis]))


@messagebox_on_error("Could not make the path")
def typed_path(tool):
    """
    Make the diagrams of a path whose vertices are typed, in the pixels of the image the viewer of `PathTool` ``tool``
    shows, as Enter does for vertices clicked.
    """
    text, ok = QtWidgets.QInputDialog.getMultiLineText(
        tool.viewer, "Path from points", "Each vertex on a line of its own, its x and y in the image's pixels:"
    )
    if not ok:
        return
    try:
        vertices = np.array([line.replace(",", " ").split() for line in text.splitlines() if line.strip()], float)
    except ValueError:
        vertices = np.empty(0)
    if vertices.ndim != 2 or vertices.shape[1] != 2 or len(vertices) < 2 or not np.isfinite(vertices).all():
        raise ValueError("Type two or more vertices, each an x and a y on a line of its own.")
    tool._extract(*sample_points(vertices[:, 0], vertices[:, 1]))  # its error shown, where a click's is not


def _on_sky(data, lon, lat, when):
    """
    The two pixel components of ``data`` along which only its helioprojective angles vary, each with the positions of
    ``lon, lat`` along it at the frame or scan nearest ``when``, and its index there along each axis (`PathData`'s
    ``slices``); None unless there are two.
    """
    found = describe.hpc(data)
    if found is None or len(found[1]) != 2:
        return None
    wcs, (sky, axes) = data.coords, found
    index, time = [0] * data.ndim, describe.time_component(data)
    # the axes its angles vary along with another coordinate, such as a slit-jaw image's frames
    for axis in axes_of(data, *HPC) - set(axes) if time is not None and when is not None else ():
        along = [0] * data.ndim
        along[axis] = slice(None)
        [index[axis]], _ = describe.nearest([when], data[time, tuple(along)])
    world = list(wcs.pixel_to_world_values(*index[::-1]))
    for axis, angle in zip(sky, (lon, lat), strict=True):
        world[axis] = angle.to_value(wcs.world_axis_units[axis])
    pixel = wcs.world_to_pixel_values(*np.broadcast_arrays(*world))[::-1]
    placed = [(data.pixel_component_ids[axis], np.asarray(pixel[axis], float)) for axis in sorted(axes)]
    return placed, [int(i) for i in index]


def reused(viewer):
    """The path "Path on other data…" places: the Image viewer's `PathData` diagram, or the latest drawn on its image."""
    reference = viewer.state.reference_data
    drawn = [reference] if isinstance(reference, PathData) else _drawn(viewer.state, viewer.session.data_collection)
    return drawn[-1] if drawn else None


@messagebox_on_error("Could not place the path on other data")
def reuse_path(viewer):
    """
    Diagrams of `reused`'s path on each ticked dataset it can be placed in by helioprojective longitude and latitude
    (`_on_sky`), those seen from the same place, each in a new viewer and linked to it sample by sample (#200).
    """
    path, collection = reused(viewer), viewer.session.data_collection
    if describe.hpc(path.original_data) is None:  # a synoptic map's are heliographic
        raise ValueError(f"{path.label} has no helioprojective longitude and latitude to place its path by.")
    table = _path_table(path)
    time = describe.time_component(path)
    at = np.asarray(path[time, path.drawn()]) if time is not None else np.array([], "M8")
    when = next(iter(at[~np.isnat(at)]), None)
    sky = table["lon"].quantity, table["lat"].quantity, when
    offered = [
        (data, placed)
        for data in collection
        if isinstance(data, Data) and data is not path.original_data and data.ndim >= 3
        if (placed := _on_sky(data, *sky)) is not None and one_observer(data, path.original_data)
    ]
    if not offered:
        raise ValueError(
            "No other 3D or 4D dataset has helioprojective coordinates, seen from the same place, to place the path in."
        )
    dialog = QtWidgets.QDialog(viewer, windowTitle="Path on other data")
    form = QtWidgets.QFormLayout(dialog)
    form.addRow(QtWidgets.QLabel(f"Diagrams of the path of {path.label} on:"))
    ticks = [QtWidgets.QCheckBox(data.label) for data, _ in offered]
    for tick in ticks:
        form.addRow(tick)
    if not analysis.accepted(dialog, form):
        return
    ticked = [placed for placed, tick in zip(offered, ticks, strict=True) if tick.isChecked()]
    for diagram in _diagrams(collection, ticked):
        link_path_sliced_pair_paths(collection, diagram, path)
        _open_diagram(viewer, diagram)


def _track(viewer, x, y):
    """
    The motion through ``x, y`` on a distance-time `PathData` diagram (path along x, one time a row): the first and last
    times and km, and the speed (km / s) and acceleration (m / s2, NaN at two times) of the least-squares line or
    parabola; None without times, sky coordinates or `describe.observer_distance` (#175), or over wavelength, whose tilt
    is a line's, although an SST cube's tunings each have their time.
    """
    state, path = viewer.state, viewer.state.reference_data
    if not isinstance(path, PathData) or getattr(state.x_att, "axis", None) != path.ndim - 1:
        return None
    if getattr(state.y_att, "axis", None) in describe.spectral_axes(path):
        return None
    data, time = path.original_data, describe.time_component(path)
    observer = describe.observer_distance(data)
    if time is None or not observer or data.coords is None:
        return None
    rows, times, km = {}, [], []
    for px, py in zip(x, y, strict=True):
        cell = describe.hovered(state, px, py)
        if cell is None:
            return None
        if cell[:-1] not in rows:  # each row once: a drag gives many points on one
            row = (*cell[:-1], slice(None))
            at = path[time, row]
            at = at[~np.isnat(at)]
            sky = _path_sky(path, row)
            if sky is None or at.size == 0 or at.min() != at.max():  # a raster map's times change along its path
                return None
            rows[cell[:-1]] = at[0], np.append(0, np.cumsum(sky[:-1].separation(sky[1:]).rad)) * observer / 1000
        when, along = rows[cell[:-1]]
        times.append(when)
        km.append(np.interp(px, np.arange(along.size), along))
    order = np.argsort(times, kind="stable")
    times, km = np.array(times)[order], np.array(km)[order]
    seconds = (times - times[0]) / np.timedelta64(1, "s")
    degree = min(np.unique(seconds).size - 1, 2)
    if degree < 1 or not np.isfinite(km).all():
        return None
    fit = np.polyfit(seconds, km, degree)[::-1]  # the lowest power first
    return times[0], times[-1], km[0], km[-1], fit[1], 2000 * fit[2] if degree == 2 else np.nan


# The columns of a diagram's table of slopes
_SLOPES = ("t0 (UTC)", "t1 (UTC)", "d0 (km)", "d1 (km)", "speed (km / s)", "acceleration (m / s2)")


@viewer_tool
class SlopeTool(PathMode):
    """
    glue's path mode on a distance-time diagram: Enter adds the track's motion (`_track`) as a row of the dataset
    '<diagram> slopes', shown in a Table viewer (#175).
    """

    icon = _icon("solar_slope")
    tool_id = "solar:slope"
    action_text = "Slope"
    tool_tip = "Click points along a track on a distance-time diagram, then press Enter for its speed (Esc clears them)"
    status_tip = "CLICK points along a track, then press ENTER for its speed and acceleration, or ESC to clear them"
    disable_on_finalize = False  # on for the next track

    def __init__(self, viewer, **kwargs):
        super().__init__(viewer, roi_callback=self._add_row, **kwargs)
        self.label = QtWidgets.QLabel()
        viewer.statusBar().insertPermanentWidget(0, self.label)
        self.label.hide()
        viewer.state.add_callback("reference_data", self._on_reference_data_change)
        self._on_reference_data_change()

    def _on_reference_data_change(self, *_):
        if self.viewer is not None:  # None once the viewer closes
            self.enabled = isinstance(self.viewer.state.reference_data, PathData)

    def activate(self):
        self.label.show()
        super().activate()

    def deactivate(self):
        self.label.hide()
        super().deactivate()

    def release(self, event):
        super().release(event)
        self._readout()

    def key(self, event):
        super().key(event)
        if event.key == "escape":
            self.clear()
            self.label.setText("")
            self.viewer.figure.canvas.draw_idle()  # glue's reset leaves the track drawn

    def _readout(self):
        """Show the motion of the points drawn, and return it, or None."""
        x, y = self.roi().to_polygon()
        motion = _track(self.viewer, x, y) if len(x) > 1 else None
        if motion is None:
            self.label.setText("No speed here" if len(x) > 1 else "")
            return None
        speed, acceleration = motion[-2:]
        text = f"Speed {speed:,.2f} km / s"
        self.label.setText(text if np.isnan(acceleration) else f"{text} · acceleration {acceleration:,.1f} m / s2")
        return motion

    def _add_row(self, mode):
        motion = self._readout()
        self.clear()  # a second Enter adds no second row
        if motion is None:
            return
        path, app = self.viewer.state.reference_data, self.viewer.session.application
        row = [np.datetime_as_string(t, unit="ms") for t in motion[:2]] + list(motion[2:])
        label = f"{path.label} slopes"  # by which a restored session's table is found again
        table = next((data for data in app.data_collection if data.label == label), None)
        new = table is None
        if not new:
            row = [np.append(table[name], value) for name, value in zip(_SLOPES, row, strict=True)]
        rows = Data(label=label)
        for name, values in zip(_SLOPES, row, strict=True):  # in this order, where Data(**columns) sorts them
            rows.add_component(np.atleast_1d(values), name)
        if new:
            app.data_collection.append(rows)
            add_result(app.new_data_viewer(TableViewer, data=rows))
            self.viewer.toolbar.active_tool = self  # glue-qt ends it as the new viewer takes the focus
            return
        table.update_values_from_data(rows)
        # glue-qt 0.4.2's Table viewer shows the rows its dataset had when shown, and fails to sort more: show them all
        for viewer in (viewer for tab in app.viewers for viewer in tab):
            if isinstance(viewer, TableViewer) and viewer.data is table:
                viewer.data = None
                viewer._on_layers_changed()
