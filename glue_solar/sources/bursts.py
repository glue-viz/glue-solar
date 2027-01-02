"""
'IRIS: detect UV bursts…': irispy's UV bursts in a Si IV raster window, or a stack of its scans, or
a 1400 Å slit-jaw image, as a map of their labels and a table of them, two new datasets.
"""

import numpy as np
from glue.core.component import Component
from glue.core.data import Data
from glue_qt.utils.decorators import messagebox_on_error
from qtpy import QtWidgets

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.table import vstack
from astropy.time import Time
from astropy.wcs.wcsapi.wrappers import SlicedLowLevelWCS

from glue_solar import describe
from glue_solar.actions import layer_action
from glue_solar.coordinates import GlueWCS
from glue_solar.sources import analysis
from glue_solar.sources.loaders.iris import SAMPLED_EXPOSURE, _add_time, _irispy_meta

__all__ = ["bursts_iris", "si_iv_bursts", "sji_bursts"]

SI_IV = 1402.77 * u.AA  # the line irispy has a default threshold for
# irispy's defaults: the half-width averaged about it in km / s and the particle-hit test factor; the slit-jaw threshold
# in standard deviations and the fewest pixels of an event
VELOCITY_RANGE = 50.0
MEDIAN_FACTOR = 10.0
SIGMA_FACTOR = 10.0
MIN_PIXELS = 2


def _is_sji(data):
    """Whether ``data`` is a 1400 Å slit-jaw image, else an IRIS raster window or stack; raise why for neither."""
    if describe.role(data) == "sji" and data.ndim == 3:
        if data.find_component_id("Exposure time") is None:  # bursts' labels, which keep the image's meta
            raise ValueError(f"{data.label} is not an IRIS slit-jaw image.")
        if data.meta.get("TWAVE1") != 1400:
            raise ValueError(f"{data.label} is not a 1400 Å slit-jaw image, in which irispy finds UV bursts.")
        return True
    if describe.role(data) != "raster":
        raise ValueError(f"{data.label} is not an IRIS raster window or slit-jaw image.")
    analysis.check(data)
    return False


def _crop(data, velocity_range):
    """
    The wavelength pixels of ``data`` from the first to the last within ``velocity_range`` km / s of Si IV 1402.77 Å, a
    pixel wider at either end, so irispy picks the same within them; raises why for none.
    """
    wavelengths, _ = describe.wavelengths(data)
    velocity = (wavelengths * u.AA).to_value(u.km / u.s, equivalencies=u.doppler_optical(SI_IV))
    inside = np.flatnonzero(np.abs(velocity) <= velocity_range)
    if not inside.size:
        raise ValueError(
            f"No wavelength of {data.label} ({wavelengths[0]:.2f} to {wavelengths[-1]:.2f} Å) lies within "
            f"{velocity_range} km / s of Si IV 1402.77 Å."
        )
    return slice(max(inside[0] - 1, 0), min(inside[-1] + 2, wavelengths.size))


def _check_bursts(data):
    """Whether ``data`` is a 1400 Å slit-jaw image (`_is_sji`); raise why irispy finds no bursts in it."""
    sji = _is_sji(data)
    if not sji:
        _crop(data, VELOCITY_RANGE)
    return sji


def _table(events, label, meta, maps):
    """
    A dataset of irispy's ``events``, a row each: ``time`` as glue's times, and ``coordinate`` as
    ``coordinate.Tx`` and ``coordinate.Ty`` in arcsec, as glue reads a FITS table's, plus the pointing offset of
    ``maps``, the bursts' labels, whose shifts it follows (`_shift_events`): ``meta['pointing_offset']`` and
    ``meta['pointing_follows']``, as `~glue_solar.coordinates.GlueWCS` holds them.
    """
    offset = maps.coords.pointing_offset
    table = Data(label=label)
    table.meta = {**meta, "pointing_offset": list(offset), "pointing_follows": [maps.uuid, *maps.coords.follows]}
    for name, column in events.columns.items():
        if isinstance(column, SkyCoord):
            for axis, shift in zip(("Tx", "Ty"), offset):
                values = getattr(column, axis).to_value(u.arcsec) + shift
                table.add_component(Component(values, units="arcsec"), f"{name}.{axis}")
        elif isinstance(column, Time):
            table.add_component(Component.autotyped(column.utc.to_value("datetime64")), name)
        else:
            table.add_component(Component(np.asarray(column), units=str(getattr(column, "unit", None) or "")), name)
    return table


def _shift_events(table, offset):
    """Move the coordinates of ``table``, a `_table`, from its pointing offset to ``offset``, in arcsec."""
    moved = {}
    for axis, new, old in zip((".Tx", ".Ty"), offset, table.meta["pointing_offset"]):
        moved.update({cid: table[cid] + (new - old) for cid in table.main_components if cid.label.endswith(axis)})
    table.update_components(moved)
    table.meta["pointing_offset"] = list(offset)


def _si_iv_bursts(data, crop, threshold, velocity_range, median_factor):
    """`si_iv_bursts` given ``crop`` of the wavelength pixels; on any thread."""
    from irispy.bright_events import find_bright_spectral_events
    from irispy.constants import DN_UNIT
    from irispy.spectrograph import SGCube

    labels, tables = [], []
    for k, scan in enumerate(np.ndindex(data.shape[:-3])):  # each scan of a stack, as that scan alone gives them
        rows = (*scan, slice(None), slice(None), crop)
        values = data[data.main_components[0], rows]  # scaled float32 DN, NaN where missing
        sampled = data.find_component_id(SAMPLED_EXPOSURE)
        if sampled is not None:  # irispy divides by each step's exposure time
            values = values * (data["Exposure time", rows] / data[sampled, rows]).astype(np.float32)
        times = data[data.id["Time"], (*scan, slice(None), 0, 0)]
        # a time for a regridded gap's NaT, which irispy's gwcs cannot convert; its NaN values give no burst
        times = Time(np.where(np.isnat(times), np.nanmin(data[data.id["Time"], (..., 0, 0)]), times), scale="utc")
        meta = _irispy_meta(data, scan)
        cube = SGCube(
            values,
            SlicedLowLevelWCS(data.coords._wcs, rows),
            unit=DN_UNIT[meta.detector_band],
            meta=meta.slice[rows[len(scan) :]],  # irispy's, with each step's exposure time
        )
        cube.extra_coords.add("time", 0, times, physical_types="time")
        found, events = find_bright_spectral_events(
            cube,
            threshold=None if threshold is None else threshold * u.DN / u.s,
            rest_wavelength=SI_IV,
            velocity_range=[-velocity_range, velocity_range] * u.km / u.s,
            max_mean_to_median=median_factor,
        )
        # numbered on through the scans, as irispy numbers a sequence's
        count = sum(len(table) for table in tables)
        labels.append(np.where(found.data > 0, found.data + count, 0))
        events["label"] += count
        events["scan"] = k
        tables.append(events)
    maps = analysis.dataset(data, f"{data.label} bursts")
    maps.meta.update(
        bursts_threshold=float(tables[0].meta["threshold"].value),  # every scan's, at a stack's first date
        bursts_velocity_range=velocity_range,
        bursts_median_factor=median_factor,
    )
    maps.add_component(Component(np.reshape(labels, data.shape[:-1])), "label")
    events = vstack(tables, metadata_conflicts="silent")  # their thresholds are the map's
    return [analysis.with_times(maps, data), _table(events, f"{data.label} burst events", dict(maps.meta), maps)]


def si_iv_bursts(data, threshold=None, velocity_range=VELOCITY_RANGE, median_factor=MEDIAN_FACTOR):
    """
    irispy's UV bursts in ``data``, an IRIS raster window of one scan covering Si IV 1402.77 Å or a stack of its
    scans, by ``find_bright_spectral_events``, as a list of two datasets: a map of their labels on the window's scans,
    raster steps and slit pixels, and a table of them; a stack's scan by scan, its labels numbered on from the previous
    scan's. How a burst is found is in :ref:`UV bursts <glue_solar_users_guide_iris_bursts>`.

    The map, ``<label> bursts``, has ``label``, 0 outside bursts and 1 to N for the N bursts, ``Time``, that of each
    raster step, and ``meta`` with the observation's ``OBSID`` and ``STARTOBS``, ``bursts_threshold``, irispy's in
    DN / s per wavelength pixel, ``bursts_velocity_range`` and ``bursts_median_factor``. The table,
    ``<label> burst events``, has irispy's columns a row a burst: ``label``, ``scan``, ``n_pixels``, and the ``step``,
    ``slit_row``, ``time``, ``coordinate.Tx``, ``coordinate.Ty`` and ``intensity`` of its brightest pixel; and the map's
    ``meta``.

    Parameters
    ----------
    data : `~glue.core.data.Data`
        An IRIS raster window of one scan, (raster step, slit, wavelength), or a stack of its scans, (scan, raster
        step, slit, wavelength).
    threshold : float, optional
        In DN / s per wavelength pixel, as the data are summed; None for irispy's: 500 DN / s of data summed by 2 in
        wavelength, scaled by the data's summing and by the effective area at the observation's date, a stack's first
        scan's.
    velocity_range : float
        The half-width averaged, in km / s.
    median_factor : float or None
        The particle-hit test's factor; None switches it off.

    Raises
    ------
    ValueError
        For other data than an IRIS raster window or stack, or one with no wavelength within ``velocity_range``.
    """
    if _is_sji(data):
        raise ValueError(f"{data.label} is not an IRIS raster window.")
    crop = _crop(data, velocity_range)
    return _si_iv_bursts(data, crop, threshold, velocity_range, median_factor)


def sji_bursts(data, sigma_factor=SIGMA_FACTOR, min_pixels=MIN_PIXELS):
    """
    irispy's UV bursts in ``data``, a 1400 Å slit-jaw image, by ``find_bright_image_events``, as a list of two
    datasets: a cube of their labels on its coordinates, and a table of them. ``sigma_factor`` is the threshold, in
    standard deviations above a frame's median, and ``min_pixels`` the fewest pixels of a burst; how a burst is found
    is in :ref:`UV bursts <glue_solar_users_guide_iris_bursts>`.

    The cube, ``<label> bursts``, has ``label``, 0 outside bursts and 1 to N for the N bursts, the image's ``Time``
    and ``meta``, its per-frame pointing included, so that the time sync and the helioprojective links reach it, and
    ``bursts_sigma_factor`` and ``bursts_min_pixels``. The table, ``<label> burst events``, has irispy's columns a row
    a burst: ``label``, ``frame``, ``n_pixels``, the frame's ``threshold``, and the ``y``, ``x``, ``time``,
    ``coordinate.Tx``, ``coordinate.Ty`` and ``intensity`` of its brightest pixel; and the observation's ``OBSID`` and
    ``STARTOBS`` and those parameters in ``meta``.

    Raises
    ------
    ValueError
        For other data than a 1400 Å slit-jaw image.
    """
    from irispy.bright_events import find_bright_image_events
    from irispy.constants import DN_UNIT
    from irispy.sji import SJICube

    if not _is_sji(data):
        raise ValueError(f"{data.label} is not an IRIS slit-jaw image.")
    unit = DN_UNIT.get(data.meta["TDESC1"], u.DN)  # the passband's, as irispy reads it
    labels, tables = np.zeros(data.shape, np.int32), []
    # a slab of frames at a time, as irispy finds each frame's alone and takes about 6 times its input's float32; only
    # which of a burst's equally bright pixels it gives as the brightest depends on the slab
    frames = max(1, analysis.SLAB // (data.shape[1] * data.shape[2]))
    for start in range(0, data.shape[0], frames):
        rows = slice(start, start + frames), slice(None), slice(None)
        values = data[data.main_components[0], rows]  # scaled float32, NaN where missing
        wcs = SlicedLowLevelWCS(data.coords._wcs, rows)
        # a dict: irispy's own meta keeps the shape of every frame
        cube = SJICube(values, wcs, unit=unit, meta=dict(data.meta))
        found, events = find_bright_image_events(cube, sigma_factor=sigma_factor, min_pixels=min_pixels)
        count = sum(len(table) for table in tables)  # numbered on through the frames, as irispy numbers them
        labels[rows] = np.where(found.data > 0, found.data + count, 0)
        events["label"] += count
        events["frame"] += start
        tables.append(events)
        vars(cube).clear()  # these are reference cycles: else each slab's values stay until Python collects them
        vars(found).clear()
        del cube, found
    parameters = {"bursts_sigma_factor": sigma_factor, "bursts_min_pixels": min_pixels}
    bursts = Data(label=f"{data.label} bursts", coords=GlueWCS(data.coords._wcs))
    bursts.coords.follow(data)
    bursts.meta = {**data.meta, **parameters}
    bursts.add_component(Component(labels), "label")
    _add_time(bursts, data[data.id["Time"], (slice(None), 0, 0)])
    meta = {key: data.meta[key] for key in ("OBSID", "STARTOBS") if key in data.meta}
    table = _table(vstack(tables), f"{data.label} burst events", {**meta, **parameters}, bursts)
    return [bursts, table]


def _ask(data, sji):
    """
    What `sji_bursts` takes of the values typed for ``data``, if ``sji``, else `_si_iv_bursts`, its crop first; or None
    for Cancel.
    """
    dialog, form = analysis.form(f"IRIS: UV bursts in {data.label}")
    if sji:
        sigma = QtWidgets.QDoubleSpinBox(objectName="sigma_factor", decimals=1, minimum=0.1, maximum=1000)
        sigma.setValue(SIGMA_FACTOR)
        form.addRow("Threshold [standard deviations]:", sigma)
        pixels = QtWidgets.QSpinBox(objectName="min_pixels", minimum=1, maximum=10**6)
        pixels.setValue(MIN_PIXELS)
        form.addRow("Fewest pixels of a burst:", pixels)
        return (sigma.value(), pixels.value()) if analysis.accepted(dialog, form) else None
    threshold = QtWidgets.QLineEdit(objectName="threshold", placeholderText="irispy's, from the effective area")
    form.addRow("Threshold [DN / s per pixel]:", threshold)
    velocity = QtWidgets.QDoubleSpinBox(objectName="velocity_range", decimals=1, maximum=1000, suffix=" km / s")
    velocity.setValue(VELOCITY_RANGE)
    form.addRow("Velocities averaged, ±:", velocity)
    # 0 would find no burst: it switches irispy's test off
    median = QtWidgets.QDoubleSpinBox(objectName="median_factor", decimals=1, maximum=1000, specialValueText="off")
    median.setValue(MEDIAN_FACTOR)
    form.addRow("Particle-hit test, times the median:", median)

    def read():
        text, value = threshold.text().strip(), None
        if text:
            try:
                value = float(text)
                if not 0 < value < np.inf:  # below 0 the faintest pixels would be bursts
                    raise ValueError
            except ValueError:
                raise ValueError(f"'{text}' is not a threshold in DN / s, above 0, such as 500.") from None
        return _crop(data, velocity.value()), value, velocity.value(), median.value() or None

    return analysis.accepted(dialog, form, read)


def _found(datasets):
    """What glue's status bar says of the bursts found."""
    count = datasets[1].size
    return f"{datasets[0].label}: {count} burst{'' if count == 1 else 's'}"


@layer_action(
    "IRIS: detect UV bursts…",
    single=True,
    data=True,
    check=_check_bursts,
    tooltip="Add irispy's UV burst labels and table of this Si IV raster window, stack or 1400 Å slit-jaw image",
)
@messagebox_on_error("Could not detect UV bursts")
def bursts_iris(data, data_collection):
    """
    Add the `si_iv_bursts` or `sji_bursts` of ``data`` for the values typed, in the background.
    """
    sji = _check_bursts(data)  # before asking
    parameters = _ask(data, sji)
    if parameters is None:
        return
    text, title = f"Detecting UV bursts in {data.label}…", "Could not detect UV bursts"
    find = sji_bursts if sji else _si_iv_bursts
    analysis.start(data_collection, text, title, find, data, *parameters, said=_found, view=True)
