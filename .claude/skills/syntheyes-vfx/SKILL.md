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
`popup.open` is false. (150 frames at 720x480 solved in a few seconds.)
Re-solve after edits with `run_action("Solve/Go!")` or `"Any/Go!"`
**[manual: names exist, re-solve not exercised]**.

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
- Removing specific bad trackers: `run_python(undo_title="Delete bad trackers",
  code=...)` using `hlev.Delete(tracker)` on the worst `errorHpix` ones
  **[manual API; list them to the artist first]**. Everything inside
  `undo_title` is one Ctrl+Z for the artist.
- Re-solve (section 2), then re-run the QC and report before/after numbers.
- Never delete more than a small fraction of trackers without asking; say how
  many you removed and why.

## 5. Coordinate system, scale, lens

- Automatic coordinate system is offered by the auto-solve dialog. Floor, axis
  and real-world scale normally come from supervised choices the artist makes
  on-screen: ask rather than guess. Constraints can be scripted via tracker
  attributes (e.g. `lockPos`, `axisLock`) **[manual, unverified]**.
- Known lens: confirm `lensMode`/`fl` with the artist before trusting a solved
  FOV. `fov`, `fl`, `lensMode` (1 = fixed) **[verified readable]**.
- Distortion deliverables exist as exporters (`Nuke Distortion Grid`,
  `Distortion Map (OpenEXR)`): ask whether comp needs undistort/redistort.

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
- If a call fails with "connection lost", SynthEyes was closed or crashed:
  `status`, then `launch`. Do not loop retries.
- Never work around the license terms: interactive, one machine, directed by
  the artist; no unattended batch farms, shared licenses or third-party services.

## Tool cheat sheet

`status` · `launch` · `scene_summary` · `list_objects` · `get_attr` ·
`get_attr_frames` · `set_attr` · `list_actions` · `run_action` · `popup_info` ·
`popup_click` · `new_scene_and_shot` · `add_shot` · `open_scene` ·
`save_scene` · `export` · `set_ui` · `run_python` · `disconnect` ·
`close_syntheyes`. `run_python` has `hlev` (SyPy3 SyLevel), `undo(title)` and
`to_json`; state persists between calls. Reference: `SizzleManual.pdf` and
`SyPyManual.pdf` in the SynthEyes `Documentation` folder.
