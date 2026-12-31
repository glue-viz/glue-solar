.. _glue_solar_users_guide_viewer_tools_and_windows:

============
Viewer tools
============

glue's `getting started guide <http://docs.glueviz.org/en/stable/getting_started/index.html>`__
describes its own viewers and tools. A button's tooltip gives its key, such as R for "Region": it works
while the toolbar has the keyboard, as after a click on one of its buttons, not on the image.

A quicklook has one toolbar, above its panels: that of the panel or other viewer last clicked, whose
frame is blue. Click a panel's title bar to choose it without moving the point. A tool chosen in the
toolbar is for the next press, on whichever panel: choose "Zoom", then drag on the panel to zoom.
"Region" selects a range on a spectrum. But "Follow/lock" stays on the panel it was chosen for. The
value under the mouse shows beside the tools. A viewer outside a quicklook's tab has its toolbar in its
own window.

An image panel of a quicklook, and an analysis's map, has four tools, "Point", "Region", "Zoom" and
"Home", and five menus:

- **Time** plays and steps the time, goes to a time and loops a range.
- **Analyze** has the light curves, row and column at the point, and the analyses and data actions
  of the right-click menu that take the panel's data.
- **View** has the display tools.
- **Tools** has every other tool. Its button stays pressed while one of them is on. A menu that another
  plugin adds has a button of its own, after "Save".
- **Save** saves the plot, frames or a movie.

Any other Image viewer has glue's toolbar, with a button and three menus of glue-solar's after
"Zoom": "Follow/lock", the pencil (mouse modes), the link icon (the Coordinate menu) and the gear
(the View menu).

A menu shows only the entries that can act on the viewer's data, with a check by those that are on.
A narrow viewer outside a quicklook moves the last buttons behind the toolbar's » button. In a
quicklook, the status bar of glue's window says how to use the tool chosen.

Image viewer
------------

The table names the menus of glue's toolbar. On a quicklook's panel, "Follow/lock" and the entries
of the pencil and of Coordinate → Point and → Blink are in "Tools", the time entries of Coordinate
in "Time", and those at the point in "Analyze".

.. list-table::
   :header-rows: 1
   :widths: 30 60 10

   * - Entry
     - What it does
     - Key
   * - "Pixel", glue's, or a panel's "Point"
     - Click or drag to move the point (see :ref:`Quicklook <glue_solar_users_guide_iris_quicklook>`).
     -
   * - "Follow/lock"
     - The point follows the mouse; a left click locks it, a right click unlocks it.
     - Esc
   * - Pencil → "Measure"
     - Drag a line: the status bar gives its length in pixels, arcsec and km, in the plane of the sky.
       Data without ``DSUN_OBS``, such as SST cubes and DKIST data, take Earth's distance from the
       Sun. On a heliographic map, such as a synoptic one, it gives degrees and km on the Sun's
       surface. Along time or wavelength it gives pixels alone.
     - U
   * - Pencil → "Path diagram"
     - Click a path and press Enter for the data along it (see `Path diagrams`_).
     - L
   * - Pencil → "Show position on original path"
     - In a diagram's viewer, drag to mark the path under the mouse and move the original viewer's
       sliders there.
     -
   * - Pencil → "Slope"
     - In a diagram of frames or exposures against the path, click points along a track and press
       Enter. The diagram's table gets a row with the speed in km / s, and the acceleration from
       three times. The diagram of an SST cube or DKIST raster opens with its wavelengths along y:
       choose "Scan Time" or "Time" there first.
     - Enter, Esc
   * - Pencil → "Save path as ECSV…", "Open path from ECSV…", "Path from points…", "Path on other data…"
     - Save, reopen, type and reuse a path (see `Path diagrams`_).
     -
   * - Coordinate → "Play or stop", "Step back", "Step on"
     - Play or step the time, as the keys do (see `Windows and keys`_).
     - Space, D, F
   * - Coordinate → "Go to UTC…"
     - Move the dataset that leads the time to its frame nearest a typed time, with or without its date.
     -
   * - Coordinate → "Loop…"
     - Play a range of the first slider, or of a DKIST dataset's of time, every Nth index, or back and
       forth.
     -
   * - Coordinate → Point → "Clear point"
     - Remove the point until the next click.
     -
   * - Coordinate → Point → "Link points across cubes"
     - On at first: a point on a cube that is not IRIS data moves the points of the other linked
       cubes that share its time, but not IRIS data's, to the same place on the Sun.
     -
   * - Coordinate → Point → "Light curves at the point", "Row at the point", "Column at the point"
     - Plot the data through the point (see :ref:`Quicklook <glue_solar_users_guide_iris_quicklook>`).
     -
   * - Coordinate → Blink → "Set blink partner here", "Blink", "Blink interval"
     - Alternate the viewer between two positions.
     -
   * - View → "Frame time"
     - Show under the image the wavelength and the time of day of the frame shown, and its offset from
       the leading dataset's time.
     -
   * - View → "Hide axes"
     - Hide or show the axes, whose room goes to the image; on a quicklook panel, on all its panels.
     -
   * - View → "Per-frame limits"
     - Take the color limits from each slice shown rather than the whole cube.
     -
   * - View → "Wavelength band…"
     - Map the mean of 5, 9 or 15 wavelength pixels about the slider's wavelength. The band follows
       the slider.
     -
   * - View → "Physical aspect"
     - Show the image in its proportions on the sky: a raster with 2″ steps shows each 12 times as
       wide as its 0.17″ slit pixels. Not offered along time or wavelength.
     -
   * - View → "Color bar"
     - Show a color bar right of the image, with the unit of its values.
     -
   * - View → "Raster overlays"
     - Draw the raster's slit positions on the slit-jaw images, and the step at the synced time on the
       maps.
     -
   * - View → "IRIS field of view"
     - On an AIA cutout or SOT cube of an IRIS observation, draw a box around the raster's field and
       one around the slit-jaw image's.
     -
   * - View → "DKIST footprints…"
     - Draw the outline of each loaded DKIST dataset ticked, and a spectrograph raster's slit at the
       image's time, on a helioprojective image (see :ref:`glue_solar_users_guide_loading_dkist_datasets`).
     -
   * - View → "Cursor readout"
     - Show the value under the mouse and its unit, then the position, time and exposure time, with the
       Doppler velocity on a window with a rest wavelength, and the attribute's name. In a quicklook it
       is beside the toolbar, and its tooltip has the end that a narrow window cuts. In another viewer
       it is in the status bar, where the frame time covers its end if the viewer is narrow: widen the
       viewer, or turn "Frame time" off. The value is as the map shows it: that of the topmost layer
       with one there, and over a wavelength band the band's, marked "(band)".
     - W
   * - The spectrum icon
     - Open a Profile viewer of the image's data.
     -
   * - Save → "Save frames or movie…"
     - Save the image at each index of a slider as PNG files or a movie (see :ref:`Saving frames or a
       movie <glue_solar_users_guide_iris_save_frames>`).
     -
   * - Layer stretch → "Gamma 0.4", "Gamma 0.75", "Gamma 1.5", "Gamma 2.2"
     - Raise the values between the limits to that power: below 1 brightens faint emission.
     -

Profile viewer
--------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Entry
     - What it does
   * - "Main lines"
     - Mark the main IRIS lines, or the ground-based lines on DKIST data and SST cubes, in the
       plotted wavelength range.
   * - "Lines in this range…"
     - List the lines of irispy's line catalog in the Fit or Collapse range, else in the plotted
       range. They come strongest first for the quiet Sun, an active region or a flare, at coronal
       or photospheric abundances, and those with no predicted strength last. DKIST data and SST
       cubes list the ground-based lines. Tick a line to mark it, untick one to hide it, a main
       line too.
   * - "Velocity axis"
     - Add a top axis of :ref:`Doppler velocity <glue_solar_users_guide_iris_velocity>` from the
       window's rest wavelength.
   * - "Show this window's panels"
     - In a quicklook, on another window's spectrum panel: make it the main window.
   * - Save → "Save profiles as ECSV…"
     - Write the profiles shown to one table (see :ref:`Saving the profiles
       <glue_solar_users_guide_iris_save_profiles>`).

Path diagrams
-------------

Choose "Path diagram", which takes the place of glue's "Slice Extraction". Click the
path's vertices on the image and press :kbd:`Enter`; :kbd:`Esc` clears the path. Each dataset shown
gets a new dataset of its values along the path, each sample the value of the nearest pixel. The
image's opens in a new viewer, in the image's colors and at 99.5 % limits, with the path along x:

- a slit-jaw image gives its frames against the path, a distance-time diagram;
- a raster window gives its wavelengths against the path;
- a stack gives its wavelengths against the path, with a scan slider.

Other datasets shown, such as a raster window over a slit-jaw image, are sampled at the same places
on the Sun, and their diagrams go to the data collection. Closing the viewer the path was drawn in
closes its diagrams.

- **Save path as ECSV…** writes a diagram's path, a row a sample: the pixels, the longitude and
  latitude in arcsec, and the distance along the path in arcsec and km. A slit-jaw image's pointing
  moves: the longitude and latitude are those of the frame the path was drawn on. **Open path from
  ECSV…** goes to that frame and makes the same diagrams.
- **Path from points…** makes the diagrams of a path whose vertices you type, each an x and a y in the
  image's pixels on a line of its own, for a path placed exactly.
- **Path on other data…** places the path, by its helioprojective longitude and latitude on that frame,
  on the datasets you tick, such as the other windows and the slit-jaw images. It offers those seen
  from the same place, but no raster whose steps have their own time, such as a DKIST one or irispy's
  cube, and takes no path of a heliographic map, such as a synoptic one.

Windows and keys
----------------

Backspace closes the active Image, Scatter or Histogram viewer after asking; a quicklook's panel it
unticks in the Panels list, as the panel's close box does. In the data collection, Backspace deletes
the selected datasets and subsets at once, without undo. There, Ctrl+I (Cmd+I on macOS) shows the
selected dataset's FITS header (see :ref:`glue_solar_users_guide_iris_fits_header`).

D, F, A, S and Space act on the viewer last clicked, unless you are typing in a box or the data
collection has the keyboard; the tooltips of the sliders' buttons name them. The others act in the
image, toolbar or browser last clicked.

.. list-table:: Keys
   :header-rows: 1
   :widths: 15 85

   * - Key
     - Action
   * - :kbd:`D`, :kbd:`F`
     - A frame, exposure, step or scan back and on, round from the last to the first. Where a dataset
       leads the time, as on IRIS data or an SST cube (its scans), they move that dataset, whichever
       viewer of its observation you press them in; otherwise the viewer's slider of the data's first
       axis, or of a DKIST dataset that of its time, such as a raster's repeats, from any panel of
       its quicklook (see :ref:`glue_solar_users_guide_loading_dkist_datasets`). They leave the
       Stokes parameter of SST and DKIST data, which has its slider. Where there is no slider for them, as in an Image viewer
       of a 2-D image, they move nothing, and glue's status bar says so.
   * - :kbd:`A`, :kbd:`S`
     - A wavelength back and on: the viewer's own wavelength slider, and in a quicklook the map's.
   * - :kbd:`Space`
     - Plays the time, as the leading dataset's slider does, along its loop if "Loop…" gave it one.
       Pressed again, it pauses. With no dataset leading, it plays the slider that D and F step.
   * - :kbd:`U`, :kbd:`L`
     - "Measure" and "Path diagram", while the toolbar has the keyboard, as every tool's key: click the
       toolbar first, such as its handle at the left end, or "Point" in a quicklook's.
   * - :kbd:`Enter`, :kbd:`Return`
     - In "Path diagram", makes the diagrams of the path drawn; in "Slope", adds the speed to the
       diagram's table. In the observation browser, presses "Load selected", except in a text field.
   * - :kbd:`Esc`
     - In "Path diagram", clears the path; in "Slope", the points; in "Follow/lock", unlocks the
       point. In a quicklook, ends any other tool: a click moves the point again.
   * - :kbd:`W`
     - With the mouse over the image, switches the cursor readout between world and pixel positions.

glue-solar turns off matplotlib's keys that clash with glue's, such as F, S, G, L, P and O. A Profile
viewer keeps G and Shift+G: with the mouse over the plot, they step its grid lines.
