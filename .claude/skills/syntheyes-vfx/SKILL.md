---
name: syntheyes-vfx
description: Use when tracking, matchmoving or solving a shot in SynthEyes through the `syntheyes` MCP (tools like mcp__syntheyes__status, new_scene_and_shot, run_action, export). Covers the shot pipeline from plate intake to auto-track, solve QC, lens workflow, layout cones, the versioned tracking delivery (Alembic camera, Nuke .nk, manifest), the Nuke v000 comp with ACES PNG layout plates, and the hand-off note for Blender layout; plus exports, dialog handling and safety rules. Triggers on "track this plate", "solve the camera", "matchmove", "SynthEyes", "deliver the track", "hand off to layout", "export the camera to Nuke".
---

# SynthEyes matchmove with the `syntheyes` MCP

Drive a local SynthEyes Pro to turn a plate into a solved camera (and
trackers) and hand it to comp/3D. You are assisting the artist who owns the
license: work interactively, report what you did, never process shots in bulk
unattended.

Tools are named `mcp__syntheyes__<tool>`. Marked **[verified]** = exercised live
against SynthEyes 2026.2; **[manual]** = from the SynthEyes manuals but not
exercised here, so go carefully, use undo blocks, and tell the artist.

## The shot pipeline (follow this order)

The artist gives a shot; you deliver a tracked camera, plates and notes for
the comp (NukeX) and the Blender layout skill:

1. **Intake**: sections 0-1 (load the plate, ask what is missing).
2. **Track + solve, QC**: sections 2-4. Know `rmserr` and the worst trackers.
3. **Lens**: real distortion? `apply_lens_workflow(save_before=...)`
   (two-pass overscan). No distortion: skip.
4. **Cones**: automatic, 12, inside `deliver_track` (or `add_layout_cones`).
5. **Delivery**: `deliver_track(project_root, shot)` -> `shots/<shot>/track/v001/`
   (final `.sni`, layout Alembic, Nuke `.nk`, `pointcloud.json`, `manifest.json`).
6. **Comp + PNG plates**: `build_nuke_comp(project_root, shot)`, poll
   `nuke_comp_status` until `complete` (headless Nuke, a few minutes).
7. **Hand-off**: `write_handoff(project_root, shot, notes="...")` ->
   `HANDOFF.md` + `layout_setup_blender.py`. Report its status line to the
   artist: READY / READY WITH WARNINGS / NOT LAYOUT QUALITY.

Each step refuses if the one before it is not done; the error says what to run.

## 0. Preflight

1. `status`. If `connected` is false nothing is open yet; most tools launch
   SynthEyes automatically. If `process_alive`/`pid` show a running instance it
   reattaches to it **with the artist's scene**; check `unsaved_changes` and
   `scene_file` before doing anything that replaces the scene.
2. If `exe_exists` is false, stop: `SYNTHEYES_EXE` must point at
   `SynthEyes64.exe`.
3. Gather from the artist (ask only for what is missing): full path to the
   first plate frame (or movie), frame range/handles, show/shot name and where
   to save (`.sni` path) and export, target app and its version, whether the
   lens/sensor is known (focal length, back-plate width), and whether the shot
   has a moving subject or needs a floor/scale reference.

## 1. Load the plate

- `new_scene_and_shot(path)` **discards the current scene**; refuse if
  `unsaved_changes` is true unless the artist agrees. Paths must be full paths.
  **[verified]**
- Opening an image sequence makes SynthEyes write an `.ifl` file beside the
  frames. Point at a copy, or tell the artist.
- Frames in SynthEyes are **0-based**. `status.anim_range` gives the range.
  If the show uses 1001-based frames, remember the offset when reading results
  and **check the first frame number in the exported file** **[manual:
  `frameFirstOffset`, `matchFrameNumbers`]**.
- `scene_summary` and confirm size, length and aspect against what the artist
  expects before spending time tracking.

## 2. Auto-track and solve

```
run_action("Summary/AUTO")        # starts full-automatic track + solve  [verified]
```
It returns immediately. Do **not** use `wait=true`.

Then poll `status` (about every 1–2 s) and handle `popup`:

- **"Full-automatic track and solve" Yes/No/Cancel**: "Create a coordinate
  system automatically…?" It may not appear (it did not on repeat runs).
  Ask the artist; if they have no preference, **No** keeps their options open.
  Answer with `popup_click("yes"|"no"|"cancel")`. **[verified]**
- **Progress dialogs** (title like "Computing Blips", a **Stop** button): just
  wait. Never click Stop unless the artist asks.
- Any other dialog: show the artist its text (`popup_info`), then decide.

Done when `scene_summary` shows trackers > 0, the camera `solved` is true and
`popup.open` is false. (150 frames at 720x480 solved in a few seconds; 179
frames of 2K EXR took ~35 s.) **Do not read QC numbers while a dialog is
open.** Titles cycle through "Computing Blips", "Creating Initial Solution",
"Optimizing" and "Cancelled" (a normal solver stage, not a failure) before the
dialog finally closes; a read taken mid-solve gave `rmserr` 7.5 where the
finished solve gave 2.3 **[verified]**.
Sometimes (about 1 run in 3 on the rooftop plate) the solver log dialog titled
**"Cancelled"** (OK / Cancel / Copy buttons) stays open and waits; the solve is
already applied. If it has not changed for ~5 s, `popup_click("OK")`.
If `popup_info` shows `blocked_by`, another SynthEyes dialog is on top: answer
it with `popup_click(<button>, dialog=<that title>)`.
Re-solve after edits with `run_action("Any/Go!")` and wait the same way
(~2 s on an already-tracked 2K shot) **[verified]**.

**Set the lens before auto-solving if the lens is known or can be guessed.**
Default `lensMode` is 1 (fixed, solver finds one FOV), and on a shot with a
near-static camera, distant scene and moving actors that can land on absurd
values (12.8° / 140° FOV seen) and a bad solve. Setting
`set_attr(kind="camera", name=<cam>, attr="lensMode", value=0)` then
`attr="fov", value=<degrees>` **before** `Summary/AUTO` holds the lens
**[verified]**. `lensMode`: 0 known, 1 fixed (default), 2 zoom, 3 known with
estimate. FOV (deg) from focal length: `2*atan(back_plate_width/(2*fl))`;
`backPlateWidth` is readable on the shot. A guessed FOV is not a real lens: see
section 5.

## 3. QC the solve (always, before export)

Read numbers, don't eyeball: **[verified attribute names]**

- Camera: `get_attr(kind="camera", name=<cam>, attr="rmserr")` = overall solve
  RMS error in **hpix** (half-pixels). Also `isSolved`, `fov`, `fl`,
  `isFOVSolved`. Good footage gave `rmserr` ≈ 0.3.
- Trackers: `list_objects(kind="trackers", object=<cam>, limit=500,
  attrs=["nm","isSolved","error","errorHpix","isFar"])`. Use **`errorHpix`**.
  `error` is in normalized U units (≈0.001), not pixels. Sort by `errorHpix`
  and report count, median, max and the worst 5.
- Rules of thumb (not SynthEyes limits; confirm the show's tolerance):
  per-tracker `errorHpix` over ~1.0, or `rmserr` over ~1, deserves a look; over
  ~2 it needs fixing before delivery.
- Check for unsolved trackers (`isSolved` 0), implausible `fov`/`fl` versus the
  known lens, and the camera path: `get_attr_frames(kind="camera", name=<cam>,
  attr="trans", start, end, step)` returns `XFM` rows+pos per frame; look for
  pops/jumps between consecutive frames.
- Say what you cannot judge: the visual stick of the track in the viewport. The
  MCP has no screenshot tool. If a look is needed, ask the artist or use
  computer-use on the SynthEyes window.

## 4. Clean up and refine

- `run_action("Clean up trackers")` opens SynthEyes's cleanup dialog
  **[manual: action exists, dialog not exercised]**: read it with `popup_info`,
  confirm thresholds with the artist, then `popup_click`.
- **`prune_trackers(max_error_hpix, object=<cam>)`** **[verified]** deletes
  trackers above an `errorHpix` threshold (and unsolved ones unless
  `include_unsolved=false`). Workflow:
  1. Call it as-is: `dry_run` defaults to true and returns counts, the 20 worst
     names and errors. Show the artist.
  2. If they agree, call again with `dry_run=false`. One Ctrl+Z restores.
  3. It refuses (deletes nothing) if it would take more than `max_fraction`
     (default 25%) of the trackers. A refusal usually means the problem is
     upstream (lens, solve mode, a moving subject), not bad trackers: fix that
     instead of raising the cap. Raise it only with the artist's agreement.
  4. Deleting does not update the solve: `run_action("Any/Go!")`, wait for the
     dialog to close, re-run QC.
- Prune gradually: thresholds like 3.0, then 2.0, then 1.5 hpix, re-solving and
  re-checking between passes. Trackers you remove at 3.0 change the solve, so
  one tight pass removes good trackers along with bad ones. Stop at the
  show's tolerance (about 1 hpix is the usual bar) or when you are down to
  roughly half the trackers; say how many you removed and why.
- For other edits, `run_python(undo_title=..., code=...)` with
  `hlev.Delete(tracker)`; read per-tracker values with `t.Get("errorHpix")`
  (`GetF(frame, attr)` is for per-frame values and needs the frame first).
- Re-solve (section 2), then re-run the QC and report before/after numbers.

## 5. Coordinate system, scale, lens

- Automatic coordinate system is offered by the auto-solve dialog. Floor, axis
  and real-world scale normally come from supervised choices the artist makes
  on-screen: ask rather than guess. Constraints can be scripted via tracker
  attributes (e.g. `lockPos`, `axisLock`) **[manual, unverified]**.
- Known lens: confirm `lensMode`/`fl` with the artist before trusting a solved
  FOV. `fov`, `fl`, `lensMode` (0 known, 1 fixed/solve it, 2 zoom, 3 known with
  estimate) **[verified]**.
- A low `rmserr` does not prove the FOV. On a shot with little parallax the
  solver can fit many FOVs about equally well (a sweep over 20/28/50/65° gave
  2.3, 2.3, 7.4 and 1.9 hpix, with 50° stuck in a bad minimum). Treat a swept or
  guessed FOV as provisional: tell the artist, and ask for the real focal
  length or run a lens-grid calibration before final delivery.
- Distortion deliverables exist as exporters (`Nuke Distortion Grid`,
  `Distortion Map (OpenEXR)`): ask whether comp needs undistort/redistort.

### Troubleshooting a bad solve (`rmserr` > ~2, many unsolved trackers)

Worked example **[verified]**: a 179-frame 2K linear ACES2065-1 EXR rooftop plate
(very gentle camera move, far skyline, an actor walking through) auto-solved to
`rmserr` 26 hpix, 43/120 trackers unsolved, FOV 12.8°. A Tripod re-solve was
worse (24 hpix, 139.9° FOV, camera stuck at one point). Fix path that worked:

1. Set the lens first (`lensMode` 0, plausible `fov`), then auto-solve:
   2.3 hpix.
2. If you do not know the lens, re-solve at a few FOVs (`set_attr fov` then
   `run_action("Any/Go!")`, wait, read `rmserr`) and keep the best, noting that
   it is a guess.
3. `prune_trackers` in passes (3.0 → 2.0 → 1.5 hpix) with a re-solve between
   each: 120 → 105 trackers, `rmserr` 0.55, median tracker 0.41 hpix.

Do not conclude Tripod mode just because the camera barely moves: it produced
nonsense here. Moving actors, sky and a far scene are the usual cause of
trackers that will not solve; pruning them is the fix. If pruning keeps
hitting the `max_fraction` cap, stop and ask the artist about masking or
supervised tracking. Linear (scene-referred) EXR input tracked acceptably; if
trackers are sparse in very dark or bright areas, mention exposure to the
artist rather than guessing.

### Undistorted image sequence (PNG, EXR, ...)

Only when the lens distortion is **known or measured**. A solved shot with weak
parallax can "find" a small distortion that is really noise: on the rooftop plate
an 8-parameter fit moved `rmserr` only 0.407 -> 0.399 (C2 +0.07..0.09, FOV
drifted 65 -> 67 deg). Do not undistort on a fit like that; get a lens grid
calibration, checklines or the real lens data, and tell the artist.

Workflow **[verified]** (SynthEyes 2026.2):

1. **Save a new version first** (`save_scene`): the lens workflow rewrites the
   image prep, tracker positions, FOV and back-plate width.
2. Distortion values. Default lens model is "Std. Radial 4th-order"
   (`lensType` 6); its parameters are **not** the classic `distortion`/`cubic`
   attributes (they stay 0). Solve them: `set_attr lensMode 1` (FOV solved),
   then in `run_python`: `c=hlev.Cameras()[0]`;
   `for i in range(1,int(c.Call('LensNParam'))+1): c.Set('lensmode%d'%i, 1)`;
   re-solve (`Any/Go!`, wait). Read with `c.Call('LensParam', i)` and
   `c.Call('LensParamName', i)` (C2, U2, V2, C4, U4, V4, HCTR, VCTR).
3. `run_action("Summary/Lens workflow")` opens "Advanced Lens Workflow".
   `set_dialog_value` by id: 1001 Undistorted(1) = true, 1002 Redistorted(2) =
   false, 1003 Undo earlier run = false, 1004 Clear related controls = false,
   1005 Use input's bit depth = true; then `popup_click("OK")`. It transfers the
   lens to the image prep, zooms to remove black edges, updates trackers, FOV
   (66.8 -> 64.1 deg here) and back-plate width (24.89 -> 23.64 mm, focal length
   unchanged). Do not run it twice (use "Undo earlier run" to redo).
4. `save_image_sequence(first_frame="<dir>\shot_undist.1001.png")` writes the
   processed frames: extension = format, the typed number = first frame (use the
   plate's, e.g. 1001), refuses to overwrite a sequence unless `overwrite=true`,
   waits, and returns `written`/`expected_frames`, and for PNG the size and bit
   depth (16-bit RGB for the EXR plate, 2048x1080, 179 frames ~1.1 GB, ~55 s).
5. **Colour warning for PNG.** SynthEyes writes the plate's values straight
   to PNG with no OCIO/ACES transform and clips above 1.0: 23-37% of pixels
   clipped on the linear ACES2065-1 rooftop plate, with a colour cast from the
   untransformed gamut. Fine to check geometry or track; not a grade-accurate
   or highlight-safe deliverable. For lossless output write `.exr` the same way
   (Shot Setup process/store depth must be float/half) and do any display
   conversion in comp. Say this to the artist.

### Distorted shot: two-pass deliverables (Blender layout + NukeX) **[verified]**

`Blender (Python)` **refuses** while the solver holds distortion ("You must run
the Lens Workflow script first"), so a distorted shot goes through the
**Redistorted(2)** (two-pass) lens workflow before the Blender export:

**Use `apply_lens_workflow(save_before=".../v001/<shot>_track_v001_prelens.sni")`**:
it does steps 1-2 below with guards (refuses without solver distortion, if a
workflow already ran, if cones exist, with a dialog open), then checks the
result (no crash warning, distortion 0, output bigger than the plate, `rmserr`
unchanged) and returns before/after values. First decide the distortion is
real (lens grid, known lens, clear solve gain): the tool can't tell noise from
a real lens. `lens_state` shows where the distortion is now. Afterwards the
open scene is renamed (not saved) from `..._prelens.sni` to
`<shot>_track_v001.sni`, so a later save never overwrites the backup.
**[verified]**

What it does (reference; don't redo by hand):

1. Saves the solved scene, lens parameters solved, as `_prelens.sni`.
2. Lens Workflow with 1001 Undistorted(1) = false, **1002 Redistorted(2) =
   true**, 1003/1004 = false, 1005 = true, then OK. The shot becomes an
   **overscan undistorted** image that keeps every plate pixel: on the 2048x1080
   rooftop EXR it became 3072x1620 (1.5x), FOV 66.8 -> 89.3 deg, back plate
   24.892 -> 37.338 mm, focal unchanged (18.88 mm), lens parameters 0 (moved to
   the image prep), `rmserr` unchanged. Check `status` for `crash_warning`.
3. `deliver_track` then saves the final `<shot>_track_v001.sni`.
4. Exports from this scene (all done by `deliver_track`; details for checking):
   - `Blender (Python)`: render 3072x1620, sensor 37.338 mm, lens 18.88 mm,
     frames 1001-1179. Its background image still points at the ORIGINAL
     distorted plate (and has `frame_start = 1`): the layout must use the
     undistorted overscan sequence instead. Save Sequence on this scene reads
     "Output size: 3072x1620, 179 frames", the same geometry as the camera.
   - `Alembic 1.5+` / `Filmbox FBX`: same overscan camera.
   - `Nuke (Current)`: always set "Remove Lens Workflow:" explicitly, because
     the exporter remembers its last value. Use
     `{"Timeline setup": "Match frames", "Use LensDistort node": true,
     "Allow solver distortion": true, "Remove Lens Workflow:": ...}`:
     - **"None" (use this; it matches Blender):** Root 3072x1620. The 2048x1080
       Read goes through Transform `Cam1UnXf` and Crop, then LensDistortion2
       **Undistort**, scaled to 3072x1620, preset "3DEqualizer/3DE4 Radial -
       Standard, Degree 4" with the solved coefficients. Camera2 has haperture
       37.338, focal 18.88 and no `win_translate`, which is the same camera as
       Blender. ScanlineRender renders at 3072x1620, then LensDistortion2
       **Redistort**, Transform `Cam1ReXf` and Crop, merged over the plate. The
       undistorted overscan plate from this tree is what the layout PNGs are
       written from (Nuke OCIO), so plate, PNGs, Blender and Nuke share one
       geometry.
     - "Undo earlier run": the native 2048x1080 setup. Camera haperture 24.892
       with a `win_translate` lens-centre offset, Undistort and Redistort at
       2048x1080, ScanlineRender overscan 143x89. It does NOT match the Blender
       camera, so don't use it for layout.
5. Undistorted shot (no distortion solved): skip the workflow; every export
   above uses the plate as is; PNGs are still delivered.

### Tracking delivery: `deliver_track` (one call) **[verified]**

After a solve that passed QC (and, for a distorted shot, after
`apply_lens_workflow`):

`deliver_track(project_root, shot, version=1, cones=12, overwrite=False, frame_step=0)` writes (`frame_step`: pointcloud sampling, see below)

```
<project_root>/shots/<shot>/track/v001/
  <shot>_track_v001.sni              final scene, with the cones
  <shot>_track_v001_prelens.sni      distorted shots only (from apply_lens_workflow)
  camera/<shot>_layout_v001.abc      PRIMARY: camera + 12 cone_* meshes
  camera/<shot>_cam_v001_blender.py  backup only (background = distorted plate)
  nuke/<shot>_track_v001.nk          camera (+ LensDistortion2 un/redistort)
  pointcloud.json                    solved trackers: 3D + per-frame 2D pixels
  manifest.json                      written LAST
```

It refuses while the solver still holds distortion (the error says what to
do), refuses a non-empty version folder unless `overwrite=true` (use the next
version instead), adds 12 cones if none exist, and stops at the first failing
step. Nuke options used: Match frames, LensDistort node, solver distortion
allowed, Remove Lens Workflow "None", no meshes/screens, trackers as Axis cloud.

**`manifest.json` is the contract** for the comp and layout steps. Read it,
don't guess:
- `status`: "complete", or "failed" with `failed_step` and `error`. A folder
  without a complete manifest is not a delivery.
- `plate`: sequence path, `resolution` (source), `frames` (plate numbers, e.g.
  [1001, 1179]), `fps` and `fps_ratio` ("24/1.001").
- `camera`: `render_resolution` (overscan size for distorted shots),
  `focal_mm`, `sensor_mm` [w, h] (they go together), `fov_deg`, axes, units.
- `lens`: `distorted`, `workflow`, `overscan` (e.g. 1.5), the Nuke lens node
  preset, `prelens_sni`.
- `solve`: `rmserr_hpix`, trackers solved/total. `cones`: names, `picked`
  (why each), `median_error_hpix`.
- `files`: relative to the manifest folder, `primary` flags, known issues;
  `files.pointcloud` = "pointcloud.json".
- `layout_instructions`: lines to pass on as is (fps, resolution, frames,
  which background to use). `warnings` if any.

**`pointcloud.json`** (for the Blender layout skill): `shot`, `version`,
`frames` [first, last] (plate numbers), `image_size` [W, H] =
`camera.render_resolution` (overscan size on distorted shots), `coords`
("SynthEyes world, axis mode Z-up, scene units"), `sampling` {`step`,
`frames`: plate numbers read}, and `trackers`: every **solved** camera
tracker with `name`, `pos` [x, y, z] (= its `wvec`), `error_hpix`,
`lifetime` (valid / sampled frames), `far`, and `uv` {"1001": [px, py], ...}
in render-image pixels, origin top-left (`px = (u + 1) / 2 * W`), only on
sampled frames where the tracker is valid.

Sampling (`frame_step`, on both `deliver_track(..., frame_step=0)` and
`export_pointcloud(..., frame_step=0)`): `0` = **auto, decided per shot**.
It estimates the read as solved camera trackers x frames x 3 calls / 3,000
calls/s; if that is <= 60 s it reads every frame (step 1), otherwise every
5th frame plus the first, middle and last (step 5). Rooftop: 62 x 179 x 3 /
3,000 = ~11 s -> every frame. `frame_step=N` (N >= 1) forces every Nth frame
plus first, middle and last (N = 1: every frame); negative values are
refused. The step used and the frames read are in `sampling` {`step`,
`frames`}; only those frames have `uv`. For a delivery made before this
existed: `export_pointcloud(project_root, shot, version=1)` opens the
delivered `.sni` (refuses with unsaved changes), writes the file, sets only
`files.pointcloud` in the manifest, never saves the scene; refuses an
existing `pointcloud.json` unless `overwrite=true`.

Verified on the rooftop shot both ways: undistorted (e2e real-plate run) and
distorted (lens-test `.sni` -> `apply_lens_workflow` -> `deliver_track`;
delivered Alembic in headless Blender at 3072x1620, 23.976 fps: 12 cones,
mean 0.13 px, max 0.34 px).

### Nuke v000 comp + layout PNG plates: `build_nuke_comp` **[verified]**

After `deliver_track`: `build_nuke_comp(project_root, shot)`, then poll
`nuke_comp_status(project_root, shot)` every ~30 s until `state` is
`complete` (or `failed`, with the reason). It runs a **headless** Nuke
(`NUKE_EXE`, default Nuke 17) in the background, never the artist's open
Nuke. The Nuke MCP can open the finished comp to look at it.

```
shots/<shot>/comp/v000/<shot>_comp_v000.nk   the start comp
shots/<shot>/comp/v000/qc/*.png              3 QC frames (first/mid/last)
shots/<shot>/comp/v000/comp_manifest.json
shots/<shot>/track/v001/plates/<shot>_undist_v001.####.png   (or _plate_
                                             when there is no distortion)
```

- **Comp:** OCIO with Nuke's built-in ACES 1.3 studio config. Plate EXR
  Read as **ACES2065-1**. The SynthEyes camera, lens and tracker tree is
  pasted in. Root = render resolution (3072x1620 overscan when distorted),
  plate frames, exact 23.976. `Write_comp_exr` (ACES2065-1, 16-bit half) sits
  on the final redistorted 2048x1080 output and is **not rendered**. SynthEyes'
  own "cubes over plate" merge there is **disabled** (labelled), so the comp
  renders a clean plate until real CG goes in; enable it to eyeball the track.
  `Write_layout_png` and `Write_qc_png` use **sRGB - Display / ACES 1.0 - SDR
  Video**, 8 bit, and are **disabled after rendering**, so Render All can't
  overwrite the delivered plates.
- Verification also renders one frame of `Write_comp_exr` to temp: the clean
  comp gives the plate EXR back exactly (rooftop: 0.0 difference over 60
  samples), which checks the ACES2065-1 in/out path with real pixels.
- **Layout PNGs (always produced):** distorted shot = plate through SynthEyes'
  LensDistortion2 Undistort at the overscan size, the same geometry as the
  Alembic camera; undistorted shot = the plate itself. About 1.3 s a frame at
  3072x1620 (179 frames in 4 min).
- **Checked against SynthEyes' own undistort** (`tests/blender_compare_undistort.py`,
  same two-pass scene, ~220 corner patches over 3 frames): median offset
  0.15 px, p95 0.63 px, a constant ~0.12 px x shift (filter / pixel-centre
  convention), no growth toward the edges, so the lens model matches. The
  method's own noise floor is 0.03 px median. Sub-pixel; fine for layout.
- **Status checks before anything is recorded:** reopens the saved comp
  headless and checks the config, Root format, frames and fps, the Read
  colourspace, node sizes and Write settings; counts the PNGs (all frames,
  plate numbers) and checks size and 8 bit. Only then is `layout_plates` added
  to the track `manifest.json` (path, frames, resolution, colourspace). A
  rebuild first marks it `rendering`.
- Look at the QC frames (cubes on the tracked features). A comp saved by Nuke
  17 uses Nuke 17's config name; older Nukes (16.1 ships the `ocio-v2.3`
  variant) need the config switched on open.
- Refuses to replace an existing comp or plates without `overwrite=true` (or
  use `comp_version=1`).

### Hand-off note: `write_handoff` **[verified]**

Last step, after `nuke_comp_status` says `complete`:
`write_handoff(project_root, shot, notes="<anything the layout artist must
know>")`. It refuses until the PNG plates are complete. It writes into
`track/v001/`:

- **`HANDOFF.md`**: status line, warnings, shot table (frames, fps ratio,
  plate and render size, lens, camera focal/sensor, solve grade), files
  (which to use and which not), exact Blender setup steps, scale/axes/cones,
  colour (PNGs are display-referred, not lighting reference), the Nuke comp,
  known issues, your notes. Paths are relative to the note.
- **`layout_setup_blender.py`**: reference setup that reads `manifest.json`
  beside it: fps/base, frame range, render size, imports the Alembic, sets
  its camera active, puts the cones in `SynthEyes_cones` (render off), and
  puts the PNGs in the camera background (Start = first frame, Offset =
  first - 1). It adds and sets only: never deletes, never saves.
- `manifest.json` gets a `handoff` pointer (written last).

**Status:** from the solve grade (skill rules of thumb: `rmserr` <= 1 hpix
good, 1-2 review, > 2 fix; also review when > 20% trackers are unsolved) plus
every manifest warning: READY, READY WITH WARNINGS or **NOT LAYOUT QUALITY**.
`deliver_track` now stores `solve.grade` and `camera.name`; older manifests
are graded on the fly. Say the status to the artist; don't hand over a NOT
LAYOUT QUALITY shot as if it were fine.

Verified in headless Blender on both shots (`tests/blender_check_handoff.py`):
fps, range, size, camera, cones hidden, and scene frames 1001/1090/1179 show
PNGs 1001/1090/1179. `tests/blender_check_cones.py` run on the setup script's
scene: cones at 0.13 px mean, 0.34 px max.

### Layout hand-off: ONE Alembic with the camera + 12 cones **[verified]**

(`deliver_track` does this for you; use it alone only for a one-off.)

This is the camera deliverable for the Blender layout. On the FINAL scene
(the two-pass scene for a distorted shot), run:

`export_layout_alembic(export_file="<root>/shots/<shot>/track/v001/camera/<shot>_layout_v001.abc")`

No input is needed. If the scene has no cones yet, it adds 12 by itself (see
"How the 12 are chosen" below). The Alembic holds only the camera, the cones
and one empty group node: tracker locators, the projection screen, chisels and
any other mesh are left out. Trackers are hidden only while the export runs;
`restored: true` confirms they are exportable again. The export uses Match
frames (plate numbers, e.g. 1001-1179), Y-up (Blender converts on import) and
the active shot only. Then **save_scene**, because the cones are now part of
the scene. It refuses to replace an existing file unless `overwrite=true`.

- **Frame rate:** Alembic stores time in seconds. The Blender scene MUST use
  the shot's rate, which the result gives as `fps` (rooftop: 23.976 = fps 24,
  fps_base 1.001). At the default 24 fps the camera drifts off the plate:
  errors reached 3.7 px by mid-shot. Put this in the hand-off note.
- **Resolution:** Alembic carries no render resolution. Set it from the shot,
  e.g. 3072x1620 for the rooftop overscan.
- **Bad solve:** `warning` appears when the chosen points still have a median
  error over 1 hpix. That is not layout quality: fix the solve or tell the
  artist.
- **Verified** on the rooftop two-pass scene, with the Alembic imported into
  headless Blender at 23.976 fps and 3072x1620. Every cone tip projects onto its
  SynthEyes 2D track: 48 samples over 5 frames, mean 0.13 px, max 0.34 px.
  Cone shapes were checked in world space.

#### How the 12 are chosen (`add_layout_cones(count=12)`, also usable alone)

1. Pool: solved camera trackers tracked for at least 25% of the shot, with
   error in the better half, and no far outliers beyond 3x the median camera
   distance (sky and far background don't help layout). The pool relaxes if
   it is too small.
2. Quality per point, from its error rank and its lifetime.
3. Spread: farthest-point sampling in 3D. It starts at the best point, then
   keeps taking the point farthest from those already chosen, weighted by
   quality. The dozen cover the set instead of clustering.

`picked` lists each choice with errorHpix, % tracked and camera distance. On
the rooftop it chose 12 of 62: all errorHpix 0.13-0.22, mostly tracked
94-100%, 25-110 units from the camera. Other options: `count=0` = every solved
tracker, `trackers=[...]` = exact names, `max_error_hpix` = hard limit, `size`
= fixed height (auto is 2.5% of the median camera distance). `replace=true`
removes earlier `cone_*` meshes and lists them in `removed_names`. Each add is
one undo step. The tip sits on the point and the cone opens up the scene's up
axis. Moving-object trackers are refused for now.

Other formats, checked in headless Blender:
- **`Blender (Python)`:** cones match: 0.19 px mean over 132 samples, and the
  exported scene is set to the shot fps.
- **`Filmbox FBX`:** cone positions are right after a x0.0254 scale (inches),
  but **the camera imports with the wrong focal length** (about 56 deg instead
  of 89.3 deg). Don't use FBX for the camera.
- **Up axis:** Z-up and Y-up scenes are identical. Axis mode 2 is untested.

Re-check any export with `tests/blender_check_cones.py <file.py|file.abc>
<uv.json> 1001 [--res WxH --fps 24/1.001] [other.abc other.fbx]`. It runs
in headless Blender, never in the artist's open session.

### Dialog fields in general

`popup_info` lists controls with ids and enabled flags; `set_dialog_value(
control=<id or label>, value=...)` sets edits, spinners (float), checkboxes
(bool) and dropdowns (option text or number) and returns `now`, the value read
back: check it. Buttons go through `popup_click`. Standard Windows file dialogs
work too (click the "..." button by id, set the Edit with id 1001, click Save).
`Summary/*` actions auto-switch SynthEyes to the Summary room.

## 6. Save, then export

- **Save first.** `save_scene(path="<shot>_v001.sni")`. It will not overwrite a
  different existing file without `overwrite=true`; use a new version name
  instead of overwriting. `run_action("Save Next Version")` also exists
  **[manual]**. **[save_scene verified]**
- `export(export_type, export_file)` waits for the file to land and returns
  `written`, `bytes`. **[verified]** `export_type` is the exporter's title
  exactly as in File > Export:

  | Target | export_type |
  |---|---|
  | Nuke | `Nuke (Current)` |
  | Blender | `Blender (Python)` |
  | Maya | `Maya ASCII Updated` |
  | Any DCC | `Alembic 1.5+`, `Filmbox FBX` |
  | Houdini | `Houdini Camera Clip`, `Houdini Script` |
  | Cinema 4D / Max | `Cinema 4D Python`, `Max Script v6/later` |
  | Fusion / AE | `Fusion Composition`, `AfterEffects Javascript` |
  | Sanity check | `Plain Camera Path` (text) |

  More titles: first line of each script in `<SynthEyes>\scripts` (`//SIZZLEX
  .ext Title`). A wrong name returns `written:false` and a dialog "Unknown kind
  of export?": `popup_click("ok")` and retry.
- Exporters may show option dialogs; if `written` is false check `popup`.
- **Exporter options [verified]:** `export(..., options={label: value})` runs the
  exporter from its menu, fills its settings dialog by the label text, checks
  every value reads back and only then exports; `options={}` = current values
  through the dialog. Unknown label or bad dropdown value: error listing the
  labels/choices, dialog cancelled, an existing target file restored (SynthEyes
  itself deletes it on cancel). "Open the exported file", "Message at end" and
  "Export to clipboard?" are forced off. Nuke (Current) labels include
  "Timeline setup" (Active part / Entire shot / Match frames; Match frames keeps
  the plate's own numbers and ignores "Starting frame#"), "Starting frame#",
  "Use LensDistort node", "Allow solver distortion", "Maya Overscan %",
  "STMap File Type", "Projection screens", "Output trackers as:".
- Ask before overwriting an existing export. Name files with show/shot/version.
- Verify downstream: frame range and first frame number, axis/up (SynthEyes
  scene axis mode), units/scale, and camera name in the destination app. Tell
  the artist what to check on their side.

## 7. Report back

Finish with a short handoff: plate + range, solve result (`rmserr`, tracker
count/solved, worst `errorHpix`, FOV/focal length), what you changed (deleted
trackers, re-solves), saved `.sni` path, export paths and types, and open
issues/risks. Keep SynthEyes open on the scene unless the artist asks you to
close it.

## Safety rules

- Before anything that replaces or closes the scene (`new_scene_and_shot`,
  `open_scene`, `close_syntheyes`, action `New`), check `unsaved_changes`. A
  "Scene changed, save file?" dialog is real work at risk: ask, don't click No.
- Scene edits are undoable (`set_attr`, `run_python(undo_title=...)`); UI and
  action clicks are not part of those undo blocks.
- Unknown attribute names silently read as `null`. A surprising `null` usually
  means a typo: check `list_actions` or the Sizzle manual's attribute names.
- If a call fails with "connection lost", SynthEyes was closed or crashed.
  Run `status`, which shows `lost` if the process died. Every other tool then
  refuses on purpose, so nothing runs on a fresh empty scene. Tell the artist
  that unsaved work is gone, then `launch` and `open_scene` the last saved
  `.sni`. Do not loop retries.
- **"SynthEyes Imminent Crash"**: `status` shows `crash_warning`, and save,
  export, open/new scene, `run_action` and `save_image_sequence` refuse. Do not
  click the dialog; tell the artist what was running and the last good `.sni`.
  Never trust a file saved after the warning.
- `open_scene` returns `opened: true` only when the scene file that is now
  loaded is the one asked for; anything else is a failure, so stop there.
- Never work around the license terms: interactive, one machine, directed by
  the artist; no unattended batch farms, shared licenses or third-party services.

## Tool cheat sheet

`status` · `launch` · `scene_summary` · `list_objects` · `get_attr` ·
`get_attr_frames` · `set_attr` · `prune_trackers` · `lens_state` ·
`apply_lens_workflow` · `deliver_track` · `export_pointcloud` · `build_nuke_comp` ·
`nuke_comp_status` · `write_handoff` · `add_layout_cones` ·
`export_layout_alembic` · `list_actions` · `run_action` · `popup_info` ·
`popup_click` · `new_scene_and_shot` · `add_shot` · `open_scene` ·
`save_scene` · `export` · `set_ui` · `run_python` · `disconnect` ·
`close_syntheyes`. `run_python` has `hlev` (SyPy3 SyLevel), `undo(title)` and
`to_json`; state persists between calls. Reference: `SizzleManual.pdf` and
`SyPyManual.pdf` in the SynthEyes `Documentation` folder.
