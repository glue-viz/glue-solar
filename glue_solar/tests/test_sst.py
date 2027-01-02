"""
SST CRISP and CHROMIS cubes, on small files written as the SST archive's SSTRED exports are: File → Open gives the cube
alone, memory-mapped, with its time and wavelength at every pixel, its cavity maps and coordinates that sessions keep,
and once linked on request a region drawn on it selects the IRIS pixels at its place in the scan nearest their time.
The SST quicklook shows one cube in a tab, its panels on one point and one time, which other cubes and, once linked,
IRIS data share.
"""

import copy
import itertools
import mmap
import sys
import threading
import weakref

import glue.config
import numpy as np
import pytest
from glue.core import Data, DataCollection
from glue.core.autolinking import find_possible_links
from glue.core.data_factories import load_data
from glue.core.exceptions import IncompatibleAttribute
from glue.core.roi import RectangularROI
from glue.core.subset import RoiSubsetState, SliceSubsetState
from glue.plugins.wcs_autolinking.wcs_autolinking import IncompatibleWCS, WCSLink
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue.viewers.image.state import ImageLayerState
from glue_qt.app import GlueApplication
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.profile.layer_artist import QThreadedProfileLayerArtist
from qtpy.QtCore import Qt
from qtpy.QtWidgets import QInputDialog, QListWidget, QMessageBox

import astropy.wcs.wcsapi.fitswcs
from astropy.io import fits
from astropy.stats import mad_std
from astropy.utils.exceptions import AstropyUserWarning
from astropy.wcs import WCS

import glue_solar
from glue_solar import describe, glue_patches
from glue_solar.coordinates import WCS_LOCK, LockedWCS
from glue_solar.lines import rest_wavelength
from glue_solar.paths import PathData
from glue_solar.quicklook import QuicklookImageViewer, coordinator, quicklook
from glue_solar.sources.iris import iris_quicklook, link_iris, quicklook_cube
from glue_solar.sources.loaders.iris import keep_hpc_linked, link_hpc
from glue_solar.sources.loaders.scan import scan_directory
from glue_solar.sources.sst import _Cube, _line_core, _LockedTabularWCS, _TabularWCS, sst_data
from glue_solar.tests.helpers import check_labels, linked_data, mouse, mouse_click, press, restore, select_point
from glue_solar.tests.test_linking import _sunpy_map
from glue_solar.tests.test_quicklook import (
    bare_app_for,
    browse,
    changes,
    click,
    entries,
    follow,
    hover,
    leads,
    menu_action,
    panels_list,
    point_window,
    readout,
    rows,
    settle,
    slide,
    tick,
)

DATEREF = "2021-09-05T00:00:00"


def write_sst_cube(
    path,
    shape=(3, 1, 5, 12, 16),
    center=(-55.0, -400.0),
    drift=(0.0, 0.0),
    scale=1.0,
    roll=0.0,
    start=1200.0,
    cadence=60.0,
    prefilters=None,
    knots=2,
    core=None,
    waves=None,
):
    """
    Write an SST cube as SSTRED exports one, of ``shape`` (scans, Stokes, tunings, y, x): its pixel (x, y) at scan t is
    at ``center + t * drift + R(roll) @ scale * (x - center pixel, y - center pixel)``, in arcsec, and its tuning k at
    scan t at ``start + t * cadence + 0.25 * k`` s since 2021-09-05 UTC, as its DATE-AVG table gives it too, and
    656.28 nm, H-alpha's, at tuning ``core``, the middle one by default, 0.01 nm apart. ``prefilters`` are the tunings of
    each cavity map, all of them in one map without OFFSET.3 and SCALE.3 by default; the map of extension version v is v
    + 0.001 * (scan + x / 100 + y / 10000) nm. The table gives the pointing at ``knots`` points along x, the corners by
    default, and the tunings' wavelengths at ``waves``, in nm, if given. Returns the file's coordinate table, (scans,
    tunings, y corner, x point, lon, lat, wavelength, time).
    """
    scans, stokes, tunings, rows, columns = shape
    core = tunings // 2 if core is None else core
    t, k, j, i = np.indices((scans, tunings, 2, knots), dtype=float)
    dx, dy = (i / (knots - 1) - 0.5) * (columns - 1) * scale, (j * (rows - 1) - (rows - 1) / 2) * scale
    cos, sin = np.cos(np.deg2rad(roll)), np.sin(np.deg2rad(roll))
    lon, lat = center[0] + t * drift[0] + cos * dx - sin * dy, center[1] + t * drift[1] + sin * dx + cos * dy
    wave = 656.28 + 0.01 * (k - core) if waves is None else np.asarray(waves)[k.astype(int)]
    coord = np.stack([lon, lat, wave, start + t * cadence + 0.25 * k], -1)
    header = fits.Header({"DATEREF": DATEREF, "DATE-OBS": DATEREF, "INSTRUME": "CRISP", "TIMESYS": "UTC"})
    header.update({"OBSGEO-X": 5327403, "OBSGEO-Y": -1718726, "OBSGEO-Z": 3051730})  # the SST's
    header.update(BUNIT="W m^-2 Hz^-1 sr^-1", BTYPE="Intensity")
    axes = {
        1: ("HPLN-TAB", "arcsec", "HPLN-INDEX"),
        2: ("HPLT-TAB", "arcsec", "HPLT-INDEX"),
        3: ("WAVE-TAB", "nm", None),
        5: ("UTC--TAB", "s", None),
    }
    for m, (axis, (ctype, unit, index)) in enumerate(axes.items(), 1):
        header.update(
            {
                f"CTYPE{axis}": ctype,
                f"CUNIT{axis}": unit,
                f"PS{axis}_0": "WCS-TAB",
                f"PS{axis}_1": "HPLN+HPLT+WAVE+TIME",
                f"PV{axis}_3": m,
                f"CRPIX{axis}": 0,
                f"CRVAL{axis}": 0,
                f"CDELT{axis}": 1,
            }
        )
        if index:
            header[f"PS{axis}_2"] = index
    header.update(CTYPE4="STOKES", CRPIX4=1, CRVAL4=1, CDELT4=1, CWERR3=0.005, CWDIS3="Lookup")
    maps = prefilters or [range(tunings)]
    for version, indices in enumerate(maps, 1):
        header.append(fits.Card("DW3.EXTVER", version))
        if prefilters:  # as SSTRED's red_fitscube_addcmap maps them
            first, last, eps = indices[0] - 0.5, indices[-1] + 0.5, 1e-3
            header.append(fits.Card("DW3.OFFSET.3", (last * (0.5 + eps) - (1.5 - eps) * first) / (1 - 2 * eps)))
            header.append(fits.Card("DW3.SCALE.3", (1 - 2 * eps) / (last - first)))
        header.append(fits.Card("DW3.APPLY", 6))
    values = np.arange(np.prod(shape), dtype=np.float32).reshape(shape)
    table = fits.BinTableHDU.from_columns(
        [
            fits.Column(
                "HPLN+HPLT+WAVE+TIME", f"{coord.size}D", dim=str(coord.shape[::-1]).replace(" ", ""), array=coord[None]
            ),
            fits.Column("HPLN-INDEX", f"{knots}E", array=[np.linspace(1, columns, knots)]),
            fits.Column("HPLT-INDEX", "2E", array=[[1, rows]]),
        ],
        name="WCS-TAB",
    )
    lookups = []
    for version in range(1, len(maps) + 1):
        scan, _, _, y, x = np.indices((scans, 1, 1, rows, columns))
        lookup = fits.ImageHDU(np.float32(version + 0.001 * (scan + x / 100 + y / 10000)), name="WCSDVARR", ver=version)
        lookup.header["DISTNAME"] = "Cavity error"
        lookups.append(lookup)
    # SOLARNET's variable keywords: the time of each scan and tuning, and the seeing at times of its own
    times = np.datetime64(DATEREF) + np.round(coord[:, :, 0, 0, 3] * 1e3).astype("timedelta64[ms]")
    dates = np.datetime_as_string(times, unit="ms").reshape(scans, 1, tunings, 1, 1)
    dates = fits.Column("DATE-AVG", f"{dates.size * 25}A", dim=f"(25,1,1,{tunings},1,{scans})", array=dates[None])
    seeing = fits.Column("ATMOS_R0", "6E", dim="(2,3)", array=[[[0.1, 0.2]] * 3]), fits.Column("TIME-ATMOS_R0", "3D")
    tables = [fits.BinTableHDU.from_columns(c, name=f"VAR-EXT-{c[0].name}") for c in ([dates], seeing)]
    fits.HDUList([fits.PrimaryHDU(values, header), table, *lookups, *tables]).writeto(path)
    return coord


def _mapped(values):
    """Whether the array ``values`` views a memory-mapped file."""
    while not isinstance(values, mmap.mmap) and getattr(values, "base", None) is not None:
        values = values.base
    return isinstance(values, mmap.mmap)


def test_file_open_gives_the_cube_alone_memory_mapped(tmp_path):
    # not glue's 33 datasets, the WCSDVARR image and empty ones for the WCS-TAB and VAR-EXT tables; a cube of
    # intensities without its Stokes axis of length 1, the VAR-EXT tables as metadata
    path = tmp_path / "nb_6563_scans=0-2_im.fits"
    write_sst_cube(path)
    data = load_data(str(path))  # File → Open Data Set's choice of reader
    assert data.label == "nb_6563_scans=0-2_im"
    assert [cid.label for cid in data.main_components] == ["Intensity", "Time", "Cavity error"]
    values = data.get_component("Intensity").data
    assert _mapped(values)
    np.testing.assert_array_equal(values, fits.getdata(path)[:, 0])
    assert isinstance(data.coords, _TabularWCS)
    assert data.shape == (3, 5, 12, 16)
    assert "phys.polarization.stokes" not in data.coords.world_axis_physical_types
    tables = data.meta["VAR-EXT"]
    assert {name: column.shape for name, column in tables.items()} == {
        "DATE-AVG": (3, 5, 1, 1),  # on the cube's axes, 1 long along those it does not change on
        "ATMOS_R0": (3, 2),  # at times of its own
        "TIME-ATMOS_R0": (3,),
    }
    write_sst_cube(tmp_path / "stokes.fits", (3, 4, 5, 12, 16))
    stokes = sst_data(tmp_path / "stokes.fits")
    assert stokes.shape == (3, 4, 5, 12, 16)
    assert stokes.meta["VAR-EXT"]["DATE-AVG"].shape == (3, 1, 5, 1, 1)
    assert data.meta["SPECSYS"] == "TOPOCENT"  # astropy needs one beside OBSGEO
    assert describe.role(data) == "sst"
    assert describe.timed(data)  # in the time sync of the SST cubes whose scans lie within a cadence of its own


def test_time_and_wavelengths_are_the_table_s_at_every_pixel(tmp_path):
    # glue's own reader gave every tuning of a scan the time of its first: astropy says time depends on the scan only
    path = tmp_path / "cube.fits"
    coord = write_sst_cube(path, drift=(5.0, -3.0), roll=10.0)
    data = sst_data(path)
    times = np.datetime64(DATEREF, "ns") + np.round(coord[:, :, 0, 0, 3] * 1e9).astype("timedelta64[ns]")
    np.testing.assert_array_equal(data["Time"], np.broadcast_to(times[:, :, None, None], data.shape))
    # each scan's and tuning's, as the file's DATE-AVG table gives it
    dates = data.meta["VAR-EXT"]["DATE-AVG"].astype("datetime64[ns]")
    np.testing.assert_array_equal(data["Time"], np.broadcast_to(dates, data.shape))
    seconds, wavelength, lat, lon = data.world_component_ids
    np.testing.assert_allclose(data[seconds], np.broadcast_to(coord[:, :, :1, :1, 3], data.shape), rtol=1e-12)
    np.testing.assert_allclose(data[wavelength], np.broadcast_to(coord[:, :, :1, :1, 2], data.shape), rtol=1e-12)
    # the pointing of each scan, at the field's corners
    corners = data[lon][:, 0][:, [0, -1]][:, :, [0, -1]], data[lat][:, 0][:, [0, -1]][:, :, [0, -1]]
    np.testing.assert_allclose(corners, np.moveaxis(coord[:, 0, :, :, :2], -1, 0), atol=1e-9)


def test_a_file_that_is_no_whole_cube_says_so(tmp_path):
    # glue's error box says 'wrong load method?', and its details said "Keyword 'NAXIS4' not found."
    text, image, cube, damaged = (tmp_path / f"{name}.fits" for name in ("text", "image", "cube", "damaged"))
    text.write_text("no cube")
    fits.PrimaryHDU(np.zeros((4, 5))).writeto(image)
    write_sst_cube(cube)
    write_sst_cube(damaged)
    with fits.open(damaged, mode="update") as hdulist:
        del hdulist[0].header["PS1_0"]  # the name of its coordinates' table
    with pytest.raises(EOFError, match="damaged.fits is cut short or damaged: download it again"):
        sst_data(damaged)
    cube.write_bytes(cube.read_bytes()[:11520])  # within its values: 'Extension ('WCS-TAB', 1) not found.'
    for path, said in ((text, "is not a FITS file"), (image, "is not an SST CRISP or CHROMIS cube")):
        with pytest.raises((OSError, ValueError), match=f"{path.name} {said}"):
            sst_data(path)
    truncated = pytest.warns(AstropyUserWarning, match="File may have been truncated")
    with truncated, pytest.raises(EOFError, match="cube.fits is cut short or damaged: download it again"):
        sst_data(cube)


def test_the_table_of_the_coordinates_has_the_name_the_header_gives(tmp_path):
    write_sst_cube(tmp_path / "cube.fits")
    with fits.open(tmp_path / "cube.fits") as hdulist:
        hdulist["WCS-TAB"].name = "COORDINATES"
        for axis in (1, 2, 3, 5):
            hdulist[0].header[f"PS{axis}_0"] = "COORDINATES"
        hdulist.writeto(tmp_path / "renamed.fits")
    cube, renamed = (sst_data(tmp_path / name) for name in ("cube.fits", "renamed.fits"))
    for cid, other in zip(cube.world_component_ids, renamed.world_component_ids):
        np.testing.assert_array_equal(cube[cid], renamed[other])


def test_a_cube_s_values_are_mapped_read_only(tmp_path):
    # macOS kept each page read of a map of private copies, 1.4 GB after a pass of a 13 GB cube's scans
    write_sst_cube(tmp_path / "cube.fits")
    data = sst_data(tmp_path / "cube.fits")
    values = data.get_component(data.main_components[0]).data
    while not isinstance(values, mmap.mmap):
        values = values.base
    assert memoryview(values).readonly


def test_the_cavity_error_is_each_tuning_s_map(tmp_path):
    # CHROMIS's Ca II H & K cube has a map for each prefilter, by tuning, and none for its continuum tuning, where the
    # nominal wavelength is the one to take
    path = tmp_path / "cube.fits"
    write_sst_cube(path, shape=(2, 1, 7, 4, 5), prefilters=[range(3), range(3, 6)])
    data = sst_data(path)
    cavity = data.get_component("Cavity error")
    assert cavity.units == "nm"
    with fits.open(path) as hdulist:
        maps = [hdulist["WCSDVARR", version].data[:, :, 0] for version in (1, 2)]
    expected = np.concatenate([maps[0]] * 3 + [maps[1]] * 3 + [np.zeros_like(maps[0])], axis=1)
    np.testing.assert_array_equal(data["Cavity error"], np.broadcast_to(expected, data.shape))
    np.testing.assert_array_equal(data["Cavity error", (1, slice(None), 2, 3)], expected[1, :, 2, 3])
    # 5-D with four Stokes parameters
    write_sst_cube(tmp_path / "stokes.fits", shape=(2, 4, 7, 4, 5), prefilters=[range(3), range(3, 6)])
    stokes = sst_data(tmp_path / "stokes.fits")
    np.testing.assert_array_equal(stokes["Cavity error"], np.broadcast_to(expected[:, None], stokes.shape))


@pytest.mark.parametrize("stokes", [1, 4])
def test_the_inverse_is_wcslib_s_inside_the_table_and_takes_the_line_core_outside(tmp_path, stokes):
    path = tmp_path / "cube.fits"
    coord = write_sst_cube(path, (3, stokes, 5, 12, 16), drift=(5.0, -3.0), roll=10.0, core=1)
    coords = sst_data(path).coords
    assert coords.core == 1  # H-alpha's tuning, not the middle one
    i, stokes_i = ([0], [1]) if stokes == 4 else ([], [])  # the pixel and the value of Stokes I, if any
    rng = np.random.default_rng(0)
    pixels = [
        rng.uniform(-2, 17, 40),
        rng.uniform(-2, 13, 40),
        rng.integers(0, 5, 40),
        *[rng.integers(0, 4, 40) for _ in i],
        rng.integers(0, 3, 40),
    ]
    world = coords.pixel_to_world_values(*pixels)
    inside = WCS.world_to_pixel_values(coords, *world)  # NaN off the field, where this inverse goes on
    for got, wcslib, pixel in zip(coords.world_to_pixel_values(*world), inside, pixels):
        np.testing.assert_allclose(got, pixel, atol=1e-9)
        np.testing.assert_allclose(got[~np.isnan(wcslib)], wcslib[~np.isnan(wcslib)], atol=1e-6)  # wcslib's tolerance
    assert (~np.isnan(inside[0])).sum() >= 20
    # glue's CRVAL, 0, for a wavelength and time: the line core of the nearest scan, the first, where wcslib gives NaN
    lon, lat, *_ = coords.pixel_to_world_values(3.5, 7.25, 2, *i, 0)
    assert np.isnan(WCS.world_to_pixel_values(coords, lon, lat, 0, *stokes_i, 0)[0])
    x, y, wavelength, *pixel_i, scan = coords.world_to_pixel_values(lon, lat, 0, *stokes_i, 0)
    np.testing.assert_allclose([x, y, *pixel_i, scan], [3.5, 7.25, *i, 0], atol=1e-9)
    assert np.isnan(wavelength)
    # a time: the scan nearest it at the line core, ties to the earlier, where the middle tuning is 0.25 s later
    core = coord[1, 1, 0, 0, 3]
    for seconds, nearest_scan in ((core + 29, 1), (core + 30, 1), (core + 30.1, 2), (1e9, 2)):
        lon, lat, *_ = coords.pixel_to_world_values(3.5, 7.25, 2, *i, nearest_scan)
        got = coords.world_to_pixel_values(lon, lat, 0, *stokes_i, seconds)
        np.testing.assert_allclose(got[:2], [3.5, 7.25], atol=1e-9)


def test_the_line_core_is_the_tuning_nearest_the_line_nearest_wavelnth():
    # tunings of the SST archive's cubes, whose WAVELNTH is the prefilter's; the middle tuning of obs 495's Ca II
    # H & K cube is in Ca II H, but the line nearest its WAVELNTH is Ca II K
    chromis = [393.2674, 393.3675, 393.5326, 396.7562, 396.8415, 396.9, 399.9]
    assert _line_core(chromis, 395.0) == 1  # 393.3675 nm, Ca II K
    fe = [630.1883, 630.2183, 630.2363, 630.2483, 630.2543, 630.2783, 630.3083]
    assert _line_core(fe, 630.26) == 3  # 630.2483 nm, Fe I 630.25, the one of the two within the tunings
    # the line's NIST air wavelength, not redshifted by the Sun's gravity to 393.3671 nm
    assert _line_core([393.3660, 393.3672], 395.0) == 0  # Ca II K at 393.3663 nm
    # obs 492 Ca II 8542's 21 tunings, 9 and 10 each 3.0 pm from Ca II 854.2091 nm: the middle one, 10, not WAVELNTH's
    crisp = np.r_[853.9720965796, 854.1580965796 + 0.006 * np.arange(19), 854.4520965796]
    assert _line_core(crisp, 854.1) == 10
    # of two as near to 0.05 pm, 2.98 and 3.02 pm off, the one nearer the middle tuning; 0.1 pm apart, the nearer
    assert _line_core([853.9721, 854.20612, 854.21212, 854.2661, 854.4521], 854.1) == 2
    assert _line_core([853.9721, 854.20614, 854.21216, 854.2661, 854.4521], 854.1) == 1
    assert _line_core([500.0, 500.1, 500.2, 500.3], 500.12) == 1  # no line of the table: WAVELNTH's tuning
    assert _line_core(chromis) == 4  # without WAVELNTH, the line nearest the middle tuning: Ca II H


def _views(monkeypatch):
    """A list that records the view of each statistic glue computes."""
    views, compute = [], Data.compute_statistic

    def read(self, *args, view=None, **kwargs):
        views.append(view)
        return compute(self, *args, view=view, **kwargs)

    monkeypatch.setattr(Data, "compute_statistic", read)
    return views


def test_color_limits_sample_evenly_spaced_planes_rows_and_columns(monkeypatch, tmp_path):
    # glue's 10,000 random values each lie on another page of the file
    write_sst_cube(tmp_path / "cube.fits", (2, 1, 23, 49, 97))
    cube, values = sst_data(tmp_path / "cube.fits"), fits.getdata(tmp_path / "cube.fits")

    def random(*args):
        raise AssertionError("glue's random sample")

    monkeypatch.setattr("glue.core.data.random_indices_for_array", random)
    cid, views = cube.main_components[0], _views(monkeypatch)
    # 16 of the 46 planes, a tuning each, of either scan, and 25 of the rows and of the columns
    scans = [0, 0, 1, 0, 1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1]
    tunings = [0, 1, 3, 4, 6, 7, 9, 10, 12, 13, 15, 16, 18, 19, 21, 22]
    sample = values[scans, 0, tunings][:, ::2, ::4]
    for percentile in (0.25, 50, 99.75):
        limit = cube.compute_statistic("percentile", cid, percentile=percentile, random_subset=10000)
        assert limit == np.nanpercentile(sample, percentile)
    assert [index.ravel().tolist() for index in views[-1][:-2]] == [scans, tunings]
    # every plane of a cube of 16 or fewer, and 25 or 26 of the rows and of the columns
    for shape in ((2, 1, 8, 49, 97), (3, 1, 5, 51, 101)):
        path = tmp_path / f"{shape[2]}.fits"
        write_sst_cube(path, shape)
        small, sample = sst_data(path), fits.getdata(path)[..., ::2, ::4]
        for percentile in (0.25, 50, 99.75):
            limit = small.compute_statistic(
                "percentile", small.main_components[0], percentile=percentile, random_subset=10000
            )
            assert limit == np.nanpercentile(sample, percentile)
    # glue's own sample for an axis or a subset
    first = PixelSubsetState(cube, [slice(0, 1)] + [slice(None)] * 3)
    for where in ({"axis": (1, 2, 3)}, {"subset_state": first}):
        with pytest.raises(AssertionError, match="glue's random sample"):
            cube.compute_statistic("maximum", cid, random_subset=10000, **where)


@pytest.mark.parametrize("stokes", [1, 4])
def test_color_limits_of_a_line_are_glue_s_when_15_divides_the_scans(monkeypatch, tmp_path, stokes):
    # planes evenly spaced over the scan, Stokes and tuning together were each the first or last tuning, and the
    # line-core map opened black
    path, shape = tmp_path / "cube.fits", (30, stokes, 13, 40, 40)
    write_sst_cube(path, shape)
    k = np.arange(13)[:, None, None]
    with fits.open(path, mode="update") as hdul:
        noise = 1 + 0.02 * np.random.RandomState(0).standard_normal(shape)  # numpy's frozen stream
        hdul[0].data[...] = (1 - 0.8 * np.exp(-(((k - 6) / 2) ** 2))) * noise  # an absorption line, its core at 6
    cube = sst_data(path)
    cid, views = cube.main_components[0], _views(monkeypatch)
    monkeypatch.setattr(np.random, "randint", np.random.RandomState(0).randint)  # glue's sample, the same each run
    for percentile in (0.25, 99.75):
        glue = Data.compute_statistic(cube, "percentile", cid, percentile=percentile, random_subset=10000)
        limit = cube.compute_statistic("percentile", cid, percentile=percentile, random_subset=10000)
        assert limit == pytest.approx(glue, rel=0.02)
    # 16 planes, no two alike, of 16 scans, every Stokes parameter and every tuning, and 25 of their rows and columns
    plane = views[-1][:-2]
    assert np.broadcast(*views[-1]).shape == (16, 25, 25)
    assert len(set(zip(*(index.ravel() for index in plane)))) == 16
    assert [len(np.unique(index)) for index in plane] == ([16, 4, 13] if stokes == 4 else [16, 13])
    if stokes == 4:
        assert plane[1].ravel().tolist() == [0, 1, 2, 3] * 4  # the Stokes parameters in turn
        # U's noise level from the same scans, rows and columns, all at the continuum
        u = cube._sample(10000, 2, 12)
        assert [u[1].ravel().tolist(), u[2].ravel().tolist()] == [[2] * 16, [12] * 16]
        for axis in (0, 3, 4):
            np.testing.assert_array_equal(u[axis], views[-1][axis])


# where mmap has no madvise, as on Windows, an SST cube leaves every read to numpy: no hints, and no bands either
with_madvise = pytest.mark.skipif(
    not hasattr(mmap.mmap, "madvise"), reason="mmap has no madvise here, where an SST cube's reads are numpy's alone"
)


@with_madvise
@pytest.mark.parametrize("stokes", [1, 4])
def test_reads_of_the_file_ask_for_every_page_they_read_first(monkeypatch, tmp_path, stokes):
    # a cold file's pages came one fault at a time, 0.36-0.54 s an SST quicklook's scan step on Linux
    path, page, hinted, read = tmp_path / "cube.fits", mmap.PAGESIZE, set(), set()
    write_sst_cube(path, (2, stokes, 6, 30, 1100))  # planes of 132 KB, rows of 4400 bytes

    class Map(mmap.mmap):
        def madvise(self, option, start, length):
            assert length <= 128 << 10  # a call reads at most the readahead window
            hinted.update(range(start // page, (start + length) // page))
            return super().madvise(option, start, length)

    monkeypatch.setattr(mmap, "mmap", Map)  # astropy's memory map of the file
    monkeypatch.setattr(_Cube, "_band", lambda *args: None)  # every view through the map, the dense ones too
    cube = sst_data(path)
    cid, values = cube.main_components[0], fits.getdata(path, memmap=False).reshape(cube.shape)
    with fits.open(path) as hdulist:
        offset = hdulist[0].fileinfo()["datLoc"]
    strides = cube.get_component(cid).data.strides
    pages = (offset + sum(i * s for i, s in zip(np.ix_(*map(np.arange, cube.shape)), strides))) // page

    def get_data(self, key, view=None, _get_data=Data.get_data):
        if key is cid and view is not None:
            read.update(np.unique(pages[view]).tolist())
            assert read <= hinted  # asked for before glue reads them
        return _get_data(self, key, view=view)

    monkeypatch.setattr(Data, "get_data", get_data)

    def hints(compute, *args, **kwargs):
        hinted.clear()
        read.clear()
        result = compute(*args, **kwargs)
        assert read
        return result

    lead = (1, 0)[: cube.ndim - 3]  # scan 1, Stokes I
    # an Image panel's map, zoomed in to 330,000 pixels, and virtual slit, wavelength against y at x = 550, as glue reads
    image = hints(cube.compute_fixed_resolution_buffer, [*lead, 2, (0, 29, 300), (0, 1099, 1100)], target_cid=cid)
    np.testing.assert_array_equal(image, values[(*lead, 2)][np.linspace(0, 29, 300).round().astype(int)])
    slit = hints(cube.compute_fixed_resolution_buffer, [*lead, (0, 5, 6), (0, 29, 30), 550], target_cid=cid)
    np.testing.assert_array_equal(slit, values[(*lead, slice(None), slice(None), 550)])
    # a frame's limits and a point's spectrum, glue reading slices; a sampled statistic
    frame = SliceSubsetState(cube, [*lead, 3, slice(None), slice(None)])
    assert hints(cube.compute_statistic, "maximum", cid, subset_state=frame) == values[(*lead, 3)].max()
    point = PixelSubsetState(cube, [slice(k, k + 1) for k in lead] + [slice(None), slice(20, 21), slice(550, 551)])
    axes = tuple(k for k in range(cube.ndim) if k != cube.ndim - 3)
    spectrum = hints(cube.compute_statistic, "mean", cid, axis=axes, subset_state=point)
    np.testing.assert_array_equal(spectrum, values[(*lead, slice(None), 20, 550)])
    hints(cube.compute_statistic, "percentile", cid, percentile=50, random_subset=10000)


@with_madvise
@pytest.mark.parametrize("stokes", [1, 4])
def test_a_dense_view_reads_each_plane_s_band_and_a_sparse_one_the_map_s_pages(monkeypatch, tmp_path, stokes):
    # the full virtual slit of a 13 GB cube took 2.2-3.1 s cold over USB through the map's
    # pages, hinted or not, where reading each tuning plane's band took 0.47 s
    path, banded, hinted = tmp_path / "cube.fits", [], []
    # rows of 6.4 KB, a page or two on either page size, so every row's pages run together as a real cube's 7 KB rows do
    write_sst_cube(path, (2, stokes, 6, 30, 1600))
    cube = sst_data(path)
    cid, values = cube.main_components[0], fits.getdata(path, memmap=False).reshape(cube.shape)

    def band(self, *args, _band=_Cube._band):
        result = _band(self, *args)
        banded.append(result is not None)
        return result

    monkeypatch.setattr(_Cube, "_band", band)
    monkeypatch.setattr(_Cube, "_hint", lambda self, *args: hinted.append(args))
    lead = [[k] for k in (1, 0)[: cube.ndim - 3]]  # scan 1, Stokes I
    slit = np.ix_(*lead, np.arange(6), np.r_[np.arange(30)[::-1], 7, 7], [800])  # every row, out of order, two twice
    np.testing.assert_array_equal(cube.get_data(cid, slit), values[slit])
    sparse = np.ix_(*lead, np.arange(6), [0, 29], [800])  # 2 of the 30 rows, their band 12 times their pages
    np.testing.assert_array_equal(cube.get_data(cid, sparse), values[sparse])
    plane = np.ix_(*lead, [2], np.arange(30), np.arange(1600))  # a map, every row and column
    np.testing.assert_array_equal(cube.get_data(cid, plane), values[plane])
    assert banded == [True, False, True]
    assert len(hinted) == 1  # the sparse view's


def test_the_time_axis_is_named_scan_time(tmp_path):
    """glue names an SST cube's time axis, its sliders' and axes', 'Scan Time', not SSTRED's sentence."""
    path = tmp_path / "cube.fits"
    write_sst_cube(path)
    names = ("Spatial X", "Spatial Y", "Wavelength", "Time since DATEREF, increases with dim. 3 and 5")
    with fits.open(path, mode="update") as hdulist:  # as SSTRED names them
        for axis, name in zip((1, 2, 3, 5), names):
            hdulist[0].header[f"CNAME{axis}"] = name
    cube = sst_data(path)
    assert [cid.label for cid in cube.world_component_ids] == ["Scan Time", "Wavelength", "Spatial Y", "Spatial X"]


@pytest.mark.parametrize("stokes", [1, 4])
def test_a_nan_pixel_is_nan_on_the_axes_of_the_table_alone(tmp_path, stokes):
    """
    For each set of NaN pixel axes, as astropy 8.0.3 gave: astropy 8.1's wcslib crashes on them on x86-64
    (astropy#20919), where alone this fails without glue_patches' `_all_pix2world`.
    """
    write_sst_cube(tmp_path / "cube.fits", (3, stokes, 5, 12, 16), drift=(5.0, -3.0))
    wcs = sst_data(tmp_path / "cube.fits").coords
    n, inside = wcs.pixel_n_dim, wcs.pixel_to_world_values(*[2.0] * wcs.pixel_n_dim)
    assert np.isfinite(inside).all()
    for lost in itertools.product([False, True], repeat=n):
        on_stokes = [n == 5 and axis == 3 for axis in range(n)]
        table = any(gone for gone, own in zip(lost, on_stokes) if not own)
        expected = [np.nan if (gone if own else table) else at for at, gone, own in zip(inside, lost, on_stokes)]
        pixels = [np.array([np.nan if gone else 2.0, 2.0]) for gone in lost]
        np.testing.assert_allclose(np.transpose(wcs.pixel_to_world_values(*pixels)), [expected, inside], rtol=1e-12)
        np.testing.assert_allclose(wcs.pixel_to_world_values(*[pixel[0] for pixel in pixels]), expected, rtol=1e-12)


def test_an_image_viewer_shows_a_cube_without_specsys(app, qtbot, tmp_path):
    # astropy refuses an empty SPECSYS beside the observatory's place, and no viewer took the cube
    path = tmp_path / "cube.fits"
    write_sst_cube(path, drift=(5.0, -3.0))
    data = app.load_data(str(path))  # File → Open Data Set
    viewer = app.new_data_viewer(ImageViewer, data=data)
    readout = viewer.toolbar.tools["solar:frame_time"].label
    for slices in ((0, 0, 0, 0), (2, 4, 0, 0)):  # the scan and tuning sliders, and that tuning's time
        viewer.state.slices = slices
        qtbot.wait(20)  # the time sync, which the readout gives too
        wavelength = describe.wavelengths(data)[0][slices[1]]
        clock = np.datetime_as_string(data["Time", slices], unit="s")[11:]
        assert readout.text() == f"{wavelength:.2f} Å · {clock} · {leads()}"
    assert viewer.layers[0].enabled


def test_a_table_of_more_points_than_the_field_s_corners_takes_wcslib_s_inverse(tmp_path):
    # the loader's own inverse solves SSTRED's tables of the field's corners only
    path = tmp_path / "cube.fits"
    write_sst_cube(path, drift=(5.0, -3.0), roll=10.0, knots=3)
    coords = sst_data(path).coords
    world = coords.pixel_to_world_values(3.5, 7.25, 2, 1)
    np.testing.assert_allclose(coords.world_to_pixel_values(*world), [3.5, 7.25, 2, 1], atol=1e-6)
    assert np.isnan(coords.world_to_pixel_values(*world[:2], 0, 0)[0])  # wcslib's NaN outside the table


def test_glue_s_autolinker_leaves_the_table_s_celestial_axes_whole(tmp_path):
    # glue's autolinker took the celestial axes of a cube and a map, which wcslib cut out of the cube's table and
    # crashed (SIGSEGV)
    write_sst_cube(tmp_path / "cube.fits")
    cube = sst_data(tmp_path / "cube.fits")
    assert not cube.coords.has_celestial
    header = {"CTYPE1": "HPLN-TAN", "CTYPE2": "HPLT-TAN", "CUNIT1": "arcsec", "CUNIT2": "arcsec", "CRVAL1": -55}
    find_possible_links(DataCollection([Data(x=np.zeros((4, 5)), coords=WCS(header)), cube]))


def test_glue_suggests_links_whatever_the_order_the_cubes_and_maps_are_opened_in(tmp_path):
    # a cube before a map raised ValueError out of glue's autolinker, and one with Stokes before one without IndexError,
    # and it suggested no link of any pair
    write_sst_cube(tmp_path / "stokes.fits", shape=(3, 4, 5, 12, 16))
    write_sst_cube(tmp_path / "cube.fits")
    stokes, cube = (sst_data(tmp_path / name) for name in ("stokes.fits", "cube.fits"))
    header = {"CTYPE1": "HPLN-TAN", "CTYPE2": "HPLT-TAN", "CUNIT1": "arcsec", "CUNIT2": "arcsec", "CRVAL1": -55}
    maps = [Data(x=np.zeros((4, 5)), coords=WCS(header)) for _ in range(2)]
    for first, second in ((stokes, cube), (stokes, maps[0]), (cube, maps[0])):
        with pytest.raises(IncompatibleWCS):
            WCSLink(first, second)
    [links] = find_possible_links(DataCollection([stokes, cube, *maps])).values()
    assert [(link.data1, link.data2) for link in links] == [tuple(maps)]


def test_a_session_and_the_last_session_restore_a_cube_and_its_viewer(qtbot, monkeypatch, tmp_path):
    # glue rebuilt the coordinates from their header alone, without their table ('HDUList is required')
    monkeypatch.setattr(glue.config, "CFG_DIR", str(tmp_path / ".glue"))  # glue's settings folder, not the user's
    path = tmp_path / "cube.fits"
    write_sst_cube(path, drift=(5.0, -3.0), roll=10.0, prefilters=[range(2), range(2, 5)], core=1)
    glue_solar.setup()
    app = GlueApplication()  # not given to qtbot, which cannot close it once glue-qt has deleted it as it closed
    monkeypatch.setattr(app, "report_error", lambda message, detail: pytest.fail(detail))  # not glue's modal dialog
    data = app.load_data(str(path))  # File → Open Data Set
    app.new_data_viewer(ImageViewer, data=data).state.slices = (2, 3, 0, 0)
    app.save_session(str(tmp_path / "cube.glu"))
    app.show()
    app.close()  # as File → Quit does, which keeps the last session
    fresh = GlueApplication()
    next(action for action in fresh._actions["plugins"] if action.text() == "Restore last session").trigger()
    for restored in (GlueApplication.restore_session(str(tmp_path / "cube.glu")), fresh._new_application):
        qtbot.addWidget(restored)
        [cube] = restored.data_collection
        assert isinstance(cube.coords, _TabularWCS)
        pixels = np.meshgrid(*map(np.arange, cube.shape[::-1]), indexing="ij")
        for got, expected in zip(
            cube.coords.pixel_to_world_values(*pixels), data.coords.pixel_to_world_values(*pixels)
        ):
            np.testing.assert_allclose(got, expected, rtol=1e-12)
        world = data.coords.pixel_to_world_values(*pixels)
        for got, expected in zip(cube.coords.world_to_pixel_values(*world), pixels):
            np.testing.assert_allclose(got, expected, atol=1e-9)
        for component in ("Intensity", "Time", "Cavity error"):
            np.testing.assert_array_equal(cube[component], data[component])
        assert cube.coords.core == 1
        for name, values in data.meta["VAR-EXT"].items():  # read from the file again, not held in the session
            np.testing.assert_array_equal(cube.meta["VAR-EXT"][name], values)
        assert "ATMOS_R0" not in (tmp_path / "cube.glu").read_text()
        assert tuple(restored.viewers[0][0].state.slices) == (2, 3, 0, 0)
    monkeypatch.setattr(restored, "report_error", lambda message, detail: pytest.fail(detail))
    restored.save_session(str(tmp_path / "again.glu"))  # from a restored session
    again = restore(qtbot, monkeypatch, tmp_path / "again.glu", show=True)
    [cube] = again.data_collection
    np.testing.assert_array_equal(cube.meta["VAR-EXT"]["DATE-AVG"], data.meta["VAR-EXT"]["DATE-AVG"])


def _sst_pixels(coord, lon, lat, when, shape, scale, roll):
    """
    The pixel (x, y) of a cube ``write_sst_cube`` wrote with ``coord``, ``shape``, ``scale`` and ``roll`` at ``lon``,
    ``lat`` in the scan nearest each time ``when``, timed by its line core, the middle tuning, from the cube's own
    geometry.
    """
    *_, tunings, rows, columns = shape
    seconds = (when - np.datetime64(DATEREF)) / np.timedelta64(1, "s")
    scans = coord[:, tunings // 2, 0, 0, 3]
    scan = np.argmin(abs(np.asarray(seconds)[..., None] - scans), axis=-1)
    du, dv = lon - coord[scan, 0, :, :, 0].mean((-1, -2)), lat - coord[scan, 0, :, :, 1].mean((-1, -2))
    cos, sin = np.cos(np.deg2rad(roll)), np.sin(np.deg2rad(roll))
    return (cos * du + sin * dv) / scale + (columns - 1) / 2, (cos * dv - sin * du) / scale + (rows - 1) / 2


def test_link_hpc_links_a_map_or_an_sst_cube_only_when_named(tmp_path, sns):
    # called directly, link_hpc links IRIS data only, as loading data does, and the datasets ``others`` names
    sji, raster = sns
    lon, lat, _ = sji.coords.pixel_to_world_values(18, 20, 0)
    aia = _sunpy_map(lon, lat, 0.6, (80, 160), "aia", obstime=sji.meta["DATE_OBS"])
    write_sst_cube(tmp_path / "cube.fits")
    cube = sst_data(tmp_path / "cube.fits")
    dc = DataCollection([aia, cube, sji, raster])
    dc.add_link(link_hpc(dc))
    assert linked_data(dc) == {sji, raster}
    assert type(aia.coords) is WCS  # nor locked
    assert type(cube.coords) is _TabularWCS
    dc.add_link(link_hpc(dc, others=[aia, cube]))
    assert linked_data(dc) == {sji, raster, aia, cube}


@pytest.mark.parametrize("stokes", [1, 4])
def test_once_linked_an_sst_region_or_point_selects_the_iris_pixels_at_its_place(tmp_path, sns, stokes):
    # glue gave the cube's wavelength and time their CRVAL, 0, outside its table, which selected nothing; a mosaic's
    # pointing changes with each scan, so each SJI frame and raster exposure takes the scan nearest it
    sji, raster = sns
    frames = describe.times(sji, 0)
    start, cadence = (frames[10] - np.datetime64(DATEREF)), (frames[-1] - frames[10]) / 3  # from the 11th frame
    shape, scale, roll = (4, stokes, 5, 30, 40), 1.1, 8.0
    seconds = [time / np.timedelta64(1, "s") for time in (start, cadence)]
    coord = write_sst_cube(tmp_path / "cube.fits", shape, (-55.0, -400.0), (4.0, -3.0), scale, roll, *seconds)
    cube = sst_data(tmp_path / "cube.fits")
    dc = DataCollection([sji, raster, cube])
    keep_hpc_linked(dc)
    roi = RectangularROI(10.3, 29.6, 6.2, 21.7)
    region = RoiSubsetState(xatt=cube.pixel_component_ids[-1], yatt=cube.pixel_component_ids[-2], roi=roi)
    with pytest.raises(IncompatibleAttribute):  # linked on request only
        sji.get_mask(region)
    assert not isinstance(cube.coords, LockedWCS)  # nor behind the WCS lock until then
    keep_hpc_linked(dc, others=dc)  # 'Link helioprojective coordinates'
    assert isinstance(cube.coords, LockedWCS)
    for data, mask in ((sji, sji.get_mask(region)), (raster, raster.get_mask(region)[..., 0])):
        index = np.indices(mask.shape)
        if data is sji:
            lon, lat, _ = sji.coords.pixel_to_world_values(*index[::-1])
        else:
            _, lat, lon = raster.coords.pixel_to_world_values(0, index[1], index[0])
        (xc, yc), half_width, half_height = roi.center(), roi.width() / 2, roi.height() / 2

        def inside(when, margin=0):
            x, y = _sst_pixels(coord, lon, lat, when, shape, scale, roll)
            return (abs(x - xc) < half_width + margin) & (abs(y - yc) < half_height + margin)

        when = describe.times(data, 0)[index[0]]
        expected, edge = inside(when), inside(when, 0.01) != inside(when, -0.01)
        assert expected.sum() >= 50
        assert edge.sum() <= expected.sum() // 20
        np.testing.assert_array_equal(mask[~edge], expected[~edge])
        assert (inside(frames[0]) != expected).sum() >= 10  # not in the first scan's pointing throughout
    # glue's Pixel point, at the cube's first tuning: the raster's exposure and slit row nearest it, and in the slit-jaw
    # frame nearest its scan, the pixel there; at the first scan with the scan free, and at a scan's own pointing with
    # it fixed, as the quicklook fixes it and any Stokes parameter, which reach no IRIS axis
    exposure, slit = np.indices(raster.shape[:2])
    _, lats, lons = raster.coords.pixel_to_world_values(0, slit, exposure)
    quicklook_point = [slice(2, 3)] + [slice(1, 2)] * (stokes > 1)
    for scan, fixed in ((0, [slice(None)] * (cube.ndim - 3)), (2, quicklook_point)):
        point = PixelSubsetState(cube, [*fixed, slice(None), slice(15, 16), slice(30, 31)])
        lon, lat, *_ = cube.coords.pixel_to_world_values(30, 15, 0, *[0] * (stokes > 1), scan)
        assert point._to_linked_pixel_coords(raster) == [
            *np.unravel_index(np.argmin(np.hypot(lons - lon, lats - lat)), raster.shape[:2]),
            None,
        ]
        when = np.datetime64(DATEREF) + np.timedelta64(int(coord[scan, 2, 0, 0, 3] * 1e9), "ns")
        [frame], _ = describe.nearest([when], frames)
        x, y, _ = sji.coords.world_to_pixel_values(lon, lat, sji.coords.pixel_to_world_values(0, 0, frame)[2])
        assert point._to_linked_pixel_coords(sji) == [frame, round(float(y)), round(float(x))]


@pytest.fixture
def sst_app(qtbot, monkeypatch):
    """An application whose modal dialogs fail the test, with glue's large-data prompt set to fire on any size."""
    monkeypatch.setattr(ProfileViewer, "large_data_size", 1)
    return bare_app_for(qtbot, monkeypatch)


def stokes_cube(path, shape=(3, 4, 5, 12, 16), line="H-alpha", **kwargs):
    """A cube ``write_sst_cube`` writes at ``path``, named as the archive names ``line``, and its file's values."""
    write_sst_cube(path, shape, drift=(5.0, -3.0), **kwargs)
    fits.setval(path, "WAVEBAND", value=line)
    return sst_data(path), fits.getdata(path)


def check_sst_panels(viewers, values, group):
    """
    Each panel of an SST quicklook is the file's ``values`` at the point, its scan and Stokes, and the wavelengths
    shown; a cube of intensities has no Stokes axis.
    """
    point = group.subset_state.slices
    s, k, y, x = point[0].start, point[1].start if len(point) == 5 else 0, point[-2].start, point[-1].start
    w, wing = viewers["map"].state.slices[-3], viewers["wing"].state.slices[-3]
    images = {"map": values[s, k, w], "wing": values[s, k, wing], "slit": values[s, k, :, :, x].T}
    images["wavelength"] = values[:, k, :, y, x]
    for role, expected in images.items():
        np.testing.assert_array_equal(viewers[role].state.layers[0].get_sliced_data(), expected)
    for stokes, spectrum in enumerate(viewers["spectra"]):
        np.testing.assert_array_equal(spectrum.state.layers[0].profile[1], values[s, stokes, :, y, x])
    np.testing.assert_array_equal(viewers["curve"].state.layers[0].profile[1], values[:, k, w, y, x])


def test_the_sst_quicklook_shows_a_cube_in_its_panels(sst_app, qtbot, tmp_path):
    # the maps and the virtual slit on top, the spectra of I, Q, U and V below them, then wavelength against time
    # and the light curve at the point, every panel computing only the point
    cube, values = stokes_cube(tmp_path / "cube.fits")
    viewers = quicklook(sst_app, [cube])
    assert sst_app.tab_names[-1] == "SST H-alpha"
    titles = [[viewer.state.title for viewer in row] for row in viewers["rows"]]
    assert titles == [
        ["H-alpha map", "H-alpha second map", "H-alpha virtual slit"],
        ["H-alpha Stokes I", "H-alpha Stokes Q", "H-alpha Stokes U", "H-alpha Stokes V"],
        ["H-alpha λ–time", "H-alpha light curve"],
    ]
    assert set(sst_app.viewers[-1]) == {viewer for row in viewers["rows"] for viewer in row}
    pixel = cube.pixel_component_ids
    # the map at the line core, H-alpha's tuning, the second map at the first, with per-frame limits, the point at
    # the map's center in scan 0 and Stokes I
    for role, x, y, tuning in (("map", 4, 3, 2), ("wing", 4, 3, 0), ("slit", 2, 3, 2), ("wavelength", 2, 0, 2)):
        state = viewers[role].state
        assert isinstance(viewers[role], QuicklookImageViewer)
        assert (state.x_att, state.y_att, state.slices) == (pixel[x], pixel[y], (0, 0, tuning, 6, 8))
        assert (state.layers[0].percentile, state.layers[0].stretch_global) == (99.5, role != "wing")
    frame = np.percentile(values[0, 0, 0], [0.25, 99.75])
    assert (viewers["wing"].state.layers[0].v_min, viewers["wing"].state.layers[0].v_max) == pytest.approx(tuple(frame))
    [group] = sst_app.session.edit_subset_mode.edit_subset
    assert group.label == "Point"
    assert group.subset_state.slices == [slice(0, 1), slice(0, 1), slice(None), slice(6, 7), slice(8, 9)]
    assert viewers["map"].toolbar.active_tool.tool_id == "image:point_selection"
    for viewer in [*viewers["spectra"], viewers["curve"]]:  # no profile of the whole cube, which glue asks about
        [layer] = viewer.state.layers
        assert layer.layer.group is not group
        assert layer.layer.data is cube
    np.testing.assert_allclose(viewers["spectra"][0].state.layers[0].profile[0], 656.28 + 0.01 * np.arange(-2, 3))
    assert viewers["curve"].state.x_att is cube.world_component_ids[0]  # time, not an index
    check_sst_panels(viewers, values, group)
    # in rows, the Point window and the Panels list below them
    tops = [{viewer.parent().y() for viewer in row} for row in viewers["rows"]]
    assert [len(top) for top in tops] == [1, 1, 1]
    assert tops[0].pop() < tops[1].pop() < tops[2].pop()
    window = point_window(sst_app)
    assert window.parent().y() > viewers["curve"].parent().y()
    assert entries(panels_list(sst_app)) == [(title, True) for row in titles for title in row]
    # the image panels without axes, until 'Hide axes' on one shows them all; the spectra and light curve
    # keep theirs
    images = [viewers[role] for role in ("map", "wing", "slit", "wavelength")]
    profiles = [*viewers["spectra"], viewers["curve"]]
    assert [viewer.axes.axison for viewer in images + profiles] == [False] * 4 + [True] * 5
    viewers["wing"].toolbar.actions["solar:hide_axes"].trigger()
    assert all(viewer.axes.axison for viewer in images)
    settle(qtbot, window)
    lon, lat, wavelength, _, _ = cube.coords.pixel_to_world_values(8, 6, 2, 0, 0)
    position = f'{lon:.2f}" {lat:.2f}" {wavelength * 10:.3f} Å'
    time = str(np.datetime_as_string(cube["Time", 0, 0, 2, 6, 8], unit="ms"))
    value = f"{values[0, 0, 2, 6, 8]:.6g}"
    assert rows(window) == [[cube.label, "scan 0, Stokes 0, λ 2, y 6, x 8", position, time, "", value, leads()]]
    # a click, the scan, Stokes and wavelength sliders: every panel follows
    select_point(viewers["map"], 3, 7)
    slide(viewers["map"], 0, 2)
    slide(viewers["map"], 1, 3)
    slide(viewers["map"], 2, 4)
    qtbot.wait(20)
    check_sst_panels(viewers, values, group)
    # a cube of intensities, without a Stokes axis, has one spectrum, the '&' of CHROMIS's line not a shortcut in
    # Qt's titles; its maps open at its line core, here its second tuning, and at the scan of the time the other
    # cube's quicklook left; one cube to a tab
    single, values = stokes_cube(tmp_path / "single.fits", shape=(3, 1, 5, 12, 16), line="Ca II H & K", core=1)
    viewers = quicklook(sst_app, [single])
    assert sst_app.tab_names[-1] == "SST Ca II H and K"
    assert [viewer.state.title for viewer in viewers["rows"][1]] == ["Ca II H and K spectrum"]
    pixel = single.pixel_component_ids
    for role, x, y, tuning in (("map", 3, 2, 1), ("wing", 3, 2, 0), ("slit", 1, 2, 1), ("wavelength", 1, 0, 1)):
        state = viewers[role].state
        assert (state.x_att, state.y_att, state.slices) == (pixel[x], pixel[y], (2, tuning, 6, 8))
    [group] = sst_app.session.edit_subset_mode.edit_subset
    assert group.subset_state.slices == [slice(2, 3), slice(None), slice(6, 7), slice(8, 9)]
    check_sst_panels(viewers, values, group)
    window = point_window(sst_app)
    settle(qtbot, window)
    assert rows(window)[0][1] == "scan 2, λ 1, y 6, x 8"
    # a click takes the scan of the map's slider; the scan and wavelength sliders: every panel follows
    slide(viewers["map"], 0, 1)
    select_point(viewers["map"], 3, 7)
    slide(viewers["map"], 1, 4)
    qtbot.wait(20)
    assert group.subset_state.slices == [slice(1, 2), slice(None), slice(7, 8), slice(3, 4)]
    check_sst_panels(viewers, values, group)
    with pytest.raises(ValueError, match="one cube"):
        quicklook(sst_app, [cube, single])


def test_an_sst_cube_s_spectra_label_its_lines_in_air(sst_app, tmp_path):
    # an SST cube, without WAVEREF, takes the ground-based lines in air, as SSTRED's wavelengths are, where IRIS's
    # labeled none: on its spectra, in 'Lines in this range…', and as its rest wavelength, which gives it km / s
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    spectrum = quicklook(sst_app, [cube])["spectra"][0]
    assert spectrum.toolbar.tools["solar:lines"].positions() == [("H-alpha", [pytest.approx(656.279)])]
    assert rest_wavelength(cube) == 6562.79
    assert "km / s" in type(spectrum.state).x_display_unit.get_choices(spectrum.state)
    tool = spectrum.toolbar.tools["solar:lines_in_range"]
    tool.activate()
    listing = tool.dialog.findChild(QListWidget)
    assert tool.dialog.windowTitle().startswith("SST lines in ")
    assert [listing.item(i).text() for i in range(listing.count())] == ["H-alpha 6562.790 Å"]
    # of Ca II H and K, the line at its line core, here H's
    write_sst_cube(tmp_path / "hk.fits", waves=[393.366, 396.827, 396.837, 396.847, 396.857])
    assert rest_wavelength(sst_data(tmp_path / "hk.fits")) == 3968.47


def test_a_path_typed_gives_the_diagram_of_the_same_path_clicked(sst_app, qtbot, monkeypatch, tmp_path):
    # 'Path from points…' takes vertices typed in the image's pixels, as clicks give them
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    toolbar = quicklook(sst_app, [cube])["map"].toolbar
    toolbar.tools["solar:path"]._open_or_update(np.array([2.0, 12.0]), np.array([3.0, 9.0]))
    monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args: ("2, 3\n12 9\n", True))
    modes = toolbar.widgetForAction(toolbar.actions["solar:modes"]).menu()
    typed_path = next(action for action in modes.actions() if action.text() == "Path from points…")
    typed_path.trigger()
    clicked, typed = [data for data in sst_app.data_collection if isinstance(data, PathData)]
    np.testing.assert_array_equal(np.column_stack([typed.x, typed.y]), np.column_stack([clicked.x, clicked.y]))
    np.testing.assert_array_equal(typed[typed.main_components[0]], clicked[clicked.main_components[0]])
    # a path under a pixel long, or a vertex not a number, gives a message, where the dialog closed on nothing
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QMessageBox, "exec_", lambda box: shown.append(box.text()))
    for text in ("5 5\n5 5", "nan 1\n5 5"):
        monkeypatch.setattr(QInputDialog, "getMultiLineText", lambda *args, text=text: (text, True))
        typed_path.trigger()
    assert [text.split("\n")[1] for text in shown] == [
        "Path is shorter than spacing",
        "Type two or more vertices, each an x and a y on a line of its own.",
    ]


def test_a_path_diagram_gives_the_cavity_error_at_its_samples(tmp_path):
    # glue-core reads the cube with index arrays, which the cavity error's dask refuses
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    x, y = cube.pixel_component_ids[4], cube.pixel_component_ids[3]
    path = PathData(cube, x, np.array([2.0, 12.0]), y, np.array([3.0, 9.0]))
    np.testing.assert_array_equal(path["Cavity error"], np.asarray(cube["Cavity error"])[..., [3, 9], [2, 12]])


def test_both_maps_open_on_the_field(sst_app, tmp_path):
    # not a mosaic's NaN border, the field from the color limits' sample's rows read whole, 2 or 3 apart here: the
    # field's rows 10 to 50 and columns 20 to 59 within a row step, never cropped
    path, rotated = tmp_path / "mosaic.fits", tmp_path / "rotated.fits"
    for each in (path, rotated):
        write_sst_cube(each, (16, 1, 2, 60, 60))
    y, x = np.indices((60, 60))
    with fits.open(path, mode="update") as hdul, fits.open(rotated, mode="update") as tilted:
        hdul[0].data[..., :10, :] = hdul[0].data[..., 51:, :] = hdul[0].data[..., :20] = np.nan
        # a field at 45°, its corners at rows 10 and 50 and columns 11 and 51: sampled row 10's only finite value lies
        # between sampled columns 30 and 32
        tilted[0].data[..., abs(x - 31) + abs(y - 30) > 20] = np.nan
    assert sst_data(rotated)._field == ((8, 51), (8, 54))
    cube = sst_data(path)
    assert cube._field == ((8, 51), (17, 59))
    (y0, y1), (x0, x1) = cube._field
    sst_app.resize(1800, 1100)
    sst_app.show()  # for resizes to reach the canvas
    viewers = quicklook(sst_app, [cube])
    panels = panels_list(sst_app)
    # at open, and once the virtual slit off widens the maps and on again, as long as not moved by hand
    for on in (None, False, True):
        if on is not None:
            tick(panels, viewers["slit"].state.title, on=on)
            panels.apply()
        for viewer in (viewers["map"], viewers["wing"]):
            state, box = viewer.state, viewer.axes.get_window_extent()
            x, y = (state.x_min, state.x_max), (state.y_min, state.y_max)
            # the field whole, its rows or its columns spanning the view at the axes' aspect
            assert x[0] <= x0 - 0.5 < x1 + 0.5 <= x[1]
            assert y[0] <= y0 - 0.5 < y1 + 0.5 <= y[1]
            assert y == pytest.approx((y0 - 0.5, y1 + 0.5)) or x == pytest.approx((x0 - 0.5, x1 + 0.5))
            assert np.ptp(y) / np.ptp(x) == pytest.approx(box.height / box.width)
    state = viewers["map"].state
    state.x_min, state.x_max = 30, 40
    tick(panels, viewers["slit"].state.title, on=False)
    panels.apply()
    assert (state.x_min + state.x_max) / 2 == pytest.approx(35)


def test_q_u_and_v_show_scaled_with_their_noise_level(sst_app, qtbot, tmp_path):
    # Q and U at ±5 times their noise level, V at ±10, the noise level their spectra show about 0; glue's
    # 99.5% over the whole cube, I's values mostly, showed them flat
    path = tmp_path / "cube.fits"
    write_sst_cube(path, (3, 4, 5, 12, 16), core=1)  # the continuum is tuning 4, the farther end
    rng = np.random.default_rng(0)
    with fits.open(path, mode="update") as hdul:
        hdul[0].data[:, 0] = rng.normal(1000, 10, (3, 5, 12, 16))
        hdul[0].data[:, 1:] = rng.normal(0, 1, (3, 3, 5, 12, 16)) * np.array([1, 1.5, 2])[:, None, None, None]
        hdul[0].data[:, 1:, :4, :6] += 20  # polarized in the line
        hdul[0].data[:, 1:, 4, :, -2:] = np.nan  # a mosaic's edge
        values = hdul[0].data.copy()
    viewers = quicklook(sst_app, [sst_data(path)])
    # the standard deviation from the median absolute deviation of every value at the continuum, as a cube of 16
    # planes of it or fewer gives
    noise = [mad_std(values[:, stokes, 4], ignore_nan=True) for stokes in (1, 2, 3)]
    bands = [[p for p in viewer.axes.patches if p.get_gid() == "solar:noise"] for viewer in viewers["spectra"]]
    assert [[(band.get_y(), band.get_y() + band.get_height()) for band in shown] for shown in bands] == [
        [],
        *[[(pytest.approx(-sigma), pytest.approx(sigma))] for sigma in noise],
    ]
    # the spectra at the point, noise alone, over the maps' range
    for spectrum, limit in zip(viewers["spectra"][1:], np.multiply((5, 5, 10), noise)):
        assert (spectrum.state.y_min, spectrum.state.y_max) == (pytest.approx(-limit), pytest.approx(limit))
    layers = [viewers[role].state.layers[0] for role in ("map", "wing", "slit", "wavelength")]
    whole = [(layer.v_min, layer.v_max) for layer in layers]
    assert [layer.percentile for layer in layers] == [99.5] * 4
    for stokes in (1, 2, 3, 0):
        slide(viewers["map"], 1, stokes)
        qtbot.waitUntil(lambda: all(layer.viewer_state.slices[1] == stokes for layer in layers))
        for role in ("map", "wing", "slit", "wavelength"):  # which said nothing of it
            assert readout(viewers[role]).startswith(f"Stokes {'IQUV'[stokes]} · ")
        if stokes == 0:  # glue's again
            assert [(layer.v_min, layer.v_max, layer.percentile) for layer in layers] == [(*w, 99.5) for w in whole]
            continue
        limit = (5, 5, 10)[stokes - 1] * noise[stokes - 1]
        for layer in layers:
            assert (layer.v_min, layer.v_max) == (pytest.approx(-limit), pytest.approx(limit))
        assert limit < 0.03 * (whole[0][1] - whole[0][0])  # the few % of glue's range they took
    # 'Per-frame limits' on at V, then at Q: glue's 99.5% of the frame shown; off: ±5 times Q's noise level again
    per_frame = viewers["map"].toolbar.actions["solar:per_frame_limits"]
    slide(viewers["map"], 1, 3)
    qtbot.waitUntil(lambda: layers[0].viewer_state.slices[1] == 3)
    per_frame.trigger()
    frame = np.percentile(values[0, 3, 1], [0.25, 99.75])
    assert (layers[0].v_min, layers[0].v_max, layers[0].percentile) == (*map(pytest.approx, frame), 99.5)
    slide(viewers["map"], 1, 1)
    qtbot.waitUntil(lambda: layers[0].viewer_state.slices[1] == 1)
    frame = np.percentile(values[0, 1, 1], [0.25, 99.75])
    assert (layers[0].v_min, layers[0].v_max, layers[0].percentile) == (*map(pytest.approx, frame), 99.5)
    per_frame.trigger()
    assert (layers[0].v_min, layers[0].v_max) == (pytest.approx(-5 * noise[0]), pytest.approx(5 * noise[0]))
    # V polarized everywhere and all NaN at the continuum: no noise level, and its spectrum's range still takes y = 0
    with fits.open(path) as hdul:
        hdul[0].data[:, 3] += 50
        hdul[0].data[:, 3, 4] = np.nan
        hdul.writeto(tmp_path / "nan.fits")
    cube = sst_data(tmp_path / "nan.fits")
    spectrum = quicklook(sst_app, [cube])["spectra"][3]
    assert (cube._noise[3], spectrum.state.y_min) == (0, 0)


def test_a_profile_viewer_adds_a_large_cube_hidden(sst_app, monkeypatch, tmp_path, sns):
    # glue profiles a cube added to a Profile viewer on the main thread first, reading the whole file (30 s on obs
    # 492 Ca II 8542); one of glue's large-data size or more, here any, that the IRIS reader did not read comes hidden
    cube, values = stokes_cube(tmp_path / "cube.fits")
    _, raster = sns
    sst_app.data_collection.extend([cube, raster])
    whole = []
    compute = Data.compute_statistic

    def counted(self, *args, **kwargs):
        if kwargs.get("axis") is not None and kwargs.get("subset_state") is None:
            whole.append(self.label)
        return compute(self, *args, **kwargs)

    monkeypatch.setattr(Data, "compute_statistic", counted)
    # glue-qt's Profile button, its note and 'Add large data set?' answered OK
    monkeypatch.setattr("glue_qt.viewers.image.profile_viewer_tool.info", lambda *args, **kwargs: True)
    monkeypatch.setattr(ProfileViewer, "warn", lambda *args, **kwargs: True)
    # a subset group on the raster, not linked to the cube, which glue adds to the viewer with no profile
    pixel = raster.pixel_component_ids
    sst_app.data_collection.new_subset_group("Point", RoiSubsetState(pixel[-1], pixel[-2], RectangularROI(0, 2, 0, 2)))
    sst_app.session.edit_subset_mode.edit_subset = []
    image = sst_app.new_data_viewer(ImageViewer, data=cube)
    image.toolbar.tools["profile-viewer"].activate()
    profile = sst_app.viewers[0][-1]
    [layer, _] = profile.state.layers
    assert not layer.visible
    assert cube.label in sst_app.statusBar().currentMessage()  # the application's, not the viewer's
    assert profile.statusBar().currentMessage() == ""
    # a rectangle's profile, the maximum along wavelength, and the range fitted to it
    image.apply_roi(RectangularROI(1.5, 5.5, 2.5, 7.5))
    [_, _, rectangle] = profile.state.layers
    expected = values[..., 3:8, 2:6].max(axis=(0, 1, 3, 4))
    np.testing.assert_array_equal(rectangle.profile[1], expected)
    assert (profile.state.y_min, profile.state.y_max) == (expected.min(), expected.max())
    assert whole == []
    # ticked in the layer list, the cube's own
    layer.visible = True
    np.testing.assert_array_equal(layer.profile[1], values.max(axis=(0, 1, 3, 4)))
    # an IRIS raster shows as glue adds it
    iris = sst_app.new_data_viewer(ProfileViewer, data=raster).state.layers[0]
    assert iris.layer is raster
    assert iris.visible
    # and a cube below glue's large-data size
    monkeypatch.setattr(ProfileViewer, "large_data_size", cube.size + 1)
    assert sst_app.new_data_viewer(ProfileViewer, data=cube).state.layers[0].visible


def test_what_moves_on_an_sst_cube(sst_app, qtbot, tmp_path):
    cube, values = stokes_cube(tmp_path / "cube.fits")
    viewers = quicklook(sst_app, [cube])
    [group] = sst_app.session.edit_subset_mode.edit_subset
    label = cube.label

    def event(action):
        return changes(sst_app, qtbot, viewers, action)

    # a map click moves the point: the virtual slit to its x, wavelength against time to its y and x
    assert event(lambda: select_point(viewers["map"], 3, 7)) == {
        "point": (label, (0, 0, None, 7, 3)),
        "slit": (0, 0, None, None, 3),
        "wavelength": (None, 0, None, 7, 3),
    }
    # a click on the virtual slit (wavelength 4, y 2) keeps x, and moves the map, not the second map, to its wavelength
    assert event(lambda: select_point(viewers["slit"], 4, 2)) == {
        "point": (label, (0, 0, None, 2, 3)),
        "map": (0, 0, 4, None, None),
        "wavelength": (None, 0, None, 2, 3),
    }
    # one on wavelength against time (wavelength 1, scan 2) moves the point, the maps and the slit to its scan
    assert event(lambda: select_point(viewers["wavelength"], 1, 2)) == {
        "point": (label, (2, 0, None, 2, 3)),
        "map": (2, 0, 1, None, None),
        "wing": (2, 0, 0, None, None),
        "slit": (2, 0, None, None, 3),
    }
    # the scan and Stokes sliders of either map move the point and the other panels
    assert event(lambda: slide(viewers["map"], 0, 1)) == {
        "point": (label, (1, 0, None, 2, 3)),
        "map": (1, 0, 1, None, None),
        "wing": (1, 0, 0, None, None),
        "slit": (1, 0, None, None, 3),
    }
    assert event(lambda: slide(viewers["wing"], 1, 3)) == {
        "point": (label, (1, 3, None, 2, 3)),
        "map": (1, 3, 1, None, None),
        "wing": (1, 3, 0, None, None),
        "slit": (1, 3, None, None, 3),
        "wavelength": (None, 3, None, 2, 3),
    }
    check_sst_panels(viewers, values, group)
    # a wavelength slider moves its own map only, and A and S the second map only pressed on it
    assert event(lambda: slide(viewers["map"], 2, 3)) == {"map": (1, 3, 3, None, None)}
    assert event(lambda: slide(viewers["wing"], 2, 4)) == {"wing": (1, 3, 4, None, None)}
    assert event(lambda: press(viewers["slit"], Qt.Key_S)) == {"map": (1, 3, 4, None, None)}
    assert event(lambda: press(viewers["wing"], Qt.Key_A)) == {
        "map": (1, 3, 3, None, None),
        "wing": (1, 3, 3, None, None),
    }
    # a click on Stokes V's spectrum, as on I's, moves the map alone to its tuning, 0
    for spectrum in (viewers["spectra"][3], viewers["spectra"][0]):
        x, y = np.dot([0.9, 0.1], spectrum.axes.get_xlim()), np.mean(spectrum.axes.get_ylim())
        assert event(lambda: mouse(spectrum, "button_press_event", x, y)) == {"map": (1, 3, 0, None, None)}
        slide(viewers["map"], 2, 3)
    # the slit's x slider and the y slider of wavelength against time move the point
    assert event(lambda: slide(viewers["slit"], 4, 10)) == {
        "point": (label, (1, 3, None, 2, 10)),
        "slit": (1, 3, None, None, 10),
        "wavelength": (None, 3, None, 2, 10),
    }
    assert event(lambda: slide(viewers["wavelength"], 3, 9)) == {
        "point": (label, (1, 3, None, 9, 10)),
        "wavelength": (None, 3, None, 9, 10),
    }
    check_sst_panels(viewers, values, group)
    # after Clear point the panels stay, but for the scan
    assert event(lambda: menu_action(viewers["map"], "Clear point").trigger()) == {"point": None}
    assert event(lambda: slide(viewers["map"], 0, 2)) == {
        "map": (2, 3, 3, None, None),
        "wing": (2, 3, 3, None, None),
        "slit": (2, 3, None, None, 10),
    }
    assert leads() in viewers["map"].toolbar.tools["solar:frame_time"].label.text()


@pytest.mark.parametrize("drift", [(0.0, 0.0), (0.05, 0.0)])
def test_a_path_diagram_of_a_stokes_cube_labels_its_wavelength_alone(sst_app, qtbot, tmp_path, drift):
    # its tunings' axis has a wavelength and a scan time, as each tuning is timed: glue labels it without its unit, and
    # WCSAxes put the time on the right edge, past the viewer's margin; glue labeled SSTRED's unnamed Stokes axis ''
    # and the wavelength 'World 2', and a pointing that drifts left the diagram no world coordinates
    write_sst_cube(tmp_path / "cube.fits", (3, 4, 5, 12, 16), drift=drift)
    names = ("Spatial X", "Spatial Y", "Wavelength", "Time since DATEREF, increases with dim. 3 and 5")
    with fits.open(tmp_path / "cube.fits", mode="update") as hdulist:  # as SSTRED names them, none on STOKES
        for axis, name in zip((1, 2, 3, 5), names):
            hdulist[0].header[f"CNAME{axis}"] = name
    cube = sst_data(tmp_path / "cube.fits")
    viewers = quicklook(sst_app, [cube])
    viewers["map"].toolbar.tools["solar:path"]._open_or_update(np.array([2.0, 12.0]), np.array([3.0, 9.0]))
    qtbot.wait(20)
    [diagram] = [v for v in sst_app.viewers[-1] if isinstance(v.state.reference_data, PathData)]
    assert (diagram.state.x_axislabel, diagram.state.y_axislabel) == ("Offset", "Wavelength [nm]")  # its CNAME3
    shown = [coord for coord in diagram.axes.coords if coord.coord_index is not None]
    assert [coord.get_ticklabel_position() for coord in shown[2:]] == [[]]
    diagram.state.y_att = diagram.state.reference_data.pixel_component_ids[1]
    assert diagram.state.y_axislabel == "Stokes"


def test_an_sst_light_curve_has_clock_times(sst_app, tmp_path):
    write_sst_cube(tmp_path / "cube.fits", start=8 * 3600 + 60)  # s since midnight UTC, as the archive's
    curve = quicklook(sst_app, [sst_data(tmp_path / "cube.fits")])["curve"]
    assert curve.state.x_axislabel == "Time from 2021-09-05"
    assert check_labels(curve, 4, 2) == ["08:01:00", "08:01:30", "08:02:00", "08:02:30", "08:03:00"]
    assert check_labels(curve, 2.9, 1.5) == ["08:01", "08:02", "08:03"]
    curve.state.x_display_unit = "min"
    assert check_labels(curve, 2.9, 1.5) == ["08:01", "08:02", "08:03"]
    curve.state.x_log = True  # ticks of matplotlib's, of the axis's unit
    assert curve.state.x_axislabel.endswith("[min]")
    curve.state.x_log = False
    assert curve.state.x_axislabel == "Time from 2021-09-05"
    curve.state.x_att = curve.state.reference_data.pixel_component_ids[0]
    assert check_labels(curve, 2.9, 1.5) == ["0", "2"]
    curve.state.x_axislabel = "typed"
    curve.state.x_log = True
    assert curve.state.x_axislabel == "typed"


def test_a_light_curve_s_midnight_says_the_day_it_starts(sst_app, tmp_path):
    write_sst_cube(tmp_path / "cube.fits", start=24 * 3600 - 60)
    curve = quicklook(sst_app, [sst_data(tmp_path / "cube.fits")])["curve"]
    assert curve.state.x_axislabel == "Time from 2021-09-05"
    assert check_labels(curve, 4, 2) == ["23:59:00", "23:59:30", "09-06", "00:00:30", "00:01:00"]


def test_the_spectra_and_curve_refit_as_the_point_moves_until_zoomed(sst_app, tmp_path):
    # the spectrum and light curve panels fit their y range to the point's profiles as it moves, until their x
    # range is panned or zoomed; Home fits them again
    path = tmp_path / "cube.fits"
    write_sst_cube(path, (3, 1, 5, 12, 16))
    with fits.open(path, mode="update") as hdus:
        hdus[0].data[:, :, :, 2, 3] += 1000  # a bright pixel
    cube = sst_data(path)
    cube.meta["rest_wavelength"] = 6562.8  # 'km / s' offered
    viewers = quicklook(sst_app, [cube])
    [spectrum], curve = viewers["spectra"], viewers["curve"]
    group = sst_app.session.edit_subset_mode.edit_subset[0]

    def move(y, x):
        group.subset_state = PixelSubsetState(cube, [slice(0, 1), slice(None), slice(y, y + 1), slice(x, x + 1)])
        return spectrum.state.y_max, curve.state.y_max

    faint = move(5, 5)
    bright = move(2, 3)
    assert bright[0] > faint[0] + 900
    assert bright[1] > faint[1] + 900
    spectrum.state.x_min += 0.001  # zoomed: its range stays
    assert move(5, 5)[0] == bright[0]
    spectrum.toolbar.actions["mpl:home"].trigger()
    assert move(5, 5)[0] == pytest.approx(faint[0])
    assert move(2, 3)[0] == pytest.approx(bright[0])  # Home resumes the refits
    x = spectrum.state.x_min, spectrum.state.x_max
    for unit in ("Angstrom", "km / s", "nm"):  # glue converts the fit's x range to the unit picked: it still refits
        spectrum.state.x_display_unit = unit
        assert move(5, 5)[0] == pytest.approx(faint[0])
        assert move(2, 3)[0] == pytest.approx(bright[0])
    assert (spectrum.state.x_min, spectrum.state.x_max) == pytest.approx(x)


def test_a_point_move_runs_the_spectrum_worker_once(sst_app, qtbot, monkeypatch, tmp_path):
    # glue-qt 0.4.2 computes the spectrum of a cube of over 1e7 values on a worker, which glue queues again if
    # the spectrum's v_min and v_max change as it ends: two more 40 ms waits a scan step; the move sets them first
    monkeypatch.setattr(
        QThreadedProfileLayerArtist, "_calculate_profile", lambda self, reset=False: self._worker.work_queue.put(reset)
    )
    gate, compute = threading.Event(), QThreadedProfileLayerArtist._calculate_profile_thread
    gate.set()

    def gated(self, reset=False):  # the worker computes once the gate is open
        gate.wait(60)
        compute(self, reset)

    monkeypatch.setattr(QThreadedProfileLayerArtist, "_calculate_profile_thread", gated)
    path = tmp_path / "cube.fits"
    write_sst_cube(path, (3, 1, 5, 12, 16))
    with fits.open(path, mode="update") as hdus:
        hdus[0].data[:, :, :, 2, 3] += 1000  # a bright pixel
    cube = sst_data(path)
    [spectrum] = quicklook(sst_app, [cube])["spectra"]
    [layer] = [layer for layer in spectrum.layers if layer.layer is spectrum._solar_fit.subset]
    group = sst_app.session.edit_subset_mode.edit_subset[0]
    qtbot.waitUntil(lambda: not layer.is_computing and layer._worker.work_queue.empty())  # the first spectrum
    queued = []  # whether glue had queued the worker again as each computation ended
    layer._worker.compute_end.connect(lambda: queued.append(not layer._worker.work_queue.empty()))
    for y, x in ((2, 3), (5, 5)):
        queued.clear()
        gate.clear()
        group.subset_state = PixelSubsetState(cube, [slice(0, 1), slice(None), slice(y, y + 1), slice(x, x + 1)])
        qtbot.wait(20)  # the GUI thread takes the move first, as it does before a worker's 40 ms wait ends
        gate.set()
        qtbot.waitUntil(lambda: bool(queued), timeout=60_000)
        assert queued == [False]


def test_the_first_click_on_any_sst_panel_moves_the_point(sst_app, qtbot, tmp_path):
    # each panel takes the Pixel tool as its window becomes active, as in the IRIS quicklook
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    sst_app.show()
    qtbot.waitUntil(sst_app.isActiveWindow)  # for a click to make its window the active one
    viewers = quicklook(sst_app, [cube])
    label = cube.label

    def moved(action):
        return changes(sst_app, qtbot, viewers, action)["point"]

    assert moved(lambda: mouse_click(viewers["wing"], 3, 7)) == (label, (0, 0, None, 7, 3))
    assert moved(lambda: mouse_click(viewers["slit"], 4, 2)) == (label, (0, 0, None, 2, 3))
    assert moved(lambda: mouse_click(viewers["wavelength"], 1, 2)) == (label, (2, 0, None, 2, 3))
    assert moved(lambda: mouse_click(viewers["map"], 5, 9)) == (label, (2, 0, None, 9, 5))
    assert moved(lambda: press(viewers["slit"], Qt.Key_F)) == (label, (0, 0, None, 9, 5))
    assert [group.label for group in sst_app.session.edit_subset_mode.edit_subset] == ["Point"]


def shown_scan(viewers):
    return viewers["map"].state.slices[0]


def show_tab(app, qtbot, index):
    app.tab_widget.setCurrentIndex(index)
    qtbot.wait(20)


def test_the_spectra_of_a_narrow_window_show_their_wavelengths_in_full(sst_app, tmp_path):
    waves = np.linspace(630.21, 630.27, 5)  # nm, as Fe I 6302's
    cube, _ = stokes_cube(tmp_path / "cube.fits", waves=waves)
    axes = quicklook(sst_app, [cube])["spectra"][0].axes
    axes.figure.canvas.draw()
    assert axes.xaxis.get_offset_text().get_text() == ""  # as '+6.302e2', over the axis's title
    assert all(label.get_text().startswith("630.") for label in axes.get_xticklabels())


def test_two_sst_quicklooks_keep_one_time(sst_app, qtbot, tmp_path):
    # one cube to a tab, the SST cubes whose scan times overlap or lie within a cadence of each other in one time
    # sync: the cube shown leads the time, and one shown next starts at its scan nearest that time, unless
    # within half the longer cadence of it; a cube from later in the day keeps its own
    write_sst_cube(tmp_path / "a.fits", (4, 1, 5, 12, 16), start=1200.0, cadence=60.0)  # 1200 to 1381 s
    write_sst_cube(tmp_path / "b.fits", (5, 1, 3, 10, 14), start=1170.0, cadence=50.0)  # 1170 to 1370.5 s
    write_sst_cube(tmp_path / "c.fits", (3, 1, 5, 12, 16), start=5000.0, cadence=60.0)  # 5000 to 5121 s
    first, second, later = (sst_data(tmp_path / f"{name}.fits") for name in "abc")
    a = quicklook(sst_app, [first])
    slide(a["map"], 0, 2)
    qtbot.wait(20)
    b = quicklook(sst_app, [second])  # 1320.25 s is nearest 1320.5 s
    qtbot.wait(20)
    assert (shown_scan(a), shown_scan(b)) == (2, 3)
    assert sst_app.session.edit_subset_mode.edit_subset[0].subset_state.slices[0] == slice(3, 4)
    slide(b["map"], 0, 1)  # 1220.25 s
    show_tab(sst_app, qtbot, 1)
    assert (shown_scan(a), shown_scan(b)) == (0, 1)  # 1200.5 s
    slide(a["map"], 0, 1)  # 1260.5 s
    show_tab(sst_app, qtbot, 2)
    assert (shown_scan(a), shown_scan(b)) == (1, 2)  # 1270.25 s
    show_tab(sst_app, qtbot, 1)  # within 30 s already: no step back and forth
    assert (shown_scan(a), shown_scan(b)) == (1, 2)
    slide(a["map"], 0, 3)  # 1380.5 s
    qtbot.wait(20)
    c = quicklook(sst_app, [later])
    day = np.datetime64(DATEREF, "ns")
    assert (
        describe.observation_key(first) == describe.observation_key(second) == ("SST", day + np.timedelta64(1170, "s"))
    )
    assert describe.observation_key(later) == ("SST", day + np.timedelta64(5000, "s"))
    # shown, the later cube leads its own time only, and the first two keep theirs
    coord = coordinator(sst_app.data_collection)
    slide(c["map"], 0, 2)
    assert [coord._master(describe.observation_key(data)) for data in (first, second, later)] == [first, first, later]
    show_tab(sst_app, qtbot, 2)  # after the later cube's tab too: at the time the first left, 1370.25 s
    assert (shown_scan(a), shown_scan(b), shown_scan(c)) == (3, 4, 2)
    assert [coord._master(describe.observation_key(data)) for data in (first, second, later)] == [second, second, later]


def test_sst_cubes_link_without_iris_data_and_link_their_points(sst_app, qtbot, tmp_path):
    # with no IRIS data, linking anchors on the first cube, and with 'Link points across cubes' on, a point on
    # one cube moves the other quicklook's point of its observation to its place on the Sun, at that cube's own other
    # slices, and that quicklook's own panels with it
    write_sst_cube(tmp_path / "a.fits", (4, 1, 5, 12, 16), start=1200.0, cadence=60.0)
    # half the pixel size, its center 1.75 arcsec off in both: the first's pixel (11, 6) is its (10, 8)
    write_sst_cube(tmp_path / "b.fits", (5, 1, 3, 10, 14), center=(-53.25, -401.25), scale=0.5, start=1170.0)
    write_sst_cube(tmp_path / "c.fits", start=9000.0)  # another observation, over the same place
    first, second, third = (sst_data(tmp_path / f"{name}.fits") for name in "abc")
    a, b, _ = (quicklook(sst_app, [data]) for data in (first, second, third))
    dc = sst_app.data_collection
    dc.add_link(link_hpc(dc, others=[first, second, third]))
    assert linked_data(dc) == {first, second, third}
    assert {type(data.coords) for data in (first, second, third)} == {_LockedTabularWCS}  # the anchor too
    groups = {group.subset_state.reference_data: group for group in coordinator(dc)._owners}
    ours, theirs, apart = (groups[data] for data in (first, second, third))
    scan, kept = theirs.subset_state.slices[0], apart.subset_state.slices

    def place(x, y):
        slices = [slice(2, 3), slice(None), slice(y, y + 1), slice(x, x + 1)]  # scan, tuning, y and x
        ours.subset_state = PixelSubsetState(first, slices)
        return theirs.subset_state.slices

    assert place(11, 6) == [scan, slice(None), slice(8, 9), slice(10, 11)]
    assert apart.subset_state.slices == kept
    assert (b["slit"].state.slices[-1], b["wavelength"].state.slices[-2:]) == (10, (8, 10))
    assert place(0, 0)[2:] == [slice(8, 9), slice(10, 11)]  # off the second cube: its point stays
    entry = a["map"].toolbar.tools["solar:link_points"]
    assert entry.offered()
    assert entry.checked
    entry.activate()  # off
    assert not entry.checked
    assert place(12, 5)[2:] == [slice(8, 9), slice(10, 11)]
    entry.activate()
    assert place(12, 5)[2:] == [slice(6, 7), slice(12, 13)]


def test_a_region_on_an_sst_cube_selects_its_place_on_another_linked_without_iris_data(tmp_path):
    # a cube's pointing moves with its scan, so glue places a region's x and y on it from its time too, which a
    # cube linked without IRIS data takes from the other's scans, where glue could not compute a region drawn on either
    # on the other
    shapes, scales = {"a": (4, 1, 5, 12, 16), "b": (5, 1, 3, 10, 14)}, {"a": 1.0, "b": 0.5}
    coords = {
        "a": write_sst_cube(tmp_path / "a.fits", shapes["a"], drift=(0.4, -0.3), start=1200.0),
        "b": write_sst_cube(tmp_path / "b.fits", shapes["b"], (-53.25, -401.25), (-0.3, 0.2), 0.5, start=1170.0),
    }
    a, b = (sst_data(tmp_path / f"{name}.fits") for name in "ab")
    dc = DataCollection([a, b])
    dc.add_link(link_hpc(dc, others=[a, b]))
    for name, drawn, data, roi in (
        ("a", a, b, RectangularROI(3.2, 9.7, 2.3, 8.6)),
        ("b", b, a, RectangularROI(2.2, 9.6, 1.4, 7.7)),
    ):
        pixel = drawn.pixel_component_ids
        mask = data.get_mask(RoiSubsetState(xatt=pixel[-1], yatt=pixel[-2], roi=roi))
        scan, k, y, x = np.indices(data.shape)
        lon, lat, *_ = data.coords.pixel_to_world_values(x, y, k, scan)
        x, y = _sst_pixels(coords[name], lon, lat, describe.times(data, None)[scan], shapes[name], scales[name], 0.0)
        (xc, yc), half_width, half_height = roi.center(), roi.width() / 2, roi.height() / 2

        def inside(margin):
            return (abs(x - xc) < half_width + margin) & (abs(y - yc) < half_height + margin)

        expected, edge = inside(0), inside(0.01) != inside(-0.01)
        assert expected.sum() >= 100
        assert edge.sum() <= expected.sum() // 20
        np.testing.assert_array_equal(mask[~edge], expected[~edge])


def test_a_quicklook_opened_once_linked_starts_at_the_point_and_moves_no_other(sst_app, qtbot, tmp_path):
    # a new quicklook's point, at its map's center, moved the point placed in the other's
    write_sst_cube(tmp_path / "a.fits", (4, 1, 5, 12, 16), start=1200.0, cadence=60.0)
    write_sst_cube(tmp_path / "b.fits", (5, 1, 3, 10, 14), center=(-53.25, -401.25), scale=0.5, start=1170.0)
    first, second = (sst_data(tmp_path / f"{name}.fits") for name in "ab")
    sst_app.data_collection.extend([first, second])
    link_iris(sst_app.session, sst_app.data_collection)  # 'Link helioprojective coordinates'
    a = quicklook(sst_app, [first])
    select_point(a["map"], 11, 6)  # the second's (10, 8)
    [ours] = sst_app.session.edit_subset_mode.edit_subset
    placed = ours.subset_state.slices
    b = quicklook(sst_app, [second])
    [theirs] = sst_app.session.edit_subset_mode.edit_subset
    assert ours.subset_state.slices == placed
    assert theirs.subset_state.slices[2:] == [slice(8, 9), slice(10, 11)]
    assert (b["slit"].state.slices[-1], b["wavelength"].state.slices[-2:]) == (10, (8, 10))


def test_undo_and_redo_of_a_linked_click_keep_the_shown_tab_s_point(sst_app, qtbot, tmp_path):
    # Undo or Redo of a click on the older of two linked quicklooks puts both points back as they were,
    # the shown tab's still the one followed: glue puts back each subset in turn, where each point linked the other again
    write_sst_cube(tmp_path / "a.fits", (4, 1, 5, 12, 16), start=1200.0, cadence=60.0)
    write_sst_cube(tmp_path / "b.fits", (5, 1, 3, 10, 14), center=(-53.25, -401.25), scale=0.5, start=1170.0)
    first, second = (sst_data(tmp_path / f"{name}.fits") for name in "ab")
    sst_app.data_collection.extend([first, second])
    link_iris(sst_app.session, sst_app.data_collection)
    a = quicklook(sst_app, [first])
    [ours] = sst_app.session.edit_subset_mode.edit_subset
    b = quicklook(sst_app, [second])
    [theirs] = sst_app.session.edit_subset_mode.edit_subset
    show_tab(sst_app, qtbot, 1)
    before = ours.subset_state, theirs.subset_state
    select_point(a["map"], 11, 6)
    after = ours.subset_state, theirs.subset_state
    stack = sst_app.session.command_stack
    for step, states in ((stack.undo, before), (stack.redo, after)):
        step()
        qtbot.wait(20)
        assert (ours.subset_state, theirs.subset_state) == states
        scans = shown_scan(a), shown_scan(b)
        press(a["map"], Qt.Key_F)  # the shown tab's time master, not the hidden one's
        qtbot.wait(20)
        assert (shown_scan(a), shown_scan(b)) == (scans[0] + 1, scans[1])


def test_undo_of_a_click_keeps_a_quicklook_opened_since(sst_app, qtbot, tmp_path):
    # glue's Undo deleted every subset made since the click, as a later quicklook's point, whose group stayed dead
    write_sst_cube(tmp_path / "a.fits", (4, 1, 5, 12, 16))
    write_sst_cube(tmp_path / "b.fits", (5, 1, 3, 10, 14))
    first, second = (sst_data(tmp_path / f"{name}.fits") for name in "ab")
    sst_app.data_collection.extend([first, second])
    a = quicklook(sst_app, [first])
    select_point(a["map"], 11, 6)
    b = quicklook(sst_app, [second])
    [theirs] = sst_app.session.edit_subset_mode.edit_subset
    sst_app.session.command_stack.undo()
    qtbot.wait(20)
    assert all(subset in subset.data.subsets for subset in theirs.subsets)
    select_point(b["map"], 3, 4)  # still moves its point and panels
    qtbot.wait(20)
    assert theirs.subset_state.slices[2:] == [slice(4, 5), slice(3, 4)]
    assert (b["slit"].state.slices[-1], b["wavelength"].state.slices[-2:]) == (3, (4, 3))


def test_redo_of_a_lock_locks_the_point_clicked(sst_app, qtbot, tmp_path):
    # Redo of a Follow/lock click locked the edit subset of then, as another tab's point, and left the clicked free
    write_sst_cube(tmp_path / "a.fits", (4, 1, 5, 12, 16))
    write_sst_cube(tmp_path / "b.fits", (5, 1, 3, 10, 14))
    first, second = (sst_data(tmp_path / f"{name}.fits") for name in "ab")
    sst_app.data_collection.extend([first, second])
    a = quicklook(sst_app, [first])
    [ours] = sst_app.session.edit_subset_mode.edit_subset
    b = quicklook(sst_app, [second])
    [theirs] = sst_app.session.edit_subset_mode.edit_subset
    show_tab(sst_app, qtbot, 1)
    follow(a["map"])
    hover(qtbot, a["map"], 10, 5)
    click(a["map"], 11, 6)  # locks it there
    show_tab(sst_app, qtbot, 2)
    sst_app.session.command_stack.undo()
    sst_app.session.command_stack.redo()
    qtbot.wait(20)
    follow(b["map"])
    hover(qtbot, b["map"], 3, 4)
    assert theirs.subset_state.slices[2:] == [slice(4, 5), slice(3, 4)]  # unlocked: it follows the mouse
    show_tab(sst_app, qtbot, 1)
    hover(qtbot, a["map"], 2, 2)
    assert ours.subset_state.slices[2:] == [slice(6, 7), slice(11, 12)]  # locked where clicked


def test_sst_time_keys_follow_overlapping_scans(qtbot, tmp_path):
    # cubes share a key when their scans overlap or lie within the larger of their cadences of each other,
    # transitively: d, within b's cadence of only the tail of b, the group's earliest cube, joins it; and a chosen time
    # master stays one as cubes come and go and its group's key moves
    write_sst_cube(tmp_path / "a.fits", (3, 1, 5, 12, 16), start=1200.0, cadence=60.0)  # 1200 to 1321 s
    write_sst_cube(tmp_path / "b.fits", (5, 1, 3, 10, 14), start=1170.0, cadence=57.5)  # 1170 to 1400.5 s
    write_sst_cube(tmp_path / "d.fits", (3, 1, 5, 12, 16), start=1440.0, cadence=30.0)  # 1440 to 1501 s
    write_sst_cube(tmp_path / "e.fits", (2, 1, 5, 12, 16), start=1601.0, cadence=120.0)  # 1601 to 1722 s
    write_sst_cube(tmp_path / "f.fits", (2, 1, 5, 12, 16), start=1872.0, cadence=100.0)  # 1872 to 1973 s
    write_sst_cube(tmp_path / "g.fits", (2, 1, 5, 12, 16), start=1450.0, cadence=200.0)  # 1450 to 1651 s
    a, b, d, e, f, g = (sst_data(tmp_path / f"{name}.fits") for name in "abdefg")
    collection = DataCollection([a])
    coord = coordinator(collection)
    coord.set_master(a)
    day = np.datetime64(DATEREF, "ns")
    collection.append(b)
    assert describe.observation_key(a) == ("SST", day + np.timedelta64(1170, "s"))
    assert coord.masters.get(describe.observation_key(a)) is a
    collection.extend([d, e, f])
    # 39.5 s after b and 100 s after d, each within the larger cadence only; 150 s after e, within neither
    assert describe.observation_key(d) == describe.observation_key(e) == describe.observation_key(b)
    assert describe.observation_key(f) == ("SST", day + np.timedelta64(1872, "s"))
    collection.remove(b)  # d is 119 s after a
    assert describe.observation_key(a) == ("SST", day + np.timedelta64(1200, "s")) != describe.observation_key(d)
    assert describe.observation_key(e) == ("SST", day + np.timedelta64(1440, "s"))
    assert coord.masters.get(describe.observation_key(a)) is a
    collection.append(g)  # 129 s after a, within its own cadence, and overlapping d and e: one group again
    assert (
        describe.observation_key(a)
        == describe.observation_key(d)
        == describe.observation_key(e)
        == describe.observation_key(g)
        != describe.observation_key(f)
    )


def test_once_linked_an_sst_quicklook_shares_the_iris_time(sst_app, qtbot, tmp_path, sns):
    # an SST cube joins the time sync of the IRIS observation it is linked to, on request only, each scan timed
    # at its line core, here its second tuning; and only then behind the WCS lock
    sji, raster = sns
    frames = describe.times(sji, 0)
    start, cadence = (frames[10] - np.datetime64(DATEREF)), (frames[-1] - frames[10]) / 3
    seconds = [time / np.timedelta64(1, "s") for time in (start, cadence)]
    write_sst_cube(tmp_path / "cube.fits", (4, 1, 5, 30, 40), (-55.0, -400.0), (4.0, -3.0), 1.1, 8.0, *seconds, core=1)
    cube = sst_data(tmp_path / "cube.fits")
    scans = cube["Time"][:, 1, 0, 0]
    np.testing.assert_array_equal(describe.times(cube, None), scans)
    iris = quicklook(sst_app, [raster, sji])
    sst = quicklook(sst_app, [cube])
    coord = coordinator(sst_app.data_collection)
    slide(sst["map"], 0, 3)
    show_tab(sst_app, qtbot, 1)  # unlinked, the tabs keep their own times
    exposure = iris["spectrogram"].state.slices[0]  # a sit-and-stare's map is slit against time
    show_tab(sst_app, qtbot, 2)
    assert shown_scan(sst) == 3
    assert describe.observation_key(cube) == ("SST", cube["Time"].min())  # its own, the only cube
    assert not isinstance(cube.coords, LockedWCS)
    link_iris(sst_app.session, sst_app.data_collection)  # 'Link helioprojective coordinates'
    assert isinstance(cube.coords, LockedWCS)
    key = describe.observation_key(raster)
    assert describe.observation_key(cube) == key
    assert cube.meta["IRIS observation"] == [key[0], str(key[1])]
    # shown, the IRIS quicklook takes the time from the cube's scan, and the cube then from its exposure
    times = describe.times(raster, None)
    show_tab(sst_app, qtbot, 1)
    [nearest_exposure], _ = describe.nearest([scans[3]], times)
    assert iris["spectrogram"].state.slices[0] == nearest_exposure != exposure
    coord.move_master(raster, 5)
    qtbot.wait(20)
    show_tab(sst_app, qtbot, 2)
    [scan], [offset] = describe.nearest([times[5]], scans)
    assert shown_scan(sst) == scan
    assert abs(offset) <= cadence / 2
    assert leads() in sst["map"].toolbar.tools["solar:frame_time"].label.text()


def test_a_cube_leads_the_time_from_its_hidden_tab(sst_app, qtbot, tmp_path, sns):
    # chosen to lead the time, a cube whose tab was hidden was taken at scan 0, and D and F moved nothing
    sji, raster = sns
    frames = describe.times(sji, 0)
    start, cadence = (frames[10] - np.datetime64(DATEREF)), (frames[-1] - frames[10]) / 3
    seconds = [time / np.timedelta64(1, "s") for time in (start, cadence)]
    write_sst_cube(tmp_path / "cube.fits", (4, 1, 5, 30, 40), (-55.0, -400.0), (4.0, -3.0), 1.1, 8.0, *seconds)
    cube = sst_data(tmp_path / "cube.fits")
    iris = quicklook(sst_app, [raster, sji])
    sst = quicklook(sst_app, [cube])
    link_iris(sst_app.session, sst_app.data_collection)  # 'Link helioprojective coordinates'
    coordinator(sst_app.data_collection).set_master(cube)
    slide(sst["map"], 0, 3)
    qtbot.wait(20)
    times, scans = describe.times(raster, None), describe.times(cube, None)

    def exposure(scan):
        return describe.nearest([scans[scan]], times)[0][0]

    show_tab(sst_app, qtbot, 1)
    assert iris["spectrogram"].state.slices[0] == exposure(3)
    press(iris["spectrogram"], Qt.Key_F)  # round to scan 0
    qtbot.wait(20)
    assert (shown_scan(sst), iris["spectrogram"].state.slices[0]) == (0, exposure(0))
    show_tab(sst_app, qtbot, 2)  # where F left it, its point too
    assert (shown_scan(sst), sst_app.session.edit_subset_mode.edit_subset[0].subset_state.slices[0]) == (0, slice(0, 1))


def test_a_cube_shares_its_sst_cubes_time_again_once_the_iris_data_go(sst_app, qtbot, tmp_path, sns):
    # a cube kept the key of the IRIS data it was linked to once they were removed, out of its cubes' time sync
    sji, raster = sns
    frames = describe.times(sji, 0)
    start, cadence = (frames[10] - np.datetime64(DATEREF)), (frames[-1] - frames[10]) / 3
    seconds = [time / np.timedelta64(1, "s") for time in (start, cadence)]
    for name in ("linked", "other"):
        write_sst_cube(tmp_path / f"{name}.fits", (4, 1, 5, 30, 40), (-55.0, -400.0), (4.0, -3.0), 1.1, 8.0, *seconds)
    linked, other = sst_data(tmp_path / "linked.fits"), sst_data(tmp_path / "other.fits")
    sst_app.data_collection.extend([sji, raster, linked])
    link_iris(sst_app.session, sst_app.data_collection)  # 'Link helioprojective coordinates'
    assert describe.observation_key(linked) == describe.observation_key(raster)
    sst_app.data_collection.remove(sji)
    sst_app.data_collection.remove(raster)
    qtbot.waitUntil(lambda: "IRIS observation" not in linked.meta)  # as the links are made again
    quicklook(sst_app, [other])
    assert describe.observation_key(linked) == describe.observation_key(other) == ("SST", other["Time"].min())


@pytest.mark.parametrize("stokes", [4, 1])
def test_a_session_restores_the_sst_quicklook(sst_app, qtbot, monkeypatch, tmp_path, stokes):
    cube, values = stokes_cube(tmp_path / "cube.fits", (3, stokes, 5, 12, 16), core=1)
    viewers = quicklook(sst_app, [cube])
    select_point(viewers["map"], 3, 7)
    slide(viewers["map"], 0, 2)
    curve = viewers["curve"].state.layers[0]  # the light curve's cut, its group made again by the restore
    curve.color, curve.linewidth = "#123456", 7
    qtbot.wait(20)
    sst_app.save_session(str(tmp_path / "sst.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "sst.glu")
    qtbot.wait(20)
    panels = {viewer.state.title.split(" ", 1)[1]: viewer for viewer in restored.viewers[1]}
    again = {role: panels[title] for role, title in (("map", "map"), ("wing", "second map"), ("slit", "virtual slit"))}
    again.update(wavelength=panels["λ–time"], curve=panels["light curve"])
    again["spectra"] = [panels[f"Stokes {name}"] for name in "IQUV"] if stokes == 4 else [panels["spectrum"]]
    [group] = restored.session.edit_subset_mode.edit_subset
    [data] = restored.data_collection
    assert isinstance(data, _Cube)  # its color limits' sample too
    assert data.coords.core == again["map"].state.slices[-3] == 1
    assert not again["wing"].state.layers[0].stretch_global  # a quicklook's per-frame limits restore
    assert (again["curve"].state.layers[0].color, again["curve"].state.layers[0].linewidth) == ("#123456", 7)
    assert group.label == "Point"
    i = [slice(0, 1)] if stokes == 4 else []  # Stokes I, if any
    assert group.subset_state.slices[: 1 + len(i)] == [slice(2, 3), *i]
    check_sst_panels(again, values, group)
    # a click moves every panel, the spectra and the light curve too
    select_point(again["map"], 10, 4)
    qtbot.wait(20)
    assert group.subset_state.slices == [slice(2, 3), *i, slice(None), slice(4, 5), slice(10, 11)]
    check_sst_panels(again, values, group)


def test_a_stokes_collapse_reaches_every_map(sst_app, qtbot, tmp_path):
    # glue's Collapse gives the Image panels an AggregateSlice of Stokes parameters, its center's limits
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    viewers = quicklook(sst_app, [cube])
    spectrum = viewers["spectra"][0]
    spectrum.state.x_att = cube.world_component_ids[1]  # Stokes
    spectrum.toolbar.active_tool = "profile-analysis"
    tools = spectrum.toolbar.tools["profile-analysis"]._profile_tools
    tools.ui.tabs.setCurrentIndex(2)  # Collapse
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 2, 4  # Q to V
    roles = ("map", "wing", "slit", "wavelength")
    slide(viewers["map"], 1, 1)  # at Q, whose limits the Collapse keeps
    qtbot.waitUntil(lambda: all(viewers[role].state.slices[1] == 1 for role in roles))
    tools.ui.button_collapse.click()
    for role in roles:
        collapse = viewers[role].state.slices[1]
        assert (collapse.slice, collapse.center) == (slice(1, 3), 1)
    layer = viewers["map"].state.layers[0]
    assert (layer.v_min, layer.v_max) == (-5 * cube._noise[1], 5 * cube._noise[1])  # Q's


def test_removing_the_cube_a_quicklook_shows_goes_through(sst_app, qtbot, tmp_path):
    # glue empties the panels' slices as the cube goes, where the Stokes limits, and glue's per-frame limits of the
    # second map, raised: glue's removal stopped partway, the panels after keeping the cube
    installed = ImageLayerState._update_slice_subset is glue_patches._update_slice_subset
    assert installed == glue_patches.needs_slice_subset_workaround()  # probes glue's own method
    assert not glue_patches.needs_slice_subset_workaround(glue_patches._update_slice_subset)
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    panels = [viewer for row in quicklook(sst_app, [cube])["rows"] for viewer in row]
    freed = [weakref.ref(item) for item in (cube, *panels)]
    sst_app.data_collection.remove(cube)
    assert all(panel._closed for panel in panels)
    del cube, panels
    qtbot.waitUntil(lambda: not any(ref() for ref in freed))


def test_an_unlinked_cube_never_takes_the_wcs_lock(sst_app, qtbot, monkeypatch, tmp_path, sns):
    # an SST cube is behind the WCS lock only once linked to IRIS data, as maps are (#226), so that its viewers
    # never wait for IRIS data's threads until then; with the axes shown, WCSAxes draws through its coordinates
    taken, lock = [], WCS_LOCK

    class Counted:
        def __enter__(self):
            taken.append(threading.current_thread().name)
            return lock.__enter__()

        def __exit__(self, *args):
            return lock.__exit__(*args)

    for name, module in list(sys.modules.items()):
        if name.startswith("glue_solar") and getattr(module, "WCS_LOCK", None) is WCS_LOCK:  # each imports it by name
            monkeypatch.setattr(module, "WCS_LOCK", Counted())
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    single, values = stokes_cube(tmp_path / "single.fits", (3, 1, 5, 12, 16))
    for data in (cube, single):  # the second's viewers also show the first's point
        viewers = quicklook(sst_app, [data])
        viewers["map"].toolbar.actions["solar:hide_axes"].trigger()
        select_point(viewers["map"], 3, 7)
        slide(viewers["map"], 0, 2)
        select_point(viewers["slit"], 2, 4)
        settle(qtbot, point_window(sst_app))
    check_sst_panels(viewers, values, sst_app.session.edit_subset_mode.edit_subset[0])
    assert taken == []
    sst_app.data_collection.extend(sns)
    link_iris(sst_app.session, sst_app.data_collection)  # 'Link helioprojective coordinates'
    taken.clear()  # as the links reach the IRIS data's coordinates
    slide(viewers["map"], 0, 1)
    settle(qtbot, point_window(sst_app))
    assert taken


def test_every_wcslib_call_on_an_unlinked_cube_holds_its_own_lock(sst_app, qtbot, monkeypatch, tmp_path):
    # glue-qt computes the spectra of a cube of over 1e7 values on worker threads, as the GUI thread draws its
    # coordinates and resets them (wcsset) at each scan; wcslib writes the table's scratch values as it reads them, which
    # gave wrong values and crashed glue. So each call into wcslib, or into astropy's code that reads its struct, holds
    # the cube's own lock, and not the WCS lock
    monkeypatch.setattr(
        QThreadedProfileLayerArtist, "_calculate_profile", lambda self, reset=False: self._worker.work_queue.put(reset)
    )
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    wcs, struct = cube.coords, cube.coords.wcs
    viewers = quicklook(sst_app, [cube])
    viewers["map"].toolbar.actions["solar:hide_axes"].trigger()
    files = {astropy.wcs.wcs.__file__, astropy.wcs.wcsapi.fitswcs.__file__}
    calls = []  # (on the GUI thread, the function, holding the cube's lock, holding the WCS lock)

    def profile(frame, event, arg):
        if event == "c_call" and any(getattr(arg, "__self__", None) is owner for owner in (wcs, struct)):
            name = arg.__name__
        # astropy's methods that touch self.wcs, the struct
        elif event == "call" and frame.f_code.co_filename in files and "wcs" in frame.f_code.co_names:
            if frame.f_locals.get("self") is not wcs:
                return
            name = frame.f_code.co_name
        else:
            return
        main = threading.current_thread() is threading.main_thread()
        calls.append((main, name, wcs._lock._is_owned(), WCS_LOCK._is_owned()))

    threading.setprofile_all_threads(profile)  # glue-qt's workers too, which wait for work
    try:
        for scan, (x, y) in enumerate([(3, 7), (10, 4)], 1):
            select_point(viewers["map"], x, y)
            slide(viewers["map"], 0, scan)
            settle(qtbot, point_window(sst_app))
        qtbot.waitUntil(lambda: {main for main, *_ in calls} == {True, False}, timeout=30_000)
        sst_app.save_session(str(tmp_path / "sst.glu"))
    finally:
        threading.setprofile_all_threads(None)
    assert {"_all_pix2world", "set", "world_axis_units", "to_header"} <= {name for _, name, *_ in calls}
    assert [call for call in calls if not call[2] or call[3]] == []
    assert copy.deepcopy(wcs)._lock is not wcs._lock  # a copy's own, as its struct is


def test_a_cube_linked_mid_transform_neither_hangs_nor_races(tmp_path):
    # link_hpc makes a cube's coordinates `_LockedTabularWCS` in place, maybe as a profile worker is in a transform,
    # which calls into them again: one that took the WCS lock there waited for good for the GUI thread's next call, which
    # held that and waited for the cube's lock
    cube, _ = stokes_cube(tmp_path / "cube.fits")
    wcs, pixel = cube.coords, [np.linspace(0, n - 1, 20_000) for n in cube.shape[::-1]]
    expected, results, started = wcs.pixel_to_world_values(*pixel), [], threading.Event()

    def worker():  # a profile worker; a fixed number of transforms, as it can take the lock again before the link does
        for _ in range(20):
            results.append(wcs.pixel_to_world_values(*pixel))
            started.set()

    def link():  # link_hpc, then the GUI thread
        wcs.__class__ = _LockedTabularWCS
        results.append(wcs.pixel_to_world_values(*pixel))

    threads = [threading.Thread(target=target, daemon=True) for target in (worker, link)]
    threads[0].start()
    assert started.wait(10)  # and in its next transform
    threads[1].start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)
    assert all(np.array_equal(got, want) for values in results for got, want in zip(values, expected))


def test_the_browser_lists_and_opens_each_sst_cube(qtbot, monkeypatch, tmp_path):
    # an archive folder's observation, an entry per cube, a quicklook per cube; and 'Quicklook…'
    folder = tmp_path / "SST-archive_obs492_20230919_CRISP_stokes"
    folder.mkdir()
    for name, line, stokes in (("nb_8542_im.fits", "Ca II 8542", 4), ("nb_6173_im.fits", "Fe I 6173", 1)):
        write_sst_cube(folder / name, (3, stokes, 5, 12, 16))
        for keyword, value in (("WAVEBAND", line), ("STARTOBS", "2021-09-05T00:19:00"), ("DATE-END", DATEREF)):
            fits.setval(folder / name, keyword, value=value)
    [observation] = scan_directory(tmp_path)
    assert (observation.obsid, observation.startobs) == ("CRISP", "2021-09-05T00:19:00")
    assert observation.description == folder.name
    stokes = "Ca II 8542, Stokes I, Q, U and V"
    assert observation.sst == {stokes: folder / "nb_8542_im.fits", "Fe I 6173": folder / "nb_6173_im.fits"}
    monkeypatch.setattr(ProfileViewer, "large_data_size", 1)
    app = bare_app_for(qtbot, monkeypatch)
    browse(qtbot, app, monkeypatch, tmp_path, [0])
    assert app.tab_names[1:] == ["SST Ca II 8542", "SST Fe I 6173"]
    assert [len(app.viewers[tab]) for tab in (1, 2)] == [9, 6]
    fe = next(data for data in app.data_collection if data.meta.get("WAVEBAND") == "Fe I 6173")
    quicklook_cube(fe, app.data_collection)  # 'Quicklook…'
    assert app.tab_names[-1] == "SST Fe I 6173"
    iris_quicklook(app.session, app.data_collection)  # glue --startup=iris_quicklook
    assert app.tab_names[-2:] == ["SST Ca II 8542", "SST Fe I 6173"]
    assert len(app.viewers[-1]) == 6  # and no Image viewer of a cube
