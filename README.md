# SynthEyes MCP

An [MCP](https://modelcontextprotocol.io) server that lets Claude (or any MCP
client) drive a **local SynthEyes Pro** through its SyPy3 Python API: open
plates, run auto-track and solve, read trackers and solved cameras, edit
attributes (undoable), answer SynthEyes dialogs, save scenes and export to
Nuke, Maya, Blender, Alembic, FBX and more.

Repo: <https://github.com/phantomvfx/SynthEyesMCP>
Built and tested against SynthEyes 2026 (26.02.4636), Windows 11, Python 3.11, `mcp` 1.30.

> Requires a licensed **SynthEyes Pro** (SyPy is Pro only). Not affiliated
> with Boris FX. See [Licensing](#licensing).

## Contents

- [Quick start](#quick-start) · [Tools](#tools) · [VFX skill](#vfx-skill-for-claude-code)
- [Behaviour worth knowing](#behaviour-worth-knowing) · [Tests](#tests) · [Layout](#layout) · [Licensing](#licensing)

## Quick start

```powershell
git clone https://github.com/phantomvfx/SynthEyesMCP L:\SynthEyesMCP
cd L:\SynthEyesMCP
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# SyPy3 ships inside SynthEyes: copy it into the venv (the manual's own method)
New-Item -ItemType Directory .\.venv\Lib\site-packages\SyPy3 -Force | Out-Null
Copy-Item "L:\Apps\BorisFX\SynthEyes 2026\SyPy3\*.py" .\.venv\Lib\site-packages\SyPy3\
```

Register with Claude Code (user scope, so it works in every project):

```powershell
claude mcp add syntheyes --scope user -- "L:\SynthEyesMCP\.venv\Scripts\python.exe" "L:\SynthEyesMCP\server.py"
```

Start a new Claude Code session so the tools load, then ask it to run `status`.

**Configuration** (optional environment variables; add with `-e NAME=value`):

| Variable | Default | Meaning |
|---|---|---|
| `SYNTHEYES_EXE` | `L:\Apps\BorisFX\SynthEyes 2026\SynthEyes64.exe` | SynthEyes executable. Change after an upgrade/move; no code edit needed. |
| `SYNTHEYES_LAUNCH_WAIT` | `60` | Seconds to wait for a fresh SynthEyes to start listening. |
| `SYNTHEYES_TIMEOUT` | `300` | Per-command socket timeout (seconds). A timeout is treated as a lost connection. |
| `NUKE_EXE` | `L:\Apps\Nuke17.0v1\Nuke17.0.exe` | Nuke used headless (`-t`) by `build_nuke_comp`. A plain Nuke license renders it (no NukeX needed). |

After a SynthEyes upgrade, re-copy SyPy3 (same `Copy-Item` as above) and update `SYNTHEYES_EXE`.

## Tools

| Group | Tools |
|---|---|
| Session | `status`, `launch`, `disconnect`, `close_syntheyes` |
| Scene | `scene_summary`, `list_objects`, `new_scene_and_shot`, `add_shot`, `open_scene`, `save_scene` |
| Data | `get_attr`, `get_attr_frames`, `set_attr` (undoable) |
| Solve cleanup | `prune_trackers` (delete trackers over an `errorHpix` threshold; dry-run by default, capped, one undo step) |
| Delivery | `deliver_track` (one call: versioned folder with the final `.sni`, layout Alembic, Nuke `.nk`, Blender backup, `pointcloud.json` (solved trackers: world position, error, far flag, per-frame 2D in render-image pixels keyed by plate frame) and a `manifest.json` contract with `files.pointcloud`), `export_pointcloud` (writes `pointcloud.json` for an existing delivery; opens its `.sni`, never saves), `lens_state`, `apply_lens_workflow` (two-pass Lens Workflow with guards: saves the pre-lens scene first, verifies the result) |
| Comp | `build_nuke_comp` (headless Nuke, background: v000 comp with ACES 1.3 OCIO, EXR as ACES2065-1, SynthEyes camera/lens tree; renders the layout PNG plates, sRGB / ACES 1.0 SDR), `nuke_comp_status` (progress; verifies, then records the plates in the manifest) |
| Hand-off | `write_handoff` (`HANDOFF.md` for the layout artist/skill: status READY / READY WITH WARNINGS / NOT LAYOUT QUALITY from the solve grade, exact Blender setup, files, colour, known issues; plus `layout_setup_blender.py`, a reference scene setup that reads the manifest) |
| Layout | `export_layout_alembic` (the hand-off: one Alembic with only the camera + layout cones; picks 12 cones itself if none exist), `add_layout_cones` (automatic choice of well-solved, spread-out trackers, or by name/all; tip on the point, auto-sized) |
| Actions & dialogs | `list_actions`, `run_action`, `popup_info`, `popup_click`, `set_dialog_value` (text, numbers, checkboxes, dropdowns, file-dialog names), `set_ui` |
| Output | `export` (waits for the file), `save_scene`, `save_image_sequence` (undistorted/processed frames as PNG/EXR/JPG/...; waits, verifies count) |
| Escape hatch | `run_python` (live `hlev`, persistent namespace, optional undo block) |

The server sends clients an `instructions` string listing the key Sizzle
attribute names (`wvec`, `trans`, `errorHpix`, `rmserr`, `isSolved`, ...).
Full reference: `SizzleManual.pdf` and `SyPyManual.pdf` in the SynthEyes
`Documentation` folder.

## VFX skill for Claude Code

`.claude/skills/syntheyes-vfx/SKILL.md` teaches Claude the production
workflow: plate intake, auto-track/solve, solve QC with real thresholds
(`rmserr`, `errorHpix`), cleanup, coordinate/lens questions to ask, save, export
to each target app, handoff report, and safety rules. It loads automatically
when Claude Code is opened in this repo. To use it in your show folders
install it at user level:

```powershell
New-Item -ItemType Directory "$HOME\.claude\skills\syntheyes-vfx" -Force | Out-Null
Copy-Item .\.claude\skills\syntheyes-vfx\SKILL.md "$HOME\.claude\skills\syntheyes-vfx\"
```

## Behaviour worth knowing

* **SynthEyes is launched by the server** with a private random port + PIN
  (`-l port -pin pin`, localhost only). It does not attach to a SynthEyes you
  started by hand (SyPy needs the port/PIN given at launch).
* **SynthEyes outlives the server, and the next session reattaches.** Claude
  starts a fresh server per session; SynthEyes (with your scene) stays open.
  Its pid/port/PIN are kept in `%LOCALAPPDATA%\SynthEyesMCP\session.json`, and
  the next server's `status` or first tool call reconnects to it instead of
  launching a second copy. Delete that file to forget a session.
  *Why WMI:* MCP clients run servers in a kill-on-close Windows job object that
  forbids breakaway, so an ordinary child process (even "detached") dies with
  the server and takes unsaved work with it. SynthEyes is therefore started via
  WMI `Win32_Process.Create` (outside the job, same desktop session). `status`
  reports `survives_server_exit`; it is false only if WMI is unavailable.
* **Never blocks on dialogs.** Actions use the "AndContinue" calls; look at
  `popup` in the result / `popup_info`, answer with `popup_click` (label match is
  case-insensitive and ignores `&`). Progress dialogs (Stop button) mean "still
  running": poll `status`.
* **Long jobs are asynchronous** (auto-track, solve): start with
  `run_action("Summary/AUTO")`, poll `status` / `scene_summary`.
* **Exporter names** are the titles in File > Export (the first line of each
  script in `<SynthEyes>\scripts`): `Nuke (Current)`, `Blender (Python)`,
  `Alembic 1.5+`, `Filmbox FBX`, `Maya ASCII Updated`, `Plain Camera Path`, ...
* **Unknown attribute names read as `null` instead of raising** (SynthEyes
  behaviour). A null can mean a typo. Frames are 0-based.
* **Safety:** `close_syntheyes` refuses with unsaved changes; `save_scene`
  refuses to overwrite a different existing file without `overwrite=true`; scene
  edits go through undo blocks (Ctrl+Z works); the server never quits SynthEyes
  when it exits, it only drops its socket.
* **Bug fixes in SyPy3** (patched at import in `bridge.py`):
  `SyPyCore.Send()` mishandles partial socket writes (replaced with `sendall`).
  `SyPyCore.Sync()` decodes each 4 KB `recv()` chunk on its own, so a
  multi-byte character split between chunks raises mid-reply and leaves the
  rest in the socket, after which every call reads the previous call's answer;
  replies are now read whole, decoded once, and a failed read closes the socket
  so the next call reconnects cleanly. A new connection must answer a version
  query before it is used.
* **Crash guard:** while SynthEyes shows its "Imminent Crash" dialog, `status`
  reports `crash_warning` and save/export/scene-changing tools refuse.
* Windows only (WMI launch, `ctypes.windll`).

## Tests

SynthEyes must not be running; the suites launch real instances and kill them.

```powershell
.\.venv\Scripts\python.exe tests\test_sync.py      # offline, no SynthEyes needed
.\.venv\Scripts\python.exe tests\test_pick.py      # offline: automatic cone choice
.\.venv\Scripts\python.exe tests\test_e2e.py
.\.venv\Scripts\python.exe tests\test_lifecycle.py

# optional: also run a real auto-track + solve + exports on your footage
# (use a COPY: SynthEyes writes an .ifl file beside image sequences)
$env:SYN_TEST_PLATE = "D:\copy\of\shot.0001.jpg"
.\.venv\Scripts\python.exe tests\test_e2e.py

# optional: the distorted path (Lens Workflow + delivery) on a COPY of a solved
# .sni whose solver holds lens distortion
$env:SYN_TEST_LENS_SNI = "D:\copy\of\solved_with_distortion.sni"
# optional: also build the Nuke comp + render the PNG plates for each delivery
# (headless Nuke, NUKE_EXE; adds ~10 min)
$env:SYN_TEST_NUKE = "1"
```

`tests\blender_check_handoff.py <track_dir>` (headless Blender) runs the
hand-off's `layout_setup_blender.py` and checks fps, range, size, camera and
that scene frame N shows PNG N.
`tests\blender_compare_undistort.py` (headless Blender) measures, patch by
patch, whether two undistorted sequences put pixels in the same place, e.g.
Nuke's layout PNGs vs SynthEyes' own Save Sequence.

`test_e2e.py` drives the server over the real MCP stdio protocol (stdout
cleanliness, errors, dialogs, save, export, kill/recover).
`test_lifecycle.py` proves SynthEyes survives the server exiting or being
killed and that the next server reattaches to the same instance and scene.
`tests\make_footage.py` regenerates a tiny synthetic plate in `tests\data`.
`tests\blender_check_cones.py` (run in headless Blender) loads a `Blender
(Python)` export and checks every `cone_*` tip projects onto its SynthEyes 2D
track, given a JSON of tracker `u,v` per frame.

## Layout

| Path | Purpose |
|---|---|
| `server.py` | MCP tools (stdio) and the client-facing `INSTRUCTIONS` |
| `bridge.py` | Connection lifecycle, lock, stdout guard, undo, serialization, session file, SyPy3 `Send()`/`Sync()` fixes |
| `win32dlg.py` | Win32 view of SynthEyes' dialogs (stacked dialogs, TaskDialog "Confirm Save As") |
| `.claude/skills/syntheyes-vfx/SKILL.md` | Claude Code skill for VFX production use |
| `CLAUDE.md`, `AGENTS.md` | Contributor/agent guidance for working on this repo |
| `tests/` | `test_e2e.py`, `test_lifecycle.py`, footage generator, exploration scripts |
| `requirements.txt`, `requirements.lock.txt` | Pinned dependencies (`mcp<2`) |

Nothing depends on this folder's location.

## Licensing

SyPy exists to improve an artist's own workflow (SynthEyes Pro license). Use
this interactively, on the license holder's own machine, directed by that
person. Do not use it to process shots unattended in bulk, to share or remote a
license, or to build a service for third parties. SyPy itself only connects to
localhost. SyPy3 is part of SynthEyes and is **not** redistributed in this
repository; copy it from your own install.
