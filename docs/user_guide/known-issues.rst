.. _glue_solar_users_guide_known_issues:

============
Known issues
============

To report an issue, choose "glue-solar user guide and issues" in the "Plugins" menu, which opens
glue-solar's `issues <https://github.com/glue-viz/glue-solar/issues>`__.

Installing
----------

- **PyQt5 installed beside PyQt6:** glue opens without glue-solar's menu entries. Set
  ``QT_API=pyqt6`` before starting glue.
- **The O IV density preset:** keep ``em`` and ``ip`` out of the path of ``~/.fiasco``, as in a
  folder named emily or Temp, or the CHIANTI database is built without its ions. If glue quits while
  the database is built, delete the unfinished ``chianti_dbase.h5`` before the next use.

Loading
-------

- **Files in use:** don't overwrite, move or unplug a file while its data are loaded. They are read
  from it as they are viewed, and glue can crash.
- **Mosaics of many tiles:** linking the tiles of a large mosaic, such as DL-NIRSP's, takes a while,
  and so does each draw of them all in one Image viewer. Show only the tiles you need in a viewer.
- **DKIST coordinates** are those of the dataset's ASDF file, less exact than its FITS headers'. Its
  wavelengths are linear, up to 0.09 Å (Cryo-NIRSP) and 0.02 Å (ViSP) off the headers'
  grating solution, or 2.6 and 0.7 km / s. On a Cryo-NIRSP raster of several measurements a step,
  the position drifts by up to 1.3″ from a step's first measurement, at the headers' place, to its last.

Viewers
-------

- **ViSP maps:** a pan or zoom of one in an Image viewer is slow. It is faster without axes, as the
  quicklook's map opens: choose "Hide axes" in the View menu.
- **Time axes:** exposures, scans and frames show evenly spaced, whatever their cadence. Use
  :ref:`"IRIS: regrid on time" <glue_solar_users_guide_iris_regrid>`.
- **Regions from other viewers:** draw regions on a quicklook's panels. One drawn on a raster in
  another Image viewer is slow to show on a slit-jaw image.
- **Linked images** in one Image viewer, such as a sunpy map on a slit-jaw image or a mosaic's tiles,
  are drawn coarser than the screen, at 72 samples an inch, to stay quick. Hide the others in the
  layer list to see the viewer's own image sharp.
- **Navigate and Collapse:** keep the Profile viewer's "x unit" at ``Angstrom``, the data's own.
- **Collapse:** drag over two samples or more, as the last is left out. The collapsed map lasts until
  a slider moves; for a band that follows the slider, use "Wavelength band…".

Saving
------

- **"Per-frame limits":** turn them off before saving a session. A session saved with them on in any
  Image viewer but a quicklook's panels does not open ("'NoneType' object has no attribute
  'add_callback'").
- **Units:** a session opened again has lost the units of ``DN / s``, radiance and values minus their
  mean spectrum, as glue does not save those of derived attributes. The values are unchanged.
- **"Glue Session including data"** fails on IRIS data read from their files as they are viewed, on
  SST cubes and on DKIST datasets: save with relative paths to data.
- **Data regridded on time** from data read as they are viewed do not save ("Don't know how to
  serialize dask.array"): remove them before saving, and regrid again after opening.
- **glue's "Comma-separated table"** writes times as nanoseconds since 1970: export 1-D data with
  "ECSV (with Time)".
