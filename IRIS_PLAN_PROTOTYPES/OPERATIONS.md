# Operating notes

Versions, environments, data, worktrees, archives, hand checks and tooling for the plan (`IRIS_GLUE_GAP_PLAN.md`), by
machine.
The plan keeps the rules and open items; this file keeps what a session needs to run them. Keep it true: say when
something was removed rather than leaving a dead path.

## Versions

glue-core 1.28.0 (glue-solar's floor since #372) and glue-qt 0.4.2 (all fixes glue-solar needs). irispy from git
main, pinned at f058705 (#347, D91) until the follow-irispy PR moves the pin (`wp10-follow-irispy`):
glue-solar follows irispy main now, and the move no longer waits for irispy's gWCS port, #368 and its pieces (user,
2026-12-23). irispy's last release is 0.9.1 and the user is still changing its API. D104 keeps every dependency floor
at its latest release, raised by `wp0-release-tracking`: the list is `pyproject.toml` on main. irispy main excludes
gwcs 1.0.4, the latest, so an env for it keeps gwcs 1.0.3. The user's draft irispy #182 (gWCS rasters, D54) was
closed unmerged on 2026-10-19.

## Linux machine (`CachyOS-Work`, x86-64, 186 GiB RAM, 32 cores), as of 2026-12-23

The working machine since 2026-10-20 (then `fedora`). It was reinstalled on 2026-11-09: the `iris-plan-*` envs, the
worktrees and everything under `/tmp` went, and `~/Git/glue-solar` is a fresh clone.

- Env: the user's `glue-solar` in `~/.local/share/mamba/envs` (micromamba at `~/.local/bin/micromamba`), which
  sessions may use but not change: Python 3.14.10 and main's floors (astropy 8.0.3, numpy 2.5.5, ndcube 2.4.3,
  sunpy 8.0.1, dkist 1.19.0, echo 0.17.0, gwcs 1.0.3, glue-core 1.28.0, glue-qt 0.4.2, PyQt6 6.12.1, irispy f058705).
  A session upgrades it only on the user's word. Its editable `glue_solar` points at `~/Git/glue-solar`, on `main`.
  It has no pytest, pooch, ruff or setuptools-scm: the tests take theirs from a scratch folder, as below.
  `~/.cache/glue-solar-checks/pooch` is the kept remote-data cache (1.6 GB).
- Tests run from a scratch folder as the working directory, never from a checkout:

  ```sh
  E=~/.local/share/mamba/envs/glue-solar/bin/python; P=~/Git/glue-solar-plan/IRIS_PLAN_PROTOTYPES
  C=<checkout under test>; D=<scratch>/deps
  $E -m pip install --target $D pytest pytest-qt pytest-xdist pytest-cov pytest-remotedata pooch  # once
  systemd-run --user --scope -p MemoryMax=24G -p MemorySwapMax=0 \
      nice -n 19 env OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2 NUMEXPR_NUM_THREADS=2 \
      $E -B $P/run_checks.py "$C:$D" -c $C/pytest.ini --rootdir $C $C/glue_solar --remote-data=any
  ```

  `run_checks.py` puts `$C`, then `$D`, ahead of the env's packages. `-c` and `--rootdir` name the checkout's
  `pytest.ini`, which pytest does not find from a scratch folder when given `--pyargs`. A fresh worktree first needs
  a `glue_solar/version.py`: copy `~/Git/glue-solar`'s. ruff at the pre-commit's pin installs the same way, as
  `$D/bin/ruff`. To be set up: fiasco, for the O IV preset on real CHIANTI (the tests use a stand-in); the env has
  neither it nor its plasmapy and fortranformat.
- Every probe and pytest runs under `systemd-run --user --scope -p MemoryMax=24G -p MemorySwapMax=0`
  (2026-10-23: systemd-oomd killed a whole terminal at 104 GB), at `nice -n 19` with two threads to a process,
  and xdist with `-n 4` at most, one suite at a time: the machine runs other work too.

Data: IRIS in `~/DATA/IRIS` (sets differ from the Mac's) and in `/data_slow/IRIS`, which alone has 3660100039 and
3860258481, the two with empty raster files (`wp10-follow-irispy`), SST cubes in `~/DATA/SST`, DKIST's
complete datasets in `~/DATA/DKIST/<id>/` (each an ASDF and its FITS files: ViSP TXIPCV and VBI LOQEPP, observed
together; Cryo-NIRSP AIOMGG and NDFHBO of one observation; DL-NIRSP CARJML, a 108-tile mosaic; ViSP CZKPML, 50
repeats of an 80-step raster, 32.7 GiB). `/data_slow` is the disk with room for more data; `/data_fast` holds only
the system's swap file.

Checkouts and worktrees: `~/Git/glue-solar` (branch `main` since 2026-11-18: the user runs glue from it, so
fast-forward it after a merge); `~/Git/glue-solar-plan`, the plan checkout; `~/Git/glue-solar-main`, a detached main
checkout (move it for a new run);
`~/Git/glue-solar-follow-irispy-main`, the worktree of `follow-irispy-main` (on origin).

Local only, on no remote (lost if this disk is, so it should have a second private copy, refreshed as it changes):
`~/Downloads/glue-solar-local/`.

- `code/`: the reproducers and probes the upstream texts cite, four patch sketches on no fork
  (`glue-qt/pr75_followup.diff` and the `perf360_*.diff` files), and `git format-patch` copies of the eleven fork
  branches.
- `irispy/`: the #360 performance handoff, its diff and the c58ef2b benchmark.
- `review-20261112/`: the candidate fixes and probes of the review of the fork branches (UPSTREAM_TRACKER.md).
- `glue-solar-main-before-rewrite-20261112.bundle`: main as it was when a rewrite was weighed (D114).
- `build-20261112/`: the probes, timing scripts and test runners behind the branches built on 2026-11-12, among
  them `glue-wcs/pr2595_tests.py`, the eleven tests of the closed glue #2595.
- `archives/`: `wcsaxes_study_20261001.tar.gz`, the WCSAxes tick study with the prototypes of the memo and batching
  PRs, which have no fork branch (`performance-detail.md` describes them), and `glue-solar-wiki-20261001.bundle`
  (D34).
- `code/glue-solar/link-probes-20261118/`: the headless real-data link probes of 2026-11-18 and their outputs
  (`iris-raster-sji/link_probe2.py` is the one to rerun: raster against slit-jaw images, per observation;
  `on-request-aia-sot-map/`, `dkist-sst/`). They import `glue_solar` only, need no pytest, and take the data
  folder as an absolute path, as the runs set a scratch HOME.
- `git-backup/`: from the backup made before the reinstall, `uv.lock` and `IRIS_PLAN_PROTOTYPES/` with the session
  archives `session_20261021.tar.gz` (the reviews of #330-#346, bug hunts, workflow scripts, `make_envs.sh`) and
  `session_20261021b.tar.gz` (177 MB: `fix25/follow-batched/` with the follow-irispy PR's body, `bench360b/`,
  `perf360/`, the DKIST profiles, `updrafts/`).

Local only too, beside that folder: `wcslib-email-sit-stare-iris.md`, the draft of the email to WCSLIB's
author on the -TAB inverse, not sent, its item dropped (the plan's 'Tried and dropped'); and
`wcslib-nan-tab.patch`, `wcslib-nan-tab-minimal.patch` and `wcslib-nan-tab-check.c`, the two forms of the `tab.c`
patch for the NaN crash (astropy #20919) and its check, to send to WCSLIB's author.

The irispy side's notes (`beta-notes/glue-solar-handoff.md`, `upstream-drafts/`) and its unpushed branches
(`_unpushed-branches/irispy.bundle`) are the user's own, beside that folder too, with what was kept from the old
computer.

## Mac (`Nabils-MacBook-Pro`, Apple Silicon, 24 GB RAM), as of 2026-10-31

The Linux machine runs the full-size work; the Mac has:

- `~/Git/glue-solar`, the plan checkout (branch `plan`; rebuilt as one commit on 2026-11-11, so `git fetch` and
  `git reset --hard origin/plan` once); `~/Git/glue-solar-main`, a detached main checkout (96dffa2,
  #405, 2026-10-31; move it to origin/main before a run), the editable install of the Mac env; a worktree `~/Git/glue-solar-<branch>` per PR branch in flight.
- Env `iris-plan-latest-mac` in `~/mamba/envs` (2026-10-31; recipe `envbuild/build.sh` in the session scratchpad,
  kept in `IRIS_PLAN_PROTOTYPES/plan_tooling/make_env_mac.sh`): the latest conda-forge releases of main's
  dependencies, glue-qt 0.4.2 and irispy f058705 by pip `--no-deps`, main's `tests` and `docs` extras, ruff at the
  pre-commit's pin (0.16.1), and `~/Git/glue-solar-main` editable. Run tests with `run_checks.py` (the plan's
  Validation), which puts the worktree under test first on `PYTHONPATH`.
- The user's own checkouts, never touched: `~/Git/astropy`, `~/Git/irispy`, `~/Git/glue`, `~/Git/glue-qt`; the
  user's own envs `glue`, `glue-solar`, `irispy`, `sunpy`, `ndcube`, `wcsaxes` and the muse envs: not baselines.
- No `Glue Solar.app` is installed and no app build is on hand: an app check needs a rebuild first
  (`packaging/macos/build_app.sh`, `MACOS_APP.rst`). SST and DKIST scale checks run on the Linux machine.
- `~/Library/Caches/glue-solar-checks/{astropy,pooch}` are `run_checks.py`'s kept caches: astropy's IERS tables and the remote-data files (1.7 GB with DKIST's samples, hash-checked by pooch on use); `~/.glue/` is the user's.

Session archives on the Mac (local, excluded from git): `session_20261014.tar.gz`, `session_20261015.tar.gz` (a
superset: the choice review with the user's marks, decision notes, PR texts, `briefs/fitting.md`, the audits
`audit/` and `audit2/`, RESTORE.md), `session_20261017.tar.gz` (RULES.md for agents, `briefs/fit-tool/`, the
whole-code reviews `review/` and `review2/`, RESTORE-20261019.md) and `session_20261019.tar.gz` (session 6873e77f:
PR texts, probes, the WCSLIB email text, `tools/suites.sh`, RESTORE-20261020.md). Extract one into the session
scratchpad (`tar xzf <archive> -C <scratchpad>`).

## Hand checks, by machine

What no headless probe or test can see. Each step says what to do and what to expect; where it asks for the user's
word, say which behavior is wanted. Report a failure by its machine and number, with the observation and the frame,
step and scan shown.

### Linux, now

On current main, with glue started from `~/Git/glue-solar`, in this order. In the browser tick 'Stack sequential
raster scans' first: it starts unticked and is remembered, and the steps are written for stacks. Do 1 to 5 first:
they stand in for 4000255147 and 4000005156, which are not on this machine, where linking and slider-sync problems
were seen in the app on 2026-10-09; report exactly any still seen.

1. **Time sync, a stack.** Browse `~/DATA/IRIS`, tick 3630104144's Mg II k 2796 and its four slit-jaw images, load
   with 'Open quicklook'. Click the map, then step time with D and F: every slit-jaw panel follows, its 'Frame time'
   within half a cadence or gray with NO MATCH, and with 'Raster overlays' on the white slit lies on the dark slit.
2. **A raster of few steps.** 3860107071 (4 steps, 1230 files: the load takes over a minute). On SJI 1400, in a late
   scan, click on the slit of the first step and of the last: the point moves there.
3. **Rolled.** 3620104038 (roll -45 degrees). Click a bright feature on a slit-jaw image: the map's crosshair is
   on the same feature. Draw a rectangle on the map: it shows turned on the slit-jaw images, over the same
   features.
4. **Negative steps.** 3400606077. Click left, then right, of the slit on a slit-jaw image: the map's point moves
   the same way on the Sun, and the overlays' slit lines lie on the dark slit in every frame.
5. **Sit-and-stare.** 3460259103. A click beside the slit takes the row level with it; D and F step exposures and
   the slit-jaw images follow.
6. **AIA and SOT panels.** Browse `~/DATA/IRIS`, tick all of 3860107071 and
   load: the Panels list has 'AIA' and 'SOT', unticked. Tick 'AIA 1600': its panel joins a row below, follows the
   time, marks the point, and with 'Raster overlays' on draws the four slits, about 3 AIA pixels apart; a click
   on a slit moves the point, one a few pixels beside them says 'outside raster FOV'. 'SOT Ca II H line' is gray
   with NO MATCH until the time reaches 16:02. A region drawn on the map shows on both without the menu action.
   'IRIS field of view' in the AIA panel's View menu draws a thin box, the raster's field, inside a square one, the
   slit-jaw image's, on the AIA and SOT panels; chosen again, they go.
   A map opened through File, Open as 'sunpy Map' still links only after 'Link helioprojective coordinates'.
7. **Session.** Save 6 with a region and a point as a session with relative paths, quit, open it: the links, the
   point, the region and the time master are back, and a slit-jaw click still moves the point.
8. **DKIST and SST.** Open `~/DATA/DKIST/TXIPCV` and `LOQEPP` and accept glue's offered links; 'Quicklook…' on the
   ViSP dataset shows the VBI panel with the slit and the point, and a click on a VBI tile moves the ViSP point.
   A region on the ViSP map shows on VBI as a band across the frames of those steps: by design, say if it reads
   as a fault. The two 2024-07-05 SST cubes, linked, show a region 1.7 to 1.9 arcsec off between them: the
   files' own pointing.
9. **Fitting.** 3620104038, whose C II 1336 and Si IV 1403 windows stand in for those of 3610108077, which is not on
   this machine. Follow the analyses guide's 'Line fit maps' on Si IV 1403 and its 'Building the model' recipe on
   C II 1336, each as far as 'Fit every spectrum': say what reads wrong or is missing (the builder's options are
   settled, D98, D99). Saturation waits for the pin's move, as main cannot open the flare 3860258481
   (`/data_slow/IRIS`): a fit there leaves saturated samples out and says how many (D87).
10. **Blink's edge cases**, accepted as they are (user, 2026-12-24): say if one reads as a fault. In 9's load, set
    a blink up between the two windows as `MANUAL_CHECKS.rst` item 17 does. Untick a layer between 'Set blink
    partner here' and 'Blink'; set a partner while its own layer is hidden; and, blinking within one cube, untick a
    layer before stopping.
11. **glue-qt #68 on this desktop** (`wp0-qt68-macos-pass`). In a new env with the `macos-integration` branch of
    the user's glue-qt fork: text is at 9 pt, where main draws 8 pt, the status bar's text and the 24 px toolbar and
    list icons read well, and nothing is cut off in the toolbars, the data list or the layer list.
12. **Two guide recipes.** The analyses guide's 'Rest wavelength from a measured line': ticking the window's own
    layer in 'Plot Layers' shows the whole raster's mean spectrum, and 'Fit' fits it. The loading guide's 'AIA and
    HMI maps', with two maps: glue's 'Link Suggestions' comes up as they load, with 'Apply'.

Not possible yet: IRIS with DKIST and with SST data on a co-observed pair. This machine has none: a public pair is
to be found.

### Mac, at the app's last rebuild

One sitting when the app is rebuilt, which comes last (`wp0-release-tracking`). In this order:

1. **The recipe.** Bring the environment of `MACOS_APP.rst` to main's floors before the build. conda-forge's pyqt6
   (6.12.0; the recipe pins 6.11) and dkist (1.17.0) are below them: `plan_tooling/make_env_mac.sh` takes both
   from PyPI. The recipe's irispy line takes main's pin, and its unpinned gwcs must not be 1.0.4, which irispy main
   excludes.
2. **Build and check.** `packaging/macos/build_app.sh`, then `smoke.py` both ways of the recipe's 'Checking the
   app': neither reports a failure.
3. **Install.** The recipe's 'Installing': the app dragged into `/Applications` opens from there, 'Browse
   observations…' opens a quicklook, and a double-clicked `.glu` opens in the app.
4. **`MANUAL_CHECKS.rst`**, all of it, in the app.
5. **The browser's messages.** Do they show under the progress bar? The loading guide's two browser screenshots
   show one inside the bar: remake them here (`docs/make_screenshots.py`, on the Mac's data).
6. **A quit while an analysis runs.** Start 'IRIS: line maps…' on a large window and quit glue before it ends: glue
   quits with no crash report.
7. **Install from nothing.** The docs' landing page, steps 1 to 4, in a new environment: `glue` starts, and its
   Plugins menu has 'Browse observations…'.
8. **glue-qt #68** (`wp0-qt68-macos-pass`), on PyQt6: font, menus, Cmd-Tab, Dock name. Its branch conflicts with
   glue-qt's main: its one rebase comes after this look and the Linux one.

### A Windows machine

None is named here: which machine is for the user's word. On it:

1. **Install from nothing**, as the Mac's step 7, from the Miniforge Prompt.
2. **`MANUAL_CHECKS.rst`**, all of it.
3. **By eye**, as CI skips both tests there, its display having no font. The Point window: every readout shows
   whole, the label takes the width left, and nothing scrolls sideways. A session of two quicklooks, saved and
   opened again: each tab's panels and Point window are where they were.
4. **A session across systems.** Save a session with relative paths, copy its folder to Linux or the Mac and open
   it there: by glue's code it holds backslashes and will not open. Report what it does.

## Tooling in git

The plan branch is one commit on top of `main` (2026-11-11): after an edit, `git commit --amend`, and after main
moves, `git rebase origin/main`; either way `git push --force-with-lease origin plan`, and another machine's
checkout then takes `git fetch` and `git reset --hard origin/plan`. Nothing of the branch's earlier history is kept.

`IRIS_PLAN_PROTOTYPES/`:

- `run_checks.py`: the test runner (isolated HOME and caches; see the plan's Validation, and the Linux machine's
  command above).
- `plan_tooling/`: what each does, and what is to change before it is used. Until then the plan is edited by hand
  after a merge, as its 'How to use this plan' says.
  - `pr_cycle.sh KEY TITLE BODYFILE CTYPE CTEXT` pushes branch KEY from `~/Git/glue-solar-KEY`, opens a draft PR,
    commits its changelog fragment, waits for CI and, if every check passes, marks it ready and merges it.
    `pr_cycle_nocl.sh` differs by one line, which skips the fragment for `CTYPE none`.
  - `ship.sh`, same arguments, with `PLAN_SCRATCH` set, runs the cycle and, once merged, `plan_record.py`, commits
    the plan and removes the worktree; `ship_locked.sh` runs one `ship.sh` at a time. To change: `plan_record.py`
    stops, after the merge, where the plan has no 'Main is at <sha> (#N).', and leaves the heading of an emptied
    **Q**; `ship.sh` adds a commit and pushes plainly, where the plan branch is amended and force-pushed, and
    removes `<plan checkout>-KEY`, which on Linux is not the worktree `pr_cycle.sh` used.
  - `plan-item-workflow.js`, for the Workflow tool (args key, item, extra, scratch), runs an implementer, a review
    and a fix pass. To change: its paths are the Mac's, and it names the baseline and floor envs D104 replaced and
    asks for the suite in both.
  - `resolve_additive.py FILE...` resolves merge conflicts where both sides only added text. Nothing to change.
  - `make_env_mac.sh` builds the Mac env. To change before its next use: its irispy line takes main's pin, and its
    unpinned gwcs must not be 1.0.4.

  Never SendMessage an agent inside a running workflow: it starts a duplicate.
- `upstream_review_20261019/`: UPSTREAM_REVIEW.md's four section tables, brief and reproducers (`wp0-upstream`).
  Every performance finding (R1-R37, S13, SST1-SST13) is a row there; `performance-detail.md` beside them keeps
  each one's approach and measurements (from GLUE_SPEED.md, checked against the installed releases on 2026-11-11).
- `upstream_drafts_20261029/`: the checklist of what to open or post upstream (its README), the PR bodies
  (`prs/`), the notes on the rebased glue drafts (`drafts/`) and the issue and comment texts (`reports/`).

## Worktree and git rules

`git -C <path>`, never `cd` then git; a long probe gets its own detached main checkout; remove a worktree only after
its PR is confirmed merged (`git merge-base --is-ancestor <head> origin/main`) and no run uses it; stage named files
only, never `git add -A`; never run Python with a checkout as the working directory.
