"""The toolbar's tools and menus, the readout and the keys (`glue_solar.tools`)."""

import inspect
import re
import runpy
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import matplotlib
import numpy as np
import pytest
from echo import delay_callback
from glue.config import viewer_tool
from glue.core import Data
from glue.core.data_factories import load_data
from glue.core.link_helpers import LinkSame
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue.viewers.image.state import AggregateSlice
from glue_qt.app.application import GlueApplication
from glue_qt.config import keyboard_shortcut
from glue_qt.viewers.histogram import HistogramViewer
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.image.profile_viewer_tool import ProfileViewerTool
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.profile.profile_tools import COLLAPSE_FUNCS
from glue_qt.viewers.scatter import ScatterViewer
from matplotlib.backend_bases import MouseEvent, key_press_handler
from matplotlib.backends.backend_qt import NavigationToolbar2QT
from matplotlib.lines import Line2D
from matplotlib.text import Text
from qtpy.QtCore import Qt
from qtpy.QtGui import QCursor, QKeySequence
from qtpy.QtTest import QTest
from qtpy.QtWidgets import QInputDialog, QToolBar

import astropy.units as u
from astropy.coordinates import angular_separation
from astropy.io import fits
from astropy.visualization.wcsaxes import WCSAxes
from astropy.wcs import WCS

from sunpy.coordinates import get_earth

import glue_solar
from glue_solar import glue_patches, tools
from glue_solar.conftest import find_irispy_test_file, int16_copy
from glue_solar.quicklook import QuicklookImageViewer
from glue_solar.regrid import rebin
from glue_solar.sources.loaders.iris import image_data, raster_data
from glue_solar.sources.maps import read_sunpy_map
from glue_solar.sources.moments import line_moments
from glue_solar.sources.sst import sst_data
from glue_solar.tests.helpers import mouse, press, restore
from glue_solar.tests.test_cube_quicklook import spectral_cube
from glue_solar.tests.test_lazy import SJI
from glue_solar.tests.test_plugin import SCANNING, SIT_AND_STARE
from glue_solar.tests.test_sst import write_sst_cube
from glue_solar.tools import sky_length


def test_frame_time_tool_follows_the_sliders(app, irispy_test_files):
    sji = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    sji = load_data(str(sji))
    app.data_collection.append(sji)
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    tool = viewer.toolbar.tools["solar:frame_time"]
    stamp = [np.datetime_as_string(t, unit="ms") for t in sji["Time"][:, 0, 0]]
    clock = [time[11:19] for time in stamp]  # the time of day, the date and milliseconds in the tooltip
    exposure = sji["Exposure time"][:, 0, 0]

    viewer.state.slices = (5, 0, 0)
    assert tool.label.text() == f"{clock[5]} · exp {exposure[5]:.4g} s"
    # the whole line too, whose end a slit-jaw panel beside three others cuts
    assert tool.label.toolTip().startswith(f"{tool.label.text()}\n{stamp[5]} UTC\n")
    assert f"PZT offset {sji.meta['PZT x offset'][5]:.2f}″, {sji.meta['PZT y offset'][5]:.2f}″" in tool.label.toolTip()

    viewer.state.x_att = sji.pixel_component_ids[0]  # exposure against slit spans the whole sequence
    shortest, longest = f"{exposure.min():.4g}", f"{exposure.max():.4g}"
    span = shortest if shortest == longest else f"{shortest}–{longest}"
    assert tool.label.text() == f"{clock[0]} – {clock[-1]} · exp {span} s"
    # no single frame, so no pointing
    assert tool.label.toolTip() == f"{tool.label.text()}\n{stamp[0]} – {stamp[-1]} UTC"

    # the button leaves the mouse mode on, which glue-qt ends for a plain button
    viewer.toolbar.active_tool = "image:point_selection"
    pixel, button = viewer.toolbar.active_tool, viewer.toolbar.actions["solar:frame_time"]
    button.trigger()
    assert (tool.label.isHidden(), viewer.toolbar.active_tool) == (True, pixel)
    button.trigger()
    assert (tool.label.isHidden(), viewer.toolbar.active_tool) == (False, pixel)

    # Any loader's datetime component will do, whatever it is called
    still = Data(label="still", flux=np.zeros((4, 5)), obs_date=np.full((4, 5), np.datetime64("2020-01-01T12:00:00")))
    app.data_collection.append(still)
    other = app.new_data_viewer(ImageViewer, data=still)
    assert other.toolbar.tools["solar:frame_time"].label.text() == "12:00:00"
    other.figure.canvas.draw()  # WCSAxes only formats positions once drawn
    assert other.axes.format_coord(1, 1).endswith(" (world) · 2020-01-01T12:00:00.000 UTC")  # the mouse-over readout


def test_the_frame_time_says_that_a_frame_holds_no_data(app, tmp_path, irispy_test_files):
    # the last hour's frames of an AIA cutout drew blank under a time and an exposure time as any other's
    path = int16_copy(find_irispy_test_file(irispy_test_files, SJI), tmp_path / SJI, [0])
    with fits.open(path, mode="update", do_not_scale_image_data=True) as hdul:
        hdul[0].data[-2:] = -32768  # the fill value, -200
        hdul[0].data[-1, 3, 4] = 0
    sji = load_data(str(path))
    for data in (sji, rebin(sji, (1, 2, 2))):  # rebinned, held as numbers with NaN in place of the fill value
        app.data_collection.append(data)
        viewer = app.new_data_viewer(ImageViewer, data=data)
        label = viewer.toolbar.tools["solar:frame_time"].label
        for back, said in ((3, False), (2, True), (1, False)):
            viewer.state.slices = (data.shape[0] - back, 0, 0)
            assert (" · no data" in label.text()) == said


@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")  # glue's Collapse of the NaN beside the image
def test_an_empty_collapse_range_draws_and_keeps_the_frame_time(app):
    installed = AggregateSlice.__init__ is glue_patches.aggregate_slice_init
    assert installed == glue_patches.needs_empty_collapse_workaround()  # probes glue's own image buffer
    when = np.full((4, 5, 6), np.datetime64("2020-01-01T12:00:00"))
    cube = Data(label="cube", flux=np.arange(120.0).reshape(4, 5, 6), obs_date=when)
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    viewer.state.slices = (AggregateSlice(slice(2, 2), 2, np.nanmean), 0, 0)  # a Profile Collapse inside sample 2
    viewer.figure.canvas.draw()  # glue alone raises here, and in every later draw
    assert viewer.state.slices[0].slice == slice(2, 3)
    assert viewer.toolbar.tools["solar:frame_time"].label.text() == "12:00:00"


def test_readout_gives_arcsec_only_where_wcsaxes_shows_arcsec(app):
    import sunpy.data.test

    # an AIA map, whose FITS WCS gives a longitude just west of 0 as nearly 360°
    aia = read_sunpy_map(sunpy.data.test.get_test_filepath("aia_171_level1.fits"))
    app.data_collection.append(aia)
    viewer = app.new_data_viewer(ImageViewer, data=aia)
    viewer.figure.canvas.draw()
    for x in (2, 100):  # east and west of 0
        position = aia.coords.pixel_to_world(x, 60)
        assert viewer.axes.format_coord(x, 60) == (
            f'lon {position.Tx.arcsec:.2f}" lat {position.Ty.arcsec:.2f}" (world)'
        )
    # a right ascension and a Carrington longitude keep WCSAxes' own text
    for ctype in (("RA---TAN", "DEC--TAN"), ("CRLN-CEA", "CRLT-CEA")):
        wcs = WCS(naxis=2)
        wcs.wcs.ctype, wcs.wcs.crval = ctype, (150, 2)
        image = Data(label=ctype[0], flux=np.zeros((10, 10)), coords=wcs)
        app.data_collection.append(image)
        viewer = app.new_data_viewer(ImageViewer, data=image)
        viewer.figure.canvas.draw()
        assert viewer.axes.format_coord(3, 4) == viewer.axes._display_world_coords(3, 4)  # WCSAxes' readout


def test_readout_gives_every_wavelength_in_angstrom_and_the_time_once(app, tmp_path):
    cube, _ = spectral_cube(tmp_path / "cube.fits", (3, 1, 5, 6, 7))  # which astropy gives in meters, without UTC times
    write_sst_cube(tmp_path / "sst.fits")  # in nm
    sst = sst_data(tmp_path / "sst.fits")
    shown = {cube: ["6562.600 Å time 10 s (world)"], sst: ["6562.700 Å (world)", "2021-09-05T00:21:00.250 UTC"]}
    for data, texts in shown.items():
        app.data_collection.append(data)
        viewer = app.new_data_viewer(ImageViewer, data=data)
        wavelength, time = data.ndim - 3, 0
        viewer.state.x_att, viewer.state.y_att = data.pixel_component_ids[wavelength], data.pixel_component_ids[time]
        viewer.figure.canvas.draw()
        parts = viewer.axes.format_coord(1, 1).split(" · ")
        assert [part for part in parts if "km / s" not in part] == texts


def test_cursor_readout_shows_position_and_value(app, qtbot, irispy_test_files):
    sji = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    sji = load_data(str(sji))
    app.data_collection.append(sji)
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    tool = viewer.toolbar.tools["solar:cursor_readout"]
    icons = [t.icon for t in viewer.toolbar.tools.values()]
    assert all(icons.count(viewer.toolbar.tools[t].icon) == 1 for t in ("solar:frame_time", "solar:cursor_readout"))
    canvas = viewer.axes.figure.canvas
    canvas.draw()  # WCSAxes only formats positions once drawn

    def move_to(x, y):
        event = MouseEvent("motion_notify_event", canvas, *viewer.axes.transData.transform((x, y)))
        canvas.callbacks.process("motion_notify_event", event)
        return event

    event = move_to(10, 20)
    message = viewer.statusBar().currentMessage()
    assert message == tool.describe(event.xdata, event.ydata)
    name = viewer.layers[0].state.attribute
    where = viewer.axes.format_coord(event.xdata, event.ydata)
    # the value first, which a narrow panel's frame time does not cut off, and the attribute last
    unit = sji.get_component(name).units
    assert unit
    assert message == f"{float(sji[name, (0, 20, 10)]):.6g} {unit} | {where} | {name.label}"
    viewer.state.slices = (5, 0, 0)
    assert tool.describe(10, 20).startswith(f"{float(sji[name, (5, 20, 10)]):.6g} {unit} | ")
    assert tool.describe(-3, 20) == viewer.axes.format_coord(-3, 20)  # outside the image: position only
    status = viewer.statusBar().currentMessage
    qtbot.waitUntil(lambda: status() == tool.describe(event.xdata, event.ydata) != message)  # under the still mouse
    viewer.set_status("another tool's")
    viewer.state.slices = (6, 0, 0)
    qtbot.wait(150)
    assert viewer.statusBar().currentMessage() == "another tool's"

    viewer.toolbar.active_tool = "image:point_selection"
    pixel, button = viewer.toolbar.active_tool, viewer.toolbar.actions["solar:cursor_readout"]
    button.trigger()  # hide, leaving the mouse mode on
    assert viewer.toolbar.active_tool is pixel
    assert viewer.statusBar().currentMessage() == ""
    move_to(10, 20)
    assert viewer.statusBar().currentMessage() == ""
    button.trigger()  # show again
    assert viewer.toolbar.active_tool is pixel
    event = move_to(10, 20)
    assert viewer.statusBar().currentMessage() == tool.describe(event.xdata, event.ydata) != ""

    # Attributes not named after their dataset are named in the readout
    still = Data(label="still", flux=np.full((4, 5), 3.5))
    app.data_collection.append(still)
    other = app.new_data_viewer(ImageViewer, data=still)
    text = other.toolbar.tools["solar:cursor_readout"].describe(1, 1)
    assert text == f"3.5 | {other.axes.format_coord(1, 1)} | flux"


@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_the_save_menu_offers_glue_s_python_script_only_where_it_runs(app, monkeypatch, tmp_path, scan_path):
    monkeypatch.chdir(tmp_path)  # the script finds its data beside it

    def offered(viewer):
        menu = viewer.toolbar.widgetForAction(viewer.toolbar.actions["save"]).menu()
        menu.aboutToShow.emit()  # as it opens
        shown = [entry.text() for entry in menu.actions() if entry.isVisible()]
        assert shown[0] == "Save plot to file"
        if isinstance(viewer, ImageViewer | ProfileViewer):
            assert shown[-1] in ("Save frames or movie…", "Save profiles as ECSV…")
        return "Save Python script to reproduce plot" in shown

    def tried(viewer):
        """Whether the script is offered, and whether it runs: if always, glue fixed it and `tools._ScriptTool` can go."""
        viewer.export_as_script("plot.py")
        try:
            runpy.run_path("plot.py")
        except Exception:
            return offered(viewer), False
        return offered(viewer), True

    cube = Data(label="cube", flux=np.arange(60.0).reshape(3, 4, 5))
    times = Data(label="times", when=np.datetime64("2021-09-05", "ns") + np.arange(5) * np.timedelta64(1, "s"))
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.extend([cube, times, raster])

    def check(cls, data, expected, **state):
        viewer = app.new_data_viewer(cls, data=data)
        for name, value in state.items():
            setattr(viewer.state, name, value)
        assert tried(viewer) == (expected, expected), (cls, data.label, state)
        return viewer

    for cls in (ImageViewer, ProfileViewer, ScatterViewer, HistogramViewer):
        check(cls, cube, True)
    check(ImageViewer, cube, False, slices=(AggregateSlice(slice(0, 3), 1, tools._band_mean), 0, 0))
    check(ScatterViewer, times, False, x_att=times.id["when"])
    check(ProfileViewer, raster, True)
    check(HistogramViewer, raster, False)
    image = check(ImageViewer, raster, False)
    image.layers[0].state.cmap = matplotlib.colormaps["gray"]  # which matplotlib has, unlike IRIS's own
    assert tried(image) == (True, True)
    image.state.x_axislabel = "Exposure\n00:18:37 – 05:07:31 UTC"  # as a sit-and-stare's
    assert tried(image) == (False, False)
    spectrum = check(ProfileViewer, cube, True)
    point = PixelSubsetState(cube, [slice(None), slice(1, 2), slice(2, 3)])
    app.data_collection.new_subset_group("Point", point)
    assert len(spectrum.layers) == 2
    assert tried(spectrum) == (False, False)
    spectrum.layers[-1].visible = False
    assert tried(spectrum) == (True, True)


def test_toolbar_menus_hold_the_mouse_modes_and_display_tools(app, qtbot, monkeypatch):
    # the band dialog picks 5 wavelength pixels, then 1
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (args[3][1 - args[4]], True))
    wcs = WCS(naxis=3)
    wcs.wcs.ctype[2] = "WAVE"  # along the slider, for the band
    times = np.full((3, 4, 5), np.datetime64("2013-09-02T16:39:35"))  # for the frame time, after the flux
    cube = Data(label="cube", flux=np.arange(60.0).reshape(3, 4, 5), time=times, coords=wcs)
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    toolbar = viewer.toolbar
    assert len(QToolBar.actions(toolbar)) <= 20  # of 26 buttons before, which needed a viewer 1200 px wide
    assert "slice" not in toolbar.tools  # glue-qt's Slice Extraction: Path diagram is the one path tool
    # glue-solar's buttons right after glue's Home, Pan and Zoom, so that a narrow viewer hides glue's tools first
    ids = {id(action): tool_id for tool_id, action in toolbar.actions.items()}
    order = [ids.get(id(action)) for action in QToolBar.actions(toolbar)]
    ours = ["solar:follow_lock", "solar:modes", "solar:coordinate", "solar:view"]
    assert order[: len(ours) + 5] == ["save", "window", "mpl:home", "mpl:pan", "mpl:zoom", *ours]
    # every menu button's tooltip and its entries' show on hover, glue's Save and Window too, and glue's Profile
    # viewer button gets one
    for menu in ("save", "window", "solar:modes", "solar:coordinate", "solar:view"):
        button = toolbar.widgetForAction(toolbar.actions[menu])
        assert button.toolTip() == toolbar.tools[menu].tool_tip
        assert button.menu().toolTipsVisible()
    assert toolbar.actions["profile-viewer"].toolTip() == ProfileViewerTool.tool_tip != ""

    def entries(menu):
        """Every entry of ``menu`` and of its submenus, and whether each menu shows tooltips."""
        for entry in menu.actions():
            yield entry, menu.toolTipsVisible()
            if entry.menu() is not None:
                yield from entries(entry.menu())

    for menu in ours[1:]:
        for entry, tips in entries(toolbar.widgetForAction(toolbar.actions[menu]).menu()):
            assert tips
            assert entry.toolTip() not in ("", entry.text())  # glue-qt's default tooltip, the text
    # glue-solar's save entries after glue's
    save = toolbar.widgetForAction(toolbar.actions["save"]).menu()
    assert [entry.text() for entry in save.actions()][-2:] == [
        "Save Python script to reproduce plot",
        "Save frames or movie…",
    ]
    menus = {}
    for menu in ("solar:modes", "solar:view"):
        menus[menu] = toolbar.widgetForAction(toolbar.actions[menu]).menu()
        # each tool's entry, by its id as for a button, and Path diagram's path entries
        entries = [toolbar.actions[tool] for tool in ImageViewer.subtools[menu]]
        extra = ["Save path as ECSV…", "Open path from ECSV…", "Path from points…", "Path on other data…"]
        extra = extra if menu == "solar:modes" else []
        assert menus[menu].actions()[: len(entries)] == entries
        assert [entry.text() for entry in menus[menu].actions()[len(entries) :]] == extra

    # the mouse modes, checked while on, the crosshair, Slope and saving a path on a path diagram only, placing one
    # on other data once one is drawn, and Path diagram's L
    shown = [entry.isVisible() for entry in menus["solar:modes"].actions()]
    assert shown == [True, True, False, False, False, True, True, False]  # typed points as opened ones
    toolbar.active_tool = "image:point_selection"
    measure = toolbar.actions["solar:measure"]
    measure.trigger()
    assert (toolbar.active_tool, measure.isChecked()) == (toolbar.tools["solar:measure"], True)
    toolbar.active_tool = "image:point_selection"
    assert not measure.isChecked()
    app.show()
    toolbar.setFocus()
    qtbot.waitUntil(toolbar.hasFocus)  # as a button's key, while the toolbar has the keyboard
    QTest.keyClick(toolbar, Qt.Key_L)
    assert (toolbar.active_tool, toolbar.actions["solar:path"].isChecked()) == (toolbar.tools["solar:path"], True)

    # the display tools, checked while on, leaving the mouse mode on
    toolbar.active_tool = "image:point_selection"
    pixel = toolbar.active_tool
    for tool_id in ImageViewer.subtools["solar:view"]:
        if tool_id in ("solar:physical_aspect", "solar:raster_overlays", "solar:field_of_view", "solar:dkist_footprints"):
            continue  # offered on the sky, or with data of the viewer's observation or DKIST data, as their tests check
        tool, entry = toolbar.tools[tool_id], toolbar.actions[tool_id]
        assert entry.isCheckable()
        for _ in range(2):
            was = getattr(tool, "checked", None)
            entry.trigger()
            menus["solar:view"].aboutToShow.emit()
            assert toolbar.active_tool is pixel
            if entry.isCheckable():
                assert entry.isChecked() == tool.checked != was
    # the band only while the wavelength has a slider
    viewer.state.x_att = cube.pixel_component_ids[0]
    assert not toolbar.actions["solar:band"].isEnabled()
    viewer.state.x_att = cube.pixel_component_ids[2]
    assert toolbar.actions["solar:band"].isEnabled()

    # no L while Path diagram is off, as on a 2D image, which has no wavelength band or time either
    still = Data(label="still", flux=np.ones((4, 5)))
    app.data_collection.append(still)
    viewer.add_data(still)
    viewer.state.reference_data = still
    assert not toolbar.actions["solar:path"].isEnabled()
    assert not toolbar.actions["solar:band"].isEnabled()
    assert not toolbar.actions["solar:frame_time"].isEnabled()
    QTest.keyClick(toolbar, Qt.Key_L)
    assert toolbar.active_tool is pixel


def test_a_menu_entry_leaves_an_unfinished_path_and_its_mouse_modes_hint(app):
    cube = Data(label="cube", flux=np.arange(60.0).reshape(3, 4, 5))
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    toolbar = viewer.toolbar
    toolbar.active_tool = "solar:path"
    path = toolbar.active_tool
    for x, y in ((1, 1), (3, 2)):  # two vertices, and no Enter yet
        mouse(viewer, "button_press_event", x, y)
        mouse(viewer, "button_release_event", x, y)
    drawn = np.array(path.roi().to_polygon())
    assert drawn.shape == (2, 2)
    for tool_id in ("solar:hide_axes", "solar:clear_point"):  # an entry of the View menu, and of the Coordinate menu
        toolbar.actions[tool_id].trigger()
        assert toolbar.active_tool is path
        np.testing.assert_array_equal(path.roi().to_polygon(), drawn)
        assert viewer.statusBar().currentMessage() == path.status_tip


def margins(viewer):
    """The colors the canvas draws left of and below the viewer's axes, where WCSAxes puts its ticks and labels."""
    viewer.figure.canvas.draw()
    rgba = np.asarray(viewer.figure.canvas.buffer_rgba())
    box = viewer.axes.get_window_extent()
    left, below = rgba[:, : max(int(box.x0) - 2, 0)], rgba[rgba.shape[0] - int(box.y0) + 2 :]
    return {tuple(color) for part in (left, below) for color in part.reshape(-1, 4)}


def test_hide_axes(app, qtbot, monkeypatch, irispy_test_files):
    from astropy.visualization.wcsaxes.coordinate_helpers import CoordinateHelper

    from glue_solar.tests.helpers import mouse

    sji = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    sji = load_data(str(sji))
    app.data_collection.append(sji)
    shown, hidden = (app.new_data_viewer(ImageViewer, data=sji) for _ in range(2))
    assert (hidden.state.show_axes, hidden.axes.axison) == (True, True)  # glue's default for a new viewer
    hidden.state.show_axes = False  # as 'Hide axes' sets it
    assert (shown.state.show_axes, shown.axes.axison, hidden.axes.axison) == (True, True, False)
    placed = Counter()
    update_ticks = CoordinateHelper._update_ticks

    def counted(self):
        placed[self.parent_axes] += 1
        return update_ticks(self)

    monkeypatch.setattr(CoordinateHelper, "_update_ticks", counted)
    for frame in (0, 5):
        for viewer in (shown, hidden):
            viewer.state.slices = (frame, 0, 0)
            placed.clear()
            viewer.figure.canvas.draw()
            assert (placed[viewer.axes] > 0) == viewer.state.show_axes  # no tick placement in a draw without axes
        assert len(margins(shown)) > 1  # ticks and labels
        assert margins(hidden) == set()  # the image fills the viewer
        # the mouse-over readout stays in world coordinates, placing no ticks, which froze a DKIST map at every step
        placed.clear()
        assert hidden.axes.format_coord(10, 20) == shown.axes.format_coord(10, 20)
        assert hidden.axes.format_coord(11, 21) == shown.axes.format_coord(11, 21)
        assert '" (world) · ' in shown.axes.format_coord(10, 20)  # arcsec, then the frame's time
        assert not placed

    # the button repaints the viewer and leaves its mouse mode on, which glue-qt ends for a plain button
    hidden.toolbar.active_tool = "image:point_selection"
    pixel, button = hidden.toolbar.active_tool, hidden.toolbar.actions["solar:hide_axes"]
    draw, draws = hidden.figure.canvas.draw, []
    monkeypatch.setattr(hidden.figure.canvas, "draw", lambda *args: draws.append(args) or draw(*args))
    for show in (True, False):
        qtbot.wait(10)  # draws already queued
        draws.clear()
        button.trigger()
        assert (hidden.state.show_axes, hidden.axes.axison, hidden.toolbar.active_tool) == (show, show, pixel)
        qtbot.waitUntil(lambda: bool(draws), timeout=1000)
        assert (len(margins(hidden)) > 1) == show
    mouse(hidden, "button_press_event", 10, 20)  # a Pixel click: subsets work without axes
    mouse(hidden, "button_release_event", 10, 20)
    [group] = app.data_collection.subset_groups
    assert [(s.start, s.stop) for s in group.subset_state.slices] == [(None, None), (20, 21), (10, 11)]
    for viewer in (shown, hidden):
        viewer.state.slices = (6, 0, 0)  # a readout between a step and its draw, as during playback
        assert '" (world) · ' in viewer.axes.format_coord(10, 20)
    full = shown.axes.format_coord(10.3, 20.7)
    for viewer in (shown, hidden):
        viewer.state.x_min, viewer.state.x_max, viewer.state.y_min, viewer.state.y_max = 10, 11, 20, 21
        viewer.figure.canvas.draw()
    assert hidden.axes.format_coord(10.3, 20.7) == shown.axes.format_coord(10.3, 20.7) == full  # whatever the zoom


def test_the_readout_places_hidden_ticks_once_for_what_wcsaxes_formats(app, monkeypatch, sns):
    wcs = WCS(naxis=3)
    wcs.wcs.ctype = "RA---TAN", "DEC--TAN", "STOKES"
    wcs.wcs.cdelt = 0.01, 0.01, 1
    _, raster = sns
    data = [Data(label="stars", flux=np.zeros((3, 40, 50)), coords=wcs), raster]
    app.data_collection.extend(data)
    stars, exposures = viewers = [app.new_data_viewer(ImageViewer, data=each) for each in data]
    exposures.state.x_att = raster.pixel_component_ids[0]
    for viewer in viewers:
        viewer.state.show_axes = False
        viewer.figure.canvas.draw()
    exposures.axes._set_cursor_prefs(SimpleNamespace(key="w"))  # to the overlay of the exposures' numbers
    placed, place = [], WCSAxes._update_tick_and_label_positions
    monkeypatch.setattr(WCSAxes, "_update_tick_and_label_positions", lambda axes: placed.append(axes) or place(axes))
    stars.state.slices = (1, 0, 0)
    exposures.state.slices = (0, 0, 5)
    for viewer, text in ((stars, r"0h00m\d\ds 0°\d\d' \(world\)"), (exposures, r"5 20 \(world, overlay 1\) · .*")):
        for _ in range(2):
            assert re.fullmatch(text, viewer.axes.format_coord(5, 20))
    assert placed == [viewer.axes for viewer in viewers]


def test_sessions_keep_each_viewers_axes(app, qtbot, monkeypatch, tmp_path):
    image = Data(label="image", flux=np.arange(20.0).reshape(4, 5))
    app.data_collection.append(image)
    viewers = [app.new_data_viewer(ImageViewer, data=image) for _ in range(2)]
    viewers[0].toolbar.actions["solar:hide_axes"].trigger()
    app.save_session(str(tmp_path / "axes.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "axes.glu", show=True)
    assert [(viewer.state.show_axes, viewer.axes.axison) for viewer in restored.viewers[0]] == [
        (False, False),
        (True, True),
    ]


def test_sessions_with_per_frame_limits_fail_to_restore(app, tmp_path):
    """
    The canary for the user guide's sentence (known-issues.rst, Saving) that a session saved with per-frame limits on
    does not open under glue-core 1.28.0: once a glue release restores them, this fails and that sentence goes.
    """
    cube = Data(label="cube", flux=np.arange(60.0).reshape(3, 4, 5))
    app.data_collection.append(cube)
    app.new_data_viewer(ImageViewer, data=cube).toolbar.actions["solar:per_frame_limits"].trigger()
    app.save_session(str(tmp_path / "limits.glu"))
    with pytest.raises(AttributeError, match="add_callback"):
        GlueApplication.restore_session(str(tmp_path / "limits.glu"))


def test_color_bar_draws_glues_colors_and_is_saved(app, monkeypatch, tmp_path):
    import matplotlib
    from matplotlib.backends.qt_compat import QtWidgets
    from matplotlib.image import imread

    # every row of the first frame runs from 0 to 100 in the 256 steps of the bar, of the second from 0 to 200
    ramp = np.linspace(0, 100, 256)
    cube = Data(label="cube", flux=np.stack([np.tile(ramp, (4, 1)), np.tile(2 * ramp, (4, 1))]))
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    layer = viewer.state.layers[0]
    layer.v_min, layer.v_max = 0, 100
    paths = iter(tmp_path / name for name in ("off.png", "on.png"))
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args: (str(next(paths)), ""))
    monkeypatch.setitem(matplotlib.rcParams, "savefig.directory", str(tmp_path))  # which saving changes
    menu = viewer.toolbar.widgetForAction(viewer.toolbar.actions["save"]).menu()
    [save] = [action for action in menu.actions() if action.text() == "Save plot to file"]  # mpl:save
    save.trigger()

    viewer.toolbar.active_tool = "image:point_selection"
    pixel, button = viewer.toolbar.active_tool, viewer.toolbar.actions["solar:color_bar"]
    tool, width = viewer.toolbar.tools["solar:color_bar"], viewer.axes.get_window_extent().width
    button.trigger()
    assert viewer.toolbar.active_tool is pixel
    beside = viewer.axes.get_window_extent().width
    assert beside < width  # the bar's room, which stays while the axes' own goes to the image and comes back
    viewer.state.show_axes = False
    hidden = viewer.axes.get_window_extent()
    assert beside < hidden.width < viewer.figure.canvas.get_width_height()[0] - 50
    viewer.state.show_axes = True
    assert viewer.axes.get_window_extent().width == pytest.approx(beside)

    def drawn():
        """The bar's colors, glue's colors of a row of the image, and the bar's value limits."""
        viewer.figure.canvas.draw()
        return np.asarray(tool.bar.images[0].get_array())[:, 0], viewer.axes._composite()[0], tool.bar.get_ylim()

    bar = drawn()[0]
    layer.contrast, layer.bias, layer.cmap = 1.5, 0.3, matplotlib.colormaps["viridis"]
    for stretch in ("linear", "log", "sqrt", "arcsinh", "gamma_2.2"):
        layer.stretch = stretch
        colors, image, limits = drawn()
        assert (np.array_equal(colors, image), limits) == (True, (0, 100))
        assert not np.array_equal(colors, bar)  # changed with the stretch, contrast and bias or colormap
        bar = colors
    viewer.state.color_mode = "One color per layer"
    colors, image, limits = drawn()
    assert (np.array_equal(colors, image), limits) == (True, (0, 100))
    viewer.state.color_mode = "Colormaps"
    # the limits of each frame, from glue's per-frame limits
    viewer.toolbar.actions["solar:per_frame_limits"].trigger()
    layer.percentile = 100
    for frame, top in ((1, 200), (0, 100)):
        viewer.state.slices = (frame, 0, 0)
        colors, image, limits = drawn()
        assert (np.array_equal(colors, image), limits) == (True, (0, top))
    layer.v_min, layer.v_max = 20, 80
    assert drawn()[2] == (20, 80)
    layer.v_min = 80  # a constant frame's limits
    assert drawn()[2] == (76, 84)
    layer.v_min = 20

    save.trigger()
    off, on = (imread(tmp_path / name) for name in ("off.png", "on.png"))
    assert off.shape == on.shape
    # the bar's colors at its place in the file, whose pixels are the window's at the figure's dpi
    x0, y0, x1, y1 = tool.bar.get_window_extent().extents
    saved = on[int(on.shape[0] - y1) + 2 : int(on.shape[0] - y0) - 2, int(x0) + 1 : int(x1) - 1]
    assert len(np.unique(saved.reshape(-1, 4), axis=0)) > 100
    button.trigger()
    assert not tool.bar.get_visible()
    assert viewer.axes.get_window_extent().width > beside


def test_a_color_bar_gives_the_unit_of_its_limits(app):
    data = Data(label="map", shift=np.linspace(-1, 1, 12).reshape(3, 4), ratio=np.ones((3, 4)))
    data.get_component("shift").units = "m"
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    viewer.state.show_axes = False  # as a quicklook's, which leaves the bar its own room alone
    button = viewer.toolbar.actions["solar:color_bar"]
    button.trigger()
    canvas, layer = viewer.figure.canvas, viewer.state.layers[0]
    label = viewer.toolbar.tools["solar:color_bar"].bar.yaxis.label
    layer.attribute = data.id["shift"]
    for size in (8, 16, 24, 8):  # of the tick labels, whose room was that of 8 points at any size
        viewer.state.y_ticklabel_size = size
        for low, high in ((-47, 47), (0, 125000), (-0.00021, 0.00021)):  # with ticks as long as '−0.00025'
            layer.v_min, layer.v_max = low, high
            canvas.draw()
            assert label.get_text() == "m"
            assert label.get_window_extent().x1 <= viewer.figure.bbox.x1
    button.trigger()
    viewer.state.y_ticklabel_size = 16
    assert viewer.axes.get_position().bounds == pytest.approx((0, 0, 1, 1))  # no room for a hidden one
    button.trigger()
    layer.v_min, layer.v_max = 0, 4e-8
    canvas.draw()
    assert label.get_text() == "1e−8 m"  # the ticks' power of ten, which had no room above the bar
    layer.v_min, layer.v_max = -0.0021, 0.0021
    layer.attribute_display_unit = "cm"  # to which glue converts the limits
    canvas.draw()
    assert (label.get_text(), layer.v_max) == ("cm", pytest.approx(0.21))
    layer.attribute = data.id["ratio"]
    canvas.draw()
    assert label.get_text() == ""


def generated_map():
    """A raster map of 30 steps of 2″ along a slit of 300 pixels of 0.33″, rolled by 10°."""
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = "HPLN-TAN", "HPLT-TAN"
    wcs.wcs.cunit = "arcsec", "arcsec"
    roll = np.deg2rad(10)
    wcs.wcs.cd = np.array([[np.cos(roll), -np.sin(roll)], [np.sin(roll), np.cos(roll)]]) @ np.diag([2.0, 0.33])
    wcs.wcs.crpix = 15.5, 150.5
    wcs.wcs.crval = 100.0, -200.0
    return Data(label="map", flux=np.zeros((300, 30)), coords=wcs)


def sky_square(viewer, side=10):
    """
    The lengths on screen, in screen pixels, of the sides of a ``side``″ square of sky about the view center, along
    its longitude and along its latitude, placed with the reference data's own coordinates.
    """
    state = viewer.state
    data, x, y = state.reference_data, state.x_att.axis, state.y_att.axis
    coords, last = data.coords, data.ndim - 1  # WCS axes run in reverse
    kinds = coords.world_axis_physical_types
    lon, lat = (next(i for i, kind in enumerate(kinds) if kind.endswith(end)) for end in (".lon", ".lat"))
    pixel = [float(s) for s in state.slices[::-1]]
    pixel[last - x], pixel[last - y] = (state.x_min + state.x_max) / 2, (state.y_min + state.y_max) / 2
    center = coords.pixel_to_world_values(*pixel)
    half = (side / 2 * u.arcsec).to_value(coords.world_axis_units[lon])
    ends = []
    for axis in (lon, lat):
        for sign in (-1, 1):
            world = list(center)
            world[axis] = world[axis] + sign * half
            end = coords.world_to_pixel_values(*world)
            ends.append((end[last - x], end[last - y]))
    a, b, c, d = viewer.axes.transData.transform(ends)
    return np.hypot(*(b - a)), np.hypot(*(d - c))


@pytest.mark.parametrize(
    "source",
    [
        None,  # generated_map: 6:1
        # 4000005156 scan 0, Si IV 1403: 2″ steps along a slit of 0.17″ pixels, about 12:1
        pytest.param(
            "iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz", marks=pytest.mark.remote_data
        ),
        # 3400109360: 1″ steps along a slit of 0.33″ pixels, about 3:1
        pytest.param("iris_l2_20250328_225628_3400109360_cutout_raster.tar.gz", marks=pytest.mark.remote_data),
    ],
)
def test_physical_aspect_draws_a_square_of_sky_square(app, qtbot, request, source):
    from glue_solar.tests.helpers import mouse

    if source is None:
        data, x, y = generated_map(), 1, 0
    else:  # real rasters, each step at its own place
        paths = request.getfixturevalue("irispy_data")(source)
        [data] = raster_data(paths if isinstance(paths, list) else [paths])
        x, y = 0, 1
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    state = viewer.state
    state.x_att, state.y_att = data.pixel_component_ids[x], data.pixel_component_ids[y]  # step against slit
    state.aspect = "auto"  # as on a quicklook raster panel, which shows the whole image
    state.reset_limits()
    app.show()  # for resizes to reach the canvas

    def resize(width, height):
        viewer.viewer_size = (width, height)
        box = viewer.axes.get_window_extent
        qtbot.waitUntil(lambda: (box().width > box().height) == (width > height))

    def square():
        width, height = sky_square(viewer)
        return abs(width / height - 1) < 0.05

    def square_pixels():  # glue's 'Square Pixels'
        return (state.y_max - state.y_min) / (state.x_max - state.x_min) == pytest.approx(viewer.axes_ratio, rel=1e-3)

    def pan(dx):
        with delay_callback(state, "x_min", "x_max"):
            state.x_min, state.x_max = state.x_min + dx, state.x_max + dx

    resize(600, 400)
    assert not square()
    viewer.toolbar.active_tool = "image:point_selection"
    pixel, button = viewer.toolbar.active_tool, viewer.toolbar.actions["solar:physical_aspect"]
    button.trigger()  # leaving the mouse mode on, which glue-qt ends for a plain button
    assert (state.aspect, viewer.toolbar.active_tool) == ("equal", pixel)
    assert square()
    nx, ny = data.shape[x], data.shape[y]
    assert state.x_min <= -0.5 < nx - 0.5 <= state.x_max  # the whole image still shows
    assert state.y_min <= -0.5 < ny - 0.5 <= state.y_max

    resize(300, 700)
    assert square()

    shown = (state.x_max - state.x_min, state.y_max - state.y_min)
    viewer.toolbar.active_tool = "mpl:zoom"  # glue's Zoom: a drag across the middle of the axes
    for name, corner in (("button_press_event", (0.3, 0.3)), ("button_release_event", (0.6, 0.5))):
        mouse(viewer, name, *viewer.axes.transData.inverted().transform(viewer.axes.transAxes.transform(corner)))
    assert state.x_max - state.x_min < shown[0]
    assert state.y_max - state.y_min < shown[1]
    assert square()

    state.x_att, state.y_att = data.pixel_component_ids[y], data.pixel_component_ids[x]  # slit against step
    assert square()
    assert (state.x_min, state.x_max) == (-0.5, ny - 0.5) or (state.y_min, state.y_max) == (-0.5, nx - 0.5)  # fitted

    button.trigger()  # back to glue's aspect, filling the axes with the image again
    assert state.aspect == "auto"
    assert (state.x_min, state.x_max, state.y_min, state.y_max) == (-0.5, ny - 0.5, -0.5, nx - 0.5)
    assert not square()

    state.x_att, state.y_att = data.pixel_component_ids[x], data.pixel_component_ids[y]  # off, it stays off
    button.trigger()
    assert state.aspect == "equal"
    assert square()

    state.aspect = "auto"  # 'Automatic' in the viewer's options switches it off too,
    state.aspect = "equal"  # and 'Square Pixels' then gives square pixels
    assert square_pixels()

    pan(nx)  # the view center past the last step, where rasters have no coordinates
    button.trigger()  # from 'Square Pixels', as on a slit-jaw viewer,
    pan(-nx)
    assert square()
    button.trigger()  # and back to them
    assert state.aspect == "equal"
    assert square_pixels()


def test_physical_aspect_is_the_same_all_along_a_raster(app, irispy_test_files):
    # pointing jitter makes 3860258481's 2″ steps differ by up to 2.6 % from one to the next
    data = raster_data([find_irispy_test_file(irispy_test_files, SCANNING)])[0]
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    state = viewer.state
    state.x_att, state.y_att = data.pixel_component_ids[0], data.pixel_component_ids[1]  # step against slit
    state.aspect = "auto"
    button = viewer.toolbar.actions["solar:physical_aspect"]
    proportions = []
    for step in (0, 2):  # zoomed on steps 0 and 1, 1.994″ apart, then on steps 2 and 3, 2.047″ apart
        with delay_callback(state, "x_min", "x_max"):
            state.x_min, state.x_max = step - 0.5, step + 1.5
        button.trigger()
        proportions.append((state.y_max - state.y_min) / (state.x_max - state.x_min))
        button.trigger()
    assert proportions[0] == pytest.approx(proportions[1], rel=1e-3)


@pytest.mark.parametrize("case", ["sit-and-stare exposures", "slit-jaw x–t", "no WCS"])
def test_physical_aspect_is_not_offered_off_the_sky(app, irispy_test_files, case):
    def bundled(name):
        return find_irispy_test_file(irispy_test_files, name)

    # the dataset and its x and y pixel axes: exposures or time against the slit or x, or no coordinates
    data, x, y = {
        # exposures of one place, which the pointing and the solar rotation move by a fraction of a slit pixel
        "sit-and-stare exposures": (lambda: raster_data([bundled(SIT_AND_STARE.format("raster_t000_r00000"))])[0], 0, 1),
        "slit-jaw x–t": (lambda: image_data(bundled(SIT_AND_STARE.format("SJI_1400_t000"))), 2, 0),
        "no WCS": (lambda: Data(label="cube", flux=np.zeros((8, 40, 50))), 2, 1),
    }[case]
    data = data()
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    state = viewer.state
    state.x_att, state.y_att = data.pixel_component_ids[x], data.pixel_component_ids[y]
    menu, entry = viewer.toolbar.tools["solar:view"], viewer.toolbar.actions["solar:physical_aspect"]
    menu._check()  # as it opens
    assert not entry.isVisible()
    if case == "slit-jaw x–t":  # an image, but off the sky again while it is on: square pixels, until switched off
        state.y_att = data.pixel_component_ids[1]
        menu._check()
        assert entry.isVisible()
        entry.trigger()
        state.y_att = data.pixel_component_ids[0]
        menu._check()
        assert entry.isVisible()
        assert (state.y_max - state.y_min) / (state.x_max - state.x_min) == pytest.approx(viewer.axes_ratio, rel=1e-3)


@pytest.mark.parametrize("source", ["synoptic map", "raster"])
def test_physical_aspect_off_gives_the_view_it_had(app, irispy_test_files, source):
    # glue's 'Square Pixels', as an Image viewer opens: each on and off showed a raster's map 3 times smaller, and a map
    # of the whole Sun, whose first and last columns are 1° apart, 300 times wider than itself
    data = synoptic_map() if source == "synoptic map" else None
    data = data or raster_data([find_irispy_test_file(irispy_test_files, SCANNING)])[0]
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    state = viewer.state
    if source == "raster":
        state.x_att, state.y_att = data.pixel_component_ids[0], data.pixel_component_ids[1]  # step against slit

    def limits():
        return [state.x_min, state.x_max, state.y_min, state.y_max]

    def zoom(x_min, x_max, y_min, y_max):
        with delay_callback(state, "x_min", "x_max", "y_min", "y_max"):
            state.x_min, state.x_max, state.y_min, state.y_max = x_min, x_max, y_min, y_max

    state.reset_limits()
    assert state.aspect == "equal"
    whole, button = limits(), viewer.toolbar.actions["solar:physical_aspect"]
    # 359° of longitude by nearly 180° of latitude, in 359 by 179 pixels; and at 60° of latitude, by columns of 0.5° and
    # rows of 1.27°
    for view, ratio in ((None, 1), ((100, 120, 162, 173), 0.6366 / 0.5**2)):
        if view is not None:
            zoom(*(view if source == "synoptic map" else (2, 4, 40, 60)))
        shown = limits()
        button.trigger()
        if source == "synoptic map":
            proportions = (state.y_max - state.y_min) / (state.x_max - state.x_min) / viewer.axes_ratio
            assert proportions == pytest.approx(1 / ratio, rel=0.1)
        else:
            assert limits() != pytest.approx(shown)
        button.trigger()
        assert state.aspect == "equal"
        assert limits() == pytest.approx(shown)
    # the whole image shown meanwhile, as by Home, stays whole
    button.trigger()
    state.reset_limits()
    button.trigger()
    assert limits() == pytest.approx(whole)


def _separation(lon, lat, unit):
    """The great-circle angle in arcsec between two world positions, longitudes ``lon`` and latitudes ``lat``."""
    return angular_separation(lon[0] * unit, lat[0] * unit, lon[1] * unit, lat[1] * unit).to_value(u.arcsec)


def test_measure_reports_a_dragged_line(app, irispy_test_files):
    data = image_data(find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("SJI_1400_t000")))
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    viewer.state.slices = (5, 0, 0)
    viewer.toolbar.active_tool = "solar:measure"
    tool = viewer.toolbar.tools["solar:measure"]
    mouse(viewer, "button_press_event", 3, 4)
    mouse(viewer, "motion_notify_event", 30, 35)
    assert tool._line.get_visible()  # drawn while dragging
    mouse(viewer, "button_release_event", 30, 35)
    (x0, x1), (y0, y1) = tool._line.get_data()  # the ends, at the screen pixels the mouse was on
    # the oracle: the dataset's own coordinates at both ends, in frame 5, at the observer's distance
    lon, lat, _ = data.coords.pixel_to_world_values([x0, x1], [y0, y1], [5, 5])
    arcsec = _separation(lon, lat, u.arcsec)
    km = (arcsec * u.arcsec).to_value(u.rad) * data.meta["DSUN_OBS"] / 1000
    text = f'Length {np.hypot(x1 - x0, y1 - y0):.1f} px · {arcsec:.2f}" · {km:,.0f} km'
    assert tool.label.text() == text
    mouse(viewer, "motion_notify_event", 10, 10)  # the line stays until the next drag
    assert tool.label.text() == text
    viewer.toolbar.actions["solar:hide_axes"].trigger()  # and through glue-solar's buttons
    assert viewer.toolbar.active_tool is tool
    assert tool._line.get_visible()
    assert tool.label.text() == text

    viewer.state.y_att = data.pixel_component_ids[0]  # x against time: not the line's axes, then pixels only
    assert not tool._line.get_visible()
    assert tool.label.text() == ""
    mouse(viewer, "button_press_event", 3, 1)
    mouse(viewer, "button_release_event", 30, 20)
    (x0, x1), (y0, y1) = tool._line.get_data()
    assert tool.label.text() == f"Length {np.hypot(x1 - x0, y1 - y0):.1f} px (no sky length here)"

    viewer.toolbar.active_tool = None  # another mouse mode, or none, ends it
    assert not tool._line.get_visible()
    assert tool.label.isHidden()


def test_sky_length_of_a_map_in_degrees_without_an_observer_distance(app):
    data = generated_map()  # an astropy WCS gives degrees; no DSUN_OBS
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    x, y = [2, 25, 25], [10, 280, 100]
    pixels, arcsec, km = sky_length(viewer, x, y)
    lon, lat = data.coords.pixel_to_world_values(x, y)
    expected = sum(_separation(lon[i : i + 2], lat[i : i + 2], u.deg) for i in (0, 1))
    assert (pixels, arcsec, km) == (pytest.approx(np.hypot(23, 270) + 180), pytest.approx(expected), None)


def synoptic_map():
    """A heliographic map of the whole Sun as GONG's: 1° of longitude a column, and rows even in sine of latitude."""
    wcs = WCS(naxis=2)
    wcs.wcs.ctype, wcs.wcs.cunit = ("CRLN-CEA", "CRLT-CEA"), ("deg", "deg")
    wcs.wcs.crpix, wcs.wcs.crval, wcs.wcs.cdelt = (180.5, 90.5), (180, 0), (-1, np.degrees(2 / 180))
    data = Data(label="synoptic", field=np.zeros((180, 360)), coords=wcs)
    data.meta["DATE-OBS"] = "2019-10-04"
    return data


def test_measure_gives_degrees_and_km_on_the_sun_on_a_heliographic_map(app):
    # 10° of the equator were 26.8 million km, as seen from the Earth
    data = synoptic_map()
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    assert sky_length(viewer, [100, 110], [89.5, 89.5]) == pytest.approx((10, 36000, np.radians(10) * 695700))
    viewer.toolbar.active_tool = "solar:measure"
    tool = viewer.toolbar.tools["solar:measure"]
    mouse(viewer, "button_press_event", 100, 89.5)
    mouse(viewer, "button_release_event", 110, 89.5)
    lon, lat = data.coords.pixel_to_world_values(*tool._line.get_data())
    degrees = _separation(lon, lat, u.deg) / 3600
    assert tool.label.text().endswith(f"px · {degrees:.2f}° · {np.radians(degrees) * 695700:,.0f} km")
    # along the line drawn, as its path diagram's table: not the short way round the Sun, nor over the pole
    for y, columns, degrees in ((89.5, 340, 340), (134.5, 120, 120 * np.cos(np.radians(30)))):
        length = sky_length(viewer, [10, 10 + columns], [y, y])
        assert length == pytest.approx((columns, degrees * 3600, np.radians(degrees) * 695700), rel=1e-4)
    bar, label = Line2D([], []), Text()  # as 'Save frames or movie…' draws on a cube of such maps
    tools._place_scale_bar(viewer, bar, label)
    assert (label.get_text(), np.ptp(bar.get_xdata())) == ("50°", pytest.approx(50))


def test_sky_length_on_a_raster_map(app, irispy_test_files):
    data = raster_data([find_irispy_test_file(irispy_test_files, SCANNING)])[0]
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    viewer.state.x_att, viewer.state.y_att = data.pixel_component_ids[0], data.pixel_component_ids[1]  # step, slit
    _, lat, lon = data.coords.pixel_to_world_values([0, 0], [10, 90], [0, 7])  # IRIS rasters: wavelength, lat, lon
    assert sky_length(viewer, [0, 7], [10, 90])[1] == pytest.approx(_separation(lon, lat, u.arcsec))
    # a raster has no coordinates past its outer steps
    assert sky_length(viewer, [-1, 3], [10, 90])[1:] == (None, None)
    # its maps keep no DSUN_OBS, only STARTOBS: km at Earth's distance then
    maps = line_moments(data, 1335.71)
    app.data_collection.append(maps)
    viewer = app.new_data_viewer(ImageViewer, data=maps)
    viewer.state.x_att, viewer.state.y_att = maps.pixel_component_ids
    _, arcsec, km = sky_length(viewer, [0, 7], [10, 90])
    earth = get_earth(maps.meta["STARTOBS"]).radius
    assert km == pytest.approx((arcsec * u.arcsec).to_value(u.rad) * earth.to_value(u.km))


def test_slice_sliders_follow_a_drag_with_its_latest_position(app, qtbot):
    from qtpy import QtCore, QtWidgets

    cube = Data(label="cube", flux=np.zeros((30, 4, 5)))
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ImageViewer, data=cube)

    def sliders():
        return viewer.options_widget().findChildren(QtWidgets.QSlider, "value_slice_center")

    [slider] = sliders()
    assert not slider.hasTracking()
    applied = []
    viewer.state.add_callback("slices", lambda slices: applied.append(slices[0]))
    slider.setSliderDown(True)  # a drag across ten positions, as Qt delivers input queued behind a redraw
    for position in range(11, 21):
        slider.setSliderPosition(position)
    assert applied == []  # nothing applied at each position
    later = []
    QtCore.QTimer.singleShot(1, lambda: later.append(list(applied)))
    qtbot.waitUntil(lambda: bool(later))
    assert later == [[20]]  # only the latest, applied with no wait of its own
    slider.setSliderPosition(25)
    slider.setSliderDown(False)  # the release applies the last position
    assert viewer.state.slices[0] == 25

    slider.setValue(3)  # keys, clicks and playback apply at once
    assert viewer.state.slices[0] == 3

    viewer.state.x_att = cube.pixel_component_ids[0]  # glue-qt rebuilds the sliders
    assert sliders()
    assert not any(slider.hasTracking() for slider in sliders())


def test_keys_step_frames_and_wavelengths_round_and_play(app, qtbot, monkeypatch, irispy_test_files):
    glue_solar.setup()  # nothing registered twice
    keys = keyboard_shortcut.members
    for cls in (ImageViewer, QuicklookImageViewer, ProfileViewer):
        assert {Qt.Key_D, Qt.Key_F, Qt.Key_A, Qt.Key_S, Qt.Key_Space} <= set(keys[cls])
    # glue-qt finds a viewer's keys by its exact class: the quicklook's raster panels take the Image viewer's, glue-qt's
    # own Tab and Backspace too
    assert keys[QuicklookImageViewer] == keys[ImageViewer]
    sji = image_data(find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits"))
    scan = find_irispy_test_file(irispy_test_files, "iris_l2_20140329_140938_3860258481_raster_t000_r00000.fits")
    [raster] = raster_data([scan], ["C II 1336"])  # of another observation
    cube = Data(label="cube", flux=np.zeros((3, 4, 5)))
    app.data_collection.extend([sji, raster, cube])
    saved = []
    monkeypatch.setattr(NavigationToolbar2QT, "save_figure", lambda *args: saved.append(args))
    frames = app.new_data_viewer(ImageViewer, data=sji)
    last = sji.shape[0] - 1
    # F and D step the frame, round from either end; a slit-jaw image has no wavelength for A and S
    frames.state.slices = (last, 0, 0)
    for key, frame in ((Qt.Key_F, 0), (Qt.Key_D, last), (Qt.Key_D, last - 1)):
        press(frames, key)
        assert frames.state.slices == (frame, 0, 0)
    press(frames, Qt.Key_A)
    press(frames, Qt.Key_S)
    assert frames.state.slices == (last - 1, 0, 0)
    # matplotlib's own F and S, which glue-qt's canvases have too, neither show its empty figure window full screen nor
    # open its save dialog
    assert not frames.figure.canvas.manager.window.isVisible()
    assert saved == []
    # nor do its grid, log scale, pan and zoom keys, alone or with Shift; its others, such as H for home, stay
    handled = []
    monkeypatch.setattr(glue_patches, "key_press_handler", lambda event: handled.append(event.key))
    for key in (Qt.Key_G, Qt.Key_L, Qt.Key_K, Qt.Key_P, Qt.Key_O, Qt.Key_H):
        press(frames, key)
    for key in (Qt.Key_G, Qt.Key_L):
        QTest.keyClick(frames.figure.canvas, key, Qt.ShiftModifier)
    assert [key for key in handled if key != "shift"] == ["h"]  # the Shift key's own press
    # Space plays the frames, round as glue-qt's play button does, and pauses them
    slider = frames.options_widget().slice_helper._sliders[0]
    shown = []
    frames.state.add_callback("slices", lambda slices: shown.append(slices[0]))
    press(frames, Qt.Key_Space)
    slider._play_timer.setInterval(1)
    qtbot.waitUntil(lambda: len(shown) >= 3)
    press(frames, Qt.Key_Space)
    assert not slider._play_timer.isActive()
    assert shown[:3] == [last, 0, 1]
    # A and S step a raster map's wavelength only, round from either end
    waves = app.new_data_viewer(ImageViewer, data=raster)
    waves.state.x_att, waves.state.y_att = raster.pixel_component_ids[0], raster.pixel_component_ids[1]
    waves.state.slices = (0, 0, 0)
    for key, wavelength in ((Qt.Key_A, raster.shape[2] - 1), (Qt.Key_S, 0), (Qt.Key_S, 1)):
        press(waves, key)
        assert waves.state.slices == (0, 0, wavelength)
    # a Profile viewer of other data takes the keys and moves nothing
    profile = app.new_data_viewer(ProfileViewer, data=cube)
    for key in (Qt.Key_D, Qt.Key_F, Qt.Key_A, Qt.Key_S, Qt.Key_Space, Qt.Key_Space):
        press(profile, key)
    assert (frames.state.slices, waves.state.slices) == ((shown[-1], 0, 0), (0, 0, 1))


def test_g_grids_a_profile_and_does_nothing_on_an_image(app, monkeypatch):
    """
    matplotlib's G and Shift+G toggle a Profile viewer's grids; on an Image viewer, where G is glue's Polygonal ROI and
    matplotlib's grids raise from WCSAxes, they do nothing, and its log, pan and zoom keys stay off on both.
    """
    cube = Data(label="cube", flux=np.arange(60.0).reshape(3, 4, 5))
    app.data_collection.append(cube)
    profile, image = (app.new_data_viewer(viewer, data=cube) for viewer in (ProfileViewer, ImageViewer))
    handled = []
    monkeypatch.setattr(
        glue_patches, "key_press_handler", lambda event: handled.append(event.key) or key_press_handler(event)
    )

    def over(viewer, key, modifier=Qt.NoModifier):
        """Press ``key`` with the mouse over the middle of the viewer's plot, where matplotlib's grid keys act."""
        canvas = viewer.figure.canvas
        monkeypatch.setattr(QCursor, "pos", lambda *args: canvas.mapToGlobal(canvas.rect().center()))
        QTest.keyClick(canvas, key, modifier)

    def grids(axes):
        return [{tick.gridline.get_visible() for tick in axis.get_major_ticks()} for axis in (axes.xaxis, axes.yaxis)]

    # G steps matplotlib's major grids from none to x's, then both; Shift+G its minor ones, x's first, with the major
    for key, modifier, shown in (
        (Qt.Key_G, Qt.NoModifier, [{True}, {False}]),
        (Qt.Key_G, Qt.NoModifier, [{True}, {True}]),
        (Qt.Key_G, Qt.ShiftModifier, [{True}, {False}]),
    ):
        over(profile, key, modifier)
        assert grids(profile.axes) == shown
    for key in (Qt.Key_L, Qt.Key_K, Qt.Key_P, Qt.Key_O):
        over(profile, key)
    over(profile, Qt.Key_L, Qt.ShiftModifier)
    assert [key for key in handled if key != "shift"] == ["g", "g", "G"]
    handled.clear()
    over(image, Qt.Key_G)
    over(image, Qt.Key_G, Qt.ShiftModifier)
    assert [key for key in handled if key != "shift"] == []


# glue averages the band over the NaN fill too, which numpy warns about
@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_band_shows_the_mean_about_the_wavelength_slider(app, monkeypatch):
    wcs = WCS(naxis=4)
    wcs.wcs.ctype[0] = "WAVE"
    flux = np.random.default_rng(0).random((2, 3, 4, 20))
    flux[..., 5] = np.nan
    cube = Data(label="stack", flux=flux, coords=wcs)
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    state = viewer.state
    state.x_att, state.y_att = cube.pixel_component_ids[1], cube.pixel_component_ids[2]  # the map of steps and slit
    state.slices = (1, 0, 0, 7)
    picked = []
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (picked.pop(), True))

    def shown():
        """The map displayed, and the scan and the mean expected of the band about the wavelength slider's index."""
        scan, wave = state.slices[0], state.slices[3]
        lo, hi = max(wave.center - 2, 0), wave.center + 3
        return state.layers[0].get_sliced_data(), np.nanmean(flux[scan, :, :, lo:hi], axis=2).T

    picked.append("5")
    redrawn = []
    state.add_global_callback(lambda **changed: redrawn.extend(changed))  # as each layer's image is drawn again
    viewer.toolbar.actions["solar:band"].trigger()
    assert viewer.toolbar.tools["solar:band"].checked
    assert redrawn == ["slices"]  # at once, not at the next move of a slider
    np.testing.assert_allclose(*shown())
    viewer.axes.figure.canvas.draw()
    text = viewer.toolbar.tools["solar:cursor_readout"].describe(1, 2)  # the map's value, not its center wavelength's
    assert text.startswith(f"{np.nanmean(flux[1, 1, 2, 5:10]):.6g} (band) | ")
    # it follows the slider, as A and S and a drag move it, cut at the end of the axis, and stays on a scan move
    sliders = viewer.options_widget().slice_helper._sliders
    for move in (
        lambda: press(viewer, Qt.Key_S),
        lambda: sliders[3].value_slice_center.setValue(19),
        lambda: sliders[3].value_slice_center.setValue(1),
        lambda: sliders[0].value_slice_center.setValue(0),
    ):
        move()
        np.testing.assert_allclose(*shown())
    assert (state.slices[0], state.slices[3].center) == (0, 1)
    # 1 shows the slider's wavelength alone again
    picked.append("1")
    viewer.toolbar.actions["solar:band"].trigger()
    assert state.slices == (0, 0, 0, 1)
    press(viewer, Qt.Key_S)
    assert state.slices == (0, 0, 0, 2)


@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_the_cursor_reads_the_top_layer_as_the_map_shows_it(app):
    time = np.datetime64("2021-09-05T00:18:33.640", "ns") + np.arange(5) * np.timedelta64(1, "s")
    flux = np.tile(np.array([1e8, 1, -1e8, 1, 1], np.float32), (3, 4, 1))  # whose float32 mean is 0.4, not 0.6
    cube, cut = Data(label="cube", flux=flux), Data(label="cut", high=np.full((3, 3), 7.0))
    cut.add_component(np.full((3, 3), time[0]), "when")
    cube.add_component(np.tile(time, (3, 4, 1)), "Time")
    cube.add_component(np.full((3, 4, 5), np.datetime64("2025-01-01", "s")), "Start")
    cube.add_component(np.where(np.arange(4)[:, None] == 3, np.nan, np.full(flux.shape, 102.0)), "above")
    app.data_collection.extend([cube, cut])
    app.data_collection.add_link([LinkSame(*ids) for ids in zip(cube.pixel_component_ids, cut.pixel_component_ids)])
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    state, canvas = viewer.state, viewer.axes.figure.canvas
    state.x_att, state.y_att = cube.pixel_component_ids[:2]
    canvas.draw()

    def read(y=1):
        text = viewer.toolbar.tools["solar:cursor_readout"].describe(1, y)
        return text.split(" | ")[0], text.split(" | ")[-1]

    [layer] = state.layers
    for function in (tools._band_mean, *COLLAPSE_FUNCS):  # each of the Profile viewer's Collapse
        state.slices = (0, 0, AggregateSlice(slice(0, 5), 2, function))
        band = " (band)" if function is tools._band_mean else ""
        assert read() == (f"{layer.get_sliced_data()[1, 1]:.6g}{band}", "flux")
    state.slices = (0, 0, AggregateSlice(slice(0, 5), 2, np.nanmean))
    viewer.add_data(cube)
    [_, above] = state.layers
    above.attribute = cube.id["above"]
    assert (read(), read(3)) == (("102", "above"), ("0.6", "flux"))  # which shows where the top one is missing
    above.alpha = 0  # transparent
    assert read() == ("0.6", "flux")
    above.visible = False
    assert read() == ("0.6", "flux")
    state.slices = (0, 0, 1)
    viewer.add_data(cut)
    canvas.draw()
    assert read() == ("7", "cut (high)")
    state.layers[2].zorder = 0  # beneath the cube
    assert read() == ("1", "flux")

    def show_times(layer, cid):  # a number of ns or of s to glue
        layer.attribute = cid
        with delay_callback(layer, "v_min", "v_max"):
            layer.v_min, layer.v_max = 0, 1  # its own, which are times, fail glue's draw

    show_times(next(each for each in state.layers if each.layer is cut), cut.id["when"])
    layer.visible = False
    canvas.draw()
    assert (read(), read(3)) == (("2021-09-05T00:18:33.640", "cut (when)"), ("nan", "cut (when)"))  # and off it
    layer.visible = True
    state.slices = (0, 0, AggregateSlice(slice(0, 5), 2, np.nanmean))
    for name, value in (("Time", "2021-09-05T00:18:35.640"), ("Start", "2025-01-01T00:00:00.000")):
        show_times(layer, cube.id[name])
        assert read() == (value, name)


def test_the_key_table_lists_every_key_of_glue_solars_viewers_and_tools(request):
    # docs/user_guide/viewer-tools-and-windows.rst: the keys glue-solar gives viewers, its tools' shortcuts, and the
    # keys of its mouse modes, the glue modes they extend and the WCSAxes readout, and the Qt keys its modules name,
    # once each
    glue_solar.setup()
    keys = [
        key
        for keys in keyboard_shortcut.members.values()
        for key, function in keys.items()
        if getattr(function, "func", function).__module__.startswith("glue_solar")
    ]
    tools = [tool for tool in viewer_tool.members.values() if tool.__module__.startswith("glue_solar")]
    keys += [tool.shortcut for tool in tools if tool.shortcut]
    handlers = [vars(cls)["key"] for tool in tools for cls in tool.__mro__ if "key" in vars(cls)]
    for handler in [*handlers, WCSAxes._set_cursor_prefs]:
        keys += re.findall(r"event\.key == ['\"](\w+)", inspect.getsource(handler))
    package = Path(glue_solar.__file__).parent
    for module in package.rglob("*.py"):
        if module.relative_to(package).parts[0] != "tests":
            keys += re.findall(r"Qt\.Key_(\w+)", module.read_text(encoding="utf-8"))
    guide = request.config.rootpath / "docs" / "user_guide" / "viewer-tools-and-windows.rst"
    if not guide.exists():
        pytest.skip("the package is installed without its docs")
    table = re.search(r"\.\. list-table:: Keys\n((?:\n| .*\n)*)", guide.read_text(encoding="utf-8"))[1]
    listed = re.findall(r":kbd:`([^`]+)`", table)
    assert sorted(listed) == sorted({QKeySequence(key).toString() for key in keys})
