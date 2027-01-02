"""
'IRIS: detect UV bursts…', on irispy's burst test files, int16 copies of its test raster and irispy-data files: what glue
gets of irispy's labels and events, of a scan or a stack.
"""

import gc
import weakref

import irispy.bright_events
import numpy as np
import pytest
from glue.core import Data
from glue.core.subset import RangeSubsetState
from glue_qt.viewers.table import TableViewer
from glue_qt.viewers.table.data_viewer import DataTableModel
from irispy.bright_events import find_bright_image_events, find_bright_spectral_events
from irispy.io import read_raster, read_sji
from irispy.sji import SJICube
from qtpy import QtCore, QtWidgets

import astropy.units as u

from glue_solar import glue_patches
from glue_solar.conftest import SCAN, find_irispy_test_file
from glue_solar.linking import keep_hpc_linked, link_hpc
from glue_solar.regrid import rebin
from glue_solar.sources import analysis
from glue_solar.sources.bursts import si_iv_bursts, sji_bursts
from glue_solar.sources.calibration import remove_dust
from glue_solar.sources.loaders import iris
from glue_solar.sources.loaders.iris import image_data, raster_data
from glue_solar.tests.helpers import answer, refused, run_action
from glue_solar.tests.test_lazy import SJI

ACTION = "IRIS: detect UV bursts…"
# irispy's cutouts of 4000005156's Si IV 1403 and 4000255147's SJI 1400, stored as int16: lazy in glue
SI_IV = "iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits"
SJI_1400 = "iris_l2_20130902_163935_4000255147_SJI_1400_t000.fits"
# irispy's columns of the brightest pixel of each, after its own
POSITION = ["time", "coordinate.Tx", "coordinate.Ty", "intensity"]


def run(app, qtbot, data, count, repeat=""):
    """
    Trigger the action on ``data``; returns the two datasets it adds, the status bar then saying ``count`` bursts, of
    the ``repeat``, as '_01', of a run before.
    """
    status, said = f"Detecting UV bursts in {data.label}…", f"{data.label} bursts{repeat}: {count} bursts"
    return run_action(app, qtbot, data, ACTION, status, said, added=2)


def assert_irispys(labels, table, direct, events):
    """``labels`` and ``table`` are irispy's ``direct`` labels and ``events``."""
    np.testing.assert_array_equal(labels["label"], direct.data)
    assert table.size == len(events)
    for name, column in events.columns.items():
        if name == "coordinate":
            np.testing.assert_array_equal(table["coordinate.Tx"], column.Tx.to_value(u.arcsec))
            np.testing.assert_array_equal(table["coordinate.Ty"], column.Ty.to_value(u.arcsec))
        elif name == "time":
            np.testing.assert_array_equal(table["time"], column.utc.to_value("datetime64"))
        else:
            np.testing.assert_array_equal(table[name], getattr(column, "value", column))
            assert table.get_component(name).units == str(getattr(column, "unit", None) or "")


def test_a_raster_window_gives_irispys_labels_and_events_linked_and_the_labels_in_a_viewer(
    app, qtbot, monkeypatch, irispy_test_files
):
    path = find_irispy_test_file(irispy_test_files, SI_IV)
    [raster] = raster_data([path])
    collection = app.data_collection
    collection.append(raster)
    opened = answer(monkeypatch, threshold=" 40 ")
    labels, table = run(app, qtbot, raster, 3)
    assert opened == [{"threshold": "", "velocity_range": 50.0, "median_factor": 10.0}]
    [[viewer]] = app.viewers  # glue's Image viewer of the labels, none of the table
    assert viewer.state.layers[0].attribute is labels.main_components[0]
    cube = read_raster(path)["Si IV 1403"][0]
    direct, events = find_bright_spectral_events(cube, threshold=40 * u.DN / u.s)
    assert_irispys(labels, table, direct, events)
    assert (labels.label, table.label) == (f"{raster.label} bursts", f"{raster.label} burst events")
    assert labels.meta == {
        "OBSID": raster.meta["OBSID"],
        "STARTOBS": raster.meta["STARTOBS"],
        "bursts_threshold": 40.0,
        "bursts_velocity_range": 50.0,
        "bursts_median_factor": 10.0,
    }
    # with the offset its coordinates include, and the datasets whose shifts move them
    assert table.meta == {**labels.meta, "pointing_offset": [0.0, 0.0], "pointing_follows": [labels.uuid, raster.uuid]}
    assert [cid.label for cid in table.main_components] == ["label", "scan", "n_pixels", "step", "slit_row", *POSITION]
    # on the raster's steps and slit pixels, their helioprojective coordinates linked with the others'
    assert labels.shape == raster.shape[:2]
    for cid, raster_cid in zip(labels.world_component_ids, raster.world_component_ids):
        np.testing.assert_allclose(labels[cid], raster[raster_cid, (..., 0)], rtol=0, atol=1e-9)
    assert link_hpc(collection) == []
    # the typed velocities and the median test off
    answer(monkeypatch, threshold="40", velocity_range=30.0, median_factor=0.0)
    labels, table = run(app, qtbot, raster, 6, "_01")
    assert (labels.meta["bursts_velocity_range"], labels.meta["bursts_median_factor"]) == (30.0, None)
    speeds = [-30, 30] * u.km / u.s
    direct, events = find_bright_spectral_events(
        cube, threshold=40 * u.DN / u.s, velocity_range=speeds, max_mean_to_median=None
    )
    assert_irispys(labels, table, direct, events)
    # 'IRIS: shift pointing…' moves the table's coordinates as the map's
    raster.coords.pointing_offset = (5.0, -3.0)
    shifted = si_iv_bursts(raster, 40, 30.0, None)[1]
    np.testing.assert_allclose(shifted["coordinate.Tx"], table["coordinate.Tx"] + 5, rtol=0, atol=1e-9)
    np.testing.assert_allclose(shifted["coordinate.Ty"], table["coordinate.Ty"] - 3, rtol=0, atol=1e-9)
    raster.coords.pointing_offset = (0.0, 0.0)
    # irispy's threshold, left blank, which finds none here
    answer(monkeypatch)
    labels, table = run(app, qtbot, raster, 0, "_02")
    direct, events = find_bright_spectral_events(cube)
    assert_irispys(labels, table, direct, events)
    assert labels.meta["bursts_threshold"] == events.meta["threshold"].value


def test_the_event_table_opens_in_a_table_viewer(app, irispy_test_files):
    installed = DataTableModel.get_filter_mask is glue_patches.get_filter_mask
    assert installed == glue_patches.needs_table_time_workaround()  # probes glue-qt's own method
    assert not glue_patches.needs_table_time_workaround(glue_patches.get_filter_mask)
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SI_IV)])
    _, table = si_iv_bursts(raster, threshold=40)
    app.data_collection.append(table)
    # glue-qt 0.4.2 alone: "argument of type 'numpy.datetime64' is not iterable"
    viewer = app.new_data_viewer(TableViewer, data=table)
    model = viewer.model
    column = [cid.label for cid in model.columns].index("time")

    def shown():
        return [model.data(model.index(row, column), QtCore.Qt.DisplayRole) for row in range(model.rowCount())]

    times = [str(time) for time in table["time"]]  # numpy's ISO times, to the nanosecond
    assert shown() == times
    model.sort(column, QtCore.Qt.DescendingOrder)
    assert shown() == sorted(times, reverse=True)
    # the search box, on the time column, finds the text of the times shown
    assert viewer.state.filter_att is table.id["time"]
    viewer.state.filter = times[1][11:19]
    assert shown() == [times[1]]
    viewer.state.regex = True
    viewer.state.filter = f"{times[0]}|{times[2]}"
    assert shown() == sorted([times[0], times[2]], reverse=True)
    viewer.state.filter = ""
    # a range of times, as the "Current exposure" of the dataset leading the time gives, highlights their rows
    lo, hi = np.sort(table["time"])[[1, -1]]
    app.data_collection.new_subset_group("later", RangeSubsetState(lo, hi, table.id["time"]))
    rows = range(model.rowCount())
    highlighted = [model.data(model.index(row, column), QtCore.Qt.BackgroundRole) is not None for row in rows]
    assert highlighted == [time > min(times) for time in shown()]


def assert_each_scans(labels, table, paths, **parameters):
    """
    ``labels`` and ``table`` of a stack are those of each scan of ``paths`` loaded alone, the labels numbered on
    through the scans and ``scan`` the scan, and its threshold each scan's within 0.2%.
    """
    count = 0
    for k, path in enumerate(paths):
        [scan] = raster_data([path], ["Si IV 1403"])
        alone, events = si_iv_bursts(scan, **parameters)
        # irispy's, at the stack's first date rather than the scan's own: the effective area, which scales it, changes
        # by at most 0.12% in 10 hours
        assert labels.meta["bursts_threshold"] == pytest.approx(alone.meta["bursts_threshold"], rel=2e-3, abs=0)
        np.testing.assert_array_equal(labels["label"][k], np.where(alone["label"] > 0, alone["label"] + count, 0))
        for maps, at in ((labels, k), (alone, ...)):
            np.testing.assert_array_equal(maps["Time"][at], scan["Time"][..., 0])
        rows, shifted = table["scan"] == k, {"label": events["label"] + count, "scan": np.full(events.size, k)}
        for cid in events.main_components:
            expected = shifted.get(cid.label, events[cid])
            np.testing.assert_array_equal(table[cid.label][rows], expected, err_msg=cid.label)
        count += events.size
    assert table.size == count


def test_a_stack_gives_each_scans_labels_and_events(app, qtbot, monkeypatch, stack_paths):
    """
    A lazy stack of 3860258481's three scans gives the labels and events of each scan loaded alone, numbered on
    through the scans, irispy's threshold at the stack's first date; the status bar counts them all.
    """
    [stack] = raster_data(stack_paths, ["Si IV 1403"], stack=True)
    collection = app.data_collection
    collection.append(stack)
    keep_hpc_linked(collection)
    answer(monkeypatch, threshold="5", median_factor=0.0)
    labels, table = run(app, qtbot, stack, 12)
    assert labels.shape == stack.shape[:-1]
    assert sorted(set(table["scan"])) == [0, 1, 2]
    assert link_hpc(collection) == []
    assert labels.meta["bursts_threshold"] == 5.0
    assert_each_scans(labels, table, stack_paths, threshold=5, median_factor=None)
    # irispy's threshold, from the effective area at the stack's DATE_OBS, its first scan's
    labels, table = si_iv_bursts(stack)
    [first] = raster_data(stack_paths[:1], ["Si IV 1403"])
    assert labels.meta["bursts_threshold"] == si_iv_bursts(first)[0].meta["bursts_threshold"]
    assert_each_scans(labels, table, stack_paths)


def test_a_rebinned_window_gives_bursts_at_its_own_exposure_times(irispy_test_files):
    """Rebinned by 2 along its 64 steps: irispy takes the 32 bins' exposure times, not its copied meta's 64."""
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SI_IV)])
    binned = rebin(raster, (2, 2, 1))
    seconds = binned[binned.id["Exposure time"], (slice(None), 0, 0)]  # the mean of each bin's
    np.testing.assert_array_equal(iris._irispy_meta(binned)["exposure time"].to_value(u.s), seconds)
    labels, table = si_iv_bursts(binned, threshold=40)
    assert (labels.shape, table.size) == (binned.shape[:2], 1)


def test_a_slit_jaw_image_gives_irispys_labels_and_events_on_its_coordinates(
    app, qtbot, monkeypatch, irispy_test_files
):
    path = find_irispy_test_file(irispy_test_files, SJI_1400)
    sji = image_data(path)
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SI_IV)])
    collection = app.data_collection
    collection.extend([raster, sji])
    keep_hpc_linked(collection)
    opened = answer(monkeypatch)
    given = []  # to irispy: slabs of frames, not all at once
    with monkeypatch.context() as patch:
        patch.setattr(analysis, "SLAB", 2 * sji.shape[1] * sji.shape[2])
        patch.setattr(
            irispy.bright_events,
            "find_bright_image_events",
            lambda cube, **kwargs: given.append(cube.shape[0]) or find_bright_image_events(cube, **kwargs),
        )
        labels, table = run(app, qtbot, sji, 26)
    assert given == [2, 1]
    assert opened == [{"sigma_factor": 10.0, "min_pixels": 2}]
    [[viewer]] = app.viewers  # glue's Image viewer of the labels, none of the table
    layer = viewer.state.layers[0]
    assert layer.attribute is labels.main_components[0]
    # every burst white, its label 1 or 26: in grays up to the last label the first were as black as no burst
    assert (layer.v_min, layer.v_max) == (0, 1)
    assert_irispys(labels, table, *find_bright_image_events(read_sji(path)))
    columns = ["label", "frame", "n_pixels", "threshold", "y", "x", *POSITION]
    assert [cid.label for cid in table.main_components] == columns
    assert table.meta == {
        "OBSID": sji.meta["OBSID"],
        "STARTOBS": sji.meta["STARTOBS"],
        "bursts_sigma_factor": 10.0,
        "bursts_min_pixels": 2,
        "pointing_offset": [0.0, 0.0],
        "pointing_follows": [labels.uuid, sji.uuid],
    }
    # the slit-jaw image's coordinates, times and per-frame pointing, its helioprojective ones linked
    assert labels.coords._wcs is sji.coords._wcs
    np.testing.assert_array_equal(labels["Time"], sji["Time"])
    assert {key: labels.meta[key] for key in ("INSTRUME", "TWAVE1", "bursts_sigma_factor")} == {
        "INSTRUME": "SJI",
        "TWAVE1": 1400,
        "bursts_sigma_factor": 10.0,
    }
    np.testing.assert_array_equal(labels.meta["xcenix"], sji.meta["xcenix"])
    assert link_hpc(collection) == []
    linked = {cid for link in collection.links for cid in (link.get_to_id(), *link.get_from_ids())}
    assert set(labels.world_component_ids[1:]) <= linked
    # the typed threshold and fewest pixels
    answer(monkeypatch, sigma_factor=12.5, min_pixels=1)
    labels, table = run(app, qtbot, sji, 20, "_01")
    cube = read_sji(path)
    assert_irispys(labels, table, *find_bright_image_events(cube, sigma_factor=12.5, min_pixels=1))
    # a dust-removed one, whose meta is no longer irispy's
    dust = remove_dust(sji)
    collection.append(dust)
    answer(monkeypatch)
    labels, table = run(app, qtbot, dust, 26)
    values = dust[dust.main_components[0]]
    clean = SJICube(values, cube.wcs, unit=cube.unit, mask=np.isnan(values), meta=cube.meta)
    assert_irispys(labels, table, *find_bright_image_events(clean))


def test_each_slab_of_a_slit_jaw_image_is_freed_before_the_next(monkeypatch, irispy_test_files):
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI_1400))
    cubes, kept = [], []

    def find(cube, **kwargs):
        kept.append(sum(ref() is not None for ref in cubes))
        found = find_bright_image_events(cube, **kwargs)
        cubes.extend([weakref.ref(cube), weakref.ref(found[0])])
        return found

    monkeypatch.setattr(analysis, "SLAB", 1)  # a frame a slab
    monkeypatch.setattr(irispy.bright_events, "find_bright_image_events", find)
    gc.disable()  # else it may free them too
    try:
        sji_bursts(sji)
    finally:
        gc.enable()
    assert kept == [0] * len(sji["Time"])


def test_refusals_and_errors_show_why(app, monkeypatch, irispy_test_files):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SI_IV)])
    [c_ii] = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["C II 1336"])
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI.replace("1400", "1330")))
    plain = Data(label="plain", x=np.zeros((3, 4, 5)))
    [bursts, _] = sji_bursts(image_data(find_irispy_test_file(irispy_test_files, SJI)))  # with its image's meta
    collection = app.data_collection
    collection.extend([raster, c_ii, sji, plain, bursts])
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    tree = app._layer_widget
    action = tree._actions[ACTION]
    opened = answer(monkeypatch)
    for data in (c_ii, sji, plain, bursts):
        tree.ui.layerTree.set_selected_layers([data])
        refused(action)
    assert opened == []  # refused before asking
    for typed in ({"threshold": "Si IV"}, {"threshold": "-5"}, {"threshold": "0"}, {"velocity_range": 0.1}):
        answer(monkeypatch, **typed)
        tree.ui.layerTree.set_selected_layers([raster])
        action.trigger()
    titles = ["Could not detect UV bursts"] * 4 + ["Could not apply the settings"] * 4
    assert [text.split("\n", 1)[0] for text in shown] == titles
    assert [text.split("\n", 1)[1] for text in shown] == [
        f"No wavelength of {c_ii.label} (1332.73 to 1336.88 Å) lies within 50.0 km / s of Si IV 1402.77 Å.",
        f"{sji.label} is not a 1400 Å slit-jaw image, in which irispy finds UV bursts.",
        "plain is not an IRIS raster window or slit-jaw image.",
        f"{bursts.label} is not an IRIS slit-jaw image.",
        *(f"'{text}' is not a threshold in DN / s, above 0, such as 500." for text in ("Si IV", "-5", "0")),
        f"No wavelength of {raster.label} (1402.50 to 1403.04 Å) lies within 0.1 km / s of Si IV 1402.77 Å.",
    ]
    # Cancel adds nothing
    answer(monkeypatch, accept=False)
    action.trigger()
    assert not iris._RUNNING  # no thread started
    assert len(collection) == 5


@pytest.mark.remote_data
def test_a_full_si_iv_window_and_slit_jaw_image_give_irispys_bursts(irispy_data):
    """4000005156's full Si IV 1403 and the first 50 full-size frames of 4000255147's SJI 1400, both lazy."""
    path = irispy_data("iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz")
    [raster] = raster_data([path])
    direct = find_bright_spectral_events(read_raster(path)["Si IV 1403"][0], threshold=40 * u.DN / u.s)
    assert_irispys(*si_iv_bursts(raster, threshold=40), *direct)
    path = irispy_data("iris_l2_20130902_163935_4000255147_SJI_1400_t000_f050.fits.gz")
    assert_irispys(*sji_bursts(image_data(path)), *find_bright_image_events(read_sji(path)))
