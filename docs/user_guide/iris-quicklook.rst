.. _glue_solar_users_guide_iris_quicklook:

=========
Quicklook
=========

The quicklook shows one observation as linked panels in a new tab, as CRISPEX does: the raster
map, its spectrogram, wavelength against time, each slit-jaw image and the spectrum at a point.
Move the point, or step in time or wavelength, and every panel follows.

.. image:: images/quicklook.png
   :width: 800
   :alt: The quicklook of OBSID 4000255147: the Mg II k map, spectrogram and wavelength panel, the
         SJI 1400 image with the point's red cross, the spectrum at the point, the Point window and
         the Panels list

Opening a quicklook
-------------------

- In the observation browser ("Browse observations", the first button of glue's toolbar), click the
  observation or tick its windows, and press "Load selected". "Open quicklook" is ticked at first.
- For data already loaded, choose "Quicklook…" in the right-click menu of a raster window, slit-jaw
  image or spectral cube in the data collection.
- From a terminal, run ``glue --startup=iris_quicklook raster.fits sji.fits``. The quicklook shows
  the first scan of files given this way; to stack scans, use the browser.
- In glue's Terminal, call ``glue_solar.quicklook.quicklook(application, datasets)``, with
  ``window="Si IV 1403"`` to choose the window.

A large one takes seconds to open: glue's status bar says so, and clicks wait until it is open.

The quicklook shows Mg II k 2796 when it is loaded, else the first window; "Quicklook…" on a raster
window shows that window, of the scan or stack you chose. An observation with only
AIA or SOT cubes has no quicklook: its first cube opens in an Image viewer.

The panels
----------

The raster opens as three panels, chosen from the observation:

.. list-table::
   :header-rows: 1

   * - Raster
     - Map
     - Spectrogram
     - Wavelength panel
   * - Scanning
     - step against slit
     - wavelength against slit, at the point's step
     - wavelength against step, at the point's slit
   * - Sit-and-stare
     - slit against time
     - wavelength against slit, at the point's exposure
     - wavelength against time, at the point's slit
   * - Stack of scans
     - step against slit, with a scan slider
     - wavelength against slit, at the point's scan and step
     - wavelength against scan, at the point's step and slit

Each slit-jaw channel gets a viewer titled with its channel, such as "SJI 1400". It draws the slit of
the frame shown as a dashed line and the point as a red cross. Its view stays at the raster's field,
so on a wide scan the frames, which follow the slit, move across it: "Home" shows the whole. The
spectrum panel shows the spectrum at the point. Below the panels, the Point window gives the point's
pixel, position, time, exposure, value and time sync in each dataset, and the Panels list turns each
panel on and off.

One toolbar, above the panels, acts on the panel last clicked, whose frame is blue. Click a panel's
title bar to choose it without moving the point. The value under the mouse shows beside the tools (see
:ref:`Viewer tools <glue_solar_users_guide_viewer_tools_and_windows>`).

What you open from the panels, such as a light curve, a line map or a path's diagram, goes in a row
of its own between the panels and the Point window. The panels take the room back once you close it.
Where the rows no longer fit the window, scroll over any panel to reach the others. glue's side
panels scroll too where the window is too short for them.

The map shows the wavelength nearest the window's reference wavelength. The panels use 99.5 % limits
and a stretch for their band: log in the FUV, square root about Mg II k and h, linear elsewhere in
the NUV. Change either in the layer options. The image panels open without axes; "Hide axes" in the
View menu shows or hides them on all of them. A sit-and-stare raster's time axis is an
index: exposures are evenly spaced whatever their cadence (see :ref:`Regridding on time
<glue_solar_users_guide_iris_regrid>`).

Picking a point
---------------

The point, the subset "Point", starts at the center of the map with the Point tool on. It is a
detector pixel, a step or exposure and a slit position, at every wavelength.

- **Click or drag on the map.** The spectrogram moves to the point's step, the wavelength panel to its
  slit position, and the spectrum panel shows its spectrum. Only the map draws the crosshair; the
  spectrogram and the wavelength panel mark its row with a thin red line.
- **Click the spectrogram or the wavelength panel.** The point moves there, and the map moves to the
  clicked wavelength.
- **Click a slit-jaw image.** The point moves to the raster pixel there, placed with the pointing of
  the frame shown: the nearest step and slit position, or on a sit-and-stare raster the exposure
  nearest the frame's time. A click off the raster leaves the point, and the viewer's "Frame time"
  says "outside raster FOV".
- **Follow the mouse.** Click a panel, then choose "Follow/lock" in the Tools menu: the point follows
  the mouse over that panel until a left click locks it. A right click or :kbd:`Esc` unlocks it.

Each image panel takes the Point tool as it becomes active, and again after a region, a zoom, a
button such as Home, or :kbd:`Esc`, so a click on any panel moves the point, whatever the "Active
Subset" in glue's toolbar is. Only a tool just chosen, such as "Zoom", takes the next press instead, on
whichever panel. Undo (:kbd:`Ctrl+Z`, :kbd:`Cmd+Z` on macOS) takes a move back. Tools → Point → "Clear
point" removes the point until the next click, as does deleting "Point", or its dataset, in the data
collection.

Each quicklook has its own point. Drag "Point" from the data collection onto another viewer to show
it there. Closing the quicklook's tab removes the point and its spectra, rows and columns, also from
that viewer. The tab closes by itself once all its datasets are removed, unless a viewer is left in
it: the tab then keeps that viewer alone.

Stepping in time and wavelength
-------------------------------

Press :kbd:`D` and :kbd:`F` to step a frame, exposure, step or scan back and on, :kbd:`A` and
:kbd:`S` to step the map's wavelength, and :kbd:`Space` to play the time. The keys act on the panel
last clicked. The Time menu plays and steps the time too. Click the spectrum to show the map at that
wavelength.

The panels follow one time. The raster leads the time: each slit-jaw viewer shows the frame nearest
the time of the point's exposure or step. Step, play or drag a slit-jaw viewer's slider and that
image leads: the raster follows, moving to the exposure or scan nearest each of its frames, until a
click on the raster takes the lead back and stops the playback. An Image viewer of an aligned AIA
cutout or SOT cube of the observation follows the time too, and leads it as a slit-jaw viewer does.
Every Image viewer of the leading dataset moves with the one whose slider moves, and one opened later
shows the same frame.

The "Frame time" line under each panel gives the time of day of the frame shown, such as
``17:19:13``, and on a map the wavelength before it; first, on a cube of Stokes parameters, the one
shown, such as "Stokes V". Its tooltip gives the whole line, whose end a narrow panel cuts, then the
date and milliseconds. Under a mosaic, such as VBI's, it gives the time of the center tile; the
readout beside the tools gives that of the tile under the mouse. "no data" in the line means that
exposure or frame holds only missing values and draws blank, as the later frames of some AIA cutouts
do. The leading dataset says "leads time", or gives its step on a scanning raster and its exposure on
a sit-and-stare raster; the others give their offset Δt from its time. A dataset with nothing within
half its time step of that time keeps its frame, is grayed and says "NO MATCH" with that frame's
offset. A slit-jaw image keeps the frame you click, and is not grayed, until the point moves again.
While the raster leads, it says when the slit was at the place you clicked, such as "slit here
25.2 s later".

- **Go to a time.** "Go to UTC…" in the Time menu moves the dataset that leads the time to its
  frame nearest a typed time, such as ``2013-09-02T17:00:00``, or ``17:00:00`` alone.
- **Loop a range.** "Loop…" in the Time menu plays a range of the first slider, such as ``100 120``
  or ``±10`` around the current index, every Nth index, or back and forth with "Bounce".

Lines mark the wavelength and the time. The wavelength panel has a dashed white line at the map's
wavelength and a dotted one at the synced time; the spectrum panel has a dashed gray line at the
map's wavelength. "Raster overlays" in the View menu draws each raster step's slit on the slit-jaw
images, and the step at the synced time on the maps. A zoom on the spectrum panel's wavelength axis
gives the wavelength panel the same range.

Regions
-------

Draw a region with "Region", or a range, circle or polygon from the Tools menu, and the
spectrum panel adds its spectrum, the mean until you pick another function: on a stack that of every
scan the region covers, not of the one shown, as the panel says. A region on the map or a slit-jaw
image also selects that place on the Sun in the other data; one on the spectrogram or the wavelength
panel selects on that raster only. Each region, also one on another viewer such as the light curves,
is a new subset, "Region 1", "Region 2" and on, and the next click moves the point again. To change a
region, such as adding to it, pick it as the "Active Subset" in glue's toolbar before drawing.

Light curves, rows and columns
------------------------------

The Analyze menu of an image panel plots the data through the point, as does the Coordinate menu's
"Point" submenu of another Image viewer. Each plot follows the point. It opens in the rows below the
quicklook's panels, light curves in a row of their own.

- **"Light curves at the point"**, for IRIS, AIA or SOT data once a raster has a point, as a
  quicklook's does, plots the value at the point, in DN / s, against UTC clock time in one Scatter
  viewer. The legend is hidden while the plot is narrower than the names in it. There is a curve for
  each window with exposures or scans, and one for each slit-jaw channel the quicklook shows. A
  window's curve is over the wavelength or band its map shows when the entry is chosen, else its line
  core. Each curve is a new dataset: ``<label> light curve <wavelength>``, a band's written as
  ``2796.17–2796.37``, or ``<label> light curve`` for a slit-jaw image. That one ends in
  ``under the slit`` where the point is under it in most frames, so that the curve is of the slit's
  shadow: on a sit-and-stare raster, and on one of a few steps at the step its slit-jaw channel is
  taken at. "ECSV (with Time)" exports a curve (see :ref:`Exporting derived data
  <glue_solar_users_guide_exporting_derived_data>`).
- **"Row at the point"** and **"Column at the point"**, on any raster map: the map's row along x, or
  its column along the slit, through the point.

A Scatter viewer with time on its x axis, such as those light curves, highlights the exposure of the
dataset that leads the time, as the subset "Current exposure". The subset shows only there: any
other viewer drops its layer at the next step.

Comparing windows
-----------------

Tick several raster windows in the browser, or pass a list such as
``window=["C II 1336", "Si IV 1403", "Mg II k 2796"]``. The main window gets the map, spectrogram and
wavelength panel; choose it in the browser's "Main window" or pass ``main="Si IV 1403"``. The others
join the Panels list unticked. Tick one to add its spectrum panel in a row below, and on a
sit-and-stare raster or a stack its wavelength panel too. The point is the same pixel in every window.

"Show this window's panels", the triangle icon in the toolbar once another window's spectrum panel is
clicked, makes that window the main window. The point, the time and each kept panel's settings stay.

Untick a panel in the Panels list to hide it, or close it, which unticks it: it does no work until
ticked again, when it catches up. The entry of a panel not opened yet turns gray once its dataset is
removed.

AIA and SOT cubes
-----------------

The observation's aligned AIA cutouts and Hinode/SOT cubes, loaded with it, join the Panels list
unticked, under "AIA" and "SOT". Tick one to add its panel in a row below. It is a panel as a
slit-jaw image's: it follows the time and can lead it, marks the point, draws the raster overlays,
and a click on it moves the point to the raster pixel there. These cubes are linked to the
observation's other data as it loads, so a region carries over.

"IRIS field of view" in the View menu of an AIA or SOT image draws two boxes on the observation's AIA
and SOT images. One is around the raster's field, from its first step's slit to its last's. The
other is around the slit-jaw image's field at the frame nearest the image's time. Choose it again to
hide them.

An AIA pixel is 0.6 arcsec, wider than a dense raster's step, so a click there is coarser than one on
a slit-jaw image. An SOT cube often has no frame near the time. Its panel is then grayed and says
"NO MATCH": what it shows was taken minutes away, and the Sun has turned since.

Blinking
--------

The "Blink" submenu of an image panel's Tools, or of another Image viewer's Coordinate menu, alternates
the viewer between two positions, such as the map at Mg II k and at Si IV 1403, two wavelengths of one
window, or two slit-jaw frames or channels.

1. Show the position to blink against. For another window, drag it onto the viewer, choose it as the
   reference data in the viewer's options and move its sliders.
2. Choose "Set blink partner here".
3. Go back to the position to show and choose "Blink".

The viewer flips every 0.5 s, or as set in "Blink interval", until "Blink" is chosen again. Nothing
else moves. :kbd:`D` and :kbd:`F` step two wavelengths or windows together; once the blink is stopped,
the partner stays at its scan, so set it again after stepping the time. "Save frames or movie…" stops
the blink and saves the position shown. Stop a blink before saving a session.

.. _glue_solar_users_guide_iris_spectrum_panel:

The spectrum panel
------------------

The spectrum panel is glue's 1D Profile viewer. Click it for its own tools in the toolbar, with
glue-solar's "Main lines" and "Velocity axis" buttons (see :ref:`Viewer tools
<glue_solar_users_guide_viewer_tools_and_windows>`). Its "Options" open glue's `profile tools
<http://docs.glueviz.org/en/stable/gui_guide/spectrum.html>`__:

- **Navigate.** Drag along the spectrum to move the map through its wavelengths.
- **Collapse.** Drag a wavelength range of two samples or more, pick a function such as Mean, and
  press "Collapse": the maps show the band until a slider moves. For a band that follows the slider,
  choose "Wavelength band…" in the map's View menu.
- **Fit.** Fit a line in a dragged range: see :ref:`Building the model
  <glue_solar_users_guide_iris_fit_settings>` for the model, the Mg II peaks and a rest wavelength
  measured on a line.

In a quicklook, a spectrum panel too small for its options is enlarged over the other panels while they
are open: a low one on their Fit tab, so that you can read the fit's report, and one under 600 pixels
wide, as beside four slit-jaw images, on each of their tabs. Press "Options" again to put it back. Its
window's green or restore button puts it, and every panel, back in place with the options still open,
which only a wide one has room for. A result that opens, such as the maps of "Fit every spectrum", puts it
back too: press "Options" twice to enlarge it again. To move the maps from a narrow spectrum, close its
options and click the wavelength.

Keep the "x unit" at ``Angstrom``, the data's own, for Navigate and Collapse.

.. _glue_solar_users_guide_iris_velocity:

**Doppler velocity.** With a :ref:`rest wavelength <glue_solar_users_guide_iris_rest_wavelength>`,
the x unit lists ``km / s``: (λ / rest - 1) c, so Mg II k 2796.352 Å is at 0 km / s. "Velocity axis"
adds a top axis in km / s while the x unit is a length. Both follow "Set rest wavelength…". A
window without one, such as ``2832``, has neither.

**Mean spectrum.** "IRIS: subtract mean spectrum", in a raster window's right-click menu, adds
``<window> mean spectrum`` and ``<window> minus mean spectrum``, both in DN / s, so that a longer
exposure does not look brighter. Set the "attribute" of "Point" in the spectrum panel to the
difference to see the point's spectrum less the mean. As a map's attribute, it shows where each
wavelength is brighter or fainter than the mean.

"Save profiles as ECSV…" in its save menu writes the profiles shown to a table (see
:ref:`Saving the profiles <glue_solar_users_guide_iris_save_profiles>`).

Sessions
--------

A saved session opens each quicklook again: for what it keeps, see :ref:`Saving sessions
<glue_solar_users_guide_saving_sessions>`.

Other spectral cubes
--------------------

.. _glue_solar_users_guide_sst_quicklook:

The quicklook of an SST cube (see :ref:`glue_solar_users_guide_loading_sst_cubes`) opens from the
browser, or with "Quicklook…" in the cube's right-click menu. Its tab is named after its line, such
as "SST Ca II 8542". Its panels are in three rows:

- the map at the line core, the tuning nearest the cube's line; a second map at the first tuning,
  the blue wing; and the virtual slit, wavelength against y at the point's x;
- the spectra at the point of Stokes I, Q, U and V;
- wavelength against scan at the point, and the light curve at the point against UTC clock time: that
  of each scan's first tuning, so a later tuning is drawn early, by up to the scan's duration. The
  scan slider, "Scan Time", counts the s since the cube's ``DATEREF``.

Both maps open zoomed to the field, without a mosaic's NaN border. The second map opens with
"Per-frame limits" on, as the whole cube's limits wash the brighter wing out.

The point, clicks and keys work as in the IRIS quicklook, and the scan and Stokes sliders of either
map move the other panels. Cubes with overlapping scan times, such as the CRISP and CHROMIS cubes of
one morning, share one time. Once linked (see :ref:`Linking <glue_solar_users_guide_iris_linking>`),
a point on one cube moves the points of the other cubes that share its time to the same place on
the Sun, each at its own scan and tuning. It does so while Tools → Point → "Link points across
cubes" is on, as it is at first. IRIS data's points stay. Another such cube's quicklook opens with
its point at that place, or at its map's center if the place is off the cube.

Q, U and V are scaled by their noise level, their standard deviation at the continuum. Their maps'
limits are ±5 times it for Q and U and ±10 times for V. Their spectra span at least as much, with
the noise level shaded about 0, and leave out a spike of a few samples, as at a detector's edge: the
Home button shows it. View → "Per-frame limits" gives each frame its own limits instead; on the
second map it changes I's only.

A cube of another instrument, such as a FITS file glue's own reader opens, has a quicklook when it
has one wavelength axis and two axes of position, besides any time and Stokes axes. Choose
"Quicklook…" in its right-click menu. Its panels are those of the SST quicklook without the second
map. That of a DKIST spectrograph's or a SPICE raster has no wavelength against time and no light
curve, as the raster's time runs along its steps, but of a DKIST raster whose coordinates give every
repeat the same pointing. A DKIST raster's shows its context imager too, if loaded: for that and what
its keys step, see
:ref:`glue_solar_users_guide_loading_dkist_datasets`.

For CRISPEX users
-----------------

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - CRISPEX or iris_xcontrol
     - glue-solar
   * - ``crispex, raster, sjicube=sji``
     - Tick the observation in the browser, or run ``glue --startup=iris_quicklook raster.fits sji.fits``.
   * - Several ``sjicube`` files
     - Tick every slit-jaw channel; each gets its own viewer.
   * - iris_xcontrol's raster, sit-and-stare and multi-raster modes
     - Chosen from the observation (see `The panels`_).
   * - ``spcube``, the transposed cube
     - Not needed: the wavelength panel shows wavelength against step, exposure or scan.
   * - The cursor following the mouse, locked with a click
     - "Follow/lock" (see `Picking a point`_).
   * - Time and spectral sliders
     - :kbd:`D`, :kbd:`F`, :kbd:`A`, :kbd:`S` and :kbd:`Space`; "Loop…" sets the range to play.
   * - ``dt`` and uneven timing
     - "IRIS: regrid on time" (see :ref:`Regridding on time <glue_solar_users_guide_iris_regrid>`).
   * - Reference cube
     - Tick another window in the Panels list, or blink against it (see `Blinking`_).
   * - Average spectrum (``mnspec``)
     - Drag "Y range" over scans or exposures on the wavelength panel: each spectrum panel
       adds their mean spectrum. For the whole raster, see "Mean spectrum" in `The spectrum panel`_.
   * - Spectral scaling of a window
     - Each spectrum panel has its own y range. For one scale, choose an arithmetic attribute such as
       ``{<window>} * 2`` as the attribute of "Point", or tick "normalize" in the panel's options.
   * - Doppler velocity axis
     - "Velocity axis", or ``km / s`` as the x unit (see `The spectrum panel`_).
   * - Timeslice along a drawn loop
     - "Path diagram" (see :ref:`Viewer tools <glue_solar_users_guide_viewer_tools_and_windows>`).
   * - Save as PNG or movie
     - "Save frames or movie…" in a panel's save menu.
   * - Photospheric context
     - Tick a photospheric window, 2832 or 2814, or slit-jaw 2832. Aligned AIA 1700 and 1600 cutouts
       follow the time as a slit-jaw viewer does.

In glue's Terminal, the mean spectrum over scans 40 to 59 of a stack ``raster`` is::

    cid = raster.main_components[0]
    average = raster.compute_statistic("mean", cid, axis=(0, 1, 2), view=(slice(40, 60),))
