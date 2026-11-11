# IRIS and Glue work plan

This plan drives glue-solar, with the irispy and glue work it needs, toward an IRIS quicklook in Glue covering what SolarSoft's CRISPEX offers. The plan and `IRIS_PLAN_PROTOTYPES/` live on glue-solar's pushed branch `plan`, one commit on top of `main` that is amended, rebased onto `main` and force-pushed as either changes; it is never merged or opened as a PR, and it lists open work only. Each item is one glue-solar PR on a branch from `main` without the plan or prototypes, opened as a draft and marked ready and merged once CI passes (user, 2026-09-30); irispy, glue, glue-qt and astropy work stays drafts or the user's fork, on the user's direction.

## How to use this plan

- Start at [Current state](#current-state) and refresh PR states with `gh`.
- Pick an open item in Current state's order; read its done-when and Depends.
- Trace the code on `main` before writing or porting a prototype; this plan overrides prototypes.
- Stage named files only.
- When an item's PR merges, delete the item and its key from other items' Depends and the checklist; the PR and git history keep the record, so Current state gets no line. Say "on main", not "released".
- Versions, environments, data, worktrees, archives, hand checks and tooling are in [IRIS_PLAN_PROTOTYPES/OPERATIONS.md](IRIS_PLAN_PROTOTYPES/OPERATIONS.md), by machine. The workaround register is [WORKAROUNDS.rst](WORKAROUNDS.rst) here (D117).

## Scope

In scope:

- The CRISPEX and IRIS-SolarSoft features from the user's 2026-09-30 review: 'keep' ones were M1 to M3 items (fitting M4), 'later' ones L items, and those already on main or in Glue have none.
- CRISPEX (and `iris_xfiles` for discovery) is the behavior reference; it has no license, so no code is ported.
- Features only other missions need come after IRIS's.

Out of scope:

- Level-3 FITS writing, EIS, the detector mosaic (needs Level 1), and OBS XML and pipeline-log viewers.
- Level-3 input, the IRIS-SST database's Level 3 CRISPEX files included: SST data are SSTRED SOLARNET cubes opened as FITS, large and not co-aligned to IRIS.
- The IRIS-9 tutorial and its event-finding workflow, and online context and search (GOES, AIA, HMI, SWPC, HCR, IRIS search).
- Reference spectra and AIA blink: AIA and Hinode cubes are imaging only, like SJIs (D101 for their quicklook panels).
- PostScript, IDL and legacy CRISPEX formats: images export in normal formats, derived data as FITS or ECSV.
- SST-only inputs, simulation cubes and IDL details Glue replaces.

## Current state

**Resume here (2026-12-24).** Main is at a32af19. glue-solar pins irispy main f058705 (D91); irispy main is at 6dc36a9, and the pin moves to it without waiting for irispy's gWCS port (D106). Open, in order: the astropy 8.1 PR, with the release candidate as its floor (`wp0-release-tracking`); the pin move (`wp10-follow-irispy`); the faults (`wp0-q-faults`); the path tools' move (`wp0-q-moves`); IRIS rasters on irispy's gWCS, with what moves into irispy (`wp10-irispy-gwcs`); then M4: the upstream queue that retires glue-solar's patches ([UPSTREAM_TRACKER.md](UPSTREAM_TRACKER.md)). glue-solar installs from git alone until M4 (D91).


**Next.** The astropy 8.1 PR goes first: it merges once it passes on the release candidate. The pin move is next: three observations and some of the faults wait for it. The faults that wait for nothing go beside both, on one PR, a commit each (D112). How items run: an implementer, a review and a fix pass (`IRIS_PLAN_PROTOTYPES/plan_tooling/plan-item-workflow.js`), every probe and test on the Linux machine under a 24 GB memory scope (systemd-run); branches made beside each other are merged and suite-run together before their PRs, which go one at a time. CI's core job runs with coverage on four xdist workers, several times slower than local runs: keep test fits small and waits at 60 s. A batch of irispy merges gets one follow-irispy PR (D91).

**Waiting on the user.** The answers owed upstream, the user's own work, then the checks by hand.

- Answers owed on open threads (their texts: UPSTREAM_TRACKER.md, 'Issues, comments and the email'):
  - astropy #20919: the `tab.c` fix emailed to WCSLIB's author, which the thread waits for, and a line on the issue saying whether astropy 8.1's release candidate still crashes.
  - astropy #19174: the thread test's result on astropy's development version, which the thread asks for.
  - glue-qt #68: an answer on the Dock icon's label, after a look on the Linux desktop and one on a Mac, then its one rebase, a force-push to a live PR (`wp0-qt68-macos-pass`).
  - glue #2596: a comment asking whether glue still wants a spectrum at a point in the Profile viewer, and the date by which no answer closes it with #2601 and glue-qt #70 (`wp0-upstream`).
  - glue-qt #69: closing it, with a line saying glue-qt #77 made its fixes.
- The user's own work: each upstream PR read and run before it is marked ready (D114); irispy #394 and #395, which `wp10-irispy-gwcs` waits for; the memory budget's limit, once its probe has a number (`wp10-memory-budget`).
- Checks by hand, which no headless probe can make; their steps are in OPERATIONS.md under 'Hand checks, by machine':
  - One sitting on the Linux machine, now: linking, sessions, the AIA and SOT panels, DKIST and SST, the fitting in the GUI, a blink's edge cases, two guide recipes and glue-qt #68's fonts and icons.
  - One sitting on the Mac, at the app's last rebuild (`wp0-release-tracking`): the app built, installed and checked, the browser's messages and the loading guide's two screenshots remade, a quit while an analysis runs, an install from nothing and `wp0-qt68-macos-pass`.
  - On a Windows machine: an install from nothing, and by eye what CI skips there (the Point window's columns, the layout of two restored quicklooks).
  - Not possible yet: IRIS with DKIST and with SST data on a co-observed pair, which no machine here has.

**Waiting on others.** astropy 8.1.0's release, at which the floor moves from the release candidate to it; a pytest release fixing #15287; a gwcs release fixing #782; conda-forge builds of astropy 8.1.0, and of pyqt6 and dkist at main's floors, for the macOS recipe (all `wp0-release-tracking`); glue's answer on #2596 (`wp0-upstream`).

## Tried and dropped

What was attempted and did not stay, so it is not tried again without a new reason. One line each; the decision or PR has the detail.

- **Linking IRIS rasters through irispy's gWCS alone.** Its inverse takes the raster step from the time, which glue's links cannot give: the rasters go on it with links by place (D106, `wp10-irispy-gwcs`). The user's gWCS raster drafts irispy #182, #360 and #368 were closed unmerged; #394 and #395 carry the port on.
- **Waiting for irispy's gWCS port before the pin moves.** Dropped (user, 2026-12-23): the pin follows irispy main (D106). Branch `follow-irispy-main` gets no PR (`wp10-irispy-gwcs` says what it is kept for).
- **Sending every fork branch upstream.** Replaced (D118) by a short queue of PRs that retire glue-solar's patches, the other branches held on the fork (`wp0-upstream`).
- **+Inf for saturated samples.** Reversed: they keep their stored value, 16182 DN, with irispy's mask (D85).
- **Line groups.** Dropped for irispy's documented lines and 'Lines in this range…' (D96).
- **Zoom 1:1** and a second axes control. Removed; View → Hide axes is the one control (D71).
- **Dropping sessions.** Considered; sessions stay, restored by re-running the quicklook's recipe (D81, D83). Sessions of older glue-solar need not open (D69).
- **Baseline and floor envs, older releases.** Replaced by one env of the latest releases and no code for older ones (D104).
- **Porting glue #2596 and glue-qt #70 for row and column cuts.** Not done: they are `SliceSubsetState`s following the point.
- **A jdaviz-style fitting panel**, and explicit emission or absorption, ties to any line and an editable degree in the model builder. Not worth adding (D86, D99).
- **A frame cache for DKIST.** Refused after profiling: every cost was CPU (D103).
- **Re-implementing WCSLIB's -TAB inverse.** Never; SST's own inverse is the one exception (D54). Fixing it in WCSLIB's `tab.c`, by an email to its author, was dropped too (user, 2026-12-24): IRIS rasters move to irispy's gWCS (D106), and SST's larger tables keep WCSLIB's slow inverse.
- **The loader's gzip-to-bytes step.** Dropped (#329), accepting about a 3x peak while a gzipped SJI opens (D95).
- **Linking all overlapping data automatically**, multi-instrument links and Level 3 input. Not planned (D101; Level 3 input under Scope).
- **A matplotlib-free WCSAxes core.** Prototyped (branches on the user's astropy fork); raised with astropy in person and not tracked here (D89).
- **Upstream drafts closed unmerged:** glue #2248 (Profile on WCSAxes; #2596 and #2601 replace it, parked), glue #2595 (WCS autolink; the fork branches that replace it are named in UPSTREAM_TRACKER.md), dkist #762 (vectorised `VaryingCelestialTransform`; a successor is first of dkist's PRs), astropy #19930 (partial world inputs), ndcube #944 and #967. glue #2592 is no longer needed.
- **Retiring the WCS locks after "20 unlocked runs with 0 crashes".** Too weak: astropy main corrupts -TAB results silently under threads (astropy#19174). The locks stay until its fix (D73).
- **SST13**, a cold sit-and-stare reading its whole raster file in the browser. No action.
- **The audits' internal changes.** Declined on 2026-10-17 (D90); reopened by the user on 2026-11-11 as milestone Q.
- **Removing six tests the test review of 2026-10-31 called redundant.** Refuted by mutation, so they stay: `test_light_curves_at_the_point`'s last block, `test_frames_and_movies_save_what_save_plot_saves`'s cancel block, the `__wrapped__` pins of `test_the_link_patches_hold_the_wcs_lock`, `test_a_draw_queued_as_the_test_returns_runs_on_a_live_application`, the `(1, 2, 3)` case of `test_a_rebinned_windows_radiance_is_its_radiance_rebinned` and the `drift0` case of `test_a_path_diagram_of_a_stokes_cube_labels_its_wavelength_alone`.
- **"Analyses use scan 0's wavelengths for a stack" as a bug.** Checked on six real observations (2,725 raster files, 2026-11-11): every scan shares one grid, so no numbers were wrong; a stack whose scans differ is refused where it is made (D112).
- **A release before M4**, on PyPI soon after the pin move or as a tagged pre-release from git. Not taken (user, 2026-12-24): git alone until M4 (D91).
- **A saver patch here for the units of derived attributes in sessions.** Not taken (user, 2026-12-24): plain glue would no longer open sessions saved with it; a known-issues line and a glue PR instead (`wp0-q-faults`).

## Decisions

Settled by the user; reopen only with the user. One line each. These are the decisions the rest of this branch still cites, and the standing rules; main cites none. A decision that only described a feature main has is gone from here: the user guide, the code and its tests hold it.

- **D1:** Keep `link_hpc`, the exact per-frame spatial link between IRIS datasets, each linked to the first (a star); pair by physical type; no SJI world-time link; no equal-hop paths with different values; 'Open quicklook' starts ticked and the browser skips glue's autolinker.
- **D2:** Build in glue-solar and irispy first via glue's public registries; nothing waits for an upstream release; upstream work is M4; workarounds switch on a behavior probe, never a version.
- **D3:** Arcsec and Å on `_GlueWCS` IRIS data; sunpy Maps keep glue's plain astropy WCS and link to IRIS on request (D101).
- **D4:** Analysis products are dataset `layer_action`s adding Data and links without a viewer; derived maps use `_GlueWCS(SlicedLowLevelWCS(raw_wcs, slices))`; a per-sample expression of one dataset is a glue derived component.
- **D12:** -200 and -199 are missing, in AIA cutouts too; negatives are data; stored masks are uint8; saturation per D85.
- **D13:** Sessions add the Quantity saver only if none exists, save `_GlueWCS` via `__gluestate__`, never replace glue's `VisualAttributes` serialization globally, and save added components as 1-D vectors.
- **D18:** Do not re-implement glue: configure, default, document or call glue's API first.
- **D30:** 'Hide axes' hides the whole axes, with no pixel-coordinate ticks instead; on rolled views each axis label stays with its own coordinate's ticks.
- **D31:** IRIS world values reach glue in Å and arcsec, high-level objects included, with glue's and WCSAxes' text precision (the readout's is fixed); -TAB round trips hold to the wrapped WCS's own error.
- **D32:** Lazy loading: raw int16 through irispy's memmap view; gzipped SJIs held as raw int16 in RAM; the mask is a glue derived component; the quicklook's spectrum never computes whole-cube profiles; the lazy loaders raise the open-file soft limit.
- **D33:** Lazy color limits count raw codes exactly over up to 512 MiB of planes per window, within 1 % of the eager 99.5 % limits; the memory budget is the peak growth of anonymous memory (`RssAnon`, which leaves out a memory map's pages) over the no-viewer post-import baseline on the largest local stack, under a limit the user sets from a first measurement (`wp10-memory-budget`).
- **D34:** The GitHub wiki stays off; its history is `glue-solar-wiki-20261001.bundle`, on the Linux machine only (OPERATIONS.md).
- **D35:** Every sunpy colormap is listed, with glue-qt's colormap icons drawn once per colormap and width until glue-qt caches them.
- **D39:** A region on a quicklook's slit-jaw image reaches other data at the pointing of the frame shown when drawn; wavelength, time and point lines go on the quicklook's own panels only; the time line snaps to the nearest step; Follow/lock is on every Image viewer, belongs to the point group and stays at Clear point; D/F move the time master, A/S step wavelength sliders, Space plays the time master's looped slider; quicklook panels get glue-qt's Tab and Backspace.
- **D50:** The color bar stays right of the image, ticks only; frame and movie export stays at 10 frames per second; the saturation recipe reads HISTORY in glue's terminal.
- **D54:** irispy fixes are draft PRs on LM-SAL/irispy from origin/main with a test and a changelog fragment; the user reviews and merges, and the gWCS raster work is the user's (irispy #394 and #395 carry the port on, D106); WCSLIB is never re-implemented, the slow raster world-to-pixel accepted until the rasters are on irispy's gWCS (D106), with one exception: the SST loader inverts its coordinates itself, wcslib for larger tables; glue-solar fills NaN itself. Once linked, an SST region or point reaches IRIS data at the scan nearest each IRIS frame's time and the line core; the cavity-error lookup is its own component.
- **D56:** Qt 6: glue-solar depends on PyQt6 (glue-qt without its PyQt5 extra), refuses Qt 5 at import, and does not test PyQt5.
- **D57:** `calculate_moments` takes a km/s `velocity_range` (default ±107 km/s), `calculate_red_blue_asymmetry` has `spline_degree`, a continuum costs one irispy call per slab.
- **D69:** glue-solar is unreleased, so sessions saved by older glue-solar need not open: no back-compat patches or aliases.
- **D70:** SST cubes answer glue's sampled color-limit statistics from 16 planes of 25 rows and columns, tracked under R32 until glue samples cheaply itself.
- **D71:** Every quicklook opens its image panels with the axes hidden; View → Hide axes on any quicklook image panel is the one axes control.
- **D72:** The choice review of #100-#232: every PROVISIONAL not changed stands; the analyses keep DN/s in float64; the mean spectrum leaves saturated samples out and counts them; calibration takes rebinned windows; menu help stays as tooltips; the cavity error stays in nm; the app has its own icon; every patch or override on main has a register entry with its upstream route, updated by the PR that adds or retires it.
- **D73:** After the audit of #226-#235: an SST point reaches linked IRIS data through the widened `_to_linked_pixel_coords` patch; the WCS locks around glue's `world2pixel_single_axis` and `_to_linked_pixel_coords` are lock-only wrappers installed whatever the probes say, retiring with astropy #19174's fix only; an SST cube's WCS has its own `RLock`; 'Glue Session including data' failing on SST cubes and lazy IRIS windows is documented, not a defect.
- **D81:** Sessions stay; fitting: one fitter per Profile viewer as a glue-solar stopgap (#287), the glue-qt fix on a branch of the user's fork; since #314 a component list in the IRIS fitter's own Settings replaces the check boxes and 'Number of lines'.
- **D82:** User (2026-10-16): keep the plan concise and the code lean; port CRISPEX's ideas to glue better, faster, sleeker and nicer, not one to one; the plan keeps rules and open items only, and items with nothing to do are dropped.
- **D83:** A session restores a quicklook by re-running `quicklook()` from a saved recipe (#301); 'Restore last session' stays; the user guide is task pages.
- **D85:** Saturated samples show everywhere (images, spectra, light curves) at their stored value, 16182 DN or its DN / s, not +Inf; irispy keeps the value and marks saturation in its mask (irispy #239; #308).
- **D86:** Units print as astropy's default (`str(unit)` and WCS `world_axis_units`' VOUnit), with no code overriding astropy's unit formatting anywhere; fitting goes through models composed in glue's Fit tab and fitted over the window with `parallel_fit_dask` (#313, #314); no jdaviz-style fitting panel.
- **D87:** Fits leave saturated samples out and say how many (the window fit and irispy too); a rebinned bin is saturated only when all its samples are; a profile combining several pixels leaves a wavelength out only where every pixel it combines is saturated, noting the biased ones.
- **D89:** No PR to glue, glue-qt or astropy until the glue-solar work is done; what is then upstreamed and what stays is D118's (UPSTREAM_REVIEW.md, `wp0-upstream`), every report candidate and perf finding re-verified first; smaller ports go on fork branches meanwhile; the matplotlib-free WCSAxes core is raised with astropy in person and not tracked here.
- **D90:** Do all the polish (#316, #319, #321-#323, #326), one light-curves entry against Time and one path tool on IRIS viewers; keep Loop, Blink and Follow/lock (upstream candidates), the browser, every colormap and gamma stretch, and every analysis, quicklook and tool extra; none of the audits' internal changes.
- **D91:** glue-solar depends on irispy's git main (Python ≥ 3.13) and calls its API directly, with no probe for what main has. While irispy changes in batches it is pinned at a commit glue-solar is tested with, and a 'follow irispy' PR moves the pin with glue-solar's fixes after each batch, so an irispy merge never turns CI red; once irispy settles, glue-solar tracks its git main unpinned again. PyPI releases of glue-solar and irispy wait for M4.
- **D95:** #329 drops the loader's gzip step, accepting about a 3x transient peak while a gzipped SJI opens; the lasting cure is astropy's `_array_from_file` viewing a `BytesIO` (a fork branch, `wp0-upstream`).
- **D96:** The main lines are irispy's documented ones (`get_lines(main_only=True)`, 25 lines), Mg II k and h named by glue-solar, a window of several lines taking its own ion's line nearest its name (#330); line groups are dropped; 'Lines in this range…' (#332) is irispy's ranked query for the quiet Sun, an active region or a flare.
- **D97:** SST cubes and other non-IRIS data link to each other without IRIS data ('Link helioprojective coordinates' anchors on the first helioprojective dataset); 'Link points across cubes' is on by default (#337); 'Lines in this range…' offers coronal or photospheric abundances; gzipped rasters are inflated once, by an irispy fix first (#345); IRIS-only wording on shared features was fixed (#333).
- **D98:** SST spectrum and light-curve panels refit their y range only while showing the last fit's range or Home's (#343); IRIS fits draw in a darker shade of the layer's color, 1.5 times its width (#335); 'Lines in this range…' lists its lines with check boxes, per viewer and not saved (#338); the IRIS fitter's Settings get an 'Mg II two peaks' preset (#334).
- **D99:** A path's vertices can be typed (#341); the model builder gets Save and Open of a model (#340); explicit emission or absorption, ties to any line and an editable degree are not worth adding.
- **D101:** An IRIS observation's own data link as the browser and quicklook load them (D1), its aligned AIA cutouts and Hinode/SOT cubes too (user, 2026-11-18): a quicklook lists each in the Panels list under 'AIA' or 'SOT', unticked, and makes it a panel once ticked, which marks the raster's point, draws the raster overlays and moves the point at a Pixel click. All other data (SST cubes, maps, another observation's cutouts and cubes, files opened) link only on request, through 'Link helioprojective coordinates', to whatever they can be linked to, IRIS loaded or not, never as data load or a quicklook opens; no automatic linking of all overlapping data.
- **D102:** DKIST loader: glue gets its own APE-14 coords, the world axes reordered to glue's one-per-pixel-axis order and longitude and latitude wrapped to ±180°; a slit raster's step axis is longitude when it scans and time when it is sit-and-stare; glue's WCS autolinker gets a probe-gated patch of its general path; DKIST datasets link to each other through glue's WCSLink and to IRIS through 'Link helioprojective coordinates' with time links; a VBI mosaic opens one Data per tile, linked to the centre tile, as layers of one Image viewer; an IRIS point reaches a DKIST raster with repeats or measurements by slit position too, nothing past half a step (user, 2026-10-28).
- **D103:** After profiling the six complete DKIST datasets (every cost is CPU): no frame cache; GlueWCS keeps its last 64 coordinate calls, DKIST data read only the file tiles a view touches, an Image buffer reads only the pixels glue samples (#383); a DKIST point profile is taken at the viewer's current Stokes, repeat and measurement; the quicklook shows a Cryo-NIRSP measurement axis as a slider; spectrograph quicklook maps are drawn as IRIS's; dkist's one-sided `Ravel` clip and out-of-range inverse are worked around in GlueWCS, with dkist reports drafted; a mosaic's tiles keep their links; DKIST data keep up to 4096 FITS files open; CARJML's remaining cost goes to glue as reports.
- **D104:** glue-solar follows the latest release of every package it imports: each dependency floor is its latest release, raised as new ones come out (`wp0-release-tracking`); one env of the latest releases replaces the baseline and floor envs; no code for older releases (#382). While a release main needs is pending, a floor may be its release candidate, moved to the release when it is out (user, 2026-12-24).
- **D105:** 'Quicklook…' on a ViSP or Cryo-NIRSP spectrograph dataset adds a loaded context imager observed at the same time over the same field, as IRIS's quicklook adds slit-jaw images; a VBI mosaic shows all its tiles; the raster and the imager follow each other both ways in time; the imager panel draws the raster's current slit and the shared point (#387).
- **D106:** IRIS rasters reach glue on irispy's gWCS once irispy #394 is on irispy main, linked by place as DKIST rasters are, in place of each raster's FITS -TAB WCS (user, 2026-12-24, reversing the choice of the -TAB WCS; `wp10-irispy-gwcs`): that gWCS's inverse alone takes the raster step from the time, which glue's links cannot give. Until then glue gets the -TAB WCS, and the pin moves without waiting for the port (#368, closed unmerged; #394 and #395 carry it on) (user, 2026-12-23).
- **D107:** DKIST's lines come from glue-solar's `GROUND_LINES` table (named for the ground-based telescopes since SST cubes take it too, #399), in vacuum or air as the data's spectral axis is; full-Stokes DKIST data scale Q, U and V by their noise level, I by its percentiles; a DL-NIRSP integral-field mosaic is viewed as linked tiles in one Image viewer with a spectrum at the point.
- **D108:** A DKIST mosaic (DL-NIRSP's and VBI's) also gets a stitched image by reproject: a 'Mosaic…' action reprojects the tiles at the viewer's current wavelength, Stokes and frame into one 2-D image, a new dataset linked by 'Link helioprojective coordinates' (#391); reproject is a dependency at its latest release.
- **D112:** Milestone Q (user, 2026-11-11): its items go on one PR, a commit each; a stack whose scans' wavelength axes differ is refused where it is made (finding 12); of finding 17's moves, the DKIST actions leave `sources/iris.py` and the DKIST `GlueWCS` is renamed now, and the split of `sources/loaders/iris.py` waits for the rasters' move to irispy's gWCS (user, 2026-12-24); the plan branch is one commit on main with its earlier history discarded, and the wiki bundle and the WCSAxes study stay on the Linux machine only.
- **D113:** No code that only guards against an upstream change that has not happened (user, 2026-11-11): much of glue-solar's patching will need updating when glue, glue-qt, astropy or irispy move, and it is updated then. The existing probes stay (D2); no new probe halves, fallbacks or switches for fixes upstream might make.
- **D114:** Upstream PRs (user, 2026-11-12): each is concise, correct and easy for a human maintainer to review, so one purpose, the smallest diff, one commit and a test that fails without the fix, and larger branches are split, into PRs of about 60 lines where they can be; no commit message, PR body or plan file carries a Claude session link; a branch is rebased onto its upstream's main when its PR opens and while it is open, and held branches are left as they are; at most three PRs are open in glue and two in glue-qt, a new one opening only as one is merged or closed, each read and run by the user before it is marked ready (user, 2026-12-24); UPSTREAM_TRACKER.md records each branch, its PR and whether it merged. glue-solar's own main keeps the trailers its commits of 2026-09-29 to 2026-10-10 carry: rewriting it was weighed and left (a ruleset forbids force-pushes, GitHub's PR pages would keep the old commits, and 351 merges would lose their signature).
- **D117:** (user, 2026-11-19) main's docs say what glue-solar does now, concisely and simply: no history, and nothing about other packages unless the reader needs it. The developer guide is for adding features and loaders. Upstream work and package building are handled on this branch: the workaround register, the manual checks and the macOS app's recipe live here.
- **D118:** (user, 2026-12-23) Upstream work aims to retire glue-solar's patches: a PR goes upstream if it deletes a patch, a probe or a known-issues line here, or fixes a crash or a wrong value on the upstream's own main; every other fork branch is held on the fork and not opened (`wp0-upstream`, UPSTREAM_TRACKER.md).
- **D119:** (user, 2026-12-24) glue-solar code that needs nothing from glue moves into irispy where it can, built on irispy's gWCS rewrite and not ported onto the reader that rewrite replaces (`wp10-irispy-gwcs`).

## Milestones

A milestone is done when it has no items left.

- **Q: quality.** The faults (`wp0-q-faults`), and the findings left of the code review of 2026-11-11 ([CODE_REVIEW.md](CODE_REVIEW.md)): structure and readability. On the user's direction, which reopens D90's 'none of the audits' internal changes'.
- **M1: navigation and spectral parity.**
- **L: Later.** Deferred by the user; not a gate. Deferred without an item: light curves of the quicklook's AIA and SOT panels, a zoom of a new one to the raster's field and 'Quicklook…' on an AIA or SOT cube (D101); whisker polish, CRISPEX entry keywords, a SPECTFILE-style mean-spectrum reference and scripting beyond #77's recipe.
- **M4: upstreaming.** Upstream work aims to retire glue-solar's patches (D118): a short queue of small PRs, each chosen because it deletes code or a known issue here, the other branches held on the fork (`wp0-upstream`). A release with a fix retires its workaround. PyPI releases of glue-solar and irispy wait for it (D91): a first one then needs irispy on PyPI at a version main runs on, as PyPI refuses a dependency given as a git URL, the hand checks, a tag, the repository's first, which CI's `publish` job uploads, and `CHANGELOG.rst` built from `changelog/`'s fragments.

### Checklist by milestone

**Q**
- WP0: `wp0-q-faults`, `wp0-q-moves`

**M1**
- WP0: `wp0-release-tracking`
- WP10: `wp10-follow-irispy`, `wp10-irispy-gwcs`, `wp10-memory-budget`

**Later**
- WP0: `wp0-qt68-macos-pass`
- WP10: `wp10-ndcube-reader`

**M4**
- WP0: `wp0-upstream`

## Work packages

### WP0: Upstream integration, reviews and releases

Upstream work in glue, glue-qt, irispy, astropy and dkist that retires the workarounds in `glue_solar/glue_patches.py` and the loaders, the reviews of main, and release tracking.

**Q**

Finding numbers are CODE_REVIEW.md's. Each fix has a test that fails on main before it. The faults of `wp0-q-faults` go on one PR, a commit each, and so do the moves of `wp0-q-moves` (D112).

- [ ] **Q** `wp0-q-faults`: the faults that make glue-solar show a wrong number, select the wrong data or stop. Each line goes from here when its fix is on main. Done when each is on main, or dropped on the user's word.
  - A click on a stack's slit-jaw image past scan 0's field returns no match: `describe.sji_to_raster` looks in the scan nearest the frame's time first.
  - 'Current exposure' marks from an exposure's middle to one exposure later, as irispy's times are midpoints: `Coordinator._mark` marks half an exposure either side (two tests pin the late range), and `_sync` reads a DKIST dataset's exposure at the viewer's repeat and measurement, not at the first.
  - 'IRIS: subtract mean spectrum' works in DN, so where the exposure time changes it shows the exposure, not the brightness: work in DN / s.
  - After 'IRIS: shift pointing…' an open slit-jaw light curve keeps its old values, as `_PointCurves.refresh` returns while the raster pixel is unchanged: `Coordinator.place_again` makes the curves read again.
  - 'Save frames or movie' on a panel that another panel leads in time names each file by the frame it asked for, whatever frame the time sync left shown: end with a message when they differ.
  - The Fit tab says 'Converged' for a fit that did not converge: `GaussianConstantFitter.summarize` says 'Not converged', with the fitter's reason.
  - 'Fit every spectrum' fits spectra with fewer usable samples than the Profile fit accepts: the same minimum in both, no stricter, or the guide's own example goes blank.
  - A subset exported to FITS keeps every pixel of an unsigned component, as `glue_patches.export_fits` blanks floats and signed integers only: a cast to float covers 16 bits and wider, a `SUBSET` image every type.
  - An exported analysis map has no step times and none of its analysis's settings (`sources/iris.export_iris_fits`): the settings as `HISTORY` cards, then the step times.
  - The line ratio's grid check (`line_ratio._same_grid`) gives the WCS its pixel indices in NumPy's order and compares world values by a relative tolerance, loose near 360°: the WCS's order, an absolute tolerance, and the axes' units compared too.
  - A partly downloaded DKIST dataset shows Stokes Q, U and V flat, as `DKISTData`'s noise sample takes frames whose files are missing: sample the frames present.
  - An SST Stokes cube loaded before a plain cube, or a cube before a map, raises inside glue's link suggestions, and DKIST data loaded after them get none: `glue_patches.wcs_link_init` turns glue's `ValueError` or `IndexError` there into a refused link.
  - The link test (`passes`, in `wcs_link_init`) ignores what the reverse transformation returns, so a pair links on a reverse that is all NaN: require finite values back.
  - A removed dataset's rows stay in the Panels list, and a tick on one fails and then blocks every later change: `open_window` skips them, left unticked and gray.
  - Quitting with 'Per-frame limits' on in a plain Image viewer can replace the kept last session with one that does not open: keep the previous one when the new one would not restore.
  - A background run that outlives its glue window (Reset Session, Open Session, 'Restore last session') raises into the deleted window: it adds nothing, and 'Fit every spectrum' is cancelled with its window.
  - A raster file and its gzipped copy in one folder load as two scans: `loaders/scan.py` keys a scan by its name without `.gz`.
  - A VBI tile drawn over a ViSP map reads every combination of the pixel indices glue samples (`_Files.read`), far more than it returns: read what the sampled pixels need. The slit-jaw burst finder gives irispy every frame in one call (`sources/bursts.py`): slabs of frames.
  - 'Light curves at the point' are in DN, so they step where the exposure time changes: DN / s always (two tests pin DN).
  - After glue's 'None/Create New', or a delete of the point's subset, a Pixel click makes a new subset and no longer moves the point: it always moves the point, one condition of `QuicklookImageViewer._edit_point` dropped, which a test pins and Follow/lock shares.
  - 'Stack sequential raster scans' is unticked by default, and a repeated raster loaded unstacked freezes glue as its scans link: ticked by default (six test cases change), after the stack-click fix above; glue's `perf-g3-batch-link-removal` and `perf-discover-links` stay queued for the unstacked case (the tracker).
  - A saved session drops the unit of every derived attribute: a known-issues line in the user guide; the fix is glue's (the tracker).
  - Rebinning gives a wrong DN / s where a bin mixes exposure times and has missing samples: the rate from the exposures of the samples present, the stored DN left alone. A bin with some saturated samples is not marked (D87): a guide sentence.
  - A time slider moved in a second viewer of the dataset that leads the time moves that viewer alone, though it says it leads: the leader's viewers move together (three pinned tests change).
  - The slit-jaw light curve of a sit-and-stare reads the slit's shadow: its label says it is read under the slit, with no sample beside it and no offset.
  - A fit's model and a line ratio's curve are kept nowhere once made, so an export cannot write them: each result keeps a text record of what made it (the model as astropy prints it, with its ties and bounds; the curve's name and points), written as `HISTORY` beside the settings; it is not read back.
  - A quit after an analysis whose results take the kept session past 1 MB shows a red 'Error' box: an information box that says the session was not kept and how to keep the work (File → Export Session); the limit stays, and the error box stays for a save that fails (two tests and `saving.rst` change).
  - A failure inside `setup()` leaves glue open with half of glue-solar and no message: an error box naming what failed.
  - A quit while 'Save frames or movie' still encodes leaves a GIF empty: the quit finishes the file first, with no question.
  - A closed quicklook tab leaves its 'Point', and a cube quicklook its cuts, in glue's data list: they go with the tab, one dragged onto another viewer too, which the guide says. The tab's `destroyed` signal fired only after garbage collection in a probe: check its timing.
  - A layer the user removed from a quicklook panel comes back when its dataset is restored: the removal is kept.
  - The stack refusal names the scan's number: it names the window and the file.
  - 'Link helioprojective coordinates' links maps seen from different places (STEREO, Solar Orbiter) as if from one, a point landing far from its place: a dataset whose observer differs from the anchor's by more than a tolerance is left out, with a message naming glue's WCS link as the route, and a test of two synthetic maps.
  - After the pin move (`wp10-follow-irispy`): no action applies the orbital wavelength drift irispy measures, so velocities carry it: an action that calls `calculate_wavelength_drift`, matches its result by raster and step, shows it before any wavelength changes, and says when it measures nothing.
  - After the pin move: line moments count samples below zero as zero, irispy's method, so faint lines read too bright: a signed sum in irispy, its changelog naming the change, and the guide's text here.
  - After the pin move: a fit of several lines measures every velocity from the window's one rest wavelength: one per line (irispy #327), one the user set kept.

- [ ] **Q** `wp0-q-moves` (17, D112): once the follow-irispy PR is on main, the path family (`PathData`, the Path and Slope tools, the path crosshair and their session savers, about 550 lines) moves out of `tools.py` into a module of its own, with no aliases (D69). `sources/loaders/iris.py` is split into coordinates, linking, browser and readers after the rasters' move to irispy's gWCS (`wp10-irispy-gwcs`), once, on what is left (saved class paths change, D69; the module stays the import surface, re-exporting, as the user guide publishes `link_hpc`, `image_data`, `raster_data` and `LAZY` from it; `link_hpc`'s move is what should take the 8 modules left on an import cycle off it, `glue_solar.describe` among them through the readers it imports). Left by the helpers' move: `sources/analysis.py` imports `quicklook` to show a result in it, so every analysis still loads the GUI module; four helpers of `quicklook.py` that need no Qt stayed (`_line_core`, `_pick_raster`, `_sji_title`, `_sst_line`); and `tests/test_boundaries.py` lists the 128 imports of another module's private name that are left, a list each move here shortens, but reads `from x import _name` only, so a private name reached as `module._name` (44 uses) passes it. Done when both are on main.

Loose ends, in no item, one line each.

Small things:
- `testpaths`, `norecursedirs` and tox's `docs` argument are redundant.
- `set_constraint` called from a script silently changes nothing.
- The cursor readout's switch, `not hasattr(ImageViewer, 'cursor_status')` in `glue_solar/__init__.py`, is always true: it goes (D113), with its sentence in the register.
- `pyproject.toml`'s Changelog URL does not resolve (the page is under `whatsnew/`), and its license is given by a classifier, not a `license` expression.

From the text review, not verified:
- The public methods without a docstring, which the API pages show empty.

Windows (the `other_systems` CI job, with macOS):
- A session saved there with relative paths holds backslashes, which glue writes, and will not open on Linux or macOS: the `LoadLog` patch could write forward slashes.
- An SST cube there gets neither read hints nor band reads, as `_Cube._indexed` gives up where mmap has no `madvise`.
- The report to glue of the fault `load_log_gluestate` works around (WORKAROUNDS.rst).

By design, a sentence each in the user guide where a user meets it (user, 2026-12-24):
- A region on a DKIST raster's map selects on its context imager a band across the frames taken at those steps, not its place.
- A region on an AIA or SOT cube, or on a stack's map against a 2-D map, reaches nothing, which the loading guide says of slit-jaw images and SST cubes only.
- DKIST datasets link to each other by glue's offered WCS links, not by 'Link helioprojective coordinates' alone.
- The 2024-07-05 SST cubes sit 1.7 to 1.9 arcsec apart by their files' own pointing.
- glue's links give a slit-jaw frame taken at the first step of a 4-step raster's scan the scan before it (the nearest by its middle step), where a click gives its own.

**M1**

- [ ] **M1** `wp0-release-tracking`: started by a release of a package glue-solar imports, or by the weekly `devdeps` CI job failing on something new. After each release, raise its floor to it (D104) in a new env of the latest releases, retire the workarounds it fixes ([WORKAROUNDS.rst](WORKAROUNDS.rst)) and update the guides it affects. Done when each release's PR names its floors and retired workarounds; no line here.
  - **Floors behind** on 2026-12-23, one PR: dask 2026.11.0, sunpy 8.0.2, PyQt6 6.12.2. The one exception to D104, from now: gwcs stays at 1.0.3, as irispy main excludes 1.0.4 (gwcs #782).
  - **astropy 8.1**, one PR: built and tested on the release candidate, which is its floor (D104), and merged once it passes there, with no switch on the version (D113). The `devdeps` job fails on its two faults until then. It holds:
    - the floor `astropy>=8.1.0rc2`, with which pip takes astropy's release candidates until the floor is a release;
    - `origin=0` given to `fit_wcs_from_points` in `dkist._mosaic_image`: 8.1 reads pixels as counted from 1 unless given it (astropy #20383), which lands every mosaic tile one pixel off, and 8.0 does not take it;
    - a guard that keeps NaN pixels from WCSLIB, which crashes in `tabx2s` on a NaN pixel of a -TAB axis (astropy #20919), in `_HeldWCS` (`sources/loaders/iris.py`), not `_GlueWCS`: it is the base of the IRIS rasters' WCS and of SST's `_TabularWCS`, and SST cubes reach the crash too. astropy itself turns pixels outside a WCS's `pixel_bounds` into NaN inside `pixel_to_world_values`, so the guard sits below that. It returns what astropy 8.0.3 returns for every pattern of NaN pixel axes, an IRIS raster's 8 and an SST cube's 16: first by blanking together the axes that share one lookup table and leaving independent axes alone; if that misses a pattern, by a rule for each class, the axes that depend on a NaN pixel axis on IRIS and the whole pixel on SST;
    - `fitters._jacobian` deleted with its uses (`fitters.py`, `sources/fit_maps.py`, `tests/test_fit_maps.py`, `tests/test_boundaries.py`), as 8.1 includes a tied parameter's part in the Jacobian (astropy #20711); the workaround that sets each tie before the next stays (astropy #20710, open);
    - its tests: a NaN pixel on an SST cube, and the 24 patterns against the values astropy 8.0.3 gives, recorded in the test;
    - the register's entries.
  - **At astropy 8.1.0's release**, a second PR of one line: the floor `astropy>=8.1.0`, and the guard out if the release no longer crashes. The Linux env moves to the release candidate when the first PR is tested, on the user's word; the macOS recipe waits for the release, as conda-forge's main channel has no release candidate.
  - **Other waits** (UPSTREAM_REVIEW.md 'Glue-solar changes now'). `_off_frames` stays for dkist's raveled inverse until `Unravel` gives NaN for a NaN index. `DKISTWCS._world`'s test of a raveled axis's end still rounds as dkist's Ravel did before 1.19.0, which differs only at the outer half pixel of an axis of even length, with no fault seen. The macOS recipe ([MACOS_APP.rst](MACOS_APP.rst)) pins `pyqt6=6.11` and takes dkist from conda-forge, which has pyqt6 6.12.0 and dkist 1.17.0, both below main's floors: until conda-forge has them, a rebuild takes both from PyPI. A pytest release fixing #15287 restores `monkeypatch.setattr(settings, ...)` in `test_dkist.py` and `test_quicklook.py`. Once glue-qt releases a `glue -x` fix, the macOS app's check runs `smoke.py` with `-x` and `GLUE_SOLAR_APP_CHECK` goes. As glue #2596/#2601 and glue-qt #70/#74 ship, the guides drop the caveats they lift.
  - **Last.** The macOS app (#216, `packaging/macos/build_app.sh`, [MACOS_APP.rst](MACOS_APP.rst)) is rebuilt on the final releases as the plan's last deliverable, and 'glue-solar user guide and issues' then opens the installed release's docs, not 'latest'.

**L**

- [ ] **L** `wp0-qt68-macos-pass`: glue-qt #68 stays for all platforms (user, 2026-12-24). Two looks by hand, their steps in OPERATIONS.md: on a Mac (font, menus, Cmd-Tab, Dock name) on PyQt6, and on the Linux desktop, where it draws text at the platform's size (9 pt for main's 8 pt), the status bar's at the same (12 px for 10 px) and toolbar and list icons at 24 px for 12 to 16 px, as measured on KDE with PyQt6 6.12. Then one rebase onto glue-qt's main, without the commit that repeats #69's, its body gaining those numbers and the answer on the Dock label: a force-push to a live PR, on the user's word then. Once glue-qt releases #68, check that conda-forge's glue-qt requires `pyobjc-framework-cocoa` on macOS. Done when the looks and that check are recorded and the rebase is pushed.

**M4**

- [ ] **M4** `wp0-upstream` (D89, D114, D118): upstream work aims to retire glue-solar's patches. A PR goes upstream if it deletes a patch, a probe or a known-issues line here, or fixes a crash or a wrong value on the upstream's own main; it is one purpose and about 60 lines with its test. The queue and its order are [UPSTREAM_TRACKER.md](UPSTREAM_TRACKER.md)'s, kept current (one row per PR, with its number and state); every other fork branch is held on the fork, one line there, and not opened. [UPSTREAM_REVIEW.md](UPSTREAM_REVIEW.md) says why each patch exists and what glue-solar code its fix retires; the texts are in `IRIS_PLAN_PROTOTYPES/upstream_drafts_20261029/` and the reproducers in `IRIS_PLAN_PROTOTYPES/upstream_review_20261019/`. Before a PR is marked ready, the Qt and `glue_solar` suites run on its head and the user reads it. Once a glue release has `ape14-wcs-link`, whose `WCSLink` reads `has_celestial` of an astropy WCS alone, `_GlueWCS.has_celestial = False` goes, with `link_hpc` subsets unchanged. glue-solar has no guard against zero-size WCSAxes (a minimized panel), to add if one is seen. The parked drafts glue #2596, #2601 and glue-qt #70 add a spectrum at a point and WCS ticks to the Profile viewer, which glue-solar does not use: a comment on #2596 asks whether glue still wants them; if so, #2596 joins the queue after the rows that retire patches, the one exception to D118, and if not, or with no answer by the user's date, all three close; they are not counted among the open PRs meanwhile. Done when each queued row is merged, declined or dropped, and each open draft is merged, closed or held.

### WP10: Loader robustness and performance

Keeps the IRIS loaders in `glue_solar/sources/loaders/` correct and fast on files up to 20 GB.

**M1**

- [ ] **M1** `wp10-follow-irispy` (D91, D106; user, 2026-12-23): the pin moves from f058705 to irispy main in one follow-irispy PR from `main`, without waiting for irispy's gWCS port. Done when the PR is on main and 3860356063 (whose first raster file has `STEPT_DV = NAN`), 3660100039 and 3860258481 open in the browser and quicklook, the last two with their empty scans at their times and a point on one raising nothing.
  - **Commit.** irispy main's head when the PR is made (6dc36a9 on 2026-12-23). Its #400 places the dust mask by each slit-jaw frame's `pofffsji`, `poffxsji` and `poffysji`: the loader keeps the three beside `_SJI_POINTING`'s and 'IRIS: remove dust' passes them, with a test.
  - **Forced by irispy main.** Line ratio: `map_ratio_to_quantity` is private and `density_diagnostic` takes a theoretical ratio (irispy #314), so the O IV preset computes CHIANTI's ratio with fiasco here, to try once by hand on real fiasco, as the tests use a stand-in. Bursts: `velocity_range` is a pair and `threshold` a Quantity. Dust: the `SJICube` made for irispy carries its unit. Tests: `profiles_on_background` is gone (`test_plugin.py`); `test_line_ratio.py`'s names and keywords; the off-frames test of `test_linking.py`, and its assertion of a WCS deep copy, which irispy no longer makes; the `irispy_test_files` fixture leaves out irispy's `data_gap` files; `test_quicklook.py`'s lookup of the lone 3824262996 scan names its file.
  - **Retired with it**, each with its register entry: the `FitInfoSubset` dict conversion of `sources/fit_maps.py`, as irispy reads the fit info's array itself; the dkist clause of `WCS_LOCK`'s comment, as irispy main's slit-jaw gWCS has no dkist model; `_GlueWCS._frames` and its test, replaced as below.
  - **Empty scans.** irispy main reads a raster file with no data as a scan with its times, exposure 0 and NaN pointing. `Coordinator.point_on` returns None for a NaN place, so the Point window does not fail on one; `_hide_flat_angles` returns early on angles all NaN; `_SlitAt` (`sources/dkist.py`) drops NaN steps before it takes the slit's direction, which one NaN step would blank for every step, with a test on a scan with a gap.
  - **Compared with irispy called directly**, per scan: the calibrated values of a short raster, a flare of varying exposure times, an empty scan and a long stack, as glue-solar takes a stack's response at its first scan's date. The changelog names the values users see change: the red-blue asymmetry's (irispy #340, #359).
  - **gwcs.** [MACOS_APP.rst](MACOS_APP.rst)'s recipe installs irispy with `--no-deps`, so its env line takes `gwcs!=1.0.4`, which irispy main excludes (`wp0-release-tracking`), and the new pin.
  - **A session.** The `celestial_frame` of a slit-jaw cube rebuilt from a session's meta, which has no `MetaDict` header.
  - **One run of the whole suite** on the combined tree: the pin move, the empty scans and the `wp0-q-faults` fixes on main by then; and one with astropy 8.1's release candidate.
  - **The batched reader.** Branch `follow-irispy-main` (on origin at c4f1ef8, pinned to the head of irispy's closed #360) gets no rebase and no PR. It holds the only copy of the batched reader of a stack's scans, kept until irispy batches a stack's reads itself (`wp10-irispy-gwcs`).
  - **A time off a slit-jaw cube's frames.** irispy main's inverse gives it a finite frame number past the cube's ends, where `_GlueWCS._frames` tests for NaN, so a region on a slit-jaw image would select a linked cube's scans outside the image's time span: NaN beyond half a frame past either end, with a test of a real linked region (an SST cube linked to a slit-jaw image).
  - **A file with no data opened alone** fails in glue's Profile viewer ('Axis limits cannot be NaN or Inf', from `ProfileViewerState._reset_x_limits`): a patch of it here behind a probe, with its register entry, retired by a glue PR (the tracker).
  - **irispy-side check**, with a test or a user decision: exposure times.
- [ ] **M1** `wp10-irispy-gwcs` (D106, D119; user, 2026-12-24): once irispy #394 (one raster's gWCS) is on irispy main, IRIS rasters reach glue on irispy's gWCS, linked by place as DKIST rasters are (`_slit`, `_SlitAt`, `_SlitPlace`), in place of each raster's FITS -TAB WCS. On the closed #368's head that gWCS's inverse gave no NaN at a raster's edges but took the step from the time alone (the place of step 0 with step 2's time answered step 2), so glue needs the place links, which give the right step to half a step past either end. Gone with the -TAB WCS: its slow inverse and edge gap (a region or a linked layer ends at the centres of a raster's first and last steps), `stack_wcs` and the -TAB session saver. Done when the rasters are on the gWCS on main, the pieces below are in irispy and their copies here are gone.
  - **To size first**, on #394's head, as it shapes how and not whether: how regions then reach slit-jaw images, sessions, and the gWCS's speed under WCSAxes.
  - **Into irispy**, each an irispy PR (D54), built on the gWCS rewrite (D119): the fill mask, saturation ceiling and raw scaling of `loaders/lazy.py`, where irispy's `_mask.py` and its open #370 cover the same ground; archive unpacking, as irispy's `read_files` unpacks into its cache and `loaders/scan.py` beside the archive; the folder scan that groups Level 2 files into observations, its SST part staying here; a stack's WCS and times (`loaders/stack_spectrograms.py`), as irispy has no stacked cube; and batched reading of a stack's scans, whose only copy is on branch `follow-irispy-main`. The big stack's load in about 25 s (3860107071: 1230 files, 9 windows, 3 SJIs) is that last PR's to meet.
  - **irispy-side checks**, each with a test or a user decision: a rolled slit-jaw image's gWCS, binned `slit x position`, per-step pointing.
  - **Then** `sources/loaders/iris.py` is split, once, on what is left (`wp0-q-moves`).
- [ ] **M1** `wp10-memory-budget` (D33; user, 2026-12-24): a probe loads the largest local stack (3860107071) lazily, steps through it and reports the growth of anonymous memory (`RssAnon` in `/proc/self/status`) over the no-viewer post-import baseline. The user sets the limit from that number, about twice it, and the probe then fails above it; it runs with OPERATIONS.md's local probes, as CI has no large data. Done when D33 names the limit.

**L**

- [ ] **L** `wp10-ndcube-reader` (user, 2026-12-24): glue refuses an NDCube, as `parse_data` and a data collection's translators both raise. One function of about 30 lines, registered with both of glue's registries, hands any NDCube to glue with its WCS (`DKISTWCS` and `_glue_order` for a WCS that is not a FITS WCS, `DaskComponent` for lazy values), so a quicklook takes an EIS cube from eispac or a SPICE cube from sunraster with no instrument code and no new dependency. With a test on an NDCube made in the test, and a paragraph in the loading guide naming the limits: no line labels for EUV lines and no time sync. Done when it is on main.

Notes:
- IRIS Level 2 image HDUs are int16 (BSCALE 0.25, BZERO 7992; fill is raw -32768/-32764). glue-solar reads SJIs and AIA cutouts through irispy's `read_sji_lvl2(memmap=True)`, whose raw int16 keeps the fill under a lazy mask; a `.fits.gz` SJI is decompressed once into memory (#329, D95); a gzipped raster file is opened in memory once, just before irispy reads it (#345, #352, D97).

## Workaround register

The register is [WORKAROUNDS.rst](WORKAROUNDS.rst) on this branch, with the checks made by hand in the app ([MANUAL_CHECKS.rst](MANUAL_CHECKS.rst)) and the macOS app's recipe ([MACOS_APP.rst](MACOS_APP.rst)), all moved off main's docs (D117): one entry per patch or override of glue, glue-qt, echo, astropy, WCSLIB, dkist or mpl-scatter-density, with its switch and the upstream change that retires it; a PR that adds or retires one is followed by an edit of it here, and UPSTREAM_REVIEW.md re-verifies each entry. Planned changes to it are named in their items (`wp10-follow-irispy`, `wp10-irispy-gwcs`, `wp0-release-tracking`).

## Validation, environments and data

Run all Python in a micromamba env, never a `.venv`; create a new env rather than change one. The envs, data and machines are in [IRIS_PLAN_PROTOTYPES/OPERATIONS.md](IRIS_PLAN_PROTOTYPES/OPERATIONS.md).

Headless runs use a scratch `HOME` (glue rewrites `~/.glue/settings.cfg`), offscreen Qt and Agg; on macOS `QSettings('glue-solar', 'glue-solar')` ignores a temporary HOME, so glue-solar's conftest patches `iris.QSettings`, and probes must too. Run tests on a checkout of the code under test, never the plan checkout, with a scratch folder as the working directory (OPERATIONS.md); `run_checks.py` makes its own HOME and caches and removes them when it ends, but for astropy's cache (kept so the IERS tables download about monthly) and pooch's (kept so the remote-data files download once). Where the env has no pytest, as on the Linux machine, a folder holding pytest and its plugins follows the checkout in the first argument, as `"$C:$D"` (OPERATIONS.md has that machine's command):

```sh
P=<plan checkout>/IRIS_PLAN_PROTOTYPES; C=<checkout under test>
<env>/bin/python -B $P/run_checks.py "$C" -c $C/pytest.ini --rootdir $C $C/glue_solar --remote-data=any
```

glue-solar tests only the GUI and glue side, with the loaded dataset's own coordinates as oracle; irispy's reading, WCS and numerics are irispy's tests. Real-data tests are `@pytest.mark.remote_data` tests on LM-SAL/irispy-data release assets (tag `v1`) via the `irispy_data` fixture, never local paths or committed data; a missing cutout goes into irispy-data first, on the user's direction. irispy's decimated CI fixtures (`find_irispy_test_file`) are not physical validation. CI's core job runs with coverage on four xdist workers, several times slower than local runs: keep test fits small and waits at 60 s.
