"""
An NDCube as glue data (`glue_solar.sources.ndcube`): its values, mask, unit and coordinates, whole, sliced, lazy and on
a gWCS, and its quicklook. The cube is an EUV raster made here, as eispac reads a Hinode/EIS file.
"""

import dask.array as da
import numpy as np
import pytest
from glue.config import data_translator
from glue.core import Data, DataCollection
from glue.core.command import ApplySubsetState
from glue.core.component import DaskComponent
from glue.core.exceptions import IncompatibleAttribute
from glue.core.link_helpers import LinkSame
from glue.core.parsers import parse_data
from glue.core.roi import RectangularROI
from glue.core.state import GlueSerializer
from glue.core.subset import RoiSubsetState
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue_qt.viewers.image import ImageViewer
from irispy.io import read_raster
from ndcube import NDCube

import astropy.units as u
import gwcs
import gwcs.coordinate_frames as cf
from astropy.io import fits
from astropy.modeling.models import Linear1D, Mapping
from astropy.wcs import WCS

from sunpy.coordinates import Helioprojective, get_earth

import glue_solar  # noqa: F401, registers the reader
from glue_solar.conftest import find_irispy_test_file
from glue_solar.describe import cube_axes, wavelengths
from glue_solar.linking import keep_hpc_linked
from glue_solar.quicklook import quicklook
from glue_solar.sources.iris import _check_quicklook
from glue_solar.sources.loaders.iris import raster_data
from glue_solar.tests.helpers import select_point
from glue_solar.tests.test_dkist import labels
from glue_solar.tests.test_quicklook import bare_app_for, point_window, rows, settle

LON, LAT, WAVE = "custom:pos.helioprojective.lon", "custom:pos.helioprojective.lat", "em.wl"
OBSERVED = {"MJD-OBS": 59667.5, "DATE-OBS": "2022-03-29T12:00:00", "HGLN_OBS": 0.0, "HGLT_OBS": 0.0, "DSUN_OBS": 1.49e11}


def raster(wcs=None, lon=-300):
    """
    A raster (y, x, wavelength) about Fe XII 195.12 Å in counts, its exposure 2 masked, on a FITS WCS from longitude
    ``lon`` or on ``wcs``.
    """
    axes = [("WAVE", "Angstrom", 0.02, 195.04), ("HPLN-TAN", "arcsec", 2, lon), ("HPLT-TAN", "arcsec", 1, 200)]
    header = OBSERVED.copy()
    for n, (ctype, unit, step, value) in enumerate(axes, 1):
        header |= {f"CTYPE{n}": ctype, f"CUNIT{n}": unit, f"CDELT{n}": step, f"CRPIX{n}": 1, f"CRVAL{n}": value}
    values = np.arange(12 * 6 * 9).reshape(12, 6, 9)
    mask = np.zeros(values.shape, bool)
    mask[:, 2] = True
    return NDCube(values, wcs=wcs or WCS(header), mask=mask, unit="erg / (s sr cm2)")


def on_gwcs():
    """`raster` on a gWCS whose world axes, longitude, latitude and wavelength, are in another order than its pixels'."""
    sky = Helioprojective(obstime="2022-03-29T12:00:00", observer="earth")
    frames = [
        cf.CelestialFrame(
            axes_order=(0, 1),
            reference_frame=sky,
            unit=(u.arcsec, u.arcsec),
            axes_names=("longitude", "latitude"),
            axis_physical_types=(LON, LAT),
        ),
        cf.SpectralFrame(axes_order=(2,), unit=u.nm),
    ]
    pixels = cf.CoordinateFrame(3, ["PIXEL"] * 3, (0, 1, 2), unit=[u.pix] * 3, name="pixels")
    model = Mapping((1, 2, 0)) | Linear1D(2, -300) & Linear1D(1, 200) & Linear1D(0.002, 19.504)
    return raster(gwcs.WCS(model, input_frame=pixels, output_frame=cf.CompositeFrame(frames)))


def lazy():
    cube = raster()
    return NDCube(da.from_array(cube.data, chunks=(4, 6, 9)), wcs=cube.wcs, mask=cube.mask, unit=cube.unit)


def loaded(cube):
    """``cube`` in glue as its data collection takes it."""
    collection = DataCollection()
    collection["Fe XII 195.12"] = cube
    [data] = collection
    return data


def check_world(data, cube, *kinds):
    """The world component of each array axis of ``data`` is ``cube``'s own world axis of physical type ``kinds``."""
    wcs = cube.wcs.low_level_wcs
    world = np.reshape(wcs.pixel_to_world_values(*np.indices(data.shape)[::-1]), (-1, *data.shape))
    assert len(data.world_component_ids) == len(kinds)
    for cid, kind in zip(data.world_component_ids, kinds):
        off = data[cid] - world[wcs.world_axis_physical_types.index(kind)]  # by whole turns, as 359.9° is -0.1°
        np.testing.assert_allclose(off - 360 * np.round(off / 360), 0, atol=1e-9)


@pytest.mark.parametrize("make", [raster, lambda: raster()[3:, 1:5], on_gwcs, lazy], ids=["whole", "sliced", "gwcs", "lazy"])
def test_an_ndcube_opens_with_its_values_unit_and_coordinates(make):
    # glue refused one: 'Could not find a class to translate objects of type NDCube to Data'
    cube = make()
    [parsed] = parse_data(cube, "Fe XII 195.12")  # as qglue takes one
    for data in (loaded(cube), parsed):
        assert data.label == "Fe XII 195.12"
        [cid] = data.main_components
        component = data.get_component(cid)
        assert component.units == "erg / (s sr cm2)"
        assert isinstance(component, DaskComponent) == (make is lazy)
        np.testing.assert_array_equal(np.asarray(data[cid]), np.where(cube.mask, np.nan, cube.data))
        check_world(data, cube, LAT, LON, WAVE)
        assert _check_quicklook(data) is None


def test_a_1d_cut_along_the_slit_or_time_takes_no_selection_by_world_value():
    # glue gives a dataset linked to it one world value a pixel, too few for its place: it selected nothing, unsaid
    collection = DataCollection()
    for label in ("along", "other"):
        collection[label] = raster()[:, 3, 4]
    along, other = collection
    collection.add_link(LinkSame(along.world_component_ids[0], other.world_component_ids[0]))
    with pytest.raises(IncompatibleAttribute):
        other.get_mask(along.pixel_component_ids[0] > 3)


def steps(sji, seen_from=0.0):
    """
    A SPICE-like raster (time, wavelength, y, x) whose first sample's slice keeps its time, in degrees, on the middle of
    ``sji``, seen from ``seen_from`` degrees of longitude off the Earth.
    """
    lon, lat, _ = sji.coords.pixel_to_world_values(sji.shape[2] // 2, sji.shape[1] // 2, 0)
    earth = get_earth("2021-09-05")
    header = dict.fromkeys(("DATE-OBS", "DATEREF"), "2021-09-05T00:00:00") | {"HGLN_OBS": seen_from}
    header |= dict.fromkeys(("MJD-OBS", "MJDREF"), 59462.0)
    header |= {"HGLT_OBS": earth.lat.deg, "DSUN_OBS": earth.radius.to_value(u.m), "PC4_1": -60}
    axes = [("HPLN-TAN", "arcsec", 4, lon - 10), ("HPLT-TAN", "arcsec", 1, lat - 5)]
    axes += [("WAVE", "nm", 0.01, 70.4), ("TIME", "s", 10, 0)]
    for n, (ctype, unit, step, value) in enumerate(axes, 1):
        header |= {f"CTYPE{n}": ctype, f"CUNIT{n}": unit, f"CDELT{n}": step, f"CRPIX{n}": 1, f"CRVAL{n}": float(value)}
    return NDCube(np.ones((1, 5, 12, 6)), wcs=WCS(header), unit="adu")


def test_a_slice_in_degrees_is_placed_on_iris_data_in_arcsec(sns):
    sji, _ = sns
    cube = steps(sji)
    collection = DataCollection([*sns])
    collection["slice"] = cube[0]
    data = collection[-1]
    keep_hpc_linked(collection, others=collection)  # as the Link toolbar entry does
    step, slit = (sji[data.pixel_component_ids[axis], (0, slice(None), slice(None))] for axis in (2, 1))
    lon, lat = (sji[cid, (0, slice(None), slice(None))] / 3600 for cid in sji.world_component_ids[:0:-1])
    whole = cube.wcs.low_level_wcs  # its own inverse, at its first wavelength and time
    x, y, *_ = whole.world_to_pixel_values(lon, lat, *whole.pixel_to_world_values(0, 0, 0, 0)[2:])
    on = (abs(x - 2.5) < 3) & (abs(y - 5.5) < 6)  # its 6 steps and 12 slit pixels
    assert on.sum() > 100
    np.testing.assert_allclose(step[on], x[on], atol=0.01)
    np.testing.assert_allclose(slit[on], y[on], atol=0.01)


def test_a_slice_seen_from_elsewhere_gets_no_link_to_iris_data(sns):
    # its steps got the slit-jaw image's time, and the status bar said it was linked by sky position
    cube = steps(sns[0], seen_from=40.0)
    collection = DataCollection([*sns])
    collection["whole"], collection["slice"] = cube, cube[0]
    keep_hpc_linked(collection, others=collection)  # as the Link toolbar entry does
    cubes = {collection[-2], collection[-1]}
    ends = [{cid.parent for cid in (*link.get_from_ids(), link.get_to_id())} for link in collection.links]
    assert any(end == cubes for end in ends)
    assert not any(end & cubes and end - cubes for end in ends)
    assert type(cube.wcs.low_level_wcs) is WCS  # the cube's own is left as it was


def distorted():
    """An image on a FITS WCS with a SIP distortion."""
    header = {"CTYPE1": "HPLN-TAN-SIP", "CTYPE2": "HPLT-TAN-SIP", "A_ORDER": 2, "B_ORDER": 2, "A_2_0": 1e-3, "B_0_2": 1e-3}
    header |= {"CRPIX1": 1, "CRPIX2": 1, "CDELT1": 1e-3, "CDELT2": 1e-3}
    return NDCube(np.ones((9, 8)), wcs=WCS(header))


@pytest.mark.parametrize("make", [lambda: raster()[3:, 1:5], distorted], ids=["sliced", "distorted"])
def test_a_session_says_what_coordinates_it_cannot_keep(make):
    # one with a distorted cube was saved, and opened a pixel off
    with pytest.raises(TypeError, match="a session cannot keep the coordinates"):
        GlueSerializer(loaded(make()).coords).dumps()


def test_a_whole_cube_whose_world_axes_are_in_another_order_than_its_pixels():
    # its longitudes were its wavelengths, in degrees
    whole = raster()
    header = dict(whole.wcs.to_header())
    for card in ("CTYPE", "CUNIT", "CDELT", "CRPIX", "CRVAL"):
        header[f"{card}1"], header[f"{card}2"] = header[f"{card}2"], header[f"{card}1"]
    header |= {"PC1_1": 0, "PC2_2": 0, "PC1_2": 1, "PC2_1": 1}
    cube = NDCube(whole.data, wcs=WCS(header))
    data = loaded(cube)
    check_world(data, cube, LAT, LON, WAVE)
    np.testing.assert_allclose(wavelengths(data)[0][:2], [195.04, 195.06])


def test_a_cube_of_wavelengths_in_air_says_it_has_no_quicklook():
    wcs = raster().wcs.deepcopy()
    wcs.wcs.ctype[0] = "AWAV"
    with pytest.raises(ValueError, match="cube of one wavelength and two spatial axes"):  # an unpacking error
        _check_quicklook(loaded(raster(wcs)))


@pytest.mark.parametrize(
    ("cut", "kinds"),
    [
        (np.s_[4, 3], [WAVE]),
        (np.s_[4:5, 3:4], [LAT, LON, WAVE]),
        (np.s_[:, :, 4], [LAT, LON]),
        (np.s_[:, 3, 4], [LAT]),
    ],
    ids=["spectrum", "spectrum with its place", "image", "along the slit"],
)
def test_a_cube_of_one_spectrum_or_image_keeps_its_coordinates(cut, kinds):
    cube = raster()[cut]
    data = loaded(cube)
    assert data.shape == cube.data.shape
    check_world(data, cube, *kinds)
    if kinds == [WAVE]:  # and back, an array as glue's links give one: bare, as APE 14 has a lone axis's
        pixels = np.arange(data.shape[0])
        back = data.coords.world_to_pixel_values(data.coords.pixel_to_world_values(pixels))
        assert np.shape(back) == pixels.shape
        np.testing.assert_allclose(back, pixels, atol=1e-6)


def test_a_light_curve_is_drawn_against_time_and_a_raster_at_one_slit_position_against_longitude():
    # of both, time and longitude change along the steps: glue drew the light curve against longitude, which steps back
    # in an IRIS slit-jaw image's
    header = {"CTYPE1": "HPLN-TAN", "CTYPE2": "HPLT-TAN", "CTYPE3": "TIME", "CUNIT3": "s", "CDELT3": 12, "PC1_3": 0.1}
    cube = NDCube(np.zeros((6, 9, 4, 5)), wcs=WCS(header | {"CTYPE4": "WAVE", "CUNIT4": "Angstrom"}))
    for cut, kinds in ((cube[2, :, 2, 3], ["time"]), (cube[:, :, 2, 3], [WAVE, LON])):
        assert {"time", LON} <= set(cut.wcs.low_level_wcs.world_axis_physical_types)
        check_world(loaded(cut), cut, *kinds)


@pytest.mark.parametrize(
    ("shape", "tilt", "titles"),
    [
        ((1, 5, 12, 6), -60, [["map", "virtual slit"], ["spectrum"]]),
        ((7, 5, 12, 1), 0, [["map", "virtual slit"], ["spectrum"], ["λ–time", "light curve"]]),
    ],
    ids=["raster", "sit-and-stare"],
)
# a Profile viewer starts along the first axis, a raster's one time
@pytest.mark.filterwarnings("ignore:Attempting to set identical low and high xlims")
def test_the_quicklook_of_a_spice_cube(shape, tilt, titles, qtbot, monkeypatch):
    # (time, wavelength, y, x) as sunraster reads a file, a raster's steps each of its own time: its one time axis got
    # an empty light curve, and the one step of a sit-and-stare a map at square pixels, too narrow to see
    header = {"CTYPE1": "HPLN-TAN", "CTYPE2": "HPLT-TAN", "CTYPE3": "WAVE", "CTYPE4": "TIME", "PC4_1": tilt, **OBSERVED}
    header |= {"CUNIT1": "arcsec", "CUNIT2": "arcsec", "CUNIT3": "nm", "CUNIT4": "s", "CDELT1": 4, "CRVAL3": 70.4}
    app = bare_app_for(qtbot, monkeypatch)
    app.data_collection["SPICE"] = NDCube(np.ones(shape), wcs=WCS(header | {"CDELT3": 0.01}), unit="adu")
    viewers = quicklook(app, list(app.data_collection))
    assert [[viewer.state.title.removeprefix("SPICE ") for viewer in row] for row in viewers["rows"]] == titles
    state = viewers["map"].state
    assert (state.aspect, state.x_min, state.x_max) == ("auto", -0.5, shape[3] - 0.5)


SIT_AND_STARE = "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits"  # the raster of `sns`


def irispy_cube(paths, longitudes=()):
    """
    irispy's cube of the Si IV 1403 window of the raster files ``paths``: scan, step, slit and wavelength. With
    ``longitudes``, a row a scan, that is each exposure's pointing first, and there is none where it is 0.
    """
    for path, west in zip(paths, longitudes):
        with fits.open(path, mode="update", do_not_scale_image_data=True) as hdulist:
            header, exposures = hdulist[-2].header, hdulist[-2].data
            exposures[:, header["XCENIX"]] = west
            exposures[west == 0, header["YCENIX"]] = 0  # as Level 2 files have it
    return read_raster(paths, spectral_windows=["Si IV 1403"])["Si IV 1403"]


@pytest.mark.parametrize("cut", [np.s_[:], np.s_[:, 3:4]], ids=["drifting", "one step"])
def test_irispy_s_cube_of_several_scans_opens_a_map_of_its_steps_and_slit(cut, stack_paths):
    # a long series drifts further than one scan is wide, 19" over 120 scans of 11": its map was scans against the slit
    data = loaded(irispy_cube(stack_paths, 500 + 2.0 * np.arange(8) + 20 * np.arange(3)[:, None])[cut])
    assert labels(data) == ["Time (Utc)", "Longitude", "Latitude", "Wavelength"]
    assert cube_axes(data) == (None, None, 3, 2, 1)


@pytest.mark.parametrize(
    ("lost", "cut"), [(slice(5, 8), np.s_[0]), (slice(4, 16), np.s_[:2])], ids=["end of a scan", "scan and a half"]
)
def test_irispy_s_cube_of_a_raster_with_lost_exposures_keeps_its_axes(lost, cut, stack_paths):
    # IRIS loses some in a row, which have no pointing: the scan's steps showed their time, or its slit the longitude
    longitudes = np.tile(500 + 2.0 * np.arange(8), (3, 1))
    longitudes.flat[lost] = 0
    data = loaded(irispy_cube(stack_paths, longitudes)[cut])
    assert labels(data)[-3:] == ["Longitude", "Latitude", "Wavelength"]


def test_irispy_s_cube_of_a_raster_with_no_pointing_at_all_opens(stack_paths):
    # as irispy's own test file of a data gap, r00066, which has no exposure to probe from
    assert labels(loaded(irispy_cube(stack_paths, np.zeros((3, 8)))))[0] == "Time (Utc)"


def test_irispy_s_cube_of_a_sit_and_stare_raster_opens_a_map_of_its_exposures(irispy_test_files):
    # of one scan, as irispy reads any one file, and less than a slit pixel of drift: its map was one pixel wide
    data = loaded(irispy_cube([find_irispy_test_file(irispy_test_files, SIT_AND_STARE)])[:, :5])
    assert labels(data) == ["Time (Utc)", "Longitude", "Latitude", "Wavelength"]
    assert cube_axes(data) == (None, None, 3, 2, 1)


def boxed(data, other):
    """The pixels of ``other`` in a box of steps 2 to 5 and slit pixels 10 to 30 drawn on ``data``."""
    step, slit = data.pixel_component_ids[-3:-1]
    return other.get_mask(RoiSubsetState(step, slit, RectangularROI(1.5, 5.5, 9.5, 30.5)))


@pytest.mark.parametrize("several", [True, False], ids=["several scans to the stack", "one scan to the slit-jaw images"])
def test_a_region_on_irispy_s_cube_reaches_what_one_on_the_loader_s_does(several, stack_paths, sns, irispy_test_files):
    # it selected nothing there, though the status bar said they were linked
    if several:
        paths, [other] = stack_paths, raster_data(stack_paths, ["Si IV 1403"], stack=True)
        ours = other
    else:
        paths, (other, ours) = [find_irispy_test_file(irispy_test_files, SIT_AND_STARE)], sns
    collection = DataCollection([other, ours])
    collection["irispy's"] = irispy_cube(paths)
    keep_hpc_linked(collection, others=collection)  # as the Link toolbar entry does
    assert boxed(ours, other).any()
    np.testing.assert_array_equal(boxed(collection[-1], other), boxed(ours, other))


def test_a_point_on_irispy_s_cube_is_taken_at_the_scan_its_viewer_shows(qtbot, monkeypatch, stack_paths):
    app = bare_app_for(qtbot, monkeypatch)
    app.data_collection["irispy's"] = irispy_cube(stack_paths)
    [data] = app.data_collection
    image = app.new_data_viewer(ImageViewer, data=data)  # glue's default view: wavelength across, the slit up
    image.state.slices = (2, 0, 0, 0)
    point = PixelSubsetState(data, [slice(None), slice(None), slice(10, 11), slice(5, 6)])
    image._session.command_stack.do(ApplySubsetState(data_collection=app.data_collection, subset_state=point))
    [group] = app.data_collection.subset_groups
    # outside a quicklook too, as a DKIST raster's at its repeat, where it spanned every scan
    assert group.subset_state.slices[:2] == [slice(2, 3), slice(None)]


def test_an_image_view_along_the_scans_of_irispy_s_cube_draws(qtbot, monkeypatch, stack_paths):
    app = bare_app_for(qtbot, monkeypatch)
    app.data_collection["irispy's"] = irispy_cube(stack_paths)
    [data] = app.data_collection
    image = app.new_data_viewer(ImageViewer, data=data)
    image.state.y_att = data.pixel_component_ids[0]
    image.state.y_min, image.state.y_max = -0.3, 2.4
    # irispy gives a pointing and time at whole scans only, and WCSAxes asks between them: each draw raised ValueError
    image.figure.canvas.draw()


def test_a_map_of_longitudes_from_0_to_360_reaches_a_cube_on_a_gwcs():
    # one with its reference longitude at 0 or more: a region drawn on the cube selected nothing on it
    coords = loaded(on_gwcs()).coords
    wave, lon, lat = coords.pixel_to_world_values(4, 3, 7)
    np.testing.assert_allclose(coords.world_to_pixel_values(wave, lon + 360 * 3600, lat), (4, 3, 7), atol=1e-6)


def test_a_subclass_of_ndcube_keeps_its_own_translator(monkeypatch):
    # as glue-astronomy's of specutils' Spectrum, of which glue-solar kept the flux only if loaded first
    class Spectrum(NDCube):
        pass

    class Translator:
        def to_data(self, spectrum):
            return Data(flux=spectrum.data)

    monkeypatch.setattr(data_translator, "_members", [*data_translator.members])
    data_translator(Spectrum)(Translator)
    [cid] = loaded(Spectrum([1.0, 2.0], wcs=raster()[4, 3, :2].wcs)).main_components
    assert cid.label == "flux"


@pytest.mark.parametrize(
    ("make", "names", "place"),
    [
        (
            lambda: raster()[3:, 1:5],
            ["Helioprojective Latitude", "Helioprojective Longitude", "Wavelength"],
            '-292.00" 210.00" 195.120 Å',
        ),
        # whole, astropy gives longitudes from -360° to 0°: the window showed -1295998.00"
        (lambda: raster(lon=-4), ["Hplt", "Hpln", "Wave"], '2.00" 207.00" 195.120 Å'),
    ],
    ids=["sliced", "across longitude 0"],
)
def test_the_quicklook_of_an_euv_raster(make, names, place, qtbot, monkeypatch):
    app = bare_app_for(qtbot, monkeypatch)
    cube = make()
    app.data_collection["Fe XII 195.12"] = cube
    [data] = app.data_collection
    assert [cid.label for cid in data.world_component_ids] == names
    viewers = quicklook(app, [data])
    assert [[viewer.state.title for viewer in row] for row in viewers["rows"]] == [
        ["Fe XII 195.12 map", "Fe XII 195.12 virtual slit"],
        ["Fe XII 195.12 spectrum"],
    ]
    select_point(viewers["map"], 3, 7)
    [spectrum] = viewers["spectra"]
    np.testing.assert_array_equal(spectrum.state.layers[0].profile[1], cube.data[7, 3])
    window = point_window(app)
    settle(qtbot, window)
    [shown] = rows(window)
    assert shown[:3] == ["Fe XII 195.12", "y 7, x 3, λ 4", place]
