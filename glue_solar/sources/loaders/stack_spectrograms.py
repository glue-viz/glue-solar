"""The coordinates of an IRIS raster scan, or of a stack of them, on irispy's gWCS of its window."""

from functools import cached_property

import numpy as np

import astropy.units as u
from astropy.wcs.wcsapi.wrappers import BaseWCSWrapper

# IRIS Level 2 missing-data codes, as in iris_raster_browser (missing=[-200, -199])
MISSING_VALUES = (-200, -199)


def _same_shape(values):
    """``values`` broadcast together, without copying: each is computed from only the pixel axes it varies along."""
    shape = np.broadcast_shapes(*map(np.shape, values))
    return tuple(value if np.shape(value) == shape else np.broadcast_to(value, shape) for value in values)


class _RasterWCS(BaseWCSWrapper):
    """
    ``wcs``, irispy's gWCS of a raster window, as glue takes it, a world axis per pixel axis: the wavelength, latitude
    and longitude of its ``scan``, or, with None, of every scan of a stack, with a last pixel and world axis ``Scan`` of
    scan numbers.

    irispy's takes the raster step from the time, which glue's links never give and its data have as a component. This
    one takes it from the place, as a click on a slit-jaw image does (`~glue_solar.sources.dkist._SlitAt`): the step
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
        # not irispy's own name of the last, "raster": irispy slices a cube with a step and a raster axis as its gWCS
        return (*self._wcs.pixel_axis_names[:3], "scan")[: self.pixel_n_dim]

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
        The `_SlitAt` giving the raster step at a longitude and latitude (arcsec) in a scan, and the longitude and latitude
        of the first pixel, and of one pixel along the slit, by scan and step.
        """
        from glue_solar.sources.dkist import _SlitAt  # which imports this module

        scans, steps, rows, _ = self._wcs.array_shape
        scan, step = np.indices((scans, steps), dtype=float)
        first, last = (
            np.stack(self._wcs.pixel_to_world_values(0, row, step, scan)[1:3], axis=-1) for row in (0, rows - 1)
        )
        pixels = (last - first) / (rows - 1)
        return _SlitAt(first, pixels, False, repeats=np.arange(scans)), first, pixels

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
