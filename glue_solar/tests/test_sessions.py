"""
Sessions keep the coordinates and colormaps of every kind of dataset glue-solar makes from IRIS data, on irispy's test
files, the links `link_hpc` gives, the colormap of a sunpy map and the components analyses broadcast, as given; a
quicklook opens again from its recipe with its point, time master, panels off and second map; sessions refer to the
files IRIS data are read from, each raster file read once for each copy of its windows, so a quicklook's stays small,
and two quicklooks restore twice alike; glue-solar keeps the last one as glue quits, which its menu entry restores.
"""

import gc
import json
import os
import shutil
import threading
import weakref
from contextlib import nullcontext

import dask.array as da
import glue.config
import glue_qt.viewers.common.tools
import numpy as np
import pytest
from glue.core import Data, DataCollection, Subset
from glue.core.data_factories import load_data
from glue.core.link_helpers import LinkCollection
from glue.core.roi import RectangularROI, XRangeROI
from glue.core.state import GlueSerializer, GlueUnSerializer
from glue.core.subset import roi_to_subset_state
from glue.utils import unbroadcast
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue.viewers.image.state import AggregateSlice
from glue.viewers.profile.state import ProfileViewerState
from glue_qt.app.application import GlueApplication
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from matplotlib import colormaps
from qtpy import compat
from qtpy.QtCore import QEvent, QObject, Qt
from qtpy.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox

import astropy.units as u
from astropy.io import fits
from astropy.wcs import WCS

import sunpy.data.test
from sunpy.visualization.colormaps import cmlist

import glue_solar
from glue_solar import describe, glue_patches
from glue_solar.conftest import MD5, OBS_A, SCAN, find_irispy_test_file
from glue_solar.linking import link_hpc
from glue_solar.paths import PathData
from glue_solar.quicklook import MARK, _off, _PointWindow, _viewers, coordinator, quicklook, shared_toolbar
from glue_solar.regrid import north_up, rebin, regrid_on_time
from glue_solar.sources import analysis
from glue_solar.sources.analysis import RUNNING
from glue_solar.sources.browser import _RUNNING, QtIRISImporter
from glue_solar.sources.bursts import si_iv_bursts, sji_bursts
from glue_solar.sources.calibration import radiometric_calibration, remove_dust
from glue_solar.sources.iris import browse_iris, link_iris
from glue_solar.sources.loaders.iris import _RESTORING, image_data, raster_data, raster_windows_data
from glue_solar.sources.loaders.lazy import LazyData
from glue_solar.sources.maps import read_sunpy_map
from glue_solar.sources.moments import line_moments, subtract_mean_spectrum
from glue_solar.tests.helpers import (
    angles,
    linked_data,
    load_selected,
    mouse,
    other_drive,
    restore,
    scanned,
    select_point,
    shift,
)
from glue_solar.tests.test_bursts import SI_IV
from glue_solar.tests.test_cube_quicklook import spectral_cube
from glue_solar.tests.test_importer import _row, counted_reads
from glue_solar.tests.test_quicklook import (
    POINT_CURVES,
    SNS,
    THREE,
    check_outline,
    cube_on,
    draw_region,
    drifting_stack,
    entries,
    lead,
    marks,
    menu_action,
    panels_list,
    past,
    readout,
    refusals,
    repointed,
    sit_and_stare,
    slide,
    slit_jaw,
    switch,
    tick,
    time_series,
    viewer_rows,
    whole_profiles,
    with_windows,
)
from glue_solar.tools import _pointing

SJI = "iris_l2_20210905_001833_3620258102_SJI_1330_t000.fits"


@pytest.fixture
def app(app, monkeypatch):
    """The conftest's application, whose errors fail the test rather than open glue's modal dialog."""
    monkeypatch.setattr(app, "report_error", lambda message, detail: pytest.fail(detail))
    return app


def twice(obj):
    """Yields ``obj`` saved in a session by glue and restored, then that restore saved and restored again."""
    for _ in range(2):
        obj = GlueUnSerializer.loads(GlueSerializer(obj).dumps()).object("__main__")
        yield obj


def assert_same_coordinates(coords, data, stride=1):
    """``coords`` give those of ``data`` at and between its pixels and back (every ``stride``-th), within 1e-9, and keep its offset."""
    grid = np.meshgrid(*[np.arange(n) for n in data.shape[::-1]], indexing="ij")
    for fraction in (0, 0.37):
        pixels = [axis + fraction for axis in grid]
        for got, expected in zip(coords.pixel_to_world_values(*pixels), data.coords.pixel_to_world_values(*pixels)):
            np.testing.assert_allclose(got, expected, rtol=0, atol=1e-9)
    world = data.coords.pixel_to_world_values(*[axis[(slice(None, None, stride),) * axis.ndim] for axis in grid])
    for got, expected in zip(coords.world_to_pixel_values(*world), data.coords.world_to_pixel_values(*world)):
        np.testing.assert_allclose(got, expected, rtol=0, atol=1e-9)
    assert coords.world_axis_names == data.coords.world_axis_names
    assert coords.world_axis_units == data.coords.world_axis_units
    assert (coords.pointing_offset, coords.follows) == (data.coords.pointing_offset, data.coords.follows)


def test_the_coordinates_of_each_kind_of_dataset_round_trip_twice(irispy_test_files):
    scans = sorted(path for path in irispy_test_files if "3860258481_raster" in path.name)
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI))  # a gWCS
    raster = raster_data(scans[:1], ["C II 1336"])[0]
    raster.coords.pointing_offset = (1.5, -2.25)
    stack = raster_data(scans, ["C II 1336"], stack=True)[0]
    datasets = [
        sji,
        raster,
        stack,
        line_moments(raster, 1335.71),
        regrid_on_time(sji),
        north_up(sji),
        rebin(stack, (1, 2, 3, 1)),
    ]
    # the coordinates and styles alone
    for restored in twice([[data.coords, data.style] for data in datasets]):
        for (coords, style), data in zip(restored, datasets, strict=True):
            assert_same_coordinates(coords, data)
            assert style.color == data.style.color
            assert getattr(style.preferred_cmap, "name", None) == getattr(data.style.preferred_cmap, "name", None)
    assert sji.style.preferred_cmap.name == "irissji1330"


def test_a_session_restores_a_moments_map_on_its_raster_steps(irispy_test_files):
    raster = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["C II 1336"])[0]
    raster.coords.pointing_offset = (1.5, -2.25)
    maps = line_moments(raster, 1335.71)
    for (restored,) in twice(DataCollection([maps])):
        assert_same_coordinates(restored.coords, maps)
        for cid, expected in zip(restored.world_component_ids, maps.world_component_ids, strict=True):
            assert cid.label == expected.label
            np.testing.assert_allclose(restored[cid], maps[expected], rtol=0, atol=1e-9)


@pytest.mark.parametrize(
    "make",
    [
        lambda sji, raster: raster,
        lambda sji, raster: (subtract_mean_spectrum(raster), raster)[1],
        lambda sji, raster: rebin(raster, (1, 1, 2)),
        lambda sji, raster: north_up(sji),
        lambda sji, raster: remove_dust(sji),
        lambda sji, raster: regrid_on_time(sji),
        lambda sji, raster: sji_bursts(sji)[0],
    ],
    ids=["loaded", "mean spectrum", "rebin", "north up", "dust removed", "regridded", "bursts"],
)
def test_the_components_an_analysis_broadcasts_save_as_given_and_restore(sns, make):
    """
    A mean spectrum, ``Time``, ``Exposure time`` and ``empty``, broadcast over a dataset as loaded or by an analysis,
    save their values before the broadcast in a session including data, as glue does not (3 GB for the mean spectrum of
    a full Mg II window), and restore broadcast, equal.
    """
    data = make(*sns)
    broadcast = [cid for cid in data.main_components if 0 in data.get_component(cid).data.strides]
    assert "Time" in [cid.label for cid in broadcast]
    for cid in broadcast:
        component = data.get_component(cid)
        size = len(GlueSerializer(component, include_data=True).dumps())
        assert size < 1000 + 2 * unbroadcast(component.data).nbytes, cid.label
    for (restored,) in twice(DataCollection([data])):
        for cid in data.main_components:
            np.testing.assert_array_equal(restored[cid.label], data[cid], err_msg=cid.label)
        assert all(0 in restored.get_component(cid.label).data.strides for cid in broadcast)


def test_a_session_keeps_data_following_the_dataset_they_are_made_from(qtbot, monkeypatch, irispy_test_files):
    collection = DataCollection(raster_data([find_irispy_test_file(irispy_test_files, SI_IV)]))
    shift(monkeypatch, collection[0], collection, (1.5, -2.25))
    rebinned = rebin(collection[0], (2, 2, 1))
    collection.extend([line_moments(collection[0], 1402.77), rebinned, line_moments(rebinned, 1402.77)])
    collection.extend(si_iv_bursts(collection[0], 80))
    for restored in twice(collection):  # the raster read from its file again, the others restored
        raster, _, rebinned, _, bursts, table = restored
        assert [data.uuid for data in restored] == [data.uuid for data in collection]
        follows = [(raster.uuid,), (raster.uuid,), (rebinned.uuid, raster.uuid), (raster.uuid,)]
        assert [data.coords.follows for data in restored[1:5]] == follows
        offset, before = raster.coords.pointing_offset, [angles(data) for data in restored[1:5]]
        assert [data.coords.pointing_offset for data in restored[1:5]] == [offset] * 4
        # the burst events table's in its metadata
        assert table.meta["pointing_offset"] == list(offset)
        assert table.meta["pointing_follows"] == [bursts.uuid, raster.uuid]
        events = [table[f"coordinate.{axis}"] for axis in ("Tx", "Ty")]
        assert events[0].size
        # and a shift there moves them all, the map, the rebinned copy and its map, the bursts and their events, by
        # the same offset
        shift(monkeypatch, raster, restored, (offset[0] + 1, offset[1] - 0.5))
        for data, angle in zip(restored[1:5], before):
            np.testing.assert_allclose(angles(data), angle + [[1], [-0.5]], rtol=0, atol=1e-9, err_msg=data.label)
        for axis, values, delta in zip(("Tx", "Ty"), events, (1, -0.5)):
            np.testing.assert_allclose(table[f"coordinate.{axis}"], values + delta, rtol=0, atol=1e-9)


def test_a_session_restores_the_links_link_hpc_gives_a_stack_and_a_map(tmp_path, irispy_test_files):
    sji = image_data(find_irispy_test_file(irispy_test_files, SNS.format("SJI_1400_t000")))
    times = sji[sji.id["Time"]].copy()
    times[3] = np.datetime64("NaT", "ns")  # a frame without a time, as in the gaps regrid_on_time leaves
    sji.update_components({sji.id["Time"]: times})
    stack, _ = drifting_stack(tmp_path, irispy_test_files)
    aia = read_sunpy_map(sunpy.data.test.get_test_filepath("aia_171_level1.fits"))  # linked with its units
    collection = DataCollection([sji, stack, aia])
    collection.add_link(link_hpc(collection, others=[aia]))
    scans = sji[stack.id["Scan"]]
    assert set(np.unique(np.delete(scans, 3, axis=0))) == {0, 1}
    assert np.isnan(scans[3]).all()
    for restored in twice(collection):
        np.testing.assert_array_equal(restored[0][restored[1].id["Scan"]], scans)
        assert link_hpc(restored, others=restored) == []


def test_a_session_restores_the_metadata_of_a_raster_and_a_slit_jaw_image(irispy_test_files):
    raster = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["C II 1336"])[0]
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI))
    # glue leaves out what it cannot save: irispy's Time and SkyCoord
    left_out = [{"FUV start time", "exposure FOV center"}, set()]
    for restored in twice(DataCollection([raster, sji])):
        for data, expected, missing in zip(restored, (raster, sji), left_out, strict=True):
            assert set(expected.meta) - set(data.meta) == missing
            for key, value in data.meta.items():
                if isinstance(expected.meta[key], u.Quantity):  # the exposure times and radial velocities
                    assert value.unit == expected.meta[key].unit
                np.testing.assert_array_equal(value, expected.meta[key])
        headers = restored[1].meta["frame headers"]
        assert WCS(headers[5]).to_header_string() == WCS(sji.meta["frame headers"][5]).to_header_string()
        assert _pointing(restored[1].meta, 5) == _pointing(sji.meta, 5)  # the Frame time tooltip


def test_a_session_keeps_the_y_range_of_a_profile_viewer_in_native_units(app, qtbot, monkeypatch, tmp_path, scan_path):
    # as a Profile viewer opens; a session names the unit, and glue then reset the range: to 0 and 1, without a profile
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    state = app.new_data_viewer(ProfileViewer, data=raster).state
    state.y_display_unit = None
    state.y_min, state.y_max = given = 500.0, 2000.0  # a range the user chose
    app.save_session(str(tmp_path / "range.glu"))
    [[restored]] = restore(qtbot, monkeypatch, tmp_path / "range.glu").viewers
    assert (restored.state.y_display_unit, restored.state.y_min, restored.state.y_max) == ("DN_IRIS_FUV", *given)


def test_a_session_restores_the_units_of_derived_attributes(app, qtbot, monkeypatch, tmp_path, scan_path):
    # glue-core 1.28.0 saves none: a viewer that shows one did not open, its display unit not among its choices
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    name = raster.main_components[0].label
    radiometric_calibration(raster)
    subtract_mean_spectrum(raster)
    app.data_collection.append(raster)
    given = []
    for label in (f"{name} DN / s", f"{name} radiance", f"{name} minus mean spectrum"):
        image, profile = (app.new_data_viewer(kind, data=raster) for kind in (ImageViewer, ProfileViewer))
        image.layers[0].state.attribute = profile.layers[0].state.attribute = raster.id[label]
        given.append((image.layers[0].state.attribute_display_unit, profile.axes.get_ylabel()))
    rate, radiance = "DN / s", "erg / (Angstrom s sr cm2)"
    assert given == [(unit, f"Data values [{unit}]") for unit in (rate, radiance, rate)]
    app.save_session(str(tmp_path / "units.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "units.glu")
    images, profiles = restored.viewers[0][::2], restored.viewers[0][1::2]
    assert given == [
        (image.layers[0].state.attribute_display_unit, profile.axes.get_ylabel())
        for image, profile in zip(images, profiles, strict=True)
    ]


def test_a_session_reads_each_raster_file_once_for_all_its_windows(monkeypatch, stack_paths):
    files = stack_paths
    stack, copy = (raster_data(files, THREE, stack=True) for _ in range(2))  # one observation opened twice
    datasets = stack[:1] + raster_data(files, THREE[:2]) + copy + stack[1:] + raster_data(files[:1], THREE[2:])
    reads = counted_reads(monkeypatch)
    for restored in twice(DataCollection(datasets)):
        # each file once for each copy of the stack's three windows, one's logs between the other's, and once for the
        # scans' two, and the first once for its lone scan's third, rather than once a window: the same files stacked
        # or not, and a subset of them, are read apart
        together = [(paths, windows) for paths, windows in reads if isinstance(paths, list)]  # irispy's of a stack
        assert sorted((path.name, sorted(windows)) for path, windows in reads if not isinstance(path, list)) == sorted(
            2 * [(path.name, sorted(THREE)) for path in files]
            + [(path.name, sorted(THREE[:2])) for path in files]
            + [(files[0].name, THREE[2:])]
        )
        assert [([path.name for path in paths], sorted(windows)) for paths, windows in together] == 2 * [
            ([path.name for path in files], sorted(THREE))
        ]
        reads.clear()
        assert not _RESTORING  # nor held once restored
        components = [data.get_component(cid) for data in restored for cid in data.main_components]
        assert len(set(map(id, components))) == len(components)  # each copy its own
        for data, expected in zip(restored, datasets, strict=True):
            assert data.label == expected.label
            for cid, expected_cid in zip(data.main_components, expected.main_components, strict=True):
                np.testing.assert_array_equal(data[cid], expected[expected_cid])
            assert_same_coordinates(data.coords, expected, stride=5)


def test_a_stack_and_its_restore_keep_the_order_of_its_rasters(tmp_path, irispy_test_files):
    # the scans in folders of a pooch cache, whose md5 prefixes, and the session's '../', sort them the other way
    scans = sorted(path for path in irispy_test_files if "3860258481_raster" in path.name)[:2]
    files = []
    for prefix, scan in zip(("f" * 32, "0" * 32), scans):
        (tmp_path / f"{prefix}-raster").mkdir()
        files.append(shutil.copy(scan, tmp_path / f"{prefix}-raster"))
    stack = DataCollection(raster_data(files, ["C II 1336"], stack=True))
    for [data] in (stack, *twice(stack)):
        assert list(data.meta["raster files"]) == [scan.name for scan in scans]


def test_rasters_on_two_drives_stack_and_restore_by_the_whole_path_of_the_second(
    monkeypatch, tmp_path, irispy_test_files
):
    # Windows has no path from one drive to another, where a stack names its files from the first's folder: its load
    # raised Windows' ValueError
    scans = sorted(path for path in irispy_test_files if "3860258481_raster" in path.name)[:2]
    files = []
    for drive, scan in zip("cd", scans):
        (tmp_path / drive).mkdir()
        files.append(shutil.copy(scan, tmp_path / drive))
    other_drive(monkeypatch, tmp_path / "d")
    [stack] = raster_data(files, ["C II 1336"], stack=True)
    assert stack._load_log.kwargs["files"] == [scans[0].name, files[1]]
    for [data] in twice(DataCollection([stack])):
        assert list(data.meta["raster files"]) == [scan.name for scan in scans]
        np.testing.assert_array_equal(data[data.main_components[0]], stack[stack.main_components[0]])


def test_a_failed_restore_keeps_no_raster_windows(monkeypatch, tmp_path, stack_paths):
    files = stack_paths
    (tmp_path / "moved").mkdir()
    moved = tmp_path / "moved" / files[0].name
    shutil.copy(files[0], moved)
    first, *rest = raster_data(files, THREE, stack=True)
    session = GlueSerializer(DataCollection([first, *raster_data([moved], THREE[:1]), *rest])).dumps()
    del first, rest  # their hub holds the moved file's dataset, and Windows deletes no file mapped into memory
    gc.collect()
    moved.unlink()  # moved since: its log fails after the first read the others' windows
    read = []

    def windows_data(*args):
        windows = raster_windows_data(*args)
        read.extend(weakref.ref(data) for datasets in windows.values() for data in datasets)
        return windows

    monkeypatch.setattr("glue_solar.sources.loaders.iris.raster_windows_data", windows_data)
    with pytest.raises(FileNotFoundError):
        GlueUnSerializer.loads(session).object("__main__")
    gc.collect()
    assert len(read) == len(THREE)
    assert not _RESTORING
    assert not any(ref() for ref in read)  # held by the restore alone


def test_a_restore_whose_raster_file_lost_a_window_names_it(stack_paths):
    files = stack_paths
    for stack in (False, True):
        session = GlueSerializer(DataCollection(raster_data(files, THREE, stack))).dumps()
        with fits.open(files[0], mode="update") as hdulist:  # the file replaced since by one without Si IV 1403
            header = hdulist[0].header
            [key] = [key for key in header["TDESC*"] if header[key] == THREE[1]]
            header[key] = "Other"
        with pytest.raises(ValueError, match=f"{THREE[1]}.* not in .*{files[0].name}"):
            GlueUnSerializer.loads(session).object("__main__")
        assert not _RESTORING
        with fits.open(files[0], mode="update") as hdulist:
            hdulist[0].header[key] = THREE[1]


def test_a_raster_held_in_memory_gives_its_bursts_and_radiance_once_restored(monkeypatch, irispy_test_files):
    monkeypatch.setattr("glue_solar.sources.loaders.iris.LAZY", False)  # its metadata restored as glue's dict
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SI_IV)])
    restored = [collection[0] for collection in twice(DataCollection([raster]))]
    assert type(restored[0].meta) is not type(raster.meta)
    labels = si_iv_bursts(raster, threshold=80)[0]["label"]
    radiance = raster[radiometric_calibration(raster)]
    for data in restored:
        np.testing.assert_array_equal(si_iv_bursts(data, threshold=80)[0]["label"], labels)
        np.testing.assert_array_equal(data[radiometric_calibration(data)], radiance)


def test_a_stack_held_in_memory_gives_its_bursts_and_radiance_once_restored_and_a_rebinned_window_its_radiance(
    monkeypatch, stack_paths
):
    """The stack's at its first date, which its metadata keeps."""
    monkeypatch.setattr("glue_solar.sources.loaders.iris.LAZY", False)  # its metadata restored as glue's dict
    [stack] = raster_data(stack_paths, ["Si IV 1403"], stack=True)
    rebinned = rebin(raster_data(stack_paths[:1], ["Si IV 1403"])[0], (1, 2, 2))
    restored = list(twice(DataCollection([stack, rebinned])))
    labels = si_iv_bursts(stack, threshold=5)[0]["label"]
    radiance = [data[radiometric_calibration(data)] for data in (stack, rebinned)]
    for collection in restored:
        np.testing.assert_array_equal(si_iv_bursts(collection[0], threshold=5)[0]["label"], labels)
        for data, expected in zip(collection, radiance, strict=True):
            np.testing.assert_array_equal(data[radiometric_calibration(data)], expected)


def test_an_aia_map_session_restores_its_colormap_and_measure_s_km(app, qtbot, monkeypatch, tmp_path):
    aia = read_sunpy_map(sunpy.data.test.get_test_filepath("aia_171_level1.fits"))
    app.data_collection.append(aia)
    app.new_data_viewer(ImageViewer, data=aia)
    app.save_session(str(tmp_path / "aia.glu"))  # glue-core alone fails on the map's colormap
    restored = restore(qtbot, monkeypatch, tmp_path / "aia.glu", show=True)
    assert restored.data_collection[0].style.preferred_cmap.name == "sdoaia171"  # glue's restore drops it
    # its colors: glue's menu shows the first sunpy colormap of the same colors, here GOES-R SUVI 171's
    assert restored.viewers[0][0].layers[0].state.cmap == cmlist["sdoaia171"]
    # its role and km, from its INSTRUME and DSUN_OBS: the reader stores sunpy's keys upper-case, and a session keeps them
    assert describe.role(restored.data_collection[0]) == "aia"
    lengths = []
    for viewer in (app.viewers[0][0], restored.viewers[0][0]):
        viewer.toolbar.active_tool = "solar:measure"
        mouse(viewer, "button_press_event", 50, 50)
        mouse(viewer, "button_release_event", 70, 80)
        lengths.append(viewer.toolbar.tools["solar:measure"].label.text())
    assert lengths[0].endswith(" km")
    assert lengths[1] == lengths[0]


def test_a_session_restores_an_analysis_s_maps_titled_by_quantity(app, qtbot, monkeypatch, tmp_path, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    maps = line_moments(raster, 1402.77)
    app.data_collection.extend([raster, maps])
    velocity = analysis.view(app.data_collection, maps).state.layers[0]
    velocity.v_min, velocity.v_max = -20, 20
    app.save_session(str(tmp_path / "maps.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "maps.glu", show=True)
    [viewers] = restored.viewers
    for viewer, name in zip(viewers, ("intensity", "velocity"), strict=True):
        assert viewer.parent().windowTitle() == f"{name}: {maps.label}"
    gray, layer = (viewer.state.layers[0] for viewer in viewers)
    assert (layer.cmap.name, layer.v_min, layer.v_max) == ("RdBu_r", -20, 20)  # as saved
    layer.attribute = layer.layer.id["stddev"]  # the title follows the map shown, though it was saved at another
    assert viewers[1].parent().windowTitle() == f"stddev: {maps.label}"
    # and so do the colors and limits, as before the session: they stayed blue to red, at Min/Max
    assert (layer.cmap, layer.percentile) == (gray.cmap, 99)
    gray.attribute = gray.layer.id["velocity"]
    assert (gray.cmap.name, gray.v_min) == ("RdBu_r", pytest.approx(-gray.v_max))


def test_a_restored_session_draws_the_fit_of_line_fit_maps_at_the_point(app, qtbot, monkeypatch, tmp_path, scan_path):
    """From what the maps' meta and components hold, on a quicklook's spectrum panel, as before it was saved."""
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    maps = analysis.dataset(raster, "maps")
    maps.meta.update(fit_components=["Polynomial, degree 2", "Moffat"], fit_per_second=False)
    values = {"c0_0": 3, "c1_0": 0, "c2_0": 0, "amplitude_1": 40, "x_0_1": 1402.8, "gamma_1": 0.3, "alpha_1": 2}
    step = np.arange(raster.shape[0])[:, None]
    for name, value in values.items():  # the height that of its step
        maps.add_component(np.full(raster.shape[:2], float(value)) + step * (name == "amplitude_1"), name)
    app.data_collection.extend([raster, maps])
    quicklook(app, [raster])
    app.save_session(str(tmp_path / "fit.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "fit.glu", show=True)
    panel = next(viewer for viewer in restored.viewers[-1] if isinstance(viewer, ProfileViewer))
    tools = panel.toolbar.tools["profile-analysis"]._profile_tools
    qtbot.waitUntil(lambda: len(tools._fit_artists) == 2)
    wavelengths, group = describe.wavelengths(raster)[0], coordinator(restored.data_collection).group
    for step in (group.subset_state.slices[0].start, 5):  # as restored, then clicked
        group.subset_state = PixelSubsetState(
            restored.data_collection[0], [slice(step, step + 1), slice(60, 61), slice(None)]
        )
        curve = 3 + (40 + step) / (1 + ((wavelengths - 1402.8) / 0.3) ** 2) ** 2
        np.testing.assert_allclose(tools._fit_artists[0].get_ydata(), curve)
    restored.data_collection.remove(restored.data_collection["maps"])
    assert tools._fit_artists == []


def test_a_session_restores_a_profile_along_the_last_axis_in_its_unit(app, qtbot, monkeypatch, tmp_path):
    installed = ProfileViewerState._update_priority is glue_patches._update_priority
    assert installed == glue_patches.needs_profile_restore_workaround()  # probes glue's own method
    assert not glue_patches.needs_profile_restore_workaround(glue_patches._update_priority)
    wcs = WCS(naxis=3)  # wavelength on the last axis, as an IRIS raster's
    wcs.wcs.ctype = ["WAVE", "HPLT-TAN", "HPLN-TAN"]
    wcs.wcs.cunit = ["Angstrom", "arcsec", "arcsec"]
    wcs.wcs.cdelt = [0.025, 0.33, 2]
    wcs.wcs.crval = [1335.7, 0, 0]
    cube = Data(label="cube", flux=np.arange(60.0).reshape(3, 4, 5), coords=wcs)
    app.data_collection.append(cube)
    saved = []
    for unit, limits in (("Angstrom", (1335.72, 1335.77)), ("nm", (133.572, 133.577))):
        state = app.new_data_viewer(ProfileViewer, data=cube).state
        state.x_att, state.x_display_unit = cube.world_component_ids[2], unit
        state.x_min, state.x_max = limits
        saved.append((state.x_att.label, state.x_display_unit, state.x_min, state.x_max))
    app.save_session(str(tmp_path / "profile.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "profile.glu", show=True)  # glue-core alone raises
    states = [viewer.state for viewer in restored.viewers[0]]
    assert [(s.x_att.label, s.x_display_unit, s.x_min, s.x_max) for s in states] == saved


def test_a_session_refers_to_the_files_the_browser_loads_and_opens_after_they_move(
    app, qtbot, monkeypatch, tmp_path, iris_tree
):
    shutil.copytree(iris_tree, tmp_path / "first" / "data")
    dialog = QtIRISImporter(tmp_path / "first" / "data")
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    tree = dialog.obs_tree
    stem = "iris_l2_{}_{}_{}".format(*OBS_A)
    row = next(
        tree.topLevelItem(i) for i in range(tree.topLevelItemCount()) if tree.topLevelItem(i).text(1) == OBS_A[2]
    )
    row.setCheckState(0, Qt.Checked)  # its slit-jaw image, AIA cutout and two raster windows
    dialog.stack.setChecked(True)  # of its two raster files
    load_selected(qtbot, dialog)
    app.data_collection.extend(dialog.datasets)
    dialog.datasets[0].coords.pointing_offset = (1.5, -2.25)
    dialog.datasets[0].meta["rest_wavelength"] = 2796.35
    # with paths relative to the session file, the type glue's Export Session dialog starts with
    app.save_session(str(tmp_path / "first" / "session.glu"), absolute_paths=False)
    records = json.loads((tmp_path / "first" / "session.glu").read_text())
    logs = [(record["path"], dict(*record["kwargs"])) for record in records.values() if "LoadLog" in record["_type"]]
    files = [f"{stem}_raster_t000_r0000{r}.fits" for r in range(2)]
    raster = f"data/{MD5}{stem}_raster/{files[0]}"
    assert sorted(logs, key=str) == sorted(
        [
            (f"data/{MD5}{stem}_SJI_1400_t000.fits.gz", {}),
            (f"data/{MD5}{stem}_SDO/{stem.replace('iris', 'aia')}_171.fits", {}),
            (raster, {"files": files, "windows": ["C II 1336"], "stack": True}),
            (raster, {"files": files, "windows": ["Mg II k 2796"], "stack": True}),
        ],
        key=str,
    )
    # no values in the session: each component is its file's, a pixel or world coordinate, or derived from those
    components = [records[component] for data in dialog.datasets for _, component in records[data.label]["components"]]
    assert all(
        "log" in record or record["_type"].endswith(("CoordinateComponent", "DerivedComponent"))
        for record in components
    )
    # nor coordinates or metadata, which the files give, but for the offset and metadata added since
    assert not any(record["_type"].endswith("GlueWCS") for record in records.values())
    meta = [records[data.label]["meta"]["contents"] for data in dialog.datasets]
    assert meta == [{"st__rest_wavelength": 2796.35}, {}, {}, {}]
    try:
        (tmp_path / "first").rename(tmp_path / "moved")
    except PermissionError:  # Windows moves no folder whose files are in use, as the datasets' are: a copy in its place
        shutil.copytree(tmp_path / "first", tmp_path / "moved")
    restored = restore(qtbot, monkeypatch, tmp_path / "moved" / "session.glu")
    for data, expected in zip(restored.data_collection, dialog.datasets, strict=True):
        assert data.label == expected.label
        for cid, expected_cid in zip(data.components, expected.components, strict=True):
            if cid not in data.coordinate_components:
                np.testing.assert_array_equal(data[cid], expected[expected_cid])
        assert_same_coordinates(data.coords, expected)
        # glue's restore of a Data, with irispy's metadata and the class whose color limits count the raw values
        assert type(data) is LazyData
        assert type(data.meta) is type(expected.meta)
        assert data.meta.keys() == expected.meta.keys()
        for key, value in data.meta.items():
            if isinstance(expected.meta[key], u.Quantity):
                assert value.unit == expected.meta[key].unit
            np.testing.assert_array_equal(value, expected.meta[key])
        assert data.style.preferred_cmap.name == expected.style.preferred_cmap.name
    # and a session saved from the restored one refers to them alike
    restored.save_session(str(tmp_path / "moved" / "again.glu"), absolute_paths=False)
    assert json.loads((tmp_path / "moved" / "again.glu").read_text()).keys() == records.keys()


def test_a_session_saved_on_windows_opens_on_other_systems(app, qtbot, monkeypatch, tmp_path, stack_paths):
    # its relative paths held Windows' backslashes, which no other system reads as folders
    (tmp_path / "first").mkdir()
    (tmp_path / "second").mkdir()
    paths = [shutil.copy(path, tmp_path / name) for path, name in zip(stack_paths, ("first", "second"))]
    with monkeypatch.context() as windows:
        relpath = os.path.relpath
        windows.setattr(os.path, "relpath", lambda *args: relpath(*args).replace("/", "\\"))
        windows.setattr(os, "sep", "\\")
        app.data_collection.extend(raster_data(paths, ["Si IV 1403"], stack=True))
        app.save_session(str(tmp_path / "session.glu"), absolute_paths=False)
    records = json.loads((tmp_path / "session.glu").read_text())
    [log] = [record for record in records.values() if "LoadLog" in record["_type"]]
    names = [os.path.basename(path) for path in paths]
    assert (log["path"], dict(*log["kwargs"])["files"]) == (f"first/{names[0]}", [names[0], f"../second/{names[1]}"])
    [data] = restore(qtbot, monkeypatch, tmp_path / "session.glu").data_collection
    assert data.shape == app.data_collection[0].shape


@pytest.mark.parametrize("missing", ["later scan", "table"])
def test_a_session_whose_data_file_is_missing_names_where_it_goes_back(app, qtbot, monkeypatch, stack_paths, missing):
    folder = stack_paths[0].parent
    table = folder / "table.csv"
    table.write_text("a,b\n1,2\n3,4\n")
    app.data_collection.extend([*raster_data(stack_paths, ["Si IV 1403"], stack=True), load_data(str(table))])
    (folder / "sessions").mkdir()
    app.save_session(str(folder / "sessions" / "session.glu"), absolute_paths=False)
    folder = shutil.copytree(folder, folder / "copy")  # as Windows refuses to move a file in use
    session = folder / "sessions" / "session.glu"
    # glue's own reader does not say the table is missing
    file = folder / {"later scan": stack_paths[1], "table": table}[missing].name
    away = file.rename(folder / "away")
    shown = refusals(monkeypatch)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (str(session), ""))
    app.data_collection.clear()  # else glue asks before it closes them
    app._restore_session()
    [text] = shown
    title, message = text.split("\n")
    assert title == "Failed to restore session"
    assert message == f"{file} is missing. Put the file back there, and the session opens."
    away.rename(file)
    assert len(restore(qtbot, monkeypatch, session).data_collection) == 2


def test_a_session_with_relative_paths_refers_by_its_whole_path_to_a_file_on_another_drive(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    # Windows has no path from one drive to another: glue raised its ValueError, and saved no session
    paths = []
    for drive, name in (("c", SJI), ("d", SNS.format("SJI_1400_t000"))):
        (tmp_path / drive).mkdir()
        paths.append(shutil.copy(find_irispy_test_file(irispy_test_files, name), tmp_path / drive))
    datasets = [image_data(path) for path in paths]
    app.data_collection.extend(datasets)
    other_drive(monkeypatch, tmp_path / "d")
    app.save_session(str(tmp_path / "c" / "session.glu"), absolute_paths=False)
    records = json.loads((tmp_path / "c" / "session.glu").read_text())
    logs = {record["path"] for record in records.values() if "LoadLog" in record["_type"]}
    assert logs == {os.path.basename(paths[0]), paths[1]}  # the file beside the session still by its name
    restored = restore(qtbot, monkeypatch, tmp_path / "c" / "session.glu")
    for data, expected in zip(restored.data_collection, datasets, strict=True):
        assert data.label == expected.label
        np.testing.assert_array_equal(data[data.main_components[0]], expected[expected.main_components[0]])


def test_a_quicklook_session_stays_small_and_opens(app, qtbot, monkeypatch, tmp_path, iris_tree):
    def load(dialog):
        qtbot.addWidget(dialog)
        scanned(qtbot, dialog)
        _row(dialog, OBS_A[2]).setCheckState(0, Qt.Checked)
        dialog.stack.setChecked(True)
        load_selected(qtbot, dialog)
        return QDialog.Accepted

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(iris_tree))
    monkeypatch.setattr(QtIRISImporter, "exec", load)
    browse_iris(app.session, app.data_collection)  # a quicklook of its slit-jaw image and two stacked windows
    app.save_session(str(tmp_path / "quicklook.glu"), absolute_paths=False)
    # its viewers, point and links: about 5 kB a dataset or viewer, whatever the data's size (33 kB for a full-size
    # quicklook of 4000255147's Si IV 1403 window and slit-jaw image)
    viewers = [viewer for tab in app.viewers for viewer in tab]
    assert (tmp_path / "quicklook.glu").stat().st_size < 8000 * (len(app.data_collection) + len(viewers))
    records = json.loads((tmp_path / "quicklook.glu").read_text())
    # nothing saved with its values
    assert not any(record["_type"].endswith("Component") and "data" in record for record in records.values())
    restored = restore(qtbot, monkeypatch, tmp_path / "quicklook.glu")
    assert restored.tab_names == app.tab_names
    assert [[type(viewer) for viewer in tab] for tab in restored.viewers] == [
        [type(viewer) for viewer in tab] for tab in app.viewers
    ]
    assert [data.label for data in restored.data_collection] == [data.label for data in app.data_collection]
    [point], [expected] = restored.data_collection.subset_groups, app.data_collection.subset_groups
    assert (point.label, point.subset_state.slices) == ("Point", expected.subset_state.slices)


def slices(state):
    """An Image viewer's slices, a band (`AggregateSlice`) as its range, center and function."""
    return [(s.slice, s.center, s.function.__name__) if isinstance(s, AggregateSlice) else s for s in state.slices]


def responses(app, tab=-1):
    """
    What the coordinator gives the quicklook in ``app``'s tab ``tab``, shown: its time master, edit subset and point,
    the panels the point drives, and each Image panel's slices and time sync; and the point's place on each slit-jaw
    image and its spectrum.
    """
    coord = coordinator(app.data_collection)
    master = coord._master(describe.observation_key(app.viewers[tab][0].state.reference_data))
    given = [master.label, [group.label for group in app.session.edit_subset_mode.edit_subset], coord.point.slices]
    given.append([i for i, viewer in enumerate(app.viewers[tab]) if viewer in coord._owners.get(coord.group, ())])
    where = []
    for viewer in app.viewers[tab]:
        if isinstance(viewer, ProfileViewer):
            [layer] = [layer for layer in viewer.layers if layer.state.layer.label == "Point"]
            where.append(layer.state.profile[1])
        else:
            given.append((slices(viewer.state), coord.time_status(viewer)))
            where.append(coord.point_on(viewer) or ())
    return given, where


SNS_FILES = ("raster_t000_r00000", "SJI_1400_t000", "SJI_2796_t000")


@pytest.mark.parametrize("kind", ["sit-and-stare", "scanning"])
def test_a_restored_quicklook_keeps_its_time_master_and_follows_a_pixel_drag(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files, kind
):
    if kind == "sit-and-stare":
        files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES]
        datasets = [*raster_data(files[:1], ["Si IV 1403"]), *map(image_data, files[1:])]
    else:  # 3860258481 has no slit-jaw file
        datasets = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["C II 1336"])
        times = datasets[0][datasets[0].id["Time"]][:, 0, 0]
        datasets.append(slit_jaw(times[0] + np.arange(4) * (times[-1] - times[0]) / 3, datasets[0]))
    viewers = quicklook(app, datasets)
    lead(viewers["sji"][0])
    viewers["sji"][0].state.slices = (2, 0, 0)
    qtbot.waitUntil(lambda: " · Δt " in readout(viewers["map"]))  # the raster follows
    app.save_session(str(tmp_path / "quicklook.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "quicklook.glu")
    for drag in (False, True):
        if drag:  # with the Pixel tool, on each quicklook's map
            for application in (app, restored):
                panel = application.viewers[-1][0]
                panel.toolbar.active_tool = "image:point_selection"
                for name, x in [("button_press", 1), ("motion_notify", 2), ("motion_notify", 3), ("button_release", 3)]:
                    mouse(panel, f"{name}_event", x, 10 + x)
            qtbot.waitUntil(lambda: app.viewers[-1][2].state.slices[1] == 13)  # the drag's end reaches the panels
        # once the restored quicklook's coordinator has synced it
        qtbot.waitUntil(lambda: responses(restored)[0] == responses(app)[0])
        for got, expected in zip(responses(restored)[1], responses(app)[1], strict=True):
            np.testing.assert_allclose(got, expected, rtol=1e-12)


def test_a_restored_quicklook_keeps_its_switched_main_window(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES[:2]]
    viewers = with_windows(qtbot, quicklook(app, [*raster_data(files[:1], THREE), image_data(files[1])], window=THREE))
    lead(viewers["sji"][0])
    viewers["sji"][0].state.slices = (2, 0, 0)
    switch(qtbot, viewers["windows"][1]["spectrum"])  # Si IV 1403
    app.save_session(str(tmp_path / "switched.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "switched.glu")
    rows = [[(*row[:4], row[4] and tuple(row[4])) for row in viewer_rows(each)] for each in (restored, app)]
    assert rows[0][0][1] == "Si IV 1403 slit vs time"
    assert rows[0] == rows[1]  # slices restore as lists
    # the other windows' spectrum panels offer 'Show this window's panels' again
    profiles = [viewer for viewer in restored.viewers[-1] if isinstance(viewer, ProfileViewer)]
    assert [viewer.toolbar.actions["solar:main_window"].isVisible() for viewer in profiles] == [False, True, True]
    qtbot.waitUntil(lambda: responses(restored)[0] == responses(app)[0])
    for got, expected in zip(responses(restored)[1], responses(app)[1], strict=True):
        np.testing.assert_allclose(got, expected, rtol=1e-12)


@pytest.mark.parametrize("switched", [False, True])
def test_a_quicklook_opens_again_with_the_attributes_and_units_of_its_panels(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files, switched
):
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES[:2]]
    viewers = quicklook(app, [*raster_data(files[:1], THREE), image_data(files[1])], window=THREE)
    second = with_windows(qtbot, viewers)["windows"][0]["spectrum"]
    # attributes of another unit than those the panels open with: glue refused their unit and limits before them
    image, spectrum = viewers["sji"][0].layers[0].state, viewers["spectrum"].state
    image.attribute = image.layer.id["Exposure time"]
    image.attribute_display_unit, image.v_min, image.v_max = "ms", 1.0, 9000.0
    for layer in spectrum.layers:
        layer.attribute = spectrum.reference_data.id["Exposure time"]
    spectrum.y_display_unit = "ms"
    if switched:  # to another main window
        viewers = switch(qtbot, second)
    else:
        app.save_session(str(tmp_path / "units.glu"), absolute_paths=False)
        restored = restore(qtbot, monkeypatch, tmp_path / "units.glu")
        viewers = restored.tab(len(restored.viewers) - 1)._solar_quicklook.viewers
        spectrum = viewers["spectrum"].state
        assert {layer.attribute.label for layer in spectrum.layers} == {"Exposure time"}
        assert spectrum.y_axislabel == "Data values [ms]"
    image = viewers["sji"][0].layers[0].state
    assert (image.attribute.label, image.attribute_display_unit) == ("Exposure time", "ms")
    assert (image.v_min, image.v_max) == (1.0, 9000.0)


def test_a_restored_quicklook_has_its_panels_off_and_their_axes(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES[:2]]
    viewers = with_windows(qtbot, quicklook(app, [*raster_data(files[:1], THREE), image_data(files[1])], window=THREE))
    panels = panels_list(app)
    tick(panels, "C II 1336", "SJI 1400", on=False)
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    viewers["spectrogram"].toolbar.actions["solar:hide_axes"].trigger()  # the axes of every image panel on
    look = viewers["map"].layers[0].state
    look.cmap, look.stretch, look.v_min = colormaps["viridis"], "sqrt", 5.0
    for viewer, title in ((viewers["map"], "my map"), (viewers["sji"][0], "my SJI")):  # one on, one off
        monkeypatch.setattr(glue_qt.viewers.common.tools, "get_text", lambda **_: title)
        rename = viewer.toolbar.tools["window:title"]
        rename.activate()  # glue-qt's 'Change viewer title'
    app.save_session(str(tmp_path / "panels.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "panels.glu")

    def panels_of(app):  # each panel's row, with slices as a tuple, whether it is off and its axes
        rows = [(*row[:4], row[4] and tuple(row[4])) for row in viewer_rows(app)]
        return [(*row, v.parent().isHidden(), getattr(v.axes, "axison", None)) for row, v in zip(rows, app.viewers[-1])]

    assert panels_of(restored) == panels_of(app)
    assert sum(off for *_, off, _ in panels_of(app)) == 3  # C II 1336's spectrum and λ–time, and SJI 1400
    assert entries(panels_list(restored)) == entries(panels)
    again = restored.viewers[-1][0].layers[0].state  # the map's
    assert (again.cmap.name, again.stretch, again.v_min, again.v_max) == ("viridis", "sqrt", 5.0, look.v_max)


def test_a_restored_quicklook_has_the_aia_panels_ticked(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    # an observation's AIA cutouts, read from their files, linked again and listed; the one ticked a panel again
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES[:2]]
    cutouts = [tmp_path / f"aia_l2_20210905_001833_3620258102_{band}.fits" for band in (1600, 1700)]
    for band, path in zip((1600, 1700), cutouts):  # the slit-jaw image's frames as an aligned cutout's file
        with fits.open(files[1]) as hdulist:
            hdulist[0].header.update(INSTRUME="AIA_3", TDESC1=str(band), TWAVE1=float(band))
            hdulist.writeto(path)
    datasets = [*raster_data(files[:1], ["Si IV 1403"]), image_data(files[1]), *(image_data(str(p)) for p in cutouts)]
    viewers = quicklook(app, datasets)
    panels = panels_list(app)
    tick(panels, "AIA 1700")
    qtbot.waitUntil(lambda: viewers["windows"] != [])
    zoomed = viewers["windows"][0]["sji"].state
    zoomed.x_min, zoomed.x_max = 5, 15
    app.save_session(str(tmp_path / "aia.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "aia.glu")
    [again] = restored.tab(1)._solar_quicklook.viewers["windows"][0].values()
    for limit in ("x_min", "x_max", "y_min", "y_max"):  # its zoom, not its whole image
        assert getattr(again.state, limit) == pytest.approx(getattr(zoomed, limit))
    assert entries(panels)[-1] == ("AIA", False, [("AIA 1600", False), ("AIA 1700", True)])
    assert entries(panels_list(restored)) == entries(panels)
    titles = [[viewer.state.title for viewer in each.viewers[-1]] for each in (restored, app)]
    assert titles[0] == titles[1]
    assert "AIA 1700" in titles[0]
    assert "AIA 1600" not in titles[0]
    assert len(linked_data(restored.data_collection)) == len(datasets)


@pytest.mark.filterwarnings("ignore::astropy.wcs.FITSFixedWarning")  # wcslib's notes as the cube's file is read again
def test_a_restored_quicklook_of_a_cube_renamed_since_has_its_panels_off_and_their_colors(
    app, qtbot, monkeypatch, tmp_path
):
    # its panels' titles are made from its label: found by title, the restored ones took none of the saved settings
    cube, _ = spectral_cube(tmp_path / "cube.fits", (3, 2, 5, 12, 16))
    viewers = quicklook(app, [cube])
    tick(panels_list(app), "cube Stokes Q", on=False)
    qtbot.waitUntil(lambda: not panels_list(app)._timer.isActive())
    look = viewers["map"].layers[0].state
    look.cmap, look.v_max = colormaps["viridis"], 123.0
    cube.label = "renamed"
    app.save_session(str(tmp_path / "renamed.glu"))
    again = restore(qtbot, monkeypatch, tmp_path / "renamed.glu").tab(1)._solar_quicklook.viewers
    look = again["map"].layers[0].state
    assert (look.cmap.name, look.v_max) == ("viridis", 123.0)
    assert [_off(viewer) for viewer in again["spectra"]] == [False, True]  # Stokes I's and Q's


def shown_on(viewer):
    """The label of a viewer's reference data, and each layer's, with its dataset's and whether it shows."""
    state = viewer.state
    layers = [(each.layer.label, getattr(each.layer, "data", each.layer).label, each.visible) for each in state.layers]
    return state.reference_data.label, layers


def test_a_restored_quicklook_keeps_a_dataset_dragged_onto_a_panel(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    # as the user guide blinks two slit-jaw channels: the second dragged onto the panel, as its reference data
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES]
    [raster], sji, other = raster_data(files[:1], ["Si IV 1403"]), *map(image_data, files[1:])
    [panel] = quicklook(app, [raster, sji])["sji"]
    app.data_collection.append(other)
    panel.add_data(other)
    panel.state.reference_data = other
    app.save_session(str(tmp_path / "dragged.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "dragged.glu")
    [again] = restored.tab(1)._solar_quicklook.viewers["sji"]
    assert shown_on(again) == shown_on(panel)
    assert shown_on(again)[0] == other.label


def test_a_layer_removed_from_a_quicklook_s_panel_stays_removed(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES]
    raster, other = raster_data(files[:1], ["Si IV 1403", "Mg II k 2796"])
    viewers = quicklook(app, [raster, other, *map(image_data, files[1:2])], window=["Si IV 1403", "Mg II k 2796"])
    draw_region(app, viewers["map"], RectangularROI(80.3, 100.6, 10.3, 19.8))
    for panel in (viewers["sji"][0], viewers["spectrum"]):
        [region] = [layer.layer for layer in panel.layers if layer.layer.label == "Region 1"]
        panel.remove_subset(region)

    def shows(tab):
        viewers = tab._solar_quicklook.viewers
        panels = (viewers["map"], viewers["sji"][0], viewers["spectrum"])
        return ["Region 1" in [layer.layer.label for layer in panel.state.layers] for panel in panels]

    assert shows(app.tab(1)) == [True, False, False]
    app.save_session(str(tmp_path / "removed.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "removed.glu")
    assert shows(restored.tab(1)) == [True, False, False]
    # nor does it come back as 'Show this window's panels' opens the panels again
    switch(qtbot, with_windows(qtbot, viewers)["windows"][0]["spectrum"])
    assert shows(app.tab(1))[1] is False


def test_a_restored_quicklook_neither_asks_about_nor_profiles_a_cube_hidden_on_its_spectrum_panel(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    asked, whole = [], whole_profiles(monkeypatch)
    monkeypatch.setattr(ProfileViewer, "large_data_size", 1)  # glue's 'Add large data set?' whatever the size
    monkeypatch.setattr(ProfileViewer, "warn", lambda self, title, *args, **kwargs: asked.append(title) or True)
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SNS.format(SNS_FILES[0]))], ["Si IV 1403"])
    panel = quicklook(app, [raster])["spectrum"]
    panel.add_data(cube_on(app, raster))  # dragged there and the prompt answered OK: hidden, as in any Profile viewer
    assert (asked, whole) == (["Add large data set?"], [])
    app.save_session(str(tmp_path / "hidden.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "hidden.glu")
    again = restored.tab(1)._solar_quicklook.viewers["spectrum"]
    assert shown_on(again) == shown_on(panel)
    assert ("other", "other", False) in shown_on(again)[1]
    assert (asked, whole) == (["Add large data set?"], [])


def test_two_restored_quicklooks_are_laid_out_as_they_were(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES[:2]]
    app.resize(1800, 1100)  # over the 1200×560 the panels take at least
    app.show()
    quicklook(app, [*raster_data(files[:1], ["Si IV 1403"]), image_data(files[1])])
    quicklook(app, raster_data(files[:1], ["C II 1336"]))
    app.save_session(str(tmp_path / "two.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "two.glu")
    restored.resize(app.size())
    restored.show()

    def layout(app, tab):  # its Point window's place and each panel's, the tab shown
        app.tab_widget.setCurrentIndex(tab)
        [point] = app.tab(tab).findChildren(_PointWindow)
        return [point.parentWidget().geometry(), *(viewer.parentWidget().geometry() for viewer in app.viewers[tab])]

    for tab in (1, 2):  # the first laid out only as it is shown
        expected = layout(app, tab)

        def as_saved(tab=tab, expected=expected):  # an assertion, so that a wait that ends shows what differs
            assert layout(restored, tab) == expected

        qtbot.waitUntil(as_saved)


def test_a_restored_quicklook_marks_its_master_exposure_again(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES[:2]]
    viewers = quicklook(app, [*raster_data(files[:1], ["Si IV 1403"]), image_data(files[1])])
    raster = viewers["map"].state.reference_data
    time_series(app, raster)
    viewers["spectrogram"].state.slices = (7, *viewers["spectrogram"].state.slices[1:])
    qtbot.waitUntil(lambda: marks(app, raster, 7))
    session = tmp_path / "quicklook.glu"
    app.save_session(str(session), absolute_paths=False)
    for step in (100, 50):  # opened, and that saved and opened again: one group, which follows the master
        opened = restore(qtbot, monkeypatch, session)
        spectrogram = opened.viewers[-1][1]  # the quicklook's
        raster = spectrogram.state.reference_data
        spectrogram.state.slices = (step, *spectrogram.state.slices[1:])
        qtbot.waitUntil(lambda: marks(opened, raster, step))
        opened.save_session(str(session), absolute_paths=False)


def test_a_restored_quicklook_keeps_its_light_curves_where_they_were(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES[:2]]
    viewers = quicklook(app, [*raster_data(files[:1], ["Si IV 1403"]), image_data(files[1])])
    menu_action(viewers["map"], POINT_CURVES).trigger()

    def curves(app):
        return {
            data.label: (data[data.id["Time"]], data[data.id["Value"]], data.get_component("Value").units, data.meta)
            for data in app.data_collection
            if data.ndim == 1
        }

    saved = curves(app)
    assert len(saved) == 2
    qtbot.waitUntil(lambda: any(group.label == MARK for group in app.data_collection.subset_groups))
    session = tmp_path / "curves.glu"
    app.save_session(str(session), absolute_paths=False)
    opened = restore(qtbot, monkeypatch, session)
    restored = curves(opened)
    assert restored.keys() == saved.keys()
    for label, (times, values, units, meta) in restored.items():
        np.testing.assert_array_equal(times, saved[label][0])
        np.testing.assert_array_equal(values, saved[label][1])
        assert (units, meta) == saved[label][2:]
    plot = opened.viewers[-1][-1]
    assert shared_toolbar(plot) is opened.current_tab._solar_toolbar  # as the panels', though glue opens the plot itself
    layers = [layer for layer in plot.layers if layer.layer.label in saved]
    assert len(layers) == 2
    assert all(layer.enabled and layer.state.line_visible for layer in layers)
    assert plot.axes.get_ylabel() == "DN / s"  # not glue's 'Value'
    names = [text.get_text() for text in plot.axes.get_legend().get_texts()]
    assert names == [*saved, MARK]  # the exposure's once, not once a curve
    # the exposure of the dataset leading the time marks them again, in the session's own group, and a click leaves
    # them where they were
    spectrogram, raster_map = opened.viewers[-1][1], opened.viewers[-1][0]
    raster = spectrogram.state.reference_data
    spectrogram.state.slices = (7, *spectrogram.state.slices[1:])
    [marker] = [group for group in opened.data_collection.subset_groups if group.label == MARK]
    qtbot.waitUntil(lambda: marks(opened, raster, 7))
    assert coordinator(opened.data_collection).marker is marker
    assert [group for group in opened.data_collection.subset_groups if group.label == MARK] == [marker]  # no second one
    assert marker.subset_state.att.parent.label in saved
    select_point(raster_map, 5, 3)
    [point] = opened.session.edit_subset_mode.edit_subset
    assert point.subset_state.slices[1] == slice(3, 4)
    qtbot.wait(400)
    for label, (_, values, *_) in curves(opened).items():
        np.testing.assert_array_equal(values, saved[label][1])


def test_a_restored_sst_quicklook_keeps_its_second_map_point_and_panels_off(app, qtbot, monkeypatch, tmp_path):
    from glue_solar.tests.test_sst import stokes_cube  # which imports this module through test_linking

    cube, values = stokes_cube(tmp_path / "cube.fits", core=1)
    viewers = quicklook(app, [cube])
    tick(panels_list(app), "H-alpha λ–time", "H-alpha Stokes Q", on=False)
    slide(viewers["wing"], 2, 4)  # its own wavelength
    select_point(viewers["map"], 3, 7)
    slide(viewers["map"], 0, 2)
    qtbot.waitUntil(lambda: _off(viewers["wavelength"]))
    assert viewers["slit"].state.slices[0] == viewers["wing"].state.slices[0] == 2
    app.save_session(str(tmp_path / "sst.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "sst.glu")
    again = restored.tab(1)._solar_quicklook.viewers

    def panels(viewers):  # each panel's title, whether it is off, and an Image panel's slices
        return [(v.state.title, _off(v), tuple(getattr(v.state, "slices", ()))) for v in _viewers(viewers)]

    assert panels(again) == panels(viewers)
    assert entries(panels_list(restored)) == entries(panels_list(app))
    [point], [expected] = restored.session.edit_subset_mode.edit_subset, app.session.edit_subset_mode.edit_subset
    assert point.subset_state.slices == expected.subset_state.slices
    # a click moves the point, the second map keeping its wavelength
    select_point(again["map"], 10, 4)
    qtbot.wait(20)
    assert point.subset_state.slices == [slice(2, 3), slice(0, 1), slice(None), slice(4, 5), slice(10, 11)]
    np.testing.assert_array_equal(again["wing"].state.layers[0].get_sliced_data(), values[2, 0, 4])
    assert [group.label for group in restored.data_collection.subset_groups].count("H-alpha Stokes I at the point") == 1


def test_a_restored_sst_quicklook_has_only_its_live_cuts(app, qtbot, monkeypatch, tmp_path):
    from glue_solar.tests.test_sst import stokes_cube

    cube, _ = stokes_cube(tmp_path / "cube.fits")
    viewers = quicklook(app, [cube])
    with qtbot.waitSignal(viewers["spectra"][3].destroyed):
        viewers["spectra"][3].close(warn=False)  # Stokes V's
    app.new_data_viewer(ImageViewer, data=cube).state.title = "mine"  # in the quicklook's tab, as a drop
    app.save_session(str(tmp_path / "sst.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "sst.glu")
    groups = restored.data_collection.subset_groups
    assert len({group.label for group in groups}) == len(groups)  # Stokes V's too, once
    [mine] = [viewer for viewer in restored.viewers[1] if viewer.state.title == "mine"]
    assert all(layer.layer.group in groups for layer in mine.layers if isinstance(layer.layer, Subset))  # none stale


def test_a_restored_quicklook_keeps_its_cuts_where_they_were(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    files = sorted(str(path) for path in irispy_test_files if "3860258481_raster" in path.name)
    viewers = quicklook(app, raster_data(files, ["C II 1336"], stack=True))
    for text in ("Row at the point", "Column at the point"):
        menu_action(viewers["map"], text).trigger()

    def cuts(app):
        """Each cut's slices, and its Profile's x axis and values, by label: in one viewer only."""
        found = {}
        for viewer in app.viewers[-1]:
            for layer in viewer.layers:
                group = getattr(layer.state.layer, "group", None)
                if group is not None and group.label != "Point" and layer.state.visible:
                    assert group.label not in found
                    found[group.label] = group.subset_state.slices, viewer.state.x_att, layer.state.profile[1]
        return found

    saved = cuts(app)
    assert saved.keys() == {"Row", "Column"}
    session = tmp_path / "cuts.glu"
    app.save_session(str(session), absolute_paths=False)
    opened = restore(qtbot, monkeypatch, session)
    select_point(opened.viewers[-1][0], 2, 10)  # leaves them where they were
    [point] = opened.session.edit_subset_mode.edit_subset
    assert point.subset_state.slices[1:3] == [slice(2, 3), slice(10, 11)]
    restored = cuts(opened)
    assert restored.keys() == saved.keys()
    for label, (slices, x_att, values) in restored.items():
        assert (slices, x_att.label) == (saved[label][0], saved[label][1].label)
        np.testing.assert_array_equal(values, saved[label][2])


def test_a_restored_quicklook_has_its_results_in_rows_below_its_panels(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    files = sorted(str(path) for path in irispy_test_files if "3860258481_raster" in path.name)
    viewers = quicklook(app, raster_data(files, ["C II 1336"], stack=True))
    menu_action(viewers["map"], "Row at the point").trigger()
    app.new_data_viewer(ImageViewer, data=app.data_collection[0]).state.title = "mine"  # a drop's stays where it is
    menu_action(viewers["map"], "Column at the point").trigger()
    app.save_session(str(tmp_path / "results.glu"))
    opened = restore(qtbot, monkeypatch, tmp_path / "results.glu")
    opened.resize(1800, 1000)  # another size than saved
    opened.show()
    *panels, row, mine, column = opened.viewers[-1]
    qtbot.waitUntil(lambda: row.position[0] == 0 and row.position[1] == column.position[1])
    assert column.position[0] == row.viewer_size[0]
    assert row.position[1] == max(panel.position[1] + panel.viewer_size[1] for panel in panels)
    assert mine.position == app.viewers[-1][-2].position
    # and once one is closed
    row.close(warn=False)
    qtbot.waitUntil(lambda: column.position[0] == 0)


def test_a_click_off_the_raster_leaves_a_restored_point(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    # the point the restore set before the quicklook's coordinator was made, which the click keeps (`Coordinator.own`)
    path = repointed(tmp_path / SNS.format("raster_t000_r00000"), irispy_test_files, step=0.3)
    [raster], sji = raster_data([path], ["Si IV 1403"]), sit_and_stare(irispy_test_files)[1]
    quicklook(app, [raster, sji])
    app.save_session(str(tmp_path / "point.glu"), absolute_paths=False)
    opened = restore(qtbot, monkeypatch, tmp_path / "point.glu")
    raster, sji = (opened.data_collection[data.label] for data in (raster, sji))
    [point] = opened.session.edit_subset_mode.edit_subset
    [viewer] = [viewer for viewer in opened.viewers[-1] if viewer.state.reference_data is sji]
    slices = point.subset_state.slices
    slit = slices[1].start
    select_point(viewer, *np.round(past(raster, sji, (0, slit), (20, slit), viewer.state.slices[0])))
    assert "outside raster FOV" in readout(viewer)
    assert getattr(point.subset_state, "slices", None) == slices


def test_a_viewer_in_a_tab_before_the_quicklook_keeps_its_point(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    # restored before the quicklook, which then took its point off it
    raster, _ = sit_and_stare(irispy_test_files)
    app.data_collection.append(raster)
    viewers = [app.new_data_viewer(ImageViewer, data=raster) for _ in range(2)]
    quicklook(app, [raster])
    [point] = app.session.edit_subset_mode.edit_subset

    def shown(viewers):
        return ["Point" in [layer.layer.label for layer in viewer.layers] for viewer in viewers]

    viewers[0].add_subset(next(subset for subset in point.subsets if subset.data is raster))  # as dragged onto it
    assert shown(app.viewers[0]) == [True, False]
    app.save_session(str(tmp_path / "tabs.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "tabs.glu")
    assert shown(restored.viewers[0]) == [True, False]
    assert restored.tab_widget.currentIndex() == 1  # the quicklook's


def test_a_restored_quicklook_keeps_its_regions_outlines(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    viewers = quicklook(app, sit_and_stare(irispy_test_files))
    roi = RectangularROI(80.3, 100.6, 10.3, 19.8)
    draw_region(app, viewers["map"], roi)
    raster, sji = viewers["map"].state.reference_data, viewers["sji"][0].state.reference_data
    expected = raster.get_mask(draw_region(app, viewers["sji"][0], XRangeROI(16.3, 24.6)))
    app.save_session(str(tmp_path / "regions.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "regions.glu")
    raster, sji = (restored.data_collection[data.label] for data in (raster, sji))
    _, on_map, on_frame = restored.data_collection.subset_groups
    # each by its outline: the map's in each slit-jaw frame without inverting the raster's coordinates, the slit-jaw
    # image's on the raster at all
    pixels = roi_to_subset_state(roi, x_att=raster.pixel_component_ids[0], y_att=raster.pixel_component_ids[1])
    check_outline(monkeypatch, raster, sji, on_map.subset_state, pixels)
    np.testing.assert_array_equal(raster.get_mask(on_frame.subset_state), expected)


def links(collection):
    """``collection``'s links, each as its datasets' and components' labels, its function and a `ScanAt`'s scans."""
    found = set()
    for link in collection.external_links:
        for member in link if isinstance(link, LinkCollection) else [link]:
            using = member.get_using()
            ids = [(cid.parent.label, cid.label) for cid in (*member.get_from_ids(), member.get_to_id())]
            found.add((type(link).__name__, *ids, using.__name__, tuple(getattr(using, "scans", ()))))
    return found


def shown(app):
    """Each viewer of each tab of ``app``: its slices, every layer's colormap and a Profile's axis, units and range."""
    given = []
    for tab in app.viewers:
        for viewer in tab:
            state = viewer.state
            if isinstance(viewer, ProfileViewer):
                given.append((state.x_att.label, state.x_display_unit, state.y_display_unit, state.x_min, state.x_max))
                continue
            cmaps = [getattr(layer.state, "cmap", None) for layer in viewer.layers]
            given.append((slices(state), [(cmap.name, cmap) for cmap in cmaps if cmap is not None]))
    return given


# glue averages the band over the NaN fill too, which numpy warns about
@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_two_quicklooks_restore_twice_from_their_files(app, qtbot, monkeypatch, tmp_path, irispy_test_files, iris_tree):
    def load(dialog):
        qtbot.addWidget(dialog)
        scanned(qtbot, dialog)
        _row(dialog, OBS_A[2]).setCheckState(0, Qt.Checked)
        dialog.stack.setChecked(True)
        load_selected(qtbot, dialog)
        return QDialog.Accepted

    # a sit-and-stare raster and two slit-jaw images, held in memory, and a stack and slit-jaw image of the
    # observation browser, read from their files as they are viewed
    files = [find_irispy_test_file(irispy_test_files, SNS.format(name)) for name in SNS_FILES]
    sns = quicklook(app, [*raster_data(files[:1], ["Si IV 1403"]), *map(image_data, files[1:])])
    lead(sns["sji"][0])
    sns["sji"][0].state.slices = (2, 0, 0)
    qtbot.waitUntil(lambda: " · Δt " in readout(sns["map"]))  # the raster follows
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(iris_tree))
    monkeypatch.setattr(QtIRISImporter, "exec", load)
    browse_iris(app.session, app.data_collection)
    link_iris(app.session, app.data_collection)  # its AIA cutout too, which the browser leaves to the menu entry
    stack = app.viewers[-1]
    shift(monkeypatch, sns["map"].state.reference_data, app.data_collection, (1.5, -2.25))
    shift(monkeypatch, stack[0].state.reference_data, app.data_collection, (-0.5, 0.75))
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: ("5", True))
    sns["map"].toolbar.tools["solar:band"].activate()  # a band of five wavelengths
    sns["sji"][1].layers[0].state.cmap = cmlist["irissji1400"]
    stack[0].layers[0].state.cmap = colormaps["viridis"]
    sns["spectrum"].state.x_display_unit = "km / s"
    [spectrum, *_] = [viewer for viewer in stack if isinstance(viewer, ProfileViewer)]
    spectrum.state.x_display_unit = "nm"
    session = tmp_path / "first.glu"
    app.save_session(str(session), absolute_paths=False)
    restored = []
    for name in ("again.glu", "third.glu"):
        opened = restore(qtbot, monkeypatch, session)
        restored.append(opened)
        session = tmp_path / name
        opened.save_session(str(session), absolute_paths=False)
    for opened in restored:
        assert opened.tab_names == app.tab_names
        for data, expected in zip(opened.data_collection, app.data_collection, strict=True):
            assert data.label == expected.label
            assert_same_coordinates(data.coords, expected, stride=7)  # inverting every pixel takes 25 s
            assert [data.get_component(cid).units for cid in data.main_components] == [
                expected.get_component(cid).units for cid in expected.main_components
            ]
            assert data.style.preferred_cmap.name == expected.style.preferred_cmap.name
            missing = set(expected.meta) - set(data.meta)
            if isinstance(expected, LazyData):  # irispy's, which its files give again
                assert type(data.meta) is type(expected.meta)
                assert not missing
            else:  # glue's dict, without irispy's Time and SkyCoord, of which bursts and calibration make irispy's
                assert missing <= {"FUV start time", "exposure FOV center"}
            for key, value in data.meta.items():
                if isinstance(expected.meta[key], u.Quantity):
                    assert value.unit == expected.meta[key].unit
                np.testing.assert_array_equal(value, expected.meta[key])
        # iris_tree's scans share a time, so the scans the stack's links give are checked by
        # test_a_session_restores_the_links_link_hpc_gives_a_stack_and_a_map
        assert links(opened.data_collection) == links(app.data_collection)
        assert link_hpc(opened.data_collection) == []
        assert shown(opened) == shown(app)
    for tab in (1, 2):  # each quicklook, shown, and then dragged on with the Pixel tool on its map
        for application in (app, *restored):
            application.tab_widget.setCurrentIndex(tab)
        for drag in (False, True):
            if drag:
                before = responses(app, tab)[0]
                for application in (app, *restored):
                    panel = application.viewers[tab][0]
                    panel.toolbar.active_tool = "image:point_selection"
                    for name, x in [("button_press", 0), ("motion_notify", 1), ("button_release", 2)]:
                        mouse(panel, f"{name}_event", x, 1 + x)
                qtbot.waitUntil(lambda: responses(app, tab)[0] != before)  # the drag reaches the panels
            for opened in restored:  # once its coordinator has synced it
                qtbot.waitUntil(lambda: responses(opened, tab)[0] == responses(app, tab)[0])
                for got, expected in zip(responses(opened, tab)[1], responses(app, tab)[1], strict=True):
                    np.testing.assert_allclose(got, expected, rtol=1e-12)


# glue averages the band over the NaN fill too, which numpy warns about
@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")
def test_a_restored_wavelength_band_is_on_and_follows_its_slider(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(app, [raster, sji])
    app.tab_widget.setCurrentIndex(0)  # and an Image viewer, which glue restores with its state, before its tools
    plain = app.new_data_viewer(ImageViewer, data=raster)
    plain.state.x_att = raster.pixel_component_ids[0]
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: ("5", True))
    for viewer in (viewers["map"], plain):
        viewer.toolbar.tools["solar:band"].activate()  # a band of five wavelengths
    app.save_session(str(tmp_path / "band.glu"), absolute_paths=False)
    restored = restore(qtbot, monkeypatch, tmp_path / "band.glu")
    for viewer in (restored.viewers[-1][0], restored.viewers[0][0]):
        assert viewer.toolbar.tools["solar:band"].checked  # as the View menu's check mark says
        slide(viewer, 2, 10)
        band = viewer.state.slices[2]
        assert (band.slice, band.center) == (slice(8, 13), 10)


def plugin_action(app, label):
    """The entry ``label`` of ``app``'s Plugins menu."""
    return next(action for action in app._actions["plugins"] if action.text() == label)


def test_a_quicklook_kept_as_glue_quits_restores_from_the_menu(qtbot, monkeypatch, tmp_path, iris_tree):
    def load(dialog):
        scanned(qtbot, dialog)
        _row(dialog, OBS_A[2]).setCheckState(0, Qt.Checked)
        dialog.stack.setChecked(True)
        load_selected(qtbot, dialog)
        return QDialog.Accepted

    monkeypatch.setattr(glue.config, "CFG_DIR", str(tmp_path / ".glue"))  # glue's settings folder, not the user's
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda parent, title, text: told.append(text))
    glue_solar.setup()
    # qtbot is given only the window left open: glue-qt deletes a window as it closes, with its dialogs, and pytest-qt
    # cannot close a deleted one
    app = GlueApplication()
    monkeypatch.setattr(app, "report_error", lambda message, detail: pytest.fail(detail))  # not glue's modal dialog
    plugin_action(app, "Restore last session").trigger()
    assert told == ["No session kept yet: glue-solar keeps one as glue quits with data."]
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(iris_tree))
    monkeypatch.setattr(QtIRISImporter, "exec", load)
    browse_iris(app.session, app.data_collection)  # a quicklook of its slit-jaw image and two stacked windows
    panels = panels_list(app)
    tick(panels, entries(panels)[1][0], on=False)  # its first panel off
    app.viewers[-1][0].toolbar.actions["solar:per_frame_limits"].trigger()  # which glue alone cannot restore
    qtbot.waitUntil(lambda: not panels._timer.isActive())
    expected = app.tab_names, [[type(viewer) for viewer in tab] for tab in app.viewers]
    labels, shown = [data.label for data in app.data_collection], entries(panels)
    app.show()
    app.close()  # as File → Quit does
    records = json.loads((tmp_path / ".glue" / "glue-solar-last-session.glu").read_text())
    paths = [record["path"] for record in records.values() if "LoadLog" in record["_type"]]
    assert len(paths) == len(labels)
    assert all(map(os.path.isabs, paths))  # its files, wherever glue starts
    fresh = GlueApplication()
    plugin_action(fresh, "Restore last session").trigger()
    restored = fresh._new_application  # as File → Open Session gives it, closing ``fresh``
    qtbot.addWidget(restored)
    monkeypatch.setattr(restored, "report_error", lambda message, detail: pytest.fail(detail))
    assert (restored.tab_names, [[type(viewer) for viewer in tab] for tab in restored.viewers]) == expected
    assert [data.label for data in restored.data_collection] == labels
    assert entries(panels_list(restored)) == shown  # its Panels list, beside its Point window
    assert restored.viewers[-1][0].toolbar.tools["solar:per_frame_limits"].checked


def test_a_path_saved_before_paths_py_opens():
    assert glue_solar.tools.PathData is PathData  # as those sessions name it


def test_the_last_session_with_a_path_diagram_restores_twice_alike(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(glue.config, "CFG_DIR", str(tmp_path))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: QMessageBox.Ok)  # glue's Confirm Close
    glue_solar.setup()
    app = GlueApplication()  # not given to qtbot, which cannot close it once glue-qt has deleted it as it closed
    cube = Data(x=np.arange(24.0).reshape(2, 3, 4), label="cube")
    app.data_collection.append(cube)
    x, y = cube.pixel_component_ids[2], cube.pixel_component_ids[1]
    app.data_collection.append(PathData(cube, x, np.array([0.0, 3.0]), y, np.array([0.0, 2.0]), label="path"))
    cube.meta["note"] = "x" * 5_000_000  # as much as the links of a repeated raster of 1230 scans
    app.show()
    app.close()  # as File → Quit does
    assert (tmp_path / "glue-solar-last-session.glu").exists()
    app = GlueApplication()
    app.data_collection.append(Data(x=np.ones(3), label="replaced"))
    app.show()
    for _ in range(2):  # each closing the window it replaces, which keeps no session
        plugin_action(app, "Restore last session").trigger()
        app = app._new_application
        assert [data.label for data in app.data_collection] == ["cube", "path"]
    qtbot.addWidget(app)


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("entry", ["quicklook", "open", "last"])
def test_glue_says_what_it_opens_before_it_is_held_and_no_longer_once_open(
    qtbot, monkeypatch, tmp_path, sns, entry, fails
):
    # its window froze for seconds, and said nothing
    monkeypatch.setattr(glue.config, "CFG_DIR", str(tmp_path))
    glue_solar.setup()
    app = GlueApplication()  # not given to qtbot, as above
    sessions = [str(tmp_path / name) for name in ("mine.glu", "glue-solar-last-session.glu")]
    for path in sessions:
        app.save_session(path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: (sessions[0], ""))
    app.show()
    bar, painted, said, held = app.statusBar(), [], [], []

    class Paints(QObject):
        def eventFilter(self, bar, event):
            if event.type() == QEvent.Paint:
                painted.append(bar.currentMessage())
            return False

    paints = Paints()  # which Qt does not keep
    bar.installEventFilter(paints)
    bar.messageChanged.connect(said.append)
    module, name = (glue_patches, "_original_restore_session") if entry != "quicklook" else (glue_solar.quicklook, "_fill")
    opens = getattr(module, name)

    def hold(*args, **kwargs):
        held.append((painted[-1:], QApplication.overrideCursor().shape()))
        if fails:
            raise ValueError("failed")
        return opens(*args, **kwargs)

    monkeypatch.setattr(module, name, hold)
    function, text = {
        "quicklook": (lambda: quicklook(app, list(sns)), "the quicklook of IRIS 3620258102"),
        "open": (app._restore_session, "the session mine.glu"),
        "last": (lambda: glue_solar.restore_last_session(app.session, None), "the session glue-solar-last-session.glu"),
    }[entry]
    with pytest.raises(ValueError, match="failed") if fails else nullcontext():
        function()
    qtbot.addWidget(getattr(app, "_new_application", app))
    assert held == [([f"Opening {text}…"], Qt.WaitCursor)]
    assert said[-1] == ""
    assert QApplication.overrideCursor() is None


@pytest.mark.parametrize("fails", [False, True])
def test_a_run_that_outlives_its_window_adds_and_raises_nothing(qtbot, monkeypatch, fails):
    glue_solar.setup()
    app = GlueApplication()  # not given to qtbot, as above
    collection, go = app.data_collection, threading.Event()
    collection.append(Data(x=np.ones(3), label="x"))

    def compute():
        go.wait(60)
        if fails:
            raise ValueError("failed")
        return Data(label="result", x=np.ones((2, 2)))

    analysis.start(collection, "Computing…", "Could not compute", compute, view=True)
    new = app._reset_session()  # as Open Session and 'Restore last session' replace it
    qtbot.addWidget(new)
    go.set()
    qtbot.waitUntil(lambda: not _RUNNING and not RUNNING)  # an error in a slot fails the test
    assert len(collection) == 0  # let go as its window went, and no result added
    assert len(new.data_collection) == 0


@pytest.mark.parametrize(
    "kind", ["empty", "values over 1 MB", "over 10 MB", "unserializable", "unwritable", "unsaid", "per-frame limits"]
)
def test_a_session_glue_cannot_keep_leaves_the_last_one_and_shows_why(qtbot, monkeypatch, tmp_path, kind):
    monkeypatch.setattr(glue.config, "CFG_DIR", str(tmp_path))
    last = tmp_path / "glue-solar-last-session.glu"
    last.write_text("the session before")
    glue_solar.setup()
    app = GlueApplication()  # not given to qtbot, which cannot close it once glue-qt has deleted it as it closed
    values = {
        "values over 1 MB": np.random.default_rng(0).random(150_000),  # 1.2 MB of values, not encoded
        "over 10 MB": np.ones(3),
        "unserializable": da.ones(3),  # as data regridded on time from data read as they are viewed
        "unwritable": np.ones(3),
        "unsaid": np.ones(3),
        "per-frame limits": np.ones((3, 4, 5)),
    }
    if kind in values:
        app.data_collection.append(Data(x=values[kind], label="x"))
    if kind == "over 10 MB":  # as links that hold a number for each of many scans
        app.data_collection[0].meta["note"] = "x" * 10_000_000
    if kind == "per-frame limits":
        viewer = app.new_data_viewer(ImageViewer, data=app.data_collection[0])
        viewer.toolbar.actions["solar:per_frame_limits"].trigger()
    if kind in ("unwritable", "unsaid"):

        def replace(*args):
            raise PermissionError("read-only") if kind == "unwritable" else NotImplementedError

        monkeypatch.setattr(os, "replace", replace)
    export = "To keep such work, press Cancel and choose File → Export Session"
    failed = f"glue could not save it: %s. {export}, or, where that fails too, File → Export Data/Subsets for each dataset."
    reasons = {
        "values over 1 MB": f"its datasets hold 1.2 MB of values not in files, over 1 MB. {export}.",
        "over 10 MB": f"it takes 10.0 MB, over 10 MB. {export}.",
        "unserializable": failed % f"Don't know how to serialize {values['unserializable']!r} of type {da.Array}",
        "unwritable": failed % "read-only",
        "unsaid": failed % "NotImplementedError()",
        "per-frame limits": "'Per-frame limits' is on in an Image viewer outside a quicklook, and glue cannot open "
        "such a session. To keep it, press Cancel and turn that off.",
    }
    told, answers = [], [QMessageBox.Cancel, QMessageBox.Ok]
    monkeypatch.delenv("GLUE_TESTING")  # glue-solar and glue-qt ask nothing while testing

    def answer(box):
        told.append(box.text())
        assert box.standardButtons() == QMessageBox.Ok | QMessageBox.Cancel
        assert box.defaultButton() is box.button(QMessageBox.Cancel)
        assert ("Traceback" in box.detailedText()) == (kind[:2] == "un")
        return answers.pop(0)

    monkeypatch.setattr(QMessageBox, "exec", answer)
    app.show()
    assert app.close() is (kind == "empty")
    if kind in reasons:  # canceled: glue stays, whole
        assert app.isVisible()
        assert [[type(viewer) for viewer in tab] for tab in app.viewers] == [[ImageViewer] * (kind[0] == "p")]
        assert app.close()
    assert [path.name for path in tmp_path.glob("*.glu")] == [last.name]  # nor a temporary file
    assert last.read_text() == "the session before"
    assert told == ([f"This session was not kept: {reasons[kind]} OK quits without it."] * 2 if kind in reasons else [])


def test_a_session_exported_or_opened_since_its_last_change_quits_without_a_question(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(glue.config, "CFG_DIR", str(tmp_path / ".glue"))
    asked = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: asked.append(box) or QMessageBox.Cancel)
    monkeypatch.delenv("GLUE_TESTING")  # glue-solar and glue-qt ask nothing while testing
    path = str(tmp_path / "session.glu")
    monkeypatch.setattr(compat, "getsavefilename", lambda **kwargs: (path, "Glue Session with absolute paths"))
    glue_solar.setup()
    app = GlueApplication()  # not given to qtbot, as above
    app.data_collection.append(Data(x=np.random.default_rng(0).random(150_000), label="x"))  # 1.2 MB of values
    app.show()
    assert not app.close()
    app._choose_save_session()  # File → Export Session
    app.data_collection.new_subset_group("work", app.data_collection[0].id["x"] > 0.5)
    assert not app.close()
    app._choose_save_session()
    assert app.close()
    app = GlueApplication.restore_session(path)
    assert app.close()
    assert len(asked) == 2
