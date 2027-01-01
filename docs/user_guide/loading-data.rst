.. _glue_solar_users_guide_loading_data:

============
Loading data
============

.. _glue_solar_users_guide_loading_iris_level_2_raster_and_sji_files:

Browsing observations
---------------------

.. image:: images/loading-iris-data-2.png
   :width: 800
   :alt: The observation browser listing the IRIS observations found in a folder

1. Press "Browse observations", the first button of glue's toolbar, also in the "Plugins" menu.
2. Pick a folder in the dialog that opens: a ``level2/yyyy/mm/dd/<obs>/`` tree, a download folder or
   a pooch cache. The browser lists each observation in it and its subfolders, one row per OBSID and
   start time, with its description, pointing (``XCEN``, ``YCEN``), roll (``SAT_ROT``) and number of
   files. For another folder, type it in "Folder" and press Return, or pick it with "Change…".
3. Expand an observation and tick what to load, or tick the observation for all of it:

   - a raster window, such as ``Mg II k 2796 — 8 raster file(s)``, with every scan, and
     ``no scan 2`` after it where that file is missing between its first and last;
   - a slit-jaw channel, such as ``SJI_1400`` or ``SJI_2796 (deconvolved)``;
   - an aligned AIA cutout, such as ``AIA 1700``, or Hinode/SOT cube, such as ``SOT G band 4305``
     or ``SOT 6302A B_LOS`` (`ITN 32 <https://iris.lmsal.com/itn32/>`__);
   - an SST cube (see `SST CRISP and CHROMIS cubes`_);
   - ``Extract <archive> …``, for a download still packed, such as ``*_raster.tar.gz`` or
     ``*_SDO.tar.gz``: it is unpacked next to the archive, and the list then shows what it held.

4. Press "Load selected", or Return. With nothing ticked, it loads the row you clicked. A double-click
   on an entry loads it alone.

With "Open quicklook" ticked, each observation opens in a quicklook (see :ref:`Quicklook
<glue_solar_users_guide_iris_quicklook>`). Its map, spectrogram and wavelength panel show the window
in "Main window", Mg II k 2796 unless changed. That box shows once two or more windows are ticked.
Unticked, the first slit-jaw image or AIA cutout opens in an Image viewer.

"Stop" ends a search or a load with what has been read in full; :kbd:`Esc` drops it. The files of a
stack are read together, the longest part of its load, which "Stop" waits for with the bar near its
end: about 15 s for 1,200 files. If an entry
fails to load, or an archive to unpack, a message under the progress bar names the file and the
error, and the browser stays open. After a search the message names the Level 2 files it cannot read,
such as one an interrupted download left empty: download them again.

To narrow the list:

- **Filter** shows the observations whose row or entries hold the text, in any case: ``mg ii``,
  ``2013-09-02`` or an OBSID. "Load selected" loads every tick, shown or not.
- **Start** and **End** take UTC times, such as ``2013-09-02T16:00``, ``2013-09-02`` or ``2013-09``:
  press Return to list the observations running between them. An "End" without seconds runs to the
  end of the minute, hour, day, month or year it names.
- **Recent** lists the last 10 searches, and **Saved** the folders saved with "Add current folder…".

.. image:: images/choosing-iris-level-2-data-cubes-and-stacking-raster-cubes.png
   :width: 800
   :alt: Two raster windows of a multi-scan observation ticked, with "Stack sequential raster scans"

**Stacking scans.** With "Stack sequential raster scans" ticked, as it is at first, each window's
scans load as one cube, indexed by scan, raster step, slit pixel and wavelength, without resampling.
The scan slider picks a scan, and each scan keeps its own coordinates and times. Scans that differ in
shape or wavelengths, or that hold the same exposure, are not stacked: the browser says so and loads
nothing. Untick the box to load each scan as a dataset of its own, which takes glue long to link for
many scans.

What a dataset holds
--------------------

Each dataset is labeled by its window or channel and its observation's start, to the minute:
``Si IV 1403 2013-09-02 16:39`` or ``SJI 1400 2013-09-02 16:39``. A raster window of an observation
of several rasters adds its scan, as ``Si IV 1403 2013-09-02 18:29 scan 0``, and a stack adds
``stack``, as ``Mg II k 2796 2025-03-28 22:56 stack``. A Hinode/SOT filtergram cube adds its first
frame's time, as ``SOT Ca II H line 2015-03-11 15:19 from 16:02``, and a spectropolarimeter map the time
in its file's name, as ``scan 18:50:06``, since an observation can have several of a band.
Data made from one are labeled after it, such as ``… stack moments 2796.35``.

Each raster window, stack, slit-jaw image and AIA cutout has these attributes, ``<window>`` being
its window or channel, such as ``Si IV 1403``:

- ``<window>``, the data, in DN, with fill values as NaN;
- ``Time``, the UTC time of each raster step, exposure or frame;
- ``Exposure time``, in s;
- ``<window> DN / s``, the data over the exposure time;
- ``<window> mask``, 1 where the data are missing or, in a raster window or slit-jaw image,
  saturated (see `Missing and saturated samples`_).

SOT cubes are in the unit of their ``BUNIT``, such as DN or G. In a quicklook, AIA cutouts and SOT
cubes join the Panels list unticked (see :ref:`Quicklook <glue_solar_users_guide_iris_quicklook>`).
Each dataset opens in sunpy's colormap of its channel, and an Image viewer's colormap menu lists
every sunpy colormap.

A raster with a negative step (``STEPS_AV`` below -0.01) loads with its step axis reversed, so
``Time`` runs backwards along it.

Data are read from their files as they are viewed: leave a loaded file in place (see :ref:`Known
issues <glue_solar_users_guide_known_issues>`).

Opening files
-------------

"File → Open Data Set" or "Import Data" opens single files, as does ``glue file.fits`` from a
terminal. With the file type "Auto":

- an IRIS slit-jaw image, aligned AIA cutout or SOT cube loads as one cube;
- an IRIS raster file loads a dataset per window, labeled with its raster number (``… scan 3``) if
  its observation has several;
- an IRIS full-disk mosaic (``IRISMosaic_20150222_MgIIk.fits``) loads as one cube, whose pixels are 6
  times wider than high: choose View → "Physical aspect" in its viewer, then press Home, for a round
  disk. To compare it with an AIA map, link them (see `Linking`_), then drag the map onto the
  mosaic's viewer;
- an SST CRISP or CHROMIS cube loads as one cube;
- a DKIST dataset's ASDF file loads as one dataset, a VBI or DL-NIRSP mosaic as one per tile.

An IRIS file of any other level, such as Level 1.5, loads with glue's "FITS file" reader. For AIA,
HMI and other solar images, pick the file type "sunpy Map": a file of several images loads as a map
each. Files loaded one by one cannot be stacked: use the browser for observations of many scans.

.. _glue_solar_users_guide_loading_sst_cubes:

SST CRISP and CHROMIS cubes
---------------------------

Open an SST archive cube, a SOLARNET FITS file from SSTRED (``nb_8542_…_im.fits``), with "File →
Open Data Set". Or point the observation browser at your cubes: those of one folder, instrument
and start time list as one observation, the instrument as its OBSID.

- The axes are scan, Stokes, tuning, y and x, without Stokes for a cube of intensities such as
  CHROMIS's.
- Each scan has its own pointing, which moves in a mosaic. The wavelengths are the nominal ones, in
  nm, and ``Time`` gives each tuning of each scan.
- ``Cavity error`` is the shift of each pixel's wavelength from the nominal one, in nm: add the
  arithmetic attribute ``{Wavelength} + {Cavity error}`` for the corrected wavelength.
- A Profile viewer's "Main lines" mark the ground-based lines (see `DKIST datasets`_) in air, as
  the cube's wavelengths are, such as Fe I 630.25 nm. "Lines in this range…" lists them, and they
  give the cube's :ref:`rest wavelength <glue_solar_users_guide_iris_rest_wavelength>`.

The cube's quicklook is described under :ref:`Other spectral cubes
<glue_solar_users_guide_sst_quicklook>`. For a spectrum in a Profile viewer, draw a region on the
cube: a cube's own profile reads the whole file, so glue-solar adds the cube hidden. The region's
spectrum takes every scan, and I, Q, U and V together: on a cube with Stokes parameters its mean is
about a quarter of the intensity.

The IRIS–SST Level 3 files made for CRISPEX (``iris_l3_…_im.fits``) open with glue's "FITS file"
reader, without these coordinates.

.. _glue_solar_users_guide_loading_dkist_datasets:

DKIST datasets
--------------

Open a DKIST Level 1 dataset's ASDF file (``…_metadata.asdf``) with "File → Open Data Set". It loads
as one dataset, labeled by instrument and dataset ID, such as ``VISP BKPLX``, and a VBI or DL-NIRSP
mosaic as one dataset per tile, such as ``VBI YCDRFH (1, 1)``. The values stay in the FITS files
next to the ASDF file: a view reads only the parts of the files it shows.

- Each axis shows one world coordinate: a slit raster's step axis its longitude, or its time if the
  pointing moves less than a pixel along the slit (sit-and-stare). Longitudes are from -180° to
  180°.
- A frame whose FITS file is missing, not downloaded or moved away since, reads as NaN and draws
  blank, with "file missing" beside its time under the image, or how many of a map's files are, which
  counts those moved away since only once the map's first file is gone too. glue's Error Console says
  how many files are there as the dataset opens. A file that is part-written, as during a transfer, or
  corrupt reads as NaN too until it is whole, and the Error Console names it.
- A file that arrives once the dataset is open, as by a transfer started earlier, is read the next
  time its frame is drawn. It counts for the color limits the next time they are taken, as in a new
  viewer or at another choice of the layer's limits, and "Download these frames…" leaves it out.
- Color limits come from a sample of whole frames, the same for all the tiles of a mosaic. NaN
  pixels are transparent, as IRIS data's, so a mosaic's tiles in one Image viewer don't hide each
  other.
- Each frame's time and exposure, from its FITS headers (``DATE-AVG`` and ``XPOSURE``), show in the
  "Frame time" line, the cursor readout and the quicklook's Point window. Over a mosaic the cursor
  readout gives those of the tile under the mouse, which can be taken half a minute from the others.
- A point on a dataset of Stokes parameters, repeats or Cryo-NIRSP measurements is taken at
  the Image viewer's Stokes parameter, repeat and measurement, and moves with their sliders. Its
  Profile runs along the wavelength, raster step or time alone.
- "Quicklook…" opens a ViSP or Cryo-NIRSP spectrograph dataset as any spectral cube: its map,
  virtual slit and spectra. The map is drawn as IRIS's, the steps across and the slit up, and
  the virtual slit is wavelength against the slit. A raster's repeats, or Cryo-NIRSP's measurements
  at each step, have a slider, as Stokes does. Only a raster whose coordinates give every repeat
  the same pointing also shows its wavelength against time and light curve: a drift between
  repeats, however small, leaves out both. Of a full-Stokes dataset, Q, U and V show scaled
  with their noise level, as an SST cube's, at the quieter end of the wavelengths.
- :kbd:`D`, :kbd:`F`, :kbd:`Space` and the Time menu step and play a raster's repeats, or
  Cryo-NIRSP's measurements, whichever of its panels you press them in; on a raster without repeats
  the virtual slit, along the raster's steps. The point ties the panels together. After "Clear
  point", until a click on an image places it again, each panel moves alone, and one without that
  slider, such as a spectrum, moves nothing. Change the Stokes parameter with its slider. With the
  context imager loaded, they move the dataset that leads the time: the raster along its steps, or
  the imager. Change the repeat with its slider then.
- A Profile viewer's "Main lines" mark the lines ground-based telescopes observe, such as Ca II
  854.2 nm, Fe XIII 1074.7 nm and He I 1083.0 nm, at NIST's wavelengths. They are in air or vacuum
  as the dataset's ``WAVEREF`` says, DKIST's being in air. "Lines in this range…" lists them, and
  they give the dataset's :ref:`rest wavelength <glue_solar_users_guide_iris_rest_wavelength>`.
- With the context imager observed with it loaded (VBI with ViSP, Cryo-NIRSP's own), a raster's
  quicklook shows it as an IRIS slit-jaw image: the slit and the point drawn on it, a click moving
  the point, its frame following the raster's step in time.
- glue's "Link Suggestions" offers to link DKIST datasets as they load, by their coordinates, time
  included. Press "Apply", and a point on one reaches the others, and one draws over another. A
  point or frame outside another dataset's times reaches nothing there, so a mosaic's tiles that
  start later draw blank at the first frame.
- Once linked, a region on a raster's map selects, on its context imager, a band across the frames
  taken at the region's steps, not only the region's place.
- "Link helioprojective coordinates" links them to IRIS data by position and nearest time. A point
  more than half a step past a scanning raster's first or last step doesn't reach it. It leaves the
  times of two DKIST datasets unlinked, so a point on one reaches the other only after "Apply".
- "Mosaic…", in a mosaic tile's right-click menu, adds the tiles stitched into one image, north up,
  at the sliders of the first Image viewer of a tile, and opens it. A session saves its values,
  which makes it large.
- "DKIST footprints…", in the View menu of an Image viewer of a helioprojective image, draws the
  outline of each loaded DKIST dataset ticked and a raster's slit at the image's time, from the
  ASDF file alone.
- "Frame quality…", in a dataset's right-click menu, adds ``<label> frame quality``, each frame's
  seeing, AO lock, exposure, light level and elevation from the ASDF file's headers, and opens it
  in a Profile viewer that marks the frame an Image viewer of the dataset shows.
- "Download these frames…", in a dataset's right-click menu, fetches by Globus its missing FITS
  files at the Stokes parameter and repeat of its first Image viewer, over the steps or frames
  typed. It needs Globus Connect Personal running and a Globus login.
- A session keeps the datasets, their viewers and links, and reads their coordinates again from the
  ASDF files (see :ref:`Sessions <glue_solar_users_guide_saving_sessions>`).

.. _glue_solar_users_guide_loading_ndcubes:

NDCubes, such as Hinode/EIS and SPICE rasters
---------------------------------------------

Any ``ndcube.NDCube`` goes into glue from its terminal (see :ref:`Scripting
<glue_solar_users_guide_scripting_iris_data>`), under the label in the brackets: a Hinode/EIS raster
read with eispac, or a Solar Orbiter/SPICE one with sunraster, whose reader gives a file's cubes by the
names of their spectral windows. glue-solar installs neither package::

    import eispac
    from sunraster.instr.spice import read_spice_l2_fits

    data_collection["Fe XII 195.12"] = eispac.read_cube("eis_20190404_131513.data.h5", 195.119)
    windows = read_spice_l2_fits("solo_L2_spice-n-ras-db_20200602T081733_V01_12583760-000.fits")
    data_collection["SPICE"] = windows["WINDOW0_70.51"]  # one of list(windows)

In a script, import ``glue_solar`` before you call ``qglue`` with a cube, or glue refuses it.

A cube keeps its unit and coordinates, and so does a slice of one. Its masked samples are NaN, and dask's
values are computed as they are viewed. Its uncertainty, metadata and extra coordinates are left
out. A cube of one wavelength axis and two axes of position has a "Quicklook…" (see :ref:`Other
spectral cubes <glue_solar_users_guide_sst_quicklook>`), and "Link helioprojective coordinates"
links it by position to data seen from the same place, which for SPICE is Solar Orbiter's (see
`Linking`_): a region drawn on a map reaches the cube, and one drawn on the cube reaches the map
unless the cube's steps have their own time, as a SPICE raster's do. One drawn on irispy's cube of an
IRIS raster still reaches the loaded slit-jaw images and rasters. A DKIST dataset is an NDCube too: open
its ASDF file instead (see `DKIST datasets`_), as only then does it follow the time and stay in a
session. Six things are missing:

- **Line labels:** "Main lines" and "Lines in this range…" know no line at EUV wavelengths. For
  velocities, give the cube its :ref:`rest wavelength <glue_solar_users_guide_iris_rest_wavelength>`.
- **Maps of a line:** "Line maps…" and "Fit every spectrum" take IRIS rasters alone. The Fit tab of the
  spectrum panel fits the spectrum at the point.
- **EIS's wavelength at each pixel:** eispac gives a cube's coordinates one wavelength scale, and keeps
  the wavelengths corrected for the slit's tilt and the orbit's drift in ``cube.wavelength``, which is
  left out. Velocities are off by the difference, up to 12 km/s in eispac's own test raster.
- **Time sync:** its panels follow no other dataset in time, nor others its. A slice along time and the
  slit shows longitude and latitude, not time, where the pointing drifts by a pixel or more; one along time
  and wavelength shows longitude, not time, where it drifts at all. Along the scans of irispy's cube both
  show time.
- **Sessions:** glue saves only a whole cube with FITS coordinates and values in memory. A session
  with a slice, a cube on a gWCS, one with a distortion or a table of coordinates, or dask's values fails
  to save, and is not kept as glue quits.
- **Wavelengths in air:** a cube whose header gives them so (``AWAV``) has no "Quicklook…".

.. _glue_solar_users_guide_loading_aia_and_hmi_files:

AIA and HMI maps
----------------

1. Choose "File → Open Data Set", select the files, and pick "sunpy Map" as the file type. For AIA
   cutouts aligned to IRIS (``aia_l2_*.fits``), leave "Auto".
2. Press "Apply" in glue's "Link Suggestions", which offers to link the maps by their coordinates as
   they load.
3. Drag a map onto an Image viewer.
4. Drag a second map onto the same viewer. It draws rotated and aligned onto the first.

.. image:: images/loading-aia-and-hmi-4.png
   :width: 800
   :alt: An HMI magnetogram drawn over an AIA 171 map in one Image viewer

.. _glue_solar_users_guide_iris_linking:

Linking
-------

The browser, a quicklook and the analyses link the helioprojective coordinates of the IRIS data they
load or make, and of the aligned AIA cutouts and SOT cubes of the same observation, so a region drawn
on one selects the same place on the Sun in the others. Maps, SST cubes, AIA cutouts and SOT cubes of
another observation, and files opened with "File → Open Data Set" link only on request. Choose
"Link helioprojective coordinates" in the "Plugins" menu once they are loaded, and again after
loading more. With no IRIS data loaded, they link to the first of them, so SST cubes link to each
other. The status bar then says what is linked, and what is left out and why.

Maps seen from different places, such as STEREO's or Solar Orbiter's and AIA's, are not linked to each
other, as their coordinates of the same place on the Sun differ: each links to the data seen from its
own place. Link two of them with glue's "WCS link", which converts between them: click "Link Data" in
glue's toolbar, select both datasets, then choose "Create advanced link → Astronomy → WCS link".

- A region on a raster map or a map selects, in each slit-jaw frame, the pixels inside it at that
  frame's own pointing.
- A region on a slit-jaw image, AIA cutout or SOT cube carries over only in a quicklook, placed with
  the pointing of the frame shown.
- A region on a stack's map outside a quicklook reaches each slit-jaw frame at the scan whose middle
  step is nearest in time; it selects nothing on a map, which has no time. For a raster of 4 steps, a
  frame taken at the first step gets the scan before its own, where a click on it gets its own.
- A region on a linked SST cube selects the IRIS pixels, and another SST cube's, in the cube's scan
  nearest each frame's or scan's time; it selects nothing on a map, which has no time.
- SST cubes are placed by their files' own pointing, so two cubes of one observation can sit an
  arcsecond or two apart.

The links don't allow for the Sun's rotation, 13° a day, between a map and the IRIS data. Correct the
IRIS pointing with :ref:`"IRIS: shift pointing…" <glue_solar_users_guide_iris_pointing>`. Where data
taken 12 hours or more apart are linked, the status bar names the two farthest apart.

.. _glue_solar_users_guide_iris_fits_header:

Seeing the FITS header
----------------------

Select a dataset in the data collection and press :kbd:`Ctrl+I` (:kbd:`Cmd+I` on macOS), or choose
"View metadata/header" in its right-click menu. The window shows a raster window's or slit-jaw
image's primary header, then the values per raster step or frame. A stack shows its first scan's.
The window shows only the last ``HISTORY`` line. For all of them, read the file's header in glue's
terminal::

    from astropy.io import fits
    print(fits.getheader(path)["HISTORY"])

.. _glue_solar_users_guide_iris_saturation:

Missing and saturated samples
-----------------------------

Level 2 clips every sample to -199 to 16182 DN, so a sample saturated in Level 1 is stored at
16182 DN. glue-solar keeps raster and slit-jaw samples at that ceiling at their value, so images,
spectra and light curves show them. It marks them saturated in ``<window> mask``. Level 2 cannot
tell a saturated sample from one merely that bright, and its ``NSATPIX`` and ``TSATPXn`` are always
0: ignore them. The analyses blank a pixel where a sample they take is saturated, and the mean
spectrum leaves such samples out. The IRIS fits leave a sample out where all the pixels it combines
are saturated (for a Point, where it is), and note the wavelengths whose mean includes saturated
pixels. UV burst detection takes saturated samples at their value.

A raster file written with no data, its ``DATE_OBS`` empty, loads as a scan at its exposures' times,
every sample missing, its exposure times 0 and its pointing NaN, as for any exposure missing on both
detectors. A point there has no place on the slit-jaw images.

To show missing or saturated samples as a subset, select the dataset itself in the data collection,
not "Point", and in the "Data Manager" menu:

- **Missing or saturated:** choose "Create faceted subsets", pick ``<window> mask``, and set the range
  from 0 to 1 and 2 subsets. The second subset holds the masked samples.
- **Saturated:** choose "Add/edit arithmetic attributes" and add ``saturated`` as
  ``({<window>} >= 16182) * 1``, then "Create faceted subsets" of it from 1 to 1, with 1 subset.

Select "Point" again before moving a quicklook's point.
