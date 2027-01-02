"""
The links of datasets by their helioprojective coordinates and times (`link_hpc`), kept as datasets come and go and as a
session is restored (`keep_hpc_linked`).
"""

import warnings
from weakref import WeakSet

import numpy as np
from glue.config import session_patch
from glue.core.component_link import ComponentLink
from glue.core.data import Data
from glue.core.data_collection import DataCollection
from glue.core.hub import HubListener
from glue.core.link_helpers import LinkSame, LinkSameWithUnits
from glue.core.message import DataCollectionDeleteMessage
from qtpy.QtCore import QTimer

import astropy.units as u
from astropy.utils.exceptions import AstropyUserWarning
from astropy.wcs import WCS

from sunpy.coordinates import get_earth

from glue_solar import describe
from glue_solar.coordinates import HPC, GlueWCS, LockedWCS, ScanAt, SlitAt, SlitPlace, slit_lines
from glue_solar.sources.dkist import DKISTWCS, _frame_axis, _frame_times, _held_axes
from glue_solar.sources.sst import _LockedTabularWCS, _TabularWCS

__all__ = ["link_hpc"]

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
    linked = {frozenset((link.get_to_id(), *link.get_from_ids())) for link in data_collection.links}
    # read through irispy; an AIA cutout or SOT cube only beside a raster or slit-jaw image of its observation,
    # one of another being linked on request as other data are
    read = [data for data in data_collection if isinstance(data.coords, GlueWCS)]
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
                        same = isinstance(data.coords, GlueWCS) and isinstance(anchor.parent.coords, GlueWCS)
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
                    data.coords.__class__ = LockedWCS
                elif type(data.coords) is _TabularWCS:
                    data.coords.__class__ = _LockedTabularWCS
    # a stack's scans and an SST cube's times reach only data whose longitude and latitude are linked
    datasets = [data for data in data_collection if data in placed and isinstance(data.coords, GlueWCS)]
    scans = {data: cid for data in datasets for cid in data.world_component_ids if cid.label == "Scan"}
    # shortcut: a link per stack and other dataset, not a star: 104 for 8 stacks and 13 slit-jaw images add 0.03 s to
    # glue's link rediscovery at each change; fewer if that grows
    for stack, scan in scans.items():
        if not describe.timed(stack):  # a stack's maps, such as its line moments, whose pixels are linked to its own
            continue
        times = describe.times(stack, stack.shape[1] // 2)
        # each scan pixel's Scan: its index (RasterWCS), but its source scan once regridded on time (Regridded)
        values = stack[scan, (slice(None),) + (0,) * (stack.ndim - 1)]
        for data in datasets:
            frame = data.pixel_component_ids[0]
            if data in scans or frozenset((scan, frame)) in linked or not describe.timed(data):
                continue
            when = describe.times(data, 0)
            # none for a frame with no time
            nearby = np.where(np.isnat(when), np.nan, values[describe.nearest(when, times)[0]])
            links.append(ComponentLink([frame], scan, using=ScanAt(nearby)))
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
                links.append(ComponentLink([other.pixel_component_ids[0]], seconds, using=ScanAt(when)))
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
                links.append(ComponentLink([frame], seconds, using=ScanAt((when - start) / np.timedelta64(1, "s"))))
            kinds = list(data.coords.world_axis_physical_types)
            if "time" not in kinds:  # a raster's
                continue
            # the time of each scan on a slit-jaw image's time axis, in its unit from its first frame's
            time = data.world_component_ids[data.ndim - 1 - kinds.index("time")]
            if frozenset((time, scan)) not in linked:
                first = data[time, (0,) * data.ndim] * u.Unit(data.coords.world_axis_units[kinds.index("time")])
                values = (first + (scans - when[0]) / np.timedelta64(1, "s") * u.s).to_value(first.unit)
                links.append(ComponentLink([scan], time, using=ScanAt(values)))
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
        # the raster's (`SlitAt`): a scanning raster's at the first IRIS dataset's, a sit-and-stare's at each's frames
        # too (below); and at its pixels the longitude or latitude glue gives none of its axes (`SlitPlace`)
        hpc = [first for kind in HPC for first in anchors.get(kind, ()) if one_observer(dataset, first.parent)]
        raster = None
        if len(axes) == 1 and datasets and len(hpc) == 2 and wcs.world_n_dim > wcs.pixel_n_dim:
            raster = slit_lines(dataset, axes[0])
        # a scanning raster with repeats or measurements, its time along both, by a slit table per repeat or measurement
        # at each IRIS frame's nearest in time (below), where glue placed a point by its time alone
        step, held = _frame_axis(dataset), sorted(set(axes) & _held_axes(dataset))
        repeated = None
        if len(axes) == 2 and datasets and len(held) == 1 and given[axes.index(step)] in HPC:
            repeated = slit_lines(dataset, step, {held[0]: np.arange(dataset.shape[held[0]])[:, None]})
        if raster is not None:
            slit, starts, pixels = dataset.pixel_component_ids[raster[0]], *raster[1:]
            if not timed:
                for to, along in ((frames, False), (slit, True)):
                    if frozenset((to, *hpc)) not in linked:
                        links.append(ComponentLink(hpc, to, using=SlitAt(starts, pixels, along)))
            shown = {wcs.world_axis_physical_types[wcs.world_n_dim - 1 - a] for a in range(dataset.ndim)}
            for k, (kind, to) in enumerate(zip(HPC, hpc)):
                if kind not in shown and frozenset((to, frames, slit)) not in linked:
                    links.append(ComponentLink([frames, slit], to, using=SlitPlace(starts, pixels, k)))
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
                    links.append(ComponentLink([frame], stamp, using=ScanAt(values)))
            kinds = list(data.coords.world_axis_physical_types)
            if raster is not None and timed and set(HPC) <= set(kinds):
                lonlat = [data.world_component_ids[data.ndim - 1 - kinds.index(kind)] for kind in HPC]
                steps = np.where(np.isnat(when), np.nan, describe.nearest(when, times)[0])
                if frozenset((frames, frame)) not in linked:
                    links.append(ComponentLink([frame], frames, using=ScanAt(steps)))
                if frozenset((slit, *lonlat, frame)) not in linked:
                    links.append(ComponentLink([*lonlat, frame], slit, using=SlitAt(starts, pixels, True, steps)))
            if repeated is not None and set(HPC) <= set(kinds):
                lonlat = [data.world_component_ids[data.ndim - 1 - kinds.index(kind)] for kind in HPC]
                # the repeat or measurement of the frame nearest in time
                repeats = np.where(np.isnat(when), np.nan, np.unravel_index(nearby, times.shape)[axes.index(held[0])])
                ids = dataset.pixel_component_ids
                if frozenset((ids[held[0]], frame)) not in linked:
                    links.append(ComponentLink([frame], ids[held[0]], using=ScanAt(repeats)))
                for to, along in ((ids[step], False), (ids[repeated[0]], True)):
                    if frozenset((to, *lonlat, frame)) not in linked:
                        using = SlitAt(*repeated[1:], along, repeats=repeats)
                        links.append(ComponentLink([*lonlat, frame], to, using=using))
            if "time" not in kinds:  # a raster's
                continue
            time = data.world_component_ids[data.ndim - 1 - kinds.index("time")]
            if frozenset((time, *time_ids)) not in linked:
                values = data[time, (slice(None),) + (0,) * (data.ndim - 1)][describe.nearest(times, when)[0]]
                links.append(ComponentLink(time_ids, time, using=ScanAt(values)))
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
    anchors, others = {}, {}
    for data in data_collection if removed is None else (removed, *data_collection):
        physical_types = getattr(data.coords, "world_axis_physical_types", None) or ()
        for physical_type, cid in zip(physical_types[::-1], data.world_component_ids):
            if physical_type and physical_type.startswith("custom:pos.helioprojective."):
                if isinstance(data.coords, GlueWCS) and describe.role(data) != "aia":
                    anchors.setdefault(physical_type, cid)  # as `link_hpc` picks them
                else:
                    others[cid] = data
    anchors, linked = set(anchors.values()), set()
    for link in data_collection.links:
        ends = {link.get_to_id(), *link.get_from_ids()}
        found = {others[cid] for cid in ends & others.keys()}
        # two datasets', not one's own coordinate link of its longitude and latitude
        if (
            ends & anchors
            or len(found) > 1
            and not any(one_observer(a.parent, data) for a in anchors for data in found)
        ):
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
    # and data made from them (`GlueWCS.follows`), such as a rebinned AIA cutout, linked as its source is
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
                data.coords.__class__ = LockedWCS
        return collection


@session_patch()
def _keep_restored_links(session):
    """Restore a session's data collection as `_LinkedCollection`, through glue's own loader."""
    for record in session.values():
        if isinstance(record, dict) and record.get("_type") == f"{DataCollection.__module__}.DataCollection":
            record["_type"] = f"{__name__}.{_LinkedCollection.__name__}"
