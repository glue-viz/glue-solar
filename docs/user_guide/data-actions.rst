.. _glue_solar_users_guide_data_actions:

============
Data actions
============

These actions are in a dataset's right-click menu in the data collection, and in the submenu
"Correct or resample" of the Analyze menu of its quicklook panels. Regridding, rebinning, north up,
dust removal and the wavelength drift's correction add a new dataset, linked as the original is, named
``…_01`` and on where another has its name; only north up opens a viewer, so drag the others onto one.

.. _glue_solar_users_guide_iris_regrid:

Regridding on time
------------------

A sit-and-stare raster's exposures, a stack's scans and the frames of a slit-jaw image, AIA cutout
or SOT cube show evenly spaced, whatever their cadence and gaps. To see them in time, choose "IRIS:
regrid on time". It adds ``<label> regridded``, resampled at the median time step. Each pixel holds
the exposure, frame or scan nearest its time within 0.75 steps, and a pixel in a gap is NaN. An
Image viewer labels its axis with the step, such as "Time (2.89 s per pixel)".

A scanning raster's steps are places on the Sun, not times: stack its scans in the observation
browser and regrid the stack, scan by scan. "Quicklook…" on a regridded raster window opens its own
quicklook, with the slit-jaw images as loaded.

.. _glue_solar_users_guide_iris_rebinning:

Rebinning
---------

To trade resolution for signal, choose "IRIS: rebin…" on a raster window, stack, slit-jaw image or
AIA cutout and type the pixels in a bin along each axis, 2 by 2 in space at first. It adds
``<label> rebinned <bins>``, such as ``… rebinned 2x2x1``. Each pixel is the mean of its bin, missing
samples left out, and pixels past the last whole bin are dropped.
``Time`` and ``Exposure time`` are the bin's means, exposure times of 0 s left out. Where a bin's
exposure times differ, its DN / s are over those of the samples present, their mean in ``Exposure time
of the samples``. A rebinned window's line moments are those of each bin's mean, without error maps. A
bin with only some samples saturated is not marked saturated, and its mean is too low: check the
original there.

.. _glue_solar_users_guide_iris_pointing:

Shifting the pointing
---------------------

IRIS pointing can be off by an arcsecond or two between a slit-jaw image and its raster, or against
AIA. Choose "IRIS: shift pointing…" and type Δx and Δy in arcsec, added to the helioprojective
longitude and latitude; 0, 0 removes the offset. A raster window shifts with the other windows of its
file. Every viewer, readout, link and light curve at the point follows, and so do the data made from
it. Chosen on those, it shifts the dataset they were made from. Only IRIS data shift: shift them
against a map. Draw a quicklook's region again after shifting its dataset.

To co-align a slit-jaw image with its raster:

1. Click a small, distinct feature on the raster map: the red cross marks where the raster places it
   on the slit-jaw image.
2. Read the feature's position in both with the cursor readout.
3. Shift the slit-jaw image by the raster's position less its own.

Against AIA, drag the map onto the slit-jaw viewer and lower its opacity, or blink the two, and read
the positions the same way. A "Measure" line from the feature in one to the feature in the other
checks the shift: it should be under a pixel long.

North up
--------

A rolled observation (``SAT_ROT``) shows solar north at its roll angle. "IRIS: north up", on a slit-jaw
image, AIA cutout or SOT cube, adds ``<label> north up``, a grid with latitude up, fixed on the sky.
It opens an Image viewer of the image on that grid. Each frame is drawn on the grid from its nearest
sample. The image moves across the grid as IRIS follows the solar rotation. The time sync and the
point leave the viewer alone, and a click on it does not move a quicklook's panels: click the place on
the image's own panel. "Per-frame limits" and "Color bar" act on the hidden grid: set the image's
limits in its layer's options. "IRIS: shift pointing…" shifts the image, not the grid.

.. _glue_solar_users_guide_iris_calibration:

Removing dust
-------------

"IRIS: remove dust" runs irispy's dust removal. The dust pixels are those of the IRIS pipeline's
bad-pixel table, placed in each frame by the slit's position and that frame's own offsets, and those next
to them. Each takes the
median of that pixel over the two frames on either side, scaled by their exposure times, or else of
the 3 by 3 pixels about it; where those hold no good pixel, of the 5 by 5, 9 by 9 or 17 by 17. It
adds ``<label> dust removed``, held in memory. A rebinned or regridded image is refused: the table is
placed in the pixels of the file.

Radiometric calibration
-----------------------

"IRIS: radiometric calibration", on a raster window or stack, rebinned or not, adds two attributes
to it. ``<window> radiance`` is in erg / (Angstrom s sr cm2). ``<window> radiance per DN / s`` is the
factor its ``<window> DN / s`` is multiplied by. The factor is irispy's radiometric calibration,
from the effective area of its latest response at the window's ``DATE_OBS``. Unlike SolarSoft's
calibration, it is per Angstrom. It is NaN at wavelengths the response does not cover. A slit-jaw
image cannot be calibrated.

.. _glue_solar_users_guide_iris_wavelength_drift:

Correcting the wavelength drift
-------------------------------

The wavelengths of Level 2 rasters are off by a constant, up to about 20 km / s, and drift by up to a few
km / s over IRIS's 98-minute orbit, the FUV and the NUV each by its own. "IRIS: correct wavelength drift…",
on a raster window or stack as loaded, has irispy measure both: on O I 1355.60 Å for the FUV, or Ni I
2799.47 Å for the NUV, over every raster file of the observation in the same folder, loaded or not. Keep the
whole observation there: a short scan alone covers too little of an orbit, and gets one constant shift or
none.

A window then shows what each exposure gives, irispy's fit and where your data lie in it. Look whether the
fit follows the points. "OK" adds ``<label> drift corrected``, held in memory; "Cancel" adds nothing. If the
line is too faint, or in none of the observation's windows, a message says that no drift was measured.

The copy's spectra are interpolated between wavelength pixels, which widens narrow lines a little: measure
line widths on the original. The sample beside a saturated or missing one is saturated or missing too, and a
few at an end of the window are missing. A rest wavelength set on the window is not taken over, as it can hold the same
offset. Rebin the copy, not the data it is made from: rebinned data are refused.

In glue's terminal
------------------

``glue_solar.regrid.regrid_on_time(data)``, ``glue_solar.regrid.rebin(data, bins)``, with a bin per
axis in numpy's order, ``glue_solar.regrid.north_up_iris(data, dc)``,
``glue_solar.sources.calibration.remove_dust(data)``,
``glue_solar.sources.calibration.radiometric_calibration(data)`` and
``glue_solar.sources.calibration.correct_wavelength_drift(data)`` do the same, the last without showing the fit.
