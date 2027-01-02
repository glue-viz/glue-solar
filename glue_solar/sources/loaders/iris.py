"""
IRIS Level 2 rasters and slit-jaw images as glue datasets: their coordinates in arcsec and Å, the readers
(`raster_data`, `image_data`), the links of datasets by their helioprojective coordinates (`link_hpc`) and the
observation browser (`QtIRISImporter`).
"""

import base64
import gzip
import inspect
import io
import itertools
import json
import os
import re
import shutil
import tarfile
import tempfile
import threading
import traceback
import warnings
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from functools import cached_property, partial, wraps
from operator import attrgetter
from pathlib import Path
from weakref import WeakSet

import numpy as np
from glue.config import session_patch
from glue.core.component import Component, DateTimeComponent
from glue.core.component_id import ComponentID
from glue.core.component_link import ComponentLink
from glue.core.data import Data
from glue.core.data_collection import DataCollection
from glue.core.data_factories import LoadLog
from glue.core.hub import HubListener
from glue.core.link_helpers import LinkSame, LinkSameWithUnits
from glue.core.message import DataCollectionDeleteMessage
from glue.core.state import GlueSerializeError, _load_component, _save_component
from glue.utils import unbroadcast
from glue_qt.utils import load_ui
from glue_qt.utils.threading import Worker
from qtpy import QtGui, QtWidgets
from qtpy.QtCore import QEvent, QSettings, Qt, QTimer, Signal

import astropy.units as u
from astropy.io import fits
from astropy.utils.exceptions import AstropyUserWarning
from astropy.wcs import WCS, WCSHDO_P17, WCSHDO_all
from astropy.wcs.wcsapi.wrappers import BaseWCSWrapper, SlicedLowLevelWCS

from sunpy.coordinates import get_earth

from ..maps import _Style
from .lazy import LazyData, RawComponent, RawStack, allow_open_files, fill_mask, iris_mask
from .scan import _observation, _primary_header, extract_archive, gzipped, scan_directory, strip_pooch
from .stack_spectrograms import MISSING_VALUES, _RasterWCS

__all__ = ["LAZY", "QtIRISImporter", "image_data", "link_hpc", "raster_data"]

# Load data stored as int16, as Level 2 files store it, lazily: the raw integers stay in the file (in memory for a
# .fits.gz file) and are scaled where glue reads them. False loads everything in memory through irispy, as before
# (float32 where fill becomes NaN).
LAZY = True

UI_MAIN = os.path.join(os.path.dirname(__file__), "iris_loader.ui")
_SETTINGS = ("glue-solar", "glue-solar")
_LAST_DIR = "iris/last_dir"
_RECENT = "iris/recent"  # JSON [[folder, start, end], ...] of the latest searches, newest first
_PLACES = "iris/places"  # JSON [[name, folder], ...] of the saved folders
_OPTIONS = ("recursive", "stack", "quicklook")  # the browser's tick boxes, kept as left under iris/<name>
_RECENT_SEARCHES = 10
# One name per axis type for every IRIS dataset, in place of the gWCS's "Longitude" and "Latitude".
# Time keeps its own name, since the loader adds a "Time" component.
AXIS_NAMES = {
    "em.wl": "Wavelength",
    "custom:pos.helioprojective.lon": "Helioprojective Longitude",
    "custom:pos.helioprojective.lat": "Helioprojective Latitude",
}
_HPC = ("custom:pos.helioprojective.lon", "custom:pos.helioprojective.lat")


def _axes_of(data, *kinds):
    """The array axes of ``data`` along which its world axes of physical types ``kinds`` vary; none without them."""
    types = getattr(data.coords, "world_axis_physical_types", None) or ()
    world = [k for k, kind in enumerate(types) if kind in kinds]
    if not world:
        return set()
    varies = np.asarray(data.coords.axis_correlation_matrix)[world].any(axis=0)
    return {data.ndim - 1 - int(p) for p in np.flatnonzero(varies)}  # APE 14 orders pixel axes opposite to numpy


# wcslib is not thread-safe (astropy/astropy#19174), and Glue computes profiles and histograms in
# worker threads while WCSAxes draws on the GUI thread, all through one WCS, as an SST cube's or a map's. Re-entrant
# because a _GlueWCS can wrap another; one lock for all, because derived datasets share a WCS.
# Code that reads an astropy WCS's struct (wcs.wcs) directly must hold it too. Always on, since the race
# cannot be probed safely; it can go once an astropy release fixes #19174 and the thread test passes without it.
WCS_LOCK = threading.RLock()

# WCSAxes converts the same pixels about twice in each draw, and all of them again at every redraw; one
# raster's three quicklook panels ask about 60 different questions. Bounded by entries, and by samples per
# input and output array: at most about 25 MB per dataset. Always on; it can go once WCSAxes memoizes its
# own conversions in each tick placement (the workaround register, WORKAROUNDS.rst on the plan branch).
_MEMO_ENTRIES = 128
_MEMO_SAMPLES = 4096


def _holding_lock(function):
    """``function`` of a WCS, called holding the WCS's lock, ``_held()``."""

    @wraps(function)
    def locked(wcs, *args, **kwargs):
        with wcs._held():
            return function(wcs, *args, **kwargs)

    return locked


class _HeldWCS(WCS):
    """An astropy WCS whose transforms, copies and the properties that read wcslib's struct hold its ``_held()``."""


class _LockedWCS(_HeldWCS):
    """
    An astropy WCS whose transforms and properties hold `WCS_LOCK`, as those of `_GlueWCS` do. `link_hpc` makes the WCS
    of each other dataset it links one, in place: IRIS data's profile workers then call wcslib on it beside the GUI
    thread, which crashed glue 8 times in 8 beside an SST cube.
    """

    def _held(self):
        return WCS_LOCK


# wcslib's transforms, and the properties that read its struct: a lock on the transforms alone still crashed
for _name in (
    "all_pix2world",
    "all_world2pix",
    "wcs_pix2world",
    "wcs_world2pix",
    "pixel_to_world_values",
    "world_to_pixel_values",
    "sub",
    "to_header",
    "__copy__",
    "__deepcopy__",
):
    setattr(_HeldWCS, _name, _holding_lock(getattr(WCS, _name)))
for _name in (
    "axis_correlation_matrix",
    "world_axis_physical_types",
    "world_axis_units",
    "world_axis_names",
    "world_axis_object_components",
    "world_axis_object_classes",
    "pixel_n_dim",
    "world_n_dim",
    "array_shape",
    "pixel_shape",
    "pixel_bounds",
    "has_distortion",
    "has_celestial",  # glue's autolinker reads it as data load (File > Open Data Set)
    "has_spectral",
    "has_temporal",
):
    _property = getattr(WCS, _name)
    setattr(_HeldWCS, _name, property(_holding_lock(_property.fget), _property.fset))
del _name, _property


def _copies(values):
    """``values`` with its arrays copied; scalars cannot be changed."""
    return tuple(value.copy() if isinstance(value, np.ndarray) else value for value in values)


def _shown_unit(physical_type):
    """The unit Glue is shown a world axis of this physical type in, or None for the wrapped WCS's own."""
    if physical_type == "em.wl":
        return u.AA
    if physical_type and physical_type.startswith("custom:pos.helioprojective."):
        return u.arcsec
    return None


class _GlueWCS(BaseWCSWrapper):
    """
    Present named, signed helioprojective coordinates in arcseconds and wavelengths in Angstrom to Glue,
    through its values, units and high-level objects alike.
    """

    # glue's WCS link falls back to astropy FITS-WCS attributes (celestial, wcs.lng, ...) when a
    # WCS says it has celestial axes; this wrapper has none of them, so send glue down its APE-14 path.
    # Always on, and harmless once glue checks for an astropy WCS instead.
    has_celestial = False
    # Arcsec added to the wrapped WCS's helioprojective longitude and latitude ('IRIS: shift pointing…'): a shift in
    # the plane of the sky, small enough to add to both. Set it whole, never in place: the memo keys on it.
    pointing_offset = (0.0, 0.0)
    # The uuids of the datasets this one is made from, nearest first, whose shifts it follows (`follow`)
    follows = ()

    def __init__(self, wcs):
        super().__init__(wcs)
        self._memo = OrderedDict()  # pixel_to_world_values by its exact inputs, least recently used first
        # glue converts on worker threads too. The memo has its own lock, held only to read or add an entry:
        # holding WCS_LOCK through the unit arithmetic as well lets a busy thread starve the others.
        self._memo_lock = threading.Lock()

    def follow(self, data):
        """Take the pointing offset of ``data``, the dataset this one is made from, and follow its later shifts."""
        self.pointing_offset, self.follows = data.coords.pointing_offset, (data.uuid, *data.coords.follows)

    @property
    def axis_correlation_matrix(self):
        with WCS_LOCK:
            return self._wcs.axis_correlation_matrix

    @property
    def world_axis_names(self):
        return [
            AXIS_NAMES.get(physical_type) or name or physical_type or ""
            for name, physical_type in zip(self._wcs.world_axis_names, self._wcs.world_axis_physical_types)
        ]

    @property
    def world_axis_units(self):
        return tuple(
            unit if (shown := _shown_unit(physical_type)) is None else shown.to_string()
            for unit, physical_type in zip(self._wcs.world_axis_units, self._wcs.world_axis_physical_types)
        )

    @cached_property
    def _kinds(self):
        """The world axis physical types, read once, since WCSAxes converts every draw."""
        return list(self.world_axis_physical_types)

    @cached_property
    def _converted(self):
        """
        Each world axis shown in another unit: its index, its unit's scale to the shown unit and back, for the
        longitude the full circle in its unit, and for an angle its place in `pointing_offset`; worked out once, since
        WCSAxes converts every draw.
        """
        axes = []
        for i, (unit, physical_type) in enumerate(zip(self._wcs.world_axis_units, self._kinds)):
            shown = _shown_unit(physical_type)
            if shown is not None:
                unit = u.Unit(unit)
                full_circle = (360 * u.deg).to_value(unit) if physical_type.endswith(".lon") else None
                angle = _HPC.index(physical_type) if physical_type in _HPC else None
                # the scales a Quantity conversion multiplies by
                axes.append((i, unit.to(shown), shown.to(unit), full_circle, angle))
        return axes

    @cached_property
    def _frames(self):
        """
        The pixel axes the time world axis is on and each pixel axis inverted with them, or None without one; worked
        out once, as `_converted`.
        """
        if "time" not in self._kinds or self.pixel_n_dim == 1:
            return None
        matrix = np.asarray(self.axis_correlation_matrix)
        frames = matrix[self._kinds.index("time")]
        return frames, matrix[matrix[:, frames].any(axis=1)].any(axis=0)

    def pixel_to_world_values(self, *pixel_arrays):
        # The same inputs give the same values: the wrapped WCS is never changed once loaded (glue-solar
        # changes none, and WCSAxes calls wcs.set() only on an astropy WCS it is given, never through this
        # wrapper). So identical inputs reuse the values, each caller with its own copy. Identical means
        # the same type (a scalar and a 0-d array can come back differently), dtype, shape and bytes, at one offset.
        arrays = [np.asarray(pixel) for pixel in pixel_arrays]
        key, offset = None, self.pointing_offset
        if all(array.dtype.kind in "biuf" and array.size <= _MEMO_SAMPLES for array in arrays):
            key = (offset, *((type(p), a.dtype.str, a.shape, a.tobytes()) for p, a in zip(pixel_arrays, arrays)))
            with self._memo_lock:
                kept = self._memo.get(key)
                if kept is not None:
                    self._memo.move_to_end(key)
            if kept is not None:
                return _copies(kept)
        with WCS_LOCK:
            values = list(self._wcs.pixel_to_world_values(*pixel_arrays))
        for i, to_shown, _, full_circle, angle in self._converted:
            values[i] = np.asarray(values[i])
            if full_circle is not None:
                values[i] = (values[i] + full_circle / 2) % full_circle - full_circle / 2
            values[i] = values[i] * to_shown
            if angle is not None and offset[angle]:
                values[i] = values[i] + offset[angle]
        if key is not None and all(np.size(value) <= _MEMO_SAMPLES for value in values):  # inputs can broadcast
            kept = _copies(values)
            with self._memo_lock:
                self._memo[key] = kept
                if len(self._memo) > _MEMO_ENTRIES:
                    self._memo.popitem(last=False)
        return tuple(values)

    def world_to_pixel_values(self, *world_arrays):
        values, offset = list(world_arrays), self.pointing_offset
        for i, _, from_shown, full_circle, angle in self._converted:
            values[i] = np.asarray(values[i])
            if angle is not None and offset[angle]:
                values[i] = values[i] - offset[angle]
            values[i] = values[i] * from_shown
            if full_circle is not None:  # a longitude in any turn, as a sunpy map's run from 0 to 360 degrees
                values[i] = (values[i] + full_circle / 2) % full_circle - full_circle / 2
        with WCS_LOCK:
            pixels = self._wcs.world_to_pixel_values(*values)
        if self._frames is None:
            return pixels
        # At a time off a slit-jaw image's frames irispy goes on counting frames, at the nearest one's pointing: NaN each
        # pixel inverted with such a frame, past half a frame beyond either end, as irispy's pixel to world is
        frames, tied = self._frames
        sizes = self.pixel_shape or (np.inf,) * self.pixel_n_dim
        off = ~np.all(
            [(pixel >= -0.5) & (pixel <= n - 0.5) for pixel, n, frame in zip(pixels, sizes, frames) if frame], axis=0
        )
        if not off.any():
            return pixels
        return tuple(np.where(off, np.nan, pixel) if tie else pixel for pixel, tie in zip(pixels, tied))

    @cached_property
    def world_axis_object_components(self):
        # The wrapped WCS's, with each converted value in its shown unit, so that high-level objects (glue's WCS
        # link) agree with the values. A SkyCoord gives a helioprojective longitude within +-180 deg already.
        with WCS_LOCK:  # an astropy WCS reads wcslib for these
            components = list(self._wcs.world_axis_object_components)
        for i, to_shown, *_ in self._converted:
            key, attr, value = components[i]
            value = value if callable(value) else attrgetter(value)
            components[i] = (key, attr, lambda obj, value=value, scale=to_shown: np.asarray(value(obj)) * scale)
        return components

    @cached_property
    def world_axis_object_classes(self):
        # The wrapped WCS's, each built from values in their shown units: back to the wrapped WCS's units first
        with WCS_LOCK:
            components, classes = self._wcs.world_axis_object_components, dict(self._wcs.world_axis_object_classes)
        scales = {}
        for i, _, from_shown, *_ in self._converted:
            key, attr, _ = components[i]
            scales.setdefault(key, {})[attr] = from_shown
        for key, scale in scales.items():
            klass, args, kwargs, *factory = classes[key]

            def build(*values, _make=factory[0] if factory else klass, _cls=klass, _scale=scale, **named):
                # high-level objects, as world_to_pixel passes them, go through as they are
                values = [v * _scale[n] if n in _scale and not isinstance(v, _cls) else v for n, v in enumerate(values)]
                named = {n: v * _scale[n] if n in _scale and not isinstance(v, _cls) else v for n, v in named.items()}
                return _make(*values, **named)

            classes[key] = (klass, args, kwargs, build)
        return classes

    # glue saves a dataset's coordinates in its session, those of data it reloads from a file too
    def __gluestate__(self, context):
        with WCS_LOCK:  # astropy writes a FITS WCS's header through wcslib
            wcs = _wcs_state(self._wcs)
        offset = [float(offset) for offset in self.pointing_offset]
        return {"wcs": wcs, "pointing_offset": offset, "follows": list(self.follows)}

    @classmethod
    def __setgluestate__(cls, rec, context):
        wcs = cls(_wcs_from_state(rec["wcs"]))
        wcs.pointing_offset = tuple(rec["pointing_offset"])
        wcs.follows = tuple(rec["follows"])
        return wcs


def _lookup_table(wcs, header):
    """
    The lookup table of ``wcs``, an SST cube's FITS-TAB WCS of FITS ``header``, as a FITS file: astropy reads the table
    of a WCS but cannot write it.
    """
    # shortcut: one table, an identity PC matrix, and an index vector, where an axis has one, linear from its first
    # pixel to its last, since astropy gives a table's coordinates but not its index vectors, as SST cubes have them.
    (table,) = wcs.wcs.tab
    columns = {header[f"PS{table.map[0] + 1}_1"]: table.coord}
    for m, i in enumerate(table.map):
        if f"PS{i + 1}_2" in header:
            psi = wcs.wcs.crval[i] + wcs.wcs.cdelt[i] * (np.array([1, wcs.pixel_shape[i]]) - wcs.wcs.crpix[i])
            columns[header[f"PS{i + 1}_2"]] = np.linspace(*psi, table.K[m])
    row = np.array([tuple(columns.values())], dtype=[(name, float, value.shape) for name, value in columns.items()])
    buffer = io.BytesIO()
    fits.HDUList([fits.PrimaryHDU(), fits.BinTableHDU(row, name=header[f"PS{table.map[0] + 1}_0"])]).writeto(buffer)
    return buffer.getvalue()


def _wcs_state(wcs):
    """
    A JSON record of ``wcs``, the low-level WCS of any dataset glue-solar makes, for a session: each wrapper with what
    it wraps, a gWCS in ASDF, its own format, and a FITS WCS as its header and lookup table.
    """
    from ndcube.wcs.wrappers import ResampledLowLevelWCS

    from gwcs import WCS as GWCS

    from glue_solar.regrid import _Broadcast, _NorthUp, _Regridded  # which imports this module

    if isinstance(wcs, GWCS):
        import asdf

        buffer = io.BytesIO()
        asdf.AsdfFile({"wcs": wcs}).write_to(buffer)
        return {"type": "gwcs", "asdf": base64.b64encode(buffer.getvalue()).decode()}
    if isinstance(wcs, WCS):
        header = wcs.to_header_string(relax=WCSHDO_all | WCSHDO_P17)  # every keyword, every digit
        table = _lookup_table(wcs, fits.Header.fromstring(header)) if wcs.wcs.tab else b""  # an SST cube's
        return {"type": "fits", "header": header, "shape": wcs.pixel_shape, "table": base64.b64encode(table).decode()}
    if isinstance(wcs, _GlueWCS):  # a north-up grid's
        return {"type": "_GlueWCS", **wcs.__gluestate__(None)}
    if isinstance(wcs, _RasterWCS):
        return {"type": "_RasterWCS", "wcs": _wcs_state(wcs._wcs), "scan": wcs._scan}
    if not isinstance(wcs, (SlicedLowLevelWCS, ResampledLowLevelWCS, _Regridded, _NorthUp, _Broadcast)):
        raise GlueSerializeError(f"A session cannot save coordinates of type {type(wcs).__name__}")
    state = {"type": type(wcs).__name__, "wcs": _wcs_state(wcs._wcs)}
    if isinstance(wcs, SlicedLowLevelWCS):
        state["slices"] = [[s.start, s.stop, s.step] if isinstance(s, slice) else int(s) for s in wcs._slices_array]
    elif isinstance(wcs, ResampledLowLevelWCS):
        state.update(factor=wcs._factor.tolist(), offset=wcs._offset.tolist())
    elif isinstance(wcs, _Regridded):
        state["positions"] = wcs._positions.tolist()
    elif isinstance(wcs, _NorthUp):
        state.update(tan=_wcs_state(wcs._tan), times=np.asarray(wcs._times).tolist())
    return state


def _wcs_from_state(state):
    """The low-level WCS of a `_wcs_state` record."""
    from ndcube.wcs.wrappers import ResampledLowLevelWCS

    from glue_solar.regrid import _Broadcast, _NorthUp, _Regridded

    kind = state["type"]
    if kind == "gwcs":
        import asdf

        with asdf.open(io.BytesIO(base64.b64decode(state["asdf"])), lazy_load=False, memmap=False) as file:
            return file["wcs"]
    if kind == "fits":
        table = base64.b64decode(state["table"])
        wcs = WCS(fits.Header.fromstring(state["header"]), fits.open(io.BytesIO(table)) if table else None)
        wcs.pixel_shape = state["shape"]  # which a header leaves out
        return wcs
    if kind == "_GlueWCS":
        return _GlueWCS.__setgluestate__(state, None)
    wcs = _wcs_from_state(state["wcs"])
    if kind == "_RasterWCS":
        return _RasterWCS(wcs, state["scan"])
    if kind == "SlicedLowLevelWCS":
        return SlicedLowLevelWCS(wcs, [slice(*s) if isinstance(s, list) else s for s in state["slices"]])
    if kind == "ResampledLowLevelWCS":
        return ResampledLowLevelWCS(wcs, state["factor"], state["offset"])
    if kind == "_Regridded":
        return _Regridded(wcs, np.array(state["positions"]))
    if kind == "_NorthUp":
        return _NorthUp(wcs, _wcs_from_state(state["tan"]), np.array(state["times"]))
    return _Broadcast(wcs)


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
    data.coords = _GlueWCS(wcs)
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


def _warn_repeated_positions(datasets):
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
    scan, wcs = cube[0], _RasterWCS(cube.wcs.low_level_wcs, 0)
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
    wcs, label = _RasterWCS(cube.wcs.low_level_wcs), _label(window, meta, "stack")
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


def _irispy_meta(data, scan=()):
    """
    irispy's metadata of ``data``, a raster window, or of its ``scan`` of a stack, with its own exposure times, as
    its analyses read it: made again from the dict a session restores, a rebinned or regridded window's, whose exposure
    times are its source's, or a stack's, scan 0's, whose ``DATE_OBS`` only picks irispy's response.
    """
    from irispy.meta import SGMeta

    from glue_solar import describe  # which imports this module

    if isinstance(data.meta, SGMeta):
        return data.meta
    meta = dict(data.meta)
    meta["exposure time"] = data[data.id["Exposure time"], (*scan, slice(None), 0, 0)] * u.s
    return SGMeta(meta, describe.window(data)[0], data_shape=data.shape[len(scan) :])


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


def last_directory():
    """The folder the user browsed last time (home directory if never)."""
    return str(QSettings(*_SETTINGS).value(_LAST_DIR, str(Path.home())))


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
    datasets = [data for datasets in _raster_windows_data(files, windows, stack).values() for data in datasets]
    _warn_repeated_positions(datasets)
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
        for window, datasets in _raster_windows_data(paths, unread, stack).items():
            pending = _RESTORING[str(window)]
            pending[pending.index(None)] = datasets
    datasets = slots.pop(0)  # held by the restore alone from now on
    _warn_repeated_positions(datasets)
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


def _raster_windows_data(files, windows=None, stack=False, stop=None, step=None, lazy=True):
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
                return _raster_windows_data(files, windows, stack, stop, step, lazy=False)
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


class _ScanAt:
    """
    A stack's ``Scan``, an SST cube's or a DKIST dataset's time at each index along another dataset's frames, exposures,
    steps or scans, or a slit-jaw image's time along a DKIST dataset's time axis, or at each index along its axes of
    time (`link_hpc`), and NaN off it: ``scans``. Saved in sessions.
    """

    __name__ = "nearest_scan"  # glue's name of a link function, as its own link helpers set it
    __signature__ = inspect.signature(lambda index: None)  # one input to glue and its link editor, not self too

    def __init__(self, scans):
        self.scans = np.asarray(scans, dtype=float)
        if self.scans.ndim > 1:  # an input per axis, named apart: glue's link editor keeps one choice per name (#245)
            kind = inspect.Parameter.POSITIONAL_OR_KEYWORD
            inputs = [inspect.Parameter(f"index{k}", kind) for k in range(self.scans.ndim)]
            self.__signature__ = inspect.Signature(inputs)

    def __call__(self, *index):
        index = np.round(np.broadcast_arrays(*(np.asarray(i, dtype=float) for i in index)))
        inside = np.all([(i >= 0) & (i < n) for i, n in zip(index, self.scans.shape)], axis=0)  # not NaN
        return np.where(inside, self.scans[tuple(np.where(inside, index, 0).astype(int))], np.nan)

    def __gluestate__(self, context):
        return {"scans": self.scans.tolist()}

    @classmethod
    def __setgluestate__(cls, rec, context):
        return cls(rec["scans"])


# How far apart, in AU, the observers of two datasets linked by their longitude and latitude may be: a place on the Sun
# is then up to 19" off, and L1's spacecraft, such as SOHO, 0.01 AU from the Earth, stay linked with those near it
_NEAR = 0.02


def _observer(data):
    """The place of its observer from the Earth's at its time, in AU, Stonyhurst axes: 0, 0, 0 if it names none."""
    with warnings.catch_warnings(action="ignore", category=AstropyUserWarning):  # of a spectral cube that names none
        classes = data.coords.world_axis_object_classes
    for _, _, kwargs, *_ in classes.values():
        observer = getattr(kwargs.get("frame"), "observer", None)
        if getattr(observer, "obstime", None) is not None:
            return (observer.cartesian - get_earth(observer.obstime).cartesian).xyz.to_value(u.AU)
    return np.zeros(3)


def one_observer(a, b):
    """Whether datasets ``a`` and ``b`` are seen from one place, to `_NEAR`."""
    return np.linalg.norm(_observer(a) - _observer(b)) <= _NEAR


def link_hpc(data_collection, others=()):
    """
    The links, for the caller to add, of the helioprojective longitude and latitude of every IRIS dataset and of
    those of ``others`` to the first IRIS dataset's, else, with no IRIS data, to the first of ``others``, by
    physical type, in arcsec (`LinkSame`) or converted (`LinkSameWithUnits`), and of each stack's scan and each SST
    cube's time to the frames of the others, and of each SST cube's time to the other SST cubes' scans, skipping pairs
    linked already; see the loading guide's Linking. A dataset of ``others`` whose observer is farther than `_NEAR` from
    the first's, such as STEREO or Solar Orbiter from the Earth, links to the first of ``others`` `_near` it instead, if
    any. The plain WCS of each other dataset linked goes behind ``WCS_LOCK`` in place; each SST cube's
    ``meta['IRIS observation']`` names the IRIS observation timed nearest it, if linked. A DKIST dataset's time and the
    IRIS data's are linked at the nearest frames, and a DKIST raster's step and slit pixel to the IRIS data's longitude
    and latitude.
    """
    from glue_solar import describe  # which imports this module
    from glue_solar.sources.dkist import (  # which imports this module
        DKISTWCS,
        _frame_axis,
        _frame_times,
        _held_axes,
        _slit,
        _SlitAt,
        _SlitPlace,
    )
    from glue_solar.sources.sst import _LockedTabularWCS, _TabularWCS  # which imports this module

    linked = {frozenset((link.get_to_id(), *link.get_from_ids())) for link in data_collection.links}
    # read through irispy; an AIA cutout or SOT cube only beside a raster or slit-jaw image of its observation,
    # one of another being linked on request as other data are
    read = [data for data in data_collection if isinstance(data.coords, _GlueWCS)]
    iris = {data for data in read if describe.role(data) != "aia"}
    keys = {describe.observation_key(data) for data in iris if describe.role(data) in ("raster", "sji")} - {None}
    iris |= {data for data in read if describe.observation_key(data) in keys}
    anchors, links, cubes, placed = {}, [], set(), set(iris)
    # IRIS datasets first, AIA cutouts and SOT cubes last of them, so that the first is the one every dataset seen from
    # near the Earth links to, whatever the load order
    for data in sorted(data_collection, key=lambda data: (data not in iris, describe.role(data) == "aia")):
        asked = data in iris or data in others
        # glue's world components are in numpy order, the reverse of the WCS world axes
        physical_types = getattr(data.coords, "world_axis_physical_types", None) or ()
        for physical_type, cid in zip(physical_types[::-1], data.world_component_ids):
            if physical_type and physical_type.startswith("custom:pos.helioprojective."):
                # the first IRIS dataset, sorted first, and the first dataset asked for seen from each other place
                firsts = anchors.setdefault(physical_type, [])
                if asked:
                    anchor = next((first for first in firsts if data in iris or one_observer(data, first.parent)), None)
                    if anchor is None:  # placed and locked too
                        firsts.append(cid)
                    elif frozenset((anchor, cid)) not in linked:
                        # LinkSame only between two datasets in arcsec, such as IRIS pairs, not a sunpy map's degrees
                        same = isinstance(data.coords, _GlueWCS) and isinstance(anchor.parent.coords, _GlueWCS)
                        links.append((LinkSame if same else LinkSameWithUnits)(anchor, cid))
                elif not any(frozenset((first, cid)) in linked for first in firsts):
                    continue
                placed.add(data)
                if describe.role(data) == "sst":
                    cubes.add(data)
                # linked now or before, as a session restores it
                # shortcut: only a plain astropy WCS, as glue's FITS reader and sunpy maps give, or an SST cube's, not
                # a wrapper of one
                if type(data.coords) is WCS:
                    data.coords.__class__ = _LockedWCS
                elif type(data.coords) is _TabularWCS:
                    data.coords.__class__ = _LockedTabularWCS
    # a stack's scans and an SST cube's times reach only data whose longitude and latitude are linked
    datasets = [data for data in data_collection if data in placed and isinstance(data.coords, _GlueWCS)]
    scans = {data: cid for data in datasets for cid in data.world_component_ids if cid.label == "Scan"}
    # shortcut: a link per stack and other dataset, not a star: 104 for 8 stacks and 13 slit-jaw images add 0.03 s to
    # glue's link rediscovery at each change; fewer if that grows
    for stack, scan in scans.items():
        if not describe.timed(stack):  # a stack's maps, such as its line moments, whose pixels are linked to its own
            continue
        times = describe.times(stack, stack.shape[1] // 2)
        # each scan pixel's Scan: its index (_RasterWCS), but its source scan once regridded on time (_Regridded)
        values = stack[scan, (slice(None),) + (0,) * (stack.ndim - 1)]
        for data in datasets:
            frame = data.pixel_component_ids[0]
            if data in scans or frozenset((scan, frame)) in linked or not describe.timed(data):
                continue
            when = describe.times(data, 0)
            # none for a frame with no time
            nearby = np.where(np.isnat(when), np.nan, values[describe.nearest(when, times)[0]])
            links.append(ComponentLink([frame], scan, using=_ScanAt(nearby)))
    for data in data_collection:
        if describe.role(data) == "sst":
            data.meta.pop("IRIS observation", None)  # set again below while linked
    for cube in cubes:
        seconds, scan = cube.world_component_ids[0], cube.pixel_component_ids[0]  # its time since DATEREF, and scan
        scans = describe.times(cube, None)  # at its line core
        nearest_offset = None
        # another cube's scans give its time, which glue's x and y of it take, its pointing moving by scan
        for other in cubes - {cube}:
            if frozenset((seconds, other.pixel_component_ids[0])) not in linked:
                when = (describe.times(other, None) - np.datetime64(cube.meta["DATEREF"])) / np.timedelta64(1, "s")
                links.append(ComponentLink([other.pixel_component_ids[0]], seconds, using=_ScanAt(when)))
        for data in datasets:
            frame = data.pixel_component_ids[0]
            if not describe.timed(data):
                continue
            when = describe.times(data, data.shape[1] // 2 if data.ndim == 4 else 0)  # a stack's at its middle step
            key = describe.observation_key(data)
            if key is not None and not np.isnat(when).all():
                offset = abs(describe.nearest([scans[len(scans) // 2]], when)[1][0])
                if nearest_offset is None or offset < nearest_offset:
                    nearest_offset, cube.meta["IRIS observation"] = offset, [key[0], str(key[1])]
            if frozenset((seconds, frame)) not in linked:
                start = np.datetime64(cube.meta["DATEREF"])
                links.append(ComponentLink([frame], seconds, using=_ScanAt((when - start) / np.timedelta64(1, "s"))))
            kinds = list(data.coords.world_axis_physical_types)
            if "time" not in kinds:  # a raster's
                continue
            # the time of each scan on a slit-jaw image's time axis, in its unit from its first frame's
            time = data.world_component_ids[data.ndim - 1 - kinds.index("time")]
            if frozenset((time, scan)) not in linked:
                first = data[time, (0,) * data.ndim] * u.Unit(data.coords.world_axis_units[kinds.index("time")])
                values = (first + (scans - when[0]) / np.timedelta64(1, "s") * u.s).to_value(first.unit)
                links.append(ComponentLink([scan], time, using=_ScanAt(values)))
    # a DKIST dataset's longitude and latitude vary with its time too: each IRIS frame, exposure or step gives
    # its time that of its frame nearest in time, and each of its frames a slit-jaw image's time that of the nearest
    # frame, as dkist's gWCS gives no position at a time off its frames; a frame is a step and measurement of a
    # Cryo-NIRSP context image of repeated measurements, whose time varies along both
    for dataset in [data for data in data_collection if data in placed and isinstance(data.coords, DKISTWCS)]:
        found = _frame_times(dataset)
        # nor an NDCube's seen from elsewhere, as a slice of a SPICE raster: its place is not linked, so nor its time
        if found is None or not all(one_observer(dataset, data) for data in datasets[:1]):
            continue
        axes, times = found
        frames, wcs = dataset.pixel_component_ids[axes[0]], dataset.coords
        time_ids = [dataset.pixel_component_ids[axis] for axis in axes]
        # its time, where glue gives an axis its time rather than a raster's longitude, and a second axis's index
        # (`DKISTWCS`)
        given = [wcs.world_axis_physical_types[wcs.world_n_dim - 1 - axis] for axis in axes]
        timed = given[0] == "time"
        stamps = [dataset.world_component_ids[axis] for axis, kind in zip(axes, given) if kind in ("time", None)]
        # a raster's step and slit pixel at IRIS data's places, which glue cannot invert from fewer world values than
        # the raster's (`_SlitAt`): a scanning raster's at the first IRIS dataset's, a sit-and-stare's at each's frames
        # too (below); and at its pixels the longitude or latitude glue gives none of its axes (`_SlitPlace`)
        hpc = [first for kind in _HPC for first in anchors.get(kind, ()) if one_observer(dataset, first.parent)]
        raster = None
        if len(axes) == 1 and datasets and len(hpc) == 2 and wcs.world_n_dim > wcs.pixel_n_dim:
            raster = _slit(dataset, axes[0])
        # a scanning raster with repeats or measurements, its time along both, by a slit table per repeat or measurement
        # at each IRIS frame's nearest in time (below), where glue placed a point by its time alone
        step, held = _frame_axis(dataset), sorted(set(axes) & _held_axes(dataset))
        repeated = None
        if len(axes) == 2 and datasets and len(held) == 1 and given[axes.index(step)] in _HPC:
            repeated = _slit(dataset, step, {held[0]: np.arange(dataset.shape[held[0]])[:, None]})
        if raster is not None:
            slit, starts, pixels = dataset.pixel_component_ids[raster[0]], *raster[1:]
            if not timed:
                for to, along in ((frames, False), (slit, True)):
                    if frozenset((to, *hpc)) not in linked:
                        links.append(ComponentLink(hpc, to, using=_SlitAt(starts, pixels, along)))
            shown = {wcs.world_axis_physical_types[wcs.world_n_dim - 1 - a] for a in range(dataset.ndim)}
            for k, (kind, to) in enumerate(zip(_HPC, hpc)):
                if kind not in shown and frozenset((to, frames, slit)) not in linked:
                    links.append(ComponentLink([frames, slit], to, using=_SlitPlace(starts, pixels, k)))
        for data in datasets:
            frame = data.pixel_component_ids[0]
            if not describe.timed(data):
                continue
            when = describe.times(data, data.shape[1] // 2 if data.ndim == 4 else 0)  # a stack's at its middle step
            if np.isnat(when).all():
                continue
            nearby = describe.nearest(when, times.ravel())[0]
            at = tuple(slice(None) if a in axes else n // 2 for a, n in enumerate(dataset.shape))
            for stamp in stamps:
                if frozenset((stamp, frame)) not in linked:
                    values = np.where(np.isnat(when), np.nan, dataset[stamp, at].ravel()[nearby])
                    links.append(ComponentLink([frame], stamp, using=_ScanAt(values)))
            kinds = list(data.coords.world_axis_physical_types)
            if raster is not None and timed and set(_HPC) <= set(kinds):
                lonlat = [data.world_component_ids[data.ndim - 1 - kinds.index(kind)] for kind in _HPC]
                steps = np.where(np.isnat(when), np.nan, describe.nearest(when, times)[0])
                if frozenset((frames, frame)) not in linked:
                    links.append(ComponentLink([frame], frames, using=_ScanAt(steps)))
                if frozenset((slit, *lonlat, frame)) not in linked:
                    links.append(ComponentLink([*lonlat, frame], slit, using=_SlitAt(starts, pixels, True, steps)))
            if repeated is not None and set(_HPC) <= set(kinds):
                lonlat = [data.world_component_ids[data.ndim - 1 - kinds.index(kind)] for kind in _HPC]
                # the repeat or measurement of the frame nearest in time
                repeats = np.where(np.isnat(when), np.nan, np.unravel_index(nearby, times.shape)[axes.index(held[0])])
                ids = dataset.pixel_component_ids
                if frozenset((ids[held[0]], frame)) not in linked:
                    links.append(ComponentLink([frame], ids[held[0]], using=_ScanAt(repeats)))
                for to, along in ((ids[step], False), (ids[repeated[0]], True)):
                    if frozenset((to, *lonlat, frame)) not in linked:
                        using = _SlitAt(*repeated[1:], along, repeats=repeats)
                        links.append(ComponentLink([*lonlat, frame], to, using=using))
            if "time" not in kinds:  # a raster's
                continue
            time = data.world_component_ids[data.ndim - 1 - kinds.index("time")]
            if frozenset((time, *time_ids)) not in linked:
                values = data[time, (slice(None),) + (0,) * (data.ndim - 1)][describe.nearest(times, when)[0]]
                links.append(ComponentLink(time_ids, time, using=_ScanAt(values)))
    return links


class _Relinker(HubListener):
    """
    Link the IRIS datasets of a collection again, once, after datasets are removed from it, and the other datasets
    linked on request as each was removed (`_linked_to_iris`).
    """

    def __init__(self, data_collection):
        self.data_collection = data_collection
        self._linked = WeakSet()
        # one relink after a burst of removals, such as clearing the collection
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._relink)
        # ahead of glue's link manager, of priority 10, which drops the links
        data_collection.hub.subscribe(self, DataCollectionDeleteMessage, handler=self._removed, priority=11)

    def _removed(self, message):
        self._linked.update(_linked_to_iris(self.data_collection, message.data))
        self._timer.start()

    def _relink(self):
        keep_hpc_linked(self.data_collection, self._linked)
        self._linked.clear()


def _linked_to_iris(data_collection, removed=None):
    """
    The datasets of ``data_collection`` other than IRIS data, AIA cutouts and SOT cubes among them, whose
    helioprojective longitude or latitude a link pairs with the first IRIS dataset's, as `link_hpc` links them on
    request; not one linked by hand, in glue's Link Data dialog, to another IRIS dataset. With no IRIS data, or seen
    from elsewhere (`_near`), those a link pairs with another such dataset's. ``removed`` is the dataset glue has just
    taken out of the collection and whose links it is yet to drop, counted as its first.
    """
    from glue_solar import describe  # which imports this module

    anchors, others = {}, {}
    for data in data_collection if removed is None else (removed, *data_collection):
        physical_types = getattr(data.coords, "world_axis_physical_types", None) or ()
        for physical_type, cid in zip(physical_types[::-1], data.world_component_ids):
            if physical_type and physical_type.startswith("custom:pos.helioprojective."):
                if isinstance(data.coords, _GlueWCS) and describe.role(data) != "aia":
                    anchors.setdefault(physical_type, cid)  # as `link_hpc` picks them
                else:
                    others[cid] = data
    anchors, linked = set(anchors.values()), set()
    for link in data_collection.links:
        ends = {link.get_to_id(), *link.get_from_ids()}
        found = {others[cid] for cid in ends & others.keys()}
        # two datasets', not one's own coordinate link of its longitude and latitude
        if ends & anchors or len(found) > 1 and not any(one_observer(a.parent, data) for a in anchors for data in found):
            linked |= found
    return linked


def _relinker(data_collection):
    """The `_Relinker` of ``data_collection``, made on first use."""
    if not hasattr(data_collection, "_solar_relinker"):
        data_collection._solar_relinker = _Relinker(data_collection)  # the hub holds its listeners weakly
    return data_collection._solar_relinker


def days_apart(datasets):
    """
    A sentence for glue's status bar on the two of ``datasets``, linked by sky position, taken farthest apart, where that
    is 12 hours or more, as the links leave out the Sun's rotation; else "".
    """
    from glue_solar import describe  # which imports this module

    spans = {data: span for data in datasets if (span := describe.span(data)) is not None}
    if not spans:
        return ""
    first, last = min(spans, key=lambda data: spans[data][1]), max(spans, key=lambda data: spans[data][0])
    hours = (spans[last][0] - spans[first][1]) / np.timedelta64(1, "h")
    if hours < 12:
        return ""
    gap = f"{hours:.0f} hours" if hours < 48 else f"{hours / 24:.0f} days"
    return (
        f"Linked by sky position but taken {gap} apart, while the Sun turns 13° a day: {first.label} and {last.label}."
    )


def keep_hpc_linked(data_collection, others=()):
    """
    Add the `link_hpc` links of the IRIS datasets, of ``others`` and of the datasets linked on request before, and
    again once a dataset is removed, which drops the links through it (`_relinker`). Other data are linked only on
    request ('Link helioprojective coordinates'): every quicklook panel and profile then inverts their WCS, and beside
    a linked SST cube a quicklook took about 4 minutes to open, not 6 s. Which datasets those are is read from the
    links there are (`_linked_to_iris`), all a session keeps of a request, so that one whose links are removed by hand
    stays unlinked. Datasets loaded later need another call. Returns what the caller is to say of those it linked that
    were taken on different days (`days_apart`).
    """
    _relinker(data_collection)
    requested = {*_linked_to_iris(data_collection), *others}
    # and data made from them (`_GlueWCS.follows`), such as a rebinned AIA cutout, linked as its source is
    uuids = {data.uuid for data in requested}
    requested.update(data for data in data_collection if uuids.intersection(getattr(data.coords, "follows", ())))
    links = link_hpc(data_collection, requested)
    if links:  # glue rediscovers every dataset's links on each add_link, even an empty one
        data_collection.add_link(links)
    linked = {}  # by sky position now, by the dataset each is linked to
    for link in links:
        if isinstance(link, (LinkSame, LinkSameWithUnits)):
            linked.setdefault(link.data1, [link.data1]).append(link.data2)
    return " ".join(filter(None, map(days_apart, linked.values())))


def _restore_units(data):
    """
    Give the derived attributes glue-solar adds to ``data`` their units again, of which a session keeps none: a viewer
    that showed one did not open, the unit saved with it not among its choices.
    """
    saved = {cid.label: data.get_component(cid).units for cid in data.main_components}
    name = next(iter(saved), "")
    units = {f"{name} DN / s": "DN / s", f"{name} minus mean spectrum": saved.get(f"{name} mean spectrum")}
    if per_rate := saved.get(f"{name} radiance per DN / s"):
        units[f"{name} radiance"] = str(u.Unit(per_rate) * u.Unit("DN / s"))
    for cid in data.derived_components:
        if cid.label in units:
            data.get_component(cid).units = units[cid.label]


class _LinkedCollection:
    """
    glue's data collection as a session restores it (`_keep_restored_links`), with its links as saved, the units of its
    derived attributes (`_restore_units`) and its `_Relinker`, as a live one's, quicklook or not: the datasets 'Link
    helioprojective coordinates' linked are linked again through the next IRIS dataset once the one they were linked
    through is removed.
    """

    @staticmethod
    def __setgluestate__(rec, context):
        collection = context.dispatch.get_version(DataCollection, rec.get("_protocol", 1))(rec, context)
        for data in collection:
            if isinstance(data, Data):  # not a path's diagram
                _restore_units(data)
        _relinker(collection)
        for data in _linked_to_iris(collection):  # glue restores a plain WCS: lock it as `link_hpc` did
            if type(data.coords) is WCS:
                data.coords.__class__ = _LockedWCS
        return collection


@session_patch()
def _keep_restored_links(session):
    """Restore a session's data collection as `_LinkedCollection`, through glue's own loader."""
    for record in session.values():
        if isinstance(record, dict) and record.get("_type") == f"{DataCollection.__module__}.DataCollection":
            record["_type"] = f"{__name__}.{_LinkedCollection.__name__}"


def load_entry(observation, kind, name):
    """The dataset of one entry of the observation browser but a raster window, read with its files' others (`_load`)."""
    if kind == "sst":
        from glue_solar.sources.sst import sst_data  # which imports this module

        return [sst_data(observation.sst[name])]
    return [image_data(getattr(observation, kind)[name])]  # its sji, sdo or sot


def _load(load, observations, picks, stack, shown, stop, report):
    """
    Read the browser's ticked entries on glue-qt's worker thread until ``stop`` is set, ``report(load, percent)`` after
    each file, and count the color limits of the datasets ``shown(loaded)`` gives, else counted on the GUI thread as
    their first viewers open; returns ``(load, loaded, error)``, ``error`` the text of a reader error, loading nothing.
    """
    windows, rasters, loaded = {}, {}, []  # each observation's ticked raster windows, read together
    for i, kind, name in picks:
        if kind == "raster":
            windows.setdefault(i, []).append(name)
    # one step per file, two per file of a stack (`_raster_windows_data`), and one for the color limits
    rasters_of = [len(observations[i].rasters) for i in windows]
    files = sum(2 * n if stack and n > 1 else n for n in rasters_of) + sum(kind != "raster" for _, kind, _ in picks) + 1
    done = itertools.count(1)

    def step():
        report(load, 100 * next(done) // files)

    for i, kind, name in picks:
        if stop.is_set() and (kind != "raster" or i not in rasters):  # another window of a raster read is read in full
            break
        obs = observations[i]
        try:
            if kind == "raster":
                if i not in rasters:
                    rasters[i] = _raster_windows_data(obs.rasters, windows[i], stack=stack, stop=stop, step=step)
                if rasters[i] is None:  # stopped between its files
                    break
                datasets = rasters[i][name]
            else:
                datasets = load_entry(obs, kind, name)
                step()
        except Exception as error:  # noqa: BLE001 - third-party reader errors must stay inside the dialog
            named = getattr(error, "_iris_file", f"{len(obs.rasters)} raster files")  # else they failed together
            failing = named if kind == "raster" else getattr(obs, kind)[name].name
            refused = kind == "raster" and stack and isinstance(error, ValueError) and not hasattr(error, "_iris_file")
            untick = " Untick 'Stack sequential raster scans' to load each scan by itself." if refused else ""
            return load, [], f"Loading {name} from {failing} failed: {error}{untick}"
        loaded.append((obs, kind, name, datasets))
    for data in shown(loaded) if shown else ():
        component = data.get_component(data.main_components[0])
        if isinstance(component, RawComponent):
            component._sample()
    step()
    return load, loaded, None


def _extract(load, archives, stop, report):
    """
    Unpack the browser's ticked archives on glue-qt's worker thread until ``stop`` is set, ``report(load, percent)``
    after each; returns ``(load, extracted, error)``, how many and the text of an extraction error.
    """
    for n, archive in enumerate(archives):
        if stop.is_set():
            return load, n, None
        try:
            extract_archive(archive)
        except (OSError, tarfile.TarError, EOFError) as error:  # an archive cut short raises EOFError
            return load, n, f"Extracting {archive.name} failed: {error}"
        report(load, 100 * (n + 1) // len(archives))
    return load, len(archives), None


def _scan(load, directory, recursive, start, end, stop, report):
    """
    `scan_directory` from ``start`` to ``end`` on glue-qt's worker thread until ``stop`` is set, ``report(load,
    percent)`` before each file; returns ``(load, observations, skipped, unreadable)``, ``skipped`` the raster files not
    Level 2 and ``unreadable`` the Level 2 files whose header cannot be read.
    """
    skipped, unreadable = [], []
    found = scan_directory(
        directory, recursive, skipped, stop, partial(report, load), start, end, unreadable=unreadable
    )
    return load, found, skipped, unreadable


# glue-qt's workers that are still running: Python would delete one that nothing holds, which aborts the process
_RUNNING = set()


class _Worker(Worker):
    """glue-qt's worker, which passes its own ``progressed.emit`` as the ``report`` its function is called with last."""

    progressed = Signal(int, int)  # (load, percent): the worker's own, as emitting a deleted dialog's signal segfaults

    def __init__(self, function, *args):
        super().__init__(function, *args)
        self.args += (self.progressed.emit,)


def _fmt(value, unit):
    return "" if value is None else f"{round(value, 1) + 0.0:.1f}{unit}"  # + 0.0 turns -0.0 into 0.0


def _window_time(text, end=False):
    """
    The UTC time ``text`` names, such as 2014-03-29T14:00, 2014-03-29 or 2014-03, or None if empty; as ``end``, one
    that names no second runs to the last second of the minute, hour, day, month or year it names.
    """
    if not text:
        return None
    time = np.datetime64(text)
    unit = np.datetime_data(time.dtype)[0]
    if end and unit in ("Y", "M", "D", "h", "m"):
        time = (time + np.timedelta64(1, unit)).astype("datetime64[s]") - np.timedelta64(1, "s")
    return time


class QtIRISImporter(QtWidgets.QDialog):
    """
    The observation browser (see the loading guide), which scans a folder, ``directory`` at first, and loads the
    selection in the background. After ``exec()`` returns ``Accepted``, ``datasets`` holds the loaded data,
    ``first_image`` the first dataset that is not a raster window, or None, and ``loaded`` each ticked entry's
    ``(observation, kind, name, datasets)``. ``shown(loaded, quicklooks, main)``, if given, names the datasets the
    first viewers will show, whose color limits are counted in the background too.
    """

    def __init__(self, directory=None, parent=None, shown=None):
        super().__init__(parent)
        self.ui = load_ui(UI_MAIN, self)
        settings = QSettings(*_SETTINGS)
        for name in _OPTIONS:  # before they are connected to a rescan
            box, key = getattr(self, name), f"iris/{name}"
            box.setChecked(settings.value(key, box.isChecked(), type=bool))
            box.toggled.connect(lambda checked, key=key: QSettings(*_SETTINGS).setValue(key, checked))
        self.cancel.clicked.connect(self._cancel)
        self.ok.clicked.connect(lambda: self.finalize(self.selected()))
        self.obs_tree.itemDoubleClicked.connect(self._double_clicked)
        self.obs_tree.itemChanged.connect(self._ticked_windows)
        self.main_window.textActivated.connect(lambda text: setattr(self, "_main", text))
        self._ticked, self._main = set(), None  # the payloads of the ticked raster windows, and the main one chosen
        self.change.clicked.connect(self.choose_directory)
        self.recursive.toggled.connect(lambda _checked: self.set_directory(self.directory.text()))
        self._filter_timer = QTimer(self)  # one filter a pause in typing, not one a keystroke
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(250)
        self._filter_timer.timeout.connect(self._filter)
        self.filter.textChanged.connect(lambda _text: self._filter_timer.start())
        for field in (self.directory, self.start, self.end):
            field.editingFinished.connect(self._search_edited)
        for field in (self.directory, self.start, self.end, self.filter):
            field.installEventFilter(self)
        self.places.activated.connect(lambda i: self.set_directory(self._places[i][1]))
        self.add_place.clicked.connect(self._add_place)
        self.remove_place.clicked.connect(self._remove_place)
        self.recent.activated.connect(self._restore)
        self._places = json.loads(settings.value(_PLACES, "[]"))
        self._recent = json.loads(settings.value(_RECENT, "[]"))
        self._store_places(-1)
        self._list_recent()
        if self._recent:
            self.start.setText(self._recent[0][1])
            self.end.setText(self._recent[0][2])
        self.observations = []
        self.datasets = []
        self.first_image = None
        self.loaded = []
        self._payloads = []
        self._load, self._stop = 0, threading.Event()  # the latest load, and its stop
        self.shown = shown
        self._list_main()
        if directory:
            self.set_directory(directory)

    def eventFilter(self, field, event):
        """Let Return in a field search, or filter, and go no further: not to Load selected, the default button."""
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            field.keyPressEvent(event)
            event.accept()
            return True
        return super().eventFilter(field, event)

    def choose_directory(self):
        directory = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select a folder of IRIS Level 2 files or SST cubes", self.directory.text() or last_directory()
        )
        if directory:
            self.set_directory(directory)

    def set_directory(self, directory):
        """Scan ``directory`` in the background and remember it as the last browsed, or say that it is no folder."""
        directory = str(directory or "").strip()
        if not directory:
            return
        directory = os.path.normpath(os.path.expanduser(directory))  # one spelling for a typed ~ or trailing slash
        if not Path(directory).is_dir():  # a saved or recent folder since removed or unmounted
            self.status.setText(f"No such folder: {directory}")
            return
        self.directory.setText(str(directory))
        QSettings(*_SETTINGS).setValue(_LAST_DIR, str(directory))
        self._rescan()

    def _search(self):
        """The folder, Start and End."""
        return [self.directory.text(), self.start.text().strip(), self.end.text().strip()]

    def _rescan(self, note=None):
        """
        List the folder's observations from Start to End in the background, as the latest recent search; ``note`` is
        then the message under the progress bar.
        """
        search = self._search()
        try:
            start, end = _window_time(search[1]), _window_time(search[2], end=True)
        except ValueError as error:
            self.status.setText(f"Start and End take UTC times, such as 2014-03-29T14:00 or 2014-03: {error}")
            self._busy(False)  # after an archive is unpacked
            return
        self._recent = [search, *(kept for kept in self._recent if kept != search)][:_RECENT_SEARCHES]
        QSettings(*_SETTINGS).setValue(_RECENT, json.dumps(self._recent))
        self._list_recent()
        self.status.setText("Scanning the folder")
        self._start(partial(self._scanned, note), _scan, search[0], self.recursive.isChecked(), start, end)

    def _search_edited(self):
        if self._recent[:1] != [self._search()]:  # editingFinished also comes as an unchanged field loses focus
            self.set_directory(self.directory.text())

    def _restore(self, i):
        """Search the folder of recent search ``i`` from its Start to its End again."""
        folder, start, end = self._recent[i]
        self.start.setText(start)
        self.end.setText(end)
        self.set_directory(folder)

    def _list_recent(self):
        self.recent.clear()
        self.recent.addItems(
            f"{start or '…'} to {end or '…'} in {folder}" if start or end else folder
            for folder, start, end in self._recent
        )

    def _add_place(self):
        """Save the folder under a name the user gives, in place of a folder saved under that name."""
        folder = self.directory.text()
        if not folder:
            return
        name, ok = QtWidgets.QInputDialog.getText(self, "Add current folder", "Name:", text=Path(folder).name)
        if ok and name.strip():
            self._places = [place for place in self._places if place[0] != name.strip()] + [[name.strip(), folder]]
            self._store_places(len(self._places) - 1)

    def _remove_place(self):
        if self.places.currentIndex() >= 0:
            del self._places[self.places.currentIndex()]
            self._store_places(-1)

    def _store_places(self, index):
        """Keep the saved folders in the settings and list them, showing the one at ``index``."""
        QSettings(*_SETTINGS).setValue(_PLACES, json.dumps(self._places))
        self.places.clear()
        for i, (name, folder) in enumerate(self._places):
            self.places.addItem(name)
            self.places.setItemData(i, folder, Qt.ToolTipRole)
        self.places.setCurrentIndex(index)

    def _scanned(self, note, result):
        load, observations, skipped, unreadable = result
        if load != self._load:
            return
        self._busy(False)
        self.observations = observations
        self.populate()
        if self.progress.value() < 100:  # Stop broke the scan off before it read every file
            note = f"Scan stopped at {self.progress.value()}% of the files: observations may be missing or incomplete"
        elif not note:
            note = f"Skipped {len(skipped)} raster file(s) that are not Level 2" if skipped else ""
            if unreadable:
                names = ", ".join(strip_pooch(path.name) for path in unreadable[:3])
                more = f" and {len(unreadable) - 3} more" if len(unreadable) > 3 else ""
                note = f"Cannot read {names}{more}: empty, cut short or not FITS. {note}".strip()
        self.status.setText(note or "")

    def populate(self):
        """List ``observations``, each with its windows, images and archives to tick, in place of those listed."""
        self.obs_tree.clear()
        self._ticked, self._payloads, children = set(), [], []
        self._list_main()
        for i, obs in enumerate(self.observations):
            top = QtWidgets.QTreeWidgetItem(
                self.obs_tree,
                [
                    obs.startobs,
                    obs.obsid,
                    obs.description,
                    ", ".join(filter(None, (_fmt(obs.xcen, "″"), _fmt(obs.ycen, "″")))),
                    _fmt(obs.sat_rot, "°"),
                    str(obs.nfiles),
                ],
            )
            numbers = {int(n) for path in obs.rasters for n in re.findall(r"_r(\d{5})", path.name)}
            gaps = [str(n) for n in range(min(numbers, default=0), max(numbers, default=0)) if n not in numbers]
            gap = f", no scan {', '.join(gaps[:5])}{'…' if len(gaps) > 5 else ''}" if gaps else ""
            entries = [(band, (i, "sji", band)) for band in sorted(obs.sji)]
            entries += [(f"{w} — {len(obs.rasters)} raster file(s){gap}", (i, "raster", w)) for w in obs.windows]
            entries += [(f"AIA {band}", (i, "sdo", band)) for band in sorted(obs.sdo)]
            entries += [(f"SOT {band}", (i, "sot", band)) for band in sorted(obs.sot)]
            entries += [(f"SST {obs.obsid} {name}", (i, "sst", name)) for name in sorted(obs.sst)]
            entries += [
                (f"Extract {a.name} ({a.stat().st_size / 1e6:.0f} MB, next to the archive)", (i, "archive", a))
                for a in obs.archives
            ]
            top.setCheckState(0, Qt.Unchecked)
            if len(entries) == 1:
                # one thing to load: the row itself is the tick box, no need for a child
                text, payload = entries[0]
                top.setText(5, f"{obs.nfiles} — {text}")
                self._make_checkable(top, payload)
            else:
                # ticking the observation ticks everything under it
                top.setFlags(top.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
                for text, payload in entries:
                    children.append(self._make_checkable(QtWidgets.QTreeWidgetItem(top, [text]), payload))
        # don't squeeze their labels into the Start column; once every row is in, as Qt moves every spanned row at
        # each row added after it (2 s for the 15000 rows of 5000 observations, against 0.05 s)
        for child in children:
            child.setFirstColumnSpanned(True)
        for column in range(self.obs_tree.columnCount()):
            self.obs_tree.resizeColumnToContents(column)
        self._filter()

    def _filter(self):
        """List only the observations whose row or entries contain the filter's text, in any case."""
        text, columns = self.filter.text().casefold(), range(self.obs_tree.columnCount())
        for top in map(self.obs_tree.topLevelItem, range(self.obs_tree.topLevelItemCount())):
            texts = [*map(top.text, columns), *(top.child(j).text(0) for j in range(top.childCount()))]
            top.setHidden(text not in "\n".join(texts).casefold())  # within one text: no line break can be typed

    def _make_checkable(self, item, payload):
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        item.setCheckState(0, Qt.Unchecked)
        item.setData(0, Qt.UserRole, len(self._payloads))
        self._payloads.append(payload)
        if payload[1] == "raster":
            item.setToolTip(0, self.observations[payload[0]].window_tips.get(payload[2], ""))
        return item

    def _ticked_windows(self, item):
        """Keep the ticked raster windows as ``item`` is ticked or un-ticked, and list them (`_list_main`)."""
        i = item.data(0, Qt.UserRole)
        if i is None or (item.checkState(0) == Qt.Checked) == (i in self._ticked) or self._payloads[i][1] != "raster":
            return  # an unchanged tick, as for each entry `populate` adds before its payload
        self._ticked ^= {i}
        self._list_main()

    def _list_main(self):
        """
        List the ticked raster windows in Main window, showing the one last chosen there while ticked, else
        `describe.DEFAULT_WINDOW`, else the first; shown only for two or more, where it is a choice.
        """
        from glue_solar import describe  # which imports this module

        names = list(dict.fromkeys(self._payloads[j][2] for j in sorted(self._ticked)))
        self.main_window.clear()
        self.main_window.addItems(names)
        self.main_window.setCurrentText(
            next((n for n in (self._main, describe.DEFAULT_WINDOW, *names) if n in names), "")
        )
        for widget in (self.main_window_label, self.main_window):
            widget.setVisible(len(names) > 1)

    def selected(self):
        """
        ``(observation index, kind, name)`` for every ticked loadable entry, or with none ticked for the row clicked, an
        observation's for all it has, as a tick of it.
        """
        root = self.obs_tree.invisibleRootItem()
        items = [root.child(i) for i in range(root.childCount())]
        items += [top.child(j) for top in items for j in range(top.childCount())]
        picked = [item for item in items if item.checkState(0) == Qt.Checked]
        if not picked:
            clicked = [item for item in self.obs_tree.selectedItems() if not (item.parent() or item).isHidden()]
            picked = [item for item in items if item in clicked or item.parent() in clicked]
        return [self._payloads[i] for item in picked if (i := item.data(0, Qt.UserRole)) is not None]

    def _double_clicked(self, item):
        if item.data(0, Qt.UserRole) is None:  # an observation's row of several entries
            return
        tree, option = self.obs_tree, QtWidgets.QStyleOptionViewItem()
        option.initFrom(tree)  # the tick box's rect, as the style lays out the item and Qt toggles it
        option.rect = tree.visualRect(tree.indexFromItem(item))  # past its indentation, as an entry spans the row
        option.features = QtWidgets.QStyleOptionViewItem.HasCheckIndicator
        box = tree.style().subElementRect(QtWidgets.QStyle.SE_ItemViewItemCheckIndicator, option, tree)
        if not box.contains(tree.viewport().mapFromGlobal(QtGui.QCursor.pos())):
            self.finalize([self._payloads[item.data(0, Qt.UserRole)]])

    def finalize(self, picks):
        """Load ``picks``, as `selected` gives them, or unpack the archives among them."""
        self.status.clear()
        archives = [name for _, kind, name in picks if kind == "archive"]
        if archives:  # unpack, rescan and stay open so the user can pick from what was inside
            self._start(self._extracted, _extract, archives)
        else:
            quicklooks, main = self.quicklook.isChecked(), self.main_window.currentText()
            shown = self.shown and partial(self.shown, quicklooks=quicklooks, main=main)
            self._start(self._loaded, _load, self.observations, picks, self.stack.isChecked(), shown)

    def _start(self, done, function, *args):
        """Run ``function(load, *args, stop, report)`` on glue-qt's worker thread, and ``done`` with its result."""
        self._busy(True)
        self.progress.setValue(0)
        self._load += 1
        self._stop = threading.Event()
        worker = _Worker(function, self._load, *args, self._stop)
        worker.progressed.connect(self._progressed)
        worker.result.connect(done)
        worker.error.connect(partial(self._failed, self._load))
        _RUNNING.add(worker)
        worker.finished.connect(lambda: _RUNNING.discard(worker))
        worker.start()

    def _busy(self, busy):
        """While a load runs, only Stop: the ticks and boxes it was started with stay as they were."""
        searching = self.directory, self.change, self.recursive, self.start, self.end, self.places, self.recent
        for widget in (self.ok, *searching, self.obs_tree, self.stack, self.quicklook, self.main_window):
            widget.setEnabled(not busy)
        self.cancel.setText("Stop" if busy else "Cancel")

    def _cancel(self):
        if self.ok.isEnabled():
            self.reject()
        else:
            self._stop.set()  # the load ends with what is read in full

    def reject(self):
        self._load += 1  # its result is dropped
        self._stop.set()
        self._busy(False)
        super().reject()

    def _progressed(self, load, percent):
        if load == self._load:
            self.progress.setValue(percent)

    def _failed(self, load, exc_info):
        traceback.print_exception(*exc_info)  # not a reader error, so a bug: the dialog shows only its text
        self._loaded((load, [], f"Loading failed: {exc_info[1]}"))

    def _extracted(self, result):
        load, extracted, error = result
        if load == self._load:
            self._rescan(error or f"Extracted {extracted} archive(s) — now tick what to load")

    def _loaded(self, result):
        load, loaded, error = result
        if load != self._load:
            return
        self._busy(False)
        if error or not loaded:  # nothing ticked, or stopped before an entry was read: the list and its ticks stay
            nothing = "Nothing was loaded" + ("" if self.selected() else ": tick or click what to load")
            self.status.setText(error or nothing)
            return
        self.loaded = loaded
        self.datasets = [data for *_, datasets in loaded for data in datasets]
        _warn_repeated_positions(self.datasets)  # here, on the GUI thread, which glue's Error Console must be used from
        self.first_image = next((datasets[0] for _, kind, _, datasets in loaded if kind != "raster"), None)
        self.progress.setValue(100)
        self.accept()
