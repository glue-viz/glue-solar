"""
'IRIS: remove dust': a slit-jaw image with irispy's dust removed, as a new dataset; 'IRIS: radiometric calibration': a
raster window's or stack's DN / s in radiance, as a glue derived component; and 'IRIS: correct wavelength drift…': a
raster window or stack at the wavelengths irispy corrects for the orbit's drift, as a new dataset.
"""

import functools
import gc
import re
from pathlib import Path

import numpy as np
from glue_qt.utils.decorators import messagebox_on_error
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from qtpy import QtCore, QtWidgets

import astropy.units as u
from astropy import constants
from astropy.time import Time
from astropy.wcs.wcsapi.wrappers import SlicedLowLevelWCS

from glue_solar import describe
from glue_solar.actions import layer_action
from glue_solar.coordinates import WCS_LOCK
from glue_solar.sources import analysis
from glue_solar.sources.loaders.iris import _add_exposure, _add_time, _BroadcastComponent, _dataset, _irispy_meta
from glue_solar.sources.loaders.lazy import at_ceiling
from glue_solar.sources.loaders.scan import strip_pooch

__all__ = [
    "correct_wavelength_drift",
    "correct_wavelength_drift_iris",
    "radiometric_calibration",
    "radiometric_calibration_iris",
    "remove_dust",
    "remove_dust_iris",
]

# The frames on either side of a frame that irispy takes its replacements from: its default, as SolarSoft's
FRAMES = 2
# Samples per irispy call, which holds about 25 bytes for each: four times the line moments' slab, since each slab
# reads `FRAMES` more on either side (17 s, not 22 s, for the 400 frames of 4000255147's SJI 1400; 15 s in one call)
SLAB = 2**23
# What irispy's reads hold a frame of, by which it places its bad-pixel table, in pixels: the slit's place, and the
# shift the pipeline moved the frame by, whose flag has no unit
_DUST_POINTING = ("slit x position", "slit y position", "image x shift", "image y shift")
# The line irispy's drift of each detector is measured on, as its table names it, and its wavelength in Angstrom
_DRIFT_LINES = {"FUV": ("O I", 1355.60), "NUV": ("Ni I", 2799.47)}


def _check_sji(data):
    """
    Raise why ``data`` is not an IRIS slit-jaw image, (frame, y, x), whose dust can be removed: one whose dust is
    removed already, or data made from it, whose ``meta['dust_removed']`` says so; or one rebinned or regridded, whose
    pixels are no longer its file's, where irispy places its bad-pixel table.
    """
    from gwcs import WCS as GWCS

    # exposure times, which every slit-jaw image has, not its bursts' labels, which keep its meta and coordinates
    if describe.role(data) != "sji" or data.ndim != 3 or data.find_component_id("Exposure time") is None:
        raise ValueError(f"{data.label} is not an IRIS slit-jaw image.")
    if data.meta.get("dust_removed"):
        raise ValueError(f"{data.label} has its dust removed already.")
    if not isinstance(getattr(data.coords, "_wcs", None), GWCS):  # a slit-jaw image's, as loaded
        raise ValueError(f"{data.label} is rebinned or regridded: irispy finds dust in the pixels of a file only.")


def remove_dust(data):
    """
    ``data``, an IRIS slit-jaw image, with irispy's dust removed, as a new dataset ``<label> dust removed`` on its
    coordinates, at its pointing offset, which it follows, with its ``Time``, ``Exposure time``, ``<label> DN / s``
    and ``meta``, ``meta['dust_removed']`` added, which data made from it keep.

    irispy's ``remove_dust`` replaces the dust as :ref:`Removing dust <glue_solar_users_guide_iris_calibration>`
    describes; dust it cannot replace is NaN, and saturated samples keep their value unless they neighbour dust. The
    values are float32, as the loader's.

    Raises
    ------
    ValueError
        For other data than an IRIS slit-jaw image, one whose dust is removed already, or one rebinned or regridded.
    """
    from irispy.dust import remove_dust as irispy_remove_dust
    from irispy.meta import SJIMeta
    from irispy.sji import SJICube

    _check_sji(data)
    cid, exposure = data.main_components[0], data.id["Exposure time"]
    values = np.empty(data.shape, np.float32)
    frames = max(1, SLAB // (data.shape[1] * data.shape[2]))
    for start in range(0, data.shape[0], frames):
        low, high = max(0, start - FRAMES), min(data.shape[0], start + frames + FRAMES)
        rows = (slice(low, high),)
        slab = data[cid, rows]  # scaled float32, NaN where missing
        # the file's channel, summing and frame headers, which place irispy's bad-pixel table, and where in each frame
        meta = SJIMeta({**data.meta, "exposure time": data[exposure, (*rows, 0, 0)] * u.s})
        meta["image shift flag"] = data.meta["image shift flag"][rows]
        meta.update({name: data.meta[name][rows] * u.pix for name in _DUST_POINTING})
        with WCS_LOCK:
            wcs = SlicedLowLevelWCS(data.coords._wcs, (*rows, slice(None), slice(None)))
        # saturated samples masked, as irispy's reads mask them, so never a replacement; kept at their value unless next
        # to dust, which irispy replaces like any neighbour
        saturated = at_ceiling(slab)
        cube = SJICube(slab, wcs, unit=u.DN, mask=np.isnan(slab) | saturated, meta=meta)
        clean = irispy_remove_dust(cube, max_frame_distance=FRAMES)
        kept = slice(start - low, start - low + frames)
        values[start : start + frames] = np.where(clean.mask[kept] & ~saturated[kept], np.nan, clean.data[kept])
        gc.collect()  # ndcube's cubes are reference cycles, holding the slab's values, and irispy's work ages them
    lead = (slice(None), 0, 0)
    dust = _dataset(
        data.coords._wcs,
        dict(data.meta, dust_removed=True),
        data.get_component(cid).units,
        values,
        f"{data.label} dust removed",
        name=cid.label,
        color=data.style.color,
        cmap=data.style.preferred_cmap,
    )
    dust.coords.follow(data)
    _add_time(dust, data[data.id["Time"], lead])
    _add_exposure(dust, data[exposure, lead])
    return dust


@layer_action(
    "IRIS: remove dust",
    single=True,
    data=True,
    check=_check_sji,
    tooltip="Add this slit-jaw image with irispy's dust removed",
)
@messagebox_on_error("Could not remove dust")
def remove_dust_iris(data, data_collection):
    """Add ``data`` with its dust removed (`remove_dust`), in the background."""
    _check_sji(data)
    analysis.start(data_collection, f"Removing dust from {data.label}…", "Could not remove dust", remove_dust, data)


def _check_radiance(data):
    """
    Raise why ``data`` is not an IRIS raster window or stack that can be calibrated, or is calibrated already.
    """
    analysis.check(data)
    if data.find_component_id(f"{data.main_components[0].label} radiance") is not None:
        raise ValueError(f"{data.label} has its radiance already.")


def radiometric_calibration(data):
    """
    Add ``<label> radiance per DN / s`` to ``data``, an IRIS raster window of one scan or a stack of its scans,
    rebinned by 'IRIS: rebin…' or not: irispy's factor from DN / s to radiance at each of its wavelengths; and
    ``<label> radiance``, its ``<label> DN / s`` times it, a glue derived component, in irispy's ``RADIANCE_UNIT``,
    erg / (Angstrom s sr cm2).

    The factor is irispy's ``apply_radiometric_calibration``'s: ``calculate_dn_to_radiance_factor`` of the window's
    wavelengths, detector, spectral dispersion and pixel solid angle, which irispy reads every scan of a stack with,
    with the effective area of irispy's latest response at its ``DATE_OBS``, a stack's its first scan's; NaN at
    wavelengths the response does not cover. A bin of rebinned data is the mean of the window's pixels, so the factor
    takes their spectral dispersion and solid angle, and the effective area at the bin's wavelength, its pixels' mean.

    Returns
    -------
    `~glue.core.component_id.ComponentID`
        The derived component's.

    Raises
    ------
    ValueError
        For other data than an IRIS raster window or stack, or one calibrated already.
    """
    from irispy.calibration import calculate_dn_to_radiance_factor
    from irispy.constants import RADIANCE_UNIT, SLIT_WIDTH
    from irispy.response import get_response

    _check_radiance(data)
    cid = data.main_components[0]
    label = f"{cid.label} radiance"
    rate, unit = data.id[f"{cid.label} DN / s"], analysis.unit(data)
    meta = _irispy_meta(data, (0,) * (data.ndim - 3))  # its DATE_OBS, a stack's first scan's
    factor = calculate_dn_to_radiance_factor(  # of 1 DN / s
        response=get_response(meta.date_start),
        wavelength=describe.wavelengths(data)[0] * u.AA,  # a bin's at its middle, its pixels' mean
        detector_band=meta.detector_band,
        # the window's pixels', of which a bin is the mean, as irispy's cube has them
        spectral_dispersion=meta["spectral dispersion"],
        solid_angle=meta["slit pixel scale"] * SLIT_WIDTH,
    ).to_value(RADIANCE_UNIT / unit)
    per_rate = _BroadcastComponent(np.broadcast_to(factor, data.shape), units=str(RADIANCE_UNIT / (u.DN / u.s)))
    radiance = rate * data.add_component(per_rate, f"{cid.label} radiance per DN / s")  # a view: one spectrum held
    data.add_component_link(radiance, label).units = str(RADIANCE_UNIT)
    return radiance.get_to_id()


@layer_action(
    "IRIS: radiometric calibration",
    single=True,
    data=True,
    check=_check_radiance,
    tooltip=(
        "Add this raster window's or stack's DN / s in radiance, erg / (Angstrom s sr cm2), with irispy's calibration"
    ),
)
@messagebox_on_error("Could not calibrate the radiance")
def radiometric_calibration_iris(data, data_collection):
    """Add the `radiometric_calibration` components to ``data``, and say where: no viewer shows them by itself."""
    radiance, status = radiometric_calibration(data), analysis.status_bar(data_collection)
    if status is not None:
        status.showMessage(f"{data.label}: pick '{radiance.label}' as a layer's attribute to see it")


def _check_drift(data):
    """
    Raise why the wavelength drift of ``data`` cannot be corrected: not an IRIS raster window or stack as loaded, whose
    files irispy reads again, or corrected already, as is data made from it.
    """
    analysis.check(data)
    if "wavelength drift" in data.meta:
        raise ValueError(f"{data.label} has its wavelength drift corrected already.")
    if getattr(data, "_load_log", None) is None:
        raise ValueError(f"{data.label} is not as loaded: correct the window it is made from instead.")


def _raster_files(data):
    """
    The raster files of ``data``, by scan, and those of its whole observation: the files beside them too whose names
    differ from theirs in the raster number alone.
    """

    def plain(path):
        return strip_pooch(path.name).removesuffix(".gz")

    log = data._load_log
    folder = Path(log.path).parent
    named = {Path(name).name: folder / name for name in log.kwargs.get("files") or [log.path]}
    own = [named[name] for name in data.meta["raster files"]]
    observation = re.compile(re.sub(r"_r\d{5}", lambda _: r"_r\d{5}", re.escape(plain(own[0]))))
    # of a file and its gzipped copy, the file, after which the copy sorts
    beside = sorted((path for path in folder.iterdir() if observation.fullmatch(plain(path))), reverse=True)
    return own, tuple(sorted({plain(path): path for path in (*beside, *own)}.values()))


def _counted(files):
    """``files``, raster files, as the messages count them."""
    return f"{len(files)} raster file{'s' if len(files) > 1 else ''}"


def _detector(data):
    """The detector of ``data``, a raster window or stack, as irispy names it."""
    return "FUV" if describe.wavelengths(data)[0][0] < 2000 else "NUV"  # which end at 1407 and start at 2782 Å


@functools.lru_cache(maxsize=8)  # the windows of an observation on one detector share it
def _drift(files, detector):
    """
    irispy's table of the wavelength drift of a ``detector`` over the raster ``files`` of an observation, a row an
    exposure, in Angstrom; raises why for none; on any thread.
    """
    from irispy.io import read_raster
    from irispy.wavelength_drift import calculate_wavelength_drift

    line, wave = _DRIFT_LINES[detector]
    ends = {name: cube[0].spectral_axis[[0, -1]].to_value(u.AA) for name, cube in read_raster(files[0], lazy=True).items()}
    windows = [name for name, (low, high) in ends.items() if low <= wave <= high]
    if not windows:
        raise ValueError(
            f"No window of the observation has {line} {wave:.2f} Å, on which irispy measures the {detector} drift."
        )
    # shortcut: irispy holds a gzipped file's window in memory; IRIS raster files come plain from their archive
    table = calculate_wavelength_drift(read_raster(list(files), spectral_windows=windows, lazy=True))
    if np.isnan(table[detector]).any():
        raise ValueError(
            f"irispy measures no {detector} drift in the observation's {_counted(files)} in the folder: it finds {line} "
            f"{wave:.2f} Å in {np.isfinite(table[line]).mean():.0%} of the exposures, too few or too scattered."
        )
    return table


def correct_wavelength_drift(data):
    """
    ``data``, an IRIS raster window of one scan or a stack of its scans, as loaded, with its wavelengths corrected for
    the drift of its detector over the orbit and their constant offset, as a new dataset ``<label> drift corrected``.

    irispy's ``calculate_wavelength_drift`` measures both over every raster file of the observation in the folder of
    those of ``data``, and its ``remove_wavelength_drift`` interpolates each exposure's spectra onto the window's
    wavelengths. The values are float32, in memory: NaN where missing, or from outside the window, and 16182 DN, the
    Level 2 ceiling, where a saturated sample is taken. The coordinates, pointing offset, which it follows, times and
    metadata are those of ``data``, but for a rest wavelength set on it, which can hold the same offset;
    ``meta['wavelength drift']`` has the Angstrom added at each exposure.

    Raises
    ------
    ValueError
        For other data than an IRIS raster window or stack as loaded, one corrected already, or an observation whose
        drift irispy cannot measure.
    """
    from irispy.constants import SATURATION_LIMIT
    from irispy.io import read_raster
    from irispy.wavelength_drift import remove_wavelength_drift

    _check_drift(data)
    own, files = _raster_files(data)
    table, cid, exposure = _drift(files, _detector(data)), data.main_components[0], data.id["Exposure time"]
    values, added = np.empty(data.shape, np.float32), np.empty(data.shape[:-2])
    name = describe.window(data)[0] or cid.label  # the user can have renamed the attribute
    steps = max(1, SLAB // (data.shape[-2] * data.shape[-1]))  # irispy's copies take some seven times the window
    for scan, path in zip(np.ndindex(data.shape[:-3]), own):
        raster = read_raster(path, spectral_windows=[name], lazy=True)
        for start in range(0, data.shape[-3], steps):
            [window] = remove_wavelength_drift(raster[:, start : start + steps], table).values()
            rows = (*scan, slice(start, start + steps))
            saturated = window.meta.get("saturated", False)  # NaN from irispy, which masks them
            values[rows] = np.where(saturated, SATURATION_LIMIT.value, window.data)[0]
            added[rows] = window.meta["wavelength drift"][0].to_value(u.AA)
            gc.collect(0)  # as `analysis.slabs`
    corrected = _dataset(
        data.coords._wcs,
        {key: value for key, value in data.meta.items() if key != "rest_wavelength"} | {"wavelength drift": added},
        data.get_component(cid).units,
        values,
        f"{data.label} drift corrected",
        name=cid.label,
        color=data.style.color,
        cmap=data.style.preferred_cmap,
    )
    corrected.coords.follow(data)
    lead = (*(slice(None),) * (data.ndim - 2), 0, 0)
    _add_time(corrected, data[data.id["Time"], lead])
    _add_exposure(corrected, data[exposure, lead])
    return corrected


def _show_drift(data, data_collection, files, table):
    """
    Show the drift ``table`` irispy measured in ``files``, as what it adds to the velocities of ``data``, whose
    exposures are marked, and on OK add ``data`` corrected, in the background.
    """
    detector, waves = _detector(data), describe.wavelengths(data)[0]
    line, wave = _DRIFT_LINES[detector]
    each, drift = (
        table[name].to_value(u.AA) * constants.c.to_value(u.km / u.s) / waves.mean() for name in (line, detector)
    )
    start, times = table["time"][0], data[data.id["Time"], (..., 0, 0)]
    minutes, own = ((t - start).to_value(u.min) for t in (table["time"], Time([times.min(), times.max()])))
    # its exposures' starts, not their middles; the first of all for one before it, as a missing exposure is by rounding
    own = minutes[np.searchsorted(minutes[1:], own, side="right")]
    dialog, form = analysis.form(f"IRIS: wavelength drift of {data.label}")
    canvas = FigureCanvasQTAgg(Figure(figsize=(6.5, 3.5), layout="constrained"))
    canvas.setMinimumSize(520, 280)
    axes = canvas.figure.add_subplot(
        xlabel=f"Minutes since {start.iso[:16]}", ylabel="Added to velocities (km / s)", title=f"{detector} wavelengths"
    )
    # as far as most of the points: the few a line hidden by noise gives, up to 27 km / s off, flatten a drift of 1
    low, high = np.nanpercentile(each, [25, 75])
    low, high = (min(low, drift.min()) - 2 * (high - low), max(high, drift.max()) + 2 * (high - low))
    outside = np.count_nonzero((each < low) | (each > high))
    label = f"{line} {wave:.2f} Å, each exposure" + (f" ({outside} outside)" if outside else "")
    axes.plot(minutes, each, ".", color="0.6", markersize=3, label=label)
    axes.plot(minutes, drift, color="C3", label="irispy's fit")
    axes.axvspan(*own, color="C0", alpha=0.25, label="this dataset")
    axes.set_ylim(low, high)
    axes.legend(fontsize="small")
    form.addRow(canvas)
    fitted = f"a drift of {drift.min():+.2f} to {drift.max():+.2f} km / s"
    if np.ptp(drift) == 0:
        fitted = f"one shift of {drift[0]:+.2f} km / s, as less than a quarter of an orbit is measured"
    text = f"irispy fits this to the observation's {_counted(files)} in the folder: {fitted}.\n\n"
    text += f"OK adds a copy of {data.label} with its spectra moved by it, interpolated between wavelength pixels. That "
    text += "widens narrow lines: measure widths on the original."
    form.addRow(QtWidgets.QLabel(text, wordWrap=True))
    if analysis.accepted(dialog, form):
        status, title = f"Correcting the wavelength drift of {data.label}…", "Could not correct the wavelength drift"
        analysis.start(data_collection, status, title, correct_wavelength_drift, data)


@layer_action(
    "IRIS: correct wavelength drift…",
    single=True,
    data=True,
    check=_check_drift,
    tooltip="Show the drift of the wavelengths irispy measures over the observation, and add this window without it",
)
@messagebox_on_error("Could not measure the wavelength drift")
def correct_wavelength_drift_iris(data, data_collection):
    """
    Measure the wavelength drift of ``data`` in the background, show it, and on OK add ``data`` corrected
    (`correct_wavelength_drift`).
    """
    _check_drift(data)
    _, files = _raster_files(data)
    title = "Could not measure the wavelength drift"
    show = messagebox_on_error(title)(functools.partial(_show_drift, data, data_collection, files))
    analysis.start(
        data_collection,
        f"Measuring the wavelength drift in {_counted(files)}…",
        title,
        _drift,
        files,
        _detector(data),
        # once the worker's slot returns: the dialog turns the event loop, which ends the worker
        add=lambda table: QtCore.QTimer.singleShot(0, lambda: show(table)),
    )
