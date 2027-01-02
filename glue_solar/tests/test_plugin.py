import gc
import os
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

import glue.utils.matplotlib
import matplotlib
import matplotlib.dates as mdates
import numpy as np
import pytest
from glue.config import colormaps, data_factory, layer_action, menubar_plugin, startup_action, viewer_tool
from glue.core import Data
from glue.core.component import DerivedComponent
from glue.core.data_factories import load_data
from glue.core.link_helpers import LinkSame
from glue_qt.app.application import GlueApplication
from glue_qt.app.layer_tree_widget import UserAction
from glue_qt.app.splash_screen import QtSplashScreen
from glue_qt.plugins.tools import pv_slicer
from glue_qt.viewers.common.data_slice_widget import SliceWidget
from glue_qt.viewers.histogram import HistogramViewer
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.scatter import ScatterViewer
from glue_qt.viewers.table import TableViewer
from irispy.io import read_sji
from qtpy.QtCore import QEvent, QPoint, QPointF, Qt
from qtpy.QtGui import QDesktopServices, QIcon, QWheelEvent
from qtpy.QtWidgets import QApplication, QMessageBox, QSlider, QStatusBar, QWidget

import astropy.units as u
from astropy.io import fits
from astropy.visualization import PowerStretch
from astropy.wcs import WCS

import glue_solar
from glue_solar import describe, glue_patches, tools
from glue_solar.conftest import MD5, OBS_A, find_irispy_test_file
from glue_solar.coordinates import GlueWCS
from glue_solar.lines import rest_wavelength_iris
from glue_solar.regrid import north_up_iris, rebin_iris, regrid_iris, regrid_on_time
from glue_solar.sources.bursts import bursts_iris
from glue_solar.sources.calibration import (
    correct_wavelength_drift_iris,
    radiometric_calibration_iris,
    remove_dust_iris,
)
from glue_solar.sources.dkist_actions import download_dkist, frame_quality_dkist, mosaic_dkist
from glue_solar.sources.iris import (
    browse_iris,
    help_iris,
    iris_quicklook,
    is_iris_fits,
    link_iris,
    quicklook_cube,
    shift_pointing_iris,
)
from glue_solar.sources.line_ratio import line_ratio_iris
from glue_solar.sources.loaders.iris import image_data, raster_data
from glue_solar.sources.maps import read_sunpy_map
from glue_solar.sources.mg_features import mg_features_iris
from glue_solar.sources.moments import line_maps_iris, line_moments, mean_spectrum_iris
from glue_solar.sources.sst import sst_data
from glue_solar.tests.helpers import count_tick_work, restore
from glue_solar.tests.test_cube_quicklook import spectral_cube
from glue_solar.tests.test_lazy import RASTER, SJI
from glue_solar.tests.test_sst import write_sst_cube
from glue_solar.tools import SaveProfileTool, SaveSequenceTool


def test_setup_registers_hooks():
    glue_solar.setup()
    glue_solar.setup()  # glue calls it once; tests and reloads must not duplicate the tool
    # glue-qt's Slice Extraction plugin, as glue loads it where its entry points list it after this one: Path diagram
    # is the one path tool
    pv_slicer.setup()
    assert "slice" not in ImageViewer.tools
    # the Plugins menu's entries, as they register; quicklooks open from 'Quicklook…'
    assert [(label, callback) for label, callback in menubar_plugin if callback.__module__[:10] == "glue_solar"] == [
        ("Browse observations…", browse_iris),
        ("Link helioprojective coordinates", link_iris),
        ("glue-solar user guide and issues", help_iris),
        ("Restore last session", glue_solar.restore_last_session),
    ]
    assert startup_action.members["iris_quicklook"] is iris_quicklook
    # the data actions by data kind: the spectral analyses, the image actions, then the coordinates
    ours = [(item.label, item.callback) for item in layer_action if item.callback.__module__[:10] == "glue_solar"]
    assert ours == [
        ("Quicklook…", quicklook_cube),
        ("Mosaic…", mosaic_dkist),
        ("Frame quality…", frame_quality_dkist),
        ("Download these frames…", download_dkist),
        ("Set rest wavelength…", rest_wavelength_iris),
        ("IRIS: radiometric calibration", radiometric_calibration_iris),
        ("IRIS: correct wavelength drift…", correct_wavelength_drift_iris),
        ("IRIS: subtract mean spectrum", mean_spectrum_iris),
        ("IRIS: line maps…", line_maps_iris),
        ("IRIS: Mg II features…", mg_features_iris),
        ("IRIS: detect UV bursts…", bursts_iris),
        ("Line ratio diagnostic…", line_ratio_iris),
        ("IRIS: remove dust", remove_dust_iris),
        ("IRIS: north up", north_up_iris),
        ("IRIS: regrid on time", regrid_iris),
        ("IRIS: rebin…", rebin_iris),
        ("IRIS: shift pointing…", shift_pointing_iris),
    ]
    for tool in ("solar:coordinate", "solar:modes", "solar:view"):
        assert ImageViewer.tools.count(tool) == 1
    assert ProfileViewer.tools.count("solar:lines") == ProfileViewer.tools.count("solar:velocity") == 1
    assert ProfileViewer.tools.index("solar:main_window") == 0  # right after glue's Home, Pan and Zoom
    assert ImageViewer.tools.count("solar:follow_lock") == ImageViewer.tools.count("image:point_selection") == 1
    assert ImageViewer.subtools["solar:modes"] == ["solar:measure", "solar:path", "solar:path_crosshair", "solar:slope"]
    view = ["solar:frame_time", "solar:hide_axes", "solar:per_frame_limits", "solar:band", "solar:physical_aspect"]
    view += ["solar:color_bar", "solar:raster_overlays", "solar:field_of_view", "solar:dkist_footprints"]
    view += ["solar:cursor_readout"]
    assert ImageViewer.subtools["solar:view"] == view
    shown = ImageViewer.tools + [tool for tools in ImageViewer.subtools.values() for tool in tools]
    shortcuts = [viewer_tool.members[tool].shortcut for tool in shown]
    assert len(set(shortcuts) - {None}) == len(shortcuts) - shortcuts.count(None)  # glue-qt drops a repeated one
    assert ImageViewer.subtools["save"].count("solar:save_sequence") == 1
    assert ProfileViewer.subtools["save"].count("solar:save_profile") == 1
    # glue's Matplotlib viewers share one list
    assert "solar:save_sequence" not in ProfileViewer.subtools["save"]
    for viewer in (ImageViewer, ScatterViewer, HistogramViewer):
        assert "solar:save_profile" not in viewer.subtools["save"]
    iris = next(f for f in data_factory if f.label == "IRIS Level 2 FITS")
    for label in ("FITS file", "sunpy Map"):  # both also match IRIS files; ours must win
        other = next(f for f in data_factory if f.label == label)
        assert iris.priority > (other.priority or 0)


def test_glue_shows_glue_solars_icon(app, first_window, tmp_path):
    # the macOS app's icon on the application, its windows, its viewers and a quicklook panel's title bar
    ours = QIcon(os.path.join(os.path.dirname(glue_solar.__file__), "icons", "glue_solar.png")).pixmap(32).toImage()
    viewer = app.new_data_viewer(ImageViewer)
    cube, _ = spectral_cube(tmp_path / "cube.fits", (7, 12, 16))
    app.data_collection.append(cube)
    quicklook_cube(cube, app.data_collection)
    # each window in its tab, panels, Point window and Panels list, whose title bar draws Qt's logo unless given one
    windows = app.current_tab.subWindowList()
    assert all(window.testAttribute(Qt.WA_SetWindowIcon) for window in windows)
    for shown in (app.app, app, first_window, viewer, *windows):
        assert shown.windowIcon().pixmap(32).toImage() == ours


@pytest.fixture
def first_window(app, qtbot, monkeypatch):
    """A window as ``qglue`` opens its process's first: its own ``__init__`` loads glue-solar."""
    monkeypatch.setattr(GlueApplication, "_create_menu", glue_solar._glue_create_menu)
    monkeypatch.setattr("glue_qt.app.application.load_plugins", lambda **_: glue_solar.setup())
    qtbot.addWidget(window := GlueApplication())
    return window


def test_the_observation_browser_opens_from_the_first_button_of_glue_s_toolbar(app, first_window):
    # it was in the Plugins menu alone, beside an Import Data button that opens a file at a time
    for window in (app, first_window):
        toolbar = window._data_toolbar
        first = toolbar.actions()[0]
        [menu] = [each.menu() for each in window.menuBar().actions() if each.text() == "&Plugins"]
        assert first in menu.actions()
        assert first.text() == "Browse observations…"
        assert not first.icon().isNull()
        assert toolbar.widgetForAction(first).toolButtonStyle() == Qt.ToolButtonTextBesideIcon
        # Qt adds the status bar at its first message, which moved the panels once laid out
        assert window.findChildren(QStatusBar, options=Qt.FindDirectChildrenOnly)


def test_glue_s_window_can_be_as_short_as_a_laptop_s_screen(app, qtbot, first_window):
    # its side panels kept it over 800 pixels tall with an Image viewer open, its lower end below the screen's edge
    for window in (app, first_window):
        window.data_collection.append(data := Data(label="scans", x=np.zeros((3, 4, 5, 6))))
        window.show()
        window.new_data_viewer(ImageViewer, data=data)
        panels = window._ui.data_plot_splitter
        window.resize(1280, 500)
        QApplication.processEvents()  # Qt grows a window to its least size later
        assert window.height() == 500
        area = panels.parent().parent()
        bar = area.verticalScrollBar()

        def scrolls_to_their_lower_end(panels=panels, area=area, bar=bar):
            heights = [(panels.widget(n).height(), panels.widget(n).minimumSizeHint().height()) for n in range(panels.count())]
            assert bar.maximum() + area.viewport().height() == panels.minimumSizeHint().height() > 500, heights

        qtbot.waitUntil(scrolls_to_their_lower_end)
        assert area.viewport().width() == panels.width() >= panels.minimumSizeHint().width()  # with no side cut
        assert area.focusPolicy() == Qt.NoFocus  # a click beside a control took the keyboard from the viewer
        # the wheel scrolls it, where it changed the slice as its slider came under the mouse
        slider = panels.findChildren(QSlider)[0]
        slider.setValue(1)
        at = QPointF(slider.rect().center())
        turn = (at, slider.mapToGlobal(at), QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        event, widget = QWheelEvent(*turn), slider
        event.ignore()
        while not event.isAccepted():  # Qt hands a parent only what a real wheel sends
            QApplication.sendEvent(widget, event)
            widget = widget.parent()
        assert slider.value() == 1
        assert bar.value() > 0
        window.resize(1280, 1400)
        qtbot.waitUntil(lambda: bar.maximum() == 0)
        assert panels.height() == area.height()
        QApplication.sendEvent(slider, QWheelEvent(*turn))
        assert slider.value() != 1  # with nothing to scroll, as before


def test_reset_session_asks_before_it_closes_everything(app, first_window, monkeypatch):
    monkeypatch.delenv("GLUE_TESTING")  # glue-qt asks nothing while testing
    asked = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: asked.append(args[0]) or QMessageBox.Cancel)
    for window in (app, first_window):
        collection, data = window.data_collection, Data(label="kept", x=[1])
        collection.append(data)
        region = collection.new_subset_group()
        window._actions["session_reset"].trigger()
        assert not hasattr(window, "_new_application")  # no other window took its place
        assert (list(collection), collection.subset_groups) == ([data], (region,))
        collection.remove(data)
        window._actions["session_reset"].trigger()  # as the region is left
        assert not hasattr(window, "_new_application")
    assert asked == [app, app, first_window, first_window]


def opened(app, viewer_class, data, direct):
    """A viewer of ``data`` in a tab of ``app``, or, if ``direct``, in a window of its own, as a script opens one."""
    app.data_collection.append(data)
    if not direct:
        return app.new_data_viewer(viewer_class, data=data)
    viewer = viewer_class(app.session)
    viewer.register_to_hub(app.session.hub)
    viewer.add_data(data)
    return viewer


@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("viewer_class", [ImageViewer, ProfileViewer, TableViewer])
def test_a_viewer_kept_by_cancel_keeps_its_layers(app, monkeypatch, viewer_class, direct):
    x = np.arange(6.0) if viewer_class is TableViewer else np.arange(24.0).reshape(2, 3, 4)
    data = Data(label="kept", x=x)
    viewer = opened(app, viewer_class, data, direct)
    sliders = viewer.options_widget().findChildren(SliceWidget)  # an Image viewer's
    for slider in sliders:
        slider._adjust_play("forw")
    monkeypatch.delenv("GLUE_TESTING")  # glue-qt asks nothing while testing
    answers = [QMessageBox.Cancel, QMessageBox.Ok]
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: answers.pop(0))
    window = viewer.parent() or viewer  # whose title bar has the close button
    assert not QWidget.close(window)
    assert [layer.layer for layer in viewer.layers] == [data]
    assert all(slider._play_timer.isActive() for slider in sliders)
    assert QWidget.close(window)  # asked once, not again within
    assert answers == []
    assert not any(slider._play_timer.isActive() for slider in sliders)


@pytest.mark.parametrize("direct", [False, True])
def test_a_viewer_whose_data_go_while_it_asks_to_close_closes(app, monkeypatch, direct):
    data = Data(label="gone", x=np.zeros((2, 3)))
    viewer = opened(app, ImageViewer, data, direct)
    monkeypatch.delenv("GLUE_TESTING")  # glue-qt asks nothing while testing
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *args, **kwargs: app.data_collection.remove(data) or QMessageBox.Cancel
    )
    assert QWidget.close(viewer.parent() or viewer)  # not left open, empty


def test_a_viewer_that_refuses_to_close_asks_again_and_its_events_reach_another_plugins_handler(app, monkeypatch):
    refusing, seen, handler = [True], [], glue_patches._original_viewer_event

    class Refusing(ImageViewer):
        def closeEvent(self, event):
            event.ignore() if refusing else super().closeEvent(event)

    def earlier(viewer, event):  # another plugin's, there before glue-solar's
        seen.append(event.type())
        return handler(viewer, event)

    monkeypatch.setattr(glue_patches, "_original_viewer_event", earlier)
    viewer = opened(app, Refusing, Data(label="kept", x=np.zeros((2, 3))), direct=True)
    asked = []
    monkeypatch.setattr(viewer, "_confirm_close", lambda: not asked.append(viewer))
    assert not QWidget.close(viewer)
    refusing.clear()
    assert QWidget.close(viewer)
    assert (len(asked), seen.count(QEvent.Close)) == (2, 2)


def test_data_actions_show_only_for_the_data_they_take(app, monkeypatch, tmp_path, irispy_test_files, iris_tree):
    """Each data action is offered only where its own guard takes the data selected."""
    windows = ["C II 1336", "Si IV 1403", "Mg II k 2796"]
    sns = raster_data([find_irispy_test_file(irispy_test_files, RASTER)], windows)  # sit-and-stare
    scans = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [scanning] = raster_data(scans[:1], ["C II 1336"])
    [stack] = raster_data(scans, ["Mg II k 2796"], stack=True)
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI))
    sot = image_data(next(p for p in irispy_test_files if "Gband" in p.name))
    aia = image_data(next(iris_tree.rglob("aia_l2_*.fits")))
    maps = line_moments(sns[1], 1402.77)
    plain = Data(label="plain table", x=[1.0, 2.0])
    cube, _ = spectral_cube(tmp_path / "cube.fits", (7, 12, 16))
    app.data_collection.extend([*sns, scanning, stack, sji, sot, aia, maps, plain, cube])
    group = app.data_collection.new_subset_group()
    raster = [
        "Set rest wavelength…",
        "IRIS: radiometric calibration",
        "IRIS: correct wavelength drift…",
        "IRIS: subtract mean spectrum",
        "IRIS: line maps…",
    ]
    mg_ii, bursts = "IRIS: Mg II features…", "IRIS: detect UV bursts…"
    ratio, dust, north_up = "Line ratio diagnostic…", "IRIS: remove dust", "IRIS: north up"
    regrid = "IRIS: regrid on time"
    rebin, shift, quick = "IRIS: rebin…", "IRIS: shift pointing…", "Quicklook…"
    expected = [
        ([plain], []),
        ([cube], [quick, raster[0]]),  # a cube of another instrument
        ([sns[0]], [quick, *raster, regrid, rebin, shift]),  # sit-and-stare C II
        ([sns[1]], [quick, *raster, bursts, regrid, rebin, shift]),  # Si IV
        ([sns[2]], [quick, *raster, mg_ii, regrid, rebin, shift]),  # Mg II k
        ([scanning], [quick, *raster, rebin, shift]),  # scanning C II: not on time
        ([stack], [quick, *raster, mg_ii, regrid, rebin, shift]),
        ([sji], [quick, bursts, dust, north_up, regrid, rebin, shift]),  # 1400
        ([sot], [north_up, regrid, rebin, shift]),
        ([aia], [north_up, regrid, rebin, shift]),
        ([maps], [ratio, shift]),
        ([group], []),
        ([sns[0], sji], []),
        ([maps, sns[1]], [ratio]),
    ]
    installed = UserAction._can_trigger is glue_patches.user_action_can_trigger
    assert installed == glue_patches.needs_layer_action_applies_workaround()  # probes glue-qt's own registry
    tree = app._layer_widget.ui.layerTree
    labels = [action.label for action in layer_action if action.callback.__module__[:10] == "glue_solar"]
    for layers, shown in expected:
        tree.set_selected_layers(layers)
        assert [a.text() for a in tree.actions() if a.text() in labels and a.isVisible()] == shown, layers[0].label
    # a check that faults, not refuses, leaves its entry shown, and running it shows the fault
    monkeypatch.setattr("glue_solar.sources.iris.GlueWCS", None)  # isinstance() raises TypeError
    tree.set_selected_layers([plain])
    [action] = [a for a in tree.actions() if a.text() in labels and a.isVisible()]
    assert action.text() == "IRIS: shift pointing…"
    errors = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QMessageBox, "exec_", lambda box: errors.append(box.text()))
    action.trigger()
    [text] = errors
    assert text.startswith("Could not shift the pointing\nisinstance() arg 2 must be a type")


def test_only_entries_for_iris_data_alone_say_iris(app, tmp_path):
    """
    'IRIS: ' starts the data actions that take IRIS data alone, those a spectral cube of another instrument, two plain
    maps and a DKIST mosaic's tile are not offered, and no entry of glue-solar's names what it applies to in
    parentheses.
    """
    from glue_solar.tests.test_dkist import vbi_like

    cube, _ = spectral_cube(tmp_path / "cube.fits", (7, 12, 16))
    maps = [Data(label=f"map {i}", values=np.ones((3, 4))) for i in range(2)]
    tiles = [vbi_like(f"VBI MOSAIC (1, {k})", north=4 * k) for k in (1, 2)]
    for tile in tiles:  # opened from an ASDF file alone, its frames' seeing from its headers
        tile._mosaic, tile._quality = tiles, {"ATMOS_R0": np.full(4, 0.1)}
        files = SimpleNamespace(basepath=tmp_path, fileuri_array=np.array([f"{k}.fits" for k in range(4)]))
        tile._dataset, tile._present = SimpleNamespace(files=files), np.zeros(4, bool)
    app.data_collection.extend([cube, *maps, *tiles])
    tree = app._layer_widget.ui.layerTree
    ours = [action.label for action in layer_action if action.callback.__module__[:10] == "glue_solar"]
    offered = set()
    for layers in ([cube], maps, tiles[:1]):
        tree.set_selected_layers(layers)
        offered |= {action.text() for action in tree.actions() if action.text() in ours and action.isVisible()}
    assert offered == {
        "Quicklook…",
        "Set rest wavelength…",
        "Line ratio diagnostic…",
        "Mosaic…",
        "Frame quality…",
        "Download these frames…",
    }
    assert [label for label in ours if label.startswith("IRIS: ")] == [label for label in ours if label not in offered]
    plugins = [label for label, callback in menubar_plugin if callback.__module__[:10] == "glue_solar"]
    saves = [SaveSequenceTool.action_text, SaveProfileTool.action_text]  # in glue's save menus
    assert not any(label.startswith("IRIS") or "(" in label for label in [*plugins, *saves])
    assert not any("(" in label for label in ours)


def test_quicklook_opens_each_kind(app, tmp_path, irispy_test_files):
    """'Quicklook…' opens an IRIS raster's or slit-jaw image's observation, an SST cube or a spectral cube."""
    sns = raster_data([find_irispy_test_file(irispy_test_files, RASTER)], ["Si IV 1403", "Mg II k 2796"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI))
    write_sst_cube(tmp_path / "sst.fits")
    cube, _ = spectral_cube(tmp_path / "cube.fits", (7, 12, 16))
    app.data_collection.extend([*sns, sji, sst_data(tmp_path / "sst.fits"), cube])
    for data in [sns[0], sji, *app.data_collection[-2:]]:
        quicklook_cube(data, app.data_collection)
    assert app.tab_names[1:] == ["IRIS 3620258102", "IRIS 3620258102", "SST sst", "cube"]
    for tab, raster in ((1, sns[0]), (2, sns[1])):  # the window chosen, or from a slit-jaw image Mg II k, as the browser
        assert {viewer.state.reference_data.label for viewer in app.viewers[tab]} == {raster.label, sji.label}


def test_quicklook_opens_the_scan_and_window_chosen(app, irispy_test_files):
    # a late scan of an observation's files opened one by one: its quicklook was of the first, 2 hours earlier
    files = [path for path in sorted(irispy_test_files) if "3860258481_raster" in path.name]
    app.data_collection.extend(raster_data(files, ["Si IV 1403", "Mg II k 2796"]))
    late = app.data_collection["Si IV 1403 2014-03-29 14:09 scan 2"]
    exposures = raster_data([find_irispy_test_file(irispy_test_files, RASTER)], ["Mg II k 2796"])
    regridded = regrid_on_time(exposures[0])  # and one regridded on time was of the original
    app.data_collection.extend([*exposures, regridded])
    for chosen in (late, regridded):
        quicklook_cube(chosen, app.data_collection)
        assert {viewer.state.reference_data for viewer in app.viewers[-1]} == {chosen}


_QT_5_IMPORT = """
import sys

import qtpy

qtpy.QT6, qtpy.API_NAME = False, "PyQt5"
try:
    import glue_solar
except RuntimeError:
    print(*[name for name in sys.modules if name.startswith("glue_solar")], "|")
"""


def test_import_refuses_qt_5_before_anything_registers():
    # in a process of its own, as glue_solar is imported here
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    result = subprocess.run([sys.executable, "-c", _QT_5_IMPORT], env=env, capture_output=True, text=True)
    assert result.stdout == "|\n", result.stderr[-2000:]
    # glue logs a plugin that fails to load only at info level, which it does not show
    assert re.search(r"glue-solar needs Qt 6 \(PyQt6\), not PyQt5 .* QT_API unset or set it to pyqt6", result.stderr)


_RENAMED_IMPORT = """
import glue.core.state

del glue.core.state._save_component  # a private name glue-solar imports, as in a glue that renames it
try:
    import glue_solar
except ImportError:
    print("raised")
"""


def test_import_logs_an_error_where_glue_lacks_a_name_it_imports():
    # in a process of its own, as glue_solar is imported here
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    result = subprocess.run([sys.executable, "-c", _RENAMED_IMPORT], env=env, capture_output=True, text=True)
    assert result.stdout == "raised\n", result.stderr[-2000:]
    # glue logs a plugin that fails to load only at info level, which it does not show
    assert re.search(r"glue-solar could not be imported: ImportError\(.*_save_component", result.stderr)


def test_a_failure_in_setup_shows_what_failed(qtbot, monkeypatch):
    def add(name):
        raise AttributeError("glue has no colormaps")  # as a glue that renames what setup changes

    monkeypatch.setattr(glue_solar, "_add_colormap", add)
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QMessageBox, "exec_", lambda box: shown.append((box.text(), box.detailedText())))
    splash = QtSplashScreen()  # glue-qt's at its start, which stays on top
    qtbot.addWidget(splash)
    splash.show()
    glue_solar.setup()
    [(text, details)] = shown
    assert text == (
        "glue-solar did not set up in full, so some of its tools or menu entries are missing\nglue has no colormaps"
    )
    assert "_add_colormap(name)" in details
    assert not splash.isVisible()
    monkeypatch.setattr(QApplication, "instance", lambda: None)  # a script's, before any application
    with pytest.raises(AttributeError, match="glue has no colormaps"):
        glue_solar.setup()
    assert len(shown) == 1


_PLUGIN_LOAD = """
import sys

from qtpy.QtCore import Qt

import glue_solar

glue_solar.setup()  # before glue-qt's application loads, as at glue's start
# and the Profile fitter's astropy.modeling to the first Profile viewer
print(
    *[name for name in ("irispy", "sunpy.map", "ndcube", "fiasco", "spectral_cube", "astropy.modeling") if name in sys.modules],
    "|",
)

import sunpy.data.test
import sunpy.map
from glue.core.parsers import parse_data

# as ``qglue`` adds what a parser gives
print(*[data.label for data in parse_data(sunpy.map.Map(sunpy.data.test.get_test_filepath("aia_171_level1.fits")), "aia")])

from glue_qt.app import GlueApplication
from glue_qt.config import keyboard_shortcut

from glue_solar.quicklook import QuicklookImageViewer

print(*(key in keyboard_shortcut.members[QuicklookImageViewer] for key in (Qt.Key_Tab, Qt.Key_Backspace)))

from glue.core import Data
from glue_qt.app.application import GlueApplication
from glue_qt.viewers.profile import ProfileViewer

from astropy.wcs import WCS

app = GlueApplication()
data = Data(label="C II", flux=[1.0, 2, 1], coords=WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRVAL1": 1334}))
data.meta["rest_wavelength"] = 1335.7079
app.data_collection.append(data)
viewer = app.new_data_viewer(ProfileViewer, data=data)
viewer.state.x_att = data.world_component_ids[0]
viewer.toolbar.active_tool = "profile-analysis"

from glue_solar.fitters import GaussianConstantFitter, _Settings

_Settings.exec_ = lambda dialog: print(*dialog.choices)
tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
tools.fit_function = GaussianConstantFitter
tools.ui.button_settings.click()
"""


def test_plugin_load_leaves_the_readers_libraries_to_the_first_read():
    # in a process of its own, since the other tests import them, and load glue-qt's application, which registers its
    # Tab and Backspace, first
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    result = subprocess.run([sys.executable, "-c", _PLUGIN_LOAD], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]
    # a map made after the plugin loaded still finds its parser, the quicklook panels take glue-qt's Tab and Backspace, and
    # the first Profile viewer's Settings lists the window's main lines, though glue loads the fitter only as it opens
    assert result.stdout.splitlines() == [
        "|",
        "aia-AIA 171.0 Angstrom 2011-02-15 00:00:00",
        "True True",
        "Automatic C II 1335.6626 C II 1335.7079",
    ]


def test_data_factory_claims_only_iris_files_and_aligned_aia_cutouts(iris_tree):
    import sunpy.data.test

    d, t, o = OBS_A
    sji = iris_tree / f"{MD5}iris_l2_{d}_{t}_{o}_SJI_1400_t000.fits.gz"
    aia = iris_tree / f"{MD5}iris_l2_{d}_{t}_{o}_SDO" / f"aia_l2_{d}_{t}_{o}_171.fits"
    assert is_iris_fits(str(sji))
    assert is_iris_fits(str(aia))  # by name and INSTRUME, as the browser takes them: TELESCOP is blank
    assert not is_iris_fits(sunpy.data.test.get_test_filepath("aia_171_level1.fits"))  # a sunpy Map
    assert not is_iris_fits(str(iris_tree / "notes.txt"))


def test_iris_file_of_another_level_opens_with_glues_fits_reader(tmp_path):
    # a Level 1.5 file, which gives its level in LVL_NUM alone, and a product made from a Level 2 raster
    for name, keys in (("iris20231007_00000833_nuv", {"INSTRUME": "NUV", "LVL_NUM": 1.5}),
                       ("line_moments", {"INSTRUME": "SPEC", "DATA_LEV": 3.0})):
        path = tmp_path / f"{name}.fits"
        fits.PrimaryHDU(np.zeros((4, 5), np.float32), fits.Header({"TELESCOP": "IRIS", **keys})).writeto(path)
        data = load_data(str(path))  # irispy reads Level 2 only, so the IRIS reader fails on it
        assert (data.label, data.shape) == (name, (4, 5))
        assert [cid.label for cid in data.main_components] == ["PRIMARY"]  # as glue's reader names an HDU's data
        assert not is_iris_fits(str(path))


def test_a_file_of_two_image_hdus_opens_as_a_sunpy_map_each(tmp_path):
    from astropy.coordinates import SkyCoord

    import sunpy.map
    from sunpy.coordinates import frames

    center = SkyCoord(0 * u.arcsec, 0 * u.arcsec, obstime="2020-01-01", observer="earth", frame=frames.Helioprojective)
    hdus = []
    for hdu, wavelength, unit in ((fits.PrimaryHDU, 171, "G"), (fits.ImageHDU, 193, 0)):  # a number, as some files'
        header = sunpy.map.make_fitswcs_header((4, 5), center, scale=[1, 1] * u.arcsec / u.pix,
                                               wavelength=wavelength * u.AA)
        header["bunit"] = unit
        hdus.append(hdu(np.full((4, 5), float(wavelength)), fits.Header(header)))
    fits.HDUList(hdus).writeto(tmp_path / "maps.fits")
    maps = load_data(str(tmp_path / "maps.fits"), factory=read_sunpy_map)  # as the file type "sunpy Map" opens it
    assert [data.label for data in maps] == [
        "sunpy-map- 171.0 Angstrom 2020-01-01 00:00:00",
        "sunpy-map- 193.0 Angstrom 2020-01-01 00:00:00",
    ]
    assert [data[data.main_components[0]][0, 0] for data in maps] == [171, 193]
    assert [data.get_component(data.main_components[0]).units for data in maps] == ["G", ""]  # the map's own, if any


def test_open_real_sji_through_load_data(irispy_test_files):
    path = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    data = load_data(str(path))
    assert data.label == "SJI 1400 2021-09-05 00:18"
    assert data.shape == (62, 40, 37)
    assert data.style.preferred_cmap.name == "irissji1400"
    # SJI keeps time in its gWCS rather than an extra coordinate; every frame gets its UTC time
    expected_times = read_sji(path).axis_world_coords("time")[0]
    np.testing.assert_array_equal(data["Time"][:, 0, 0], expected_times.utc.to_value("datetime64"))
    np.testing.assert_array_equal(data["Time"][:, -1, -1], expected_times.utc.to_value("datetime64"))


@pytest.mark.remote_data
def test_open_real_aia_cutout_through_load_data(irispy_data):
    [path] = [
        p for p in irispy_data("iris_l2_20250519_165924_3640107442_cutout_SDO.tar.gz") if p.endswith("_1700.fits")
    ]
    data, browser = load_data(path), image_data(path)  # File -> Open gives what the observation browser loads
    assert isinstance(data.coords, GlueWCS)
    assert data.label == browser.label == "AIA 1700 2025-05-19 16:59"
    assert [cid.label for cid in data.components] == [cid.label for cid in browser.components]
    np.testing.assert_array_equal(data[data.id["Time"]], browser[browser.id["Time"]])
    assert describe.role(data) == "aia"
    assert regrid_on_time(data).meta["time_step"] == pytest.approx(24, abs=0.01)  # as it times a slit-jaw image


@pytest.mark.parametrize(
    ("name", "label", "units"),
    [
        ("_Gband4305_FG_", "SOT G band 4305 2015-08-30 07:09 from 10:04", "DN"),
        ("_TFNaI5896_MG_", "SOT TF Na I 5896 2016-01-08 19:12 from 19:04", ""),
        ("_blapp_index_", "SOT 6302A B_LOS 2016-01-08 19:12 scan 18:50:06", "G"),  # a slit scan of its file's time
    ],
)
def test_open_sot_cube_through_load_data(tmp_path, irispy_test_files, name, label, units):
    # Hinode/SOT cubes of IRIS Technical Note 32 load as AIA cutouts do, in their own unit
    [source] = [path for path in irispy_test_files if name in path.name]
    path = shutil.copy2(source, tmp_path)
    with fits.open(path, mode="update") as hdul:
        hdul[0].data[0, 0, 0] = -200  # IRIS's fill code, a value in a SOT cube
    data, cube = load_data(path), read_sji(path)
    assert isinstance(data.coords, GlueWCS)
    assert (data.label, data.style.preferred_cmap.name) == (label, "hinodesotintensity")  # fields too, as SOTMap
    # no slit or PZT offset, which a slit-jaw image's "Frame time" tooltip gives too
    assert tools._pointing(data.meta, 0) == f"FOV center {data.meta['xcenix'][0]:.2f}″, {data.meta['ycenix'][0]:.2f}″"
    assert describe.role(data) == "aia"  # which follows the time as an AIA cutout
    name = data.main_components[0].label
    science = data.get_component(name)
    assert science.units == units
    assert (science.data[0, 0, 0], data[f"{name} mask"][0, 0, 0]) == (-200, 0)
    if "scan" not in label:  # regridded on time, kept too, as 'IRIS: rebin…' keeps it; a slit scan has one time
        regridded = regrid_on_time(data)
        assert (regridded[name][0, 0, 0], regridded[f"{name} mask"][0, 0, 0]) == (-200, 0)
    np.testing.assert_array_equal(science.data, cube.data)  # NaN where missing, and negative fields kept
    assert (data.find_component_id(f"{name} DN / s") is not None) == (units == "DN")
    sky, times = cube.axis_world_coords()  # each frame at its own pointing
    np.testing.assert_array_equal(data["Time"][:, 0, 0], times.utc.to_value("datetime64"))
    for axis, expected in (("Longitude", sky.Tx), ("Latitude", sky.Ty)):
        np.testing.assert_allclose(data[f"Helioprojective {axis}"], expected.to_value(u.arcsec), rtol=0, atol=1e-9)


def test_open_real_raster_through_load_data(irispy_test_files):
    path = find_irispy_test_file(irispy_test_files, "iris_l2_20140329_140938_3860258481_raster_t000_r00000.fits")
    datasets = load_data(str(path))
    assert len(datasets) == 9
    assert datasets[0].label == "C II 1336 2014-03-29 14:09 scan 0"  # its raster number, one of several
    assert datasets[0].shape == (8, 109, 17)
    assert datasets[0].find_component_id("Time") is not None


def _cmap_menu(viewer):
    """The colormap menu of the viewer's first layer."""
    return viewer.layer_view().layout_style_widgets[viewer.layers[0]].ui.combodata_cmap


# sunpy's RHESSI test image has no observer position
@pytest.mark.filterwarnings("ignore:Missing metadata for observer")
def test_every_sunpy_colormap_is_listed(qtbot, monkeypatch, irispy_test_files):
    import sunpy.data.test
    from sunpy.visualization.colormaps import cmlist

    # glue's own colormaps only, which glue lists on first use
    monkeypatch.setattr(colormaps, "_members", [])
    monkeypatch.setattr(colormaps, "_loaded", False)
    glue_solar.setup()
    glue_solar.setup()
    listed = colormaps.default_members() + [[cmlist[name].name, cmlist[name]] for name in sorted(cmlist)]
    listed.append(["Blue-Red", matplotlib.colormaps["RdBu_r"]])  # the line maps' velocities
    assert colormaps.members == listed
    sji = load_data(str(find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("SJI_1400_t000"))))
    rhessi = read_sunpy_map(sunpy.data.test.get_test_filepath("hsi_image_20101016_191218.fits"))
    assert colormaps.members == listed  # a map's own already
    app = GlueApplication()
    qtbot.addWidget(app)
    app.data_collection.extend([sji, rhessi])
    for data, cmap in ((sji, cmlist["irissji1400"]), (rhessi, cmlist["rhessi"])):
        menu = _cmap_menu(app.new_data_viewer(ImageViewer, data=data))
        assert menu.currentText() == cmap.name
        assert [[menu.itemText(i), menu.itemData(i).data] for i in range(menu.count())] == listed


def test_colormap_icons_are_drawn_once(qtbot, monkeypatch):
    from glue_qt.utils import colors

    glue_solar.setup()  # every sunpy colormap listed
    assert colors.QColormapCombo._update_icons is glue_patches.update_icons  # always, probing at the first combo
    with monkeypatch.context() as patch:  # the patch probes glue-qt's method within this probe
        patch.setattr(glue_patches, "_needs", glue_patches._needs.__wrapped__)
        assert not glue_patches.needs_icon_cache_workaround(glue_patches.update_icons)
    first = colors.QColormapCombo()
    qtbot.addWidget(first)
    drawn, draw = [], colors.cmap2pixmap
    monkeypatch.setattr(colors, "cmap2pixmap", lambda *args, **kwargs: drawn.append(args) or draw(*args, **kwargs))
    second = colors.QColormapCombo()
    qtbot.addWidget(second)
    assert second.width() == first.width()
    assert not drawn
    assert not second.itemIcon(0).isNull()
    # keyed on the colormap, not its name: sunpy has two of each of these
    i, j = [k for k in range(first.count()) if first.itemText(k) == "SOHO LASCO C2"]
    assert first.itemIcon(i).cacheKey() != first.itemIcon(j).cacheKey()


def test_a_session_restores_a_sunpy_colormap_it_names(qtbot, monkeypatch, tmp_path):
    import matplotlib

    from sunpy.visualization.colormaps import cmlist

    # glue restores a colormap from matplotlib's by its name. rhessi's name is its sunpy key, under which sunpy lists
    # it there; the HMI magnetogram's, as most are, is not: the plugin's setup lists each under its own name too
    names = "rhessi", cmlist["hmimag"].name
    matplotlib.colormaps.unregister(names[1])
    monkeypatch.setattr(colormaps, "_members", [])
    monkeypatch.setattr(colormaps, "_loaded", False)
    glue_solar.setup()
    app = GlueApplication()
    qtbot.addWidget(app)
    image = Data(label="image", flux=np.arange(20.0).reshape(4, 5))
    app.data_collection.append(image)
    app.new_data_viewer(ImageViewer, data=image)
    app.save_session(str(tmp_path / "cmap.glu"))
    session = (tmp_path / "cmap.glu").read_text()
    for name in names:
        (tmp_path / "cmap.glu").write_text(session.replace('"cmap": "gray"', f'"cmap": "{name}"'))
        restored = GlueApplication.restore_session(str(tmp_path / "cmap.glu"))
        qtbot.addWidget(restored)
        assert _cmap_menu(restored.viewers[0][0]).currentText() == name


def test_a_colormap_menu_names_the_layers_colormap_of_equal_colors(app, qtbot, monkeypatch, tmp_path):
    from echo.qt import connect

    import sunpy.data.test

    installed = connect._find_combo_data is glue_patches.find_combo_data
    assert installed == glue_patches.needs_combo_match_workaround()  # probes echo's own function
    assert not glue_patches.needs_combo_match_workaround(glue_patches.find_combo_data)
    # sunpy's AIA 171 colormap has the colors of SUVI 171, listed before it, and of EUI 174
    aia = read_sunpy_map(sunpy.data.test.get_test_filepath("aia_171_level1.fits"))
    app.data_collection.append(aia)
    assert _cmap_menu(app.new_data_viewer(ImageViewer, data=aia)).currentText() == "SDO AIA 171.0 Angstrom"
    app.save_session(str(tmp_path / "aia.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "aia.glu", show=True)
    menu = _cmap_menu(restored.viewers[0][0])
    assert menu.currentText() == "SDO AIA 171.0 Angstrom"
    for i in range(menu.count()):  # each entry, picked after the one before it
        menu.setCurrentIndex(i)
        assert menu.currentText() == menu.itemText(i)


def test_gamma_stretches_are_listed_and_restored(app, qtbot, monkeypatch, tmp_path):
    glue_solar.setup()
    image = Data(label="image", flux=np.arange(20.0).reshape(4, 5))
    app.data_collection.append(image)
    viewer = app.new_data_viewer(ImageViewer, data=image)
    menu = viewer.layer_view().layout_style_widgets[viewer.layers[0]].ui.combosel_stretch
    gammas = ["Gamma 0.4", "Gamma 0.75", "Gamma 1.5", "Gamma 2.2"]
    assert [menu.itemText(i) for i in range(menu.count())][-4:] == gammas
    menu.setCurrentIndex(menu.findText("Gamma 0.75"))
    assert viewer.state.layers[0].stretch == "gamma_0.75"  # sessions save the key; one renamed fails to restore
    assert isinstance(viewer.state.layers[0].stretch_object, PowerStretch)
    assert viewer.state.layers[0].stretch_object.a == 0.75
    app.save_session(str(tmp_path / "gamma.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "gamma.glu", show=True)
    assert restored.viewers[0][0].state.layers[0].stretch_object.a == 0.75


def test_iris_image_layers_render_nan_transparent(app, irispy_test_files):
    sji = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    sji = load_data(str(sji))
    still = Data(label="still", flux=np.array([[np.nan, 1.0], [2.0, 3.0]]))
    app.data_collection.extend([sji, still])

    viewer = app.new_data_viewer(ImageViewer, data=sji)
    assert viewer.layers[0].state.cmap_bad == (0, 0, 0, 0)
    assert viewer.layers[0].state.percentile == 99.5  # not glue's Min/Max, of a few hot pixels
    frame = sji[viewer.layers[0].state.attribute][0]
    iy, ix = np.argwhere(np.isnan(frame))[0]
    image = viewer.axes._composite(bounds=[(-0.5, frame.shape[0] - 0.5, frame.shape[0]), (-0.5, frame.shape[1] - 0.5, frame.shape[1])])
    np.testing.assert_array_equal(image[iy, ix], [1, 1, 1, 1])  # the white background shows through

    other = app.new_data_viewer(ImageViewer, data=still)  # not IRIS: glue's default stays
    assert other.layers[0].state.cmap_bad is None


def test_aia_cutout_fill_renders_transparent(app, tmp_path, iris_tree):
    d, t, o = OBS_A
    source = iris_tree / f"{MD5}iris_l2_{d}_{t}_{o}_SDO" / f"aia_l2_{d}_{t}_{o}_171.fits"
    clean = image_data(source)
    assert not np.isnan(clean[clean.main_components[0]]).any()  # no fill

    path = tmp_path / source.name
    shutil.copy2(source, path)
    with fits.open(path, mode="update") as hdul:
        hdul[0].data[0, 1, 2] = -200
        hdul[0].data[0, 2, 3] = -199
    aia = image_data(path)
    flux = np.asarray(aia[aia.main_components[0]])
    assert flux.dtype == np.float32
    np.testing.assert_array_equal(np.argwhere(np.isnan(flux)), [[0, 1, 2], [0, 2, 3]])

    app.data_collection.append(aia)
    viewer = app.new_data_viewer(ImageViewer, data=aia)
    image = viewer.axes._composite(bounds=[(-0.5, 3.5, 4), (-0.5, 4.5, 5)])
    np.testing.assert_array_equal(image[1, 2], [1, 1, 1, 1])  # the white background shows through


def test_help_opens_the_user_guide_and_the_issues(monkeypatch):
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    help_iris(None, None)
    assert opened == [
        "https://glue-solar.readthedocs.io/en/latest/user_guide/index.html",
        "https://github.com/glue-viz/glue-solar/issues",
    ]


SIT_AND_STARE = "iris_l2_20210905_001833_3620258102_{}.fits"
PATCHED_LABELS = (glue_patches.update_x_axislabel, glue_patches.update_y_axislabel)


def test_axis_label_workaround_installs_only_where_glue_needs_it(app, qtbot, monkeypatch, irispy_test_files):
    installed = ImageViewer.update_x_axislabel is glue_patches.update_x_axislabel
    assert installed == glue_patches.needs_axis_label_workaround()  # probes glue-qt's own methods
    assert not glue_patches.needs_axis_label_workaround(PATCHED_LABELS)
    sji = load_data(str(find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("SJI_1400_t000"))))
    app.data_collection.append(sji)
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    viewer.figure.canvas.draw()
    calls = count_tick_work(monkeypatch, viewer.axes)
    coords = viewer.axes.coords
    viewer.state.slices = (5, 0, 0)  # a frame step
    assert viewer.axes.coords is not coords  # glue reset the axes, and set both labels twice
    # glue-core alone: 2 set_xlabel, 2 set_ylabel and 12 tick updates, then the draw places them again
    assert calls == {}
    viewer.figure.canvas.draw()
    assert calls == {"_update_ticks": 3}  # one per coordinate: longitude, latitude and the hidden time
    draw, draws = viewer.figure.canvas.draw, []
    monkeypatch.setattr(viewer.figure.canvas, "draw", lambda *args: draws.append(args) or draw(*args))
    qtbot.wait(10)  # draws already queued
    draws.clear()
    viewer.state.x_axislabel = "typed"  # in the axes options: it shows at once
    qtbot.waitUntil(lambda: bool(draws), timeout=1000)
    assert viewer.axes.coords[0].get_axislabel() == "typed"
    app.data_collection.remove(sji)  # glue keeps x_att without its reference data
    viewer.state.x_axislabel, viewer.state.y_axislabel_weight = "empty", "bold"


def test_a_2021_scatter_ticks_in_2021(app):
    installed = glue.utils.matplotlib.datetime64_to_mpl is glue_patches.datetime64_to_mpl
    assert installed == glue_patches.needs_date_epoch_workaround()  # probes glue's own conversion
    assert not glue_patches.needs_date_epoch_workaround(glue_patches.datetime64_to_mpl)
    when = np.array(["2021-09-05T00:00", "2021-09-06T00:00"], "datetime64[ns]")
    np.testing.assert_array_equal(glue_patches.mpl_to_datetime64(glue_patches.datetime64_to_mpl(when)), when)
    data = Data(time=when, value=[1.0, 2.0], label="dates")
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ScatterViewer, data=data)
    viewer.state.x_att = data.id["time"]
    viewer.figure.canvas.draw()
    assert {date.year for date in mdates.num2date(viewer.axes.get_xlim())} == {2021}  # glue alone: 3990


def test_a_scatter_plot_of_linked_times(app):
    installed = DerivedComponent.datetime.fget is glue_patches.derived_datetime
    assert installed == glue_patches.needs_derived_datetime_workaround()  # probes glue's own property
    assert not glue_patches.needs_derived_datetime_workaround(DerivedComponent.datetime)
    when = np.array(["2021-09-05T00:00", "2021-09-06T00:00"], "datetime64[ns]")
    first, second = (Data(time=when, value=[1.0, 2.0], label=label) for label in ("first", "second"))
    app.data_collection.extend([first, second])
    app.data_collection.add_link([LinkSame(first.id[name], second.id[name]) for name in ("time", "value")])
    viewer = app.new_data_viewer(ScatterViewer, data=first)
    viewer.state.x_att = first.id["time"]
    viewer.add_data(second)  # glue alone: "Unknown data kind"
    assert all(layer.enabled for layer in viewer.layers)


def test_a_slit_jaw_redraw_reuses_its_coordinates(app, monkeypatch, irispy_test_files):
    sji = image_data(find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("SJI_1400_t000")))
    app.data_collection.append(sji)
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    wrapped = sji.coords._wcs
    convert, inputs = wrapped.pixel_to_world_values, []

    def counted(*pixel):
        inputs.append(tuple(np.asarray(p).tobytes() for p in pixel))
        return convert(*pixel)

    monkeypatch.setattr(wrapped, "pixel_to_world_values", counted)
    for frame in (0, 5):
        viewer.state.slices = (frame, 0, 0)
        inputs.clear()
        viewer.figure.canvas.draw()
        # WCSAxes asks most of its questions twice in a draw (without the memo: 37 conversions, 17 different)
        assert inputs
        assert len(set(inputs)) == len(inputs)
        inputs.clear()
        viewer.figure.canvas.draw()
        assert inputs == []  # an unchanged redraw, as for a subset or contrast change, converts nothing


def drawn_labels(viewer):
    """The viewer's canvas, and the text, spines and box of each WCSAxes coordinate's axis label on a spine."""
    canvas = viewer.figure.canvas
    canvas.draw()
    labels = [
        (coord.get_axislabel(), coord.get_axislabel_position(), coord._axislabels.get_window_extent().bounds)
        for coords in viewer.axes._all_coords  # the world coordinates and any overlay, such as exposure numbers
        for coord in coords
        if coord.get_axislabel_position()
    ]
    return bytes(canvas.buffer_rgba()), labels


def own_names(viewer):
    """Whether each world coordinate labeled on a spine has its own name as its label."""
    names = viewer.state.reference_data.coords.world_axis_names
    shown = [coord for coord in viewer.axes.coords if coord.get_axislabel_position()]
    return all(coord.get_axislabel() == names[coord.coord_index] for coord in shown)


SCANNING = "iris_l2_20140329_140938_3860258481_raster_t000_r00000.fits"


@pytest.mark.parametrize(
    "case",
    [
        "slit-jaw",
        "slit-jaw rolled 30°",
        "raster map",
        "spectrogram",
        "sit-and-stare exposures",
        "λ–time",
        "map",
        "no WCS",
        "λ–step",
        "slit-jaw rolled 60°",
    ],
)
def test_axis_labels_on_their_coordinates_draw_as_glues(app, qtbot, tmp_path, irispy_test_files, case):
    from glue_solar.conftest import OBS_A, _header, _write_image, startobs

    def rolled(roll):
        d, t, o = OBS_A
        path = tmp_path / f"iris_l2_{d}_{t}_{o}_SJI_1400_t000.fits"
        _write_image(path, _header("SJI", o, startobs(d, t), TDESC1="SJI_1400", TWAVE1=1400.0, NWIN=1), roll=roll)
        return image_data(path)

    def raster(name, window):
        return raster_data([find_irispy_test_file(irispy_test_files, name)], [window])[0]

    def plain_map():
        wcs = WCS(naxis=2)
        wcs.wcs.ctype, wcs.wcs.cunit = ["HPLN-TAN", "HPLT-TAN"], ["arcsec", "arcsec"]
        wcs.wcs.crpix, wcs.wcs.cdelt, wcs.wcs.crval = [25, 30], [0.6, 0.6], [100, -200]
        return Data(label="map", flux=np.random.default_rng(0).random((60, 50)), coords=wcs)

    def cube():
        return Data(label="cube", flux=np.random.default_rng(1).random((8, 40, 50)))

    sji = find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("SJI_1400_t000"))
    sit_and_stare = SIT_AND_STARE.format("raster_t000_r00000")
    # the dataset, its x and y pixel axes, and the slices of two steps, the second after an axis swap
    data, x, y, steps = {
        "slit-jaw": (lambda: image_data(sji), 2, 1, [(5, 0, 0), (6, 0, 0)]),
        "slit-jaw rolled 30°": (lambda: rolled(30), 2, 1, [(1, 0, 0), (2, 0, 0)]),
        "raster map": (lambda: raster(SCANNING, "C II 1336"), 0, 1, [(0, 0, 8), (0, 0, 9)]),
        "spectrogram": (lambda: raster(SCANNING, "C II 1336"), 2, 1, [(3, 0, 0), (4, 0, 0)]),
        "sit-and-stare exposures": (lambda: raster(sit_and_stare, "Si IV 1403"), 0, 1, [(0, 0, 5), (0, 0, 6)]),
        "λ–time": (lambda: raster(sit_and_stare, "Si IV 1403"), 2, 0, [(0, 20, 0), (0, 21, 0)]),
        "map": (plain_map, 1, 0, []),
        "no WCS": (cube, 2, 1, [(3, 0, 0), (4, 0, 0)]),
        "λ–step": (lambda: raster(SCANNING, "C II 1336"), 2, 0, [(0, 50, 0), (0, 51, 0)]),
        "slit-jaw rolled 60°": (lambda: rolled(60), 2, 1, [(1, 0, 0), (2, 0, 0)]),
    }[case]
    data = data()
    app.data_collection.append(data)
    viewers = []
    for updates in (glue_patches._original_update_axislabels, PATCHED_LABELS):
        with pytest.MonkeyPatch.context() as patch:  # a viewer keeps the label updates it was made with
            patch.setattr(ImageViewer, "update_x_axislabel", updates[0])
            patch.setattr(ImageViewer, "update_y_axislabel", updates[1])
            viewers.append(app.new_data_viewer(ImageViewer, data=data))
    for viewer in viewers:
        viewer.state.x_att, viewer.state.y_att = data.pixel_component_ids[x], data.pixel_component_ids[y]
    glues, ours = viewers
    for step in [None, steps[:1], "swap", steps[1:], "style"]:
        for viewer in viewers:
            if step == "swap":
                viewer.state.x_att, viewer.state.y_att = viewer.state.y_att, viewer.state.x_att
            elif step == "style":  # as set in the axes options
                viewer.state.x_axislabel_size, viewer.state.x_axislabel_weight = 14, "bold"
                viewer.state.y_axislabel_size, viewer.state.y_axislabel_weight = 7, "light"
            elif step:
                viewer.state.slices = step[0]
        if case == "λ–step":
            # no latitude tick labels, which pointing jitter piles up (FrameTimeTool), so longitude takes the step
            # axis' near side, where glue labels it: the same drawing
            assert drawn_labels(ours)[0] == drawn_labels(glues)[0]
        elif case != "slit-jaw rolled 60°":
            assert drawn_labels(ours) == drawn_labels(glues)
            if case in ("sit-and-stare exposures", "λ–time"):  # with the exposure numbers of the frame-time tool
                assert any(text.startswith("Exposure") for text, _, _ in drawn_labels(ours)[1])
        else:
            # WCSAxes shows a coordinate on another spine than the axis glue maps it to: past a 45° roll,
            # latitude along x. glue labels the coordinates on the bottom and left spines after the x and y
            # axes; each coordinate keeps its own name here.
            assert drawn_labels(ours)[0] != drawn_labels(glues)[0]
            assert own_names(ours)
            assert not own_names(glues)
    if case in ("map", "no WCS"):  # restored from a session, which can hold plain Data but not yet IRIS data
        app.save_session(str(tmp_path / "labels.glu"))
        sessions = []
        for updates in (glue_patches._original_update_axislabels, PATCHED_LABELS):
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(ImageViewer, "update_x_axislabel", updates[0])
                patch.setattr(ImageViewer, "update_y_axislabel", updates[1])
                # not shown, as the first would draw once more as the second opens, for a rounding error's difference
                sessions.append(GlueApplication.restore_session(str(tmp_path / "labels.glu"), show=False))
            qtbot.addWidget(sessions[-1])
        glues, ours = (session.viewers[0][0] for session in sessions)  # swapped and styled
        assert drawn_labels(ours) == drawn_labels(glues)


def test_a_draw_queued_as_the_test_returns_runs_on_a_live_application(qtbot):
    # pytest-qt processes events between a test and closing its widgets: had the conftest not kept this
    # application, a garbage collection in the queued draw would delete the canvas under it
    app = GlueApplication()  # not the app fixture, whose value pytest holds until then
    qtbot.addWidget(app)
    app.itself = app  # a reference cycle, as a quicklook's leaves: only garbage collection frees it
    canvas = app.new_data_viewer(ImageViewer).figure.canvas
    canvas.mpl_connect("draw_event", lambda event: gc.collect())
    canvas.draw_idle()
