"""
pytest's setup of glue-solar's tests: glue's settings kept apart, an error in a draw failing its test, and the files
made to test with.
"""

import gc
import os
import re
import sys
import tarfile
import traceback
from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from qtpy.QtCore import QSettings

import astropy.units as u
from astropy.io import fits
from astropy.time import Time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def pytest_configure(config):
    # As glue's and glue-qt's conftests do: an error in a viewer's add_data or add_subset raises instead of
    # opening a message box, and close prompts are skipped; glue-core's pytest plugin keeps glue's CFG_DIR off ~/.glue
    os.environ["GLUE_TESTING"] = "True"


def pytest_unconfigure(config):
    os.environ.pop("GLUE_TESTING", None)


@pytest.fixture(autouse=True)
def _canvas_errors_fail(monkeypatch):
    """
    Fail a test in which a canvas callback, such as a mouse click, or a Qt idle draw raised: under a
    running Qt, matplotlib only prints them.
    """
    from matplotlib import cbook
    from matplotlib.backends import backend_qt

    errors = []

    def print_exc():
        traceback.print_exc()
        errors.append(sys.exc_info()[1])

    def reraise():
        raise  # the callback's error, which CallbackRegistry.process is handling

    monkeypatch.setattr(backend_qt, "traceback", SimpleNamespace(print_exc=print_exc))
    monkeypatch.setattr(cbook, "traceback", SimpleNamespace(print_exc=reraise))
    yield
    if errors:
        pytest.fail(f"an idle draw raised {errors[0]!r}")


@pytest.fixture(autouse=True)
def _collected_between_tests():
    """
    Free what the test before left, for which `glue_solar.glue_patches.COLLECT` would stop this one half a second in,
    0.8 s on a slow core, so that the timers a test waits for ran late; and freeze what stays, so that a collection goes
    through this test's objects alone, not every earlier test's too. What was frozen before is looked at again, as the
    test before may have been its last user.
    """
    from glue_solar.glue_patches import COLLECT

    COLLECT.stop()
    gc.unfreeze()
    gc.collect()
    gc.freeze()


@pytest.fixture(autouse=True)
def _widgets_outlive_the_test(monkeypatch):
    """
    Keep each widget given to ``qtbot.addWidget`` until pytest-qt closes it. pytest-qt holds it weakly and
    processes events between the test and closing it: a draw queued on an application that only garbage
    collection still had to free could run while a collection deletes its canvas mid-draw.
    """
    from pytestqt.qtbot import QtBot

    widgets = []  # held by the patched method until monkeypatch restores it, after pytest-qt closes them
    add_widget = QtBot.addWidget

    def keep(self, widget, **kwargs):
        widgets.append(widget)
        add_widget(self, widget, **kwargs)

    monkeypatch.setattr(QtBot, "addWidget", keep)


class IsolatedQSettings(QSettings):
    """``QSettings(organization, application)`` kept in an INI file in one test's ``tmp_path``."""

    directory = None

    def __init__(self, organization, application):
        super().__init__(os.path.join(self.directory, f"{organization}-{application}.ini"), QSettings.IniFormat)


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path, monkeypatch):
    """Keep the loader's settings, such as the last browsed folder, out of the user's own."""
    from glue_solar.sources.loaders import iris

    monkeypatch.setattr(IsolatedQSettings, "directory", str(tmp_path))
    monkeypatch.setattr(iris, "QSettings", IsolatedQSettings)


@pytest.fixture
def app(qtbot):
    """glue's application, with glue-solar set up."""
    from glue_qt.app.application import GlueApplication

    import glue_solar

    glue_solar.setup()
    app = GlueApplication()
    qtbot.addWidget(app)
    return app


MD5 = "0123456789abcdef0123456789abcdef-"
# (date, time, obsid): raster + SJI + AIA cutout, split across pooch-style dirs
OBS_A = ("20250328", "225628", "3400109360")
# SJI only, gzipped
OBS_B = ("20230211", "083601", "3880012095")
# un-extracted archive only
OBS_C = ("20140708", "114109", "3824262996")
# a product derived from its rasters: a hand-made sparse header with no DATA_LEV, and no L2 stem in its name
OBS_S = "3860259453"


def startobs(date, time):
    return f"{date[:4]}-{date[4:6]}-{date[6:]}T{time[:2]}:{time[2:4]}:{time[4:]}.500"


N_EXPOSURES = 3


def _header(instrume, obsid, start, **extra):
    h = fits.Header()
    h["TELESCOP"] = "IRIS"
    h["INSTRUME"] = instrume
    h["DATA_LEV"] = 2.0  # irispy reads only Level 2 files
    h["OBSID"] = obsid
    h["STARTOBS"] = start
    h["ENDOBS"] = start
    h["DATE_OBS"] = start
    h["DATE_END"] = start
    h["OBS_DESC"] = "Test raster 1x2 3s"
    h["XCEN"] = 1.5
    h["YCEN"] = -2.5
    h["SAT_ROT"] = 0.0
    h["NEXP"] = N_EXPOSURES
    h["NEXPOBS"] = N_EXPOSURES
    h["NRASTERP"] = 1
    h["STEPS_AV"] = 0.0
    h["EXPTIME"] = 2.0
    for key, value in extra.items():
        h[key] = value
    return h


def _aux_hdu(names, values):
    # Real files store per-exposure values in an image HDU whose header maps
    # column names to column indices
    data = np.zeros((N_EXPOSURES, len(names)))
    for name, column in values.items():
        data[:, names.index(name)] = column
    return fits.ImageHDU(data, header=fits.Header({name: i for i, name in enumerate(names)}))


def _source_filename_hdu(start, column, first=0):
    # Level 1 source filenames encode the exposure midpoints, e.g.
    # iris20210905_00183775_nuv.fits
    stamp = start[:10].replace("-", "")
    names = [f"iris{stamp}_{first + n:02d}000000_{column[:3].lower()}.fits" for n in range(N_EXPOSURES)]
    return fits.BinTableHDU.from_columns([fits.Column(name=column, format="66A", array=names)])


def _write_image(path, header, roll=1.0):
    # a small rotation by default, as real slit-jaw files have
    angle = np.deg2rad(roll)
    # real SJI files spell the units this way; astropy's WCS warns unless they are normalized
    header["CUNIT1"], header["CUNIT2"], header["CUNIT3"] = "arcsecs", "arcsecs", "seconds"
    header.update({
        "CTYPE1": "HPLN-TAN", "CTYPE2": "HPLT-TAN", "CTYPE3": "Time",
        "CRPIX1": 3.0, "CRPIX2": 2.5, "CRPIX3": 2.0,
        "CRVAL1": header["XCEN"], "CRVAL2": header["YCEN"], "CRVAL3": 3600.0,
        "CDELT1": 0.5, "CDELT2": 0.5, "CDELT3": 3600.0,
        "PC1_1": np.cos(angle), "PC1_2": -np.sin(angle),
        "PC2_1": np.sin(angle), "PC2_2": np.cos(angle),
    })
    primary = fits.PrimaryHDU(np.zeros((N_EXPOSURES, 4, 5), dtype=np.int16), header=header)
    # XCENIX:YCENIX and PC1_1IX:PC2_2IX must be contiguous - the SJI reader
    # slices them as blocks
    aux = _aux_hdu(
        ("TIME", "PZTX", "PZTY", "EXPTIMES", "OBS_VRIX", "OPHASEIX",
         "SLTPX1IX", "SLTPX2IX", "POFFFSJI", "POFFXSJI", "POFFYSJI",
         "XCENIX", "YCENIX", "PC1_1IX", "PC1_2IX", "PC2_1IX", "PC2_2IX"),
        {
            "TIME": np.arange(N_EXPOSURES) * 3600.0,
            "EXPTIMES": 2.0,
            "XCENIX": header["XCEN"],
            "YCENIX": header["YCEN"],
            "PC1_1IX": header["PC1_1"],
            "PC1_2IX": header["PC1_2"],
            "PC2_1IX": header["PC2_1"],
            "PC2_2IX": header["PC2_2"],
        },
    )
    source = _source_filename_hdu(header["STARTOBS"], "SJIfilename")
    fits.HDUList([primary, aux, source]).writeto(path)


def _window_hdu(start, twave, xcen, ycen):
    header = fits.Header({
        "CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1.0, "CRVAL1": twave, "CDELT1": 0.05,
        "CTYPE2": "HPLT-TAN", "CUNIT2": "arcsec", "CRPIX2": 2.0, "CRVAL2": ycen, "CDELT2": 0.33,
        # sit-and-stare files have CDELT3 == 0; the reader falls back to CDELT2
        "CTYPE3": "HPLN-TAN", "CUNIT3": "arcsec", "CRPIX3": 1.0, "CRVAL3": xcen, "CDELT3": 0.0,
        "DATE-OBS": start,
    })
    window = fits.ImageHDU(np.full((N_EXPOSURES, 4, 5), BZERO, dtype=np.float32), header=header)
    window.scale("int16", bscale=BSCALE, bzero=BZERO)  # as Level 2 files store them: raw 0
    return window


def _write_raster(path, obsid, start, scan=0):
    first = N_EXPOSURES * scan  # an exposure an hour, the scans one after another
    primary = fits.PrimaryHDU(header=_header(
        "SPEC", obsid, start,
        NWIN=2,
        TDESC1="C II 1336", TDET1="FUV1", TWAVE1=1335.7,
        TDESC2="Mg II k 2796", TDET2="NUV", TWAVE2=2796.4,
    ))
    primary.header["DATE_OBS"] = (Time(start) + first * u.hour).isot
    xcen, ycen = primary.header["XCEN"], primary.header["YCEN"]
    windows = [_window_hdu(start, primary.header[f"TWAVE{i}"], xcen, ycen) for i in (1, 2)]
    aux = _aux_hdu(
        ("TIME", "PZTX", "PZTY", "EXPTIMEF", "EXPTIMEN", "OBS_VRIX",
         "OPHASEIX", "XCENIX", "YCENIX", "PC2_2IX", "PC2_3IX", "PC3_2IX"),
        {
            "TIME": (first + np.arange(N_EXPOSURES)) * 3600.0,
            "EXPTIMEF": 2.0,
            "EXPTIMEN": 2.0,
            "XCENIX": xcen,
            "YCENIX": ycen,
            "PC2_2IX": 1.0,
        },
    )
    source = _source_filename_hdu(start, "NUVfilename", first)
    fits.HDUList([primary, *windows, aux, source]).writeto(path)


@pytest.fixture(scope="session")
def iris_tree(tmp_path_factory):
    """A pooch-cache-like folder holding three IRIS observations, a derived raster file and junk."""
    root = tmp_path_factory.mktemp("pooch")
    d, t, o = OBS_A
    stem = f"iris_l2_{d}_{t}_{o}"
    _write_image(root / f"{MD5}{stem}_SJI_1400_t000.fits.gz",
                 _header("SJI", o, startobs(d, t), TDESC1="SJI_1400", TWAVE1=1400.0, NWIN=1))
    raster_dir = root / f"{MD5}{stem}_raster"
    raster_dir.mkdir()
    for r in range(2):
        _write_raster(raster_dir / f"{stem}_raster_t000_r0000{r}.fits", o, startobs(d, t), r)
    sdo_dir = root / f"{MD5}{stem}_SDO"
    sdo_dir.mkdir()
    aia = _header("AIA_3", f"{d}_{t}_{o}", startobs(d, t), TDESC1="171_THIN", TWAVE1=171.0, OBS_DESC="")
    aia["TELESCOP"] = ""
    _write_image(sdo_dir / f"aia_l2_{d}_{t}_{o}_171.fits", aia)

    d, t, o = OBS_B
    _write_image(root / f"{MD5}iris_l2_{d}_{t}_{o}_SJI_2832_t000.fits.gz",
                 _header("SJI", o, startobs(d, t), TDESC1="SJI_2832", TWAVE1=2832.0, NWIN=1))

    d, t, o = OBS_C
    member = tmp_path_factory.mktemp("tar") / f"iris_l2_{d}_{t}_{o}_raster_t000_r00000.fits"
    _write_raster(member, o, startobs(d, t))
    with tarfile.open(root / f"{MD5}iris_l2_{d}_{t}_{o}_raster.tar.gz", "w:gz") as tar:
        tar.add(member, arcname=member.name)

    sparse = fits.Header()
    sparse["TELESCOP"] = "IRIS"
    sparse["INSTRUME"] = "SPEC"
    sparse["OBSID"] = OBS_S
    sparse["STARTOBS"] = "2014-09-10T11:28:25.590"
    sparse["NWIN"] = 1
    sparse["TDESC1"] = "O I 1356"
    fits.PrimaryHDU(header=sparse).writeto(root / f"{MD5}iris_l2_20140910_fexxi_rb_steps.fits.gz")

    (root / "tmpabc").write_bytes(b"\x1f\x8b\x08junk")
    (root / "notes.txt").write_text("not a fits file")
    return root


def find_irispy_test_file(files, name):
    """irispy's test file ``name``, which irispy names with a ``_test`` suffix."""
    return next(path for path in files if path.name.replace("_test.fits", ".fits") == name)


# Real IRIS files for remote-data tests: release assets of LM-SAL/irispy-data, checked by SHA-256
IRISPY_DATA = "https://github.com/LM-SAL/irispy-data/releases/download/v1/"
IRISPY_DATA_HASHES = {
    # OBSID 3400109360 (STEPS_AV -0.998): scan 0, Mg II k 2796 only
    "iris_l2_20250328_225628_3400109360_cutout_raster.tar.gz": "56574d2e425fdf2f4e2d4343c112c3c3d85dad7e121ca0bc2fa4200d7cc8adf8",
    # OBSID 4000005156: scan 0 of the 64-step raster, Si IV 1403 only
    "iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz": "ac50a0255b73af1610702653e17d3b3b9c8fc37bc487a313e1c9fb3a2983428a",
    # OBSID 3640107442: five minutes of the nine aligned AIA channels
    "iris_l2_20250519_165924_3640107442_cutout_SDO.tar.gz": "db95aec5c0b3400e39d077b0e840e9280f72e2fac798e1fd15975257f3677dc4",
    # OBSID 4000255147: the first 50 frames of SJI 1400, full size
    "iris_l2_20130902_163935_4000255147_SJI_1400_t000_f050.fits.gz": "b9a0b8cf2d98f5e1121000a14168079b113fdb0b169668ec1213411915afdb8f",
    # OBSID 3620107423: 29 scans of the 4-step raster, all eight windows, ten minutes
    "iris_l2_20250613_123658_3620107423_raster.tar.gz": "756ca99cbdfafca2a97c3e357a9e8ab1bc897bca6991f6e0fa42ac2717d5b05a",
    # OBSID 3620107423: SJI 1400 over the same ten minutes, 58 frames
    "iris_l2_20250613_123658_3620107423_SJI_1400_t000.fits.gz": "0f06f1a30409a69cb57c2a520c81f03b7352aeb850d3f043ad991df957f96929",
    # OBSID 3620106076: 128 steps of one scan, 2832 only
    "iris_l2_20170305_164021_3620106076_cutout_2832_raster.fits.gz": "945d4a1178ecc024925558f7bd04a3e3ab2dc3eea4133464088b4bbc6672c3cc",
    # OBSID 3620106076: SJI 2832, the 33 frames over those steps
    "iris_l2_20170305_164021_3620106076_cutout_SJI_2832.fits.gz": "4802b42f2389a14cc1692a9c92f49d12fe0e588ed2be44d018cf387a2292b5e2",
}


@pytest.fixture(scope="session")
def irispy_data():
    """
    Fetch a file of LM-SAL/irispy-data into pooch's cache; a tarball gives its sorted FITS files.

    pytest-xdist's workers share the cache, which pooch fills without a lock: a worker could read a tarball's file
    while another still extracts it, or extract it again under another's memory map (a Bus error). Each fetch holds a
    lock on its file, which the system frees if the worker dies.
    """
    import pooch
    from filelock import FileLock

    def fetch(name):
        with FileLock(pooch.os_cache("pooch") / f"{name}.lock"):
            if name.endswith(".tar.gz"):
                paths = pooch.retrieve(IRISPY_DATA + name, known_hash=IRISPY_DATA_HASHES[name], processor=pooch.Untar())
                return sorted(path for path in paths if path.endswith(".fits"))
            return pooch.retrieve(IRISPY_DATA + name, known_hash=IRISPY_DATA_HASHES[name])

    return fetch


# DKIST's sample datasets for remote-data tests, as dkist.data.sample downloads them, checked by SHA-256
DKIST_SAMPLE = "https://g-a36282.cd214.a567.data.globus.org/user_tools_tutorial_data/"
DKIST_SAMPLE_HASHES = {
    # VBI_L1_NZJTB: a mosaic of 3 by 3 tiles, the first of the 3 frames of each
    "YCDRFH_single_mosaic.tar": "6a7340effa6a0b3b5af7fb5235c64805e85f5f69bffefe36546c4892ba47d09d",
    # CRYO_L1_TJKGC: a Cryo-NIRSP spectrograph raster of 321 steps, every frame
    "DBXVEL_full.tar": "0285e330a5e1b37a142c7a65dfba9c35ba4b52ce07acfce394cf8fdc11042294",
}


@pytest.fixture(scope="session")
def dkist_sample():
    """Fetch a sample dataset of dkist.data.sample into pooch's cache, under a lock as `irispy_data`; its ASDF file."""
    import pooch
    import requests
    from filelock import FileLock

    def fetch(name):
        with FileLock(pooch.os_cache("pooch") / f"{name}.lock"):
            try:
                paths = pooch.retrieve(
                    DKIST_SAMPLE + name, known_hash=DKIST_SAMPLE_HASHES[name], processor=pooch.Untar()
                )
            except requests.HTTPError as error:
                # DKIST's host answers 404 at random for files it holds (seen 2026-10-23): the host's fault, not ours
                if error.response is None or error.response.status_code != 404:
                    raise
                error.response.close()  # its streamed socket, which a later test's collection warned of as unclosed
                pytest.skip(f"DKIST's sample host answered 404 for {name}")
        return next(path for path in paths if path.endswith(".asdf"))

    return fetch


@pytest.fixture(scope="session")
def irispy_test_files():
    """Real files shipped with irispy, from its test data folder."""
    from irispy.data.test import ROOTDIR

    # its get_test_data_filenames helper is going away; data_gap holds later scans, some with no exposure, of the same
    # observations as other files
    files = [path for path in ROOTDIR.rglob("*") if path.is_file() and path.suffix not in (".py", ".pyc")]
    files = [path for path in files if path.parent.name != "data_gap"]
    assert files
    return files


BSCALE, BZERO = 0.25, 7992


def int16_copy(source, path, hdus, **header):
    """
    ``source`` written to ``path`` with the image HDUs ``hdus`` stored as Level 2 files store them, int16 with
    BSCALE 0.25 and BZERO 7992, and with -199 (missing), -199.5 and -5.25 (data) planted in each. ``header`` updates
    the primary header.
    """
    with fits.open(source) as hdulist:
        hdulist[0].header.update(header)
        for i in hdus:
            values = hdulist[i].data
            fill = values == -200
            values = np.clip(values, -199.75, 16000)
            values[fill] = -200
            values.flat[[1, 2, 3]] = -199, -199.5, -5.25  # raw -32764, -32766 and -31989
            hdulist[i].data = values
            hdulist[i].scale("int16", bscale=BSCALE, bzero=BZERO)
        hdulist.writeto(path)
    return path


def int16_raster_copy(source, path, **header):
    """The raster file ``source`` with every window stored as int16 (`int16_copy`)."""
    with fits.open(source) as hdulist:
        windows = range(1, hdulist[0].header["NWIN"] + 1)
    path.parent.mkdir(exist_ok=True)
    return int16_copy(source, path, windows, **header)


def later_scan(source, path, seconds):
    """The raster file ``source`` written to ``path``, taken ``seconds`` later: irispy refuses one exposure twice."""
    with fits.open(source, do_not_scale_image_data=True) as hdulist:  # int16 windows stay so, and load lazily
        header, auxiliary = hdulist[0].header, hdulist[-2]
        header["DATE_OBS"] = (Time(header["DATE_OBS"]) + seconds * u.s).isot
        auxiliary.data[:, auxiliary.header["TIME"]] += seconds
        hdulist.writeto(path)

    def shifted(stamp):
        time = datetime.strptime(stamp[0].decode(), "%Y%m%d_%H%M%S%f") + timedelta(seconds=float(seconds))
        return time.strftime("%Y%m%d_%H%M%S%f")[:17].encode()

    # irispy times an NUV exposure by its Level 1 file's name, changed in the file as astropy writes no changed text
    path.write_bytes(re.sub(rb"\d{8}_\d{8}", shifted, path.read_bytes()))
    return path


# scan 0 of irispy's 3 test scans of 3860258481
SCAN = "iris_l2_20140329_140938_3860258481_raster_t000_r00000.fits"


@pytest.fixture
def scan_path(tmp_path, irispy_test_files):
    """
    Scan 0 of 3860258481, stored as int16: its Si IV 1403 window misses every sample of 24 pixels about 1402.77, and its
    Mg II k window covers h too.
    """
    return int16_raster_copy(find_irispy_test_file(irispy_test_files, SCAN), tmp_path / SCAN)


@pytest.fixture
def stack_paths(tmp_path, irispy_test_files):
    """The three scans of 3860258481, stored as int16."""
    files = sorted(p for p in irispy_test_files if "3860258481_raster" in p.name)
    return [int16_raster_copy(p, tmp_path / p.name) for p in files]


@pytest.fixture
def sns(irispy_test_files):
    """The matched sit-and-stare SJI 1400 + Si IV 1403 raster pair shipped with irispy."""
    from glue_solar.sources.loaders.iris import image_data, raster_data

    def path(name):
        return find_irispy_test_file(irispy_test_files, f"iris_l2_20210905_001833_3620258102_{name}.fits")

    [raster] = raster_data([path("raster_t000_r00000")], ["Si IV 1403"])
    return image_data(path("SJI_1400_t000")), raster
