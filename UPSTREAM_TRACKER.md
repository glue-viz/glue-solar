# Upstream tracker

The queue of pull requests that retire glue-solar's patches, in the order to open them, and every other fork branch by
name. The review behind the "Before opening" column is
[REVIEW-20261112.md](IRIS_PLAN_PROTOTYPES/upstream_drafts_20261029/REVIEW-20261112.md); the reasons each patch
exists are in [UPSTREAM_REVIEW.md](UPSTREAM_REVIEW.md).

What goes upstream (D118): the aim is to retire glue-solar's patches. A PR is queued if it deletes a patch,
a probe or a known-issues line in glue-solar, or fixes a crash or wrong value on the upstream's own main;
it is one purpose and about 60 lines with its test, and a larger queued row (the Lines column) is split into PRs of
that size where it can be. At most three PRs are open in glue and two in glue-qt, a new one opening only as one is
merged or closed, each read and run by the user before it is marked ready. A branch is rebased onto its upstream's
main when its PR opens and while it is open; held branches are left as they are (D114). Every other branch is held on
the fork, named under its table.

The branches are on the forks (`nabobalis/glue`, `glue-qt`, `astropy`, `dkist`, `ndcube`). Rules for every PR
(user, 2026-11-12): one purpose, the smallest diff that does it, one commit, a test that fails without the fix, and a title
and body a maintainer who has never seen glue-solar can follow. A PR text with `#NNNN` in it waits for the number of
the PR it builds on.

To refresh the PR and State columns: `gh pr list -R <upstream> --author nabobalis --state all --json number,title,state,isDraft,mergedAt,headRefName`.
State is one of: not built (the branch for this PR does not exist yet), built (on the fork, not opened), draft,
open, merged with its date, closed.

This file maps each branch to its PR. For the live state, checks and reviews of every PR opened on glue and glue-qt:
https://github.com/pulls?q=is%3Apr+author%3Anabobalis+org%3Aglue-viz+-repo%3Aglue-viz%2Fglue-solar+sort%3Aupdated-desc

## glue (`glue-viz/glue`)

`CHANGES.md` is generated from PR titles and labels: no changelog line, a `bug` or `enhancement` label instead. Open
PRs as ready, not as drafts. The rows to write have their fault and fix notes in
`IRIS_PLAN_PROTOTYPES/upstream_review_20261019/glue-core.md` (rows 28, 27, 14 and 15).

| # | PR | From branch | Lines | Before opening | Needs | PR | State |
|---|---|---|---|---|---|---|---|
| 1 | Keep correlated world inputs in world2pixel_single_axis | `fix-world2pixel-correlated-axes` | 31 | mark ready | | #2598 | draft |
| 2 | Save and restore a dataset's preferred colormap in sessions | `fix-session-style-meta` | 35 | delete the last line of its body, on what the PR no longer changes; then mark ready | | #2597 | draft |
| 3 | Save and restore a derived component's units in sessions | to write | small | write it, the route for the fault (`wp0-q-faults`): `_save_derived_component` saves the link alone, so a restored session loses units such as `DN/s`; records without units must still load | | | not built |
| 4 | Give each of WCSLink's three pairs of lists its own list | to write | 3 and a test | write it: `WCSLink.__init__` binds three pairs of names to one list each (`a = b = []`), the fault behind the known issue "SST cubes" | | | not built |
| 5 | Apply a restored layer's `cmap_bad` | `fix-restored-cmap-bad` | 28 | nothing | | | built |
| 6 | Skip pairs with no physical type in common in wcs_autolink instead of raising ValueError | `fix-wcs-autolink-no-common-type` | 29 | nothing | | | built |
| 7 | Read a derived component's `datetime` from its values | to write | 4 and a test | write it, as glue-solar's `derived_datetime` reads it | | | not built |
| 8 | Restore a Profile viewer's display units after `x_att` | to write | 2 and a test | write it: `ProfileViewerState._update_priority` ranks `*_display_unit` 0.5, as glue-solar's does | | | not built |
| 9 | Reset a Profile viewer's x limits for data with no finite value | to write | small | write it: `ProfileViewerState._reset_x_limits` raises 'Axis limits cannot be NaN or Inf' for a dataset with no finite value, as a raster file with no data opened alone is; it retires the patch `wp10-follow-irispy` adds | | | not built |
| 10 | One link update when a dataset or component is removed | `perf-g3-batch-link-removal` | 40 | nothing; a pair with `perf-discover-links`, for the freeze with many linked datasets (unstacked raster scans; the known issue "Mosaics of many tiles") | | | built |
| 11 | One pass over links per depth in discover_links | `perf-discover-links` | 81 | split it into PRs of about 60 lines if it can be | | | built |
| 12 | Save a Quantity in sessions | `session-quantity-saver` | 29 | nothing | | | built |
| 13 | Use matplotlib's date epoch in datetime64 <-> mpl conversions | `fix-datetime-epoch` | 122 | split it into PRs of about 60 lines where it can be, then mark ready (it raises the matplotlib minimum from 3.2 to 3.3, as the body says) | | #2599 | draft |
| 14 | Try a WCS link at the middle, first and last pixel of both datasets | `wcs-link-trial-pixels` | 75 | rebuild it on glue's main by itself (about 90 lines; it is stacked on `ape14-wcs-link`) and take "Builds on" out of its text; alone it leaves glue-solar's probe on | | | built |
| 15 | Fix WCSLink between datasets with APE 14 WCSes other than astropy.wcs.WCS | `ape14-wcs-link` | 141 | add the six-line guard that refuses a pair whose world axes of one class are in another order, which the branch alone links with those axes swapped (user, 2026-12-24), and take the limit out of its text: plain glue then refuses an IRIS pair until `wcs-link-match-world-axes` is merged. Split it into PRs of about 60 lines where it can be. Alone in a glue release it turns glue-solar's probe off, and its whole link patch with it: change the probe then, if glue releases this row without those beside it (D113) | `wcs-link-trial-pixels` | | built |
| 16 | Refuse NaN links between non-astropy WCSes in WCSLink's general case | `wcs-link-refuse-nan` | 91 | it keeps its rule (user, 2026-11-12: every pair that links on main still links; a pair with one astropy.wcs.WCS is never refused), so its test is in the general case alone and same-dimension pairs still link where every value is NaN, as for data of other dates: the row to write below refuses those, and glue-solar's patch keeps that refusal until glue releases it. Split it into PRs of about 60 lines where it can be | `wcs-link-trial-pixels`, `ape14-wcs-link` | | built |
| 17 | Match world axes by physical type where WCSLink cannot tell them apart by class | `wcs-link-match-world-axes`, on `wcs-link-refuse-nan` | about 110 | rebuild it on glue's main by itself, and split it into PRs of about 60 lines where it can be; with `ape14-wcs-link`'s guard, plain glue refuses an IRIS pair until this is merged | `ape14-wcs-link` | | built |
| 18 | Refuse a WCS link between datasets of equal dimensions whose every transformed value is NaN | to write | 2 and a test | write it, as a PR of its own (user, 2026-12-24): it refuses pairs that link on glue's main, as DKIST data of other dates do, and its text says so | `wcs-link-refuse-nan` | | not built |
| 19 | Return an empty array unchanged from unbroadcast | `fix-unbroadcast-empty` | 10 | nothing | | | built |
| 20 | Read a DaskComponent at several index arrays | `dask-component-index-arrays` | 38 | put `fix-unbroadcast-empty`'s PR number in the body. To check first: its read takes every combination of the distinct indices along each axis, as glue-solar's own DKIST reader does, so measure what a layer linked across frames (a VBI tile over a ViSP map) reads with it | `fix-unbroadcast-empty` | | built |
| 21 | Sample only the pixels a buffer needs from a DaskComponent | `frb-sample-dask-pixels` | 68 | put `dask-component-index-arrays`'s PR number in the body; the same check | `dask-component-index-arrays` | | built |
| 22 | Recompute profiles for v_min and v_max only when normalizing | `perf-g7-profile-vminmax` | 75 | nothing | | | built |
| 23 | Fix the exported profile script for subsets that are partial along the profile axis | `fix-profile-export-partial-subset` | 10 | nothing | | | built |

Held on the fork (what each needs before it could open is in its text in `prs/` or `drafts/` and in
REVIEW-20261112.md):

- Fixes that retire nothing here: `stable-link-order`; `wcs-autolink-low-level`, on `ape14-wcs-link`.
- Speed: `perf-g5-lazy-scipy-optimize`, `perf-g1a-wcs-labels`, `perf-g2-hidden-subset-layers`, `perf-g6-lazy-ipython`,
  `perf-g9-session-do-all`, `perf-g10-view-shape`, `perf-g4-scalar-broadcast`, `perf-g8-slice-histogram`.
- Parked drafts of two Profile viewer features glue-solar does not use, a spectrum at a point and WCS ticks:
  `profile-slice` (#2596) and `profile-wcsaxes` (#2601), with glue-qt #70. A comment on #2596, the user's to write,
  asks whether glue still wants them: if so, #2596 joins the queue after the rows that retire patches, the one
  exception to D118; if not, or with no answer by the user's date, all three close. They are not counted among the
  open PRs meanwhile.

The closed #2595 is replaced by `fix-wcs-autolink-no-common-type`, `ape14-wcs-link`, `wcs-autolink-low-level` and
`wcs-link-match-world-axes`. `prs/close-2595.md`, the follow-up comment naming their PRs, is to reword: #2595 has its
closing comment, and `wcs-autolink-low-level` is held. Two things #2595 did have no replacement: its check that a
dataset has as many dimensions as its WCS, and skipping `SlicedLowLevelWCS` when nothing is sliced (which 1-D WCSes
need on astropy before 7.2; CI's py310 jobs install 6.1, not tested here). Its fork branch is deleted; the commits stay
on glue-viz/glue as `refs/pull/2595/head`.

## glue-qt (`glue-viz/glue-qt`)

glue-qt main's own CI fails in one job, `py313-test-pyside611 (windows-latest)`, at 0e3b10ca: a PR that fails only
there fails as main does. The rows to write have their fault and fix notes in
`IRIS_PLAN_PROTOTYPES/upstream_review_20261019/glue-qt.md` (rows 27, 31 and 25).

| # | PR | From branch | Lines | Before opening | Needs | PR | State |
|---|---|---|---|---|---|---|---|
| 1 | Slice sliders: read the world axis glue's world components use | `slice-sliders-world-axis` | 39 | nothing | | | built |
| 2 | Profile fit: Clear removes every artist a fitter plots | `fit-artists` | 34 | nothing | | | built |
| 3 | Profile tools: use the display unit for Navigate and Collapse | `profile-tools-display-unit` | 34 | rebase by hand: it conflicts with main in `viewers/profile/tests/test_data_viewer.py` | | | built |
| 4 | Hide replaced slice sliders | `hide-replaced-slice-sliders` | 31 | nothing | | | built |
| 5 | Run a script with `glue -x` | to write | about 2 and a test | write it: `execute_script` uses glue-core's `die_on_error`, a decorator, as a context manager, a TypeError at once; glue-qt's own is one. Once released, `GLUE_SOLAR_APP_CHECK` goes (`wp0-release-tracking`) | | | not built |
| 6 | Collapse: keep the range's last sample | to write | about 1 and a test | write it: `_on_collapse` makes `slice(imin, imax)`, the fault behind the known issue "Collapse" | | | not built |
| 7 | Keep later viewers working after Cancel on "Add large data set?" | to write | about 5 and a test | write it: the viewer closed unseen after Cancel leaves its `LayerArtistView` subscribed to the hub, and the next viewer given data raises RuntimeError; it retires nothing here | | | not built |
| 8 | Cache colormap icon images for QColormapCombo | `perf-q3-cmap-icon-cache` | 32 | nothing (the body says icons can differ from main's by one colour step) | | | built |
| 9 | Keep the edit subset when a dataset or another subset group is removed | `edit-subset-tree-rebuild` | 60 | nothing | | | built |
| 10 | Profile fit: use the fitter configured in Settings | `fitter-settings` | 85 | decide how a value or bound set in Settings is cleared again (one line here, or in glue's `set_constraint`) | | | built |
| 11 | Let a fitter provide its own settings dialog (`settings_widget`) | `fitter-settings-widget`, on `fitter-settings` | 43 | put `fitter-settings`'s PR number in the body | `fitter-settings` merged | | built |
| 12 | Add an `applies` function to layer actions | `layer-action-applies` | 57 | nothing | | | built |
| 13 | Fix the fit settings dialog for check box (BoolOption) options | `fit-settings-bool-option` | 18 | nothing | | | built |

Open already and outside the queue, as each retires nothing here:

| PR | From branch | Lines | Next | State |
|---|---|---|---|---|
| #69, Fix CI: pytest-flake8, missing 'all' extra, leaked test viewers | `ci-fixes` | 20 | main has its fixes since glue-qt #77, all but its `.gitignore` line for `glue_qt/_version.py`, and it conflicts with main in `app/tests/test_plugin_manager.py`. Close it, with a line saying #77 made its fixes; the `.gitignore` line is dropped (user, 2026-12-24) | open |
| #74, Show the position under the mouse in the viewer status bar | `status-bar-cursor-readout` | 46 | its body describes the value readout, which the branch no longer has: write it from the text in `prs/`, without that text's sentence on the PR's own history; look once on a real screen at the label beside a long status tip. glue-solar's own readout stays beside it when glue-qt releases this, and is dealt with then (D113) | draft |
| #75, Label slice sliders of WCS time axes with absolute times | `slice-widget-time-axis`, on `slice-sliders-world-axis` | 154 | its body is older than the branch, and the text in `prs/` is not ready to paste: it holds `#WORLD-AXIS-PR` and `#WARNING-PR` for PRs not yet open, the second for a held branch, and says numbers are kept for a FITS WCS without a reference time, where one inside `SlicedLowLevelWCS` still shows 1858 dates | draft |
| #68, Improve macOS integration | `macos-integration` | 218 | it stays for all platforms (user, 2026-12-24): on Linux it draws text at the platform's size, 9 pt for main's 8 pt on KDE with PyQt6 6.12, the status bar's at the same and toolbar and list icons at 24 px; it fixes no display scaling, as Qt 6 scales main already. Two looks first, on the Linux desktop and on a Mac (`wp0-qt68-macos-pass`). It conflicts with main through the commit that repeats #69's: drop it in its one rebase, a force-push to a live PR, on the user's word then, with those numbers in its body. Two notes on it are open: the Dock label, which is unchanged, and whether the default font size follows the screen's density setting | open |
| #70, Profile viewer: slice sliders and WCSAxes wiring | `profile-wcs-pr` | 428 | parked with glue #2596 and #2601, as under glue's table; conflicts with main | draft, parked |

Held on the fork:

- `slice-slider-dependent-axis-warning` (on `slice-sliders-world-axis`), `perf-q1-worker-block`,
  `perf-q4-layer-icon-cache`, `perf-q5-lazy-terminal`, `fit-log-fixed-font`, and `status-bar-cursor-value`, the value
  readout #74 once held.
- Not to open: `lazy-qtquick-import`, which gains on Qt5 only, and `perf-q2-slice-profile-sync`, which computes a
  small slice's profile in the GUI thread, a slow read where values are read lazily, as IRIS's and DKIST's are.

## astropy, dkist, ndcube

Their texts, like those of every built glue and glue-qt row, are in
`IRIS_PLAN_PROTOTYPES/upstream_drafts_20261029/prs/`, each with notes on what only the owner can fill in; each
branch carries a changelog fragment named `PLACEHOLDER` to rename to the PR number. The owner's own astropy #20877
(draft, 2026-11-16: transform the WCSAxes frame once for all coordinates when updating ticks) covers part of the
tick-placement work of UPSTREAM_REVIEW.md's medium PRs (R5): check what is left of it against that PR, not main.

| # | PR | Upstream | From branch | Lines | Before opening | PR | State |
|---|---|---|---|---|---|---|---|
| 1 | Unravel and sanitize_index: treat a non-finite index as off the table | dkist | `nan-lookup-indices` | 71 | make its two commits one, or two PRs (D114); rename the `PLACEHOLDER` fragment; reword its body, fragment and code comment, which say an index outside the array gives NaN, where one between -1 and 0 gives pixel 0. It need not wait for dkist #782, which changes other parts of the same two files | | built |
| 2 | WCSAxes: no ticks for a non-finite coordinate range instead of raising | astropy | `wcsaxes-nan-range` | 33 | owner: fill the blanks its text's notes list and tick the template's box; rename the `PLACEHOLDER` fragment | | built |

Held on the fork: astropy `fits-card-config-reads` and `perf-a1-wcsaxes-pytest-import`; ndcube `ndmeta-copy` and
`ndmeta-slice-shallow-copy`, on it.

## Issues, comments and the email

Texts are in `IRIS_PLAN_PROTOTYPES/upstream_drafts_20261029/reports/`; their reproducers are local only (OPERATIONS.md).
Before posting one, rerun its script on the current releases and replace the versions, output and file:line references
it quotes.

| Text | Where | State |
|---|---|---|
| A C patch for the `tabx2s` crash on a NaN pixel of a -TAB axis | astropy#20919: an email to WCSLIB's author with the patch offered there, then a line on the issue; the patch and its C check are local only | email not written |
| A linked layer's buffer over the whole view | glue, new issue | not posted |
| World axes of data with more world than pixel axes | glue#2574, comment | not posted |
| `VaryingCelestialTransform`'s thread race and per-index rebuild | dkist, new issue | not posted |
| Whole-file reads | dkist#226, comment | not posted |
| Eight threads corrupt -TAB results | astropy#19174, comment | not posted |
| `enable_record_valued_keyword_cards = False` ignored for parsed card images | astropy, new issue | not posted |
| Whether glue still wants a spectrum at a point and WCS ticks in the Profile viewer | glue#2596, comment, the user's to write | not posted |

To delete from `reports/`, with items 6 to 8 of `upstream_drafts_20261029/README.md`: `perf360-filelock.md` (filelock
4.3.3 has the fix), `perf360-gwcs.md` (irispy main builds a gWCS from a model once per slit-jaw file, not for each
raster window as the text says) and `perf360-ndcube.md` (ndcube #815 holds its question, and
`ndmeta-slice-shallow-copy` is its fix).
