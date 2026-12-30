"""
'IRIS: remove dust': a slit-jaw image with irispy's dust removed, as a new dataset; and 'IRIS: radiometric
calibration': a raster window's or stack's DN / s in radiance, as a glue derived component.
"""

import gc

import numpy as np
from glue_qt.utils.decorators import messagebox_on_error

import astropy.units as u
from astropy.wcs.wcsapi.wrappers import SlicedLowLevelWCS

from glue_solar import describe
from glue_solar.glue_patches import layer_action
from glue_solar.sources import analysis
from glue_solar.sources.loaders.iris import (
    WCS_LOCK,
    _add_exposure,
    _add_time,
    _BroadcastComponent,
    _dataset,
    _irispy_meta,
)
from glue_solar.sources.loaders.lazy import at_ceiling

__all__ = ["radiometric_calibration", "radiometric_calibration_iris", "remove_dust", "remove_dust_iris"]

# The frames on either side of a frame that irispy takes its replacements from: its default, as SolarSoft's
FRAMES = 2
# Samples per irispy call, which holds about 25 bytes for each: four times the line moments' slab, since each slab
# reads `FRAMES` more on either side (17 s, not 22 s, for the 400 frames of 4000255147's SJI 1400; 15 s in one call)
SLAB = 2**23
# What irispy's reads hold a frame of, by which it places its bad-pixel table: the slit's place, and the shift the
# pipeline moved the frame by with its flag
_DUST_POINTING = {
    "slit x position": u.pix,
    "slit y position": u.pix,
    "poffxsji": u.pix,
    "poffysji": u.pix,
    "pofffsji": u.one,
}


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
    from irispy.meta import SJIMeta
    from irispy.sji import SJICube
    from irispy.utils.dust import remove_dust as irispy_remove_dust

    _check_sji(data)
    cid, exposure = data.main_components[0], data.id["Exposure time"]
    values = np.empty(data.shape, np.float32)
    frames = max(1, SLAB // (data.shape[1] * data.shape[2]))
    for start in range(0, data.shape[0], frames):
        low, high = max(0, start - FRAMES), min(data.shape[0], start + frames + FRAMES)
        rows = (slice(low, high),)
        slab = data[cid, rows]  # scaled float32, NaN where missing: irispy refuses the raw int16
        # the file's channel, summing and frame headers, which place irispy's bad-pixel table
        meta = SJIMeta({**data.meta, "exposure time": data[exposure, (*rows, 0, 0)] * u.s})
        with WCS_LOCK:
            wcs = SlicedLowLevelWCS(data.coords._wcs, (*rows, slice(None), slice(None)))
        # saturated samples masked, as irispy's reads mask them, so never a replacement; kept at their value unless next
        # to dust, which irispy replaces like any neighbour
        saturated = at_ceiling(slab)
        cube = SJICube(slab, wcs, unit=u.DN, mask=np.isnan(slab) | saturated, meta=meta)
        for name, unit in _DUST_POINTING.items():  # where the table goes in each frame, as irispy's reads
            cube.extra_coords.add(name, 0, np.asarray(data.meta[name])[rows] * unit)
        clean = irispy_remove_dust(cube, temporal_window=FRAMES)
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
        missing=(),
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

    The factor is irispy's ``radiometric_calibration``'s: ``calculate_dn_to_radiance_factor`` of the window's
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
    from irispy.utils.constants import RADIANCE_UNIT, SLIT_WIDTH
    from irispy.utils.response import get_latest_response
    from irispy.utils.spectrograph import calculate_dn_to_radiance_factor

    _check_radiance(data)
    cid = data.main_components[0]
    label = f"{cid.label} radiance"
    rate, unit = data.id[f"{cid.label} DN / s"], analysis.unit(data)
    meta = _irispy_meta(data, (0,) * (data.ndim - 3))  # its DATE_OBS, a stack's first scan's
    factor = calculate_dn_to_radiance_factor(
        iris_response=get_latest_response(meta.date_reference),
        wavelength=describe.wavelengths(data)[0] * u.AA,  # a bin's at its middle, its pixels' mean
        detector_type=meta.detector_band,
        # the window's pixels', of which a bin is the mean, as irispy's cube has them
        spectral_dispersion_per_pixel=meta["spectral dispersion"],
        solid_angle=meta["slit pixel scale"] * SLIT_WIDTH,
    )
    factor = (unit.to(u.photon / u.s) * u.photon / u.s * factor).to_value(RADIANCE_UNIT)  # of 1 DN / s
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
