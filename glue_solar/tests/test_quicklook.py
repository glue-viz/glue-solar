import gc
import itertools
import re
import shutil
import threading
import time
import traceback
import weakref
from collections import Counter
from types import SimpleNamespace

import numpy as np
import pytest
from echo import delay_callback
from glue.config import data_exporter, settings, viewer_tool
from glue.core import ComponentID, Data, DataCollection
from glue.core.component import DateTimeComponent
from glue.core.edit_subset_mode import OrMode
from glue.core.exceptions import IncompatibleAttribute
from glue.core.hub import HubListener
from glue.core.link_helpers import LinkSame
from glue.core.link_manager import LinkManager
from glue.core.message import (
    NumericalDataChangedMessage,
    SettingsChangeMessage,
    SubsetDeleteMessage,
    SubsetUpdateMessage,
)
from glue.core.parse import ParsedCommand, ParsedComponentLink
from glue.core.roi import PolygonalROI, RectangularROI, XRangeROI, YRangeROI
from glue.core.subset import RangeSubsetState, RoiSubsetState, SubsetState, roi_to_subset_state
from glue.viewers.common.tool import DropdownTool, Tool
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue.viewers.image.state import AggregateSlice
from glue.viewers.profile.state import ProfileLayerState, ProfileViewerState
from glue_qt.app.application import GlueApplication
from glue_qt.config import layer_action
from glue_qt.viewers.common.data_slice_widget import SliceWidget
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.scatter import ScatterViewer
from glue_qt.viewers.table import TableViewer
from matplotlib.backend_bases import KeyEvent, MouseEvent
from matplotlib.figure import Figure
from matplotlib.text import Text
from qtpy import QtWidgets, sip
from qtpy.QtCore import QEvent, QEventLoop, QPoint, QPointF, QSize, Qt, QTimer
from qtpy.QtGui import QFontInfo, QWheelEvent
from qtpy.QtTest import QTest

import astropy.units as u
from astropy.io import fits
from astropy.table import Table
from astropy.time import Time
from astropy.visualization.wcsaxes.ticklabels import TickLabels
from astropy.wcs import WCS

import glue_solar
from glue_solar import describe
from glue_solar.conftest import MD5, OBS_B, SCAN, find_irispy_test_file, later_scan
from glue_solar.linking import keep_hpc_linked
from glue_solar.quicklook import (
    MARK,
    Coordinator,
    QuicklookImageViewer,
    _curve,
    _PointCurves,
    _PointWindow,
    _refit,
    _RegionNote,
    _sync_text,
    _viewers,
    coordinator,
    quicklook,
    shared_toolbar,
)
from glue_solar.regrid import north_up_iris, regrid_on_time
from glue_solar.sources import analysis
from glue_solar.sources.analysis import RUNNING
from glue_solar.sources.browser import _RUNNING
from glue_solar.sources.iris import export_ecsv, link_iris, shift_pointing_iris
from glue_solar.sources.loaders.iris import image_data, raster_data
from glue_solar.sources.moments import line_moments
from glue_solar.tests.helpers import (
    check_labels,
    count_tick_work,
    inversions,
    linked_data,
    load_selected,
    mouse,
    mouse_click,
    press,
    press_ok,
    raster_point_on_sji,
    resized,
    restore,
    scanned,
    select_point,
    shift,
)
from glue_solar.tools import _SAVING, MeasureTool, sky_length


def lead(viewer):
    """Have the data of ``viewer`` lead the time, as a person moving its slider of time does."""
    coordinator(viewer._data).lead(viewer.state.reference_data)


def leads(index=None, name="step"):
    """The time sync of the dataset that leads the time, as the Frame time readout and the Point window give it."""
    return "leads time" if index is None else f"{name} {index}"


class SubsetUpdates(HubListener):
    """Count the subset-state updates each dataset receives."""

    def __init__(self, hub):
        self.counts = Counter()
        hub.subscribe(self, SubsetUpdateMessage, handler=self._count, filter=lambda m: m.attribute == "subset_state")

    def _count(self, message):
        self.counts[message.subset.data.label] += 1


@pytest.fixture
def app(app):
    """The conftest's application, editing a subset group "Point"."""
    point = app.data_collection.new_subset_group(label="Point")
    app.session.edit_subset_mode.edit_subset = [point]
    return app


@pytest.fixture
def scans(irispy_test_files):
    """The C II 1336 window of the 3 fixture scans of 3860258481, as scan 0 and as a stack."""
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    assert len(files) == 3
    [scan] = raster_data(files[:1], ["C II 1336"])
    [stack] = raster_data(files, ["C II 1336"], stack=True)
    return scan, stack


def image(app, data, x, y, slices=None):
    viewer = app.new_data_viewer(ImageViewer, data=data)
    viewer.state.x_att, viewer.state.y_att = data.pixel_component_ids[x], data.pixel_component_ids[y]
    if slices is not None:
        viewer.state.slices = slices
    return viewer


def menu_actions(menu):
    """The actions of ``menu`` and of its submenus."""
    for action in menu.actions():
        yield action
        if action.menu() is not None:
            yield from menu_actions(action.menu())


def tool_menu(viewer, tool_id):
    """The menu of a button of the viewer's toolbar."""
    return viewer.toolbar.widgetForAction(viewer.toolbar.actions[tool_id]).menu()


def menu_action(viewer, text):
    """The action of the entry, or else submenu, ``text`` of the viewer's toolbar, whichever menu has it."""
    menus = [tool_menu(viewer, tool_id) for tool_id in ("solar:coordinate", "solar:modes")]
    actions = [*viewer.toolbar.actions.values(), *(action for menu in menus for action in menu_actions(menu))]
    return next(action for action in sorted(actions, key=lambda a: a.menu() is not None) if action.text() == text)


def offered(viewer):
    """
    The entries of the viewer's Coordinate menu, 'Time' on a quicklook's panel, then of that panel's 'Analyze' and of
    the submenus of its 'Tools', and of the View menu, but the blink intervals, that show as they open, " (grayed)"
    after a grayed one.
    """
    menus = [tool_menu(viewer, "solar:coordinate"), tool_menu(viewer, "solar:view")]
    if "solar:analyze" in viewer.toolbar.tools:
        submenus = [action.menu() for action in tool_menu(viewer, "solar:modes").actions()]
        menus[1:1] = [tool_menu(viewer, "solar:analyze"), *filter(None, submenus)]
    shown = []
    for menu in menus:
        menu.aboutToShow.emit()
        for action in menu_actions(menu):
            if action.isVisible() and action.text() and action.menu() is None and not action.text().endswith(" s"):
                shown.append(action.text() + ("" if action.isEnabled() else " (grayed)"))
    return shown


def test_observation_key():
    raster = Data(label="raster")
    raster.meta.update(OBSID="3860258481", STARTOBS="2014-03-29T14:09:38.830")
    aia = Data(label="aia")
    aia.meta.update(OBSID="20140329_140938_3860258481", STARTOBS="2014-03-29T14:09:38.83")
    assert (
        describe.observation_key(raster)
        == describe.observation_key(aia)
        == ("3860258481", np.datetime64("2014-03-29T14:09:38.830"))
    )
    rerun = Data(label="rerun")
    rerun.meta.update(OBSID="3860258481", STARTOBS="2014-03-30T09:00:00")
    assert describe.observation_key(rerun) != describe.observation_key(raster)
    assert describe.observation_key(Data(label="plain")) is None
    bad = Data(label="bad")
    bad.meta.update(OBSID="3860258481", STARTOBS="not a time")
    assert describe.observation_key(bad) is None


def test_a_viewer_freed_at_exit_unregisters(app, qtbot):
    """At exit PyQt frees the QObjects Python owns in any order, then the application: here the timer first."""
    viewer = ImageViewer(app.session)  # a top-level viewer, which Python owns
    coord = coordinator(app.data_collection)
    assert viewer in coord._viewers
    with qtbot.captureExceptions() as errors:
        for obj in (coord._timer, viewer):
            if sip.ispyowned(obj):
                sip.delete(obj)  # its tool unregisters it as it goes
    assert not errors
    assert viewer not in coord._viewers


def test_map_click_on_a_raster_needs_no_coordination(app, scans):
    scan, stack = scans
    app.data_collection.extend([scan, stack])
    updates = SubsetUpdates(app.data_collection.hub)
    raster_map = image(app, scan, 0, 1)
    select_point(raster_map, 3, 50)
    # one assignment by the Pixel tool, none by the coordinator
    assert updates.counts == {scan.label: 1, stack.label: 1}
    point = app.data_collection.subset_groups[0].subset_state
    assert point.slices == [slice(3, 4), slice(50, 51), slice(None)]
    assert coordinator(app.data_collection).point is point


def test_map_click_on_a_stack_pins_the_scan(app, scans):
    scan, stack = scans
    app.data_collection.extend([scan, stack])
    updates = SubsetUpdates(app.data_collection.hub)
    stack_map = image(app, stack, 1, 2, (1, 0, 0, 8))
    select_point(stack_map, 2, 40)
    # the Pixel tool's assignment and one by the coordinator, which does not answer its own
    assert updates.counts == {scan.label: 2, stack.label: 2}
    assert app.data_collection.subset_groups[0].subset_state.slices == [
        slice(1, 2),
        slice(2, 3),
        slice(40, 41),
        slice(None),
    ]
    assert stack_map.state.slices == (1, 0, 0, 8)


def test_menu_entries_keep_the_pixel_tool(app, scans):
    scan, _ = scans
    app.data_collection.append(scan)
    raster_map = image(app, scan, 0, 1)
    select_point(raster_map, 3, 50)
    coord = coordinator(app.data_collection)

    entries = ["Clear point", "Step on\tF", "Set blink partner here", "Blink", "Blink"]
    intervals = menu_action(raster_map, "Blink interval").menu().actions()
    for action in [*(menu_action(raster_map, text) for text in entries), *intervals]:
        action.trigger()
        assert raster_map.toolbar.active_tool.tool_id == "image:point_selection"
        assert raster_map.toolbar.actions["image:point_selection"].isChecked()
    assert coord.point is None
    assert not app.data_collection.subset_groups[0].subset_state.to_mask(scan).any()


def test_the_menus_offer_what_can_act_on_the_data(bare_app, scans, irispy_test_files, monkeypatch):
    scan, stack = scans
    [sot] = [image_data(path) for path in irispy_test_files if "_Gband4305_FG_" in path.name]
    flat = Data(label="flat", values=np.zeros((4, 5)))
    raster, sji = sit_and_stare(irispy_test_files)
    # two windows and one slit-jaw channel shown, another window and channel loaded beside them
    file = find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))
    c_ii, o_i = raster_data([file], ["C II 1336", "O I 1356"])
    sji_2796 = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")))
    bare_app.data_collection.extend([scan, stack, sot, flat, c_ii, o_i, sji_2796])
    viewers = quicklook(bare_app, [raster, c_ii, sji], window=["Si IV 1403", "C II 1336"])
    # the Coordinate menu's time entries, then its Point and Blink submenus, which a panel has in its 'Tools', without
    # the curves and cuts at the point, which are in its 'Analyze'
    time = ["Play or stop\tSpace", "Step back\tD", "Step on\tF", "Go to UTC…"]
    linked, cuts = ["Clear point", "Link points across cubes"], ["Row at the point", "Column at the point"]
    plain = image(bare_app, flat, 1, 0)
    for viewer, tool_id, entries, point in (
        (plain, "solar:coordinate", [*time, "Loop…", "Point", "Blink"], [*linked, POINT_CURVES, *cuts]),
        (viewers["map"], "solar:modes", ["Point", "Blink"], linked),
    ):
        actions = tool_menu(viewer, tool_id).actions()[-len(entries) :]
        assert [action.text() for action in actions] == entries
        submenus = [[action.text() for action in action.menu().actions()] for action in actions[-2:]]
        assert submenus == [point, ["Set blink partner here", "Blink", "Blink interval"]]
    panel = [action.text() for action in tool_menu(viewers["map"], "solar:coordinate").actions()]
    assert panel == [*time, "Loop…", "This panel has no slider of time"]
    for tool_id in ("solar:go_to_utc", "solar:point_curves", "solar:blink"):  # found by id, as a button
        assert viewers["map"].toolbar.tools[tool_id].tool_id == tool_id
    point = ["Clear point", POINT_CURVES]
    blink = ["Set blink partner here"]  # and "Blink" once a partner is set
    view = ["Hide axes", "Per-frame limits", "Color bar", "Cursor readout"]
    sky = [*view[:2], "Physical aspect", *view[2:]]  # not along a sit-and-stare raster's exposures or a wavelength
    banded, sky_banded = (["Frame time", *entries[:2], "Wavelength band…", *entries[2:]] for entries in (view, sky))

    def overlaid(entries):
        """``entries`` with "Raster overlays", offered where a raster of the viewer's observation is loaded."""
        return [*entries[:-1], "Raster overlays", entries[-1]]

    # the right-click entries that take the panel's data, those that correct or resample it last, in a submenu
    resample = ["Regrid on time", "Rebin…", "Shift pointing…"]
    on_raster = ["Line maps…", "Detect UV bursts…", "Set rest wavelength…", "Radiometric calibration"]
    on_raster += ["Correct wavelength drift…", "Subtract mean spectrum", *resample]
    on_sji = ["Detect UV bursts…", "Remove dust", "North up", *resample]

    # the cuts on any raster map with a point on its file, the band where wavelength has a slider, a loop where the
    # data's first axis has one
    on_map = [*time, POINT_CURVES, *cuts, *on_raster, "Clear point", *blink, *overlaid(banded)]
    assert offered(viewers["map"]) == on_map
    for panel, analyses, own in ((viewers["spectrogram"], on_raster, view), (viewers["sji"][0], on_sji, sky)):
        shown = [POINT_CURVES, *analyses, "Clear point", *blink, *overlaid(["Frame time", *own])]
        assert offered(panel) == [*time, "Loop…", *shown]
    shown = [POINT_CURVES, *on_raster, "Clear point", *blink, *overlaid(["Frame time", *view])]
    assert offered(viewers["wavelength"]) == [*time, *shown]
    stack_map, scan_map = image(bare_app, stack, 1, 2), image(bare_app, scan, 0, 1)
    assert offered(stack_map) == [*time, "Loop…", *point, *blink, *overlaid(sky_banded)]
    assert offered(scan_map) == [*time, *point, *blink, *overlaid(sky_banded)]
    # no raster of its observation on a SOT cube
    assert offered(image(bare_app, sot, 2, 1)) == [*time, "Loop…", *point, *blink, "Frame time", *sky]
    # nothing of an observation or a time on a plain array
    assert offered(plain) == ["Clear point", *blink, *view]
    menu_action(plain, "Set blink partner here").trigger()
    assert offered(plain) == ["Clear point", *blink, "Blink", *view]
    # "Raster overlays" checked while they show
    overlays = viewers["map"].toolbar.actions["solar:raster_overlays"]
    for checked in (True, False):
        overlays.trigger()
        offered(viewers["map"])
        assert overlays.isChecked() is checked
    # a check that faults, rather than refuses, leaves its entry shown, and running it shows the fault
    with monkeypatch.context() as patch:
        for module in ("tools", "quicklook"):  # the entry's check and its run's
            patch.setattr(f"glue_solar.{module}._check_cut", lambda *args, **kwargs: 1 / 0)
        assert offered(viewers["map"]) == on_map
        errors = refusals(patch)
        menu_action(viewers["map"], "Row at the point").trigger()
        assert errors == ["Could not open the cut\ndivision by zero"]

    def curves(viewer):
        """The windows and channels of the light curves the entry plots, from their labels, '<source> light curve…'."""
        menu_action(viewer, POINT_CURVES).trigger()
        labels = [layer.layer.label for layer in bare_app.viewers[-1][-1].layers if isinstance(layer.layer, Data)]
        collection = bare_app.data_collection
        return [collection[label.split(" light curve")[0]].main_components[0].label for label in labels]

    # the light curves of the windows and slit-jaw images the quicklook shows, not those not shown yet or turned off
    assert curves(viewers["map"]) == ["Si IV 1403", "SJI 1400"]
    panels = panels_list(bare_app)
    for on, expected in ((True, ["C II 1336", "Si IV 1403", "SJI 1400"]), (False, ["Si IV 1403", "SJI 1400"])):
        tick(panels, "C II 1336", on=on)
        panels.apply()  # as the list does at the next turn of the event loop
        assert curves(viewers["map"]) == expected
    # none without a point, nor the cuts
    menu_action(viewers["map"], "Clear point").trigger()
    assert offered(viewers["map"]) == [*time, *on_raster, "Clear point", *blink, *overlaid(banded)]
    # of a point of no quicklook, its own window's and every slit-jaw image's
    other = image(bare_app, raster, 0, 1)
    bare_app.session.edit_subset_mode.edit_subset = [bare_app.data_collection.new_subset_group(label="Other")]
    select_point(other, 3, 10)
    assert curves(other) == ["Si IV 1403", "SJI 2796", "SJI 1400"]
    # the cuts on a scanning raster's or a stack's map once the point is on its file
    for viewer in (scan_map, stack_map):
        select_point(viewer, 2, 40)
        assert [entry for entry in offered(viewer) if entry in cuts] == cuts
    # none on 3824262996's single scan alone, which has no exposures or scans and no slit-jaw image loaded
    [drift] = [path for path in irispy_test_files if "wavelength_drift" in path.name and path.suffix == ".fits"]
    lone = quicklook(bare_app, raster_data([drift]))
    shown = offered(lone["map"])
    assert [entry for entry in shown if entry in (*time, *point, *cuts)] == [*time, *cuts, "Clear point"]


def test_a_slit_jaw_click_outside_a_quicklook_stays_a_slit_jaw_point(app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    app.data_collection.extend([raster, sji])
    image(app, raster, 0, 1)
    select_point(image(app, sji, 2, 1), 10, 20)
    qtbot.wait(20)
    assert app.data_collection.subset_groups[0].subset_state.reference_data is sji


def check_axis_swap(app, data):
    """Swap a map to wavelength against slit: its step slider goes to the point, no wavelength slider moves."""
    app.data_collection.append(data)
    step, slit = data.shape[0] // 2, data.shape[1] // 3
    wavelength = data.shape[2] // 2
    raster_map = image(app, data, 0, 1, (0, 0, wavelength))
    other_map = image(app, data, 0, 1, (0, 0, wavelength - 1))
    select_point(raster_map, step, slit)
    raster_map.state.x_att_world = data.world_component_ids[2]  # what the axis combo does
    assert raster_map.state.x_att is data.pixel_component_ids[2]
    assert raster_map.state.slices == (step, 0, wavelength)
    assert other_map.state.slices == (0, 0, wavelength - 1)


def test_axis_swap_moves_the_step_slider_to_the_point(app, scans):
    check_axis_swap(app, scans[0])


def test_a_second_observation_is_never_coupled(app, scans, irispy_test_files):
    scan, _ = scans
    [other] = raster_data(
        [find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits")],
        ["Si IV 1403"],
    )
    assert describe.observation_key(other) != describe.observation_key(scan)
    app.data_collection.extend([scan, other])
    other_map = image(app, other, 0, 1, (0, 0, 3))
    select_point(image(app, scan, 0, 1), 3, 50)
    other_map.state.x_att_world = other.world_component_ids[2]
    assert other_map.state.slices == (0, 0, 3)


SNS = "iris_l2_20210905_001833_3620258102_{}.fits"
# glue's region selection tools, as an Image viewer has them
SELECT_TOOLS = ["select:rectangle", "select:xrange", "select:yrange", "select:circle", "select:polygon"]


@pytest.fixture
def bare_app(qtbot, monkeypatch):
    """A `bare_app_for` application, with glue's large-data prompt set to fire on any size."""
    monkeypatch.setattr(ProfileViewer, "large_data_size", 1)
    return bare_app_for(qtbot, monkeypatch)


def expected_start(data):
    """The point's first position: the map center, scan 0 of a stack, and the pixel nearest the window's TWAVE."""
    wave = data[data.world_component_ids[-1], (0,) * (data.ndim - 1)] * u.Unit(data.coords.world_axis_units[0])
    wave = wave.to_value(u.AA)
    twaves = [data.meta[f"TWAVE{n}"] for n in range(1, data.meta["NWIN"] + 1)]
    [twave] = [t for t in twaves if wave.min() <= t <= wave.max()]
    center = [n // 2 for n in data.shape[:-1]]
    if data.ndim == 4:
        center[0] = 0
    return (*center, int(np.argmin(np.abs(wave - twave))))


def check_panels(app, viewers, data, rows):
    """Each raster panel shows ``rows[role] = (x, y)`` at the point."""
    [group] = app.session.edit_subset_mode.edit_subset
    point = group.subset_state
    assert group.label == "Point"
    assert point.reference_data is data
    index = tuple(s.start if s.start is not None else viewers["map"].state.slices[i] for i, s in enumerate(point.slices))
    assert index == expected_start(data)
    for role, (x, y) in rows.items():
        state = viewers[role].state
        assert (state.x_att, state.y_att) == (data.pixel_component_ids[x], data.pixel_component_ids[y])
        assert state.slices == index
        assert state.aspect == "auto"
        assert (state.x_min, state.x_max) == (-0.5, data.shape[x] - 0.5)  # the whole axis, not glue's padding
        assert isinstance(viewers[role], QuicklookImageViewer)
        assert [tool for tool in viewers[role].toolbar.tools if tool.startswith("select:")] == SELECT_TOOLS
    assert coordinator(app.data_collection).point is point
    assert viewers["map"].toolbar.active_tool.tool_id == "image:point_selection"
    for viewer in [viewers[role] for role in rows] + viewers["sji"]:
        layer = viewer.state.layers[0]
        assert layer.percentile == 99.5
        assert np.isfinite(layer.v_min)
        assert layer.v_min < layer.v_max
    spectrum = viewers["spectrum"].state
    assert spectrum.function == "mean"
    # the point's own spectrum only: not the whole cube, nor an earlier quicklook's point
    assert [layer.layer for layer in spectrum.layers if layer.visible] == [s for s in group.subsets if s.data is data]
    assert ProfileViewer.large_data_size == 1  # the prompt was skipped for this viewer only
    assert spectrum.x_display_unit == data.coords.world_axis_units[0]  # no display-unit override
    assert spectrum.y_min <= 0 <= spectrum.y_max
    assert [0, 0] in [list(line.get_ydata()) for line in viewers["spectrum"].axes.lines]
    assert data.label not in app.statusBar().currentMessage()  # no note of the spectrum panel's data
    assert set(app.viewers[-1]) == {*[viewers[role] for role in rows], viewers["spectrum"], *viewers["sji"]}


def test_quicklook_of_a_sit_and_stare(bare_app, tmp_path, irispy_test_files):
    rasters = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))])
    sjis = [image_data(find_irispy_test_file(irispy_test_files, SNS.format(f"SJI_{c}_t000"))) for c in (1400, 2796)]
    deconvolved = tmp_path / SNS.format("SJI_2796_t000_deconvolved")
    shutil.copy2(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")), deconvolved)
    sjis.append(image_data(deconvolved))
    viewers = quicklook(bare_app, rasters + sjis[::-1])  # the deconvolved SJI first
    [mg] = [data for data in rasters if data.label.startswith("Mg II k 2796")]
    check_panels(bare_app, viewers, mg, {"map": (0, 1), "spectrogram": (2, 1), "wavelength": (2, 0)})
    assert [viewers[role].state.title for role in ("map", "wavelength")] == [
        "Mg II k 2796 slit vs time",
        "Mg II k 2796 λ–time",
    ]
    # the plain SJI 2796 is shown and the deconvolved one offered
    assert [viewer.state.reference_data for viewer in viewers["sji"]] == sjis[1::-1]
    assert sjis[2].label in bare_app.statusBar().currentMessage()
    for viewer in viewers["sji"]:
        assert viewer.state.aspect == "equal"
        # nor does glue draw, or update, the point's crosshair on a slit-jaw image
        assert [layer for layer in viewer.state.layers if layer.layer.label == "Point"] == []
    assert bare_app.data_collection.external_links  # the datasets were added and linked
    # the stock axis combo still turns the spectrogram into a map and back
    spectrogram = viewers["spectrogram"].state
    spectrogram.x_att_world = mg.world_component_ids[0]
    assert spectrogram.x_att is mg.pixel_component_ids[0]
    spectrogram.x_att_world = mg.world_component_ids[2]
    assert spectrogram.x_att is mg.pixel_component_ids[2]


def test_quicklook_shows_the_chosen_window(bare_app, irispy_test_files):
    rasters = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))])
    viewers = quicklook(bare_app, rasters, window="Si IV 1403")
    assert viewers["map"].state.reference_data.label.startswith("Si IV 1403")
    assert viewers["map"].state.title == "Si IV 1403 slit vs time"


def drawn_ticks(viewer, side):
    """The tick labels WCSAxes draws on ``side`` ('b', 'l', 't' or 'r') of an Image viewer, by axis label."""
    viewer.figure.canvas.draw()
    return {
        coord.get_axislabel(): list(coord._ticklabels.text[side])
        for coords in viewer.axes._all_coords  # the world coordinates and any overlay
        for coord in coords
        if coord.get_ticklabel_visible() and side in coord.get_ticklabel_position() and coord._ticklabels.text.get(side)
    }


def exposure_axis(viewer, label):
    """The exposure-number coordinate the frame-time tool adds to an Image viewer, by its axis label."""
    [coord] = [coord for coords in viewer.axes._all_coords[1:] for coord in coords if coord.get_axislabel() == label]
    return coord


EXPOSURES = "Exposure (acquisition order)"


def check_exposure_axis(viewer, axis, label, exposures):
    """``axis`` shows ``label`` and integer exposure numbers on its near side, and no world coordinate."""
    assert getattr(viewer.state, f"{axis}_axislabel") == label
    ticks = drawn_ticks(viewer, "b" if axis == "x" else "l")
    assert list(ticks) == [label]
    assert len(ticks[label]) >= 2
    assert {int(tick) for tick in ticks[label]} <= set(range(exposures))
    exposure_axis(viewer, label)  # one exposure coordinate, no stale copy


def test_a_sit_and_stare_exposure_axis(bare_app, monkeypatch, irispy_test_files):
    raster, _ = sit_and_stare(irispy_test_files)
    bare_app.resize(1800, 1100)  # rows over about 330 pixels: below, the label along y runs off the panel
    bare_app.show()  # the quicklook's own panel sizes
    viewers = quicklook(bare_app, [raster])
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()  # the panels open without axes: every one's shown
    times = raster[raster.id["Time"]][:, 0, 0]
    first, last = (np.datetime_as_string(t, unit="s") for t in (times[0], times[-1]))
    label = f"{EXPOSURES}\n{first} – {last[11:]} UTC"  # one day

    def check(viewer, axis):
        state = viewer.state
        other = "y" if axis == "x" else "x"
        _, far, other_near, other_far = "btlr" if axis == "x" else "lrbt"
        check_exposure_axis(viewer, axis, label, raster.shape[0])
        # the other axis shows glue's own coordinate and label, on its near side only
        assert list(drawn_ticks(viewer, other_near)) == [getattr(state, f"{other}_axislabel")]
        assert not drawn_ticks(viewer, far)
        assert not drawn_ticks(viewer, other_far)
        # the whole label, with its UTC range, fits the panel along the axis
        box = exposure_axis(viewer, label)._axislabels.get_window_extent()
        (start, end), (low, high) = getattr(box, f"interval{axis}"), getattr(viewer.figure.bbox, f"interval{axis}")
        assert low <= start < end <= high

    check(viewers["map"], "x")
    viewers["map"].state.x_min, viewers["map"].state.x_max = 2.6, 4.4  # zoomed: WCSAxes would move the coordinates
    check(viewers["map"], "x")
    wavelength = viewers["wavelength"]
    check(wavelength, "y")
    wavelength.state.y_min, wavelength.state.y_max = 2.6, 4.4
    check(wavelength, "y")
    coords = wavelength.axes.coords
    wavelength.state.slices = (wavelength.state.slices[0], 5, wavelength.state.slices[2])  # the slit slider
    assert wavelength.axes.coords is not coords  # glue reset the axes
    check(wavelength, "y")
    slit = wavelength.state.y_att_world = raster.world_component_ids[1]  # the axis combo: slit
    assert wavelength.state.y_axislabel == f"{slit.label} [{raster.get_component(slit).units}]"  # glue's, its unit
    assert label not in drawn_ticks(wavelength, "l")
    wavelength.state.y_att_world = raster.world_component_ids[0]
    check(wavelength, "y")
    wavelength.state.x_att_world = raster.world_component_ids[0]  # exposure on x, wavelength on y
    check(wavelength, "x")
    # sizes from the axes options, and colors from the Preferences, as glue gives its own coordinates
    exposures = exposure_axis(wavelength, label)
    wavelength.state.x_axislabel_size = 12
    assert exposures._axislabels.get_size() == 12
    wavelength.state.x_ticklabel_size = 7
    assert exposures._ticklabels.get_size() == 7
    monkeypatch.setitem(settings._members, "FOREGROUND_COLOR", "#ff0000")  # until pytest #15403, merged after 9.2.0
    bare_app.session.hub.broadcast(SettingsChangeMessage(bare_app, ("FOREGROUND_COLOR",)))
    parts = (exposures._axislabels, exposures._ticklabels, exposures._ticks)
    assert {part.get_color() for part in parts} == {"#ff0000"}
    wavelength.state.x_axislabel = "Exposure"  # typed in the axes options
    assert list(drawn_ticks(wavelength, "b")) == ["Exposure"]


def test_a_slit_step_relabels_the_exposure_axis_without_placing_its_ticks(bare_app, monkeypatch, irispy_test_files):
    raster, _ = sit_and_stare(irispy_test_files)
    wavelength = quicklook(bare_app, [raster])["wavelength"]  # exposure on y
    wavelength.toolbar.actions["solar:hide_axes"].trigger()
    label = wavelength.state.y_axislabel
    assert label.startswith(f"{EXPOSURES}\n")
    edit = wavelength.options_widget().ui.axes_editor.ui.text_y_axislabel  # the axes options
    for typed in ("", wavelength.state.y_att_world.label):  # glue's own labels, typed: the exposure label again
        edit.setText(typed)
        edit.editingFinished.emit()
        assert wavelength.state.y_axislabel == edit.text() == label
        assert list(drawn_ticks(wavelength, "l")) == [label]
    calls = count_tick_work(monkeypatch, wavelength.axes)
    for typed in (False, True):
        coords = wavelength.axes.coords
        calls.clear()
        wavelength.state.slices = (wavelength.state.slices[0], 5 + typed, wavelength.state.slices[2])
        assert wavelength.axes.coords is not coords  # glue reset the axes and their labels
        # glue's '' and world labels, and the exposure label again, go on their coordinates, which places
        # no tick until the draw (glue-core alone: 6 set_xlabel and set_ylabel and 28 tick updates)
        assert calls == {}
        assert wavelength.state.y_axislabel == edit.text() == label
        assert list(drawn_ticks(wavelength, "l")) == [label]
        edit.setText("Exposure")  # typed in the axes options: kept until glue resets the axes
        edit.editingFinished.emit()
        assert wavelength.state.y_axislabel == "Exposure"
        assert list(drawn_ticks(wavelength, "l")) == ["Exposure"]


def test_a_rolled_sit_and_stare_slit_gives_the_angle_along_it(bare_app, tmp_path, irispy_test_files):
    # on a slit rolled 90°, the readout and the slit axis give the longitude, which changes along it, by its own
    # name; glue maps the axis to the latitude, which does not
    path = tmp_path / SNS.format("raster_t000_r00000")
    with fits.open(find_irispy_test_file(irispy_test_files, path.name)) as hdulist:
        aux = hdulist[-2]  # before the Level 1 file names
        for card, value in (("PC3_2IX", 1), ("PC2_3IX", -1), ("PC2_2IX", 0)):
            aux.data[:, aux.header[card]] = value
        hdulist.writeto(path)
    [raster] = raster_data([path], ["Si IV 1403"])
    raster_map = quicklook(bare_app, [raster])["map"]  # exposures along x
    raster_map.toolbar.actions["solar:hide_axes"].trigger()  # the panels open without axes
    label = "Helioprojective Longitude [arcsec]"
    _, _, lon = raster.coords.pixel_to_world_values(0, [0, 39], 2)

    def check(axis, side, ends):
        assert getattr(raster_map.state, f"{axis}_axislabel") == label
        ticks = drawn_ticks(raster_map, side)
        assert list(ticks) == [label]
        assert len(ticks[label]) >= 2
        readouts = [raster_map.axes.format_coord(x, y).split(" (world)")[0] for x, y in ends]
        assert readouts == [f'lon {angle:.2f}"' for angle in lon]

    check("y", "l", [(2, 0), (2, 39)])
    state = raster_map.state
    state.x_att, state.y_att = raster.pixel_component_ids[1], raster.pixel_component_ids[0]  # the slit across
    check("x", "b", [(0, 2), (39, 2)])
    plain = bare_app.new_data_viewer(ImageViewer, data=raster)  # glue's labels, without their units
    plain.state.x_att, plain.state.y_att = raster.pixel_component_ids[0], raster.pixel_component_ids[1]
    assert list(drawn_ticks(plain, "l")) == [plain.state.y_axislabel] == ["Helioprojective Longitude"]


def test_the_quicklook_axes_give_their_units(bare_app, qtbot, irispy_test_files):
    """
    The quicklook's axes give their units: the spectrum panel's wavelength, in its display unit too, and values,
    an Image panel's world coordinates once its axes show, and the light curves' values against Time.
    """
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    spectrum = viewers["spectrum"].state
    unit = raster.get_component(raster.main_components[0]).units
    assert (spectrum.x_axislabel, spectrum.y_axislabel) == ("Wavelength [Angstrom]", f"Data values [{unit}]")
    spectrum.x_display_unit = "nm"
    assert spectrum.x_axislabel == "Wavelength [nm]"
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()  # the panels open without axes
    assert viewers["sji"][0].state.x_axislabel == "Helioprojective Longitude [arcsec]"
    menu_action(viewers["map"], POINT_CURVES).trigger()
    plot = bare_app.viewers[-1][-1]
    qtbot.waitUntil(lambda: bool(markers(bare_app)))  # glue labels the plot again as the exposure's subset joins
    assert (plot.state.x_axislabel, plot.state.y_axislabel) == ("Time from 2021-09-05", "DN / s")


def test_the_quicklook_panels_status_lines_are_short(bare_app, irispy_test_files):
    """
    A quicklook panel's status line has no mouse-mode hint, which its frame time clipped and glue's own gives, and gives
    the wavelength and the frame's time of day; the quicklook leaves no note of its spectrum panel in the status bar.
    """
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    raster_map = viewers["map"]
    for mode in ("select:polygon", MeasureTool.tool_id, "image:point_selection"):  # glue's and glue-solar's own
        raster_map.toolbar.active_tool = mode
        assert raster_map.statusBar().currentMessage() == ""
        # but Pixel's, the mode on while no other is, so that glue's status line is free for other messages
        hint = "" if mode == "image:point_selection" else raster_map.toolbar.active_tool.status_tip
        assert bare_app.statusBar().currentMessage() == hint
    raster_map.set_status("readout")  # other messages, such as the cursor readout's
    assert raster_map.statusBar().currentMessage() == "readout"
    plain = bare_app.new_data_viewer(ImageViewer, data=raster)  # outside a quicklook, glue-qt's hint stays
    plain.toolbar.active_tool = "image:point_selection"
    assert plain.statusBar().currentMessage() == plain.toolbar.active_tool.status_tip
    frame = viewers["sji"][0].state.slices[0]
    clock = np.datetime_as_string(sji[sji.id["Time"]][frame, 0, 0], unit="s")[11:]
    # the exposure after the time sync, which a slit-jaw panel, narrow beside three others, cut
    at, sync, exposure = readout(viewers["sji"][0]).split(" · ")
    assert (at, "Δt" in sync, exposure[:4]) == (clock, True, "exp ")
    waves, state = describe.wavelengths(raster)[0], raster_map.state
    assert readout(raster_map).startswith(f"{waves[state.slices[2]]:.2f} Å · ")
    assert "Å" not in readout(viewers["spectrogram"])  # along its x axis
    state.slices = (0, 0, AggregateSlice(slice(10, 21), 15, np.mean))
    assert readout(raster_map).startswith(f"{waves[10]:.2f}–{waves[20]:.2f} Å · ")
    assert bare_app.statusBar().currentMessage() == ""


def test_the_frame_time_stands_clear_of_the_text_under_the_mouse(bare_app, irispy_test_files):
    viewers = quicklook(bare_app, sit_and_stare(irispy_test_files))
    viewer = viewers["map"]
    bar, label = viewer.statusBar(), viewer.toolbar.tools["solar:frame_time"].label
    bare_app.show()
    bar.showMessage("8" * 1000)  # Qt cuts it at the label
    image = bar.grab().toImage()
    ratio, row = image.devicePixelRatio(), range(image.height())
    gap = range(round(label.x() * ratio), round((label.x() + 10) * ratio))
    assert len({image.pixel(x, y) for x in gap for y in row[len(row) // 4 : -len(row) // 4]}) == 1  # blank


def test_the_frame_time_reads_one_exposure_a_frame(bare_app, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    [sji_viewer] = quicklook(bare_app, [raster, sji])["sji"]
    read, nanmin = [], np.nanmin
    monkeypatch.setattr(np, "nanmin", lambda values: read.append(values.size) or nanmin(values))
    sji_viewer.toolbar.tools["solar:frame_time"]._refresh()
    # not one a pixel, which took 37 ms a slider step on a 4096 x 4096 frame
    assert read == [1]
    assert " · exp " in readout(sji_viewer)


def test_a_cube_whose_wavelength_varies_along_two_axes_opens_in_an_image_viewer(bare_app):
    # its frame time asked for the wavelength of its one slider, and glue opened no viewer
    wcs = WCS(naxis=3)
    wcs.wcs.ctype, wcs.wcs.cunit = ["LINEAR", "LINEAR", "WAVE"], ["", "", "m"]
    wcs.wcs.crval, wcs.wcs.cdelt = [0, 0, 656.3e-9], [1, 1, 1e-10]
    readouts = []
    for tilt in (0, 0.1):  # of the wavelength along x
        wcs.wcs.pc = [[1, 0, 0], [0, 1, 0], [tilt, 0, 1]]
        data = Data(label=f"tilt {tilt}", flux=np.ones((4, 5, 6)), coords=wcs.deepcopy())
        data.add_component(DateTimeComponent(np.full(data.shape, np.datetime64("2020-01-01T17:19:13", "ns"))), "Time")
        bare_app.data_collection.append(data)
        readouts.append(readout(image(bare_app, data, 2, 1, slices=(1, 0, 0))))
    assert readouts == ["6565.00 Å · 17:19:13", "17:19:13"]


def test_a_raster_without_its_times_still_gives_the_wavelength_shown(bare_app, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    bare_app.data_collection.extend([raster, sji])
    viewer = image(bare_app, raster, 0, 1, slices=(0, 0, 5))
    wavelength = f"{wavelengths(raster)[5]:.2f} Å"
    assert readout(viewer).startswith(f"{wavelength} · ")
    raster.remove_component(raster.id["Time"])  # as glue's dialog of components does
    viewer.state.slices = (0, 0, 6)
    assert readout(viewer) == f"{wavelengths(raster)[6]:.2f} Å"
    assert "Frame time" in offered(viewer)  # which hides it
    # the viewer turned to other data keeps nothing of it, as it may be removed
    viewer.add_data(sji)
    viewer.state.reference_data = sji
    assert raster not in viewer.toolbar.tools["solar:frame_time"]._waves


def test_the_time_sync_reads_plainly(bare_app, qtbot, irispy_test_files):
    """
    The Coordinate and View menus, the frame time, the Point window and the light curves' exposure subset say which
    dataset leads the time, in plain words, not 'time master'.
    """
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    sji_viewer = viewers["sji"][0]
    texts = []
    for menu in ("solar:coordinate", "solar:view"):
        button = sji_viewer.toolbar.widgetForAction(sji_viewer.toolbar.actions[menu])
        texts += [text for action in menu_actions(button.menu()) for text in (action.text(), action.toolTip())]
    assert "Go to UTC…" in texts
    assert not [text for text in texts if "master" in text.lower()]
    lead(sji_viewer)
    window = point_window(bare_app)
    settle(qtbot, window)
    assert leads() in readout(sji_viewer).split(" · ")
    assert leads() in [row[-1] for row in rows(window)]
    menu_action(viewers["map"], POINT_CURVES).trigger()
    qtbot.waitUntil(lambda: bool(markers(bare_app)))
    assert not [group for group in bare_app.data_collection.subset_groups if "master" in group.label.lower()]


def crosshair(viewer):
    """Where the Point's crosshair shows in an Image viewer, or None."""
    [artist] = [artist for artist in viewer.layers if artist.layer.label == "Point"]
    if not (artist._line_x.get_visible() or artist._line_y.get_visible()):
        return None
    return artist._line_x.get_xdata()[0], artist._line_y.get_ydata()[0]


def test_no_crosshair_where_the_point_has_no_position(bare_app, irispy_test_files):
    import inspect

    from glue.viewers.image.layer_artist import ImageSubsetLayerArtist

    from glue_solar import glue_patches

    installed = ImageSubsetLayerArtist._update_visual_attributes is glue_patches._update_visual_attributes
    assert installed == glue_patches.needs_crosshair_workaround()  # probes glue's own method
    assert not glue_patches.needs_crosshair_workaround(glue_patches._update_visual_attributes)
    # a private method: pin its signature on the released baseline
    parameters = inspect.signature(glue_patches._original_update_visual_attributes).parameters
    assert list(parameters) == ["self", "redraw"]

    raster, _ = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster])
    [group] = bare_app.session.edit_subset_mode.edit_subset
    exposure, slit, _ = (s.start for s in group.subset_state.slices)
    assert crosshair(viewers["map"]) == (exposure, slit)
    # the point is free in wavelength: glue-core alone draws these at (0, 0)
    panels = [viewers[role] for role in ("spectrogram", "wavelength")]
    assert [crosshair(viewer) for viewer in panels] == [None, None]
    viewers["wavelength"].state.slices = (exposure, 5, viewers["wavelength"].state.slices[2])  # moves the point
    assert crosshair(viewers["map"]) == (exposure, 5)
    for viewer in panels:
        [layer] = [layer for layer in viewer.state.layers if layer.layer.label == "Point"]
        layer.visible = False
        layer.visible = True  # glue updates only the visual attributes
        assert crosshair(viewer) is None


def test_quicklook_of_a_raster_and_of_a_stack(bare_app, scans):
    scan, stack = scans
    viewers = quicklook(bare_app, [scan])
    check_panels(bare_app, viewers, scan, {"map": (0, 1), "spectrogram": (2, 1), "wavelength": (2, 0)})
    assert viewers["wavelength"].state.title == "C II 1336 λ–step"
    # a scanning raster's steps are places on the Sun: glue's own label, with its unit
    assert viewers["map"].state.x_axislabel == f"{scan.world_component_ids[0].label} [arcsec]"
    viewers = quicklook(bare_app, [scan, stack])  # a stack of the window is shown rather than one scan
    check_panels(bare_app, viewers, stack, {"map": (1, 2), "spectrogram": (3, 2), "wavelength": (3, 0)})
    assert viewers["map"].state.slices[0] == 0


def test_quicklook_adds_its_datasets_in_one_link_update(bare_app, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    sjis = [sji, image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")))]
    collection = bare_app.data_collection
    updates = []
    update = LinkManager.update_externally_derivable_components

    def counted(self, *args, **kwargs):
        updates.append(len(collection))
        return update(self, *args, **kwargs)

    monkeypatch.setattr(LinkManager, "update_externally_derivable_components", counted)
    quicklook(bare_app, [raster, *sjis, raster])
    # each update pairs every two datasets: one for the three, and one for the links between them
    assert updates == [3, 3]
    assert list(collection) == [raster, *sjis]
    assert len(collection.external_links) == 4  # each slit-jaw's longitude and latitude to the raster's
    updates.clear()
    quicklook(bare_app, [raster, *sjis])  # already added and linked
    assert updates == []


def test_quicklook_fits_a_spectrum_computed_on_a_thread(bare_app, qtbot, monkeypatch, irispy_test_files):
    # glue computes the profiles of cubes above 1e7 elements on a worker thread
    monkeypatch.setattr(Data, "size", property(lambda self: 10**8))
    rasters = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["Si IV 1403"])
    spectrum = quicklook(bare_app, rasters)["spectrum"].state
    [point] = [layer for layer in spectrum.layers if layer.visible]
    qtbot.waitUntil(lambda: point.profile is not None and spectrum.y_max != 1, timeout=10000)
    _, values = point.profile
    assert (spectrum.y_min, spectrum.y_max) == (np.nanmin(values), np.nanmax(values))


def test_a_point_moved_as_a_region_s_spectrum_is_computed_leaves_it_to_its_thread(
    bare_app, qtbot, monkeypatch, irispy_test_files
):
    # the fit of the point's new spectrum read the regions' too, computing them again with the window frozen
    monkeypatch.setattr(Data, "size", property(lambda self: 10**8))
    rasters = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["Si IV 1403"])
    viewers = quicklook(bare_app, rasters)
    spectrum, collection = viewers["spectrum"].state, bare_app.data_collection
    qtbot.waitUntil(lambda: spectrum.y_max != 1)
    computed, release, broken, compute = [], threading.Event(), [], Data.compute_statistic

    def slow(self, *args, subset_state=None, **kwargs):
        if any(subset_state is group.subset_state for group in collection.subset_groups[1:]):
            # by the fit: glue itself computes one on this thread that it emptied just as its worker ended
            computed.append(any(frame.name == "_refit" for frame in traceback.extract_stack()))
            computed[-1] or release.wait(20)
            if broken:
                raise OSError("file gone")
        return compute(self, *args, subset_state=subset_state, **kwargs)

    monkeypatch.setattr(Data, "compute_statistic", slow)
    viewers["map"].apply_roi(RectangularROI(1.5, 3.5, 5.5, 9.5))
    qtbot.waitUntil(lambda: computed == [False])
    [point] = [layer for layer in spectrum.layers if layer.layer.label == "Point"]
    before = point.profile[1]
    select_point(viewers["map"], 100, 3)
    qtbot.waitUntil(lambda: point._profile_cache is not None and not np.array_equal(point.profile[1], before))
    qtbot.wait(200)  # its worker's end, which fits the panel
    assert computed == [False]
    release.set()

    def fitted(count):
        """Whether the panel's range is that of the ``count`` spectra it shows."""
        profiles = [layer._profile_cache for layer in spectrum.layers if layer.visible]
        if len(profiles) != count or any(profile is None for profile in profiles):
            return False
        return spectrum.y_max == max(np.nanmax(values) for _, values in profiles)

    qtbot.waitUntil(lambda: fitted(2))
    # glue empties the spectra there as it adds another region's
    viewers["map"].apply_roi(RectangularROI(20.5, 30.5, 5.5, 9.5))
    qtbot.waitUntil(lambda: fitted(3))
    select_point(viewers["map"], 40, 12)
    qtbot.waitUntil(lambda: fitted(3) and spectrum.y_max != before.max())
    assert True not in computed
    # one that cannot be computed is not asked for over and over, nor by the fit, and the point's still fits
    broken.append(True)
    viewers["map"].apply_roi(RectangularROI(40.5, 50.5, 5.5, 9.5))

    def left_alone():
        asked = computed.count(False)
        qtbot.wait(500)
        return computed.count(False) == asked

    qtbot.waitUntil(left_alone, timeout=20000)
    select_point(viewers["map"], 100, 3)
    qtbot.waitUntil(lambda: point._profile_cache is not None and spectrum.y_max == np.nanmax(point.profile[1]))
    assert True not in computed
    # nor is one that its worker computes during the fit dropped
    [failed, *_] = [layer for layer in spectrum.layers if layer.visible and layer._profile_cache is None]
    reset_limits, found = spectrum.reset_limits, point.profile
    monkeypatch.setattr(spectrum, "reset_limits", lambda: (reset_limits(), setattr(failed, "_profile_cache", found)))
    _refit(viewers["spectrum"])
    assert failed._profile_cache is found


def cube_on(app, data):
    """A cube 'other' of no instrument on the pixels of ``data``, linked, so that its spectrum panel can profile it."""
    other = Data(label="other", flux=np.ones(data.shape))
    app.data_collection.append(other)
    app.data_collection.add_link([LinkSame(*ids) for ids in zip(data.pixel_component_ids, other.pixel_component_ids)])
    return other


def whole_profiles(monkeypatch):
    """A list that grows by a dataset's label at each profile glue computes of the whole of it, not of a subset."""
    whole, compute = [], Data.compute_statistic

    def counted(self, *args, **kwargs):
        if kwargs.get("axis") is not None and kwargs.get("subset_state") is None:
            whole.append(self.label)
        return compute(self, *args, **kwargs)

    monkeypatch.setattr(Data, "compute_statistic", counted)
    return whole


def test_the_spectrum_panel_never_profiles_the_whole_cube(bare_app, qtbot, monkeypatch, scans):
    # glue would compute the mean spectrum of the whole cube for a layer that is only hidden again
    whole = whole_profiles(monkeypatch)
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    select_point(viewers["map"], 1, 30)
    qtbot.wait(50)
    assert whole == []
    [cube] = [layer for layer in viewers["spectrum"].state.layers if layer.layer is scan]
    assert not cube.visible
    # what is added later is asked about, as in any Profile viewer: a cube of another instrument is then hidden, and
    # the raster added again shows as glue adds it
    asked = []
    monkeypatch.setattr(ProfileViewer, "warn", lambda self, title, *args, **kwargs: asked.append(title) or True)
    viewers["spectrum"].add_data(cube_on(bare_app, scan))
    assert (asked, whole) == (["Add large data set?"], [])
    viewers["spectrum"].remove_data(scan)
    viewers["spectrum"].add_data(scan)
    visible = {layer.layer.label: layer.visible for layer in viewers["spectrum"].state.layers}
    assert (visible["other"], visible[scan.label], len(asked)) == (False, True, 2)


def test_the_spectrum_panel_saves_profiles_naming_no_layer_it_hides(bare_app, monkeypatch, tmp_path, irispy_test_files):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["Si IV 1403"])
    bare_app.data_collection.append(raster)
    other = PixelSubsetState(raster, [slice(0, 1), slice(0, 1), slice(None)])
    bare_app.data_collection.new_subset_group(label="Other", subset_state=other)
    spectrum = quicklook(bare_app, [raster])["spectrum"]
    path = tmp_path / "profiles.ecsv"
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    [tool] = [tool for tool in spectrum.toolbar.tools["save"].subtools if tool.tool_id == "solar:save_profile"]
    spectrum.state.normalize = True
    # the raster's own layer and another subset, hidden by glue-solar: named nowhere, even once shown and hidden again
    hidden = [layer for layer in spectrum.state.layers if not layer.visible]
    assert {layer.layer.label for layer in hidden} == {raster.label, "Other"}
    for layer in hidden:
        layer.visible = True
        layer.visible = False
    tool.activate()
    table = Table.read(path, format="ascii.ecsv")
    assert table.colnames == [f"Point_{kind}" for kind in ("x", "y", "y_normalized", "lon", "lat")]
    assert table["Point_y"].unit == raster.get_component(raster.main_components[0]).units
    assert "Left out" not in bare_app.statusBar().currentMessage()


def drawn_tick_labels(monkeypatch, viewer):
    """The text and window extent of every tick label the viewer draws."""
    drawn, draw = [], Text.draw

    def spy(self, renderer):
        draw(self, renderer)
        if isinstance(self, TickLabels) and self.get_visible() and self.get_text():
            drawn.append((self.get_text(), self.get_window_extent(renderer)))

    with monkeypatch.context() as patch:
        patch.setattr(Text, "draw", spy)
        viewer.figure.canvas.draw()
    return drawn


@pytest.mark.remote_data
def test_quicklook_of_a_full_raster(bare_app, monkeypatch, irispy_data):
    [data] = raster_data([irispy_data("iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz")])
    viewers = quicklook(bare_app, [data])
    check_panels(bare_app, viewers, data, {"map": (0, 1), "spectrogram": (2, 1), "wavelength": (2, 0)})
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()
    for role in ("map", "spectrogram", "wavelength"):  # no tick label over another or off the panel
        drawn = drawn_tick_labels(monkeypatch, viewers[role])
        width, height = viewers[role].figure.canvas.get_width_height()
        assert all(0 <= box.x0 and box.x1 <= width and 0 <= box.y0 and box.y1 <= height for _, box in drawn)
        boxes = [box for _, box in drawn]
        assert not [(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:] if a.overlaps(b)], role


def test_the_readout_names_the_scan(bare_app, scans):
    # '1333.507 Å 1.0 · -494.0 km / s' left a reader to guess what the 1.0 is
    panel = quicklook(bare_app, [scans[1]])["wavelength"]
    panel.figure.canvas.draw()
    assert " Å scan 1.0 · " in panel.toolbar.tools["solar:cursor_readout"].describe(3, 1)


def test_raster_panels_show_wavelengths_in_angstrom(bare_app, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    wave = wavelengths(scan)
    k = viewers["map"].state.slices[2]
    [slider] = [w.state for w in viewers["map"].options_widget().findChildren(SliceWidget) if w.state.slider_unit]
    assert slider.slider_unit == "Angstrom"
    decimals = len(slider.slider_label.partition(".")[2])  # as few as tell every wavelength apart
    assert abs(float(slider.slider_label) - wave[k]) <= 0.5 * 10.0**-decimals
    spectrum = viewers["spectrum"].state
    assert spectrum.x_display_unit == "Angstrom"
    [x] = [layer.profile[0] for layer in spectrum.layers if layer.visible]
    np.testing.assert_allclose(x, wave, rtol=0, atol=1e-6)
    panel = viewers["wavelength"]
    panel.figure.canvas.draw()
    [shown] = re.findall(r"(\S+) Å", panel.toolbar.tools["solar:cursor_readout"].describe(k, 3))
    decimals = len(shown.partition(".")[2])
    assert abs(float(shown) - wave[k]) <= 0.5 * 10.0**-decimals


def tick_label_sides(viewer):
    """The tick label positions of the viewer's longitude and latitude, by name, after a draw."""
    viewer.figure.canvas.draw()
    return {c.default_label: c.get_ticklabel_position() for c in viewer.axes.coords if c.coord_type != "scalar"}


def test_flat_helioprojective_coordinates_have_no_tick_labels(bare_app, scans):
    # latitude along the steps jitters back and forth across each tick value, and WCSAxes labels every crossing
    scan, stack = scans
    viewers = quicklook(bare_app, [scan])
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()
    sides = tick_label_sides(viewers["wavelength"])
    assert sides == {"Helioprojective Latitude": [], "Helioprojective Longitude": ["l", "#"]}
    assert tick_label_sides(viewers["spectrogram"])["Helioprojective Longitude"] == []
    assert [] not in tick_label_sides(viewers["map"]).values()
    viewers["wavelength"].state.slices = (0, 3, 0)  # a slit step resets the axes
    assert tick_label_sides(viewers["wavelength"])["Helioprojective Latitude"] == []
    # a stack's λ–scan panel: each scan's pointing moves both angles, which leave the scan its own axis
    viewers = quicklook(bare_app, [stack])
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()
    assert tick_label_sides(viewers["wavelength"]) == {"Helioprojective Latitude": [], "Helioprojective Longitude": []}
    assert [] not in tick_label_sides(viewers["map"]).values()


def test_a_map_keeps_the_tick_labels_of_both_angles(bare_app):
    # a narrow strip: with no other coordinate beside them, both angles change across the image, however narrow
    wcs = WCS(naxis=2)
    wcs.wcs.ctype, wcs.wcs.cunit = ["HPLN-TAN", "HPLT-TAN"], ["arcsec"] * 2
    wcs.wcs.crval, wcs.wcs.cdelt, wcs.wcs.crpix = [10, 20], [0.6] * 2, [10, 250]
    data = Data(label="map", flux=np.zeros((500, 20)), coords=wcs)
    bare_app.data_collection.append(data)
    assert [] not in tick_label_sides(bare_app.new_data_viewer(ImageViewer, data=data)).values()


def test_a_flat_longitude_across_0_has_no_tick_labels(bare_app):
    # a FITS WCS gives longitudes from 0° to 360°: a slit at Tx = 0 rolled by 1° must not look 360° wide in longitude
    wcs = WCS(naxis=3)
    wcs.wcs.ctype, wcs.wcs.cunit = ["HPLN-TAN", "HPLT-TAN", "TIME"], ["arcsec", "arcsec", "s"]
    wcs.wcs.crpix, wcs.wcs.cdelt, wcs.wcs.crval = [3, 50, 1], [0.6, 0.6, 10], [0, 20, 0]
    roll = np.deg2rad(1)
    wcs.wcs.pc = [[np.cos(roll), -np.sin(roll), 0], [np.sin(roll), np.cos(roll), 0], [0, 0, 1]]
    data = Data(label="raster", flux=np.zeros((40, 100, 5)), coords=wcs)
    bare_app.data_collection.append(data)
    sides = tick_label_sides(image(bare_app, data, 0, 1, (0, 0, 2)))  # the slit at Tx = 0 against time
    assert sides == {"custom:pos.helioprojective.lat": ["l", "#"], "custom:pos.helioprojective.lon": []}


def test_a_flat_latitude_beside_corners_off_the_sky_has_no_tick_labels(bare_app):
    # an all-sky image has no coordinates in its corners, which must not hide how far its longitude goes
    wcs = WCS(naxis=3)
    wcs.wcs.ctype, wcs.wcs.cunit = ["GLON-AIT", "GLAT-AIT", "VRAD"], ["deg", "deg", "m/s"]
    wcs.wcs.crpix, wcs.wcs.cdelt = [90.5, 1, 1], [-2, 2, 1000]
    data = Data(label="cube", flux=np.zeros((5, 45, 180)), coords=wcs)
    bare_app.data_collection.append(data)
    sides = tick_label_sides(image(bare_app, data, 2, 0))  # longitude against velocity along the equator
    assert sides == {"pos.galactic.lon": ["b", "#"], "pos.galactic.lat": []}


def test_quicklook_without_a_raster(bare_app, irispy_test_files):
    sjis = [image_data(find_irispy_test_file(irispy_test_files, SNS.format(f"SJI_{c}_t000"))) for c in (1400, 2796)]
    viewers = quicklook(bare_app, sjis)
    assert viewers.keys() == {"sji", "windows"}
    assert viewers["windows"] == []
    assert [viewer.state.reference_data for viewer in viewers["sji"]] == sjis


def test_slit_jaw_images_alone_step_together_from_a_key_the_time_menu_or_a_slider(
    bare_app, qtbot, monkeypatch, irispy_test_files
):
    # the slider's buttons moved both, the keys and the menu the panel's own alone, until a slider was used
    first, second = slit_jaws(irispy_test_files)
    times, coord = describe.times(first, None), coordinator(bare_app.data_collection)
    type_in_dialog(monkeypatch, utc(times[1]))
    for step in (
        lambda viewer: press(viewer, Qt.Key_F),
        lambda viewer: menu_action(viewer, "Step on\tF").trigger(),
        lambda viewer: menu_action(viewer, "Go to UTC…").trigger(),
        lambda viewer: viewer.options_widget().slice_helper._sliders[0].button_next.click(),
    ):
        viewers = quicklook(bare_app, [first, second])
        assert coord._master(describe.observation_key(first)) is None
        bare_app.current_tab.setActiveSubWindow(viewers["sji"][0].parent())
        step(viewers["sji"][0])
        qtbot.wait(20)
        frames = [viewer.state.slices[0] for viewer in viewers["sji"]]
        assert (coord._master(describe.observation_key(first)), frames) == (first, [1, nearest_frame(second, times[1])])
        coord.masters.clear()
        for viewer in viewers["sji"]:
            viewer.close(warn=False)


def test_quicklook_reports_a_spectrum_it_could_not_add(bare_app, monkeypatch, scans):
    monkeypatch.setattr(ProfileViewer, "add_data", lambda self, data: False)
    viewers = quicklook(bare_app, [scans[0]])
    assert "could not add" in bare_app.statusBar().currentMessage()
    assert viewers["map"].toolbar.active_tool.tool_id == "image:point_selection"


def test_each_quicklook_edits_its_own_point(bare_app, scans):
    scan, stack = scans
    first = quicklook(bare_app, [scan])
    first_tab = bare_app.tab_count - 1
    [first_point] = bare_app.session.edit_subset_mode.edit_subset
    mine = bare_app.data_collection.new_subset_group(label="mine", subset_state=SubsetState())
    second = quicklook(bare_app, [stack])
    [second_point] = bare_app.session.edit_subset_mode.edit_subset
    assert second_point is not first_point
    # not even as hidden layers, which glue would still update and redraw at each move
    for viewer in (*[first[role] for role in ("map", "spectrogram", "wavelength", "spectrum")], *second["sji"]):
        assert not [layer for layer in viewer.state.layers if layer.layer in second_point.subsets]
    for role in ("map", "spectrum"):
        # another subset is only hidden
        subsets = [layer for layer in second[role].state.layers if hasattr(layer.layer, "group")]
        assert {layer.layer.group: layer.visible for layer in subsets} == {second_point: True, mine: False}
    bare_app.tab_widget.setCurrentIndex(first_tab)
    assert bare_app.session.edit_subset_mode.edit_subset == [first_point]


@pytest.mark.parametrize("hovered", [False, True], ids=["Pixel", "Follow/lock"])
def test_a_pixel_click_moves_the_point_with_a_dataset_selected(bare_app, qtbot, scans, hovered):
    # glue-qt's data collection empties the edit subset as a dataset is selected there, as for an analysis, and a
    # Pixel click made a new subset, as did the mouse moving in Follow/lock, which then followed it
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    [point] = mode.edit_subset
    if hovered:
        follow(viewers["map"])
    bare_app._layer_widget.ui.layerTree.set_selected_layers([scan])
    assert mode.edit_subset == []
    if hovered:
        hover(qtbot, viewers["map"], 1, 30)
    else:
        select_point(viewers["map"], 1, 30)
    assert [s.start for s in point.subset_state.slices[:2]] == [1, 30]
    assert (mode.edit_subset, collection.subset_groups) == ([point], (point,))
    assert bare_app._layer_widget.selected_layers() == [point]


def test_a_pixel_click_on_an_analysis_s_map_moves_the_point_to_its_step_slit_and_scan(bare_app, qtbot, scans):
    # the map has no wavelength: the point stayed a selection on it, which emptied the Point window
    for raster, scan in zip(scans, ([], [2])):
        viewers = quicklook(bare_app, [raster])
        collection, [point] = bare_app.data_collection, bare_app.session.edit_subset_mode.edit_subset
        maps = analysis.dataset(raster, f"{raster.label} maps")
        maps.add_component(np.zeros(raster.shape[:-1]), "map")
        collection.append(maps)
        viewer = analysis.view(collection, maps)
        if scan:
            viewer.state.slices = (*scan, 0, 0)
        select_point(viewer, 1, 30)
        assert point.subset_state.reference_data is raster
        assert [s.start for s in point.subset_state.slices] == [*scan, 1, 30, None]
        assert crosshair(viewers["map"]) == crosshair(viewer) == (1, 30)
        assert [int(i) for i in viewers["spectrogram"].state.slices[:-2]] == [*scan, 1]
        table = next(t for t in bare_app.findChildren(_PointWindow) if t.item(0, 0).text() == raster.label)
        qtbot.waitUntil(lambda: "step 1, slit 30" in table.item(0, 1).text())
        bare_app.session.command_stack.undo()
        assert [s.start for s in point.subset_state.slices[-3:-1]] == [n // 2 for n in raster.shape[-3:-1]]


def test_an_added_dataset_leaves_none_create_new_as_the_active_subset(bare_app, scans):
    scan, _ = scans
    quicklook(bare_app, [scan])
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    [point], added = collection.subset_groups, Data(label="added", x=[1, 2])
    moved = point.subset_state
    viewer = bare_app.new_data_viewer(ImageViewer, data=scan)  # glue's own
    mode.edit_subset = []  # glue's "None/Create New"
    with collection.hub.delay_callbacks():
        collection.append(added)
    assert mode.edit_subset == []
    viewer.apply_roi(RectangularROI(0.5, 2.5, 10.5, 20.5))
    [_, region] = collection.subset_groups
    assert (point.subset_state, mode.edit_subset) == (moved, [region])
    tree = bare_app._layer_widget
    tree.ui.layerTree.set_selected_layers([added])
    collection.append(added)  # there already
    assert tree.selected_layers() == [added]
    scan.new_subset(label="another plugin's own")  # of no group, so not in the data list
    assert (tree.selected_layers(), mode.edit_subset) == ([added], [])


def test_an_added_dataset_or_a_deleted_region_leaves_the_point_to_the_next_click(bare_app, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    [point] = mode.edit_subset
    viewers["map"].apply_roi(RectangularROI(0.5, 2.5, 10.5, 20.5))
    [_, region] = collection.subset_groups
    drawn = region.subset_state
    collection.append(Data(label="result", x=[1, 2]))  # an analysis's or a file's: glue-qt picks the last group then
    assert mode.edit_subset == [point]
    select_point(viewers["map"], 1, 30)
    assert region.subset_state is drawn
    assert [s.start for s in point.subset_state.slices[:2]] == [1, 30]
    bare_app._layer_widget.ui.layerTree.set_selected_layers([scan])  # as for an analysis, which empties it
    collection.append(Data(label="another", x=[1, 2]))
    assert (mode.edit_subset, bare_app._layer_widget.selected_layers()) == ([], [scan])
    viewers["map"].toolbar.active_tool = "select:rectangle"
    for name, x, y in (("button_press", 0.5, 30.5), ("motion_notify", 1.5, 35), ("button_release", 2.5, 40.5)):
        mouse(viewers["map"], f"{name}_event", x, y)
    [*_, second] = collection.subset_groups
    drawn = second.subset_state
    select_point(viewers["map"], 1, 32)
    assert (second.subset_state is drawn, len(collection.subset_groups)) == (True, 3)
    assert [s.start for s in point.subset_state.slices[:2]] == [1, 32]
    collection.remove_subset_group(second)
    collection.remove_subset_group(region)  # which leaves glue-qt no edit subset, and nothing selected
    select_point(viewers["map"], 0, 31)
    assert [s.start for s in point.subset_state.slices[:2]] == [0, 31]
    assert (mode.edit_subset, collection.subset_groups) == ([point], (point,))


def test_a_stacks_spectrum_panel_says_how_the_scans_a_region_covers_are_collapsed(bare_app, scans):
    for data, on_stack in zip(scans, (False, True)):
        viewers = quicklook(bare_app, [data])
        spectrum = viewers["spectrum"]

        def notes():
            texts = [text for text in spectrum.axes.texts if text.get_visible()]
            return [text.get_text() for text in texts if text.get_text().startswith("region")]

        assert notes() == []  # with the point alone
        viewers["map"].apply_roi(RectangularROI(0.5, 2.5, 10.5, 20.5))
        assert notes() == ["region: mean of every scan it covers"] * on_stack
        spectrum.state.function = "median"
        median = ["region: median of every scan it covers"] * on_stack
        assert notes() == median
        bare_app.session.command_stack.undo()
        assert notes() == []
        subset = data.new_subset()  # a script's, of no group, and empty
        assert notes() == []
        subset.subset_state = data.pixel_component_ids[-2] > 5
        assert notes() == median


def test_the_note_on_a_stacks_regions_lets_its_closed_viewer_go(scans):
    # as glue-qt and echo keep a closed viewer themselves, without them
    collection, figure = DataCollection([scans[1]]), Figure()
    viewer = SimpleNamespace(state=ProfileViewerState(), figure=figure, axes=figure.add_subplot())
    viewer._solar_note = _RegionNote(viewer, collection[0])
    state = weakref.ref(viewer.state)
    del viewer
    gc.collect()
    assert state() is None


def test_no_turn_of_the_event_loop_as_a_quicklook_opens_takes_clicks_or_keys(bare_app, monkeypatch, scans):
    # they wait until it is open, so that closing a panel or a tab meanwhile cannot break it; glue still draws
    turns, turn = [], QtWidgets.QApplication.processEvents
    record = staticmethod(lambda *flags: turns.append(flags) or turn(*flags))  # as pytest-qt calls it on the instance
    monkeypatch.setattr(QtWidgets.QApplication, "processEvents", record)
    viewers = quicklook(bare_app, [scans[0]])
    assert set(turns) == {(QEventLoop.ExcludeUserInputEvents,)}
    tab = bare_app.current_tab
    assert tab.activeSubWindow() is viewers["map"].parent()
    windows = tab.subWindowList()
    assert len(windows) == 6  # with the Point window and the Panels list, laid out apart
    assert not any(a.geometry().intersects(b.geometry()) for a, b in itertools.combinations(windows, 2))


def test_quicklook_keeps_the_users_spectrum_range(bare_app, scans):
    viewers = quicklook(bare_app, [scans[0]])
    spectrum = viewers["spectrum"].state
    spectrum.y_min, spectrum.y_max = -3, 7
    select_point(viewers["map"], 1, 2)
    assert (spectrum.y_min, spectrum.y_max) == (-3, 7)


RASTER_PANELS = ("map", "spectrogram", "wavelength")


def spectrum(viewers):
    """The spectrum the spectrum panel shows for the point."""
    [layer] = [layer for layer in viewers["spectrum"].state.layers if layer.visible]
    return layer.profile[1]


def cube(data):
    return data[data.main_components[0]]


# glue averages the band over the NaN fill too, which numpy warns about
@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_a_spectrogram_click_moves_the_maps_wavelength_band_to_its_wavelength(bare_app, monkeypatch, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    # unlike a collapse, which stays
    monkeypatch.setattr(QtWidgets.QInputDialog, "getItem", lambda *args: ("5", True))
    viewers["map"].toolbar.actions["solar:band"].trigger()
    select_point(viewers["spectrogram"], 12, 40)
    band = viewers["map"].state.slices[2]
    assert (band.slice, band.center) == (slice(10, 15), 12)


def test_typing_a_step_moves_the_point_once(bare_app, qtbot, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    [group] = bare_app.session.edit_subset_mode.edit_subset
    slit = group.subset_state.slices[1]
    updates = SubsetUpdates(bare_app.data_collection.hub)
    viewers["spectrogram"].state.slices = (6, *viewers["spectrogram"].state.slices[1:])
    qtbot.wait(20)
    assert updates.counts == {scan.label: 1}
    assert group.subset_state.slices == [slice(6, 7), slit, slice(None)]
    np.testing.assert_array_equal(spectrum(viewers), cube(scan)[6, slit.start])


# glue collapses the NaN fill too, which numpy warns about
@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_a_collapse_is_never_overwritten(bare_app, qtbot, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    collapse = AggregateSlice(slice(0, 4), 2, np.nanmean)
    viewers["spectrogram"].state.slices = (collapse, *viewers["spectrogram"].state.slices[1:])
    select_point(viewers["map"], 5, 12)
    select_point(viewers["wavelength"], 3, 5)
    qtbot.wait(20)
    assert viewers["spectrogram"].state.slices[0] is collapse


@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")  # as above, for the band
@pytest.mark.parametrize("stacked", [False, True], ids=["scan", "stack"])
def test_a_row_and_a_column_follow_the_point_and_the_band(bare_app, qtbot, monkeypatch, scans, stacked):
    data = scans[stacked]
    viewers = quicklook(bare_app, [data])
    raster_map, cube = viewers["map"], data[data.main_components[0]]
    [point] = bare_app.session.edit_subset_mode.edit_subset
    cuts = []
    for text, axis in (("Row at the point", data.ndim - 3), ("Column at the point", data.ndim - 2)):
        menu_action(raster_map, text).trigger()
        profile = bare_app.viewers[-1][-1]
        cuts.append(profile)
        assert profile.state.x_att is data.pixel_component_ids[axis]
        assert profile.layers[0].state.layer.label == text.split()[0]
    assert bare_app.session.edit_subset_mode.edit_subset == [point]
    # only in their own Profile viewers
    for viewer in bare_app.viewers[-1]:
        groups = [getattr(layer.layer, "group", None) for layer in viewer.state.layers]
        assert [group.label for group in groups if group is not None] == (
            [viewer.layers[0].state.layer.label] if viewer in cuts else ["Point"]
        )

    def check(scan, step, slit, band):
        row, column = cube[(*scan, slice(None), slit, band)], cube[(*scan, step, slice(None), band)]
        for profile, expected in zip(cuts, (row, column), strict=True):
            _, values = profile.layers[0].state.profile
            if band.stop - band.start == 1:
                np.testing.assert_array_equal(values, expected[..., 0])
            else:
                np.testing.assert_allclose(values, np.nanmean(expected, axis=-1), rtol=1e-5, atol=1e-5)

    *scan, step, slit, wl0 = expected_start(data)  # no scan on a single scan
    check(scan, step, slit, slice(wl0, wl0 + 1))
    select_point(raster_map, 2, 10)
    check(scan, 2, 10, slice(wl0, wl0 + 1))
    if stacked:
        raster_map.state.slices = (1, *raster_map.state.slices[1:])  # the point follows the scan
        scan = [1]
        check(scan, 2, 10, slice(wl0, wl0 + 1))
    raster_map.toolbar.tools["solar:band"].width = 5
    raster_map.state.slices = (*raster_map.state.slices[:-1], 10)
    check(scan, 2, 10, slice(8, 13))
    shown = refusals(monkeypatch)
    menu_action(viewers["spectrogram"], "Row at the point").trigger()
    assert shown == ["Could not open the cut\nChoose it on the map of a raster, whose wavelength or band it averages."]
    # a scripted subset with no group leaves them alone; deleted, a cut stops following the point and the band
    data.new_subset(label="plain").subset_state = data.pixel_component_ids[0] > 0
    check(scan, 2, 10, slice(8, 13))
    group = cuts[0].layers[0].state.layer.group
    state = group.subset_state
    bare_app.data_collection.remove_subset_group(group)
    assert group not in coordinator(bare_app.data_collection)._before
    point.subset_state = PixelSubsetState(data, [*(slice(i, i + 1) for i in (*scan, 3, 12)), slice(None)])
    raster_map.state.slices = (*raster_map.state.slices[:-1], 12)
    assert group.subset_state is state


POINT_CURVES = "Light curves at the point"


def rate(data):
    """The component of ``data`` in DN / s."""
    return data.id[f"{data.main_components[0].label} DN / s"]


def expected_sji_curve(raster, sji, slit, step=None):
    """
    The slit-jaw image's light curve, in DN / s, at slit pixel ``slit`` of a sit-and-stare raster, or also at step
    ``step`` of a stack or a scanning raster, frame by frame from both datasets' own coordinates: at the exposure, or
    the stack's scan at that step, nearest each frame's time, NaN past half the raster's cadence, or at a scanning
    raster's one place in every frame; NaN off the frame.
    """
    times, frames = raster[raster.id["Time"]], sji[sji.id["Time"]][:, 0, 0]
    times = times[:, step, 0, 0] if raster.ndim == 4 else times[:, 0, 0]
    values = sji[rate(sji)]
    expected = np.full(len(frames), np.nan)
    for frame, when in enumerate(frames):
        exposure = 0
        if step is None or raster.ndim == 4:
            exposure = expected_nearest(when, times)
            if abs(times[exposure] - when) > np.median(np.diff(np.sort(times))) * 0.525:  # half, and 5 % more
                continue
        place = (exposure, slit) if step is None else (step, slit)
        x, y = np.round(raster_point_on_sji(raster, sji, *place, frame, scan=exposure))
        if 0 <= y < sji.shape[1] and 0 <= x < sji.shape[2]:
            expected[frame] = values[frame, int(y), int(x)]
    return expected


class NumericalChanges(HubListener):
    """The datasets whose values change."""

    def __init__(self, hub):
        self.changed = []
        hub.subscribe(self, NumericalDataChangedMessage, handler=lambda message: self.changed.append(message.data))


@pytest.mark.parametrize("size", [(2.7, 1.4), (3.1, 1.6), (3.6, 2.1), (11, 2), (14, 9)])  # inches
def test_the_spectrum_panel_s_labels_fit(bare_app, irispy_test_files, size):
    spectrum = quicklook(bare_app, sit_and_stare(irispy_test_files))["spectrum"]
    spectrum.state.x_min, spectrum.state.x_max = 1391.1, 1406.2  # as wide as Mg II k's, with ticks such as '1392.5'
    spectrum.state.y_axislabel = "Data values [DN_IRIS_NUV]"
    assert len(check_labels(spectrum, *size)) >= (1 if size[0] < 3 else 2)


def test_light_curves_at_the_point(bare_app, qtbot, tmp_path, irispy_test_files):
    file = find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))
    c_ii, mg_ii = raster_data([file], ["C II 1336", "Mg II k 2796"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    # Mg II k, C II beside it
    viewers = with_windows(qtbot, quicklook(bare_app, [c_ii, mg_ii, sji], window=["C II 1336", "Mg II k 2796"]))
    raster_map, spectrogram = viewers["map"], viewers["spectrogram"]
    [point] = bare_app.session.edit_subset_mode.edit_subset
    k = expected_start(mg_ii)[-1] + 3
    raster_map.state.slices = (*raster_map.state.slices[:2], k)  # Mg II k's at the map's wavelength
    menu_action(raster_map, POINT_CURVES).trigger()
    assert bare_app.session.edit_subset_mode.edit_subset == [point]
    assert raster_map.toolbar.active_tool.tool_id == "image:point_selection"
    plot = bare_app.viewers[-1][-1]
    assert isinstance(plot, ScatterViewer)
    layers = [layer for layer in plot.state.layers if isinstance(layer.layer, Data)]
    curves = [layer.layer for layer in layers]
    wavelength = mg_ii[mg_ii.world_component_ids[-1], (0, 0, k)] * u.Unit(mg_ii.coords.world_axis_units[0])
    assert [curve.label for curve in curves][1:] == [
        f"{mg_ii.label} light curve {wavelength.to_value(u.AA):.2f}",
        f"{sji.label} light curve under the slit",  # a sit-and-stare's, whose slit's shadow covers the point
    ]
    assert curves[0].label.startswith(f"{c_ii.label} light curve ")  # nearest its TWAVE
    assert all(layer.line_visible and not layer.markers_visible for layer in layers)
    assert len({layer.color for layer in layers}) == 3
    assert (plot.state.x_att, plot.state.y_att) == (curves[0].id["Time"], curves[0].id["Value"])
    assert all(curve.meta == {key: mg_ii.meta[key] for key in ("OBSID", "STARTOBS")} for curve in curves)
    assert point not in [getattr(layer.layer, "group", None) for layer in plot.state.layers]
    c_ii_core = expected_start(c_ii)[-1]

    def check(slit, which=(0, 1, 2)):
        for i, data, index in ((0, c_ii, c_ii_core), (1, mg_ii, k)):
            view = (slice(None), slit, index)
            if i in which:
                np.testing.assert_array_equal(curves[i][curves[i].id["Value"]], data[rate(data), view])
                np.testing.assert_array_equal(curves[i][curves[i].id["Time"]], data[data.id["Time"], view])
        if 2 in which:
            np.testing.assert_array_equal(curves[2][curves[2].id["Value"]], expected_sji_curve(mg_ii, sji, slit))
            np.testing.assert_array_equal(curves[2][curves[2].id["Time"]], sji[sji.id["Time"]][:, 0, 0])

    _, slit, _ = expected_start(mg_ii)
    check(slit)
    assert np.isfinite(curves[2][curves[2].id["Value"]]).any()
    assert plot.state.y_axislabel == "DN / s"

    def fitted():
        """Whether the plot's y range is that of the three curves, with glue's margin."""
        values = np.concatenate([curve[curve.id["Value"]] for curve in curves])
        low, high = np.nanmin(values), np.nanmax(values)
        margin = 0.04 * (high - low)
        return (plot.state.y_min, plot.state.y_max) == pytest.approx((low - margin, high + margin))

    assert fitted()
    # the time master's exposure marks every curve
    spectrogram.state.slices = (7, *spectrogram.state.slices[1:])
    qtbot.waitUntil(lambda: marks(bare_app, mg_ii, 7))
    [marker] = markers(bare_app)
    assert marker.subset_state.att is curves[0].id["Time"]
    # each curve named once in a legend, and the exposure, which glue lists for each curve
    names = [text.get_text() for text in plot.axes.get_legend().get_texts()]
    assert names == [*(curve.label for curve in curves), MARK]
    for curve in curves[:2]:
        np.testing.assert_array_equal(np.flatnonzero(next(s for s in marker.subsets if s.data is curve).to_mask()), [7])
    # another exposure leaves them, another slit position moves them, a moment later
    changes = NumericalChanges(bare_app.data_collection.hub)
    spectrogram.state.slices = (12, *spectrogram.state.slices[1:])
    qtbot.waitUntil(lambda: marks(bare_app, mg_ii, 12))
    qtbot.wait(400)
    assert changes.changed == []
    select_point(raster_map, 5, 10)
    qtbot.waitUntil(lambda: check(10))
    assert Counter(map(id, changes.changed)) == Counter(map(id, curves))  # once each
    assert fitted()  # again
    plot.state.y_max = 5  # a zoom stays as the point moves, until Home
    select_point(raster_map, 5, 12)
    qtbot.waitUntil(lambda: check(12))
    assert plot.state.y_max == 5
    plot.toolbar.actions["mpl:home"].trigger()
    assert fitted()
    plot.state.y_log = True  # glue fits the first curve's range alone
    values = np.concatenate([curve[curve.id["Value"]] for curve in curves])
    assert (plot.state.y_min, plot.state.y_max) == (np.nanmin(values[values > 0]), np.nanmax(values))
    plot.state.y_log = False
    assert fitted()
    select_point(raster_map, 5, 10)
    qtbot.waitUntil(lambda: check(10))
    assert fitted()
    # ECSV keeps their times and values
    assert export_ecsv in [
        exporter.function for exporter in data_exporter.members if exporter.label == "ECSV (with Time)"
    ]
    for curve in curves:
        path = tmp_path / "curve.ecsv"
        export_ecsv(str(path), curve)
        table = Table.read(path, format="ascii.ecsv")
        assert isinstance(table["Time"], Time)
        np.testing.assert_array_equal(table["Time"].datetime64, curve[curve.id["Time"]])
        np.testing.assert_array_equal(table["Value"], curve[curve.id["Value"]])
        assert table["Value"].unit == curve.get_component("Value").units
        assert table.meta == curve.meta
    with pytest.raises(ValueError, match="is not 1-D"):
        export_ecsv(str(tmp_path / "cube.ecsv"), mg_ii)
    # one removed stays, the others move
    bare_app.data_collection.remove(curves[0])
    bare_app.session.edit_subset_mode.edit_subset = [point]  # which glue-qt empties
    select_point(raster_map, 5, 11)
    qtbot.waitUntil(lambda: check(11, (1, 2)))
    check(10, (0,))
    # with a band on the map, a new run's curve is the band's mean at the point, named by its wavelengths (#183)
    raster_map.toolbar.tools["solar:band"].width = 5
    raster_map.state.slices = (*raster_map.state.slices[:2], k)
    menu_action(raster_map, POINT_CURVES).trigger()
    [_, band, _] = [layer.layer for layer in bare_app.viewers[-1][-1].state.layers if isinstance(layer.layer, Data)]
    view = (slice(None), 11, slice(k - 2, k + 3))
    expected = np.nanmean(mg_ii[rate(mg_ii), view], axis=-1)
    np.testing.assert_allclose(band[band.id["Value"]], expected, rtol=1e-6)  # glue's mean in float64
    wavelengths = mg_ii[mg_ii.world_component_ids[-1], (0, 0, view[-1])] * u.Unit(mg_ii.coords.world_axis_units[0])
    low, high = wavelengths[[0, -1]].to_value(u.AA)
    assert band.label == f"{mg_ii.label} light curve {low:.2f}–{high:.2f}"
    # the raster removed, they let it and every curve's dataset go, and stop
    coord = coordinator(bare_app.data_collection)
    follower, _ = [f.__self__ for f in coord._listeners if isinstance(getattr(f, "__self__", None), _PointCurves)]
    bare_app.data_collection.remove(mg_ii)
    qtbot.waitUntil(lambda: follower._synced not in coord._listeners)
    assert (follower.raster, follower.curves) == (None, [])


def test_the_light_curves_have_clock_times_that_fit(bare_app, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    menu_action(quicklook(bare_app, [raster, sji])["map"], POINT_CURVES).trigger()
    plot = bare_app.viewers[-1][-1]
    times = raster[raster.id["Time"]][:, 0, 0]
    assert plot.state.x_axislabel == f"Time from {times[0].astype('datetime64[D]')}"
    start = times[0].astype("datetime64[m]")
    plot.state.x_min, plot.state.x_max = start, start + np.timedelta64(134, "m")  # an observation's
    for size, step in (((2.9, 1.5), 60), ((4.4, 2.1), 30), ((10.8, 1.9), 10)):  # a small plot, then as below the panels
        shown = check_labels(plot, *size)
        clock = [f"{start + np.timedelta64(minute, 'm')}"[11:] for minute in range(135)]
        assert shown == [time for time in clock if int(time[-2:]) % step == 0]
        # the curves' names only where they do not hide the axis's
        assert plot.axes.get_legend().get_visible() == (size[0] > 3)
    plot.state.x_max = start + np.timedelta64(20, "s")
    assert check_labels(plot, 10.8, 1.9)[1] == f"{start + np.timedelta64(2, 's')}"[11:]


def test_light_curves_at_a_stack_point(bare_app, qtbot, monkeypatch, scans):
    _, stack = scans
    viewers = quicklook(bare_app, [stack])
    raster_map = viewers["map"]
    menu_action(raster_map, POINT_CURVES).trigger()
    [curve] = [layer.layer for layer in bare_app.viewers[-1][-1].state.layers if isinstance(layer.layer, Data)]

    def check(step, slit):
        view = (slice(None), step, slit, expected_start(stack)[-1])
        np.testing.assert_array_equal(curve[curve.id["Value"]], stack[rate(stack), view])
        np.testing.assert_array_equal(curve[curve.id["Time"]], stack[stack.id["Time"], view])

    _, step, slit, _ = expected_start(stack)
    check(step, slit)
    select_point(raster_map, 2, 3)  # at its own step's times
    qtbot.waitUntil(lambda: check(2, 3))
    shown = refusals(monkeypatch)
    menu_action(raster_map, "Clear point").trigger()
    menu_action(raster_map, POINT_CURVES).trigger()
    assert shown == ["Could not add the light curves\nSelect a point on a raster first."]


@pytest.mark.filterwarnings("ignore:Attempting to set identical low and high ylims")  # the scans', of one file's values
def test_a_slit_jaw_light_curve_says_when_its_channel_is_taken_at_the_point_s_step_alone(
    bare_app, qtbot, tmp_path, irispy_test_files
):
    # as each channel of a raster of 2 or 4 steps can be: the point there is under the slit in every frame, a third to
    # four fifths as bright as beside it on 3860356063
    stack, _ = drifting_stack(tmp_path, irispy_test_files)
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    lon, lat = describe.lon_lat(stack, (0, 56, 20, 0))
    sji.meta["slit x position"] = describe.frame_pixels(sji, [np.arange(sji.shape[0]), 0, 0], lon, lat)[0]
    raster_map = quicklook(bare_app, [stack, sji])["map"]
    select_point(raster_map, 56, 20)
    menu_action(raster_map, POINT_CURVES).trigger()
    plot = bare_app.viewers[-1][-1]
    [_, curve] = [layer.layer for layer in plot.state.layers if isinstance(layer.layer, Data)]
    label = f"{sji.label} light curve"
    assert curve.label == f"{label} under the slit"
    legends = []
    for step, named in ((80, label), (56, f"{label} under the slit")):  # as the point moves, 4 pixels off the slit
        select_point(raster_map, step, 20)
        qtbot.waitUntil(lambda named=named: curve.label == named)
        plot.figure.canvas.draw()
        legends.append(plot.axes.get_legend())
        assert named in [text.get_text() for text in legends[-1].get_texts()]
    assert legends[0] is legends[1]  # not made anew, back from where the user dragged it
    # but a curve the user named keeps the name
    curve.label, before = "loop top", curve["Value"].copy()
    select_point(raster_map, 80, 20)
    qtbot.waitUntil(lambda: not np.array_equal(curve["Value"], before, equal_nan=True))
    assert curve.label == "loop top"


def test_a_light_curve_of_nan_alone_leaves_the_others_their_range(bare_app, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    quicklook(bare_app, [raster, sji])
    sji.coords.pointing_offset = (0, 1000)  # the point off every frame
    menu_action(bare_app.viewers[-1][0], POINT_CURVES).trigger()
    plot = bare_app.viewers[-1][-1]
    window, off = [layer.layer for layer in plot.state.layers if isinstance(layer.layer, Data)]
    assert np.isnan(off[off.id["Value"]]).all()
    values = window[window.id["Value"]]
    assert plot.state.y_min < np.nanmin(values) < np.nanmax(values) < plot.state.y_max
    bare_app.data_collection.remove(window)  # and alone
    plot.toolbar.actions["mpl:home"].trigger()


def test_light_curves_in_a_session_opened_again_are_in_dn_per_second(
    bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    quicklook(bare_app, sit_and_stare(irispy_test_files))
    bare_app.save_session(str(tmp_path / "session.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "session.glu")
    menu_action(restored.viewers[-1][0], POINT_CURVES).trigger()
    assert restored.viewers[-1][-1].state.y_axislabel == "DN / s"


@pytest.mark.remote_data
def test_a_slit_jaw_light_curve_at_a_stack_point(irispy_data):
    """3620107423's 29 scans of a 4-step raster and its SJI 1400: each frame at the scan nearest it at the step."""
    [stack] = raster_data(irispy_data("iris_l2_20250613_123658_3620107423_raster.tar.gz"), ["C II 1336"], stack=True)
    sji = image_data(irispy_data("iris_l2_20250613_123658_3620107423_SJI_1400_t000.fits.gz"))
    times, values, _ = _curve(sji, stack, (0, 2, 200), None)
    np.testing.assert_array_equal(times, sji[sji.id["Time"]][:, 0, 0])
    np.testing.assert_array_equal(values, expected_sji_curve(stack, sji, 200, step=2))
    assert np.isfinite(values).all()  # the first frame too, 0.508 of the 20.6 s cadence before its scan


@pytest.mark.remote_data
def test_a_slit_jaw_light_curve_at_a_scanning_raster_point(irispy_data):
    """3620106076's 128-step scan and its SJI 2832: one place in every frame, placed with that frame's own pointing."""
    [raster] = raster_data([irispy_data("iris_l2_20170305_164021_3620106076_cutout_2832_raster.fits.gz")])
    sji = image_data(irispy_data("iris_l2_20170305_164021_3620106076_cutout_SJI_2832.fits.gz"))
    _, values, shadow = _curve(sji, raster, (64, 194), None)
    np.testing.assert_array_equal(values, expected_sji_curve(raster, sji, 194, step=64))
    assert np.isfinite(values).all()
    assert shadow == ""  # the slit passes it in one frame


def test_an_sji_point_moves_no_raster_panel(bare_app, qtbot, irispy_test_files):
    rasters = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["Si IV 1403"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    viewers = quicklook(bare_app, [*rasters, sji])
    before = {role: viewers[role].state.slices for role in RASTER_PANELS}
    select_point(viewers["map"], 30, 10)  # a raster point first: stepping the SJI leaves it alone
    qtbot.wait(20)
    [group] = bare_app.session.edit_subset_mode.edit_subset
    point = group.subset_state.slices
    before = {role: viewers[role].state.slices for role in RASTER_PANELS}
    viewers["sji"][0].state.slices = (7, 0, 0)
    qtbot.wait(20)
    assert group.subset_state.slices == point
    # a click on the slit-jaw image showing its frame axis, which is no place on the Sun, stays a slit-jaw point, also
    # beside another viewer of the image showing a frame
    image(bare_app, sji, 2, 1)
    viewers["sji"][0].state.x_att = sji.pixel_component_ids[0]
    select_point(viewers["sji"][0], 10, 20)
    qtbot.wait(20)
    assert group.subset_state.reference_data is sji
    assert {role: viewers[role].state.slices for role in RASTER_PANELS} == before
    # the point shows on the slit-jaw image it was clicked on, and the raster panels drop its layer, until
    # the next raster click
    for click in (False, True):
        for viewer, shown in ((viewers["sji"][0], not click), *((viewers[role], click) for role in RASTER_PANELS)):
            layers = [layer.visible for layer in viewer.state.layers if getattr(layer.layer, "group", None) is group]
            assert layers == ([True] if shown else [])
        select_point(viewers["map"], 30, 10)
        qtbot.wait(20)
    assert crosshair(viewers["map"]) == (30, 10)


def test_a_raster_point_move_leaves_the_slit_jaw_layers_alone(bare_app, qtbot, monkeypatch, irispy_test_files):
    from glue.viewers.image.layer_artist import ImageSubsetLayerArtist

    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    for viewer in (sji_viewer, viewers["map"]):  # a slit-jaw click and a map click both make a raster point
        select_point(viewer, 10, 20)
        qtbot.wait(20)
    updated = []
    update = ImageSubsetLayerArtist.update

    def counted(self, *args, **kwargs):
        updated.append(self.state.viewer_state)
        return update(self, *args, **kwargs)

    monkeypatch.setattr(ImageSubsetLayerArtist, "update", counted)
    for exposure in (1, 2, 3):
        viewers["spectrogram"].state.slices = (exposure, *viewers["spectrogram"].state.slices[1:])
        qtbot.waitUntil(lambda exposure=exposure: f"exposure {exposure}" in readout(viewers["spectrogram"]))
    qtbot.wait(20)
    # glue updates, and redraws, a hidden layer at every move of its subset
    assert [state for state in updated if state is sji_viewer.state] == []
    assert len([state for state in updated if state is viewers["map"].state]) == 3
    assert crosshair(viewers["map"])[0] == 3


def test_a_closed_panel_gets_no_point(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    spectrogram = viewers["spectrogram"]
    spectrogram.close(warn=False)
    layers = list(spectrogram.state.layers)
    for viewer in (viewers["sji"][0], viewers["map"]):  # a slit-jaw click, then a raster click
        select_point(viewer, 10, 20)
        qtbot.wait(20)
    assert list(spectrogram.state.layers) == layers


def test_a_new_viewer_of_the_cube_joins_the_point(bare_app, qtbot, scans):
    scan, stack = scans
    viewers = quicklook(bare_app, [scan, stack])
    stack_map = viewers["map"]
    stack_map.state.slices = (2, *stack_map.state.slices[1:])
    select_point(stack_map, 3, 70)
    qtbot.wait(20)
    [group] = bare_app.session.edit_subset_mode.edit_subset
    point = group.subset_state.slices
    viewer = bare_app.new_data_viewer(ImageViewer, data=stack)  # glue resets its sliders to 0
    qtbot.wait(20)
    assert group.subset_state.slices == point
    assert viewer.state.slices[:2] == (2, 3)  # it shows wavelength against slit at the point's scan and step
    other = bare_app.new_data_viewer(ImageViewer, data=scan)
    other.add_data(stack)
    other.state.reference_data = stack
    qtbot.wait(20)
    assert group.subset_state.slices == point
    assert other.state.slices[0] == 2


def test_each_tab_moves_its_own_point(bare_app, qtbot, scans):
    scan, stack = scans
    first = quicklook(bare_app, [scan])
    first_tab = bare_app.tab_count - 1
    [first_point] = bare_app.session.edit_subset_mode.edit_subset
    quicklook(bare_app, [stack])
    [second_point] = bare_app.session.edit_subset_mode.edit_subset
    second = second_point.subset_state.slices
    bare_app.tab_widget.setCurrentIndex(first_tab)
    first["spectrogram"].state.slices = (6, *first["spectrogram"].state.slices[1:])
    qtbot.wait(20)
    assert first_point.subset_state.slices[0] == slice(6, 7)
    assert second_point.subset_state.slices == second
    # two quicklooks of one cube: opening the second leaves the first's point, and a click in it the first's panels
    placed = first_point.subset_state.slices
    again = quicklook(bare_app, [scan])
    [again_point] = bare_app.session.edit_subset_mode.edit_subset
    qtbot.wait(20)
    assert first_point.subset_state.slices == placed
    assert again["spectrogram"].state.slices[0] == again_point.subset_state.slices[0].start == 4  # its map's center
    before = {role: first[role].state.slices for role in RASTER_PANELS}
    select_point(again["map"], 1, 90)
    qtbot.wait(20)
    assert {role: first[role].state.slices for role in RASTER_PANELS} == before


def test_a_drag_moves_the_other_panels_once(bare_app, qtbot, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    written = []
    viewers["spectrogram"].state.add_callback("slices", lambda slices: written.append(slices[0]))
    mouse(viewers["map"], "button_press_event", 1, 30)
    assert written == [1]  # the press, like a click, at once
    for step in (2, 3, 4, 5):
        mouse(viewers["map"], "motion_notify_event", step, 30)
    mouse(viewers["map"], "button_release_event", 5, 30)
    assert written == [1]  # the drag only when Qt next runs, at its last position
    qtbot.waitUntil(lambda: viewers["spectrogram"].state.slices[0] == 5)
    assert written == [1, 5]
    select_point(viewers["map"], 7, 30)  # and the next click at once again
    assert written == [1, 5, 7]


def test_a_click_draws_each_other_panel_once(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    show_quicklook(qtbot, bare_app, viewers)
    draws = Counter()
    panels = {"spectrogram": viewers["spectrogram"], "wavelength": viewers["wavelength"], "sji": viewers["sji"][0]}
    for role, viewer in panels.items():
        draw = viewer.figure.canvas.draw
        monkeypatch.setattr(viewer.figure.canvas, "draw", lambda draw=draw, role=role: draws.update([role]) or draw())
    select_point(viewers["map"], 100, 30)  # the map's own draws are the helper's
    # moved before glue draws the click: each draws once, with its new slider and the new point
    assert viewers["spectrogram"].state.slices[0] == 100
    assert viewers["wavelength"].state.slices[1] == 30
    qtbot.waitUntil(lambda: " · Δt " in readout(panels["sji"]))
    qtbot.wait(50)
    assert draws == {"spectrogram": 1, "wavelength": 1, "sji": 1}


def test_an_error_after_a_click_is_reported(bare_app, qtbot, monkeypatch, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    with monkeypatch.context() as patch, qtbot.captureExceptions() as errors:
        patch.setattr(coordinator(bare_app.data_collection), "_sync", lambda key: 1 / 0)
        select_point(viewers["map"], 1, 30)  # matplotlib's mouse events would only print it
    assert [type(error) for _, error, _ in errors] == [ZeroDivisionError]


def expected_nearest(when, times):
    """The nearest time's index by brute force: of equally near times the earliest, of equal times the first."""
    distance = np.abs(times - when)
    best = np.flatnonzero(distance == distance.min())
    return int(best[times[best] == times[best].min()][0])


def seconds(*values):
    return np.datetime64("2021-01-01T00:00:00", "ns") + np.array(values, "timedelta64[ms]")


def test_nearest():
    times = seconds(0, 10000, 20000, 30000)
    index, offset = describe.nearest(seconds(4000, 5000, 6000), times)
    assert list(index) == [0, 0, 1]  # 5 s is a tie: the earlier time
    assert list(offset / np.timedelta64(1, "ms")) == [-4000, -5000, 4000]
    assert list(describe.nearest(seconds(4000, 5000, 6000), times[::-1])[0]) == [3, 3, 2]  # descending
    assert list(describe.nearest(seconds(0), times[[2, 0, 1]])[0]) == [1]  # unsorted
    assert list(describe.nearest(seconds(10000, 11000), times[[0, 1, 1, 2]])[0]) == [1, 1]  # equal times: the first
    index, offset = describe.nearest(seconds(-60000, 90000), times)  # outside: the nearest end, and how far
    assert list(index) == [0, 3]
    assert list(offset / np.timedelta64(1, "s")) == [60, -60]
    index, _ = describe.nearest(seconds(12000, 18000), times[[0, 3]])  # a gap: still the nearest
    assert list(index) == [0, 1]
    # NaT, the gaps of data regridded on time, is never the nearest, even past the last time, and has no cadence
    gaps = np.insert(times, 1, [np.datetime64("NaT", "ns")] * 3)
    index, offset = describe.nearest(seconds(4000, 16000, 35000), gaps)
    assert list(index) == [0, 5, 6]
    assert list(offset / np.timedelta64(1, "ms")) == [-4000, 4000, -5000]
    assert list(describe.nearest(seconds(35000), gaps)[0]) == [6]
    assert describe.half_cadence(np.append(times, [np.datetime64("NaT", "ns")] * 9)) == np.timedelta64(5250, "ms")
    for bad in (np.array(["NaT", "NaT"], "datetime64[ns]"), times[:0], times.reshape(2, 2)):
        with pytest.raises(ValueError, match="reference times"):
            describe.nearest(seconds(0), bad)


def slit_jaw(times, like, label="SJI_1400"):
    """A slit-jaw cube of the observation of ``like`` with frames at ``times``."""
    data = Data(label=label, **{label: np.arange(len(times) * 20, dtype=float).reshape(len(times), 4, 5)})
    data.meta = {"INSTRUME": "SJI", "TDESC1": label, "OBSID": like.meta["OBSID"], "STARTOBS": like.meta["STARTOBS"]}
    data.add_component(DateTimeComponent(np.repeat(times, 20).reshape(data.shape)), "Time")
    return data


def readout(viewer):
    return viewer.toolbar.tools["solar:frame_time"].label.text()


def raster_time(data, index):
    return data[data.id["Time"]][(*index, 0, 0)]


def nearest_frame(data, when):
    """The frame of ``data`` nearest ``when``, or None when more than half its median cadence, and 5 %, away (NO MATCH)."""
    frames = data[data.id["Time"]][:, 0, 0]
    index = expected_nearest(when, frames)
    return index if abs(frames[index] - when) <= np.median(np.diff(np.sort(frames))) * 0.525 else None


def check_follower(app, qtbot, master_time, follower, viewer):
    """
    The follower's frame is the nearest to the master's time, or NO MATCH when half a cadence away,
    and then the frame is kept; the readout gives the offset of the frame shown. Call it after moving the
    master, before Qt runs the sync.
    """
    before = viewer.state.slices[0]
    times = follower[follower.id["Time"]][:, 0, 0]
    matched = nearest_frame(follower, master_time) is not None
    index = expected_nearest(master_time, times) if matched else before
    delta = (times[index] - master_time) / np.timedelta64(1, "s")
    if matched:
        qtbot.waitUntil(lambda: f" · Δt {delta:+.1f} s" in readout(viewer))
        assert not viewer.toolbar.tools["solar:frame_time"]._gray.get_visible()
    else:
        qtbot.waitUntil(lambda: f"NO MATCH Δt = {delta:+.1f} s" in readout(viewer))
        assert viewer.toolbar.tools["solar:frame_time"]._gray.get_visible()
    assert viewer.state.slices[0] == index
    return matched


def test_a_raster_master_moves_the_slit_jaw_images(bare_app, qtbot, irispy_test_files):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["Si IV 1403"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    wavelengths = [viewers[role].state.slices[-1] for role in RASTER_PANELS]
    matched = []
    # the decimated fixture's frames are 4.6 minutes apart; step 93 is 152.6 s from the nearest and step 35 139.7 s, where
    # half the median gap is 139.0 s and 5 % more 145.9 s
    for step in (93, 35, 0, 186, 1):
        viewers["spectrogram"].state.slices = (step, *viewers["spectrogram"].state.slices[1:])
        matched.append(check_follower(bare_app, qtbot, raster_time(raster, (step,)), sji, sji_viewer))
        assert leads(step, "exposure") in readout(viewers["spectrogram"])
    assert matched == [False, True, True, True, True]
    heard = []
    coordinator(bare_app.data_collection).add_listener(lambda *args: heard.append(args))
    viewers["spectrogram"].state.slices = (7, *viewers["spectrogram"].state.slices[1:])
    qtbot.waitUntil(lambda: bool(heard))
    key, when, exposure = heard[-1]
    assert (key, when) == (describe.observation_key(raster), raster_time(raster, (7,)))
    assert exposure == raster[raster.id["Exposure time"]][7, 0, 0]
    assert [viewers[role].state.slices[-1] for role in RASTER_PANELS] == wavelengths


def test_a_frame_half_a_cadence_away_matches_whatever_the_times_jitter(bare_app, qtbot, scans):
    scan, _ = scans
    when = raster_time(scan, (scan.shape[0] // 2,))  # the point's step
    # 0.5185 of the 20 s cadence away, the most on the local IRIS observations
    frames = when + np.array([-50370, -30370, -10370, 10370, 30370, 50370]) * np.timedelta64(1, "ms")
    [sji_viewer] = quicklook(bare_app, [scan, slit_jaw(frames, scan)])["sji"]
    qtbot.waitUntil(lambda: " · Δt -10.4 s" in readout(sji_viewer))
    assert sji_viewer.state.slices[0] == 2


def test_an_aia_cutout_follows_the_time_master_and_can_be_it(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    aia = slit_jaw(raster_time(raster, (0,)) + np.arange(150) * np.timedelta64(24, "s"), raster, "1700")  # an hour
    aia.meta["INSTRUME"] = "AIA_3"
    viewers = quicklook(bare_app, [raster, sji, aia])
    assert viewers["sji"] == [viewers["sji"][0]]  # the cutout's panel waits in the Panels list
    assert viewers["sji"][0].state.reference_data is sji
    aia_viewer = bare_app.new_data_viewer(ImageViewer, data=aia)
    matched = []
    for step in (20, 1, 100):  # the cutout ends before step 100
        viewers["spectrogram"].state.slices = (step, *viewers["spectrogram"].state.slices[1:])
        matched.append(check_follower(bare_app, qtbot, raster_time(raster, (step,)), aia, aia_viewer))
    assert matched == [True, True, False]
    lead(aia_viewer)
    for frame in (40, 7):
        aia_viewer.state.slices = (frame, 0, 0)
        [exposure], _ = describe.nearest([aia[aia.id["Time"]][frame, 0, 0]], raster[raster.id["Time"]][:, 0, 0])
        qtbot.waitUntil(lambda exposure=exposure: viewers["spectrogram"].state.slices[0] == exposure)
        assert leads() in readout(aia_viewer)


def test_an_observation_s_aia_cutout_is_linked_as_it_loads_and_a_panel_once_ticked(
    bare_app, qtbot, tmp_path, irispy_test_files
):
    # a quicklook links its observation's AIA cutouts and SOT cubes as it opens, and lists a panel for each,
    # unticked; ticked, the panel follows the time, shows the raster's point and takes a click as a slit-jaw image's.
    # A cutout of another observation waits for 'Link helioprojective coordinates'
    stack, _ = drifting_stack(tmp_path, irispy_test_files)
    path = find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000"))
    sji, aia, other = image_data(path), image_data(path), image_data(path)
    for cube in (aia, other):  # read as an aligned cutout is, with the slit-jaw image's frames
        cube.meta.update(INSTRUME="AIA_3", TDESC1="1600")
    other.meta["STARTOBS"] = "2021-09-06T00:18:33.640"
    collection = bare_app.data_collection
    collection.append(other)
    viewers = quicklook(bare_app, [stack, sji, aia])
    assert linked_data(collection) == {stack, sji, aia}
    panels = panels_list(bare_app)
    assert entries(panels)[-1] == ("AIA", False, [("AIA 1600", False)])
    assert viewers["windows"] == []  # no panel, and none of its 0.3 s, until ticked
    tick(panels, "AIA 1600")
    qtbot.waitUntil(lambda: viewers["windows"] != [])
    panel = viewers["windows"][0]["sji"]
    assert (panel.state.reference_data, panel.state.title) == (aia, "AIA 1600")
    for scan, step in ((0, 0), (1, 4)):
        viewers["spectrogram"].state.slices = (scan, step, *viewers["spectrogram"].state.slices[2:])
        assert check_follower(bare_app, qtbot, raster_time(stack, (scan, step)), aia, panel)
    # the raster's point where the slit-jaw panel has it, their frames being the same, and a click beside it moves it
    coord = coordinator(collection)
    qtbot.waitUntil(lambda: coord.point_on(panel) is not None)
    assert coord.point_on(panel) == pytest.approx(coord.point_on(viewers["sji"][0]))
    x, y = np.round(coord.point_on(panel)) + (0, 3)
    index = describe.sji_to_raster(aia, panel.state.slices[0], x, y, stack)
    assert index is not None
    assert index != tuple(s.start for s in coord.point.slices[:3])
    select_point(panel, x, y)
    qtbot.waitUntil(lambda: tuple(s.start for s in coord.point.slices[:3]) == index)
    assert coord.point.reference_data is stack
    link_iris(bare_app.session, collection)  # the other observation's cutout, on request
    assert linked_data(collection) == {stack, sji, aia, other}


def test_an_aia_panel_opens_on_its_whole_image(bare_app, qtbot, irispy_test_files):
    # the row's shape cropped it to the middle half of its rows, as glue keeps the area shown once a panel is resized
    raster, sji = sit_and_stare(irispy_test_files)
    aia = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    aia.meta.update(INSTRUME="AIA_3", TDESC1="1600")
    bare_app.resize(1600, 1000)
    bare_app.show()
    viewers = quicklook(bare_app, [raster, sji, aia])
    panels = panels_list(bare_app)
    tick(panels, "AIA 1600")
    qtbot.waitUntil(lambda: viewers["windows"] != [])
    [panel] = viewers["windows"][0].values()
    rows, columns = aia.shape[1:]

    def whole():
        state = panel.state
        inside = state.x_min <= -0.5 < columns - 0.5 <= state.x_max and state.y_min <= -0.5 < rows - 0.5 <= state.y_max
        # and no more: the rows or the columns fill the panel
        fills = pytest.approx(columns) == state.x_max - state.x_min or pytest.approx(rows) == state.y_max - state.y_min
        return inside and fills

    qtbot.wait(20)
    assert whole()
    tick(panels, "SJI 1400", on=False)  # laid out again
    qtbot.wait(20)
    assert whole()
    panel.state.x_min, panel.state.x_max = 5, 15
    zoomed = panel.state.x_min + panel.state.x_max, panel.state.y_min + panel.state.y_max
    tick(panels, "SJI 1400")
    qtbot.wait(20)
    assert (panel.state.x_min + panel.state.x_max, panel.state.y_min + panel.state.y_max) == pytest.approx(zoomed)
    assert not whole()


def test_iris_field_of_view_boxes_the_raster_and_the_slit_jaw_image_on_an_aia_panel(
    bare_app, qtbot, tmp_path, irispy_test_files
):
    # on an AIA cutout of the observation, here one with the slit-jaw image's own frames, so that the slit-jaw
    # image's box is the cutout's edge; off at first, and apart from 'Raster overlays'
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    [raster] = raster_data([path], ["Si IV 1403"])
    _, sji = sit_and_stare(irispy_test_files)
    aia = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    aia.meta.update(INSTRUME="AIA_3", TDESC1="1600")
    viewers = quicklook(bare_app, [raster, sji, aia])
    tick(panels_list(bare_app), "AIA 1600")
    qtbot.waitUntil(lambda: viewers["windows"] != [])
    panel = viewers["windows"][0]["sji"]
    tool, coord = panel.toolbar.tools["solar:field_of_view"], coordinator(bare_app.data_collection)
    [boxes] = [line for line in panel.axes.lines if line.get_gid() == "solar:field"]
    assert (tool.offered(), tool.checked, boxes.get_visible()) == (True, False, False)
    assert not viewers["sji"][0].toolbar.tools["solar:field_of_view"].offered()  # on AIA and SOT images only
    assert not viewers["map"].toolbar.tools["solar:field_of_view"].offered()
    tool.activate()
    qtbot.waitUntil(boxes.get_visible)
    assert tool.checked
    assert not panel.toolbar.tools["solar:raster_overlays"].checked
    frame, (steps, rows), (height, width) = panel.state.slices[0], raster.shape[:2], aia.shape[1:]
    x, y = boxes.get_data()
    corners = [(0, -0.5), (steps - 1, -0.5), (steps - 1, rows - 0.5), (0, rows - 0.5), (0, -0.5)]
    expected = np.array([raster_point_on_sji(raster, aia, step, slit, frame) for step, slit in corners])
    np.testing.assert_allclose(np.c_[x[:5], y[:5]], expected, atol=1e-6)  # the raster's field
    assert np.ptp(x[:5]) > 10  # a box, the raster 0.3 arcsec a step
    np.testing.assert_allclose(x[6:11], [-0.5, width - 0.5, width - 0.5, -0.5, -0.5], atol=1e-6)  # the slit-jaw image's
    np.testing.assert_allclose(y[6:11], [-0.5, -0.5, height - 0.5, height - 0.5, -0.5], atol=1e-6)
    assert np.isnan([x[5], x[11]]).all()
    tool.activate()
    qtbot.waitUntil(lambda: not boxes.get_visible())
    assert coord.fields == set()


def test_iris_field_of_view_follows_a_shifted_pointing_and_a_removed_raster(
    bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    # with 'Raster overlays' off and the raster in no viewer, as File → Open Data Set leaves it: no time sync draws the
    # boxes again
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    [raster] = raster_data([path], ["Si IV 1403"])
    _, sji = sit_and_stare(irispy_test_files)
    aia = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    aia.meta.update(INSTRUME="AIA_3", TDESC1="1600")
    collection = bare_app.data_collection
    collection.extend([raster, sji, aia])
    viewer = bare_app.new_data_viewer(ImageViewer, data=aia)
    [boxes] = [line for line in viewer.axes.lines if line.get_gid() == "solar:field"]
    viewer.toolbar.tools["solar:field_of_view"].activate()

    def corner():  # the first of the raster's box, as the first test's
        return raster_point_on_sji(raster, aia, 0, -0.5, viewer.state.slices[0])

    x, y = boxes.get_data()
    assert len(x) == 12  # the raster's box and the slit-jaw image's
    assert (x[0], y[0]) == pytest.approx(corner(), abs=1e-6)
    shift(monkeypatch, raster, collection, (10, -5))
    assert abs(corner()[0] - x[0]) > 5  # in the cutout's pixels
    x, y = boxes.get_data()
    assert (x[0], y[0]) == pytest.approx(corner(), abs=1e-6)
    collection.remove(raster)
    qtbot.wait(20)
    assert len(boxes.get_xdata()) == 6  # the slit-jaw image's box alone


def test_a_stack_master_moves_the_slit_jaw_image_by_scan_and_step(bare_app, qtbot, scans):
    _, stack = scans
    start = stack[stack.id["Time"]][0, 0, 0, 0]
    sji = slit_jaw(start + np.arange(50) * np.timedelta64(20, "s"), stack)
    viewers = quicklook(bare_app, [stack, sji])
    [sji_viewer] = viewers["sji"]
    heard = []
    coordinator(bare_app.data_collection).add_listener(lambda *args: heard.append(args))
    for scan, step in ((1, 4), (1, 0), (1, 7), (2, 7), (0, 0)):
        viewers["spectrogram"].state.slices = (scan, step, *viewers["spectrogram"].state.slices[2:])
        assert check_follower(bare_app, qtbot, raster_time(stack, (scan, step)), sji, sji_viewer)
        qtbot.waitUntil(lambda step=step: leads(step) in readout(viewers["map"]))
        assert heard[-1][2] == stack[stack.id["Exposure time"]][scan, step, 0, 0]


def test_after_clear_point_a_stacks_scan_slider_still_moves_the_slit_jaw_image(bare_app, qtbot, scans):
    scan, stack = scans
    quicklook(bare_app, [scan])  # in a tab now hidden: its raster is not the stack's master
    times = stack[stack.id["Time"]][:, :, 0, 0]
    frames = np.sort(times, axis=None)  # a frame at each step of each scan
    viewers = quicklook(bare_app, [stack, slit_jaw(frames, stack)])
    [sji_viewer] = viewers["sji"]
    [group] = bare_app.session.edit_subset_mode.edit_subset
    step = group.subset_state.slices[1].start  # the timing step, kept after Clear point
    menu_action(viewers["map"], "Clear point").trigger()
    qtbot.wait(20)
    for index in (1, 2):
        slide(viewers["map"], 0, index)
        frame = np.searchsorted(frames, times[index, step])
        qtbot.waitUntil(lambda frame=frame: sji_viewer.state.slices[0] == frame)


def test_a_slit_jaw_master_over_a_scanning_raster(bare_app, qtbot, scans):
    scan, _ = scans
    times = scan[scan.id["Time"]][:, 0, 0]
    second = np.timedelta64(1, "s")
    frames = np.array([times[0] - 60 * second, times[0] + 30 * second, times[-1] + 3 * second, times[-1] + 60 * second])
    viewers = quicklook(bare_app, [scan, slit_jaw(frames, scan)])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    step = scan.shape[0] // 2  # the point's
    gray = viewers["map"].toolbar.tools["solar:frame_time"]._gray
    # the offset at the timing step, NO MATCH only outside the steps' span and half a cadence
    for frame, matched in enumerate((False, True, True, False)):
        sji_viewer.state.slices = (frame, 0, 0)
        delta = (times[step] - frames[frame]) / second
        text = f" · Δt {delta:+.1f} s" if matched else f"NO MATCH Δt = {delta:+.1f} s"
        qtbot.waitUntil(lambda text=text: text in readout(viewers["map"]))
        assert gray.get_visible() is not matched


# glue collapses the NaN fill too, which numpy warns about
@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_every_viewer_of_the_time_master_moves_with_the_one_moved(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    other = bare_app.new_data_viewer(ImageViewer, data=sji)
    qtbot.waitUntil(lambda: leads() in readout(other))
    for moved, beside, frame in ((other, sji_viewer, 5), (sji_viewer, other, 40)):
        slide(moved, 0, frame)
        exposure = expected_nearest(sji[sji.id["Time"]][frame, 0, 0], raster[raster.id["Time"]][:, 0, 0])
        qtbot.waitUntil(lambda exposure=exposure: viewers["spectrogram"].state.slices[0] == exposure)
        assert beside.state.slices[0] == moved.state.slices[0] == frame
    # a range averaged over is left in place, as it is on the point's viewers
    other.state.slices = (AggregateSlice(slice(10, 21), 15, np.mean), 0, 0)
    qtbot.wait(20)
    assert sji_viewer.state.slices[0] == 40


def test_a_viewer_opened_on_the_time_master_shows_its_time(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer], frames, exposures = viewers["sji"], sji[sji.id["Time"]][:, 0, 0], raster[raster.id["Time"]][:, 0, 0]

    def followed(frame):
        return viewers["spectrogram"].state.slices[0] == expected_nearest(frames[frame], exposures)

    lead(sji_viewer)
    slide(sji_viewer, 0, 40)
    qtbot.waitUntil(lambda: followed(40))
    other = bare_app.new_data_viewer(ImageViewer, data=sji)
    qtbot.waitUntil(lambda: other.state.slices[0] == 40)
    # a range averaged over stays in place, and its center leads only while no other viewer shows one frame
    collapse = AggregateSlice(slice(10, 21), 15, np.mean)
    sji_viewer.state.slices = (collapse, 0, 0)
    slide(other, 0, 45)
    qtbot.waitUntil(lambda: followed(45))
    assert sji_viewer.state.slices[0] is collapse
    other.close(warn=False)
    qtbot.waitUntil(lambda: followed(15))
    other = bare_app.new_data_viewer(ImageViewer, data=sji)
    qtbot.waitUntil(lambda: other.state.slices[0] == 15)
    assert followed(15)


def test_a_collapse_on_the_master_and_a_follower(bare_app, qtbot, irispy_test_files):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["Si IV 1403"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    collapse = AggregateSlice(slice(0, 4), 2, np.nanmean)
    sji_viewer.state.slices = (collapse, 0, 0)  # a follower's collapse stays
    viewers["spectrogram"].state.slices = (120, *viewers["spectrogram"].state.slices[1:])
    qtbot.wait(20)
    assert sji_viewer.state.slices[0] is collapse
    lead(sji_viewer)  # a collapsed master's time is at its center
    [group] = bare_app.session.edit_subset_mode.edit_subset
    [exposure], _ = describe.nearest([sji[sji.id["Time"]][2, 0, 0]], raster[raster.id["Time"]][:, 0, 0])
    qtbot.waitUntil(lambda: group.subset_state.slices[0] == slice(exposure, exposure + 1))


@pytest.mark.remote_data
def test_time_sync_on_a_negative_step_raster(bare_app, qtbot, tmp_path, irispy_data):
    # 3400109360: STEPS_AV -0.998, so irispy's orientation makes Time run backwards along the step axis
    [path] = irispy_data("iris_l2_20250328_225628_3400109360_cutout_raster.tar.gz")
    [scan] = raster_data([path])
    times = scan[scan.id["Time"]][:, 0, 0]
    assert (np.diff(times) < np.timedelta64(0, "s")).all()
    first, last = np.sort(times)[[0, -1]]
    frames = first + np.arange(30) * (last - first) / 29
    frames[5] = times[21] + (times[20] - times[21]) / 2  # a frame halfway between two steps: a tie
    frames[6] = frames[7]  # two frames at one time: the first
    gap = (last - first) / 29
    frames = np.concatenate([[first - gap], frames, [last + gap]])  # and one frame either side of the scan
    sji = slit_jaw(frames, scan)
    viewers = quicklook(bare_app, [scan, sji])
    [sji_viewer] = viewers["sji"]
    for step in (0, 10, 20, 21, scan.shape[0] - 1):
        viewers["spectrogram"].state.slices = (step, *viewers["spectrogram"].state.slices[1:])
        check_follower(bare_app, qtbot, times[step], sji, sji_viewer)
    # the slit-jaw image as master: the scan's offset at its timing step, NO MATCH outside its span
    lead(sji_viewer)
    step = scan.shape[0] - 1  # the point's, the scan's earliest
    for frame, matched in ((0, False), (1, True), (15, True), (len(frames) - 1, False)):
        sji_viewer.state.slices = (frame, 0, 0)
        delta = (times[step] - frames[frame]) / np.timedelta64(1, "s")
        text = f" · Δt {delta:+.1f} s" if matched else f"NO MATCH Δt = {delta:+.1f} s"
        qtbot.waitUntil(lambda text=text: text in readout(viewers["map"]))
    # a stack of the scan and its copy one scan later, with a slit-jaw image across both as master
    seconds = (last - first + np.median(np.abs(np.diff(times)))) / np.timedelta64(1, "s")
    copy = later_scan(path, tmp_path / "iris_l2_20250328_225628_3400109360_raster_t000_r00001.fits", seconds)
    [stack] = raster_data([path, copy], stack=True)
    later = stack[stack.id["Time"]]
    span = later.max() - first
    sji = slit_jaw(first + np.arange(40) * span / 39, stack, label="SJI_2796")
    viewers = quicklook(bare_app, [stack, sji])
    [sji_viewer] = viewers["sji"]
    [group] = bare_app.session.edit_subset_mode.edit_subset
    step = stack.shape[1] // 2  # the point's
    lead(sji_viewer)
    for frame in (0, 19, 20, 39):
        sji_viewer.state.slices = (frame, 0, 0)
        scan = expected_nearest(sji[sji.id["Time"]][frame, 0, 0], later[:, step, 0, 0])
        qtbot.waitUntil(lambda scan=scan: group.subset_state.slices[0] == slice(scan, scan + 1))
        assert group.subset_state.slices[1].start == step


def show_quicklook(qtbot, app, viewers):
    """Show ``app``, whose quicklook panels draw only in sight (`_draw_in_sight`), and wait until they have."""
    app.resize(1600, 1000)
    app.show()
    qtbot.waitUntil(lambda: not any(v.figure.canvas._draw_pending for v in glue_solar.quicklook._viewers(viewers)))
    resized(qtbot, glue_solar.quicklook._viewers(viewers))


def sit_and_stare(irispy_test_files):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["Si IV 1403"])
    return raster, image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))


def test_glue_draws_between_the_viewers_of_a_quicklook(bare_app, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    events = []
    timer = QTimer()
    timer.setInterval(0)
    timer.timeout.connect(lambda: events.append("turn"))
    new_data_viewer = bare_app.new_data_viewer
    monkeypatch.setattr(bare_app, "new_data_viewer", lambda *args, **kwargs: (
        events.append("viewer") or new_data_viewer(*args, **kwargs)
    ))
    timer.start()
    quicklook(bare_app, [raster, sji])
    timer.stop()
    viewers = [i for i, event in enumerate(events) if event == "viewer"]
    assert len(viewers) == 5
    assert all(i > 0 and events[i - 1] == "turn" for i in viewers)  # the event loop turned before each viewer


def test_a_slit_jaw_image_leads_the_time_once_moved_by_hand_until_a_click_on_the_raster(
    bare_app, qtbot, irispy_test_files
):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    sji_viewer, raster_map, coord = viewers["sji"][0], viewers["map"], coordinator(bare_app.data_collection)
    plain = image(bare_app, sji, 2, 1)  # and on an Image viewer outside the quicklook
    sji_viewer.toolbar.active_tool = "image:point_selection"
    exposures, _ = describe.nearest(describe.times(sji, None), describe.times(raster, None))  # of each frame

    def leader():
        qtbot.wait(20)
        return coord._master(describe.observation_key(raster))

    def controls(viewer):
        return viewer.options_widget().slice_helper._sliders[0]

    def drag(viewer, value):
        slider = controls(viewer).value_slice_center
        slider.setSliderDown(True)
        slider.setSliderPosition(value)
        slider.setSliderDown(False)

    assert leader() is raster
    slide(sji_viewer, 0, 3)  # as code, a session or a blink does
    assert leader() is raster
    for viewer in (sji_viewer, plain):
        for name, move in (
            ("next", lambda c: c.button_next.click()),
            ("last", lambda c: c.button_last.click()),
            ("drag", lambda c: drag(viewer, 7)),
            ("page", lambda c: c.value_slice_center.triggerAction(QtWidgets.QSlider.SliderPageStepSub)),
            ("wheel or arrow", lambda c: c.value_slice_center.triggerAction(QtWidgets.QSlider.SliderSingleStepAdd)),
            ("typed", lambda c: QTest.keyClicks(c.text_slider_label, "1")),
        ):
            move(controls(viewer))
            assert leader() is sji, name
            frame = sji_viewer.state.slices[0]
            assert (viewer.state.slices[0], coord.point.slices[0].start) == (frame, exposures[frame]), name
            # a click on a slit-jaw image leaves it the lead, one on a raster panel takes it back
            click(sji_viewer, *raster_point_on_sji(raster, sji, 30, 20))
            assert leader() is sji
            select_point(raster_map, 30, 20)
            assert (leader(), coord.masters) == (raster, {})
            assert coord.point.slices[0] == slice(30, 31)
    # its play leads, D and F move it, and a click on the raster takes it there and stops it, or it took the time on
    slider, exposure = controls(sji_viewer), controls(viewers["spectrogram"])
    slider.button_forw.click()
    slider._play_timer.start(1_000_000)  # its ticks come from the test
    slider._play_timer.timeout.emit()
    assert leader() is sji
    before = sji_viewer.state.slices[0]
    press(raster_map, Qt.Key_F)
    assert (leader(), sji_viewer.state.slices[0]) == (sji, before + 1)
    assert slider._play_timer.isActive()
    select_point(raster_map, 40, 20)
    assert (leader(), slider._play_timer.isActive()) == (raster, False)
    [frame], _ = describe.nearest(describe.times(raster, None)[[40]], describe.times(sji, None))
    assert (sji_viewer.state.slices[0], coord.point.slices[0].start) == (frame, 40)
    # the raster's own slider of time, and the mouse followed over it, take the lead back too; its play gives way to a
    # slit-jaw image stepped, the map's along wavelength plays on
    exposure.button_next.click()
    assert (leader(), coord.point.slices[0].start) == (raster, 41)
    waves = raster_map.options_widget().slice_helper._sliders[2]
    for played in (exposure, waves):
        played.button_forw.click()
        played._play_timer.start(1_000_000)
    slider.button_next.click()
    assert (leader(), exposure._play_timer.isActive(), waves._play_timer.isActive()) == (sji, False, True)
    exposure.button_next.click()
    assert leader() is raster
    controls(sji_viewer).button_first.click()
    assert leader() is sji
    raster_map.toolbar.active_tool = "solar:follow_lock"
    hover(qtbot, raster_map, 25, 10)
    assert (leader(), coord.point.slices[0].start) == (raster, 25)


def test_a_scan_s_quicklook_opens_at_its_own_time_after_a_slit_jaw_image_led(bare_app, qtbot, irispy_test_files):
    # the image stepped in the first scan's tab led on, and the panels of the scan opened after it were gray
    files = [str(path) for path in sorted(irispy_test_files) if "3860258481_raster" in path.name]
    first, _, late = raster_data(files, ["Si IV 1403"])
    times = np.arange(first["Time"].min(), late["Time"].max(), np.timedelta64(20, "s"))
    sji = slit_jaw(times, first)
    [panel] = quicklook(bare_app, [first, sji])["sji"]
    panel.options_widget().slice_helper._sliders[0].button_next.click()
    qtbot.waitUntil(lambda: leads() in readout(panel))
    viewers = quicklook(bare_app, [late, sji])
    qtbot.waitUntil(lambda: leads() not in readout(viewers["sji"][0]))
    assert "NO MATCH" not in readout(viewers["map"])
    assert late["Time"].min() <= times[viewers["sji"][0].state.slices[0]] <= late["Time"].max()


def test_time_sync_without_a_raster_point(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    coord = coordinator(bare_app.data_collection)
    viewers["spectrogram"].state.slices = (1, *viewers["spectrogram"].state.slices[1:])
    qtbot.waitUntil(lambda: sji_viewer.state.slices[0] == 0)
    select_point(sji_viewer, 10, 20)  # a slit-jaw click leaves the frame where it is
    qtbot.wait(20)
    assert sji_viewer.state.slices[0] == 0
    menu_action(viewers["map"], "Clear point").trigger()  # and the exposure slider still leads
    top = raster.shape[1] - 1  # also after a slit-jaw click past the slit's end, which leaves no point
    select_point(sji_viewer, *np.round(past(raster, sji, (1, top), (1, top - 1), 0)))
    qtbot.wait(20)
    assert coord.point is None
    viewers["spectrogram"].state.slices = (186, *viewers["spectrogram"].state.slices[1:])
    expected = expected_nearest(raster_time(raster, (186,)), sji[sji.id["Time"]][:, 0, 0])
    qtbot.waitUntil(lambda: sji_viewer.state.slices[0] == expected)
    assert leads(186, "exposure") in readout(viewers["spectrogram"])
    for step in range(0, 187, 11):  # one cached pair, whichever exposure
        viewers["spectrogram"].state.slices = (step, *viewers["spectrogram"].state.slices[1:])
        qtbot.wait(5)
    assert len(coord._pairs) == 1


def test_a_new_dataset_never_gets_the_time_pairs_of_a_freed_one(qtbot, monkeypatch):
    # CPython often gives a new dataset the address, so the id(), of one freed before: here always
    monkeypatch.setattr(glue_solar.quicklook, "id", lambda obj: 0, raising=False)
    like = Data(label="raster")
    like.meta = {"OBSID": "1", "STARTOBS": "2021-01-01T00:00:00"}
    coord, master = Coordinator(DataCollection()), slit_jaw(seconds(0, 10000, 20000), like)
    coord._pair(master, slit_jaw(seconds(0, 10000, 20000), like), None, None)
    later = slit_jaw(seconds(-10000, 0, 10000), like)
    assert list(coord._pair(master, later, None, None)[0]) == [1, 2, 2]


def test_the_coordinator_lets_a_removed_dataset_go(qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    collection = DataCollection([raster, sji])
    coord = coordinator(collection)
    point = collection.new_subset_group(
        label="Point", subset_state=PixelSubsetState(raster, [slice(9, 10), slice(20, 21), slice(None)])
    )
    coord.own(point, [])
    coord.set_master(sji)
    coord.move_master(raster, 9)
    coord._pair(sji, raster, None, None)
    coord._kept = (sji, point.subset_state, None, 0)  # as a slit-jaw click leaves it
    freed = [weakref.ref(data) for data in (raster, sji)]
    collection.clear()
    del raster, sji
    gc.collect()
    assert [ref() for ref in freed] == [None, None]
    assert type(point.subset_state) is SubsetState  # emptied, as Clear point empties it


def test_the_coordinator_lets_a_removed_raster_go_after_its_point(qtbot, irispy_test_files):
    raster, _ = sit_and_stare(irispy_test_files)
    collection = DataCollection([raster])
    coord = coordinator(collection)
    state = PixelSubsetState(raster, [slice(9, 10), slice(20, 21), slice(None)])
    point = collection.new_subset_group(label="Point", subset_state=state)
    assert coord.point is state
    coord._outside = ("viewer", SubsetState())  # clicked outside the raster before
    collection.remove_subset_group(point)
    freed = weakref.ref(raster)
    collection.remove(raster)
    del raster, point, state
    gc.collect()
    assert freed() is None
    assert not coord.outside_raster("viewer")


@pytest.mark.parametrize("left", [False, True], ids=["alone", "with a viewer left"])
def test_a_quicklook_lets_its_removed_datasets_go(bare_app, qtbot, irispy_test_files, left):
    # after clicks and a region drawn, which Undo would keep; the tab closes, or stays for the viewer left in it
    raster, sji = sit_and_stare(irispy_test_files)
    collection, undo = bare_app.data_collection, bare_app._actions["undo"]
    kept = Data(x=np.ones((2, 2)), label="kept")
    collection.append(kept)
    viewers = quicklook(bare_app, [raster, sji])
    tab, others = bare_app.current_tab, [bare_app.new_data_viewer(ImageViewer, data=kept)] if left else []
    menu_action(viewers["map"], "Row at the point").trigger()
    press(viewers["map"], Qt.Key_F)
    select_point(viewers["sji"][0], *clicked(viewers["sji"][0], raster, 0, 30)[0])
    viewers["map"].apply_roi(RectangularROI(0.5, 2.5, 10.5, 20.5))
    collection.remove_subset_group(collection.subset_groups[-1])
    qtbot.waitUntil(undo.isEnabled)
    deleted = []
    listener = HubListener()  # the subsets of a removed dataset go silently: any thread may free them
    collection.hub.subscribe(
        listener, SubsetDeleteMessage, handler=lambda message: deleted.append(message.subset.data.label)
    )
    panels = [viewer for viewer in bare_app.viewers[-1] if viewer not in others]
    freed = [weakref.ref(item) for item in (raster, sji, *panels, *(panel.state for panel in panels))]
    collection.remove(sji)
    qtbot.wait(20)
    assert hasattr(tab, "_solar_quicklook")  # the raster's panels stay
    collection.remove(raster)
    del raster, sji, viewers, panels
    qtbot.waitUntil(lambda: not any(ref() for ref in freed))  # with no collection but glue-solar's own
    if left:  # its toolbar back, and the quicklook's gone
        assert (others[0].toolbar.parentWidget(), others[0].toolbar.isEnabled()) == (others[0], True)
        assert (hasattr(tab, "_solar_toolbar"), tab.viewport().y()) == (False, 0)
        assert not tab.testOption(QtWidgets.QMdiArea.DontMaximizeSubWindowOnActivation)  # as glue's other tabs
    assert set(deleted) <= {"kept"}  # the point's and the row's
    assert not undo.isEnabled()
    assert (list(collection), list(collection.subset_groups)) == ([kept], [])
    assert list(map(list, bare_app.viewers)) == [[], *[others] * left]


def test_results_left_open_let_a_quicklooks_removed_datasets_go(bare_app, qtbot, irispy_test_files):
    # the light curves, which follow its point, and its region, which stays in glue's list
    raster, sji = sit_and_stare(irispy_test_files)
    collection = bare_app.data_collection
    viewers = quicklook(bare_app, [raster, sji])
    menu_action(viewers["map"], POINT_CURVES).trigger()
    curves, tab = bare_app.viewers[-1][-1], bare_app.current_tab
    viewers["map"].apply_roi(RectangularROI(0.5, 2.5, 10.5, 20.5))
    region = collection.subset_groups[-1]
    freed = [weakref.ref(item) for item in (raster, sji, *glue_solar.quicklook._viewers(viewers))]
    select_point(viewers["map"], 30, 12)  # which the curves follow a moment later, their raster gone by then
    collection.remove(sji)
    collection.remove(raster)
    glue_solar.glue_patches.COLLECT.stop()  # as on a slow computer, where it runs before the quicklook has let go
    del raster, sji, viewers
    qtbot.waitUntil(lambda: not any(ref() for ref in freed))
    assert not hasattr(tab, "_solar_quicklook")
    assert list(bare_app.viewers[-1]) == [curves]
    assert region in collection.subset_groups
    curves.close(warn=False)
    qtbot.wait(300)  # no quicklook is there to lay out again, nor point to follow


@pytest.mark.parametrize("shown", [True, False], ids=["diagram open", "diagram closed"])
def test_datasets_removed_before_the_diagram_of_their_path_go(bare_app, qtbot, irispy_test_files, shown):
    # as from the top of glue's list down: the diagram's keeps the map it was drawn in
    raster, sji = sit_and_stare(irispy_test_files)
    collection = bare_app.data_collection
    viewers = quicklook(bare_app, [raster, sji])
    tool = viewers["map"].toolbar.tools["solar:path"]
    viewers["map"].toolbar.active_tool = "solar:path"
    for _ in range(3):
        tool._extract([5, 60], [10, 30])
        diagram = bare_app.viewers[-1][-1]
        if not shown:
            diagram.close(warn=False)
    assert len(tool._slice_viewers) == (3 if shown else 1)
    diagram.toolbar.active_tool = "solar:path_crosshair" if shown else None  # which asks for the map as it closes
    freed = [weakref.ref(data) for data in collection]
    assert len(freed) == 5
    del raster, sji, viewers, tool, diagram
    while len(collection):
        collection.remove(collection[0])
        qtbot.wait(20)
    qtbot.waitUntil(lambda: not any(ref() for ref in freed))


@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed first"])
def test_a_quicklook_lets_its_removed_datasets_go_beside_another(bare_app, qtbot, irispy_test_files, closed):
    # of one observation: the panels left open took the point off as it was made, and follow the time of both
    raster, sji = sit_and_stare(irispy_test_files)
    [other] = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["C II 1336"])
    left = quicklook(bare_app, [other])
    quicklook(bare_app, [raster, sji])
    qtbot.wait(20)
    freed = [weakref.ref(item) for item in (raster, sji, *bare_app.viewers[-1])]
    if closed:
        bare_app.close_tab(bare_app.tab_count - 1, warn=False)
    bare_app.data_collection.remove(sji)
    bare_app.data_collection.remove(raster)
    del raster, sji
    qtbot.waitUntil(lambda: not any(ref() for ref in freed))
    assert bare_app.tab_names[1:] == [f"IRIS {other.meta['OBSID']}"]
    select_point(left["map"], 30, 12)
    qtbot.waitUntil(lambda: left["spectrogram"].state.slices[0] == 30)


def test_the_coordinator_lets_a_region_on_a_removed_raster_go(qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    collection = DataCollection([raster, sji])
    coord = coordinator(collection)
    region = RoiSubsetState(raster.pixel_component_ids[2], raster.pixel_component_ids[1], RectangularROI(1, 3, 1, 3))
    point = collection.new_subset_group(label="Point", subset_state=region)
    coord.own(point, [])
    # a slit-jaw point, which a click outside the raster would take back to the region (`_to_raster`)
    point.subset_state = PixelSubsetState(sji, [slice(None), slice(2, 3), slice(3, 4)])
    freed = weakref.ref(raster)
    collection.remove(raster)
    del raster, region
    gc.collect()
    assert point not in coord._before
    assert freed() is None


def test_the_coordinator_keeps_the_last_state_of_a_quicklook_s_point_alone(qtbot):
    # another group's would keep its dataset, or a cut its map, once removed: no subset is left to say the group goes
    data = Data(x=np.arange(6.0), label="plain")
    collection = DataCollection([data])
    coord = coordinator(collection)
    group = collection.new_subset_group(label="typed", subset_state=data.id["x"] > 1)
    group.subset_state = data.id["x"] > 2
    assert group not in coord._before
    coord.own(group, [])
    group.subset_state = data.id["x"] > 3
    assert coord._before[group] is group.subset_state


@pytest.mark.parametrize("shown", [True, False], ids=["shown", "hidden"])
def test_a_closed_tab_takes_its_point_and_cuts_along(bare_app, qtbot, irispy_test_files, shown):
    raster, sji = sit_and_stare(irispy_test_files)
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    other = quicklook(bare_app, [raster, sji])
    [kept] = mode.edit_subset
    viewers = quicklook(bare_app, [raster, sji])
    [point] = mode.edit_subset
    menu_action(viewers["map"], "Row at the point").trigger()
    region = collection.new_subset_group("region", raster.pixel_component_ids[0] > 5)
    assert [group.label for group in collection.subset_groups] == ["Point", "Point", "Row", "region"]
    bare_app.tab_widget.setCurrentIndex(0)
    dragged = bare_app.new_data_viewer(ImageViewer, data=raster)
    dragged.add_subset(next(subset for subset in point.subsets if subset.data is raster))
    bare_app.tab_widget.setCurrentIndex(2 if shown else 1)
    bare_app.close_tab(2, warn=False)
    assert list(collection.subset_groups) == [kept, region]
    assert all(getattr(layer.layer, "group", kept) in (kept, region) for layer in dragged.state.layers)
    # the quicklook left has its point, which a click moves
    assert mode.edit_subset == [kept]
    select_point(other["map"], 30, 12)
    qtbot.waitUntil(lambda: other["spectrogram"].state.slices[0] == 30)


def test_a_quicklook_s_tab_closes_once_its_data_are_all_removed(bare_app, qtbot, irispy_test_files):
    collection = bare_app.data_collection
    raster, sji = sit_and_stare(irispy_test_files)
    quicklook(bare_app, [raster, sji])
    bare_app.close_tab(0, warn=False)  # glue does not close the last tab
    collection.remove(raster)
    qtbot.wait(20)
    assert [viewer.state.title for viewer in bare_app.viewers[0]] == ["SJI 1400"]
    tree = bare_app._layer_widget.ui.layerTree
    tree.grab()  # with "Point"
    collection.remove(sji)
    qtbot.waitUntil(lambda: bare_app.tab_names != [f"IRIS {raster.meta['OBSID']}"])
    tree.grab()  # not its row, which raised
    assert list(map(list, bare_app.viewers)) == [[]]
    assert list(collection.subset_groups) == []
    # not one with a viewer the user added
    raster, sji = sit_and_stare(irispy_test_files)
    quicklook(bare_app, [raster, sji])
    table = Data(label="table", x=[1.0, 2.0])
    collection.append(table)
    added = bare_app.new_data_viewer(ScatterViewer, data=table)
    collection.remove(raster)
    collection.remove(sji)
    qtbot.wait(50)
    assert list(map(list, bare_app.viewers)) == [[], [added]]


def test_the_exposure_s_subset_goes_with_the_light_curves_it_marks(bare_app, qtbot, irispy_test_files):
    collection, tree = bare_app.data_collection, bare_app._layer_widget.ui.layerTree
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [point] = collection.subset_groups
    for left in ([raster, sji], []):
        menu_action(viewers["map"], POINT_CURVES).trigger()
        qtbot.waitUntil(lambda: len(markers(bare_app)) == 1)
        tree.grab()
        for data in [data for data in collection if data not in left]:
            collection.remove(data)
        assert markers(bare_app) == []
        tree.grab()  # not its row, which raises
        qtbot.wait(20)
        assert list(collection.subset_groups) == ([point] if left else [])


@pytest.mark.parametrize(("ms", "offset"), [(-49, "+0.0 s"), (0, "+0.0 s"), (-51, "-0.1 s"), (3251, "+3.3 s")])
def test_a_time_offset_that_rounds_to_zero_has_no_minus_sign(ms, offset):
    assert _sync_text(("match", np.timedelta64(ms, "ms")), None) == f"Δt {offset}"
    assert _sync_text(("no match", np.timedelta64(ms, "ms")), None) == f"NO MATCH Δt = {offset}"


def test_each_follower_viewer_reads_its_own_frame(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    viewers["spectrogram"].state.slices = (1, *viewers["spectrogram"].state.slices[1:])
    qtbot.waitUntil(lambda: " · Δt " in readout(sji_viewer))
    other = bare_app.new_data_viewer(ImageViewer, data=sji)  # a new viewer joins the master's time
    qtbot.waitUntil(lambda: other.state.slices[0] == sji_viewer.state.slices[0])
    other.state.slices = (40, 0, 0)  # moved away by hand: its own offset, and grayed
    offset = sji[sji.id["Time"]][40, 0, 0] - raster_time(raster, (1,))
    qtbot.waitUntil(lambda: f"NO MATCH Δt = {offset / np.timedelta64(1, 's'):+.1f} s" in readout(other))
    assert " · Δt " in readout(sji_viewer)


def time_series(app, data):
    """A Scatter plot against time of a table of ``data``'s observation with a row at each of its exposures."""
    table = Data(label="series", Time=data[data.id["Time"]][:, 0, 0], value=np.arange(data.shape[0], dtype=float))
    table.meta = {key: data.meta[key] for key in ("OBSID", "STARTOBS")}
    app.data_collection.append(table)
    scatter = app.new_data_viewer(ScatterViewer, data=table)
    scatter.state.x_att, scatter.state.y_att = table.id["Time"], table.id["value"]
    return scatter


def markers(app):
    """The `MARK` groups of ``app``."""
    return [group for group in app.data_collection.subset_groups if group.label == MARK]


def marks(app, data, index):
    """Whether ``app``'s one `MARK` selects the exposure of ``data`` at ``index`` along its first axis."""
    view = (index, *[0] * (data.ndim - 1))
    middle = data[data.id["Time"]][view]
    half = np.timedelta64(int(data[data.id["Exposure time"]][view] * 1e9) // 2, "ns")
    return [(group.subset_state.lo, group.subset_state.hi) for group in markers(app)] == [(middle - half, middle + half)]


def test_the_master_exposure_shows_on_a_datetime_scatter_plot(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    bare_app.data_collection.append(raster)
    mine = bare_app.data_collection.new_subset_group(label="mine", subset_state=raster.pixel_component_ids[0] > 3)
    goes = Data(label="goes", t=raster[raster.id["Time"]][:, 0, 0], flux=np.arange(raster.shape[0], dtype=float))
    bare_app.data_collection.append(goes)
    unrelated = bare_app.new_data_viewer(ScatterViewer, data=goes)  # a time plot of other data, first
    unrelated.state.x_att, unrelated.state.y_att = goes.id["t"], goes.id["flux"]
    viewers = quicklook(bare_app, [raster, sji])
    [point] = bare_app.session.edit_subset_mode.edit_subset
    scatter = time_series(bare_app, raster)
    spectrogram = viewers["spectrogram"]
    spectrogram.state.slices = (7, *spectrogram.state.slices[1:])  # the master's exposure
    qtbot.waitUntil(lambda: marks(bare_app, raster, 7))
    [group] = markers(bare_app)
    assert isinstance(group.subset_state, RangeSubsetState)  # as a range dragged on its time axis
    assert group.subset_state.att is scatter.state.x_att
    assert bare_app.session.edit_subset_mode.edit_subset == [point]
    assert mine.subset_state.left is raster.pixel_component_ids[0]  # the user's own stays
    # drawn on the Scatter plot only, at that exposure's row
    [layer] = [layer for layer in scatter.layers if getattr(layer.layer, "group", None) is group]
    assert layer.enabled
    assert layer.visible
    np.testing.assert_array_equal(np.flatnonzero(layer.layer.to_mask()), [7])
    assert len(layer.plot_artist.get_xdata()) == 1
    others = [layer.layer for viewer in bare_app.viewers[-1] if viewer is not scatter for layer in viewer.layers]
    assert group not in [getattr(layer, "group", None) for layer in others]
    image = bare_app.new_data_viewer(ImageViewer, data=raster)  # nor on a viewer opened since, which glue gives it
    spectrogram.state.slices = (100, *spectrogram.state.slices[1:])  # it moves with the master
    qtbot.waitUntil(lambda: marks(bare_app, raster, 100))
    assert group not in [getattr(layer.layer, "group", None) for layer in image.layers]
    image.close(warn=False)
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)  # and with a new master
    sji_viewer.state.slices = (3, 0, 0)
    qtbot.waitUntil(lambda: marks(bare_app, sji, 3))
    scatter.close(warn=False)  # a closed plot is left, a new one marked
    scatter = time_series(bare_app, raster)
    sji_viewer.state.slices = (4, 0, 0)
    qtbot.waitUntil(lambda: marks(bare_app, sji, 4) and group.subset_state.att is scatter.state.x_att)
    [layer] = [layer for layer in scatter.layers if getattr(layer.layer, "group", None) is group]
    assert layer.enabled
    synced = []
    coordinator(bare_app.data_collection).add_listener(lambda *args: synced.append(args))
    lo = group.subset_state.lo
    bare_app.data_collection.remove_subset_group(group)  # deleting it stops it
    sji_viewer.state.slices = (5, 0, 0)
    qtbot.waitUntil(lambda: bool(synced))
    assert markers(bare_app) == []
    assert group.subset_state.lo == lo


def footprint(raster, sji, frame=0):
    """The raster's four corners in the slit-jaw image's ``frame``, from both datasets' own coordinates."""
    corners = [(step, slit) for step in (0, raster.shape[0] - 1) for slit in (0, raster.shape[1] - 1)]
    return np.transpose([raster_point_on_sji(raster, sji, step, slit, frame) for step, slit in corners])


def test_a_late_scan_s_slit_jaw_panel_opens_on_its_field_in_the_frame_nearest_it(bare_app, irispy_test_files):
    # hours into an observation, the slit-jaw image has followed the Sun: zoomed to where the scan is in the first frame,
    # its panel was 171 pixels off the slit, and with no frame in time showed the first
    raster, sji = sit_and_stare(irispy_test_files)
    last = sji.shape[0] - 1
    late = sji["Time"][last, 0, 0] - raster["Time"][0, 0, 0] + np.timedelta64(300, "s")
    raster.update_components({raster.id["Time"]: raster["Time"] + late})
    [viewer] = quicklook(bare_app, [raster, sji])["sji"]
    assert viewer.state.slices[0] == last
    assert "NO MATCH" in readout(viewer)
    x, _ = footprint(raster, sji, last)
    first, _ = footprint(raster, sji)
    assert abs(x.mean() - first.mean()) > 5
    assert (viewer.state.x_min + viewer.state.x_max) / 2 == pytest.approx((x.min() + x.max()) / 2, abs=0.5)


def test_slit_jaw_panels(bare_app, qtbot, tmp_path, monkeypatch, irispy_test_files):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], ["Si IV 1403"])
    channels = (1330, 1400, 2796, 2832)
    sjis = [image_data(find_irispy_test_file(irispy_test_files, SNS.format(f"SJI_{c}_t000"))) for c in channels]
    viewers = quicklook(bare_app, [raster, *sjis])
    assert [viewer.state.title for viewer in viewers["sji"]] == [f"SJI {c}" for c in channels]
    # each opens on the raster's field of view in its first frame, centered, with a margin
    for viewer, sji in zip(viewers["sji"], sjis):
        x, y = footprint(raster, sji)
        margin = max(10, 0.1 * max(np.ptp(x), np.ptp(y)))
        state = viewer.state
        assert state.x_min <= x.min() - margin + 1e-6
        assert x.max() + margin - 1e-6 <= state.x_max
        assert state.y_min <= y.min() - margin + 1e-6
        assert y.max() + margin - 1e-6 <= state.y_max
        assert (state.x_min + state.x_max) / 2 == pytest.approx((x.min() + x.max()) / 2, abs=0.5)
        assert (state.y_min + state.y_max) / 2 == pytest.approx((y.min() + y.max()) / 2, abs=0.5)

    # all follow the time master, and the matched frame holds the raster point
    coord = coordinator(bare_app.data_collection)
    spectrogram = viewers["spectrogram"]
    for step in (120, 186):
        spectrogram.state.slices = (step, *spectrogram.state.slices[1:])
        for viewer, sji in zip(viewers["sji"], sjis):
            assert check_follower(bare_app, qtbot, raster_time(raster, (step,)), sji, viewer)
            assert "outside SJI FOV" not in readout(viewer)

    # the point is placed through the displayed frame: off the image at the other end of the run
    sji_viewer, sji = viewers["sji"][1], sjis[1]
    n, ny, nx = sji.shape
    sji_viewer.state.slices = (0, 0, 0)  # moved back by hand: the last exposure is off the first frame
    assert coord.point_on(sji_viewer)[0] > nx - 0.5 + 2
    assert "outside SJI FOV" in readout(sji_viewer)
    [group] = bare_app.session.edit_subset_mode.edit_subset
    point = group.subset_state
    group.subset_state = SubsetState()  # another selection replaces the point, and the label goes
    qtbot.waitUntil(lambda: "outside SJI FOV" not in readout(sji_viewer))
    group.subset_state = PixelSubsetState(raster, [slice(0, 1), *point.slices[1:]])
    qtbot.waitUntil(lambda: leads(0, "exposure") in readout(spectrogram))
    sji_viewer.state.slices = (n - 1, 0, 0)  # the first exposure is off the last frame
    assert coord.point_on(sji_viewer)[0] < -0.5 - 2
    assert "outside SJI FOV" in readout(sji_viewer)
    sji_viewer.state.x_att = sji.pixel_component_ids[0]  # with the frame axis shown there is no frame to place it in
    assert coord.point_on(sji_viewer) is None
    assert "outside SJI FOV" not in readout(sji_viewer)
    sji_viewer.state.x_att = sji.pixel_component_ids[2]
    assert "outside SJI FOV" in readout(sji_viewer)
    bare_app.data_collection.remove_subset_group(group)  # deleting the point's group takes the label too
    qtbot.waitUntil(lambda: "outside SJI FOV" not in readout(sji_viewer))

    # the label's bounds on every edge, with the point placed by hand (the fixture's slit spans the image)
    tool = sji_viewer.toolbar.tools["solar:frame_time"]
    for where, outside in [
        ((nx / 2, ny - 0.5 + 2.5), True),
        ((nx / 2, -0.5 - 2.5), True),
        ((nx - 0.5 + 2.5, ny / 2), True),
        ((-0.5 - 2.5, ny / 2), True),
        ((nx / 2, ny - 0.5 - 2.5), False),
        ((nx / 2, -0.5 + 2.5), False),
        ((nx - 0.5 - 2.5, ny / 2), False),
        ((-0.5 + 2.5, ny / 2), False),
    ]:
        monkeypatch.setattr(coord, "point_on", lambda viewer, where=where: where)
        tool._refresh()
        assert ("outside SJI FOV" in readout(sji_viewer)) is outside, where

    deconvolved = tmp_path / SNS.format("SJI_2796_t000_deconvolved")
    shutil.copy2(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")), deconvolved)
    viewers = quicklook(bare_app, [raster, image_data(deconvolved)])
    assert [viewer.state.title for viewer in viewers["sji"]] == ["SJI 2796 (deconvolved)"]



def overlays(viewer):
    """The slit line's data while it shows, and where the raster point's marker is while it shows."""
    tool = viewer.toolbar.tools["solar:coordinate"]
    slit, marker = tool._slit, tool._marker
    return (
        slit.get_xydata().tolist() if slit.get_visible() else None,
        tuple(marker.get_xydata()[0]) if marker.get_visible() else None,
    )


def test_slit_and_point_on_a_slit_jaw_image(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    # the fixture keeps full-size slit positions for 10x smaller frames: give each frame its own
    n, ny, nx = sji.shape
    slit = np.linspace(3, nx - 4, n)  # 0-based, as irispy gives them
    slit[[5, 6]] = -1, np.nan  # frames without a slit position
    sji.meta["slit x position"] = slit
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    coord = coordinator(bare_app.data_collection)
    for frame in (0, n // 2, n - 1):
        sji_viewer.state.slices = (frame, 0, 0)
        assert overlays(sji_viewer)[0] == [[slit[frame], -0.5], [slit[frame], ny - 0.5]]
    for frame in (5, 6):
        sji_viewer.state.slices = (frame, 0, 0)
        assert overlays(sji_viewer)[0] is None

    # the raster point follows the time master into the frame it matches
    for step in (1, 186):
        viewers["spectrogram"].state.slices = (step, *viewers["spectrogram"].state.slices[1:])
        qtbot.waitUntil(lambda step=step: f"exposure {step}" in readout(viewers["spectrogram"]))
        qtbot.waitUntil(lambda: " · Δt " in readout(sji_viewer))
        frame = sji_viewer.state.slices[0]
        where = coord.point_on(sji_viewer)
        assert where is not None
        assert -0.5 <= where[0] <= nx - 0.5
        assert -0.5 <= where[1] <= ny - 0.5
        assert overlays(sji_viewer) == ([[slit[frame], -0.5], [slit[frame], ny - 0.5]], pytest.approx(where))
    sji_viewer.state.slices = (0, 0, 0)  # moved back by hand: the late exposure is off the first frame
    assert overlays(sji_viewer)[1] is None
    assert "outside SJI FOV" in readout(sji_viewer)
    sji_viewer.state.slices = (frame, 0, 0)
    assert overlays(sji_viewer)[1] == pytest.approx(where)

    # shown transposed, both swap; with the frame axis shown, neither shows
    sji_viewer.state.x_att, sji_viewer.state.y_att = sji.pixel_component_ids[1], sji.pixel_component_ids[2]
    sji_viewer.state.slices = (frame, 0, 0)
    assert overlays(sji_viewer) == ([[-0.5, slit[frame]], [ny - 0.5, slit[frame]]], pytest.approx(where[::-1]))
    sji_viewer.state.x_att = sji.pixel_component_ids[0]
    assert overlays(sji_viewer) == (None, None)
    sji_viewer.state.x_att, sji_viewer.state.y_att = sji.pixel_component_ids[2], sji.pixel_component_ids[1]
    sji_viewer.state.slices = (frame, 0, 0)
    assert overlays(sji_viewer)[1] == pytest.approx(where)

    sji_viewer.show_crosshairs(1, 1)  # glue's own crosshair, which the PV slicer moves and hides, is another artist
    sji_viewer.hide_crosshairs()
    assert overlays(sji_viewer)[1] == pytest.approx(where)
    menu_action(viewers["map"], "Clear point").trigger()
    qtbot.waitUntil(lambda: overlays(sji_viewer)[1] is None)
    assert overlays(sji_viewer)[0] is not None  # the slit stays


def test_the_raster_point_is_placed_once_per_frame(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    coord = coordinator(bare_app.data_collection)
    [group] = bare_app.session.edit_subset_mode.edit_subset
    qtbot.wait(20)
    placed = []
    place = describe.frame_pixels

    def counted(data, at, lon, lat):
        placed.append(at[0])
        return place(data, at, lon, lat)

    monkeypatch.setattr(describe, "frame_pixels", counted)
    viewers["spectrogram"].state.slices = (186, *viewers["spectrogram"].state.slices[1:])
    qtbot.waitUntil(lambda: " · Δt " in readout(sji_viewer))
    qtbot.wait(20)
    frame = sji_viewer.state.slices[0]
    # the frame-time readout and the marker share one projection through the frame's coordinates
    assert placed == [frame]
    # and it follows the point and the frame
    for slit in (group.subset_state.slices[1].start + 3, group.subset_state.slices[1].start):
        group.subset_state = PixelSubsetState(raster, [slice(186, 187), slice(slit, slit + 1), slice(None)])
        where = raster_point_on_sji(raster, sji, 186, slit, frame)
        qtbot.waitUntil(lambda where=where: overlays(sji_viewer)[1] == pytest.approx(where))
        assert coord.point_on(sji_viewer) == pytest.approx(where)
        sji_viewer.state.slices = (frame - 1, 0, 0)  # by hand
        where = raster_point_on_sji(raster, sji, 186, slit, frame - 1)
        assert overlays(sji_viewer)[1] == coord.point_on(sji_viewer) == pytest.approx(where)
        sji_viewer.state.slices = (frame, 0, 0)


def test_no_raster_point_on_another_observation(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster])
    other = image_data(find_irispy_test_file(irispy_test_files, "iris_l2_20230408_110821_3880012095_SJI_1400_t000.fits"))
    bare_app.data_collection.append(other)
    viewer = bare_app.new_data_viewer(ImageViewer, data=other)
    viewers["spectrogram"].state.slices = (1, *viewers["spectrogram"].state.slices[1:])
    qtbot.wait(20)
    assert overlays(viewer)[1] is None


def wavelengths(data):
    """The wavelength of each pixel along the last axis of ``data``, in Å, from its own coordinates."""
    wave = data[data.world_component_ids[-1], (0,) * (data.ndim - 1)] * u.Unit(data.coords.world_axis_units[0])
    return wave.to_value(u.AA)


def drawn(viewer, name):
    """
    Where the quicklook's ``name`` lines ('point', 'wavelength' or 'time') are on ``viewer``: ('x', positions) for
    lines at x positions, across the whole image or plot, ('y', positions) for lines at y positions, or None while
    they are hidden.
    """
    [line] = [line for line in viewer.axes.lines if line.get_gid() == f"solar:{name}"]
    if not line.get_visible():
        return None
    xy = line.get_xydata()
    ends = xy[~np.isnan(xy).any(axis=1)].reshape(-1, 2, 2)  # each line's two ends
    vertical = bool((ends[:, 0, 0] == ends[:, 1, 0]).all())
    if hasattr(viewer.state, "slices"):  # an image, crossed from edge to edge
        state = viewer.state
        other = (state.y_att if vertical else state.x_att).axis
        assert (np.sort(ends[:, :, int(vertical)]) == [-0.5, state.reference_data.shape[other] - 0.5]).all()
    else:  # the spectrum panel, from bottom to top
        assert vertical
        assert line.get_transform() == viewer.axes.get_xaxis_transform()
        assert (ends[:, :, 1] == [0, 1]).all()
    return ("x", list(ends[:, 0, 0])) if vertical else ("y", list(ends[:, 0, 1]))


def check_wavelength_lines(app, data):
    """The spectrum panel marks the wavelength of each raster panel with a wavelength slider, in its x unit."""
    viewers = quicklook(app, [data])
    spectrum, wave, axis = viewers["spectrum"], wavelengths(data), data.ndim - 1
    start = expected_start(data)[-1]
    assert drawn(spectrum, "wavelength") == ("x", [pytest.approx(wave[start])])
    slide(viewers["map"], axis, 3)
    assert drawn(spectrum, "wavelength") == ("x", [pytest.approx(wave[3])])
    spectrum.state.x_display_unit = "nm"
    assert drawn(spectrum, "wavelength") == ("x", [pytest.approx(wave[3] / 10)])
    slide(viewers["map"], axis, 14)
    assert drawn(spectrum, "wavelength") == ("x", [pytest.approx(wave[14] / 10)])
    # the spectrogram turned to step (or exposure) against slit: its wavelength slider, where it was, marks too
    viewers["spectrogram"].state.x_att = data.pixel_component_ids[data.ndim - 3]
    assert drawn(spectrum, "wavelength") == ("x", pytest.approx(sorted(wave[[start, 14]] / 10)))
    spectrum.state.x_att = data.pixel_component_ids[axis]  # against wavelength pixels: at the pixels
    assert drawn(spectrum, "wavelength") == ("x", sorted([start, 14]))
    spectrum.state.x_att = data.world_component_ids[0]  # against another axis: none
    assert drawn(spectrum, "wavelength") is None


def test_the_spectrum_panel_marks_the_map_wavelength(bare_app, scans):
    for data in scans:
        check_wavelength_lines(bare_app, data)


def lines(viewer):
    return {name: drawn(viewer, name) for name in ("point", "wavelength", "time")}


def test_lines_on_the_spectrogram_and_the_wavelength_panel(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    show_quicklook(qtbot, bare_app, viewers)
    spectrogram, panel = viewers["spectrogram"], viewers["wavelength"]
    exposure, slit, wavelength = expected_start(raster)
    # the point's slit on the spectrogram; its exposure, the map's wavelength and the time master's exposure on the
    # λ–time panel
    assert lines(spectrogram) == {"point": ("y", [slit]), "wavelength": None, "time": None}
    assert lines(panel) == {"point": ("y", [exposure]), "wavelength": ("x", [wavelength]), "time": ("y", [exposure])}
    assert lines(viewers["map"]) == {"point": None, "wavelength": None, "time": None}  # glue's crosshair only
    select_point(viewers["map"], 78, 10)
    qtbot.wait(20)
    assert lines(spectrogram)["point"] == ("y", [10])
    assert lines(panel) == {"point": ("y", [78]), "wavelength": ("x", [wavelength]), "time": ("y", [78])}
    slide(spectrogram, 0, 80)  # the lines move with the point, before the time sync: glue draws the panel once
    assert lines(panel) == {"point": ("y", [80]), "wavelength": ("x", [wavelength]), "time": ("y", [80])}
    qtbot.wait(20)
    draws = Counter()
    for role in ("wavelength", "spectrum"):
        canvas = viewers[role].figure.canvas
        monkeypatch.setattr(canvas, "draw", lambda draw=canvas.draw, role=role: draws.update([role]) or draw())
    slide(viewers["map"], 2, 5)
    qtbot.wait(20)
    assert lines(panel)["wavelength"] == ("x", [5])
    assert draws == {"wavelength": 1, "spectrum": 1}  # for their lines alone
    lead(viewers["map"])  # a time sync that moves nothing: no draw
    qtbot.wait(20)
    assert draws == {"wavelength": 1, "spectrum": 1}
    # a Profile's collapse of the map's wavelengths, at its center
    viewers["map"].state.slices = (*viewers["map"].state.slices[:2], AggregateSlice(slice(3, 8), 5, np.nansum))
    assert lines(panel)["wavelength"] == ("x", [5])
    assert drawn(viewers["spectrum"], "wavelength") == ("x", [pytest.approx(wavelengths(raster)[5])])
    # axes swapped, the lines turn with them
    panel.state.x_att = raster.pixel_component_ids[0]
    assert lines(panel) == {"point": ("x", [80]), "wavelength": ("y", [5]), "time": ("x", [80])}
    spectrogram.state.x_att = raster.pixel_component_ids[1]
    assert lines(spectrogram)["point"] == ("x", [10])
    # under a slit-jaw master the raster's exposure follows its frame, and both lines with it
    lead(viewers["sji"][0])
    slide(viewers["sji"][0], 0, 5)
    qtbot.wait(20)
    exposure = expected_nearest(sji[sji.id["Time"]][5, 0, 0], raster[raster.id["Time"]][:, 0, 0])
    assert lines(panel) == {"point": ("x", [exposure]), "wavelength": ("y", [5]), "time": ("x", [exposure])}
    # after Clear point only the time line, following the exposure slider of the raster master
    lead(viewers["map"])
    menu_action(viewers["map"], "Clear point").trigger()
    slide(spectrogram, 0, 120)
    qtbot.wait(20)
    assert lines(spectrogram)["point"] is None
    assert lines(panel) == {"point": None, "wavelength": ("y", [5]), "time": ("x", [120])}
    # a slit-jaw point, clicked on an image showing its frames, has no line on the raster panels
    viewers["sji"][0].state.x_att = sji.pixel_component_ids[0]
    select_point(viewers["sji"][0], 3, 2)
    qtbot.wait(20)
    assert coordinator(bare_app.data_collection).point.reference_data is sji
    assert lines(spectrogram)["point"] is lines(panel)["point"] is None
    panel.state.y_att = raster.pixel_component_ids[1]  # exposure against slit: no wavelength, no lines
    assert lines(panel) == {"point": None, "wavelength": None, "time": None}


def test_the_time_line_follows_a_slit_jaw_master(bare_app, qtbot, scans):
    scan, stack = scans
    # a stack's λ–scan panel marks the point's scan
    viewers = quicklook(bare_app, [stack])
    qtbot.wait(20)
    assert lines(viewers["wavelength"])["time"] == lines(viewers["wavelength"])["point"] == ("y", [0])
    slide(viewers["map"], 0, 2)
    qtbot.wait(20)
    assert lines(viewers["wavelength"])["time"] == lines(viewers["wavelength"])["point"] == ("y", [2])
    times = scan[scan.id["Time"]][:, 0, 0]
    frames = times[0] + (np.arange(24) - 2) * ((times[-1] - times[0]) / 19)  # about three per step
    viewers = quicklook(bare_app, [scan, slit_jaw(frames, scan)])
    [sji_viewer] = viewers["sji"]
    select_point(viewers["map"], 1, 30)
    qtbot.wait(20)
    assert lines(viewers["wavelength"])["time"] == ("y", [1])
    # a slit-jaw master moves nothing on a scanning raster: the line marks the step nearest its frame, hidden beyond
    # half a step's time
    lead(sji_viewer)
    for frame in (10, 0, 23, 4):
        slide(sji_viewer, 0, frame)
        qtbot.wait(20)
        step = nearest_frame(scan, frames[frame])
        assert lines(viewers["wavelength"])["time"] == (None if step is None else ("y", [step]))
        assert lines(viewers["wavelength"])["point"] == ("y", [1])
    assert nearest_frame(scan, frames[0]) is None
    overlays_toggled(bare_app, qtbot, viewers, sji_viewer)
    assert slits(sji_viewer) is None  # a slit-jaw image without coordinates places nothing


def slits(viewer):
    """The ends of each raster step's slit that the viewer's raster overlay draws, as (steps, 2, 2), or None."""
    [line] = [line for line in viewer.axes.lines if line.get_gid() == "solar:footprint"]
    if not line.get_visible():
        return None
    xy = line.get_xydata()
    return xy[~np.isnan(xy).any(axis=1)].reshape(-1, 2, 2)


def expected_slits(raster, sji, scan=0):
    """Each step's slit ends (a stack's at ``scan``) in the slit-jaw frame nearest its time, from their coordinates."""
    times = raster[raster.id["Time"]][(scan,) * (raster.ndim - 3) + (slice(None), 0, 0)]
    frames, top = sji[sji.id["Time"]][:, 0, 0], raster.shape[-2] - 0.5
    return np.array([
        [raster_point_on_sji(raster, sji, step, slit, expected_nearest(when, frames), scan) for slit in (-0.5, top)]
        for step, when in enumerate(times)
    ])


def overlays_toggled(app, qtbot, viewers, viewer):
    """Choose "Raster overlays" on ``viewer``, which moves nothing."""
    assert changes(app, qtbot, viewers, viewer.toolbar.actions["solar:raster_overlays"].trigger) == {}


@pytest.mark.remote_data
def test_raster_overlays_on_slit_jaw_images(bare_app, qtbot, irispy_data):
    """3620107423's 29 scans of a 4-step raster and its SJI 1400, which shows the slits upright, 6 pixels apart."""
    paths = irispy_data("iris_l2_20250613_123658_3620107423_raster.tar.gz")
    sji_path = irispy_data("iris_l2_20250613_123658_3620107423_SJI_1400_t000.fits.gz")
    # a scanning raster: each step's slit placed through the frame nearest its time, whichever frame shows
    [raster] = raster_data(paths[:1], ["C II 1336"])
    sji = image_data(sji_path)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    qtbot.wait(20)
    assert slits(sji_viewer) is None  # off until chosen
    overlays_toggled(bare_app, qtbot, viewers, viewers["map"])  # on any viewer of the observation
    expected = expected_slits(raster, sji)
    # and back to the frame nearest the raster's point, to which the next time sync moves it
    for frame in (0, sji.shape[0] - 1, sji_viewer.state.slices[0]):
        slide(sji_viewer, 0, frame)
        assert slits(sji_viewer) == pytest.approx(expected, abs=0.01)
    sji_viewer.state.x_att, sji_viewer.state.y_att = sji.pixel_component_ids[1], sji.pixel_component_ids[2]
    assert slits(sji_viewer) == pytest.approx(expected[:, :, ::-1], abs=0.01)  # transposed
    sji_viewer.state.x_att = sji.pixel_component_ids[0]  # with the frame axis shown: none
    assert slits(sji_viewer) is None
    sji_viewer.state.x_att, sji_viewer.state.y_att = sji.pixel_component_ids[2], sji.pixel_component_ids[1]
    assert slits(sji_viewer) == pytest.approx(expected, abs=0.01)
    overlays_toggled(bare_app, qtbot, viewers, sji_viewer)
    assert slits(sji_viewer) is None
    overlays_toggled(bare_app, qtbot, viewers, sji_viewer)  # on again

    # a stack: the slits of the scan its panels show, placed with that scan's own pointing, 1.7 pixels off scan 0's by
    # the last scan
    [stack] = raster_data(paths, ["C II 1336"], stack=True)
    [last] = raster_data(paths[-1:], ["C II 1336"])
    sji = image_data(sji_path)
    viewers = quicklook(bare_app, [stack, sji])
    [sji_viewer] = viewers["sji"]
    qtbot.wait(20)  # still on: the toggle is the observation's
    assert slits(sji_viewer) == pytest.approx(expected_slits(stack, sji, 0), abs=0.01)
    slide(viewers["map"], 0, 28)
    qtbot.wait(20)
    assert slits(sji_viewer) == pytest.approx(expected_slits(last, sji), abs=0.01)
    assert not np.allclose(expected_slits(stack, sji, 0), expected_slits(last, sji), atol=0.01)
    # and a region on the slit-jaw image reaches each scan of the stack through link_hpc in that scan's own pointing,
    # as it does that scan alone
    bare_app.data_collection.append(last)
    keep_hpc_linked(bare_app.data_collection)
    (x0, y0), (x1, y1) = slits(sji_viewer)[[0, -1], [0, 1]]
    region = draw_region(bare_app, sji_viewer, RectangularROI(x0 - 1, x1 + 1, (y0 + y1) / 2, y1 - 5))
    mask = stack.get_mask(region)
    np.testing.assert_array_equal(mask[0], raster.get_mask(region))
    np.testing.assert_array_equal(mask[-1], last.get_mask(region))
    assert (mask[0] != mask[-1]).any()


def test_raster_overlays_on_a_sit_and_stare_slit_jaw_image(bare_app, qtbot, monkeypatch, irispy_test_files):
    # a sit-and-stare's slits make one column, placed once, not at each frame step
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    overlays_toggled(bare_app, qtbot, viewers, sji_viewer)
    drawn_slits = slits(sji_viewer)
    assert drawn_slits == pytest.approx(expected_slits(raster, sji), abs=0.01)
    assert np.ptp(drawn_slits[:, :, 0]) < 1
    calls = inversions(monkeypatch, sji)
    for frame in (1, 2, 3):
        slide(sji_viewer, 0, frame)
    assert len(calls) == 3  # the raster point's, one per frame
    bare_app.data_collection.remove(raster)  # its slits go with it
    qtbot.wait(20)
    assert slits(sji_viewer) is None


def test_raster_overlays_on_a_slit_jaw_viewer_with_its_raster_in_none(bare_app, qtbot, monkeypatch, irispy_test_files):
    # the raster loaded, as File → Open Data Set leaves it, but in no viewer: its slits drawn, also where a shift of the
    # slit-jaw image's pointing moves them, and hidden again
    raster, sji = sit_and_stare(irispy_test_files)
    collection = bare_app.data_collection
    collection.extend([raster, sji])
    viewer = bare_app.new_data_viewer(ImageViewer, data=sji)
    toggle = viewer.toolbar.actions["solar:raster_overlays"].trigger
    toggle()
    drawn_slits = slits(viewer)
    assert drawn_slits == pytest.approx(expected_slits(raster, sji), abs=0.01)
    shift(monkeypatch, sji, collection, (10, -5))
    assert slits(viewer) == pytest.approx(expected_slits(raster, sji), abs=0.01)
    assert slits(viewer) != pytest.approx(drawn_slits, abs=1)
    toggle()
    assert slits(viewer) is None
    toggle()  # on again, then the raster removed: its slits go with it
    collection.remove(raster)
    qtbot.wait(20)
    assert slits(viewer) is None


@pytest.mark.remote_data
def test_the_map_line_marks_the_step_at_the_master_time(bare_app, qtbot, irispy_data):
    """3620107423's 29 scans of a 4-step raster, one every 20.6 s, and its SJI 1400, a frame every 10.3 s."""
    paths = irispy_data("iris_l2_20250613_123658_3620107423_raster.tar.gz")
    sji_path = irispy_data("iris_l2_20250613_123658_3620107423_SJI_1400_t000.fits.gz")
    [scan] = raster_data(paths[:1], ["C II 1336"])
    sji = image_data(sji_path)
    frames = sji[sji.id["Time"]][:, 0, 0]
    viewers = quicklook(bare_app, [scan, sji])
    [sji_viewer] = viewers["sji"]
    select_point(viewers["map"], 1, 30)
    qtbot.wait(20)
    assert drawn(viewers["map"], "step") is None  # off until chosen
    overlays_toggled(bare_app, qtbot, viewers, sji_viewer)
    assert drawn(viewers["map"], "step") == ("x", [1])  # the raster master's: the point's step
    lead(sji_viewer)
    for frame in (1, 0, 2, 57):  # the step taken nearest the frame, hidden beyond half a step's time (NO MATCH)
        slide(sji_viewer, 0, frame)
        qtbot.wait(20)
        step = nearest_frame(scan, frames[frame])
        assert drawn(viewers["map"], "step") == (None if step is None else ("x", [step]))
    assert nearest_frame(scan, frames[2]) is None
    overlays_toggled(bare_app, qtbot, viewers, viewers["spectrogram"])
    assert drawn(viewers["map"], "step") is None

    # a stack: the step of the scan the map shows
    [stack] = raster_data(paths, ["C II 1336"], stack=True)
    sji = image_data(sji_path)
    times = stack[stack.id["Time"]][:, :, 0, 0]
    viewers = quicklook(bare_app, [stack, sji])
    [sji_viewer] = viewers["sji"]
    select_point(viewers["map"], 2, 30)
    overlays_toggled(bare_app, qtbot, viewers, viewers["map"])
    lead(sji_viewer)
    shown_scans = set()
    for frame in (0, 1, 2, 3, 29, 30, 57):
        slide(sji_viewer, 0, frame)
        qtbot.wait(20)
        shown = viewers["map"].state.slices[0]
        shown_scans.add(shown)
        step = expected_nearest(frames[frame], times[shown])
        matched = abs(times[shown, step] - frames[frame]) <= np.median(np.diff(times[shown])) / 2
        assert drawn(viewers["map"], "step") == (("x", [step]) if matched else None), frame
    assert len(shown_scans) > 1


def test_the_spectrum_range_is_the_wavelength_panels(bare_app, qtbot, irispy_test_files):
    raster, _ = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster])
    spectrum, panel, spectrogram = (viewers[role].state for role in ("spectrum", "wavelength", "spectrogram"))
    wave = wavelengths(raster)
    exposures, wavelengths_shown = (panel.y_min, panel.y_max), (spectrogram.x_min, spectrogram.x_max)

    def show(low, high):
        spectrum.x_min, spectrum.x_max = low, high

    # a zoom on the spectrum panel moves no slider and gives the λ–time panel its wavelengths
    assert changes(bare_app, qtbot, viewers, lambda: show(wave[4], wave[9])) == {}
    assert (panel.x_min, panel.x_max) == (pytest.approx(4), pytest.approx(9))
    spectrum.x_display_unit = "nm"  # glue converts the range, the same wavelengths
    assert (panel.x_min, panel.x_max) == (pytest.approx(4), pytest.approx(9))
    show(wave[2] / 10, wave[12] / 10)
    assert (panel.x_min, panel.x_max) == (pytest.approx(2), pytest.approx(12))
    show(wave[0] / 10 - 0.1, wave[-1] / 10)  # past the window's first wavelength
    assert (panel.x_min, panel.x_max) == (pytest.approx(-0.1 / (wave[1] - wave[0]) * 10), pytest.approx(len(wave) - 1))
    assert (panel.y_min, panel.y_max) == exposures
    assert (spectrogram.x_min, spectrogram.x_max) == wavelengths_shown  # only the λ–time panel takes it
    # with wavelength up, the panel's y range
    panel.x_att = raster.pixel_component_ids[0]
    show(wave[5] / 10, wave[6] / 10)
    assert (panel.y_min, panel.y_max) == (pytest.approx(5), pytest.approx(6))


@pytest.mark.parametrize("unit", ["Angstrom", "nm"])
def test_navigate_moves_the_map_and_its_lines(bare_app, qtbot, scans, unit):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    spectrum = viewers["spectrum"]
    wave = (wavelengths(scan) * u.AA).to_value(unit)
    spectrum.state.x_display_unit = unit
    tools = spectrum.toolbar.tools["profile-analysis"]
    # behavior probe: glue-qt 0.4.2 compares Navigate's position with the data's own unit, Å (glue-qt #70 converts)
    if tools._profile_tools._get_axis_and_pixel_slice(scan, wave[3])[1] != 3:
        pytest.skip("glue-qt's Navigate takes positions in the data's own unit only")
    tools.activate()  # glue's profile tools open on Navigate
    y = (spectrum.state.y_min + spectrum.state.y_max) / 2

    def navigate(x):
        mouse(spectrum, "button_press_event", x, y)
        mouse(spectrum, "button_release_event", x, y)

    for j in (7, 3):
        assert changes(bare_app, qtbot, viewers, lambda j=j: navigate(wave[j])) == {"map": (None, None, j)}
        assert drawn(spectrum, "wavelength") == ("x", [pytest.approx(wave[j])])
        assert drawn(viewers["wavelength"], "wavelength") == ("x", [j])


def test_the_lines_leave_closed_panels_and_go_with_their_tab(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    coord = coordinator(bare_app.data_collection)

    def kept():
        kind = glue_solar.quicklook._SpectralLines
        return [listener for listener in coord._listeners if isinstance(getattr(listener, "__self__", None), kind)]

    assert len(kept()) == 1
    closed = Counter()
    for role in ("spectrum", "wavelength"):
        viewers[role].close(warn=False)
        monkeypatch.setattr(viewers[role].figure.canvas, "draw_idle", lambda role=role: closed.update([role]))
    qtbot.wait(20)
    slide(viewers["map"], 2, 5)
    select_point(viewers["map"], 30, 12)
    qtbot.wait(20)
    assert lines(viewers["spectrogram"])["point"] == ("y", [12])
    assert closed == {}  # the closed panels are never drawn again
    # the Point group deleted, its line goes
    bare_app.data_collection.remove_subset_group(bare_app.session.edit_subset_mode.edit_subset[0])
    qtbot.wait(20)
    assert lines(viewers["spectrogram"])["point"] is None
    bare_app.close_tab(bare_app.tab_count - 1, warn=False)
    qtbot.wait(20)
    assert kept() == []


def past(raster, sji, end, inner, frame):
    """The slit-jaw pixel one raster pixel past ``end``, away from ``inner``, both (step, slit) pixels."""
    end, inner = (np.array(raster_point_on_sji(raster, sji, *pixel, frame)) for pixel in (end, inner))
    return 2 * end - inner


def repointed(path, irispy_test_files, step=0.0, drift=0.0, roll=0.0, days=0, west=0.0):
    """
    The sit-and-stare fixture's raster written to ``path``, moved ``west`` arcsec west, stepping ``step`` arcsec west
    and drifting ``drift`` arcsec north per exposure, with its slit rolled ``roll`` degrees: a scanning raster unless
    ``step`` is 0; its FUV exposures ``days`` later, as irispy stacks no scans that overlap in time.
    """
    with fits.open(find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))) as hdulist:
        aux, header = hdulist[-2], hdulist[0].header  # before the Level 1 file names
        n = np.arange(len(aux.data)) - len(aux.data) // 2
        aux.data[:, aux.header["XCENIX"]] = header["XCEN"] + west + step * n
        aux.data[:, aux.header["YCENIX"]] = header["YCEN"] + drift * n
        roll = np.radians(roll)
        for card, value in (("PC3_2IX", np.sin(roll)), ("PC2_3IX", -np.sin(roll)), ("PC2_2IX", np.cos(roll))):
            aux.data[:, aux.header[card]] = value
        header["STEPS_AV"] = step
        header["DATE_OBS"] = (Time(header["DATE_OBS"]) + days * u.day).isot
        aux.data[:, aux.header["TIME"]] += days * 86400
        hdulist.writeto(path)
    return path


def drifting_stack(tmp_path, irispy_test_files):
    """
    A stack of the sit-and-stare fixture's raster made a scan, and a copy drifting 0.1 arcsec north per step timed
    half the scan later, and each scan on its own: the fixture's first slit-jaw frame is nearest the first scan by its
    middle step, its last the second.
    """
    paths = [
        repointed(tmp_path / SNS.format(f"raster_t000_r0000{i}"), irispy_test_files, step=0.3, drift=0.1 * i, days=i)
        for i in range(2)
    ]
    [stack] = raster_data(paths, ["Si IV 1403"], stack=True)
    times = stack[stack.id["Time"]].copy()
    times[1] = times[0] + np.ptp(times[0]) / 2
    stack.update_components({stack.id["Time"]: times})
    return stack, [data for path in paths for data in raster_data([path], ["Si IV 1403"])]


def test_sji_to_raster_on_a_sit_and_stare(tmp_path, irispy_test_files):
    bundled, sji = sit_and_stare(irispy_test_files)
    # and a copy whose rolled slit drifts north: each exposure's slit is its own
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, drift=0.1, roll=20)
    [moved] = raster_data([path], ["Si IV 1403"])
    frames = sji[sji.id["Time"]][:, 0, 0]
    for raster in (bundled, moved):
        exposures, top = raster[raster.id["Time"]][:, 0, 0], raster.shape[1] - 1
        for frame in (0, len(frames) // 2, len(frames) - 1):
            exposure = expected_nearest(frames[frame], exposures)  # by time, not place
            low, high = (np.array(raster_point_on_sji(raster, sji, exposure, slit, frame)) for slit in (0, top))
            across = np.array([low[1] - high[1], high[0] - low[0]]) / np.hypot(*(high - low))  # one pixel
            for slit in (0, top // 2, top):
                x, y = raster_point_on_sji(raster, sji, exposure, slit, frame)
                assert describe.sji_to_raster(sji, frame, x, y, raster) == (exposure, slit)
                # beside the slit: its row
                assert describe.sji_to_raster(sji, frame, *np.add((x, y), 5 * across), raster) == (exposure, slit)
            for end, inner in ((0, 1), (top, top - 1)):  # past either end of the slit: outside the raster
                pixel = past(raster, sji, (exposure, end), (exposure, inner), frame)
                assert describe.sji_to_raster(sji, frame, *pixel, raster) is None
    # a day later: no exposure within half a cadence
    x, y = raster_point_on_sji(bundled, sji, 0, 9, 0)
    sji.update_components({sji.id["Time"]: sji[sji.id["Time"]] + np.timedelta64(1, "D")})
    assert describe.sji_to_raster(sji, 0, x, y, bundled) is None


def test_sji_to_raster_on_a_scanning_raster_and_a_stack(tmp_path, irispy_test_files):
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    [raster] = raster_data([path], ["Si IV 1403"])
    _, sji = sit_and_stare(irispy_test_files)
    last, top = raster.shape[0] - 1, raster.shape[1] - 1
    # by place, through each frame's own pointing, which follows the Sun's rotation
    for frame in (0, sji.shape[0] - 1):
        for step in (0, last // 2, last):
            for slit in (0, top // 2, top):
                x, y = raster_point_on_sji(raster, sji, step, slit, frame)
                assert describe.sji_to_raster(sji, frame, x, y, raster) == (step, slit)
        # the nearest step and slit row
        assert describe.sji_to_raster(sji, frame, *raster_point_on_sji(raster, sji, 10.4, 20.4, frame), raster) == (
            10,
            20,
        )
        assert describe.sji_to_raster(sji, frame, *raster_point_on_sji(raster, sji, 10.6, 20.6, frame), raster) == (
            11,
            21,
        )
        for end, inner in ((0, 1), (last, last - 1)):  # past the first or last step: outside the raster
            assert describe.sji_to_raster(sji, frame, *past(raster, sji, (end, 9), (inner, 9), frame), raster) is None

    # a stack of the scan and a copy right after it drifting north: the scan nearest the frame's time at the step, and
    # the slit row in that scan's own pointing
    later = repointed(tmp_path / SNS.format("raster_t000_r00001"), irispy_test_files, step=0.3, drift=0.01, days=1)
    [stack] = raster_data([path, later], ["Si IV 1403"], stack=True)
    alone = [raster, *raster_data([later], ["Si IV 1403"])]
    times = stack[stack.id["Time"]].copy()
    times[1] = times[0] + np.ptp(times[0])
    stack.update_components({stack.id["Time"]: times})
    frames = sji[sji.id["Time"]][:, 0, 0]
    scans = []
    for frame in (0, len(frames) - 1):
        for step in (0, last):
            scans.append(expected_nearest(frames[frame], times[:, step, 0, 0]))
            x, y = raster_point_on_sji(alone[scans[-1]], sji, step, 9, frame)
            assert describe.sji_to_raster(sji, frame, x, y, stack) == (scans[-1], step, 9)
    assert set(scans) == {0, 1}
    # a day later: the later scan, however far; a scan's steps are places
    sji.update_components({sji.id["Time"]: sji[sji.id["Time"]] + np.timedelta64(1, "D")})
    x, y = raster_point_on_sji(alone[1], sji, 0, 9, 0)
    assert describe.sji_to_raster(sji, 0, x, y, stack) == (1, 0, 9)
    x, y = raster_point_on_sji(raster, sji, 0, 9, 0)
    assert describe.sji_to_raster(sji, 0, x, y, raster) == (0, 9)


def test_a_click_reaches_a_stacks_later_scan_off_the_first_ones_field(tmp_path, irispy_test_files):
    # as a long stack's scans, whose field follows the Sun's rotation
    paths = [
        repointed(tmp_path / SNS.format(f"raster_t000_r0000{i}"), irispy_test_files, step=0.3, days=i, west=100 * i)
        for i in range(2)
    ]
    [stack] = raster_data(paths, ["Si IV 1403"], stack=True)
    _, sji = sit_and_stare(irispy_test_files)
    sji.update_components({sji.id["Time"]: sji[sji.id["Time"]] + np.timedelta64(1, "D")})
    for step in (0, stack.shape[1] - 1):
        x, y = raster_point_on_sji(stack, sji, step, 9, 0, 1)
        assert describe.sji_to_raster(sji, 0, x, y, stack) == (1, step, 9)
    # a frame nearer the scan before by its middle step, whose field does not reach the click
    times = stack[stack.id["Time"]].copy()
    when = sji[sji.id["Time"]][0, 0, 0]
    times[0], times[1, : step // 2 + 1], times[1, step] = when - np.timedelta64(1, "h"), when + np.timedelta64(1, "D"), when
    stack.update_components({stack.id["Time"]: times})
    assert describe.sji_to_raster(sji, 0, x, y, stack) == (1, step, 9)


def test_a_click_reaches_a_step_missing_from_the_scan_nearest_mid_raster(tmp_path, irispy_test_files):
    # as 3620104038's scans 49 and 50 lost exposures, where a click on a slit of scan 48 or 51 found no match
    paths = [
        repointed(tmp_path / SNS.format(f"raster_t000_r0000{i}"), irispy_test_files, step=0.3, days=i) for i in range(5)
    ]
    for path in paths[1:4]:
        with fits.open(path, mode="update") as hdulist:
            aux = hdulist[-2]
            aux.data[5:, [aux.header["XCENIX"], aux.header["YCENIX"]]] = 0  # as a file has a missing exposure's
    [stack] = raster_data(paths, ["Si IV 1403"], stack=True)
    _, sji = sit_and_stare(irispy_test_files)
    last, times = stack.shape[1] - 1, stack[stack.id["Time"]].copy()
    for scan in (0, 4):
        # the frame nearest the middle scan mid-raster and this one at the last step
        times[:] = sji[sji.id["Time"]][0, 0, 0] + np.timedelta64(1, "D")
        times[2, : last // 2 + 1] = times[scan, last // 2 + 1 :] = sji[sji.id["Time"]][0, 0, 0]
        stack.update_components({stack.id["Time"]: times})
        x, y = raster_point_on_sji(stack, sji, last, 9, 0, scan)
        assert describe.sji_to_raster(sji, 0, x, y, stack) == (scan, last, 9)


@pytest.mark.remote_data
def test_a_click_on_a_first_or_last_step_s_slit_reaches_it(irispy_data):
    """
    3620107423's 29 scans of a 4-step raster and its SJI 1400, a frame at steps 0 and 2 of each scan: the exposure taken
    with a frame, placed on it, comes back, at a first step too, whose scans drift past scan 0's; and a place up to half
    a step past a first or last step is that step's.
    """
    [stack] = raster_data(irispy_data("iris_l2_20250613_123658_3620107423_raster.tar.gz"), ["C II 1336"], stack=True)
    sji = image_data(irispy_data("iris_l2_20250613_123658_3620107423_SJI_1400_t000.fits.gz"))
    times = stack[stack.id["Time"], (slice(None), slice(None), 0, 0)]
    frames, row, taken, lost = sji[sji.id["Time"], (slice(None), 0, 0)], 194, {}, []
    for frame, when in enumerate(frames):
        scan, step = (int(i) for i in np.unravel_index(np.argmin(np.abs(times - when)), times.shape))
        taken[scan, step] = frame
        x, y = raster_point_on_sji(stack, sji, step, row, frame, scan)
        if describe.sji_to_raster(sji, frame, x, y, stack) != (scan, step, row):
            lost.append((scan, step))
    assert {step for _, step in taken} == {0, 2}
    assert lost == []
    # past the first step in the frame taken at it, past the last in the frame at step 2, nearest its scan's step 3
    for scan in (0, 28):
        for end, inner, frame in ((0, 1, taken[scan, 0]), (3, 2, taken[scan, 2])):
            at, beside = (np.array(raster_point_on_sji(stack, sji, step, row, frame, scan)) for step in (end, inner))
            for steps_past, index in ((0.25, (scan, end, row)), (0.45, (scan, end, row)), (0.55, None)):
                assert describe.sji_to_raster(sji, frame, *(at + steps_past * (at - beside)), stack) == index


def draw_region(app, viewer, roi):
    """Draw ``roi`` on ``viewer``, which makes a new subset, and return the region's subset state."""
    viewer.apply_roi(roi)
    return app.data_collection.subset_groups[-1].subset_state


def check_outline(monkeypatch, raster, sji, region, pixels):
    """Check that ``region`` selects what glue's ``pixels`` does on ``raster`` and in ``sji``'s frames."""
    # glue's own region on the raster's pixels: the raster's own pixels inside it, exactly
    np.testing.assert_array_equal(raster.get_mask(region), raster.get_mask(pixels))
    frames = (0, sji.shape[0] // 2, sji.shape[0] - 1)
    expected = [sji.get_mask(pixels, view=(frame,)) for frame in frames]
    assert np.sum(expected) >= 20
    # and in each slit-jaw frame the same pixels, without inverting the raster's coordinates
    inverted = inversions(monkeypatch, raster)
    for frame, mask in zip(frames, expected):
        np.testing.assert_array_equal(sji.get_mask(region, view=(frame,)), mask)
    assert not inverted


@pytest.mark.parametrize("step", [0.0, 0.3], ids=["sit-and-stare", "scanning"])
@pytest.mark.parametrize(
    "roi",
    [
        RectangularROI(80.3, 100.6, 10.3, 19.8),
        RectangularROI(-20.5, 30.2, -3.7, 25.4),  # past the first step and slit row
        XRangeROI(20.5, 60.2),
        YRangeROI(3.3, 30.1),
        PolygonalROI([30.2, 150.7, 90.4], [2.3, 15.6, 45.2]),
    ],
    ids=lambda roi: type(roi).__name__,
)
def test_a_map_region_reaches_a_slit_jaw_image_by_its_outline(
    bare_app, monkeypatch, tmp_path, irispy_test_files, roi, step
):
    raster, sji = sit_and_stare(irispy_test_files)
    if step:  # a copy stepping west at each exposure
        path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step)
        [raster] = raster_data([path], ["Si IV 1403"])
    viewers = quicklook(bare_app, [raster, sji])
    region = draw_region(bare_app, viewers["map"], roi)
    pixels = roi_to_subset_state(roi, x_att=raster.pixel_component_ids[0], y_att=raster.pixel_component_ids[1])
    check_outline(monkeypatch, raster, sji, region, pixels)


def test_a_region_on_a_map_with_its_axes_swapped(bare_app, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    state = viewers["map"].state
    state.x_att, state.y_att = raster.pixel_component_ids[1], raster.pixel_component_ids[0]  # slit across, exposures up
    # the outline still has a corner at every exposure, past the first exposure and slit row too
    roi = RectangularROI(-3.7, 25.4, -20.5, 30.2)
    region = draw_region(bare_app, viewers["map"], roi)
    pixels = roi_to_subset_state(roi, x_att=raster.pixel_component_ids[1], y_att=raster.pixel_component_ids[0])
    check_outline(monkeypatch, raster, sji, region, pixels)


def test_a_slit_jaw_region_s_spectrum_places_it_once(bare_app, monkeypatch, irispy_test_files):
    # glue computes a long stack's spectrum by chunks of wavelengths: placing the region for each took it 16 s
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    region = draw_region(bare_app, viewers["sji"][0], RectangularROI(10.2, 25.6, 8.3, 30.7))
    placed = []
    monkeypatch.setattr(region.world, "to_mask", lambda data, view=None: placed.append(view) or real(data, view))
    real = type(region.world).to_mask.__get__(region.world)
    value = raster.main_components[0]
    expected = np.nansum(np.where(region.copy().to_mask(raster), raster[value], np.nan), axis=(0, 1))
    assert expected.any()
    placed.clear()
    spectrum = raster.compute_statistic("sum", value, region, axis=(0, 1), n_chunk_max=raster.size // 5)
    np.testing.assert_allclose(np.nan_to_num(spectrum), expected, rtol=1e-5)
    assert len(placed) == 1
    # and again once its pointing is shifted, or its link is gone, or another
    before = raster.get_mask(region)
    raster.coords.pointing_offset = (3.0, 0.0)
    assert (raster.get_mask(region) != before).any()
    raster.coords.pointing_offset = (0.0, 0.0)
    np.testing.assert_array_equal(raster.get_mask(region), before)
    collection = bare_app.data_collection
    collection.remove_link(list(collection.external_links))
    with pytest.raises(IncompatibleAttribute):
        raster.get_mask(region)
    lon, lat = (cid for name in ("Longitude", "Latitude") for cid in raster.world_component_ids if name in cid.label)
    raster.add_component_link(lat + 5, "north")
    collection.add_link([LinkSame(a, b) for a, b in zip((lon, raster.id["north"]), region.world.attributes)])
    moved = raster.get_mask(region)
    assert (moved != before).any()
    np.testing.assert_array_equal(moved, raster.get_mask(region.copy()))


def test_a_slit_jaw_region_s_spectra_of_two_windows_place_it_once_each(bare_app, monkeypatch, irispy_test_files):
    # their workers ask in turn: with one plane remembered, three windows' spectra placed the region 30 times
    raster, sji = sit_and_stare(irispy_test_files)
    other, _ = sit_and_stare(irispy_test_files)
    other.coords.pointing_offset = (3.0, 0.0)
    viewers = quicklook(bare_app, [raster, sji])
    bare_app.data_collection.append(other)
    keep_hpc_linked(bare_app.data_collection)
    region = draw_region(bare_app, viewers["sji"][0], RectangularROI(10.2, 25.6, 8.3, 30.7)).copy()
    expected = [data.get_mask(region.copy()) for data in (raster, other)]
    assert (expected[0] != expected[1]).any()
    placed = []
    monkeypatch.setattr(region.world, "to_mask", lambda data, view=None: placed.append(data) or real(data, view))
    real = type(region.world).to_mask.__get__(region.world)
    for _ in range(3):
        for data, mask in zip((raster, other), expected):
            np.testing.assert_array_equal(data.get_mask(region), mask)
    assert placed == [raster, other]


def test_a_region_over_missing_exposures_is_outlined_by_the_others():
    """
    irispy's data_gap 3620104038 r00049, whose steps 7 to 15 have no pointing: a NaN corner would select nothing. The
    outline ends at step 6's center, as between it and step 7 there is no place.
    """
    from irispy.data.test import ROOTDIR

    [raster] = raster_data(list((ROOTDIR / "data_gap").glob("*_3620104038_raster_*")))[:1]
    for roi, inside in ((RectangularROI(2.6, 12.4, 1.6, 6.4), {3, 4, 5}), (RectangularROI(8.6, 12.4, 1.6, 6.4), set())):
        world = glue_solar.quicklook._outline_region(raster, roi, 0, 1, (0, 0, 0))
        assert set(np.flatnonzero(world.to_mask(raster).any(axis=(1, 2)))) - {6} == inside


def test_a_stack_map_region_reaches_another_window_by_its_outline(bare_app, monkeypatch, irispy_test_files):
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    stack, other = raster_data(files, ["C II 1336", "1343"], stack=True)
    [scan] = raster_data(files[2:], ["C II 1336"])
    viewers = quicklook(bare_app, [stack, other, scan], ["C II 1336", "1343"])
    viewers["map"].state.slices = (2, *viewers["map"].state.slices[1:])
    # glue's own region on the stack's pixels selects its steps and slit rows in every scan, also in the stack's other
    # window; its outline, in the pointing of scan 2, those of scan 2 through glue's world coordinates of each scan, and
    # in scan 2 on its own, which stands in for another window of that scan alone, the pixel at each of them, the first
    # step and last slit row too
    for roi, edge in ((XRangeROI(2.5, 5.5), (3, -1)), (RectangularROI(-3.4, 2.6, 10.3, 50.7), (0, 11))):
        region = draw_region(bare_app, viewers["map"], roi)
        pixels = roi_to_subset_state(roi, x_att=stack.pixel_component_ids[1], y_att=stack.pixel_component_ids[2])
        np.testing.assert_array_equal(stack.get_mask(region), stack.get_mask(pixels))
        np.testing.assert_array_equal(other.get_mask(region)[..., 0], stack.get_mask(pixels)[..., 0])
        np.testing.assert_array_equal(stack.get_mask(region.world)[2], stack.get_mask(pixels)[2])
        expected = scan.get_mask(
            roi_to_subset_state(roi, x_att=scan.pixel_component_ids[0], y_att=scan.pixel_component_ids[1])
        )
        assert expected[edge].all()
        with monkeypatch.context() as patch:
            inverted = inversions(patch, stack)
            np.testing.assert_array_equal(scan.get_mask(region), expected)
        assert not inverted


def test_a_raster_region_is_a_new_subset(bare_app, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    [point] = mode.edit_subset
    state = point.subset_state
    roi = RectangularROI(80.3, 100.6, 10.3, 19.8)
    # the point stays as it was, and the edit subset; one undo removes the region
    viewers["map"].apply_roi(roi)
    assert len(collection.subset_groups) == 2
    assert point.subset_state is state
    assert mode.edit_subset == [point]
    region = collection.subset_groups[1]
    assert region.label == "Region 1"
    region.label, region.style.color = "Umbra", "#112233"  # as in glue's data collection, which Undo leaves
    bare_app.session.command_stack.undo()
    assert collection.subset_groups == (point,)
    assert point.subset_state is state
    assert mode.edit_subset == [point]
    bare_app.session.command_stack.redo()
    [_, region] = collection.subset_groups
    assert (region.label, region.style.color) == ("Umbra", "#112233")
    assert mode.edit_subset == [point]
    # a subset like any other: on the raster panels, the slit-jaw images and the spectrum
    for viewer in [viewers[role] for role in RASTER_PANELS] + viewers["sji"] + [viewers["spectrum"]]:
        [layer] = [layer for layer in viewer.state.layers if getattr(layer.layer, "group", None) is region]
        assert layer.visible
    pixels = roi_to_subset_state(roi, x_att=raster.pixel_component_ids[0], y_att=raster.pixel_component_ids[1])
    check_outline(monkeypatch, raster, sji, region.subset_state, pixels)
    # the Pixel tool still moves the point, and Clear point leaves the region
    drawn = region.subset_state
    select_point(viewers["map"], 30, 2)
    assert [s.start for s in point.subset_state.slices[:2]] == [30, 2]
    menu_action(viewers["map"], "Clear point").trigger()
    assert coordinator(collection).point is None
    assert collection.subset_groups == (point, region)
    assert region.subset_state is drawn


def test_a_raster_region_edits_only_a_region_picked_to_edit(bare_app, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    first, second = RectangularROI(10.5, 20.5, 2.5, 5.5), RectangularROI(30.5, 40.5, 2.5, 5.5)
    # while the point is the edit subset a region is a new subset, whatever glue's selection mode
    mode.mode = OrMode
    viewers["map"].apply_roi(first)
    [point, region] = collection.subset_groups
    # a region picked to edit, as in the data collection, takes glue's selection mode
    mode.edit_subset = [region]
    viewers["map"].apply_roi(second)
    assert collection.subset_groups == (point, region)
    step, slit = raster.pixel_component_ids[:2]
    expected = roi_to_subset_state(first, x_att=step, y_att=slit) | roi_to_subset_state(second, x_att=step, y_att=slit)
    np.testing.assert_array_equal(raster.get_mask(region.subset_state), raster.get_mask(expected))
    np.testing.assert_array_equal(sji.get_mask(region.subset_state, view=(0,)), sji.get_mask(expected, view=(0,)))
    # undoing both leaves no removed subset to edit, and redoing both changes the region again, not the point
    edited, state = region.subset_state, point.subset_state
    bare_app.session.command_stack.undo()
    bare_app.session.command_stack.undo()
    assert collection.subset_groups == (point,)
    assert mode.edit_subset == []
    mode.edit_subset = [point]
    bare_app.session.command_stack.redo()
    bare_app.session.command_stack.redo()
    assert collection.subset_groups == (point, region)
    assert (region.subset_state, point.subset_state) == (edited, state)


def test_a_region_on_any_viewer_is_a_new_subset_beside_the_point(bare_app, scans):
    # one on a viewer other than a quicklook's image panels, whose edit subset is the point after a click on them, took
    # the point's place: the panels lost it
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    collection, stack = bare_app.data_collection, bare_app.session.command_stack
    plain = bare_app.new_data_viewer(ImageViewer, data=scan)
    [point] = collection.subset_groups
    for viewer, roi in ((viewers["spectrum"], XRangeROI(1334, 1335)), (plain, RectangularROI(0.5, 2.5, 5.5, 9.5))):
        select_point(viewers["map"], 1, 30)
        moved, before = point.subset_state, collection.subset_groups
        viewer.apply_roi(roi)
        assert (point.subset_state, collection.subset_groups[:-1]) == (moved, before)
        assert bare_app.session.edit_subset_mode.edit_subset == [point]
        stack.undo()
        assert (point.subset_state, collection.subset_groups) == (moved, before)
        assert bare_app.session.edit_subset_mode.edit_subset == [point]
        stack.redo()
        assert bare_app.session.edit_subset_mode.edit_subset == [point]  # or the next region would take this one's place
    assert [group.label for group in collection.subset_groups] == ["Point", "Region 1", "Region 2"]
    # and one picked to edit changes, there as on any viewer of glue's
    region = collection.subset_groups[1]
    drawn, bare_app.session.edit_subset_mode.edit_subset = region.subset_state, [region]
    viewers["spectrum"].apply_roi(XRangeROI(1335, 1336))
    assert (region.subset_state is drawn, len(collection.subset_groups)) == (False, 3)


def inside_in_frame(raster, sji, frame, roi):
    """
    Whether each raster pixel lies inside ``roi`` within slit-jaw frame ``frame``, to its outer pixels' edges, from the
    datasets' coordinates.
    """
    step, slit = np.indices(raster.shape[:2])
    x, y = raster_point_on_sji(raster, sji, step, slit, frame)
    inside = roi.contains(x, y) & (-0.5 <= x) & (x <= sji.shape[2] - 0.5) & (-0.5 <= y) & (y <= sji.shape[1] - 0.5)
    return np.repeat(inside[..., None], raster.shape[2], axis=2)


@pytest.mark.parametrize("step", [0.0, 0.3], ids=["sit-and-stare", "scanning"])
def test_a_slit_jaw_region_is_a_new_subset(bare_app, monkeypatch, tmp_path, irispy_test_files, step):
    raster, sji = sit_and_stare(irispy_test_files)
    if step:  # a copy stepping west at each exposure
        path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step)
        [raster] = raster_data([path], ["Si IV 1403"])
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    [point] = mode.edit_subset
    state = point.subset_state
    frame = sji.shape[0] // 2
    sji_viewer.state.slices = (frame, 0, 0)
    roi = RectangularROI(10.3, 20.6, 5.4, 25.7)
    # the point stays as it was, and the edit subset; one undo removes the region
    sji_viewer.apply_roi(roi)
    assert len(collection.subset_groups) == 2
    assert point.subset_state is state
    assert mode.edit_subset == [point]
    bare_app.session.command_stack.undo()
    assert collection.subset_groups == (point,)
    assert point.subset_state is state
    assert mode.edit_subset == [point]
    bare_app.session.command_stack.redo()
    [_, region] = collection.subset_groups
    assert mode.edit_subset == [point]
    # a subset like any other: on the raster panels, the slit-jaw image and the spectrum
    for viewer in [viewers[role] for role in RASTER_PANELS] + [sji_viewer, viewers["spectrum"]]:
        [layer] = [layer for layer in viewer.state.layers if getattr(layer.layer, "group", None) is region]
        assert layer.visible
    # glue's own region on the slit-jaw image's pixels, in every frame
    pixels = roi_to_subset_state(roi, x_att=sji.pixel_component_ids[2], y_att=sji.pixel_component_ids[1])
    np.testing.assert_array_equal(sji.get_mask(region.subset_state), sji.get_mask(pixels))
    # and the raster's pixels inside it at the pointing of the frame it was drawn on, each placed once rather than at
    # every wavelength, which made a full raster's spectrum take seconds
    expected = inside_in_frame(raster, sji, frame, roi)
    assert expected.sum() >= 20 * raster.shape[2]
    placed, contains = [], PolygonalROI.contains
    monkeypatch.setattr(PolygonalROI, "contains", lambda self, x, y: placed.append(np.size(x)) or contains(self, x, y))
    np.testing.assert_array_equal(raster.get_mask(region.subset_state.copy()), expected)  # the viewers' is placed
    assert placed == [raster.shape[0] * raster.shape[1]]
    # a Pixel click on the slit-jaw image still moves the point to the raster there, and leaves the region
    drawn = region.subset_state
    index = describe.sji_to_raster(sji, frame, 15, 15, raster)
    assert index is not None
    select_point(sji_viewer, 15, 15)
    assert point.subset_state.reference_data is raster
    assert [s.start for s in point.subset_state.slices] == [*index, None]
    assert region.subset_state is drawn


def test_a_slit_jaw_region_edits_only_a_region_picked_to_edit(bare_app, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    first, second = RectangularROI(26.3, 32.6, 5.4, 15.7), RectangularROI(16.3, 24.6, 20.4, 30.7)
    # while the point is the edit subset a region is a new subset, whatever glue's selection mode
    mode.mode = OrMode
    sji_viewer.apply_roi(first)
    [point, region] = collection.subset_groups
    state = point.subset_state
    # a region picked to edit takes glue's selection mode, on the raster too
    mode.edit_subset = [region]
    sji_viewer.apply_roi(second)
    assert collection.subset_groups == (point, region)
    expected = [inside_in_frame(raster, sji, 0, roi) for roi in (first, second)]
    assert all(mask.any() for mask in expected)  # each on the raster, so that replacing one with the other shows
    np.testing.assert_array_equal(raster.get_mask(region.subset_state), expected[0] | expected[1])
    # and a Pixel click moves the point to the raster there, as on the raster panels, leaving the region
    drawn = region.subset_state
    select_point(sji_viewer, 15, 15)
    assert region.subset_state is drawn
    assert mode.edit_subset == [point]
    index = describe.sji_to_raster(sji, sji_viewer.state.slices[0], 15, 15, raster)
    assert point.subset_state is not state
    assert [s.start for s in point.subset_state.slices] == [*index, None]


def test_a_slit_jaw_range_or_frame_axis_region(bare_app, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    collection = bare_app.data_collection
    [point] = collection.subset_groups
    state = point.subset_state
    # a range across the slit-jaw frame reaches the raster within the frame, which the raster runs past here
    frame = sji_viewer.state.slices[0]
    for roi in (XRangeROI(16.3, 24.6), YRangeROI(10.2, 20.7)):
        expected = inside_in_frame(raster, sji, frame, roi)
        assert expected.sum() >= 20 * raster.shape[2]
        np.testing.assert_array_equal(raster.get_mask(draw_region(bare_app, sji_viewer, roi)), expected)
    # on a slit-jaw viewer showing the frame axis, a region is glue's own, on that image only
    sji_viewer.state.x_att = sji.pixel_component_ids[0]
    roi = RectangularROI(10.3, 40.6, 5.4, 25.7)
    region = draw_region(bare_app, sji_viewer, roi)
    pixels = roi_to_subset_state(roi, x_att=sji.pixel_component_ids[0], y_att=sji.pixel_component_ids[1])
    np.testing.assert_array_equal(sji.get_mask(region), sji.get_mask(pixels))
    with pytest.raises(IncompatibleAttribute):
        raster.get_mask(region)
    assert len(collection.subset_groups) == 4
    assert point.subset_state is state


def viewer_rows(app):
    """What each viewer of the last tab shows."""
    return [
        (
            type(v).__name__,
            v.state.title,
            *(getattr(getattr(v.state, att, None), "label", None) for att in ("x_att", "y_att")),
            getattr(v.state, "slices", None),
        )
        for v in app.viewers[-1]
    ]


def copy_files(folder, paths):
    folder.mkdir()
    for path in paths:
        shutil.copy2(path, folder / path.name.replace("_test.fits", ".fits"))
    return folder


def browse(qtbot, app, monkeypatch, folder, rows, only=None, main=None):
    """
    Load observation ``rows`` of ``folder`` through the observation browser, with its quicklook box as is: every
    entry, or with ``only`` those whose names start with any of it, and ``main`` chosen as the main window.
    """
    from glue_solar.sources.browser import QtIRISImporter
    from glue_solar.sources.iris import browse_iris

    monkeypatch.setattr(QtWidgets.QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(folder))

    def tick_and_load(dialog):
        scanned(qtbot, dialog)
        for row in rows:
            item = dialog.obs_tree.topLevelItem(row)
            item.setCheckState(0, Qt.Checked)
            for entry in map(item.child, range(item.childCount()) if only else ()):
                entry.setCheckState(0, Qt.Checked if entry.text(0).startswith(only) else Qt.Unchecked)
        if main is not None:
            dialog.main_window.setCurrentText(main)
            dialog.main_window.textActivated.emit(main)
        load_selected(qtbot, dialog)
        return QtWidgets.QDialog.Accepted

    monkeypatch.setattr(QtIRISImporter, "exec", tick_and_load)
    browse_iris(app.session, app.data_collection)


def test_the_three_entry_points_open_the_same_quicklook(qtbot, monkeypatch, tmp_path, irispy_test_files):
    from glue.core.data_factories import load_data

    from glue_solar.sources.iris import iris_quicklook, quicklook_cube

    paths = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in ("raster_t000_r00000", "SJI_1400_t000")]
    folder = copy_files(tmp_path / "sns", paths)
    rows = []
    for path in ("browser", "action", "startup"):
        app = bare_app_for(qtbot, monkeypatch)
        if path == "browser":  # one raster window ticked: the others would join its quicklook
            browse(qtbot, app, monkeypatch, folder, [0], only=("Mg II k", "SJI"))
        else:
            # glue loads command-line files with add_datasets, whose autolinker has nothing to suggest for IRIS data
            app.data_collection.extend([data for p in sorted(folder.iterdir()) for data in as_list(load_data(str(p)))])
            if path == "action":  # 'Quicklook…' on the slit-jaw image
                # by name: Windows sorts the files without regard to case, the raster first
                quicklook_cube(next(d for d in app.data_collection if "SJI" in d.label), app.data_collection)
            else:
                iris_quicklook(app.session, app.data_collection)
        rows.append(viewer_rows(app))
    assert rows[0] == rows[1] == rows[2]
    assert len(rows[0]) == 5  # map, spectrogram, wavelength, SJI 1400 and spectrum


def test_the_browser_and_the_data_action_open_the_chosen_observation(qtbot, monkeypatch, tmp_path, irispy_test_files):
    from glue_solar.sources.iris import quicklook_cube

    sns = find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))
    other = find_irispy_test_file(irispy_test_files, SCAN)
    folder = copy_files(tmp_path / "two", [sns, other])
    app = bare_app_for(qtbot, monkeypatch)
    browse(qtbot, app, monkeypatch, folder, [1])  # the second observation only
    assert app.tab_count == 2
    shown = app.viewers[-1][0].state.reference_data
    browsed = app.data_collection[0]
    assert describe.observation_key(shown) == describe.observation_key(browsed)
    # both observations loaded: 'Quicklook…' opens the observation of the data chosen
    browse(qtbot, app, monkeypatch, folder, [0])
    keys = [describe.observation_key(data) for data in app.data_collection]
    second = sorted(set(keys), key=keys.index)[1]
    tabs = app.tab_count
    quicklook_cube(app.data_collection[keys.index(second)], app.data_collection)
    assert app.tab_count == tabs + 1
    assert describe.observation_key(app.viewers[-1][0].state.reference_data) == second


@pytest.mark.parametrize("path", ["browser", "action", "startup"])
def test_observations_of_different_days_opened_together_say_so_once(
    qtbot, monkeypatch, tmp_path, irispy_test_files, path
):
    # linked by sky position, they show another place on the Sun at the same one, which nothing said
    from glue.core.data_factories import load_data

    from glue_solar.sources.iris import iris_quicklook, quicklook_cube

    paths = [find_irispy_test_file(irispy_test_files, name) for name in (SCAN, SNS.format("raster_t000_r00000"))]
    app = bare_app_for(qtbot, monkeypatch)
    collection, message = app.data_collection, app.statusBar().currentMessage
    if path == "browser":
        browse(qtbot, app, monkeypatch, copy_files(tmp_path / "two", paths), [0, 1])
    else:
        collection.extend([data for each in paths for data in load_data(str(each))])
        quicklook_cube(collection[0], collection) if path == "action" else iris_quicklook(app.session, collection)
    said, labels = message().split(": ", 1)
    assert said == "Linked by sky position but taken 2716 days apart, while the Sun turns 13° a day"
    first, last = labels.removesuffix(".").split(" and ")
    assert {first, last} <= {data.label for data in collection}
    assert ("2014-03-29" in first, "2021-09-05" in last) == (True, True)
    quicklook_cube(collection[0], collection)  # linked already
    assert message() == ""


def test_startup_shows_the_first_raster_file(qtbot, monkeypatch, irispy_test_files):
    from glue.core.data_factories import load_data

    from glue_solar.sources.iris import iris_quicklook

    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    app = bare_app_for(qtbot, monkeypatch)
    app.data_collection.extend([data for path in files for data in load_data(path)])
    labels = [data.label for data in app.data_collection]
    assert len(set(labels)) == len(labels) == 3 * 9  # each file's windows are labeled by its raster number
    iris_quicklook(app.session, app.data_collection)
    shown = app.viewers[-1][0].state.reference_data
    assert shown.ndim == 3
    assert shown.label == "Mg II k 2796 2014-03-29 14:09 scan 0"
    assert "stacks of scans need" in app.statusBar().currentMessage()


def test_an_observation_of_sot_alone_opens_in_an_image_viewer(qtbot, monkeypatch, tmp_path, irispy_test_files):
    from glue.core.data_factories import load_data

    from glue_solar.sources.iris import iris_quicklook

    [path] = [p for p in irispy_test_files if "_Gband4305_FG_" in p.name]
    app = bare_app_for(qtbot, monkeypatch)
    app.data_collection.append(load_data(str(path)))
    iris_quicklook(app.session, app.data_collection)
    # no empty quicklook tab: the cube opens as the observation browser opens it
    assert app.tab_count == 1
    [[viewer]] = app.viewers
    assert type(viewer) is ImageViewer
    assert viewer.state.reference_data is app.data_collection[0]
    with pytest.raises(ValueError, match="has no raster or slit-jaw image for a quicklook"):
        quicklook(app, list(app.data_collection))
    assert app.tab_count == 1
    browsed = bare_app_for(qtbot, monkeypatch)
    browse(qtbot, browsed, monkeypatch, copy_files(tmp_path / "sot", [path]), [0])
    assert browsed.tab_count == 1
    [[viewer]] = browsed.viewers
    assert type(viewer) is ImageViewer


def as_list(value):
    return value if isinstance(value, list) else [value]


def bare_app_for(qtbot, monkeypatch):
    """An application whose modal dialogs fail the test, for tests that need several."""

    def modal(*args, **kwargs):
        raise AssertionError("a modal dialog opened")

    for cls in (QtWidgets.QMessageBox, QtWidgets.QDialog):
        monkeypatch.setattr(cls, "exec_", modal, raising=False)
        monkeypatch.setattr(cls, "exec", modal, raising=False)
    glue_solar.setup()
    app = GlueApplication()
    qtbot.addWidget(app)
    return app


# The move/stay matrix: each event changes the sliders and the point it lists, and nothing else


def sliders(app, viewers):
    """
    Each Image panel's slider positions, None along its shown axes, keyed by role and 'sji0', 'sji1', ... for
    the slit-jaw panels, or an SST quicklook's 'wing' and 'slit' too; and the point as its dataset's label and indices
    (None along free axes), or None.
    """
    found = {}
    panels = [(role, viewers[role]) for role in (*RASTER_PANELS, "wing", "slit") if role in viewers]
    panels += [(f"sji{n}", v) for n, v in enumerate(viewers.get("sji", []))]
    # another window's λ–time or λ–scan panel: 'wavelength1', 'wavelength2', ...
    others = [panels["wavelength"] for panels in viewers.get("windows", []) if "wavelength" in panels]
    panels += [(f"wavelength{n}", viewer) for n, viewer in enumerate(others, 1)]
    for key, viewer in panels:
        shown = {viewer.state.x_att.axis, viewer.state.y_att.axis}
        found[key] = tuple(None if axis in shown else index for axis, index in enumerate(viewer.state.slices))
    [group] = app.session.edit_subset_mode.edit_subset
    point = group.subset_state
    if isinstance(point, PixelSubsetState):
        found["point"] = (point.reference_data.label, tuple(s.start for s in point.slices))
    else:
        found["point"] = None
    return found


def changes(app, qtbot, viewers, event):
    """Run ``event``, let Qt run the coordinator's deferred work, and return what it changed in ``sliders``."""
    before = sliders(app, viewers)
    event()
    qtbot.wait(20)
    after = sliders(app, viewers)
    return {key: value for key, value in after.items() if value != before[key]}


def slide(viewer, axis, index):
    """Move the viewer's slice slider along ``axis`` to ``index``, as a click on its track or a key does."""
    viewer.options_widget().slice_helper._sliders[axis].value_slice_center.setValue(index)


def type_index(viewer, axis, index):
    """Type ``index`` into the box next to the viewer's slice slider along ``axis``."""
    box = viewer.options_widget().slice_helper._sliders[axis].text_slider_label
    box.setText(str(index))
    box.editingFinished.emit()


def test_what_moves_on_a_scanning_raster(bare_app, qtbot, scans):
    scan, _ = scans
    times = scan[scan.id["Time"]][:, 0, 0]
    frames = times[0] + (np.arange(24) - 2) * ((times[-1] - times[0]) / 19)  # about three per step
    sji = slit_jaw(frames, scan)
    viewers = quicklook(bare_app, [scan, sji])
    [sji_viewer] = viewers["sji"]
    label = scan.label

    def frame(step):
        return expected_nearest(times[step], frames)

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    assert len({frame(step) for step in range(scan.shape[0])}) == scan.shape[0]  # each step its own frame
    # a map click moves the point; the spectrogram to its step, the λ panel to its slit, the SJI to its time
    assert event(lambda: select_point(viewers["map"], 1, 30)) == {
        "point": (label, (1, 30, None)),
        "spectrogram": (1, None, None),
        "wavelength": (None, 30, None),
        "sji0": (frame(1), None, None),
    }
    # a spectrogram click (wavelength 5, slit 40) keeps the step, so the time
    assert event(lambda: select_point(viewers["spectrogram"], 5, 40)) == {
        "point": (label, (1, 40, None)),
        "wavelength": (None, 40, None),
        "map": (None, None, 5),
    }
    # a λ panel click (wavelength 9, step 6) keeps the slit
    assert event(lambda: select_point(viewers["wavelength"], 9, 6)) == {
        "point": (label, (6, 40, None)),
        "spectrogram": (6, None, None),
        "map": (None, None, 9),
        "sji0": (frame(6), None, None),
    }
    # the step slider, moved or typed, moves the point and the time; no wavelength slider moves
    for move, step in ((slide, 2), (type_index, 3)):
        assert event(lambda move=move, step=step: move(viewers["spectrogram"], 0, step)) == {
            "point": (label, (step, 40, None)),
            "spectrogram": (step, None, None),
            "sji0": (frame(step), None, None),
        }
    assert event(lambda: slide(viewers["map"], 2, 11)) == {"map": (None, None, 11)}
    assert event(lambda: slide(viewers["wavelength"], 1, 7)) == {
        "point": (label, (3, 7, None)),
        "wavelength": (None, 7, None),
    }
    # a slit-jaw follower moved by hand keeps its frame until the next sync
    assert event(lambda: slide(sji_viewer, 0, 0)) == {"sji0": (0, None, None)}
    assert event(lambda: slide(viewers["spectrogram"], 0, 5)) == {
        "point": (label, (5, 7, None)),
        "spectrogram": (5, None, None),
        "sji0": (frame(5), None, None),
    }
    # a slit-jaw master moves nothing on a scanning raster, whose time is the point's step, and a click there leads again
    assert event(lambda: lead(sji_viewer)) == {}
    assert leads() in readout(sji_viewer)
    assert event(lambda: slide(sji_viewer, 0, 10)) == {"sji0": (10, None, None)}
    assert event(lambda: select_point(viewers["spectrogram"], 4, 60)) == {
        "point": (label, (5, 60, None)),
        "wavelength": (None, 60, None),
        "map": (None, None, 4),
        "sji0": (frame(5), None, None),
    }
    assert leads(5) in readout(viewers["spectrogram"])
    # after Clear point the time stays at the last point's step, and nothing follows the sliders
    assert event(lambda: menu_action(viewers["map"], "Clear point").trigger()) == {"point": None}
    assert event(lambda: slide(viewers["spectrogram"], 0, 0)) == {"spectrogram": (0, None, None)}
    assert event(lambda: slide(viewers["wavelength"], 1, 20)) == {"wavelength": (None, 20, None)}
    assert leads(5) in readout(viewers["spectrogram"])
    # until the next click
    assert event(lambda: select_point(viewers["map"], 2, 50)) == {
        "point": (label, (2, 50, None)),
        "spectrogram": (2, None, None),
        "wavelength": (None, 50, None),
        "sji0": (frame(2), None, None),
    }


def test_what_moves_on_a_stack(bare_app, qtbot, scans):
    _, stack = scans
    times = stack[stack.id["Time"]][:, :, 0, 0]  # by scan and step
    first, last = times.min(), times.max()
    # about three frames per step, from just before the first scan to just after the last
    frames = first + (np.arange(3 * times.size + 4) - 2) * ((last - first) / (3 * times.size - 1))
    viewers = quicklook(bare_app, [stack, slit_jaw(frames, stack)])
    [sji_viewer] = viewers["sji"]
    label = stack.label
    wave = expected_start(stack)[-1]  # the map's wavelength

    def frame(scan, step):
        return expected_nearest(times[scan, step], frames)

    def scan_at(index, step):  # the scan nearest slit-jaw frame ``index`` at raster step ``step``
        return expected_nearest(frames[index], times[:, step])

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    assert len({frame(scan, step) for scan, step in np.ndindex(times.shape)}) == times.size  # each its own frame
    # a map click moves the point at the map's scan: the spectrogram to its step, the λ panel to its step and
    # slit, the SJI to the time of its scan and step
    assert event(lambda: select_point(viewers["map"], 2, 30)) == {
        "point": (label, (0, 2, 30, None)),
        "spectrogram": (0, 2, None, None),
        "wavelength": (None, 2, 30, None),
        "sji0": (frame(0, 2), None, None),
    }
    # the scan slider of the map or of the spectrogram moves the point, the other's scan and the time
    assert event(lambda: slide(viewers["map"], 0, 1)) == {
        "point": (label, (1, 2, 30, None)),
        "map": (1, None, None, wave),
        "spectrogram": (1, 2, None, None),
        "sji0": (frame(1, 2), None, None),
    }
    np.testing.assert_array_equal(spectrum(viewers), cube(stack)[1, 2, 30])
    assert event(lambda: slide(viewers["spectrogram"], 0, 2)) == {
        "point": (label, (2, 2, 30, None)),
        "map": (2, None, None, wave),
        "spectrogram": (2, 2, None, None),
        "sji0": (frame(2, 2), None, None),
    }
    # a typed step moves the point, the λ panel's step and the time
    assert event(lambda: type_index(viewers["spectrogram"], 1, 6)) == {
        "point": (label, (2, 6, 30, None)),
        "spectrogram": (2, 6, None, None),
        "wavelength": (None, 6, 30, None),
        "sji0": (frame(2, 6), None, None),
    }
    # a λ–scan click (wavelength 9, scan 0) moves the map to its scan and wavelength; step and slit stay
    assert event(lambda: select_point(viewers["wavelength"], 9, 0)) == {
        "point": (label, (0, 6, 30, None)),
        "map": (0, None, None, 9),
        "spectrogram": (0, 6, None, None),
        "sji0": (frame(0, 6), None, None),
    }
    # a slit-jaw follower moved by hand keeps its frame through a wavelength step, until the next sync
    assert event(lambda: slide(sji_viewer, 0, 40)) == {"sji0": (40, None, None)}
    assert event(lambda: slide(viewers["map"], 3, 14)) == {"map": (0, None, None, 14)}
    assert event(lambda: slide(viewers["wavelength"], 2, 70)) == {
        "point": (label, (0, 6, 70, None)),
        "wavelength": (None, 6, 70, None),
        "sji0": (frame(0, 6), None, None),
    }
    # a slit-jaw master moves the point to the scan nearest its frame at the point's step; step and slit stay
    assert event(lambda: slide(sji_viewer, 0, 60)) == {"sji0": (60, None, None)}
    scan = scan_at(60, 6)
    assert event(lambda: lead(sji_viewer)) == {
        "point": (label, (scan, 6, 70, None)),
        "map": (scan, None, None, 14),
        "spectrogram": (scan, 6, None, None),
    }
    assert leads() in readout(sji_viewer)
    scan = scan_at(36, 6)
    assert event(lambda: slide(sji_viewer, 0, 36)) == {
        "point": (label, (scan, 6, 70, None)),
        "map": (scan, None, None, 14),
        "spectrogram": (scan, 6, None, None),
        "sji0": (36, None, None),
    }
    # the master rules: the map's scan slider moved by code snaps back
    shown = []
    viewers["map"].state.add_callback("slices", lambda slices: shown.append(slices[0]))
    assert event(lambda: slide(viewers["map"], 0, 0)) == {}
    assert shown == [0, scan]
    assert event(lambda: lead(viewers["map"])) == {"sji0": (frame(scan, 6), None, None)}
    # after Clear point the raster's panels keep one scan, whose time at the last point's step the others follow
    assert event(lambda: menu_action(viewers["map"], "Clear point").trigger()) == {"point": None}
    assert event(lambda: slide(viewers["spectrogram"], 0, 0)) == {
        "map": (0, None, None, 14),
        "spectrogram": (0, 6, None, None),
        "sji0": (frame(0, 6), None, None),
    }
    assert event(lambda: type_index(viewers["spectrogram"], 1, 0)) == {"spectrogram": (0, 0, None, None)}
    assert event(lambda: slide(viewers["map"], 0, 2)) == {
        "map": (2, None, None, 14),
        "spectrogram": (2, 0, None, None),
        "sji0": (frame(2, 6), None, None),
    }
    assert leads(6) in readout(viewers["map"])
    # until the next click, at the map's scan
    assert event(lambda: select_point(viewers["map"], 3, 20)) == {
        "point": (label, (2, 3, 20, None)),
        "spectrogram": (2, 3, None, None),
        "wavelength": (None, 3, 20, None),
        "sji0": (frame(2, 3), None, None),
    }
    # a click on a slit-jaw image without coordinates, which places nothing, stays a slit-jaw point
    sji = sji_viewer.state.reference_data
    assert event(lambda: select_point(sji_viewer, 2, 1)) == {"point": (sji.label, (None, 1, 2))}


def test_a_click_on_another_scan_takes_the_lead_from_a_slit_jaw_master(bare_app, qtbot, scans):
    _, stack = scans
    scan_times = stack[stack.id["Time"]][:, expected_start(stack)[1], 0, 0]  # at the point's step
    frames = scan_times[0] + np.arange(40) * (scan_times[-1] - scan_times[0]) / 39
    viewers = quicklook(bare_app, [stack, slit_jaw(frames, stack)])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    slide(sji_viewer, 0, 20)
    scan = expected_nearest(frames[20], scan_times)
    qtbot.waitUntil(lambda: viewers["map"].state.slices[0] == scan)
    # a λ–scan click (wavelength 2, scan 0) moves the map there, and the slit-jaw image to that scan's time
    _, step, slit, _ = expected_start(stack)
    assert scan != 0
    assert changes(bare_app, qtbot, viewers, lambda: select_point(viewers["wavelength"], 2, 0)) == {
        "point": (stack.label, (0, step, slit, None)),
        "map": (0, None, None, 2),
        "spectrogram": (0, step, None, None),
        "sji0": (0, None, None),
    }


def test_what_moves_on_a_sit_and_stare(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    sjis = [sji, image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")))]
    viewers = quicklook(bare_app, [raster, *sjis])
    label = raster.label
    times = raster[raster.id["Time"]][:, 0, 0]
    master_times = sji[sji.id["Time"]][:, 0, 0]
    # per exposure, the frame of SJI 1400 and of SJI 2796 that matches it, or None
    f1400, f2796 = ([nearest_frame(data, when) for when in times] for data in sjis)

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    def no_match(n, when):
        """SJI ``n`` keeps its frame, grayed, and reads NO MATCH with that frame's offset from ``when``."""
        return not check_follower(bare_app, qtbot, when, sjis[n], viewers["sji"][n])

    start, _, wavelength = expected_start(raster)
    qtbot.wait(20)
    # the point opens on an exposure with no frame of SJI 1400 near it, which keeps frame 0
    assert f1400[start] is None
    assert [viewer.state.slices[0] for viewer in viewers["sji"]] == [0, f2796[start]]
    assert no_match(0, times[start])
    # a map click (exposure 23, slit 10) moves the spectrogram to its exposure, the λ–time panel to its slit and
    # SJI 1400 to its time; SJI 2796 has no frame near it and keeps its own
    assert f2796[23] is None
    assert event(lambda: select_point(viewers["map"], 23, 10)) == {
        "point": (label, (23, 10, None)),
        "spectrogram": (23, None, None),
        "wavelength": (None, 10, None),
        "sji0": (f1400[23], None, None),
    }
    assert no_match(1, times[23])
    # a spectrogram click (wavelength 5, slit 30) keeps the exposure, so the time
    assert event(lambda: select_point(viewers["spectrogram"], 5, 30)) == {
        "point": (label, (23, 30, None)),
        "wavelength": (None, 30, None),
        "map": (None, None, 5),
    }
    # a λ–time click (wavelength 9, exposure 35) keeps the slit, and both slit-jaw images move to its time
    assert event(lambda: select_point(viewers["wavelength"], 9, 35)) == {
        "point": (label, (35, 30, None)),
        "spectrogram": (35, None, None),
        "map": (None, None, 9),
        "sji0": (f1400[35], None, None),
        "sji1": (f2796[35], None, None),
    }
    # the exposure slider, moved or typed, moves the point and both slit-jaw images; no wavelength slider moves
    for move, exposure in ((slide, 130), (type_index, 61)):
        assert event(lambda move=move, exposure=exposure: move(viewers["spectrogram"], 0, exposure)) == {
            "point": (label, (exposure, 30, None)),
            "spectrogram": (exposure, None, None),
            "sji0": (f1400[exposure], None, None),
            "sji1": (f2796[exposure], None, None),
        }
    # a slit-jaw follower moved by hand keeps its frame through a wavelength step, until the next sync: the slit
    # slider moves the point, which syncs
    assert event(lambda: slide(viewers["sji"][1], 0, 0)) == {"sji1": (0, None, None)}
    assert event(lambda: slide(viewers["map"], 2, 11)) == {"map": (None, None, 11)}
    assert event(lambda: slide(viewers["wavelength"], 1, 7)) == {
        "point": (label, (61, 7, None)),
        "wavelength": (None, 7, None),
        "sji1": (f2796[61], None, None),
    }

    # SJI 1400 as time master: its frame already matches the exposure and SJI 2796's frame, so nothing moves
    assert expected_nearest(master_times[f1400[61]], times) == 61
    assert nearest_frame(sjis[1], master_times[f1400[61]]) == f2796[61]
    assert event(lambda: lead(viewers["sji"][0])) == {}
    assert leads() in readout(viewers["sji"][0])
    # its frame, moved or typed, moves the raster's exposure, the point and SJI 2796 to the nearest of each
    for move, frame in ((slide, 5), (type_index, 40)):
        exposure = expected_nearest(master_times[frame], times)
        assert event(lambda move=move, frame=frame: move(viewers["sji"][0], 0, frame)) == {
            "sji0": (frame, None, None),
            "point": (label, (exposure, 7, None)),
            "spectrogram": (exposure, None, None),
            "sji1": (nearest_frame(sjis[1], master_times[frame]), None, None),
        }
        assert check_follower(bare_app, qtbot, master_times[frame], raster, viewers["spectrogram"])
    # the master rules: the raster's own exposure slider moved by code snaps back to frame 40's exposure
    shown = []
    viewers["spectrogram"].state.add_callback("slices", lambda slices: shown.append(slices[0]))
    assert event(lambda: slide(viewers["spectrogram"], 0, 100)) == {}
    assert shown == [100, exposure]
    # until a click on the raster, which leads again
    assert event(lambda: select_point(viewers["map"], 150, 33)) == {
        "point": (label, (150, 33, None)),
        "spectrogram": (150, None, None),
        "wavelength": (None, 33, None),
        "sji0": (f1400[150], None, None),
        "sji1": (f2796[150], None, None),
    }
    assert leads(150, "exposure") in readout(viewers["spectrogram"])
    assert event(lambda: select_point(viewers["wavelength"], 7, 150)) == {"map": (None, None, 7)}
    # SJI 2796 moved by code keeps its frame until the next sync
    assert event(lambda: slide(viewers["sji"][1], 0, 0)) == {"sji1": (0, None, None)}
    assert event(lambda: lead(viewers["map"])) == {"sji1": (f2796[150], None, None)}

    # after Clear point the exposure slider still drives the time, and nothing else follows
    assert event(lambda: menu_action(viewers["map"], "Clear point").trigger()) == {"point": None}
    assert event(lambda: slide(viewers["spectrogram"], 0, 186)) == {
        "spectrogram": (186, None, None),
        "sji0": (f1400[186], None, None),
        "sji1": (f2796[186], None, None),
    }
    assert leads(186, "exposure") in readout(viewers["spectrogram"])
    assert event(lambda: slide(viewers["wavelength"], 1, 25)) == {"wavelength": (None, 25, None)}
    # until the next click
    assert event(lambda: select_point(viewers["map"], 3, 12)) == {
        "point": (label, (3, 12, None)),
        "spectrogram": (3, None, None),
        "wavelength": (None, 12, None),
        "sji0": (f1400[3], None, None),
        "sji1": (f2796[3], None, None),
    }

    # the spectrogram's axis combo to exposure against slit: glue shows its wavelength slider, where the spectrogram
    # last had it, and a λ–time click moves it as the map's
    spectrogram = viewers["spectrogram"].state

    def x_axis(world):
        spectrogram.x_att_world = raster.world_component_ids[world]

    assert event(lambda: x_axis(0)) == {"spectrogram": (None, None, wavelength)}
    assert spectrogram.x_axislabel.startswith(f"{EXPOSURES}\n")
    assert event(lambda: select_point(viewers["wavelength"], 20, 100)) == {
        "point": (label, (100, 12, None)),
        "map": (None, None, 20),
        "spectrogram": (None, None, 20),
        "sji0": (f1400[100], None, None),
        "sji1": (f2796[100], None, None),
    }
    # and back to wavelength: the coordinator puts its exposure slider on the point
    assert event(lambda: x_axis(2)) == {"spectrogram": (100, None, None)}


def test_closing_the_slit_jaw_master_makes_the_raster_master_again(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    sjis = [sji, image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")))]
    viewers = quicklook(bare_app, [raster, *sjis])
    label = raster.label
    times = raster[raster.id["Time"]][:, 0, 0]
    master_times = sji[sji.id["Time"]][:, 0, 0]
    _, slit, _ = expected_start(raster)

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    lead(viewers["sji"][0])
    exposure = expected_nearest(master_times[40], times)
    assert event(lambda: slide(viewers["sji"][0], 0, 40)) == {
        "sji0": (40, None, None),
        "point": (label, (exposure, slit, None)),
        "spectrogram": (exposure, None, None),
        "sji1": (nearest_frame(sjis[1], master_times[40]), None, None),
    }
    # closing it moves nothing; the raster is master again, and SJI 2796 follows its exposure slider
    assert event(lambda: viewers["sji"][0].close(warn=False)) == {}
    assert leads(exposure, "exposure") in readout(viewers["spectrogram"])
    assert event(lambda: slide(viewers["spectrogram"], 0, 186)) == {
        "point": (label, (186, slit, None)),
        "spectrogram": (186, None, None),
        "sji1": (nearest_frame(sjis[1], times[186]), None, None),
    }
    assert leads(186, "exposure") in readout(viewers["spectrogram"])


def type_in_dialog(monkeypatch, typed, tick=False, every=1):
    """
    Make each text or range dialog return ``typed``, as if typed and confirmed, with its box ticked if ``tick`` and
    Loop's every Nth index at ``every``; returns the texts the dialogs opened with, for Loop with that index and box.
    """
    opened = []
    monkeypatch.setattr(
        QtWidgets.QInputDialog, "getText", lambda *args, text="", **kwargs: opened.append(text) or (typed, True)
    )

    def exec_(dialog):
        line = dialog.findChild(QtWidgets.QLineEdit)
        assert line.selectedText() == line.text()
        spins, boxes = dialog.findChildren(QtWidgets.QSpinBox), dialog.findChildren(QtWidgets.QCheckBox)
        if spins:  # Loop's
            opened.append((line.text(), *[spin.value() for spin in spins], *[box.isChecked() for box in boxes]))
        else:
            opened.append(line.text())
            assert not any(box.isChecked() for box in boxes)
        line.setText(typed)
        for spin in spins:
            spin.setValue(every)
        for box in boxes:
            box.setChecked(tick)
        return press_ok(dialog)

    monkeypatch.setattr(QtWidgets.QDialog, "exec", exec_)
    return opened


def utc(when):
    return np.datetime_as_string(when, unit="ms")


def refusals(monkeypatch):
    """The texts of glue's error boxes from now on, which glue would raise instead while testing."""
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    return shown


def test_what_moves_on_go_to_utc(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    label = raster.label
    times, frames = (data[data.id["Time"]][:, 0, 0] for data in (raster, sji))
    _, slit, _ = expected_start(raster)

    def go_to(viewer, text):
        opened = type_in_dialog(monkeypatch, text)
        return changes(bare_app, qtbot, viewers, lambda: menu_action(viewer, "Go to UTC…").trigger()), opened

    # under the raster master the spectrogram's exposure slider goes to the exposure nearest the typed time, from the
    # displayed exposure's, and the point and the slit-jaw image follow, as for the slider
    when = times[150] + (times[151] - times[150]) * 0.45
    shown = viewers["spectrogram"].state.slices[0]
    assert go_to(viewers["spectrogram"], utc(when)) == (
        {
            "point": (label, (150, slit, None)),
            "spectrogram": (150, None, None),
            "sji0": (nearest_frame(sji, times[150]), None, None),
        },
        [utc(times[shown])],
    )
    # typed in the slit-jaw viewer, or in the map, which shows the exposures, the raster goes all the same, from the
    # master's time, and the slit-jaw image follows it
    shown = 150
    for viewer, when in ((sji_viewer, frames[20] + np.timedelta64(40, "s")), (viewers["map"], times[100])):
        exposure = expected_nearest(when, times)
        assert go_to(viewer, utc(when)) == (
            {
                "point": (label, (exposure, slit, None)),
                "spectrogram": (exposure, None, None),
                "sji0": (nearest_frame(sji, times[exposure]), None, None),
            },
            [utc(times[shown])],
        )
        shown = exposure
    # a slit-jaw image of an observation without a time master, here outside any quicklook, moves itself
    other = image_data(
        find_irispy_test_file(irispy_test_files, "iris_l2_20230408_110821_3880012095_SJI_1400_t000.fits")
    )
    bare_app.data_collection.append(other)
    alone = bare_app.new_data_viewer(ImageViewer, data=other)
    alone_times = other[other.id["Time"]][:, 0, 0]
    assert go_to(alone, utc(alone_times[1])) == ({}, [utc(alone_times[0])])
    assert alone.state.slices[0] == 1
    # nothing within half the master's cadence, typed in the slit-jaw viewer, whose last frame is within half its own;
    # an unreadable time; a viewer of data without IRIS times, even of the observation, as an AIA cutout: nothing
    # moves, and glue says why
    assert times[-1] + np.timedelta64(60, "s") - frames[-1] <= describe.half_cadence(frames)
    plain = Data(label="plain", x=np.zeros((3, 4, 5)))
    plain.meta.update(OBSID=raster.meta["OBSID"], STARTOBS=raster.meta["STARTOBS"])
    bare_app.data_collection.append(plain)
    shown = refusals(monkeypatch)
    for viewer, text, message in (
        (sji_viewer, utc(times[-1] + np.timedelta64(60, "s")), f"Nothing in {label} is within half a cadence"),
        (viewers["spectrogram"], "noon", "'noon' is not a UTC time"),
        (bare_app.new_data_viewer(ImageViewer, data=plain), utc(when), "slider of timed data"),
    ):
        assert go_to(viewer, text)[0] == {}
        assert shown[-1].startswith("Could not go to UTC\n")
        assert message in shown[-1]
    assert len(shown) == 3

    # SJI 1400 as time master goes to the frame nearest the typed time, here the later one, and the raster follows
    lead(sji_viewer)
    qtbot.wait(20)
    exposure = nearest_frame(raster, frames[30])
    assert exposure is not None
    assert go_to(sji_viewer, utc(frames[30] - np.timedelta64(60, "s")))[0] == {
        "sji0": (30, None, None),
        "point": (label, (exposure, slit, None)),
        "spectrogram": (exposure, None, None),
    }
    assert leads() in readout(sji_viewer)
    # and typed in the spectrogram, the slit-jaw image goes, from its time, and the raster follows it
    frame = expected_nearest(times[10], frames)
    exposure = nearest_frame(raster, frames[frame])
    assert go_to(viewers["spectrogram"], utc(times[10])) == (
        {
            "sji0": (frame, None, None),
            "point": (label, (exposure, slit, None)),
            "spectrogram": (exposure, None, None),
        },
        [utc(frames[30])],
    )


def test_go_to_utc_takes_a_time_alone_on_a_day_the_data_span(bare_app, monkeypatch, scans):
    frames = np.datetime64("2014-03-29T23:50", "ns") + np.arange(40) * np.timedelta64(30, "s")  # past midnight
    sji = slit_jaw(frames, scans[0])
    bare_app.data_collection.append(sji)
    viewer = bare_app.new_data_viewer(ImageViewer, data=sji)
    for text, frame in (("23:55:10", 10), ("00:05", 30), ("2014-03-29T23:51", 2)):
        type_in_dialog(monkeypatch, text)
        menu_action(viewer, "Go to UTC…").trigger()
        assert viewer.state.slices[0] == frame


def test_the_slider_buttons_name_the_keys_that_step_them(bare_app, scans):
    _, stack = scans
    viewers = quicklook(bare_app, [stack])
    scan, _, _, wavelength = viewers["map"].options_widget().slice_helper._sliders
    said = [[getattr(slider, f"button_{name}").toolTip() for name in ("prev", "next", "forw")]
            for slider in (scan, wavelength)]  # fmt: skip
    keys = [[re.findall(r"key (\w+)", text) for text in texts] for texts in said]
    assert keys == [[["D"], ["F"], ["Space"]], [["A"], ["S"], []]]
    assert "F steps the time" in said[0][1]
    cube = Data(label="cube", values=np.zeros((2, 3, 4)))  # without times, whose step is not one in time
    bare_app.data_collection.append(cube)
    first = bare_app.new_data_viewer(ImageViewer, data=cube).options_widget().slice_helper._sliders[0]
    assert first.button_next.toolTip().endswith("(key F)")


def test_go_to_utc_on_a_stack_takes_the_scan_at_the_points_step(bare_app, qtbot, monkeypatch, scans):
    _, stack = scans
    _, step, slit, wavelength = expected_start(stack)
    times = stack[stack.id["Time"]][:, :, 0, 0]
    sji = slit_jaw(times[0, step] + np.arange(40) * (times[-1, step] - times[0, step]) / 39, stack)
    viewers = quicklook(bare_app, [stack, sji])
    [sji_viewer] = viewers["sji"]
    when = times[1, step] + (times[2, step] - times[1, step]) * 0.45
    assert expected_nearest(when, times[:, 0]) == 2  # at the first step, another scan
    # typed in the map or in the slit-jaw viewer, the stack goes to the scan nearest at the point's step, from the
    # master's time, and the slit-jaw image follows it
    for viewer, when, scan, shown in ((viewers["map"], when, 1, 0), (sji_viewer, times[0, step], 0, 1)):
        opened = type_in_dialog(monkeypatch, utc(when))
        assert changes(bare_app, qtbot, viewers, menu_action(viewer, "Go to UTC…").trigger) == {
            "point": (stack.label, (scan, step, slit, None)),
            "map": (scan, None, None, wavelength),
            "spectrogram": (scan, step, None, None),
            "sji0": (nearest_frame(sji, times[scan, step]), None, None),
        }
        assert opened == [utc(times[shown, step])]
    # without a point too: the scan sliders move, and the time stays at the step the point left
    menu_action(viewers["map"], "Clear point").trigger()
    opened = type_in_dialog(monkeypatch, utc(times[2, step]))
    assert changes(bare_app, qtbot, viewers, menu_action(sji_viewer, "Go to UTC…").trigger) == {
        "map": (2, None, None, wavelength),
        "spectrogram": (2, step, None, None),
        "sji0": (nearest_frame(sji, times[2, step]), None, None),
    }
    assert opened == [utc(times[0, step])]
    assert leads(step) in readout(viewers["spectrogram"])


def test_go_to_utc_on_a_scanning_raster_moves_its_step(bare_app, qtbot, monkeypatch, scans):
    scan, _ = scans
    times = scan[scan.id["Time"]][:, 0, 0]
    frames = times[0] + (np.arange(24) - 2) * ((times[-1] - times[0]) / 19)  # about three per step
    viewers = quicklook(bare_app, [scan, slit_jaw(frames, scan)])
    [sji_viewer] = viewers["sji"]
    _, slit, _ = expected_start(scan)

    def go_to(when):
        type_in_dialog(monkeypatch, utc(when))
        return changes(bare_app, qtbot, viewers, lambda: menu_action(sji_viewer, "Go to UTC…").trigger())

    # typed in the slit-jaw viewer, the raster goes to the step nearest the typed time, which moves the point, and
    # the slit-jaw image follows it
    assert go_to(times[2]) == {
        "point": (scan.label, (2, slit, None)),
        "spectrogram": (2, None, None),
        "sji0": (expected_nearest(times[2], frames), None, None),
    }
    # without a point too, though its step slider no longer moves the time
    menu_action(viewers["map"], "Clear point").trigger()
    assert go_to(times[6]) == {"spectrogram": (6, None, None), "sji0": (expected_nearest(times[6], frames), None, None)}
    assert leads(6) in readout(viewers["spectrogram"])


def test_go_to_utc_without_an_exposure_slider(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    times = raster[raster.id["Time"]][:, 0, 0]
    # the map and the wavelength panel show the exposures: without the spectrogram and the point, no slider holds
    # the raster's exposure, which goes all the same, and the slit-jaw image follows it
    viewers["spectrogram"].close(warn=False)
    menu_action(viewers["map"], "Clear point").trigger()
    type_in_dialog(monkeypatch, utc(times[100]))
    assert changes(bare_app, qtbot, viewers, menu_action(sji_viewer, "Go to UTC…").trigger) == {
        "sji0": (nearest_frame(sji, times[100]), None, None)
    }
    assert leads(100, "exposure") in readout(viewers["map"])


def play(qtbot, viewer, button, frames):
    """Press the play ``button`` of the viewer's first slider with a 1 ms timer; return at least ``frames`` shown."""
    slider = viewer.options_widget().slice_helper._sliders[0]
    shown = []

    def record(slices):
        shown.append(slices[0])

    viewer.state.add_callback("slices", record)
    getattr(slider, button).click()
    slider._play_timer.setInterval(1)
    qtbot.waitUntil(lambda: len(shown) >= frames)
    slider.button_stop.click()
    viewer.state.remove_callback("slices", record)
    return shown


def test_a_loop_plays_only_its_frames(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    sji_viewer.state.slices = (0, 0, 0)
    opened = type_in_dialog(monkeypatch, "20 25")
    menu_action(sji_viewer, "Loop…").trigger()
    assert opened == [("0 61", 1, False)]  # the whole range, every frame, round
    # forwards from frame 0: from the first, round and round; then backwards from where it stopped
    shown = play(qtbot, sji_viewer, "button_forw", 14)
    assert shown == [20 + i % 6 for i in range(len(shown))]
    back = play(qtbot, sji_viewer, "button_back", 8)
    assert back == [20 + (shown[-1] - 21 - i) % 6 for i in range(len(back))]
    # the raster followed
    frames = sji[sji.id["Time"]][:, 0, 0]
    assert check_follower(bare_app, qtbot, frames[back[-1]], raster, viewers["spectrogram"])
    # a range out of order, past the last frame or of one index keeps the loop, which the next dialog opens on
    shown = refusals(monkeypatch)
    for text in ("25 20", "20 62", "20"):
        opened = type_in_dialog(monkeypatch, text)
        menu_action(sji_viewer, "Loop…").trigger()
        assert opened == [("20 25", 1, False)]
        assert shown[-1] == (
            f"Could not apply the settings\n'{text}' is not two indices from 0 to 61, the first not after the last, or ±N."
        )
    # the whole range plays as glue does
    type_in_dialog(monkeypatch, "0 61")
    menu_action(sji_viewer, "Loop…").trigger()
    sji_viewer.state.slices = (59, 0, 0)
    assert play(qtbot, sji_viewer, "button_forw", 4)[:4] == [60, 61, 0, 1]


def test_a_loop_plays_every_nth_frame_round_or_back_and_forth(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    sji_viewer.state.slices = (30, 0, 0)
    # every 3rd of the 5 frames either side of frame 30: on from 30, then round from 25
    type_in_dialog(monkeypatch, "±5", every=3)
    menu_action(sji_viewer, "Loop…").trigger()
    assert play(qtbot, sji_viewer, "button_forw", 9)[:9] == [33, 25, 28, 31, 34, 25, 28, 31, 34]
    # bouncing from outside the loop: from 25 forwards, back from the last frame played, 34, and on again from 25,
    # each played once; the raster follows
    opened = type_in_dialog(monkeypatch, "25 35", tick=True, every=3)
    menu_action(sji_viewer, "Loop…").trigger()
    assert opened == [("25 35", 3, False)]
    sji_viewer.state.slices = (40, 0, 0)
    shown = play(qtbot, sji_viewer, "button_forw", 10)
    assert shown[:10] == [25, 28, 31, 34, 31, 28, 25, 28, 31, 34]
    frames = sji[sji.id["Time"]][:, 0, 0]
    assert check_follower(bare_app, qtbot, frames[shown[-1]], raster, viewers["spectrogram"])
    # +- for ±, cut to the first frame; the dialog opens on the loop, which a refusal keeps
    opened = type_in_dialog(monkeypatch, "+-5")
    sji_viewer.state.slices = (2, 0, 0)
    menu_action(sji_viewer, "Loop…").trigger()
    assert opened == [("25 35", 3, True)]
    shown = refusals(monkeypatch)
    opened = type_in_dialog(monkeypatch, "±-1")
    menu_action(sji_viewer, "Loop…").trigger()
    assert opened == [("0 7", 1, False)]
    assert shown == ["Could not apply the settings\n'±-1' is not two indices from 0 to 61, the first not after the last, or ±N."]


def test_closing_the_master_stops_its_playback(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    slider = sji_viewer.options_widget().slice_helper._sliders[0]
    shown = []
    sji_viewer.state.add_callback("slices", lambda slices: shown.append(slices[0]))
    slider.button_forw.click()
    slider._play_timer.setInterval(1)
    qtbot.waitUntil(lambda: len(shown) >= 3)
    # a close canceled at glue-qt's confirmation leaves it playing
    sji_viewer._warn_close = True
    monkeypatch.setattr(sji_viewer, "_confirm_close", lambda: False)
    assert not sji_viewer._mdi_wrapper.close()
    assert slider._play_timer.isActive()
    sji_viewer.close(warn=False)
    assert not slider._play_timer.isActive()
    played = len(shown)
    qtbot.wait(20)
    assert len(shown) == played


def test_frames_and_movies_save_what_save_plot_saves(bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    from matplotlib import animation, rcParams
    from matplotlib.image import imread
    from PIL import Image

    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    sji_viewer.state.slices = (20, 0, 0)
    sji_viewer.toolbar.actions["solar:per_frame_limits"].trigger()
    [layer] = [layer for layer in sji_viewer.state.layers if layer.layer is sji]
    button = sji_viewer.toolbar.widgetForAction(sji_viewer.toolbar.actions["save"])
    entries = {action.text(): action for action in button.menu().actions()}
    monkeypatch.setitem(rcParams, "savefig.directory", str(tmp_path))  # 'Save plot to file' sets it
    cancel_at = []

    def cancel(slices):
        if slices[0] in cancel_at:
            bare_app.findChildren(QtWidgets.QProgressDialog)[-1].cancel()

    sji_viewer.state.add_callback("slices", cancel)
    offered = []

    def save(entry, name, typed="0 9", tick=False):
        type_in_dialog(monkeypatch, typed, tick)
        path = str(tmp_path / name)
        monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args: offered.append(args[2]) or (path, ""))
        entries[entry].trigger()
        qtbot.waitUntil(saved)

    # frames 0 to 9, with the raster following
    QtWidgets.QApplication.processEvents()  # the time sync of frame 20
    times = sji[sji.id["Time"]][:, 0, 0]
    exposures = []
    viewers["spectrogram"].state.add_callback("slices", lambda slices: exposures.append(slices[0]))
    slider = sji_viewer.options_widget().slice_helper._sliders[0]
    slider.button_forw.click()  # playing, which the export stops
    slider._play_timer.setInterval(1)
    save("Save frames or movie…", "sji.png")
    assert offered == [str(tmp_path / "SJI_1400_2021-09-05_00_18_0-9")]  # its suffix the filter's
    assert not slider._play_timer.isActive()
    assert exposures[:10] == [nearest_frame(raster, when) for when in times[:10]]  # then back to frame 20's
    # the viewer returns to its frame and per-frame limits
    assert (sji_viewer.state.slices, layer.stretch_global) == ((20, 0, 0), False)
    # each at the whole cube's limits, as 'Save plot to file' saves it then
    layer.stretch_global = True
    for frame in range(10):
        sji_viewer.state.slices = (frame, 0, 0)
        QtWidgets.QApplication.processEvents()  # the time sync, which moves the raster point's cross
        save("Save plot to file", "plot.png")
        np.testing.assert_array_equal(imread(tmp_path / f"sji_{frame:04d}.png"), imread(tmp_path / "plot.png"))
    assert sorted(path.name for path in tmp_path.glob("sji_*.png")) == [f"sji_{frame:04d}.png" for frame in range(10)]
    # ticked, each frame has its time to 0.01 s, its index and a scale bar of the length it says on the sky, drawn
    # during the export only
    figure, axes, drawn = sji_viewer.figure, sji_viewer.axes, []
    savefig, lines, texts = figure.savefig, list(axes.lines), list(axes.texts)

    def record(*args, **kwargs):
        [bar], [label] = [line for line in axes.lines if line not in lines], [t for t in axes.texts if t not in texts]
        ends = axes.transData.inverted().transform(bar.get_transform().transform(np.column_stack(bar.get_data())))
        arcsec = sky_length(sji_viewer, *ends.T)[1]
        drawn.append(([text.get_text() for text in figure.texts], label.get_text(), arcsec))
        savefig(*args, **kwargs)

    monkeypatch.setattr(figure, "savefig", record)
    save("Save frames or movie…", "utc.png", tick=True)
    last, length = sji.shape[0] - 1, drawn[0][1]
    assert drawn == [
        ([f"{utc(when)[:-1]} UTC", f"frame {frame}/{last}"], length, pytest.approx(float(length[:-1])))
        for frame, when in enumerate(times[:10])
    ]
    assert (figure.texts, list(axes.lines), list(axes.texts), sji_viewer.state.slices) == ([], lines, texts, (9, 0, 0))
    # off the sky, as on the spectrogram, a status message says why there is no scale bar
    spectrogram = viewers["spectrogram"]
    button = spectrogram.toolbar.widgetForAction(spectrogram.toolbar.actions["save"])
    exposure = spectrogram.state.slices[0]  # at the one shown, as the slit-jaw image leads the time
    type_in_dialog(monkeypatch, f"{exposure} {exposure}", True)
    next(action for action in button.menu().actions() if action.text() == "Save frames or movie…").trigger()
    qtbot.waitUntil(saved)
    message = "No scale bar: the displayed axes are not a longitude and a latitude"
    assert bare_app.statusBar().currentMessage() == message
    monkeypatch.setattr(figure, "savefig", savefig)
    save("Save frames or movie…", "sji.gif")
    with Image.open(tmp_path / "sji.gif") as gif:
        assert gif.n_frames == 10
    # Cancel keeps the frames saved, the one being saved too
    cancel_at.append(3)
    save("Save frames or movie…", "cut.png")
    assert sorted(path.name for path in tmp_path.glob("cut_*.png")) == [f"cut_{frame:04d}.png" for frame in range(4)]
    save("Save frames or movie…", "cut.gif")
    with Image.open(tmp_path / "cut.gif") as gif:
        assert gif.n_frames == 4
    assert sji_viewer.state.slices == (9, 0, 0)
    # an MP4 where ffmpeg is installed, which CI may lack, of an odd frame height, which matplotlib evens out: the
    # viewer keeps its size and zoom
    if animation.writers.is_available("ffmpeg"):
        bare_app.show()  # for resizes to reach the canvas
        canvas, state = sji_viewer.figure.canvas, sji_viewer.state
        for height in (301, 302):  # one gives the canvas an odd height, whatever the viewer's toolbar and status bar
            sji_viewer.viewer_size = (400, height)
            QtWidgets.QApplication.processEvents()
            if canvas.get_width_height(physical=True)[1] % 2:
                break
        before = canvas.get_width_height(), (state.x_min, state.x_max, state.y_min, state.y_max)
        save("Save frames or movie…", "sji.mp4", "0 2")
        assert (tmp_path / "sji.mp4").stat().st_size > 0
        assert (canvas.get_width_height(), (state.x_min, state.x_max, state.y_min, state.y_max)) == before


def saved():
    """Whether 'Save frames or movie…' has drawn its frames and encoded its movie."""
    return not _SAVING and not _RUNNING and not RUNNING


def test_frames_and_movies_save_while_glue_runs(bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    from matplotlib import animation, rcParams
    from PIL import Image

    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [viewer] = viewers["sji"]
    lead(viewer)
    state = viewer.state
    state.slices = (20, 0, 0)
    QtWidgets.QApplication.processEvents()  # the time sync of frame 20
    monkeypatch.setitem(rcParams, "savefig.directory", str(tmp_path))
    # which a movie's frames leave out, as matplotlib's writers do
    monkeypatch.setitem(rcParams, "savefig.dpi", 50)
    monkeypatch.setitem(rcParams, "savefig.bbox", "tight")
    button = viewer.toolbar.widgetForAction(viewer.toolbar.actions["save"])
    entry = next(action for action in button.menu().actions() if action.text() == "Save frames or movie…")
    encoders, writers, seen = [], [], []
    finish = animation.PillowWriter.finish  # which encodes the GIF

    def finished(writer):
        encoders.append(threading.current_thread())
        writers.append(weakref.ref(writer))
        finish(writer)

    monkeypatch.setattr(animation.PillowWriter, "finish", finished)
    # its sub-window, options and layers, and its toolbar's part of the quicklook's one, which stays so as it is active
    held = viewer.parent(), viewer.options_widget(), viewer.layer_view(), viewer.toolbar.parentWidget()

    def turned():  # what the event loop sees while the frames are saved
        if _SAVING:
            modal = QtWidgets.QApplication.activeModalWidget()
            activate(viewers["map"])
            activate(viewer)
            seen.append((state.slices[0], modal, *(widget.isEnabled() for widget in held)))

    turn = QTimer()
    turn.timeout.connect(turned)

    def save(name):
        type_in_dialog(monkeypatch, "0 9")
        monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / name), ""))
        entry.trigger()

    # the entry returns once the first frame is saved, and the event loop turns at every frame, no dialog modal: glue
    # stays usable, but for the viewer, its sub-window, options and layers, grayed; the GIF is encoded on another thread
    turn.start()
    save("sji.gif")
    assert state.slices == (0, 0, 0)
    qtbot.waitUntil(saved, timeout=60_000)
    turn.stop()
    assert set(range(10)) <= {frame for frame, *_ in seen}
    assert {tuple(each[1:]) for each in seen} == {(None, False, False, False, False)}
    assert (state.slices, *(widget.isEnabled() for widget in held)) == ((20, 0, 0), True, True, True, True)
    assert encoders == [encoders[0]]
    assert encoders[0] is not threading.main_thread()
    gc.collect()
    assert writers[0]() is None  # nor are its frames kept once saved
    # its frames those matplotlib's writer saves of the viewer at each, synchronously
    writer = animation.PillowWriter(fps=10)
    with writer.saving(viewer.figure, tmp_path / "sync.gif", None):
        for frame in range(10):
            state.slices = (frame, 0, 0)
            QtWidgets.QApplication.processEvents()  # the time sync, as for the export
            writer.grab_frame()
    assert (tmp_path / "sji.gif").read_bytes() == (tmp_path / "sync.gif").read_bytes()
    # one save at a time; closing the viewer ends it, keeping the frames saved so far
    shown = refusals(monkeypatch)
    state.add_callback("slices", lambda slices: slices[0] == 3 and viewer.close(warn=False))
    save("cut.gif")
    entry.trigger()
    assert shown == [
        "Could not save the frames or movie\nFrames are being saved: wait for them, or press Cancel in their progress "
        "dialog."
    ]
    qtbot.waitUntil(saved, timeout=60_000)
    with Image.open(tmp_path / "cut.gif") as gif:
        assert gif.n_frames == 3  # frame 3, being saved as it closed, is not
    assert len(shown) == 1


def test_what_the_keys_move_on_a_sit_and_stare(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    label = raster.label
    times, frames = (data[data.id["Time"]][:, 0, 0] for data in (raster, sji))
    start, slit, wavelength = expected_start(raster)
    last, waves = raster.shape[0] - 1, raster.shape[2]
    f1400 = [nearest_frame(sji, when) for when in times]

    def key(viewer, pressed):
        return changes(bare_app, qtbot, viewers, lambda: press(viewer, pressed))

    # F and D move the raster master's exposure, pressed on any panel, the spectrum's too: the point and the slit-jaw
    # image follow, as for the exposure slider
    assert f1400[start] is None
    assert key(viewers["map"], Qt.Key_F) == {
        "point": (label, (start + 1, slit, None)),
        "spectrogram": (start + 1, None, None),
        "sji0": (f1400[start + 1], None, None),
    }
    assert key(sji_viewer, Qt.Key_D) == {"point": (label, (start, slit, None)), "spectrogram": (start, None, None)}
    assert key(viewers["spectrum"], Qt.Key_D) == {
        "point": (label, (start - 1, slit, None)),
        "spectrogram": (start - 1, None, None),
        "sji0": (f1400[start - 1], None, None),
    }
    # round from either end
    slide(viewers["spectrogram"], 0, last)
    for pressed, exposure in ((Qt.Key_F, 0), (Qt.Key_D, last)):
        assert key(viewers["wavelength"], pressed) == {
            "point": (label, (exposure, slit, None)),
            "spectrogram": (exposure, None, None),
            "sji0": (f1400[exposure], None, None),
        }
    # A and S step the map's wavelength only, pressed on any panel, round from either end
    for viewer, pressed, index in (
        (viewers["map"], Qt.Key_S, wavelength + 1),
        (viewers["spectrogram"], Qt.Key_A, wavelength),
        (sji_viewer, Qt.Key_A, wavelength - 1),
        (viewers["spectrum"], Qt.Key_S, wavelength),
    ):
        assert key(viewer, pressed) == {"map": (None, None, index)}
    slide(viewers["map"], 2, 0)
    assert key(viewers["wavelength"], Qt.Key_A) == {"map": (None, None, waves - 1)}
    assert key(viewers["wavelength"], Qt.Key_S) == {"map": (None, None, 0)}
    # under a slit-jaw master F and D move its frame, round from either end, and the raster follows
    lead(sji_viewer)
    qtbot.wait(20)
    for pressed, frame in ((Qt.Key_F, 0), (Qt.Key_D, sji.shape[0] - 1)):
        exposure = expected_nearest(frames[frame], times)
        assert key(viewers["map"], pressed) == {
            "sji0": (frame, None, None),
            "point": (label, (exposure, slit, None)),
            "spectrogram": (exposure, None, None),
        }


def test_what_the_keys_move_on_a_scanning_raster_and_a_stack(bare_app, qtbot, scans):
    scan, stack = scans
    times = scan[scan.id["Time"]][:, 0, 0]
    frames = times[0] + (np.arange(24) - 2) * ((times[-1] - times[0]) / 19)  # about three per step
    viewers = first = quicklook(bare_app, [scan, slit_jaw(frames, scan)])
    step, slit, _ = expected_start(scan)
    # a scanning raster's step, which moves the point, and the slit-jaw image follows it
    assert changes(bare_app, qtbot, viewers, lambda: press(viewers["map"], Qt.Key_F)) == {
        "point": (scan.label, (step + 1, slit, None)),
        "spectrogram": (step + 1, None, None),
        "sji0": (expected_nearest(times[step + 1], frames), None, None),
    }
    # a stack's scan, at the point's step, round from the first to the last
    scan_times = stack[stack.id["Time"]][:, :, 0, 0]
    _, step, slit, wavelength = expected_start(stack)
    last = stack.shape[0] - 1
    frames = np.sort(scan_times, axis=None)
    viewers = quicklook(bare_app, [stack, slit_jaw(frames, stack)])
    assert changes(bare_app, qtbot, viewers, lambda: press(viewers["spectrogram"], Qt.Key_D)) == {
        "point": (stack.label, (last, step, slit, None)),
        "map": (last, None, None, wavelength),
        "spectrogram": (last, step, None, None),
        "sji0": (expected_nearest(scan_times[last, step], frames), None, None),
    }
    # A and S in a quicklook's tab step its own map's wavelength, not an earlier quicklook's; outside a quicklook's tab,
    # the viewer's own only
    first_map = first["map"].state.slices
    assert changes(bare_app, qtbot, viewers, lambda: press(viewers["spectrogram"], Qt.Key_S)) == {
        "map": (last, None, None, wavelength + 1)
    }
    bare_app.new_tab()
    plain = image(bare_app, stack, 1, 2)
    qtbot.wait(20)
    index = plain.state.slices[3]
    assert changes(bare_app, qtbot, viewers, lambda: press(plain, Qt.Key_A)) == {}
    assert plain.state.slices[3] == (index - 1) % stack.shape[3]
    assert first["map"].state.slices == first_map


def test_space_plays_the_time_master_round_its_loop(bare_app, qtbot, monkeypatch, irispy_test_files, scans):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]

    def space(viewer, played, frames):
        """Press Space on ``viewer``, see ``frames`` of the ``played`` viewer's first slider, and press Space again."""
        slider = played.options_widget().slice_helper._sliders[0]
        shown = []

        def record(slices):
            shown.append(slices[0])

        played.state.add_callback("slices", record)
        press(viewer, Qt.Key_Space)
        assert slider._play_timer.isActive()
        slider._play_timer.setInterval(1)
        qtbot.waitUntil(lambda: len(shown) >= frames)
        press(viewer, Qt.Key_Space)
        played.state.remove_callback("slices", record)
        assert not slider._play_timer.isActive()
        return shown

    # pressed on the map, which shows the exposures, Space plays the raster master's exposure slider, round its loop
    type_in_dialog(monkeypatch, "150 153")
    menu_action(viewers["spectrogram"], "Loop…").trigger()
    shown = space(viewers["map"], viewers["spectrogram"], 6)
    assert shown == [150 + i % 4 for i in range(len(shown))]
    # under a slit-jaw master, its frames, pressed on the spectrum panel; the raster follows
    lead(sji_viewer)
    qtbot.wait(20)
    frame = sji_viewer.state.slices[0]
    shown = space(viewers["spectrum"], sji_viewer, 3)
    assert shown == list(range(frame + 1, frame + 1 + len(shown)))
    frames = sji[sji.id["Time"]][:, 0, 0]
    assert check_follower(bare_app, qtbot, frames[shown[-1]], raster, viewers["spectrogram"])
    # and pressed on the spectrogram, whose own exposure slider has the loop
    frame = sji_viewer.state.slices[0]
    shown = space(viewers["spectrogram"], sji_viewer, 3)
    assert shown == [(frame + 1 + i) % sji.shape[0] for i in range(len(shown))]
    # the raster leading with its spectrogram off, no panel is left to play: Space says so, and nothing of the slit-jaw
    # panel, which has its slider of time
    lead(viewers["map"])
    tick(panels_list(bare_app), viewers["spectrogram"].state.title, on=False)
    qtbot.wait(20)
    bare_app.statusBar().clearMessage()
    press(sji_viewer, Qt.Key_Space)
    note = f"No panel shown can play {raster.label}, which leads the time"
    assert bare_app.statusBar().currentMessage() == note
    assert not sji_viewer.options_widget().slice_helper._sliders[0]._play_timer.isActive()
    # a stack's map and spectrogram both have its scan slider: pressed on the map, Space plays the one with a loop
    viewers = quicklook(bare_app, [scans[1]])
    type_in_dialog(monkeypatch, "1 2")
    menu_action(viewers["spectrogram"], "Loop…").trigger()
    slide(viewers["map"], 0, 2)  # from outside the loop, played on from its first scan
    qtbot.wait(20)
    shown = space(viewers["map"], viewers["spectrogram"], 4)
    assert shown == [1 + i % 2 for i in range(len(shown))]


def test_a_click_on_the_spectrum_sets_the_maps_wavelength(bare_app, qtbot, irispy_test_files):
    viewers = quicklook(bare_app, list(sit_and_stare(irispy_test_files)))
    spectrum, raster = viewers["spectrum"], viewers["map"].state.reference_data
    values, y = wavelengths(raster), np.mean(spectrum.axes.get_ylim())

    def press_at(index, button=1):
        def action():
            mouse(spectrum, "button_press_event", values[index] + 0.3 * (values[1] - values[0]), y, button=button)

        return changes(bare_app, qtbot, viewers, action)

    assert press_at(8) == {"map": (None, None, 8)}
    spectrum.state.x_display_unit = "nm"
    values = values / 10
    assert press_at(11) == {"map": (None, None, 11)}
    # not with another button, nor while a tool or glue-qt's Options, which select and fit a range, take the click
    assert press_at(20, button=3) == {}
    spectrum.toolbar.active_tool = "select:xrange"
    assert press_at(20) == {}
    spectrum.toolbar.active_tool = None
    assert press_at(9) == {"map": (None, None, 9)}
    spectrum.toolbar.tools["profile-analysis"]._profile_tools.ui.tabs.setCurrentIndex(1)
    bare_app.show()
    spectrum.toolbar.actions["profile-analysis"].trigger()
    assert press_at(20) == {}
    spectrum.toolbar.actions["profile-analysis"].trigger()
    assert press_at(20) == {"map": (None, None, 20)}
    # and nothing where x is not wavelength
    spectrum.state.x_att = raster.pixel_component_ids[0]
    assert changes(bare_app, qtbot, viewers, lambda: mouse(spectrum, "button_press_event", 30, y)) == {}


def test_closing_a_quicklook_panel_unticks_it_unasked_and_a_tick_brings_it_back(
    bare_app, qtbot, monkeypatch, irispy_test_files
):
    asked, ok = [], QtWidgets.QMessageBox.Ok
    monkeypatch.delenv("GLUE_TESTING")  # glue-qt asks nothing while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda _parent, title, *_, **__: asked.append(title) or ok)
    viewers = quicklook(bare_app, list(sit_and_stare(irispy_test_files)))
    panels = panels_list(bare_app)
    # by its close box, an Image panel's and the spectrum's, and by glue-qt's Backspace
    for role, close in (
        ("spectrogram", lambda viewer: viewer.parent().close()),
        ("spectrum", lambda viewer: viewer.parent().close()),
        ("wavelength", lambda viewer: press(viewer, Qt.Key_Backspace)),
    ):
        viewer, label = viewers[role], viewers[role].state.title
        close(viewer)
        qtbot.waitUntil(viewer.parent().isHidden)
        assert (viewer._closed, dict(entries(panels))[label]) == (False, False)
        tick(panels, label)
        qtbot.waitUntil(lambda: not viewer.parent().isHidden())
    assert asked == []
    # one that plays stops, as it would go on leading the time out of sight, and one that blinks
    [playing], blinking = viewers["sji"], viewers["map"]
    slider, blink = playing.options_widget().slice_helper._sliders[0], blinking.toolbar.tools["solar:coordinate"]._blink
    slider.button_forw.click()
    menu_action(blinking, "Set blink partner here").trigger()
    slide(blinking, 2, blinking.state.slices[2] + 3)
    menu_action(blinking, "Blink").trigger()
    assert (slider._play_timer.isActive(), blink.isActive()) == (True, True)
    for viewer in (playing, blinking):
        viewer.parent().close()
        qtbot.waitUntil(viewer.parent().isHidden)
    assert (slider._play_timer.isActive(), blink.isActive()) == (False, False)
    # any other viewer is still asked about, as a panel is with the list closed, where no tick would bring it back
    menu_action(viewers["map"], "Row at the point").trigger()
    row = bare_app.viewers[-1][-1]
    row.parent().close()
    with qtbot.waitSignal(panels.destroyed):
        panels.parent().close()
    press(viewers["wavelength"], Qt.Key_Backspace)
    assert (asked, row._closed, viewers["wavelength"]._closed) == (["Confirm Close"] * 2, True, True)
    assert viewers["wavelength"] not in coordinator(bare_app.data_collection)._viewers


def test_what_a_region_moves(bare_app, qtbot, scans, irispy_test_files):
    _, stack = scans
    for data, sji in (
        (stack, slit_jaw(np.sort(stack[stack.id["Time"]][:, :, 0, 0], axis=None), stack)),
        sit_and_stare(irispy_test_files),
    ):
        viewers = quicklook(bare_app, [data, sji])
        [point] = bare_app.session.edit_subset_mode.edit_subset
        # a region on any panel, raster or slit-jaw, is a new subset: the point, still the edit subset, and every
        # slider stay
        roi = RectangularROI(1.5, 3.5, 5.5, 9.5)
        for viewer in [viewers[role] for role in RASTER_PANELS] + viewers["sji"]:
            groups = len(bare_app.data_collection.subset_groups)
            assert changes(bare_app, qtbot, viewers, lambda viewer=viewer: viewer.apply_roi(roi)) == {}
            assert len(bare_app.data_collection.subset_groups) == groups + 1
            assert bare_app.session.edit_subset_mode.edit_subset == [point]


def test_a_click_on_a_slit_jaw_image_does_not_gray_it(bare_app, qtbot, tmp_path, irispy_test_files):
    # its frame stays, whatever the time of the raster's step there, and says when the slit was there
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    [raster] = raster_data([path], ["Si IV 1403"])
    _, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    second = bare_app.new_data_viewer(ImageViewer, data=sji)  # another of the image, whose frame follows the first's
    gray, times = sji_viewer.toolbar.tools["solar:frame_time"]._gray, raster[raster.id["Time"]][:, 0, 0]
    step = next(step for step, when in enumerate(times) if step > 10 and nearest_frame(sji, when) is None)
    select_point(viewers["map"], step, 25)  # no frame near its time: grayed
    qtbot.waitUntil(lambda: "NO MATCH" in readout(sji_viewer))
    assert gray.get_visible()
    (x, y), (step, slit) = clicked(sji_viewer, raster, 30, 25)
    select_point(sji_viewer, x, y)
    qtbot.waitUntil(lambda: viewers["spectrogram"].state.slices[0] == step)
    frame = sji_viewer.state.slices[0]
    offset = (sji[sji.id["Time"]][frame, 0, 0] - times[step]) / np.timedelta64(1, "s")
    slit_here = f"slit here {abs(offset):.1f} s {'later' if offset < 0 else 'earlier'}"
    assert slit_here in readout(sji_viewer)
    assert not gray.get_visible()
    assert second.state.slices[0] == frame
    assert slit_here in readout(second)
    assert not second.toolbar.tools["solar:frame_time"]._gray.get_visible()
    # a click outside the raster leaves the point, where the slit was not as it was clicked
    select_point(sji_viewer, *np.round(past(raster, sji, (0, slit), (20, slit), frame)))
    qtbot.waitUntil(lambda: "outside raster FOV" in readout(sji_viewer))
    assert all("slit here" not in readout(viewer) for viewer in (sji_viewer, second))
    slide(sji_viewer, 0, sji.shape[0] - 1)  # another frame, not clicked
    qtbot.waitUntil(gray.get_visible)


def test_a_frame_clicked_gives_no_slit_s_time_while_another_image_leads(bare_app, qtbot, tmp_path, irispy_test_files):
    # with one taken ten hours later leading, it read "slit here 36000.0 s later", where the slit was 2879 s later
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    [raster] = raster_data([path], ["Si IV 1403"])
    _, sji = sit_and_stare(irispy_test_files)
    late = slit_jaw(describe.times(sji, None) + np.timedelta64(10, "h"), sji, label="SJI_2796")
    sji_viewer, leading = quicklook(bare_app, [raster, sji, late])["sji"]
    lead(leading)
    (x, y), _ = clicked(sji_viewer, raster, 30, 25)
    select_point(sji_viewer, x, y)
    qtbot.wait(20)
    frames = [describe.times(viewer.state.reference_data, None)[viewer.state.slices[0]] for viewer in (sji_viewer, leading)]
    assert leads() in readout(leading)
    assert f"NO MATCH Δt = {(frames[0] - frames[1]) / np.timedelta64(1, 's'):+.1f} s" in readout(sji_viewer)


def test_regions_leave_a_slit_jaw_click_the_point_window_and_the_time_controls(
    bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    [raster] = raster_data([path], ["Si IV 1403"])
    _, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    window = point_window(bare_app)
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    [point] = mode.edit_subset
    times = raster[raster.id["Time"]][:, 0, 0]
    type_in_dialog(monkeypatch, "150 153")
    menu_action(viewers["spectrogram"], "Loop…").trigger()
    qtbot.wait(20)
    # a slit-jaw click moves the point to the raster there and keeps the frame clicked (NO MATCH); then a click outside
    # the raster leaves the point
    frame = sji_viewer.state.slices[0]
    (x, y), (step, slit) = clicked(sji_viewer, raster, 30, 25)
    select_point(sji_viewer, x, y)
    select_point(sji_viewer, *np.round(past(raster, sji, (0, slit), (20, slit), frame)))
    settle(qtbot, window)
    text, before = readout(sji_viewer), rows(window)
    assert "NO MATCH" in text
    assert "outside raster FOV" in text
    assert before[0][1] == f"step {step}, slit {slit}, λ {viewers['map'].state.slices[2]}"
    # a region on each panel, the slit-jaw image clicked too, moves nothing: the point, the frame clicked, the readout
    # and the Point window, which gives the point, not a region, stay
    roi = RectangularROI(20.5, 40.5, 10.5, 30.5)
    for viewer in [viewers[role] for role in RASTER_PANELS] + [sji_viewer]:
        assert changes(bare_app, qtbot, viewers, lambda viewer=viewer: viewer.apply_roi(roi)) == {}
        settle(qtbot, window)
        assert (readout(sji_viewer), rows(window)) == (text, before)
    regions = collection.subset_groups[1:]
    drawn = [group.subset_state for group in regions]
    assert len(regions) == 4
    assert mode.edit_subset == [point]
    # one Undo takes back the last region only
    assert changes(bare_app, qtbot, viewers, bare_app.session.command_stack.undo) == {}
    assert collection.subset_groups == (point, *regions[:3])
    assert readout(sji_viewer) == text
    # Go to UTC moves the raster master, the point and the slit-jaw image as without regions, and leaves them
    assert nearest_frame(sji, times[150]) != frame
    type_in_dialog(monkeypatch, utc(times[150]))
    assert changes(bare_app, qtbot, viewers, menu_action(sji_viewer, "Go to UTC…").trigger) == {
        "point": (raster.label, (150, slit, None)),
        "spectrogram": (150, None, None),
        "sji0": (nearest_frame(sji, times[150]), None, None),
    }
    assert [group.subset_state for group in collection.subset_groups[1:]] == drawn[:3]
    # and the loop set before the regions still plays only its steps
    shown = play(qtbot, viewers["spectrogram"], "button_forw", 6)
    assert shown == [150 + (1 + i) % 4 for i in range(len(shown))]
    assert [group.subset_state for group in collection.subset_groups[1:]] == drawn[:3]


@pytest.mark.remote_data
def test_what_moves_on_a_negative_step_raster(bare_app, qtbot, irispy_data):
    # 3400109360: STEPS_AV -0.998, so Time runs backwards along the step axis
    [scan] = raster_data(irispy_data("iris_l2_20250328_225628_3400109360_cutout_raster.tar.gz"))
    times = scan[scan.id["Time"]][:, 0, 0]
    first, last = np.sort(times)[[0, -1]]
    frames = first + (np.arange(130) - 3) * ((last - first) / 125)  # about two per step, more before than after
    sji = slit_jaw(frames, scan)
    viewers = quicklook(bare_app, [scan, sji])
    [sji_viewer] = viewers["sji"]
    check_panels(bare_app, viewers, scan, {"map": (0, 1), "spectrogram": (2, 1), "wavelength": (2, 0)})
    label = scan.label

    def frame(step):
        return expected_nearest(times[step], frames)

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    # each step its own frame, and a higher step an earlier one
    assert (np.diff([frame(step) for step in range(scan.shape[0])]) < 0).all()
    # a map click moves the point; the spectrogram to its step, the λ panel to its slit, the SJI to its time
    assert event(lambda: select_point(viewers["map"], 2, 100)) == {
        "point": (label, (2, 100, None)),
        "spectrogram": (2, None, None),
        "wavelength": (None, 100, None),
        "sji0": (frame(2), None, None),
    }
    # a spectrogram click (wavelength 50, slit 400) keeps the step, so the time
    assert event(lambda: select_point(viewers["spectrogram"], 50, 400)) == {
        "point": (label, (2, 400, None)),
        "wavelength": (None, 400, None),
        "map": (None, None, 50),
    }
    # a λ–step click (wavelength 90, step 61) keeps the slit; the later step is earlier, so is its frame
    assert event(lambda: select_point(viewers["wavelength"], 90, 61)) == {
        "point": (label, (61, 400, None)),
        "spectrogram": (61, None, None),
        "map": (None, None, 90),
        "sji0": (frame(61), None, None),
    }
    assert event(lambda: slide(viewers["map"], 2, 130)) == {"map": (None, None, 130)}
    # a slit-jaw master moves nothing on a single scan, whose time is the point's step, even to another step's frame
    assert event(lambda: lead(sji_viewer)) == {}
    assert leads() in readout(sji_viewer)
    assert event(lambda: slide(sji_viewer, 0, frame(2))) == {"sji0": (frame(2), None, None)}
    # and a step moved by hand moves the point, not the master's time
    assert event(lambda: slide(viewers["spectrogram"], 0, 40)) == {
        "point": (label, (40, 400, None)),
        "spectrogram": (40, None, None),
    }
    # the steps are places on the Sun, not a sit-and-stare's exposures: glue's own labels, with their unit, the
    # scanning titles
    longitude = f"{scan.world_component_ids[0].label} [arcsec]"
    assert viewers["map"].state.x_axislabel == viewers["wavelength"].state.y_axislabel == longitude
    assert [viewers[role].state.title.split()[-1] for role in ("map", "wavelength")] == ["map", "λ–step"]


def clicked(viewer, raster, step, slit):
    """
    The slit-jaw pixel a Pixel click takes nearest raster pixel ``step, slit`` (at a stack's scan 0) in the frame the
    viewer shows, and the raster pixel `describe.sji_to_raster` finds there.
    """
    sji, frame = viewer.state.reference_data, viewer.state.slices[0]
    x, y = np.round(raster_point_on_sji(raster, sji, step, slit, frame))
    return (x, y), describe.sji_to_raster(sji, frame, x, y, raster)


@pytest.mark.parametrize("arcsec", [0.3, -0.3])  # per step: a scanning raster, and one of negative step
def test_what_a_slit_jaw_click_moves_on_a_scanning_raster(bare_app, qtbot, tmp_path, irispy_test_files, arcsec):
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=arcsec)
    [raster] = raster_data([path], ["Si IV 1403"])
    _, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    label = raster.label
    times = raster[raster.id["Time"]][:, 0, 0]

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    qtbot.wait(20)
    frame = sji_viewer.state.slices[0]
    # a click moves the point to the step and slit there, placed with the frame shown: the spectrogram to its step, the
    # λ panel to its slit; the frame stays, though taken at another step's time, which it says, and marks the point
    (x, y), (step, slit) = clicked(sji_viewer, raster, 30, 25)
    assert nearest_frame(sji, times[step]) not in (frame, None)
    assert event(lambda: select_point(sji_viewer, x, y)) == {
        "point": (label, (step, slit, None)),
        "spectrogram": (step, None, None),
        "wavelength": (None, slit, None),
    }
    offset = (sji[sji.id["Time"]][frame, 0, 0] - times[step]) / np.timedelta64(1, "s")
    assert f"slit here {abs(offset):.1f} s {'later' if offset < 0 else 'earlier'}" in readout(sji_viewer)
    assert "outside raster FOV" not in readout(sji_viewer)
    assert overlays(sji_viewer)[1] == pytest.approx(raster_point_on_sji(raster, sji, step, slit, frame))
    # a click 20 steps before the first leaves the point and the panels as they were, and the readout says so
    outside = np.round(past(raster, sji, (0, slit), (20, slit), frame))
    assert event(lambda: select_point(sji_viewer, *outside)) == {}
    assert "outside raster FOV" in readout(sji_viewer)
    assert "slit here" not in readout(sji_viewer)  # where it never was
    # until the point moves, here by the step slider, which takes the slit-jaw image to the time of the point's step
    assert event(lambda: slide(viewers["spectrogram"], 0, 150)) == {
        "point": (label, (150, slit, None)),
        "spectrogram": (150, None, None),
        "sji0": (nearest_frame(sji, times[150]), None, None),
    }
    assert "outside raster FOV" not in readout(sji_viewer)
    # a slit-jaw image moved back by hand keeps its frame through a click outside the raster
    assert event(lambda: slide(sji_viewer, 0, frame)) == {"sji0": (frame, None, None)}
    assert event(lambda: select_point(sji_viewer, *outside)) == {}
    assert "outside raster FOV" in readout(sji_viewer)


def test_a_slit_jaw_click_moves_the_point_with_the_raster_panels_turned_off(
    bare_app, qtbot, tmp_path, irispy_test_files
):
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    [raster] = raster_data([path], ["Si IV 1403"])
    _, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    panels = panels_list(bare_app)

    def event(action):
        return applied(bare_app, qtbot, viewers, panels, action)

    assert event(lambda: tick(panels, *(viewers[role].state.title for role in RASTER_PANELS), on=False)) == {}
    (x, y), (step, slit) = clicked(sji_viewer, raster, 30, 25)
    # the raster's point there all the same, though no panel on shows the raster; those off keep their sliders
    assert event(lambda: select_point(sji_viewer, x, y)) == {"point": (raster.label, (step, slit, None))}


def test_what_a_slit_jaw_click_moves_on_a_stack(bare_app, qtbot, tmp_path, irispy_test_files):
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    later = repointed(tmp_path / SNS.format("raster_t000_r00001"), irispy_test_files, step=0.3, days=1)
    [stack] = raster_data([path, later], ["Si IV 1403"], stack=True)
    times = stack[stack.id["Time"]].copy()
    times[1] = times[0]
    times[0] -= np.ptp(times[1])  # scan 0 before the slit-jaw image, scan 1 during it
    stack.update_components({stack.id["Time"]: times})
    _, sji = sit_and_stare(irispy_test_files)
    # the slit-jaw image first: glue tells the stack's subset of the click after the coordinator has replaced it
    viewers = quicklook(bare_app, [sji, stack])
    [sji_viewer] = viewers["sji"]
    qtbot.wait(20)
    assert sji_viewer.state.slices[0] == 0  # NO MATCH with scan 0
    # a click moves the point to the step and slit there and to the scan nearest the frame's time at that step: the map
    # to the scan, the spectrogram to its scan and step, the λ–scan panel to its step and slit; the frame stays
    (x, y), (scan, step, slit) = clicked(sji_viewer, stack, 30, 25)
    assert scan == 1
    assert changes(bare_app, qtbot, viewers, lambda: select_point(sji_viewer, x, y)) == {
        "point": (stack.label, (1, step, slit, None)),
        "map": (1, None, None, expected_start(stack)[-1]),
        "spectrogram": (1, step, None, None),
        "wavelength": (None, step, slit, None),
    }


def test_what_a_slit_jaw_click_moves_on_a_sit_and_stare(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    sjis = [sji, image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")))]
    viewers = quicklook(bare_app, [raster, *sjis])
    label = raster.label
    times = raster[raster.id["Time"]][:, 0, 0]

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    qtbot.wait(20)
    # SJI 1400 moved by hand, then clicked on the slit: the point moves to the exposure nearest the frame's time and the
    # slit row there, the spectrogram to its exposure, the λ–time panel to its slit, and SJI 2796 follows the time
    assert event(lambda: slide(viewers["sji"][0], 0, 20)) == {"sji0": (20, None, None)}
    exposure = expected_nearest(sji[sji.id["Time"]][20, 0, 0], times)
    (x, y), index = clicked(viewers["sji"][0], raster, exposure, 30)
    assert index == (exposure, 30)
    assert event(lambda: select_point(viewers["sji"][0], x, y)) == {
        "point": (label, (exposure, 30, None)),
        "spectrogram": (exposure, None, None),
        "wavelength": (None, 30, None),
        "sji1": (nearest_frame(sjis[1], times[exposure]), None, None),
    }
    # beside the slit, however far: the row level with the click
    assert event(lambda: select_point(viewers["sji"][0], x - 5, y - 5)) == {
        "point": (label, (exposure, 25, None)),
        "wavelength": (None, 25, None),
    }
    # under a slit-jaw time master, a click on another moves the point's slit row, while the master rules: the
    # exposure snaps back to the master's, and the image clicked follows the master too
    assert event(lambda: lead(viewers["sji"][1])) == {}
    assert event(lambda: slide(viewers["sji"][0], 0, 40)) == {"sji0": (40, None, None)}
    assert event(lambda: select_point(viewers["sji"][0], x, y)) == {
        "point": (label, (exposure, 30, None)),
        "wavelength": (None, 30, None),
        "sji0": (20, None, None),
    }


def test_pixel_pressed_in_another_viewer_is_on(bare_app, qtbot, irispy_test_files):
    # the press activates the viewer, with a toolbar of its own outside a quicklook, as an analysis's map has, which
    # turned Pixel on before the same press's click turned it off
    bare_app.resize(1800, 1600)
    bare_app.show()
    qtbot.waitUntil(bare_app.isActiveWindow)
    bare_app.data_collection.extend(sit_and_stare(irispy_test_files))
    first, second = (bare_app.new_data_viewer(QuicklookImageViewer, data=data) for data in bare_app.data_collection)
    for k, viewer in enumerate((first, second)):  # side by side
        viewer.viewer_size = (600, 500)
        viewer.move(600 * k, 0)
    side = bare_app._ui.main_splitter.widget(0)

    def press_pixel(viewer):
        button = viewer.toolbar.widgetForAction(viewer.toolbar.actions["image:point_selection"])
        # glue's side panels, laid out late and wide as Windows' text, moved it once its place was read
        qtbot.waitUntil(lambda: side.width() >= side.minimumSizeHint().width())
        spot = button.mapTo(bare_app, button.rect().center())
        if bare_app.childAt(spot) is not button and not QFontInfo(bare_app.font()).family():
            pytest.skip("Qt has no font here, as on Windows' offscreen platform, and the button is out of sight")
        QTest.mouseMove(bare_app.windowHandle(), spot)
        QTest.mouseClick(bare_app.windowHandle(), Qt.LeftButton, Qt.NoModifier, spot)

    for viewer in (first, second):
        assert viewer.toolbar.active_tool is None
        press_pixel(viewer)
        qtbot.wait(20)
        assert viewer.parent().mdiArea().activeSubWindow() is viewer.parent()
        assert getattr(viewer.toolbar.active_tool, "tool_id", None) == "image:point_selection"
    press_pixel(second)  # the active one's, which has no other tool to give the click to
    assert second.toolbar.active_tool.tool_id == "image:point_selection"
    assert second.toolbar.actions["image:point_selection"].isChecked()


def test_a_panel_takes_the_pixel_tool_back_as_another_tool_ends(bare_app, qtbot, irispy_test_files):
    # with no tool on, a click moved nothing, and glue's default mouse mode emptied the edit subset
    viewers = quicklook(bare_app, sit_and_stare(irispy_test_files))
    bare_app.show()
    qtbot.waitUntil(bare_app.isActiveWindow)
    raster_map = viewers["map"]
    toolbar, state = raster_map.toolbar, raster_map.state
    QTest.keyClick(raster_map.figure.canvas, Qt.Key_Escape)  # Pixel stays

    def on():
        return getattr(toolbar.active_tool, "tool_id", None)

    def drag(tool, start, end):
        toolbar.active_tool = tool
        mouse(raster_map, "button_press_event", *start)
        if tool == "select:rectangle":
            mouse(raster_map, "motion_notify_event", *end)
        mouse(raster_map, "button_release_event", *end)
        qtbot.wait(20)

    assert on() == "image:point_selection"
    whole = state.x_min, state.x_max
    for _ in range(2):
        drag("select:rectangle", (20, 5), (40, 15))
        assert on() == "image:point_selection"
    drag("mpl:zoom", (20, 5), (20, 5))  # a click alone zooms nothing
    assert (on(), state.x_min, state.x_max) == ("mpl:zoom", *whole)
    drag("mpl:zoom", (20, 5), (80, 25))
    assert (on(), state.x_max - state.x_min < whole[1] - whole[0]) == ("image:point_selection", True)
    toolbar.actions["mpl:home"].trigger()
    assert (on(), state.x_min, state.x_max) == ("image:point_selection", *whole)
    for tool in ("select:rectangle", "select:polygon", "mpl:pan", MeasureTool.tool_id):
        for widget in (raster_map.figure.canvas, toolbar):  # which has the keyboard once a button is pressed
            toolbar.active_tool = tool
            QTest.keyClick(widget, Qt.Key_Escape)
            assert on() == "image:point_selection"
    for tool in ("solar:path", "solar:follow_lock"):  # which clear the path and unlock the point
        toolbar.active_tool = tool
        QTest.keyClick(raster_map.figure.canvas, Qt.Key_Escape)
        assert on() == tool
    # each region is a new subset, of a name no other has, whatever the edit subset was
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    [point, first, second] = collection.subset_groups
    assert [first.label, second.label, mode.edit_subset] == ["Region 1", "Region 2", [point]]
    collection.remove_subset_group(first)
    assert mode.edit_subset == []
    drag("select:rectangle", (50, 5), (60, 15))
    drag("select:rectangle", (70, 5), (80, 15))
    assert [group.label for group in collection.subset_groups] == ["Point", "Region 2", "Region 1", "Region 3"]
    raster_map.close(warn=False)
    assert on() is None


def test_the_first_click_on_any_panel_moves_the_point(bare_app, qtbot, irispy_test_files):
    # glue-qt turns a viewer's mouse mode off as another window becomes active, and a click with none empties the edit
    # subset: each panel takes the Pixel tool as its window becomes active, so a click there moves the point
    raster, sji = sit_and_stare(irispy_test_files)
    bare_app.resize(1800, 1100)  # rows taller than 280 pixels, in which a click can land on the next exposure
    bare_app.show()
    qtbot.waitUntil(bare_app.isActiveWindow)  # for a click to make its window the active one
    viewers = quicklook(bare_app, [raster, sji])
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    [point] = mode.edit_subset
    label, (exposure, _, _) = raster.label, expected_start(raster)

    def moved(viewer, x, y):
        return changes(bare_app, qtbot, viewers, lambda: mouse_click(viewer, x, y))["point"]

    def stepped(key):  # on the map
        return changes(bare_app, qtbot, viewers, lambda: press(viewers["map"], key))["point"]

    assert moved(viewers["spectrogram"], 10, 5) == (label, (exposure, 5, None))
    assert viewers["map"].state.slices[2] == 10
    assert moved(viewers["wavelength"], 12, 40) == (label, (40, 5, None))
    (x, y), index = clicked(viewers["sji"][0], raster, 40, 30)
    assert moved(viewers["sji"][0], x, y) == (label, (*index, None))
    assert moved(viewers["map"], 50, 20) == (label, (50, 20, None))
    assert (mode.edit_subset, collection.subset_groups) == ([point], (point,))
    tools = [viewers[role].toolbar.active_tool for role in RASTER_PANELS]
    assert [tool.tool_id if tool else None for tool in tools] == ["image:point_selection", None, None]
    # F and D still move the point
    assert stepped(Qt.Key_F) == (label, (51, 20, None))
    assert stepped(Qt.Key_D) == (label, (50, 20, None))
    # another tool stays on while its panel is active, as other windows close; the panel takes Pixel back once active
    # again
    mouse_click(viewers["spectrogram"], 10, 5)
    viewers["spectrogram"].toolbar.active_tool = "mpl:zoom"
    viewers["spectrum"].close(warn=False)
    assert viewers["spectrogram"].toolbar.active_tool.tool_id == "mpl:zoom"
    mouse_click(viewers["map"], 50, 20)
    assert moved(viewers["spectrogram"], 10, 7) == (label, (50, 7, None))
    # with glue's "None/Create New" too, where a click made a new subset that no panel followed
    mode.edit_subset = []
    mouse_click(viewers["wavelength"], 12, 60)
    assert (mode.edit_subset, collection.subset_groups) == ([point], (point,))
    assert [s.start for s in point.subset_state.slices[:2]] == [60, 7]
    assert moved(viewers["map"], 50, 7) == (label, (50, 7, None))
    # and with another subset, picked in glue's Active Subset, which stays as it was: the click made it a crosshair
    new = collection.new_subset_group(label="other", subset_state=raster.pixel_component_ids[1] > 5)
    kept = new.subset_state
    assert mode.edit_subset == [new]
    mouse_click(viewers["wavelength"], 12, 60)
    assert (mode.edit_subset, collection.subset_groups) == ([point], (point, new))
    assert [s.start for s in point.subset_state.slices[:2]] == [60, 7]
    assert stepped(Qt.Key_F) == (label, (61, 7, None))
    assert new.subset_state is kept


def test_one_undo_reverts_a_slit_jaw_click(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    undo = bare_app._actions["undo"]
    qtbot.wait(20)
    assert not undo.isEnabled()
    before = sliders(bare_app, viewers)
    updates = SubsetUpdates(bare_app.data_collection.hub)
    (x, y), index = clicked(sji_viewer, raster, 0, 30)
    select_point(sji_viewer, x, y)
    qtbot.wait(20)
    assert sliders(bare_app, viewers)["point"] == (raster.label, (*index, None))
    # one undo step, glue's, which the Pixel tool's slit-jaw point and the coordinator's raster point there share: the
    # coordinator replaces the one by the other as glue applies it, and does not answer its own assignment
    assert updates.counts == {raster.label: 2, sji.label: 2}
    assert undo.isEnabled()
    assert undo.text() == "Undo apply subset"
    undo.trigger()
    qtbot.wait(20)
    assert sliders(bare_app, viewers) == before
    assert not undo.isEnabled()


def test_redo_of_a_slit_jaw_click_puts_back_its_raster_pixel(bare_app, qtbot, irispy_test_files):
    from glue.core.command import ApplySubsetState

    from glue_solar import glue_patches

    assert ApplySubsetState.do is glue_patches.apply_subset_state  # whatever the probe says, as Undo needs it
    assert glue_patches._put_back_on_redo == glue_patches.needs_redo_workaround()  # probes glue's own method
    assert not glue_patches.needs_redo_workaround(glue_patches.apply_subset_state)

    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    undo, redo = bare_app._actions["undo"], bare_app._actions["redo"]
    qtbot.wait(20)
    before = sliders(bare_app, viewers)["point"]
    start = sji_viewer.state.slices[0]
    (x, y), index = clicked(sji_viewer, raster, 0, 30)
    select_point(sji_viewer, x, y)
    qtbot.wait(20)
    point = (raster.label, (*index, None))
    assert sliders(bare_app, viewers)["point"] == point
    # the time moves on to another frame, in which the same click takes another exposure
    for _ in range(3):
        press(sji_viewer, Qt.Key_F)
    qtbot.wait(20)
    frame = sji_viewer.state.slices[0]
    assert sliders(bare_app, viewers)["point"] == (raster.label, (index[0] + 3, index[1], None))
    assert describe.sji_to_raster(sji, frame, x, y, raster) not in (index, None)
    undo.trigger()
    qtbot.wait(20)
    assert sliders(bare_app, viewers)["point"] == before
    assert sji_viewer.state.slices[0] == frame
    # Redo puts back the raster pixel the click gave, at once: no slit-jaw point in between; the viewer clicked goes
    # back to the frame clicked, which matches the raster's time
    updates = SubsetUpdates(bare_app.data_collection.hub)
    redo.trigger()
    qtbot.wait(20)
    assert sliders(bare_app, viewers)["point"] == point
    assert sji_viewer.state.slices[0] == start
    assert "NO MATCH" not in readout(sji_viewer)
    assert updates.counts == {raster.label: 1, sji.label: 1}
    # so does an Undo back to the click's point, here of a map click, which the image followed
    select_point(viewers["map"], 10, 20)
    qtbot.wait(20)
    assert sji_viewer.state.slices[0] != start
    undo.trigger()
    qtbot.wait(20)
    assert sliders(bare_app, viewers)["point"] == point
    assert sji_viewer.state.slices[0] == start
    undo.trigger()
    qtbot.wait(20)
    assert sliders(bare_app, viewers)["point"] == before
    # under a slit-jaw time master the master rules: Redo puts back the click's slit row, and the frame stays
    lead(sji_viewer)
    press(sji_viewer, Qt.Key_F)
    qtbot.wait(20)
    frame = sji_viewer.state.slices[0]
    assert frame != start
    redo.trigger()
    qtbot.wait(20)
    assert sliders(bare_app, viewers)["point"][1][1] == index[1]
    assert sji_viewer.state.slices[0] == frame


def test_undo_keeps_the_subsets_made_since_on_a_glue_whose_redo_needs_no_fix(app, monkeypatch):
    # Undo keeps them by what each command's run made, which the Redo patch records: it went with that patch on a glue
    # whose own Redo is right, where Undo again deleted every subset made since, as a later quicklook's point
    from glue.core.command import ApplySubsetState

    from glue_solar import glue_patches

    monkeypatch.setattr(glue_patches, "_put_back_on_redo", False)  # as the probe gives it on such a glue
    data = Data(x=np.zeros(2), label="data")
    collection, stack = app.data_collection, app.session.command_stack
    collection.append(data)
    stack.do(ApplySubsetState(data_collection=collection, subset_state=SubsetState()))  # of the Point
    collection.new_subset_group(label="made since")
    stack.undo()
    assert [subset.label for subset in data.subsets] == ["Point", "made since"]
    # and Redo is then glue's own
    assert glue_patches.needs_redo_workaround(glue_patches.apply_subset_state) == glue_patches.needs_redo_workaround()


def arcsec_read_out(viewer, x, y):
    """The angles the viewer's mouse-over readout gives at pixel ``x, y``, in arcsec."""
    text = viewer.toolbar.tools["solar:cursor_readout"].describe(x, y)
    return [float(value) for value in re.findall(r'(-?\d+\.\d+)"', text)]


def test_shift_pointing_moves_the_readout_and_what_the_raster_meets(
    bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    _, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [*raster_data([path], ["Si IV 1403", "C II 1336"]), sji])
    [sji_viewer], raster = viewers["sji"], viewers["map"].state.reference_data
    [window] = [data for data in bare_app.data_collection if data not in (raster, sji)]
    collection, [point] = bare_app.data_collection, bare_app.session.edit_subset_mode.edit_subset
    overlays_toggled(bare_app, qtbot, viewers, sji_viewer)
    frame = sji_viewer.state.slices[0]
    (x, y), (step, slit) = clicked(sji_viewer, raster, 30, 25)
    select_point(sji_viewer, x, y)
    qtbot.wait(20)
    lon, lat, _ = sji.coords.pixel_to_world_values(x, y, frame)
    read_out, marker, drawn = arcsec_read_out(sji_viewer, x, y), overlays(sji_viewer)[1], slits(sji_viewer)

    # the slit-jaw image's longitude and latitude, and its readout, move by the offset, the raster's stay
    assert shift(monkeypatch, sji, collection, (2, -1)) == (0, 0)
    qtbot.wait(20)
    assert sji.coords.pixel_to_world_values(x, y, frame)[:2] == pytest.approx((lon + 2, lat - 1), abs=1e-9)
    assert arcsec_read_out(sji_viewer, x, y) == pytest.approx(np.add(read_out, (2, -1)), abs=1e-6)
    assert raster.coords.pointing_offset == window.coords.pointing_offset == (0, 0)
    # the point stays on its raster pixel, while its cross and the raster's slits move to where they now fall
    assert overlays(sji_viewer)[1] == pytest.approx(raster_point_on_sji(raster, sji, step, slit, frame))
    assert overlays(sji_viewer)[1] != pytest.approx(marker, abs=1)
    assert slits(sji_viewer) == pytest.approx(expected_slits(raster, sji), abs=0.01)
    assert slits(sji_viewer) != pytest.approx(drawn, abs=1)
    # and a click at the same pixel reaches the raster pixel at its new longitude and latitude
    types = list(raster.coords.world_axis_physical_types)
    world = list(raster.coords.pixel_to_world_values(0, 0, 0))
    world[types.index("custom:pos.helioprojective.lon")], world[types.index("custom:pos.helioprojective.lat")] = (
        lon + 2,
        lat - 1,
    )
    *moved, _ = np.round(raster.coords.world_to_pixel_values(*world)[::-1]).astype(int)
    assert moved != [step, slit]
    select_point(sji_viewer, x, y)
    qtbot.wait(20)
    assert point.subset_state.reference_data is raster
    assert [s.start for s in point.subset_state.slices[:2]] == moved
    # data made from it takes its offset
    assert regrid_on_time(sji).coords.pointing_offset == (2, -1)

    # a raster window shifts with the other windows of its file
    assert shift(monkeypatch, window, collection, (0.5, 0.25)) == (0, 0)
    assert raster.coords.pointing_offset == window.coords.pointing_offset == (0.5, 0.25)
    assert analysis.dataset(window, "x").coords.pointing_offset == (0.5, 0.25)
    # the dialog opens at the offset, and 0, 0 takes it away
    assert shift(monkeypatch, sji, collection, (0, 0)) == (2, -1)
    assert sji.coords.pixel_to_world_values(x, y, frame)[:2] == (lon, lat)
    # glue says why for data without IRIS coordinates
    plain = Data(label="plain", values=np.zeros((2, 2)))
    collection.append(plain)
    with pytest.raises(ValueError, match="plain has no IRIS coordinates to shift"):
        shift_pointing_iris(plain, collection)


def test_shift_pointing_reads_the_slit_jaw_light_curve_again(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    menu_action(viewers["map"], POINT_CURVES).trigger()
    [_, curve] = [layer.layer for layer in bare_app.viewers[-1][-1].state.layers if isinstance(layer.layer, Data)]
    [_, slit, _] = expected_start(raster)
    before = curve[curve.id["Value"]].copy()
    shift(monkeypatch, sji, bare_app.data_collection, (2, 1))
    expected = expected_sji_curve(raster, sji, slit)
    assert not np.array_equal(expected, before, equal_nan=True)
    qtbot.waitUntil(lambda: np.testing.assert_array_equal(curve[curve.id["Value"]], expected))


def follow(viewer):
    """Make Follow/lock the viewer's mouse mode."""
    viewer.toolbar.active_tool = "solar:follow_lock"


def hover(qtbot, viewer, x, y):
    """Move the mouse, no button down, to data position ``x, y`` of the viewer, and let Follow/lock's throttle run."""
    mouse(viewer, "motion_notify_event", x, y, button=None)
    qtbot.waitUntil(lambda: not viewer.toolbar.tools["solar:follow_lock"]._timer.isActive())


def click(viewer, x, y, button=1):
    """Press and release the mouse ``button`` (3 is the right one) at data position ``x, y`` of the viewer."""
    mouse(viewer, "button_press_event", x, y, button)
    mouse(viewer, "button_release_event", x, y, button)


def key(viewer, name):
    """Press the key ``name``, such as 'escape', on the viewer's image, which has the keyboard after a click there."""
    canvas = viewer.figure.canvas
    canvas.callbacks.process("key_press_event", KeyEvent("key_press_event", canvas, name))


def test_the_raster_takes_the_time_back_as_the_point_follows_the_mouse(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    sji_viewer.state.slices = (3, 0, 0)
    follow(viewers["map"])
    hover(qtbot, viewers["map"], 78, 10)
    qtbot.waitUntil(lambda: sji_viewer.state.slices[0] == nearest_frame(sji, raster_time(raster, (78,))) != 3)


def test_what_moves_on_hover_and_lock(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    label = raster.label
    times = raster[raster.id["Time"]][:, 0, 0]
    f1400 = [nearest_frame(sji, when) for when in times]
    undo = bare_app._actions["undo"]

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    qtbot.wait(20)
    # Follow/lock on the map: the mouse moving over it moves the point as a Pixel click there does, with no Undo step
    assert event(lambda: follow(viewers["map"])) == {}
    assert event(lambda: hover(qtbot, viewers["map"], 78, 10)) == {
        "point": (label, (78, 10, None)),
        "spectrogram": (78, None, None),
        "wavelength": (None, 10, None),
        "sji0": (f1400[78], None, None),
    }
    np.testing.assert_array_equal(spectrum(viewers), cube(raster)[78, 10])
    assert not undo.isEnabled()
    # a left click moves the point there and locks it, in one Undo step
    assert event(lambda: click(viewers["map"], 100, 20)) == {
        "point": (label, (100, 20, None)),
        "spectrogram": (100, None, None),
        "wavelength": (None, 20, None),
        "sji0": (f1400[100], None, None),
    }
    assert undo.text() == "Undo lock point"
    # a locked point stays as the mouse moves, over any viewer in Follow/lock, and stays locked through exposure steps,
    # which move it as before
    follow(sji_viewer)
    assert event(lambda: hover(qtbot, viewers["map"], 130, 30)) == {}
    assert event(lambda: hover(qtbot, sji_viewer, 10, 20)) == {}
    for move, exposure in ((slide, 130), (type_index, 61)):
        assert event(lambda move=move, exposure=exposure: move(viewers["spectrogram"], 0, exposure)) == {
            "point": (label, (exposure, 20, None)),
            "spectrogram": (exposure, None, None),
            "sji0": (f1400[exposure], None, None),
        }
        assert event(lambda: hover(qtbot, viewers["map"], 3, 12)) == {}
    # Esc unlocks it: on a slit-jaw image the point follows the mouse to the raster pixel there, as a click there moves
    # it, and the frame stays
    assert event(lambda: key(viewers["map"], "escape")) == {}
    assert event(lambda: slide(sji_viewer, 0, 40)) == {"sji0": (40, None, None)}
    exposure = expected_nearest(sji[sji.id["Time"]][40, 0, 0], times)
    (x, y), index = clicked(sji_viewer, raster, exposure, 30)
    assert index == (exposure, 30)
    assert event(lambda: hover(qtbot, sji_viewer, x, y)) == {
        "point": (label, (exposure, 30, None)),
        "spectrogram": (exposure, None, None),
        "wavelength": (None, 30, None),
    }
    # a left click there locks it at the slit row level with the click, and a right click on any viewer unlocks it
    assert event(lambda: click(sji_viewer, x - 5, y - 5)) == {
        "point": (label, (exposure, 25, None)),
        "wavelength": (None, 25, None),
    }
    assert event(lambda: hover(qtbot, viewers["map"], 3, 12)) == {}
    assert event(lambda: click(viewers["map"], 3, 12, button=3)) == {}
    assert event(lambda: hover(qtbot, viewers["map"], 3, 12)) == {
        "point": (label, (3, 12, None)),
        "spectrogram": (3, None, None),
        "wavelength": (None, 12, None),
        "sji0": (f1400[3], None, None),
    }
    # a click locks it again; Pixel stays, and its click moves a locked point, which stays locked
    assert event(lambda: click(viewers["map"], 78, 10)) == {
        "point": (label, (78, 10, None)),
        "spectrogram": (78, None, None),
        "wavelength": (None, 10, None),
        "sji0": (f1400[78], None, None),
    }
    assert event(lambda: select_point(viewers["map"], 100, 20)) == {
        "point": (label, (100, 20, None)),
        "spectrogram": (100, None, None),
        "wavelength": (None, 20, None),
        "sji0": (f1400[100], None, None),
    }
    follow(viewers["map"])
    assert event(lambda: hover(qtbot, viewers["map"], 3, 12)) == {}
    # the mouse alone leaves a region picked to edit
    [point] = bare_app.session.edit_subset_mode.edit_subset
    region = bare_app.data_collection.new_subset_group(label="region", subset_state=raster.pixel_component_ids[1] > 5)
    bare_app.session.edit_subset_mode.edit_subset = [region]
    assert event(lambda: hover(qtbot, viewers["map"], 40, 20)) == {}
    # Clear point empties the point and leaves it locked and Follow/lock on; once unlocked, the mouse moves it again
    bare_app.session.edit_subset_mode.edit_subset = [point]
    assert event(lambda: menu_action(viewers["map"], "Clear point").trigger()) == {"point": None}
    assert event(lambda: hover(qtbot, viewers["map"], 3, 12)) == {}
    assert event(lambda: key(viewers["map"], "escape")) == {}
    assert event(lambda: hover(qtbot, viewers["map"], 3, 12)) == {
        "point": (label, (3, 12, None)),
        "spectrogram": (3, None, None),
        "wavelength": (None, 12, None),
        "sji0": (f1400[3], None, None),
    }


def test_one_undo_takes_back_a_lock_which_survives_scan_steps(bare_app, qtbot, scans):
    _, stack = scans
    viewers = quicklook(bare_app, [stack])
    label = stack.label
    wave = expected_start(stack)[-1]  # the map's wavelength
    undo, redo = bare_app._actions["undo"], bare_app._actions["redo"]

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    # the mouse over a stack's map moves the point at the map's scan, as a click does
    follow(viewers["map"])
    assert event(lambda: hover(qtbot, viewers["map"], 1, 30)) == {
        "point": (label, (0, 1, 30, None)),
        "spectrogram": (0, 1, None, None),
        "wavelength": (None, 1, 30, None),
    }
    hovered = sliders(bare_app, viewers)
    locked = {
        "point": (label, (0, 5, 40, None)),
        "spectrogram": (0, 5, None, None),
        "wavelength": (None, 5, 40, None),
    }
    assert event(lambda: click(viewers["map"], 5, 40)) == locked
    # one Undo takes the point back to where the mouse had moved it, and unlocks it
    undo.trigger()
    qtbot.wait(20)
    assert sliders(bare_app, viewers) == hovered
    assert not undo.isEnabled()
    assert event(lambda: hover(qtbot, viewers["map"], 2, 60)) == {
        "point": (label, (0, 2, 60, None)),
        "spectrogram": (0, 2, None, None),
        "wavelength": (None, 2, 60, None),
    }
    # Redo locks it again where it was clicked
    assert event(redo.trigger) == locked
    assert event(lambda: hover(qtbot, viewers["map"], 1, 30)) == {}
    # the lock survives scan steps, which move the point as before
    assert event(lambda: slide(viewers["map"], 0, 2)) == {
        "point": (label, (2, 5, 40, None)),
        "map": (2, None, None, wave),
        "spectrogram": (2, 5, None, None),
    }
    assert event(lambda: hover(qtbot, viewers["map"], 1, 30)) == {}


def test_the_point_follows_the_mouse_at_most_once_in_50_ms(bare_app, qtbot, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    viewer = viewers["map"]
    [group] = bare_app.session.edit_subset_mode.edit_subset
    steps, slits = scan.shape[:2]
    follow(viewer)
    viewer.figure.canvas.draw()
    updates = SubsetUpdates(bare_app.data_collection.hub)

    def move(n):
        x, y = viewer.axes.transData.transform((n % steps, n % slits))
        canvas = viewer.figure.canvas
        canvas.callbacks.process("motion_notify_event", MouseEvent("motion_notify_event", canvas, x, y))

    # a move moves the point 50 ms later
    fired = []
    viewer.toolbar.tools["solar:follow_lock"]._timer.timeout.connect(lambda: fired.append(time.monotonic()))
    start = time.monotonic()
    move(0)
    qtbot.waitUntil(lambda: updates.counts == {scan.label: 1})
    assert fired[0] - start >= 0.045  # Qt's coarse timers may fire up to 5 % early
    # 100 moves at once: the point moves once, to the last, when the throttle runs
    updates.counts.clear()
    for n in range(100):
        move(n)
    assert updates.counts == {}
    qtbot.waitUntil(lambda: updates.counts == {scan.label: 1})
    qtbot.wait(100)
    assert updates.counts == {scan.label: 1}
    assert group.subset_state.slices[:2] == [slice(99 % steps, 99 % steps + 1), slice(99 % slits, 99 % slits + 1)]
    # 100 moves 2 ms apart: at most one move in each 50 ms
    updates.counts.clear()
    start = time.monotonic()
    for n in range(100):
        move(n)
        qtbot.wait(2)
    qtbot.wait(100)
    assert 1 < updates.counts[scan.label] <= (time.monotonic() - start) / 0.05 + 1
    # off the image, here zoomed out, or off the axes, the point stays, as after a move just before another mouse mode
    # is chosen
    viewer.state.x_min = -5
    updates.counts.clear()
    for x, y in ((-3, 50), (2, -1000)):
        hover(qtbot, viewer, x, y)
    move(1)
    viewer.toolbar.active_tool = "image:point_selection"
    qtbot.wait(100)
    assert updates.counts == {}


def test_the_mouse_over_a_stack_map_pins_its_own_scan(app, qtbot, scans):
    _, stack = scans
    app.data_collection.append(stack)
    image(app, stack, 1, 2, (2, 0, 0, 8))
    stack_map = image(app, stack, 1, 2, (1, 0, 0, 8))
    follow(stack_map)
    hover(qtbot, stack_map, 2, 40)
    point = app.data_collection.subset_groups[0].subset_state
    assert point.slices == [slice(1, 2), slice(2, 3), slice(40, 41), slice(None)]


def exposure_labels(viewer):
    """The exposure labels a viewer has, in its axes options or drawn on any side, and its overlays' coordinates."""
    state = viewer.state
    drawn = [label for side in "bltr" for label in drawn_ticks(viewer, side)]
    labels = [label for label in (state.x_axislabel, state.y_axislabel, *drawn) if label.startswith(EXPOSURES)]
    return labels, [coord for coords in viewer.axes._all_coords[1:] for coord in coords]


def test_a_scanning_raster_has_no_exposure_axis(bare_app, scans):
    scan, _ = scans
    viewers = quicklook(bare_app, [scan])
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()
    # its steps are places on the Sun: glue's own labels and coordinates on every panel
    for role in RASTER_PANELS:
        assert exposure_labels(viewers[role]) == ([], [])
    spectrogram = viewers["spectrogram"]
    spectrogram.state.x_att_world = scan.world_component_ids[0]  # the axis combo: step
    assert spectrogram.state.x_att is scan.pixel_component_ids[0]
    assert exposure_labels(spectrogram) == ([], [])


def test_an_exposure_axis_across_midnight_gives_both_dates(bare_app, irispy_test_files):
    raster, _ = sit_and_stare(irispy_test_files)
    times = raster[raster.id["Time"]]
    late = times + (np.datetime64("2021-09-05T23:59:00") - times.min())  # one minute before midnight
    raster.update_components({raster.id["Time"]: late})
    first, last = (np.datetime_as_string(t, unit="s") for t in (late.min(), late.max()))
    assert (first[:10], last[:10]) == ("2021-09-05", "2021-09-06")
    bare_app.data_collection.append(raster)
    viewer = image(bare_app, raster, 0, 1, (0, 0, 5))
    check_exposure_axis(viewer, "x", f"{EXPOSURES}\n{first} – {last} UTC", raster.shape[0])


def test_an_exposure_axis_without_times_has_a_one_line_label(bare_app, irispy_test_files):
    raster, _ = sit_and_stare(irispy_test_files)
    raster.remove_component(raster.id["Time"])  # which also keeps it out of its observation's time sync
    bare_app.data_collection.append(raster)
    viewer = image(bare_app, raster, 0, 1, (0, 0, 5))
    check_exposure_axis(viewer, "x", EXPOSURES, raster.shape[0])


def test_the_exposure_axis_after_hidden_axes_and_another_dataset(bare_app, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()
    exposures = raster.shape[0]
    times = raster[raster.id["Time"]][:, 0, 0]
    first, last = (np.datetime_as_string(t, unit="s") for t in (times[0], times[-1]))
    label = f"{EXPOSURES}\n{first} – {last[11:]} UTC"  # one day
    wavelength = viewers["wavelength"]  # exposure on y
    check_exposure_axis(wavelength, "y", label, exposures)
    # a slit step while the axes are hidden resets them; shown again, the label and numbers are back
    hide = wavelength.toolbar.actions["solar:hide_axes"]
    hide.trigger()
    assert not wavelength.axes.axison
    coords = wavelength.axes.coords
    wavelength.state.slices = (wavelength.state.slices[0], 5, wavelength.state.slices[2])  # the slit slider
    assert wavelength.axes.coords is not coords  # glue reset the axes
    hide.trigger()
    assert wavelength.axes.axison
    check_exposure_axis(wavelength, "y", label, exposures)

    # another dataset as the map's reference data: glue's labels and coordinates, no exposure numbers left
    raster_map = viewers["map"]
    check_exposure_axis(raster_map, "x", label, exposures)
    raster_map.add_data(sji)
    raster_map.state.reference_data = sji
    assert exposure_labels(raster_map) == ([], [])
    raster_map.state.x_att = sji.pixel_component_ids[0]  # nor on its frames, which are not a raster's exposures
    assert not raster_map.state.x_axislabel.startswith(EXPOSURES)  # not drawn: a time axis draws slowly
    assert raster_map.axes._all_coords[1:] == []
    raster_map.state.reference_data = raster  # and back, with exposure on x again
    raster_map.state.x_att = raster.pixel_component_ids[0]
    check_exposure_axis(raster_map, "x", label, exposures)


# The Point window


def point_window(app, tab=None):
    """The Point window of the quicklook in tab ``tab``, the current one by default."""
    [window] = [sub.widget() for sub in app.tab(tab).subWindowList() if isinstance(sub.widget(), QtWidgets.QTableView)]
    return window


def settle(qtbot, *windows):
    """Let Qt run the coordinator's deferred work, then the windows' refresh, which follows it."""
    qtbot.wait(20)
    qtbot.waitUntil(lambda: not any(window._timer.isActive() for window in windows))


def rows(window):
    columns = range(window.columnCount())
    return [[window.item(row, column).text() for column in columns] for row in range(window.rowCount())]


def read_at(data, names, pixel, sync):
    """The Point window's row for ``data`` at ``pixel``, whose axes are ``names``, as read from the data."""
    world = dict(zip(data.coords.world_axis_physical_types, data.coords.pixel_to_world_values(*pixel[::-1])))
    # longitude and latitude in arcsec, then any wavelength in Angstrom, as IRIS data give them; time has its own column
    position = [f'{world[f"custom:pos.helioprojective.{name}"]:.2f}"' for name in ("lon", "lat")]
    position += [f"{world['em.wl']:.3f} Å"] if "em.wl" in world else []
    return [
        data.label,
        ", ".join(f"{name} {index}" for name, index in zip(names, pixel)),
        " ".join(position),
        str(np.datetime_as_string(data[data.id['Time'], pixel], unit="ms")),
        f"{data[data.id['Exposure time'], pixel]:.4g} s",
        f"{data[data.main_components[0], pixel]:.6g}",
        sync,
    ]


def unpointed(data, sync):
    return [data.label, "", "", "", "", "", sync]


@pytest.mark.parametrize("stacked", [False, True], ids=["scan", "stack"])
def test_the_point_window_reads_the_raster_at_the_point(bare_app, qtbot, scans, iris_tree, stacked):
    data = scans[stacked]
    # exposure times that differ from step to step in the 4 significant figures the window gives
    exposure = data.id["Exposure time"]
    data.update_components({exposure: data[exposure] * (1 + np.arange(data.shape[-3]).reshape(-1, 1, 1) / 100)})
    d, t, o = OBS_B
    other = image_data(iris_tree / f"{MD5}iris_l2_{d}_{t}_{o}_SJI_2832_t000.fits.gz")  # another observation
    viewers = quicklook(bare_app, [data, other])
    window = point_window(bare_app)
    assert window.parentWidget().windowTitle() == "Point"
    header = [window.horizontalHeaderItem(column).text() for column in range(window.columnCount())]
    assert header == ["Dataset", "Pixel", "Position", "Time [UTC]", "Exposure", "Value", "Time sync"]
    # below the panels, overlapping none
    place = window.parentWidget().geometry()
    assert not [viewer for viewer in bare_app.viewers[-1] if viewer.parentWidget().geometry().intersects(place)]
    names = ("scan", "step", "slit", "λ")[-data.ndim :]
    no_match = [other.label, "no match", "", "", "", "", ""]

    def event(action, pixel):
        action()
        settle(qtbot, window)
        assert rows(window) == [read_at(data, names, pixel, leads(pixel[-3])), no_match]

    # it opens at the map's center and wavelength, and follows map clicks, the map's wavelength slider, and a
    # spectrogram click, which moves the map to its wavelength
    start = expected_start(data)
    event(lambda: None, start)
    scan = (0,) * (data.ndim - 3)
    event(lambda: select_point(viewers["map"], 3, 50), (*scan, 3, 50, start[-1]))
    event(lambda: slide(viewers["map"], data.ndim - 1, 9), (*scan, 3, 50, 9))
    if stacked:
        event(lambda: slide(viewers["map"], 0, 2), (2, 3, 50, 9))
        scan = (2,)
    event(lambda: select_point(viewers["spectrogram"], 5, 40), (*scan, 3, 40, 5))
    # the value is that of the component the map shows
    [layer] = [layer for layer in viewers["map"].state.layers if layer.layer is data]
    layer.attribute = data.id[f"{data.main_components[0].label} DN / s"]
    settle(qtbot, window)
    pixel = (*scan, 3, 40, 5)
    assert rows(window)[0][5] == f"{data[layer.attribute, pixel]:.6g}" != read_at(data, names, pixel, "")[5]
    # Clear point leaves the time sync only
    menu_action(viewers["map"], "Clear point").trigger()
    settle(qtbot, window)
    assert rows(window) == [unpointed(data, leads(3)), no_match]


def test_an_arithmetic_attribute_reads_as_one_number(bare_app, qtbot, scans):
    # glue's Arithmetic attributes dialog makes such links
    data = scans[0]
    viewers = quicklook(bare_app, [data])
    window, pixel = point_window(bare_app), (3, 30, expected_start(data)[-1])
    twice = ComponentID("twice", parent=data)
    data.add_component_link(ParsedComponentLink(twice, ParsedCommand("{x} * 2", {"x": data.main_components[0]})))
    viewers["map"].state.layers[0].attribute = twice
    select_point(viewers["map"], *pixel[:2])
    settle(qtbot, window)
    value = f"{2 * data[data.main_components[0], pixel]:.6g}"
    assert rows(window)[0][5] == value
    assert viewers["map"].toolbar.tools["solar:cursor_readout"].describe(*pixel[:2]).startswith(f"{value} | ")


def test_the_point_window_places_the_point_on_each_slit_jaw_image(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    sjis = [sji, image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")))]
    viewers = quicklook(bare_app, [raster, *sjis])
    window = point_window(bare_app)
    shows = [(raster, viewers["map"]), *zip(sjis, viewers["sji"])]
    settle(qtbot, window)
    assert window.parentWidget().height() >= window.parentWidget().sizeHint().height()  # as tall as its rows

    def sync(viewer):
        """The time sync as the viewer's Frame time readout gives it."""
        return readout(viewer).split(" · ")[-2]  # before the exposure

    def expected(exposure, slit):
        wavelength = viewers["map"].state.slices[2]
        found = [read_at(raster, ("exposure", "slit", "λ"), (exposure, slit, wavelength), sync(viewers["map"]))]
        for data, viewer in shows[1:]:
            frame = viewer.state.slices[0]
            x, y = raster_point_on_sji(raster, data, exposure, slit, frame)
            found.append(read_at(data, ("frame", "y", "x"), (frame, round(y), round(x)), sync(viewer)))
        return found

    # exposure 23 has a frame of SJI 1400 near it but not of SJI 2796, which keeps its own (NO MATCH)
    select_point(viewers["map"], 23, 10)
    settle(qtbot, window)
    assert [sync(viewer) for viewer in viewers["sji"]][1].startswith("NO MATCH")
    assert rows(window) == expected(23, 10)
    # a slit-jaw frame moved by hand, and a wavelength step
    slide(viewers["sji"][1], 0, 5)
    slide(viewers["map"], 2, 7)
    settle(qtbot, window)
    assert rows(window) == expected(23, 10)
    # off a slit-jaw image, as the Frame time readout says

    def off_the_image(self, viewer, point_on=Coordinator.point_on):
        return (-5.0, 3.0) if viewer is viewers["sji"][1] else point_on(self, viewer)

    monkeypatch.setattr(Coordinator, "point_on", off_the_image)
    slide(viewers["sji"][1], 0, 6)
    settle(qtbot, window)
    off = [sjis[1].label, "outside SJI FOV", "", "", "", "", sync(viewers["sji"][1])]
    assert "outside SJI FOV" in readout(viewers["sji"][1])
    assert rows(window)[1:] == [expected(23, 10)[1], off]
    monkeypatch.undo()
    # a click on a slit-jaw image moves the point to the raster pixel there
    (x, y), (exposure, slit) = clicked(viewers["sji"][0], raster, 23, 30)
    select_point(viewers["sji"][0], x, y)
    settle(qtbot, window)
    assert rows(window) == expected(exposure, slit)
    menu_action(viewers["map"], "Clear point").trigger()
    settle(qtbot, window)
    assert rows(window) == [unpointed(data, sync(viewer)) for data, viewer in shows]
    # a closed panel's dataset leaves the window
    viewers["sji"][1].close(warn=False)
    settle(qtbot, window)
    assert rows(window) == [unpointed(data, sync(viewer)) for data, viewer in shows[:2]]


def test_a_scan_with_no_data_has_no_point_on_a_slit_jaw_image(bare_app, qtbot, irispy_test_files):
    """
    irispy's data_gap files of 3860258481: r00066 has no data, its pointing NaN, and r00067 one
    exposure, at step 2; with a slit-jaw image as of the same observation.
    """
    from irispy.data.test import ROOTDIR

    [stack] = raster_data(sorted((ROOTDIR / "data_gap").glob("*_3860258481_*")), ["Si IV 1403"], stack=True)
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    sji.meta.update(OBSID=stack.meta["OBSID"], STARTOBS=stack.meta["STARTOBS"])
    viewers = quicklook(bare_app, [stack, sji])
    window, coord, [sji_viewer] = point_window(bare_app), coordinator(bare_app.data_collection), viewers["sji"]
    settle(qtbot, window)
    assert coord.point.slices[0].start == 0  # scan 0, r00066
    assert coord.point_on(sji_viewer) is None
    assert "outside SJI FOV" not in readout(sji_viewer)
    assert rows(window)[1][:6] == [sji.label, "", "", "", "", ""]
    # r00067's exposure is placed, off this image of another place
    slide(viewers["map"], 0, 1)
    select_point(viewers["map"], 2, 50)
    settle(qtbot, window)
    assert np.isfinite(coord.point_on(sji_viewer)).all()
    assert rows(window)[1][1] == "outside SJI FOV"


def test_a_raster_file_with_no_data_opens_alone_in_a_quicklook(bare_app):
    """irispy's data_gap r00066, whose longitude, glue's first Profile x axis, is NaN."""
    from irispy.data.test import ROOTDIR

    installed = ProfileViewerState._reset_x_limits is glue_solar.glue_patches._reset_x_limits
    assert installed == glue_solar.glue_patches.needs_profile_nan_limits_workaround()  # probes glue's own method
    assert not glue_solar.glue_patches.needs_profile_nan_limits_workaround(glue_solar.glue_patches._reset_x_limits)
    [scan] = raster_data(list((ROOTDIR / "data_gap").glob("*_r00066_*")), ["Si IV 1403"])
    state = quicklook(bare_app, [scan])["spectrum"].state
    assert state.x_att is scan.world_component_ids[-1]  # wavelength
    assert np.isfinite([state.x_min, state.x_max]).all()


def test_each_quicklook_has_its_own_point_window(bare_app, qtbot, monkeypatch, scans):
    scan, stack = scans
    refreshed = []
    cls = glue_solar.quicklook._PointWindow
    monkeypatch.setattr(cls, "refresh", lambda self, refresh=cls.refresh: refreshed.append(self) or refresh(self))
    first = quicklook(bare_app, [scan])
    quicklook(bare_app, [stack])
    tabs = (bare_app.tab_count - 2, bare_app.tab_count - 1)
    windows = [point_window(bare_app, tab) for tab in tabs]
    settle(qtbot, *windows)
    before = rows(windows[0])

    def refreshes(action):
        refreshed.clear()
        action()
        settle(qtbot, *windows)
        return refreshed

    # each move refreshes the shown tab's window once, and a hidden one not at all
    second = bare_app.viewers[-1]
    assert refreshes(lambda: select_point(second[0], 2, 30)) == [windows[1]]
    assert refreshes(lambda: slide(second[0], 3, 9)) == [windows[1]]
    assert refreshes(lambda: menu_action(second[0], "Clear point").trigger()) == [windows[1]]
    assert rows(windows[0]) == before
    # shown again, a window follows its own point
    assert refreshes(lambda: bare_app.tab_widget.setCurrentIndex(tabs[0])) == [windows[0]]
    assert refreshes(lambda: select_point(first["map"], 6, 20)) == [windows[0]]
    assert rows(windows[0])[0][1] == f"step 6, slit 20, λ {first['map'].state.slices[2]}"
    # closing its tab removes it, and it stops listening
    closed = windows.pop()
    with qtbot.waitSignal(closed.destroyed):
        bare_app.close_tab(tabs[1], warn=False)
    assert not [f for f in coordinator(bare_app.data_collection)._listeners if getattr(f, "__self__", 0) is closed]
    assert refreshes(lambda: select_point(first["map"], 7, 20)) == [windows[0]]


def test_the_keys_act_after_a_click_in_the_point_window(bare_app, qtbot, scans):
    # they did nothing, while the panel clicked before kept its toolbar and blue frame
    viewers = quicklook(bare_app, [scans[1]])
    raster_map, window = viewers["map"], point_window(bare_app)
    settle(qtbot, window)
    press(raster_map, Qt.Key_F)
    assert raster_map.state.slices[0] == 1
    area = window.parent().mdiArea()

    def click():
        area.setActiveSubWindow(window.parent())
        cell = window.visualItemRect(window.item(0, 1)).center()
        QTest.mouseClick(window.viewport(), Qt.LeftButton, Qt.NoModifier, cell)

    click()
    QTest.keyClick(window, Qt.Key_F)
    assert raster_map.state.slices[0] == 2
    assert area.activeSubWindow() is raster_map.parent()
    click()
    QTest.keyClick(window, Qt.Key_F, Qt.ControlModifier)  # Qt's own, as the one that copies a cell
    assert raster_map.state.slices[0] == 2
    assert area.activeSubWindow() is window.parent()


@pytest.mark.parametrize("first", [0, 1], ids=["raster", "slit-jaw"])
def test_the_point_window_drops_a_removed_dataset_s_row(bare_app, qtbot, irispy_test_files, first):
    # the raster's removal empties the point, and the slit-jaw image's row with it
    datasets = sit_and_stare(irispy_test_files)
    quicklook(bare_app, datasets)
    window = point_window(bare_app)
    settle(qtbot, window)
    assert [row[0] for row in rows(window)] == [data.label for data in datasets]
    removed, left = datasets[first], datasets[1 - first]
    bare_app.data_collection.remove(removed)
    settle(qtbot, window)
    [row] = rows(window)
    assert row[0] == left.label
    assert (row[1] == "") == (first == 0)


def test_a_point_window_closed_alone_stops_listening(bare_app, qtbot, scans):
    viewers = quicklook(bare_app, [scans[0]])
    window = point_window(bare_app)
    settle(qtbot, window)
    with qtbot.waitSignal(window.destroyed):
        window.parentWidget().close()
    # its panels' next click and slider step reach no deleted window
    select_point(viewers["map"], 3, 40)
    slide(viewers["spectrogram"], 0, 5)
    qtbot.wait(20)
    assert not [f for f in coordinator(bare_app.data_collection)._listeners if getattr(f, "__self__", 0) is window]


# Several windows of one raster file in one quicklook

THREE = ["C II 1336", "Si IV 1403", "Mg II k 2796"]


def windows_of(irispy_test_files, kind):
    """C II 1336, Si IV 1403 and Mg II k 2796 of the bundled sit-and-stare, or of 3860258481's scan 0 or stack."""
    if kind == "sit-and-stare":
        return raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], THREE)
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    return raster_data(files[:1] if kind == "scan" else files, THREE, stack=kind == "stack")


def with_windows(qtbot, viewers, *names):
    """A quicklook's ``viewers`` once its other windows ``names``, or every one, are ticked in its Panels list."""
    [panels] = viewers["map"].parent().mdiArea().findChildren(glue_solar.quicklook._Panels)
    root = panels.invisibleRootItem()
    for item in [root.child(i) for i in range(root.childCount())]:
        if item.childCount() and item.text(0) in (names or [item.text(0)]):
            item.setCheckState(0, Qt.Checked)
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    return viewers


def skip_without_a_font(app):
    """
    Skip where Qt has no font, as its offscreen platform on Windows: a character then measures a square of the font's
    size, twice a letter's width, and glue's side panel and the Point window's readouts leave too little room.
    """
    if not QFontInfo(app.font()).family():
        pytest.skip("Qt has no font here, and measures text too wide for the window")


def test_a_quicklook_fits_a_laptop_s_window_and_its_images_their_panels(bare_app, qtbot, irispy_test_files):
    # rows 1200 pixels wide put the wavelength panel, the spectrum and the Panels list partly out of sight, and an
    # image filled a sixth of its panel, whose hidden axes kept their margins
    skip_without_a_font(bare_app)
    raster, sji = sit_and_stare(irispy_test_files)
    bare_app.resize(1440, 900)
    bare_app.show()
    viewers = quicklook(bare_app, [raster, sji, *slit_jaws(irispy_test_files)])
    settle(qtbot, point_window(bare_app))
    tab, images = bare_app.tab(), viewers["sji"]
    assert (tab.horizontalScrollBar().maximum(), tab.verticalScrollBar().maximum()) == (0, 0)
    for viewer in (viewers["map"], viewers["spectrogram"], viewers["wavelength"], *images):
        assert viewer.axes.get_position().bounds == pytest.approx((0, 0, 1, 1))
    height, spectrum = images[0].viewer_size[1], viewers["spectrum"].viewer_size[0]
    assert all(viewer.viewer_size[0] < height for viewer in images)
    assert spectrum >= tab.viewport().width() // 3
    tick(panels_list(bare_app), "SJI 2796", on=False)
    qtbot.waitUntil(lambda: not panels_list(bare_app)._timer.isActive())
    images = [viewer for viewer in images if not viewer.parent().isHidden()]
    tick(panels_list(bare_app), "SJI 1400", on=False)
    qtbot.waitUntil(lambda: not panels_list(bare_app)._timer.isActive())
    # the axes shown and hidden again, and a panel resized, show what the panel opened at again
    viewer, state = images[0], images[0].state

    def limits():
        return state.x_min, state.x_max, state.y_min, state.y_max

    opened = limits()
    viewer.toolbar.actions["solar:hide_axes"].trigger()
    assert limits() != opened
    viewer.toolbar.actions["solar:hide_axes"].trigger()
    assert limits() == pytest.approx(opened)
    # the Point window's rows, no taller than their text needs
    window = point_window(bare_app)
    assert window.rowHeight(0) < 2 * window.fontMetrics().height()


def test_slit_jaw_panels_stay_square_without_a_spectrum(bare_app, qtbot, irispy_test_files):
    # they took the tab's whole width once it was turned off, or on slit-jaw images alone
    raster, sji = sit_and_stare(irispy_test_files)
    bare_app.resize(1440, 900)
    bare_app.show()
    viewers = quicklook(bare_app, [raster, sji])
    settle(qtbot, point_window(bare_app))
    [panel], spectrum = viewers["sji"], viewers["spectrum"]
    size = panel.viewer_size
    tick(panels_list(bare_app), spectrum.state.title, on=False)
    qtbot.waitUntil(lambda: spectrum.parent().isHidden() and not panels_list(bare_app)._timer.isActive())
    assert panel.viewer_size == size
    [alone] = quicklook(bare_app, [sji])["sji"]
    for viewer in (panel, alone):
        canvas = viewer.figure.canvas
        assert canvas.width() == pytest.approx(canvas.height(), abs=2)


def test_slit_jaw_images_alone_show_the_whole_of_their_frames(bare_app, irispy_test_files):
    # panels far narrower than tall cut their sides
    jaws = [slit_jaws(irispy_test_files)[0] for _ in range(6)]
    for channel, jaw in enumerate(jaws):
        jaw.meta["TDESC1"] = f"SJI_{channel}"
    bare_app.resize(1440, 900)
    bare_app.show()
    for viewer in quicklook(bare_app, jaws)["sji"]:
        state, (rows, columns) = viewer.state, viewer.state.reference_data.shape[1:]
        assert max(state.x_min, state.y_min) <= -0.49
        assert min(state.x_max - columns, state.y_max - rows) >= -0.51


def test_the_wheel_over_a_panel_scrolls_a_quicklook_s_tab(bare_app, qtbot, irispy_test_files):
    # the panels cover the tab, and macOS shows a scroll bar only as something scrolls: the lower rows were out of reach
    raster, sji = sit_and_stare(irispy_test_files)
    bare_app.data_collection.extend([raster, sji])
    bare_app.resize(1440, 900)
    bare_app.show()

    def wheel(widget, delta, phase=Qt.NoScrollPhase):
        """A mouse's step over ``widget``, or a trackpad's, up its parents until one takes it, as Qt sends a real one."""
        pixels = QPoint(0, 0 if phase == Qt.NoScrollPhase else delta)
        taken = False
        while widget is not None and not taken:
            at = QPointF(widget.rect().center())
            event = QWheelEvent(at, at, pixels, QPoint(0, delta), Qt.NoButton, Qt.NoModifier, phase, False)
            taken = QtWidgets.QApplication.sendEvent(widget, event) and event.isAccepted()  # by none that is disabled
            widget = widget.parentWidget()

    plain = bare_app.new_data_viewer(ImageViewer, data=raster)
    plain.viewer_size = (600, 2000)
    bar = bare_app.tab().verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    bar.setValue(0)
    wheel(plain.figure.canvas, -120)
    assert bar.value() == 0  # glue-qt's own choice, in a tab without a quicklook
    viewers = quicklook(bare_app, [raster, sji])
    panel = viewers["map"]
    menu_action(panel, "Light curves at the point").trigger()
    curves, bar = bare_app.viewers[-1][-1], bare_app.tab().verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    canvases = [viewer.figure.canvas for viewer in (panel, viewers["spectrum"], curves)]
    for widget in (*canvases, panel.toolbar, shared_toolbar(panel).readout, panel.statusBar(), panel.parent()):
        bar.setValue(0)
        wheel(widget, -120)
        assert bar.value() > 0
        bar.setValue(0)
        for phase, delta in ((Qt.ScrollBegin, 0), (Qt.ScrollUpdate, -30), (Qt.ScrollMomentum, -10), (Qt.ScrollEnd, 0)):
            wheel(widget, delta, phase)
        assert bar.value() > 0


def test_results_open_in_rows_of_their_own_below_the_panels(bare_app, qtbot, irispy_test_files):
    # each opened over the panels, a line map over the spectrum
    raster, sji = sit_and_stare(irispy_test_files)
    bare_app.resize(1440, 900)
    bare_app.show()
    viewers = quicklook(bare_app, [raster, sji])
    settle(qtbot, point_window(bare_app))
    raster_map, tab, collection = viewers["map"], bare_app.tab(), bare_app.data_collection
    panels = [viewer.parent() for viewer in glue_solar.quicklook._viewers(viewers)]
    bar = tab.verticalScrollBar()

    def opened(action):
        """The windows of the results ``action`` opens, laid out below the panels, apart, and the last scrolled to."""
        before = list(bare_app.viewers[-1])
        action()
        made = [viewer.parent() for viewer in bare_app.viewers[-1] if viewer not in before]
        shown = [sub for sub in tab.subWindowList() if not sub.isHidden()]
        assert not any(a.geometry().intersects(b.geometry()) for a, b in itertools.combinations(shown, 2))
        assert min(sub.y() for sub in made) > max(sub.y() for sub in panels)
        assert 0 <= made[-1].y() < made[-1].geometry().bottom() <= tab.viewport().height()
        return made

    [row] = opened(menu_action(raster_map, "Row at the point").trigger)
    [curves] = opened(menu_action(raster_map, "Light curves at the point").trigger)
    collection.append(moments := line_moments(raster, 1402.77))
    maps = opened(lambda: analysis.view(collection, moments))
    assert [sub.y() for sub in (row, *maps)] == [row.y()] * 3  # intensity and velocity beside the row
    # the curves below them, whose legend and times ran over them in a third of the width
    assert (curves.x(), curves.y() - row.y()) == (0, row.height())
    assert 0 <= curves.width() - sum(sub.width() for sub in (row, *maps)) < 3  # thirds, of whole pixels
    assert not any(sub.widget().state.show_axes for sub in maps)  # as the panels' are hidden
    [north] = opened(lambda: north_up_iris(sji, collection))
    assert (north.x() > 0, north.y()) == (True, row.y())
    # a path's diagram, whose axes are read, and its table of slopes
    raster_map.toolbar.active_tool = "solar:path"
    [diagram] = opened(lambda: raster_map.toolbar.tools["solar:path"]._extract([5, 60], [10, 30]))
    assert diagram.widget().state.show_axes
    assert diagram.windowTitle() == diagram.widget().state.reference_data.label  # not "2D Image", as every diagram
    assert (diagram.x(), diagram.y() - row.y()) == (0, row.height())  # the fifth
    # a tab scrolled down to its results is not shifted as a panel turned off lays it out again
    at = bar.value()
    assert at > 0
    tick(panels_list(bare_app), "SJI 1400", on=False)
    qtbot.waitUntil(lambda: not panels_list(bare_app)._timer.isActive())
    assert (bar.minimum(), raster_map.parent().y()) == (0, -bar.value())
    # the two maps of an analysis stay beside each other where the row has room for one
    [again], [column] = [opened(menu_action(raster_map, f"{cut} at the point").trigger) for cut in ("Row", "Column")]
    collection.append(others := line_moments(raster, 1402.77))
    intensity, velocity = opened(lambda: analysis.view(collection, others))
    assert (intensity.x(), velocity.x(), velocity.y()) == (0, intensity.width(), intensity.y())
    assert intensity.y() > column.y() == diagram.y()
    for sub in (again, column, intensity, velocity):
        sub.widget().close(warn=False)
    # one closed leaves its place to the next
    x = maps[0].x()
    row.widget().close(warn=False)
    qtbot.waitUntil(lambda: maps[0].x() != x)
    assert (maps[0].x(), maps[0].y()) == (0, maps[1].y())
    # nothing is laid out while a panel's frames are saved, grayed meanwhile, as a resize would end the save
    raster_map.parent().setEnabled(False)
    maps[0].widget().close(warn=False)
    qtbot.wait(20)
    assert maps[1].x() > 0
    raster_map.parent().setEnabled(True)
    qtbot.waitUntil(lambda: maps[1].x() == 0)
    # a tab without a quicklook keeps them where glue puts them
    bare_app.new_tab()
    analysis.view(collection, moments)
    assert not glue_solar.quicklook._results(bare_app.current_tab)


def test_an_analysis_opens_its_maps_in_the_tab_it_was_started_from(bare_app, qtbot, scans):
    # in the tab shown as it ended, below another observation's panels
    bare_app.show()
    _, viewers = [quicklook(bare_app, [data]) for data in scans]
    collection, tabs = bare_app.data_collection, bare_app.tab_widget
    theirs, mine = collection.subset_groups
    started, shown = tabs.widget(tabs.count() - 2), tabs.currentWidget()
    results = glue_solar.quicklook._results

    def run():
        tabs.setCurrentWidget(started)
        analysis.start(collection, "Computing…", "Could not", line_moments, scans[0], 1334.53, view=True)
        tabs.setCurrentWidget(shown)  # its result waits for the event loop

    run()
    viewers["map"].toolbar.active_tool = "select:rectangle"
    qtbot.waitUntil(lambda: not _RUNNING and not RUNNING)
    assert [viewer.state.layers[0].attribute.label for viewer in results(started)] == ["intensity", "velocity"]
    assert results(shown) == []
    # the tab shown is left as it was, its tool on, and the maps have the point of their own tab
    assert (tabs.currentWidget(), bare_app.session.edit_subset_mode.edit_subset) == (shown, [mine])
    assert viewers["map"].toolbar.active_tool.tool_id == "select:rectangle"
    for viewer in results(started):
        assert {layer.layer.group for layer in viewer.state.layers if getattr(layer.layer, "group", None)} == {theirs}
    run()
    bare_app.close_tab(tabs.indexOf(started), warn=False)
    qtbot.waitUntil(lambda: not _RUNNING and not RUNNING)
    assert len(results(shown)) == 2


def test_a_profile_viewer_opens_below_the_panels(bare_app, qtbot, monkeypatch, irispy_test_files):
    # Tools' lay over the first panel
    raster, sji = sit_and_stare(irispy_test_files)
    viewers, tab = quicklook(bare_app, [raster, sji]), bare_app.current_tab
    tool = viewers["map"].toolbar.tools["profile-viewer"]
    answers = {"glue_qt.viewers.image.profile_viewer_tool.warn": False, "glue_qt.viewers.profile.ProfileViewer.warn": False}
    for name in answers:  # its note, and glue's 'Add large data set?'
        monkeypatch.setattr(name, lambda *args, name=name, **kwargs: answers[name])
    for name in answers:  # canceled at the one, then at the other
        tool.activate()
        assert not glue_solar.quicklook._results(tab)
        answers[name] = True
    tool.activate()
    profile = bare_app.viewers[-1][-1]
    assert (type(profile), profile.state.reference_data) == (ProfileViewer, raster)
    assert glue_solar.quicklook._results(tab) == [profile]
    assert profile.parent().y() > max(viewer.parent().y() for viewer in glue_solar.quicklook._viewers(viewers))
    # another Image viewer's is left where glue puts it
    bare_app.new_tab()
    image(bare_app, raster, 0, 1).toolbar.tools["profile-viewer"].activate()
    assert not glue_solar.quicklook._results(bare_app.current_tab)


def test_a_spectrum_fills_the_tab_while_its_options_need_the_room(bare_app, qtbot, irispy_test_files):
    # they left its plot 10 pixels beside four slit-jaw images, and the fit's report one line on a laptop
    raster, sji = sit_and_stare(irispy_test_files)
    bare_app.resize(1280, 748)
    bare_app.show()
    viewers = quicklook(bare_app, [raster, sji])
    settle(qtbot, point_window(bare_app))
    spectrum, tab = viewers["spectrum"], bare_app.current_tab
    window, tools = spectrum.parent(), spectrum.toolbar.tools["profile-analysis"]._profile_tools
    canvas, report = spectrum.figure.canvas, tools.ui.text_log
    options, turn_to = spectrum.toolbar.actions["profile-analysis"].trigger, tools.ui.tabs.setCurrentIndex

    def places():
        return {sub: (sub.geometry(), sub.isMaximized()) for sub in tab.subWindowList() if not sub.isHidden()}

    def report_in_sight():
        return report.viewport().height() > 12 * report.fontMetrics().lineSpacing()

    # put back by its title bar, not over the others at the size Qt gives it the first time
    options()
    turn_to(1)
    qtbot.waitUntil(report_in_sight)
    window.showNormal()
    settle(qtbot, point_window(bare_app))
    assert not any(sub.geometry().intersects(window.geometry()) for sub in places() if sub is not window)
    options()
    turn_to(0)
    # low, for the report: on the Fit tab alone, as Navigate moves the maps beside it
    viewers["map"].move(30, 0)  # by the user
    before = places()
    options()
    assert (tools.isVisible(), places()) == (True, before)
    turn_to(1)
    assert window.isMaximized()
    qtbot.waitUntil(report_in_sight)
    turn_to(0)
    assert places() == before
    # narrow, for the plot: on every tab
    spectrum.viewer_size = 310, window.height()
    before = places()
    options()
    assert places() == before
    options()
    assert window.isMaximized()
    qtbot.waitUntil(lambda: canvas.width() > window.width() - tools.width() - 20)  # all they leave, in any font
    options()
    assert places() == before
    # put back by its title bar meanwhile, it stays so, as one the user maximized does
    options()
    window.showNormal()
    options()
    assert (window.isMaximized(), tools.isVisible()) == (False, False)
    window.showMaximized()
    options()
    options()
    assert window.isMaximized()
    window.showNormal()
    # a result opened meanwhile, as the maps of 'Fit every spectrum', has every panel in its place, and none enlarged
    options()
    menu_action(viewers["map"], "Row at the point").trigger()
    after = places()
    assert not any(maximized for _, maximized in after.values())
    pairs = itertools.combinations([place for place, _ in after.values()], 2)
    assert not any(one.intersects(other) for one, other in pairs)
    window.showMaximized()  # by the user, not to come back to its place before that result
    options()
    assert window.isMaximized()
    window.showNormal()
    # in a tab scrolled, as to that result, it lies at the top, and both come back where they were
    scroll = tab.verticalScrollBar()
    scroll.setValue(60)
    before = places()
    turn_to(1)
    options()
    assert (window.isMaximized(), window.y()) == (True, 0)
    options()
    assert (places(), scroll.value()) == (before, 60)
    # nor is the next panel maximized once it closes
    options()
    assert window.isMaximized()
    spectrum.close(warn=False)
    assert not any(maximized for _, maximized in places().values())


def test_a_result_moved_to_another_tab_closes_after_its_first_tab(bare_app, qtbot, irispy_test_files):
    # its close then stopped at the tab deleted, and each result closed left a timer in its tab
    raster, sji = sit_and_stare(irispy_test_files)
    viewers, tab, collection = quicklook(bare_app, [raster, sji]), bare_app.current_tab, bare_app.data_collection
    collection.append(moments := line_moments(raster, 1402.77))

    def timers():
        return len(tab.findChildren(QTimer, options=Qt.FindDirectChildrenOnly))

    before = timers()
    for _ in range(3):
        analysis.view(collection, moments).close(warn=False)
    qtbot.waitUntil(lambda: timers() == before)
    moved = analysis.view(collection, moments)
    bare_app.new_tab()
    bare_app.move_viewer_to_tab(moved, bare_app.tab_count - 1)
    with qtbot.waitSignal(tab.destroyed):
        bare_app.close_tab(bare_app.tab_widget.indexOf(tab), warn=False)
    assert viewers["map"]._closed
    moved.close(warn=False)
    assert moved._closed


def test_a_stacks_line_maps_open_at_the_scan_shown(bare_app, scans):
    # at the first, a click on them took the quicklook back to it
    _, stack = scans
    viewers = quicklook(bare_app, [stack])
    viewers["map"].state.slices = (2, *viewers["map"].state.slices[1:])
    menu_action(viewers["map"], "Column at the point").trigger()
    before = list(bare_app.viewers[-1])
    bare_app.data_collection.append(moments := line_moments(stack, 1334.53))
    analysis.view(bare_app.data_collection, moments)
    maps = [viewer for viewer in bare_app.viewers[-1] if viewer not in before]
    assert [viewer.state.slices for viewer in maps] == [(2, 0, 0)] * 2
    # the column at the point, a step wide, was a band of its color over the velocities
    assert [[layer.layer.label for layer in viewer.state.layers[1:]] for viewer in maps] == [["Point"]] * 2


def test_a_stacks_line_maps_of_another_window_open_at_the_scan_shown(bare_app, irispy_test_files):
    # at the first, as no panel has that window's scan slider, and a click on them took the quicklook back to it
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    main, other = raster_data(files, ["C II 1336", "Si IV 1403"], stack=True)
    bare_app.data_collection.extend([main, other])
    viewers = quicklook(bare_app, [main])
    viewers["map"].state.slices = (2, *viewers["map"].state.slices[1:])
    before = list(bare_app.viewers[-1])
    bare_app.data_collection.append(moments := line_moments(other, 1402.77))
    analysis.view(bare_app.data_collection, moments)
    maps = [viewer for viewer in bare_app.viewers[-1] if viewer not in before]
    assert [viewer.state.slices for viewer in maps] == [(2, 0, 0)] * 2


def test_the_maps_of_an_analysis_of_a_stack_change_scan_together(bare_app, qtbot, monkeypatch, tmp_path, scans):
    from matplotlib import rcParams

    # each kept to its own scan slider, so the velocity beside an intensity was of another scan
    _, stack = scans
    panels, collection = quicklook(bare_app, [stack]), bare_app.data_collection

    def opened(names):
        before = list(bare_app.viewers[-1])
        collection.append(moments := line_moments(stack, 1334.53))
        analysis.view(collection, moments, names=names)
        return [viewer for viewer in bare_app.viewers[-1] if viewer not in before]

    def shown(viewers):
        return [viewer.state.slices[0] for viewer in viewers]

    def slider(viewer):
        return viewer.options_widget().slice_helper._sliders[0]

    maps, others = opened(["intensity", "velocity", "stddev"]), opened(None)  # and a second run's, of the same data
    slide(others[0], 0, 1)
    assert (shown(maps), shown(others)) == ([0, 0, 0], [1, 1])
    maps[1].state.layers[0].attribute = maps[1].state.reference_data.id["centroid"]
    for viewer, scan in zip(maps, (2, 1, 2), strict=True):  # whichever is moved
        slide(viewer, 0, scan)
        assert shown(maps) == [scan] * 3
    assert (shown(others), panels["map"].state.slices[0]) == ([1, 1], 0)  # not the raster
    slide(panels["map"], 0, 1)
    qtbot.wait(20)
    assert shown(maps) == [2, 2, 2]  # nor they it
    # one played, then another played in its place, which would move them twice as fast
    for viewer in maps[:2]:
        slider(viewer).button_forw.click()
    assert [slider(viewer)._play_timer.isActive() for viewer in maps] == [False, True, False]
    seen = play(qtbot, maps[2], "button_forw", 4)
    assert (seen[:4], len(set(shown(maps)))) == ([0, 1, 2, 0], 1)
    # Space on one, or saving its frames, stops the other that plays
    slider(maps[1]).button_forw.click()
    press(maps[0], Qt.Key_Space)
    assert not any(slider(viewer)._play_timer.isActive() for viewer in maps)
    slider(maps[1]).button_forw.click()
    type_in_dialog(monkeypatch, "0 2")
    monkeypatch.setitem(rcParams, "savefig.directory", str(tmp_path))
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / "map.png"), ""))
    save = maps[0].toolbar.widgetForAction(maps[0].toolbar.actions["save"]).menu()
    next(entry for entry in save.actions() if entry.text() == "Save frames or movie…").trigger()
    assert not slider(maps[1])._play_timer.isActive()
    qtbot.waitUntil(saved)
    assert len(list(tmp_path.glob("map_*.png"))) == 3
    # one opened by hand compares two scans, and one that shows the scans along x or is closed is left alone
    own = image(bare_app, maps[0].state.reference_data, 1, 2)
    maps[1].state.x_att = maps[1].state.reference_data.pixel_component_ids[0]
    slide(maps[1], 1, 3)
    maps[2].close(warn=False)
    left = shown(maps)[2]
    slide(maps[0], 0, 0)
    slide(maps[0], 0, 1)
    assert (shown(maps)[2], shown([own])) == (left, [0])
    assert maps[0].state.slices[1:] == (0, 0)

    # restored, the second run's too
    bare_app.save_session(str(tmp_path / "maps.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "maps.glu")
    second = restored.data_collection[-1]
    others = [viewer for viewer in restored.viewers[-1] if viewer.state.reference_data is second]
    assert shown(others) == [1, 1]
    slide(others[1], 0, 2)
    assert shown(others) == [2, 2]


def test_a_step_of_a_stacks_line_map_leaves_the_slit_jaw_image_leading_the_time(bare_app, qtbot, scans):
    # its slider gave the lead back to the raster, at whose time the slit-jaw image then was again
    _, stack = scans
    times = stack[stack.id["Time"]][:, 2, 0, 0]
    viewers = quicklook(bare_app, [stack, slit_jaw(times, stack)])
    collection, [sji_viewer] = bare_app.data_collection, viewers["sji"]
    collection.append(moments := line_moments(stack, 1334.53))
    velocity = analysis.view(collection, moments)
    for viewer, button in ((sji_viewer, "button_last"), (velocity, "button_next")):
        getattr(viewer.options_widget().slice_helper._sliders[0], button).click()
        qtbot.waitUntil(lambda: not coordinator(collection)._timer.isActive())
    assert [viewer.state.slices[0] for viewer in (velocity, sji_viewer)] == [1, 2]
    assert coordinator(collection)._master(describe.observation_key(stack)) is sji_viewer.state.reference_data


def test_other_windows_open_once_ticked_below_rows_that_keep_the_strip_in_sight(bare_app, qtbot, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    bare_app.resize(1800, 1000)  # where rows 400 pixels tall would push the strip out of sight
    bare_app.show()
    viewers = quicklook(bare_app, [c2, si4, mg, sji], window=THREE)
    panels, tab = panels_list(bare_app), bare_app.tab()
    # the other windows unticked and not made, and the rows shrunk to keep the Point window and the list in sight
    assert viewers["windows"] == []
    assert entries(panels)[-2:] == [
        ("C II 1336", False, [("C II 1336 λ–time", False), ("C II 1336 spectrum", False)]),
        ("Si IV 1403", False, [("Si IV 1403 λ–time", False), ("Si IV 1403 spectrum", False)]),
    ]
    strip = (panels.parent(), point_window(bare_app).parent())
    assert tab.verticalScrollBar().maximum() == 0
    assert all(sub.geometry().bottom() < tab.viewport().height() for sub in strip)
    assert viewers["map"].viewer_size[1] < 400
    # a box ticked makes its window's panels at the point, those unticked turned off, and they follow the point
    select_point(viewers["map"], 78, 10)
    qtbot.wait(20)
    count = len(bare_app.viewers[-1])
    tick(panels, "C II 1336 λ–time")
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    [made] = viewers["windows"]
    assert (len(bare_app.viewers[-1]), made["spectrum"].parent().isHidden()) == (count + 2, True)
    # shown not active, as glue-qt shows a viewer not in focus, and the active panel as it was
    assert (made["wavelength"].toolbar.isEnabled(), tab.activeSubWindow().widget().toolbar.isEnabled()) == (False, True)
    assert sliders(bare_app, viewers)["point"] == (mg.label, (78, 10, None))
    assert sliders(bare_app, viewers)["wavelength1"] == (None, 10, None)
    assert drawn(made["wavelength"], "point") == ("y", [78])
    select_point(viewers["map"], 60, 12)
    tick(panels, "C II 1336 spectrum")
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    qtbot.wait(20)
    assert [viewer.toolbar.isVisible() for viewer in bare_app.viewers[-1]].count(True) == 1  # not the ticked ones' too
    assert sliders(bare_app, viewers)["wavelength1"] == (None, 12, None)
    [line] = [artist.plot_artist for artist in made["spectrum"].layers if artist.state.visible]
    np.testing.assert_array_equal(line.get_ydata(), cube(c2)[60, 12])
    assert len(bare_app.viewers[-1]) == count + 2  # made once
    # the three rows laid out in a window that leaves each 210 pixels keep the strip in sight, where it ran off the
    # lower edge; one that leaves them 190 is scrolled instead
    tall = panels.parent().height()
    for each, expected, on in ((210, 210, False), (190, 250, True)):
        bare_app.resize(1600, bare_app.height() + tall + 3 * each - tab.maximumViewportSize().height())
        assert tab.maximumViewportSize().height() == tall + 3 * each
        tick(panels, "C II 1336 λ–time", on=on)  # laid out again, the window's spectrum in the row either way
        qtbot.waitUntil(lambda: not panels._timer.isActive())
        assert viewers["map"].viewer_size[1] == expected
        assert tab.verticalScrollBar().maximum() == max(3 * expected - 3 * each, 0)
    # a result below them, read more than the strip, gives each row 250 where they would be left 210
    bare_app.resize(1600, bare_app.height() + 4 * 210 - 3 * 190)
    menu_action(viewers["map"], "Row at the point").trigger()
    assert viewers["map"].viewer_size[1] == 250


def test_a_removed_dataset_s_rows_turn_gray_and_the_others_still_tick(bare_app, qtbot, irispy_test_files):
    windows = windows_of(irispy_test_files, "sit-and-stare")
    path = find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000"))
    cutouts = [image_data(path), image_data(path)]
    for cube, channel in zip(cutouts, ("1600", "1700")):  # read as aligned AIA cutouts are
        cube.meta.update(INSTRUME="AIA_3", TDESC1=channel)
    viewers = quicklook(bare_app, [*windows, *cutouts], window=THREE)
    panels = panels_list(bare_app)

    def gray():
        items = panels.findItems("*", Qt.MatchWildcard | Qt.MatchRecursive)
        return [item.text(0) for item in items if item.isDisabled()]

    assert gray() == []
    bare_app.data_collection.remove(windows[0])
    bare_app.data_collection.remove(cutouts[0])
    qtbot.waitUntil(lambda: gray() != [])
    assert gray() == ["C II 1336", "C II 1336 λ–time", "C II 1336 spectrum", "AIA 1600"]
    before = entries(panels)
    tick(panels, "C II 1336")
    qtbot.waitUntil(lambda: entries(panels) == before)
    assert viewers["windows"] == []
    tick(panels, "Si IV 1403", "AIA")  # whose box ticks both cutouts'
    qtbot.waitUntil(lambda: len(viewers["windows"]) == 2)
    assert viewers["windows"][0]["spectrum"].state.reference_data is windows[1]
    assert viewers["windows"][1]["sji"].state.reference_data is cutouts[1]
    assert entries(panels)[-1] == ("AIA", False, [("AIA 1600", False), ("AIA 1700", True)])


def test_the_panels_take_the_room_of_a_removed_dataset_s(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    bare_app.show()
    spectrum = viewers["spectrum"].parent()
    qtbot.waitUntil(lambda: spectrum.x() > 0)  # right of the slit-jaw image
    spectrum.move(30, 40)
    bare_app.data_collection.append(other := Data(x=[1, 2], label="other"))
    bare_app.data_collection.remove(other)  # which has no panel: they stay as placed
    qtbot.wait(50)
    assert (spectrum.x(), spectrum.y()) == (30, 40)
    bare_app.data_collection.remove(sji)
    qtbot.waitUntil(lambda: spectrum.x() == 0)


def test_a_window_ticked_leaves_the_regions_shown_on_the_panels_open(bare_app, qtbot, irispy_test_files):
    c2, _, mg = windows_of(irispy_test_files, "sit-and-stare")
    viewers = quicklook(bare_app, [c2, mg], window=["C II 1336", "Mg II k 2796"])
    draw_region(bare_app, viewers["map"], RectangularROI(80.3, 100.6, 10.3, 19.8))
    point, region = bare_app.data_collection.subset_groups

    def shows(group):  # the titles of the panels with a layer of the group shown
        layers = [(viewer.state.title, layer) for viewer in _viewers(viewers) for layer in viewer.state.layers]
        return [title for title, layer in layers if getattr(layer.layer, "group", None) is group and layer.visible]

    main = shows(region)
    assert len(main) == 4  # the map, the spectrogram, the wavelength panel and the spectrum
    with_windows(qtbot, viewers)
    # the point alone on C II 1336's panels, as on a quicklook's as it opens
    assert shows(region) == main
    assert shows(point) == [*main, "C II 1336 λ–time", "C II 1336 spectrum"]


@pytest.mark.parametrize("kind", ["scan", "sit-and-stare", "stack"])
def test_each_window_of_the_file_joins_the_quicklook(bare_app, qtbot, irispy_test_files, kind):
    rasters = windows_of(irispy_test_files, kind)
    others, mg = rasters[:2], rasters[2]
    viewers = with_windows(qtbot, quicklook(bare_app, rasters, window=THREE))
    collection = bare_app.data_collection
    assert viewers["map"].state.reference_data is mg
    # a spectrum for each other window, and a λ–time or λ–scan panel where it has a time axis, laid out apart
    title = {"scan": None, "sit-and-stare": "λ–time", "stack": "λ–scan"}[kind]
    for data, panels in zip(others, viewers["windows"], strict=True):
        name = data.main_components[0].label
        assert panels["spectrum"].state.title == f"{name} spectrum"
        assert set(panels) == ({"spectrum"} if title is None else {"spectrum", "wavelength"})
        if title is not None:
            state = panels["wavelength"].state
            assert (state.reference_data, state.title) == (data, f"{name} {title}")
            assert (state.x_att, state.y_att) == (data.pixel_component_ids[-1], data.pixel_component_ids[0])
    windows = bare_app.tab(bare_app.tab_count - 1).subWindowList()
    assert len(windows) == 6 + 2 * (1 + (title is not None))  # with the Point window and the Panels list
    assert not any(a.geometry().intersects(b.geometry()) for a, b in itertools.combinations(windows, 2))
    # a map of each window, as a user opens one, and a point at (scan,) step or exposure s, slit y
    maps = [image(bare_app, data, data.ndim - 3, data.ndim - 2) for data in others]
    lead = (2,) * (kind == "stack")
    if lead:
        viewers["map"].state.slices = (*lead, *viewers["map"].state.slices[1:])
    select_point(viewers["map"], 5, 20)
    qtbot.waitUntil(lambda: viewers["spectrogram"].state.slices[mg.ndim - 3] == 5)
    # every window at the same (scan,) step or exposure and slit: its own spectrum there, and a crosshair on its map
    for data, panels in zip(rasters, [*viewers["windows"], viewers]):
        [layer] = [layer for layer in panels["spectrum"].state.layers if layer.visible]
        np.testing.assert_array_equal(layer.profile[1], cube(data)[(*lead, 5, 20)])
    for viewer in [*maps, viewers["map"]]:
        assert viewer.state.slices[: len(lead)] == lead
        assert crosshair(viewer) == (5, 20)
    # a second quicklook of the same windows adds no link
    links = len(collection.external_links)
    quicklook(bare_app, rasters, window=THREE)
    assert len(collection.external_links) == links


def test_what_moves_with_other_windows_of_a_sit_and_stare(bare_app, qtbot, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg], window=THREE))
    c2_panel = viewers["windows"][0]["wavelength"]

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    # a map click moves every λ–time panel to the slit
    assert event(lambda: select_point(viewers["map"], 78, 10)) == {
        "point": (mg.label, (78, 10, None)),
        "spectrogram": (78, None, None),
        "wavelength": (None, 10, None),
        "wavelength1": (None, 10, None),
        "wavelength2": (None, 10, None),
    }
    # the slit slider of another window's panel moves the point
    assert event(lambda: slide(c2_panel, 1, 20)) == {
        "point": (mg.label, (78, 20, None)),
        "wavelength": (None, 20, None),
        "wavelength1": (None, 20, None),
        "wavelength2": (None, 20, None),
    }
    # a click on it moves the point to that window's exposure there, and every window's panels follow
    assert event(lambda: select_point(c2_panel, 3, 50)) == {
        "point": (c2.label, (50, 20, None)),
        "spectrogram": (50, None, None),
    }
    # the shown window's map has its crosshair, every λ–time panel its line, and the Point window reads it there
    assert crosshair(viewers["map"]) == (50, 20)
    for viewer in [viewers["wavelength"], *(panels["wavelength"] for panels in viewers["windows"])]:
        assert drawn(viewer, "point") == ("y", [50])
    window = point_window(bare_app)
    settle(qtbot, window)
    assert rows(window)[0][1].startswith("exposure 50, slit 20, λ ")
    for data, panels in zip([c2, si4, mg], [*viewers["windows"], viewers]):
        [layer] = [layer for layer in panels["spectrum"].state.layers if layer.visible]
        np.testing.assert_array_equal(layer.profile[1], cube(data)[50, 20])
    assert event(lambda: select_point(viewers["map"], 60, 5)) == {
        "point": (mg.label, (60, 5, None)),
        "spectrogram": (60, None, None),
        "wavelength": (None, 5, None),
        "wavelength1": (None, 5, None),
        "wavelength2": (None, 5, None),
    }


def test_what_moves_with_other_windows_of_a_stack(bare_app, qtbot, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "stack")
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg], window=THREE))
    wave = expected_start(mg)[-1]

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    # a map click moves every λ–scan panel to the step and slit
    assert event(lambda: select_point(viewers["map"], 2, 30)) == {
        "point": (mg.label, (0, 2, 30, None)),
        "spectrogram": (0, 2, None, None),
        "wavelength": (None, 2, 30, None),
        "wavelength1": (None, 2, 30, None),
        "wavelength2": (None, 2, 30, None),
    }
    # the map's scan moves the point, whose scan the λ–scan panels show
    assert event(lambda: slide(viewers["map"], 0, 2)) == {
        "point": (mg.label, (2, 2, 30, None)),
        "map": (2, None, None, wave),
        "spectrogram": (2, 2, None, None),
    }
    # the step slider of another window's panel moves the point
    assert event(lambda: slide(viewers["windows"][1]["wavelength"], 1, 5)) == {
        "point": (mg.label, (2, 5, 30, None)),
        "spectrogram": (2, 5, None, None),
        "wavelength": (None, 5, 30, None),
        "wavelength1": (None, 5, 30, None),
        "wavelength2": (None, 5, 30, None),
    }
    # a click on another window's panel moves the point to that window, and the time of every window follows its step
    c2_panel = viewers["windows"][0]["wavelength"]
    assert event(lambda: select_point(c2_panel, 10, 2)) == {"point": (c2.label, (2, 5, 30, None))}
    assert event(lambda: slide(c2_panel, 1, 0)) == {
        "point": (c2.label, (2, 0, 30, None)),
        "spectrogram": (2, 0, None, None),
        "wavelength": (None, 0, 30, None),
        "wavelength1": (None, 0, 30, None),
        "wavelength2": (None, 0, 30, None),
    }
    assert [drawn(viewer, "time") for viewer in (viewers["wavelength"], c2_panel)] == [("y", [2])] * 2


def test_a_stack_of_other_scans_is_not_a_window_of_the_stack(bare_app, irispy_test_files):
    # scans 0 and 1 against 0 and 2: the same first scan, shape and DATE_OBS
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [c2] = raster_data(files[:2], ["C II 1336"], stack=True)
    [si4] = raster_data([files[0], files[2]], ["Si IV 1403"], stack=True)
    assert quicklook(bare_app, [c2, si4], window=THREE[:2])["windows"] == []


@pytest.mark.parametrize("chosen", [True, False])
def test_time_moves_a_point_on_another_window(bare_app, qtbot, monkeypatch, irispy_test_files, chosen):
    c2, _, mg = windows_of(irispy_test_files, "sit-and-stare")
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, mg], window=THREE[::2]))
    c2_panel = viewers["windows"][0]["wavelength"]
    if chosen:
        lead(viewers["map"])
    select_point(c2_panel, 3, 50)
    qtbot.wait(20)
    slit = sliders(bare_app, viewers)["point"][1][1]
    if not chosen:  # the time master is then the shown window again
        c2_panel.close(warn=False)

    def event(action):
        return changes(bare_app, qtbot, viewers, action)

    # F and Go to UTC move the time master's exposure, and the point, on its other window, goes with it
    assert event(lambda: press(viewers["map"], Qt.Key_F)) == {
        "point": (c2.label, (51, slit, None)),
        "spectrogram": (51, None, None),
    }
    type_in_dialog(monkeypatch, utc(mg[mg.id["Time"]][100, 0, 0]))
    assert event(lambda: menu_action(viewers["map"], "Go to UTC…").trigger()) == {
        "point": (c2.label, (100, slit, None)),
        "spectrogram": (100, None, None),
    }


def switch(qtbot, panel):
    """Choose 'Show this window's panels' on a quicklook's spectrum ``panel``; the quicklook's viewers then."""
    tab = panel.parent().mdiArea()
    viewers = tab._solar_quicklook.viewers
    panel.toolbar.actions["solar:main_window"].trigger()
    qtbot.waitUntil(lambda: tab._solar_quicklook.viewers is not viewers)
    qtbot.wait(20)  # glue-qt deletes the viewers closed
    return tab._solar_quicklook.viewers


def colors(app):
    """The stretch and percentile of each Image viewer of the last tab, by title."""
    states = [viewer.state for viewer in app.viewers[-1] if isinstance(viewer, ImageViewer)]
    return {state.title: (state.layers[0].stretch, state.layers[0].percentile) for state in states}


@pytest.mark.parametrize("kind", ["scan", "sit-and-stare", "stack"])
def test_a_switch_gives_the_quicklook_opened_with_that_window_first(
    bare_app, qtbot, monkeypatch, irispy_test_files, kind
):
    c2, si4, mg = windows_of(irispy_test_files, kind)
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg], window=THREE))
    spectra = [viewers["spectrum"], *(panels["spectrum"] for panels in viewers["windows"])]
    assert [panel.toolbar.actions["solar:main_window"].isVisible() for panel in spectra] == [False, True, True]
    [point] = bare_app.session.edit_subset_mode.edit_subset
    select_point(viewers["map"], 5, 20)
    menu_action(viewers["map"], "Row at the point").trigger()  # a viewer the user adds to the tab
    row = viewer_rows(bare_app)[-1]
    lambda_t = viewers["windows"][0].get("wavelength")  # C II 1336's
    if lambda_t is not None:
        lambda_t.state.layers[0].stretch = "linear"
    switched = switch(qtbot, spectra[2])  # Si IV 1403
    # the panels of Si IV 1403 as a quicklook opened with it first, the Row added and the C II stretch kept
    first = bare_app_for(qtbot, monkeypatch)
    expected = quicklook(first, windows_of(irispy_test_files, kind), window=THREE, main="Si IV 1403")
    with_windows(qtbot, expected)  # C II 1336 and Mg II k 2796, as the switch keeps them
    select_point(expected["map"], 5, 20)
    qtbot.wait(20)
    assert viewer_rows(bare_app) == [row, *viewer_rows(first)]
    assert sliders(bare_app, switched) == sliders(first, expected)
    # one Point window, laid out as there but for the Row above it, and only the new panels' lines
    below = point_window(first).parent().geometry().translated(0, switched["map"].viewer_size[1])
    assert point_window(bare_app).parent().geometry() == below
    lines = glue_solar.quicklook._SpectralLines
    assert len(bare_app.tab().findChildren(lines)) == len(first.tab().findChildren(lines))
    if lambda_t is not None:
        assert colors(bare_app) == {**colors(first), lambda_t.state.title: ("linear", 99.5)}
    else:
        assert colors(bare_app) == colors(first)
    # one point, its group, offered now on Mg II k 2796 and C II 1336; the Row follows it at the old map's band
    assert [group.label for group in bare_app.data_collection.subset_groups].count("Point") == 1
    assert bare_app.session.edit_subset_mode.edit_subset == [point]
    spectra = [switched["spectrum"], *(panels["spectrum"] for panels in switched["windows"])]
    assert [panel.toolbar.actions["solar:main_window"].isVisible() for panel in spectra] == [False, True, True]
    [cut] = [group for group in bare_app.data_collection.subset_groups if group.label == "Row"]
    band = cut.subset_state.slices[-1]
    select_point(switched["map"], 3, 10)
    qtbot.wait(20)
    assert (cut.subset_state.reference_data, cut.subset_state.slices[-2:]) == (mg, [slice(10, 11), band])


def test_a_switch_keeps_the_point_the_time_master_and_the_colors(bare_app, qtbot, monkeypatch, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    path = find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000"))
    bare_app.show()  # the Point window's size
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg, image_data(path)], window=THREE))
    [sji_viewer] = viewers["sji"]
    select_point(viewers["map"], 50, 20)
    lead(sji_viewer)
    sji_viewer.state.slices = (2, 0, 0)
    layer = sji_viewer.state.layers[0]
    layer.stretch, layer.percentile = "linear", 95
    qtbot.wait(20)
    before = sliders(bare_app, viewers)
    switched = switch(qtbot, viewers["windows"][0]["spectrum"])  # C II 1336
    after = sliders(bare_app, switched)
    assert after["point"] == (c2.label, before["point"][1])
    assert after["sji0"] == before["sji0"] == (2, None, None)
    assert after["spectrogram"][0] == before["spectrogram"][0]  # the exposure
    layer = switched["sji"][0].state.layers[0]
    assert (layer.stretch, layer.percentile) == ("linear", 95)
    # the Point window as tall as its rows, as in a quicklook opened with C II 1336 first
    first = bare_app_for(qtbot, monkeypatch)
    first.show()
    datasets = [*windows_of(irispy_test_files, "sit-and-stare"), image_data(path)]
    with_windows(qtbot, quicklook(first, datasets, window=THREE, main="C II 1336"))
    assert point_window(bare_app).parent().geometry() == point_window(first).parent().geometry()


def test_a_switch_keeps_a_dataset_dragged_onto_a_panel(bare_app, qtbot, irispy_test_files):
    # as its reference data, which the panel opened again could not take: the switch stopped with the old panels closed
    c2, _, mg = windows_of(irispy_test_files, "sit-and-stare")
    sji, other = slit_jaws(irispy_test_files)
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, mg, sji], window=["C II 1336", "Mg II k 2796"]))
    bare_app.data_collection.append(other)
    viewers["sji"][0].add_data(other)
    viewers["sji"][0].state.reference_data = other
    state = switch(qtbot, viewers["windows"][0]["spectrum"])["sji"][0].state
    assert state.reference_data is other
    assert [layer.layer for layer in state.layers if isinstance(layer.layer, Data)] == [sji, other]


def test_a_click_after_the_point_is_deleted_moves_the_panels(bare_app, qtbot, irispy_test_files):
    # deleted in glue-qt's data collection, the point still owned the panels, and those of a window ticked then, which
    # then followed no later point
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    viewers = quicklook(bare_app, [c2, si4, mg, sji], window=THREE)
    [sji_viewer] = viewers["sji"]
    tree = bare_app._layer_widget
    tree.ui.layerTree.set_selected_layers(list(bare_app.data_collection.subset_groups))
    tree._actions["delete"].trigger()
    assert not bare_app.data_collection.subset_groups
    with_windows(qtbot, viewers, "Si IV 1403")
    frame = nearest_frame(sji, raster_time(si4, (150,)))
    assert frame not in (None, sji_viewer.state.slices[0])
    select_point(viewers["map"], 150, 10)
    qtbot.wait(20)
    [window] = viewers["windows"]
    moved = [viewer.state.slices[axis] for viewer, axis in ((viewers["spectrogram"], 0), (window["wavelength"], 1))]
    assert (moved, sji_viewer.state.slices[0]) == ([150, 10], frame)
    # it is "Point" again, for the Point window and a click on the slit-jaw image or on the window's panel too
    [point] = bare_app.data_collection.subset_groups
    assert (point.label, rows(point_window(bare_app))[0][1]) == ("Point", "exposure 150, slit 10, λ 11")
    (x, y), (step, slit) = clicked(sji_viewer, mg, 40, 25)
    select_point(sji_viewer, x, y)
    assert [s.start for s in point.subset_state.slices[:2]] == [step, slit]
    select_point(window["wavelength"], 5, 30)
    assert (point.subset_state.reference_data, point.subset_state.slices[0].start) == (si4, 30)


def test_a_click_after_the_point_is_deleted_leaves_the_regions_and_another_quicklook_s_point(bare_app, scans):
    scan, stack = scans
    other, viewers = quicklook(bare_app, [scan]), quicklook(bare_app, [stack])
    collection, mode = bare_app.data_collection, bare_app.session.edit_subset_mode
    theirs, mine = collection.subset_groups
    select_point(viewers["map"], 1, 30)
    viewers["map"].apply_roi(RectangularROI(0.5, 2.5, 10.5, 20.5))
    region = collection.subset_groups[-1]
    collection.remove_subset_group(mine)
    kept, drawn = theirs.subset_state, region.subset_state
    # a region picked to edit became the pixel clicked, as did the other quicklook's point once its tab was shown
    for n, edit in enumerate(([region], [theirs], [region])):
        mode.edit_subset = edit
        select_point(viewers["map"], n, 31)
        assert (theirs.subset_state, region.subset_state) == (kept, drawn)
        assert [s.start for s in mine.subset_state.slices[1:3]] == [n, 31]
    assert (mode.edit_subset, collection.subset_groups) == ([mine], (theirs, region, mine))
    viewers["map"].apply_roi(RectangularROI(0.5, 2.5, 20.5, 30.5))  # and a region leaves it
    assert (mode.edit_subset, len(collection.subset_groups)) == ([mine], 4)
    select_point(other["map"], 1, 12)
    assert [s.start for s in theirs.subset_state.slices[:2]] == [1, 12]
    # with both deleted, a click in one tab after another moved the one new point from quicklook to quicklook
    for point in (theirs, mine):
        collection.remove_subset_group(point)
    for tab, panels, point, n in ((1, other, theirs, 2), (2, viewers, mine, 1), (1, other, theirs, 0)):
        bare_app.tab_widget.setCurrentIndex(tab)
        before = [group.subset_state for group in collection.subset_groups if group is not point]
        select_point(panels["map"], n, 14)
        assert point in collection.subset_groups
        assert [s.start for s in point.subset_state.slices[-3:-1]] == [n, 14]
        assert [group.subset_state for group in collection.subset_groups if group is not point] == before


def test_a_deleted_point_comes_back_in_its_own_quicklook_alone(bare_app, scans):
    scan, stack = scans
    other, viewers = quicklook(bare_app, [scan]), quicklook(bare_app, [stack])
    collection = bare_app.data_collection
    theirs, mine = collection.subset_groups
    menu_action(viewers["map"], POINT_CURVES).trigger()
    curves = bare_app.viewers[-1][-1]
    collection.append(moments := line_moments(stack, 1334.53))
    velocity = analysis.view(collection, moments)
    for point in (theirs, mine):
        collection.remove_subset_group(point)
    for tab, panels in ((2, viewers), (1, other)):
        bare_app.tab_widget.setCurrentIndex(tab)
        select_point(panels["map"], 1, 14)
    # each quicklook drew the other's crosshair and spectrum too, and the light curves listed it
    for viewer, own in (
        (other["map"], {theirs}),
        (other["spectrum"], {theirs}),
        (viewers["map"], {mine}),
        (viewers["spectrum"], {mine}),
        (velocity, {mine}),  # its quicklook's analyses' maps show it, as before
        (curves, set()),
    ):
        assert {getattr(layer.layer, "group", None) for layer in viewer.state.layers} & {theirs, mine} == own
    # and at a click on such a map, which made a 'Subset 4' no panel followed
    bare_app.tab_widget.setCurrentIndex(2)
    collection.remove_subset_group(mine)
    before = collection.subset_groups
    select_point(velocity, 2, 20)
    assert collection.subset_groups == (*before, mine)
    assert crosshair(viewers["map"]) == crosshair(velocity) == (2, 20)


def test_a_switch_lets_the_panels_it_closed_go(bare_app, qtbot, irispy_test_files):
    viewers = with_windows(qtbot, quicklook(bare_app, windows_of(irispy_test_files, "sit-and-stare"), window=THREE))
    freed = [weakref.ref(viewer) for viewer in glue_solar.quicklook._viewers(viewers)]
    spectrum = viewers["windows"][0]["spectrum"]
    del viewers
    switch(qtbot, spectrum)
    del spectrum
    qtbot.waitUntil(lambda: not any(ref() for ref in freed))


def test_a_switch_after_the_point_is_deleted_gives_a_new_point(bare_app, qtbot, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg], window=THREE))
    collection = bare_app.data_collection
    collection.remove_subset_group(collection.subset_groups[0])
    switch(qtbot, viewers["windows"][1]["spectrum"])  # Si IV 1403
    [group] = collection.subset_groups
    assert bare_app.session.edit_subset_mode.edit_subset == [group]
    assert (group.label, group.subset_state.reference_data) == ("Point", si4)
    assert point_window(bare_app).rowCount() > 0


def test_a_second_click_before_the_switch_runs_is_dropped(bare_app, qtbot, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg], window=THREE))
    panel = viewers["windows"][1]["spectrum"]  # Si IV 1403
    panel.toolbar.actions["solar:main_window"].trigger()  # the switch waits for Qt, so a second click finds the panel
    with qtbot.captureExceptions() as errors:
        switched = switch(qtbot, panel)
    assert not errors
    assert switched["map"].state.reference_data is si4


def test_a_switch_after_the_panels_list_is_closed_keeps_the_axes(bare_app, qtbot, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, mg], window=["C II 1336", "Mg II k 2796"]))
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()  # every panel's axes shown
    with qtbot.waitSignal(panels_list(bare_app).destroyed):
        panels_list(bare_app).parentWidget().close()
    switched = switch(qtbot, viewers["windows"][0]["spectrum"])
    assert panels_list(bare_app).axes
    assert switched["map"].state.show_axes


def path_diagram(viewer):
    """The viewer of a Path diagram drawn across the Image viewer's view."""
    state, tool = viewer.state, viewer.toolbar.tools["solar:path"]
    x = np.interp([0.3, 0.7], [0, 1], [state.x_min, state.x_max])
    y = np.interp([0.3, 0.7], [0, 1], [state.y_min, state.y_max])
    tool._open_or_update(x, y)
    return tool._slice_viewer


def test_path_diagrams_close_unasked_with_their_panels(bare_app, qtbot, monkeypatch, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg, sji], window=THREE))
    asked = []

    def warning(parent, title, text, buttons, defaultButton):
        asked.append(text)
        return defaultButton  # glue-qt's Cancel

    monkeypatch.delenv("GLUE_TESTING")  # glue-qt asks before closing a viewer then
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", warning)
    diagrams = [path_diagram(viewers["sji"][0]), path_diagram(viewers["map"])]
    # closed by hand, glue-qt asks, as for any viewer, and Cancel keeps it
    diagrams[0].close()
    assert (asked, diagrams[0]._closed) == (["Do you want to close this window?"], False)
    # the switch closes them with their panels, unasked
    switched = switch(qtbot, viewers["windows"][1]["spectrum"])  # Si IV 1403
    assert asked == ["Do you want to close this window?"]
    assert all(diagram._closed for diagram in diagrams)
    qtbot.waitUntil(lambda: not {*diagrams} & {viewer for tab in bare_app.viewers for viewer in tab})
    # and so does quitting
    diagrams = [path_diagram(switched["sji"][0]), path_diagram(switched["map"])]
    bare_app.close()
    assert asked == ["Do you want to close this window?"]
    assert all(diagram._closed for diagram in diagrams)


# The Panels list: a box per panel, and per other window for all its panels


def panels_list(app):
    [panels] = app.tab(app.tab_count - 1).findChildren(glue_solar.quicklook._Panels)
    return panels


def entries(panels):
    """Each entry of the Panels list, as its label and whether it is ticked, with a window's own entries after it."""

    def entry(item):
        children = [entry(item.child(i)) for i in range(item.childCount())]
        return (item.text(0), item.checkState(0) == Qt.Checked, *([children] if children else []))

    root = panels.invisibleRootItem()
    return [entry(root.child(i)) for i in range(root.childCount())]


def tick(panels, *labels, on=True):
    """Tick or untick the entries ``labels`` of the Panels list at once, as clicks in one turn of the event loop."""
    for label in labels:
        [item] = panels.findItems(label, Qt.MatchExactly | Qt.MatchRecursive)
        item.setCheckState(0, Qt.Checked if on else Qt.Unchecked)


def click_box(panels, label):
    """Click the box of the entry ``label`` of the Panels list."""
    [item] = panels.findItems(label, Qt.MatchExactly | Qt.MatchRecursive)
    rect = panels.visualItemRect(item)
    QTest.mouseClick(panels.viewport(), Qt.LeftButton, Qt.NoModifier, QPoint(rect.left() + 8, rect.center().y()))


def applied(app, qtbot, viewers, panels, action):
    """`changes` of ``action`` once the Panels list has applied it and the coordinator has followed."""
    coord = coordinator(app.data_collection)

    def act():
        action()
        qtbot.waitUntil(lambda: not panels._timer.isActive() and not coord._timer.isActive())

    return changes(app, qtbot, viewers, act)


def look(viewer):
    """An Image panel's limits and its data layer's colors, which turning it off and on again keeps."""
    state = viewer.state
    layer = state.layers[0]
    colors = tuple(getattr(layer, att) for att in ("stretch", "percentile", "v_min", "v_max", "contrast", "bias"))
    return (state.x_min, state.x_max, state.y_min, state.y_max, *colors, layer.cmap.name)


@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_panels_turned_off_do_nothing_and_come_back_as_they_were(bare_app, qtbot, monkeypatch, irispy_test_files):
    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    bare_app.show()  # Qt activates the windows it shows
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg, sji], window=THREE))
    panels = panels_list(bare_app)
    assert entries(panels) == [
        ("Mg II k 2796 slit vs time", True),
        ("Mg II k 2796 spectrogram", True),
        ("Mg II k 2796 λ–time", True),
        ("Mg II k 2796 spectrum", True),
        ("SJI 1400", True),
        ("C II 1336", True, [("C II 1336 λ–time", True), ("C II 1336 spectrum", True)]),
        ("Si IV 1403", True, [("Si IV 1403 λ–time", True), ("Si IV 1403 spectrum", True)]),
    ]
    assert panels.verticalScrollBar().maximum() == 0  # every entry in sight, taller than the Point window
    off = [viewers["sji"][0], *viewers["windows"][0].values(), viewers["spectrum"]]
    images = [viewers[role] for role in RASTER_PANELS] + off[:2]
    looks = [look(viewer) for viewer in images]
    layouts = []
    arrange = panels.arrange
    monkeypatch.setattr(panels, "arrange", lambda: layouts.append(1) or arrange())

    def event(action):
        return applied(bare_app, qtbot, viewers, panels, action)

    # a window's box, the slit-jaw image's and the spectrum's at once: one layout, the panels shown laid out apart and
    # up, the SJI's row gone, C II's left to Si IV; the Point window lists the raster alone
    assert event(lambda: tick(panels, "C II 1336", "SJI 1400", "Mg II k 2796 spectrum", on=False)) == {}
    assert len(layouts) == 1
    assert [viewer.parent().isHidden() for viewer in off] == [True] * 4
    shown = [sub for sub in bare_app.tab().subWindowList() if not sub.isHidden()]
    assert not any(a.geometry().intersects(b.geometry()) for a, b in itertools.combinations(shown, 2))
    height = viewers["map"].viewer_size[1]
    assert viewers["windows"][1]["wavelength"].position == (0, height)
    assert point_window(bare_app).rowCount() == 1
    # those turned off neither move, draw, read out nor compute on a click, a step or the map's wavelength
    draws, asked, computed = Counter(), [], []
    for viewer in off:
        monkeypatch.setattr(viewer.figure.canvas, "draw_idle", lambda title=viewer.state.title: draws.update([title]))
    time_status, update_profile = Coordinator.time_status, ProfileLayerState.update_profile
    monkeypatch.setattr(Coordinator, "time_status", lambda self, v: asked.append(v) or time_status(self, v))
    monkeypatch.setattr(
        ProfileLayerState,
        "update_profile",
        lambda self, **kw: computed.append(self.viewer_state) or update_profile(self, **kw),
    )
    assert event(lambda: select_point(viewers["map"], 78, 10)) == {
        "point": (mg.label, (78, 10, None)),
        "spectrogram": (78, None, None),
        "wavelength": (None, 10, None),
        "wavelength2": (None, 10, None),
    }
    assert event(lambda: slide(viewers["spectrogram"], 0, 50)) == {
        "point": (mg.label, (50, 10, None)),
        "spectrogram": (50, None, None),
    }
    wavelength = viewers["map"].state.slices[2] + 3
    assert event(lambda: slide(viewers["map"], 2, wavelength)) == {"map": (None, None, wavelength)}
    assert draws == {}
    assert not set(asked) & set(off)
    assert not any(viewer.state in computed for viewer in off[2:])
    # turned on again, one by a click on its box, they catch up with the point, the time and the map's wavelength, as
    # they were otherwise, and the map stays active with its tool
    activated = []
    bare_app.tab().subWindowActivated.connect(activated.append)
    assert event(lambda: (click_box(panels, "SJI 1400"), tick(panels, "C II 1336", "Mg II k 2796 spectrum"))) == {
        "wavelength1": (None, 10, None),
        "sji0": (nearest_frame(sji, raster_time(mg, (50,))), None, None),
    }
    assert len(layouts) == 2
    assert not any(viewer.parent().isHidden() for viewer in off)
    assert (activated, bare_app.tab().activeSubWindow()) == ([], viewers["map"].parent())
    assert viewers["map"].toolbar.active_tool.tool_id == "image:point_selection"
    assert drawn(off[1], "point") == ("y", [50])
    [line] = [artist.plot_artist for artist in off[2].layers if artist.state.visible]
    np.testing.assert_array_equal(line.get_ydata(), cube(c2)[50, 10])
    assert drawn(viewers["spectrum"], "wavelength") == ("x", [pytest.approx(wavelengths(mg)[wavelength])])
    assert point_window(bare_app).rowCount() == 2
    assert [look(viewer) for viewer in images] == looks
    # and follow the point again
    assert event(lambda: select_point(viewers["map"], 60, 12))["point"] == (mg.label, (60, 12, None))
    np.testing.assert_array_equal(line.get_ydata(), cube(c2)[60, 12])
    # a panel closed, as glue closes one whose data are removed, leaves the list, its window's entry with the last of
    # its panels
    viewers["windows"][1]["spectrum"].close(warn=False)
    tick(panels, "Mg II k 2796 spectrogram", on=False)
    qtbot.wait(20)
    assert entries(panels)[-1] == ("Si IV 1403", True, [("Si IV 1403 λ–time", True)])
    viewers["windows"][1]["wavelength"].close(warn=False)
    qtbot.wait(20)
    assert [entry[0] for entry in entries(panels)][-2:] == ["SJI 1400", "C II 1336"]
    # a switch of the main window shows every panel again
    switched = switch(qtbot, viewers["windows"][0]["spectrum"])
    assert all(entry[1] for entry in entries(panels_list(bare_app))[1:])
    assert not any(viewer.parent().isHidden() for viewer in glue_solar.quicklook._viewers(switched))


def slit_jaws(irispy_test_files):
    """The bundled sit-and-stare's SJI 1400 and SJI 2796, an observation of slit-jaw images only."""
    return [image_data(find_irispy_test_file(irispy_test_files, SNS.format(f"SJI_{n}_t000"))) for n in (1400, 2796)]


def test_a_slit_jaw_only_quicklook_turns_its_panels_on_and_off(bare_app, qtbot, irispy_test_files):
    # the Panels list, though without a raster there is no point and no Point window
    bare_app.resize(2000, 900)  # with room for both square, on Windows too
    bare_app.show()  # which gives the images' canvases the sizes that make them square
    viewers = quicklook(bare_app, slit_jaws(irispy_test_files))
    panels = panels_list(bare_app)
    assert entries(panels) == [("SJI 1400", True), ("SJI 2796", True)]
    first, second = viewers["sji"]
    size, x = first.viewer_size, second.parent().x()
    tick(panels, "SJI 1400", on=False)
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    assert first.parent().isHidden()
    assert (second.parent().x(), second.viewer_size) == (0, size)  # square, so no wider
    tick(panels, "SJI 1400")
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    assert (first.parent().isHidden(), second.parent().x(), first.viewer_size) == (False, x, size)


def test_a_slit_jaw_only_quicklook_lists_its_sot_cubes_each_by_a_name_of_its_own(bare_app, qtbot, irispy_test_files):
    # with no raster and so no point: SOT cubes of one band, as an observation's SOTFG files give for some hours each,
    # each a panel once ticked
    cubes = [image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000"))) for _ in range(3)]
    for cube, hours in zip(cubes, (0, 3, 3)):  # read as SOT cubes are, with the slit-jaw image's frames
        cube.meta.update(INSTRUME="SOT/WB", TDESC1="G band 4305")
        cube.update_components({cube.id["Time"]: cube["Time"] + np.timedelta64(hours, "h")})
    viewers = quicklook(bare_app, [*slit_jaws(irispy_test_files)[:1], *cubes])
    panels = panels_list(bare_app)
    assert entries(panels) == [
        ("SJI 1400", True),
        ("SOT", False, [(f"SOT G band 4305 from {at}", False) for at in ("00:18", "03:18", "03:18 (2)")]),
    ]
    tick(panels, "SOT G band 4305 from 03:18")
    qtbot.waitUntil(lambda: viewers["windows"] != [])
    assert viewers["windows"][0]["sji"].state.reference_data is cubes[1]
    assert not viewers["windows"][0]["sji"].parent().isHidden()
    assert None not in coordinator(bare_app.data_collection)._owners  # no point's


def test_a_panel_closed_by_hand_without_the_panels_list_leaves_the_session(
    bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    viewers = quicklook(bare_app, slit_jaws(irispy_test_files))
    with qtbot.waitSignal(panels_list(bare_app).destroyed):
        panels_list(bare_app).parentWidget().close()
    with qtbot.waitSignal(viewers["sji"][1].destroyed):
        viewers["sji"][1].parent().close()  # its window's close box
    bare_app.save_session(str(tmp_path / "session.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "session.glu")
    assert [viewer.state.title for viewer in restored.viewers[-1]] == ["SJI 1400", "SJI 2796"]  # made again


def test_a_session_opens_with_a_quicklook_whose_data_were_removed(
    bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    # its tab opens with the panel left open on other data, and the rest of the session opens
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    other = Data(x=np.ones((2, 2)), label="other")
    bare_app.data_collection.append(other)
    viewers["sji"][0].add_data(other)  # dragged there, so the panel stays open without the quicklook's data
    bare_app.data_collection.remove(raster)
    bare_app.data_collection.remove(sji)
    qtbot.wait(20)  # glue-qt deletes the panels left empty
    bare_app.save_session(str(tmp_path / "session.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "session.glu")
    assert restored.data_collection.labels == ["other"]
    [first, [panel]] = restored.viewers
    assert list(first) == []
    assert panel.layers[0].layer.label == "other"


def test_a_session_s_quicklook_whose_data_go_before_its_tab_is_shown_leaves_the_tab(
    bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    raster, sji = sit_and_stare(irispy_test_files)
    quicklook(bare_app, [raster, sji])
    other = Data(x=np.ones((2, 2)), label="other")
    bare_app.data_collection.append(other)
    bare_app.new_data_viewer(ImageViewer, data=other)
    bare_app.tab_widget.setCurrentIndex(0)
    bare_app.save_session(str(tmp_path / "session.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "session.glu")
    restored.tab_widget.setCurrentIndex(0)
    for data in [data for data in restored.data_collection if data.label != "other"]:
        restored.data_collection.remove(data)
    qtbot.wait(20)
    restored.show()
    restored.tab_widget.setCurrentIndex(1)  # laid out as Qt sizes it, which raised with no quicklook left
    qtbot.wait(20)
    assert [len(tab) for tab in restored.viewers] == [0, 1]


def test_a_session_saved_as_a_quicklook_s_data_are_removed_opens(
    bare_app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    # in the same turn, before glue-qt deletes the panels left empty: their records raised StopIteration, and glue-qt
    # listed them, an Image panel with no data then not restoring
    raster, sji = sit_and_stare(irispy_test_files)
    quicklook(bare_app, [raster, sji])
    bare_app.data_collection.remove(raster)
    bare_app.data_collection.remove(sji)
    bare_app.save_session(str(tmp_path / "session.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "session.glu")
    assert [list(tab) for tab in restored.viewers] == [[]] * bare_app.tab_count


def test_the_time_master_turned_off_hands_the_time_back_once_on(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    slide(sji_viewer, 0, 5)
    qtbot.wait(20)
    panels = panels_list(bare_app)

    def event(action):
        return applied(bare_app, qtbot, viewers, panels, action)

    # off, the raster leads the time; on, the slit-jaw image again, from its frame nearest the raster's time
    exposure = viewers["spectrogram"].state.slices[0]
    assert event(lambda: tick(panels, "SJI 1400", on=False)) == {}
    assert event(lambda: slide(viewers["spectrogram"], 0, exposure + 10)) == {
        "point": (raster.label, (exposure + 10, *sliders(bare_app, viewers)["point"][1][1:])),
        "spectrogram": (exposure + 10, None, None),
    }
    frame = nearest_frame(sji, raster_time(raster, (exposure + 10,)))
    assert event(lambda: tick(panels, "SJI 1400")) == {"sji0": (frame, None, None)}
    assert leads() in readout(sji_viewer)


def test_hide_axes_on_a_panel_is_every_image_panels(bare_app, qtbot, monkeypatch, irispy_test_files):
    from astropy.visualization.wcsaxes import WCSAxes

    c2, si4, mg = windows_of(irispy_test_files, "sit-and-stare")
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    bare_app.show()  # for clicks on the list
    viewers = with_windows(qtbot, quicklook(bare_app, [c2, si4, mg, sji], window=THREE))
    panels = panels_list(bare_app)
    every = glue_solar.quicklook._viewers(viewers)
    images = [viewer for viewer in every if isinstance(viewer, ImageViewer)]
    assert len(images) == 6  # Mg II k's three, the slit-jaw image, and C II's and Si IV's λ–time
    placed = Counter()
    place = WCSAxes._update_tick_and_label_positions
    monkeypatch.setattr(
        WCSAxes, "_update_tick_and_label_positions", lambda axes, **kw: placed.update([axes]) or place(axes, **kw)
    )

    def axes():
        """Each Image panel's axes, as its state and WCSAxes have them, and those a draw of each places ticks on."""
        placed.clear()
        for viewer in images:
            viewer.figure.canvas.draw()
        return [(viewer.state.show_axes, viewer.axes.axison, viewer.axes in placed) for viewer in images]

    def hide(viewer):
        """Press 'Hide axes' in the View menu of ``viewer``; `changes` once the Panels list has applied it."""
        return applied(bare_app, qtbot, viewers, panels, viewer.toolbar.actions["solar:hide_axes"].trigger)

    # every Image panel without axes, as 'Hide axes' leaves it, its draws skipping WCSAxes' ticks; the spectrum
    # panels' plain Matplotlib axes kept; no Axes entry in the Panels list
    assert entries(panels)[0] == ("Mg II k 2796 slit vs time", True)
    assert axes() == [(False, False, False)] * 6
    assert all(viewer.axes.axison for viewer in every if isinstance(viewer, ProfileViewer))
    # 'Hide axes' on one panel: every panel's axes, ticks and labels, the exposure axis and its UTC range among them;
    # nothing moves
    assert hide(viewers["spectrogram"]) == {}
    assert axes() == [(True, True, True)] * 6
    times = mg[mg.id["Time"]][:, 0, 0]
    first, last = (np.datetime_as_string(t, unit="s") for t in (times[0], times[-1]))
    check_exposure_axis(viewers["map"], "x", f"{EXPOSURES}\n{first} – {last[11:]} UTC", mg.shape[0])
    # a panel turned off keeps its axes, set alone too, as a session restores it; turned on again, it takes the others'
    lambda_t = viewers["windows"][0]["wavelength"]  # C II 1336's
    assert applied(bare_app, qtbot, viewers, panels, lambda: tick(panels, "C II 1336", on=False)) == {}
    assert hide(viewers["sji"][0]) == {}
    assert lambda_t.state.show_axes
    lambda_t.state.show_axes = False
    lambda_t.state.show_axes = True
    assert not viewers["map"].state.show_axes
    assert applied(bare_app, qtbot, viewers, panels, lambda: tick(panels, "C II 1336")) == {}
    assert axes() == [(False, False, False)] * 6
    # a switch of the main window keeps them, a panel off that kept the old axes (last in `_viewers` order) too
    tick(panels, "Mg II k 2796 λ–time", on=False)
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    hide(viewers["map"])
    switched = switch(qtbot, viewers["windows"][1]["spectrum"])  # Si IV 1403
    images = [viewer for viewer in glue_solar.quicklook._viewers(switched) if isinstance(viewer, ImageViewer)]
    assert axes() == [(True, True, True)] * 6
    # an Image viewer opened by hand keeps glue's axes, and its 'Hide axes' is its own
    viewer = bare_app.new_data_viewer(ImageViewer, data=mg)
    assert viewer.axes.axison
    viewer.toolbar.actions["solar:hide_axes"].trigger()
    assert not viewer.axes.axison
    assert axes() == [(True, True, True)] * 6


def current(viewer):
    """Whether the panel shows what a draw of it now shows."""
    shown = np.asarray(viewer.figure.canvas.buffer_rgba()).copy()
    viewer.figure.canvas.draw()
    return np.array_equal(shown, viewer.figure.canvas.buffer_rgba())


def test_panels_out_of_sight_draw_once_in_sight(bare_app, qtbot, monkeypatch, irispy_test_files):
    names = [*THREE, "O I 1356"]  # three other windows, in two rows of four panels
    rasters = raster_data([find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))], names)
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    bare_app.resize(1600, 820)
    bare_app.show()  # the other windows' second row below the tab's view
    viewers = with_windows(qtbot, quicklook(bare_app, [*rasters, sji], window=names))
    every = glue_solar.quicklook._viewers(viewers)
    resized(qtbot, every)
    below = [viewer for panels in viewers["windows"] for viewer in panels.values()][4:]
    assert [viewer for viewer in every if viewer.figure.canvas.visibleRegion().isEmpty()] == below
    draws = Counter()
    for viewer in every:
        draw = viewer.figure.canvas.draw
        monkeypatch.setattr(
            viewer.figure.canvas, "draw", lambda draw=draw, viewer=viewer: draws.update([viewer]) or draw()
        )

    def drawn(action, expected):
        """The draws ``action`` makes, once each of ``expected`` has drawn (CI draws more slowly) and 50 ms after."""
        draws.clear()
        action()
        qtbot.waitUntil(lambda: set(draws) >= set(expected), timeout=5000)
        qtbot.wait(50)
        return dict(draws)

    def move():
        viewers["map"].toolbar.active_tool = "image:point_selection"
        mouse(viewers["map"], "button_press_event", 30, 10)
        mouse(viewers["map"], "motion_notify_event", 40, 12)
        mouse(viewers["map"], "button_release_event", 40, 12)

    # an exposure step and a move of the point draw the panels in sight, those below once scrolled into sight, as they
    # are then
    in_sight = set(every) - set(below)
    assert set(drawn(lambda: slide(viewers["spectrogram"], 0, 50), in_sight)) == in_sight
    assert set(drawn(move, in_sight)) == in_sight
    bar = bare_app.tab().verticalScrollBar()
    assert drawn(lambda: bar.setValue(bar.maximum()), below) == dict.fromkeys(below, 1)
    assert all(current(viewer) for viewer in every)
    # and a paint of one still out of sight, such as a grab of it, draws it
    bar.setValue(0)
    assert set(drawn(lambda: slide(viewers["spectrogram"], 0, 60), in_sight)) == in_sight
    assert drawn(lambda: [viewer.figure.canvas.grab() for viewer in below], below) == dict.fromkeys(below, 1)
    assert all(current(viewer) for viewer in below)


def test_a_quicklook_in_a_hidden_tab_draws_once_shown(bare_app, qtbot, monkeypatch, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    first = quicklook(bare_app, [raster, sji])
    tab = bare_app.tab_count - 1
    panels = glue_solar.quicklook._viewers(first)
    draws = Counter()
    for viewer in panels:
        draw = viewer.figure.canvas.draw
        monkeypatch.setattr(
            viewer.figure.canvas, "draw", lambda draw=draw, viewer=viewer: draws.update([viewer]) or draw()
        )

    def pending(viewers):
        return [viewer for viewer in viewers if viewer.figure.canvas._draw_pending]

    def step(viewer, exposure):
        """Step the exposure, as the slider or its playback does, and wait until the λ–time panel's line follows."""
        slide(viewer, 0, exposure)
        qtbot.waitUntil(lambda: lines(first["wavelength"])["time"] == ("y", [exposure]))
        qtbot.wait(50)

    # a step in a window not yet shown draws nothing until it is shown
    step(first["spectrogram"], 40)
    assert draws == {}
    assert first["wavelength"] in pending(panels)
    show_quicklook(qtbot, bare_app, first)
    assert all(current(viewer) for viewer in panels)
    # nor in a hidden tab: shown again, each panel the step changed draws once, as it is now
    bare_app.new_tab()
    resized(qtbot, panels)
    draws.clear()
    step(first["spectrogram"], 50)
    assert draws == {}
    stepped = pending(panels)
    assert first["wavelength"] in stepped
    bare_app.tab_widget.setCurrentIndex(tab)
    qtbot.waitUntil(lambda: not pending(panels))
    qtbot.wait(50)
    assert draws == dict.fromkeys(stepped, 1)
    assert all(current(viewer) for viewer in panels)
    # hidden, a paint of a panel, such as a grab of it, draws it
    bare_app.tab_widget.setCurrentIndex(tab + 1)
    step(first["spectrogram"], 60)
    draws.clear()
    first["wavelength"].figure.canvas.grab()
    assert draws == {first["wavelength"]: 1}
    assert current(first["wavelength"])
    # and a step in another quicklook of the observation, which moves the hidden one's time line, draws nothing there
    second = quicklook(bare_app, [raster, sji])
    draws.clear()
    step(second["spectrogram"], 70)
    assert draws == {}


def test_the_browser_shows_the_main_window_chosen(qtbot, monkeypatch, tmp_path, irispy_test_files):
    path = find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))
    app = bare_app_for(qtbot, monkeypatch)
    folder = copy_files(tmp_path / "sns", [path])
    browse(qtbot, app, monkeypatch, folder, [0], only=("C II", "Si IV 1403", "Mg II k"), main="Si IV 1403")
    first = bare_app_for(qtbot, monkeypatch)
    quicklook(first, windows_of(irispy_test_files, "sit-and-stare"), window=THREE, main="Si IV 1403")
    assert viewer_rows(app)[0][1] == "Si IV 1403 slit vs time"
    assert viewer_rows(app) == viewer_rows(first)


def test_the_browser_shows_each_ticked_window(qtbot, monkeypatch, tmp_path, irispy_test_files):
    path = find_irispy_test_file(irispy_test_files, SNS.format("raster_t000_r00000"))
    app = bare_app_for(qtbot, monkeypatch)
    browse(qtbot, app, monkeypatch, copy_files(tmp_path / "sns", [path]), [0], only=("C II", "Mg II k"))
    titles = [row[1] for row in viewer_rows(app)]
    assert titles == [
        "Mg II k 2796 slit vs time",
        "Mg II k 2796 spectrogram",
        "Mg II k 2796 λ–time",
        "Mg II k 2796 spectrum",
    ]
    offered = [("C II 1336 λ–time", False), ("C II 1336 spectrum", False)]
    assert entries(panels_list(app))[-1] == ("C II 1336", False, offered)  # made once ticked


def test_each_band_opens_with_its_stretch(bare_app, qtbot, irispy_test_files):
    rasters = windows_of(irispy_test_files, "sit-and-stare")
    sjis = [image_data(find_irispy_test_file(irispy_test_files, SNS.format(f"SJI_{band}_t000")))
            for band in (1330, 1400, 2796, 2832)]
    viewers = with_windows(qtbot, quicklook(bare_app, [*rasters, *sjis], window=THREE))
    # log in the FUV, sqrt about Mg II k and h, linear for slit-jaw 2832; glue's controls change them
    stretches = {role: viewers[role].state.layers[0].stretch for role in ("map", "spectrogram", "wavelength")}
    assert stretches == dict.fromkeys(stretches, "sqrt")  # Mg II k 2796
    assert [panels["wavelength"].state.layers[0].stretch for panels in viewers["windows"]] == ["log", "log"]
    assert {str(v.state.reference_data.meta["TDESC1"]): v.state.layers[0].stretch for v in viewers["sji"]} == {
        "SJI_1330": "log", "SJI_1400": "log", "SJI_2796": "sqrt", "SJI_2832": "linear"}


def test_the_spectrum_panel_labels_the_main_lines(bare_app, scans):
    viewers = quicklook(bare_app, [scans[0]])  # C II 1336
    tool = viewers["spectrum"].toolbar.tools["solar:lines"]
    assert sorted(x for _, xs in tool.positions() for x in xs) == pytest.approx([1334.5323, 1335.6628, 1335.7079])


def test_a_panel_has_nine_named_controls_and_every_other_tool_in_its_tools_menu(
    bare_app, monkeypatch, irispy_test_files
):
    class OtherTool(Tool):  # another plugin's, added once glue-solar is set up
        tool_id, action_text, tool_tip = "other:tool", "Other", "Another plugin's tool"

    class OtherMenu(DropdownTool):
        tool_id, action_text, tool_tip = "other:menu", "Other menu", "Another plugin's menu of actions"

        def menu_actions(self):
            return [QtWidgets.QAction("Another", self.viewer)]

    for tool in (OtherTool, OtherMenu):
        monkeypatch.setitem(viewer_tool.members, tool.tool_id, tool)
    monkeypatch.setattr(ImageViewer, "tools", [*ImageViewer.tools, OtherTool.tool_id, OtherMenu.tool_id])
    monkeypatch.setattr(QuicklookImageViewer, "tools", QuicklookImageViewer.tools)  # which a toolbar's setup sets
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    plain = image(bare_app, raster, 0, 1)
    raster_map = viewers["map"]
    for viewer in (raster_map, viewers["spectrogram"], viewers["wavelength"], viewers["sji"][0]):
        toolbar = viewer.toolbar
        buttons = [toolbar.widgetForAction(action) for action in QtWidgets.QToolBar.actions(toolbar)]
        assert [button.toolTip().split(":")[0] for button in buttons[:4]] == ["Point", "Region", "Zoom", "Home"]
        assert [button.text().strip() for button in buttons[4:9]] == ["Time", "Analyze", "View", "Tools", "Save"]
        [menu] = buttons[9:]  # whose actions no other menu can hold
        assert [action.text() for action in menu.menu().actions()] == ["Another"]
        assert buttons[1].toolTip().endswith(" [shortcut: R]")
        assert buttons[4].toolTip().startswith("Play or step the time")
        assert {*plain.toolbar.tools} - {*toolbar.tools} == {"window"}  # whose entries are in Tools
        entries = [action.text() for action in tool_menu(viewer, "solar:modes").actions()]
        assert {"Other", "Pan", "Follow/lock", "Profile viewer", "Change viewer title"} < {*entries}
        assert "" not in entries
    # Tools stays pressed while one of its tools is on, also once its menu closes
    raster_map.parent().mdiArea().setActiveSubWindow(raster_map.parent())
    toolbar = raster_map.toolbar
    tools = toolbar.widgetForAction(toolbar.actions["solar:modes"])
    for tool_id in ("select:circle", "mpl:pan", MeasureTool.tool_id):
        toolbar.actions[tool_id].trigger()
        assert (toolbar.active_tool.tool_id, tools.isChecked()) == (tool_id, True)
        toolbar.actions["image:point_selection"].trigger()
        assert not tools.isChecked()
        tools.setChecked(True)  # as a click on it does
        tools.menu().aboutToHide.emit()
        assert not tools.isChecked()


def test_the_time_menu_plays_and_steps_as_the_keys_do(bare_app, qtbot, irispy_test_files):
    viewers = quicklook(bare_app, sit_and_stare(irispy_test_files))
    raster_map = viewers["map"]
    label, (exposure, slit, _) = viewers["map"].state.reference_data.label, expected_start(raster_map.state.reference_data)
    for text, step in (("Step on\tF", 1), ("Step back\tD", 0)):
        moved = changes(bare_app, qtbot, viewers, menu_action(raster_map, text).trigger)
        assert moved["point"] == (label, (exposure + step, slit, None))
    slider = viewers["spectrogram"].options_widget().slice_helper._sliders[0]
    for playing in (True, False):
        menu_action(raster_map, "Play or stop\tSpace").trigger()
        assert slider._play_timer.isActive() is playing
    # the first slider of a viewer of data of no observation, and nothing without one
    cube, flat = Data(label="cube", values=np.zeros((3, 4, 5))), Data(label="flat", values=np.zeros((4, 5)))
    bare_app.data_collection.extend([cube, flat])
    viewer = image(bare_app, cube, 2, 1)
    assert offered(viewer)[:3] == ["Play or stop\tSpace", "Step back\tD", "Step on\tF"]
    menu_action(viewer, "Step on\tF").trigger()
    assert viewer.state.slices[0] == 1
    assert offered(image(bare_app, flat, 1, 0))[0] == "Clear point"


def test_analyze_runs_a_right_click_entry_on_the_panel_s_data(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    menu = tool_menu(viewers["map"], "solar:analyze")
    menu.aboutToShow.emit()
    mode = viewers["map"].toolbar.active_tool
    [subtract] = [action for action in menu_actions(menu) if action.text() == "Subtract mean spectrum"]
    [item] = [item for item in layer_action if item.label == "IRIS: subtract mean spectrum"]
    assert subtract.toolTip() == item.tooltip
    before = {*raster.components}
    subtract.trigger()
    qtbot.waitUntil(lambda: {*raster.components} > before, timeout=10_000)
    assert viewers["map"].toolbar.active_tool is mode
    # a panel whose data none takes says so
    flat = Data(label="flat", values=np.zeros((4, 5)))
    bare_app.data_collection.append(flat)
    viewer = bare_app.new_data_viewer(QuicklookImageViewer, data=flat)
    assert "No analysis takes this panel's data (grayed)" in offered(viewer)


def activate(viewer):
    """Make the viewer's window the active one, as a click on its title bar does."""
    viewer.parent().mdiArea().setActiveSubWindow(viewer.parent())


def tool_on(viewer):
    return getattr(viewer.toolbar.active_tool, "tool_id", None)


def drag(viewer, start, end):
    """Drag the mouse from one data position of the viewer to another, in a main window shown, as `mouse_click` clicks."""
    canvas = viewer.figure.canvas
    canvas.draw()
    ratio, height = canvas.device_pixel_ratio, canvas.figure.bbox.height
    places = [viewer.axes.transData.transform(place) for place in (start, end)]
    first, last = (QPoint(round(x / ratio), round((height - y) / ratio)) for x, y in places)
    QTest.mousePress(canvas, Qt.LeftButton, Qt.NoModifier, first)
    for at in ((first + last) / 2, last):
        QTest.mouseMove(canvas, at)
    QTest.mouseRelease(canvas, Qt.LeftButton, Qt.NoModifier, last)


def test_a_quicklook_has_one_toolbar_that_of_the_viewer_last_clicked(bare_app, qtbot, scans):
    # each panel had its own, whose menus a narrow one hid
    bare_app.resize(1440, 900)
    bare_app.show()
    viewers = quicklook(bare_app, [scans[1]])  # a stack, with its λ–scan panel
    raster_map, tab = viewers["map"], bare_app.tab()
    menu_action(raster_map, POINT_CURVES).trigger()
    curves = bare_app.viewers[-1][-1]
    shared = shared_toolbar(raster_map)
    qtbot.waitUntil(lambda: tab.verticalScrollBar().maximum() > 0)
    assert tab.verticalScrollBar().value() > 0  # to the curves, the toolbar still in sight above them
    assert shared.geometry().topLeft() == QPoint(0, 0)
    assert shared.geometry().bottom() < tab.viewport().y()
    every = [*_viewers(viewers), curves, bare_app.new_data_viewer(ImageViewer, data=scans[1])]  # the user's own
    for viewer in every:
        activate(viewer)
        assert [each for each in every if each.toolbar.isVisible()] == [viewer]
        assert viewer.toolbar.isEnabled()
        assert shared_toolbar(viewer) is shared
        assert viewer.toolbar.iconSize().width() == 16  # glue-qt's are 25 px
    # a window of no viewer, or none, leaves the one before its toolbar, tool and blue frame
    activate(raster_map)
    raster_map.toolbar.actions["mpl:zoom"].trigger()
    for window in (point_window(bare_app).parent(), None):
        tab.setActiveSubWindow(window)
        assert (raster_map.toolbar.isVisible(), raster_map.toolbar.isEnabled()) == (True, True)
        assert "border: 2px" in raster_map.styleSheet()
        assert tool_on(raster_map) == shared.tool == "mpl:zoom"
        activate(raster_map)
    raster_map.toolbar.actions["mpl:zoom"].trigger()  # off again
    assert (tool_on(raster_map), shared.tool) == ("image:point_selection", None)


def test_the_toolbar_works_back_in_a_tab_left_with_the_point_window_active(bare_app, qtbot, irispy_test_files):
    # where glue-qt marks no viewer as the active one, which grayed it
    bare_app.show()
    raster_map = quicklook(bare_app, sit_and_stare(irispy_test_files))["map"]
    here = bare_app.tab_widget.currentIndex()
    bare_app.tab().setActiveSubWindow(point_window(bare_app).parent())
    bare_app.tab_widget.setCurrentIndex(0)
    bare_app.tab_widget.setCurrentIndex(here)
    qtbot.waitUntil(raster_map.toolbar.isEnabled)
    assert "border: 2px" in raster_map.styleSheet()


def test_the_panels_need_no_sideways_scroll_in_a_window_1280_pixels_wide(bare_app, irispy_test_files):
    # where glue's side panels leave 930 on macOS; a wider font's leave less
    bare_app.resize(1280, 748)
    bare_app.show()
    quicklook(bare_app, sit_and_stare(irispy_test_files))
    width = bare_app.tab().viewport().width()
    assert bare_app.tab().horizontalScrollBar().maximum() == max(900 - width, 0)


def test_a_tool_chosen_is_for_the_next_press_on_whichever_panel(bare_app, qtbot, irispy_test_files):
    bare_app.resize(1440, 900)
    bare_app.show()
    qtbot.waitUntil(bare_app.isActiveWindow)
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    raster_map, spectrum, [sji_viewer] = viewers["map"], viewers["spectrum"], viewers["sji"]

    def limits(viewer):
        return viewer.state.x_min, viewer.state.x_max

    def place():
        return tuple(bare_app.data_collection.subset_groups[0].subset_state.slices[:2])

    # Zoom chosen on the map zooms the slit-jaw image dragged on, its first press, and moves no point
    activate(raster_map)
    raster_map.toolbar.actions["mpl:zoom"].trigger()
    before, at = (limits(raster_map), limits(sji_viewer)), place()
    height, width = sji.shape[1:]
    drag(sji_viewer, (width * 0.4, height * 0.4), (width * 0.6, height * 0.6))
    qtbot.waitUntil(lambda: tool_on(sji_viewer) == "image:point_selection")  # used, so Point again
    assert limits(raster_map) == before[0]
    assert np.ptp(limits(sji_viewer)) < 0.5 * np.ptp(before[1])
    assert place() == at
    # used there, it does not go along to the next panel, whose click moves the point at once
    mouse_click(raster_map, 40, 12)
    assert (tool_on(raster_map), place()) == ("image:point_selection", (slice(40, 41), slice(12, 13)))
    # kept while the Point window is active, it is not left on in the map's toolbar, out of sight, for its next press
    raster_map.toolbar.actions["mpl:zoom"].trigger()
    bare_app.tab().setActiveSubWindow(point_window(bare_app).parent())
    assert tool_on(raster_map) == "mpl:zoom"
    drag(sji_viewer, (width * 0.4, height * 0.4), (width * 0.6, height * 0.6))
    assert tool_on(raster_map) is None
    activate(raster_map)
    # on the spectrum, where glue keeps Zoom on after its use
    raster_map.toolbar.actions["mpl:zoom"].trigger()
    low, high = limits(spectrum)
    bottom, top = spectrum.axes.get_ylim()
    band = raster_map.state.slices
    drag(spectrum, (low + 0.4 * (high - low), bottom / 2), (low + 0.6 * (high - low), top / 2))
    assert np.ptp(spectrum.axes.get_xlim()) < 0.5 * (high - low)
    assert raster_map.state.slices == band  # no wavelength clicked
    mouse_click(raster_map, 50, 14)
    assert (tool_on(raster_map), place()) == ("image:point_selection", (slice(50, 51), slice(14, 15)))
    # Region selects a range on the spectrum, which has no other, but a box past it, and picks no wavelength
    activate(raster_map)
    raster_map.toolbar.actions["select:rectangle"].trigger()
    activate(spectrum)
    assert tool_on(spectrum) == "select:xrange"
    activate(sji_viewer)
    assert tool_on(sji_viewer) == "select:rectangle"
    (low, high), y = spectrum.axes.get_xlim(), np.mean(spectrum.axes.get_ylim())
    drag(spectrum, (low + 0.4 * (high - low), y), (low + 0.6 * (high - low), y))
    assert isinstance(bare_app.data_collection.subset_groups[-1].subset_state, RangeSubsetState)
    assert raster_map.state.slices == band
    # Point goes to no viewer of the user's own, whose dataset it would move the point to
    cube = Data(label="cube", values=np.zeros((4, 5)))
    bare_app.data_collection.append(cube)
    own = bare_app.new_data_viewer(ImageViewer, data=cube)
    activate(raster_map)
    raster_map.toolbar.actions["image:point_selection"].trigger()
    activate(own)
    assert tool_on(own) is None
    # and a press on a table, which has no figure, uses a tool too
    bare_app.data_collection.append(Data(label="column", values=np.arange(5)))
    table = bare_app.new_data_viewer(TableViewer, data=bare_app.data_collection[-1])
    activate(raster_map)
    raster_map.toolbar.actions["mpl:zoom"].trigger()
    QTest.mouseClick(table.findChild(QtWidgets.QTableView).viewport(), Qt.LeftButton)
    assert bare_app.tab().activeSubWindow() is table.parent()
    mouse_click(raster_map, 40, 12)
    assert place() == (slice(40, 41), slice(12, 13))


def test_the_keys_pressed_on_the_quicklook_s_toolbar_are_its_panel_s(bare_app, qtbot, irispy_test_files):
    # which has the keyboard after a click on one of its tools
    bare_app.show()
    raster_map = quicklook(bare_app, sit_and_stare(irispy_test_files))["map"]
    activate(raster_map)
    shared = shared_toolbar(raster_map)
    raster_map.toolbar.actions["mpl:zoom"].trigger()
    QTest.keyClick(shared, Qt.Key_Escape)
    assert (tool_on(raster_map), shared.tool) == ("image:point_selection", None)
    at = coordinator(bare_app.data_collection).point.slices[0].start
    QTest.keyClick(raster_map.toolbar, Qt.Key_F)
    qtbot.waitUntil(lambda: coordinator(bare_app.data_collection).point.slices[0].start == at + 1)


def test_a_press_on_the_toolbar_is_its_viewer_s_also_with_another_window_active(bare_app, qtbot, irispy_test_files):
    # glue gives a key, and the time entries act on, the active window: "Step on" raised with the Point window active
    bare_app.show()
    qtbot.waitUntil(bare_app.isActiveWindow)
    raster_map = quicklook(bare_app, sit_and_stare(irispy_test_files))["map"]
    toolbar, tab = raster_map.toolbar, bare_app.tab()
    at = coordinator(bare_app.data_collection).point.slices[0].start
    for window in (point_window(bare_app).parent(), panels_list(bare_app).parent()):
        tab.setActiveSubWindow(window)
        QTest.mouseClick(toolbar.widgetForAction(toolbar.actions["mpl:home"]), Qt.LeftButton)
        assert tab.activeSubWindow() is raster_map.parent()
        assert tool_on(raster_map) == "image:point_selection"
        assert toolbar.hasFocus()  # for its tools' keys
        toolbar.actions["solar:step_on"].trigger()
        QTest.keyClick(toolbar, Qt.Key_F)
        at += 2
        qtbot.waitUntil(lambda: coordinator(bare_app.data_collection).point.slices[0].start == at)


def test_the_value_under_the_mouse_shows_beside_the_toolbar(bare_app, qtbot, irispy_test_files):
    skip_without_a_font(bare_app)
    bare_app.resize(1800, 900)
    bare_app.show()
    viewers = quicklook(bare_app, sit_and_stare(irispy_test_files))
    raster_map = viewers["map"]
    shared = shared_toolbar(raster_map)

    def shown():
        return shared.readout.text(), shared.readout.toolTip()

    def text_at(x, y):
        return raster_map.toolbar.tools["solar:cursor_readout"].describe(x, y)

    mouse(raster_map, "motion_notify_event", 40, 12)
    whole = text_at(40, 12)
    assert whole.endswith(raster_map.state.layers[0].attribute.label)
    assert " (world)" not in whole
    assert shown() == (whole, whole)
    assert raster_map.statusBar().currentMessage() == ""
    # its end cut where the tools leave it less, but not in its tooltip, and whole again
    needs = shared.readout.fontMetrics().horizontalAdvance(whole)
    for width in (needs // 2, 2 * needs):
        bare_app.resize(bare_app.width() + width - shared.readout.width(), 900)
        qtbot.waitUntil(lambda: shared.readout.width() == width)
        text, tip = shown()
        assert tip == whole
        assert (text == whole) if width > needs else (text.endswith("…") and whole.startswith(text[:-1]))
    # another wavelength's under the still mouse
    raster_map.state.slices = (0, 0, raster_map.state.slices[2] + 1)
    qtbot.waitUntil(lambda: shown() == (text_at(40, 12), text_at(40, 12)) != (whole, whole))
    # nor over the spectrum, which has no readout, and nothing once turned off
    QtWidgets.QApplication.sendEvent(viewers["spectrum"], QEvent(QEvent.Type.Enter))
    assert shown() == ("", "")
    mouse(raster_map, "motion_notify_event", 40, 12)
    assert shown() != ("", "")
    raster_map.toolbar.actions["solar:cursor_readout"].trigger()
    assert shown() == ("", "")


def test_the_value_beside_the_toolbar_is_that_of_the_viewer_under_the_mouse(bare_app, qtbot, irispy_test_files):
    bare_app.resize(1440, 900)
    bare_app.show()
    viewers = quicklook(bare_app, sit_and_stare(irispy_test_files))
    cube = Data(label="cube", **{"Counts (world)": np.arange(3 * 20 * 20.0).reshape(3, 20, 20)})
    bare_app.data_collection.append(cube)
    first, second = (bare_app.new_data_viewer(ImageViewer, data=cube) for _ in range(2))
    qtbot.wait(20)  # their figures take the room of their toolbars
    shared = shared_toolbar(first)
    for viewer in (first, second):
        QtWidgets.QApplication.sendEvent(viewer, QEvent(QEvent.Type.Enter))
        assert shared.readout.toolTip() == ""
        mouse(viewer, "motion_notify_event", 7.2, 7.2)
        assert shared.readout.toolTip() == "147 | 7 7 | Counts (world)"  # of the position alone '(world)' is dropped
    # the first steps while the mouse is over the second, which reads the same
    first.state.slices = (1, 0, 0)
    qtbot.wait(200)
    assert shared.readout.toolTip() == "147 | 7 7 | Counts (world)"
    # another panel chosen by its title bar, beside whose tools the second's value would stay, or come back as it steps
    activate(viewers["map"])
    second.state.slices = (1, 0, 0)
    qtbot.wait(200)
    assert shared.readout.toolTip() == ""
    # nor does that of a panel turned off
    panels = panels_list(bare_app)
    mouse(viewers["spectrogram"], "motion_notify_event", 5, 5)
    assert shared.readout.toolTip() != ""
    tick(panels, viewers["spectrogram"].state.title, on=False)
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    assert shared.readout.toolTip() == ""


def test_a_viewer_moved_from_a_quicklook_s_tab_takes_its_toolbar_along(bare_app, qtbot, irispy_test_files):
    bare_app.show()
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    shared, here = shared_toolbar(viewers["map"]), bare_app.tab_widget.currentIndex()
    own = bare_app.new_data_viewer(ImageViewer, data=sji)
    assert shared_toolbar(own) is shared
    # a toolbar the user moved, enlarged and locked in another tab comes back so, however often it is moved
    bare_app.new_tab()
    bare_app.move_viewer_to_tab(own, here + 1)
    QtWidgets.QMainWindow.addToolBar(own, Qt.BottomToolBarArea, own.toolbar)
    own.toolbar.setIconSize(QSize(32, 32))
    own.toolbar.setMovable(False)
    count = own.toolbar.receivers(own.toolbar.tool_activated)
    for _ in range(2):
        bare_app.move_viewer_to_tab(own, here)
        assert shared_toolbar(own) is shared
        assert own.toolbar.iconSize().width() == 16
        bare_app.move_viewer_to_tab(own, here + 1)
        assert (own.toolbar.parentWidget(), own.toolbar.isEnabled(), shared_toolbar(own)) == (own, True, None)
        assert own.toolBarArea(own.toolbar) == Qt.BottomToolBarArea
        assert (own.toolbar.iconSize().width(), own.toolbar.isMovable()) == (32, False)
        assert own.toolbar.receivers(own.toolbar.tool_activated) == count
    assert own.toolbar.isVisible()
    shared.say("the quicklook's")
    QtWidgets.QApplication.sendEvent(own, QEvent(QEvent.Type.Enter))
    mouse(own, "motion_notify_event", 5, 5)  # its own status bar again
    assert own.statusBar().currentMessage().endswith(sji.main_components[0].label)
    assert shared.readout.toolTip() == "the quicklook's"
    # closed in the quicklook's tab, it leaves the toolbar to the panel active before it
    bare_app.move_viewer_to_tab(own, here)
    activate(viewers["spectrogram"])
    activate(own)
    own.close(warn=False)
    qtbot.waitUntil(viewers["spectrogram"].toolbar.isVisible)
    assert bare_app.tab().activeSubWindow() is viewers["spectrogram"].parent()


def test_a_result_moved_to_another_tab_lets_its_closed_quicklook_s_toolbar_go(bare_app, qtbot, irispy_test_files):
    # which stayed connected to it: each time the mouse entered its figure, the toolbar Qt had deleted raised
    raster_map = quicklook(bare_app, sit_and_stare(irispy_test_files))["map"]
    toolbar, here = weakref.ref(shared_toolbar(raster_map)), bare_app.tab_widget.currentIndex()
    menu_action(raster_map, "Light curves at the point").trigger()
    result = bare_app.viewers[-1][-1]
    bare_app.move_viewer_to_tab(result, 0)
    bare_app.close_tab(here, warn=False)
    del raster_map
    qtbot.wait(20)  # the tab is deleted
    gc.collect()
    assert toolbar() is None
    result.parent().close()  # its close box, which glue-qt does not mark it closed by
    assert result._closed


def test_reset_session_closes_a_quicklook_without_an_error(qtbot, irispy_test_files):
    # a toolbar put back in its closing viewer resized the canvas of the scatter layers already removed
    glue_solar.setup()
    app = GlueApplication()  # not given to qtbot, as Reset Session deletes it
    app.show()
    quicklook(app, sit_and_stare(irispy_test_files))
    qtbot.wait(20)  # drawn
    qtbot.addWidget(app._reset_session())
    qtbot.wait(20)


def test_a_panel_turned_off_leaves_the_toolbar_to_the_one_active_before(bare_app, qtbot, irispy_test_files):
    bare_app.show()
    viewers = quicklook(bare_app, slit_jaws(irispy_test_files))
    first, second = viewers["sji"]
    panels = panels_list(bare_app)
    assert bare_app.tab().activeSubWindow() is first.parent()  # not the Panels list, no panel then marked as the active
    activate(second)
    activate(first)
    tick(panels, "SJI 1400", on=False)
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    assert bare_app.tab().activeSubWindow() is second.parent()
    assert [viewer.toolbar.isVisible() for viewer in (first, second)] == [False, True]
    tick(panels, "SJI 2796", on=False)  # with none left it is grayed
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    assert not first.toolbar.isEnabled()
    assert not second.toolbar.isEnabled()
    tick(panels, "SJI 2796")  # the last one again, which Qt still counts as the active one
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    assert (second.toolbar.isVisible(), second.toolbar.isEnabled()) == (True, True)
    assert "border: 2px" in second.styleSheet()
    tick(panels, "SJI 2796", on=False)
    tick(panels, "SJI 1400")
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    mouse_click(first, 5, 5)
    assert (first.toolbar.isVisible(), first.toolbar.isEnabled()) == (True, True)


def test_the_point_window_fits_its_columns(bare_app, qtbot, scans):
    skip_without_a_font(bare_app)
    bare_app.resize(1600, 900)  # at 1440 pixels the readouts leave a label in Linux's wider font less than its width
    bare_app.show()  # the Point window's size
    quicklook(bare_app, [scans[0]])
    window = point_window(bare_app)
    settle(qtbot, window)
    # its label as wide as it is, not the width left
    assert window.columnWidth(0) == window.sizeHintForColumn(0) < window.viewport().width() // 3
    window.item(0, 0).setText(f"{scans[0].label} " * 10)  # a label too wide for the window
    window.parentWidget().resize(900, window.parentWidget().height())
    # the readouts whole, and the start of the label, which tells slit-jaw images of a day apart, in the width they leave
    assert window.textElideMode() == Qt.ElideRight
    assert [column for column in range(1, 7) if window.columnWidth(column) < window.sizeHintForColumn(column)] == []
    assert 0 < window.columnWidth(0) < window.sizeHintForColumn(0)
    window.refresh()
    assert window.item(0, 0).toolTip() == scans[0].label  # whole
    assert window.horizontalHeader().length() <= window.viewport().width()  # no scrolling
    window.parentWidget().resize(500, window.parentWidget().height())  # where the readouts leave it nothing
    assert window.columnWidth(0) == window.horizontalHeader().sectionSizeHint(0)


# Blink: one viewer alternating two positions, each a dataset and its slider position


def show(viewer, data, slices):
    """Show ``data`` at ``slices`` on the viewer's axes, as its options' reference data and axes and its sliders do."""
    state = viewer.state
    x, y = state.x_att.axis, state.y_att.axis
    state.reference_data = data
    state.x_att, state.y_att = data.pixel_component_ids[x], data.pixel_component_ids[y]
    state.slices = slices


def position(viewer):
    """The viewer's dataset, slices, shown axes, limits and the datasets whose layers are visible."""
    state = viewer.state
    visible = {layer.layer.data.label for layer in state.layers if layer.visible}
    limits = (state.x_min, state.x_max, state.y_min, state.y_max)
    return state.reference_data, tuple(state.slices), state.x_att.axis, state.y_att.axis, limits, visible


def blink_windows(app, qtbot, irispy_test_files):
    """
    The quicklook of 3860258481's scan 0 and its three windows, with Si IV 1403 added to the Mg II k map and set as
    its blink partner at wavelength 20; the map is back on Mg II k, zoomed in.
    """
    c2, si4, mg = windows_of(irispy_test_files, "scan")
    viewers = quicklook(app, [c2, si4, mg], window=THREE)
    raster_map = viewers["map"]
    slices = raster_map.state.slices
    raster_map.add_data(si4)
    show(raster_map, si4, (0, 0, 20))
    menu_action(raster_map, "Set blink partner here").trigger()
    show(raster_map, mg, slices)
    state = raster_map.state
    with delay_callback(state, "x_min", "x_max", "y_min", "y_max"):
        state.x_min, state.x_max, state.y_min, state.y_max = 0.5, 5.5, 20.5, 80.5
    qtbot.wait(20)
    return viewers, (c2, si4, mg)


def test_blink_alternates_two_windows_exactly(bare_app, qtbot, irispy_test_files):
    viewers, (_, si4, mg) = blink_windows(bare_app, qtbot, irispy_test_files)
    raster_map = viewers["map"]
    state = raster_map.state
    tool, blink = raster_map.toolbar.tools["solar:coordinate"], menu_action(raster_map, "Blink")

    def styles():
        return [
            (layer.stretch, layer.percentile, layer.v_min, layer.v_max)
            for layer in state.layers
            if hasattr(layer, "stretch")
        ]

    before = styles()
    zoom = (state.x_min, state.x_max, state.y_min, state.y_max)
    a = (mg, tuple(state.slices), 0, 1, zoom, {mg.label})  # Si IV 1403 hidden while Mg II k shows
    b = (si4, (0, 0, 20), 0, 1, zoom, {si4.label})
    shown = []
    tool._blink.timeout.connect(lambda: shown.append(position(raster_map)))
    blink.trigger()
    shown.insert(0, position(raster_map))  # the first flip, at once
    assert blink.isChecked()
    tool._blink.setInterval(1)
    qtbot.waitUntil(lambda: len(shown) >= 6)
    blink.trigger()
    assert not tool._blink.isActive()
    assert not blink.isChecked()
    assert shown == [(b, a)[i % 2] for i in range(len(shown))]
    # each layer keeps its stretch and limits, and both windows' layers show again
    assert styles() == before
    assert position(raster_map)[-1] == {si4.label, mg.label}
    assert raster_map.toolbar.active_tool.tool_id == "image:point_selection"
    # a new partner mid-blink stops it, showing the window left
    blink.trigger()
    menu_action(raster_map, "Set blink partner here").trigger()
    assert not tool._blink.isActive()
    assert position(raster_map)[-1] == {si4.label, mg.label}


def test_a_blink_keeps_per_frame_limits(bare_app, qtbot, irispy_test_files):
    # the window left takes its whole cube's limits, as glue would take them at the other's slices, and its
    # per-frame limits again as it comes back
    viewers, (_, si4, mg) = blink_windows(bare_app, qtbot, irispy_test_files)
    raster_map = viewers["map"]
    state, tool = raster_map.state, raster_map.toolbar.tools["solar:coordinate"]
    raster_map.toolbar.actions["solar:per_frame_limits"].trigger()  # on Mg II k
    [layer] = [layer for layer in state.layers if layer.layer is mg]
    limits = (layer.v_min, layer.v_max)
    tool._blink.setInterval(60_000)  # no tick of its own between the flips by hand, however slow the machine
    blink = menu_action(raster_map, "Blink")
    blink.trigger()
    assert (state.reference_data, layer.stretch_global) == (si4, True)
    tool._flip()
    assert (state.reference_data, layer.stretch_global, (layer.v_min, layer.v_max)) == (mg, False, limits)
    assert raster_map.toolbar.tools["solar:per_frame_limits"].checked
    blink.trigger()


def test_a_blink_leaves_hidden_the_layers_the_user_hid(bare_app):
    a, b = (Data(label=label, flux=np.zeros((5, 12, 16))) for label in "ab")
    bare_app.data_collection.extend([a, b])
    viewer = image(bare_app, a, 2, 1)
    viewer.add_data(b)
    bare_app.data_collection.new_subset_group("s", a.pixel_component_ids[2] > 3)
    state, tool = viewer.state, viewer.toolbar.tools["solar:coordinate"]

    def ticked():
        return [layer.layer.label for layer in state.layers if layer.visible]

    assert ticked() == ["a", "b", "s", "s"]
    for layer in state.layers[2:]:
        layer.visible = False  # the subset's layer of each dataset, as unticked in the layer list
    menu_action(viewer, "Set blink partner here").trigger()
    show(viewer, b, (0, 0, 0))
    tool._blink.setInterval(60_000)  # no tick of its own between the flips by hand, however slow the machine
    blink = menu_action(viewer, "Blink")
    blink.trigger()
    assert (state.reference_data, ticked()) == (a, ["a"])
    tool._flip()
    assert (state.reference_data, ticked()) == (b, ["b"])
    blink.trigger()  # the stop shows the dataset the last flip hid, and no more
    assert ticked() == ["a", "b"]


def test_what_moves_on_a_blink(bare_app, qtbot, irispy_test_files):
    viewers, (_, si4, mg) = blink_windows(bare_app, qtbot, irispy_test_files)
    raster_map = viewers["map"]
    tool, coord = raster_map.toolbar.tools["solar:coordinate"], coordinator(bare_app.data_collection)
    wavelength = raster_map.state.slices[2]
    master = coord._master(describe.observation_key(mg))

    def flip():
        tool._flip()
        assert not coord._timer.isActive()  # no time sync, and the map does not join the point

    # the map alone, on the partner's window and wavelength and back; the point, the panels and the master stay
    assert changes(bare_app, qtbot, viewers, flip) == {"map": (None, None, 20)}
    assert raster_map.state.reference_data is si4
    assert changes(bare_app, qtbot, viewers, flip) == {"map": (None, None, wavelength)}
    assert raster_map.state.reference_data is mg
    assert coord._master(describe.observation_key(mg)) is master


def test_blink_in_one_cube(bare_app, qtbot, irispy_test_files):
    *_, mg = windows_of(irispy_test_files, "scan")
    viewers = quicklook(bare_app, [mg])
    raster_map, spectrogram = viewers["map"], viewers["spectrogram"]
    state = raster_map.state
    wavelength = state.slices[2]
    slide(raster_map, 2, 10)
    menu_action(raster_map, "Set blink partner here").trigger()
    slide(raster_map, 2, wavelength)
    limits = (state.x_min, state.x_max, state.y_min, state.y_max)
    slider = raster_map.options_widget().slice_helper._sliders[2]
    tool = raster_map.toolbar.tools["solar:coordinate"]
    tool._blink.setInterval(60_000)  # no tick of its own between the flips by hand, however slow the machine
    # the wavelength slider alone, the same widget, as a frame slider would in a blink in time
    assert changes(bare_app, qtbot, viewers, menu_action(raster_map, "Blink").trigger) == {"map": (None, None, 10)}
    assert changes(bare_app, qtbot, viewers, tool._flip) == {"map": (None, None, wavelength)}
    assert raster_map.options_widget().slice_helper._sliders[2] is slider
    assert (state.x_min, state.x_max, state.y_min, state.y_max) == limits
    menu_action(raster_map, "Blink").trigger()
    # a blink of the spectrogram's step leaves the point, which its slider would move
    tool = spectrogram.toolbar.tools["solar:coordinate"]
    assert spectrogram.state.slices[0] != 2
    tool.partner = (mg, (2, *spectrogram.state.slices[1:]))
    assert changes(bare_app, qtbot, viewers, tool._flip) == {"spectrogram": (2, None, None)}


def test_blink_in_time(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app, [raster, sji])
    [sji_viewer] = viewers["sji"]
    lead(sji_viewer)
    sji_viewer.state.slices = (10, 0, 0)
    menu_action(sji_viewer, "Set blink partner here").trigger()
    sji_viewer.state.slices = (40, 0, 0)
    qtbot.wait(20)
    tool = sji_viewer.toolbar.tools["solar:coordinate"]
    tool._blink.setInterval(60_000)  # no tick of its own between the flips by hand, however slow the machine
    # two frames of the time master: its frame alone, the raster staying at frame 40's time
    assert changes(bare_app, qtbot, viewers, menu_action(sji_viewer, "Blink").trigger) == {"sji0": (10, None, None)}
    assert changes(bare_app, qtbot, viewers, tool._flip) == {"sji0": (40, None, None)}
    assert changes(bare_app, qtbot, viewers, tool._flip) == {"sji0": (10, None, None)}
    menu_action(sji_viewer, "Blink").trigger()
    assert not tool._blink.isActive()


def test_a_blink_of_two_wavelengths_stays_at_one_scan(bare_app, qtbot, scans):
    # F moved the scan shown alone: the next flip showed the scan before, and the map was left a scan behind the others
    viewers = quicklook(bare_app, [scans[1]])
    raster_map, spectrogram = viewers["map"], viewers["spectrogram"]
    state, tool = raster_map.state, raster_map.toolbar.tools["solar:coordinate"]
    wavelength = state.slices[3]
    slide(raster_map, 3, 10)
    menu_action(raster_map, "Set blink partner here").trigger()
    slide(raster_map, 3, wavelength)
    tool._blink.setInterval(60_000)  # no tick of its own between the flips by hand, however slow the machine
    menu_action(raster_map, "Blink").trigger()
    for scan in (1, 2):
        press(raster_map, Qt.Key_F)
        qtbot.wait(20)
        assert spectrogram.state.slices[0] == scan
        shown = [(state.slices[0], state.slices[3])]
        for _ in range(2):
            tool._flip()
            shown.append((state.slices[0], state.slices[3]))
        assert {each[0] for each in shown} == {scan}
        assert {each[1] for each in shown} == {10, wavelength}
    menu_action(raster_map, "Blink").trigger()
    # also begun at the partner's own position, the wavelength moved since
    menu_action(raster_map, "Set blink partner here").trigger()
    menu_action(raster_map, "Blink").trigger()
    press(raster_map, Qt.Key_S)
    tool._flip()
    press(raster_map, Qt.Key_D)
    tool._flip()
    assert state.slices[0] == spectrogram.state.slices[0] == 1
    menu_action(raster_map, "Blink").trigger()


def test_a_blink_of_two_windows_stays_at_one_scan(bare_app, qtbot, irispy_test_files):
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    main, other = raster_data(files, ["C II 1336", "Si IV 1403"], stack=True)
    bare_app.data_collection.extend([main, other])
    viewers = quicklook(bare_app, [main])
    raster_map, wavelength = viewers["map"], viewers["map"].state.slices[3]
    raster_map.add_data(other)
    show(raster_map, other, (0, 0, 0, wavelength + 3))
    menu_action(raster_map, "Set blink partner here").trigger()
    show(raster_map, main, (0, 0, 0, wavelength))
    qtbot.wait(20)
    tool = raster_map.toolbar.tools["solar:coordinate"]
    tool._blink.setInterval(60_000)
    menu_action(raster_map, "Blink").trigger()
    for scan in (1, 2):
        press(raster_map, Qt.Key_F)
        qtbot.wait(20)
        assert viewers["spectrogram"].state.slices[0] == scan
        for _ in range(2):
            tool._flip()
            at = wavelength if raster_map.state.reference_data is main else wavelength + 3
            assert (raster_map.state.slices[0], raster_map.state.slices[3]) == (scan, at)
    menu_action(raster_map, "Blink").trigger()


def test_blink_two_slit_jaw_channels_in_playback(bare_app, qtbot, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    mg = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_2796_t000")))
    viewers = quicklook(bare_app, [raster, sji, mg])
    sji_viewer = viewers["sji"][0]
    sji_viewer.add_data(mg)
    show(sji_viewer, mg, (0, 0, 0))
    menu_action(sji_viewer, "Set blink partner here").trigger()
    show(sji_viewer, sji, (0, 0, 0))
    qtbot.wait(20)
    state, tool = sji_viewer.state, sji_viewer.toolbar.tools["solar:coordinate"]

    def styles():
        return [
            (layer.layer.label, layer.stretch, layer.v_min, layer.v_max)
            for layer in state.layers
            if hasattr(layer, "stretch")
        ]

    tool._blink.setInterval(60_000)  # no tick of its own between the flips by hand, however slow the machine
    menu_action(sji_viewer, "Blink").trigger()
    zoom, before = (state.x_min, state.x_max, state.y_min, state.y_max), styles()
    times, left = raster[raster.id["Time"]][:, 0, 0], {}
    # a step of the raster's playback, the time master, then a flip each way: SJI 1400 and 2796 at frames 20 and 20,
    # each nearest the master's time rather than where the blink left it, still 20 and 30 at exposure 93, more than
    # half its cadence from any of SJI 1400, then 27 and 26
    for exposure in (60, 93, 81):
        slide(viewers["spectrogram"], 0, exposure)
        qtbot.wait(20)
        crosses = []
        for _ in range(2):
            tool._flip()
            data = state.reference_data
            frames = data[data.id["Time"]][:, 0, 0]
            nearest = expected_nearest(times[exposure], frames)
            if abs(frames[nearest] - times[exposure]) <= describe.half_cadence(frames):
                left[data] = nearest
            assert state.slices[0] == left[data]
            assert (state.x_min, state.x_max, state.y_min, state.y_max) == zoom
            crosses.append(tool._marker.get_xydata()[0])
        # the raster point drawn on each channel within a pixel of the other, in frames of one time
        assert (np.hypot(*np.subtract(*crosses)) < 1) == (exposure != 93)
    # each channel keeps its own stretch and color limits
    assert styles() == before
    # a collapse over the frames stays, and a partner without times, such as a ratio of the channels, keeps its frame
    tool.partner = (sji, (AggregateSlice(slice(0, 4), 2, np.nansum), 0, 0), *tool.partner[2:])  # and its layers
    tool._flip()
    assert isinstance(state.slices[0], AggregateSlice)
    ratio = Data(ratio=np.ones(sji.shape), coords=sji.coords, label="ratio")
    ratio.meta.update(OBSID=sji.meta["OBSID"], STARTOBS=sji.meta["STARTOBS"])
    bare_app.data_collection.append(ratio)
    sji_viewer.add_data(ratio)
    tool.partner = (ratio, (5, 0, 0))
    tool._flip()
    assert state.reference_data is ratio
    assert state.slices[0] == 5


def test_blink_interval(app, scans):
    scan, _ = scans
    app.data_collection.append(scan)
    raster_map = image(app, scan, 0, 1)
    tool = raster_map.toolbar.tools["solar:coordinate"]
    intervals = menu_action(raster_map, "Blink interval").menu().actions()
    assert [action.text() for action in intervals] == ["0.25 s", "0.5 s", "1 s", "2 s"]
    assert [action.isChecked() for action in intervals] == [False, True, False, False]
    assert tool._blink.interval() == 500
    menu_action(raster_map, "Set blink partner here").trigger()
    menu_action(raster_map, "Blink").trigger()
    intervals[0].trigger()  # while it blinks
    assert (tool._blink.interval(), tool._blink.isActive()) == (250, True)
    assert [action.isChecked() for action in intervals] == [True, False, False, False]
    intervals[3].trigger()
    assert tool._blink.interval() == 2000
    assert [action.isChecked() for action in intervals] == [False, False, False, True]


def test_blink_stops_when_its_viewer_closes(bare_app, qtbot, monkeypatch, irispy_test_files):
    viewers, _ = blink_windows(bare_app, qtbot, irispy_test_files)
    raster_map = viewers["map"]
    tool = raster_map.toolbar.tools["solar:coordinate"]
    flips = []
    tool._blink.timeout.connect(lambda: flips.append(1))
    menu_action(raster_map, "Blink").trigger()
    tool._blink.setInterval(1)
    qtbot.waitUntil(lambda: len(flips) >= 2)
    # a close canceled at glue-qt's confirmation leaves it blinking
    raster_map._warn_close = True
    monkeypatch.setattr(raster_map, "_confirm_close", lambda: False)
    assert not raster_map._mdi_wrapper.close()
    assert tool._blink.isActive()
    raster_map.close(warn=False)
    assert not tool._blink.isActive()
    flipped = len(flips)
    qtbot.wait(20)
    assert len(flips) == flipped


def test_blink_stops_when_the_partner_goes(bare_app, qtbot, monkeypatch, irispy_test_files):
    viewers, (c2, si4, mg) = blink_windows(bare_app, qtbot, irispy_test_files)
    raster_map = viewers["map"]
    tool, blink = raster_map.toolbar.tools["solar:coordinate"], menu_action(raster_map, "Blink")
    a = position(raster_map)[:-1]
    blink.trigger()
    tool._flip()  # Mg II k again, against Si IV 1403
    bare_app.data_collection.remove(si4)
    tool._blink.setInterval(1)
    qtbot.waitUntil(lambda: not tool._blink.isActive())
    assert not blink.isChecked()
    assert position(raster_map) == (*a, {mg.label})
    # Blink with no partner says why
    shown = refusals(monkeypatch)
    blink.trigger()
    assert shown == ["Could not blink\nChoose 'Set blink partner here' first, at the position to blink against."]
    assert not blink.isChecked()
    # a shown window removed: glue shows the partner's, which the blink had hidden, and the blink stops showing it
    raster_map.add_data(c2)
    show(raster_map, c2, (0, 0, 5))
    menu_action(raster_map, "Set blink partner here").trigger()
    show(raster_map, mg, a[1])
    blink.trigger()
    assert raster_map.state.reference_data is c2
    bare_app.data_collection.remove(c2)
    qtbot.waitUntil(lambda: not tool._blink.isActive())
    assert not blink.isChecked()
    assert raster_map.state.reference_data is mg
    assert all(layer.visible for layer in raster_map.state.layers)
