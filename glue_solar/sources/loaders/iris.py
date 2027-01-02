"""
IRIS Level 2 rasters and slit-jaw images as glue datasets: their coordinates in arcsec and Å, the readers
(`raster_data`, `image_data`).
"""

import gzip
import os
import re
import shutil
import tempfile
import warnings
import zlib
from contextlib import contextmanager
from pathlib import Path

import numpy as np
from glue.config import session_patch
from glue.core.component import Component, DateTimeComponent
from glue.core.component_id import ComponentID
from glue.core.component_link import ComponentLink
from glue.core.data import Data
from glue.core.data_factories import LoadLog
from glue.core.state import _load_component, _save_component
from glue.utils import unbroadcast

import astropy.units as u
from astropy.io import fits
from astropy.wcs import WCS

from sunpy.coordinates import get_earth

from glue_solar.coordinates import GlueWCS, RasterWCS
from ..maps import _Style
from .lazy import LazyData, RawComponent, RawStack, allow_open_files, fill_mask, iris_mask
from .scan import _observation, _primary_header, gzipped, strip_pooch

__all__ = ["LAZY", "image_data", "raster_data"]

# IRIS Level 2 missing-data codes, as in iris_raster_browser (missing=[-200, -199])
MISSING_VALUES = (-200, -199)

# Load data stored as int16, as Level 2 files store it, lazily: the raw integers stay in the file (in memory for a
# .fits.gz file) and are scaled where glue reads them. False loads everything in memory through irispy, as before
# (float32 where fill becomes NaN).
LAZY = True


# The pointing of each frame of a slit-jaw image, in arcsec or pixels, as irispy names it, and its center as the file
# does; the frame time tool shows it, and irispy places the dust by the slit's and the shift iris_prep made with its
# flag (`remove_dust`); AIA and Hinode/SOT cubes have the center alone
_SJI_POINTING = (
    "PZT x offset", "PZT y offset", "xcenix", "ycenix", "slit x position", "slit y position", "image x shift",
    "image y shift", "image shift flag",
)  # fmt: skip


def _per_frame(values, shape):
    """Broadcast values given for the leading axes of ``shape`` over the remaining axes, without copying."""
    values = np.asarray(values)
    return np.broadcast_to(values.reshape(values.shape + (1,) * (len(shape) - values.ndim)), shape)


class _BroadcastComponent(Component):
    """
    Values broadcast without copying, as a frame's exposure time over its pixels, which a session saves as they are
    before the broadcast: glue's Component saver writes the broadcast in full, as large as the data's values or more.
    """

    def __gluestate__(self, context):
        if hasattr(self, "_load_log") and not context.include_data:  # read again from its file, as glue's
            return _save_component(self, context)
        return {"values": context.do(unbroadcast(self.data)), "shape": list(self.shape), "units": self.units}

    @classmethod
    def __setgluestate__(cls, rec, context):
        if "log" in rec:
            return _load_component(rec, context)
        return cls(np.broadcast_to(context.object(rec["values"]), rec["shape"]), units=rec["units"])


class _BroadcastTimes(_BroadcastComponent, DateTimeComponent):
    """Times broadcast, as `_BroadcastComponent`: glue takes datetime64 values in a ``DateTimeComponent`` only."""


def _add_time(data, times):
    """Add ``Time``, ``times`` given for the leading axes of ``data`` (`_per_frame`), which a session saves as given."""
    data.add_component(_BroadcastTimes(_per_frame(times, data.shape)), "Time")


def per_second(flux, exposure):
    """``flux`` over a positive ``exposure`` time, else NaN, in the precision of ``flux`` (float32 for IRIS data)."""
    return flux / np.where(exposure > 0, exposure, np.nan).astype(np.float32)


# A rebinned dataset's mean exposure time, in each pixel, of the samples present in its bin
SAMPLED_EXPOSURE = "Exposure time of the samples"


def _add_exposure(data, exposure, sampled=None):
    """
    Add ``Exposure time``, ``exposure`` in seconds over the leading axes, and ``<label> DN / s``, the data over it, or
    over ``sampled``, if given, each pixel's own, added as `SAMPLED_EXPOSURE`, as a glue derived component, unless they
    are not in DN, as a Hinode/SOT magnetogram.
    """
    seconds = data.add_component(_BroadcastComponent(_per_frame(exposure, data.shape), units="s"), "Exposure time")
    flux = data.main_components[0]
    if not data.get_component(flux).units.startswith("DN"):
        return
    if sampled is not None:
        seconds = data.add_component(Component(sampled, units="s"), SAMPLED_EXPOSURE)
    rate = ComponentLink([flux, seconds], ComponentID(f"{flux.label} DN / s", parent=data), using=per_second)
    data.add_component_link(rate).units = "DN / s"


def _dataset(wcs, meta, unit, values, label, *, name, color=None, cmap=None, scaling=None):
    """
    A Glue dataset ``label`` of ``values``, the component ``name``, NaN where missing, and their mask; ``scaling``, the
    ``(BSCALE, BZERO)`` of a file's raw int16 (`_raw_scaling`), leaves them in the file, scaled, their missing codes
    NaN, where glue reads them (`RawComponent`).
    """
    data = (Data if scaling is None else LazyData)(label=label)
    data.coords = GlueWCS(wcs)
    data.meta = meta
    data.style = _Style(color=color, preferred_cmap=cmap)
    # saturated samples masked too where irispy's scaled reads mask them: raster windows and slit-jaw images
    mask = iris_mask if str(meta.get("INSTRUME")) in ("SPEC", "SJI", "IRIS") else fill_mask
    if scaling is not None:
        cid = data.add_component(RawComponent(values, *scaling, MISSING_VALUES, units=str(unit)), name)
        # a glue derived component, computed from the values glue reads
        data.add_component_link(ComponentLink([cid], ComponentID(f"{name} mask", parent=data), using=mask))
        return data
    data.add_component(Component(values, units=str(unit)), name)
    data.add_component(Component(mask(values)), f"{name} mask")
    return data


def _cube_data(cube, label, *, name, wcs=None, values=None, color=None, cmap=None, scaling=None):
    """
    Convert one irispy cube into one Glue dataset (`_dataset`), with its times and exposure times.

    ``wcs`` and ``values``, the file's raw int16 of ``scaling``, replace the cube's own.
    """
    data = _dataset(
        cube.wcs.low_level_wcs if wcs is None else wcs,
        cube.meta,
        cube.unit,
        cube.data if values is None else values,
        label,
        name=name,
        color=color,
        cmap=cmap,
        scaling=scaling,
    )
    _add_time(data, _times(cube))
    _add_exposure(data, cube.exposure_time.to_value(u.s))  # per raster step or SJI frame, in the data's order
    return data


def _times(cube):
    """UTC time of every exposure of irispy's ``cube``: per slit-jaw frame, raster step, or scan and step of a stack."""
    return cube.time.utc.to_value("datetime64")


def _observation_label(meta):
    return "-".join(filter(None, _observation(meta["OBSID"], meta.get("STARTOBS", ""))))


def _label(name, meta, part=""):
    """
    The label of a dataset of the window or channel ``name``: ``name``, its observation's start to the minute,
    which tells two observations apart, and ``part``: 'Si IV 1403 2013-09-02 18:29 scan 0'.
    """
    return " ".join(filter(None, (name, str(meta.get("STARTOBS", ""))[:16].replace("T", " "), part)))


def warn_repeated_positions(datasets):
    """
    Warn once per observation of ``datasets`` whose rasters take several exposures at each of several positions
    (``NEXP_PRP`` and ``NRASTERP`` over 1), which world to pixel cannot tell apart; a sit-and-stare raster, whose one
    position takes them all (``NRASTERP`` 1), steps through time instead.
    """
    repeated = {}
    for data in datasets:
        meta = data.meta
        if meta.get("INSTRUME") == "SPEC" and int(meta.get("NEXP_PRP") or 1) > 1 and int(meta.get("NRASTERP") or 1) > 1:
            repeated[_observation_label(meta)] = int(meta["NEXP_PRP"])
    for observation, exposures in repeated.items():
        warnings.warn(
            f"{observation} takes {exposures} exposures at each raster position (NEXP_PRP), which world to pixel "
            "cannot tell apart: a click on a quicklook's slit-jaw image lands on one of them.",
            stacklevel=3,
        )


def _raw_scaling(header):
    """
    ``(BSCALE, BZERO)`` of an image HDU of int16, as Level 2 files store their data, which then loads lazily; None
    for any other data, such as irispy's float32 test files, or with `LAZY` off.
    """
    if LAZY and header["BITPIX"] == 16:
        return header.get("BSCALE", 1), header.get("BZERO", 0)
    return None


@contextmanager
def _naming(path):
    """Name the file ``path`` on an error reading it, which irispy's and astropy's do not, for the browser (`_load`)."""
    try:
        yield
    except Exception as error:
        error._iris_file = Path(path).name
        raise


def _plain(path, folder):
    """
    ``path``, or a gzipped file's inflated copy in the temporary ``folder``: irispy, which scales every pixel of a
    gzipped file in memory, reads none of a plain one as it opens it, and the file is inflated once for both reads.
    """
    path = Path(path)
    if not gzipped(path):
        return path
    # shortcut: a stack's copies are on the disk at once, until one of many gzipped files fills it
    copy = Path(folder, path.name.removesuffix(".gz"))
    with gzip.open(path) as stream, copy.open("wb") as file:
        try:
            shutil.copyfileobj(stream, file, 2**20)
        except (EOFError, gzip.BadGzipFile, zlib.error) as error:
            raise EOFError(f"{path} is cut short or damaged: download it again") from error
    return copy


def _raw_windows(path, windows=None, mapped=True):
    """
    The raw data and `_raw_scaling` of a raster file's ``windows`` by ``TDESC`` name (all if None): memory maps of the
    file, or arrays if not ``mapped``, as of a gzipped file's copy (`_plain`). No data of one without a scaling, which
    irispy's are loaded of.
    """
    with fits.open(path, memmap=mapped, do_not_scale_image_data=True) as hdulist:
        header, raw = hdulist[0].header, {}
        if len(hdulist) < header["NWIN"] + 3:  # each window, then two tables of the exposures
            raise EOFError(f"{path} is cut short: download it again")
        for i in range(1, header["NWIN"] + 1):
            if windows is None or header[f"TDESC{i}"] in windows:
                scaling = _raw_scaling(hdulist[i].header)
                raw[header[f"TDESC{i}"]] = hdulist[i].data if scaling else None, scaling
        return raw


def _in_order(raw, times):
    """``raw``, a raster file's steps, in the order irispy gives them, at ``times``: a V34 raster's reversed."""
    return raw[::-1] if times[0] > times[-1] else raw


def _scan_data(window, cube, raw, path, several, scaling):
    """
    The dataset of ``cube``, irispy's of a ``window`` of the raster file ``path``, one of ``several`` or not, of the
    pixels ``raw`` in the file, with a ``scaling``.
    """
    cube.meta.pop("saturated", None)  # which the values say (`at_ceiling`): a lazy one reads a gzipped file's lost copy
    scan, wcs = cube[0], RasterWCS(cube.wcs.low_level_wcs, 0)
    del scan.meta["scan headers"]  # which a session cannot save; the meta has their keywords
    del scan.meta["file name"]  # a gzipped file's copy's
    # which tell the files of an observation apart; a list, as a session gives a tuple back as one
    scan.meta["raster files"] = [path.name]
    scan.meta["spectral dispersion"] = cube.spectral_dispersion  # which calibration needs of a rebinned window too
    # its file's raster number, which File -> Open, loading a file alone, gives it too
    number = re.search(r"_r(\d{5})", path.name)
    several = several or int(scan.meta.get("RASNRPT") or 1) > 1  # its observation's rasters
    label = _label(window, scan.meta, f"scan {int(number.group(1)) if number else 0}" if several else "")
    raw = _in_order(raw, scan.meta["FUV start time"]) if scaling else None
    cmap = f"irissji{scan.meta.detector_band}"
    return _cube_data(scan, label, name=window, wcs=wcs, values=raw, color="#5A4FCF", cmap=cmap, scaling=scaling)


def _stack_data(window, cube, raw, scaling):
    """
    The dataset of ``cube``, irispy's of a ``window`` of several raster files: a stack of their scans, of the pixels in
    ``raw``, the files' `_raw_windows` by path, with a ``scaling``, as irispy's opens a file at each read of a step.
    """
    cube.meta.pop("saturated", None)  # as `_scan_data`
    # irispy orders the files by time, and names a gzipped one's copy, without the .gz (`_plain`)
    named = {path.name.removesuffix(".gz"): path for path in raw}
    paths = [named.pop(name.removesuffix(".gz")) for name in cube.meta["file name"]]
    values = cube.data
    if scaling:
        times = cube.meta["FUV start time"]
        values = RawStack([_in_order(raw[path][window][0], scan) for path, scan in zip(paths, times)])
    meta = dict(cube[0].meta)  # scan 0's, so exposure times and raster files come per scan
    del meta["scan headers"], meta["file name"]  # as `_scan_data`
    meta["raster files"] = [path.name for path in paths]
    meta["spectral dispersion"] = cube.spectral_dispersion
    wcs, label = RasterWCS(cube.wcs.low_level_wcs), _label(window, meta, "stack")
    cmap = f"irissji{cube.meta.detector_band}"
    data = _dataset(wcs, meta, cube.unit, values, label, name=window, color="#7A617C", cmap=cmap, scaling=scaling)
    _add_exposure(data, cube.exposure_time.to_value(u.s))
    _add_time(data, _times(cube))
    return data


def _image_cube_data(cube, path, values=None, scaling=None):
    """
    A Glue dataset of irispy's SJI, AIA or Hinode/SOT cube; ``values``, the file's raw int16 of ``scaling``, replace its
    own.
    """
    desc, instrument = str(cube.meta["TDESC1"]).replace("_", " "), str(cube.meta["INSTRUME"])
    if "_deconvolved." in Path(path).name:  # the header does not say, the filename does
        desc += " deconvolved"
    scan = ""
    if instrument == "SOT-SP":  # every SP map's TDESC1 is 6302A
        desc += f" {cube.meta['BTYPE']}"
        # and an observation's sets of maps, each a slit scan, differ by the time in their files' names
        if stamp := re.search(r"_(\d\d)(\d\d)(\d\d)_[a-z0-9]+_index", Path(path).name):
            scan = "scan {}:{}:{}".format(*stamp.groups())
    elif instrument.startswith("SOT"):  # and some of a band's hours in a file each: each by its first frame's time
        scan = f"from {cube.meta['DATE_OBS'][11:16]}"
    if instrument.startswith(("AIA", "SOT")):  # as the browser lists them
        desc = f"{instrument[:3]} {desc}"
    wave, label = int(cube.meta["TWAVE1"]), _label(desc, cube.meta, scan)
    cmap = f"irissji{wave}" if desc.startswith("SJI") else f"sdoaia{wave}"
    # irispy's FITS WCS header of each frame, in a tuple, which sessions save, rather than an array of objects
    # shortcut: a session restores each header as a dict, not irispy's MetaDict, so irispy's to_maps of one frame of a
    # cube rebuilt from restored meta fails (glue-solar never does); a glue loader(MetaDict) if that is ever needed.
    cube.meta["frame headers"] = tuple(cube.meta["frame headers"])
    cube.meta.pop("saturated", None)  # as `_scan_data`
    center = cube.meta.pop("exposure FOV center")  # a SkyCoord, which a session cannot save
    cube.meta["xcenix"], cube.meta["ycenix"] = center.Tx.to_value(u.arcsec), center.Ty.to_value(u.arcsec)
    for name in set(_SJI_POINTING) & set(cube.meta):  # no Quantity: a session cannot save the unit pix
        cube.meta[name] = np.asarray(cube.meta[name])
    if instrument.startswith("SOT"):
        cmap = "hinodesotintensity"  # fields too, as SOTMap
    data = _cube_data(cube, label, name=desc, values=values, cmap=cmap, scaling=scaling)
    # a value per frame each, which a regridded or rebinned image would keep of its source's frames; `Exposure time` has
    # the first
    for name in ("exposure time", "observer radial velocity", "orbital phase"):
        data.meta.pop(name, None)
    return data


def _logged(datasets, path, factory, **kwargs):
    """
    ``datasets`` with the load log glue's ``load_data(path, factory=factory, **kwargs)`` gives them, so that a session
    refers to their file, and reads them from it again, rather than holding their values.
    """
    log = LoadLog(str(path), factory, kwargs)
    for data in datasets:
        log.log(data)
        data._loaded_meta = frozenset(data.meta)  # what the file gives, which `LazyData` leaves out of a session
        for cid in data.coordinate_components + data.main_components:  # load_data's order, which a restore reads
            log.log(data.get_component(cid))
    return datasets


def _main_values(path, scaling, mapped=True):
    """
    The values of the main HDU of ``path``: with a ``scaling``, its raw int16, a memory map of the file, or an array of
    a gzipped one or if not ``mapped``, as of a gzipped file's copy (`_plain`).
    """
    raw = bool(scaling)
    with fits.open(path, memmap=raw and mapped, do_not_scale_image_data=raw, decompress_in_memory=True) as hdulist:
        try:
            return hdulist[0].data
        # 'buffer is too small for requested array', mapped, or 'cannot reshape'
        except (TypeError, ValueError) as error:
            raise EOFError(f"{path} is cut short: download it again") from error


def image_data(path):
    """
    Load an SJI, AIA-cutout or Hinode/SOT file through irispy as one `~glue.core.data.Data`, int16 data lazily
    (`LAZY`; a ``.fits.gz`` is held in memory), which a session reads from the file again.
    """
    from irispy.io import read_sji  # with the first file rather than at glue's launch

    scaling = _raw_scaling(_primary_header(path))
    if scaling:
        allow_open_files()
    with tempfile.TemporaryDirectory() as folder:
        plain = _plain(path, folder)
        cube = read_sji(plain, lazy=bool(scaling))
        values = _main_values(plain, scaling, mapped=plain == Path(path)) if scaling else None
    return _logged([_image_cube_data(cube, path, values, scaling)], path, image_data)[0]


def iris_data(path):
    """
    Load one IRIS Level 2 file through irispy, a raster file's windows labeled by its raster number (``… scan 3``) in
    an observation of several (``RASNRPT``), so that the files of one observation opened one by one keep distinct
    labels.
    """
    if _primary_header(path).get("INSTRUME") != "SPEC":
        return image_data(path)
    return raster_data([path])


def mosaic_data(path):
    """
    Load a full-disk mosaic of an IRIS window, from many pointings of a day, as one `~glue.core.data.Data` of its main
    HDU, wavelength by y by x, int16 data lazily (`LAZY`), at that header's coordinates, whose axes, 'Solar X' and
    'Solar Y', it names as FITS does. Its other HDUs, a reference profile and each pixel's time and Level 2 row, are
    left out.
    """
    header = _primary_header(path)
    scaling = _raw_scaling(header)
    values = _main_values(path, scaling)
    if scaling is None:
        values = values.astype(np.float32)
        values[np.isin(values, MISSING_VALUES)] = np.nan
    header.update(CTYPE1="HPLN-TAN", CTYPE2="HPLT-TAN", CTYPE3="WAVE")
    header["DATE-OBS"] = header["DATE_OBS"]
    earth = get_earth(header["DATE_OBS"])  # its observer, as irispy's of IRIS data
    header.update(HGLN_OBS=0.0, HGLT_OBS=earth.lat.deg, DSUN_OBS=earth.radius.to_value(u.m))
    data = _dataset(
        WCS(header, fix=False),
        dict(header.items()),
        header.get("BUNIT", ""),
        values,
        strip_pooch(Path(path).name).split(".")[0],
        name="Intensity",
        color="#5A4FCF",
        cmap=f"irissji{'NUV' if header['CRVAL3'] > 2000 else 'FUV'}",
        scaling=scaling,
    )
    return _logged([data], path, mosaic_data)[0]


def raster_data(files, windows=None, stack=False):
    """
    Load the spectral ``windows``, by ``TDESC`` name (all if None), of ``files``, raster files of one observation: a
    `~glue.core.data.Data` per scan and window, or with ``stack`` per window of two or more scans, stacked without
    resampling along a leading ``Scan`` axis, each scan at its own coordinates and times. int16 windows load lazily
    (`LAZY`), and a session reads them from their files again. Warns of rasters that take several exposures at each
    position (``NEXP_PRP``), as world to pixel gives any one of them.
    """
    datasets = [data for datasets in raster_windows_data(files, windows, stack).values() for data in datasets]
    warn_repeated_positions(datasets)
    return datasets


def raster_files_data(path, files=(), windows=None, stack=False):
    """
    `raster_data` as the glue data factory a session's load log calls, ``files`` relative to the folder of ``path``,
    the first, so that a session with relative paths finds them, or absolute (`_from_folder`); read once a restore
    (`_read_logged_windows_together`).
    """
    paths = [Path(path).parent / name for name in files] or [path]
    slots = _RESTORING.get(windows[0]) if len(windows or ()) == 1 else None
    if not slots:
        return raster_data(paths, windows, stack)
    if slots[0] is None:  # one copy of every window with a log to restore, this one's included
        unread = [window for window, pending in _RESTORING.items() if None in pending]
        for window, datasets in raster_windows_data(paths, unread, stack).items():
            pending = _RESTORING[str(window)]
            pending[pending.index(None)] = datasets
    datasets = slots.pop(0)  # held by the restore alone from now on
    warn_repeated_positions(datasets)
    return datasets


_RESTORING = {}  # the windows of the raster files whose log glue restores, a slot a log: its datasets once read


class _RasterFilesLog:
    """
    glue's load log of raster files as a session restores it (`_read_logged_windows_together`), with the windows of
    every log of the same files, which the session's records keep, and so its restore alone, whether it ends or fails.
    """

    @staticmethod
    def __setgluestate__(rec, context):
        _RESTORING.update(rec["read together"])  # their slots, which raster_files_data fills and empties
        try:
            return LoadLog.__setgluestate__(rec, context)
        finally:
            _RESTORING.clear()


@session_patch()
def _read_logged_windows_together(session):
    """
    List on each of a session's load logs of raster files (`raster_files_data`), one log a window, the windows of every
    log of the same files, a slot a log, so that its restore reads each file once for every copy of the windows, as the
    browser does, rather than once a window (`_RasterFilesLog`).
    """
    factory = f"{raster_files_data.__module__}.{raster_files_data.__name__}"
    together = {}
    for record in session.values():
        if isinstance(record, dict) and record.get("_type", "").endswith(".LoadLog"):
            if record["factory"].get("function") == factory:
                kwargs = dict(*record["kwargs"])
                windows = together.setdefault((record["path"], tuple(kwargs["files"]), kwargs["stack"]), {})
                for window in kwargs["windows"]:
                    windows.setdefault(window, []).append(None)
                record.update({"_type": f"{__name__}.{_RasterFilesLog.__name__}", "read together": windows})


def _from_folder(path, folder):
    """
    ``path`` relative to ``folder``, with forward slashes, as a session names it (`load_log_gluestate`), or absolute
    where Windows has no path to it, from another drive.
    """
    try:
        return os.path.relpath(path, folder).replace(os.sep, "/")
    except ValueError:
        return os.path.abspath(path)


class _Stopped(Exception):
    """Raised out of irispy's read of a stack's files."""


def raster_windows_data(files, windows=None, stack=False, stop=None, step=None, lazy=True):
    """
    `raster_data` by window name, from one read of each file for every window, which maps each file once; None once
    ``stop``, a `threading.Event`, is set between files; ``step()`` is called after each file, and for a stack once
    more, as irispy reads them together. Not ``lazy``, as with `LAZY` off.
    """
    from irispy.io import read_raster

    lazy = lazy and LAZY
    if lazy:
        allow_open_files()
    # by raster number, as the browser lists them, not by a pooch cache's md5 prefixes or a session's '../'
    files = sorted((Path(path).expanduser() for path in files), key=lambda path: strip_pooch(path.name))
    stack = stack and len(files) > 1
    read, plain, scaling = {}, [], None
    with tempfile.TemporaryDirectory() as folder:
        for path in files:
            if stop is not None and stop.is_set():
                return None
            with _naming(path):
                plain.append(_plain(path, folder))
                # irispy reads a stack's files in one call below, a gWCS a window rather than a file; before the raw
                # data, as it says what is wrong with a file
                cubes = None if stack else read_raster(plain[-1], spectral_windows=windows, lazy=lazy)
                raw = _raw_windows(plain[-1], windows, mapped=plain[-1] == path)
                read[path] = raw if stack else (raw, cubes)
                found = {window: scaled for window, (_, scaled) in raw.items()}
            scaling = scaling or found
            windows = windows or list(found)  # so that irispy names a later file without one of them
            if lazy and (None in found.values() or found != scaling):  # it loads scaled: every file as with LAZY off
                return raster_windows_data(files, windows, stack, stop, step, lazy=False)
            if step is not None:
                step()
        if stack:

            def followed(paths):
                for path in paths:
                    if stop is not None and stop.is_set():
                        raise _Stopped
                    yield path
                    if step is not None:
                        step()

            try:
                cubes = read_raster(plain, spectral_windows=windows, lazy=lazy, progress=followed)
            except _Stopped:
                return None
    scaling = scaling if lazy else dict.fromkeys(scaling)
    if stack:
        scans = {window: [_stack_data(window, cube, read, scaling[window])] for window, cube in cubes.items()}
    else:
        scans = {
            window: [
                _scan_data(window, cubes[window], raw[window][0], path, len(files) > 1, scaling[window])
                for path, (raw, cubes) in read.items()
            ]
            for window in read[files[0]][1]  # in the order of ``windows``
        }
    first = files[0]
    names = [_from_folder(path, first.parent) for path in files]
    # each window with its own log, which a session reads back alone
    return {
        window: _logged(datasets, first, raster_files_data, files=names, windows=[window], stack=stack)
        for window, datasets in scans.items()
    }
