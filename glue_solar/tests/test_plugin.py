import gc
import inspect
import itertools
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import warnings
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import glue.utils.matplotlib
import matplotlib
import matplotlib.dates as mdates
import numpy as np
import pytest
from echo import delay_callback
from glue.config import (
    colormaps,
    data_factory,
    fit_plugin,
    layer_action,
    menubar_plugin,
    startup_action,
    viewer_tool,
)
from glue.core import Data
from glue.core.component import DerivedComponent
from glue.core.data_derived import IndexedData
from glue.core.data_factories import load_data
from glue.core.fitters import PolynomialFitter
from glue.core.link_helpers import LinkSame
from glue.core.roi import RectangularROI
from glue.core.subset import RoiSubsetState, SliceSubsetState
from glue.core.units import UnitConverter
from glue.plugins.tools.path_slicer.path_sliced_data_links import PathRelativeLink
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue.viewers.image.state import AggregateSlice
from glue.viewers.profile.state import ProfileViewerState
from glue_qt.app.application import GlueApplication
from glue_qt.app.layer_tree_widget import UserAction
from glue_qt.app.splash_screen import QtSplashScreen
from glue_qt.config import keyboard_shortcut
from glue_qt.plugins.tools import pv_slicer
from glue_qt.viewers.common.data_slice_widget import SliceWidget
from glue_qt.viewers.histogram import HistogramViewer
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.image.profile_viewer_tool import ProfileViewerTool
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.profile.profile_tools import COLLAPSE_FUNCS, ProfileTools
from glue_qt.viewers.scatter import ScatterViewer
from glue_qt.viewers.table import TableViewer
from irispy.io import read_sji
from matplotlib.backend_bases import KeyEvent, MouseButton, MouseEvent, key_press_handler
from matplotlib.backends.backend_qt import NavigationToolbar2QT
from matplotlib.colors import to_hex, to_rgb
from matplotlib.lines import Line2D
from matplotlib.text import Text
from qtpy.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from qtpy.QtGui import QCursor, QDesktopServices, QFocusEvent, QIcon, QKeySequence, QWheelEvent
from qtpy.QtTest import QTest
from qtpy.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QInputDialog,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSlider,
    QStatusBar,
    QToolBar,
    QWidget,
)

import astropy.units as u
from astropy import constants
from astropy.coordinates import angular_separation
from astropy.io import fits
from astropy.modeling import models
from astropy.modeling.fitting import TRFLSQFitter
from astropy.table import QTable, Table
from astropy.time import Time
from astropy.utils.exceptions import AstropyUserWarning
from astropy.visualization import PowerStretch
from astropy.visualization.wcsaxes import WCSAxes
from astropy.wcs import WCS

from sunpy.coordinates import get_earth

import glue_solar
from glue_solar import describe, fitters, glue_patches, tools
from glue_solar.conftest import MD5, OBS_A, find_irispy_test_file, int16_copy
from glue_solar.fitters import (
    GaussianConstantFitter,
    LorentzianConstantFitter,
    MoffatConstantFitter,
    TwoGaussiansFitter,
    VoigtConstantFitter,
    _component,
    _label,
    _measures,
    _Settings,
)
from glue_solar.lines import main_lines, rest_wavelength_iris
from glue_solar.paths import PathData, _open_diagram, reuse_path
from glue_solar.quicklook import QuicklookImageViewer
from glue_solar.regrid import north_up_iris, rebin, rebin_iris, regrid_iris, regrid_on_time
from glue_solar.sources.bursts import bursts_iris
from glue_solar.sources.calibration import radiometric_calibration_iris, remove_dust_iris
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
from glue_solar.sources.loaders.iris import _GlueWCS, image_data, link_hpc, raster_data
from glue_solar.sources.maps import read_sunpy_map
from glue_solar.sources.mg_features import mg_features_iris
from glue_solar.sources.moments import line_maps_iris, line_moments, mean_spectrum_iris
from glue_solar.sources.sst import sst_data
from glue_solar.tests.helpers import (
    add_component,
    click,
    count_tick_work,
    fit_settings,
    mouse,
    press,
    raster_point_on_sji,
    restore,
)
from glue_solar.tests.test_cube_quicklook import spectral_cube
from glue_solar.tests.test_lazy import RASTER, SJI
from glue_solar.tests.test_quicklook import drifting_stack
from glue_solar.tests.test_sst import write_sst_cube
from glue_solar.tools import SaveProfileTool, SaveSequenceTool, sky_length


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
    monkeypatch.setattr("glue_solar.sources.iris._GlueWCS", None)  # isinstance() raises TypeError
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
    assert re.search(r"glue-solar needs Qt 6 \(PyQt6\), not PyQt5 .* set QT_API=pyqt6", result.stderr)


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
    assert isinstance(data.coords, _GlueWCS)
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
    assert isinstance(data.coords, _GlueWCS)
    assert (data.label, data.style.preferred_cmap.name) == (label, "hinodesotintensity")  # fields too, as SOTMap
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
    assert f"PZT offset {sji.meta['pztx'][5]:.2f}″, {sji.meta['pzty'][5]:.2f}″" in tool.label.toolTip()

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


def test_a_path_s_diagram_has_the_unit_of_the_data_it_crosses(app):
    cube = Data(label="cube", flux=np.arange(24.0).reshape(2, 3, 4))
    cube.get_component("flux").units = "DN"
    [_, y, x] = cube.pixel_component_ids
    path = PathData(cube, x, np.array([0.0, 1, 2]), y, np.array([0.0, 1, 2]), label="path")
    for data, unit in ((path, "DN"), (IndexedData(cube, (1, None, None)), "")):  # for which glue keeps no unit
        app.data_collection.append(data)
        viewer = app.new_data_viewer(ImageViewer, data=data)
        viewer.toolbar.actions["solar:color_bar"].trigger()
        viewer.figure.canvas.draw()
        assert viewer.toolbar.tools["solar:color_bar"].bar.get_ylabel() == unit
        value = viewer.toolbar.tools["solar:cursor_readout"].describe(1, 1).split(" | ")[0]
        assert value == f"{data[cube.id['flux'], (1, 1)]:.6g} {unit}".rstrip()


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


def _key(viewer, key):
    canvas = viewer.figure.canvas
    canvas.callbacks.process("key_press_event", KeyEvent("key_press_event", canvas, key))


def _draw_path(viewer, x, y):
    """Click the vertices ``x, y`` with the Path diagram tool and press Enter; the diagrams it makes."""
    viewer.toolbar.active_tool = "solar:path"
    for vx, vy in zip(x, y):
        mouse(viewer, "button_press_event", vx, vy)
        mouse(viewer, "button_release_event", vx, vy)
    _key(viewer, "enter")
    return viewer.toolbar.tools["solar:path"]._traces[-1]


def _along(data, cid, path, on=slice(None)):
    """
    ``data``'s ``cid`` at the pixels nearest the samples ``on`` of ``path``, its other axes kept in order, the path's
    last.
    """
    index = [slice(None)] * data.ndim
    columns = []
    nearest = (np.floor(along[on] + 0.5).astype(int) for along in (path.x, path.y))
    for index[path.cid_x.axis], index[path.cid_y.axis] in zip(*nearest):
        columns.append(data[cid, tuple(index)])
    return np.stack(columns, axis=-1)


def test_path_diagrams_of_a_slit_jaw_image_and_a_raster_on_it(app, irispy_test_files):
    sji = image_data(find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("SJI_1400_t000")))
    raster_file = find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("raster_t000_r00000"))
    [raster] = raster_data([raster_file], ["Si IV 1403"])
    app.data_collection.extend([sji, raster])
    app.data_collection.add_link(link_hpc(app.data_collection))
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    viewer.add_data(raster)
    viewer.state.slices = (5, 0, 0)
    assert viewer.toolbar.tools["solar:path"].enabled
    assert "slice" not in viewer.toolbar.tools  # glue-qt's Slice Extraction
    path, on_raster = _draw_path(viewer, [5, 18, 30], [3, 20, 35])
    diagrams = viewer.toolbar.tools["solar:path"]._slice_viewer
    assert [layer.layer for layer in diagrams.layers] == [path]  # the raster's, on frames, would be disabled
    assert {path, on_raster} <= set(app.data_collection)
    # frames against the path, and wavelength against the same samples
    n = len(path.x)
    assert path.shape == (sji.shape[0], n)
    assert on_raster.shape == (raster.shape[2], n)
    app.new_data_viewer(ProfileViewer, data=on_raster).figure.canvas.draw()  # its profile, along its wavelengths
    for cid in (sji.main_components[0], sji.id["Time"]):
        np.testing.assert_array_equal(path[cid], _along(sji, cid, path))
    assert path[sji.id["Time"]].dtype.kind == "M"

    # the raster samples lie where the path's do, through the raster's coordinates and frame 5's, and are NaN off it
    on = np.isfinite(on_raster.x)
    assert 0 < on.sum() < n
    position = {on_raster.cid_x.axis: on_raster.x[on], on_raster.cid_y.axis: on_raster.y[on]}  # exposure, slit
    x, y = raster_point_on_sji(raster, sji, position[0], position[1], frame=5)
    assert np.hypot(x - path.x[on], y - path.y[on]).max() < 0.5
    flux = raster.main_components[0]
    np.testing.assert_array_equal(on_raster[flux][:, on], _along(raster, flux, on_raster, on))
    assert np.isnan(on_raster[flux][:, ~on]).all()

    # the crosshair: along the diagram it marks the path and moves the slit-jaw image to the frame
    diagrams.toolbar.active_tool = "solar:path_crosshair"
    mouse(diagrams, "button_press_event", 3, 10)
    mouse(diagrams, "motion_notify_event", 10, 40)
    assert viewer.state.slices[0] == 40
    crosshair = diagrams.toolbar.tools["solar:path_crosshair"]._crosshair
    assert crosshair.get_data() == ([path.x[10]], [path.y[10]])
    mouse(diagrams, "button_release_event", 10, 40)
    # the diagram's readout gives the frame's time
    when = sji[sji.id["Time"], (40, int(path.y[10]), int(path.x[10]))]
    assert np.datetime_as_string(when, unit="ms") in diagrams.axes.format_coord(10, 40)


def test_a_path_s_diagram_on_data_its_viewer_does_not_show_has_their_band_s_stretch(app, irispy_test_files):
    # as "Path on other data…" opens it: linear, a slit-jaw 1330's was all but black
    sji = image_data(find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("SJI_1400_t000")))
    raster_file = find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("raster_t000_r00000"))
    [raster] = raster_data([raster_file], ["Mg II k 2796"])
    app.data_collection.extend([sji, raster])
    [path] = _draw_path(app.new_data_viewer(ImageViewer, data=sji), [5, 30], [3, 35])
    diagram = _open_diagram(app.new_data_viewer(ImageViewer, data=raster), path)
    assert diagram.state.layers[0].stretch == "log"


def test_path_diagram_of_a_stack_on_a_slit_jaw_image(app, tmp_path, irispy_test_files):
    sji = image_data(find_irispy_test_file(irispy_test_files, SIT_AND_STARE.format("SJI_1400_t000")))
    stack, alone = drifting_stack(tmp_path, irispy_test_files)
    app.data_collection.extend([sji, stack])
    app.data_collection.add_link(link_hpc(app.data_collection))
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    viewer.add_data(stack)
    flux = stack.main_components[0]
    for frame, scan in ((0, 0), (sji.shape[0] - 1, 1)):
        viewer.state.slices = (frame, 0, 0)
        path, on_stack = _draw_path(viewer, [5, 18, 30], [3, 20, 35])
        # scans and wavelength against the path, its steps and slit rows placed with the pointing of the scan nearest
        # the frame's time, by its middle step
        assert on_stack.shape == (stack.shape[0], stack.shape[3], len(path.x))
        assert (path.slices, on_stack.slices) == ([frame, 0, 0], [scan, 0, 0, 0])
        on = np.isfinite(on_stack.x)
        assert on.sum() >= 5
        offsets = []
        for k in (scan, 1 - scan):  # from the path's samples, of the stack's placed through each scan on its own
            x, y = raster_point_on_sji(alone[k], sji, on_stack.x[on], on_stack.y[on], frame)
            offsets.append(np.hypot(x - path.x[on], y - path.y[on]).max())
        assert offsets[0] < 0.5 < 1 < offsets[1]
        np.testing.assert_array_equal(on_stack[flux][..., on], _along(stack, flux, on_stack, on))


def test_path_diagram_of_a_stack(app, irispy_test_files):
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [stack] = raster_data(files, ["Si IV 1403"], stack=True)
    app.data_collection.append(stack)
    viewer = app.new_data_viewer(ImageViewer, data=stack)
    viewer.state.x_att, viewer.state.y_att = stack.pixel_component_ids[1], stack.pixel_component_ids[2]  # step, slit
    viewer.state.slices = (1, 0, 0, 12)
    assert viewer.toolbar.tools["solar:path"].enabled  # 4D, which glue-core's is not
    image = viewer.state.layers[0]
    image.stretch = "sqrt"
    [path] = _draw_path(viewer, [0.5, 3, 6.5], [10, 60, 100])
    # scans and wavelength against the path, with the stack's own wavelengths and scans
    assert path.shape == (stack.shape[0], stack.shape[3], len(path.x))
    flux = stack.main_components[0]
    np.testing.assert_array_equal(path[flux], _along(stack, flux, path))
    assert path.coords.world_axis_names == ["Offset", "Wavelength", "Scan"]
    wavelength = path.world_component_ids[1]
    np.testing.assert_allclose(path[wavelength][0, :, 0], stack[stack.world_component_ids[3]][0, 0, 0, :])
    app.new_data_viewer(ProfileViewer, data=path).figure.canvas.draw()  # its profile, along its own wavelengths

    # the crosshair moves every slider to the index the diagram's y axis shows, as glue-core's does: the scan with the
    # wavelength, up to the last scan
    diagrams = viewer.toolbar.tools["solar:path"]._slice_viewer
    look = diagrams.state.layers[0]  # titled by its dataset and as its image: "2D Image" was black for a few hot pixels
    assert (diagrams.parent().windowTitle(), look.percentile, look.stretch) == (path.label, 99.5, "sqrt")
    assert look.cmap is image.cmap is not colormaps.members[0][1]
    assert not diagrams.toolbar.tools["solar:path"].enabled  # a diagram, 3D too, is not a dataset to draw on
    diagrams.toolbar.active_tool = "solar:path_crosshair"
    scan, _, _, wavelength = viewer.options_widget().slice_helper._sliders
    mouse(diagrams, "button_press_event", 2, 3)
    for y, slices in ((0.4, (0, 0, 0, 0)), (6.6, (stack.shape[0] - 1, 0, 0, 7))):  # the nearest row
        mouse(diagrams, "motion_notify_event", 2, y)
        assert viewer.state.slices == slices
        assert (scan.value_slice_center.value(), wavelength.value_slice_center.value()) == (slices[0], slices[3])
    viewer.state.x_att = stack.pixel_component_ids[0]  # scan and slit shown: the path's step stays
    viewer.state.slices = (0, 4, 0, 12)
    mouse(diagrams, "motion_notify_event", 2, 6.6)
    assert viewer.state.slices[1:] == (4, 0, 7)


def test_path_diagram_samples_the_nearest_pixel(app):
    # each pixel's value its frame, row and column, 1000 t + 100 y + x
    t, y, x = np.indices((2, 12, 16))
    times = np.datetime64("2013-09-02T16:39") + (60 * t).astype("timedelta64[s]")
    grid = Data(label="grid", flux=1000.0 * t + 100 * y + x)
    grid.add_component(times, "Time")
    app.data_collection.append(grid)
    viewer = app.new_data_viewer(ImageViewer, data=grid)
    [path] = _draw_path(viewer, [0.3, 7.7, 15.3], [2.2, 10.9, 4.6])
    assert path.label == "grid [slice 1]"
    flux = grid.id["flux"]
    np.testing.assert_array_equal(path[flux], _along(grid, flux, path))
    # halfway rounds up, and a sample nearest a pixel off the data is NaN, where glue-core's truncation gives 200, 201,
    # 1115 and 315 on frame 0
    path.set_xy([0.5, 1.49, 15.4, 15.6], [2.5, 2.5, 11.4, 3.0])
    np.testing.assert_array_equal(path[flux], [[301, 301, 1115, np.nan], [1301, 1301, 2115, np.nan]])
    when = np.repeat(times[:, :1, 0], 4, axis=1)
    when[:, -1] = "NaT"
    np.testing.assert_array_equal(path[grid.id["Time"]], when)
    # the drawn diagram, which glue asks for by index arrays
    drawn = path.compute_fixed_resolution_buffer([(0, 1, 2), (0, 3, 4)], target_data=path, target_cid=flux)
    np.testing.assert_array_equal(drawn, path[flux])


def _click(tool, x, y):
    """Click ``x, y`` with the mouse mode ``tool``, exactly, where a mouse event lands on a screen pixel."""
    event = SimpleNamespace(button=MouseButton.LEFT, inaxes=tool.viewer.axes, x=0, y=0, xdata=x, ydata=y, key=None)
    tool.press(event)
    tool.release(event)


def test_slope_recovers_an_injected_features_speed_and_acceleration(app):
    # a slit-jaw-like cube of 0.1663" pixels seen from 1 AU, 60 frames 12 s apart, in which a blob moves along x from
    # 50 km / s, accelerating at 100 m / s2
    observer, seconds = 1.496e11, 12.0 * np.arange(60)
    wcs = WCS(naxis=3)
    wcs.wcs.ctype = "HPLN-TAN", "HPLT-TAN", ""
    wcs.wcs.cunit = "arcsec", "arcsec", ""
    wcs.wcs.cdelt = 0.1663, 0.1663, 1
    wcs.wcs.crpix, wcs.wcs.crval = (280, 5, 1), (400, -300, 0)
    km = (0.1663 * u.arcsec).to_value(u.rad) * observer / 1000  # a pixel's
    center = 20 + (50 * seconds + 0.1 / 2 * seconds**2) / km
    _, y, x = np.indices((60, 9, 560))
    cube = Data(label="cube", flux=100 * np.exp(-((x - center[:, None, None]) ** 2 + (y - 4) ** 2) / 8), coords=wcs)
    times = np.datetime64("2013-09-02T16:39:35") + (1000 * seconds).astype("timedelta64[ms]")
    cube.add_component(np.broadcast_to(times[:, None, None], cube.shape), "Time")
    cube.meta["DSUN_OBS"] = observer
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    [path] = _draw_path(viewer, [0.3, 559], [4, 4])
    diagram = viewer.toolbar.tools["solar:path"]._slice_viewer
    tool = diagram.toolbar.tools["solar:slope"]
    assert (tool.enabled, viewer.toolbar.tools["solar:slope"].enabled) == (True, False)  # on diagrams only
    diagram.toolbar.active_tool = "solar:slope"

    # the ridge, clicked as a user would: each frame's brightest sample, to a fraction of a sample, as the log of a
    # Gaussian is a parabola through its three brightest
    values, frames = path[cube.id["flux"]], np.arange(60)
    peak = values.argmax(axis=1)
    left, middle, right = (np.log(values[frames, peak + i]) for i in (-1, 0, 1))
    ridge = peak + (left - right) / (2 * (left - 2 * middle + right))
    for frame in frames[::6]:
        _click(tool, ridge[frame], frame)
    _key(diagram, "enter")
    table = app.data_collection["cube [slice 1] slopes"]
    assert (table["t0 (UTC)"][0], table["t1 (UTC)"][0]) == ("2013-09-02T16:39:35.000", "2013-09-02T16:50:23.000")
    assert table["d0 (km)"][0] == pytest.approx(20 * km)  # from the path's first sample, at pixel 0
    assert table["speed (km / s)"][0] == pytest.approx(50, rel=0.01)
    assert table["acceleration (m / s2)"][0] == pytest.approx(100, rel=0.02)
    assert tool.label.text() == "Speed 50.00 km / s · acceleration 100.0 m / s2"
    [shown] = [viewer for tab in app.viewers for viewer in tab if isinstance(viewer, TableViewer)]
    assert diagram.toolbar.active_tool is tool  # still on, for the next track

    # two points give the mean speed between them, a row more in the Table viewer
    _click(tool, ridge[-1], 59)  # from the track's end
    _click(tool, ridge[0], 0)
    _key(diagram, "enter")
    assert table["t0 (UTC)"][1] < table["t1 (UTC)"][1]
    assert table["speed (km / s)"][1] == pytest.approx(50 + 0.1 * seconds[-1] / 2, rel=0.01)
    assert np.isnan(table["acceleration (m / s2)"][1])
    assert shown.model.rowCount() == 2

    # points at one time give none, and Esc clears them
    _click(tool, 10, 3)
    _click(tool, 200, 3)
    assert tool.label.text() == "No speed here"
    _key(diagram, "enter")
    assert table.shape == (2,)
    _click(tool, 10, 3)
    _key(diagram, "escape")
    assert (tool.label.text(), tool.roi().to_polygon()) == ("", ([], []))


def test_a_slope_after_a_session_restore_adds_a_row_to_the_restored_table(app, qtbot, monkeypatch, tmp_path):
    # a slit-jaw-like cube of 0.1663" pixels seen from 1 AU, 3 frames 12 s apart
    wcs = WCS(naxis=3)
    wcs.wcs.ctype = "HPLN-TAN", "HPLT-TAN", ""
    wcs.wcs.cunit = "arcsec", "arcsec", ""
    wcs.wcs.cdelt = 0.1663, 0.1663, 1
    wcs.wcs.crpix, wcs.wcs.crval = (8, 6, 1), (400, -300, 0)
    cube = Data(label="cube", flux=np.random.default_rng(0).random((3, 12, 16)), coords=wcs)
    times = np.datetime64("2013-09-02T16:39:35") + np.arange(3) * np.timedelta64(12, "s")
    cube.add_component(np.broadcast_to(times[:, None, None], cube.shape), "Time")
    cube.meta["DSUN_OBS"] = 1.496e11
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    _draw_path(viewer, [0.3, 15.3], [4.6, 4.6])  # along x

    def add_slope(diagram):
        """Press Enter on a track from the first frame to the last of ``diagram``."""
        tool = diagram.toolbar.tools["solar:slope"]
        diagram.toolbar.active_tool = tool.tool_id
        _click(tool, 2, 0)
        _click(tool, 9, 2)
        _key(diagram, "enter")

    add_slope(viewer.toolbar.tools["solar:path"]._slice_viewer)
    app.save_session(str(tmp_path / "slopes.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "slopes.glu")
    viewers = [shown for tab in restored.viewers for shown in tab]
    [diagram] = [shown for shown in viewers if isinstance(getattr(shown.state, "reference_data", None), PathData)]
    add_slope(diagram)
    [table] = [data for data in restored.data_collection if " slopes" in data.label]
    assert table.shape == (2,)
    [shown] = [shown for shown in viewers if isinstance(shown, TableViewer)]
    assert shown.model.rowCount() == 2


def _modes_entry(viewer, text):
    """The entry ``text`` of the viewer's pencil menu."""
    menu = viewer.toolbar.widgetForAction(viewer.toolbar.actions["solar:modes"]).menu()
    return next(action for action in menu.actions() if action.text() == text)


def _assert_same_diagram(got, expected):
    """The diagram ``got`` has the parent, path, values and coordinates of ``expected``."""
    assert got.original_data.label == expected.original_data.label
    np.testing.assert_array_equal(np.stack([got.x, got.y]), np.stack([expected.x, expected.y]))
    for cid, original in zip(got.components, expected.components, strict=True):
        assert cid.label == original.label
        np.testing.assert_array_equal(got[cid], expected[original])


def test_a_path_diagram_reopens_from_ecsv_and_from_a_session(app, qtbot, monkeypatch, tmp_path):
    # a slit-jaw-like cube of 0.1663" pixels seen from 1 AU, with times, and another dataset on its pixels
    wcs = WCS(naxis=3)
    wcs.wcs.ctype = "HPLN-TAN", "HPLT-TAN", ""
    wcs.wcs.cunit = "arcsec", "arcsec", ""
    wcs.wcs.cdelt = 0.1663, 0.1663, 1
    wcs.wcs.crpix, wcs.wcs.crval = (8, 6, 1), (400, -300, 0)
    rng = np.random.default_rng(0)
    cube = Data(label="cube", flux=rng.random((3, 12, 16)), coords=wcs)
    times = np.datetime64("2013-09-02T16:39:35") + np.arange(3) * np.timedelta64(12, "s")
    cube.add_component(np.broadcast_to(times[:, None, None], cube.shape), "Time")
    cube.meta["DSUN_OBS"] = 1.496e11
    other = Data(label="other", flux=rng.random((3, 12, 16)))
    app.data_collection.extend([cube, other])
    for cid, same in zip(cube.pixel_component_ids, other.pixel_component_ids, strict=True):
        app.data_collection.add_link(LinkSame(cid, same))
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    viewer.add_data(other)
    path, on_other = _draw_path(viewer, [0.3, 15.3], [4.6, 4.6])  # along x
    diagram = viewer.toolbar.tools["solar:path"]._slice_viewer
    entries = ("Save path as ECSV…", "Open path from ECSV…")
    # saved from a diagram, opened where a path is drawn
    assert [_modes_entry(shown, text).isVisible() for shown in (diagram, viewer) for text in entries] == [
        True,
        False,
        False,
        True,
    ]

    # its samples in the cube's pixels and on the sky, 0.1663" and 120.6 km apart
    file = str(tmp_path / "path.ecsv")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (file, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (file, ""))
    _modes_entry(diagram, entries[0]).trigger()
    table = QTable.read(file)
    assert dict(table.meta) == {"data": "cube", "axes": [2, 1], "slices": [0, 0, 0]}
    np.testing.assert_array_equal(np.stack([table["x"], table["y"]]), np.stack([path.x, path.y]))
    lon, lat, _ = wcs.pixel_to_world_values(path.x, path.y, 0)
    np.testing.assert_allclose(table["lon"].to_value(u.arcsec), lon * 3600, rtol=0, atol=1e-6)
    np.testing.assert_allclose(table["lat"].to_value(u.arcsec), lat * 3600, rtol=0, atol=1e-6)
    np.testing.assert_allclose(table["distance"].to_value(u.arcsec), 0.1663 * np.arange(len(table)), rtol=1e-6)
    assert table["distance_km"][1].to_value(u.km) == pytest.approx(120.6143, rel=1e-6)
    # opened on the cube, it makes the same diagrams again, an older file's sampling ignored
    table.meta["sampling"] = "linear"
    table.write(file, overwrite=True)
    _modes_entry(viewer, entries[1]).trigger()
    again, again_on_other = viewer.toolbar.tools["solar:path"]._traces[-1]
    assert again.label == "cube [slice 2]"
    for got, expected in ((again, path), (again_on_other, on_other)):
        _assert_same_diagram(got, expected)

    # a session, saved and restored twice, gives the diagrams, their viewer, a region on one and the link between
    # their paths
    box = RoiSubsetState(path.pixel_component_ids[1], path.pixel_component_ids[0], RectangularROI(2, 9, -1, 1.5))
    app.data_collection.new_subset_group("box", box)
    mask = path.subsets[0].to_mask()
    assert 0 < mask.sum() < mask.size
    session = str(tmp_path / "path.glu")
    for _ in range(2):
        app.save_session(session)
        app = GlueApplication.restore_session(session)
        qtbot.addWidget(app)
        restored = {data.label: data for data in app.data_collection if isinstance(data, PathData)}
        assert list(restored) == [path.label, on_other.label, again.label, again_on_other.label]
        for expected in (path, on_other):
            got = restored[expected.label]
            _assert_same_diagram(got, expected)
            assert all(cid.parent is got for cid in got.pixel_component_ids + got.world_component_ids)
        [shown] = [shown for tab in app.viewers for shown in tab if shown.state.reference_data is restored[path.label]]
        assert shown.state.x_att is restored[path.label].pixel_component_ids[1]
        shown.figure.canvas.draw()
        np.testing.assert_array_equal(restored[path.label].subsets[0].to_mask(), mask)
        links = [link for link in app.data_collection.external_links if isinstance(link, PathRelativeLink)]
        pairs = {(link._slice_from, link._slice_to) for link in links}
        assert (restored[on_other.label], restored[path.label]) in pairs
    # opened on the restored cube, numbered past its restored diagrams
    [image] = [shown for tab in app.viewers for shown in tab if shown.state.reference_data.label == "cube"]
    _modes_entry(image, entries[1]).trigger()
    assert image.toolbar.tools["solar:path"]._traces[-1][0].label == "cube [slice 3]"


def _sky_cube(label, shape, axes, pc=None):
    """
    Random values of ``shape`` on a FITS WCS of ``axes``, each (ctype, cunit, cdelt, crpix, crval) in WCS order, seen
    from 1 AU.
    """
    wcs = WCS(naxis=len(axes))
    wcs.wcs.ctype, wcs.wcs.cunit, wcs.wcs.cdelt, wcs.wcs.crpix, wcs.wcs.crval = map(list, zip(*axes, strict=True))
    wcs.wcs.dateobs, wcs.wcs.aux.hgln_obs, wcs.wcs.aux.hglt_obs, wcs.wcs.aux.dsun_obs = "2013-09-02", 0, 0, 1.496e11
    if pc is not None:
        wcs.wcs.pc = pc
    return Data(label=label, flux=np.random.default_rng(len(label)).random(shape), coords=wcs)


def _paths_drawn(viewer):
    """The x and y of each path drawn on the viewer's image, and whether it is the bright one."""
    lines = viewer.toolbar.tools["solar:path"]._overlays.values()
    return [(*line.get_data(), line.get_alpha() == 1) for line in lines]


def test_a_path_is_drawn_on_every_viewer_of_its_image_and_placed_on_other_data(app, qtbot, monkeypatch, tmp_path):
    # a slit-jaw-like cube of 0.1663" pixels, frames 12 s apart; two raster-like windows of 0.33" slit pixels and 0.35"
    # steps, rolled 2 degrees; a slit-jaw-like cube of 0.2" pixels whose pointing drifts 1" a frame, its frame 2 at the
    # first's frame 0; and a cube with no coordinates
    times = np.datetime64("2013-09-02T16:39:35") + np.arange(4) * np.timedelta64(12, "s")
    hpln, hplt, frame = ("HPLN-TAN", "arcsec"), ("HPLT-TAN", "arcsec"), ("", "", 1, 1, 0)
    sji = _sky_cube("sji", (4, 30, 40), [(*hpln, 0.1663, 20, 400), (*hplt, 0.1663, 15, -300), frame])
    cos, sin = np.cos(np.deg2rad(2)), np.sin(np.deg2rad(2))
    windows = []
    for name, n, wave in (("Si IV", 6, 1400), ("Mg II k", 9, 2796)):
        axes = [("WAVE", "Angstrom", 0.05, 1, wave), (*hplt, 0.33, 20, -300), (*hpln, 0.35, 10, 400)]
        windows.append(_sky_cube(name, (20, 40, n), axes, [[1, 0, 0], [0, cos, -sin], [0, sin, cos]]))
    drift = [[1, 0, 5], [0, 1, 0], [0, 0, 1]]  # 5 pixels of x a frame
    jaw = _sky_cube("jaw", (4, 25, 30), [(*hpln, 0.2, 15, 400), (*hplt, 0.2, 12, -300), frame], drift)
    sji.add_component(np.broadcast_to(times[:, None, None], sji.shape), "Time")
    jaw.add_component(np.broadcast_to(times[:, None, None] - np.timedelta64(24, "s"), jaw.shape), "Time")
    app.data_collection.extend([sji, *windows, jaw, Data(label="plain", flux=np.ones((2, 3, 4)))])
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    other = app.new_data_viewer(ImageViewer, data=sji)
    other.state.x_att, other.state.y_att = sji.pixel_component_ids[1], sji.pixel_component_ids[2]  # transposed
    reuse = _modes_entry(viewer, "Path on other data…")
    reuse.parent().aboutToShow.emit()
    assert not reuse.isVisible()  # no path drawn yet

    # drawn in one viewer, it is drawn in every viewer of the image, opened before or after
    [path] = _draw_path(viewer, [3, 30], [5, 25])
    third = app.new_data_viewer(ImageViewer, data=sji)
    for shown, (x, y) in ((viewer, (path.x, path.y)), (other, (path.y, path.x)), (third, (path.x, path.y))):
        [(drawn_x, drawn_y, bright)] = _paths_drawn(shown)
        np.testing.assert_array_equal(np.stack([drawn_x, drawn_y]), np.stack([x, y]))
        assert bright
        _modes_entry(shown, reuse.text()).parent().aboutToShow.emit()
        assert _modes_entry(shown, reuse.text()).isVisible()
    # redrawn as a viewer's axes change, and not drawn off the image's axes
    third.state.x_att, third.state.y_att = sji.pixel_component_ids[1], sji.pixel_component_ids[2]
    [(drawn_x, drawn_y, _)] = _paths_drawn(third)
    np.testing.assert_array_equal(np.stack([drawn_x, drawn_y]), np.stack([path.y, path.x]))
    third.state.x_att = sji.pixel_component_ids[0]
    assert _paths_drawn(third) == []
    third.state.x_att = sji.pixel_component_ids[1]

    # placed on the datasets ticked of those it lies on, from its diagram's viewer: one diagram each, in a new viewer
    offered = []

    def tick_all(dialog):
        ticks = dialog.findChildren(QCheckBox)
        offered.extend(tick.text() for tick in ticks)
        for tick in ticks:
            tick.setChecked(True)
        return QDialog.Accepted

    monkeypatch.setattr(QDialog, "exec", tick_all)
    diagram = viewer.toolbar.tools["solar:path"]._slice_viewer
    count = len(app.viewers[0])
    _modes_entry(diagram, reuse.text()).trigger()
    assert offered == ["Si IV", "Mg II k", "jaw"]
    made = [data for data in app.data_collection if isinstance(data, PathData)][1:]
    assert [data.label for data in made] == [f"{name} [slice 1]" for name in offered]
    assert [shown.state.reference_data for shown in app.viewers[0][count:]] == made
    links = [link for link in app.data_collection.external_links if isinstance(link, PathRelativeLink)]
    assert {frozenset((link._slice_from, link._slice_to)) for link in links} >= {frozenset((path, d)) for d in made}

    # each the diagram of the path's sky positions on the image's frame 0 drawn on the dataset's own viewer, the
    # drifting one's at its frame 2, nearest frame 0's time
    lon, lat, _ = sji.coords.pixel_to_world_values(path.x, path.y, 0)
    for data, got in zip([*windows, jaw], made, strict=True):
        wcs = data.coords
        if data is jaw:  # y and x, of x, y and frame
            along = wcs.world_to_pixel_values(lon, lat, wcs.pixel_to_world_values(0, 0, 2)[2])[1::-1]
        else:  # step and slit, of wavelength, slit and step
            along = wcs.world_to_pixel_values(wcs.pixel_to_world_values(0, 0, 0)[0], lat, lon)[:0:-1]
        own = app.new_data_viewer(ImageViewer, data=data)
        own.state.x_att, own.state.y_att = (data.pixel_component_ids[axis] for axis in got.sliced_dims)
        own.toolbar.tools["solar:path"]._extract(*along)
        expected = own.toolbar.tools["solar:path"]._traces[-1][0]
        np.testing.assert_allclose(np.stack([got.x, got.y]), np.stack([expected.x, expected.y]), rtol=0, atol=1e-9)
        assert 0 < np.isfinite(got[data.id["flux"]]).mean()
        np.testing.assert_allclose(got[data.id["flux"]], expected[data.id["flux"]], rtol=1e-6)
        # and drawn on that viewer too, before the newer one
        assert [bright for *_, bright in _paths_drawn(own)] == [False, True]
    # 10 pixels left of where frame 0's pointing places it
    x, _, _ = jaw.coords.world_to_pixel_values(lon, lat, jaw.coords.pixel_to_world_values(0, 0, 0)[2])
    np.testing.assert_allclose(got.y - x, -10, atol=1e-6)

    # a restored session draws the path in each viewer of the image
    session = str(tmp_path / "paths.glu")
    app.save_session(session)
    app = GlueApplication.restore_session(session)
    qtbot.addWidget(app)
    shown = [shown for shown in app.viewers[0] if shown.state.reference_data.label == "sji"]
    assert len(shown) == 3
    for restored in shown:
        [(drawn_x, drawn_y, _)] = _paths_drawn(restored)
        assert {tuple(drawn_x), tuple(drawn_y)} == {tuple(path.x), tuple(path.y)}
    # deleting the diagram removes its path
    app.data_collection.remove(next(data for data in app.data_collection if data.label == path.label))
    assert [_paths_drawn(restored) for restored in shown] == [[], [], []]


def test_a_path_keeps_the_pointing_of_the_frame_it_was_drawn_on(app, qtbot, monkeypatch, tmp_path):
    # a slit-jaw-like cube whose pointing drifts 1" a frame, and one whose pointing does not move
    hpln, hplt, frame = ("HPLN-TAN", "arcsec"), ("HPLT-TAN", "arcsec"), ("", "", 1, 1, 0)
    drift = [[1, 0, 5], [0, 1, 0], [0, 0, 1]]  # 5 pixels of x a frame
    jaw = _sky_cube("jaw", (4, 25, 30), [(*hpln, 0.2, 15, 400), (*hplt, 0.2, 12, -300), frame], drift)
    still = _sky_cube("still", (3, 30, 40), [(*hpln, 0.25, 20, 400), (*hplt, 0.25, 15, -300), frame])
    app.data_collection.extend([jaw, still])
    viewer = app.new_data_viewer(ImageViewer, data=jaw)
    viewer.state.slices = (2, 0, 0)
    [path] = _draw_path(viewer, [3, 20], [5, 18])
    viewer.state.slices = (1, 0, 0)  # as the diagram's crosshair moves it
    lon, lat, _ = jaw.coords.pixel_to_world_values(path.x, path.y, 2)
    file = str(tmp_path / "path.ecsv")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (file, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (file, ""))

    def tick(dialog):
        [box] = dialog.findChildren(QCheckBox)
        box.setChecked(True)
        return QDialog.Accepted

    monkeypatch.setattr(QDialog, "exec", tick)

    def places(app):
        """The longitude the path is saved with, and its pixels on the other cube, from its diagram's viewer."""
        [diagram] = [v for v in app.viewers[0] if v.state.reference_data.label == path.label]
        _modes_entry(diagram, "Save path as ECSV…").trigger()
        _modes_entry(diagram, "Path on other data…").trigger()
        return QTable.read(file)["lon"].to_value(u.deg), app.data_collection[-1].y

    x, _, _ = still.coords.world_to_pixel_values(lon, lat, 0)
    saved, placed = places(app)
    np.testing.assert_allclose(saved, lon, rtol=0, atol=1e-9)
    np.testing.assert_allclose(placed, x, rtol=0, atol=1e-6)
    # opened again, it is at the frame it was drawn on, but from an older table at the one shown
    for keep, shown in ((True, 2), (False, 1)):
        table = QTable.read(file)
        if not keep:
            del table.meta["slices"]
        table.write(file, overwrite=True)
        viewer.state.slices = (1, 0, 0)
        _modes_entry(viewer, "Open path from ECSV…").trigger()
        assert viewer.state.slices == (shown, 0, 0)
        assert viewer.toolbar.tools["solar:path"]._traces[-1][0].slices == [shown, 0, 0]
    # and so in a session, but at the first frame, as before, in an older one
    session = tmp_path / "path.glu"
    app.save_session(str(session))
    older = tmp_path / "older.glu"
    records = json.loads(session.read_text())
    assert [record.pop("slices") for record in records.values() if "original_data" in record][0] == [2, 0, 0]
    older.write_text(json.dumps(records))
    for name, shift in ((session, 0), (older, 8)):
        restored = GlueApplication.restore_session(str(name))
        qtbot.addWidget(restored)
        np.testing.assert_allclose(places(restored)[1], x - shift, rtol=0, atol=1e-6)


def test_a_path_goes_on_other_data_of_its_own_frame_alone(app, monkeypatch):
    # the longitude and latitude of a synoptic map, angles at the Sun's center, taken as helioprojective, put its path at
    # a meaningless place on helioprojective data, as did those of data seen from another place, without a word
    frame, sky = ("", "", 1, 1, 0), [("HPLN-TAN", "arcsec", 20, 20, 0), ("HPLT-TAN", "arcsec", 20, 15, 0)]
    carrington = [("CRLN-CAR", "deg", 1, 20, 180), ("CRLT-CAR", "deg", 1, 15, 0)]
    stonyhurst = [("HGLN-CAR", "deg", 1, 20, 0), ("HGLT-CAR", "deg", 1, 15, 0)]
    kinds = {"earth": sky, "stereo": sky, "carrington": carrington, "stonyhurst": stonyhurst, "beside": sky}
    cubes = {label: _sky_cube(label, (3, 30, 40), [*axes, frame]) for label, axes in kinds.items()}
    cubes["stereo"].coords.wcs.aux.hgln_obs = 90
    app.data_collection.extend(cubes.values())
    offered = []

    def cancel(dialog):
        offered.extend(tick.text() for tick in dialog.findChildren(QCheckBox))
        return QDialog.Rejected

    monkeypatch.setattr(QDialog, "exec", cancel)
    for label in ("carrington", "stonyhurst"):
        viewer = app.new_data_viewer(ImageViewer, data=cubes[label])
        _draw_path(viewer, [3, 30], [5, 25])
        with pytest.raises(ValueError, match=f"{label} .* has no helioprojective longitude and latitude to place"):
            reuse_path(viewer)
        assert offered == []
    viewer = app.new_data_viewer(ImageViewer, data=cubes["earth"])
    _draw_path(viewer, [3, 30], [5, 25])
    reuse_path(viewer)
    assert offered == ["beside"]
    app.data_collection.remove(cubes["beside"])
    with pytest.raises(ValueError, match="No other 3D or 4D dataset has helioprojective coordinates, seen from the same"):
        reuse_path(viewer)


def test_a_path_on_an_sst_cube_has_its_sky_coordinates(app, monkeypatch, tmp_path):
    # astropy gives an SST cube's longitude and latitude as quantities, not a SkyCoord (`_TabularWCS.has_celestial`):
    # the path is still saved with them, placed by them on other data, and timed by Slope; its km, as Measure's, at
    # Earth's distance, as SSTRED writes no DSUN_OBS
    for name in ("cube", "other"):
        write_sst_cube(tmp_path / f"{name}.fits", (3, 4, 5, 12, 16), drift=(5.0, -3.0))
    cube, other = (sst_data(tmp_path / f"{name}.fits") for name in ("cube", "other"))
    app.data_collection.extend([cube, other])
    viewer = app.new_data_viewer(ImageViewer, data=cube)
    [path] = _draw_path(viewer, [2, 12], [3, 9])
    diagram = viewer.toolbar.tools["solar:path"]._slice_viewer
    file = str(tmp_path / "path.ecsv")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (file, ""))
    _modes_entry(diagram, "Save path as ECSV…").trigger()
    table = QTable.read(file)
    lon, lat, *_ = cube.coords.pixel_to_world_values(path.x, path.y, 0, 0, 0)  # arcsec
    np.testing.assert_allclose(table["lon"].to_value(u.arcsec), lon, rtol=0, atol=1e-6)
    np.testing.assert_allclose(table["lat"].to_value(u.arcsec), lat, rtol=0, atol=1e-6)
    earth = get_earth(cube.meta["DATE-OBS"]).radius.to_value(u.km)
    np.testing.assert_allclose(table["distance_km"].to_value(u.km), table["distance"].to_value(u.rad) * earth)
    _, arcsec, km = sky_length(viewer, path.x, path.y)
    assert km == pytest.approx((arcsec * u.arcsec).to_value(u.rad) * earth)

    offered = []

    def tick_all(dialog):
        ticks = dialog.findChildren(QCheckBox)
        offered.extend(tick.text() for tick in ticks)
        for tick in ticks:
            tick.setChecked(True)
        return QDialog.Accepted

    monkeypatch.setattr(QDialog, "exec", tick_all)
    _modes_entry(diagram, "Path on other data…").trigger()
    assert offered == ["other"]
    assert [data.original_data for data in app.data_collection if isinstance(data, PathData)] == [cube, other]

    # as it opens, wavelengths against the path, each at its own time: a tilt there is no motion
    tool = diagram.toolbar.tools["solar:slope"]
    diagram.toolbar.active_tool = tool.tool_id
    assert describe.spectral_axes(path) == {diagram.state.y_att.axis}
    _click(tool, 0, 0)
    _click(tool, 5, 2)
    assert tool.label.text() == "No speed here"
    _key(diagram, "escape")

    # scans against the path: from scan 0 to scan 2, 120 s later, 5 samples along it
    diagram.state.y_att = path.pixel_component_ids[0]
    _click(tool, 0, 0)
    _click(tool, 5, 2)
    _key(diagram, "enter")
    slopes = app.data_collection[f"{path.label} slopes"]
    assert slopes["speed (km / s)"][0] == pytest.approx(table["distance_km"][5].to_value(u.km) / 120)


@pytest.mark.remote_data
def test_path_diagram_of_a_full_size_slit_jaw_image(app, monkeypatch, tmp_path, irispy_data):
    # 4000255147 SJI 1400, read lazily, whose diagram is its 50 frames against the path
    data = image_data(irispy_data("iris_l2_20130902_163935_4000255147_SJI_1400_t000_f050.fits.gz"))
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    [path] = _draw_path(viewer, [60, 200, 330], [80, 300, 150])
    assert path.shape == (50, len(path.x))
    flux = data.main_components[0]
    np.testing.assert_array_equal(path[flux], _along(data, flux, path))
    viewer.toolbar.tools["solar:path"]._slice_viewer.figure.canvas.draw()
    # its path saved as ECSV, on the sky of the frame shown, and opened again
    file = str(tmp_path / "path.ecsv")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (file, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (file, ""))
    _modes_entry(viewer.toolbar.tools["solar:path"]._slice_viewer, "Save path as ECSV…").trigger()
    _modes_entry(viewer, "Open path from ECSV…").trigger()
    [again] = viewer.toolbar.tools["solar:path"]._traces[-1]
    _assert_same_diagram(again, path)
    assert np.isfinite(QTable.read(file)["distance_km"]).all()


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
    glue_patches._icons_need_workaround.cache_clear()  # the patch probes glue-qt's method within this probe
    assert not glue_patches.needs_icon_cache_workaround(glue_patches.update_icons)
    assert glue_patches._icons_need_workaround() == glue_patches.needs_icon_cache_workaround()  # glue-qt's own method
    first = colors.QColormapCombo()
    qtbot.addWidget(first)
    drawn, draw = [], colors.cmap2pixmap
    monkeypatch.setattr(colors, "cmap2pixmap", lambda *args, **kwargs: drawn.append(args) or draw(*args, **kwargs))
    second = colors.QColormapCombo()
    qtbot.addWidget(second)
    assert second.width() == first.width()
    assert not drawn
    assert second.itemIcon(0).cacheKey() == first.itemIcon(0).cacheKey()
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


def test_lines_in_this_range_lists_the_strongest_first_and_ticks_label_or_hide(app):
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1390, "CDELT1": 0.025})
    data = Data(label="Si IV", flux=np.ones(641), coords=wcs)  # 1390 to 1406 Å
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[0]
    viewer.state.x_display_unit = "nm"
    viewer.state.x_min, viewer.state.x_max = 139.8, 140.6
    tool = viewer.toolbar.tools["solar:lines_in_range"]

    def listed():
        tool.activate()
        listing = tool.dialog.findChild(QListWidget)
        return listing, [listing.item(i).text() for i in range(listing.count())]

    listing, texts = listed()  # the plotted range, in nm
    assert tool.dialog.windowTitle() == "IRIS lines in 1398.00–1406.00 Å"
    assert texts[0] == "Si IV 1402.770 Å, 0.5"  # the done-when, at half the passband's strongest, Si IV 1393.76
    assert texts[-1].endswith(" Å")  # no predicted strength: last, with none shown
    region, abundance = tool.dialog.findChildren(QComboBox)
    region.setCurrentText("Flare")
    assert listing.item(0).text().startswith("Si IV 1402.770 Å")
    abundance.setCurrentText("Photospheric")  # each model's own strengths
    assert [listing.item(i).text() for i in range(listing.count())] != texts
    items = [listing.item(i) for i in range(listing.count())]
    o_iv = next(item for item in items if item.text().startswith("O IV 1401.157"))
    other = next(item for item in items if not item.text().startswith(("Si", "O", "S")))
    lines = viewer.toolbar.tools["solar:lines"]
    assert [o_iv.checkState(), other.checkState()] == [Qt.Checked, Qt.Unchecked]  # a main line shows
    other.setCheckState(Qt.Checked)  # labeled
    o_iv.setCheckState(Qt.Unchecked)  # hidden
    assert lines.labeled == [other.data(Qt.UserRole)]
    assert other.data(Qt.UserRole)[0] in ", ".join(name for name, _ in lines.positions())
    assert not any(np.isclose(x, 140.1157) for _, xs in lines.positions() for x in xs)
    other.setCheckState(Qt.Unchecked)
    o_iv.setCheckState(Qt.Checked)
    assert lines.labeled == []
    assert any(np.isclose(x, 140.1157) for _, xs in lines.positions() for x in xs)

    def fe_ix():  # listed twice, as a multiplet's components
        return [listing.item(i) for i in range(listing.count()) if listing.item(i).text().startswith("Fe IX 1400.872")]

    fe_ix()[0].setCheckState(Qt.Checked)
    region.setCurrentText("Active region")  # both ticked
    for item in fe_ix():
        item.setCheckState(Qt.Unchecked)
    assert lines.labeled == []
    # glue's Fit and Collapse range first
    viewer.toolbar.active_tool = "profile-analysis"
    profile_tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    profile_tools.ui.tabs.setCurrentIndex(1)  # Fit, which shows the range
    profile_tools.rng_mode.state.x_min, profile_tools.rng_mode.state.x_max = 139.45, 139.3  # dragged leftwards
    first = tool.dialog
    _, texts = listed()
    assert texts[0].startswith("Si IV 1393.760 Å")
    assert not first.isVisible()  # one list per viewer
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert viewer.findChildren(QDialog) == [tool.dialog]  # not kept hidden under the viewer
    viewer.state.x_att = data.pixel_component_ids[0]
    with pytest.raises(ValueError, match="wavelength first"):  # not irispy's error on a pixel range
        tool.activate()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    viewer.state.x_att = data.world_component_ids[0]
    assert listed()[1][0].startswith("Si IV 1393.760 Å")  # after a press that raised


def test_profiles_label_the_main_iris_lines(app, irispy_test_files):
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [mg] = raster_data(files[:1], ["Mg II k 2796"])
    app.data_collection.append(mg)
    viewer = app.new_data_viewer(ProfileViewer, data=mg)
    viewer.state.x_att = mg.world_component_ids[mg.ndim - 1]  # wavelength
    tool = viewer.toolbar.tools["solar:lines"]

    def labels():
        return [(text.get_text(), text.get_position()[0]) for text in viewer.axes.texts if text in tool.artists]

    # the window's lines at their vacuum wavelengths; 2798.754 and 2798.823 Å share a label between them
    assert [name for name, _ in labels()] == ["Mg II", "Mg II k", "Mg II", "Ni I", "Mg II h"]
    assert [x for _, x in labels()] == pytest.approx([2791.599, 2796.352, 2798.7885, 2799.47, 2803.530])
    # zoomed out, Mg II k and the triplet closer than a label is wide: the triplet's goes below k's
    viewer.state.x_min, viewer.state.x_max = 2700, 2900
    texts = [artist for artist in tool.artists if isinstance(artist, Text)]
    _, k, triplet, _ = texts
    assert triplet.get_window_extent().x0 < k.get_window_extent().x1
    assert triplet.get_window_extent().y1 < k.get_window_extent().y0
    assert not any(a.get_window_extent().overlaps(b.get_window_extent()) for a, b in itertools.combinations(texts, 2))
    viewer.state.x_display_unit = "nm"
    assert dict(labels())["Mg II k"] == pytest.approx(279.6352)
    button = viewer.toolbar.actions["solar:lines"]
    assert button.isChecked()  # while they show
    button.trigger()  # off
    assert labels() == []
    assert not button.isChecked()
    tool.activate()
    assert len(labels()) == 4
    assert button.isChecked()


def test_a_profile_shows_a_layer_whose_attribute_has_another_unit_than_the_others(app, irispy_test_files):
    path = min(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [mg] = raster_data([path], ["Mg II k 2796"])
    app.data_collection.append(mg)
    viewer = app.new_data_viewer(ProfileViewer, data=mg)
    viewer.state.x_att, viewer.state.function = mg.world_component_ids[-1], "mean"
    app.data_collection.new_subset_group("point", SliceSubsetState(mg, [slice(2, 3), slice(20, 21)]))
    [cid, rate] = mg.main_components[0], mg.id["Mg II k 2796 DN / s"]
    point = viewer.layers[1]
    label = viewer.state.y_axislabel
    assert label == f"Data values [{mg.get_component(cid).units}]"
    for shown, given in ((rate, "Data values"), (cid, label)):  # glue converted DN / s to DN, and kept the spectrum
        point.state.attribute = shown
        np.testing.assert_allclose(point.plot_artist.get_ydata(), mg[shown][2, 20], rtol=1e-6)
        assert (point.plot_artist.get_visible(), viewer.state.y_axislabel) == (True, given)


def test_a_profile_keeps_the_y_unit_picked_where_every_layer_converts_to_it(app):
    # a region added reset it, and drew the same flux in each dataset's own unit, 1000 times apart
    one, other = Data(label="one", flux=np.full((3, 4), 5e3)), Data(label="other", flux=np.full((3, 4), 5))
    one.get_component("flux").units, other.get_component("flux").units = "erg / (s cm2)", "W / m2"
    app.data_collection.extend([one, other])
    app.data_collection.add_link([LinkSame(*ids) for ids in zip(one.pixel_component_ids, other.pixel_component_ids)])
    viewer = app.new_data_viewer(ProfileViewer, data=one)
    viewer.add_data(other)
    viewer.state.function, viewer.state.y_display_unit = "mean", "W / m2"
    app.data_collection.new_subset_group("region", SliceSubsetState(one, [slice(1, 2)]))
    assert viewer.state.y_display_unit == "W / m2"
    assert len(viewer.layers) == 4
    for layer in viewer.layers:
        np.testing.assert_allclose(layer.plot_artist.get_ydata(), 5)


def test_profiles_give_the_doppler_velocity_from_the_rest_wavelength(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [none, mg] = sorted(raster_data(files[:1], ["Mg II k 2796", "2832"]), key=lambda data: data.label)
    app.data_collection.extend([mg, none])
    viewer = app.new_data_viewer(ProfileViewer, data=mg)
    viewer.add_data(none)
    state = viewer.state
    state.x_att = mg.world_component_ids[mg.ndim - 1]  # wavelength
    units = ProfileViewerState.x_display_unit.get_choices
    assert units(state)[-1] == "km / s"  # after the lengths
    assert UnitConverter().to_unit(mg, state.x_att, 2796.352, "km / s") == pytest.approx(0, abs=1e-9)  # Mg II k
    tool, button = viewer.toolbar.tools["solar:velocity"], viewer.toolbar.actions["solar:velocity"]
    assert tool.axis is None  # it starts off
    assert (button.isCheckable(), button.isChecked(), button.isEnabled()) == (True, False, True)
    button.trigger()
    assert button.isChecked()
    state.x_min, state.x_max = 2795, 2798

    def velocities(waves, rest):
        return (np.asarray(waves) / rest - 1) * constants.c.to_value("km / s")

    viewer.figure.canvas.draw()
    assert tool.axis.get_xlim() == pytest.approx(velocities([2795, 2798], 2796.352))
    assert tool.axis.get_xlabel() == "Velocity from 2796.352 Å [km / s]"  # as the x unit is written

    def zero():
        """Where the top axis has its tick at 0 km / s, in Å."""
        viewer.figure.canvas.draw()
        assert 0 in tool.axis.get_xticks()
        return viewer.axes.transData.inverted().transform(tool.axis.transData.transform((0, 0)))[0]

    def set_rest(text):
        monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (text, True))
        rest_wavelength_iris(state.reference_data, app.data_collection)

    assert zero() == pytest.approx(2796.352, abs=1e-6)
    set_rest("2796.2")
    assert zero() == pytest.approx(2796.2, abs=1e-6)
    state.x_display_unit = "km / s"  # the profile and its range from the rest wavelength, and no top axis
    assert tool.axis is None
    assert state.x_axislabel == "Velocity from 2796.2 Å [km / s]"  # as the top axis was
    assert [state.x_min, state.x_max] == pytest.approx(velocities([2795, 2798], 2796.2))
    assert viewer.layers[0].state.profile[0] == pytest.approx(velocities(describe.wavelengths(mg)[0], 2796.2))
    set_rest("")  # back to Mg II k, still in km / s and about the same wavelengths
    assert [state.x_min, state.x_max] == pytest.approx(velocities([2795, 2798], 2796.352))
    assert state.x_display_unit == "km / s"
    assert state.x_axislabel == "Velocity from 2796.352 Å [km / s]"
    assert viewer.layers[0].state.profile[0] == pytest.approx(velocities(describe.wavelengths(mg)[0], 2796.352))
    # a session opens in km / s
    app.save_session(str(tmp_path / "kms.glu"))
    assert '"st__km / s"' in (tmp_path / "kms.glu").read_text()
    restored = restore(qtbot, monkeypatch, tmp_path / "kms.glu")
    assert restored.viewers[0][0].state.x_display_unit == "km / s"
    # 2832 has no line: no km / s or velocity axis until a rest wavelength is set, and none after, back in Å
    state.reference_data = none
    state.x_att = none.world_component_ids[none.ndim - 1]
    assert "km / s" not in units(state)
    assert not button.isEnabled()
    set_rest("2832.7")
    assert units(state)[-1] == "km / s"
    assert button.isEnabled()
    state.x_display_unit = "km / s"
    set_rest("")
    assert "km / s" not in units(state)
    assert state.x_display_unit == "Angstrom"
    assert 2830 < state.x_min < state.x_max < 2835


def test_readout_gives_the_velocity_axis_value_from_the_rest_wavelength(app, monkeypatch, irispy_test_files):
    sit_and_stare = "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits"
    path = find_irispy_test_file(irispy_test_files, sit_and_stare)
    [none, si] = sorted(raster_data([path], ["Si IV 1403", "2832"]), key=lambda data: data.label)
    app.data_collection.extend([si, none])
    profile = app.new_data_viewer(ProfileViewer, data=si)
    profile.state.x_att = si.world_component_ids[2]  # wavelength
    tool = profile.toolbar.tools["solar:velocity"]
    tool.activate()  # the top axis of the Doppler velocity
    image = app.new_data_viewer(ImageViewer, data=si)
    image.add_data(none)

    def show(data, x, y):  # array axes, x against y
        image.state.reference_data = data
        image.state.x_att, image.state.y_att = data.pixel_component_ids[x], data.pixel_component_ids[y]
        image.figure.canvas.draw()

    def set_rest(data, text):
        monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (text, True))
        rest_wavelength_iris(data, app.data_collection)

    def check(x, y=5):
        """The readout's velocity at pixel x of the wavelength axis, which is the velocity axis's there."""
        text = image.axes.format_coord(x, y)
        wave = describe.wavelengths(si)[0][x]
        assert f"{wave:.3f} Å" in text
        profile.figure.canvas.draw()
        expected = tool.axis.transData.inverted().transform(profile.axes.transData.transform((wave, 0)))[0]
        [velocity] = re.findall(r" \(world\) · (-?\d+\.\d) km / s · ", text)  # after the position, before the time
        assert float(velocity) == pytest.approx(expected, abs=0.05 + 1e-9)  # to the printed precision
        return float(velocity)

    show(si, 2, 1)  # the spectrogram, wavelength against slit
    velocities = [check(x) for x in (0, 20, len(describe.wavelengths(si)[0]) - 1)]
    assert velocities[0] < 0 < velocities[-1]
    set_rest(si, "1402.5")  # 'Set rest wavelength…'
    assert tool.axis.get_xlabel() == "Velocity from 1402.5 Å [km / s]"
    assert check(20) > velocities[1] + 50  # 0.27 Å nearer the blue: 58 km / s more
    set_rest(si, "")  # back to Si IV 1402.77
    assert check(20) == velocities[1]
    show(si, 2, 0)  # wavelength against exposure
    check(20)
    show(si, 0, 1)  # the map: no wavelength shown, so no velocity, nor its rest wavelength looked up at each move
    asked, rest_wavelength = [], glue_solar.tools.rest_wavelength
    monkeypatch.setattr(glue_solar.tools, "rest_wavelength", lambda data: asked.append(data) or rest_wavelength(data))
    assert "km / s" not in image.axes.format_coord(10, 5)
    assert asked == []
    show(none, 2, 1)  # 2832 has no line, so no rest wavelength
    text = image.axes.format_coord(5, 5)
    assert asked == [none]
    assert " Å " in text
    assert "km / s" not in text
    assert "nan" not in text
    set_rest(none, "2832.7")
    assert re.search(r" \(world\) · -?\d+\.\d km / s · ", image.axes.format_coord(5, 5))


def test_profiles_save_as_drawn_to_ecsv(app, monkeypatch, tmp_path, irispy_test_files):
    sit_and_stare = "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits"
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, sit_and_stare)], ["Si IV 1403"])
    app.data_collection.append(raster)
    # (exposure, slit, wavelength): a light curve and a spectrum
    raster.new_subset(PixelSubsetState(raster, [slice(None), slice(5, 6), slice(10, 11)]), label="Curve")
    raster.new_subset(PixelSubsetState(raster, [slice(3, 4), slice(5, 6), slice(None)]), label="Spectrum")
    viewer = app.new_data_viewer(ProfileViewer, data=raster)
    state = viewer.state
    whole, curve, spectrum = state.layers
    state.x_att = raster.pixel_component_ids[0]  # the exposures
    spectrum.visible = False  # left out, and named
    path, suggested = tmp_path / "profiles.ecsv", []

    def dialog(parent, caption, start, filters):
        suggested.append(os.path.basename(start))
        return str(path), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", dialog)
    [tool] = [tool for tool in viewer.toolbar.tools["save"].subtools if tool.tool_id == "solar:save_profile"]
    save = viewer.toolbar.widgetForAction(viewer.toolbar.actions["save"]).menu()  # after glue's entries
    assert [entry.text() for entry in save.actions()][-2:] == [
        "Save Python script to reproduce plot",
        "Save profiles as ECSV…",
    ]

    def saved():
        tool.activate()
        return Table.read(path, format="ascii.ecsv")

    def check(table, name, layer):
        x, y = table[f"{name}_x"], table[f"{name}_y"]
        np.testing.assert_array_equal(x, layer.profile[0])
        np.testing.assert_array_equal(y, layer.profile[1])
        assert (x.description, y.description) == (state.x_att.label, layer.layer.label)

    def sky(view):  # lon and lat, in arcsec
        return [raster[cid, view] for cid in raster.world_component_ids[:2]]

    table = saved()
    label = raster.label
    name = re.sub(r"[^A-Za-z0-9_]", "_", label)  # as glue names a variable, one _ a character
    assert name != label
    assert suggested[-1] == f"{raster.meta['OBSID']} maximum profiles.ecsv"
    assert table.colnames == [f"{name}_{kind}" for kind in ("x", "y", "time")] + [
        f"Curve_{kind}" for kind in ("x", "y", "time", "lon", "lat")
    ]
    check(table, name, whole)
    check(table, "Curve", curve)
    times = raster[raster.id["Time"]]
    assert isinstance(table["Curve_time"], Time)
    np.testing.assert_array_equal(table["Curve_time"].datetime64, times[:, 5, 10])
    np.testing.assert_array_equal(table[f"{name}_time"].datetime64, times[:, 0, 0])
    assert table["Curve_y"].unit == raster.get_component(raster.main_components[0]).units
    assert table["Curve_y"].meta["pixel"] == {"Pixel Axis 1 [y]": 5, "Pixel Axis 2 [x]": 10}
    lon, lat = sky((slice(None), 5, 10))  # each exposure's own pointing
    assert np.ptp(lon) > 0
    np.testing.assert_allclose(table["Curve_lon"], lon)
    np.testing.assert_allclose(table["Curve_lat"], lat)
    assert table["Curve_lon"].unit == table["Curve_lat"].unit == u.arcsec
    assert table.meta == {"function": "maximum", **{key: str(raster.meta[key]) for key in ("OBSID", "STARTOBS")}}
    assert app.statusBar().currentMessage() == "Left out, hidden: Spectrum"
    # the spectrum, in km / s from Si IV 1402.77 Å, and the curve, one wavelength wide, is left out
    spectrum.visible = True
    state.x_att = raster.world_component_ids[2]
    state.x_display_unit = "km / s"
    state.function = "mean"
    table = saved()
    assert suggested[-1] == f"{raster.meta['OBSID']} mean profiles.ecsv"
    assert app.statusBar().currentMessage() == "Left out, without a profile: Curve"
    assert table.colnames == [f"{name}_x", f"{name}_y", *(f"Spectrum_{kind}" for kind in ["x", "y", "lon", "lat"])]
    check(table, name, whole)
    check(table, "Spectrum", spectrum)
    assert table["Spectrum_x"].unit == "km / s"
    assert table["Spectrum_y"].meta["pixel"] == {"Pixel Axis 0 [z]": 3, "Pixel Axis 1 [y]": 5}
    lon, lat = sky((3, 5, slice(None)))  # the same at each wavelength
    np.testing.assert_allclose(table["Spectrum_lon"], lon)
    np.testing.assert_allclose(table["Spectrum_lat"], lat)
    assert table.meta["function"] == "mean"
    state.normalize = True  # in the y unit, beside the values as drawn
    whole.visible = False
    table = saved()
    assert app.statusBar().currentMessage() == f"Left out, hidden: {label}; without a profile: Curve"
    assert table.colnames == [f"Spectrum_{kind}" for kind in ["x", "y", "y_normalized", "lon", "lat"]]
    check(table, "Spectrum", spectrum)
    assert table["Spectrum_y"].unit == raster.get_component(raster.main_components[0]).units
    np.testing.assert_allclose(table["Spectrum_y_normalized"], spectrum.normalize_values(spectrum.profile[1]))
    assert table["Spectrum_y_normalized"].unit is None
    # a subset whose label makes the dataset's name, line breaks included, made unique after
    whole.visible = True
    spectrum.layer.label = label.replace("-", "\n")
    assert spectrum.layer.label != label
    names = [f"{name}{repeat}_{kind}" for repeat in ("", "_01") for kind in ("x", "y", "y_normalized")]
    assert saved().colnames[:6] == names
    for layer in state.layers:
        layer.visible = False
    with pytest.raises(ValueError, match="No visible layer has a profile"):
        tool.activate()
    # a stack's scans, whose times differ by step: at the Pixel subset's step, slit row and wavelength
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [stack] = raster_data(files, ["Si IV 1403"], stack=True)
    app.data_collection.append(stack)
    stack.new_subset(PixelSubsetState(stack, [slice(None), slice(1, 2), slice(3, 4), slice(4, 5)]), label="Scans")
    # a scripted slice subset along scans over a band, shaped as a cut's
    stack.new_subset(SliceSubsetState(stack, [slice(None), slice(1, 2), slice(3, 4), slice(4, 8)]), label="Band")
    viewer = app.new_data_viewer(ProfileViewer, data=stack)
    viewer.state.x_att = stack.pixel_component_ids[0]
    [tool] = [tool for tool in viewer.toolbar.tools["save"].subtools if tool.tool_id == "solar:save_profile"]
    times = stack[stack.id["Time"]]
    assert not np.array_equal(times[:, 1, 3, 4], times[:, 0, 0, 0])
    table = saved()
    name = re.sub(r"[^A-Za-z0-9_]", "_", stack.label)
    np.testing.assert_array_equal(table["Scans_time"].datetime64, times[:, 1, 3, 4])
    np.testing.assert_array_equal(table[f"{name}_time"].datetime64, times[:, 0, 0, 0])
    np.testing.assert_array_equal(table["Band_time"].datetime64, times[:, 1, 3, 4])
    lon = stack[stack.id["Helioprojective Longitude"], (slice(None), 1, 3, 4)]  # each scan's
    np.testing.assert_allclose(table["Band_lon"], lon)
    assert f"{name}_lon" not in table.colnames  # no one place
    assert app.statusBar().currentMessage() == ""  # the earlier note cleared, as nothing was left out
    # no OBSID: the reference data's label, made a file name
    cube = Data(label="cube: 6563/scans", flux=np.ones((3, 4)))
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ProfileViewer, data=cube)
    [tool] = [tool for tool in viewer.toolbar.tools["save"].subtools if tool.tool_id == "solar:save_profile"]
    saved()
    assert suggested[-1] == "cube_6563_scans maximum profiles.ecsv"


def reported(tools):
    """The lines of the report on ``tools``, a Fit tab, without the error of each value."""
    return re.sub(r" ± [^ \n]+", "", tools.text_log.toPlainText()).splitlines()


def iris_fitter(*leaves):
    """The IRIS fitter of the components ``leaves``, astropy models."""
    return GaussianConstantFitter(components=[_component(leaf) for leaf in leaves])


def test_profile_fit_tab_fits_a_gaussian_on_a_constant(app, qtbot, monkeypatch, tmp_path):
    glue_solar.setup()
    assert list(fit_plugin).count(GaussianConstantFitter) == 1
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1355, "CDELT1": 0.025})
    x = 1355 + 0.025 * np.arange(49)
    y = 3 + 40 * np.exp(-0.5 * ((x - 1355.62) / 0.04) ** 2)
    y[0] = np.nan  # fill
    data = Data(label="O I", flux=y, coords=wcs)
    data.meta.update(NWIN=1, TDESC1="O I 1356", TWAVE1=1355.6)  # a window named for its line, beside C I and Mn XVIII
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[0]
    viewer.state.x_display_unit = "Angstrom"
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    functions = [tools.combosel_fit_function.itemText(i) for i in range(tools.combosel_fit_function.count())]
    assert functions[-5:] == [  # after glue's own
        f"{line} + constant" for line in ("Gaussian", "Two Gaussians", "Lorentzian", "Moffat", "Voigt")
    ]
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1354, 1356.5

    def fit():
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: "km / s" in tools.text_log.toPlainText())
        return reported(tools)

    # the fill left out, its center and its velocity from the rest wavelength, O I 1355.59767, or one set, on a line of
    # its own: the center's ended with it, and a laptop's narrow report cut the rest wavelength
    assert fit()[-4:] == [
        "center_1 = 1355.620000",
        "velocity_1 = +4.94 km / s from 1355.59767 Å",
        f"fwhm_velocity_1 = {0.04 * np.sqrt(8 * np.log(2)) / 1355.59767 * 299792.458:.2f} km / s",
        f"integrated_intensity_1 = {40 * 0.04 * np.sqrt(2 * np.pi):.5g} Å",  # its values have no unit
    ]
    data.meta["rest_wavelength"] = 1355.65
    assert fit()[-3] == "velocity_1 = -6.63 km / s from 1355.65 Å"
    del data.meta["rest_wavelength"]
    viewer.state.layers[0].visible = False  # no layer to fit: nothing reported, not a traceback
    tools.ui.text_log.clear()
    tools.ui.button_fit.click()
    tools.wait_for_fit()
    qtbot.waitUntil(tools.ui.button_fit.isEnabled)
    assert tools.text_log.toPlainText() == ""
    viewer.state.layers[0].visible = True
    model, _ = GaussianConstantFitter().build_and_fit(x, y)
    assert model.parameters == pytest.approx([3, 40, 1355.62, 0.04])
    model, _ = GaussianConstantFitter().build_and_fit(x, 50 - y)
    assert model.parameters == pytest.approx([47, -40, 1355.62, 0.04])  # absorption
    fitter = GaussianConstantFitter()
    for lower in (None, -1):  # an upper bound alone, as Settings sets it, or with a lower one below 0
        fitter.components[1][1]["stddev"]["limits"] = (lower, 0.1)
        assert fitter.build_and_fit(x, y)[0].bounds["stddev_1"] == (0, 0.1)  # positive

    # a Lorentzian on a linear background, composed in Settings, reaches the next fit
    def compose(dialog):
        for _ in range(2):
            click(dialog.table, "Remove")
        add_component(dialog, "Linear")
        add_component(dialog, "Lorentzian")

    fit_settings(monkeypatch, tools, compose)
    lines = fit()
    assert [line.split(" ")[0] for line in lines[3:8]] == ["amplitude_1", "fwhm_1", "intercept_0", "slope_0", "x_0_1"]
    assert float(lines[-4].split()[2]) == pytest.approx(1355.62, abs=1e-3)  # a Lorentzian's
    x = 1355 + 0.025 * np.arange(49)
    y = 3 + 0.5 * (x - 1355) + 40 / (1 + ((x - 1355.62) / 0.03) ** 2)
    fitter = iris_fitter(models.Linear1D(), models.Lorentz1D())
    model, _ = fitter.build_and_fit(x, y)
    assert model.parameters == pytest.approx([0.5, 3 - 0.5 * 1355, 40, 1355.62, 0.06])  # the intercept at 0 Å
    fitter.components[0][1]["slope"].update(value=0.25, fixed=True)  # it starts flat
    assert fitter.build_and_fit(x, y)[0].slope_0.value == 0.25
    # a Lorentzian starts from the width a Gaussian's standard deviation is from
    starts = GaussianConstantFitter().parameter_guesses(x, y, None)
    widths = iris_fitter(models.Const1D(), models.Lorentz1D()).parameter_guesses(x, y, None)
    assert widths["fwhm_1"] == pytest.approx(starts["stddev_1"] * np.sqrt(8 * np.log(2)))
    # a session keeps the Profile viewer with the fitter chosen
    app.save_session(str(tmp_path / "fit.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "fit.glu", show=True)
    assert [type(viewer) for viewer in restored.viewers[0]] == [ProfileViewer]


@pytest.mark.parametrize(
    ("function", "line", "fwhm", "integral"),
    [
        (LorentzianConstantFitter, models.Lorentz1D(40, 1402.8, 0.1), 0.1, 6.2832),  # pi / 2 x 40 x 0.1
        # 0.16 (sqrt(2) - 1)^0.5, and pi / 2 x 40 x 0.08
        (MoffatConstantFitter, models.Moffat1D(40, 1402.8, 0.08, 2), 0.10298, 5.0265),
        (MoffatConstantFitter, models.Moffat1D(-40, 1402.8, 0.08, 2), 0.10298, -5.0265),
        # 0.5346 x 0.05 + (0.2166 x 0.05^2 + 0.1^2)^0.5, and its Lorentzian's pi / 2 x 60 x 0.05
        (VoigtConstantFitter, models.Voigt1D(1402.8, 60, 0.05, 0.1), 0.1294, 4.7124),
    ],
)
def test_each_function_fits_its_line_without_settings(function, line, fwhm, integral):
    x = 1401.5 + 0.025 * np.arange(105)
    fitted = model, _ = function().build_and_fit(x, 50 + line(x))
    assert model.parameters == pytest.approx([50, *line.parameters], rel=1e-3)
    # the width and integral of the profile itself, on a fine grid
    fine = np.linspace(-50, 50, 1_000_001)
    profile = line(1402.8 + fine) / line(1402.8)
    assert np.ptp(fine[profile >= 0.5]) == pytest.approx(fwhm, rel=2e-3)
    assert np.trapezoid(line(1402.8 + fine), fine) == pytest.approx(integral, rel=2e-3)
    model.meta.update(rest_wavelength=1402.77, lines=main_lines(), x_unit="Angstrom", y_unit="DN")
    *_, center, velocity, width, area = function().summarize(fitted, x, x).splitlines()
    assert re.fullmatch(r"center_1 = 1402\.80000. ± [^ ]+", center)
    assert re.fullmatch(r"velocity_1 = \+6\.41 ± [^ ]+ km / s from 1402\.77 Å", velocity)  # 0.03 Å
    assert float(width.split(" ")[2]) == pytest.approx(fwhm / 1402.77 * 299792.458, abs=0.01)
    assert float(area.split(" ")[2]) == pytest.approx(integral, rel=1e-4)
    # their slopes, which their errors come from: each measure's change with each parameter's
    for number, (value, slopes) in enumerate(_measures(line)):
        for name in line.param_names:
            moved, step = line.copy(), 1e-6 * getattr(line, name).value
            setattr(moved, name, getattr(line, name).value + step)
            slope = (_measures(moved)[number][0] - value) / step
            assert slopes.get(name, 0) == pytest.approx(slope, rel=1e-4, abs=1e-8), name


@pytest.mark.parametrize(
    "function",
    [
        GaussianConstantFitter,
        TwoGaussiansFitter,
        LorentzianConstantFitter,
        MoffatConstantFitter,
        VoigtConstantFitter,
    ],
)
def test_a_fit_is_the_same_whatever_the_size_of_the_values(function):
    """An SST cube's, of 1e-8, ended where it started, a third off a line's integral, and 'Converged'."""
    x = 6302.2 + 0.02 * np.arange(36)
    y = 4 - (models.Lorentz1D(1.5, 6302.5, 0.12) + models.Gaussian1D(0.4, 6302.62, 0.05))(x)
    y += np.random.default_rng(0).normal(0, 0.02, len(x))
    (model, fitter), (small, small_fitter) = [function().build_and_fit(x, y * scale) for scale in (1, 1e-8)]
    scales = [1e-8 if name.startswith("amplitude") else 1 for name in model.param_names]
    np.testing.assert_allclose(small.parameters, model.parameters * scales, rtol=1e-6)
    errors, small_errors = (np.sqrt(np.diag(f.fit_info["param_cov"])) for f in (fitter, small_fitter))
    np.testing.assert_allclose(small_errors, errors * scales, rtol=1e-6)


@pytest.mark.parametrize(
    "function",
    [
        GaussianConstantFitter,
        TwoGaussiansFitter,
        LorentzianConstantFitter,
        MoffatConstantFitter,
        VoigtConstantFitter,
    ],
)
def test_a_fit_is_the_same_whatever_the_unit_of_the_wavelengths(function):
    """In metres, as an NDCube's, scipy started every width at 1e-10, an Angstrom: 'Converged', far too wide."""
    x = 6302.2 + 0.02 * np.arange(36)
    y = 4 - (models.Lorentz1D(1.5, 6302.5, 0.12) + models.Gaussian1D(0.4, 6302.62, 0.05))(x)
    y += np.random.default_rng(0).normal(0, 0.02, len(x))
    (model, fitter), (small, small_fitter) = [function().build_and_fit(x * unit, y) for unit in (1, 1e-10)]
    scales = [1 if name.startswith(("amplitude", "alpha")) else 1e-10 for name in model.param_names]
    # to scipy's tolerance, as the fit in Angstrom is not scaled
    np.testing.assert_allclose(small.parameters, model.parameters * scales, rtol=5e-3)
    errors, small_errors = (np.sqrt(np.diag(f.fit_info["param_cov"])) for f in (fitter, small_fitter))
    np.testing.assert_allclose(small_errors, errors * scales, rtol=2e-2)


def test_bounds_ties_and_a_sloped_background_fit_the_same_in_metres():
    x = 1402.0 + 0.0254 * np.arange(60)
    y = 10 + 3 * (x - 1402.7) + 80 * np.exp(-0.5 * ((x - 1402.62) / 0.07) ** 2)
    y += 40 * np.exp(-0.5 * ((x - 1402.97) / 0.07) ** 2) + np.random.default_rng(1).normal(0, 1, len(x))
    fits = []
    for unit in (1, 1e-10):
        fitter = iris_fitter(models.Linear1D(), models.Gaussian1D(), models.Gaussian1D())
        fitter.components[1][1]["mean"].update(value=1402.6 * unit, limits=(1402.5 * unit, 1402.7 * unit))
        fitter.components[2][1]["mean"]["tie"] = (1, 0.35 * unit)
        fitter.components[2][1]["stddev"]["limits"] = (None, 0.2 * unit)
        fits.append(fitter.build_and_fit(x * unit, y))
    (model, fitter), (small, small_fitter) = fits
    scales = {"slope": 1e10, "intercept": 1, "amplitude": 1, "mean": 1e-10, "stddev": 1e-10}
    scales = np.array([scales[name.rpartition("_")[0]] for name in model.param_names])
    np.testing.assert_allclose(small.parameters, model.parameters * scales, rtol=1e-3)
    assert small.mean_1.bounds == (1402.5e-10, 1402.7e-10)  # as set, and the tie
    assert small.tied["mean_2"].args == ("mean_1", 1, 0.35e-10)
    free = [not (model.fixed[name] or model.tied[name]) for name in model.param_names]
    errors, small_errors = (np.sqrt(np.diag(f.fit_info["param_cov"])) for f in (fitter, small_fitter))
    np.testing.assert_allclose(small_errors, errors * scales[free], rtol=1e-2)
    assert "center_1 = 1.4026" in GaussianConstantFitter().summarize(fits[1], x * 1e-10, y)  # not 0.000000


@pytest.mark.parametrize("velocity", [-38, -12, 22, 50])
def test_a_shifted_blend_tied_by_its_centers_is_fitted_where_it_is(velocity):
    """
    The guide's C II recipe. 22 km / s to the red of the start, the blend's weak line had two samples of the strong
    one's wing to start from and ended a tenth of a sample wide: 'Converged', the velocity 12 of its errors off. At -38
    the first fit does not converge, and its warning is not the kept one's.
    """
    x = 1334.1 + 0.02596 * np.arange(81)
    rests, shift = (1334.5326, 1335.6626, 1335.7079), 1334.5326 * velocity / 299792.458
    y = 5 + sum(a * np.exp(-0.5 * ((x - c - shift) / 0.119) ** 2) for a, c in zip((283, 46, 390), rests, strict=True))
    y += np.random.default_rng(2).normal(0, 0.5, len(x))
    fitter = iris_fitter(models.Const1D(), *(models.Gaussian1D() for _ in rests))
    fitter.components[1][1]["mean"]["value"] = 1334.53
    fitter.components[2][1]["mean"]["tie"], fitter.components[3][1]["mean"]["tie"] = (1, 1.13), (1, 1.1753)
    for _, settings in fitter.components[1:]:
        settings["amplitude"]["limits"] = (0, None)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        model, astropy_fitter = fitter.build_and_fit(x, y)
    assert astropy_fitter.fit_info["success"]
    assert model.mean_1.value == pytest.approx(rests[0] + shift, abs=1e-3)
    assert model.stddev_2.value == pytest.approx(0.119, rel=0.2)
    assert fitter.components[1][1]["mean"]["value"] == 1334.53  # Settings' start stays


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("function", [GaussianConstantFitter, LorentzianConstantFitter])
def test_a_line_that_fills_the_range_is_not_fitted_upside_down(function, sign):
    x = 1402.45 + 0.025 * np.arange(29)  # 1.5 times the line's full width at half maximum
    model, _ = function().build_and_fit(x, 100 + sign * models.Gaussian1D(60, 1402.8, 0.2)(x))
    _, height, center, _ = model.parameters
    assert (np.sign(height), center) == (sign, pytest.approx(1402.8, abs=0.02))


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("function", [GaussianConstantFitter, LorentzianConstantFitter])
def test_a_line_at_an_end_of_the_range_is_not_fitted_upside_down(function, sign):
    """An IRIS spectrum's Si IV 1402.77, its peak the last but two of the samples."""
    x = 1402.3706 + 0.02545 * np.arange(20)
    y = np.array([-15, -3, 6, 16, 10, 1, -3, 3, 6, 15, 16, 27, 35, 77, 134, 179, 221, 224, 211, 206]) / 4
    model, _ = function().build_and_fit(x, 10 + sign * y)
    _, height, center, _ = model.parameters
    assert (np.sign(height), center) == (sign, pytest.approx(1402.81, abs=0.02))


def test_two_lines_at_the_ends_of_the_range_are_not_fitted_upside_down():
    x = np.linspace(1334.3, 1335.95, 64)
    fitter = GaussianConstantFitter()
    fitter.components.append(_component(models.Gaussian1D()))
    y = 10 + models.Gaussian1D(60, 1334.53, 0.1)(x) + models.Gaussian1D(80, 1335.71, 0.1)(x)
    model, _ = fitter.build_and_fit(x, y)
    assert model.parameters == pytest.approx([10, 60, 1334.53, 0.1, 80, 1335.71, 0.1], rel=1e-3)


def test_two_gaussians_are_both_up_or_both_down():
    """An SST spectrum's H-beta core, in 1e-9 W / (Hz sr m²), whose range ends in a rise on one side alone."""
    x = np.r_[4859.506:4860.806:6j, 4860.871:4861.846:16j, 4862.105:4863.145:5j]
    y = [28.7, 19.7, 29.5, 28.3, 26.1, 21.0, 19.1, 16.7, 13.8, 11.7, 10.0, 9.0, 8.2, 8.7, 9.5, 11.3, 12.9, 15.8]
    y += [18.3, 19.6, 20.5, 21.7, 27.6, 29.2, 30.2, 32.8, 33.5]
    model, _ = TwoGaussiansFitter().build_and_fit(x, np.array(y))
    assert model.amplitude_1 * model.amplitude_2 > 0


def test_a_line_with_two_equal_top_samples_starts_one_line():
    x = 1333.8 + 0.0255 * np.arange(103)
    y = 10 + models.Gaussian1D(60, 1334.53, 0.1)(x) + models.Gaussian1D(80, 1335.71, 0.1)(x)
    top = np.argmax(y)
    y[top - 1 : top + 2] = 90, 88, 90
    fitter = GaussianConstantFitter()
    fitter.components.append(_component(models.Gaussian1D()))
    model, _ = fitter.build_and_fit(x, y)
    assert [model.mean_1, model.mean_2] == pytest.approx([1334.53, 1335.71], abs=0.01)


def test_a_script_constrains_a_fit_as_glue_s_own():
    x = 1402.2 + 0.0255 * np.arange(48)
    fitter = GaussianConstantFitter(mean_1=1402.85)
    fitter.set_constraint("mean_1", fixed=True)
    fitter.set_constraint("amplitude_1", limits=(0, 40))
    assert fitter.constraints["mean_1"] == {"value": 1402.85, "fixed": True, "limits": None}
    model, _ = fitter.build_and_fit(x, 3 + models.Gaussian1D(50, 1402.8, 0.1)(x))
    assert model.mean_1 == 1402.85
    assert model.amplitude_1 <= 40
    with pytest.raises(KeyError, match="mean"):  # the name of a line alone, not of one of a sum
        fitter.set_constraint("mean", fixed=True)


def test_a_fit_of_float32_values_stays_within_its_bounds():
    x = 1402.2 + 0.0255 * np.arange(48)
    fitter = GaussianConstantFitter()
    for limit in np.arange(40.1, 45, 0.1):
        fitter.components[1][1]["amplitude"]["limits"] = (0, limit)
        model, _ = fitter.build_and_fit(x, (3 + models.Gaussian1D(50, 1402.8, 0.1)(x)).astype("float32"))
        assert model.amplitude_1 <= limit


def test_a_line_placed_among_others_is_not_fitted_as_the_gap_between_them():
    x = np.linspace(1334.3, 1335.95, 64)
    fitter = GaussianConstantFitter()
    fitter.components[1][1]["mean"]["value"] = 1334.53
    y = 10 + models.Gaussian1D(60, 1334.53, 0.1)(x) + models.Gaussian1D(80, 1335.71, 0.1)(x)
    model, _ = fitter.build_and_fit(x, y)
    assert model.amplitude_1 > 0
    assert model.mean_1 == pytest.approx(1334.53, abs=0.02)


@pytest.mark.parametrize("center", [{"value": 1402.8}, {"value": 1402.8, "fixed": True}, {"limits": (1402.7, 1402.9)}])
def test_a_line_that_fills_the_range_is_not_fitted_upside_down_where_its_center_is_set(center):
    x = 1402.45 + 0.025 * np.arange(29)
    fitter = GaussianConstantFitter()
    fitter.components[1][1]["mean"].update(center)
    model, _ = fitter.build_and_fit(x, 100 + models.Gaussian1D(60, 1402.8, 0.2)(x))
    assert model.parameters == pytest.approx([100, 60, 1402.8, 0.2], rel=1e-3)


def test_a_center_s_start_off_the_peak_does_not_turn_a_clear_line_upside_down():
    # Si IV 1402.77 of IRIS on 2015-06-22, its peak 6 samples from the start
    y = [4, 3, -2, 2, -5, 11, 7, 0, 14, 74, 216, 412, 542, 560, 531, 480, 464, 426, 311, 206, 137, 75, 43, 24]
    fitter = GaussianConstantFitter()
    fitter.components[1][1]["mean"]["value"] = 1402.65
    model, _ = fitter.build_and_fit(1402.473 + 0.02544 * np.arange(24), np.array(y, float))
    assert model.amplitude_1 == pytest.approx(579, rel=0.02)
    assert model.mean_1 == pytest.approx(1402.835, abs=0.01)


def test_bounds_on_a_line_s_center_pick_it_among_stronger_ones():
    x = np.linspace(1334, 1336.2, 86)
    fitter = GaussianConstantFitter()
    fitter.components[1][1]["mean"]["limits"] = (1334.3, 1334.8)
    y = 10 + models.Gaussian1D(40, 1334.53, 0.05)(x) + models.Gaussian1D(120, 1335.71, 0.05)(x)
    model, _ = fitter.build_and_fit(x, y)
    assert model.mean_1 == pytest.approx(1334.53, abs=0.01)
    assert model.amplitude_1 == pytest.approx(40, rel=0.2)


@pytest.mark.parametrize(
    ("first", "second", "centers"),
    [
        ((1335.4, 1336), (1334.3, 1334.8), [1335.71, 1334.53]),
        (None, (1334.3, 1334.8), [1335.71, 1334.53]),
        ((1334.3, 1335.8), (1334.4, 1336), [1334.53, 1335.71]),  # in the order of wavelength where both hold either
    ],
)
def test_each_of_two_lines_starts_at_a_peak_within_its_center_s_bounds(first, second, centers):
    x = np.linspace(1334, 1336.2, 86)
    fitter = GaussianConstantFitter()
    fitter.components.append(_component(models.Gaussian1D()))
    for (_, settings), limits in zip(fitter.components[1:], (first, second)):
        settings["mean"]["limits"] = limits
    y = 10 + models.Gaussian1D(40, 1334.53, 0.05)(x) + models.Gaussian1D(120, 1335.71, 0.05)(x)
    model, _ = fitter.build_and_fit(x, y)
    assert [model.mean_1, model.mean_2] == pytest.approx(centers, abs=0.01)


def test_a_voigt_converges_on_a_gaussian_in_noise():
    """Its Lorentzian width then goes as low as it may, in more iterations than astropy's 100."""
    x = 1401.5 + 0.025 * np.arange(105)
    line = models.Gaussian1D(300, 1402.8, 0.09)(x)
    for noise in np.random.default_rng(0).normal(0, 4, (10, len(x))):
        model, fitter = VoigtConstantFitter().build_and_fit(x, 300 + line + noise)
        assert fitter.fit_info["success"]
        assert min(model.fwhm_L_1.value, model.fwhm_G_1.value) >= 0.00249  # a tenth of a sample


def test_a_moffat_starts_as_wide_as_its_line_whatever_the_shape_set():
    x = 1401.5 + 0.025 * np.arange(105)
    fitter, widths = MoffatConstantFitter(), []
    for alpha in (None, 4):
        fitter.components[1][1]["alpha"]["value"] = alpha
        gamma = fitter.parameter_guesses(x, models.Gaussian1D(40, 1402.8, 0.1)(x), None)["gamma_1"]
        widths.append(2 * gamma * (2 ** (1 / (alpha or 1)) - 1) ** 0.5)
    assert widths == [pytest.approx(0.225), pytest.approx(0.225)]  # the nine samples above half the peak


def test_a_voigt_s_width_bounded_below_what_it_is_fitted_from_says_so():
    x = 1401.5 + 0.025 * np.arange(105)
    fitter = VoigtConstantFitter()
    fitter.components[1][1]["fwhm_G"]["limits"] = (None, 0.002)
    with pytest.raises(ValueError, match="fwhm_G_1 is bounded to 0.002 at most and fitted from a tenth of a sample, 0.0025"):
        fitter.build_and_fit(x, 50 + models.Lorentz1D(40, 1402.8, 0.1)(x))


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize(
    "lines",  # by their centers
    [
        [(60, 1402.77, 0.05), (20, 1402.8, 0.15)],  # a narrow core on a broad wing, one peak
        [(60, 1402.6, 0.06), (40, 1402.95, 0.08)],  # two peaks, the median above their reversal
        [(39, 1402.6, 0.12), (60, 1402.73, 0.06)],  # found from the two most prominent peaks alone
        [(23, 1402.34, 0.03), (60, 1402.61, 0.1)],  # and from one Gaussian and what it leaves
    ],
)
def test_two_gaussians_fit_a_core_and_its_wing_and_two_peaks(sign, lines):
    x = 1402.2 + 0.025 * np.arange(49)
    blend = models.Gaussian1D(*lines[0]) + models.Gaussian1D(*lines[1])
    model, _ = TwoGaussiansFitter().build_and_fit(x, 100 + sign * blend(x))
    found = sorted(np.reshape(model.parameters[1:], (2, 3)).tolist(), key=lambda line: line[1])
    assert found == [pytest.approx([sign * height, *line], rel=1e-3) for height, *line in lines]


@pytest.mark.parametrize("sign", [1, -1])
def test_two_gaussians_on_one_line_keep_the_second_within_the_range(sign):
    """Not of any height in between two samples, thousands of times the line's intensity, or centered far outside."""
    x = 1402.2 + 0.025 * np.arange(49)
    line = models.Gaussian1D(60, 1402.77, 0.05)(x)
    model, fitter = TwoGaussiansFitter().build_and_fit(x, 100 + sign * (line + np.where(np.arange(49) == 30, 30, 0)))
    assert fitter.fit_info["success"]
    assert min(model.stddev_1.value, model.stddev_2.value) == pytest.approx(0.025 / 2.3548, rel=1e-4)
    for number in (1, 2):
        assert model.bounds[f"stddev_{number}"] == pytest.approx((0.025 / 2.3548, 1.2 / 2.3548), rel=1e-4)
        assert model.bounds[f"mean_{number}"] == pytest.approx((1402.2, 1403.4), abs=1e-6)


@pytest.mark.parametrize("step", [1, -1])
def test_two_gaussians_put_the_bluer_of_two_peaks_first(step):  # and on wavelengths that descend
    x = 1402.2 + 0.025 * np.arange(49)
    blend = models.Gaussian1D(60, 1402.6, 0.09) + models.Gaussian1D(60, 1402.95, 0.06)
    for noise in np.random.default_rng(0).normal(0, 1, (5, len(x))):  # several starts reach the same fit
        model, _ = TwoGaussiansFitter().build_and_fit(x[::step], (100 + blend(x) + noise)[::step])
        assert (model.mean_1.value, model.mean_2.value) == pytest.approx((1402.6, 1402.95), abs=0.01)


def test_two_gaussians_started_or_bounded_apart_in_settings_fit_as_any_two_lines():
    x = 1402.2 + 0.025 * np.arange(49)
    y = 100 + (models.Gaussian1D(60, 1402.77, 0.05) + models.Gaussian1D(20, 1402.8, 0.15))(x)
    fitter = TwoGaussiansFitter()
    fitter.components[2][1]["mean"]["value"] = 1403.2  # where no line is, so the fit from there is not the closest
    model, _ = fitter.build_and_fit(x, y)
    plain, _ = GaussianConstantFitter(components=fitter.components).build_and_fit(x, y)
    np.testing.assert_array_equal(model.parameters, plain.parameters)
    fitter = TwoGaussiansFitter()  # one line in emission, one in absorption
    fitter.components[1][1]["amplitude"]["limits"], fitter.components[2][1]["amplitude"]["limits"] = (0, None), (None, 0)
    y = 300 + (models.Gaussian1D(200, 1402.6, 0.12) + models.Gaussian1D(-100, 1403, 0.05))(x)
    model, _ = fitter.build_and_fit(x, y)
    assert model.parameters == pytest.approx([300, 200, 1402.6, 0.12, -100, 1403, 0.05], rel=1e-4)


def test_a_fit_that_does_not_converge_says_so_and_why():
    x = 1355 + 0.025 * np.arange(49)
    y = 3 + 40 * np.exp(-0.5 * ((x - 1355.62) / 0.04) ** 2)
    start = models.Const1D(3) + models.Gaussian1D(30, 1355.6, 0.05)
    for iterations, said in (
        (100, r"Converged in \d+ iterations"),
        (1, "Not converged: The maximum number of function evaluations is exceeded."),
    ):
        fitter = TRFLSQFitter()
        with warnings.catch_warnings():  # astropy's own, which no one sees in glue
            warnings.simplefilter("ignore", AstropyUserWarning)
            model = fitter(start, x, y, maxiter=iterations)
        [line, blank, amplitude, *_] = GaussianConstantFitter().summarize((model, fitter), x, y).splitlines()
        assert re.fullmatch(said, line)
        assert (blank, amplitude.split()[0]) == ("", "amplitude_0")


def test_profile_viewers_keep_their_own_fitter_settings(app, qtbot, monkeypatch):
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1355, "CDELT1": 0.025})
    x = 1355 + 0.025 * np.arange(49)
    data = Data(label="O I", flux=3 + 40 * np.exp(-0.5 * ((x - 1355.62) / 0.04) ** 2), coords=wcs)
    data.meta.update(NWIN=1, TDESC1="O I 1356", TWAVE1=1355.6)
    app.data_collection.append(data)
    viewers = [app.new_data_viewer(ProfileViewer, data=data) for _ in range(2)]
    for viewer in viewers:
        viewer.state.x_att = data.world_component_ids[0]
        viewer.state.x_display_unit = "Angstrom"
        viewer.toolbar.active_tool = "profile-analysis"
    first, second = [viewer.toolbar.tools["profile-analysis"]._profile_tools for viewer in viewers]

    def fit(tools):
        tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1354, 1356.5
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: bool(tools.text_log.toPlainText()))
        return reported(tools)

    def bound(dialog):
        _, _, lower, upper, *_ = dialog.rows["mean_1"]
        lower.setText("1355.63")  # above the line's center and its start, the sample at 1355.625, clipped to it
        upper.setText("1355.7")

    first.fit_function = GaussianConstantFitter
    fit_settings(monkeypatch, first, bound)
    assert float(fit(first)[-4].split()[2]) == pytest.approx(1355.63, abs=1e-5)
    second.fit_function = GaussianConstantFitter
    assert fit(second)[-4] == "center_1 = 1355.620000"  # the other viewer's bound left out
    second.fit_function = PolynomialFitter
    fit_settings(monkeypatch, second, lambda dialog: dialog.widgets["degree"].setValue(1))
    assert len(fit(second)[2:]) == 2  # a line's coefficients, not those of glue's default degree, 3


def test_the_iris_fit_leaves_saturated_samples_out(app, qtbot, monkeypatch):
    """
    A Point's spectrum of a raster window whose line peaks 4x over the Level 2 ceiling, its core stored at 16182 DN, a
    lower bound only: the IRIS fit leaves those samples out, says how many and fits the line above the ceiling, as for
    the Mean of a region where every pixel is so; a Point's spectrum with none says nothing more; the Mean of the
    window, where some pixels are not saturated, keeps them, biased low, and says how many.
    """
    x = 1355 + 0.025 * np.arange(49)
    line = 100 + 4 * 16182 * np.exp(-0.5 * ((x - 1355.6) / 0.04) ** 2)
    values = np.stack([np.minimum(line, 16182)] * 2 + [line / 100])[:, None]  # (step, slit, wavelength)
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1355, "CDELT1": 0.025, "CTYPE3": ""})
    data = Data(label="O I", flux=values, coords=wcs)
    data.meta["INSTRUME"] = "SPEC"
    app.data_collection.append(data)
    pixel = PixelSubsetState(data, [slice(0, 1), slice(0, 1), slice(None)])  # as the quicklook's Point
    point = app.data_collection.new_subset_group("Point", pixel)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[-1]
    viewer.state.x_display_unit = "Angstrom"
    viewer.state.function = "mean"
    viewer.state.layers[0].visible = False  # the Point's alone
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1354, 1356.5
    seen, call = [], TRFLSQFitter.__call__

    def recorded(self, model, x, *args, **kwargs):  # what astropy's fitter is given
        seen.append(x)
        return call(self, model, x, *args, **kwargs)

    def report():
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: "center_" in tools.text_log.toPlainText())
        return reported(tools)

    monkeypatch.setattr(TRFLSQFitter, "__call__", recorded)
    saturated = line >= 16182
    assert report()[-1] == f"{saturated.sum()} saturated samples left out"
    np.testing.assert_allclose(seen[-1], x[~saturated])
    model = tools._iris_fits[data]
    assert model.meta["saturated"] == saturated.sum() > 1
    assert model.amplitude_1.value == pytest.approx(4 * 16182, rel=1e-6)
    point.subset_state = data.pixel_component_ids[0] <= 1  # a region of the saturated steps
    assert report()[-1] == f"{saturated.sum()} saturated samples left out"
    assert tools._iris_fits[data].amplitude_1.value == pytest.approx(4 * 16182, rel=1e-6)
    point.subset_state = PixelSubsetState(data, [slice(2, 3), slice(0, 1), slice(None)])
    assert report()[-2].startswith("center_1 = 1355.600000")
    np.testing.assert_allclose(seen[-1], x)
    viewer.state.layers[0].visible, viewer.state.layers[1].visible = True, False  # the window's
    *_, center, _, note = report()
    assert center.startswith("center_1 = 1355.600000")
    assert note == f"{saturated.sum()} wavelengths include saturated pixels"
    np.testing.assert_allclose(seen[-1], x)
    assert tools._iris_fits[data].meta["saturated"] == 0


def _fit_two_lines(qtbot, monkeypatch, data, x_range):
    """
    The mean profile of ``data`` over ``x_range`` fitted in a Profile viewer with a second Gaussian added in Settings,
    then with its width tied to the first's, the reports' values by name, the parameters each Settings opened with and
    the Fit tab.
    """
    glue_solar.setup()
    app = GlueApplication()
    qtbot.addWidget(app)
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[data.ndim - 1]  # wavelength
    viewer.state.x_display_unit = "Angstrom"
    viewer.state.function = "mean"
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = x_range
    opened, reports = [], []

    def two(dialog):
        opened.append(list(dialog.rows))
        add_component(dialog, "Gaussian")

    def same_width(dialog):
        opened.append(list(dialog.rows))
        dialog.rows["stddev_2"][4].setCurrentText("stddev_1")

    for change in (two, same_width):
        fit_settings(monkeypatch, tools, change)
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: "center_" in tools.text_log.toPlainText())
        lines = [line.split(" = ") for line in reported(tools) if " = " in line]
        reports.append({name.strip(): value for name, value in lines})  # glue pads the names
    fit_settings(monkeypatch, tools, lambda dialog: opened.append(dialog.rows["stddev_2"][4].currentText()))
    return *reports, opened, tools


def test_the_mg_ii_preset_fits_both_emission_peaks(qtbot, monkeypatch):
    # 'Mg II two peaks' sets two Gaussians on a constant, which start at the blue and red emission peaks of a
    # Mg II k core, either side of its central reversal, and not at that reversal or at the range's blue edge, both
    # below the median, the edge further than the red peak is above it
    glue_solar.setup()
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 2795.8, "CDELT1": 0.025})
    x = 2795.8 + 0.025 * np.arange(41)
    y = 20 + 300 * np.exp(-0.5 * ((x - 2796.4) / 0.25) ** 2) * (1 - 0.5 * np.exp(-0.5 * ((x - 2796.43) / 0.08) ** 2))
    app = GlueApplication()
    qtbot.addWidget(app)
    data = Data(label="Mg II k", flux=y, coords=wcs)
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att, viewer.state.x_display_unit = data.world_component_ids[0], "Angstrom"
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 2795.8, 2796.8
    fit_settings(monkeypatch, tools, lambda dialog: click(dialog, "Mg II two peaks"))
    tools.ui.button_fit.click()
    tools.wait_for_fit()
    qtbot.waitUntil(lambda: "center_2" in tools.text_log.toPlainText())
    lines = [line.split(" = ") for line in reported(tools) if " = " in line]
    report = {name.strip(): value for name, value in lines}
    assert [float(report[name]) for name in ("center_1", "center_2")] == pytest.approx([2796.275, 2796.575], abs=0.05)


def test_a_model_saved_and_opened_again_gives_the_same_settings(qtbot, monkeypatch, tmp_path):
    # Save… writes the components and each parameter's settings, Open… reads them into another fitter's Settings
    path = str(tmp_path / "model.json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (path, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (path, ""))
    saved = _Settings(GaussianConstantFitter())
    qtbot.addWidget(saved)
    for kind in ("Gaussian", "Gaussian", "Moffat", "Voigt", "Polynomial"):
        add_component(saved, kind, 3)
    start, fixed, lower, upper, tie, by = saved.rows["amplitude_2"]
    start.setText("-5")  # an absorption line
    upper.setText("0")
    saved.rows["mean_1"][1].setChecked(True)
    saved.rows["stddev_3"][4].setCurrentText("stddev_1")
    saved.rows["stddev_3"][5].setText("2")
    # a line of another kind ties to what is alike, by its role, not its place: a Voigt's center is its first parameter
    assert [saved.rows[name][4].itemText(4) for name in ("x_0_5", "amplitude_L_5", "fwhm_G_5", "alpha_4")] == [
        "x_0_4",
        "amplitude_4",
        "gamma_4",
        "",
    ]
    saved.rows["x_0_5"][4].setCurrentText("mean_1")
    saved.rows["x_0_5"][5].setText("0.5")
    assert [float(saved.rows["alpha_4"][column].text()) for column in (2, 3)] == [1, 100]
    click(saved, "Save…")
    opened = _Settings(GaussianConstantFitter())
    qtbot.addWidget(opened)
    click(opened, "Open…")
    assert [(_label(leaf), settings) for leaf, settings in opened.components] == [
        (_label(leaf), settings) for leaf, settings in saved.components
    ]
    assert _label(opened.components[-1][0]) == "Polynomial, degree 3"
    assert opened.components[2][1]["amplitude"] == {"value": -5, "fixed": False, "limits": (None, 0), "tie": None}
    model = GaussianConstantFitter(components=opened.components).model_cls(mean_1=1402)
    assert model.tied["x_0_5"](model) == 1402.5
    opened.rows["alpha_4"][0].setText("0")
    with pytest.raises(ValueError, match="The shape alpha_4, 0, is not above 0"):
        opened.accept()


def test_a_line_s_rest_wavelength_is_picked_or_typed_in_settings(app, qtbot, monkeypatch, tmp_path):
    """
    Settings lists the main lines within the window for each line, 'Automatic' first: a line picked by name, in any case,
    or a wavelength typed is in the report, saved with the model and kept as components come and go; text that is no
    positive number is refused, and the choice is gray where the window has no rest wavelength, so no velocities.
    """
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1334, "CDELT1": 0.026})
    x = 1334 + 0.026 * np.arange(90)
    data = Data(label="C II", flux=5 + 30 * np.exp(-0.5 * ((x - 1335.2) / 0.05) ** 2), coords=wcs)
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att, viewer.state.x_display_unit = data.world_component_ids[0], "Angstrom"
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1334, 1336.3
    enabled = []
    fit_settings(monkeypatch, tools, lambda dialog: enabled.append(dialog.rests[1].isEnabled()))
    data.meta["rest_wavelength"] = 1335.7079
    fit_settings(monkeypatch, tools, lambda dialog: enabled.append(dialog.rests[1].isEnabled()))
    assert enabled == [False, True]

    def velocity(text):
        fit_settings(monkeypatch, tools, lambda dialog: dialog.rests[1].setEditText(text))
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: "center_1" in tools.text_log.toPlainText())
        return re.search(r"([+-]\S+)(?: ± \S+)? km / s from (.*) Å", tools.text_log.toPlainText()).groups()

    assert velocity("Automatic") == ("-114.00", "1335.7079")
    assert velocity("c ii 1334.5326") == ("+149.93", "1334.5326")
    assert velocity(" 1335 ") == ("+44.91", "1335.0")
    assert velocity("") == ("-114.00", "1335.7079")

    path = str(tmp_path / "model.json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (path, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (path, ""))
    names = ["Automatic", "C II 1334.5326", "C II 1335.6626", "C II 1335.7079"]

    def shown(dialog):
        return [box.currentText() for box in dialog.rests.values()]

    def change(dialog):
        box = dialog.rests[1]
        assert [box.itemText(index) for index in range(box.count())] == names
        add_component(dialog, "Gaussian")
        add_component(dialog, "Lorentzian")
        for index, text in ((1, names[1]), (2, "1335.2"), (3, names[3])):
            dialog.rests[index].setCurrentText(text)
        click(dialog.table, "Remove", 1)  # the first line, those after it renumbered
        assert shown(dialog) == ["1335.2", names[3]]
        click(dialog, "Save…")
        click(dialog, "Mg II two peaks")  # another model
        assert shown(dialog) == ["Automatic"] * 2
        click(dialog, "Open…")
        assert shown(dialog) == ["1335.2", names[3]]
        edit = dialog.rests[1].lineEdit()
        QCoreApplication.sendEvent(edit, QFocusEvent(QEvent.FocusIn))  # with the focus, the box completes what is typed
        for typed, completed in (("1335", "1335"), ("c ii 1334", "c ii 1334.5326")):  # to a line's name, not to 1335.2
            edit.selectAll()
            QTest.keyClicks(edit, typed)
            assert shown(dialog) == [completed, names[3]]
        for text, said in (("k", "could not convert string to float: 'k'"), ("0", "line 1, 0 Å, is no positive number")):
            dialog.rests[1].setEditText(text)
            with pytest.raises(ValueError, match=said):
                dialog.accept()
        with open(path) as file:
            model = json.load(file)
        for entry in model:
            del entry["rest_wavelength"]  # as a file of an older version
        with open(path, "w") as file:
            json.dump(model, file)
        click(dialog, "Open…")
        assert shown(dialog) == ["Automatic"] * 2

    fit_settings(monkeypatch, tools, change)


def test_the_iris_fitter_fits_the_lines_added_in_settings(qtbot, monkeypatch):
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1334, "CDELT1": 0.026})
    x = 1334 + 0.026 * np.arange(90)
    y = 5 + 30 * np.exp(-0.5 * ((x - 1334.55) / 0.05) ** 2) + 50 * np.exp(-0.5 * ((x - 1335.7) / 0.06) ** 2)
    data = Data(label="C II", flux=y, coords=wcs)
    data.meta["rest_wavelength"] = 1335.7079
    two, same, opened, tools = _fit_two_lines(qtbot, monkeypatch, data, (1334, 1336.3))
    # each at its peak, the bluer first, its velocity from its own rest wavelength
    assert (two["center_1"], two["velocity_1"]) == ("1334.550000", "+3.91 km / s from 1334.5326 Å")
    assert (two["center_2"], two["velocity_2"]) == ("1335.700000", "-1.77 km / s from 1335.7079 Å")
    assert [float(two[width]) for width in ("stddev_1", "stddev_2")] == pytest.approx([0.05, 0.06])
    assert same["stddev_1"] == same["stddev_2"]
    assert 0.05 < float(same["stddev_1"]) < 0.06
    # Settings reopened shows the line added, then its tie
    one = ["amplitude_0", "amplitude_1", "mean_1", "stddev_1"]
    assert opened == [one, [*one, "amplitude_2", "mean_2", "stddev_2"], "stddev_1"]
    model, _ = iris_fitter(models.Const1D(), models.Gaussian1D(), models.Gaussian1D()).build_and_fit(x, y)
    assert [model.bounds[name] for name in ("amplitude_1", "amplitude_2")] == [(0, None), (0, None)]
    # the fit, then each line on the background, dashed, all cleared by Clear (glue_patches._plot_fit)
    _, *lines = artists = tools._fit_artists[:]
    assert [artist.get_linestyle() for artist in artists] == ["-", "--", "--"]
    # in a darker shade of the layer's color, wider and above it
    layer = tools.viewer.state.layers[0]
    shade = np.array(to_rgb(layer.color))
    assert [to_hex(artist.get_color()) for artist in artists] == [to_hex(shade * 0.55)] * 3
    assert [(artist.get_zorder(), artist.get_linewidth()) for artist in artists] == [(100, 1.5 * layer.linewidth)] * 3
    assert all(artist in tools.axes.lines for artist in artists)
    model = tools._iris_fits[data]
    for index, line in enumerate(lines, 1):
        np.testing.assert_allclose(line.get_ydata(), model[0](line.get_xdata()) + model[index](line.get_xdata()))
    tools.ui.button_clear.click()
    assert not any(artist in tools.axes.lines for artist in artists)
    layer.color = "k"  # lighter for a dark color
    tools.ui.button_fit.click()
    qtbot.waitUntil(lambda: bool(tools._fit_artists))
    assert to_hex(tools._fit_artists[0].get_color()) == "#808080"


def test_the_iris_fit_settings_compose_a_model(app, monkeypatch):
    """
    The IRIS fitter's Settings: components added and removed, a start, Fixed, one-sided bounds and ties of a
    line to one above it reach the model and show on reopening; a removed line's ties are dropped, Cancel keeps the
    settings, and a field that is not a number, a lower bound not below the upper one or no component is refused.
    """
    data = Data(label="spectrum", flux=np.ones(5))
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter

    def compose(dialog):
        assert not dialog.degree.isEnabled()
        for kind in ("Lorentzian", "Polynomial", "Gaussian", "Linear"):
            add_component(dialog, kind, 3 if kind == "Polynomial" else None)
        rows = dialog.rows
        assert list(rows) == [
            *("amplitude_0", "amplitude_1", "mean_1", "stddev_1", "amplitude_2", "x_0_2", "fwhm_2"),
            *("c0_3", "c1_3", "c2_3", "c3_3", "amplitude_4", "mean_4", "stddev_4", "slope_5", "intercept_5"),
        ]
        # a line's parameter ties to the same of a line above it, a background's to none
        tie = rows["x_0_2"][4]
        assert [tie.itemText(i) for i in range(tie.count())] == ["", "mean_1"]
        assert not rows["mean_1"][4].isEnabled()
        assert not rows["c0_3"][4].isEnabled()
        start, fixed, *_ = rows["amplitude_0"]
        start.setText("3")
        fixed.setChecked(True)
        rows["amplitude_1"][2].setText("0")  # a lower bound alone
        rows["x_0_2"][3].setText("1335.8")  # an upper bound alone
        rows["amplitude_4"][4].setCurrentText("amplitude_2")  # to the Lorentzian, removed below
        *_, tie, by = rows["mean_4"]
        tie.setCurrentText("mean_1")
        by.setText("1.13")  # a separation
        rows["stddev_4"][4].setCurrentText("stddev_1")  # the same width
        click(dialog.table, "Remove", 5)  # the linear background
        click(dialog.table, "Remove", 2)  # the Lorentzian
        removes = [button for button in dialog.findChildren(QPushButton) if button.text() == "Remove"]
        assert len(removes) == 4  # the rows of the components removed gone at once

    fit_settings(monkeypatch, tools, compose)
    fitter = glue_patches._get_fitter(tools, GaussianConstantFitter)  # the viewer's (#287)
    kinds = [models.Const1D, models.Gaussian1D, models.Polynomial1D, models.Gaussian1D]
    assert [type(leaf) for leaf, _ in fitter.components] == kinds
    assert fitter.components[2][0].degree == 3
    constraints = fitter.constraints
    assert constraints["amplitude_0"] == {"value": 3, "fixed": True, "limits": None}
    assert constraints["amplitude_1"]["limits"] == (0, None)
    assert constraints["amplitude_3"]["limits"] is None  # its tie to the Lorentzian dropped
    assert "mean_3" not in constraints  # tied, which glue sets none of
    model = fitter.model_cls(amplitude_1=40, mean_1=1334.53, stddev_1=0.05)
    assert model.tied["mean_3"](model) == pytest.approx(1335.66)
    assert model.tied["stddev_3"](model) == 0.05

    def reopened(dialog):
        rows = dialog.rows
        assert len(rows) == 1 + 3 + 4 + 3
        assert (rows["amplitude_0"][0].text(), rows["amplitude_0"][1].isChecked()) == ("3.0", True)
        assert (rows["amplitude_1"][2].text(), rows["amplitude_1"][3].text()) == ("0.0", "")
        assert (rows["mean_3"][4].currentText(), rows["mean_3"][5].text()) == ("mean_1", "1.13")
        assert (rows["stddev_3"][4].currentText(), rows["stddev_3"][5].text()) == ("stddev_1", "")
        assert rows["amplitude_3"][4].currentText() == ""
        *_, tie, by = rows["amplitude_3"]
        tie.setCurrentText("amplitude_1")
        by.setText("0.5")  # a ratio

    monkeypatch.setattr(_Settings, "exec_", lambda dialog: reopened(dialog) or dialog.reject())
    tools.ui.button_settings.click()
    assert "amplitude_3" in fitter.constraints  # Cancel kept it free
    fit_settings(monkeypatch, tools, reopened)
    model = fitter.model_cls(amplitude_1=40, mean_1=1334.53, stddev_1=0.05)
    assert model.tied["amplitude_3"](model) == 20

    def refused(dialog):
        dialog.rows["amplitude_0"][0].setText("three")
        with pytest.raises(ValueError, match="could not convert string to float: 'three'"):
            dialog.accept()
        dialog.rows["amplitude_0"][0].setText("")
        _, _, lower, upper, *_ = dialog.rows["mean_1"]
        for low, high in ((1403.2, 1402.4), (1403.2, 1403.2)):  # scipy named no parameter, at the fit
            lower.setText(str(low))
            upper.setText(str(high))
            with pytest.raises(ValueError, match=f"The lower bound of mean_1, {low}, is not below its upper .* {high}."):
                dialog.accept()
        lower.setText("")
        dialog.rows["stddev_1"][3].setText("-1")  # a width is positive
        with pytest.raises(ValueError, match="The lower bound of stddev_1, 0, is not below its upper bound, -1."):
            dialog.accept()
        dialog.rows["stddev_1"][0].setText("-0.1")
        with pytest.raises(ValueError, match="The width stddev_1, -0.1, is not above 0."):
            dialog.accept()
        for _ in range(4):
            click(dialog.table, "Remove")
        with pytest.raises(ValueError, match="Add a component to fit."):
            dialog.accept()

    monkeypatch.setattr(_Settings, "exec_", lambda dialog: refused(dialog) or dialog.reject())
    tools.ui.button_settings.click()
    assert len(fitter.components) == 4


def test_removing_a_line_renumbers_the_ties_to_those_below_it(qtbot):
    fitter = iris_fitter(models.Const1D(), *(models.Gaussian1D() for _ in range(3)))
    fitter.components[3][1]["mean"]["tie"] = (2, 0.05)  # mean_3 to mean_2
    dialog = _Settings(fitter)
    qtbot.addWidget(dialog)
    click(dialog.table, "Remove", 1)  # the first Gaussian
    dialog.accept()
    assert fitter.components[2][1]["mean"]["tie"] == (1, 0.05)  # mean_2 to mean_1, the same line


def test_a_chain_of_ties_fits_from_its_root():
    """
    C II's lines, the third's center, amplitude and width tied to the second's and the second's to the first's: each
    follows its chain to the first, as astropy computes a tie from the values before any; the first starts at its own
    peak, not the stronger blend's, the second's center its separation away.
    """
    x = 1334 + 0.01 * np.arange(250)
    centers, amplitudes = (1334.53, 1335.66, 1335.71), (20, 40, 10)
    y = 5 + sum(a * np.exp(-0.5 * ((x - c) / 0.03) ** 2) for a, c in zip(amplitudes, centers, strict=True))
    fitter = iris_fitter(models.Const1D(), *(models.Gaussian1D() for _ in centers))
    fitter.components[1][1]["mean"]["value"] = 1334.53
    for line, separation, ratio in ((2, 1.13, 2), (3, 0.05, 0.25)):
        settings = fitter.components[line][1]
        settings["mean"]["tie"], settings["amplitude"]["tie"] = (line - 1, separation), (line - 1, ratio)
        settings["stddev"]["tie"] = line - 1, None
    assert fitter.parameter_guesses(x, y, None)["mean_1"] == pytest.approx(1334.53)
    model, _ = fitter.build_and_fit(x, y)
    assert model.mean_3.value == pytest.approx(model.mean_1.value + 1.18)
    assert model.amplitude_3.value == pytest.approx(model.amplitude_1.value / 2)
    assert model.parameters == pytest.approx([5, 20, 1334.53, 0.03, 40, 1335.66, 0.03, 10, 1335.71, 0.03])


def test_the_fit_tab_workarounds_install_only_where_glue_qt_needs_them():
    installed = ProfileTools._plot_fit is glue_patches._plot_fit
    assert installed == glue_patches.needs_fit_artists_workaround()  # probes glue-qt's own method
    assert not glue_patches.needs_fit_artists_workaround(glue_patches._plot_fit)
    installed = fitters._profile_settings is glue_patches._on_settings  # what `fitters` wraps
    assert installed == (not hasattr(ProfileTools, "_get_fitter") or glue_patches.needs_fitter_settings_workaround())
    assert not glue_patches.needs_fitter_settings_workaround(glue_patches._on_settings)
    assert glue_patches.needs_fitter_settings_workaround()  # glue-qt 0.4.2's opens its own dialog for every fitter


@pytest.mark.remote_data
def test_the_iris_fitter_fits_the_c_ii_pair_as_two_lines(qtbot, monkeypatch, irispy_data):
    """The mean C II 1336 of 3620107423's first scan, its 1334.53 and 1335.71 Å lines, then of one width."""
    [c_ii] = raster_data(irispy_data("iris_l2_20250613_123658_3620107423_raster.tar.gz")[:1], ["C II 1336"])
    two, same, *_ = _fit_two_lines(qtbot, monkeypatch, c_ii, (1334.1, 1336.2))
    centers = [float(report[f"center_{line}"]) for report in (two, same) for line in (1, 2)]
    # within 0.1 km / s: the fitter's step differs between astropy versions
    assert centers == pytest.approx([1334.5958, 1335.7652, 1334.5966, 1335.7651], abs=5e-4)
    # each from its own rest wavelength
    assert [two[f"velocity_{line}"] for line in (1, 2)] == [
        "+14.21 km / s from 1334.5326 Å",
        "+12.85 km / s from 1335.7079 Å",
    ]
    assert two["stddev_1"] != two["stddev_2"]
    assert same["stddev_1"] == same["stddev_2"]


@pytest.mark.remote_data
@pytest.mark.parametrize("lorentzian", [False, True])
@pytest.mark.parametrize("linear_background", [False, True])
def test_the_iris_fitter_fits_an_emission_line_on_a_background(irispy_data, linear_background, lorentzian):
    """At a 4000005156 Si IV 1403 point, astropy's model, from the fitter's starts, fitted with its TRF."""
    [raster] = raster_data([irispy_data("iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz")])
    x = raster[raster.id["Wavelength"]][0, 237]
    y = np.asarray(raster[raster.main_components[0]][0, 237])
    keep = (1402.4 <= x) & (x <= 1403.2)
    x, y = x[keep], y[keep]
    fitter = iris_fitter(
        models.Linear1D() if linear_background else models.Const1D(),
        models.Lorentz1D() if lorentzian else models.Gaussian1D(),
    )
    model, fitted_with = fitter.build_and_fit(x, y)
    starts = fitter.parameter_guesses(x, y, None)
    *_, level, amplitude, center, width = model.param_names
    background = models.Linear1D(0, starts[level]) if linear_background else models.Const1D(starts[level])
    line = models.Lorentz1D if lorentzian else models.Gaussian1D
    # an emission line's, of a positive width, a Lorentzian's too
    bounds = {line.param_names[0]: (0, None), line.param_names[2]: models.Gaussian1D.stddev.bounds}
    line = line(starts[amplitude], starts[center], starts[width], bounds=bounds)
    expected = TRFLSQFitter()(background + line, x, y)
    assert isinstance(fitted_with, TRFLSQFitter)
    assert model.param_names == expected.param_names
    assert model.bounds == expected.bounds
    np.testing.assert_allclose(model.parameters, expected.parameters, rtol=1e-3)
    assert 1402.7 < getattr(model, center).value < 1402.9


def test_gaussian_on_a_constant_says_when_the_range_holds_too_few_samples():
    x = np.arange(4.0)
    y = 1 + 4 * np.exp(-0.5 * ((x - 1) / 0.5) ** 2)
    y[3] = np.nan  # three finite samples for four parameters
    message = r"Gaussian \+ constant needs at least 4 finite, unsaturated samples in the range, one per free"
    with pytest.raises(ValueError, match=f"{message} parameter, and has 3: widen the range"):
        GaussianConstantFitter().build_and_fit(x, y)
    fitter = GaussianConstantFitter()
    fitter.components[0][1]["amplitude"].update(value=1, fixed=True)
    model, _ = fitter.build_and_fit(x, y)  # three free parameters, which three samples fit
    assert np.abs(model.parameters) == pytest.approx([1, 4, 1, 0.5])
    fitter.components[1][1]["mean"]["fixed"] = True  # with no estimate, at its start from the data, the peak's sample
    assert np.abs(fitter.build_and_fit(x, y)[0].parameters) == pytest.approx([1, 4, 1, 0.5])
    with pytest.raises(ValueError, match="needs a peak in the range for each line without a start, 1, and finds 0"):
        GaussianConstantFitter().build_and_fit(np.arange(5.0), np.ones(5))
