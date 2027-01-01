"""
Lazily loaded IRIS data, on int16 copies of irispy's test files: Level 2 files store int16 with BSCALE and BZERO,
while irispy's test files hold float32.
"""

import gzip
import re
import warnings
from itertools import combinations

import dask
import dask.array as da
import numpy as np
import pytest
from glue.core.component import Component
from glue.core.component_id import ComponentID
from glue.core.component_link import ComponentLink
from glue.core.data import Data
from glue.core.data_collection import DataCollection
from glue.core.exceptions import IncompatibleAttribute
from glue.core.parse import ParsedCommand, ParsedComponentLink
from glue.core.subset import RangeSubsetState, SliceSubsetState
from glue.core.util import facet_subsets
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue.viewers.image.state import AggregateSlice
from matplotlib.backend_bases import KeyEvent

from astropy.io import fits

from glue_solar.conftest import BSCALE, BZERO, find_irispy_test_file, int16_copy, int16_raster_copy, later_scan
from glue_solar.sources.loaders import iris, lazy
from glue_solar.sources.loaders.iris import image_data, iris_data, raster_data
from glue_solar.sources.loaders.lazy import LazyData, RawComponent, RawStack, allow_open_files, fill_mask

RASTER = "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits"
SJI = "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits"
WINDOW = 5  # Si IV 1403, which holds missing data


def zero_exposure(path, step):
    """``path`` with the FUV or slit-jaw exposure time of ``step`` 0 s, as 3610108077 records its Si IV step 157."""
    with fits.open(path, mode="update") as hdulist:
        aux = hdulist[-2]  # before the Level 1 file names
        aux.data[step, aux.header["EXPTIMES" if "EXPTIMES" in aux.header else "EXPTIMEF"]] = 0
    return path


@pytest.fixture
def int16_raster(tmp_path, irispy_test_files):
    return int16_raster_copy(find_irispy_test_file(irispy_test_files, RASTER), tmp_path / RASTER)


def expected(path, hdu):
    """What eager loading gives: astropy's scaled values, with the missing codes -200 and -199 NaN."""
    values = fits.getdata(path, hdu)
    values[np.isin(values, (-200, -199))] = np.nan
    return values


def lazy_data(raw, label="raw"):
    """A dataset of ``raw`` and its mask, as the loader builds it."""
    data = LazyData(label=label)
    cid = data.add_component(RawComponent(raw, BSCALE, BZERO, (-200, -199)), label)
    data.add_component_link(ComponentLink([cid], ComponentID(f"{label} mask", parent=data), using=fill_mask))
    return data, cid, data.id[f"{label} mask"]


def raw_of(path, hdu):
    with fits.open(path, memmap=True, do_not_scale_image_data=True) as hdulist:
        return hdulist[hdu].data


class Reads:
    """``raw``, counting its reads and the values they return."""

    def __init__(self, raw):
        self.raw, self.shape, self.ndim, self.dtype, self.read, self.reads = raw, raw.shape, raw.ndim, raw.dtype, 0, 0

    def __getitem__(self, key):
        values = self.raw[key]
        self.read += np.size(values)
        self.reads += 1
        return values


def test_views_scale_only_what_they_select(int16_raster):
    raw, oracle = raw_of(int16_raster, WINDOW), expected(int16_raster, WINDOW)
    assert raw.dtype == ">i2"
    assert np.isnan(oracle).sum() > 1000
    assert (oracle == -199.5).any()
    for raw, oracle in ((raw, oracle), (raw[::-1], oracle[::-1])):  # a negative step, as irispy flips V34 rasters
        reads = Reads(raw)
        data, cid, mask = lazy_data(reads)
        n, ny, nl = data.shape
        index = np.arange(min(ny, nl))
        views = [
            (2,),
            (slice(None), 7),
            (slice(None), slice(None), nl // 2),
            (1, 2, 3),
            (slice(1, 5, 2), slice(None, None, -3)),
            (index % n, index, index),
            (oracle > 10,),
        ]
        for view in views:
            reads.read = 0
            values = data[cid, view]
            assert reads.read == oracle[view].size
            assert values.dtype == np.float32
            np.testing.assert_array_equal(values, oracle[view])
            assert data[mask, view].dtype == np.uint8
            np.testing.assert_array_equal(data[mask, view], np.isnan(oracle[view]))
        np.testing.assert_array_equal(data.get_component(cid).data, oracle)  # the whole component, through dask
        eager = Data(values=oracle, mask=np.isnan(oracle).view(np.uint8), label="eager")
        for bounds in ([(0, n - 1, n), (0, ny - 1, ny), nl // 2], [n // 2, (0, ny - 1, 13), (0, nl - 1, 7)]):
            for cids in ((cid, eager.id["values"]), (mask, eager.id["mask"])):
                buffers = [d.compute_fixed_resolution_buffer(bounds, target_cid=c) for d, c in zip((data, eager), cids)]
                np.testing.assert_array_equal(*buffers)


def test_color_limits_count_every_raw_value(int16_raster):
    data, cid, _ = lazy_data(raw_of(int16_raster, WINDOW))
    oracle = expected(int16_raster, WINDOW)
    # exactly what glue computes from every value of eager data: glue's 99.5% and 90% presets, and the median
    for percentile in (0.25, 5.0, 50.0, 99.75):
        exact = np.nanpercentile(oracle, percentile)
        assert data.compute_statistic("percentile", cid, percentile=percentile, random_subset=10000) == exact
    assert data.compute_statistic("minimum", cid, random_subset=10000) == np.nanmin(oracle) == -199.75
    assert data.compute_statistic("maximum", cid, random_subset=10000) == np.nanmax(oracle)
    positive = oracle[oracle > 0]
    lowest = data.compute_statistic("percentile", cid, percentile=1.0, positive=True, random_subset=10000)
    assert lowest == np.percentile(positive, 1.0)
    # the values of a view too (see the next test); glue's own statistics for anything else: a subset or an axis
    eager = Data(values=oracle, label="eager")
    upper = data.compute_statistic("percentile", cid, percentile=99.75, view=(0,), random_subset=10000)
    assert upper == np.nanpercentile(oracle[0], 99.75)
    first = PixelSubsetState(data, [slice(0, 1), slice(None), slice(None)])
    assert data.compute_statistic("maximum", cid, subset_state=first, random_subset=10000) == np.nanmax(oracle[0])
    within = RangeSubsetState(5, 50, cid)  # a value range, whose mask glue reads through dask
    assert data.compute_statistic("minimum", cid, subset_state=within, random_subset=10000) == oracle[oracle >= 5].min()
    expected_maxima = eager.compute_statistic("maximum", eager.id["values"], axis=(0, 1))
    np.testing.assert_array_equal(data.compute_statistic("maximum", cid, axis=(0, 1)), expected_maxima)
    # NumPy's interpolation between unequal neighbors, in float32 to the last bit (compared as float64, as NumPy
    # compares a float32 with a Python float in float32)
    small, cid, _ = lazy_data(np.array([[[0, 1, 5, -32768]]], np.int16))
    for percentile in (20.0, 80.0):
        exact = float(np.nanpercentile(np.array([7992, 7992.25, 7993.25, np.nan], np.float32), percentile))
        assert small.compute_statistic("percentile", cid, percentile=percentile, random_subset=10000) == exact


def test_color_limits_of_a_slice_count_its_values(int16_raster):
    # per-frame color limits (glue's stretch_global off) of a raster map at one wavelength, a slice subset of more
    # values than the 10,000 glue picks at random: exactly those of every value, as for a view of the same slice
    raw = np.concatenate([raw_of(int16_raster, WINDOW)] * 2, axis=1)
    oracle = np.concatenate([expected(int16_raster, WINDOW)] * 2, axis=1)
    data, cid, _ = lazy_data(raw)
    for wavelength in (1, data.shape[2] // 2):
        view = (slice(None), slice(None), wavelength)
        assert np.isfinite(oracle[view]).sum() > 10000
        for where in ({"subset_state": SliceSubsetState(data, list(view))}, {"view": view}):
            for percentile in (0.25, 99.75):
                limit = data.compute_statistic("percentile", cid, percentile=percentile, random_subset=10000, **where)
                assert limit == np.nanpercentile(oracle[view], percentile)
            assert data.compute_statistic("maximum", cid, random_subset=10000, **where) == np.nanmax(oracle[view])
        # glue's own answers for the slice within a view, and for a slice of another dataset
        both = {"subset_state": SliceSubsetState(data, list(view)), "view": (0,)}
        assert data.compute_statistic("maximum", cid, random_subset=10000, **both) == np.nanmax(oracle[0, :, wavelength])
        with pytest.raises(IncompatibleAttribute):
            data.compute_statistic("maximum", cid, subset_state=SliceSubsetState(Data(x=oracle), list(view)))


def test_color_limits_of_a_large_window_count_evenly_spaced_planes(monkeypatch, int16_raster):
    raw, oracle = raw_of(int16_raster, WINDOW), expected(int16_raster, WINDOW)
    monkeypatch.setattr(lazy, "SAMPLE_BYTES", 3 * raw[0].nbytes)  # three of the 187 steps: the first, middle and last
    data, cid, _ = lazy_data(raw)
    sample = oracle[[0, 93, 186]]
    for percentile in (0.25, 99.75):
        limit = data.compute_statistic("percentile", cid, percentile=percentile, random_subset=10000)
        assert limit == np.nanpercentile(sample, percentile)


def test_color_limits_of_a_derived_attribute_sample_random_points(int16_raster):
    # a rate, as glue's arithmetic attribute editor makes it; glue's own sample of its ten dask chunk corners is fill
    [data] = raster_data([int16_raster], ["Si IV 1403"])
    rate = ComponentID("rate", parent=data)
    command = ParsedCommand("{raw} / {exposure}", {"raw": data.main_components[0], "exposure": data.id["Exposure time"]})
    data.add_component_link(ParsedComponentLink(rate, command))
    values = np.asarray(data[rate])
    for percentile, low, high in ((0.25, 0, 1), (50, 45, 55), (99.75, 99, 100)):
        limit = data.compute_statistic("percentile", rate, percentile=percentile, random_subset=10000)
        assert np.nanpercentile(values, low) <= limit <= np.nanpercentile(values, high)
    # per-frame limits: glue's own, of every value of a slice of fewer than 10,000, not a sample of the whole cube
    view = (slice(None), slice(None), 1)
    limit = data.compute_statistic("percentile", rate, percentile=99.75, random_subset=10000,
                                   subset_state=SliceSubsetState(data, list(view)))
    assert limit == np.nanpercentile(values[view], 99.75)


def test_a_stack_reads_only_the_scans_it_selects(int16_raster):
    raws = [raw_of(int16_raster, WINDOW), raw_of(int16_raster, WINDOW)[::-1]]
    scans = [Reads(raw) for raw in raws]
    stack, whole = RawStack(scans), np.stack(raws)
    n, ny, nl = raws[0].shape
    index = np.arange(min(ny, nl))
    keys = [1, (0, 2), (slice(None), 3), (slice(None, None, -1), 1, slice(2, 5)), (index % 2, index % n, index, index),
            (index[:0],) * 4, (np.array([1, 0]), 2, slice(None)), (np.array([[1], [0]]), slice(1, 3), 4)]
    for key in keys:
        for scan in scans:
            scan.read = scan.reads = 0
        np.testing.assert_array_equal(stack[key], whole[key])
        assert sum(scan.read for scan in scans) == whole[key].size
        assert all(scan.reads <= 1 for scan in scans)  # one read a scan, however its samples are spread
    data, cid, _ = lazy_data(stack)
    np.testing.assert_array_equal(data[cid, (1, 2)], expected(int16_raster, WINDOW)[::-1][2])
    assert data[cid, (np.array([0, 1]), 0, 2, slice(None))].shape == (2, nl)  # a spectrum of two scans
    with pytest.raises(ValueError, match="same shape"):
        RawStack([raws[0], raws[1][:-1]])


@pytest.mark.parametrize(("soft", "hard", "raised"), [(256, 10**6, 10240), (256, 1000, 1000), (20000, 10**6, None)])
def test_open_file_limit_is_raised_never_lowered(monkeypatch, soft, hard, raised):
    resource = pytest.importorskip("resource", reason="Python has no resource module here, nor a limit to raise")

    calls = []
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (soft, hard))
    monkeypatch.setattr(resource, "setrlimit", lambda kind, limits: calls.append(limits))
    assert allow_open_files() == (raised or soft)
    assert calls == ([] if raised is None else [(raised, hard)])


def test_open_file_limit_refused_is_asked_for_lower(monkeypatch):
    resource = pytest.importorskip("resource", reason="Python has no resource module here, nor a limit to raise")

    def refuse(kind, limits):  # as macOS does above its kern.maxfilesperproc
        calls.append(limits[0])
        if limits[0] > allowed:
            raise ValueError("not allowed to raise maximum limit")

    calls, allowed = [], 5000
    monkeypatch.setattr(resource, "getrlimit", lambda kind: (256, resource.RLIM_INFINITY))
    monkeypatch.setattr(resource, "setrlimit", refuse)
    assert allow_open_files() == 4096
    assert calls == [10240, 8192, 4096]
    allowed = 0  # every raise refused: the limit stays as it was, and the load goes on
    assert allow_open_files() == 256


def lazy_and_eager(monkeypatch, load):
    """
    What ``load()`` gives lazily, and as before, with `~glue_solar.sources.loaders.iris.LAZY` off; only the lazy
    load raises the open-file limit.
    """
    raised = []
    monkeypatch.setattr(iris, "allow_open_files", lambda: raised.append(True))
    lazy_result = load()
    monkeypatch.setattr(iris, "LAZY", False)
    eager = load()
    monkeypatch.setattr(iris, "LAZY", True)
    assert raised == [True]
    return lazy_result, eager


def assert_loads_as_before(lazy, eager):
    """
    ``lazy`` holds raw int16 and its mask is a glue derived component, while ``eager`` is laid out as before; every
    value, NaN, mask sample, time, exposure and DN / s, and glue's image buffers of every pair of axes, are the
    same. DN / s, a glue derived component of both, is the data over a positive exposure time, else NaN, in float32.
    """
    assert type(lazy) is LazyData
    assert type(eager) is Data
    [science, mask, rate] = lazy.main_components[:1] + lazy.derived_components
    assert isinstance(lazy.get_component(science), RawComponent)
    assert [type(eager.get_component(cid)) for cid in eager.main_components[:2]] == [Component, Component]
    assert [cid.label for cid in lazy.components] == [cid.label for cid in eager.components]
    assert lazy.get_component(science).units == eager.get_component(eager.main_components[0]).units
    assert rate.label == f"{science.label} DN / s"
    assert [data.get_component(data.id[rate.label]).units for data in (lazy, eager)] == ["DN / s", "DN / s"]
    assert [data[rate.label].dtype for data in (lazy, eager)] == [np.float32, np.float32]  # the data's precision
    assert lazy[mask].dtype == np.uint8
    pairs = [(science, eager.main_components[0]), (mask, eager.main_components[1])]
    for name in ("Time", "Exposure time", rate.label):
        pairs.append((lazy.id[name], eager.id[name]))
    for lazy_cid, eager_cid in pairs:
        np.testing.assert_array_equal(lazy[lazy_cid], eager[eager_cid])
    exposure = eager["Exposure time"]
    oracle = eager[eager.main_components[0]] / np.where(exposure > 0, exposure, np.nan)
    np.testing.assert_allclose(lazy[rate], oracle, rtol=1e-6)
    values = eager[eager.main_components[0]]
    for percentile in (0.25, 99.75):  # glue's 99.5% color limits, exactly as from every finite eager value
        exact = np.percentile(values[np.isfinite(values)], percentile)
        assert lazy.compute_statistic("percentile", science, percentile=percentile, random_subset=10000) == exact
    for axes in combinations(range(lazy.ndim), 2):
        bounds = [(0, n - 1, n) if axis in axes else n // 2 for axis, n in enumerate(lazy.shape)]
        resampled = [(0, n - 1, 2 * n - 1) if axis in axes else n // 3 for axis, n in enumerate(lazy.shape)]
        for bounds in (bounds, resampled):
            for lazy_cid, eager_cid in pairs[:2]:
                np.testing.assert_array_equal(
                    lazy.compute_fixed_resolution_buffer(bounds, target_cid=lazy_cid),
                    eager.compute_fixed_resolution_buffer(bounds, target_cid=eager_cid),
                )


def test_int16_rasters_load_lazily_and_float32_ones_as_before(monkeypatch, tmp_path, int16_raster, irispy_test_files):
    for window in ("Si IV 1403", "Mg II k 2796"):
        assert_loads_as_before(*lazy_and_eager(monkeypatch, lambda: raster_data([int16_raster], [window])[0]))
    # File -> Open, every window
    for lazy_result, eager in zip(*lazy_and_eager(monkeypatch, lambda: iris_data(int16_raster)), strict=True):
        assert lazy_result.label == eager.label
        assert_loads_as_before(lazy_result, eager)
    # a negative raster step, which irispy flips, and a gzipped file, held in memory as int16
    source = find_irispy_test_file(irispy_test_files, RASTER)
    flipped = int16_raster_copy(source, tmp_path / "flipped" / RASTER, STEPS_AV=-1.0)
    gzipped = int16_raster_copy(source, tmp_path / "gzipped" / f"{RASTER}.gz")
    for path in (flipped, gzipped):
        assert_loads_as_before(*lazy_and_eager(monkeypatch, lambda path=path: raster_data([path], ["Si IV 1403"])[0]))
    # irispy's float32 test file loads as before, as do a file with only one window stored as int16 and one stored
    # as int32, more codes than the color limits count
    (tmp_path / "partly").mkdir()
    partly = int16_copy(source, tmp_path / "partly" / RASTER, [WINDOW])
    int32 = tmp_path / "int32" / RASTER
    int32.parent.mkdir()
    with fits.open(int16_raster) as hdulist:
        for i in range(1, hdulist[0].header["NWIN"] + 1):
            hdulist[i].scale("int32", bscale=BSCALE, bzero=BZERO)
        hdulist.writeto(int32)
    assert type(raster_data([partly], ["Si IV 1403"])[0]) is LazyData  # the one read, however the others are stored
    for path in (source, partly, int32):
        loaded = raster_data([path], None if path is partly else ["Si IV 1403"])[WINDOW - 1 if path is partly else 0]
        assert type(loaded) is Data
        assert [type(loaded.get_component(cid)) for cid in loaded.main_components[:2]] == [Component, Component]


def test_raster_files_stored_differently_load_as_before(monkeypatch, tmp_path, int16_raster, irispy_test_files):
    # an int16 copy beside a float32 file: each scan and their stack; and gzipped, each from its copy in memory
    source = find_irispy_test_file(irispy_test_files, RASTER)
    later = later_scan(source, tmp_path / RASTER.replace("r00000", "r00001"), 86400)
    gzipped = [int16_raster_copy(source, tmp_path / f"{RASTER}.gz"), tmp_path / f"{later.name}.gz"]
    gzipped[1].write_bytes(gzip.compress(later.read_bytes()))
    for files in ([int16_raster, later], gzipped):
        for stack in (False, True):
            mixed = raster_data(files, ["Si IV 1403"], stack)
            monkeypatch.setattr(iris, "LAZY", False)
            eager = raster_data(files, ["Si IV 1403"], stack)
            monkeypatch.setattr(iris, "LAZY", True)
            for data, before in zip(mixed, eager, strict=True):
                np.testing.assert_array_equal(data[data.main_components[0]], before[before.main_components[0]])


def test_int16_stacks_load_lazily_scan_by_scan(monkeypatch, tmp_path, irispy_test_files):
    sources = sorted(path for path in irispy_test_files if "3860258481_raster_t000_r" in path.name)[:3]
    paths = [int16_raster_copy(source, tmp_path / source.name) for source in sources]
    [stack], [eager] = lazy_and_eager(monkeypatch, lambda: raster_data(paths, ["C II 1336"], stack=True))
    assert_loads_as_before(stack, eager)
    # a value subset, whose mask glue reads with an Ellipsis
    np.testing.assert_array_equal(*[(data.main_components[0] > 10).to_mask(data) for data in (stack, eager)])
    [science, mask, rate] = stack.main_components[:1] + stack.derived_components
    for i, scan in enumerate(raster_data(paths, ["C II 1336"])):
        np.testing.assert_array_equal(stack[science, (i,)], scan[scan.main_components[0]])
        np.testing.assert_array_equal(stack[mask, (i,)], scan[scan.derived_components[0]])
        np.testing.assert_array_equal(stack[rate, (i,)], scan[scan.derived_components[1]])  # each scan's exposures
        for name in ("Time", "Exposure time"):
            np.testing.assert_array_equal(stack[name][i], scan[name])


def test_a_lazy_stack_of_a_negative_step_raster_has_its_scans_own_values(tmp_path, irispy_test_files):
    """
    irispy flips such a raster's steps as it reads it, and glue-solar those of a stack's values, read lazily, each from
    its own file, as irispy orders them by time and not by name.
    """
    source = find_irispy_test_file(irispy_test_files, RASTER)
    path = int16_raster_copy(source, tmp_path / RASTER.replace("r00000", "r00001"), STEPS_AV=-1.0)
    later = later_scan(path, tmp_path / RASTER, 86400)
    [stack] = raster_data([path, later], ["Si IV 1403"], stack=True)
    assert type(stack) is LazyData
    assert stack.meta["raster files"] == (path.name, later.name)
    for i, scan in enumerate(raster_data([path, later], ["Si IV 1403"])[::-1]):
        values = np.asarray(scan[scan.main_components[0]])
        np.testing.assert_array_equal(stack[stack.main_components[0]][i], values)
        assert not np.array_equal(values, values[::-1], equal_nan=True)


def test_int16_slit_jaw_and_aia_cubes_load_lazily(monkeypatch, tmp_path, irispy_test_files):
    source = find_irispy_test_file(irispy_test_files, SJI)
    plain, gzipped = int16_copy(source, tmp_path / SJI, [0]), int16_copy(source, tmp_path / f"{SJI}.gz", [0])
    aia = tmp_path / "aia_l2_20210905_001833_3620258102_171.fits"
    int16_copy(source, aia, [0], INSTRUME="AIA_3", OBSID="20210905_001833_3620258102", TDESC1="171_THIN", TWAVE1=171)
    for path in (plain, gzipped, aia):
        lazy_result, eager = lazy_and_eager(monkeypatch, lambda path=path: image_data(path))
        assert_loads_as_before(lazy_result, eager)
    assert_loads_as_before(*lazy_and_eager(monkeypatch, lambda: iris_data(gzipped)))  # File -> Open


def test_the_level_2_ceiling_loads_as_irispy_reads_it(monkeypatch, tmp_path, int16_raster, irispy_test_files):
    """
    Raw 32760, the Level 2 ceiling, loads as 16182 DN, in the color limits, and masked, saturated, in raster windows
    and slit-jaw images, not in AIA cutouts, as irispy's scaled reads give them.
    """
    source = find_irispy_test_file(irispy_test_files, SJI)
    sji = int16_copy(source, tmp_path / SJI, [0])
    aia = tmp_path / "aia_l2_20210905_001833_3620258102_171.fits"
    int16_copy(source, aia, [0], INSTRUME="AIA_3", OBSID="20210905_001833_3620258102", TDESC1="171_THIN", TWAVE1=171)
    cases = [
        (int16_raster, WINDOW, lambda: raster_data([int16_raster], ["Si IV 1403"])[0], 1),
        (sji, 0, lambda: image_data(sji), 1),
        (aia, 0, lambda: image_data(aia), 0),
    ]
    for path, hdu, load, masked in cases:
        with fits.open(path, mode="update", do_not_scale_image_data=True) as hdulist:
            hdulist[hdu].data[0, 0, 4] = 32760
        lazy_result, eager = lazy_and_eager(monkeypatch, load)
        assert_loads_as_before(lazy_result, eager)
        science, mask = lazy_result.main_components[0], lazy_result.derived_components[0]
        assert lazy_result[science, (0, 0, 4)] == 16182
        assert lazy_result[mask, (0, 0, 4)] == masked
        assert lazy_result.compute_statistic("maximum", science, random_subset=10000) == 16182


def test_the_saturation_recipe_selects_the_ceiling(int16_raster):
    """
    'Missing and saturated samples' (docs/user_guide/loading-data.rst): glue's arithmetic attribute
    ``({<label>} >= 16182) * 1``, and one faceted subset of it from 1 to 1, select the samples at the Level 2
    ceiling.
    """
    with fits.open(int16_raster, mode="update", do_not_scale_image_data=True) as hdulist:
        hdulist[WINDOW].data[:2, 5, 7] = 32760
    [raster] = raster_data([int16_raster], ["Si IV 1403"])
    collection = DataCollection([raster])
    cid = raster.main_components[0]
    command = ParsedCommand(f"({{{cid.label}}} >= 16182) * 1", {cid.label: cid})
    raster.add_component_link(ParsedComponentLink(ComponentID("saturated", parent=raster), command))
    facet_subsets(collection, raster.id["saturated"], lo=1, hi=1, steps=1)
    [group] = collection.subset_groups
    assert group.label == "1.0<=saturated<=1.0"
    np.testing.assert_array_equal(np.argwhere(group.subsets[0].to_mask()), [[0, 5, 7], [1, 5, 7]])


def test_dn_per_s_is_nan_where_an_exposure_took_0_s(monkeypatch, tmp_path, irispy_test_files):
    # as at step 157 of 3610108077 Si IV: a raster step, a slit-jaw frame and a step of a stack's second scan
    raster = zero_exposure(int16_raster_copy(find_irispy_test_file(irispy_test_files, RASTER), tmp_path / RASTER), 157)
    sji = zero_exposure(int16_copy(find_irispy_test_file(irispy_test_files, SJI), tmp_path / SJI, [0]), 1)
    sources = sorted(path for path in irispy_test_files if "3860258481_raster_t000_r" in path.name)[:2]
    scans = [int16_raster_copy(source, tmp_path / source.name) for source in sources]
    zero_exposure(scans[1], 3)
    loads = {
        (157,): lambda: raster_data([raster], ["Si IV 1403"])[0],
        (1,): lambda: image_data(sji),
        (1, 3): lambda: raster_data(scans, ["C II 1336"], stack=True)[0],
    }
    for zero, load in loads.items():
        lazy_result, eager = lazy_and_eager(monkeypatch, load)
        assert_loads_as_before(lazy_result, eager)
        [science, _, rate] = lazy_result.main_components[:1] + lazy_result.derived_components
        assert lazy_result["Exposure time"][zero].max() == 0
        assert not np.isnan(lazy_result[science, zero]).all()
        assert np.isnan(lazy_result[rate, zero]).all()


def test_a_gzipped_slit_jaw_file_is_decompressed_once(monkeypatch, tmp_path, irispy_test_files):
    source = find_irispy_test_file(irispy_test_files, SJI)
    plain, gzipped = int16_copy(source, tmp_path / SJI, [0]), int16_copy(source, tmp_path / f"{SJI}.gz", [0])
    expected = image_data(plain)
    inflated = {}  # the bytes each open of the gzip stream inflates, through GzipFile.read and seek alike
    read = gzip._GzipReader.read

    def counted(self, size=-1):
        chunk = read(self, size)
        inflated[self] = inflated.get(self, 0) + len(chunk)
        return chunk

    monkeypatch.setattr(gzip._GzipReader, "read", counted)
    data = image_data(gzipped)
    peek, whole = inflated.values()  # the loader's header peek, then all of it, once, for irispy and the raw pixels
    assert peek < plain.stat().st_size == whole
    raw = data.get_component(data.main_components[0])._source.raw
    assert raw.dtype == ">i2"  # held as in the file, half of irispy's
    assert not isinstance(raw, np.memmap)  # in memory: the inflated copy is gone
    assert data.label == expected.label
    # values, mask, times, exposures and every pixel's coordinates
    assert [cid.label for cid in data.components] == [cid.label for cid in expected.components]
    for cid, expected_cid in zip(data.components, expected.components):
        np.testing.assert_array_equal(data[cid], expected[expected_cid])
    assert data.meta.keys() == expected.meta.keys()
    for key, value in expected.meta.items():
        np.testing.assert_equal(data.meta[key], value)


def test_a_gzipped_file_goes_by_its_content_and_a_damaged_one_is_named(tmp_path, irispy_test_files):
    plain = int16_copy(find_irispy_test_file(irispy_test_files, SJI), tmp_path / SJI, [0])
    whole = gzip.compress(plain.read_bytes(), 1)
    named = tmp_path / f"{SJI}.gz"
    named.write_bytes(plain.read_bytes())  # as a browser that inflates a download leaves it
    zipped = tmp_path / "zipped" / SJI
    zipped.parent.mkdir()
    zipped.write_bytes(whole)
    for path in (named, zipped):
        data = image_data(path)
        assert data.label == image_data(plain).label
        np.testing.assert_array_equal(data[data.main_components[0]], image_data(plain)[data.main_components[0].label])
    half = len(whole) // 2
    cut, damaged = whole[:half], whole[:half] + b"\xff" * 4000 + whole[half + 4000 :]
    for name, content in {"cut": cut, "damaged": damaged}.items():
        bad = tmp_path / f"{name}_{SJI}.gz"
        bad.write_bytes(content)
        with pytest.raises(EOFError, match=f"{bad.name} is cut short or damaged: download it again"):
            image_data(bad)


def test_a_file_that_is_no_raster_is_said_to_be_none(tmp_path, irispy_test_files):
    for name in (SJI, f"{SJI}.gz"):  # whole, so not 'cut short: download it again'
        path = int16_copy(find_irispy_test_file(irispy_test_files, SJI), tmp_path / name, [0])
        with pytest.raises(ValueError, match="is not an IRIS Level 2 raster file"):
            raster_data([path])


def test_a_gzipped_raster_file_is_decompressed_once(monkeypatch, tmp_path, irispy_test_files):
    # its raw pixels and irispy's read from one inflated copy; each of several files, scan by scan or stacked, and with
    # LAZY off
    source = find_irispy_test_file(irispy_test_files, RASTER)
    plain = int16_raster_copy(source, tmp_path / "plain" / RASTER)
    gzipped = int16_raster_copy(source, tmp_path / "gzipped" / f"{RASTER}.gz")
    expected = raster_data([plain], ["Si IV 1403"])[0]
    inflated = {}  # the bytes each open of the gzip stream inflates, through GzipFile.read and seek alike
    read = gzip._GzipReader.read

    def counted(self, size=-1):
        chunk = read(self, size)
        inflated[self] = inflated.get(self, 0) + len(chunk)
        return chunk

    monkeypatch.setattr(gzip._GzipReader, "read", counted)
    [data] = raster_data([gzipped], ["Si IV 1403"])
    size = plain.stat().st_size
    assert size <= sum(inflated.values()) < 1.2 * size  # once, besides header peeks
    for files, on in (([gzipped, gzipped], True), ([gzipped], False)):
        inflated.clear()
        monkeypatch.setattr(iris, "LAZY", on)
        raster_data(files, ["Si IV 1403"])
        assert len(files) * size <= sum(inflated.values()) < 1.2 * len(files) * size
    monkeypatch.setattr(iris, "LAZY", True)
    # lazily, as the plain file: values, mask, times, exposures and every pixel's coordinates, and the meta
    assert type(data) is type(expected)
    assert [cid.label for cid in data.components] == [cid.label for cid in expected.components]
    for cid, expected_cid in zip(data.components, expected.components, strict=True):
        np.testing.assert_array_equal(data[cid], expected[expected_cid])
    assert data.meta.keys() == expected.meta.keys()


def test_scripting_recipe_computes_spectra_of_lazy_data(int16_raster):
    # docs/user_guide/scripting-iris-data.rst, whose raster is lazy when stored as int16, as Level 2 files store it
    [raster] = raster_data([int16_raster], ["Si IV 1403"])
    step, slit = 90, 20
    cid = raster.main_components[0]
    mean_spectrum = raster.compute_statistic("mean", cid, axis=(0, 1))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # wavelengths with no valid sample give NaN
        expected_mean = np.nanmean(expected(int16_raster, WINDOW), axis=(0, 1), dtype=float)
    point_spectrum = raster[cid, step, slit]
    assert type(mean_spectrum) is type(point_spectrum) is np.ndarray
    np.testing.assert_allclose(mean_spectrum, expected_mean)
    np.testing.assert_array_equal(point_spectrum, expected(int16_raster, WINDOW)[step, slit])


def test_lazy_rasters_in_glues_viewers_and_sessions(app, qtbot, monkeypatch, tmp_path, int16_raster):
    from glue_qt.viewers.histogram import HistogramViewer
    from glue_qt.viewers.image import ImageViewer
    from glue_qt.viewers.profile import ProfileViewer

    from glue_solar.tests.helpers import restore

    [data] = raster_data([int16_raster], ["Si IV 1403"])
    oracle = expected(int16_raster, WINDOW)
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ImageViewer, data=data)
    layer = viewer.state.layers[0]
    layer.percentile = 99.5
    assert [layer.v_min, layer.v_max] == [np.nanpercentile(oracle, 0.25), np.nanpercentile(oracle, 99.75)]
    # a session refers to the file, which it reads again, rather than holding the values
    monkeypatch.setattr(app, "report_error", lambda message, detail: pytest.fail(detail))  # not glue's modal dialog
    app.save_session(str(tmp_path / "lazy.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "lazy.glu")
    np.testing.assert_array_equal(restored.data_collection[0][data.main_components[0].label], oracle)
    layer.attribute = data.derived_components[0]  # the mask draws too
    viewer.figure.canvas.draw()
    # and DN / s, with color limits from random points, whose unit labels a profile
    rate = data.derived_components[1]
    rates = np.asarray(data[rate])
    layer.attribute = rate
    assert np.nanpercentile(rates, 0) <= layer.v_min <= np.nanpercentile(rates, 1)
    assert np.nanpercentile(rates, 99) <= layer.v_max <= np.nanpercentile(rates, 100)
    viewer.figure.canvas.draw()
    profile = app.new_data_viewer(ProfileViewer, data=data)
    profile.state.layers[0].attribute = rate
    profile.state.y_display_unit = "DN / s"  # which glue offers, as it refuses units it does not
    assert profile.state.y_axislabel == "Data values [DN / s]"
    histogram = app.new_data_viewer(HistogramViewer, data=data)
    histogram.state.x_att = data.main_components[0]
    assert [histogram.state.hist_x_min, histogram.state.hist_x_max] == [np.nanmin(oracle), np.nanmax(oracle)]


def test_per_frame_limits_follow_the_wavelength_lazily_and_as_before(app, monkeypatch, int16_raster):
    from glue_qt.viewers.image import ImageViewer

    from glue_solar.tests.helpers import select_point

    oracle = expected(int16_raster, WINDOW)
    datasets = lazy_and_eager(monkeypatch, lambda: raster_data([int16_raster], ["Si IV 1403"])[0])
    stack = Data(label="stack", values=np.zeros((2, *oracle.shape)))
    app.data_collection.extend([*datasets, stack])
    for data in datasets:
        # a raster map, step against slit, of the wavelength on the slider, with a Pixel point
        viewer = app.new_data_viewer(ImageViewer, data=data)
        viewer.state.x_att, viewer.state.y_att = data.pixel_component_ids[:2]
        layer = viewer.state.layers[0]
        layer.percentile = 99.5
        whole = [layer.v_min, layer.v_max]
        select_point(viewer, 3, 5)
        other = next(other for other in datasets if other is not data)
        viewer.add_data(other)  # a layer of another dataset keeps its limits
        [other] = [state for state in viewer.state.layers if state.layer is other]
        viewer.add_data(data)  # a second layer of the dataset, already per frame: the first click turns both on
        twin = [state for state in viewer.state.layers if state.layer is data][1]
        twin.stretch_global = False
        pixel, button = viewer.toolbar.active_tool, viewer.toolbar.actions["solar:per_frame_limits"]
        for per_frame in (True, False):
            button.trigger()
            assert (layer.stretch_global, twin.stretch_global, other.stretch_global) == (not per_frame,) * 2 + (True,)
            assert viewer.toolbar.active_tool is pixel  # the Pixel tool stays on
            for wavelength in (1, 14, 20):
                viewer.state.slices = (0, 0, wavelength)
                limits = [np.nanpercentile(oracle[:, :, wavelength], p) for p in (0.25, 99.75)] if per_frame else whole
                assert [layer.v_min, layer.v_max] == limits
    # a 4D reference data, whose slices the layer cannot take: its whole cube's limits again, with a subset shown (a
    # value range, as glue fails to show a point on 4D data); a new choice of reference data keeps the limits
    button.trigger()
    app.data_collection.subset_groups[0].subset_state = RangeSubsetState(0, 10, data.main_components[0])
    viewer.add_data(stack)
    assert not layer.stretch_global
    viewer.state.reference_data = stack
    assert (layer.stretch_global, [layer.v_min, layer.v_max]) == (True, whole)


def test_raster_windows_and_stacks_open_in_their_detectors_colormap(app, int16_raster, irispy_test_files):
    from glue_qt.viewers.image import ImageViewer

    from sunpy.visualization.colormaps import cmlist

    # every window of the sit-and-stare raster through File -> Open, lazily, and a window of two scans stacked:
    # sunpy's IRIS FUV colormap for the FUV1 and FUV2 windows, its NUV one for the NUV windows
    fuv, nuv = "irissjiFUV", "irissjiNUV"
    bands = {"C II 1336": fuv, "Fe XII 1349": fuv, "O I 1356": fuv, "Si IV 1394": fuv, "Si IV 1403": fuv,
             "2832": nuv, "2814": nuv, "Mg II k 2796": nuv}
    scans = sorted(path for path in irispy_test_files if "3860258481_raster_t000_r" in path.name)[:2]
    [stack] = raster_data(scans, ["Mg II k 2796"], stack=True)
    datasets = [*iris_data(int16_raster), stack]
    cmaps = [bands[data.main_components[0].label] for data in datasets]
    assert len(datasets) == 8 + 1
    assert [data.style.preferred_cmap.name for data in datasets] == cmaps
    app.data_collection.append(stack)
    assert app.new_data_viewer(ImageViewer, data=stack).layers[0].state.cmap == cmlist[nuv]


def hover(viewer, x, y):
    """The status bar's readout with the mouse over data position ``x, y`` of the viewer's axes."""
    from glue_solar.tests.helpers import mouse

    mouse(viewer, "motion_notify_event", x, y)
    return viewer.statusBar().currentMessage().partition(" | ")[2]  # after the value


def time_and_exposure(data, pixel):
    """What the readout gives after the position for ``pixel`` of ``data``: its own time and exposure there."""
    utc = np.datetime_as_string(data["Time"][pixel], unit="ms")
    return f" (world) · {utc} UTC · exp {data['Exposure time'][pixel]:.4g} s"


def test_readout_gives_the_hovered_raster_steps_time_and_exposure(app, tmp_path, irispy_test_files):
    from glue_qt.viewers.image import ImageViewer

    from glue_solar.tests.helpers import select_point

    sources = sorted(path for path in irispy_test_files if "3860258481_raster_t000_r" in path.name)[:3]
    paths = [int16_raster_copy(source, tmp_path / source.name) for source in sources]
    zero_exposure(paths[2], 5)
    [scan] = raster_data(paths[:1], ["C II 1336"])
    [stack] = raster_data(paths, ["C II 1336"], stack=True)
    assert stack["Exposure time"][2, 5, 0, 0] == 0  # so the readout must give the hovered scan's exposure
    app.data_collection.extend([scan, stack])
    k = 8
    for data, scans in ((scan, ()), (stack, (2,))):
        assert isinstance(data, LazyData)
        # a raster map, step against slit, at wavelength k, in the Pixel mode the quicklook opens in
        viewer = app.new_data_viewer(ImageViewer, data=data)
        step_axis = len(scans)
        viewer.state.x_att, viewer.state.y_att = data.pixel_component_ids[step_axis : step_axis + 2]
        viewer.state.slices = (*scans, 0, 0, k)
        viewer.toolbar.active_tool = "image:point_selection"
        for step, slit in ((0, 10), (5, 50), (7, 100)):
            pixel = (*scans, step, slit, k)
            _, latitude, longitude = data.coords.pixel_to_world_values(*pixel[::-1])[:3]
            position = f'lon {longitude:.2f}" lat {latitude:.2f}"'  # the wavelength is on the slider
            assert hover(viewer, step, slit).startswith(position + time_and_exposure(data, pixel))
    # W switches WCSAxes to pixel positions, which the readout keeps, to 0.1 pixel
    canvas = viewer.figure.canvas
    canvas.callbacks.process("key_press_event", KeyEvent("key_press_event", canvas, "w"))
    after = time_and_exposure(stack, (2, 5, 50, k)).replace("world", "pixel")
    assert re.match(r"[45]\.\d (49|50)\.\d" + re.escape(after), hover(viewer, 5, 50))
    # the wavelength against the scans, the angles first there too
    scans_viewer = app.new_data_viewer(ImageViewer, data=stack)
    scans_viewer.state.x_att, scans_viewer.state.y_att = stack.pixel_component_ids[3], stack.pixel_component_ids[0]
    scans_viewer.state.slices = (0, 7, 100, 0)
    wavelength, latitude, longitude, *_ = stack.coords.pixel_to_world_values(k, 100, 7, 2)
    text = f'lon {longitude:.2f}" lat {latitude:.2f}" {wavelength:.3f} Å '
    assert hover(scans_viewer, k, 2).startswith(text)
    # the Pixel tool still selects a point
    select_point(viewer, 5, 50)
    assert viewer.toolbar.active_tool.tool_id == "image:point_selection"
    [group] = app.data_collection.subset_groups
    assert [(s.start, s.stop) for s in group.subset_state.slices[1:3]] == [(5, 6), (50, 51)]


def test_readout_reads_the_time_along_sit_and_stare_exposures_and_slit_jaw_frames(app, tmp_path, int16_raster,
                                                                                    irispy_test_files):
    from glue_qt.viewers.image import ImageViewer


    [raster] = raster_data([int16_raster], ["Si IV 1403"])
    sji = image_data(int16_copy(find_irispy_test_file(irispy_test_files, SJI), tmp_path / SJI, [0]))
    assert isinstance(raster, LazyData)
    assert isinstance(sji, LazyData)
    app.data_collection.extend([raster, sji])
    viewer = app.new_data_viewer(ImageViewer, data=raster)
    slit, k = 20, 14
    for exposure in (0, 90, 186):
        pixel = (exposure, slit, k)
        wavelength, latitude, _ = raster.coords.pixel_to_world_values(k, slit, exposure)
        # λ–time: the wavelength, its Doppler velocity (test_lines) and the hovered exposure's time, not where the
        # slit pixel was then
        viewer.state.x_att, viewer.state.y_att = raster.pixel_component_ids[2], raster.pixel_component_ids[0]
        viewer.state.slices = (0, slit, 0)
        position, _, after = hover(viewer, k, exposure).partition(" km / s")
        assert position.startswith(f"{wavelength:.3f} Å (world) · ")
        assert (" (world)" + after).startswith(time_and_exposure(raster, pixel))
        # slit against time: the latitude along the slit
        viewer.state.x_att, viewer.state.y_att = raster.pixel_component_ids[0], raster.pixel_component_ids[1]
        viewer.state.slices = (0, 0, k)
        assert hover(viewer, exposure, slit).startswith(f'lat {latitude:.2f}"' + time_and_exposure(raster, pixel))
    # a slit-jaw frame, and x against the frames
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    viewer.state.slices = (30, 0, 0)
    longitude, latitude, _ = sji.coords.pixel_to_world_values(10, 20, 30)
    position = f'lon {longitude:.2f}" lat {latitude:.2f}"'
    assert hover(viewer, 10, 20).startswith(position + time_and_exposure(sji, (30, 20, 10)))
    viewer.state.slices = (AggregateSlice(slice(10, 15), 12, np.nansum), 0, 0)  # a Collapse: its middle frame's
    assert time_and_exposure(sji, (12, 20, 10)) in hover(viewer, 10, 20)
    viewer.state.x_att, viewer.state.y_att = sji.pixel_component_ids[0], sji.pixel_component_ids[2]
    viewer.state.slices = (0, 20, 0)
    for frame in (0, 30, sji.shape[0] - 1):
        assert time_and_exposure(sji, (frame, 20, 10)) in hover(viewer, frame, 10)


@pytest.mark.remote_data
def test_level_2_rasters_load_lazily_as_before(monkeypatch, irispy_data):
    negative_step = irispy_data("iris_l2_20250328_225628_3400109360_cutout_raster.tar.gz")
    gzipped = [irispy_data("iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz")]
    for files in (negative_step, gzipped):
        lazy_results, eager = lazy_and_eager(monkeypatch, lambda files=files: raster_data(files))
        for pair in zip(lazy_results, eager, strict=True):
            assert_loads_as_before(*pair)


@pytest.mark.remote_data
def test_level_2_slit_jaw_and_aia_cubes_load_lazily_as_before(monkeypatch, irispy_data):
    paths = [irispy_data("iris_l2_20130902_163935_4000255147_SJI_1400_t000_f050.fits.gz")]
    paths += irispy_data("iris_l2_20250519_165924_3640107442_cutout_SDO.tar.gz")  # nine AIA channels
    for path in paths:
        assert_loads_as_before(*lazy_and_eager(monkeypatch, lambda path=path: image_data(path)))


# glue's exporter names each HDU after its component, a longer EXTNAME than a FITS card holds with its comment
@pytest.mark.filterwarnings("ignore:Card is too long")
def test_subset_exports_of_lazy_data(tmp_path, int16_raster):
    from glue.config import data_exporter

    from glue_solar import glue_patches

    exporter = next(exporter for exporter in data_exporter if exporter.label == "FITS (1 component/HDU)")
    installed = exporter.function is glue_patches.export_fits
    assert installed == glue_patches.needs_fits_export_dask_workaround()  # probes glue's own exporter
    assert not glue_patches.needs_fits_export_dask_workaround(glue_patches.export_fits)

    def dask_export(filename, subset):  # an upstream fix could keep the values dask, which astropy writes to a file
        values = subset.data[subset.data.main_components[0]]
        fits.HDUList([fits.PrimaryHDU(), fits.ImageHDU(da.where(subset.to_mask(), values, np.nan))]).writeto(filename)

    assert not glue_patches.needs_fits_export_dask_workaround(dask_export)

    [lazy_result] = raster_data([int16_raster], ["Si IV 1403"])
    # a Pixel point exported: its spectrum, NaN elsewhere
    point = lazy_result.new_subset(PixelSubsetState(lazy_result, [slice(2, 3), slice(5, 6), slice(None)]))
    exporter.function(str(tmp_path / "point.fits"), point)
    oracle = expected(int16_raster, WINDOW)
    values = np.full(oracle.shape, np.nan, np.float32)
    values[2, 5] = oracle[2, 5]
    np.testing.assert_array_equal(fits.getdata(tmp_path / "point.fits", lazy_result.main_components[0].label), values)
    # and its mask, of 8 bits, whole, beside an image of the subset
    np.testing.assert_array_equal(fits.getdata(tmp_path / "point.fits", "SUBSET"), point.to_mask())
    mask = fits.getdata(tmp_path / "point.fits", lazy_result.derived_components[0].label)
    assert mask.dtype == np.uint8
    np.testing.assert_array_equal(mask, np.isnan(oracle))


@pytest.mark.filterwarnings("ignore:Card is too long")  # glue's EXTNAME, the component's label
def test_a_lazy_window_exports_a_section_at_a_time_as_glue_exports_it(monkeypatch, tmp_path, int16_raster):
    from glue.core.data_exporters import gridded_fits

    from glue_solar import glue_patches

    [window] = raster_data([int16_raster], ["Si IV 1403"])
    sizes, get_data = [], window.get_data

    def recorded(cid, view=None):  # every read of a component, the mask's and DN / s's through their links too
        values = get_data(cid, view)
        sizes.append(values.size)
        return values

    monkeypatch.setattr(window, "get_data", recorded)
    with dask.config.set({"array.chunk-size": "64KiB"}):  # sections of a window of 0.9 MB
        glue_patches.export_fits(str(tmp_path / "sections.fits"), window)
    assert 0 < max(sizes) < window.size
    gridded_fits.fits_writer(str(tmp_path / "glue.fits"), window)  # which reads it whole
    assert (tmp_path / "sections.fits").read_bytes() == (tmp_path / "glue.fits").read_bytes()


def test_a_subset_export_blanks_each_integer_component_and_marks_the_subset(tmp_path):
    from glue_solar import glue_patches

    data = Data(a=np.arange(6, dtype=np.int16).reshape(2, 3), b=np.arange(6, dtype=np.int32).reshape(2, 3), label="d")
    data.add_component(np.ones((2, 3)), "c")
    for name, dtype in (("d", np.uint16), ("e", np.uint32), ("f", np.uint8)):  # whole outside the subset, all three
        data.add_component(np.arange(6, dtype=dtype).reshape(2, 3), name)
    identifiers = 2**63 + np.arange(6, dtype=np.uint64).reshape(2, 3)
    data.add_component(identifiers, "g")
    glue_patches.export_fits(str(tmp_path / "subset.fits"), data.new_subset(data.id["a"] > 2))
    with fits.open(tmp_path / "subset.fits") as hdus:
        assert [hdu.header.get("BLANK") for hdu in hdus][:3] == [-32768, -(2**31), None]  # a, b and c
        for name, kind in (("D", "f4"), ("E", "f8")):
            assert hdus[name].data.dtype.str[1:] == kind
            np.testing.assert_array_equal(hdus[name].data, [[np.nan] * 3, [3, 4, 5]])
        np.testing.assert_array_equal(hdus["F"].data, data["f"])  # 8 bits hold no blank to spare
        np.testing.assert_array_equal(hdus["G"].data, identifiers)  # nor does a float hold 64
        np.testing.assert_array_equal(hdus["SUBSET"].data, [[0] * 3, [1] * 3])
    glue_patches.export_fits(str(tmp_path / "data.fits"), data)
    with fits.open(tmp_path / "data.fits") as hdus:
        assert [hdu.name for hdu in hdus] == list("ABCDEFG")
        assert hdus["D"].data.dtype == np.uint16
