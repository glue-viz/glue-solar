"""
A reader for `sunpy.map.Map`.
"""
import sys
from abc import ABC

import matplotlib
from glue.config import colormaps, data_factory, qglue_parser
from glue.core.component import Component
from glue.core.data import Data
from glue.core.data_factories import is_fits
from glue.core.state import _load_style, _save_style
from glue.core.visual import VisualAttributes

from sunpy.visualization.colormaps import cmlist

__all__ = ["read_sunpy_map", "_parse_sunpy_map"]


class _GenericMap(ABC):
    """
    `sunpy.map.GenericMap` for glue's ``isinstance`` check, without importing sunpy.map at glue's launch: a map
    exists only once something has imported it.
    """

    @classmethod
    def __subclasshook__(cls, subclass):
        mapbase = sys.modules.get("sunpy.map.mapbase")
        return True if mapbase and issubclass(subclass, mapbase.GenericMap) else NotImplemented


def _add_colormap(name):
    """List sunpy's colormap of key ``name`` in glue's colormap menus, under its own name, which glue saves."""
    ctable = cmlist[name]
    if all(ctable is not cmap for _, cmap in colormaps.members):
        colormaps.add(ctable.name, ctable)
    if ctable.name not in matplotlib.colormaps:
        # glue restores a session's colormap from matplotlib's, where sunpy lists most under their key only
        matplotlib.colormaps.register(ctable, name=ctable.name)


# until glue #2597
class _Style(VisualAttributes):
    """
    glue's style of a dataset, which a session saves with its preferred colormap: glue-core writes that colormap
    as it is, which fails the save, and restores a style without one.
    """

    def __gluestate__(self, context):
        return {**_save_style(self, context), "preferred_cmap": context.id(self.preferred_cmap)}

    @classmethod
    def __setgluestate__(cls, rec, context):
        style = cls()
        style.set(_load_style(rec, context))
        style.preferred_cmap = context.object(rec["preferred_cmap"])  # glue's saver of a colormap, by its name
        return style


def _parse_sunpy_map(data, label):
    """
    Parse sunpy map so that it can be loaded by ``glue``.
    """
    scan_map = data
    label = label + "-" + scan_map.name
    try:
        unit = scan_map.unit
    except AttributeError:  # sunpy's error at a BUNIT that is a number
        unit = None
    result = Data(label=label)
    result.coords = scan_map.wcs  # preferred way, preserves more info in some cases
    result.add_component(Component(scan_map.data, units=str(unit or "")), scan_map.name)
    # FITS-case keys: a session restores sunpy's MetaDict as a dict of its lowercase keys, where Measure's DSUN_OBS and
    # the INSTRUME of `describe.role` were missed (#370)
    result.meta = {key.upper(): value for key, value in scan_map.meta.items()}
    result.style = _Style(color="#FDB813", preferred_cmap=scan_map.cmap)

    return result


@qglue_parser(_GenericMap)
def _qglue_sunpy_map(data, label):
    """The datasets of a sunpy map given to ``qglue``: a list, as glue adds each item of what a parser returns."""
    return [_parse_sunpy_map(data, label)]


@data_factory("sunpy Map", is_fits)
def read_sunpy_map(sunpy_map_file):
    """
    For ``glue`` to read in parsed sunpy map, or one for each image HDU of a file that holds several.
    """
    import sunpy.map

    maps = sunpy.map.Map(sunpy_map_file)
    if isinstance(maps, list):
        return [_parse_sunpy_map(each, "sunpy-map") for each in maps]
    return _parse_sunpy_map(maps, "sunpy-map")
