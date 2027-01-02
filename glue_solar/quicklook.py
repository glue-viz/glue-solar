"""
The quicklook, a tab of glue viewers for one observation kept on one selected point (`quicklook`): of IRIS data, of one
SST or other spectral cube, or of a DKIST spectrograph's dataset and its context imager's. It holds too what moves the
viewers to the point and its time (`Coordinator`), the Image panels (`QuicklookImageViewer`), what opens the panels and
lays them out (`_fill`, `_arrange`), their lines, cuts and light curves (`_SpectralLines`, `_Cut`, `_PointCurves`), the
Point window (`_PointWindow`), the Panels list (`_Panels`), the toolbar they share (`_Toolbar`), and what a session
keeps of a quicklook (`_recipe`, `_reopen`).
"""

import sys
from contextlib import contextmanager, suppress
from functools import partial
from itertools import count, groupby, pairwise
from typing import NamedTuple
from weakref import WeakKeyDictionary, ref

import numpy as np
from echo import delay_callback
from glue.config import colormaps, layer_artist_maker, session_patch, viewer_tool
from glue.core import Data, Subset
from glue.core.command import Command
from glue.core.hub import HubListener
from glue.core.link_helpers import LinkSame
from glue.core.link_manager import is_equivalent_cid
from glue.core.message import (
    ComputationEndedMessage,
    DataCollectionAddMessage,
    DataCollectionDeleteMessage,
    EditSubsetMessage,
    SubsetCreateMessage,
    SubsetDeleteMessage,
    SubsetUpdateMessage,
)
from glue.core.roi import PolygonalROI
from glue.core.subset import RangeSubsetState, RoiSubsetState, SliceSubsetState, SubsetState
from glue.core.subset_group import GroupedSubset
from glue.core.units import UnitConverter
from glue.utils import as_list, compute_statistic
from glue.viewers.common.tool import DropdownTool
from glue.viewers.common.utils import get_viewer_tools
from glue.viewers.image.pixel_selection_mode import PixelSelectionTool
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue.viewers.image.state import AggregateSlice
from glue.viewers.profile.state import ProfileLayerState
from glue.viewers.scatter.state import ScatterViewerState
from glue_qt.viewers.common.toolbar import BasicToolbar
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.scatter import ScatterViewer
from matplotlib.cm import RdBu_r
from matplotlib.colors import to_hex
from matplotlib.dates import AutoDateLocator
from matplotlib.lines import Line2D
from matplotlib.path import Path
from matplotlib.transforms import Bbox
from qtpy.QtCore import QCoreApplication, QEvent, QEventLoop, QObject, QSize, Qt, QTimer
from qtpy.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMdiArea,
    QMdiSubWindow,
    QSizePolicy,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

import astropy.units as u

from glue_solar import describe
from glue_solar.coordinates import HPC, SlitAt, SlitPlace, axes_of, slit_lines
from glue_solar.describe import nearest, observation_key, sji_to_raster
from glue_solar.glue_patches import COLLECT, busy, stop_playing
from glue_solar.lines import ClockTicks
from glue_solar.linking import keep_hpc_linked
from glue_solar.sources.dkist import DKISTData, _context_imager, _held_axes, _held_names, _time_axes

__all__ = [
    "Coordinator",
    "QuicklookImageViewer",
    "coordinator",
    "nearest",
    "observation_key",
    "quicklook",
    "sji_to_raster",
]

PERCENTILE = 99.5
# The subset group of the exposure that leads the time, on the light curves (`Coordinator._mark`)
MARK = "Current exposure"
# The keys glue-solar gives viewers, which `tools.py` fills in: functions of the session
KEYS = {}


def _frame_index(state):
    """The numpy-ordered pixel of an Image viewer state's sliders, a collapse at its center."""
    return [int(getattr(s, "center", s)) for s in state.slices]


def coordinator(data_collection):
    """The `Coordinator` of ``data_collection``, created on first use and kept on the collection."""
    if not hasattr(data_collection, "_solar_coordinator"):
        # the hub holds its listeners weakly
        data_collection._solar_coordinator = Coordinator(data_collection)
    return data_collection._solar_coordinator


def _pixel_tool_on(viewer):
    return isinstance(viewer.toolbar.active_tool, PixelSelectionTool)  # Pixel, or glue-solar's Follow/lock


def _shown(state):
    """The array axes an Image viewer state displays."""
    return {att.axis for att in (state.x_att, state.y_att) if att is not None}


def _sji_frame(state):
    """The frame a slit-jaw viewer shows, a collapse's center, or None while it displays the frame axis."""
    data = state.reference_data
    if data is None or state.x_att is None or state.y_att is None or len(state.slices) != data.ndim:
        return None
    if 0 in _shown(state):
        return None
    return int(getattr(state.slices[0], "center", state.slices[0]))


class Coordinator(HubListener):
    """
    Keep the Image viewers of each IRIS observation on one selected point.

    The point is the Pixel tool's selection: the coordinator follows the last subset group given a
    `~glue.viewers.image.pixel_selection_subset_state.PixelSubsetState` on IRIS data, an SST cube, a DKIST dataset of
    Stokes parameters, repeats or measurements or, in its quicklook, any cube, and a quicklook's point group again
    once it is the edit subset alone, as after picking it as glue's Active Subset. On a spectral cube the
    point is a detector pixel at every wavelength: a click takes the axes the clicked viewer does not show, such as a
    stack's scan or an SST cube's scan and Stokes parameter, from its sliders; outside its quicklook, those of a DKIST
    dataset only.
    A click on a panel that shows wavelength moves the cube's maps to the clicked wavelength instead of fixing it. Every
    other viewer of the cube, or of another window of its file, then shows the point's
    step, exposure, scan and slit, after a drag only its last position, and editing one of those
    sliders moves the point. No other wavelength slider is moved, and a Profile's collapse is left in
    place. A viewer whose sliders glue resets for new data joins the point. A quicklook's point drives
    only the viewers it owns (`own`), and shows only on those of its own file's windows; viewers no
    quicklook owns follow whichever point is followed. A click on a quicklook's slit-jaw image moves
    its point to the raster there. A datetime Scatter plot shows the time master's
    exposure. Each data collection has one coordinator (``coordinator(data_collection)``), and the
    ``solar:coordinate`` tool registers every Image viewer with it. It gives the SST cubes their time keys as they come
    and go, and a DKIST spectrograph's raster and its context imager theirs, which then follow each
    other in time as IRIS's raster and slit-jaw images, the imager showing the raster's slit and point.
    """

    def __init__(self, data_collection):
        self.data_collection = data_collection
        self.group = None
        self.masters = {}  # observation key -> the dataset chosen as its time master
        self._master_times = {}  # observation key -> (master, its time, timing step) at the last sync
        # raster -> its timing step when the point last was on it; weakly, as a removed raster's lines (`_SpectralLines`)
        # may set it once more
        self._steps = WeakKeyDictionary()
        self._listeners = []  # called with (observation key, master time, exposure) after each sync
        self._watchers = []  # called with each viewer registered (`watch_viewers`)
        self._pairs = {}  # (master, follower, raster step) -> nearest() of every master time
        self._viewers = {}  # registered viewer -> its callbacks
        self._shows = {}  # registered viewer -> the reference data its sliders were last set for
        self._joining = set()  # the viewers whose sliders glue reset for new data, until it leads the time
        self._owners = {}  # a quicklook's point group -> the viewers it drives
        self.placings = 0  # the pointings changed so far (`place_again`), after which `_PointCurves` reads again
        self._placed = (None, None)  # point_on's last (raster, pixel, slit-jaw, frame) and answer
        self._tiles = (None, None)  # tile_on's last (point_on's key, tiles) and answer
        self._slits = {}  # (DKIST raster, its indices the slit moves along) -> its slit table (`_slit_table`)
        self.overlays = set()  # the observation keys whose raster overlays show (`footprint_on`, `step_on`)
        self._footprint = (None, None)  # footprint_on's last (raster, scan, slit-jaw) and answer
        self.fields = set()  # the observation keys whose field-of-view boxes show on AIA and SOT images (`field_on`)
        self._field = (None, None)  # field_on's last (cube, frame, raster, scan, slit-jaw) and answer
        self._before = {}  # point group -> its last state other than a slit-jaw point (see _to_raster)
        # a slit-jaw image clicked, the point its click set or left, and the viewer and frame clicked (see _to_raster)
        self._kept = (None, None, None, None)
        self._outside = (None, None)  # a slit-jaw viewer clicked outside the raster, and the point its click left
        self._busy = False
        self.link_points = True  # 'Link points across cubes'
        self.marker = None  # the `MARK` subset group (`_mark`), once made
        self._drag = None  # while a mouse button is down on a viewer: whether a point was clicked
        # a drag moves the point at every mouse event: show only its latest position. The application owns the timer:
        # PyQt frees the QObjects Python owns at exit in any order, then the application, so a viewer freed at exit
        # still finds it. shortcut: one timer per data collection is kept until exit
        self._timer = QTimer(QCoreApplication.instance())
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._update)
        hub = data_collection.hub
        hub.subscribe(self, SubsetCreateMessage, handler=self._subset_changed)
        hub.subscribe(self, SubsetDeleteMessage, handler=self._subset_deleted)
        hub.subscribe(self, EditSubsetMessage, handler=self._edited)
        hub.subscribe(
            self, SubsetUpdateMessage, handler=self._subset_changed, filter=lambda m: m.attribute == "subset_state"
        )
        hub.subscribe(self, DataCollectionAddMessage, handler=self._share_times)
        hub.subscribe(self, DataCollectionDeleteMessage, handler=self._forget)
        self._share_times()

    def _forget(self, message):
        """
        Let a removed dataset go, with its memory map and file handle: drop what names it, with the exposure marked on a
        light curve (`_mark`), empty a quicklook point on it as Clear point does, and draw the raster overlays and
        field-of-view boxes again; then give the SST cubes left their time keys (`_share_times`).
        """
        data = message.data

        def names(value):  # the dataset, a subset state on it or its components (a region), or a tuple holding either
            items = value if isinstance(value, tuple) else (value,)
            return any(
                item is data
                or getattr(item, "reference_data", None) is data
                or any(cid.parent is data for cid in getattr(item, "attributes", ()))
                for item in items
            )

        for cache in (self.masters, self._master_times, self._steps, self._pairs, self._before, self._slits):
            for key in [key for key, value in cache.items() if names(key) or names(value)]:
                del cache[key]
        for group in self._owners:
            if names(group.subset_state):
                group.subset_state = SubsetState()
        # or glue-qt's window was told first, and emptied it (`~glue_solar.glue_patches.data_collection_change`)
        if self.marker in self.data_collection.subset_groups and (
            names(self.marker.subset_state) or not self.marker.subset_state.attributes
        ):
            self.data_collection.remove_subset_group(self.marker)
            self.marker = None  # made again (`_mark`) for a light curve left
        if deleted := self.group not in self.data_collection.subset_groups:  # which keeps its subset of the dataset
            self.group = None
        if deleted or names(self._kept) or names(self._outside):
            self._kept, self._outside = (None, None, None, None), (None, None)
        self._placed = self._footprint = self._field = self._tiles = (None, None)
        shown = self.overlays | self.fields
        self._timer.start()  # the readouts follow, whichever dataset went
        if shown:  # a removed raster's slits and box go, which no frame step would redraw
            QTimer.singleShot(0, lambda: self._unsynced_overlays(shown))  # once glue's viewers let it go
        self._share_times()

    def _share_times(self, *_):
        """
        Give each SST cube its time key (`observation_key`): cubes whose scan times overlap or lie within the larger
        cadence of each other share ``('SST', their first time)``, so co-temporal CRISP and CHROMIS share one.
        A DKIST spectrograph's dataset and its context imager's tiles observed with it (`_context_imager`) share
        ``('DKIST', their observing program execution)``, and other DKIST datasets have none.
        """
        dkist = [data for data in self.data_collection if isinstance(data, DKISTData)]
        keys = {}
        for raster in dkist:
            imager = _context_imager(raster, self.data_collection)
            if imager is not None:
                for data in [raster, imager, *(tile for tile in imager._mosaic if tile in self.data_collection)]:
                    keys[data] = ("DKIST", raster._observed[1])
        for data in dkist:
            data._solar_time_key = keys.get(data)
        spans = []
        for data in self.data_collection:
            if describe.role(data) == "sst" and describe.timed(data):
                index = (slice(None), *[0] * (data.ndim - 4), slice(None), 0, 0)  # every scan and tuning
                times = data[data.find_component_id("Time"), index]
                spans.append((times.min(), times.max(), describe.cadence(describe.times(data, None)), data))
        spans.sort(key=lambda span: span[0])
        starts = {}  # cube -> the first time of its group
        for i, (first, _, cadence, cube) in enumerate(spans):
            # the groups of the cubes before it that it overlaps or follows within the larger cadence merge into one
            near = {starts[other] for _, last, step, other in spans[:i] if first - last <= max(cadence, step)}
            start = min(near, default=first)
            starts = {other: start if when in near else when for other, when in starts.items()}
            starts[cube] = start
        for cube, start in starts.items():
            old = observation_key(cube)
            cube._solar_time_key = ("SST", start)
            if self.masters.get(old) is cube:  # a chosen time master stays one under its group's new key
                self.masters[observation_key(cube)] = self.masters.pop(old)

    @property
    def point(self):
        """The followed group's subset state if it is still a Pixel selection, else None."""
        group = self.group
        if group is None or group not in self.data_collection.subset_groups:
            return None
        state = group.subset_state
        return state if isinstance(state, PixelSubsetState) else None

    def register(self, viewer):
        """Coordinate ``viewer``, an Image viewer of this data collection."""
        if viewer in self._viewers:
            return

        def axes_changed(*_):
            self._apply_point(viewer)

        def slices_changed(old, new):
            data = viewer.state.reference_data
            if data is not self._shows.get(viewer):
                # glue reset the sliders for new data: join the point rather than move it
                self._shows[viewer] = data
                self._joining.add(viewer)
                self._apply_point(viewer)
                self._timer.start()  # and the time master
                return
            self._move_point(viewer)
            # a master's time is along its first axis, a DKIST pair's along its time axes, its repeat's or measurement's
            # too, or at the point, which _move_point follows
            axes = _time_axes(data) if describe.dkist(data) else {describe.time_axis(data) or 0}
            moved = [axis for axis in axes if (old or ())[axis : axis + 1] != (new or ())[axis : axis + 1]]
            if 0 in moved and not self._busy and not isinstance(new[0], AggregateSlice):
                with self._writing():
                    for other in self.beside(viewer):
                        self._set_slices(other, {0: new[0]})
            if moved and not self._busy and self._master(observation_key(data)) is data:
                with self._writing():  # the time master moved, on each of its viewers
                    for axis in moved if len(new or ()) == data.ndim else ():
                        if axis not in _shown(viewer.state) and not isinstance(new[axis], AggregateSlice):
                            self._move_in_time(data, axis, new[axis])
                self._timer.start()

        def mouse_button(event):
            self._drag = False if event.name == "button_press_event" else None

        for prop in ("reference_data", "x_att", "y_att"):
            viewer.state.add_callback(prop, axes_changed)
        viewer.state.add_callback("slices", slices_changed, echo_old=True)
        canvas = viewer.figure.canvas
        buttons = [canvas.mpl_connect(name, mouse_button) for name in ("button_press_event", "button_release_event")]
        self._viewers[viewer] = (axes_changed, slices_changed, buttons)
        self._shows[viewer] = viewer.state.reference_data
        self._timer.start()  # join the time master
        for watcher in list(self._watchers):
            watcher(viewer)

    def unregister(self, viewer):
        """Stop coordinating ``viewer``; unregistering it again does nothing."""
        for owned in self._owners.values():
            owned.discard(viewer)  # or its quicklook's point would add layers to it after it closed
        callbacks = self._viewers.pop(viewer, None)
        if callbacks is not None:
            axes_changed, slices_changed, buttons = callbacks
            for prop in ("reference_data", "x_att", "y_att"):
                viewer.state.remove_callback(prop, axes_changed)
            viewer.state.remove_callback("slices", slices_changed)
            for connection in buttons:
                viewer.figure.canvas.mpl_disconnect(connection)
            self._shows.pop(viewer, None)
            self._joining.discard(viewer)
            self._timer.start()  # the time master may have gone with it

    def own(self, group, viewers):
        """Let the point group ``group`` drive only the viewers it owns, ``viewers`` too, and those follow only it."""
        self._owners.setdefault(group, set()).update(viewers)
        on = getattr(group.subset_state, "reference_data", None)
        if not describe.is_context_image(on):  # a restored point, set before this heard of it (_to_raster)
            self._before.setdefault(group, group.subset_state)

    def follow(self, group):
        """
        Make ``group`` the followed point, as when its quicklook's tab is shown. Where an SST cube takes over the time
        from its observation's master then, or hands it over, the new master moves to its scan, frame or exposure
        nearest the old one's time, unless within half the longer of their cadences already, so that each quicklook's
        cube leads the time while shown and starts at the time the last one left.
        """
        keys = {observation_key(viewer.state.reference_data) for viewer in self._viewers if self._follows(viewer)}
        before = {}
        for key in keys - {None}:
            if any(describe.role(data) == "sst" for data in self._datasets(key)):
                old = self._master(key)
                before[key] = (
                    old,
                    self.master_time(key),
                    describe.half_cadence(describe.times(old, self._timing(old)[1])),
                )
        # one shown again after another observation's tab: from its master's time when its tab was last shown
        shown = {observation_key(viewer.state.reference_data) for viewer in self._owners.get(group, ())}
        for key in shown - set(before):
            if key in self._master_times and any(describe.role(data) == "sst" for data in self._datasets(key)):
                old, when, step = self._master_times[key]
                before[key] = (old, when, describe.half_cadence(describe.times(old, step)))
        self.group = group
        for key, (old, when, margin) in before.items():
            new = self._master(key)
            if (
                new in (None, old)
                or "sst" not in (describe.role(new), describe.role(old))
                or describe.time_axis(new) != 0
            ):
                continue
            index, step = self._timing(new)
            times, half = describe.times(new, step), describe.half_cadence(describe.times(new, step))
            [nearest_index], [offset] = nearest([when], times)
            moved = abs(times[min(max(index, 0), len(times) - 1)] - when) > max(margin, half)
            if moved and abs(offset) <= half:  # NaT, a gap's, is neither
                self.move_master(new, int(nearest_index))
        self._timer.start()

    def _follows(self, viewer):
        """Whether ``viewer`` follows the followed point: it owns the viewer, or no point does, deleted ones aside."""
        owners = self._owners.get(self.group)
        if owners is not None and viewer in owners:
            return True
        groups = self.data_collection.subset_groups
        return not any(viewer in viewers for group, viewers in self._owners.items() if group in groups)

    def set_master(self, data):
        """Make ``data`` the time master of its observation."""
        key = observation_key(data)
        if key is not None:
            self.masters[key] = data
            self._timer.start()

    def lead(self, data):
        """
        Have ``data`` lead the time of its observation, as its slider of time is moved by hand: chosen only where it is
        not the time master by itself, so that the point's raster, or the cube of another tab shown, can be it again.
        Another that led stops playing, or it would play on, put back at each step. Data out of the time sync, as an
        analysis's maps of the observation, lead none.
        """
        if not describe.timed(data):
            return
        key = observation_key(data)
        led = self._master(key)
        self.masters.pop(key, None)
        if not describe.same_file(data, self._master(key)):
            self.set_master(data)
        if not describe.same_file(self._master(key), led):
            for viewer in [viewer for viewer in self._viewers if viewer.state.reference_data is led]:
                stop_playing(viewer, describe.time_axis(led) or 0)
        self._timer.start()

    def toggle_overlays(self, key, shown="overlays"):
        """
        Show or hide the raster overlays of observation ``key`` (`footprint_on`, `step_on`), or with ``shown``
        ``'fields'`` its field-of-view boxes (`field_on`).
        """
        if key is not None:
            getattr(self, shown).symmetric_difference_update({key})
            self._timer.start()  # the sync redraws them
            self._unsynced_overlays({key})

    def _unsynced_overlays(self, keys):
        """Have the listeners redraw the raster overlays of ``keys`` with no time master, which no sync does."""
        for key in [key for key in keys if self._master(key) is None]:  # as of a raster no viewer shows
            for listener in list(self._listeners):
                listener(key, None, None)

    def add_listener(self, listener):
        """
        Call ``listener(key, time, exposure)`` whenever the time master of observation ``key`` moves, and
        ``listener(None, None, None)`` whenever the point on a cube of neither instrument, which has no observation to
        sync, may have moved; ``listener(key, None, None)`` as the raster overlays of ``key`` change without a master.
        """
        self._listeners.append(listener)

    def remove_listener(self, listener):
        if listener in self._listeners:
            self._listeners.remove(listener)

    def watch_viewers(self, watcher):
        """Call ``watcher(viewer)`` with each Image viewer registered, now and as each registers."""
        self._watchers.append(watcher)
        for viewer in list(self._viewers):
            watcher(viewer)

    def unwatch_viewers(self, watcher):
        if watcher in self._watchers:
            self._watchers.remove(watcher)

    def place_again(self):
        """
        Place the point and the raster overlays again and read its slit-jaw light curves again, as after a pointing
        changed ('IRIS: shift pointing…').
        """
        self.placings += 1
        self._placed = self._footprint = self._field = (None, None)
        self._timer.start()  # the sync redraws them
        self._unsynced_overlays(self.overlays | self.fields)

    def clear_point(self):
        """Empty the followed group, which hides its crosshairs."""
        if self.point is not None:
            self.group.subset_state = SubsetState()
            self._timer.start()  # time sync continues from the sliders

    def move_master(self, data, index):
        """
        Move ``data``, the time master of its observation, to ``index`` along its time axis, else its first: its frame,
        exposure, step or scan, on the point if it holds one. The others follow it, as after a move of its slider.
        """
        if describe.role(data) == "raster" and data.ndim == 3:
            self._steps[data] = index  # its time without a point, unless a sit-and-stare's exposure slider gives it
        with self._writing():
            self._move_in_time(data, describe.time_axis(data) or 0, index, self._master_viewers(data))
        self._timer.start()

    @contextmanager
    def _writing(self):
        self._busy = True
        try:
            yield
        finally:
            self._busy = False

    @contextmanager
    def restoring(self):
        """
        Let glue's Undo or Redo put the points back, one subset at a time: each is a point of then, which moves no
        other, and the point followed stays the one shown.
        """
        group, linked, self.link_points = self.group, self.link_points, False
        try:
            yield
        finally:
            self.link_points = linked
            if group in self.data_collection.subset_groups:
                self.group = group
            self._timer.start()

    def region_beside(self, state, edit):
        """
        The command that makes ``state``, a region or range on any viewer, a new subset where glue would put it in place
        of a quicklook's point: that is ``edit``, glue's edit subset, after a click on a panel. Else None.
        """
        if isinstance(state, PixelSubsetState) or all(group not in self._owners for group in as_list(edit or [])):
            return None
        return _NewSubset(data_collection=self.data_collection, subset_state=state)

    @contextmanager
    def showing(self, viewer, data):
        """Let ``viewer`` turn to ``data`` and its slices as a blink flip: the point and the time master stay."""
        self._shows[viewer] = data  # not new data for register's slices_changed to join the point on
        with self._writing():
            yield

    def _subset_changed(self, message):
        subset = message.subset
        state = subset.subset_state
        on = getattr(state, "reference_data", None)
        # a click on a slit-jaw image or DKIST context image aside; of a quicklook's point alone, as any other group's
        # state would keep its dataset once that is removed
        if getattr(subset, "group", None) in self._owners and not describe.is_context_image(on):
            self._before[subset.group] = state
        if getattr(subset, "group", None) is self.group and not isinstance(state, PixelSubsetState):
            self._timer.start()  # another selection replaced the point: readouts follow
        # a group sends one message per dataset; answer the one of the point's own dataset
        if self._busy or not isinstance(state, PixelSubsetState) or subset.data is not state.reference_data:
            return
        group = getattr(subset, "group", None)
        # a cube of neither instrument has no observation, but its quicklook's point is followed, and a DKIST point of
        # Stokes parameters, repeats or measurements
        if group is None or (
            observation_key(subset.data) is None and group not in self._owners and not _held_axes(subset.data)
        ):
            return
        self.group = group
        self._pin(state)
        self._link_points()
        self._to_raster(state)
        # an Undo or Redo back to a slit-jaw click's point: under a raster master, its viewer back to the frame clicked
        sji, clicked, viewer, frame = self._kept
        master = self._master(observation_key(state.reference_data))
        if state is clicked and viewer.state.reference_data is sji and describe.is_raster(master):
            with self._writing():
                self._set_slices(viewer, {describe.time_axis(sji) or 0: frame})
        if self._drag:
            self._timer.start()
            return
        if self._drag is False:
            self._drag = True  # the press: until the release, a drag
            if not describe.is_context_image(state.reference_data):
                self.lead(state.reference_data)  # the raster clicked again, after a slit-jaw image stepped
        # a click, or a point set by code: move the panels before glue draws the point, so each draws once
        self._timer.stop()
        try:
            self._update()
        except Exception:  # reported as from the timer: matplotlib's mouse events would only print it
            sys.excepthook(*sys.exc_info())

    def _edited(self, message):
        group = message.subset[0] if len(message.subset) == 1 else None
        if group in self._owners and group is not self.group:
            self.follow(group)  # as picked in glue's Active Subset after a Pixel click on another group

    def _subset_deleted(self, message):
        group = getattr(message.subset, "group", None)
        self._before.pop(group, None)  # not to hold a deleted group
        if group not in self.data_collection.subset_groups:  # deleted, not a removed dataset's subset freed
            self._owners.pop(group, None)  # its panels follow the next point
        if group is self.group:
            self._timer.start()  # the point's group went: readouts follow

    def beside(self, viewer):
        """
        The other maps opened beside ``viewer``, a map of an analysis (`~glue_solar.sources.analysis.view`), of the same
        dataset, a stack's changing scan together; none for a viewer the user opened, which glue makes one of its own.
        """
        data = viewer.state.reference_data
        maps = [v for v in self._viewers if isinstance(v, QuicklookImageViewer) and not hasattr(v, "_solar_key")]
        return [v for v in maps if v is not viewer and v.state.reference_data is data] if viewer in maps else []

    def _viewers_of(self, data):
        """The registered viewers of ``data`` that follow the point."""
        return [viewer for viewer in self._viewers if viewer.state.reference_data is data and self._follows(viewer)]

    def _master_viewers(self, data):
        """
        The viewers of ``data`` that follow the point, else those in tabs not shown: a time master shown only there
        leads from them.
        """
        return self._viewers_of(data) or [
            viewer
            for viewer in self._viewers
            if viewer.state.reference_data is data
            and viewer.parent().mdiArea() is not viewer.session.application.current_tab
        ]

    def _pin(self, state):
        """
        Make a click the point, a detector pixel at every wavelength, its other free axes from the clicked viewer's
        sliders; a click on a panel showing wavelength moves the maps, but the second (`_wing`), to it instead, and one
        on an analysis's map is its raster's there, as the map has no wavelength.
        """
        data = state.reference_data
        spectral = describe.spectral_axes(data)
        loaded = {other.uuid: other for other in self.data_collection}
        made_from = [loaded.get(uuid) for uuid in getattr(data.coords, "follows", ())]
        raster = next((d for d in made_from if describe.role(d) == "raster" and d.shape[:-1] == data.shape), None)
        # outside its quicklook, a DKIST point takes only its Stokes, repeat and measurement from the sliders and keeps
        # its clicked wavelength: its profile runs along the axes left, wavelength, raster step or time, where glue's
        # spanned them all
        held = set() if self.group in self._owners else _held_axes(data)
        if not spectral and not held and raster is None:
            return  # a slit-jaw point is a detector pixel in every frame
        clicked = {axis for axis, s in enumerate(state.slices) if s.start is not None}
        candidates = [v for v in self._viewers_of(data) if _shown(v.state) == clicked]
        # the viewer whose Pixel tool is on, if several show the clicked axes
        viewer = next((v for v in candidates if _pixel_tool_on(v)), candidates[0] if candidates else None)
        if viewer is None:
            return
        slices = list(state.slices)
        wavelengths = {
            axis: s.start
            for axis, s in enumerate(state.slices)
            if axis in spectral and s.start is not None and not held
        }
        for axis, s in enumerate(state.slices):
            if axis in wavelengths:
                slices[axis] = slice(None)
            elif s.start is None and (axis in held if held else axis not in spectral):
                index = getattr(viewer.state.slices[axis], "center", viewer.state.slices[axis])
                slices[axis] = slice(index, index + 1)
        with self._writing():
            for other in self._viewers_of(data):
                if not _wing(other):
                    self._set_slices(other, wavelengths)
            if raster is not None:
                self.group.subset_state = PixelSubsetState(raster, [*slices, slice(None)])
            elif slices != list(state.slices):
                self.group.subset_state = PixelSubsetState(data, slices)

    def _link_points(self, state=None, groups=None):
        """
        With `link_points`, move the point of each other quicklook of a non-IRIS cube linked to the followed
        point's, or ``state``'s, of its observation, of ``groups`` if given, to the point's place on the Sun, at that
        cube's own other slices; a place off that cube leaves its point.
        """
        state = self.group.subset_state if state is None else state
        data = state.reference_data
        place = describe.hpc(data)
        if not self.link_points or describe.role(data) in describe.IRIS_ROLES or place is None:
            return
        world = data.coords.pixel_to_world_values(*[s.start or 0 for s in state.slices][::-1])
        units = data.coords.world_axis_units
        sun = [u.Quantity(world[axis], units[axis]) for axis in place[0]]
        # longitude, else latitude: a sit-and-stare raster's slit along latitude leaves longitude no axis (`glue_order`)
        lon = next((data.world_component_ids[i] for i in (len(units) - 1 - k for k in place[0]) if i < data.ndim), None)
        if lon is None:
            return
        with self._writing():
            for group in self._owners if groups is None else groups:
                point = group.subset_state
                other = getattr(point, "reference_data", None)
                if other in (None, data) or lon not in other.externally_derivable_components:
                    continue
                found = describe.hpc(other)
                if (
                    found is None
                    or observation_key(other) != observation_key(data)
                    or describe.role(other) in describe.IRIS_ROLES
                ):
                    continue
                axes, spatial = found
                values = list(other.coords.pixel_to_world_values(*[s.start or 0 for s in point.slices][::-1]))
                for axis, at in zip(axes, sun, strict=True):
                    values[axis] = at.to_value(other.coords.world_axis_units[axis])
                pixel = np.asarray(other.coords.world_to_pixel_values(*values), float)[::-1]
                # a scanning DKIST raster's step, not `spatial` as its time varies along it too: that whose slit passes
                # nearest the place, and the slit pixel level with it, as an IRIS point reaches it (`SlitAt`), at
                # its point's repeat or measurement, along which its pointing may move too (`link_hpc`)
                kinds = other.coords.world_axis_physical_types
                steps = [a for a in range(other.ndim) if a not in spatial and kinds[len(kinds) - 1 - a] in HPC]
                at = {axis: point.slices[axis].start or 0 for axis in _held_axes(other)}
                raster = slit_lines(other, steps[0], at) if len(steps) == 1 else None
                if raster is not None:
                    slit, starts, pixels = raster
                    there = [values[axis] for axis in axes]
                    pixel[steps[0]], pixel[slit] = (SlitAt(starts, pixels, along)(*there) for along in (False, True))
                    spatial = [*steps, *spatial]
                slices = list(point.slices)
                for axis in spatial:
                    index = round(pixel[axis]) if np.isfinite(pixel[axis]) else -1
                    if not 0 <= index < other.shape[axis]:
                        break
                    slices[axis] = slice(index, index + 1)
                else:
                    group.subset_state = PixelSubsetState(other, slices)
                    # and its own panels, which follow only it, or a session saves their old sliders
                    for viewer in self._owners[group]:
                        if viewer.state.reference_data is other:
                            self._set_slices(viewer, {axis: slices[axis].start for axis in spatial})

    def _to_raster(self, state):
        """
        Make a click on a quicklook's slit-jaw frame the point of its raster there (`sji_to_raster`, #114); outside
        the raster the point stays (`outside_raster`), and under a raster master the frame clicked stays while the point
        is the click's, Undo and Redo too (#182, #193).
        """
        sji = state.reference_data
        clicked = {axis for axis, s in enumerate(state.slices) if s.start is not None}
        if describe.dkist(sji) == "imager" and clicked == {sji.ndim - 2, sji.ndim - 1}:
            self._to_dkist_raster(state)
            return
        if not describe.image_cube(sji) or clicked != {1, 2} or not describe.placeable(sji):
            return
        rasters = self._shown_in_quicklook()
        key = observation_key(sji)
        raster = next(
            (data for data in rasters if describe.role(data) == "raster" and observation_key(data) == key), None
        )
        viewers = [viewer for viewer in self._viewers_of(sji) if _sji_frame(viewer.state) is not None]
        viewer = next((v for v in viewers if _pixel_tool_on(v)), viewers[0] if viewers else None)
        if raster is None or viewer is None:
            return
        index = sji_to_raster(sji, _sji_frame(viewer.state), state.slices[2].start, state.slices[1].start, raster)
        with self._writing():  # within glue's undo step for the click, which restores the point before it
            if index is None:
                self.group.subset_state = self._before.get(self.group, SubsetState())
            else:
                self.group.subset_state = PixelSubsetState(raster, [slice(i, i + 1) for i in index] + [slice(None)])
        # without a point the sliders keep driving the time
        self._kept = (sji, self.point, viewer, _sji_frame(viewer.state))
        self._outside = (viewer if index is None else None, self.group.subset_state)

    def _to_dkist_raster(self, state):
        """
        As `_to_raster`, a click on a quicklook's DKIST context image: the point of its raster at the step whose
        slit passes nearest the place clicked, or on a sit-and-stare raster the step nearest the frame's time within half
        its cadence, as IRIS's (`sji_to_raster`), and the slit pixel level with it (`SlitAt`), at the raster's
        sliders.
        """
        imager = state.reference_data
        rasters = self._shown_in_quicklook()
        key = observation_key(imager)
        raster = next(
            (data for data in rasters if describe.dkist(data) == "raster" and observation_key(data) == key), None
        )
        frame = {imager.ndim - 2, imager.ndim - 1}
        # its panel, or that drawing it as another tile of its mosaic (`QuicklookImageViewer.tile_at`)
        panels = self._viewers_of(imager) or [
            v for v in self._viewers if self._follows(v) and imager in v.state.layers_data
        ]
        viewers = [viewer for viewer in panels if _shown(viewer.state) == frame]
        viewer = next((v for v in viewers if _pixel_tool_on(v)), viewers[0] if viewers else None)
        table = None if raster is None else self._slit_table(raster)
        if table is None or viewer is None:
            return
        shown, at = viewer.state.reference_data, _frame_index(viewer.state)
        clicked = at[describe.time_axis(shown)]
        if shown is not imager:  # at its frame nearest the frame's time, as `tile_at` took its pixel
            at = [0] * imager.ndim
            at[describe.time_axis(imager)] = int(
                nearest([describe.times(shown, None)[clicked]], describe.times(imager, None))[0][0]
            )
        at[-2:] = state.slices[-2].start, state.slices[-1].start
        slit, starts, pixels = table
        place, steps, kinds = describe.lon_lat(imager, at), None, raster.coords.world_axis_physical_types
        if kinds[len(kinds) - 1 - describe.time_axis(raster)] == "time":  # sit-and-stare, its slit in place
            times = describe.times(raster, self._timing(raster)[1])
            [near], [offset] = nearest([imager[imager.id["Time"], tuple(at)]], times)
            place, steps = (*place, 0), [near if abs(offset) <= describe.half_cadence(times) else np.nan]
        step, along = (np.round(SlitAt(starts, pixels, kind, steps)(*place)) for kind in (False, True))
        index = [self._index(raster, axis) for axis in range(raster.ndim)]
        index[describe.time_axis(raster)], index[slit] = step, along
        inside = 0 <= step < len(starts) and 0 <= along < raster.shape[slit]  # NaN off the raster never is
        with self._writing():  # within glue's undo step for the click, which restores the point before it
            if inside:
                slices = [slice(int(i), int(i) + 1) for i in index]
                for axis in describe.spectral_axes(raster):
                    slices[axis] = slice(None)
                self.group.subset_state = PixelSubsetState(raster, slices)
            else:
                self.group.subset_state = self._before.get(self.group, SubsetState())
        self._kept = (shown, self.point, viewer, clicked)
        self._outside = (None if inside else viewer, self.group.subset_state)

    def _shown_in_quicklook(self):
        """
        The datasets the panels of the followed point's quicklook show, from its record (`_Quicklook`), found by a panel
        the point drives: those of the panels turned off too, which it does not drive.
        """
        tab = next((viewer.parent().mdiArea() for viewer in self._owners.get(self.group, ())), None)
        record = getattr(tab, "_solar_quicklook", None)
        return [] if record is None else [viewer.state.reference_data for viewer in _viewers(record.viewers)]

    def _slit_table(self, raster):
        """
        The per-step slit table (`slit_lines`) of ``raster``, a DKIST raster of a pair, at the point's indices, or its
        sliders', along the axes but its steps and slit along which its pointing moves too, such as Cryo-NIRSP's
        measurements, kept.
        """
        at = {axis: self._index(raster, axis) for axis in _held_axes(raster) & axes_of(raster, *HPC)}
        key = (raster, tuple(sorted(at.items())))
        if key not in self._slits:
            self._slits[key] = slit_lines(raster, describe.time_axis(raster), at)
        return self._slits[key]

    def _index(self, data, axis):
        """The index of the point on ``data`` along ``axis``, else of its slider (`_slider`)."""
        point = self.point
        if point is not None and point.reference_data is data and point.slices[axis].start is not None:
            return point.slices[axis].start
        return self._slider(data, axis)

    def outside_raster(self, viewer):
        """
        Whether the last click on the slit-jaw ``viewer`` fell outside the raster, while the point is as it left it.
        """
        clicked, point = self._outside
        return clicked is viewer and self.group.subset_state is point

    @staticmethod
    def _set_slices(viewer, indices):
        """
        Move the viewer's sliders on the axes it does not show to ``indices``, leaving a collapse in place but moving a
        wavelength band (``solar:band``), which the band re-makes about the index.
        """
        state = viewer.state
        if len(state.slices) != state.reference_data.ndim:
            return  # mid-way through an axis change
        shown = _shown(state)
        band = viewer.toolbar.tools.get("solar:band")
        banded = describe.spectral_axes(state.reference_data) if band is not None and band.checked else set()
        slices = list(state.slices)
        for axis, index in indices.items():
            if axis not in shown and (axis in banded or not isinstance(slices[axis], AggregateSlice)):
                slices[axis] = index
        if slices != list(state.slices):
            state.slices = tuple(slices)

    def _update(self):
        """Follow each observation's time master, then move every viewer of the point's cube to it."""
        # an observation in a hidden quicklook tab keeps its times until it is shown
        followed = {observation_key(viewer.state.reference_data) for viewer in self._viewers if self._follows(viewer)}
        for key in followed - {None}:
            self._sync(key)
        point = self.point
        if point is None:
            for listener in list(self._listeners):  # no time sync tells the readouts that the point, or its data, went
                listener(None, None, None)
            return
        for viewer in list(self._viewers):
            self._apply_point(viewer)
        # among its quicklook's viewers, the point shows on those of its own file's windows: glue would
        # draw a slit-jaw point's crosshair on the raster panels, and a raster point's on the slit-jaw
        for viewer in self._owners.get(self.group, ()):
            _show(viewer, self.group, describe.same_file(viewer.state.reference_data, point.reference_data))
        if observation_key(point.reference_data) is None:  # a cube of neither instrument, which no time sync tells them
            for listener in list(self._listeners):
                listener(None, None, None)

    def _datasets(self, key):
        shown = dict.fromkeys(viewer.state.reference_data for viewer in self._viewers)
        return [data for data in shown if data is not None and observation_key(data) == key and describe.timed(data)]

    def _master(self, key):
        """
        The time master of observation ``key``: the chosen one, else the point's raster or SST cube, else the first
        raster, else SST cube, the followed point's viewers show, else the first raster, else SST cube.
        """
        if key is None:
            return None
        datasets = self._datasets(key)
        chosen = self.masters.get(key)
        if chosen is not None and chosen in datasets:
            return chosen
        point = self.point
        on = getattr(point, "reference_data", None)
        if on in datasets and (describe.is_raster(on) or describe.role(on) == "sst"):
            return on
        # else a raster of the followed point's viewers, as after Clear point, not one of a hidden tab
        rasters = [data for data in datasets if describe.is_raster(data)]
        rasters += [data for data in datasets if describe.role(data) == "sst"]
        followed = {viewer.state.reference_data for viewer in self._viewers if self._follows(viewer)}
        return next((data for data in rasters if data in followed), next(iter(rasters), None))

    def master_time(self, key):
        """The time of observation ``key``'s time master now, as the coming time sync takes it, or None."""
        master = self._master(key)
        if master is None:
            return None
        index, step = self._timing(master)
        times = describe.times(master, step)
        return times[min(max(index, 0), len(times) - 1)]

    def _timing(self, data):
        """
        The index of ``data``'s time along its first axis and, for a raster, its timing step: the point's step, or the
        one it had when the point left (mid-raster before any), the sliders giving the rest; for a DKIST pair's,
        the (axis, index) pairs of its other axes its time varies along, such as its repeat.
        """
        point = self.point
        # a DKIST pair's at the point's raster step, repeat and measurement, else its sliders'
        if describe.dkist(data):
            held = sorted(_time_axes(data) & _held_axes(data))
            return self._index(data, describe.time_axis(data)), tuple((axis, self._index(data, axis)) for axis in held)
        if describe.role(data) != "raster":
            return self._slider(data, 0), None
        step_axis = data.ndim - 3
        # a click is the point before _pin gives it the axes it was not clicked on
        on_data = point is not None and describe.same_file(point.reference_data, data)
        if on_data and point.slices[0].start is not None and point.slices[step_axis].start is not None:
            step = self._steps[data] = point.slices[step_axis].start
            scan = point.slices[0].start
        else:
            step = self._steps.get(data, data.shape[step_axis] // 2)
            if data.ndim == 3 and describe.time_axis(data) == 0:
                step = self._slider(data, 0, step)
            scan = self._slider(data, 0)
        return (scan if data.ndim == 4 else step), step

    def _slider(self, data, axis, default=0):
        """
        The slider of a viewer of ``data`` that does not show ``axis``, at the center of a collapse: that of one just
        opened, or collapsed, only where no other tells.
        """
        indices = {
            viewer: viewer.state.slices[axis]
            for viewer in self._master_viewers(data)
            if axis not in _shown(viewer.state) and len(viewer.state.slices) == data.ndim
        }
        if not indices:
            return default
        index = indices[min(indices, key=lambda v: (v in self._joining, isinstance(indices[v], AggregateSlice)))]
        return int(getattr(index, "center", index))

    def _band(self, data, axis, default):
        """The pixels along ``axis`` a viewer of ``data`` not showing it averages (a band or Collapse) or shows, a slice."""
        for viewer in self._viewers_of(data):
            if axis not in _shown(viewer.state) and len(viewer.state.slices) == data.ndim:
                index = viewer.state.slices[axis]
                return getattr(index, "slice", None) or slice(index, index + 1)
        return slice(default, default + 1)

    def _pair(self, master, follower, master_step, follower_step):
        """nearest() of every master time among the follower's, cached per pair."""
        # only a stack's times depend on the raster step, and a DKIST pair's on its repeat and measurement; keyed
        # by the datasets, as a freed one's id() can be reused
        key = (master, follower, master_step if master.ndim == 4 or describe.dkist(master) else None)
        key += (follower_step if follower.ndim == 4 or describe.dkist(follower) else None,)
        if key not in self._pairs:
            self._pairs[key] = nearest(describe.times(master, master_step), describe.times(follower, follower_step))
        return self._pairs[key]

    def _follow(self, master, index, step, data):
        """
        The index along the time axis of ``data`` nearest the time of ``master`` at ``index`` and timing ``step``, or
        None past half its cadence (NO MATCH), in a gap of a master regridded on time, without a time axis, or for the
        slit-jaw image clicked while the point is the click's and a raster the master.
        """
        kept, clicked, *_ = self._kept
        raster = describe.is_raster(master)
        if data is kept and raster and getattr(self.group, "subset_state", None) is clicked:
            return None  # a slit-jaw master rules, and once the point moves the image clicked follows it
        follower_step = self._timing(data)[1]
        nearest_index, offset = (value[index] for value in self._pair(master, data, step, follower_step))
        # NaT, a gap's offset, is never within the cadence
        if describe.time_axis(data) is not None and abs(offset) <= describe.half_cadence(
            describe.times(data, follower_step)
        ):
            return int(nearest_index)
        return None

    def following(self, data):
        """
        The index along the time axis of ``data`` that the time sync gives it now as a follower of its observation's
        time master, as a blink flip to it shows, or None: no match, no times or time axis, no other time master,
        or the slit-jaw image clicked.
        """
        master = self._master(observation_key(data))
        if master is None or master is data or not describe.timed(data):
            return None
        index, step = self._timing(master)
        return self._follow(master, min(max(index, 0), len(describe.times(master, step)) - 1), step, data)

    def _sync(self, key):
        """Move the followers of observation ``key`` to its time master, or mark them NO MATCH."""
        master = self._master(key)
        if master is None:
            return
        with self._writing():
            for data in self._datasets(key):
                if describe.dkist(data) == "imager" and (raster := self._dkist_raster(data)) is not None:
                    # a DKIST context image at its raster's Stokes parameter and measurement, its sliders', before its
                    # measurement times it (`_timing`)
                    given = _held_names(raster)
                    at = {axis: given[name] for name, axis in _held_names(data).items() if name in given}
                    for viewer in self._viewers_of(data):
                        self._set_slices(viewer, {axis: self._index(raster, other) for axis, other in at.items()})
        index, step = self._timing(master)
        times = describe.times(master, step)
        index = min(max(index, 0), len(times) - 1)
        self._master_times[key] = (master, times[index], step)
        joining = self._joining.intersection(self._viewers_of(master))
        if describe.time_axis(master) is not None:
            at = {describe.time_axis(master): index, **dict(step if describe.dkist(master) else ())}
            with self._writing():
                for viewer in joining:
                    self._set_slices(viewer, at)
        self._joining -= joining
        moved = {}
        for data in self._datasets(key):
            if data is master:
                continue
            frame = self._follow(master, index, step, data)
            if frame is not None:
                moved[data] = (describe.time_axis(data), frame)
        with self._writing():
            for data, (axis, frame) in moved.items():
                self._move_in_time(data, axis, frame)
        exposure = master.find_component_id("Exposure time")
        seconds = None
        if exposure is not None:
            view = [0] * master.ndim
            view[describe.time_axis(master) or 0] = index
            if master.ndim == 4 and describe.role(master) == "raster":
                view[1] = step
            for axis, at in step if describe.dkist(master) else ():  # its repeat and measurement (`_timing`)
                view[axis] = at
            seconds = float(master[exposure, tuple(view)])
        self._mark(key, times[index], seconds)
        for listener in list(self._listeners):
            listener(key, times[index], seconds)

    def _mark(self, key, time, seconds):
        """
        Select the time master's exposure, of ``seconds`` about its middle, ``time``, as glue's own range subset `MARK`
        on the first open datetime Scatter plot of observation ``key`` (#207), found by its label; deleted, not remade.
        """
        groups = self.data_collection.subset_groups
        if self.marker is not None and self.marker not in groups:
            return  # deleted
        app = next(iter(self._viewers)).session.application
        viewers = [viewer for tab in app.viewers for viewer in tab if not viewer._closed]  # glue-qt keeps closed ones
        plots = [viewer.state for viewer in viewers if isinstance(viewer.state, ScatterViewerState)]
        # shortcut: the first such plot's axis only, unlinked times on another stay unmarked; a range per axis if needed
        times = [state.x_att for state in plots if state.x_att is not None and "datetime" in state.x_kinds]
        # one observation's, or each observation's sync would move the one group in turn
        x = next((att for att in times if observation_key(att.parent) is not None), None)
        if x is None or observation_key(x.parent) != key:
            return
        half = np.timedelta64(int(np.nan_to_num((seconds or 0) * 1e9)) // 2, "ns")
        state = RangeSubsetState(time - half, time + half, x)
        if self.marker is None:
            self.marker = next((group for group in groups if group.label == MARK), None)
        if self.marker is None:
            self.marker = _new_group(app.session, self.data_collection, label=MARK, subset_state=state)
        # off every other viewer before it moves, also those opened since, which glue gives every subset: they would
        # update it at each step
        for viewer in viewers:
            if not isinstance(viewer.state, ScatterViewerState):
                _show(viewer, self.marker, False)
        old = self.marker.subset_state
        if not (isinstance(old, RangeSubsetState) and old.att is x and old.lo == state.lo and old.hi == state.hi):
            self.marker.subset_state = state

    def time_status(self, viewer):
        """
        What ``viewer``'s readout says about time: ("master", timing step or None), ("match", offset), ("no match",
        offset) or, where the user clicked its frame for the point (`on_frame_clicked`) and the raster leads, ("clicked",
        offset), with the offset of its time from the master's; None outside time sync.

        A follower's offset is its displayed frame's, or the nearest frame's while it displays its time
        axis, a match within half its cadence. A scanning raster's is its timing step's, a match while
        the master's time is within its steps' span.
        """
        data = viewer.state.reference_data
        key = observation_key(data) if data is not None else None
        master, when, step = self._master_times.get(key, (None, None, None))
        if master is None or master is not self._master(key) or not describe.timed(data):
            return None
        if data is master:
            # a DKIST pair's holds its repeat, not a raster step
            return ("master", None if describe.dkist(data) else step)
        follower_step = self._timing(data)[1]
        times = describe.times(data, follower_step)
        margin = describe.half_cadence(times)
        axis = describe.time_axis(data)
        if axis is None:
            offset = times[follower_step] - when
            return ("match" if times.min() - margin <= when <= times.max() + margin else "no match", offset)
        _, [offset] = nearest([when], times)
        state = viewer.state
        if axis not in _shown(state) and len(state.slices) == data.ndim:
            offset = times[int(getattr(state.slices[axis], "center", state.slices[axis]))] - when
        if abs(offset) <= margin:
            return ("match", offset)
        inside = self._outside[0] is None  # the click, for which the slit was somewhere
        # the slit is there at the point's time, not at that of another image that leads
        raster = describe.same_file(master, getattr(self.point, "reference_data", None))
        clicked = raster and inside and self.on_frame_clicked(viewer) and not np.isnat(offset)
        return ("clicked" if clicked else "no match", offset)

    def on_frame_clicked(self, viewer):
        """Whether ``viewer`` shows the slit-jaw frame whose click set the point, which stays whatever its time."""
        sji, clicked, _, frame = self._kept
        if viewer.state.reference_data is not sji or getattr(self.group, "subset_state", None) is not clicked:
            return False
        axis = describe.time_axis(sji) or 0
        return [*viewer.state.slices][axis : axis + 1] == [frame]

    def _dkist_raster(self, imager):
        """The DKIST raster of ``imager``'s pair shown: the point's, else the time master, else the first."""
        rasters = [data for data in self._datasets(observation_key(imager)) if describe.dkist(data) == "raster"]
        for data in (getattr(self.point, "reference_data", None), self._master(observation_key(imager))):
            if data in rasters:
                return data
        return next(iter(rasters), None)

    def point_on(self, viewer):
        """
        Where the point of a raster of the same observation falls in ``viewer``'s slit-jaw frame, as
        (x, y) pixels projected through that frame's own coordinates, or None, as for an exposure with no pointing; a
        DKIST raster's in its context image's frame, beside it too (`tile_on`).
        """
        point, sji = self.point, viewer.state.reference_data
        if point is not None and describe.dkist(sji) == "imager":
            raster, state = point.reference_data, viewer.state
            frame = len(state.slices) == sji.ndim and _shown(state) == {sji.ndim - 2, sji.ndim - 1}
            if describe.dkist(raster) != "raster" or observation_key(raster) != observation_key(sji) or not frame:
                return None
            pixel, at = [s.start if s.start is not None else 0 for s in point.slices], _frame_index(state)
            key = (raster, pixel, sji, at)
            if self._placed[0] != key:
                x, y = describe.frame_pixels(sji, at, *describe.lon_lat(raster, pixel))
                self._placed = (key, (float(x), float(y)))
            return self._placed[1]
        if (
            point is None
            or sji is None
            or not describe.image_cube(sji)
            or describe.role(point.reference_data) != "raster"
        ):
            return None
        frame = _sji_frame(viewer.state)
        if (
            observation_key(sji) != observation_key(point.reference_data)
            or frame is None
            or not describe.placeable(sji)
        ):
            return None
        pixel = [s.start if s.start is not None else 0 for s in point.slices]
        # the frame-time readout and the slit-jaw marker both ask for each move
        key = (point.reference_data, pixel, sji, frame)
        if self._placed[0] != key:
            lon, lat = describe.lon_lat(point.reference_data, pixel)
            x, y = describe.frame_pixels(sji, [frame, 0, 0], lon, lat)
            # NaN for an exposure missing on both detectors, as in a raster file with no data
            self._placed = (key, (float(x), float(y)) if np.isfinite([x, y]).all() else None)
        return self._placed[1]

    def footprint_on(self, viewer):
        """
        With the raster overlays of ``viewer``'s slit-jaw image's observation on: the slit of each step or exposure of
        its raster, a stack's at its timing scan, placed through the slit-jaw frame nearest that step's time, as x and y
        pixels of each slit's ends, the slits split by NaN; else None.
        """
        sji = viewer.state.reference_data
        key = observation_key(sji) if sji is not None else None
        if (
            key not in self.overlays
            or not describe.image_cube(sji)
            or _sji_frame(viewer.state) is None
            or not describe.placeable(sji)
        ):
            return None
        raster = self._master(key)
        if describe.role(raster) != "raster":
            raster = next((data for data in self._datasets(key) if describe.role(data) == "raster"), None)
        if raster is None:  # one no viewer shows, as the View menu offers the overlays
            loaded = (data for data in self.data_collection if describe.role(data) == "raster" and describe.timed(data))
            raster = next((data for data in loaded if observation_key(data) == key), None)
        if raster is None:
            return None
        scan = self._timing(raster)[0] if raster.ndim == 4 else None
        if self._footprint[0] != (raster, scan, sji):  # the same at every frame step
            steps, rows = raster.shape[-3:-1]
            lead = () if scan is None else (scan,)
            times = raster[raster.find_component_id("Time"), (*lead, slice(None), 0, 0)]
            frames, _ = nearest(times, describe.times(sji, None))
            n = 2 * steps  # each slit's two ends
            ends = (*(np.full(n, i) for i in lead), np.arange(n) // 2, np.tile([-0.5, rows - 0.5], steps), np.zeros(n))
            x, y = describe.frame_pixels(sji, [np.repeat(frames, 2), 0, 0], *describe.lon_lat(raster, ends))
            gaps = np.full((steps, 1), np.nan)
            xy = tuple(np.hstack([v.reshape(steps, 2), gaps]).ravel() for v in (x, y))
            self._footprint = ((raster, scan, sji), xy)
        return self._footprint[1]

    def field_on(self, viewer):
        """
        With 'IRIS field of view' on for the observation of ``viewer``'s AIA cutout or SOT cube: the box around
        its raster's field, from its first step's slit to its last's, a stack's at its timing scan, and the box around
        its slit-jaw image's frame nearest in time to the frame shown, both placed with that frame's pointing, as x and
        y pixels, each box ended by NaN; else None.
        """
        cube, frame = viewer.state.reference_data, _sji_frame(viewer.state)
        key = observation_key(cube) if cube is not None else None
        if key not in self.fields or describe.role(cube) != "aia" or frame is None or not describe.placeable(cube):
            return None
        loaded = [data for data in self.data_collection if observation_key(data) == key]
        raster = next((data for data in loaded if describe.role(data) == "raster" and describe.timed(data)), None)
        sji = next((data for data in loaded if describe.role(data) == "sji" and describe.placeable(data)), None)
        scan = self._timing(raster)[0] if raster is not None and raster.ndim == 4 else None
        if self._field[0] != (cube, frame, raster, scan, sji):
            boxes, when = [], describe.times(cube, None)[frame]
            if raster is not None:
                steps, rows = raster.shape[-3:-1]
                corners = ([0, steps - 1, steps - 1, 0, 0], [-0.5, -0.5, rows - 0.5, rows - 0.5, -0.5], np.zeros(5))
                boxes.append(
                    describe.lon_lat(raster, (*(() if scan is None else (np.full(5, scan),)), *map(np.array, corners)))
                )
            if sji is not None and not np.isnat(when):
                rows, columns = sji.shape[1:]
                [nearby], _ = nearest([when], describe.times(sji, None))
                corners = ([-0.5, -0.5, rows - 0.5, rows - 0.5, -0.5], [-0.5, columns - 0.5, columns - 0.5, -0.5, -0.5])
                boxes.append(describe.lon_lat(sji, (np.full(5, nearby), *map(np.array, corners))))
            xy = None
            if boxes:
                x, y = describe.frame_pixels(
                    cube, [frame, 0, 0], *(np.concatenate([box[k] for box in boxes]) for k in (0, 1))
                )
                xy = tuple(np.hstack([np.reshape(v, (-1, 5)), np.full((len(boxes), 1), np.nan)]).ravel() for v in (x, y))
            self._field = ((cube, frame, raster, scan, sji), xy)
        return self._field[1]

    def step_on(self, viewer):
        """
        With the raster overlays of ``viewer``'s raster's observation on, while ``viewer`` shows its steps or exposures
        against slit: the step or exposure, of a stack at the scan shown, nearest the time master's time, or None beyond
        half their cadence (NO MATCH); else None.
        """
        state, data = viewer.state, viewer.state.reference_data
        key = observation_key(data) if data is not None else None
        if key not in self.overlays or describe.role(data) != "raster" or len(state.slices) != data.ndim:
            return None
        axis = data.ndim - 3
        when = self.master_time(key)
        if _shown(state) != {axis, axis + 1} or when is None:
            return None
        lead = (int(getattr(state.slices[0], "center", state.slices[0])),) if axis else ()
        times = data[data.find_component_id("Time"), (*lead, slice(None), 0, 0)]
        [index], [offset] = nearest([when], times)
        return int(index) if abs(offset) <= describe.half_cadence(times) else None

    def tile_on(self, viewer):
        """
        The dataset of ``viewer``'s DKIST context image, or a tile of its mosaic drawn there, that the point falls on,
        and the point's pixel in it at its frame nearest the shown frame's time, numpy-ordered; None off them.
        """
        where, imager = self.point_on(viewer), viewer.state.reference_data
        if where is None or describe.dkist(imager) != "imager":
            return None
        tiles = [layer.state.layer for layer in viewer.layers if layer.enabled and layer.state.layer in imager._mosaic]
        key = (self._placed[0], tiles)
        if self._tiles[0] != key:
            found, (_, pixel, _, at) = None, self._placed[0]
            axis = describe.time_axis(imager)
            when = describe.times(imager, None)[at[axis]]
            for tile in [imager, *(tile for tile in tiles if tile is not imager)]:
                frame = list(at) if tile is imager else [0] * tile.ndim
                if tile is not imager:
                    frame[axis] = int(nearest([when], describe.times(tile, None))[0][0])
                    where = describe.frame_pixels(tile, frame, *describe.lon_lat(self.point.reference_data, pixel))
                (ny, nx), (x, y) = tile.shape[-2:], where
                if -0.5 <= x <= nx - 0.5 and -0.5 <= y <= ny - 0.5:
                    found = tile, (*frame[:-2], round(float(y)), round(float(x)))
                    break
            self._tiles = (key, found)
        return self._tiles[1]

    def on_frame(self, viewer, xy):
        """Whether the pixels ``xy`` of `point_on` fall on ``viewer``'s slit-jaw frame, or a tile shown (`tile_on`)."""
        data = viewer.state.reference_data
        if describe.dkist(data) == "imager":
            return self.tile_on(viewer) is not None
        ny, nx = data.shape[-2:]
        return -0.5 <= xy[0] <= nx - 0.5 and -0.5 <= xy[1] <= ny - 0.5

    def slit_on(self, viewer):
        """
        The slit in ``viewer``'s slit-jaw frame, as the x and y pixels of its ends, or None where the frame gives none
        (-1 or NaN); in a DKIST context image, its raster's at the point's step, or its time's.
        """
        sji, state = viewer.state.reference_data, viewer.state
        if describe.dkist(sji) == "imager":
            raster = self._dkist_raster(sji)
            table = None if raster is None else self._slit_table(raster)
            if table is None or len(state.slices) != sji.ndim or _shown(state) != {sji.ndim - 2, sji.ndim - 1}:
                return None
            slit, starts, pixels = table
            step, ends = np.full(2, self._timing(raster)[0]), [-0.5, raster.shape[slit] - 0.5]
            return describe.frame_pixels(
                sji, _frame_index(state), *(SlitPlace(starts, pixels, k)(step, ends) for k in (0, 1))
            )
        frame = _sji_frame(state)
        if frame is None or describe.role(sji) != "sji" or "slit x position" not in sji.meta:
            return None
        x = float(sji.meta["slit x position"][frame])
        if x < 0 or np.isnan(x):  # 0-based since LM-SAL/irispy#247: a header's 0, no slit, is -1
            return None
        return [x, x], [-0.5, sji.shape[1] - 0.5]

    def _move_in_time(self, data, axis, frame, viewers=None):
        """
        Put ``data`` at ``frame`` along its time axis: on its viewers, or ``viewers``, and on the point, or that of the
        quicklook owning ``viewers``, if it is on any window of ``data``'s file (`describe.same_file`), which stays the
        point's window.
        """
        group, groups = self.group, self.data_collection.subset_groups
        if viewers is not None:  # a hidden tab's, which its point would put back once shown (`_apply_point`)
            group = next((owner for owner in groups if not self._owners.get(owner, set()).isdisjoint(viewers)), group)
        state = group.subset_state if group in groups else None
        point = state if isinstance(state, PixelSubsetState) else None  # as `point`
        if (
            point is not None
            and describe.same_file(point.reference_data, data)
            and point.slices[axis].start is not None
        ):
            slices = list(point.slices)
            if slices[axis].start != frame:
                slices[axis] = slice(frame, frame + 1)
                group.subset_state = PixelSubsetState(point.reference_data, slices)
        for viewer in self._viewers_of(data) if viewers is None else viewers:
            self._set_slices(viewer, {axis: frame})

    def _move_point(self, viewer):
        """Move the point along the axes whose sliders the user moved in ``viewer``."""
        point = self.point
        state = viewer.state
        if self._busy or point is None or not describe.same_file(state.reference_data, point.reference_data):
            return
        if len(state.slices) != point.reference_data.ndim or not self._follows(viewer):
            return
        shown, spectral = _shown(state), describe.spectral_axes(point.reference_data)
        slices = list(point.slices)
        for axis, s in enumerate(point.slices):
            index = state.slices[axis]
            if s.start is not None and axis not in shown | spectral and not isinstance(index, AggregateSlice):
                slices[axis] = slice(index, index + 1)
        if slices != list(point.slices):
            with self._writing():
                self.group.subset_state = PixelSubsetState(point.reference_data, slices)
            self._timer.start()

    def _apply_point(self, viewer):
        """Move the sliders of a viewer of the point's file along the point's fixed axes, wavelength aside."""
        state, point = viewer.state, self.point
        data, shown = state.reference_data, _shown(state)
        # mid-way through an axis change a viewer can show fewer than two axes
        if self._busy or point is None or not describe.same_file(data, point.reference_data) or len(shown) < 2:
            return
        if not self._follows(viewer):
            return
        spectral = describe.spectral_axes(data)
        fixed = {axis: s.start for axis, s in enumerate(point.slices) if s.start is not None and axis not in spectral}
        with self._writing():
            self._set_slices(viewer, fixed)


def _within_half_turn(lon, lat):
    """Longitudes (arcsec) within ±180°, as glue-solar gives IRIS data's: a sunpy map's can run from 0 to 360°."""
    return (lon + 648000) % 1296000 - 648000, lat


def _outline_region(raster, roi, x_axis, y_axis, slices):
    """
    ``roi`` on ``raster``'s pixel axes at ``slices`` as a helioprojective region (#116): within the outer pixels' edges,
    past which glue's inverse places nothing, with a corner at each step crossed, between which the coordinates are
    linear; a slit-jaw frame's are linear throughout.
    """
    edge = 0.5 - 1e-6  # inside the pixels, however the clip rounds: past them a raster's coordinates are NaN
    box = Bbox([[-edge, -edge], [raster.shape[x_axis] - 1 + edge, raster.shape[y_axis] - 1 + edge]])
    vertices = np.column_stack(roi.to_polygon())
    clipped = Path(np.vstack([vertices, vertices[:1]]), closed=True).clip_to_bbox(box).to_polygons()
    along = int(y_axis == raster.ndim - 3)  # the outline's coordinate along the steps
    points = []
    for start, end in pairwise(clipped[0] if clipped else ()):
        if describe.role(raster) != "raster":  # a slit-jaw frame, which has no steps
            points.append(start)
            continue
        low, high = sorted((start[along], end[along]))
        crossings = (np.arange(np.floor(low) + 1, np.ceil(high)) - start[along]) / (end[along] - start[along])
        points += [start, *(start + np.sort(crossings)[:, None] * (end - start))]
    x, y = np.reshape(points, (-1, 2)).T
    pixel = [np.full(len(x), getattr(s, "center", s)) for s in slices]
    pixel[x_axis], pixel[y_axis] = x, y
    lon, lat = describe.lon_lat(raster, pixel)
    placed = np.isfinite(lon) & np.isfinite(lat)  # not at a missing exposure: glue's polygon with a NaN holds nothing
    lon, lat = lon[placed], lat[placed]
    types = list(raster.coords.world_axis_physical_types)
    lon_id, lat_id = (
        raster.world_component_ids[raster.ndim - 1 - types.index(f"custom:pos.helioprojective.{angle}")]
        for angle in ("lon", "lat")
    )
    return RoiSubsetState(lon_id, lat_id, PolygonalROI(lon, lat), pretransform=_within_half_turn)


class _RasterRoiSubsetState(RoiSubsetState):
    """
    A region on a raster map or slit-jaw frame: glue's own on that data and data linked to its pixels, and elsewhere
    ``world``, its outline (`_outline_region`), which glue places without inverting the coordinates at each pixel.
    """

    def __init__(self, xatt, yatt, roi, world):
        super().__init__(xatt, yatt, roi)
        self.world = world
        self._planes = {}  # by dataset, the last plane placed on it (`to_mask`), after what it was placed by

    def to_mask(self, data, view=None):
        if any(is_equivalent_cid(data, self.xatt, cid) for cid in data.pixel_component_ids):
            return super().to_mask(data, view)
        view = (slice(None),) * data.ndim if view is None else view
        types = getattr(data.coords, "world_axis_physical_types", None) or ()
        angles = [i for i, kind in enumerate(types) if kind in HPC]
        if len(angles) != 2 or len(view) != data.ndim or not all(isinstance(s, slice) for s in view):
            return self.world.to_mask(data, view)
        # as glue does for a region of pixels, place one plane along the axes on which longitude and latitude do not
        # depend, such as a raster's wavelength, and spread it along them: a spectrum over every pixel takes seconds
        flat = ~data.coords.axis_correlation_matrix[angles].any(axis=0)[::-1]
        if not flat.any():
            return self.world.to_mask(data, view)
        plane = tuple(slice(0, 1) if f else s for f, s in zip(flat, view))
        # remembered, as glue asks for the same plane for each of a spectrum's chunks of wavelengths, 30 of a long stack,
        # while the angles at its corners stay: a pointing shifted or a link edited moves them, a link gone raises here
        corners = tuple(slice(0, 1) if f else slice(None, None, max(n - 1, 1)) for f, n in zip(flat, data.shape))
        key = str((plane, [np.asarray(data[angle, corners]).tolist() for angle in self.world.attributes]))
        placed = self._planes.get(data.uuid)
        if placed is None or placed[0] != key:
            placed = self._planes[data.uuid] = key, self.world.to_mask(data, plane)
        return np.broadcast_to(placed[1], [len(range(*s.indices(n))) for s, n in zip(view, data.shape)])

    def copy(self):  # glue applies a copy
        return _RasterRoiSubsetState(self.xatt, self.yatt, self.roi, self.world)

    def __gluestate__(self, context):  # glue's RoiSubsetState saver and loader would drop the outline
        return {key: context.id(getattr(self, key)) for key in ("xatt", "yatt", "roi", "world")}

    @classmethod
    def __setgluestate__(cls, rec, context):
        return cls(*(context.object(rec[key]) for key in ("xatt", "yatt", "roi", "world")))


def _new_group(session, collection, **kwargs):
    """A new subset group of ``collection``, leaving the edit subset, which glue-qt makes the new group, as it was."""
    mode = session.edit_subset_mode
    edit, group = mode.edit_subset, collection.new_subset_group(**kwargs)
    mode.edit_subset = edit
    return group


def _put_back(session, collection, group):
    """
    Give ``collection`` back ``group``, a subset group removed from it, with its name, style and subsets, which commands
    and a spectrum's `_Refit` hold; the edit subset stays, as with `_new_group`.
    """
    mode = session.edit_subset_mode
    edit, own = mode.edit_subset, {subset.data: subset for subset in group.subsets}
    group.subsets = [own.get(data) or GroupedSubset(data, group) for data in collection]
    with collection.hub.delay_callbacks():  # as glue's ``new_subset_group``, which makes a group of its own only
        collection._subset_groups.append(group)
        group.register_to_hub(collection.hub)
        for subset in group.subsets:
            subset.data.add_subset(subset)
    mode.edit_subset = edit


class _NewSubset(Command):
    """
    A new subset group, 'Region 1' and on, the edit subset left as it is; undo removes the group, which glue's undo
    leaves emptied, and keeps the edit subset, which glue-qt's removal empties; redo puts it back as it was named and
    styled since.
    """

    kwargs = ["data_collection", "subset_state"]
    label = "new subset"
    group = None

    def do(self, session):
        if self.group is not None:
            _put_back(session, self.data_collection, self.group)
            return
        taken = {group.label for group in self.data_collection.subset_groups}
        label = next(name for name in map("Region {}".format, count(1)) if name not in taken)
        self.group = _new_group(session, self.data_collection, label=label, subset_state=self.subset_state.copy())

    def undo(self, session):
        edit = session.edit_subset_mode.edit_subset
        self.data_collection.remove_subset_group(self.group)
        session.edit_subset_mode.edit_subset = [group for group in edit if group is not self.group]


def _signed(name):
    """Whether the map ``name`` says which way by its sign: a velocity, not its width or error, or a red less blue wing."""
    return ("velocity" in name or "blue" in name) and not any(word in name for word in ("stddev", "fwhm", "error"))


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


class QuicklookImageViewer(ImageViewer):
    """
    The Image viewer of a quicklook and of an analysis's maps (`analysis.view`), whose regions on a raster map or a
    slit-jaw frame reach other data by their outline.

    A region on a raster map selects the raster's pixels inside it, and on other data, such as each slit-jaw frame
    at its own pointing, what lies inside its outline in helioprojective longitude and latitude. One on a slit-jaw
    image selects its pixels inside it in every frame, as glue's own does, and on other data, such as the raster, what
    lies inside its outline at the pointing of the frame it was drawn on. A region on any other panel is glue's own.
    A region on any panel is a new subset, and the edit subset stays; one drawn while a region is picked to edit
    changes that one, in glue's selection mode.

    The panel takes the Pixel tool whenever it becomes the active window, unless it has another mouse mode on, and as
    that mode ends: a click on it moves the point, whatever the edit subset is.
    """

    # its toolbar: four tools, then menus by their names
    MENUS = {
        "solar:coordinate": "Time",
        "solar:analyze": "Analyze",
        "solar:view": "View",
        "solar:modes": "Tools",
        "save": "Save",
    }
    TIPS = {
        "image:point_selection": "Point: click a place to move every panel to it",
        "select:rectangle": "Region: drag a box to select what is inside it",
        "mpl:zoom": "Zoom: drag a box to fill the panel with it",
        "mpl:home": "Home: show the whole image",
    }
    inherit_tools = False
    tools = [*TIPS, *MENUS]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # before the mouse modes' own presses, which glue connects as each is turned on
        self.figure.canvas.mpl_connect("button_press_event", self._edit_point)
        self.figure.canvas.mpl_connect("button_release_event", self._zoomed)
        self.state.add_callback("layers", self._retitle)  # also as a layer's attribute changes

    def initialize_toolbar(self):
        """
        glue-qt's, with the menus named and every other tool of the Image viewer, another plugin's too, in 'Tools', whose
        button stays pressed while one of them is on; but another plugin's menu of actions, which are no tools, keeps its
        own button.
        """
        tools, subtools = get_viewer_tools(ImageViewer)
        others = [tool for tool in tools if tool not in {*self.TIPS, *self.MENUS}]
        menus = [m for m in others if m not in subtools and issubclass(viewer_tool.members[m], DropdownTool)]
        others = sorted((tool for tool in others if tool not in menus), key="window".__eq__)  # its entries last
        entries = [*subtools["solar:modes"], *(each for tool in others for each in subtools.get(tool, [tool]))]
        QuicklookImageViewer.tools = [*self.TIPS, *self.MENUS, *menus]  # glue takes a class's
        QuicklookImageViewer.subtools = {**subtools, "solar:modes": entries}
        super().initialize_toolbar()
        toolbar = self.toolbar
        buttons = {tool: toolbar.widgetForAction(toolbar.actions[tool]) for tool in self.MENUS}
        for tool, name in self.MENUS.items():
            buttons[tool].setText(f"{name}  ")  # room for the arrow, which Qt draws over it
            buttons[tool].setToolButtonStyle(Qt.ToolButtonTextOnly)
        buttons["solar:coordinate"].setToolTip("Play or step the time, go to a time or loop a range")
        buttons["solar:modes"].setToolTip("Every other tool, such as pan, other regions, paths and blinking")
        for tool, tip in self.TIPS.items():  # before the key glue adds to its own
            key = toolbar.actions[tool].toolTip().removeprefix(toolbar.tools[tool].tool_tip)
            toolbar.actions[tool].setToolTip(tip + key)
        time, more = buttons["solar:coordinate"].menu(), buttons["solar:modes"]
        for action in [action for action in time.actions() if action.menu() is not None]:  # 'Point' and 'Blink'
            time.removeAction(action)
            more.menu().addAction(action)
        steps, none = time.actions(), time.addAction("This panel has no slider of time")  # or it would open empty
        none.setEnabled(False)
        time.aboutToShow.connect(lambda: none.setVisible(not any(action.isVisible() for action in steps)))
        more.setCheckable(True)

        def press():
            more.setChecked(getattr(toolbar.active_tool, "tool_id", None) in entries)

        for signal in (toolbar.tool_activated, toolbar.tool_deactivated, more.menu().aboutToHide):
            signal.connect(press)
        toolbar.tool_deactivated.connect(self._point_again)

    @property
    def window_title(self):
        """
        The title of its own, as a quicklook's panel has, else the quantity and dataset shown: on the title bar alone,
        as glue-qt's side panels are as wide as the viewer's name above them, at the cost of the panels.
        """
        layer = next((layer for layer in self.state.layers if layer.layer is self.state.reference_data), None)
        return self.state.title or (f"{layer.attribute.label}: {layer.layer.label}" if layer else super().window_title)

    def _retitle(self, *_):
        self.update_window_title()

    def _point_again(self):
        """Take the Pixel tool back as another mouse mode, or a button such as Home, ends in the active panel."""
        tool, sub = self.toolbar.tools["image:point_selection"], self.parent()
        # its tools are closed, and have no viewer, by the time glue-qt ends the mode of a panel being closed
        if tool.viewer is not None and self.toolbar.active_tool is None and sub.mdiArea().activeSubWindow() is sub:
            self.toolbar.active_tool = tool

    def _zoomed(self, _event):
        """End Zoom once matplotlib has zoomed, which a click without a drag does not, as glue ends its region tools."""
        if getattr(self.toolbar.active_tool, "tool_id", None) == "mpl:zoom":
            before = self.axes.viewLim.bounds
            QTimer.singleShot(
                0, lambda: before == self.axes.viewLim.bounds or setattr(self.toolbar, "active_tool", None)
            )

    def keyPressEvent(self, event):
        """End the mouse mode at Esc, but for Follow/lock and Path diagram, which have their own use of it."""
        tool = self.toolbar.active_tool
        if event.key() == Qt.Key_Escape and not _pixel_tool_on(self) and tool is not self.toolbar.tools["solar:path"]:
            self.toolbar.active_tool = None
        super().keyPressEvent(event)

    def _edit_point(self, event):
        """
        Make the panel's point, or on an analysis's map the one followed, the edit subset as a Pixel click starts,
        whatever it is: a region picked to edit would become the pixel clicked, and with none, as glue-qt leaves when a
        dataset is selected or a region deleted, the click would make a new subset. A point the user deleted comes back,
        empty as after Clear point, for its quicklook to follow alone. A panel of slit-jaw images alone, which have no
        point, has the pixel clicked since, or none: neither a quicklook's point nor a region. Follow/lock calls it with
        none only.
        """
        if not _pixel_tool_on(self):
            return
        coord, mode = coordinator(self.session.data_collection), self.session.edit_subset_mode
        points, groups, panel = coord._owners, coord.data_collection.subset_groups, hasattr(self, "_solar_key")
        tab = self.parent().mdiArea()
        record = getattr(tab, "_solar_quicklook", None)
        if record is not None and record.group is not None and record.group not in groups:
            record.group.subset_state = SubsetState()
            _put_back(self.session, coord.data_collection, record.group)
            coord.own(record.group, [viewer for viewer in _viewers(record.viewers) if viewer in coord._viewers])
            # glue adds it wherever its data are shown: in another quicklook too, and on the light curves of this one
            for viewer in [viewer for tabs in self.session.application.viewers for viewer in tabs]:
                if viewer.parent().mdiArea() is not tab or isinstance(viewer, ScatterViewer):
                    _show(viewer, record.group, False)
            groups = coord.data_collection.subset_groups
        own = [group for group, viewers in points.items() if self in viewers and group in groups]
        clicked = [
            group
            for group in [coord.group, *(mode.edit_subset or ())]
            if group in groups and (not panel if group in points else isinstance(group.subset_state, PixelSubsetState))
        ]
        mode.edit_subset = (own or clicked)[:1]

    def tile_at(self, x, y):
        """
        The tile, not the panel's own, of the DKIST mosaic a pair quicklook's context imager panel draws at pixel
        ``x, y`` of its frame, and glue's Pixel point slices of that tile's pixel there, placed through its own
        coordinates at its frame nearest the frame's time, as `Coordinator.tile_on` places the point; else None.
        """
        state, shown = self.state, self.state.reference_data
        if describe.dkist(shown) != "imager" or _shown(state) != {shown.ndim - 2, shown.ndim - 1}:
            return None
        at, axis = _frame_index(state), describe.time_axis(shown)
        place, when = describe.lon_lat(shown, [*at[:-2], y, x]), describe.times(shown, None)[at[axis]]
        tiles = [layer.state.layer for layer in self.layers if layer.enabled and layer.state.layer in shown._mosaic]
        for tile in (tile for tile in tiles if tile is not shown):
            frame = [0] * tile.ndim
            frame[axis] = int(nearest([when], describe.times(tile, None))[0][0])
            (ny, nx), (column, row) = tile.shape[-2:], describe.frame_pixels(tile, frame, *place)
            if -0.5 <= column < nx - 0.5 and -0.5 <= row < ny - 0.5:  # NaN never is
                slices = [slice(None)] * tile.ndim
                slices[-2:] = (slice(round(float(i)), round(float(i)) + 1) for i in (row, column))
                return tile, slices
        return None

    def set_status(self, message):
        """
        glue-qt's status line, the mouse modes' hints in glue's own, as a narrow panel's frame time clips them, but
        Pixel's, the mode on while no other is.
        """
        tool, bar = getattr(self.toolbar, "active_tool", None), self.session.application.statusBar()
        if tool is None or message != tool.status_tip:
            super().set_status(message)
        elif tool.tool_id != "image:point_selection":
            self._hint = message
            bar.showMessage(message)
            return
        if bar.currentMessage() == vars(self).get("_hint"):  # its mode ended
            bar.clearMessage()

    def _on_resize(self, *args):
        """glue's fit of the limits to the axes' new shape, which keeps their area, so can crop what `zoom_to` shows."""
        zoom, state = vars(self).get("_solar_zoom"), self.state
        kept = zoom and zoom[1] == (state.x_min, state.x_max, state.y_min, state.y_max)  # not panned or zoomed
        super()._on_resize(*args)
        if kept:
            zoom_to(self, *zoom[0])

    def set_focus(self, state):  # glue-qt's call once it has turned the last active viewer's mouse mode off
        super().set_focus(state)
        if state and self.toolbar.active_tool is None:
            button = self.toolbar.widgetForAction(self.toolbar.actions["image:point_selection"])
            if not (QApplication.mouseButtons() and button.underMouse()):  # a press on it that toggles it on itself
                self.toolbar.active_tool = "image:point_selection"

    def apply_subset_state(self, subset_state, override_mode=None):
        session, edit = self.session, self.session.edit_subset_mode.edit_subset
        # with none, glue would edit the new one next, and a pixel clicked is the point of slit-jaw images alone
        if not edit or any(isinstance(group.subset_state, PixelSubsetState) for group in edit):
            session.command_stack.do(_NewSubset(data_collection=session.data_collection, subset_state=subset_state))
        else:
            super().apply_subset_state(subset_state, override_mode=override_mode)

    def apply_roi(self, roi, override_mode=None):
        state = self.state
        data = state.reference_data
        on_map = describe.role(data) == "raster" and _shown(state) == {data.ndim - 3, data.ndim - 2}
        on_frame = describe.image_cube(data) and _sji_frame(state) is not None and describe.placeable(data)
        if not (on_map or on_frame):
            return super().apply_roi(roi, override_mode=override_mode)
        self.redraw()  # as glue's own does, which clears the drawn region
        world = _outline_region(data, roi, state.x_att.axis, state.y_att.axis, state.slices)
        region = _RasterRoiSubsetState(state.x_att, state.y_att, roi, world)
        self.apply_subset_state(region, override_mode=override_mode)

    def __gluestate__(self, context):
        """glue's record of the panel; its quicklook's first Image panel's holds the quicklook's recipe (`_recipe`)."""
        rec, tab = super().__gluestate__(context), self.parent().mdiArea()
        if not hasattr(tab, "_solar_quicklook"):  # opened by a script outside a quicklook: saved as a plain viewer
            return rec
        # none once its data are removed, until glue-qt deletes the closed panels (`glue_patches.application_gluestate`)
        panels = _viewers(tab._solar_quicklook.viewers)
        first = next((p for p in panels if isinstance(p, ImageViewer) and not p._closed), None)
        return {**rec, "quicklook": _recipe(self.session.application, tab, context)} if self is first else rec

    @classmethod
    def __setgluestate__(cls, rec, context):
        """An analysis's map as it was, its other maps to open readable: a quicklook's panels come of its recipe."""
        viewer = super().__setgluestate__(rec, context)
        for layer in viewer.state.layers:
            if layer.layer is viewer.state.reference_data:
                readable(layer, seen=[layer.attribute])
        return viewer


def _line_core(raster):
    """The wavelength pixel of ``raster`` nearest its window's TWAVE, or mid-window; never 0, a window edge."""
    wave, _ = describe.wavelengths(raster)
    _, twave = describe.window(raster)
    return int(np.nanargmin(np.abs(wave - twave))) if twave is not None else len(wave) // 2


def _pick_raster(rasters, window):
    """The raster to show: of the browser's window, else Mg II k, else the first; a stack before a scan."""
    windows = {data: describe.window(data)[0] for data in rasters}
    for name in (window, describe.DEFAULT_WINDOW, windows[rasters[0]]):
        chosen = [data for data in rasters if name is not None and windows[data] == name]
        if chosen:
            return next((data for data in chosen if data.ndim == 4), chosen[0])
    return rasters[0]


def _pick_windows(rasters, window, main=None):
    """
    The raster to show (`_pick_raster`) of ``window``, a window name or a list of them, ``main`` if among them, and of
    each other window of the list a dataset of the same file or stack (`describe.same_file`), in the order of
    ``rasters``.
    """
    names = [window] if isinstance(window, str) else list(window or ())
    named = [data for data in rasters if describe.window(data)[0] in names]
    raster = _pick_raster(named or rasters, main)
    others = {}
    for data in named:
        name = describe.window(data)[0]
        if name != describe.window(raster)[0] and describe.same_file(data, raster):
            others.setdefault(name, data)
    return raster, list(others.values())


def _link_windows(collection, raster, others):
    """
    Link the scan, step or exposure, and slit pixels of each of ``others`` to those of ``raster``, a window of the
    same file, with `~glue.core.link_helpers.LinkSame`, skipping pairs already linked.
    """
    linked = {frozenset((link.get_to_id(), *link.get_from_ids())) for link in collection.links}
    pairs = [(raster.pixel_component_ids[axis], data.pixel_component_ids[axis])
             for data in others for axis in range(raster.ndim - 1)]
    links = [LinkSame(*pair) for pair in pairs if frozenset(pair) not in linked]
    if links:  # glue rediscovers every dataset's links on each add_link, even an empty one
        collection.add_link(links)


def _sji_title(data):
    """'SJI 1400', or 'SJI 2796 (deconvolved)'."""
    title = str(data.meta.get("TDESC1") or data.label).replace("_", " ")
    return f"{title} (deconvolved)" if " deconvolved" in data.label else title


def _first_frame(sji, raster):
    """The slit-jaw frame nearest the raster's first exposure: a late scan's can be hours after the first frame."""
    start = np.sort(describe.times(raster, 0))[:1]  # a negative-step raster's times descend, and NaT sorts last
    [frame], _ = nearest(start, describe.times(sji, None))
    return int(frame)


def _footprint_limits(viewer, raster):
    """Zoom a slit-jaw viewer to the raster's field of view in its `_first_frame`, with a margin."""
    shape = raster.shape
    step_axis = raster.ndim - 3
    corners = []
    for step in (0, shape[step_axis] - 1):
        for slit in (0, shape[step_axis + 1] - 1):
            pixel = [0] * raster.ndim
            pixel[step_axis], pixel[step_axis + 1] = step, slit
            corners.append(describe.lon_lat(raster, pixel))
    lon, lat = (np.array([corner[i] for corner in corners], dtype=float) for i in (0, 1))
    sji = viewer.state.reference_data
    x, y = describe.frame_pixels(sji, [_first_frame(sji, raster), 0, 0], lon, lat)
    if not (np.isfinite(x).all() and np.isfinite(y).all()):
        return
    zoom_to(viewer, x, y, max(10.0, 0.1 * max(np.ptp(x), np.ptp(y))))


def _whole_image(viewer):
    """Zoom an Image viewer to the whole of its frames."""
    rows, columns = viewer.state.reference_data.shape[-2:]
    zoom_to(viewer, np.array([0, columns - 1]), np.array([0, rows - 1]), 0.5)


def _tiles_limits(viewer):
    """Zoom the Image viewer of a DKIST mosaic's tile to every tile it shows, at their first frames."""
    shown = viewer.state.reference_data
    tiles = [layer.layer for layer in viewer.state.layers if layer.layer in shown._mosaic]
    if len(tiles) < 2:
        return
    xy = []
    for tile in tiles:
        (ny, nx), lead = tile.shape[-2:], [0] * (tile.ndim - 2)
        corners = np.transpose([[*lead, y, x] for y in (-0.5, ny - 0.5) for x in (-0.5, nx - 0.5)])
        xy.append(describe.frame_pixels(shown, [0] * shown.ndim, *describe.lon_lat(tile, corners)))
    zoom_to(viewer, *np.concatenate(xy, axis=1), 0)


def zoom_to(viewer, x, y, margin):
    """
    Zoom an Image viewer to pixel positions ``x`` and ``y`` with ``margin``, at the axes' aspect, so that glue's equal
    aspect keeps the limits, and again at each resize until they move (`QuicklookImageViewer._on_resize`).
    """
    box = viewer.axes.get_window_extent()
    ratio = box.height / box.width if box.width else 1.0
    width, height = np.ptp(x) + 2 * margin, np.ptp(y) + 2 * margin
    if height > width * ratio:  # so the rows span the view exactly, not a rounding short of it
        width = height / ratio
    else:
        height = width * ratio
    x_mid, y_mid = (x.min() + x.max()) / 2, (y.min() + y.max()) / 2
    state = viewer.state
    with delay_callback(state, "x_min", "x_max", "y_min", "y_max"):
        state.x_min, state.x_max = x_mid - width / 2, x_mid + width / 2
        state.y_min, state.y_max = y_mid - height / 2, y_mid + height / 2
    viewer._solar_zoom = (x, y, margin), (state.x_min, state.x_max, state.y_min, state.y_max)


def _pick_sjis(sjis):
    """One slit-jaw cube per channel, the plain one before the deconvolved, and the ones left out."""
    chosen = {}
    for data in sorted(sjis, key=lambda data: " deconvolved" in data.label):
        chosen.setdefault(str(data.meta.get("TDESC1")), data)
    shown = list(chosen.values())
    return shown, [data for data in sjis if data not in shown]


def _image(app, cls, data, x, y, slices, title, aspect):
    # a turn of the event loop before each viewer, user input aside, so that glue keeps drawing as the quicklook opens
    QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
    viewer = app.new_data_viewer(cls, data=data)
    state = viewer.state
    pixel = data.pixel_component_ids
    state.x_att = pixel[x]  # x before y: glue swaps the other axis when both would match
    state.y_att = pixel[y]
    state.slices = tuple(slices)
    state.aspect = aspect
    state.reset_limits()  # glue pads the limits of a new viewer
    state.title = title
    state.show_axes = False  # as 'Hide axes' does, so no draw places ticks; 'Hide axes' on any panel shows them
    state.layers[0].stretch = band_stretch(data)
    state.layers[0].percentile = PERCENTILE
    return viewer


def band_stretch(data):
    """
    The default stretch of the band of ``data``, a raster window or a slit-jaw image: log in the FUV, sqrt about
    Mg II k and h, linear for the other NUV windows and slit-jaw 2832, and for anything else.
    """
    twave = (
        describe.window(data)[1]
        if describe.role(data) == "raster"
        else data.meta.get("TWAVE1")
        if describe.role(data) == "sji"
        else None
    )
    if twave is None:
        return "linear"
    return "log" if float(twave) < 2000 else "sqrt" if abs(float(twave) - 2800) <= 10 else "linear"


class _Panel(NamedTuple):
    """
    A row of a quicklook's panel table (`_fill`): an Image panel showing array axes ``x`` and ``y`` at ``at``;
    without ``x`` a spectrum (`_profile`), or with ``cut``, ``(label, axis, at, band, x_att)``, a `_Cut` Profile;
    ``window`` names another raster window's panel.
    """

    role: str
    data: Data
    title: str
    x: int = None
    y: int = None
    at: tuple = None
    aspect: str = None
    window: str = None
    cut: tuple = None


class _Quicklook(NamedTuple):
    """
    A quicklook's record, its tab's ``_solar_quicklook`` (`_fill`): the ``datasets``, ``window`` and ``main`` it was
    opened with (`_recipe`), its ``viewers`` as `quicklook` returns them, and its point ``group``, None without a point.
    """

    datasets: list
    window: object
    main: str
    viewers: dict
    group: object


def _raster_panels(raster, window, roles=("map", "spectrogram", "wavelength"), other=False):
    """
    The map, spectrogram and wavelength panels (`_Panel`), or those of ``roles``, of another
    window with ``other``, and the point at the map center.
    """
    _, spectral = describe.wavelengths(raster)
    wl0 = _line_core(raster)
    shape = raster.shape
    if raster.ndim == 4:  # scan, step, slit, wavelength
        point = (0, shape[1] // 2, shape[2] // 2, wl0)
        axes = {"map": (1, 2), "spectrogram": (3, 2), "wavelength": (3, 0)}
        names = {"map": "map", "spectrogram": "spectrogram", "wavelength": "λ–scan"}
    else:  # step or exposure, slit, wavelength
        point = (shape[0] // 2, shape[1] // 2, wl0)
        axes = {"map": (0, 1), "spectrogram": (2, 1), "wavelength": (2, 0)}
        if describe.is_sit_and_stare(raster):
            names = {"map": "slit vs time", "spectrogram": "spectrogram", "wavelength": "λ–time"}
        else:
            names = {"map": "map", "spectrogram": "spectrogram", "wavelength": "λ–step"}
    panels = [
        _Panel(role, raster, f"{window} {names[role]}", x, y, point, "auto", window if other else None)
        for role, (x, y) in axes.items()
        if role in roles
    ]
    slices = [slice(i, i + 1) for i in point]
    slices[spectral] = slice(None)
    return panels, PixelSubsetState(raster, slices)


@layer_artist_maker("IRIS: Profiles without a large cube's own")
def hidden_cube_profile(viewer, data):
    """
    Add a quicklook spectrum panel's raster, and a non-IRIS cube of ``large_data_size`` or more, hidden, so glue never
    profiles the whole cube on the main thread (30 s and 11 GB on SST obs 492; #95, #233); the viewer fits its range
    to its first subset profile instead.
    """
    if getattr(viewer, "_solar_hidden", None) is not data:
        large = isinstance(viewer, ProfileViewer) and isinstance(data, Data) and viewer.large_data_size is not None
        if not large or data.size < viewer.large_data_size or describe.role(data) in describe.IRIS_ROLES:
            return None
        # the application's, which glue-qt's toolbar does not clear on a change of tool, as it does the viewer's
        (viewer.session.application or viewer).statusBar().showMessage(
            f"{data.label} is hidden, as its own profile reads all {data.size:.3g} values: tick it in the layer list to"
            " show it."
        )
        viewer._solar_fit = _FitOnceComputed(viewer, data, fit=lambda viewer: viewer.state.reset_limits())
    state = ProfileLayerState(layer=data, viewer_state=viewer.state, visible=False)
    state._solar_own = True  # hidden by glue-solar: 'Save profiles as ECSV…' does not name it
    return viewer.get_data_layer_artist(data, state)


def _add_hidden(viewer, data):
    """
    Add ``data`` to a quicklook's Profile panel hidden (`hidden_cube_profile`) and unasked, and return whether it was
    added: glue asks 'Add large data set?' above 1e8 elements, defaulting to Cancel. For this call only, so a cube the
    user adds later is asked about, and hidden if large, as in any Profile viewer.
    """
    viewer.large_data_size = None
    viewer._solar_hidden = data
    added = viewer.add_data(data)
    viewer._solar_hidden = None
    del viewer.large_data_size  # the class's again
    return added


def _profile(app, raster, title):
    """
    A Profile of the point's mean spectrum, with the raster itself hidden and no large-data prompt, and a status-bar note
    if it could not add the raster, else None.
    """
    QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)  # as before each Image viewer
    viewer = app.new_data_viewer(ProfileViewer)
    viewer.state.title = title
    viewer.state.function = "mean"
    if not _add_hidden(viewer, raster):  # only the point's spectrum shows, not the whole cube's
        return viewer, f"The spectrum panel could not add {raster.label}."
    viewer.state.x_att = raster.world_component_ids[describe.wavelengths(raster)[1]]
    viewer.axes.axhline(0, color="0.5", lw=0.8, zorder=0)
    return viewer, None


def quicklook(app, datasets, window=None, main=None):
    """
    Open the IRIS quicklook of one observation in a new tab.

    A lone SST cube in ``datasets``, or other cube of one wavelength axis and two spatial axes, opens that cube's
    quicklook instead. The pixels of each other window named in ``window`` are linked to the main window's, wavelength
    aside, with `~glue.core.link_helpers.LinkSame`. Clicks and keys wait until it is open. See
    :ref:`Quicklook <glue_solar_users_guide_iris_quicklook>` for the panels.

    Parameters
    ----------
    app : `~glue_qt.app.GlueApplication`
    datasets : list of `~glue.core.data.Data`
        IRIS datasets of one observation, or one cube. Those not yet in the data collection are added, and IRIS data
        linked.
    window : str or list of str, optional
        The spectral window to show, by its ``TDESC`` name. By default Mg II k 2796, else the first.
        Of several, ``main`` if named, else Mg II k 2796 if named, else the first, and the others of
        the same raster file or stack beside it.
    main : str, optional
        The main window, among ``window``: the one the map, spectrogram and wavelength panels show.

    Returns
    -------
    dict
        The viewers: ``map``, ``spectrogram``, ``wavelength``, ``spectrum`` (absent without a raster),
        ``sji``, a list, and ``windows``, a list of each other window's ``spectrum`` and any ``wavelength``, joined as
        the Panels list makes them; of a cube, ``map``, ``wing`` (SST only), ``slit``, ``imager`` (a DKIST context
        imager), ``wavelength`` and ``curve`` (with a time axis), ``spectra``, a list, and ``rows``, the panels by row.

    Raises
    ------
    ValueError
        For an observation with neither a raster nor a slit-jaw image, nor a single cube.
    """
    rasters = [data for data in datasets if describe.role(data) == "raster"]
    shown = rasters or [data for data in datasets if describe.role(data) == "sji"]
    cubes = [
        data
        for data in datasets
        if describe.role(data) == "sst" or (describe.role(data) is None and describe.cube_axes(data))
    ]
    if not shown and len(cubes) > 1:
        raise ValueError("A quicklook shows one cube: open one for each.")
    if not shown and not cubes:
        raise ValueError(f"{datasets[0].label} has no raster or slit-jaw image for a quicklook")
    key = observation_key(shown[0]) if shown else None
    if shown:
        name = f"IRIS {key[0]}" if key else "IRIS"
    else:
        name = f"SST {_sst_line(cubes[0])}" if describe.role(cubes[0]) == "sst" else cubes[0].label.replace("&", "and")
    with busy(app, f"Opening the quicklook of {name}…"):
        collection = app.data_collection
        new = [data for data in datasets if data not in collection]
        if new:  # one link update for all, where each append runs one
            collection.extend(new)
        note = keep_hpc_linked(collection)
        app.new_tab()
        app.tab_names = [*app.tab_names[:-1], name]
        viewers = _fill(app, app.current_tab, datasets if shown else cubes, window, main)
        if rasters and key in coordinator(collection).masters:
            # a slit-jaw image stepped in another tab grayed this scan
            coordinator(collection).lead(viewers["map"].state.reference_data)
    add_note(app, note)
    return viewers


def add_note(app, note):
    """Say ``note`` in glue's status bar too, after what it says already."""
    app.statusBar().showMessage(f"{app.statusBar().currentMessage()} {note}".strip())


def _iris_table(app, datasets, window, main):
    """
    The panel table (`_fill`) of IRIS ``datasets``: the main window's panels and spectrum, each other window's
    wavelength panel (if timed) and spectrum, linked (`_link_windows`), and a panel per slit-jaw channel.
    """
    rasters = [data for data in datasets if describe.role(data) == "raster"]
    sjis, offered = _pick_sjis([data for data in datasets if describe.role(data) == "sji"])
    panels, point = [], None
    if rasters:
        raster, others = _pick_windows(rasters, window, main)
        _link_windows(app.data_collection, raster, others)
        name = describe.window(raster)[0] or raster.label
        panels, point = _raster_panels(raster, name)
        panels.append(_Panel("spectrum", raster, f"{name} spectrum"))
        for other in others:
            name = describe.window(other)[0]
            # a scanning raster's steps are places, not times: no λ–t panel
            roles = ("wavelength",) if describe.time_axis(other) is not None else ()
            panels += _raster_panels(other, name, roles, other=True)[0]
            panels.append(_Panel("spectrum", other, f"{name} spectrum", window=name))
    for sji in sjis:
        at = (_first_frame(sji, raster) if rasters else 0, 0, 0)
        panels.append(_Panel("sji", sji, _sji_title(sji), sji.ndim - 1, sji.ndim - 2, at, "equal"))
    labels = {}
    # the observation's AIA cutouts and SOT cubes: a panel each as a slit-jaw image's, made once ticked
    for cube in [data for data in datasets if describe.role(data) == "aia" and describe.placeable(data)]:
        kind = str(cube.meta["INSTRUME"])[:3]  # AIA or SOT
        name = f"{kind} {_sji_title(cube)}"
        if kind == "SOT":  # as the labels of its band's cubes, which can hold some hours each
            name += f" from {np.datetime_as_string(describe.times(cube, None)[0], 'm')[11:]}"
        name = name if name not in labels else f"{name} ({sum(each.startswith(name) for each in labels) + 1})"
        labels[name] = kind
        panels.append(_Panel("sji", cube, name, cube.ndim - 1, cube.ndim - 2, (0,) * cube.ndim, "equal", name))
    return {
        "panels": panels,
        "point": point,
        "labels": labels,
        "viewers": {"sji": [], "windows": []},
        "notes": [f"{data.label} is loaded too: drag it onto a slit-jaw viewer to see it." for data in offered],
    }


def _sst_line(cube):
    """
    The line an SST cube shows, as its header names it, such as 'Ca II 8542', else its prefilter or label; an '&' as
    'and', which Qt's tab and window titles would take for a shortcut: 'Ca II H and K'.
    """
    return str(cube.meta.get("WAVEBAND") or cube.meta.get("FILTER1") or cube.label).replace("&", "and")


def _cube_table(app, cube):
    """
    The panel table (`_fill`) of a cube's quicklook: ``map``, ``wing`` (SST only) and ``slit``; the
    ``spectra`` of the point's Stokes parameters; for a time axis ``wavelength`` and ``curve``; laid out in ``rows``.
    The spectra and curve are `_Cut` groups following the point, so no panel profiles the whole cube. A DKIST
    spectrograph's ``imager``, its context imager loaded (`_context_imager`), shows its frame, a mosaic's every tile,
    with the raster's slit and point, as IRIS's slit-jaw images. ``limits`` is the Stokes axis of an SST cube or
    a full-Stokes DKIST dataset, whose Q, U and V take their noise level's limits (`_stokes_limits`), else None.
    """
    sst, aspect = describe.role(cube) == "sst", "equal"
    if sst:  # scan, Stokes, wavelength, y and x, or a cube of intensities' scan, wavelength, y and x
        w = cube.ndim - 3
        t, s, y, x = 0, 1 if w == 2 else None, w + 1, w + 2
        name, core = _sst_line(cube), cube.coords.core
    else:
        t, s, w, y, x = describe.cube_axes(cube)
        name, core = cube.label.replace("&", "and"), cube.shape[w] // 2
        if x in axes_of(cube, "time") or cube.shape[x] == 1:
            # a slit raster's, as IRIS's maps: AIOMGG's steps are 16 slit pixels wide, and a sit-and-stare's one a sliver
            aspect = "auto"
        if t is not None and cube.shape[t] == 1:  # a SPICE raster's, whose steps have the times: no light curve
            t = None
    start = [0] * cube.ndim
    start[w], start[y], start[x] = core, cube.shape[y] // 2, cube.shape[x] // 2
    if t is not None:
        start[t] = coordinator(app.data_collection).following(cube) or 0
    panels = [_Panel("map", cube, f"{name} map", x, y, tuple(start), aspect)]
    if sst:
        wing = (*start[:w], 0, *start[w + 1 :])
        panels.append(_Panel("wing", cube, f"{name} second map", x, y, wing, "equal"))
    panels.append(_Panel("slit", cube, f"{name} virtual slit", w, y, tuple(start), "auto"))
    imager = None if sst else _context_imager(cube, app.data_collection)
    if imager is not None:  # at its frame nearest the map's step, named as its dataset, a mosaic's without its tile
        coordinator(app.data_collection)  # which gives the pair the time key `describe.times` takes their axes by
        [frame], _ = nearest(
            [describe.times(cube, None)[start[describe.time_axis(cube)]]], describe.times(imager, None)
        )
        at = [0] * imager.ndim
        at[describe.time_axis(imager)] = int(frame)
        title = imager.label.rsplit(" (", 1)[0] if len(imager._mosaic) > 1 else imager.label
        panels.append(_Panel("imager", imager, title, imager.ndim - 1, imager.ndim - 2, tuple(at), "equal"))
    if t is not None:
        panels.append(_Panel("wavelength", cube, f"{name} λ–time", w, t, tuple(start), "auto"))
    spectra = [("spectrum", None)]
    if s is not None:
        spectra = [(f"Stokes {stokes}", {s: k}) for k, stokes in enumerate(describe.stokes(cube)[0])]
    for label, at in spectra:
        cut = (f"{name} {label} at the point", w, at, None, cube.world_component_ids[w])
        panels.append(_Panel("spectra", cube, f"{name} {label}", cut=cut))
    if t is not None:
        curve = (f"{name} light curve", t, None, "map", cube.world_component_ids[t])  # its time, not index
        panels.append(_Panel("curve", cube, f"{name} light curve", cut=curve))
    slices = [slice(i, i + 1) for i in start]
    slices[w] = slice(None)  # a pixel at every wavelength
    return {
        "panels": panels,
        "point": PixelSubsetState(cube, slices),
        "viewers": {"spectra": []},
        "rows": (("map", "wing", "slit", "imager"), ("spectra",), ("wavelength", "curve")),  # maps on top
        "limits": s if s is not None and (sst or isinstance(cube, DKISTData) and cube.shape[s] == 4) else None,
    }


def _fill(app, tab, datasets, window=None, main=None, group=None, shown=()):
    """
    Open the panels of the panel table of ``datasets`` (`_iris_table`, or a cube's `_cube_table`) in ``tab`` and
    return their viewers (`quicklook`); with a point, its group (``group`` or a new 'Point'), the cut Profiles, the
    Point window and the lines (`_SpectralLines`); the Panels list; then lay them out (`_arrange`). Other windows'
    panels, those of ``shown`` aside, wait until ticked in the Panels list, as each viewer takes 0.34 s to open.
    """
    iris = any(describe.role(data) in ("raster", "sji") for data in datasets)
    table = _iris_table(app, datasets, window, main) if iris else _cube_table(app, datasets[0])
    collection = app.data_collection
    coord = coordinator(collection)  # before the point, so it follows it
    viewers, windows, made, notes = table["viewers"], {}, [], []
    if not hasattr(tab, "_solar_toolbar"):  # not `_switch`'s, which fills it again
        _Toolbar(tab)

    def add(panel, viewer):
        # what `_reopen` finds it by: its role, its dataset and its place among the panels of both, as each Stokes
        # parameter's spectrum. Not its title, which glue-qt's 'Change viewer title' changes, nor its row's, made from
        # the dataset's label, which the user can change too
        nth = sum(row.role == panel.role and row.data is panel.data for row, _ in made)
        viewer._solar_key = panel.role, panel.data, nth
        viewer._solar_window = panel.window  # for `_recipe`
        made.append((panel, viewer))
        _dress(viewer)
        if panel.window is not None and panel.window not in windows:
            windows[panel.window] = {}
            viewers["windows"].append(windows[panel.window])
        into = viewers if panel.window is None else windows[panel.window]
        if isinstance(into.get(panel.role), list):
            into[panel.role].append(viewer)
        else:
            into[panel.role] = viewer

    def make(panel):
        if panel.x is None:
            viewer, note = _profile(app, panel.data, panel.title)
            notes.append(note)
            if panel.window is not None:
                viewer.toolbar.tools["solar:main_window"].enabled = True  # 'Show this window's panels'
        else:
            viewer = _image(
                app, QuicklookImageViewer, panel.data, panel.x, panel.y, panel.at, panel.title, panel.aspect
            )
            if panel.role == "imager":  # a mosaic's other tiles, as glue draws them linked
                for tile in [tile for tile in panel.data._mosaic if tile is not panel.data and tile in collection]:
                    viewer.add_data(tile)
                for layer in viewer.state.layers[1:]:
                    if isinstance(layer.layer, Subset):
                        # a session's hidden until `_reopen` shows those saved shown: its point and cuts, removed after,
                        # were drawn first, 0.2 s each a tile through the WCS links
                        layer.visible = group is None
                    else:
                        layer.stretch, layer.percentile = viewer.state.layers[0].stretch, PERCENTILE
            if table.get("limits") is not None and panel.data is datasets[0]:  # not a context imager's
                layer = viewer.state.layers[0]
                limits = partial(_stokes_limits, layer, wing=panel.role == "wing", axis=table["limits"])
                viewer.state.add_callback("slices", limits)
                layer.add_callback("stretch_global", lambda *_: limits(viewer.state.slices))
        add(panel, viewer)
        return viewer

    def open_window(name):
        """Make the panels of window ``name`` with the point, the spectrum's fit and the lines; by their rows."""
        state, new = getattr(group, "subset_state", None), {}
        for row in [panel for panel in table["panels"] if panel.window == name]:
            at = row.at
            if (
                at is not None
                and isinstance(state, PixelSubsetState)
                and describe.same_file(state.reference_data, row.data)
            ):
                # at the point, which its sliders would move otherwise (`Coordinator._move_point`)
                at = tuple(index if s.start is None else s.start for s, index in zip(state.slices, at))
            new[row] = make(row._replace(at=at))
            if row.role == "sji":  # an AIA or SOT cube's: its whole image, once `_arrange` gives the panel its size too
                _whole_image(new[row])
        images = [viewer for row, viewer in new.items() if row.x is not None]
        if group is not None:  # a slit-jaw-only quicklook has no point
            coord.own(group, images)
            # among the new panels only: those open keep the regions the user drew since
            own = [viewer for panel, viewer in made if describe.same_file(panel.data, point.reference_data)]
            _show_point(app, group, own, new.values())
        spectrum = next((viewer for row, viewer in new.items() if row.x is None), None)  # none of an AIA or SOT cube
        if spectrum is not None:
            _fit_spectrum(spectrum, group)
            if images:
                _SpectralLines(coord, group, images, [spectrum], tab)
        return new

    kept = coord.point  # another tab's, which the new panels' sliders would move otherwise (`Coordinator._move_point`)
    for panel in table["panels"]:
        if panel.cut is None and panel.window is None:  # cuts once the point is there
            at = panel.at
            if at is not None and kept is not None and describe.same_file(kept.reference_data, panel.data):
                # at that point on the axes not shown, as `open_window` opens a window's
                at = tuple(
                    index if s.start is None or axis in (panel.x, panel.y) else s.start
                    for axis, (s, index) in enumerate(zip(kept.slices, at))
                )
            make(panel._replace(at=at))
    if "wing" in viewers:
        viewers["wing"]._solar_wing = True  # its wavelength stays (`_wing`)
        # per frame, as glue's whole cube's limits, mostly the line's, washed the far brighter wing out
        viewers["wing"].state.layers[0].stretch_global = False
    QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)  # and after the last (see _image)
    point = table["point"]
    if point is not None:
        new, followed = group not in collection.subset_groups, coord.point  # None, or deleted by the user
        if new:
            linked, coord.link_points = coord.link_points, False  # opening a tab moves no other point
            try:
                group = collection.new_subset_group(label="Point", subset_state=point)
            finally:
                coord.link_points = linked
        coord.own(group, [viewer for panel, viewer in made if panel.x is not None])
        if new and followed is not None:
            coord._link_points(followed, [group])  # it starts at the followed point's place, if on its cube
        _edit_in_tab(app, group)
        _show_point(
            app, group, [viewer for panel, viewer in made if describe.same_file(panel.data, point.reference_data)]
        )
        for spectrum in [viewer for panel, viewer in made if panel.x is None]:
            _fit_spectrum(spectrum, group)
        for panel in [panel for panel in table["panels"] if panel.cut is not None]:
            label, axis, at, band, x_att = panel.cut
            cut = partial(_Cut, point=group, band=viewers.get(band), axis=axis, data=panel.data, at=at)
            add(panel, _cut_profile(app, label, cut, x_att, panel.title))
        if table.get("limits") is not None:  # Q, U and V spectra at least the maps' range, their noise shaded
            for stokes, spectrum in enumerate(viewers["spectra"][1:], 1):
                noise = datasets[0]._noise[stokes]
                spectrum.axes.axhspan(-noise, noise, color="0.9", zorder=0, gid="solar:noise")
                spectrum._solar_limit = _stokes_limit(datasets[0], stokes)
                _fit(spectrum)
        if "rows" in table:
            rows = ([viewer for panel, viewer in made if panel.role in row] for row in table["rows"])
            viewers["rows"] = [row for row in rows if row]
        mains = [viewer for panel, viewer in made if panel.window is None and panel.x is not None]
        _add_window(tab, _PointWindow(coord, group, point.reference_data, mains), "Point")  # filled by `_arrange`
        panels = [(panel, viewer) for panel, viewer in made if panel.window is None]
        images = [viewer for panel, viewer in panels if panel.x is not None and describe.spectral_axes(panel.data)]
        if images:
            _SpectralLines(coord, group, images, [viewer for panel, viewer in panels if panel.x is None], tab)
    entries = _viewers({**viewers, "windows": []})  # each main panel and each slit-jaw image, with no point too
    labelled = {}  # the AIA cutouts under one label and the SOT cubes under another
    for name in dict.fromkeys(panel.window for panel in table["panels"] if panel.window is not None):
        rows = [panel for panel in table["panels"] if panel.window == name]
        label = table.get("labels", {}).get(name, name)
        labelled.setdefault(label, []).extend(open_window(name).values() if name in shown else rows)
    entries.extend(labelled.items())
    sub = _add_window(tab, _Panels(entries, group, collection, partial(_arrange, tab, viewers), open_window), "Panels")
    # a click on a box leaves the panel active, with its tool: glue-qt resets both for the window Qt focuses
    for widget in (sub, sub.widget(), sub.widget().viewport()):
        widget.setFocusPolicy(Qt.NoFocus)
    if "notes" in table:
        app.statusBar().showMessage(" ".join(note for note in notes + table["notes"] if note))
    # first, as glue-qt then fills its side panels for the map or slit-jaw image, which can widen them
    first = viewers["map"] if point is not None else viewers["sji"][0]
    tab.setActiveSubWindow(first.parent())
    first.toolbar.active_tool = "image:point_selection"
    for _ in range(2):  # let the tab take its final size, glue-qt's side panels theirs for the map in the second turn
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
    _arrange(tab, viewers)
    if "sji" in viewers or "wing" in viewers or "imager" in viewers:  # an IRIS, SST or DKIST pair's quicklook
        # and the panels theirs, before the slit-jaw or map limits take the axes' aspect
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
        for viewer in viewers.get("sji", ()):
            if point is not None and describe.placeable(viewer.state.reference_data):
                _footprint_limits(viewer, point.reference_data)
            else:  # glue's limits, which keep their area as `_arrange` narrows the panel, cut the frame's sides
                _whole_image(viewer)
        if "wing" in viewers and (field := datasets[0]._field):
            for viewer in (viewers["map"], viewers["wing"]):  # the field, not a mosaic's frame
                zoom_to(viewer, *np.array(field[::-1], dtype=float), 0.5)
        if "imager" in viewers:
            _tiles_limits(viewers["imager"])
    if not hasattr(tab, "_solar_quicklook"):  # not `_switch`'s, which fills it again
        _TabWatch(app, tab)
    tab._solar_quicklook = _Quicklook(datasets, window, main, viewers, group)
    return viewers


class _TabWatch(QObject, HubListener):
    """
    A quicklook's ``tab``, which keeps this: once its datasets are all removed it closes, and the quicklook ends (`_end`),
    also in a tab that stays for a viewer left in it, or it would keep the datasets; until then a removed dataset's rows
    of its Panels list turn gray.
    """

    def __init__(self, app, tab):
        super().__init__(tab)
        self.app, self.tab, self._closed = app, tab, 0  # how many of its panels are closed
        tab.installEventFilter(self)
        app.data_collection.hub.subscribe(self, DataCollectionDeleteMessage, handler=self._removed)

    def _removed(self, message):
        QTimer.singleShot(0, self._left)  # once glue closed the viewers left empty

    def _left(self):
        app, index = self.app, self.app.tab_widget.indexOf(self.tab)
        if index < 0 or not hasattr(self.tab, "_solar_quicklook"):  # gone since
            return
        if any(data in app.data_collection for data in self.tab._solar_quicklook.datasets):
            for panels in self.tab.findChildren(_Panels):
                panels.apply()
            closed = sum(viewer._closed for viewer in _viewers(self.tab._solar_quicklook.viewers))
            if closed != self._closed:  # into their room; else the panels stay as the user placed them
                self._closed = closed
                _arrange_soon(self.tab)
        elif all(viewer._closed for viewer in app.viewers[index]):
            if app.tab_count == 1:
                app.new_tab()  # as glue closes no last tab
            app.close_tab(index, warn=False)
        else:
            self._end()

    def eventFilter(self, tab, event):
        # by glue's ``close_tab``: Qt frees the tab, its ``destroyed``, only later
        if event.type() == QEvent.Type.Close and hasattr(tab, "_solar_quicklook"):
            self._end()
        return False

    def _end(self):
        """Take the quicklook off its tab: its windows, its lines and its record, and its point and its cuts."""
        collection, mode = self.app.data_collection, self.app.session.edit_subset_mode
        collection.hub.unsubscribe_all(self)
        point, edit = self.tab._solar_quicklook.group, mode.edit_subset or []
        _clear(self.tab)
        self.tab._solar_toolbar.end()
        del self.tab._solar_quicklook
        cuts = {group: vars(group).get("_solar_cut") for group in collection.subset_groups}
        gone = [group for group, cut in cuts.items() if group is point or cut is not None and cut.point is point]
        for group in gone:
            collection.remove_subset_group(group)
        for kept in (coordinator(collection)._owners, coordinator(collection)._before):
            kept.pop(point, None)  # with no dataset left, no subset says that the point is deleted
        # with no dataset left, glue does not tell its data list of a group removed
        self.app._layer_widget.ui.layerTree.model().invalidate()
        mode.edit_subset = [group for group in edit if group not in gone]  # which that empties
        COLLECT.start()  # on a slow computer it runs as soon as this ends, before all that this lets go is free


def _stokes_limit(cube, stokes):
    """
    The limit about 0 of Stokes parameter ``stokes`` of an SST cube's or a full-Stokes DKIST dataset's panels: 5 times
    its noise level for Q and U, 10 for V, as linear polarization is the weaker
    (`~glue_solar.sources.sst._Cube._noise`).
    """
    return (5 if stokes < 3 else 10) * cube._noise[stokes]


def _stokes_limits(layer, slices, wing=False, axis=1):
    """
    Give ``layer`` the limits of the Stokes parameter of ``slices``, along ``axis``: glue's 99.5% for I, and
    `_stokes_limit` about 0 for Q, U and V, which glue's over the whole cube, I's values mostly, showed flat; on
    the second map (``wing``), per frame for its I, those whatever its 'Per-frame limits'.
    """
    # shortcut: set as the Stokes parameter or 'Per-frame limits' changes, over limits chosen in the style editor, and I
    # takes glue's 99.5% again; keep each parameter's last limits if that matters
    if not slices:  # glue's () as the cube is removed, whose removal an IndexError here stopped
        return
    cube, stokes = layer.layer, getattr(slices[axis], "center", slices[axis])  # a Collapse at its center
    shown = stokes, layer.stretch_global
    if shown == vars(layer).get("_solar_stokes", (0, True)) or layer.attribute is not cube.main_components[0]:
        return
    layer._solar_stokes = shown
    limit = _stokes_limit(cube, stokes) if stokes and (layer.stretch_global or wing) else np.nan
    if not limit > 0:  # I, 'Per-frame limits', or a parameter constant or all NaN at the continuum
        layer.percentile = PERCENTILE
        return
    with delay_callback(layer, "v_min", "v_max"):
        layer.v_min, layer.v_max = -limit, limit


def _viewers(viewers):
    """Every viewer of `quicklook`'s ``viewers``."""
    if "rows" in viewers:  # a cube's quicklook's (`_cube_table`)
        return [viewer for row in viewers["rows"] for viewer in row]
    roles = [viewers[role] for role in ("map", "spectrogram", "wavelength", "spectrum") if role in viewers]
    return roles + viewers["sji"] + [viewer for panels in viewers["windows"] for viewer in panels.values()]


def _switch(viewer):
    """
    Make the window of ``viewer``, another window's spectrum panel, the main window (#225): the quicklook opens
    again with it as ``main`` (`_reopen`), every panel on, keeping the axes, the point's pixel and master's index.
    """
    app, tab = viewer.session.application, viewer.parent().mdiArea()
    coord, raster = coordinator(app.data_collection), viewer.state.reference_data
    master = coord._master(observation_key(raster))
    index, _ = coord._timing(master)
    recipe, point = _recipe(app, tab), tab._solar_quicklook.group.subset_state
    recipe.update(main=describe.window(raster)[0], panels=[[*panel[:2], False, panel[3]] for panel in recipe["panels"]])
    lists = tab.findChildren(_Panels)  # none once the user closed its window: the map's axes then
    axes = lists[-1].axes if lists else tab._solar_quicklook.viewers["map"].state.show_axes
    for panel in _viewers(tab._solar_quicklook.viewers):
        panel.close(warn=False)
    _clear(tab)
    _reopen(app, tab, recipe)
    if isinstance(point, PixelSubsetState) and describe.same_file(point.reference_data, raster):  # wavelength is last
        point = PixelSubsetState(raster, [*point.slices[:-1], slice(None)])
    tab._solar_quicklook.group.subset_state = point  # a new group if the user deleted it
    tab.findChildren(_Panels)[-1].show_axes(axes)  # the new list's
    now = coord._master(observation_key(raster))
    if describe.same_file(now, master):  # the same, or another window of its file
        coord.move_master(now, index)
    COLLECT.start()  # it ran as the panels opened, while this still held those closed


def _clear(tab):
    """Take what the quicklook of ``tab`` made beside its panels off it: its own windows and its lines."""
    for widget in tab.findChildren((_PointWindow, _Panels)):
        widget.parentWidget().close()
    for lines in tab.findChildren(_SpectralLines):
        lines.deleteLater()  # its ``destroyed`` removes its listener


def _recipe(app, tab, context=None):
    """What `_reopen` opens the quicklook of ``tab`` again from, objects named by glue's ``context`` if any."""
    name = getattr(context, "id", lambda value: value)
    datasets, window, main, viewers, point = tab._solar_quicklook
    shows = [panel.state.reference_data for panel in _viewers(viewers)]  # with the panels closed by hand, made again
    panels = [panel for panel in _viewers(viewers) if not panel._closed]
    collection = app.data_collection
    master = coordinator(collection).masters.get(observation_key(shows[0]))
    # a cube's spectra's and light curve's cuts, the closed panels' too, whose layers glue empties
    cuts = [vars(panel).get("_solar_group") for panel in _viewers(viewers)]  # getattr raises on one Qt deleted

    def ids(state):  # as glue's `State.__gluestate__`, but the layers
        return {key: name(value) for key, value in state.as_dict().items() if key != "layers"}

    def key(panel):  # which `_reopen` finds it by (`_fill`), its dataset named while loaded
        role, data, nth = panel._solar_key
        return [role, name(data if data in collection else None), nth]

    return {
        "datasets": [name(data) for data in datasets if data in collection],
        "window": window,
        "main": main,
        "shown": [  # the other windows made, and the AIA and SOT panels
            describe.window(data)[0] if describe.role(data) == "raster" else vars(panel).get("_solar_window")
            for panel, data in zip(_viewers(viewers), shows)
            if describe.role(data) in ("raster", "aia")
        ],
        "point": name(point if point in collection.subset_groups else None),
        "master": name(master if master in collection else None),
        "cuts": [name(group) for group in cuts if group in collection.subset_groups],
        "panels": [
            [name(panel), key(panel), _off(panel), [ids(panel.state), *map(ids, panel.state.layers)]]
            for panel in panels
        ],
        "results": [name(viewer) for viewer in _results(tab)],
    }


def _reopen(app, tab, recipe, context=None):
    """Open the quicklook of ``recipe`` (`_recipe`) in ``tab`` as `quicklook` does, as it was."""
    collection, find = app.data_collection, getattr(context, "object", lambda value: value)
    datasets = [find(name) for name in recipe["datasets"]]
    coordinator(collection).set_master(find(recipe["master"]))
    for group in map(find, recipe["cuts"] if context is None else ()):  # a session's once its viewers are back
        collection.remove_subset_group(group)  # made again
    point = find(recipe["point"])
    viewers = _fill(app, tab, datasets, recipe["window"], recipe["main"], point, recipe["shown"])
    made = tab._solar_quicklook.group if point is None else None  # a new point, for one the user deleted
    saved = {(role, find(data), nth): (off, states) for _, (role, data, nth), off, states in recipe["panels"]}
    for panels in tab.findChildren(_Panels)[-1:]:  # the new list; first, as a panel off's stale sliders move the point
        for item, panel in panels.panels:
            if not isinstance(panel, _Panel) and saved.get(panel._solar_key, (False,))[0]:
                item.setCheckState(0, Qt.Unchecked)
        panels.apply()
    for panel in _viewers(viewers):
        _, states = saved.get(panel._solar_key, (False, [{}]))
        state, *layers = [{key: find(value) for key, value in each.items()} for each in states]
        for data in [each["layer"] for each in layers if isinstance(each["layer"], Data)]:
            if any(layer.layer is data for layer in panel.state.layers):
                continue
            # a dataset the user added to the panel, which may be its reference data; a Profile's hidden and unasked
            # until its saved layer shows it, so that none saved hidden is profiled whole
            if isinstance(panel, ProfileViewer):
                _add_hidden(panel, data)
            else:
                panel.add_data(data)
        # each layer's attribute first, as a user picks it: the panel's display unit is one the attributes shown offer, and
        # an image layer given its attribute and unit together converts its limits from the unit of the attribute before
        for layer in panel.state.layers:
            for each in layers:
                if each["layer"] is layer.layer and "attribute" in each:
                    layer.attribute = each["attribute"]
        panel.state.update_from_dict(state)
        for layer in list(panel.state.layers):
            new = layer.layer
            # a cut's subset is of the group `_fill` made again, not of the one saved: by its label on the same dataset
            same = [each for each in layers if each["layer"] is new] or [
                each
                for each in layers
                if isinstance(each["layer"], Subset) and isinstance(new, Subset)
                if (each["layer"].label, each["layer"].data) == (new.label, new.data)
            ]
            if same:
                layer.update_from_dict({**same[0], "layer": new})
            elif layers and (made is None or getattr(new, "group", None) is not made):  # the user removed it
                panel.state.layers.remove(layer)


@session_patch()
def _reopen_quicklooks(session):
    """Restore a session's quicklooks from their recipes (`_recipe`), not their panels, through `_Application`."""
    main = session.get("__main__", {})
    for i, names in enumerate(main.get("viewers", ())):
        for recipe in [session[name]["quicklook"] for name in names if "quicklook" in session[name]]:
            if recipe["datasets"]:  # none once its data were all removed: its tab opens empty
                main.setdefault("quicklooks", {})[i], main["_type"] = recipe, f"{__name__}.{_Application.__name__}"
            main["viewers"][i] = [name for name in names if name not in [panel[0] for panel in recipe["panels"]]]


class _Application:
    """glue-qt's application as a session restores it, its quicklooks opened again before any other viewer."""

    @staticmethod
    def __setgluestate__(rec, context):
        from glue_qt.app.application import GlueApplication

        app = GlueApplication.__setgluestate__({**rec, "viewers": [[] for _ in rec["viewers"]]}, context)
        # first, as a quicklook that opens takes its point off the viewers open then
        for i, recipe in sorted(rec["quicklooks"].items()):
            app.tab_widget.setCurrentIndex(i)  # glue opens viewers in the current tab
            _reopen(app, app.tab(i), recipe, context)
            app.tab(i).installEventFilter(_ArrangeShown(app.tab(i)))
        for i, names in enumerate(rec["viewers"]):
            for name in names:  # as glue-qt adds them, over the panels
                app.add_widget(context.object(name), tab=i, hold_position=True)
                if name in rec["quicklooks"].get(i, {}).get("results", ()):  # none in an older session
                    _keep_result(app.tab(i), context.object(name))  # until `_ArrangeShown`
        filled = [i for i, names in enumerate(rec["viewers"]) if names or i in rec["quicklooks"]]
        app.tab_widget.setCurrentIndex(filled[-1])  # as glue leaves it
        # the cuts made again (`_reopen`), as every viewer is back, which then drops their layers
        mode = app.session.edit_subset_mode
        edit = mode.edit_subset  # the point, which glue-qt's removal empties
        for recipe in rec["quicklooks"].values():
            for group in map(context.object, recipe["cuts"]):
                app.data_collection.remove_subset_group(group)
        mode.edit_subset = edit
        return app


class _ArrangeShown(QObject):
    """
    Lay out a restored quicklook's tab once shown: Qt sizes a hidden tab only as it shows it, and glue-qt's
    ``restore_session_and_close`` sizes the window after showing it, hence the timer.
    """

    def eventFilter(self, tab, event):
        if event.type() == QEvent.Type.Resize:
            tab.removeEventFilter(self)
            _arrange_soon(tab)
        return False


def _edit_in_tab(app, group):
    """Make ``group`` the edit subset now, and a quicklook's point (`_Quicklook`) whenever its tab is shown again."""
    if not getattr(app, "_solar_follows", False):
        app._solar_follows = True  # connected once an application

        def follow(index):
            group = getattr(getattr(app.tab_widget.widget(index), "_solar_quicklook", None), "group", None)
            if group is not None and group in app.data_collection.subset_groups:
                app.session.edit_subset_mode.edit_subset = [group]
                coordinator(app.data_collection).follow(group)

        app.tab_widget.currentChanged.connect(follow)
    app.session.edit_subset_mode.edit_subset = [group]
    coordinator(app.data_collection).follow(group)


def _show(viewer, group, shown):
    """
    Give ``viewer`` the layers of ``group`` for the datasets it shows, or remove them all.

    Removed rather than hidden: glue still updates and redraws a hidden layer whenever its subset changes.
    """
    if shown:
        for subset in group.subsets:
            if any(layer.layer is subset.data for layer in viewer.state.layers):
                viewer.add_subset(subset)
        return
    for layer in list(viewer.state.layers):
        if getattr(layer.layer, "group", None) is group:
            viewer.remove_subset(layer.layer)


def _off(viewer):
    """Whether ``viewer`` is a quicklook panel turned off in its Panels list (`_turn`)."""
    return vars(viewer).get("_solar_off", False)  # not Qt's, which a deleted viewer no longer has


def _wing(viewer):
    """Whether ``viewer`` is an SST quicklook's second map, whose wavelength only its own slider moves (`_fill`)."""
    return vars(viewer).get("_solar_wing", False)


def _turn(viewer, on, group):
    """
    Show ``viewer``, a quicklook panel of point ``group``, or hide it (#228): hidden, the coordinator leaves it and
    glue only notes the subsets that change, which it updates once shown, as the coordinator moves it to the point; its
    playback and blink stop.
    """
    session = viewer.session
    coord = coordinator(session.data_collection)
    viewer._solar_off = not on
    viewer.parent().setVisible(on)
    if on:
        viewer.register_to_hub(session.hub)  # glue's own handling of subset changes again
        for layer in viewer.layers:
            if layer.layer in viewer._solar_changed:
                layer.update()
        if isinstance(viewer, ImageViewer):
            data = viewer.state.reference_data
            master = describe.is_context_image(data)  # a DKIST context image as IRIS's slit-jaw images
            master = master and coord.masters.get(observation_key(data)) is data
            frame = coord.following(data) if master else None  # the raster's time, while it leads
            if frame is not None:
                slices = list(viewer.state.slices)
                slices[describe.time_axis(data) or 0] = frame  # a Cryo-NIRSP context image's along its steps
                viewer.state.slices = tuple(slices)
            coord.register(viewer)
            if group is not None:  # a slit-jaw-only quicklook has no point
                coord.own(group, [viewer])
    else:
        changed = viewer._solar_changed = set()
        session.hub.subscribe(viewer, SubsetUpdateMessage, handler=lambda message: changed.add(message.subset))
        coord.unregister(viewer)
        if isinstance(viewer, ImageViewer):  # out of sight it would go on moving the others' time
            stop_playing(viewer)
            viewer.toolbar.tools["solar:coordinate"].blink(False)
    coord._timer.start()  # the lines, readouts and Point window follow


def _show_point(app, group, own, viewers=None):
    """
    Show the point only in its quicklook's raster and spectrum panels, and no other subset there: glue draws
    a crosshair on data it does not belong to. Points are removed, as they move at every click; others hidden.
    Among ``viewers`` only, if given: the panels a window ticked later adds.
    """
    points = coordinator(app.data_collection)._owners  # every quicklook's point
    for viewer in [viewer for tab in app.viewers for viewer in tab] if viewers is None else viewers:
        for layer in list(viewer.state.layers):
            other = getattr(layer.layer, "group", None)
            if other is None or (other is group) == (viewer in own):
                continue
            if other in points:
                viewer.remove_subset(layer.layer)  # see _show
            else:
                layer.visible = False
                layer._solar_own = True  # as hidden_cube_profile's


def _fit(viewer, whole=False):
    """
    Fit the spectrum panel's y range to its profiles and the y = 0 line, and any Stokes limit about it (`_fill`): then,
    unless ``whole``, but for a spike, up to 0.5 % of the samples over three times as far out as the others.
    """
    state, limit = viewer.state, getattr(viewer, "_solar_limit", 0)
    state.reset_limits()
    home = _range(state)  # what glue's Home gives
    low, high = min(state.y_min, -limit), max(state.y_max, limit)
    if limit and not whole and not state.normalize:
        values = [np.empty(0)]
        for layer in state.layers:
            with suppress(Exception):  # none, of a hidden layer or a subset glue cannot profile
                values.append(layer.profile[1])
        values = np.concatenate(values)
        if np.isfinite(values).any():
            below, above = np.nanpercentile(values, [0.5, 99.5])
            low = below if low < 3 * min(below, -limit) else low
            high = above if high > 3 * max(above, limit) else high
    state.y_min, state.y_max = min(low, -limit), max(high, limit)
    viewer._solar_fitted = home, _range(state)


def _range(state):
    """The panel's range, x in its data's own unit: a fit's stays one as glue converts x to another unit."""
    x = [state.x_min, state.x_max]
    try:
        x = UnitConverter().to_native(state.reference_data, state.x_att, x, state.x_display_unit)
    except u.UnitConversionError:  # a new x_att, whose unit and range glue resets next
        x = [np.nan, np.nan]
    return *x, state.y_min, state.y_max


def _refit(viewer):
    """
    `_fit` the panel again while it shows the last fit's range or Home's, not one panned, zoomed or typed since, and
    once each layer has its profile.
    """
    # still computing, or emptied by glue as a layer was added; glue hides the line of one it fails to compute
    empty = [
        artist
        for artist in viewer.layers
        if artist.state.visible and artist.plot_artist.get_visible() and artist.state._profile_cache is None
    ]
    for artist in empty:
        artist._worker.work_queue.put(False)  # the fit would compute it on this thread, freezing glue for a stack
    if empty:
        return  # `_Refit` comes back as each ends
    fitted = getattr(viewer, "_solar_fitted", ())
    # close, as x to another unit and back rounds it; mid-way through a unit change, glue's x not yet converted, none
    if not _off(viewer) and any(np.allclose(_range(viewer.state), each, rtol=1e-9, atol=0) for each in fitted):
        failed = [each.state for each in viewer.layers if each.state.visible and each.state._profile_cache is None]
        none = [], []  # as glue's of all NaN, for the fit not to try it again on this thread
        for state in failed:
            state._profile_cache = none
        _fit(viewer)
        for state in failed:
            if state._profile_cache is none:  # not one that its worker computed meanwhile
                state.reset_cache()


class _Refit(HubListener):
    """
    `_refit` a spectrum or curve panel as its subset ``subset`` moves with the point, once glue has computed the
    profiles of it and of the panel's other layers, on the main thread or a worker.
    """

    def __init__(self, viewer, subset):
        self.viewer, self.subset = viewer, subset
        hub = subset.data.hub
        hub.subscribe(self, SubsetUpdateMessage, handler=self._moved, filter=self._of_subset)
        hub.subscribe(self, ComputationEndedMessage, handler=self._computed, filter=self._of_layer)
        viewer.window_closed.connect(lambda: hub.unsubscribe_all(self))

    def _of_subset(self, message):
        return message.subset is self.subset and message.attribute == "subset_state"

    def _of_layer(self, message):
        return message.sender in self.viewer.layers

    def _moved(self, message):
        QTimer.singleShot(0, self._limits)  # after glue's own viewers have taken the move

    def _limits(self):
        """
        Set the profile's limits, v_min and v_max, from the profile read on this thread: glue sets them as
        glue-qt 0.4.2's worker ends otherwise, and ``ProfileLayerArtist._update_profile`` then queues the worker again,
        two more 40 ms waits a scan step.
        """
        if _off(self.viewer):
            return
        for layer in self.viewer.layers:
            if layer.state.layer is self.subset:
                with suppress(Exception):  # a subset glue cannot profile, which it disables
                    layer.state.update_limits()

    def _computed(self, message):
        _refit(self.viewer)


class _FitOnceComputed(HubListener):
    """
    Fit a Profile viewer with ``fit`` once glue has computed on a worker thread the profile of any subset of ``layer``,
    a dataset (`hidden_cube_profile`).
    """

    def __init__(self, viewer, layer, fit):
        self.viewer, self.layer, self.fit = viewer, layer, fit
        layer.hub.subscribe(self, ComputationEndedMessage, handler=self._ended, filter=self._of_layer)

    def _of_layer(self, message):
        if message.sender not in self.viewer.layers:
            return False
        layer = message.sender.state.layer
        return isinstance(layer, Subset) and layer.data is self.layer

    def _ended(self, message):
        # a subset of another, unlinked dataset ends its computation too, with no profile
        try:
            computed = message.sender.state.profile is not None
        except Exception:
            computed = False
        if not computed:
            return
        self.layer.hub.unsubscribe(self, ComputationEndedMessage)
        self.fit(self.viewer)


def _fit_spectrum(viewer, group):
    """Fit the spectrum panel to the point's spectrum, now and as the point moves (`_Refit`)."""
    data = viewer.state.reference_data
    if data is None:
        return  # the panel could not add the raster
    _fit(viewer)
    # Home resumes the refits, and shows any spike they leave out
    viewer.toolbar.actions["mpl:home"].triggered.connect(lambda *_: _fit(viewer, whole=True))
    [subset] = [subset for subset in group.subsets if subset.data is data]
    viewer._solar_fit = _Refit(viewer, subset)  # the hub holds its listeners weakly
    if describe.role(data) == "raster" and data.ndim == 4:
        viewer._solar_note = _RegionNote(viewer, data)


class _RegionNote(HubListener):
    """
    Says on ``viewer``, a Profile of ``stack``, while it shows a region, that glue collapses the scans the region covers
    too, not the one shown alone, and with which function.
    """

    def __init__(self, viewer, stack):
        self.viewer = viewer
        # above the axes, clear of the lines' names
        self.text = viewer.axes.text(0, 1.02, "", transform=viewer.axes.transAxes, fontsize=8)
        for prop in ("layers", "function"):
            viewer.state.add_callback(prop, self.refresh)  # echo holds a method weakly, but a function for good
        stack.hub.subscribe(self, SubsetUpdateMessage, handler=self.refresh, filter=lambda m: m.subset.data is stack)
        self.refresh()

    def refresh(self, *_):
        state = self.viewer.state
        shown = [layer.layer.subset_state for layer in state.layers if layer.visible and isinstance(layer.layer, Subset)]
        # the point and the cuts hold one scan alone, and a cleared point is empty
        region = any(type(on) is not SubsetState and not isinstance(on, SliceSubsetState) for on in shown)
        text = f"region: {state.function} of every scan it covers" if region else ""
        if text != self.text.get_text():
            self.text.set_text(text)
            self.viewer.figure.canvas.draw_idle()


class _Cut(HubListener):
    """
    Keep a cut's subset group along ``axis`` at the point's other axes, on the wavelength or band its map ``band`` shows
    (without one, a spectrum of ``data``), and the axes of ``at`` at its indices (#183); it stays put while the
    point is off the data's file or the map shows other data.
    """

    def __init__(self, group, point, band, axis, data=None, at=None):
        self.group, self.point, self.band, self.axis, self.at = group, point, band, axis, dict(at or {})
        self.data = data if band is None else band.state.reference_data
        if band is not None:
            band.state.add_callback("slices", self.refresh)
        self.data.hub.subscribe(self, SubsetUpdateMessage, handler=self.refresh, filter=self._moved)
        self.data.hub.subscribe(self, SubsetDeleteMessage, handler=self._deleted)
        self.refresh()

    def _moved(self, message):
        return getattr(message.subset, "group", None) is self.point and message.subset.data is self.data

    def _deleted(self, message):
        """Stop once the group is deleted, which the band and the point would go on setting until it is freed."""
        if getattr(message.subset, "group", None) is self.group:
            if self.band is not None:
                self.band.state.remove_callback("slices", self.refresh)
            self.data.hub.unsubscribe_all(self)

    def refresh(self, *_):
        point, data = self.point.subset_state, self.data
        if not isinstance(point, PixelSubsetState) or not describe.same_file(point.reference_data, data):
            return
        [wavelength] = describe.spectral_axes(data)
        slices = list(point.slices)
        if any(s.start is None for i, s in enumerate(slices) if i not in (self.axis, wavelength)):
            return  # a click before the coordinator gives it the axes it was not clicked on (`Coordinator._pin`)
        if self.band is not None:
            state = self.band.state
            if state.reference_data is not data or len(state.slices) != data.ndim:
                return
            band = getattr(state.slices[wavelength], "slice", state.slices[wavelength])
            slices[wavelength] = band if isinstance(band, slice) else slice(band, band + 1)
        slices[self.axis] = slice(None)
        for axis, index in self.at.items():
            slices[axis] = slice(index, index + 1)
        if slices != getattr(self.group.subset_state, "slices", None):
            self.group.subset_state = SliceSubsetState(data, slices)


def _check_cut(viewer):
    """Raise why the Image viewer ``viewer`` has no cut through the point (`_cut`)."""
    data = viewer.state.reference_data
    # with a wavelength slider
    if describe.role(data) != "raster" or describe.spectral_axes(data) & _shown(viewer.state):
        raise ValueError("Choose it on the map of a raster, whose wavelength or band it averages.")
    point = coordinator(viewer.session.data_collection).point
    if point is None or not describe.same_file(point.reference_data, data):
        raise ValueError(f"Select a point on {data.label} first.")


def _cut(viewer, axis, label):
    """
    Open a Profile of the cut through the point along ``axis``, over the wavelength or band ``viewer`` shows, as the new
    subset group ``label`` that a `_Cut` keeps.
    """
    _check_cut(viewer)
    app, data = viewer.session.application, viewer.state.reference_data
    coord = coordinator(app.data_collection)
    title = f"{describe.window(data)[0] or data.label} {label.lower()}"
    cut = partial(_Cut, point=coord.group, band=viewer, axis=axis)
    profile = _cut_profile(app, label, cut, data.pixel_component_ids[axis], title)
    add_result(profile)
    return profile


def _cut_profile(app, label, cut, x_att, title):
    """
    A Profile, the mean, NaN left out, against ``x_att``, titled ``title``, of the new subset group ``label`` that
    ``cut(group)``, a `_Cut`, keeps, removed from the other viewers open then.
    """
    group = _new_group(app.session, app.data_collection, label=label)
    # glue profiles a slice subset with only its band's samples, which a spectrum panel cannot draw
    for viewers in app.viewers:
        for other in viewers:
            _show(other, group, False)
    group._solar_cut = cut(group)  # until the group is deleted
    profile = app.new_data_viewer(ProfileViewer)
    profile._solar_group = group  # for `_recipe`
    profile.state.function = "mean"
    profile.add_subset(next(subset for subset in group.subsets if subset.data is group._solar_cut.data))
    profile.state.x_att = x_att
    profile.state.title = title
    _fit_spectrum(profile, group)
    return profile


def _rate(source):
    """The component of ``source`` a light curve reads: its DN / s, as the exposure time can change, else its values."""
    cid = source.main_components[0]
    return source.find_component_id(f"{cid.label} DN / s") or cid


# The end of the label of a slit-jaw light curve of the slit's shadow (`_curve`)
_SHADOW = " under the slit"


def _curve(source, raster, pixel, band):
    """
    The times and values (`_rate`) of ``source`` at ``pixel`` of ``raster`` (wavelength aside): a raster window's along
    its first axis, the mean, NaN left out, over the wavelength pixels ``band``, as a cut's Profile (#183); a slit-jaw
    image's at the raster pixel's place in each frame at the nearest exposure or scan, NaN past half a cadence or
    off the frame. Then `_SHADOW` where that place is under the slit in most frames, as on a sit-and-stare, or on a
    raster of few steps whose slit-jaw channel is taken at that step alone, else "".
    """
    cid = _rate(source)
    if describe.role(source) == "raster":
        view = (slice(None), *pixel[1:])
        values = compute_statistic("mean", source[cid, (*view, band)], axis=-1)
        return source[source.id["Time"], (*view, band.start)], values, ""
    frames = np.arange(source.shape[0])
    times, lead, match = describe.times(source, None), list(pixel), True
    if describe.time_axis(raster) == 0:
        exposures = describe.times(raster, pixel[1] if raster.ndim == 4 else None)
        lead[0], offset = nearest(times, exposures)
        match = abs(offset) <= describe.half_cadence(exposures)  # NaT, a gap, never is
    lon, lat = describe.lon_lat(raster, [np.broadcast_to(index, frames.shape) for index in (*lead, 0)])
    x, y = (np.round(xy) for xy in describe.frame_pixels(source, [frames, 0, 0], lon, lat))
    inside = match & (0 <= y) & (y < source.shape[1]) & (0 <= x) & (x < source.shape[2])  # NaN never is
    values = np.full(frames.shape, np.nan)
    values[inside] = source[cid, (frames[inside], y[inside].astype(int), x[inside].astype(int))]
    under = abs(x - source.meta.get("slit x position", np.nan))[inside] <= 1  # its slit is 1 or 2 pixels wide
    shadow = describe.is_sit_and_stare(raster) or np.count_nonzero(under) > under.size / 2
    return times, values, _SHADOW if shadow else ""


class _PointCurves(QObject):
    """
    Keep the light curves at the point (`_point_curves`) at the point of ``group`` while it is a Pixel selection on
    ``raster``'s file: a moment after the point moves to another slit position, or a stack's step, or a scanning
    raster's step, or a pointing changes, so that a drag or playback does not wait for them. Each stops once it or its
    dataset leaves the data collection, and all once the raster does.
    """

    def __init__(self, coordinator, group, raster):
        super().__init__()
        self.coordinator, self.group, self.raster = coordinator, group, raster
        self.plot = self.fitted = None  # their Scatter viewer while open, and the y range `fit` gave it
        # (curve, its dataset, its wavelength pixels, its label but for `_SHADOW`), and the `point` they show
        self.curves, self.shown = [], None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)

    def point(self):
        """The point's pixel (`_curve_pixel`) and `Coordinator.placings`, or None without a point."""
        pixel = _curve_pixel(self.group, self.raster)
        return None if pixel is None else (pixel, self.coordinator.placings)

    def _synced(self, *_):
        collection = self.coordinator.data_collection
        self.curves = [entry for entry in self.curves if entry[0] in collection and entry[1] in collection]
        if not self.curves or self.raster not in collection:
            self.coordinator.remove_listener(self._synced)
            self._timer.stop()
            self.raster, self.curves = None, []  # which the plot, left open, would keep
        elif self.point() not in (None, self.shown):
            self._timer.start()

    def refresh(self):
        point = self.point()
        if point in (None, self.shown):
            return
        self.shown, (pixel, _) = point, point
        legend = None if self.plot is None else self.plot.axes.get_legend()
        for curve, source, band, label in self.curves:
            times, values, shadow = _curve(source, self.raster, pixel, band)
            if curve.label in (label, label + _SHADOW):  # else the user's name
                # in the legend too, which glue names once: in place, as one drawn anew leaves where the user dragged it
                for text in () if legend is None else legend.get_texts():
                    if text.get_text() == curve.label:
                        text.set_text(label + shadow)
                curve.label = label + shadow
            curve.update_components({curve.id["Time"]: times, curve.id["Value"]: values})
        if self.plot is not None and (self.plot.state.y_min, self.plot.state.y_max) == self.fitted:  # not zoomed since
            self.fit()

    def fit(self):
        """Fit the plot's y range to every curve shown, with glue's margin; glue's own fits the first alone."""
        state = self.plot.state
        curves = [layer.layer for layer in self.plot.layers if layer.enabled and layer.visible]
        ends = [
            curve.compute_statistic(end, state.y_att, positive=state.y_log)
            for curve in curves
            if isinstance(curve, Data)
            for end in ("minimum", "maximum")
        ]
        ends = [end for end in ends if np.isfinite(end)]  # a curve can be NaN alone
        if ends:
            low, high = min(ends), max(ends)
            margin = 0 if state.y_log else 0.04 * (high - low) or 1
            with delay_callback(state, "y_min", "y_max"):
                state.y_min, state.y_max = low - margin, high + margin
        self.fitted = state.y_min, state.y_max


def _curve_pixel(group, raster):
    """The pixel of ``group``'s point on ``raster``'s file, its wavelength left out and, along time, 0, or None."""
    state = group.subset_state
    if not isinstance(state, PixelSubsetState) or not describe.same_file(state.reference_data, raster):
        return None
    pixel = tuple(s.start for s in state.slices[:-1])  # IRIS wavelengths are the last axis
    if None in pixel:
        return None  # a click before the coordinator gives it the axes it was not clicked on (`Coordinator._pin`)
    return (0, *pixel[1:]) if describe.time_axis(raster) == 0 else pixel


def _curve_sources(app):
    """
    The point's raster, its pixel (`_curve_pixel`) and the light curves' datasets that the point's quicklook shows, or
    without one the raster and every slit-jaw image: each window of its file with a time axis, then one slit-jaw image
    a channel (`_pick_sjis`); ValueError for none.
    """
    collection = app.data_collection
    coord = coordinator(collection)
    raster = getattr(coord.point, "reference_data", None)
    pixel = _curve_pixel(coord.group, raster) if describe.role(raster) == "raster" else None
    if pixel is None:
        raise ValueError("Select a point on a raster first.")
    points = [getattr(getattr(app.tab(i), "_solar_quicklook", None), "group", None) for i in range(app.tab_count)]
    tab = next((viewers for viewers, point in zip(app.viewers, points) if point is coord.group), None)
    if tab is None:
        shown = {raster, *(data for data in collection if describe.role(data) == "sji")}
    else:
        shown = {getattr(viewer.state, "reference_data", None) for viewer in tab if not _off(viewer)}
    shown = [data for data in collection if data in shown]  # in data collection order
    key = observation_key(raster)
    sources = [data for data in shown if describe.same_file(data, raster) and describe.time_axis(data) == 0]
    sjis = [
        data
        for data in shown
        if describe.role(data) == "sji" and observation_key(data) == key and describe.placeable(data)
    ]
    sources += _pick_sjis(sjis)[0]
    if not sources:
        raise ValueError(f"No window of {raster.label}'s file with exposures or scans, nor slit-jaw image, is shown.")
    return raster, pixel, sources


class _LightCurves(ScatterViewer):
    """
    The plot of the light curves at the point (`_point_curves`): clock times on its x axis and their date, their units
    on its y axis, where glue says 'Value', and each name once in its legend, unless wider than the plot; a class of
    its own, by which a session opens it again so.
    """

    def _update_ticks(self, *args):
        super()._update_ticks(*args)
        axis = self.axes.xaxis
        if isinstance(axis.get_major_locator(), AutoDateLocator):  # glue's for times, whose labels meet in a small plot
            ticks = ClockTicks()
            axis.set_major_locator(ticks)
            axis.set_major_formatter(ticks.text)

    def _update_axes(self, *args):
        super()._update_axes(*args)
        time = self.state.x_att
        if time is not None and isinstance(self.axes.xaxis.get_major_locator(), ClockTicks):  # until the user plots another attribute
            self.state.x_axislabel = f"Time from {np.nanmin(time.parent[time])!s:.10}"  # its day
        if self.state.y_axislabel == "Value":
            shown = [layer.layer for layer in self.state.layers if isinstance(layer.layer, Data)]
            curves = [data for data in shown if data.find_component_id("Value")]  # not another dataset the user added
            units = dict.fromkeys(curve.get_component("Value").units for curve in curves)
            self.state.y_axislabel = ", ".join(filter(None, units)) or "Value"

    def get_handles_legend(self):
        """glue's legend entries, each name once: it lists a subset, such as the exposure's, once a dataset."""
        handles, labels, handlers = super().get_handles_legend()
        named = dict(zip(labels, handles))
        return list(named.values()), list(named), handlers

    def draw_legend(self, *args):
        super().draw_legend(*args)
        self._fit_legend()

    def _on_resize(self, *args):
        super()._on_resize(*args)
        self._fit_legend()

    def _fit_legend(self):
        legend = self.axes.get_legend()
        if legend is not None:  # wider, it hides the axis's labels and is cut itself
            legend.set_visible(legend.get_window_extent().width < self.axes.bbox.width)


def _point_curves(viewer):
    """
    Add the light curves at the point (`_curve_sources`, `_curve`) as 1-D datasets of ``Time`` and ``Value``, linked as
    the same and with their data's OBSID and STARTOBS for the master's exposure mark, in a new Scatter viewer
    (`_LightCurves`); they follow the point (`_PointCurves`, #208).
    """
    app = viewer.session.application
    collection = app.data_collection
    coord = coordinator(collection)
    raster, pixel, sources = _curve_sources(app)
    follower = _PointCurves(coord, coord.group, raster)
    for i, source in enumerate(sources):
        if describe.role(source) == "raster":
            [axis] = describe.spectral_axes(source)
            band = coord._band(source, axis, _line_core(source))  # kept, as the label says, at later band changes
            wave = describe.wavelengths(source)[0][band]
            at = f"{wave[0]:.2f}–{wave[-1]:.2f}" if len(wave) > 1 else f"{wave[0]:.2f}"
            label = f"{source.label} light curve {at}"
        else:
            band, label = None, f"{source.label} light curve"
        times, values, shadow = _curve(source, raster, pixel, band)
        curve = Data(label=label + shadow, Time=times, Value=values)
        rate = _rate(source)  # by its name, as a session opened again has lost its unit
        curve.get_component("Value").units = (
            "DN / s" if rate.label.endswith(" DN / s") else source.get_component(rate).units
        )
        curve.meta = {name: source.meta[name] for name in ("OBSID", "STARTOBS")}
        curve.style.color = to_hex(f"C{i % 10}")  # glue gives every dataset the same gray
        follower.curves.append((curve, source, band, label))
    follower.shown = follower.point()
    curves = [curve for curve, *_ in follower.curves]
    collection.extend(curves)
    links = [LinkSame(curves[0].id[name], curve.id[name]) for curve in curves[1:] for name in ("Time", "Value")]
    if links:
        collection.add_link(links)
    plot = app.new_data_viewer(_LightCurves, data=curves[0])
    plot.state.x_att, plot.state.y_att = curves[0].id["Time"], curves[0].id["Value"]  # before the others join
    for curve in curves[1:]:
        plot.add_data(curve)
    plot.state.title = "Light curves at the point"
    plot._update_axes()  # with every curve's units
    for layer in plot.state.layers:
        if isinstance(layer.layer, Data):
            layer.markers_visible, layer.line_visible = False, True
    for group in coord._owners:
        _show(plot, group, False)  # the quicklooks' points, which move at every click (`_show_point`)
    follower.plot = plot
    plot.window_closed.connect(partial(setattr, follower, "plot", None))
    follower.fit()
    plot.toolbar.actions["mpl:home"].triggered.connect(lambda *_: follower.fit())
    plot.state.add_callback("y_log", lambda *_: follower.fit())  # after glue's own, to the first curve
    plot.state.legend.fontsize = 7
    plot.state.legend.visible = True
    coord.add_listener(follower._synced)  # which keeps it
    coord._timer.start()  # the time master's exposure, at once
    add_result(plot)
    return plot


# the raster panels' lines, the last on top: the point's thin, in the color of glue's crosshair, the others as a
# slit-jaw image's slit
_LINES = {
    "wavelength": dict(color="white", lw=0.8, ls="--"),
    "time": dict(color="white", lw=0.8, ls=":"),
    "point": dict(color="#d32d26", lw=0.8),
}


def _segments(at, ends):
    """Lines at each of ``at``, from ``ends[0]`` to ``ends[1]`` across, as one artist's positions along and across."""
    along = np.repeat(np.asarray(at, dtype=float), 3)
    along[2::3] = np.nan  # between two lines
    return along, np.tile([*ends, np.nan], len(along) // 3)


def _across(state, axis, at):
    """Lines across the image of an Image viewer's ``state`` at ``at`` along its shown array axis ``axis``, as x, y."""
    shown = [state.x_att.axis, state.y_att.axis]
    along, across = _segments(at, (-0.5, state.reference_data.shape[shown[shown.index(axis) - 1]] - 0.5))
    return (along, across) if axis == shown[0] else (across, along)


def _place(artist, xy):
    """Draw ``artist`` at ``xy``, or hide it for None; whether what it shows changed."""
    before = artist.get_xydata() if artist.get_visible() else None
    if xy is not None:
        artist.set_data(*xy)
    artist.set_visible(xy is not None)
    if before is None or xy is None:
        return (before is None) != (xy is None)
    return not np.array_equal(before, artist.get_xydata(), equal_nan=True)


class _SpectralLines(QObject):
    """
    A quicklook's lines (#118): the point on panels showing wavelength, the maps' wavelengths and the time
    master's time on the wavelength panel and the wavelengths on the spectrum panel, whose x range the wavelength panel
    takes; plain matplotlib lines, which sessions leave out. A click on one of ``spectra``, the spectrum panel and an
    SST cube's other Stokes parameters', sets the maps' wavelength (`_pick`).
    """

    def __init__(self, coordinator, group, panels, spectra, tab):
        super().__init__(tab)  # kept, and deleted, with the tab
        spectrum = spectra[0]
        self.coordinator, self.group, self.panels, self.spectrum = coordinator, group, panels, spectrum
        self.data = panels[0].state.reference_data
        [self.axis] = describe.spectral_axes(self.data)
        self.along = 0 if describe.role(self.data) else (describe.cube_axes(self.data) or (None,))[0]
        self.lines = {
            viewer: {
                name: viewer.axes.add_line(Line2D([], [], gid=f"solar:{name}", zorder=99, visible=False, **style))
                for name, style in _LINES.items()
            }
            for viewer in panels
        }
        axes = spectrum.axes
        self.marks = axes.add_line(Line2D([], [], gid="solar:wavelength", color="0.5", lw=0.8, ls="--", visible=False))
        self.marks.set_transform(axes.get_xaxis_transform())  # from bottom to top
        coordinator.add_listener(self._synced)
        self.destroyed.connect(partial(coordinator.remove_listener, self._synced))  # with its tab
        for viewer in panels:
            for prop in ("reference_data", "x_att", "y_att", "slices"):
                # after the coordinator's own, which moves the point: the lines move before glue redraws the panel
                viewer.state.add_callback(prop, self.refresh, priority=-1)
        for prop in ("reference_data", "x_att", "x_display_unit"):
            spectrum.state.add_callback(prop, self.refresh)
        for prop in ("x_min", "x_max"):
            spectrum.state.add_callback(prop, self._copy_range)
        for viewer in spectra:
            viewer.figure.canvas.mpl_connect("button_press_event", partial(self._pick, viewer))
        self.refresh()

    @property
    def key(self):
        """The observation of the panels' data, as it is now: an SST cube's changes once linked to IRIS data."""
        return observation_key(self.data)

    def _synced(self, key, time, exposure):
        if key == self.key:
            self.refresh()

    def _raster_panels(self):
        """The open panels showing the raster on two axes."""
        return [
            viewer for viewer in self.panels
            if not viewer._closed and viewer.state.reference_data is self.data and len(_shown(viewer.state)) == 2
        ]

    def _spectrum_x(self, spectrum):
        """The x of ``spectrum`` at each wavelength of the raster, in the data's unit, or None for another x axis."""
        state, data = spectrum.state, self.data
        if spectrum._closed or state.reference_data is not data:
            return None
        if state.x_att_pixel is not data.pixel_component_ids[self.axis]:
            return None
        view = [0] * data.ndim
        view[self.axis] = slice(None)
        return data[state.x_att, tuple(view)]  # as glue's profile takes its x

    def _time_index(self):
        """The raster's step, exposure or scan nearest the time master's time, or None beyond half its cadence."""
        # the master's time now, as the coming time sync takes it: a step moves the lines in glue's own redraw
        when = self.coordinator.master_time(self.key)
        if when is None:
            return None
        times = describe.times(self.data, self.coordinator._timing(self.data)[1])
        [index], [offset] = nearest([when], times)
        return int(index) if abs(offset) <= describe.half_cadence(times) else None  # NaT, a gap, is never within

    def refresh(self, *_):
        """Move the lines (see the class)."""
        panels, axis = self._raster_panels(), self.axis
        wavelengths = sorted({
            int(getattr(viewer.state.slices[axis], "center", viewer.state.slices[axis]))
            for viewer in panels if axis not in _shown(viewer.state)
        })
        point = self.group.subset_state if self.group in self.coordinator.data_collection.subset_groups else None
        if not isinstance(point, PixelSubsetState) or not describe.same_file(point.reference_data, self.data):
            point = None
        time = self._time_index()
        for viewer, lines in self.lines.items():
            if viewer._closed or _off(viewer):  # one turned off is refreshed once turned on (`_turn`)
                continue
            state, xy = viewer.state, dict.fromkeys(lines)  # None: hidden
            if viewer in panels and axis in _shown(state):
                [other] = _shown(state) - {axis}
                if point is not None and point.slices[other].start is not None:
                    xy["point"] = _across(state, other, [point.slices[other].start])
                if other == self.along and wavelengths:
                    xy["wavelength"] = _across(state, axis, wavelengths)
                if other == self.along and time is not None:
                    xy["time"] = _across(state, other, [time])
            if any([_place(lines[name], xy[name]) for name in lines]):  # every line, not up to the first changed
                viewer.figure.canvas.draw_idle()
        values, state = self._spectrum_x(self.spectrum), self.spectrum.state
        marks = None
        if values is not None and wavelengths:
            x = UnitConverter().to_unit(self.data, state.x_att, values[wavelengths], state.x_display_unit)
            marks = _segments(x, (0, 1))
        if not _off(self.spectrum) and _place(self.marks, marks) and not self.spectrum._closed:
            self.spectrum.figure.canvas.draw_idle()

    def _pick(self, spectrum, event):
        """Show the maps at the wavelength clicked on ``spectrum``, unless a tool or its 'Options' take the click."""
        values, state = self._spectrum_x(spectrum), spectrum.state
        tools = spectrum.toolbar.tools["profile-analysis"]._profile_tools
        if event.button != 1 or not event.inaxes or spectrum.toolbar.active_tool is not None or tools.isVisible():
            return
        if values is None:
            return
        # glue-qt turns it on, hidden, as any tool ends: it would move every viewer, by an x in the data's unit
        tools.nav_mode.deactivate()
        x = UnitConverter().to_native(self.data, state.x_att, np.array([event.xdata]), state.x_display_unit)
        for viewer in self._raster_panels():
            if not _wing(viewer):
                self.coordinator._set_slices(viewer, {self.axis: int(np.nanargmin(np.abs(values - x)))})

    def _copy_range(self, *_):
        """Give each open panel showing wavelength against step, exposure or scan the spectrum panel's x range."""
        values, state = self._spectrum_x(self.spectrum), self.spectrum.state
        if values is None or None in (state.x_min, state.x_max):
            return
        ends = np.array([state.x_min, state.x_max])
        ends = UnitConverter().to_native(self.data, state.x_att, ends, state.x_display_unit)
        if np.allclose(np.diff(values), values[1] - values[0]):  # IRIS wavelengths are linear in pixel
            ends = (ends - values[0]) / (values[-1] - values[0]) * (len(values) - 1)
        else:  # an SST cube's tunings are not, nor can its pixels be found past them
            ends = np.interp(ends, values, np.arange(len(values)))
        for viewer in self._raster_panels():
            panel = viewer.state
            if _shown(panel) == {self.axis, self.along}:
                xy = "x" if panel.x_att.axis == self.axis else "y"
                with delay_callback(panel, f"{xy}_min", f"{xy}_max"):
                    setattr(panel, f"{xy}_min", ends[0])
                    setattr(panel, f"{xy}_max", ends[1])


class _Toolbar(QWidget):
    """
    The one toolbar of a quicklook's ``tab``, above its windows and still as they scroll: that of the viewer last clicked,
    taken from it, as a narrow one hid its menus; and beside it the value under the mouse (`say`).

    A tool chosen here is for the next press, on whichever viewer: it goes along to one clicked before it was used.
    """

    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.bar, self.tool = None, None  # the toolbar shown, and the tool chosen in it, not used yet
        self.read = None  # the toolbar of the viewer whose value shows
        self.readout = QLabel()
        self.readout.installEventFilter(self)
        self.readout.setStyleSheet("font-size: 10px")  # as glue-qt's status bars, for the whole of it at 1440 pixels
        self.readout.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # the width the tools leave
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.addWidget(self.readout, 1)
        tab.layout().addWidget(self, 0, 0, Qt.AlignTop)
        tab._solar_toolbar = self
        tab.subWindowActivated.connect(self._turn_to)  # after glue-qt's own
        # else a map covers the other panels as a spectrum maximized (`_give_options_room`) closes
        tab.setOption(QMdiArea.DontMaximizeSubWindowOnActivation)
        self._timer = QTimer(self, singleShot=True, interval=0)  # once a closed viewer's window is gone
        self._timer.timeout.connect(self.settle)

    def take(self, viewer):
        """Take the toolbar of ``viewer``, shown once it is active, until it leaves the quicklook (`_give_back`)."""
        if shared_toolbar(viewer) is self:
            return
        bar = viewer.toolbar
        page = QWidget(self)  # its own, which `tools.SaveSequenceTool` grays: glue-qt enables a toolbar with its viewer
        page.before = viewer.toolBarArea(bar), bar.iconSize(), bar.isMovable()
        page.hide()
        viewer.removeToolBar(bar)
        bar.parent = ref(viewer)  # which glue-qt's toolbar tells of a change of tool
        bar.setMovable(False)
        bar.setIconSize(QSize(16, 16))  # glue-qt's are 25 px
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(bar)
        bar.show()
        self.layout().insertWidget(0, page)
        self.setMinimumHeight(max(self.minimumHeight(), page.sizeHint().height()))
        self.tab.setViewportMargins(0, self.minimumHeight(), 0, 0)
        for signal in (bar.tool_activated, bar.tool_deactivated):
            signal.connect(self._chosen)
        viewer.window_closed.connect(self._closing)
        viewer.parent().closed.connect(self._moved)
        for widget in (bar, viewer, *viewer.findChildren(QWidget)):
            widget.installEventFilter(self)

    def _give_back(self, viewer):
        """Give ``viewer``, closed, moved or left as the quicklook ends, its toolbar as it was, and let go of it."""
        bar = viewer.toolbar
        page = bar.parentWidget()
        for signal in (bar.tool_activated, bar.tool_deactivated):
            signal.disconnect(self._chosen)
        viewer.window_closed.disconnect(self._closing)
        for widget in (bar, viewer, *viewer.findChildren(QWidget)):
            widget.removeEventFilter(self)
        del bar.parent
        if viewer._closed:
            bar.setParent(viewer)  # to go with it: in its place it would resize the canvas, whose artists have gone
        else:
            area, size, movable = page.before
            QMainWindow.addToolBar(viewer, area, bar)
            bar.setIconSize(size)
            bar.setMovable(movable)
        page.deleteLater()
        if self.bar is bar:
            self.bar = None
            self._timer.start()
        if self.read is bar:
            self.say("")

    def _closing(self):
        viewer = self.sender()
        viewer._closed = True  # which glue-qt's close box does not say
        self._give_back(viewer)

    def _moved(self):
        """Give its toolbar back to the viewer that glue-qt's 'Move to another tab' has just taken out of its window."""
        for viewer in [bar.parent() for bar in self.findChildren(BasicToolbar)]:
            if viewer.parent() is None:
                self._give_back(viewer)

    def end(self):
        """Go, as the quicklook ends, and leave the viewers still in its tab their toolbars."""
        self.tab.subWindowActivated.disconnect(self._turn_to)
        self.tab.setOption(QMdiArea.DontMaximizeSubWindowOnActivation, False)
        for viewer in [bar.parent() for bar in self.findChildren(BasicToolbar)]:
            self._give_back(viewer)
        self._timer.stop()
        self.tab.setViewportMargins(0, 0, 0, 0)
        del self.tab._solar_toolbar
        self.deleteLater()

    def _chosen(self):
        """Note the tool on in the toolbar shown, but not as glue-qt ends it for another window, just activated."""
        bar = self.sender()
        tool = bar.active_tool
        if bar is self.bar and (tool is not None or self.tab.activeSubWindow() is bar.parent().parent()):
            # not Point or Follow/lock: a panel takes Point itself, and they would move the point off its dataset elsewhere
            self.tool = None if tool is None or isinstance(tool, PixelSelectionTool) else tool.tool_id

    def _turn_to(self, window):
        """
        Show the toolbar of the viewer in ``window``, just activated, with the tool chosen. For another window, as the
        Point window, or none, the viewer before keeps its toolbar, tool and blue frame, which glue-qt has just taken.
        """
        viewer, chosen = _open_viewer(window), self.tool
        if viewer is not None:
            self.take(viewer)
            before, self.bar = self.bar, viewer.toolbar
            if before is not None and before is not self.bar:
                before.active_tool = None
                before.parentWidget().hide()
            self.bar.parentWidget().show()
        self.settle()
        tools = {} if self.bar is None else self.bar.tools
        # a spectrum has no regions but a range
        tool = "select:xrange" if chosen not in tools and (chosen or "").startswith("select:") else chosen
        if tool in tools and tools[tool].enabled:
            self.bar.active_tool = tool
        self.tool = chosen

    def settle(self):
        """
        Mark the viewer whose toolbar shows as glue-qt marks the active one; where it closed, or was turned off in the
        Panels list, activate the last one active before it, or gray the toolbar if none is left.
        """
        viewer = None if self.bar is None else self.bar.parent()
        on = viewer is not None and not viewer.parent().isHidden()
        if not on or self.read is not self.bar:
            self.say("")  # not another panel's value beside these tools
        if on:
            viewer.set_focus(True)
            return
        windows = self.tab.subWindowList(QMdiArea.ActivationHistoryOrder)
        windows = [window for window in windows if not window.isHidden() and _open_viewer(window) is not None]
        if windows:
            self.tab.setActiveSubWindow(windows[-1])
        elif viewer is not None:
            viewer.set_focus(False)

    def showEvent(self, event):
        """Mark the toolbar's viewer again after glue-qt, which marks none in a tab turned to with the Point window active."""
        if self.bar is not None:
            self._timer.start()

    def keyPressEvent(self, event):
        """Give a key pressed here, as after a click on a tool, to the toolbar's viewer, as Esc, which ends the tool."""
        if self.bar is not None:
            QApplication.sendEvent(self.bar.parent(), event)

    def wheelEvent(self, event):
        """Scroll the tab, as over a panel."""
        QMdiArea.wheelEvent(self.tab, event)

    def eventFilter(self, widget, event):
        kind = event.type()
        if widget is self.readout:
            if kind == QEvent.Type.Resize:
                self.say(widget.toolTip(), self.read)
        elif widget is self.bar:
            if kind == QEvent.Type.FocusIn and self.tab.activeSubWindow() is not (window := widget.parent().parent()):
                # pressed, with the Point window active, which glue would give its menus' entries and keys
                self.tab.setActiveSubWindow(window)
                widget.setFocus()  # which that gave the viewer
        elif kind == QEvent.Type.Enter and isinstance(widget, QMainWindow):
            self.say("")  # the value of the viewer the mouse was over before, as a spectrum gives none of its own
        elif kind == QEvent.Type.MouseButtonPress:
            self.tool = None  # used
        return False

    def say(self, text, bar=None):
        """
        Show ``text``, the value under the mouse in the viewer of toolbar ``bar``: a narrow window cuts its end, but not in
        its tooltip.
        """
        self.read = bar
        self.readout.setText(self.readout.fontMetrics().elidedText(text, Qt.ElideRight, self.readout.width()))
        self.readout.setToolTip(text)


def _open_viewer(window):
    """The viewer in a tab's ``window``, or None: a window without one, no window, or a viewer being closed."""
    viewer = None if window is None else window.widget()
    return viewer if getattr(viewer, "toolbar", None) is not None and not viewer._closed else None


def shared_toolbar(viewer):
    """The `_Toolbar` that shows the toolbar of ``viewer``, or None: ``viewer``, not in a quicklook's tab, has its own."""
    shared = viewer.toolbar.parentWidget().parentWidget()
    return shared if isinstance(shared, _Toolbar) else None


def _dress(viewer):
    """
    Give ``viewer``, a quicklook's panel or result, its place in the quicklook's one toolbar and glue-solar's icon, and
    mark it once closed.
    """
    viewer.window_closed.connect(partial(setattr, viewer, "_closed", True))  # glue-qt's close box does not mark it
    viewer.parent().mdiArea()._solar_toolbar.take(viewer)
    viewer.parent().setWindowIcon(viewer.windowIcon())  # glue-solar's (`_create_menu`) on its title bar, not Qt's logo
    if isinstance(viewer, ProfileViewer):
        room = partial(_give_options_room, viewer)
        viewer.toolbar.actions["profile-analysis"].triggered.connect(room)  # after glue-qt's own, which shows or hides them
        viewer.toolbar.tools["profile-analysis"]._profile_tools.ui.tabs.currentChanged.connect(room)
        viewer.parent().windowStateChanged.connect(partial(_lay_out_restored, ref(viewer)))  # else it is kept once closed


def _lay_out_restored(viewer, _, state):
    """
    Lay the panels out again once the user puts back ``viewer``, a reference to one enlarged by `_give_options_room`, by
    its title bar: at the size Qt gives it, that of its options, it lay over those beside it.
    """
    if hasattr(viewer(), "_solar_place") and not state & Qt.WindowMaximized:
        _arrange_soon(viewer().parent().mdiArea())


def _give_options_room(viewer, *_):
    """
    Maximize the window of ``viewer``, a Profile, while its 'Options' leave it no room: too narrow, its plot was 10
    pixels wide beside four slit-jaw images; too low, its fit's report showed one line of eleven on a laptop, which
    'Navigate' and 'Collapse' do not have, whose maps are to be watched. Then give it its place back, and its tab where
    it was scrolled to, unless the user or `_arrange` has.
    """
    window, tools = viewer.parent(), viewer.toolbar.tools["profile-analysis"]._profile_tools
    bars = window.mdiArea().horizontalScrollBar(), window.mdiArea().verticalScrollBar()
    if not window.isMaximized():
        vars(viewer).pop("_solar_place", None)  # put back meanwhile
    enlarged = hasattr(viewer, "_solar_place")  # here, not by the user
    place, scrolled = viewer._solar_place if enlarged else (window.geometry(), [bar.value() for bar in bars])
    cramped = tools.isVisible() and (place.width() < 600 or tools.mode == "fit" and place.height() < 450)
    if enlarged and not cramped:
        del viewer._solar_place
        window.showNormal()
        for bar, at in zip(bars, scrolled):
            bar.setValue(at)
        window.setGeometry(place)  # Qt's own is as large as the Options needed
    elif cramped and not window.isMaximized():
        viewer._solar_place = place, scrolled
        for bar in bars:
            bar.setValue(0)  # else Qt leaves its title bar above the top of a scrolled tab
        window.showMaximized()


def add_result(viewer):
    """
    Lay out ``viewer``, just opened by an analysis or a tool and titled by its dataset, in the rows below the panels of
    its tab's quicklook, not over them, a map with axes if they have them, and scroll to it; a tab without a quicklook
    keeps it where glue put it.
    """
    tab = viewer.parent().mdiArea()
    if viewer.window_title == viewer.LABEL:  # which tells two path's diagrams apart no more than "2D Image" does
        viewer.state.title = viewer.state.layers_data[0].label
    if hasattr(tab, "_solar_quicklook"):
        viewers = tab._solar_quicklook.viewers
        if isinstance(viewer, QuicklookImageViewer):  # not a path's diagram, whose axes are read
            viewer.state.show_axes = next(p for p in _viewers(viewers) if isinstance(p, ImageViewer)).state.show_axes
        _keep_result(tab, viewer)
        _arrange(tab, viewers)
        bar = tab.verticalScrollBar()
        bar.setValue(bar.value() + max(viewer.parent().geometry().bottom() - tab.viewport().height(), 0))


def _keep_result(tab, viewer):
    """Have `_arrange` lay out ``viewer`` in ``tab`` with the panels (`add_result`) until it is closed."""
    _dress(viewer)
    viewer._solar_result = True

    def closed():
        tab = viewer.parent().mdiArea()  # it may have been moved to another, and the first closed
        if hasattr(tab, "_solar_quicklook"):
            _arrange_soon(tab)

    viewer.window_closed.connect(closed)


def _arrange_soon(tab, wait=0):
    """
    `_arrange` ``tab`` once Qt is idle, or in ``wait`` ms, but not once it closed, which deletes the timer, or its
    quicklook ended, as its data were removed (`_TabWatch`).
    """
    timer = QTimer(tab, singleShot=True, interval=wait)
    timer.timeout.connect(lambda: hasattr(tab, "_solar_quicklook") and _arrange(tab, tab._solar_quicklook.viewers))
    timer.timeout.connect(timer.deleteLater)
    timer.start()


def _results(tab):
    """The open viewers of ``tab`` laid out below its quicklook's panels (`add_result`), the first opened first."""
    viewers = [sub.widget() for sub in tab.subWindowList()]
    return [viewer for viewer in viewers if getattr(viewer, "_solar_result", False) and not viewer._closed]


def _result_rows(tab):
    """
    The `_results` of ``tab`` in rows of up to four, an analysis's intensity and velocity in the same one, then light
    curves in a row each.
    """

    def shown(viewer):
        return viewer.state.reference_data if isinstance(viewer, QuicklookImageViewer) else viewer

    results, rows = _results(tab), []
    curves = [[viewer] for viewer in results if isinstance(viewer, ScatterViewer)]
    for _, maps in groupby([viewer for viewer in results if [viewer] not in curves], shown):
        maps = list(maps)
        if not rows or len(rows[-1]) + len(maps) > 4:
            rows.append([])
        rows[-1] += maps
    return rows + curves


def _arrange(tab, viewers):
    """
    Lay out the panels shown: raster panels, then slit-jaw images, about square, and any spectrum in the width they
    leave, other windows' in fours, or a cube's ``rows``; then the results (`add_result`) in fours, and light curves
    across the width: in a third of a 1440 pixel wide window their legend and times ran over them. The rows share the
    height the Point window and Panels list below leave them, as two IRIS rows do at 1440×900 or an SST cube's three at
    1600×1000, but where that is under 200 pixels each, or 250 with results, they are 250 and the tab scrolls. One
    maximized comes back too. Out of sight, they draw once in sight (`_draw_in_sight`).
    """
    if not all(sub.isEnabled() for sub in tab.subWindowList()):  # frames being saved, which a resize ends
        _arrange_soon(tab, 500)
        return

    def shown(panels):
        return [viewer for viewer in panels if not viewer._closed and not _off(viewer)]

    if "rows" in viewers:
        rows = [shown(row) for row in viewers["rows"]]
    else:
        others = shown(viewer for panels in viewers["windows"] for viewer in panels.values())
        rows = [
            shown(viewers[role] for role in ("map", "spectrogram", "wavelength") if role in viewers),
            shown(viewers["sji"] + [viewers[role] for role in ("spectrum",) if role in viewers]),
            *(others[i : i + 4] for i in range(0, len(others), 4)),
        ]
    rows = [row for row in rows if row] + _result_rows(tab)
    strip = {
        type(sub.widget()): sub for sub in tab.subWindowList() if isinstance(sub.widget(), (_PointWindow, _Panels))
    }
    size = tab.maximumViewportSize()  # without the scroll bars, which the layout decides
    wide = strip[_Panels].sizeHint().width() if _Panels in strip else 0
    if _PointWindow in strip:
        strip[_PointWindow].widget().refresh()  # the rows of the panels shown, which its height follows
        strip[_PointWindow].resize(max(size.width(), 900) - wide, size.height())  # and whether its columns fit
    tall = max((sub.sizeHint().height() for sub in strip.values()), default=0)  # no scroll bar in the list
    height, least = size.height() - tall, max(len(rows), 2)
    if height < (250 if _results(tab) else 200) * least:
        height = 250 * least
    width = max(size.width(), 900)  # a 1280 pixel wide window leaves 930 on macOS, less a scroll bar
    bar = tab.verticalScrollBar()
    if height + tall > size.height() and not tab.style().styleHint(QStyle.SH_ScrollBar_Transient, None, bar):
        width = max(size.width() - bar.sizeHint().width(), 900)  # beside its vertical scroll bar
    at = bar.value()
    bar.setValue(0)  # which scrolls by moving the windows
    for kind, x, w in ((_PointWindow, 0, width - wide), (_Panels, width - wide, wide)):
        if kind in strip:
            strip[kind].setGeometry(x, height, w, tall)
    for r, row in enumerate(rows):
        widths = [width // len(row)] * len(row)
        images = [viewer for viewer in row if viewer in viewers.get("sji", ())]
        if images:
            panel, canvas = images[0].parent(), images[0].figure.canvas
            row_height = max(height // len(rows), 250)  # a lower row's as wide, for the time below the image
            square = row_height - (panel.height() - canvas.height()) + panel.width() - canvas.width()
            room = width if len(images) == len(row) else 2 * width // 3  # a third to the spectrum at least
            widths = [min(square, room // len(images))] * len(images)
            widths.append(width - sum(widths))
        for c, viewer in enumerate(row):
            vars(viewer).pop("_solar_place", None)  # its place before (`_give_options_room`)
            if viewer.parent().isMaximized():
                viewer.parent().showNormal()
            viewer.move(sum(widths[:c]), r * height // len(rows))
            viewer.viewer_size = (widths[c], height // len(rows))
            if hasattr(viewer, "figure"):  # not a table of results
                viewer.figure.canvas._draw_idle = partial(_draw_in_sight, viewer.figure.canvas, tab)
    bar.setValue(at)


def _draw_in_sight(canvas, tab):
    """
    matplotlib's deferred draw of ``canvas`` unless its panel is shown in ``tab`` but out of sight, which matplotlib
    would draw at every step: the draw stays due until Qt paints it in sight (#235, #254; register).
    """
    try:
        out_of_sight = canvas.isVisibleTo(tab) and canvas.visibleRegion().isEmpty()  # none while the tab is hidden
    except RuntimeError:  # closed since the draw was posted, which matplotlib's own then skips
        out_of_sight = False
    if not out_of_sight or canvas.testAttribute(Qt.WA_WState_InPaintEvent):  # a paint, such as a grab's, draws it
        type(canvas)._draw_idle(canvas)


def _time_text(time):
    """A time as the readouts give it: in UTC to the millisecond."""
    return f"{np.datetime_as_string(time, unit='ms')} UTC"


def _seconds_text(seconds):
    """An exposure time as the readouts give it: in seconds to 4 significant figures."""
    return f"{seconds:.4g} s"


def _world_text(value):
    """A helioprojective angle or a wavelength as the readouts give it: in arcsec to 0.01", or in Å to 0.001 Å."""
    if value.unit.physical_type == "angle":
        return f'{_within_half_turn(value.to_value(u.arcsec), 0)[0]:.2f}"'
    return f"{value.to_value(u.AA):.3f} Å"


def _value_text(value):
    """
    A data value as the readouts give it: to 6 significant figures, or as it is for a datetime or a string. ``value`` is
    an array of it alone, read by a one-element slice of each axis: at a pixel's indices glue fills the shape of the whole
    cube with an arithmetic attribute's number.
    """
    value = np.ravel(value)[0]
    try:
        return f"{float(value):.6g}"
    except (TypeError, ValueError):
        return str(value)


def _sync_text(status, data):
    """A `Coordinator.time_status` of ``data`` as the Frame time readout gives it."""
    kind, value = status
    if kind == "master" and value is None:
        return "leads time"  # those it leads give their offset from it
    if kind == "master":
        return f"{'exposure' if data.ndim == 3 and describe.is_sit_and_stare(data) else 'step'} {value}"
    if kind == "match":
        return f"Δt {value / np.timedelta64(1, 's'):+z.1f} s"
    if kind == "clicked":  # the slit passed the place clicked at the master's time
        seconds = value / np.timedelta64(1, "s")
        return f"slit here {abs(seconds):.1f} s {'later' if seconds < 0 else 'earlier'}"
    # a master in a gap of data regridded on time has no time, so no offset
    return "NO MATCH" + ("" if np.isnat(value) else f" Δt = {value / np.timedelta64(1, 's'):+z.1f} s")


_POINT_COLUMNS = ("Dataset", "Pixel", "Position", "Time [UTC]", "Exposure", "Value", "Time sync")
# the Position column's coordinates, in this order whatever the dataset's own
_POSITION = ("custom:pos.helioprojective.lon", "custom:pos.helioprojective.lat", "em.wl")


class _PointWindow(QTableWidget):
    """
    A quicklook's read-only 'Point' window (#113): per dataset its Image panels show, the point's pixel, position,
    time, exposure, value and time sync as the readouts give them, refreshed once a change while its tab is shown.
    """

    def __init__(self, coordinator, group, data, viewers):
        super().__init__(0, len(_POINT_COLUMNS))
        self.coordinator, self.group, self.data, self.viewers = coordinator, group, data, viewers
        self.setHorizontalHeaderLabels(_POINT_COLUMNS)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 6)  # Qt's rows are twice their text
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)  # sized by `_fit_labels`
        # the width left to the time sync, which Qt keeps at the default at least: 32 pixels more than "step 4" takes
        self.horizontalHeader().setDefaultSectionSize(self.horizontalHeader().minimumSectionSize())
        self.horizontalHeader().setStretchLastSection(True)
        self.setTextElideMode(Qt.ElideRight)  # on one line, keeping their starts, which tell them apart: 'SJI 1400'
        self.setWordWrap(False)
        self.setSizeAdjustPolicy(QAbstractScrollArea.AdjustToContents)
        # a click or a slider step changes several panels, then syncs the time: one refresh for all
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self.refresh)
        coordinator.add_listener(self._schedule)
        for viewer in viewers:
            for prop in self._PROPS:
                # after the coordinator's own, which may start its sync
                viewer.state.add_callback(prop, self._schedule, priority=-1)
        # closed alone or with its tab; a partial, which Qt keeps, as it would not a function
        self.destroyed.connect(partial(self._detach, coordinator, viewers, self._schedule))

    _PROPS = ("reference_data", "x_att", "y_att", "slices", "layers")  # layers: such as the shown component

    def keyPressEvent(self, event):
        """Give the time and wavelength keys to the panel with the toolbar and blue frame, as before the click here."""
        area = self.parent().mdiArea()
        bar = getattr(getattr(area, "_solar_toolbar", None), "bar", None)
        if bar is None or event.modifiers() or event.key() not in KEYS:
            return super().keyPressEvent(event)  # such as copying a cell
        area.setActiveSubWindow(bar.parent().parent())
        QApplication.sendEvent(bar.parent(), event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_labels()

    def sizeHint(self):
        """Its header and rows, and a scroll bar if its columns need one: Qt counts it too as long as it shows."""
        hint, bar = super().sizeHint(), self.horizontalScrollBar()
        if bar.isVisibleTo(self) and not bar.maximum():
            hint -= QSize(0, bar.sizeHint().height())
        return hint

    def _fit_labels(self):
        """Make the labels as wide as the widest, or as the readouts leave, elided, but not less than their header."""
        header = self.horizontalHeader()
        widths = [max(self.sizeHintForColumn(i), header.sectionSizeHint(i)) for i in range(self.columnCount())]
        left = self.viewport().width() - sum(widths[1:])
        self.setColumnWidth(0, max(min(widths[0], left), header.sectionSizeHint(0)))

    @staticmethod
    def _detach(coordinator, viewers, schedule):
        """Stop ``schedule`` listening to the coordinator and the viewers, which may stay open."""
        coordinator.remove_listener(schedule)
        for viewer in viewers:
            for prop in _PointWindow._PROPS:
                viewer.state.remove_callback(prop, schedule)

    def _schedule(self, *_):
        # not in a hidden tab, nor before the coordinator's pending sync, which moves the panels: both call this again
        if self.isVisibleTo(self.window()) and not self.coordinator._timer.isActive():
            self._timer.start()

    def refresh(self):
        """Fill the rows (see the class)."""
        point = self.coordinator.point if self.coordinator.group is self.group else None
        shows = {}  # each dataset the open panels show, and those panels
        for viewer in self.viewers:
            if viewer in self.coordinator._viewers and viewer.state.reference_data is not None:
                on = self.coordinator.tile_on(viewer)  # a DKIST mosaic's tile under the point
                shows.setdefault(viewer.state.reference_data if on is None else on[0], []).append(viewer)
        self.setRowCount(len(shows))
        for row, (data, viewers) in enumerate(shows.items()):
            for column, text in enumerate([data.label, *self._cells(point, data, viewers)]):
                self.setItem(row, column, item := QTableWidgetItem(text))
                item.setToolTip(text)  # whole, where a narrow window cuts the label
        self._fit_labels()

    def _cells(self, point, data, viewers):
        """The point's pixel, position, time, exposure and value in ``data``, and its time sync."""
        if observation_key(data) != observation_key(self.data):  # an SST cube's changes once linked to IRIS data
            return ["no match", "", "", "", "", ""]
        viewer = next((v for v in viewers if not describe.spectral_axes(data) & _shown(v.state)), viewers[0])
        status = self.coordinator.time_status(viewer)
        sync = "" if status is None else _sync_text(status, data)
        pixel = None if point is None else self._pixel(point, data, viewer)
        if pixel is None:
            return ["", "", "", "", "", sync]
        if not all(0 <= index < n for index, n in zip(pixel, data.shape)):
            return ["outside SJI FOV", "", "", "", "", sync]
        if describe.image_cube(data):
            names = ("frame", "y", "x")
        elif describe.role(data) == "sst":  # a cube of intensities has no Stokes axis
            names = ("scan", "Stokes", "λ", "y", "x") if data.ndim == 5 else ("scan", "λ", "y", "x")
        elif describe.role(data) is None and (axes := describe.cube_axes(data)):  # a cube of neither instrument
            named = dict(zip(axes, ("time", "Stokes", "λ", "y", "x")))  # and None, those it lacks
            names = [named.get(axis) or data.world_component_ids[axis].label.lower() for axis in range(data.ndim)]
        elif describe.dkist(data) == "imager":
            names = [*(cid.label.lower() for cid in data.world_component_ids[:-2]), "y", "x"]
        elif data.ndim == 3 and describe.is_sit_and_stare(data):
            names = ("exposure", "slit", "λ")
        else:
            names = ("scan", "step", "slit", "λ")[-data.ndim :]
        position = []
        if data.coords is not None:  # a slit-jaw image without coordinates has no position
            world = data.coords.pixel_to_world_values(*pixel[::-1])
            units = [u.Unit(unit) for unit in data.coords.world_axis_units]
            types = list(data.coords.world_axis_physical_types)
            position = [_world_text(world[types.index(t)] * units[types.index(t)]) for t in _POSITION if t in types]
        time, exposure = data.find_component_id("Time"), data.find_component_id("Exposure time")
        if time is not None and data.get_kind(time) != "datetime":  # such as a FITS cube's time coordinate
            time = None
        layer = next((layer for layer in viewer.state.layers if layer.layer is data), None)
        return [
            ", ".join(f"{name} {index}" for name, index in zip(names, pixel)),
            " ".join(position),
            "" if time is None else _time_text(data[time, pixel]).removesuffix(" UTC"),  # in the header
            "" if exposure is None else _seconds_text(data[exposure, pixel]),
            "" if layer is None else _value_text(data[layer.attribute, tuple(slice(i, i + 1) for i in pixel)]),
            sync,
        ]

    def _pixel(self, point, data, viewer):
        """The point's pixel in ``data``, shown by ``viewer`` (see the class), or None."""
        slices = viewer.state.slices
        if len(slices) != data.ndim:
            return None  # mid-way through an axis change
        if describe.same_file(point.reference_data, data):
            return tuple(
                s.start if s.start is not None else int(getattr(index, "center", index))
                for s, index in zip(point.slices, slices)
            )
        where, on = self.coordinator.point_on(viewer), self.coordinator.tile_on(viewer)
        if on is not None and on[0] is data:
            return on[1]
        return None if where is None else (*_frame_index(viewer.state)[:-2], round(where[1]), round(where[0]))


class _Panels(QTreeWidget):
    """
    A quicklook's 'Panels' list (#228): a box per panel, or per label of panels, turning them on or off (`_turn`),
    laid out once for changes made together. A panel not made yet, its `_Panel` row, is unticked: ``make`` makes its
    label's panels once one is ticked, but stays so, grayed, once its dataset left ``collection``. It gives every Image
    panel on the axes one was given (`show_axes`).
    """

    def __init__(self, entries, group, collection, arrange, make):
        super().__init__()
        self.group, self.collection, self.arrange, self.make = group, collection, arrange, make
        self.panels = []  # (its item, panel or row)
        self.setHeaderHidden(True)
        self.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.header().setStretchLastSection(False)
        self.setSizeAdjustPolicy(QAbstractScrollArea.AdjustToContents)  # as wide as its labels
        self.axes = False  # every Image panel's, as `_image` opens them
        self._followed = []  # the Image panels whose axes it follows (`_follow`)
        self.destroyed.connect(partial(self._detach, self._followed, self._follow_axes))  # closed alone or with its tab
        for entry in entries:
            label, panels = entry if isinstance(entry, tuple) else (None, [entry])
            parent = self.invisibleRootItem()
            if label is not None:
                parent = QTreeWidgetItem(parent, [label])
                parent.setFlags(parent.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
            for panel in panels:
                made = not isinstance(panel, _Panel)
                item = QTreeWidgetItem(parent, [panel.state.title if made else panel.title])
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(0, Qt.Checked if made else Qt.Unchecked)
                self.panels.append((item, panel))
                if made:
                    self._follow(panel)
        # a label's box changes each of its panels' boxes
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self.apply)
        self.itemChanged.connect(lambda *_: self._timer.start())

    def _follow(self, panel):
        """
        Have ``panel``'s close box untick it, take it off the list once closed with its data, and follow an Image
        panel's axes, as its 'Hide axes' sets them.
        """
        panel._confirm_close = partial(_untick, panel)
        panel.window_closed.connect(self._forget)
        if isinstance(panel, ImageViewer):
            panel.state.add_callback("show_axes", self._follow_axes)
            self._followed.append(panel)

    @staticmethod
    def _detach(images, follow):
        """Stop ``follow`` following the axes of ``images``, which may stay open."""
        for panel in images:
            panel.state.remove_callback("show_axes", follow)

    def _images(self):
        """The Image panels on: the spectrum panels have plain Matplotlib axes, which stay."""
        return [panel for _, panel in self.panels if isinstance(panel, ImageViewer) and not _off(panel)]

    def _follow_axes(self, shown):
        """Give every Image panel on the axes one of them was given; one off, which a session sets too, waits (`apply`)."""
        if shown != self.axes and any(panel.state.show_axes == shown for panel in self._images()):
            self.show_axes(shown)

    def show_axes(self, shown):
        """Show or hide the axes of every Image panel on, so that 'Hide axes' on one is the quicklook's."""
        self.axes = shown
        for panel in self._images():
            panel.state.show_axes = shown

    def apply(self):
        """Turn each panel on or off as its box says, then lay out the panels shown if any changed."""
        for item, row in self.panels:
            if isinstance(row, _Panel) and row.data not in self.collection:
                item.setCheckState(0, Qt.Unchecked)  # which its label's box can tick
                item.setDisabled(True)
                if (label := item.parent()) and all(label.child(i).isDisabled() for i in range(label.childCount())):
                    label.setDisabled(True)
        # the call pending from those changes, or if called directly, would run mid-way, as making panels processes events
        self._timer.stop()
        tab = self.parentWidget().mdiArea()
        active, changed = tab.activeSubWindow(), False
        # Qt activates each window shown, and glue-qt would restyle every viewer and fill its side panels for each
        blocked = tab.blockSignals(True)
        try:
            ticked = [row for item, row in self.panels if isinstance(row, _Panel) and item.checkState(0) == Qt.Checked]
            for name in dict.fromkeys(row.window for row in ticked):  # each window's panels, made once
                made = self.make(name)
                self.panels = [(item, made.get(panel, panel)) for item, panel in self.panels]
                for panel in made.values():
                    self._follow(panel)
                    panel.set_focus(False)  # as glue-qt shows a viewer not active, which these signals would tell it
                changed = True
            for item, panel in self.panels:
                on = item.checkState(0) == Qt.Checked
                if not isinstance(panel, _Panel) and on == _off(panel):
                    _turn(panel, on, self.group)
                    changed = True
            if active is not None and not active.isHidden():
                tab.setActiveSubWindow(active)
        finally:
            tab.blockSignals(blocked)
        if tab.activeSubWindow() is not active:  # the active panel turned off
            tab.subWindowActivated.emit(tab.activeSubWindow())
        tab._solar_toolbar.settle()
        if changed:
            self.show_axes(self.axes)  # the panels made or turned on
            self.arrange()

    def _forget(self):
        """Take the panel closed off the list, with its label once it has no other panel."""
        panel = self.sender()
        root = self.invisibleRootItem()
        for item in [item for item, each in self.panels if each is panel]:
            parent = item.parent() or root
            parent.removeChild(item)
            if parent is not root and not parent.childCount():
                root.removeChild(parent)
        self.panels = [(item, each) for item, each in self.panels if each is not panel]


def _untick(panel):
    """
    glue-qt's question to a person closing ``panel``, whether to close it: no, as its box in its tab's Panels list is
    unticked instead, which one tick undoes; asked with that list closed, as nothing opens the panel again then.
    """
    for panels in panel.parent().mdiArea().findChildren(_Panels):
        for item, each in panels.panels:
            if each is panel:
                item.setCheckState(0, Qt.Unchecked)
                return False
    return type(panel)._confirm_close(panel)


def _add_window(tab, widget, title):
    """Add ``widget`` to ``tab`` in a window of its own, titled ``title``, and return the window."""
    sub = QMdiSubWindow()
    sub.setWidget(widget)
    sub.setAttribute(Qt.WA_DeleteOnClose)  # with its tab too, as glue closes every window of a tab it closes
    sub.setWindowTitle(title)
    sub.setWindowIcon(QApplication.windowIcon())  # glue-solar's, as on the panels
    tab.addSubWindow(sub)
    sub.show()
    return sub
