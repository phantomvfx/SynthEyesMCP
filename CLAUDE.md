# CLAUDE.md

Guidance for Claude Code when working **on this repository** (the SynthEyes MCP
server). For *using* the MCP in VFX work, see
`.claude/skills/syntheyes-vfx/SKILL.md`. Overview and install: `README.md`.

Repo: https://github.com/phantomvfx/SynthEyesMCP

## What this is

A stdio MCP server (`server.py`) that drives one local SynthEyes Pro instance
through SyPy3 (SynthEyes's own Python API). `bridge.py` owns the connection.
Windows only (WMI launch, `ctypes.windll`, `tasklist`). Python 3.11, `mcp>=1.12,<2`.

## Commands

```powershell
# run the server by hand (it speaks MCP on stdio; normally Claude starts it)
.\.venv\Scripts\python.exe server.py

# tests — SynthEyes must NOT be running; they launch/close/kill real instances
.\.venv\Scripts\python.exe tests\test_e2e.py          # 80+ checks over real MCP stdio
.\.venv\Scripts\python.exe tests\test_lifecycle.py    # survives server exit/kill, reattach
$env:SYN_TEST_PLATE = "C:\path\to\copy\of\shot.0001.jpg"   # optional: real auto-track/solve/export
$env:SYN_TEST_LENS_SNI = "C:\path\to\solved_distorted.sni"  # optional: Lens Workflow + delivery
```

Run **both** suites after any change to `bridge.py` or lifecycle code. The tests
assert no SynthEyes is running first and then `taskkill` SynthEyes64.exe, so
never run them while an artist has a scene open. Use a *copy* of footage:
opening an image sequence makes SynthEyes write an `.ifl` beside the images.

## Layout

- `server.py` — tool definitions + the `INSTRUCTIONS` string sent to clients
  (key Sizzle attribute names live there; keep it accurate).
- `bridge.py` — `Bridge` (lock, launch, reattach, undo helper), `to_json`,
  SyPy3 `Send()` fix, session file.
- `.venv/` — not committed; SyPy3 is **copied** from the SynthEyes install into
  its `site-packages` (see README for the re-copy command).
- `tests/` — `test_e2e.py`, `test_lifecycle.py`, `make_footage.py`, plus
  `explore_*.py` / `probe.py` (throwaway research scripts, not part of CI).

## Invariants — do not break these

1. **stdout is the JSON-RPC channel.** Never `print()` to stdout in server or
   bridge code. SyPy output is redirected to stderr in `Bridge.call`; user code
   in `run_python` is captured into the result.
2. **One lock, one socket.** Every SyPy call goes through `bridge.call(fn)`. The
   listener protocol is a stateful stack; interleaved commands desync it.
3. **Scene changes need an undo block** (`Bridge.undo(h, title)`); UI changes
   (frame, room, window clicks) must not be inside one. `run_python` cancels any
   block the code leaves open.
4. **Never block on dialogs.** Use the `...AndContinue` variants, then
   `popup_info` / `popup_click`. `...AndWait` can hang forever on a modal dialog.
5. **SynthEyes must outlive the server.** It is launched via WMI
   (`Win32_Process.Create`) because MCP clients put servers in a kill-on-close
   job object without breakaway; ordinary and "detached" children die with it.
   The server only ever closes its socket on exit, never quits SynthEyes.
   Session (pid/port/PIN) is kept in `%LOCALAPPDATA%\SynthEyesMCP\session.json`
   so the next server reattaches instead of launching a second copy.
6. **Destructive tools refuse by default**: `close_syntheyes` (unsaved changes),
   `save_scene` (overwrite of a different file). Keep that behaviour.
7. **Never use `os.kill(pid, 0)` on Windows** — it terminates the process. Use
   `_pid_alive` (OpenProcess).

## SyPy3 gotchas (verified live, SynthEyes 2026.2 build 4636)

- Unknown attribute names read as `null`; they do not raise.
- Frames are 0-based. Most numerics return as floats (booleans are 0.0/1.0).
- `SyPyCore.Send()` mishandles partial writes, and `SyPyCore.Sync()` decodes
  per 4 KB chunk (split UTF-8 char -> exception mid-reply -> stream desync);
  both patched in `bridge.py`, covered offline by `tests/test_sync.py`.
- SynthEyes deletes an existing export target if the export is cancelled after
  its file dialog; `_export_with_options` backs it up and restores it.
- Use the SyPy methods `obj.Trackers()`, `hlev.Meshes()`, `hlev.Cameras()`.
  `cam.Call("Trackers")` (Sizzle call by that name) hangs SynthEyes or crashes
  it.
- Meshes: `hlev.CreateNew("MESH")`, then `Call("SetVtx", i, [x,y,z])` and
  `Call("SetFace", i, [a,b,c])`, both 1-based (write n+1 to append), then
  `Call("UpdateVtxs")`. Position with `Set("trans", SyTrans([x,y,z]))`.
  `.typeno` + `Regenerate()` builds primitives, but `.kind` stays "Custom".
- After SynthEyes dies, `bridge.lost` is set and `call()` refuses to
  auto-launch until the `launch` tool clears it. Before this, the next call
  started an empty SynthEyes and exports "succeeded" on nothing.
- `hlev.Undo()` does NOT revert `isExported` changes (tracker/mesh export
  flags); set them back explicitly (`export_layout_alembic` does).
- Exporter dialogs change with the scene: without a lens workflow the
  "Remove Lens Workflow:" dropdown is replaced by the text "Camera has no lens
  distortion". Pass such labels in `_export_with_options(optional=...)`.
- Lens Workflow applied = shot `width`/`height` != `rawWidth`/`rawHeight` (or
  `backPlateWidth` != `rawBackPlateWidth`); `lensHasDistortion` goes to 0.
  Running it twice compounds; `apply_lens_workflow` refuses.
- Exporting from a never-saved scene can raise "use auto-save?" (Blender
  (Python) did): `deliver_track` saves the `.sni` before exporting.
- Nuke (headless, `nuke_comp.py`): set the OCIO config BEFORE `nodePaste`,
  or `ACES2065-1` is only "appended" to the Read menu. `nodePaste` ignores the
  pasted Root (format/frames/fps): set them from the manifest. Nuke 17 and
  16.1 ship different built-in config names (`ocio-v2.4` vs `-v2.3`); a
  `ocio://` custom path did not load in `-t`. LensDistortion2 renders with a
  plain Nuke license.
- Start Nuke with `bridge.spawn_outside_job`, never `subprocess` from the
  server: MCP clients give servers a trimmed environment and a Nuke started
  from it fails its RLM license check ("Communications error"). In-process
  tests from a normal shell don't show this; test through MCP stdio.
- Alembic time is in seconds: a Blender scene must run at the shot's rate
  (23.976 = fps 24 / fps_base 1.001) or the camera drifts by mid-shot.
- `Popup()` also reports progress dialogs ("Computing Blips", has a Stop
  button): poll, don't click Stop.
- Button names in dialogs include `&` accelerators; `popup_click` normalizes.
- SynthEyes' own dialogs use custom window classes, not Win32 ones: `Butt`
  (button), `Chekr` (checkbox), `Spinner` (name = its current value!), `REdit`
  (edit, wraps an inner `Edit`), `Boxer` (dropdown), `Textr` (label). Many have
  no name or share one: address them by id (`popup_info` lists ids).
  `set_dialog_value` handles each class; plain Win32 `Edit` in file dialogs is
  set with `SetName`.
- `SyObj` methods that look like attributes need `obj.Call("Name", args...)`
  (`c.Call("LensParam", 1)`): plain `c.LensParam` is an attribute read -> null.
- `Summary/...` actions are panel buttons that only exist in the Summary room;
  clicked elsewhere they silently do nothing. `run_action` and
  `save_image_sequence` switch rooms for you (and say so).
- Script dialogs and Windows file dialogs appear/close ~0.2-1 s after the click:
  `popup_click` waits for the expected change; don't read the popup right after
  a raw click.
- Advanced lens models (`lensType` 6 = "Std. Radial 4th-order" default) keep
  parameters behind `LensParam(i)`/`lensmodeN`; the classic `distortion`/`cubic`
  attributes stay 0.
- Exporter names (`export_type`) are the titles in the first line of each
  script under `<SynthEyes>\scripts`, e.g. `Nuke (Current)`, `Blender (Python)`,
  `Alembic 1.5+`, `Filmbox FBX`, `Maya ASCII Updated`, `Plain Camera Path`.
- Only SyPy3's Python API is used. The listener wire protocol is undocumented
  and not reimplemented (licensing).

## Conventions

- Tools return plain JSON-able data (`to_json`); errors are `BridgeError` with
  an actionable message (the client sees it as a tool error).
- New tool? Add it to `server.py`, mention it in the README tool list, add a
  check to `tests/test_e2e.py`, and update `INSTRUCTIONS` if it adds vocabulary.
- Paths: nothing may assume this folder's location. SynthEyes location comes
  from `SYNTHEYES_EXE` (default `L:\Apps\BorisFX\SynthEyes 2026\SynthEyes64.exe`).
- Dependencies are pinned in `requirements.txt` / `requirements.lock.txt`.
  `mcp` 2.x renamed the server API (`FastMCP` → `MCPServer`); stay on 1.x until
  deliberately migrating.

## Licensing / scope

SyPy exists to improve an artist's own workflow (SynthEyes Pro). This project
is for interactive use on the license holder's own machine. Do not add
unattended bulk processing, license sharing/remoting, or any service that
processes third parties' shots. SyPy only connects to localhost; keep it so.
