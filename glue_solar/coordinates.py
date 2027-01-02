"""
The coordinates of glue-solar's datasets: the WCS classes of IRIS data and of what is made from any data, as glue is to
read them (`GlueWCS`, `RasterWCS`, `Regridded`, `NorthUp`), behind one lock (`WCS_LOCK`), and their record in a session
(`wcs_state`), where DKIST's and SST's classes are beside their readers; the array axes a dataset's helioprojective
longitude and latitude vary along (`HPC`, `axes_of`); and where a raster's slit lies on the Sun
(`slit_lines`, `SlitAt`, `SlitPlace`) and a frame's scan or time (`ScanAt`), as functions of glue's links.
It imports no other module of glue-solar, so that any may import it.
"""

import base64
import inspect
import io
import threading
from collections import OrderedDict
from functools import cached_property, wraps
from operator import attrgetter

import numpy as np
from glue.core.state import GlueSerializeError
from glue.utils import unbroadcast
from scipy.interpolate import make_interp_spline

import astropy.units as u
from astropy.io import fits
from astropy.wcs import WCS, WCSHDO_P17, WCSHDO_all
from astropy.wcs.wcsapi.wrappers import BaseWCSWrapper, SlicedLowLevelWCS

HPC = ("custom:pos.helioprojective.lon", "custom:pos.helioprojective.lat")


def axes_of(data, *kinds):
    """The array axes of ``data`` along which its world axes of physical types ``kinds`` vary; none without them."""
    types = getattr(data.coords, "world_axis_physical_types", None) or ()
    world = [k for k, kind in enumerate(types) if kind in kinds]
    if not world:
        return set()
    varies = np.asarray(data.coords.axis_correlation_matrix)[world].any(axis=0)
    return {data.ndim - 1 - int(p) for p in np.flatnonzero(varies)}  # APE 14 orders pixel axes opposite to numpy


class ScanAt:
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


def slit_lines(data, step, at=None):
    """
    The array axis along the slit of ``data``, a DKIST raster stepping along array axis ``step``, and at each step the
    helioprojective longitude and latitude (arcsec) of the slit's first pixel and their change over one pixel along it,
    at the middle of the other axes, or at ``at``, indices by axis of those they vary along too, such as a Cryo-NIRSP
    raster's measurement, or a column of them for a table per index (`link_hpc`); None where they vary along
    other axes too.
    """
    wcs, at = data.coords, at or {}
    types = list(wcs.world_axis_physical_types)
    if not set(HPC) <= set(types):
        return None
    axes = axes_of(data, *HPC) - {step, *at}
    if len(axes) != 1:
        return None
    [slit] = axes
    ends = []
    for end in (0, data.shape[slit] - 1):
        pixel = [
            np.arange(n) if a == step else end if a == slit else at.get(a, n // 2) for a, n in enumerate(data.shape)
        ]
        world = wcs.pixel_to_world_values(*pixel[::-1])
        # in arcsec, as IRIS data's: an NDCube's FITS coordinates are in degrees
        arcsec = [u.Unit(wcs.world_axis_units[types.index(kind)]).to(u.arcsec) for kind in HPC]
        ends.append(np.stack([world[types.index(kind)] * scale for kind, scale in zip(HPC, arcsec)], axis=-1))
    return slit, ends[0], (ends[1] - ends[0]) / (data.shape[slit] - 1)


class SlitAt:
    """
    A DKIST raster's step, or with ``slit`` its slit pixel, at helioprojective longitude and latitude ``lon, lat``
    (arcsec) of IRIS data, and on a sit-and-stare raster at its frame ``index`` (`link_hpc`): glue inverts the
    raster's coordinates from one world value per array axis, never its time, from which dkist's gWCS takes the step.
    The step is that whose slit passes nearest, as the quicklook places a point on a scanning IRIS raster, NaN past half
    a step beyond either end, as the quicklook's no match, or on a sit-and-stare raster that nearest the frame's
    time however far, ``steps`` by frame, as `ScanAt` gives a stack's scan; the slit pixel is that level with the place
    along that step's slit, from its first pixel, ``starts``, and one pixel along it, ``pixels``, per step (`slit_lines`).
    A scanning raster with repeats or measurements has them per repeat or measurement, and at its frame ``index`` IRIS
    data take that ``repeats`` gives by frame, the one nearest its time. Saved in sessions.
    """

    def __init__(self, starts, pixels, slit, steps=None, repeats=None):
        self.starts, self.pixels = np.asarray(starts, dtype=float), np.asarray(pixels, dtype=float)
        self.slit, self.steps, self.repeats = slit, steps, repeats
        self.__name__ = "slit_pixel" if slit else "nearest_step"  # glue's name of a link function, as its helpers set
        # its inputs to glue and its link editor, not self too
        inputs = (lambda lon, lat: None) if steps is None and repeats is None else (lambda lon, lat, index: None)
        self.__signature__ = inspect.signature(inputs)
        if repeats is not None:
            self._frames = ScanAt(repeats)
            self._tables = [SlitAt(*table, slit) for table in zip(self.starts, self.pixels, strict=True)]
            return
        if steps is not None:
            self._frames = ScanAt(steps)
            return
        # the slits' offsets across them, in order, and half a step past each end, beyond which a point is no match
        known = np.flatnonzero(np.isfinite(self.starts).all(axis=-1))  # a step with no pointing is at no place
        if not known.size:
            self._across, self._offsets, self._steps = np.zeros(2), np.zeros(1), np.full(1, np.nan)
            return
        along = self.pixels[known].mean(axis=0)
        self._across = np.array([-along[1], along[0]])
        offsets = self.starts[known] @ self._across
        order = np.argsort(offsets, kind="stable")
        if len(order) == 1:  # one step, of a raster with repeats or measurements: half a slit pixel either side of it
            half = along @ along / 2
            self._offsets, self._steps = np.r_[offsets[0] - half, offsets, offsets[0] + half], np.repeat(known, 3)
            return
        x, steps = offsets[order], known[order]
        run = np.diff(steps)[[0, -1]]
        # or 0.01 arcsec, as exposures of one pointing are no distance apart and the ends of their own slits, up to 0.006
        # off the outer slits' lines on real rasters, were past it; there the outer exposure's own step, as half a step
        # on can be toward an exposure of the next position
        half, least = np.diff(x)[[0, -1]] / abs(run) / 2, 0.01 * np.linalg.norm(along)
        before, after = np.maximum(half, least)
        ends = np.where(half < least, 0, np.sign(run) / 2)
        self._offsets = np.r_[x[0] - before, x, x[-1] + after]
        self._steps = np.r_[steps[0] - ends[0], steps, steps[-1] + ends[1]]

    def __call__(self, lon, lat, index=None):
        if self.repeats is not None:
            lon, lat, repeat = np.broadcast_arrays(lon, lat, self._frames(index))
            found = np.full(repeat.shape, np.nan)  # none for a frame of no time
            for k in np.unique(repeat[~np.isnan(repeat)]):
                found[repeat == k] = self._tables[int(k)](lon[repeat == k], lat[repeat == k])
            return found
        place = np.stack(np.broadcast_arrays(lon, lat), axis=-1)
        if self.steps is None:
            step = np.interp(place @ self._across, self._offsets, self._steps, left=np.nan, right=np.nan)
        else:
            step = self._frames(index)
        if not self.slit:
            return step
        at = np.clip(np.round(np.nan_to_num(step)), 0, len(self.starts) - 1).astype(int)
        pixel = self.pixels[at]
        along = np.sum((place - self.starts[at]) * pixel, axis=-1) / np.sum(pixel**2, axis=-1)
        return np.where(np.isnan(step), np.nan, along)

    def __gluestate__(self, context):
        steps = None if self.steps is None else np.asarray(self.steps, dtype=float).tolist()
        repeats = None if self.repeats is None else np.asarray(self.repeats, dtype=float).tolist()
        return {
            "starts": self.starts.tolist(),
            "pixels": self.pixels.tolist(),
            "slit": self.slit,
            "steps": steps,
            "repeats": repeats,
        }

    @classmethod
    def __setgluestate__(cls, rec, context):
        return cls(rec["starts"], rec["pixels"], rec["slit"], rec["steps"], rec["repeats"])


class SlitPlace:
    """
    The helioprojective longitude, or latitude with ``kind`` 1, (arcsec) of a DKIST raster at its ``step`` and
    ``slit`` pixel, ``starts`` and ``pixels`` as `SlitAt` takes them (`link_hpc`): where glue gives it none, as
    a sit-and-stare raster's step axis has its time (`DKISTWCS`), so that IRIS data are placed on it. Saved in sessions.
    """

    __name__ = "slit_place"  # glue's name of a link function, as its own link helpers set it
    __signature__ = inspect.signature(lambda step, slit: None)  # its inputs to glue and its link editor, not self too

    def __init__(self, starts, pixels, kind):
        self.starts, self.pixels = np.asarray(starts, dtype=float), np.asarray(pixels, dtype=float)
        self.kind = kind

    def __call__(self, step, slit):
        at = np.clip(np.round(np.nan_to_num(step)), 0, len(self.starts) - 1).astype(int)
        place = self.starts[at, self.kind] + np.asarray(slit, dtype=float) * self.pixels[at, self.kind]
        return np.where(np.isnan(step), np.nan, place)

    def __gluestate__(self, context):
        return {"starts": self.starts.tolist(), "pixels": self.pixels.tolist(), "kind": self.kind}

    @classmethod
    def __setgluestate__(cls, rec, context):
        return cls(rec["starts"], rec["pixels"], rec["kind"])


# One name per axis type for every IRIS dataset, in place of the gWCS's "Longitude" and "Latitude".
# Time keeps its own name, since the loader adds a "Time" component.
AXIS_NAMES = {
    "em.wl": "Wavelength",
    "custom:pos.helioprojective.lon": "Helioprojective Longitude",
    "custom:pos.helioprojective.lat": "Helioprojective Latitude",
}


# wcslib is not thread-safe (astropy/astropy#19174), and Glue computes profiles and histograms in
# worker threads while WCSAxes draws on the GUI thread, all through one WCS, as an SST cube's or a map's. Re-entrant
# because a GlueWCS can wrap another; one lock for all, because derived datasets share a WCS.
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


class HeldWCS(WCS):
    """An astropy WCS whose transforms, copies and the properties that read wcslib's struct hold its ``_held()``."""


class LockedWCS(HeldWCS):
    """
    An astropy WCS whose transforms and properties hold `WCS_LOCK`, as those of `GlueWCS` do. `link_hpc` makes the WCS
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
    setattr(HeldWCS, _name, _holding_lock(getattr(WCS, _name)))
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
    setattr(HeldWCS, _name, property(_holding_lock(_property.fget), _property.fset))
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


class GlueWCS(BaseWCSWrapper):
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
                angle = HPC.index(physical_type) if physical_type in HPC else None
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
            wcs = wcs_state(self._wcs)
        offset = [float(offset) for offset in self.pointing_offset]
        return {"wcs": wcs, "pointing_offset": offset, "follows": list(self.follows)}

    @classmethod
    def __setgluestate__(cls, rec, context):
        wcs = cls(wcs_from_state(rec["wcs"]))
        wcs.pointing_offset = tuple(rec["pointing_offset"])
        wcs.follows = tuple(rec["follows"])
        return wcs


def _same_shape(values):
    """``values`` broadcast together, without copying: each is computed from only the pixel axes it varies along."""
    shape = np.broadcast_shapes(*map(np.shape, values))
    return tuple(value if np.shape(value) == shape else np.broadcast_to(value, shape) for value in values)


class RasterWCS(BaseWCSWrapper):
    """
    ``wcs``, irispy's gWCS of a raster window, as glue takes it, a world axis per pixel axis: the wavelength, latitude
    and longitude of its ``scan``, or, with None, of every scan of a stack, with a last pixel and world axis ``Scan`` of
    scan numbers.

    irispy's takes the raster step from the time, which glue's links never give and its data have as a component. This
    one takes it from the place, as a click on a slit-jaw image does (`SlitAt`): the step
    whose slit passes nearest, NaN past half a step beyond either end, or half a pixel past either end of the slit. The
    slit pixel is that level with the place on the slit at that fraction of a step, as rebinned steps lie between two.
    """

    _world = [0, 2, 1]  # of irispy's wavelength, longitude, latitude and time, in the order of the pixels they step by

    def __init__(self, wcs, scan=None):
        super().__init__(wcs)
        self._scan = scan
        self._stacked = scan is None

    @property
    def pixel_n_dim(self):
        return 3 + self._stacked

    world_n_dim = pixel_n_dim

    @property
    def array_shape(self):
        return self._wcs.array_shape[not self._stacked :]

    @property
    def pixel_shape(self):
        return self.array_shape[::-1]

    @property
    def pixel_bounds(self):
        return None

    @property
    def pixel_axis_names(self):
        return self._wcs.pixel_axis_names[: self.pixel_n_dim]

    def _pick(self, values, scan):
        """irispy's ``values``, one per world axis, for this one's axes, with ``scan`` for a stack's ``Scan``."""
        return tuple(values[i] for i in self._world) + (scan,) * self._stacked

    @property
    def world_axis_physical_types(self):
        return self._pick(self._wcs.world_axis_physical_types, None)

    @property
    def world_axis_units(self):
        return self._pick(self._wcs.world_axis_units, "")

    @property
    def world_axis_names(self):
        return self._pick(self._wcs.world_axis_names, "Scan")

    @property
    def world_axis_object_components(self):
        return list(self._pick(self._wcs.world_axis_object_components, ("scan", 0, "value")))

    @property
    def world_axis_object_classes(self):
        classes = {key: self._wcs.world_axis_object_classes[key] for key in ("spectral", "celestial")}
        return {**classes, "scan": (u.Quantity, (), {"unit": u.one})} if self._stacked else classes

    @property
    def axis_correlation_matrix(self):
        matrix = self._wcs.axis_correlation_matrix[self._world, : self.pixel_n_dim]
        return np.vstack([matrix, [False, False, False, True]]) if self._stacked else matrix

    def pixel_to_world_values(self, *pixel_arrays):
        *pixel, scan = pixel_arrays if self._stacked else (*pixel_arrays, self._scan)
        # irispy's has no place between two scans, where WCSAxes asks for one: the nearest scan's
        nearest = np.clip(np.round(np.asarray(scan, dtype=float)), 0, self._wcs.array_shape[0] - 1)
        return _same_shape(self._pick(self._wcs.pixel_to_world_values(*pixel, nearest), np.asarray(scan, dtype=float)))

    @cached_property
    def _slits(self):
        """
        The `SlitAt` giving the raster step at a longitude and latitude (arcsec) in a scan, and the longitude and latitude
        of the first pixel, and of one pixel along the slit, by scan and step.
        """
        scans, steps, rows, _ = self._wcs.array_shape
        scan, step = np.indices((scans, steps), dtype=float)
        first, last = (
            np.stack(self._wcs.pixel_to_world_values(0, row, step, scan)[1:3], axis=-1) for row in (0, rows - 1)
        )
        pixels = (last - first) / (rows - 1)
        return SlitAt(first, pixels, False, repeats=np.arange(scans)), first, pixels

    def _slit_pixel(self, lon, lat, step, scan):
        """The slit pixel level with a longitude and latitude (arcsec) on the slit at a fractional ``step`` of a scan."""
        scans, steps, *_ = self._wcs.array_shape
        scan = np.clip(np.round(np.nan_to_num(scan)), 0, scans - 1).astype(int)
        before = np.clip(np.floor(np.nan_to_num(step)), 0, max(steps - 2, 0)).astype(int)
        after, part = np.minimum(before + 1, steps - 1), np.expand_dims(step - before, -1)

        def at(table):
            low, high = table[scan, before], table[scan, after]
            between = low + part * (high - low)
            return np.where(np.isnan(between), np.where(part < 0.5, low, high), between)  # beside a missing exposure

        first, pixel = map(at, self._slits[1:])
        return np.sum((np.stack(np.broadcast_arrays(lon, lat), axis=-1) - first) * pixel, axis=-1) / np.sum(
            pixel**2, axis=-1
        )

    def world_to_pixel_values(self, *world_arrays):
        wavelength, lat, lon, scan = world_arrays if self._stacked else (*world_arrays, self._scan)
        # the wavelength is linear in its pixel
        first, second = self._wcs.pixel_to_world_values([0, 1], 0, 0, 0)[0]
        step = self._slits[0](lon, lat, scan)
        row = self._slit_pixel(lon, lat, step, scan)
        rows = self._wcs.array_shape[2]
        # past the slit's ends, but for a rounding, there is no step, nor past the outer steps a slit pixel
        on = np.isfinite(step) & (np.abs(row - (rows - 1) / 2) <= rows / 2 + 1e-6)
        step, row = (np.where(on, pixel, np.nan) for pixel in (step, row))
        pixels = (np.asarray(wavelength, dtype=float) - first) / (second - first), row, step
        return _same_shape((*pixels, np.asarray(scan, dtype=float)) if self._stacked else pixels)


class Regridded(BaseWCSWrapper):
    """
    ``wcs`` with its last pixel axis, numpy's first, resampled: pixel ``i`` along it is pixel ``positions[i]`` of
    ``wcs``, and in between and beyond the ends linearly so.
    """

    pixel_bounds = None  # the wrapped WCS's are the source's

    def __init__(self, wcs, positions):
        super().__init__(wcs)
        self._positions = positions  # for a session
        pixels = np.arange(len(positions))
        self._to_source = make_interp_spline(pixels, positions, k=1)
        self._from_source = make_interp_spline(positions, pixels, k=1)

    @property
    def array_shape(self):
        return (len(self._positions), *self._wcs.array_shape[1:]) if self._wcs.array_shape else None

    @property
    def pixel_shape(self):
        return self.array_shape and self.array_shape[::-1]

    def pixel_to_world_values(self, *pixel_arrays):
        *pixel, position = pixel_arrays
        return self._wcs.pixel_to_world_values(*pixel, self._to_source(position))

    def world_to_pixel_values(self, *world_arrays):
        *pixel, position = self._wcs.world_to_pixel_values(*world_arrays)
        return (*pixel, self._from_source(position))


class Broadcast(BaseWCSWrapper):
    """``wcs`` given its pixel arrays broadcast to one shape: ndcube's ``ResampledLowLevelWCS`` takes no others."""

    def pixel_to_world_values(self, *pixel_arrays):
        return self._wcs.pixel_to_world_values(*np.broadcast_arrays(*pixel_arrays))

    def world_to_pixel_values(self, *world_arrays):
        return self._wcs.world_to_pixel_values(*world_arrays)


class NorthUp(BaseWCSWrapper):
    """
    ``wcs``, a slit-jaw image's in arcsec and seconds, with its longitude and latitude those of ``tan``, a 2-D WCS in
    degrees, and its time ``times[t]`` at pixel ``t`` along its last pixel axis, linearly in between.
    """

    pixel_shape = pixel_bounds = None  # the wrapped WCS's are the image's

    def __init__(self, wcs, tan, times):
        super().__init__(wcs)
        self._tan, self._times, self._frames = tan, times, np.arange(len(times))

    @property
    def axis_correlation_matrix(self):
        return np.array([[True, True, False], [True, True, False], [False, False, True]])

    def pixel_to_world_values(self, x, y, t):
        x, y, t = np.broadcast_arrays(x, y, t)
        lon, lat = self._tan.pixel_to_world_values(x, y)
        time = np.interp(unbroadcast(t), self._frames, self._times, left=np.nan, right=np.nan)
        return np.asarray(lon) * 3600, np.asarray(lat) * 3600, np.broadcast_to(time, t.shape)

    def world_to_pixel_values(self, lon, lat, time):
        lon, lat, time = np.broadcast_arrays(lon, lat, time)
        x, y = self._tan.world_to_pixel_values(lon / 3600, lat / 3600)
        t = np.interp(unbroadcast(time), self._times, self._frames, left=np.nan, right=np.nan)
        return x, y, np.broadcast_to(t, time.shape)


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


def wcs_state(wcs):
    """
    A JSON record of ``wcs``, the low-level WCS of any dataset glue-solar makes, for a session: each wrapper with what
    it wraps, a gWCS in ASDF, its own format, and a FITS WCS as its header and lookup table.
    """
    from ndcube.wcs.wrappers import ResampledLowLevelWCS

    from gwcs import WCS as GWCS

    if isinstance(wcs, GWCS):
        import asdf

        buffer = io.BytesIO()
        asdf.AsdfFile({"wcs": wcs}).write_to(buffer)
        return {"type": "gwcs", "asdf": base64.b64encode(buffer.getvalue()).decode()}
    if isinstance(wcs, WCS):
        header = wcs.to_header_string(relax=WCSHDO_all | WCSHDO_P17)  # every keyword, every digit
        table = _lookup_table(wcs, fits.Header.fromstring(header)) if wcs.wcs.tab else b""  # an SST cube's
        return {"type": "fits", "header": header, "shape": wcs.pixel_shape, "table": base64.b64encode(table).decode()}
    if isinstance(wcs, GlueWCS):  # a north-up grid's
        return {"type": "GlueWCS", **wcs.__gluestate__(None)}
    if isinstance(wcs, RasterWCS):
        return {"type": "RasterWCS", "wcs": wcs_state(wcs._wcs), "scan": wcs._scan}
    if not isinstance(wcs, (SlicedLowLevelWCS, ResampledLowLevelWCS, Regridded, NorthUp, Broadcast)):
        raise GlueSerializeError(f"A session cannot save coordinates of type {type(wcs).__name__}")
    state = {"type": type(wcs).__name__, "wcs": wcs_state(wcs._wcs)}
    if isinstance(wcs, SlicedLowLevelWCS):
        state["slices"] = [[s.start, s.stop, s.step] if isinstance(s, slice) else int(s) for s in wcs._slices_array]
    elif isinstance(wcs, ResampledLowLevelWCS):
        state.update(factor=wcs._factor.tolist(), offset=wcs._offset.tolist())
    elif isinstance(wcs, Regridded):
        state["positions"] = wcs._positions.tolist()
    elif isinstance(wcs, NorthUp):
        state.update(tan=wcs_state(wcs._tan), times=np.asarray(wcs._times).tolist())
    return state


def wcs_from_state(state):
    """The low-level WCS of a `wcs_state` record."""
    from ndcube.wcs.wrappers import ResampledLowLevelWCS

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
    if kind == "GlueWCS":
        return GlueWCS.__setgluestate__(state, None)
    wcs = wcs_from_state(state["wcs"])
    if kind == "RasterWCS":
        return RasterWCS(wcs, state["scan"])
    if kind == "SlicedLowLevelWCS":
        return SlicedLowLevelWCS(wcs, [slice(*s) if isinstance(s, list) else s for s in state["slices"]])
    if kind == "ResampledLowLevelWCS":
        return ResampledLowLevelWCS(wcs, state["factor"], state["offset"])
    if kind == "Regridded":
        return Regridded(wcs, np.array(state["positions"]))
    if kind == "NorthUp":
        return NorthUp(wcs, wcs_from_state(state["tan"]), np.array(state["times"]))
    return Broadcast(wcs)
