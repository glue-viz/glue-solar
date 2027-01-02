.. _glue_solar_dev_docs_loader_customization:

=========================
How the IRIS readers work
=========================

``glue_solar/sources/iris.py`` registers the IRIS Level 2 data factory used by
"File → Open Data Set" and the "Browse observations…" menu action. Five modules do the work, the first
three in ``glue_solar/sources/loaders``:

1. ``scan.py`` reads primary headers to group standard IRIS filenames by observation.
   It does not load science arrays while browsing.
2. ``iris.py`` asks ``irispy.io.read_raster`` to decode raster files, a stack's in one call, and
   ``irispy.io.read_sji`` SJI and aligned AIA and Hinode/SOT files, then converts the
   returned cubes into :class:`glue.core.data.Data` objects. The int16 pixels it maps itself, as
   irispy opens a file again for each read of one. Both read a ``.fits.gz`` file from one inflated
   copy in the temporary folder, which is gone once the file is loaded.
3. ``lazy.py`` holds data stored as int16, as Level 2 files store it, without scaling it
   in memory. ``RawComponent``, a glue ``DaskComponent``, keeps the raw integers (a
   memory map, or an array for a ``.fits.gz`` file) and scales only what a view selects,
   astropy's way, with the fill codes as NaN; a read of the whole component goes through dask.
   ``LazyData`` answers glue's sampled statistics, such as color limits, from a count of the raw
   values, NaN left out as glue leaves it out.
   ``RawStack`` stacks scans along a new leading axis without copying them.
4. ``glue_solar/coordinates.py``: its ``RasterWCS`` puts irispy's gWCS of a raster window on glue's
   axes, one world axis for each pixel axis: wavelength, latitude and longitude, and for a stack the
   scan number, on which the longitude and latitude depend. irispy's gWCS finds a raster step from its
   time, which glue's links never give; here the step is the one whose slit passes nearest the place.
   irispy refuses to combine scans whose detector grids differ, so an analysis takes one wavelength
   axis for a stack.
5. ``glue_solar/sources/browser.py``: its ``QtIRISImporter``, laid out in ``browser.ui``, presents the
   observation and spectral-window selection dialog, which scans the folder and reads the selection on
   glue-qt's worker thread: the datasets are built there without a hub, and ``browse_iris`` adds them on
   the GUI thread.

``irispy`` remains responsible for instrument detection, FITS interpretation, metadata
normalization, units, and each input cube's WCS and exposure times. The Glue adapter keeps
those, and gives the int16 pixels it maps itself as irispy gives them: the IRIS fill values -200
and -199 as NaN, in aligned AIA cutouts too, while Hinode/SOT cubes keep every value, NaN where
missing. A dataset's ``meta`` is irispy's, its values per step or frame under irispy's names, such
as ``FUV start time``, ``slit x position`` or ``PZT x offset``; an image's center is ``xcenix`` and
``ycenix``, as in the file, and its exposure times are in ``Exposure time`` alone. Each dataset's
``<window> mask`` component (:ref:`glue_solar_users_guide_iris_saturation`) is ``uint8``, since Glue
would store a boolean component as ``int64``, and for int16 data a glue derived component of the
data (``lazy.fill_mask`` or ``lazy.iris_mask``).

Setting ``glue_solar.sources.loaders.iris.LAZY = False`` before loading reads data stored as int16
in memory too, as files of any other type load, for example to compare the two or for files on a
drive that may disconnect. Lazy loading raises the process's soft limit on open files
(``lazy.allow_open_files``), as every memory-mapped file stays open.
