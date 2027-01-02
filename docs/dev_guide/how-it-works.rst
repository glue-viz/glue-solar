.. _glue_solar_dev_docs_how_it_works:

============
How it works
============

glue-solar registers readers, viewer tools and data actions with glue, and adds the quicklook: a tab
of glue viewers kept on one point and one time.

The modules
-----------

In ``glue_solar``:

- ``__init__.py``: ``setup``, the order of the data actions, and the last session, kept as glue quits.
- ``coordinates.py``: the coordinates (WCS classes) of IRIS data and of datasets made here, their lock
  and their record in a session, and the functions that link datasets. DKIST's and SST's classes are
  beside their readers.
- ``describe.py``: what a dataset is: its role, observation, times, axes and place.
- ``linking.py``: the links between datasets, kept as datasets come and go.
- ``quicklook.py``: the quicklook: its ``Coordinator``, panels, Point window, toolbar and sessions.
- ``tools.py``: the tools and menus of the viewers' toolbars, and the keys (``KEYS``).
- ``paths.py``: the path tools, and the diagrams of the data along a path.
- ``lines.py``: the main lines, rest wavelengths and Doppler velocities.
- ``fitters.py``: the fit functions of a Profile viewer's Fit tab, and their Settings.
- ``regrid.py``: the data actions "regrid on time", "north up" and "rebin…".
- ``actions.py``: ``layer_action``, which registers a data action, and the glue window it acts in.
- ``glue_patches.py``: fixes for glue and its libraries.
- ``conftest.py`` and ``tests``: the tests' fixtures, and a file of tests for each topic.

In ``glue_solar/sources``:

- ``iris.py``: the IRIS readers and exporters, and the entries to browse, link, open a quicklook and
  "shift pointing…".
- ``browser.py``: the dialog of "Browse observations", which reads the files ticked in it.
- ``sst.py`` and ``dkist.py``: the readers of SST cubes and of DKIST datasets.
- ``maps.py`` and ``ndcube.py``: the readers of sunpy maps and of ``NDCube`` objects.
- ``dkist_actions.py``: the data actions "Mosaic…", "Frame quality…" and "Download these frames…".
- ``analysis.py``: what the analyses share, such as the worker thread that computes them.
- ``moments.py``, ``doppler.py`` and ``red_blue.py``: the maps of "line maps…", and
  "subtract mean spectrum".
- ``mg_features.py``, ``bursts.py``, ``line_ratio.py`` and ``calibration.py``: the other analyses.
- ``fit_maps.py``: "Fit every spectrum" on the Fit tab.

In ``glue_solar/sources/loaders``:

- ``scan.py``: groups the IRIS and SST files of a folder by observation, from their headers.
- ``iris.py``: IRIS files as glue datasets.
- ``lazy.py``: IRIS values kept as the file's 16-bit integers, and scaled where glue reads them.

When glue loads the plugin
--------------------------

1. glue imports ``glue_solar``, which refuses Qt 5, then imports every module above but the tests and
   ``fitters.py``, which imports ``astropy.modeling`` and waits for the first Profile viewer. Importing
   a module registers its readers, tools and data actions, and ``glue_patches.py`` installs its fixes.
2. glue calls ``setup``. It adds the colormaps and stretches, then the tools to the toolbars.
3. It sets the unit converter that gives velocities, and adds the keys.
4. It wraps three methods of glue's window: ``_create_menu``, for the "Browse observations" button and
   the side panels, and ``closeEvent`` and ``_on_session_changed``, for the last session.

A click on a quicklook panel
----------------------------

1. ``QuicklookImageViewer._edit_point`` makes the quicklook's point the subset that glue edits.
2. glue's Pixel tool, in ``_select_pixel``, runs glue's command ``ApplySubsetState``, which gives the
   point's group a ``PixelSubsetState`` at the pixel clicked. ``glue_patches.py`` wraps both.
3. glue tells ``Coordinator._subset_changed``, which calls the functions below.
4. ``_pin`` completes the point: the axes that the panel does not show come from its sliders, but the
   wavelength stays free. On a panel that shows wavelength, it moves the maps to the one clicked.
5. ``_link_points`` moves the points of other quicklooks to the same place, for linked cubes of one
   observation that are not IRIS data, while "Link points across cubes" is on.
6. ``_to_raster`` turns a click on a slit-jaw or context image into the raster's pixel there.
7. ``lead`` makes the dataset clicked the time master, unless it is such an image.
8. ``_update`` calls ``_sync``, which moves the other datasets in time, then ``_apply_point`` for each
   viewer. ``_set_slices`` moves the sliders, and glue draws each viewer whose sliders moved.

``_sync`` then calls what was given to ``add_listener``: the slit and crosshair, the status lines, the
lines on the panels and the Point window. For data of no observation, ``_update`` calls them.

What moves the time
-------------------

``Coordinator._sync`` moves each dataset of an observation, but a scanning raster, whose steps are
places, to its frame nearest the time master's time. Where none is within half its cadence the dataset
stays, and ``FrameTimeTool`` in ``tools.py`` grays its viewer. The master moves with:

- its slider, by hand or playing, which ``slices_changed`` in ``Coordinator.register`` hears;
- the slider of time of another dataset, which ``Coordinator.lead`` makes the master first;
- the keys D and F and "Go to UTC…", through ``Coordinator.move_master``; Space plays its slider;
- a click on a panel that shows time, such as a raster's map, whose steps each have one.

Words in the code
-----------------

- **role**: the kind of an IRIS or SST dataset: ``raster``, ``sji``, ``aia`` or ``sst``, else None.
- **window**: a wavelength range that an IRIS raster file holds, loaded as a dataset of its own.
- **stack**: the scans of several raster files as one dataset, with the scan as its first axis.
- **sit-and-stare**: a raster whose slit stays in place, so its steps are times.
- **observation key**: what the datasets of one observation share, from ``describe.observation_key``.
- **pair**: a DKIST spectrograph's dataset and its context imager's, observed together.
- **time master**: the dataset whose time the others of its observation, its **followers**, take: it
  **leads**. Moving a dataset's slider of time makes it lead, and so does a click on it, but for a slit-jaw or
  context image.
- **point**: the pixel selected, which every panel shows. Its **point group** is a glue subset group.
- **owners**: the viewers that each quicklook's point group drives, in ``Coordinator._owners``.
- **held axes**: the Stokes, repeat and measurement axes of DKIST data and other ``NDCube`` objects,
  which a point takes from the sliders.
- **cut**: the spectrum or curve through the point along one axis, a subset group kept by ``_Cut``.
- **recipe**: what a session saves of a quicklook, from which ``_reopen`` opens it again.
- **probe**: a ``needs_…`` function of ``glue_patches.py``, which tests whether glue needs a fix.
