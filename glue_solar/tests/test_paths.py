"""Paths drawn on an image, their diagrams and the speeds read on them (`glue_solar.paths`)."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from glue.config import colormaps
from glue.core import Data
from glue.core.data_derived import IndexedData
from glue.core.link_helpers import LinkSame
from glue.core.roi import RectangularROI
from glue.core.subset import RoiSubsetState
from glue.plugins.tools.path_slicer.path_sliced_data_links import PathRelativeLink
from glue_qt.app.application import GlueApplication
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.table import TableViewer
from matplotlib.backend_bases import KeyEvent, MouseButton
from qtpy.QtWidgets import QCheckBox, QDialog, QFileDialog

import astropy.units as u
from astropy.table import QTable
from astropy.wcs import WCS

from sunpy.coordinates import get_earth

from glue_solar import describe
from glue_solar.conftest import find_irispy_test_file
from glue_solar.linking import link_hpc
from glue_solar.paths import PathData, _open_diagram, reuse_path
from glue_solar.sources.loaders.iris import image_data, raster_data
from glue_solar.sources.sst import sst_data
from glue_solar.tests.helpers import mouse, raster_point_on_sji, restore
from glue_solar.tests.test_plugin import SIT_AND_STARE
from glue_solar.tests.test_quicklook import drifting_stack
from glue_solar.tests.test_sst import write_sst_cube
from glue_solar.tools import sky_length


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
