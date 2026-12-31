"""
A reader for `ndcube.NDCube`, such as a Hinode/EIS raster read with eispac or a Solar Orbiter/SPICE one with sunraster.
"""

import sys
from abc import ABC

import numpy as np
from glue.config import data_translator
from glue.core.component import Component
from glue.core.data import Data

from astropy.wcs import WCS

from glue_solar.sources.dkist import DKISTWCS, glue_order

__all__ = ["NDCubeTranslator"]


class _NDCube(ABC):
    """`ndcube.NDCube` for glue's ``isinstance`` check, without importing it at glue's launch, as `maps._GenericMap`."""

    @classmethod
    def __subclasshook__(cls, subclass):
        ndcube = sys.modules.get("ndcube.ndcube")
        return True if ndcube and issubclass(subclass, ndcube.NDCube) else NotImplemented


# glue's `parse_data` asks its translators before its parsers; a subclass's own goes first, as glue-astronomy's of
# specutils' Spectrum
@data_translator(_NDCube, priority=-1)
class NDCubeTranslator:
    """
    Gives glue any `ndcube.NDCube`, by ``data_collection["label"] = cube`` in its terminal.
    """

    def to_data(self, cube):
        """
        ``cube``'s values, NaN where masked, in its unit and with its coordinates, as a `~glue.core.data.Data`; dask's
        values stay lazy.
        """
        values = cube.data if cube.mask is None else np.where(cube.mask, np.nan, cube.data)
        coords = cube.wcs.low_level_wcs
        # glue takes world axis i as pixel axis i's, and a session keeps a header without its tables and distortions
        plain = isinstance(coords, WCS) and np.diagonal(coords.axis_correlation_matrix).all()
        if plain and not coords.wcs.tab and not coords.has_distortion:
            coords = coords.deepcopy()  # as `link_hpc` changes its class
        else:  # a gWCS, or a sliced cube's, which can have more world than pixel axes
            names = [name or f"pixel {p}" for p, name in enumerate(coords.pixel_axis_names)]
            order = glue_order(coords, values.shape[::-1], names)
            if values.ndim == 1:  # along the slit, say: glue takes one world axis on a lone pixel axis
                order = order[-1:]
            coords = DKISTWCS(coords, order, names)
        data = Data(coords=coords)
        data.add_component(Component.autotyped(values, units=str(cube.unit or "")), "data")
        return data
