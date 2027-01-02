.. _glue_solar_users_guide_analyses:

========
Analyses
========

Each analysis is in the right-click menu of a dataset in the data collection, but for the line fit
maps, which start on a Profile viewer's "Fit" tab. Click an image panel of a quicklook, and the Analyze
menu has those that take its dataset too, without "IRIS: ", but for "Line ratio diagnostic…", which
takes two. An analysis runs in the background while glue's status bar says so. Its result is a new
dataset, linked with the other IRIS data, which opens in an Image viewer in the tab the analysis was
started from, below a quicklook's panels, with its point, which a click on it moves. glue stays at the
tab you turned to meanwhile; if you closed the first, the result opens there. A stack's result has a
scan slider, each scan's as that scan alone gives it, and opens at the scan shown; a click takes the
scan it shows. Its ``Time`` is that of each raster step. The result's ``meta`` holds the observation's ``OBSID`` and ``STARTOBS``
and the settings used, which tell a repeated analysis's results apart, named ``…_01`` and on. To save
a map of one scan with its coordinates, see :ref:`Exporting derived data
<glue_solar_users_guide_exporting_derived_data>`.

The title of the viewer names the map it shows; pick another as the layer's "attribute". The maps
fill the viewer, at 99 % limits and with a color bar. Velocities are blue toward us and red away, in
the color map "Blue-Red", with limits as far each side of 0, whichever percentage you choose. So are
Doppler images and red-blue asymmetries, blue or red where that wing of the line is the brighter.
Bursts, and a map of flags such as ``quality``, are white wherever they are not 0.

Should an analysis refuse its data, glue says why and adds nothing. A setting it refuses is said over
its dialog, which stays open with everything typed.

.. _glue_solar_users_guide_iris_line_moments:

Line maps
---------

1. Select a raster window, or a stack of its scans, and choose "IRIS: line maps…".
2. Check the rest wavelength, in Å: it starts at the window's (see `Rest wavelength`_), such as
   2796.352 for Mg II k.
3. Tick the maps to make: "Line moments", ticked at first, "Doppler image" and "Red-blue asymmetry".
4. For the line moments, set the velocities, from and to, in km / s from the rest wavelength:
   -107 to 107 km / s unless changed, ±0.5 Å at Si IV 1402.77. Optionally, type continuum windows,
   line-free ranges outside the velocities such as ``1401.6-1402.1, 1403.5-1404.3``, and tick
   "Error maps".
5. Press OK. The line moments open twice, side by side: ``intensity`` and ``velocity``. On a stack, the
   two change scan together, but not with the raster.

To take the velocities from a spectrum, drag a range over the line on the "Collapse" or "Fit" tab
of a Profile viewer of the window, such as a quicklook's spectrum panel (see :ref:`The spectrum
panel <glue_solar_users_guide_iris_spectrum_panel>`). Then open the dialog, from the data collection if
the panel is enlarged over the others: the velocities reach the range's ends about a rest wavelength
within it.

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - Map
     - Dataset
     - Attributes
   * - Line moments
     - ``<label> moments <rest>``
     - ``intensity``, the sum over the velocities, in DN / s; ``centroid`` and ``stddev``, in
       Angstrom; ``velocity`` and ``stddev_velocity``, in km / s
   * - Doppler image
     - ``<label> Doppler image <rest>``
     - ``red - blue <v> km / s`` at 10, 20, 30, 40 and 50 km / s
   * - Red-blue asymmetry
     - ``<label> red-blue asymmetry <rest>``
     - ``red_blue_asymmetry`` and ``quality``

**Line moments** are irispy's line moments of the wavelengths within the velocities. With continuum
windows, each spectrum's background is fitted first, a constant to one window or a straight line to
more, and subtracted. Without them, any continuum adds to every map, and a background below zero, as
some files have, takes from it. ``stddev`` is the line's width, the standard deviation about the
centroid, not the full width at half maximum, which is 2.355 times it for a Gaussian. Mg II h and k and
C II are optically thick, so their centroid and width are proxies for the plasma's motions and
broadening, not measurements of them.

Negative samples count as they are, so that noise adds nothing to the intensity on average. Many faint
lines then have no velocity or width: both are NaN where the intensity is not above zero or the centroid
is outside the velocities, and the width also where noise makes the variance negative. Narrower
velocities and continuum windows leave fewer such pixels, and a :ref:`line fit
<glue_solar_users_guide_iris_line_fit_maps>` often works better there.

**Error maps** add ``<map> error``: the photon and read noise of each sample, propagated by irispy.
They are statistical only, and too large for the width of a faint line. They are refused for a
rebinned window, whose bins would each get the noise of one sample.

**Doppler images**, as CRISPEX makes them, are the red wing less the blue wing, each interpolated at
rest × (1 ± v / c): positive where the red wing is brighter, as for a redshift of an emission line. In
an absorption line, that is a blueshift.

**Red-blue asymmetry** is irispy's: the mean of the red wing, 30 to 55 km / s above the peak, less
that of the blue wing as far below, over the peak. The wings are those of SolarSoft's iris_xfiles. It
is positive for excess red emission, and negative samples count as they are. ``quality`` is 0 where
it is computed, else 1 with no data within 55 km / s of the rest wavelength, 2 where the profile still
rises at the edge of that range, 5 for a peak not above zero, 6 where a sample of a wing is missing
and 8 where one of a wing or that range is saturated. The peak is that of the brightest sample within
55 km / s of the rest wavelength and the two beside it: on Mg II and C II, the brighter of the two about
the central reversal. A cosmic ray in a wing of a faint line can give an asymmetry well beyond ±1.

The velocities are on the wavelength scale of the data, for a window as loaded the uncorrected one of
Level 2. To correct them, make the maps of the copy "IRIS: correct wavelength drift…" adds
(:ref:`glue_solar_users_guide_iris_wavelength_drift`), or set a rest wavelength measured on a line at rest
(see "Rest wavelength from a measured line" under `Line fit maps`_).

Every line moments map is NaN where every sample within the velocities is missing, or one there is
saturated (see :ref:`Missing and saturated samples <glue_solar_users_guide_iris_saturation>`).
Any other missing sample counts as 0, so lowers its intensity. The red-blue asymmetry is NaN where
``quality`` is not 0, as with a missing sample in a wing (6). A Doppler image pixel is NaN
where either sample it interpolates between is missing or saturated. The status bar counts the
saturated pixels of the line moments.

In glue's terminal, :func:`glue_solar.sources.moments.line_moments`,
:func:`glue_solar.sources.doppler.doppler_image` and
:func:`glue_solar.sources.red_blue.red_blue_asymmetry` make the same datasets, with other settings.

.. _glue_solar_users_guide_iris_line_fit_maps:

Line fit maps
-------------

To fit a line in every spectrum of a raster window, or of each scan of a stack:

1. Open the "Fit" tab of a Profile viewer of the window, such as a quicklook's spectrum panel (see
   :ref:`The spectrum panel <glue_solar_users_guide_iris_spectrum_panel>`).
2. Set the viewer's function to "Mean" or "Median", and its x unit to a length, such as
   ``Angstrom``, or to ``km / s`` from the rest wavelength.
3. Fit one spectrum: pick a line in "Function", such as "Gaussian + constant", drag over the line
   and press "Fit". :ref:`Choosing the line <glue_solar_users_guide_iris_fit_functions>` tells the
   functions apart, and "Settings" changes the model (see :ref:`Building the model
   <glue_solar_users_guide_iris_fit_settings>`). Pick a spectrum whose line stands well above the
   noise: in every other one, the line is sought within two widths of this fit's center, a Gaussian's
   width being its ``stddev``. From a fit of a noise peak, all the maps are wrong, and may still have
   ``quality`` 0.
4. Press "Fit every spectrum", beside "Fit". While it is grayed, as after a fit that did not
   converge, its tooltip says why.

The viewer's last such fit is fitted to every spectrum over the range dragged, on all processor
cores. A fit made in ``km / s`` is converted to Angstrom exactly. A progress dialog shows the run;
"Cancel", or opening another session, stops it and adds nothing. Where the window and a subset of it
are both shown at the fit,
the fit of the layer listed last, usually the subset, is the one taken. A linear or polynomial
background with a bound or a fixed term needs a fit against a length. Each spectrum starts at its
own background and line peaks; the widths, fixed values, bounds and ties are as fitted. A line's
center stays within the fitted range, unless you gave it a bound or a tie. Missing samples are left
out, and saturated ones, which are only a lower bound. A spectrum left with fewer samples than the
model has free parameters is not fitted, as with "Fit". A large window takes minutes and several GB
of memory.

The result, such as ``<label> Moffat fit <rest>``, holds for each line ``i`` its ``velocity_i`` and
``fwhm_velocity_i`` in km / s, from :ref:`its own rest wavelength
<glue_solar_users_guide_iris_fit_rest_wavelengths>`, its ``fwhm_i`` in Angstrom and its
``integrated_intensity_i``. Then comes ``quality``: 0 for a good fit, 1 for none (too few samples),
2 where the fitter did not converge, 3 where a parameter stopped at a bound and 4 where the spectrum
has samples left out, missing or saturated. Then comes each parameter of the model. Each map but
``quality`` has ``<map> error``, from the fit's covariance. It is NaN where a fixed or tied parameter
enters the map, and where the covariance holds no error, as for a line so narrow that it lies between two
samples: a fit of noise, though its ``quality`` can be 0. Where the lines' rest wavelengths differ, the
name gives each line's in order, such as ``C II 1336 … Gaussian + Gaussian fit 1334.5326 + 1335.7079``, as
does ``meta['fit_rest_wavelengths']``, with ``None`` for a background.

Three of its maps open side by side, those of the model's first line: ``integrated_intensity_i``,
``velocity_i`` and ``fwhm_velocity_i``. For another line's or a parameter's, pick it as the layer's
"attribute". Their limits are at 95 %, but a velocity's at 99 %, as some fits of noise are far wider
and brighter than any line. On a stack, the three change scan together, whichever you move, but not
with the raster.

To judge the fits, click any pixel of a panel or a map: a spectrum panel of the window then draws the fit
of that pixel over its spectrum, each line dashed, as "Fit" does, and its report area lists the maps'
values there, each velocity with the rest wavelength it is from. Both come from the maps, so nothing is
fitted again, and follow the point and its scan, in DN or DN / s and in any x unit. A pixel with no fit,
``quality`` 1, has no curve, nor has the mean spectrum of a region. Of several fits of a window, the last
added counts. To compare, press "Fit": your new fit shows until the point moves. "Clear" hides the maps'
curves in that viewer until the next "Fit every spectrum", and removing the dataset takes its curves
away. They come back with a saved session.

A script of your own that starts glue needs Python's ``if __name__ == "__main__":`` guard, as the
fits run in processes that import it.

.. _glue_solar_users_guide_iris_fit_functions:

**Choosing the line.** Each of these functions of the "Fit" tab is ready to fit, its starts from the
data, and keeps its own "Settings" in each viewer:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Function
     - For
   * - Gaussian + constant
     - most optically thin lines
   * - Two Gaussians + constant
     - a narrow core on a broad wing, or two peaks, as of Mg II k and h: both in emission or both in
       absorption, unless "Settings" bounds one amplitude above 0 and the other below. Line 1 is the
       bluer of two clear peaks. "Fit" tries several starts and keeps the closest fit. "Fit every spectrum"
       starts each spectrum once, from your fit, so a pixel's maps can be further off than "Fit"
       there, most often in absorption, even with ``quality`` 0. On a line that is one Gaussian, the
       second fits its noise. Each is centered within the fitted range and, at half maximum, from one
       sample to that range wide, unless "Settings" bounds its ``mean`` or ``stddev``: "Fit every
       spectrum" gives one that stops there ``quality`` 3
   * - Lorentzian + constant
     - a line with broad wings
   * - Moffat + constant
     - a line whose wings are between a Lorentzian's, at ``alpha`` 1, and a Gaussian's, at 100, the
       ends of its range unless "Settings" says otherwise. A line that is a Gaussian stops at 100, with
       ``quality`` 3 in "Fit every spectrum"
   * - Voigt + constant
     - a Lorentzian broadened by a Gaussian, ``fwhm_L`` and ``fwhm_G`` wide, such as by the
       instrument's profile, whose width you can fix in "Settings". Neither width goes below a tenth
       of a sample. It fits single spectra only: use the Moffat to fit every spectrum

glue's own "Gaussian" and "Polynomial" take no "Fit every spectrum".

.. _glue_solar_users_guide_iris_fit_settings:

**Building the model.** "Settings" on the "Fit" tab lists the components of the function picked, such
as a constant background and a Gaussian. Pick a Gaussian, a Lorentzian, a Moffat, a Voigt, or a
constant, linear or polynomial background (with its degree) and press "Add"; "Remove" drops one. Each
parameter has a start (blank: from the data), "Fixed", and a lower and an upper bound, either alone. Each
line has :ref:`its rest wavelength <glue_solar_users_guide_iris_fit_rest_wavelengths>` beside its name. A
line's parameter can be "Tied to" the same parameter of a line above it, or to the like one of a line
of another kind, such as a Gaussian's ``stddev`` to a Lorentzian's ``fwhm``. A tied amplitude or width
is that parameter times the ratio (blank: the same). A tied center is that line's plus the
separation, in the x unit. A tie to a tied line follows it, its separations adding up and its ratios
multiplying. For C II 1334.53 Å and its 1335.66 and 1335.71 Å blend:

1. Add two Gaussians and give ``mean_1`` the start 1334.53.
2. Tie ``mean_2`` to ``mean_1`` by 1.1300, and ``mean_3`` to ``mean_1`` by 1.1753.
3. Give each amplitude the lower bound 0, press "OK", drag over 1334.1 to 1336.2 Å and press "Fit".

The report under the button gives each parameter, then each line's ``center_i``, its ``velocity_i``
and the rest wavelength that is from, its ``fwhm_velocity_i`` and its ``integrated_intensity_i``, as
the maps of "Fit every spectrum" do. Each has its standard deviation, from the fit's covariance,
unless a fixed or tied parameter enters it or the covariance holds none. The report starts with "Not
converged", and why, where the fitter gave up: try another range, or give starts. The fit is drawn
over the spectrum in a darker shade of its color, with each line on the background dashed; "Clear"
removes them. Once the spectrum changes, as where the point moves, the curves go and the report,
which stays, says so, or the fit of "Fit every spectrum" there takes their place. A line without a
start begins at one of the most prominent peaks: emission peaks only where each such line's
amplitude has a lower bound of 0 or more, and absorption peaks only where each has an upper bound of
0 or less. One whose center has bounds begins within them. Each line then starts at its peak among
the samples nearer its center than any other line's, so give a blend's lines starts or ties. Lines
whose centers are tied are fitted twice, the second time from the centers the first fit found, and
the closer fit kept. A line on its own whose amplitude has no start and no bounds is fitted in
emission and in absorption, and the closer fit kept; how far each fit's center is from its start,
where you gave one, counts too. Give the amplitude a lower bound of 0 for emission alone. The fit
can be made with the x unit in a length, such as Å, or in ``km / s``, the starts, bounds and
separations then in it.

**Saving a model.** "Save…" in Settings writes the components and every start, "Fixed", bound, tie
and rest wavelength to a file, and "Open…" reads one back. Its values are in the x unit it was made in, its
rest wavelengths in Å.

**Mg II.** Mg II k and h are each double-peaked. Drag the Fit range over one line's core, about
±40 km / s, and fit "Two Gaussians + constant", or press "Mg II two peaks" in Settings, which keeps
both in emission. The model is then two Gaussians on a constant, one for each emission peak (k2v and
k2r, or h2v and h2r). Fit the other line in its own range. For the peaks' and line centers'
positions without a fit, use "IRIS: Mg II features…".

.. _glue_solar_users_guide_iris_fit_rest_wavelengths:

**Each line's rest wavelength.** The center of each line you fitted picks the rest wavelength its
velocity is from, in the report and then in every spectrum of the maps:

- the window's (see `Rest wavelength`_), for a center within 200 km / s of it and nearer it than any other
  main line of its ion, so that a second, shifted component of a line is measured from that line. For a
  neutral atom's line, such as O I 1355.5977 Å, whose components are not shifted so far, within 40 km / s;
- else that of the nearest main line: one of the window's ion within 200 km / s of the center, such as
  C II 1334.5326 Å in ``C II 1336`` or Mg II h in ``Mg II k 2796``, or another ion's within 50 km / s, such
  as O IV 1401.157 Å in ``Si IV 1403`` or C I 1355.8483 Å in ``O I 1356``. C II 1335.66 and 1335.71 Å are a
  blend, taken as the stronger, 1335.7079 Å;
- else the window's, as for a line that is not a main line.

"from" in the report says which one it is. To choose it yourself, press "Settings": beside each line, "Rest
wavelength [Å]" is "Automatic", as above, until you pick one of the window's main lines from its list or type
a wavelength. Press "OK", then "Fit" again; "Fit every spectrum" takes it from that fit. The other lines keep
theirs, but a line whose center is tied to it follows: at the same center it is measured from the same
wavelength, and at the separation of two main lines from the second. The choice is gray where the window has no
rest wavelength, and so no velocities. Choose where the center alone cannot tell a line from its neighbor:

- C II 1334.53 Å more than 130 km / s to the red, as in a flare, is taken for 1335.71 Å;
- Ni II 1393.33 and Fe II 1392.817 Å are taken for shifted components of Si IV 1393.76 Å;
- Fe XXI 1354.08 Å in ``O I 1356`` more than 50 km / s to the blue or 23 to the red, as in a flare, is taken
  for O I or C I;
- He I 10830.25 Å (in air) more than 40 km / s to the blue, as in an eruption, is taken for the weak line at
  10829.09 Å or for Si I 10827.09 Å. So is a second component of it more than 16 km / s to the blue: of the
  lines you fit, only the one nearest 10830.25 Å is measured from it, and another nearer 10829.09 Å from that one.

The maps keep the rest wavelengths of the fit they start from. "Fit" at another point picks those left
"Automatic" again, so its report can name another line than the maps do.

A rest wavelength set with "Set rest wavelength…" is that of the main line within 50 km / s of it, and the
other main lines move by as many Å, as the file's wavelengths are then off for them all. So does a main line
you choose, while any other wavelength is taken as you type it.

**Rest wavelength from a measured line.** Level 2 wavelengths can be off by up to about 20 km / s,
and the FUV and NUV drift apart. "IRIS: correct wavelength drift…" measures the offset and the drift of the
window you choose it on, and corrects a copy (:ref:`glue_solar_users_guide_iris_wavelength_drift`). Where it measures none, or to keep the data as they
are, measure the offset in a quicklook's spectrum panel, on a line nearly at rest: O I 1355.5977 Å for the FUV windows (C II, Si IV, O I), or Ni I 2799.47 Å in the Mg II k 2796
window for the NUV.

1. Tick the window's own layer, hidden at first, in glue's "Plot Layers" list: at the function "Mean", as the
   panel opens, it is the whole raster's mean spectrum.
2. On the "Fit" tab, pick "Gaussian + constant" and drag over the line: about 1355.4 to
   1355.8 Å for O I, or 2799.3 to 2799.65 Å for Ni I. Press "Fit".
3. Add the offset, the fitted center less the line's rest wavelength, to the rest wavelength of a
   line on the same detector, and set that with "Set rest wavelength…" on its window.

On OBSID 3824262996, O I fits at 1355.6172 Å (+4.30 km / s), so Si IV 1402.77 Å becomes
1402.789 Å. A saturated sample is only a lower bound. The fit leaves a sample out where all the
pixels it combines are saturated (for a Point, where it is), and says how many. It also notes the
wavelengths whose mean includes saturated pixels, biased low (see :ref:`Missing and saturated samples
<glue_solar_users_guide_iris_saturation>`).

.. _glue_solar_users_guide_iris_rest_wavelength:

Rest wavelength
---------------

The line maps, the Profile viewer's :ref:`Doppler velocity <glue_solar_users_guide_iris_velocity>`
and the cursor readout's velocity take a window's rest wavelength; a fit of several lines takes
:ref:`one for each <glue_solar_users_guide_iris_fit_rest_wavelengths>`. It is the one set with "Set rest
wavelength…" in the window's right-click menu. The dialog lists the main lines within the window and
takes a wavelength within the window, typed in Å; a blank one removes it. A script can set
``meta['rest_wavelength']``, in Å, too. With none set, it is:

- on IRIS data, the main IRIS line of the window's ion nearest the wavelength it is named for,
  within 1 Å. It is at its vacuum wavelength in irispy's line catalog: Mg II k 2796.352 Å in
  ``Mg II k 2796``, O I 1355.59767 Å in ``O I 1356``;
- on DKIST data, the ground-based line within its wavelengths. Of several, it is that of the ion its
  ``WAVEBAND`` names nearest its ``LINEWAV``: He I 10830.25011 Å in ``He I (1083.0 nm)``;
- on an SST cube, the ground-based line, in air, within its wavelengths. Of several, it is the one
  nearest its line core: Ca II K 3933.66 Å in a CHROMIS Ca II H and K cube;
- none without such a line, as for ``2832``.

The window's ``TWAVE`` is never taken: it is not the line's. The tooltip of the line maps' field
says where its wavelength comes from.

.. _glue_solar_users_guide_iris_line_ratio:

Line ratios
-----------

To map the electron density or the temperature from the ratio of two lines, such as O IV 1399.77
and 1401.16 Å:

1. Make the line moments of each line, with a narrow velocity range and continuum windows.
2. Select both maps in the data collection (:kbd:`Ctrl`-click, :kbd:`Cmd`-click on macOS) and
   choose "Line ratio diagnostic…".
3. Pick the numerator and the denominator, their ``intensity`` unless changed.
4. Give a ratio table, typed or with "Browse…", and the quantity's name: ``log n_e``, ``log T`` or
   one typed. Or tick "O IV 1399.8/1401.2 (CHIANTI, fiasco)" for ``log n_e`` from O IV.

The table is a text file of two columns, separated by spaces or commas, after an optional header
line and ``#`` comments. The first column is the quantity, such as log10 of the electron density in
cm⁻³. The second is the theoretical ratio there, monotonic in it, such as one computed with CHIANTI.
The maps' ratio is interpolated on the table. The result,
``<numerator> / <denominator> <name>``, holds ``ratio``, NaN where the denominator is not above 0 and
negative where the numerator is, as line maps can be, and the quantity, NaN where the ratio lies
outside the table's.

The O IV preset takes CHIANTI's ratio, which fiasco computes at the densities and the temperature
typed: 8 to 13 log cm⁻³ and log T 5.15 unless changed. Where that ratio turns, as it does near 13 at
log T 5.6 and above, the preset uses the longest range of densities over which it only rises or only
falls. A density past the turn has the ratio of one before it, which the preset gives instead. It needs fiasco, in the ``density`` extra
(see :ref:`Installing glue-solar <glue-solar-index>`);
without it, it is grayed out. On its first use, fiasco downloads and builds the CHIANTI database, a
few GB, in ``~/.fiasco``, while the status bar says so. Keep ``em`` and ``ip`` out of that folder's
path, as in a folder named emily or Temp, or the build finds no ions. If glue quits during the
build, delete the unfinished ``chianti_dbase.h5`` before the next use.

In glue's terminal, :func:`glue_solar.sources.line_ratio.line_ratio` and
:func:`glue_solar.sources.line_ratio.o_iv_density` make the same datasets.

.. _glue_solar_users_guide_iris_mg_features:

Mg II features
--------------

1. Select a raster window, or a stack of its scans, covering Mg II k or h, such as "Mg II k 2796",
   and choose "IRIS: Mg II features…".
2. Set the Doppler velocities searched, -40 to 40 km / s from each line unless changed, and tick
   the lines, k and h.
3. Press OK.

irispy's Mg II feature search, after Pereira et al. (2013), finds each line's center, k3 or h3, at
its central reversal, and its blue and red emission peaks, k2v and k2r or h2v and h2r, the highest
within 50 km / s on either side of the center. The result, ``<label> Mg II features``, has for each
feature:

- ``<feature>_velocity``, in km / s from the line's rest wavelength, on the wavelength scale of the data, which
  "IRIS: correct wavelength drift…" corrects (:ref:`glue_solar_users_guide_iris_wavelength_drift`);
- ``<feature>_intensity``, in DN / s.

A feature is NaN where none is found, or where a sample searched is missing or saturated;
``k saturated`` and ``h saturated`` are 1 at those saturated pixels.

The velocities are from 2796.352 Å for k and 2803.53 Å for h. A rest wavelength set on the window,
such as Mg II k corrected by a fit of Ni I 2799.47 Å, is taken as k's, and h moves with it. One
more than 1 Å from 2796.352 Å, such as Mg II h's, is refused: clear it first.

In glue's terminal, :func:`glue_solar.sources.mg_features.mg_features` makes the same dataset.

.. _glue_solar_users_guide_iris_bursts:

UV bursts
---------

1. Select a raster window covering Si IV 1402.77 Å, such as "Si IV 1403", a stack of its scans, or
   a 1400 Å slit-jaw image, and choose "IRIS: detect UV bursts…".
2. Change the parameters if you need to, and press OK.

Two datasets are added. ``<label> bursts`` is a map of the bursts' labels, 0 outside them and 1 to N
for N bursts, which opens in an Image viewer. ``<label> burst events`` is a table with a row a
burst. Drag the table onto a Table viewer: click a column's header to sort by it, and type in the
search box, such as ``T17:2`` for the bursts from 17:20 to 17:29. Or plot it in a Scatter viewer,
such as ``time`` against ``intensity``, or ``coordinate.Tx`` against ``coordinate.Ty``.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * -
     - Raster window
     - Slit-jaw image
   * - Method
     - irispy's Si IV burst search, after Young et al. (2018)
     - irispy's search for bright events in an image
   * - A burst pixel
     - The mean over the velocities, ±50 km / s of Si IV 1402.77 Å, in DN / s, reaches the threshold,
       but stays below 10 times their median, a particle-hit test ("off" turns it off). The threshold is
       for a pixel of the window, so data summed by 2 need twice that of data not summed. Left blank, it
       is irispy's default, 500 DN / s for data summed by 2 in wavelength on 2013-10-22, scaled by the
       window's summing and by the effective area at its date.
     - 10 standard deviations above its frame's median, unless changed.
   * - A burst
     - Pixels that touch, diagonally too; on a sit-and-stare raster, in time too.
     - Pixels that touch within a frame, diagonally too, 2 or more unless changed.
   * - Table columns
     - ``label``, ``scan``, of a stack, and ``n_pixels``; the ``step``, ``slit_row``, ``time``,
       ``coordinate.Tx``, ``coordinate.Ty`` and ``intensity`` of its brightest pixel
     - ``label``, ``frame``, ``n_pixels`` and ``threshold``; the ``y``, ``x``, ``time``,
       ``coordinate.Tx``, ``coordinate.Ty`` and ``intensity`` of its brightest pixel

On a slit-jaw image, 10 standard deviations are a quick look: on active-region data they find bursts
in every frame, and Young et al. (2018) recommend a threshold chosen for each observation. A
slit-jaw image with its :ref:`dust removed <glue_solar_users_guide_iris_calibration>` works too. The
table's coordinates follow :ref:`"IRIS: shift pointing…" <glue_solar_users_guide_iris_pointing>`.

In glue's terminal, :func:`glue_solar.sources.bursts.si_iv_bursts` and
:func:`glue_solar.sources.bursts.sji_bursts` make the same datasets.
