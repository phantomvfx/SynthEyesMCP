---
name: syntheyes-vfx
description: Use when tracking, matchmoving or solving a shot in SynthEyes through the `syntheyes` MCP (tools like mcp__syntheyes__status, new_scene_and_shot, run_action, export). Covers the VFX production workflow from plate intake to auto-track, solve QC, cleanup, save and export to Nuke/Maya/Blender/Alembic/FBX, plus dialog handling and safety rules. Triggers on "track this plate", "solve the camera", "matchmove", "SynthEyes", "export the camera to Nuke".
---

# SynthEyes matchmove with the `syntheyes` MCP

Drive a local SynthEyes Pro to turn a plate into a solved camera (and
trackers) and hand it to comp/3D. You are assisting the artist who owns the
license: work interactively, report what you did, never process shots in bulk
unattended.

Tools are named `mcp__syntheyes__<tool>`. Marked **[verified]** = exercised live
against SynthEyes 2026.2; **[manual]** = from the SynthEyes manuals but not
exercised here, so go carefully, use undo blocks, and tell the artist.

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

1. Save `<shot>_track_v001.sni` (solved, lens parameters solved, before the
   workflow).
2. Lens Workflow with 1001 Undistorted(1) = false, **1002 Redistorted(2) =
   true**, 1003/1004 = false, 1005 = true, then OK. The shot becomes an
   **overscan undistorted** image that keeps every plate pixel: on the 2048x1080
   rooftop EXR it became 3072x1620 (1.5x), FOV 66.8 -> 89.3 deg, back plate
   24.892 -> 37.338 mm, focal unchanged (18.88 mm), lens parameters 0 (moved to
   the image prep), `rmserr` unchanged. Check `status` for `crash_warning`.
3. Save as `<shot>_track_v002_2pass.sni`.
4. Exports from this scene:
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

### Layout cones (markers for the Blender layout) **[verified]**

On the FINAL scene (after any lens workflow, before export):
`add_layout_cones()` puts one cone mesh per solved camera tracker, named
`cone_<tracker>`. The mesh pivot (the cone's tip) sits exactly on the solved
point, and the cone opens up along the scene's up axis (Z-up by default), so
ground contacts and heights read clearly in layout.
- **Size:** automatic, 2.5% of the median camera-to-point distance; it was
  1.15 units tall on the rooftop. Set `size` for a fixed height.
- **Filtering:** `max_error_hpix` drops weak points; `trackers=[...]` picks
  points by name. `replace=true` (the default) swaps out an earlier set by
  deleting every mesh named `cone_*`. The result lists `removed_names`; check
  it if the artist made their own `cone_` meshes.
- **Undo:** the whole add is one undo step.
- **Not supported:** trackers on moving objects are refused for now.

Save, then export. Verified on the rooftop two-pass scene (62 cones added in
0.8 s), each format imported into headless Blender:
- **`Blender (Python)`:** each cone tip, seen through the exported camera,
  lands on its SynthEyes 2D track: 132 samples over 3 frames, mean 0.19 px,
  max 0.76 px at 3072x1620. Every cone's mesh has the right shape in world
  space (tip lowest, height and radius as reported).
- **`Alembic 1.5+`:** cone positions are identical to the .py import.
- **`Filmbox FBX`:** cone positions match after a uniform **x0.0254** scale,
  because SynthEyes writes the FBX in inches. Its camera also imports into
  Blender with a WRONG focal length (34.89 mm on a 37.338 mm sensor, about 56
  deg instead of 89.3 deg). **Don't use FBX for the Blender camera**; use the
  .py or Alembic export.
- **Up axis:** a Z-up scene (axisMode 0) and a Y-up scene (axisMode 1) give
  identical results. Axis mode 2 (Y-up-left) is untested.

Re-run the check with `tests/blender_check_cones.py <export.py> <uv.json>
1001 [cones.abc cones.fbx]`. It runs in headless Blender, never in the
artist's open session.

The Alembic exporter also has its own "Create trackers chisels" option, which
puts small inverted pyramids at every tracker in Alembic only. The cones are
preferred because they are named per tracker, show up in SynthEyes for QC, and
go out with every exporter.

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
`get_attr_frames` · `set_attr` · `prune_trackers` · `list_actions` · `run_action` · `popup_info` ·
`popup_click` · `new_scene_and_shot` · `add_shot` · `open_scene` ·
`save_scene` · `export` · `set_ui` · `run_python` · `disconnect` ·
`close_syntheyes`. `run_python` has `hlev` (SyPy3 SyLevel), `undo(title)` and
`to_json`; state persists between calls. Reference: `SizzleManual.pdf` and
`SyPyManual.pdf` in the SynthEyes `Documentation` folder.
