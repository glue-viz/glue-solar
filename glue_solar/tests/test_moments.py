"""
'IRIS: line maps…' and its line moments, on int16 copies of irispy's test files, Gaussian lines and one irispy-data
cutout: what glue gets of irispy's maps, of a scan or a stack, and the velocity range a Profile range gives; 'IRIS:
subtract mean spectrum', as a Profile shows it; the maps exported with their coordinates; and the rest wavelength the
dialog starts at.
"""

import sys
import warnings
from unittest.mock import Mock

import irispy.utils.moments
import numpy as np
import pytest
from glue.core import Data
from glue.core.parsers import parse_data
from glue_qt.core.data_exporters import dialog
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from irispy.io import read_raster
from irispy.spectrograph import SpectrogramCube
from irispy.utils.constants import DN_UNIT
from irispy.utils.spectrograph import subtract_background
from qtpy import QtWidgets

import astropy.units as u
from astropy import constants
from astropy.io import fits
from astropy.wcs import WCS, FITSFixedWarning
from astropy.wcs.wcsapi import HighLevelWCSWrapper
from astropy.wcs.wcsapi.wrappers import SlicedLowLevelWCS

from glue_solar import describe
from glue_solar.conftest import SCAN, find_irispy_test_file, int16_copy, int16_raster_copy
from glue_solar.lines import rest_wavelength
from glue_solar.sources import analysis, moments
from glue_solar.sources.doppler import doppler_image
from glue_solar.sources.loaders import iris
from glue_solar.sources.loaders.iris import _HPC, _GlueWCS, image_data, keep_hpc_linked, link_hpc, raster_data
from glue_solar.sources.moments import line_moments
from glue_solar.sources.red_blue import red_blue_asymmetry
from glue_solar.tests import helpers
from glue_solar.tests.helpers import refused, run_action, select_point
from glue_solar.tests.test_lazy import RASTER, SJI, zero_exposure

ACTION = "IRIS: line maps…"
MEAN = "IRIS: subtract mean spectrum"
EXPORT = "IRIS FITS (coordinates and Time)"
C = constants.c.to_value(u.km / u.s)


# what the dialog opens with about Si IV 1402.77: the line moments alone ticked
OPENED = {
    "rest": "1402.77",
    "moments": True,
    "from": -107.0,
    "to": 107.0,
    "continuum": "",
    "errors": False,
    "doppler": False,
    "red_blue": False,
}


def answer(monkeypatch, center, velocities=(), continuum="", accept=True, errors=False, **ticked):
    """`helpers.answer` for the dialog, ``velocities`` from and to, and ``ticked`` the maps ticked or not."""
    typed = dict(zip(("from", "to"), velocities))
    return helpers.answer(monkeypatch, accept, rest=center, continuum=continuum, errors=errors, **typed, **ticked)


def ends(center, low=-107, high=107):
    """The wavelengths, in Angstrom, at ``low`` and ``high`` km / s from ``center``, as irispy's moments take them."""
    return center * (1 + low / C), center * (1 + high / C)


def missing(raster, low, high):
    """Where every sample of ``raster`` from ``low`` to ``high`` Angstrom is missing."""
    wavelengths, _ = describe.wavelengths(raster)
    return np.isnan(raster[raster.main_components[0]][..., (wavelengths >= low) & (wavelengths <= high)]).all(-1)


def run(app, qtbot, data, message=""):
    """Trigger the action on ``data``; returns the dataset it adds, the status bar then saying ``message``."""
    [maps] = run_action(app, qtbot, data, ACTION, f"Computing line maps of {data.label}…", message)
    return maps


def test_the_action_adds_one_linked_dataset_in_a_viewer(
    app, qtbot, monkeypatch, tmp_path, scan_path, irispy_test_files
):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    sji = image_data(int16_copy(find_irispy_test_file(irispy_test_files, SJI), tmp_path / SJI, [0]))
    collection = app.data_collection
    collection.extend([sji, raster])
    keep_hpc_linked(collection)
    opened = answer(monkeypatch, "1402.77")
    maps = run(app, qtbot, raster)
    assert opened == [OPENED]  # Si IV 1402.77, the window's main line
    assert maps.label == f"{raster.label} moments 1402.77"
    assert maps.shape == raster.shape[:2]
    assert [(cid.label, maps.get_component(cid).units) for cid in maps.main_components] == [
        ("intensity", "DN_IRIS_FUV / s"),  # of the window's DN / s
        ("centroid", "Angstrom"),
        ("width", "Angstrom"),
        ("velocity", "km / s"),
        ("velocity_width", "km / s"),
        ("Time", ""),
    ]
    np.testing.assert_array_equal(maps["Time"], raster["Time"][..., 0])  # each step's, for the viewers and exports
    assert maps.meta == {
        "OBSID": raster.meta["OBSID"],
        "STARTOBS": raster.meta["STARTOBS"],
        "moments_center": 1402.77,
        "moments_velocity_range": (-107.0, 107.0),
    }
    [viewers] = app.viewers
    assert [viewer.state.layers[0].attribute.label for viewer in viewers] == ["intensity", "velocity"]
    # the steps, as on a quicklook's map
    assert all(viewer.state.x_att is maps.pixel_component_ids[0] for viewer in viewers)
    # on the raster's steps and slit pixels, its helioprojective coordinates linked with the others'
    assert maps.coords.world_axis_units == ("arcsec", "arcsec")
    for cid, raster_cid in zip(maps.world_component_ids, raster.world_component_ids):
        np.testing.assert_allclose(maps[cid], raster[raster_cid, (..., 0)], rtol=0, atol=1e-9)
    assert link_hpc(collection) == []
    linked = {cid for link in collection.links for cid in (link.get_to_id(), *link.get_from_ids())}
    assert set(maps.world_component_ids) <= linked
    # NaN where every sample within the velocity range is missing
    fill = missing(raster, *ends(1402.77))
    assert fill.sum() == 24
    np.testing.assert_array_equal(np.isnan(maps["intensity"]), fill)
    assert np.isnan(maps["velocity"][fill]).all()


def test_a_raster_whose_time_was_renamed_or_removed_gives_its_maps(scan_path):
    # they were computed, then lost to 'ComponentID not found or not unique: Time'
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    time = raster.id["Time"]
    time.label = "Step UTC"
    maps = line_moments(raster, 1402.77)
    np.testing.assert_array_equal(maps["Time"], raster[time][..., 0])
    raster.remove_component(time)
    timeless = line_moments(raster, 1402.77)
    assert [cid.label for cid in timeless.main_components] == [cid.label for cid in maps.main_components[:-1]]


def test_the_line_moments_open_readable(app, qtbot, monkeypatch, scan_path):
    # one viewer opened, titled "2D Image", at square pixels, a sliver, with the limits of the hottest pixel
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    font = app.font()
    font.setPixelSize(15)  # glue's side panel widens for the first map's options, and the second lay over the first
    app.setFont(font)
    app.resize(1440, 900)
    app.show()
    answer(monkeypatch, "1402.77")
    maps = run(app, qtbot, raster)
    [viewers] = app.viewers
    titles = [f"{name}: {maps.label}" for name in ("intensity", "velocity")]
    assert [viewer.parent().windowTitle() for viewer in viewers] == titles
    left, right = (viewer.parent().geometry() for viewer in viewers)
    assert (right.left(), right.top()) == (left.left() + left.width(), left.top())
    assert right.right() < app.tab().viewport().width()
    for viewer in viewers:
        assert (viewer.state.aspect, viewer.toolbar.tools["solar:color_bar"].checked) == ("auto", True)
        assert (viewer.state.x_min, viewer.state.x_max) == (-0.5, maps.shape[0] - 0.5)
    intensity, velocity = (viewer.state.layers[0] for viewer in viewers)
    low, high = np.nanpercentile(maps["intensity"], [0.5, 99.5])
    assert (intensity.v_min, intensity.v_max) == pytest.approx((low, high))
    # a velocity's as far each side of 0, blue toward us
    furthest = np.abs(np.nanpercentile(maps["velocity"], [0.5, 99.5])).max()
    assert (velocity.v_min, velocity.v_max) == pytest.approx((-furthest, furthest))
    red, _, blue, _ = velocity.cmap(0.1)
    assert blue > red
    # another map chosen in the layer options: titled and shown by the same rules, and the limits chosen stay
    gray = intensity.cmap
    intensity.v_max = high / 2
    intensity.attribute = maps.id["velocity"]
    assert viewers[0].parent().windowTitle() == titles[1]
    assert (intensity.v_min, intensity.v_max, intensity.cmap) == (velocity.v_min, velocity.v_max, velocity.cmap)
    intensity.attribute = maps.id["velocity_width"]  # km / s too, but no direction
    assert (intensity.percentile, intensity.cmap) == (99, gray)
    intensity.attribute = maps.id["intensity"]
    assert (viewers[0].parent().windowTitle(), intensity.v_max, intensity.cmap) == (titles[0], high / 2, gray)


def test_a_percentage_leaves_a_velocity_s_zero_white(app, stack_paths):
    # glue cuts each end alone: 95 % gave -26 to 28 km / s, and drew gas at rest faintly blue
    maps = line_moments(raster_data(stack_paths, ["Si IV 1403"], stack=True)[0], 1402.77)
    app.data_collection.append(maps)
    viewer = analysis.view(app.data_collection, maps)
    layer = viewer.state.layers[0]

    def even(values, percentile):
        low, high = np.nanpercentile(values, [50 - percentile / 2, 50 + percentile / 2])
        return pytest.approx(-max(-low, high)), pytest.approx(max(-low, high)), percentile

    for percentile in (95, 90, 100, 99):
        layer.percentile = percentile
        assert (layer.v_min, layer.v_max, layer.percentile) == even(maps["velocity"], percentile)
    viewer.toolbar.actions["solar:per_frame_limits"].trigger()
    for scan in (1, 2):
        viewer.state.slices = (scan, 0, 0)
        assert (layer.v_min, layer.v_max, layer.percentile) == even(maps["velocity"][scan], 99)
    layer.v_min = -5  # typed
    typed = (-5, layer.v_max, "Custom")
    layer.attribute = maps.id["intensity"]
    layer.percentile = 95
    assert layer.v_min == 0  # as glue gives them
    layer.attribute = maps.id["velocity"]
    assert (layer.v_min, layer.v_max, layer.percentile) == typed


def test_the_typed_velocity_range_and_cancel(app, qtbot, monkeypatch, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    collection = app.data_collection
    collection.append(raster)
    answer(monkeypatch, " 1402.77 ", velocities=(-40, 200))
    maps = run(app, qtbot, raster)
    assert (maps.meta["moments_center"], maps.meta["moments_velocity_range"]) == (1402.77, (-40, 200))
    np.testing.assert_array_equal(np.isnan(maps["intensity"]), missing(raster, *ends(1402.77, -40, 200)))
    answer(monkeypatch, "1402.77", velocities=(-40, 100))  # again, for other velocities: another name
    again = run(app, qtbot, raster)
    assert [data.label for data in (maps, again)] == [f"{raster.label} moments 1402.77{end}" for end in ("", "_01")]
    tree = app._layer_widget
    tree.ui.layerTree.set_selected_layers([raster])  # glue selects the dataset added
    answer(monkeypatch, "1402.77", accept=False)
    tree._actions[ACTION].trigger()
    assert not iris._RUNNING  # no thread started
    assert len(collection) == 3


def test_a_wrong_value_is_said_over_the_dialog_which_stays_open_as_typed(app, monkeypatch, scan_path):
    """
    OK says why for a value that is wrong and leaves the dialog open with everything typed, until all are right.
    """
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text().split("\n", 1)[1]))
    ran = Mock()
    monkeypatch.setattr(analysis, "start", ran)

    def exec_(dialog):
        dialog.show()
        fields = {name: dialog.findChild(QtWidgets.QLineEdit, name) for name in ("rest", "continuum")}
        fields["continuum"].setText("1400–1401; 1404.5-1405")
        tick = dialog.findChild(QtWidgets.QCheckBox, "moments")
        tick.setChecked(False)
        said = (
            "Tick a map to add.",
            "'' is not a wavelength in Angstrom, such as 1402.77.",
            f"1500 Å is outside {raster.label} (1398.63 to 1405.75 Å).",
        )
        for rest, why in zip(("1402.77", "", "1500"), said):
            fields["rest"].setText(rest)
            assert helpers.press_ok(dialog) == QtWidgets.QDialog.Rejected
            assert dialog.isVisible()
            assert shown.pop() == why
            assert (fields["rest"].text(), fields["continuum"].text()) == (rest, "1400–1401; 1404.5-1405")
            tick.setChecked(True)
        ran.assert_not_called()
        fields["rest"].setText("1402.77")
        return helpers.press_ok(dialog)

    monkeypatch.setattr(QtWidgets.QDialog, "exec", exec_)
    app._layer_widget.ui.layerTree.set_selected_layers([raster])
    app._layer_widget._actions[ACTION].trigger()
    assert shown == []
    [job] = ran.call_args.args[3]()
    assert job.meta["moments_continuum"] == ((1400, 1401), (1404.5, 1405))


def test_the_maps_ticked_are_their_functions_at_their_defaults(app, qtbot, monkeypatch, scan_path):
    """
    Every map ticked adds the line moments, the Doppler image and the red-blue asymmetry, in turn, each its function's
    at its defaults; the line moments' velocity range, continuum and error maps grayed out without them.
    """
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    collection = app.data_collection
    collection.append(raster)
    answer(monkeypatch, "1402.77", doppler=True, red_blue=True)
    added = run_action(app, qtbot, raster, ACTION, f"Computing line maps of {raster.label}…", added=3)
    for maps, alone in zip(
        added, (line_moments(raster, 1402.77), doppler_image(raster, 1402.77), red_blue_asymmetry(raster, 1402.77))
    ):
        assert (maps.label, maps.meta) == (alone.label, alone.meta)
        assert [cid.label for cid in maps.main_components] == [cid.label for cid in alone.main_components]
        for cid in alone.main_components:
            np.testing.assert_array_equal(maps[cid.label], alone[cid])
    enabled = []

    def exec_(dialog):
        dialog.findChild(QtWidgets.QCheckBox, "moments").setChecked(False)
        boxes = ("from", "to", "continuum", "errors")
        enabled.extend(dialog.findChild(QtWidgets.QWidget, name).isEnabled() for name in boxes)
        return QtWidgets.QDialog.Rejected

    monkeypatch.setattr(QtWidgets.QDialog, "exec", exec_)
    tree = app._layer_widget
    tree.ui.layerTree.set_selected_layers([raster])  # glue selects a dataset added
    tree._actions[ACTION].trigger()
    assert enabled == [False] * 4
    assert not iris._RUNNING
    assert len(collection) == 4


def test_a_stack_gives_each_scans_maps_at_its_coordinates(
    app, qtbot, monkeypatch, tmp_path, stack_paths, irispy_test_files
):
    """
    A lazy stack of 3860258481's three scans, in slabs of 3 steps, gives one dataset whose maps and coordinates at
    each scan are those of the scan loaded alone.
    """
    monkeypatch.setattr(analysis, "SLAB", 3 * 109 * 4)
    [stack] = raster_data(stack_paths, ["Si IV 1403"], stack=True)
    collection = app.data_collection
    collection.append(stack)
    keep_hpc_linked(collection)
    answer(monkeypatch, "1402.77")
    maps = run(app, qtbot, stack)
    assert maps.shape == stack.shape[:-1]
    [viewers] = app.viewers
    assert all(viewer.state.x_att is maps.pixel_component_ids[1] for viewer in viewers)  # the steps
    assert link_hpc(collection) == []
    for k, path in enumerate(stack_paths):
        [scan] = raster_data([path], ["Si IV 1403"])
        alone = line_moments(scan, 1402.77)
        assert maps.meta == alone.meta
        for cid in alone.main_components:
            np.testing.assert_array_equal(maps[cid.label][k], alone[cid])
        for cid in alone.world_component_ids:
            np.testing.assert_allclose(maps[cid.label][k], alone[cid], rtol=0, atol=1e-9)
        np.testing.assert_array_equal(maps["Time"][k], scan["Time"][..., 0])
    # a slit-jaw frame gives the stack its scan, and the maps theirs through its pixels, by no link of their own
    sji = image_data(int16_copy(find_irispy_test_file(irispy_test_files, SJI), tmp_path / SJI, [0]))
    collection.append(sji)
    keep_hpc_linked(collection)
    given = [link.get_to_id() for link in collection.links if link.get_from_ids() == [sji.pixel_component_ids[0]]]
    assert given == [stack.id["Scan"]]


def test_a_stacks_saturated_pixels_are_counted_over_its_scans(app, qtbot, monkeypatch, stack_paths):
    monkeypatch.setattr(iris, "LAZY", False)
    [stack] = raster_data(stack_paths, ["Si IV 1403"], stack=True)
    app.data_collection.append(stack)
    cid, (wavelengths, _) = stack.main_components[0], describe.wavelengths(stack)
    low, high = ends(1402.77)
    inside = np.flatnonzero((wavelengths >= low) & (wavelengths <= high))
    values = np.array(stack[cid])
    values[0, :, 10, inside[1]] = values[2, :, 20, inside[1]] = 16182  # at every step of scans 0 and 2
    stack.update_components({cid: values})
    answer(monkeypatch, "1402.77")
    message = f"{stack.label} moments 1402.77: 16 pixels saturated within the velocity range are NaN"
    maps = run(app, qtbot, stack, message)
    assert np.isnan(maps["intensity"][[0, 2], :, [10, 20]]).all()


def test_a_stacks_error_maps_are_each_scans_own(app, qtbot, monkeypatch, stack_paths):
    """
    "Error maps" on a stack, in slabs of 1 step, gives at each scan the error maps of that scan alone, from its own
    exposure times: scan 1's step 3, of 0 s, is NaN there only.
    """
    monkeypatch.setattr(analysis, "SLAB", 3 * 109 * 4)
    zero_exposure(stack_paths[1], 3)
    [stack] = raster_data(stack_paths, ["Si IV 1403"], stack=True)
    app.data_collection.append(stack)
    opened = answer(monkeypatch, "1402.77", errors=True)
    maps = run(app, qtbot, stack)
    assert opened == [OPENED]
    assert np.isnan(maps["intensity error"][1, 3]).all()
    assert not np.isnan(maps["intensity error"][[0, 2], 3]).all()
    for k, path in enumerate(stack_paths):
        [scan] = raster_data([path], ["Si IV 1403"])
        alone = line_moments(scan, 1402.77, errors=True)
        assert [cid.label for cid in maps.main_components] == [cid.label for cid in alone.main_components]
        for cid in alone.main_components:
            np.testing.assert_array_equal(maps[cid.label][k], alone[cid], err_msg=cid.label)


def test_a_profile_range_gives_the_velocity_range_from_a_center_within_it(app, qtbot, monkeypatch, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    profile = app.new_data_viewer(ProfileViewer, data=raster)
    profile.state.x_att = raster.pixel_component_ids[-1]
    profile.toolbar.active_tool = "profile-analysis"  # its Options
    tools = profile.toolbar.tools["profile-analysis"]._profile_tools
    tools.ui.tabs.setCurrentIndex(2)  # Collapse, which shows the range
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1300, 1500  # pixels, not Angstrom: the dialog's
    answer(monkeypatch, "1402.77")
    assert run(app, qtbot, raster).meta["moments_velocity_range"] == (-107, 107)
    profile.state.x_att, profile.state.x_display_unit = raster.world_component_ids[-1], "nm"
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 140.33, 140.22  # dragged leftwards, in nm
    # from the center the dialog starts at, the window's Si IV 1402.77, or, outside it, the dialog's until one within
    # it is typed, to the thousandth of a km / s the dialog shows
    reach = pytest.approx(((1402.2 / 1402.77 - 1) * C, (1403.3 / 1402.77 - 1) * C), abs=5e-4)
    for rest, opens in ((None, ("1402.77", reach)), (1404, ("1404.0", [-107, 107]))):
        raster.meta["rest_wavelength"] = rest
        opened = answer(monkeypatch, "1402.77")
        assert run(app, qtbot, raster).meta["moments_velocity_range"] == reach
        [box] = opened
        assert (box["rest"], [box["from"], box["to"]], box["continuum"], box["errors"]) == (*opens, "", False)
    # one wider than the window is cut to it, as the dialog says, and irispy takes every wavelength of the window
    raster.meta["rest_wavelength"] = None
    shown = []

    def answer_showing():
        """`answer` 1402.77, recording what each dialog shows of the Profile range."""
        answer(monkeypatch, "1402.77")
        exec_ = QtWidgets.QDialog.exec
        monkeypatch.setattr(
            QtWidgets.QDialog,
            "exec",
            lambda dialog: shown.append(dialog.findChild(QtWidgets.QLabel, "drawn").text()) or exec_(dialog),
        )

    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 139, 141
    answer_showing()
    maps = run(app, qtbot, raster)
    wavelengths, _ = describe.wavelengths(raster)
    assert shown == [f"1390.000 to 1410.000 Å, cut to the window: {wavelengths[0]:.3f} to {wavelengths[-1]:.3f} Å"]
    assert_cut(maps, raster, 1402.77, -1e4)
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 141.1, 141.5  # beyond it: the velocities as they were
    answer_showing()
    assert run(app, qtbot, raster).meta["moments_velocity_range"] == (-107, 107)
    assert shown[-1] == "1411.000 to 1415.000 Å, outside the window"
    profile.toolbar.active_tool = "select:xrange"  # which hides the range
    answer(monkeypatch, "1402.77")
    assert run(app, qtbot, raster).meta["moments_velocity_range"] == (-107, 107)


def assert_beyond(raster, center, low, high):
    """
    Assert that ``low`` and ``high``, in km / s from ``center``, lie beyond the first and last wavelengths of ``raster``
    by less than a thousandth of a km / s; a ``low`` of None is not checked.
    """
    wavelengths, _ = describe.wavelengths(raster)
    if low is not None:
        inner, outer = ends(center, low + 1e-3, low)
        assert outer <= wavelengths[0] < inner
    inner, outer = ends(center, high - 1e-3, high)
    assert inner < wavelengths[-1] <= outer


def assert_cut(maps, raster, center, low):
    """
    Assert that ``maps`` of ``raster`` about ``center`` were computed from ``low`` to the window's last wavelength, cut
    to the thousandth of a km / s beyond it, and are those from ``low`` to 10,000 km / s; a ``low`` beyond the first
    wavelength is cut likewise.
    """
    start, stop = maps.meta["moments_velocity_range"]
    assert_beyond(raster, center, start if low < start else None, stop)
    assert start == max(low, start)
    wide = line_moments(raster, center, (low, 1e4))
    for cid in wide.main_components:
        np.testing.assert_array_equal(maps[cid.label], wide[cid], err_msg=cid.label)


def test_the_velocities_stop_at_the_windows_wavelengths_about_the_center(app, qtbot, monkeypatch, scan_path):
    """
    The velocity boxes stop at the window's first and last wavelengths about the center, the one the dialog starts
    at, one whose editing is finished or, on OK, one typed, to the thousandth of a km / s beyond them, a center outside
    the window leaving them as they were; irispy then takes the wavelengths it would from 10,000 km / s.
    """
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    limits = []

    def exec_(dialog):
        field = dialog.findChild(QtWidgets.QLineEdit, "rest")
        boxes = [dialog.findChild(QtWidgets.QDoubleSpinBox, name) for name in ("from", "to")]
        limits.append((boxes[0].minimum(), boxes[1].maximum()))  # about the window's Si IV 1402.77
        for typed in ("1400", "3000"):
            field.setText(typed)  # not as typed
            limits.append((boxes[0].minimum(), boxes[1].maximum()))
            field.editingFinished.emit()
            limits.append((boxes[0].minimum(), boxes[1].maximum()))
        field.setText("1402.77")
        for box, velocity in zip(boxes, (-250, 1000)):
            box.setValue(velocity)
        return helpers.press_ok(dialog)

    monkeypatch.setattr(QtWidgets.QDialog, "exec", exec_)
    assert_cut(run(app, qtbot, raster), raster, 1402.77, -250)  # 1000 km / s cut from 1400 Å's limits on OK
    for center, (low, high) in zip((1402.77, 1400), limits[::2]):
        assert_beyond(raster, center, low, high)
    assert limits[1] == limits[0]
    assert limits[2] == limits[3] == limits[4]  # 3000 Å, outside the window: as they were


def test_refusals_and_errors_show_why(app, qtbot, monkeypatch, scan_path, irispy_test_files):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI))
    plain = Data(label="plain", x=np.zeros((3, 4, 5)))
    collection = app.data_collection
    collection.extend([raster, sji, plain])
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    tree = app._layer_widget
    action = tree._actions[ACTION]
    opened = answer(monkeypatch, "1402.77")
    for data in (sji, plain):
        tree.ui.layerTree.set_selected_layers([data])
        refused(action)
    assert opened == []  # refused before asking
    for center, continuum, velocities in (
        ("3000", "", ()),
        ("Si IV", "", ()),
        ("1402.77", "", (50, -50)),
        ("1402.77", "1401.5", ()),
        ("1402.77", "1401.5-1402,", ()),
        ("1402.77", "1401.5-1402, 1402-1402.5", ()),
        ("1402.77", "1300-1301", ()),
    ):
        answer(monkeypatch, center, velocities, continuum)
        tree.ui.layerTree.set_selected_layers([raster])
        action.trigger()
    titles = ["Could not compute line maps"] * 2 + ["Could not apply the settings"] * 7
    assert [text.split("\n", 1)[0] for text in shown] == titles
    span = f"{raster.label} (1398.63 to 1405.75 Å)"
    assert [text.split("\n", 1)[1] for text in shown] == [
        f"{sji.label} is not an IRIS raster window.",
        "plain is not an IRIS raster window.",
        f"3000 Å is outside {span}.",
        "'Si IV' is not a wavelength in Angstrom, such as 1402.77.",
        "The velocity range, from 50 to -50 km / s, does not increase.",
        "'1401.5' is not a list of continuum windows in Angstrom, such as 1401.5-1402, 1404-1405.",
        "'1401.5-1402,' is not a list of continuum windows in Angstrom, such as 1401.5-1402, 1404-1405.",
        "The continuum window 1402.0-1402.5 Å overlaps the velocity range, -107 to 107 km / s from 1402.77 Å.",
        f"No wavelength of {span} lies within the continuum window 1300.0-1301.0 Å.",
    ]
    assert len(collection) == 3
    # and an error of irispy's, on the thread
    monkeypatch.setattr(irispy.utils.moments, "calculate_moments", Mock(side_effect=RuntimeError("irispy failed")))
    answer(monkeypatch, "1402.77")
    action.trigger()
    qtbot.waitUntil(lambda: len(shown) == 10 and not iris._RUNNING)
    assert shown[-1] == "Could not compute line maps\nirispy failed"
    assert app.statusBar().currentMessage() == ""
    assert len(collection) == 3
    tree.ui.layerTree.set_selected_layers([raster, sji])  # one dataset at a time
    assert not action.isVisible()


def test_a_continuum_window_is_irispys_background(app, qtbot, monkeypatch, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    plain = line_moments(raster, 1402.77)
    cube = dn_per_second_cube(raster, DN_UNIT["FUV"])
    wavelengths, _ = describe.wavelengths(raster)
    low, high = ends(1402.77)
    inside = (wavelengths >= low) & (wavelengths <= high)
    # the second fits no background to 8 pixels missing from 1403.46 Å on but not within the velocity range
    for typed, windows, degree, nan in (
        ("1401.5-1402, 1403.5 - 1404", ((1401.5, 1402.0), (1403.5, 1404.0)), 1, 24),
        (" 1403.5-1404 ", ((1403.5, 1404.0),), 0, 32),
    ):
        answer(monkeypatch, "1402.77", continuum=typed)
        maps = run(app, qtbot, raster)
        assert maps.meta == {
            **plain.meta,
            "moments_continuum": windows,
            "moments_continuum_degree": degree,
        }
        background = subtract_background(cube, windows * u.AA, degree=degree)
        direct = irispy.utils.moments.calculate_moments(
            background, rest_wavelength=1402.77 * u.AA, velocity_range=(-107, 107) * u.km / u.s
        )
        direct.pop("saturated")
        # NaN too where every sample within the velocity range is missing, or no background is fitted
        fill = np.isnan(background.data[..., inside]).all(-1)
        assert fill.sum() == nan
        # a straight line fitted to a constant spectrum leaves 2e-13, not 0, on the slab or the whole window alike:
        # what irispy's roundoff gives such a non-line, a centroid or not, is not compared
        line = (direct["intensity"].data > 1e-9) | fill
        for name, moment in direct.items():
            expected = np.where(fill | moment.mask, np.nan, moment.data)
            if moment.unit.is_equivalent(u.AA):
                expected = moment.unit.to(u.AA, expected)
            compared = Ellipsis if name == "intensity" else line
            np.testing.assert_allclose(maps[name][compared], expected[compared], rtol=1e-9, atol=1e-9)
            assert not np.allclose(maps[name], plain[name], equal_nan=True)
    # a blank one changes nothing
    answer(monkeypatch, "1402.77", continuum=" ")
    maps = run(app, qtbot, raster)
    assert maps.meta == plain.meta
    for cid in plain.main_components:
        np.testing.assert_array_equal(maps[cid.label], plain[cid])


@pytest.mark.parametrize("continuum", ["", "1401.5-1402, 1403.5-1404"])
def test_ticked_error_maps_are_irispys_from_its_readers_uncertainty(app, qtbot, monkeypatch, scan_path, continuum):
    """
    "Error maps", unticked at first, adds each map's error, a slab of steps at a time: irispy's own, of the window read
    with its ``uncertainty=True``, in DN / s, less any background, but NaN where every sample within the velocity range
    is missing.
    """
    monkeypatch.setattr(analysis, "SLAB", 3 * 109 * 4)  # slabs of 1 step: halved with errors
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    opened = answer(monkeypatch, "1402.77", continuum=continuum, errors=True)
    maps = run(app, qtbot, raster)
    assert opened == [OPENED]
    cube = read_raster([scan_path], spectral_windows=["Si IV 1403"], uncertainty=True)["Si IV 1403"][0]
    cube = cube.apply_exposure_time_correction()
    if continuum:
        cube = subtract_background(cube, [(1401.5, 1402.0), (1403.5, 1404.0)] * u.AA, degree=1)
    direct = irispy.utils.moments.calculate_moments(
        cube, rest_wavelength=1402.77 * u.AA, velocity_range=(-107, 107) * u.km / u.s
    )
    direct.pop("saturated")
    fill = np.asarray(missing(raster, *ends(1402.77)))
    assert [cid.label for cid in maps.main_components] == [
        *(label for name in direct for label in (name, f"{name} error")),
        "Time",
    ]
    # which samples a pixel with no line keeps, less a background, is roundoff (see above): not compared
    line = (direct["intensity"].data > 1e-9) | fill
    for name, moment in direct.items():
        assert maps.get_component(f"{name} error").units == maps.get_component(name).units
        expected = np.where(fill | moment.mask, np.nan, moment.uncertainty.array)
        if moment.unit.is_equivalent(u.AA):
            expected = moment.unit.to(u.AA, expected)
        assert np.isfinite(expected[line]).sum() > 600  # of 872
        np.testing.assert_allclose(maps[f"{name} error"][line], expected[line], rtol=1e-6, atol=1e-9, err_msg=name)


def test_nuv_error_maps_take_irispys_nuv_noise(tmp_path, irispy_test_files):
    """3620258102's Mg II k 2796, in DN_IRIS_NUV / s: irispy's NUV gain and read noise, not the FUV's."""
    path = int16_raster_copy(find_irispy_test_file(irispy_test_files, RASTER), tmp_path / RASTER)
    [raster] = raster_data([path], ["Mg II k 2796"])
    maps = line_moments(raster, 2796.35, errors=True)
    assert maps.get_component("intensity error").units == "DN_IRIS_NUV / s"
    cube = read_raster([path], spectral_windows=["Mg II k 2796"], uncertainty=True)["Mg II k 2796"][0]
    cube = cube.apply_exposure_time_correction()
    direct = irispy.utils.moments.calculate_moments(
        cube, rest_wavelength=2796.35 * u.AA, velocity_range=(-107, 107) * u.km / u.s
    )
    direct.pop("saturated")
    fill = np.asarray(missing(raster, *ends(2796.35)))
    for name, moment in direct.items():
        expected = np.where(fill | moment.mask, np.nan, moment.uncertainty.array)
        if moment.unit.is_equivalent(u.AA):
            expected = moment.unit.to(u.AA, expected)
        assert np.isfinite(expected).any()
        np.testing.assert_allclose(maps[f"{name} error"], expected, rtol=1e-6, err_msg=name)


@pytest.mark.parametrize("continuum", [None, [(1401.5, 1402.0), (1403.5, 1404.0)]])
def test_lazy_data_give_the_moments_of_data_in_memory(monkeypatch, scan_path, continuum):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    lazy = line_moments(raster, 1402.77, continuum=continuum)
    monkeypatch.setattr(analysis, "SLAB", 3 * 109 * 4)  # steps 0-2, 3-5 and 6-7, or one at a time on the crop of both
    monkeypatch.setattr(iris, "LAZY", False)
    [eager] = raster_data([scan_path], ["Si IV 1403"])
    assert type(eager) is Data
    slabs = line_moments(eager, 1402.77, continuum=continuum)
    # bit for bit, but on macOS, where irispy's fit of the continuum ends in other digits with the slab's size: to 1e-12
    # there, the velocity to as much of the wavelength it is the difference of
    rtol = 1e-12 if sys.platform == "darwin" else 0
    for cid in lazy.main_components[:-1]:  # all but Time
        atol = rtol * constants.c.to_value(u.km / u.s) if cid.label == "velocity" else 0
        np.testing.assert_allclose(slabs[cid.label], lazy[cid], rtol=rtol, atol=atol)


def test_the_dn_per_second_of_a_window_that_has_it(scan_path):
    """The maps of the window's DN / s are those of its DN over each step's exposure time, NaN at a step of 0 s."""
    [raster] = raster_data([zero_exposure(scan_path, 3)], ["Si IV 1403"])
    maps = line_moments(raster, center=1402.77)
    seconds = raster["Exposure time"][:, :1, 0]
    raster.remove_component(raster.id[f"{raster.main_components[0].label} DN / s"])
    dn = line_moments(raster, 1402.77)
    assert maps.get_component("intensity").units == "DN_IRIS_FUV / s"
    assert dn.get_component("intensity").units == "DN_IRIS_FUV"
    assert seconds[3] == 0
    assert (np.delete(seconds, 3, 0) > 0).all()
    assert not np.isnan(dn["intensity"][3]).all()
    for cid in maps.main_components[:-1]:  # all but Time
        assert np.isnan(maps[cid][3]).all()
        expected = dn[cid.label] / (seconds if cid.label == "intensity" else 1)
        np.testing.assert_allclose(np.delete(maps[cid], 3, 0), np.delete(expected, 3, 0), rtol=1e-6, atol=1e-5)


def test_minus_infinity_is_missing(monkeypatch, scan_path):
    """A sample at -Inf, which only data stored as floating point can hold, is missing, as NaN is."""
    monkeypatch.setattr(iris, "LAZY", False)
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    cid, (wavelengths, _) = raster.main_components[0], describe.wavelengths(raster)
    low, high = ends(1402.77)
    inside = np.flatnonzero((wavelengths >= low) & (wavelengths <= high))
    assert np.isfinite(line_moments(raster, 1402.77)["intensity"][2:4, 10]).all()
    values = np.array(raster[cid])
    values[2, 10, inside[1]] = -np.inf
    values[3, 10, inside] = -np.inf
    raster.update_components({cid: values})
    maps = line_moments(raster, 1402.77)
    values[np.isneginf(values)] = np.nan
    raster.update_components({cid: values})
    missing = line_moments(raster, 1402.77)
    for cid in maps.main_components[:-1]:  # all but Time
        assert np.isnan(maps[cid][3, 10])
        assert np.isfinite(maps[cid][2, 10])
        np.testing.assert_array_equal(maps[cid], missing[cid.label])


@pytest.mark.parametrize("continuum", ["", "1401.5-1402, 1403.5-1404"])
def test_saturated_pixels_within_the_velocity_range_are_nan_and_counted(app, qtbot, monkeypatch, scan_path, continuum):
    """
    A pixel with a sample at the Level 2 ceiling, raw 32760, which the loader reads as 16182 DN and masks, within
    the velocity range is NaN in every map, any background subtracted, and the status bar says how many; one outside
    it, here in a continuum window, is not.
    """
    monkeypatch.setattr(analysis, "SLAB", 3 * 109 * 4)  # slabs of 3 steps, or of 1 with a continuum
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    cid, (wavelengths, _) = raster.main_components[0], describe.wavelengths(raster)
    low, high = ends(1402.77)
    inside = np.flatnonzero((wavelengths >= low) & (wavelengths <= high))
    outside = np.flatnonzero((wavelengths >= 1403.5) & (wavelengths <= 1404))
    assert not missing(raster, low, high)[:, [10, 20]].any()
    with fits.open(scan_path, mode="update", do_not_scale_image_data=True) as hdulist:  # Si IV 1403's raw int16
        hdulist[5].data[:, 10, inside[1]] = 32760
        hdulist[5].data[:, 20, outside] = 32760
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    saturated = (slice(None), 10, inside[1])
    assert (raster[cid.label, saturated] == 16182).all()
    assert raster[f"{cid.label} mask", saturated].all()
    answer(monkeypatch, "1402.77", continuum=continuum)
    message = f"{raster.label} moments 1402.77: 8 pixels saturated within the velocity range are NaN"
    maps = run(app, qtbot, raster, message)
    assert maps.meta["moments_saturated"] == 8
    for cid in maps.main_components[:-1]:  # all but Time
        assert np.isnan(maps[cid][:, 10]).all()
    assert np.isfinite(maps["intensity"][:, 20]).all()


def dn_per_second_cube(raster, unit):
    """
    The whole of ``raster``'s DN / s in ``unit`` / s for irispy, in float64 as it takes them, its mask their NaN and
    their saturated samples, at 16182 DN, which ``meta['saturated']`` marks too, as irispy's reader marks them.
    """
    dn = np.asarray(raster[raster.main_components[0]], dtype=float)
    window, saturated = iris.per_second(dn, raster["Exposure time"]), dn >= 16182
    mask = np.isnan(window) | saturated
    return SpectrogramCube(window, raster.coords._wcs, unit=unit / u.s, mask=mask, meta={"saturated": saturated})


def assert_irispys(maps, raster, center, velocities, unit):
    """
    ``maps`` are irispy's own on ``raster``'s DN / s in ``unit`` / s, but NaN where every sample within ``velocities``
    is missing.
    """
    cube = dn_per_second_cube(raster, unit)
    direct = irispy.utils.moments.calculate_moments(
        cube, rest_wavelength=center * u.AA, velocity_range=velocities * u.km / u.s
    )
    direct.pop("saturated")
    fill = missing(raster, *ends(center, *velocities))
    assert [cid.label for cid in maps.main_components] == [*direct, "Time"]
    for name, moment in direct.items():
        expected = np.where(fill | moment.mask, np.nan, moment.data)
        if moment.unit.is_equivalent(u.AA):
            expected = moment.unit.to(u.AA, expected)
        np.testing.assert_allclose(maps[name], expected, rtol=1e-9, atol=1e-9)


@pytest.mark.remote_data
def test_a_full_mg_ii_k_window_gives_irispys_maps(irispy_data):
    """3400109360's Mg II k, at full resolution, read lazily and its steps negative, gives irispy's maps."""
    [path] = irispy_data("iris_l2_20250328_225628_3400109360_cutout_raster.tar.gz")
    [raster] = raster_data([path], ["Mg II k 2796"])
    maps = line_moments(raster, 2796.352)
    assert maps.get_component("intensity").units == "DN_IRIS_NUV / s"
    assert missing(raster, *ends(2796.352)).sum() == 1600  # the slit's last 25 pixels, at every step
    assert_irispys(maps, raster, 2796.352, (-107, 107), DN_UNIT["NUV"])


# wavelengths with no valid sample give NaN, in numpy's mean and glue's Profile. A catch_warnings block swaps the
# process's one list of filters, which glue-qt's profile thread, leaving its own block, can swap back mid-block
@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
@pytest.mark.parametrize("which", ["window", "stack", pytest.param("4000005156", marks=pytest.mark.remote_data)])
def test_a_pixel_profile_less_the_mean_spectrum_is_its_spectrum_less_numpys_nanmean(
    app, qtbot, monkeypatch, request, which
):
    """
    On a raster window or a stack of 3860258481's three scans, both lazy, or 4000005156's full Si IV 1403, three steps
    a slab: a Pixel subset's Profile of ``<label> minus mean spectrum`` is the pixel's spectrum in DN / s less numpy's
    nanmean over every step, slit pixel and scan, within 1e-6, saturated samples, 16182 DN, left out as missing ones,
    and counted in the status bar, so that a longer exposure is not brighter; the mean is computed on glue-qt's worker,
    as in glue's terminal.
    """
    if which == "window":
        path = request.getfixturevalue("scan_path")
        with fits.open(path, mode="update", do_not_scale_image_data=True) as hdulist:
            hdulist[5].data[0, :2, 4] = 32760  # Si IV 1403's raw int16 at the Level 2 ceiling, 16182 DN
            exposure = hdulist[-2].header["EXPTIMEF"]
            hdulist[-2].data[0, exposure] *= 4
        [data] = raster_data([path], ["Si IV 1403"])
    elif which == "stack":
        [data] = raster_data(request.getfixturevalue("stack_paths"), ["Si IV 1403"], stack=True)
    else:
        name = "iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz"
        [data] = raster_data([request.getfixturevalue("irispy_data")(name)])
    monkeypatch.setattr(analysis, "SLAB", 3 * data.shape[-2] * data.shape[-1])
    cid = data.main_components[0]
    saturated, seconds = data[cid] >= 16182, np.asarray(data["Exposure time"], dtype=np.float32)
    assert saturated.any() == (which == "window")
    rates = np.asarray(data[cid], dtype=float) / np.where(seconds > 0, seconds, np.nan)
    nanmean = np.nanmean(np.where(saturated, np.nan, rates), axis=tuple(range(data.ndim - 1)))
    collection, tree = app.data_collection, app._layer_widget
    collection.append(data)
    tree.ui.layerTree.set_selected_layers([data])
    tree._actions[MEAN].trigger()
    assert iris._RUNNING  # on glue-qt's worker
    assert app.statusBar().currentMessage() == f"Computing the mean spectrum of {data.label}…"
    qtbot.waitUntil(lambda: not iris._RUNNING, timeout=60_000)
    said = f"pick '{cid.label} minus mean spectrum' as a layer's attribute to see it"  # no viewer shows it by itself
    said = "2 saturated samples are left out of the mean spectrum" if which == "window" else said
    assert app.statusBar().currentMessage() == f"{data.label}: {said}"
    mean, difference = data.id[f"{cid.label} mean spectrum"], data.id[f"{cid.label} minus mean spectrum"]
    assert [data.get_component(c).units for c in (mean, difference)] == ["DN / s"] * 2
    assert not any(data.get_component(mean).data.strides[:-1])  # one spectrum held
    # a Pixel click on the map of the scan shown, and the Profile of its subset
    image = app.new_data_viewer(ImageViewer, data=data)
    image.state.x_att, image.state.y_att = data.pixel_component_ids[-3], data.pixel_component_ids[-2]
    index = (data.shape[0] - 1,) * (data.ndim - 3) + (data.shape[-3] // 2, data.shape[-2] // 2)
    image.state.slices = (*index[:-2], *image.state.slices[data.ndim - 3 :])
    select_point(image, *index[-2:])
    point = collection.subset_groups[-1]
    assert [s.start for s in point.subset_state.slices[:-1]] == list(index)
    profile = app.new_data_viewer(ProfileViewer, data=data)
    profile.state.x_att, profile.state.function = data.world_component_ids[-1], "mean"
    [layer] = [layer for layer in profile.state.layers if layer.layer is point.subsets[0]]
    layer.attribute = difference
    _, values = layer.profile
    spectrum = rates[index]
    assert np.isnan(spectrum).any()  # missing samples stay missing
    np.testing.assert_allclose(values, spectrum - nanmean, rtol=1e-6, atol=1e-6)  # DN / s are float32


def test_subtracting_the_mean_spectrum_refuses_other_data_and_a_second_run(
    app, qtbot, monkeypatch, scan_path, irispy_test_files
):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI))
    plain = Data(label="plain", x=np.zeros((3, 4, 5)))
    app.data_collection.extend([raster, sji, plain])
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    tree = app._layer_widget
    for data in (sji, plain):
        tree.ui.layerTree.set_selected_layers([data])
        refused(tree._actions[MEAN])
    tree.ui.layerTree.set_selected_layers([raster])
    tree._actions[MEAN].trigger()
    refused(tree._actions[MEAN])  # while the first computes: hidden at once, the row still selected
    qtbot.waitUntil(lambda: not iris._RUNNING)
    refused(tree._actions[MEAN])  # subtracted already
    assert shown == [
        f"Could not subtract the mean spectrum\n{sji.label} is not an IRIS raster window.",
        "Could not subtract the mean spectrum\nplain is not an IRIS raster window.",
        f"Could not subtract the mean spectrum\nThe mean spectrum of {raster.label} is being computed.",
        f"Could not subtract the mean spectrum\n{raster.label} has its mean spectrum subtracted already.",
    ]
    label = raster.main_components[0].label
    assert [cid.label for cid in raster.components if "mean" in cid.label] == [
        f"{label} mean spectrum",
        f"{label} minus mean spectrum",
    ]
    # an error on the thread is shown, and adds nothing
    monkeypatch.setattr(moments, "_mean_spectrum", Mock(side_effect=MemoryError("too large")))
    tree.ui.layerTree.set_selected_layers([plain])
    [other] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(other)
    tree.ui.layerTree.set_selected_layers([other])
    tree._actions[MEAN].trigger()
    qtbot.waitUntil(lambda: len(shown) == 5 and tree._actions[MEAN].isVisible())  # offered again, the thread gone
    assert shown[-1] == "Could not subtract the mean spectrum\ntoo large"
    assert app.statusBar().currentMessage() == ""
    assert not [cid for cid in other.components if "mean" in cid.label]


def export(monkeypatch, path, data, exporter=EXPORT):
    """Export ``data`` to ``path`` as glue-qt's export dialog does, with the ``exporter`` picked."""
    monkeypatch.setattr(dialog.compat, "getsavefilename", lambda **_: (str(path), f"{exporter} (*.fits *.fit)"))
    dialog.export_data(data)


def test_moment_and_sliced_maps_export_with_their_coordinates_and_time(qtbot, monkeypatch, tmp_path, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    raster.coords.pointing_offset = (2.5, -3.25)  # 'IRIS: shift pointing…'
    maps = line_moments(raster, 1402.77)
    sliced = Data(
        label="sliced",  # a raster window at a wavelength, with each step's time
        coords=_GlueWCS(SlicedLowLevelWCS(raster.coords._wcs, (slice(None), slice(None), 20))),
        values=raster[raster.main_components[0]][..., 20],
        Time=raster["Time"][..., 20],
    )
    sliced.coords.pointing_offset = raster.coords.pointing_offset
    maps.meta["ratio_table"] = "été/" + "1.5e-05 " * 20  # no ASCII, and longer than a card
    for data in (maps, sliced):
        export(monkeypatch, tmp_path / f"{data.label}.fits", data)
        with fits.open(tmp_path / f"{data.label}.fits") as hdus:
            # every pixel's longitude and latitude, as glue gives them
            y, x = np.indices(data.shape)
            world = dict(zip(data.coords.world_axis_physical_types, data.coords.pixel_to_world_values(x, y)))
            for hdu in (hdus["TIME"], hdus[0]):
                with warnings.catch_warnings(action="ignore", category=FITSFixedWarning):  # MJDREF from TIME's DATEREF
                    wcs = WCS(hdu.header, fobj=hdus)
                lon, lat = np.multiply(wcs.pixel_to_world_values(x, y), 3600)
                np.testing.assert_allclose((lon + 648000) % 1296000 - 648000, world[_HPC[0]], rtol=0, atol=1e-9)
                np.testing.assert_allclose(lat, world[_HPC[1]], rtol=0, atol=1e-9)
            got, want = wcs.pixel_to_world(0, 0).frame, HighLevelWCSWrapper(data.coords).pixel_to_world(0, 0).frame
            assert got.obstime == want.obstime
            assert want.observer.separation_3d(got.observer) < 1 * u.m
            for cid in data.main_components:
                if cid.label != "Time":
                    np.testing.assert_array_equal(hdus[cid.label].data, data[cid])
                    assert hdus[cid.label].header["BUNIT"] == data.get_component(cid).units
            time = hdus["TIME"]
            times = np.datetime64(time.header["DATEREF"]) + np.round(time.data * 1e9).astype("timedelta64[ns]")
            np.testing.assert_array_equal(times, raster["Time"][..., 20])
            if data is maps:
                keys = ("OBSID", "STARTOBS")
                for header in (hdus["VELOCITY"].header, time.header):
                    assert [header[key] for key in keys] == [str(raster.meta[key]) for key in keys]
                    assert " ".join(header["HISTORY"]).split(" ") == [
                        *["moments_center", "=", "1402.77"],
                        *["moments_velocity_range", "=", "(-107.0,", "107.0)"],
                        *["ratio_table", "=", "\\xe9t\\xe9/1.5e-05", *["1.5e-05"] * 19],
                    ]
            else:
                assert "HISTORY" not in hdus[0].header


def test_a_stacks_maps_export_by_glues_type_with_their_times_and_settings(qtbot, monkeypatch, tmp_path, stack_paths):
    [stack] = raster_data(stack_paths, ["Si IV 1403"], stack=True)
    maps = line_moments(stack, 1402.77)
    path, exporter = tmp_path / "exported.fits", "FITS (1 component/HDU)"
    export(monkeypatch, path, maps, exporter)
    with fits.open(path) as hdus:
        assert [hdu.name for hdu in hdus] == [cid.label.upper() for cid in maps.main_components]
        times = np.datetime64(hdus["TIME"].header["DATEREF"]) + np.round(hdus["TIME"].data * 1e9).astype("timedelta64[ns]")
        np.testing.assert_array_equal(times, stack["Time"][..., 0])
        for hdu in hdus:
            assert hdu.header["OBSID"] == stack.meta["OBSID"]
            assert "moments_center = 1402.77" in hdu.header["HISTORY"]
    # other data as glue writes them
    other = Data(label="other", x=np.zeros((2, 2)), Time=np.full((2, 2), np.datetime64("2014-03-29", "ns")))
    other.meta.update(OBSID="1", fit_method="least squares")
    export(monkeypatch, path, other, exporter)
    with fits.open(path) as hdus:
        assert [hdu.name for hdu in hdus] == ["X"]
        assert not {"OBSID", "HISTORY"} & set(hdus[0].header)


def test_exporting_other_data_than_a_map_shows_why(qtbot, monkeypatch, tmp_path, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    # an image cut from irispy's cube is on them, with its steps' time besides, and was said not to be
    [cut] = parse_data(read_raster([scan_path], spectral_windows=["Si IV 1403"])["Si IV 1403"][0, :, :, 5], "cut")
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    for data in (
        raster,
        Data(label="plain", x=np.zeros((3, 4))),
        Data(label="image", coords=WCS(naxis=2), x=np.zeros((3, 4))),  # glue's FITS loader, no CTYPE
        cut,
    ):
        export(monkeypatch, tmp_path / "refused.fits", data)
    assert shown == [
        f"Could not export the data\n{label} is not a 2-D map on helioprojective coordinates alone; an image cut from a "
        "cube can have a time or wavelength too. glue's 'FITS (1 component/HDU)' exports it without them."
        for label in (raster.label, "plain", "image", "cut")
    ]
    assert not (tmp_path / "refused.fits").exists()


def window(low, high, name, twave=None):
    """A spectral window from ``low`` to ``high`` Angstrom, named ``name``, its TWAVE ``twave`` or mid-window."""
    wcs = WCS(naxis=1)
    wcs.wcs.ctype, wcs.wcs.cunit, wcs.wcs.crpix = ["WAVE"], ["Angstrom"], [1]
    wcs.wcs.crval, wcs.wcs.cdelt = [low], [(high - low) / 10]
    data = Data(label=str(name), x=np.zeros(11), coords=wcs)
    data.meta.update(NWIN=1, TDESC1=name, TWAVE1=(low + high) / 2 if twave is None else twave)
    return data


def test_the_rest_wavelength_of_a_window():
    """The one main line within it, else of several the one of its ion nearest its name's wavelength; never TWAVE."""
    assert rest_wavelength(window(1398, 1406, "Si IV 1403", twave=1402.8)) == 1402.77
    assert rest_wavelength(window(1402, 1403, None)) == 1402.77  # one line needs no name
    assert rest_wavelength(window(2790, 2810, "Mg II k 2796", twave=2796.2)) == 2796.352  # k, h and the triplet
    assert rest_wavelength(window(2790, 2810, "Mg II h 2803")) == 2803.53
    assert rest_wavelength(window(1332, 1358, "C II 1336")) == 1335.7079  # C II's three and the lines beside them
    assert rest_wavelength(window(1352, 1358, "O I 1356")) == 1355.59767  # its own ion, where C I 1355.85 is nearer
    for several in ("Mg II k", "Mg II 2800", None):  # a name without a wavelength, 1 Å from no Mg II line, no name
        assert rest_wavelength(window(2790, 2810, several)) is None
    assert rest_wavelength(window(2831, 2834, "2832", twave=2832.7)) is None  # no line: not its TWAVE
    assert rest_wavelength(Data(label="plain", x=np.zeros(3))) is None
    # meta['rest_wavelength'] first
    for data in (window(2790, 2810, "Mg II k 2796"), window(2831, 2834, "2832"), Data(x=np.zeros(3))):
        data.meta["rest_wavelength"] = 2796.2
        assert rest_wavelength(data) == 2796.2


def test_the_dialog_starts_at_the_rest_wavelength(app, monkeypatch, irispy_test_files):
    """The dialog starts at the window's rest wavelength, its tooltip saying where it is from, else blank."""
    windows = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["Mg II k 2796", "2832"])
    [none, mg] = sorted(windows, key=lambda data: data.label)  # 2832 first
    app.data_collection.extend([mg, none])
    opened = []

    def exec_(dialog):
        field = dialog.findChild(QtWidgets.QLineEdit, "rest")
        opened.append((field.text(), field.toolTip()))
        return QtWidgets.QDialog.Rejected

    monkeypatch.setattr(QtWidgets.QDialog, "exec", exec_)
    tree = app._layer_widget

    def opens(data):
        tree.ui.layerTree.set_selected_layers([data])
        tree._actions[ACTION].trigger()
        return opened.pop()

    assert opens(mg) == ("2796.352", "Mg II k, of the main IRIS lines")  # not the TWAVE, 2796.2
    assert opens(none) == ("", "")
    mg.meta["rest_wavelength"] = 2796.2
    assert opens(mg) == ("2796.2", f"{mg.label}'s, set with 'Set rest wavelength…'")


def test_set_rest_wavelength(app, monkeypatch, irispy_test_files):
    """
    'Set rest wavelength…' lists the main lines within the window, takes one or a typed wavelength, or a blank.
    """
    [mg] = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["Mg II k 2796"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI))
    app.data_collection.extend([mg, sji])
    opened, shown = [], []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    tree = app._layer_widget
    action = tree._actions["Set rest wavelength…"]

    def pick(text, ok=True):
        monkeypatch.setattr(QtWidgets.QInputDialog, "getItem", lambda *args: opened.append(args[3:5]) or (text, ok))
        action.trigger()
        return rest_wavelength(mg), mg.meta.get("rest_wavelength")

    tree.ui.layerTree.set_selected_layers([mg])
    lines = [
        "Mg II 2791.599",
        "Mg II k 2796.352",
        "Mg II 2798.754",
        "Mg II 2798.823",
        "Ni I 2799.47",
        "Mg II h 2803.53",
    ]
    assert pick("Mg II h 2803.53") == (2803.53, 2803.53)
    assert pick(" 2796.2 ") == (2796.2, 2796.2)
    assert pick("2800", ok=False) == (2796.2, 2796.2)  # Cancel
    for text in ("k", "0", "nan", "2810"):  # not one within the window
        assert pick(text) == (2796.2, 2796.2)
    assert pick(" ") == (2796.352, None)  # back to the main line
    assert opened == [(lines, 1), (lines, 5), *[(["2796.2", *lines], 0)] * 6]
    tree.ui.layerTree.set_selected_layers([sji])
    refused(action)
    assert shown == [
        "Could not set the rest wavelength\n'k' is not a wavelength in Angstrom, such as 1402.77.",
        *(
            f"Could not set the rest wavelength\n{text} Å is outside {mg.label} (2790.49 to 2806.27 Å)."
            for text in ("0", "nan", "2810")
        ),
        f"Could not set the rest wavelength\n{sji.label} has no wavelength axis.",
    ]
