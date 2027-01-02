"""
The coordinates of glue-solar's datasets: the array axes their helioprojective longitude and latitude vary along
(`HPC`, `axes_of`), and where a raster's slit lies on the Sun (`slit_lines`, `SlitAt`, `SlitPlace`) and a frame's scan or
time (`ScanAt`), as functions of glue's links, which a session saves.
It imports no other module of glue-solar, as every one imports it.
"""

import inspect

import numpy as np

import astropy.units as u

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
