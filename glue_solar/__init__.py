"""
glue-solar, a plugin of glue for solar data: `setup`, which glue calls as it loads its plugins, registers the readers,
viewer tools, data actions and fixes of the modules here, and keeps the last session as glue quits.
"""

import os
import tempfile
import traceback
from copy import deepcopy
from functools import partialmethod

import glue.config
import qtpy
from glue.config import colormaps, fit_plugin, menubar_plugin, stretches, unit_converter
from glue.core import Data, HubListener
from glue.core.message import Message
from glue.core.state import GlueSerializer
from glue.logger import logger
from glue.utils import unbroadcast
from glue_qt.app.splash_screen import QtSplashScreen
from glue_qt.config import keyboard_shortcut, layer_action
from glue_qt.utils.decorators import messagebox_on_error
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.image.profile_viewer_tool import ProfileViewerTool
from glue_qt.viewers.profile import ProfileViewer
from matplotlib.cm import RdBu_r
from qtpy import QtCore, QtGui, QtWidgets

from astropy.visualization import PowerStretch

from sunpy.visualization.colormaps import cmlist

# Before anything of glue-solar registers with glue
if not qtpy.QT6:
    message = (
        f"glue-solar needs Qt 6 (PyQt6), not {qtpy.API_NAME} on Qt {qtpy.QT_VERSION}: install PyQt6, and set "
        "QT_API=pyqt6 where PyQt5 is installed too, as qtpy takes it first"
    )
    logger.error(message)  # glue logs a plugin that fails to load only at info level, which it does not show
    raise RuntimeError(message)

try:
    from glue_solar import glue_patches, lines, paths, regrid, tools
    from glue_solar.quicklook import QuicklookImageViewer
    from glue_solar.sources import (
        bursts,
        calibration,
        dkist,
        dkist_actions,
        doppler,
        fit_maps,
        iris,
        line_ratio,
        maps,
        mg_features,
        moments,
        ndcube,
        red_blue,
        sst,
    )
    from glue_solar.sources.maps import _add_colormap
except Exception as error:
    # as above: glue would open without glue-solar and say nothing, as once it renames a private name these import
    logger.error(f"glue-solar could not be imported: {error!r}")
    raise

from glue_solar.version import version as __version__

# glue-solar's data actions as the data collection's right-click menu lists them, after any others, by data kind: the
# spectral analyses, the image actions, then the coordinates; glue lists them as they register, in import order
_DATA_ACTIONS = (
    iris.quicklook_cube,
    dkist_actions.mosaic_dkist,
    dkist_actions.frame_quality_dkist,
    dkist_actions.download_dkist,
    lines.rest_wavelength_iris,
    calibration.radiometric_calibration_iris,
    calibration.correct_wavelength_drift_iris,
    moments.mean_spectrum_iris,
    moments.line_maps_iris,
    mg_features.mg_features_iris,
    bursts.bursts_iris,
    line_ratio.line_ratio_iris,
    calibration.remove_dust_iris,
    regrid.north_up_iris,
    regrid.regrid_iris,
    regrid.rebin_iris,
    iris.shift_pointing_iris,
)
layer_action.members.sort(key=lambda item: _DATA_ACTIONS.index(item.callback) if item.callback in _DATA_ACTIONS else -1)


def _last_session():
    """Where glue-solar keeps the last session, in glue's settings folder (``~/.glue``)."""
    return os.path.join(glue.config.CFG_DIR, "glue-solar-last-session.glu")


def _not_kept(app, why, details=""):
    """
    Say in a box why the session of ``app`` is not kept as the last session, with an error's ``details`` behind a
    button; True where glue is not to quit then.
    """
    if os.environ.get("GLUE_TESTING") == "True":  # as glue-qt asks nothing then
        return False
    kind, text = QtWidgets.QMessageBox, f"This session was not kept: {why} OK quits without it."
    box = kind(kind.Information, "Restore last session", text, kind.Ok | kind.Cancel, app)
    box.setDefaultButton(kind.Cancel)
    box.setDetailedText(details)
    return box.exec() == kind.Cancel


def _save_last_session(app):
    """
    Keep the session of ``app``, a shown glue application with data, as the last session, as glue's Export Session
    writes it with absolute paths to the files. One whose datasets hold over 1 MB of values, over 10 MB in all, or that
    glue would not open again leaves the last session as it was, which a box says (`_not_kept`), and one that glue
    cannot save raises. True where the user cancels quitting there; a large one exported or opened (`_session_changed`)
    and left as it was needs no box.
    """
    if not app.isVisible() or not len(app.data_collection):
        return
    # glue-core 1.28.0 cannot open such a viewer again; a quicklook's panels, opened again by glue-solar, it can
    plain = [viewer for tab in app.viewers for viewer in tab if not hasattr(viewer, "_solar_key")]
    if any(not getattr(layer, "stretch_global", True) for viewer in plain for layer in viewer.state.layers):
        return _not_kept(
            app,
            "'Per-frame limits' is on in an Image viewer outside a quicklook, and glue cannot open such a session. "
            "To keep it, press Cancel and turn that off.",
        )
    saved = getattr(app, "_solar_saved", None) is not None
    export = "To keep such work, press Cancel and choose File → Export Session."
    held = sum(  # the values glue would save, not their files: less than the session, measured before encoding
        unbroadcast(component.data).nbytes  # a broadcast component saves its values before the broadcast
        for data in app.data_collection
        if isinstance(data, Data)  # a path diagram (`paths.PathData`) saves its path, and has no components
        for component in map(data.get_component, data.main_components)
        if not hasattr(component, "_load_log")
    )
    if held > 1e6:
        why = f"its datasets hold {held / 1e6:.1f} MB of values not in files, over 1 MB. {export}"
        return not saved and _not_kept(app, why)
    state = GlueSerializer(app, absolute_paths=True).dumps(indent=2)
    if len(state) > 1e7:  # a repeated raster's links hold a number a scan: 5 MB for 1230 scans
        return not saved and _not_kept(app, f"it takes {len(state) / 1e6:.1f} MB, over 10 MB. {export}")
    os.makedirs(glue.config.CFG_DIR, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=glue.config.CFG_DIR, suffix=".glu", delete_on_close=False) as file:
        file.write(state)
        file.close()
        os.replace(file.name, _last_session())  # whole or not at all


_glue_close_event = None  # glue-qt's ``GlueApplication.closeEvent``, once `setup` wraps it
_glue_create_menu = None  # glue-qt's ``GlueApplication._create_menu``, once `setup` wraps it
_glue_session_changed = None  # glue-qt's ``GlueApplication._on_session_changed``, once `setup` wraps it


_WHEELED = (QtWidgets.QComboBox, QtWidgets.QAbstractSpinBox, QtWidgets.QSlider)  # whose value the mouse wheel changes


class _SidePanels(QtWidgets.QScrollArea):
    """
    glue's side panels, ``panels``, scrolling where the window is too short for them: it could be no shorter than they
    and its toolbar are, over 800 pixels with an IRIS quicklook open, so on a laptop's screen its lower end, with the
    Point window and the status bar, was below the screen's edge.
    """

    def __init__(self, panels):
        super().__init__()
        self.setFrameShape(self.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(QtCore.Qt.NoFocus)  # a click beside the controls leaves the keyboard with the viewer
        self.setSizePolicy(panels.sizePolicy())  # with glue-qt's stretch
        panels.parent().replaceWidget(panels.parent().indexOf(panels), self)
        self.setWidget(panels)

    def minimumSizeHint(self):
        """As wide as the panels, and a scroll bar beside them where the system shows it there."""
        return QtCore.QSize(self.widget().minimumSizeHint().width() + self.width() - self.viewport().width(), 0)

    def eventFilter(self, widget, event):  # Qt's, on the panels and its scroll bars, and ours on the panels' controls
        if widget is self.widget() and event.type() == QtCore.QEvent.Type.LayoutRequest:
            self.updateGeometry()  # another viewer's panels can be wider
            for control in widget.findChildren(_WHEELED):
                control.installEventFilter(self)
        elif isinstance(widget, _WHEELED) and event.type() == QtCore.QEvent.Type.Wheel:
            if self.verticalScrollBar().maximum():
                event.ignore()  # it scrolls the panels, else a control that came under the mouse as they do took a value
                return True
        return super().eventFilter(widget, event)


def _create_menu(self):
    """
    glue-qt's ``GlueApplication._create_menu``, then glue-solar's icon, the macOS app's, on the application and its
    window, where glue-qt has just put glue's; glue-qt puts the one before back as it closes. And 'Browse
    observations…' first in the toolbar, and the side panels scrolling (`_SidePanels`). Its ``__init__`` would be too
    late for ``qglue``'s first window, whose own loads glue-solar.
    """
    _glue_create_menu(self)
    icon = QtGui.QIcon(os.path.join(os.path.dirname(__file__), "icons", "glue_solar.png"))
    self.app.setWindowIcon(icon)  # also the viewers' and, on macOS, the Dock's
    self.setWindowIcon(icon)
    # the Plugins menu's entry before glue's own buttons too, whose Import Data opens a file at a time
    [browse] = [action for action in self._actions["plugins"] if action.text() == "Browse observations…"]
    browse.setIcon(icon)
    browse.setToolTip("Find IRIS and SST observations in a folder and open them")
    self._data_toolbar.insertAction(self._data_toolbar.actions()[0], browse)
    self._data_toolbar.widgetForAction(browse).setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
    self.statusBar()  # there from the start: Qt adds it at the first message, which moved the panels laid out
    _SidePanels(self._ui.data_plot_splitter)


def _session_changed(self, name):
    """
    glue-qt's ``GlueApplication._on_session_changed``, for a session just exported to the file ``name`` or opened from
    it, noting so until glue broadcasts a change of its data, links or subsets.
    """
    _glue_session_changed(self, name)
    self._solar_saved = HubListener()  # which the hub holds weakly
    self.session.hub.subscribe(self._solar_saved, Message, handler=lambda message: setattr(self, "_solar_saved", None))


def _close_event(self, event):
    """
    glue-qt's ``GlueApplication.closeEvent``, writing a movie being saved in full first, and keeping the session, while
    its viewers are open, on quit only: the window another session replaces (Open Session, Reset Session, 'Restore last
    session') has glue-qt's ``_new_application``, and keeping it would swap sessions at each restore. Glue stays open
    where the user cancels in the box that says the session is not kept.
    """
    tools.finish_saving(self)
    if not hasattr(self, "_new_application"):
        try:
            canceled = _save_last_session(self)
        except Exception as error:  # the whole of a long one is in the details
            why = (
                f"glue could not save it: {str(error)[:500] or repr(error)}. To keep such work, press Cancel and choose "
                "File → Export Session, or, where that fails too, File → Export Data/Subsets for each dataset."
            )
            canceled = getattr(self, "_solar_saved", None) is None and _not_kept(self, why, traceback.format_exc())
        if canceled:
            event.ignore()
            return
    else:  # glue-qt keeps the window, and so its data, until glue quits
        self.data_collection.set_links([])  # or glue works them all out again at each dataset removed, a minute for 100
        self.data_collection.clear()
    _glue_close_event(self, event)


@menubar_plugin("Restore last session")
def restore_last_session(session, data_collection):
    """
    Open the session glue-solar kept as glue last quit with data, as File → Open Session opens one.
    """
    app = session.application
    if not os.path.exists(_last_session()):
        QtWidgets.QMessageBox.information(
            app,
            "Restore last session",
            "No session kept yet: glue-solar keeps one as glue quits with data.",
        )
        return
    app.restore_session_and_close(_last_session())


def _add_keys(viewer, keys):
    """Give glue-qt's ``viewer`` class those of ``keys``, {Qt key: function of the session}, it has no function for."""
    for key, function in keys.items():
        if key not in keyboard_shortcut.members.get(viewer, {}):
            keyboard_shortcut.add([viewer], key, function)


def setup():
    """
    Set glue-solar up (`_setup`): in glue with a box saying what failed, which glue logs only at info level, not shown;
    without a Qt application, as in a script, whose box nobody could close, raising it.
    """
    _setup() if QtWidgets.QApplication.instance() is None else _setup_in_glue()


@messagebox_on_error("glue-solar did not set up in full, so some of its tools or menu entries are missing")
def _setup_in_glue():
    try:
        _setup()
    except Exception:
        for widget in QtWidgets.QApplication.topLevelWidgets():
            if isinstance(widget, QtSplashScreen):  # which would stay on top of the box
                widget.hide()
        raise


def _setup():
    global _glue_close_event, _glue_create_menu, _glue_session_changed
    # Every sunpy colormap, under its own name; glue-qt draws each one's icon once (`glue_patches.update_icons`)
    for name in sorted(cmlist):
        _add_colormap(name)
    # The line maps' velocities, blue toward us (`analysis.view`), where glue's own 'Red-Blue' has them red
    if all(cmap is not RdBu_r for _, cmap in colormaps.members):
        colormaps.add("Blue-Red", RdBu_r)
    # Gamma stretches, value ** gamma between the limits; glue creates a stretch from its class with no arguments
    for gamma in (0.4, 0.75, 1.5, 2.2):
        if f"gamma_{gamma}" not in stretches.members:
            stretch = type("GammaStretch", (PowerStretch,), {"__init__": partialmethod(PowerStretch.__init__, gamma)})
            stretches.add(f"gamma_{gamma}", stretch, display=f"Gamma {gamma}")
    # The mouse modes and the display tools in menus of their own, to keep the toolbar short
    menus = {
        tools.ModesTool: [tools.MeasureTool, paths.PathTool, paths.PathCrosshairTool, paths.SlopeTool],
        tools.ViewTool: [
            tools.FrameTimeTool,
            tools.HideAxesTool,
            tools.PerFrameLimitsTool,
            tools.BandTool,
            tools.PhysicalAspectTool,
            tools.ColorBarTool,
            tools.RasterOverlaysTool,
            tools.FieldOfViewTool,
            tools.DKISTFootprintsTool,
            tools.CursorReadoutTool,
        ],
    }
    # Right after glue's Home, Pan and Zoom, so that a narrow viewer moves glue's region tools, Pixel, Contrast/Bias and
    # the Profile viewer button behind the toolbar's » button first; without glue-qt's Slice Extraction ("slice"), as
    # Path diagram replaces it: glue loads its plugin before or after this one, in its entry points' order, so
    # the plugin's setup does nothing once this one ran, and the tool it added already goes
    from glue_qt.plugins.tools import pv_slicer as pv_slicer_plugin

    pv_slicer_plugin.setup = lambda: None
    ours = [tool.tool_id for tool in (tools.FollowLockTool, tools.ModesTool, tools.CoordinateTool, tools.ViewTool)]
    ImageViewer.tools[:] = ours + [tool for tool in ImageViewer.tools if tool not in [*ours, "slice"]]
    # glue-qt 0.4.2's Profile viewer button has neither text nor tooltip; a quicklook panel has it in a menu
    if ProfileViewerTool.tool_tip is None:
        ProfileViewerTool.action_text = "Profile viewer"
        ProfileViewerTool.tool_tip = "Open a Profile viewer of this viewer's data along a slider's axis"
    ProfileViewerTool.activate = tools.open_profile
    for viewer, tool in ((ImageViewer, tools.SaveSequenceTool), (ProfileViewer, tools.SaveProfileTool)):
        if tool.tool_id not in viewer.subtools["save"]:
            # a copy, as glue makes for its own entry: the Matplotlib viewers share the list
            viewer.subtools = deepcopy(viewer.subtools)
            # after glue's own, its Python script too, which glue's plugin adds after ours where it loads later, and
            # glue-qt then lists once
            save = viewer.subtools["save"]
            save += [tool_id for tool_id in ("save:python", tool.tool_id) if tool_id not in save]
    for menu, entries in menus.items():
        ImageViewer.subtools[menu.tool_id] = [tool.tool_id for tool in entries]
    for tool in (lines.LineTool, lines.LinesInRangeTool, lines.VelocityTool):
        if tool.tool_id not in ProfileViewer.tools:
            ProfileViewer.tools.append(tool.tool_id)
    # right after glue's Home, Pan and Zoom, as on Image viewers: a quicklook's narrow spectrum panels show it
    if tools.MainWindowTool.tool_id not in ProfileViewer.tools:
        ProfileViewer.tools.insert(0, tools.MainWindowTool.tool_id)
    # km / s for the wavelength of data with a rest wavelength, in glue's own converter; a setting naming another
    # converter would be saved, and glue reads its settings before loading plugins
    unit_converter.members["default"] = lines.DopplerConverter
    # The Gaussian + constant fitter, which glue loads with the first Profile viewer, leaving astropy.modeling to it
    fit_plugin.lazy_add("glue_solar.fitters")
    # Keys for the viewer of the active window (`tools.KEYS`). glue-qt finds a viewer's keys by its exact class, so the
    # quicklook's raster panels take every key of the Image viewer, glue-qt's own Tab and Backspace too, which its
    # application module registers: glue loads plugins before it
    from glue_qt.app import keyboard_shortcuts  # noqa: F401

    for viewer in (ImageViewer, ProfileViewer):
        _add_keys(viewer, tools.KEYS)
    _add_keys(QuicklookImageViewer, keyboard_shortcut.members[ImageViewer])
    # The last session, kept as glue quits
    from glue_qt.app.application import GlueApplication

    if GlueApplication.closeEvent is not _close_event:
        _glue_close_event, GlueApplication.closeEvent = GlueApplication.closeEvent, _close_event
    if GlueApplication._create_menu is not _create_menu:
        _glue_create_menu, GlueApplication._create_menu = GlueApplication._create_menu, _create_menu
    if GlueApplication._on_session_changed is not _session_changed:
        _glue_session_changed = GlueApplication._on_session_changed
        GlueApplication._on_session_changed = _session_changed
