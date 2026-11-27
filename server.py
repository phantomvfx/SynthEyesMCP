"""SynthEyes MCP server.

Lets an MCP client (Claude) drive a local SynthEyes Pro instance through the
SyPy3 Python API. Launch:  <venv>\\Scripts\\python.exe server.py   (stdio)

Environment:
  SYNTHEYES_EXE          path to SynthEyes64.exe
  SYNTHEYES_LAUNCH_WAIT  seconds to wait for a fresh instance (default 60)
  SYNTHEYES_TIMEOUT      per-command socket timeout seconds (default 300)

Licensing: SyPy is for improving an artist's own workflow. This server only
ever talks to a SynthEyes on the same machine, driven interactively by the
person using it. Do not build unattended batch/farm or third-party services on
it (see the SynthEyes Product License Agreement).
"""
from __future__ import annotations

import ast
import contextlib
import io
import os
import sys
import time
import traceback
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

from bridge import Bridge, BridgeError, Config, bridge, to_json  # patches SyPy3
import SyPy3

INSTRUCTIONS = """\
Controls a local SynthEyes Pro (camera/object tracking) through SyPy3.

WORKFLOW
- Call `status` first. Any other tool launches SynthEyes automatically if needed.
- Prefer the typed tools; use `run_python` for anything else (variable `hlev` is
  the connected SyPy3 SyLevel; `undo(title)` is a context manager; state persists
  between calls).
- Scene changes must be inside an undo block (set_attr does this for you). UI
  changes (frame, room) must NOT be.
- run_action/popup tools never block on dialogs: after an action, call
  `popup_info` to see whether a dialog is waiting, then `popup_click`.
- Long operations (auto-track, solve, export) run asynchronously in SynthEyes:
  start with run_action, then poll `status` (see `status_text`, `popup`).

OBJECT KINDS for get_attr/set_attr: shot, camera, object, tracker, mesh, light,
extra, note, scene, globals. Trackers: pass `object` (camera/object name) since
tracker names repeat across objects.

KEY SIZZLE ATTRIBUTES (SizzleManual.pdf in the SynthEyes Documentation folder)
- tracker: nm, u / v (2D position on current frame, -1..1), isEnabled, isSolved,
  isFar, error (RMS 2D error), wx/wy/wz/wvec (solved world 3D pos), ox/oy/oz
  (position relative to host camera/object), isSeed, isZWT, obj, shot, isDone.
- camera/object ("OBJ"): nm, isCamera, isSolved, isFOVSolved, fov, fl, trans
  (solved transform; per-frame, read with get_attr_frames), x/y/z, rx/ry/rz,
  shot, cam, isSelected, color.  trans returns an XFM: rows + pos.
- shot: nm (file), length, start, height, width, aspect, cam, imageName.
- scene: exportType, exportFile (used by `export`).
Per-frame values: get_attr_frames(frame range). Animated attrs are keyed by frame.
Attribute names are case sensitive. CAUTION: a misspelled/unknown attribute does
NOT raise; it silently reads as null. A null can therefore mean "no such
attribute". Verify names against the list above (or the Sizzle manual) when a
value is unexpectedly null. Most numeric attributes come back as floats
(booleans are 0.0/1.0). Reads are cheap (~0.1 ms), so sampling many frames is fine.
Frames are 0-based; the shot's range is anim_range from status/scene_summary.
"""

mcp = FastMCP("syntheyes", instructions=INSTRUCTIONS)

KIND_TO_TYPE = {
    "shot": "SHOT", "camera": "OBJ", "object": "OBJ", "tracker": "TRK",
    "mesh": "MESH", "light": "LIGHT", "extra": "EXTRA", "note": "NOTE",
    "scene": "SCENE", "globals": "GLOBAL",
}
LIST_KINDS = ("shots", "cameras", "objects", "trackers", "meshes", "lights",
              "extras", "notes")

# Sensible default attribute sets for listings.
DEFAULT_ATTRS = {
    "shots": ["nm", "length", "width", "height", "aspect"],
    "cameras": ["nm", "isSolved", "isFOVSolved", "fov"],
    "objects": ["nm", "isCamera", "isSolved", "fov"],
    "trackers": ["nm", "isEnabled", "isSolved", "error"],
    "meshes": ["nm"],
    "lights": ["nm"],
    "extras": ["nm"],
    "notes": ["nm"],
}

MAX_SAMPLES = 2000


# ----------------------------------------------------------------- helpers

def _err(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"


def _safe_get(ob, attr: str) -> Any:
    try:
        return to_json(ob.Get(attr), 1)
    except BridgeError:
        raise
    except Exception as e:  # unknown attribute etc: report, keep listing
        if ob.core is None or not ob.core.OK():
            raise
        return {"_error": _err(e)}


def _resolve(h, kind: str, name: str = "", obj: str = ""):
    ty = KIND_TO_TYPE.get(kind.lower())
    if ty is None:
        raise BridgeError(f"unknown kind {kind!r}; use one of {sorted(KIND_TO_TYPE)}")
    if ty == "SCENE":
        return h.Scene()
    if ty == "GLOBAL":
        return h.Globals()
    if not name:
        raise BridgeError(f"`name` is required for kind {kind!r}")
    if ty == "TRK" and obj:
        host = h.FindObjByName(obj)
        if host is None:
            raise BridgeError(f"no camera/object named {obj!r}")
        found = h.FindTrackerOnObjectByName(host, name)
    else:
        found = h.FindByName(ty, name)
    if found is None:
        where = f" on {obj!r}" if obj else ""
        raise BridgeError(f"no {kind} named {name!r}{where}")
    return found


def _coerce(val: Any) -> Any:
    """JSON value -> something SyPy3 can send (floats inside vectors)."""
    if isinstance(val, list):
        return [_coerce(x) if isinstance(x, list) else float(x) for x in val]
    return val


def _popup(h) -> dict:
    try:
        w = h.Popup()
        if not w.IsValid():
            return {"open": False}
        children = []
        for c in w.BreadthFirst()[1:80]:
            children.append({"name": c.Name(), "class": c.Class(), "id": c.ID()})
        return {"open": True, "title": w.Name(), "class": w.Class(),
                "children": children}
    except BridgeError:
        raise
    except Exception as e:
        return {"open": False, "note": _err(e)}


def _status_text(h) -> Optional[str]:
    try:
        return h.Status().Name()
    except Exception:
        return None


# ------------------------------------------------------------------- tools

@mcp.tool()
def status() -> dict:
    """Connection and scene status. Never launches SynthEyes."""
    bridge.reattach()   # picks up a SynthEyes left running by an earlier session
    info: dict[str, Any] = {
        "exe": Config.exe,
        "exe_exists": os.path.isfile(Config.exe),
        "connected": bridge.connected(),
        "process_alive": bridge.process_alive(),
        "pid": bridge.pid or None,
        "port": bridge.port or None,
        "survives_server_exit": bridge.detached,
    }
    if not info["connected"]:
        return info

    def q(h):
        d = {
            "version": h.Version(),
            "scene_file": h.SNIFileName(),
            "unsaved_changes": bool(h.HasChanged()),
            "room": h.Room(),
            "frame": h.Frame(),
            "anim_range": [h.AnimStart(), h.AnimEnd()],
            "playing": bool(h.IsPlaying()),
            "status_text": _status_text(h),
            "popup": _popup(h),
        }
        return d

    info.update(bridge.call(q, auto_launch=False))
    return info


@mcp.tool()
def launch(scene_file: str = "") -> dict:
    """Start SynthEyes (or reattach to the one this server started).

    scene_file: optional .sni (or movie/image) to open on startup.
    """
    bridge.launch(scene_file)
    return status()


@mcp.tool()
def disconnect() -> dict:
    """Drop the connection only; SynthEyes keeps running with its scene."""
    bridge.disconnect()
    return {"connected": False, "process_alive": bridge.process_alive()}


@mcp.tool()
def close_syntheyes(discard_changes: bool = False) -> dict:
    """Quit SynthEyes. Refuses if the scene has unsaved changes unless
    discard_changes=True."""
    def q(h):
        if h.HasChanged() and not discard_changes:
            raise BridgeError(
                "scene has unsaved changes; save it first (File/Save action) "
                "or pass discard_changes=true"
            )
        h.ClearChanged()
        h.CloseSynthEyes()
        return True
    bridge.call(q, auto_launch=False)
    bridge.forget_session()
    return {"closed": True}


@mcp.tool()
def scene_summary() -> dict:
    """Overview: file, counts, shots, cameras/objects with solve state."""
    def q(h):
        shots = [{"name": s.Get("nm"), "length": s.Get("length"),
                  "size": [s.Get("width"), s.Get("height")]} for s in h.Shots()]
        objs = []
        for o in h.Objects():
            objs.append({"name": o.Get("nm"), "camera": bool(o.Get("isCamera")),
                         "solved": bool(o.Get("isSolved")),
                         "trackers": len(o.Trackers())})
        return {
            "scene_file": h.SNIFileName(),
            "unsaved_changes": bool(h.HasChanged()),
            "frame": h.Frame(), "anim_range": [h.AnimStart(), h.AnimEnd()],
            "room": h.Room(),
            "counts": {"shots": len(shots), "objects": len(objs),
                       "trackers": h.NumByType("TRK"),
                       "meshes": h.NumByType("MESH"),
                       "lights": h.NumByType("LIGHT")},
            "shots": shots, "objects": objs,
        }
    return bridge.call(q)


@mcp.tool()
def list_objects(kind: str, object: str = "", attrs: Optional[list[str]] = None,
                 limit: int = 100, offset: int = 0) -> dict:
    """List entities with a few attributes each.

    kind: shots | cameras | objects | trackers | meshes | lights | extras | notes
    object: for trackers, restrict to the named camera/object (recommended).
    attrs: attribute names to fetch (defaults per kind). Each costs one round
    trip per item, so keep `limit` modest.
    """
    k = kind.lower()
    if k not in LIST_KINDS:
        raise BridgeError(f"kind must be one of {LIST_KINDS}")
    names = attrs or DEFAULT_ATTRS[k]
    limit = max(1, min(limit, 500))

    def q(h):
        if k == "shots":
            items = h.Shots()
        elif k == "cameras":
            items = h.Cameras()
        elif k == "objects":
            items = h.Objects()
        elif k == "trackers":
            if object:
                host = h.FindObjByName(object)
                if host is None:
                    raise BridgeError(f"no camera/object named {object!r}")
                items = host.Trackers()
            else:
                items = h.Trackers()
        else:
            items = getattr(h, k.capitalize())()
        total = len(items)
        page = items[offset:offset + limit]
        rows = [{a: _safe_get(it, a) for a in names} for it in page]
        return {"kind": k, "total": total, "offset": offset,
                "returned": len(rows), "items": rows}
    return bridge.call(q)


@mcp.tool()
def get_attr(kind: str, attr: str, name: str = "", object: str = "",
             frame: Optional[int] = None) -> Any:
    """Read one attribute. frame=None uses the current frame.

    Examples: (camera, fov, name="Camera01", frame=10);
    (tracker, wvec, name="Tracker01", object="Camera01");
    (scene, exportType).
    """
    def q(h):
        ob = _resolve(h, kind, name, object)
        return to_json(ob.Get(attr) if frame is None else ob.GetF(frame, attr))
    return bridge.call(q)


@mcp.tool()
def get_attr_frames(kind: str, attr: str, name: str = "", object: str = "",
                    start: Optional[int] = None, end: Optional[int] = None,
                    step: int = 1) -> dict:
    """Sample an animated attribute over a frame range (e.g. camera `trans`,
    `fov`; tracker `u`/`v`, `wvec`). Capped at 2000 samples; raise `step` or
    narrow the range for more."""
    step = max(1, step)

    def q(h):
        ob = _resolve(h, kind, name, object)
        a0 = h.AnimStart() if start is None else start
        a1 = h.AnimEnd() if end is None else end
        frames = list(range(a0, a1 + 1, step))
        truncated = len(frames) > MAX_SAMPLES
        frames = frames[:MAX_SAMPLES]
        values = [to_json(ob.GetF(f, attr)) for f in frames]
        return {"attr": attr, "frames": frames, "values": values,
                "truncated": truncated}
    return bridge.call(q)


@mcp.tool()
def set_attr(kind: str, attr: str, value: Any, name: str = "",
             object: str = "", frame: Optional[int] = None,
             undo_title: str = "") -> dict:
    """Set one attribute inside an undo block (user can Ctrl+Z it).

    value: number, string, or a list of 2 (point), 3 (vector) or 4x3 (matrix).
    frame: set at a specific frame for animated attributes.
    """
    title = undo_title or f"MCP set {attr}"
    val = _coerce(value)

    def q(h):
        ob = _resolve(h, kind, name, object)
        with Bridge.undo(h, title):
            if frame is None:
                ob.Set(attr, val)
            else:
                ob.SetF(frame, attr, val)
        return {"ok": True, "now": to_json(ob.Get(attr) if frame is None
                                           else ob.GetF(frame, attr))}
    return bridge.call(q)


@mcp.tool()
def list_actions(filter: str = "", limit: int = 100) -> dict:
    """Search SynthEyes' ~600 named actions (buttons, menu items). Names look
    like "Summary/AUTO", "Any/Go!", "Solve/Clear". `filter` is a
    case-insensitive substring."""
    f = filter.lower()

    def q(h):
        hits = [n for n in h.Actions() if f in n.lower()]
        return {"total_matches": len(hits), "actions": hits[:max(1, limit)]}
    return bridge.call(q)


@mcp.tool()
def run_action(name: str, wait: bool = False) -> dict:
    """Perform a named action (see list_actions). By default returns right
    away (AndContinue) so dialogs cannot hang the call; check `popup` in the
    result. wait=True blocks until SynthEyes finishes, including any dialog,
    and can hang if a dialog needs a human."""
    def q(h):
        idno = h.ActionID(name)
        if idno <= 0:
            raise BridgeError(f"unknown action {name!r}; use list_actions")
        if idno < 30000:      # control-panel button
            w = h.Main().ByID(idno)
            w.ClickAndWait() if wait else w.ClickAndContinue()
        elif wait:
            h.PerformActionByIDAndWait(idno)
        else:
            h.PerformActionByIDAndContinue(idno)
        if not wait:
            time.sleep(0.5)   # let any dialog the action raises actually appear
        return {"action": name, "id": idno, "waited": wait, "popup": _popup(h),
                "status_text": _status_text(h)}
    return bridge.call(q)


@mcp.tool()
def popup_info() -> dict:
    """Describe the active modal dialog (title and child controls), if any."""
    return bridge.call(lambda h: _popup(h))


@mcp.tool()
def popup_click(control: str) -> dict:
    """Click a button in the active popup by its label ("Yes", "OK", "Cancel";
    case-insensitive, accelerator '&' ignored) or by numeric id from
    popup_info. Does not wait. Note progress dialogs (e.g. "Computing Blips")
    count as popups and their Stop button cancels the job: for those, wait."""
    def q(h):
        p = h.Popup()
        if not p.IsValid():
            raise BridgeError("no popup is open")
        norm = lambda s: s.replace("&", "").strip().lower()
        want = norm(control)
        target = None
        for c in p.BreadthFirst()[1:]:
            if (control.isdigit() and c.ID() == int(control)) or \
               (not control.isdigit() and c.Class() == "Button" and norm(c.Name()) == want):
                target = c
                break
        if target is None:
            names = [c.Name() for c in p.BreadthFirst()[1:] if c.Class() == "Button"]
            raise BridgeError(f"no button {control!r} in popup; buttons: {names}")
        label = target.Name()
        target.ClickAndContinue()
        return {"clicked": label, "popup": _popup(h)}
    return bridge.call(q)


@mcp.tool()
def open_scene(path: str) -> dict:
    """Open an existing .sni scene (full path). Unsaved changes in the current
    scene are NOT saved; check status().unsaved_changes first."""
    def q(h):
        ok = h.OpenSNI(path)
        return {"opened": bool(ok), "scene_file": h.SNIFileName()}
    return bridge.call(q)


@mcp.tool()
def save_scene(path: str = "", overwrite: bool = False) -> dict:
    """Save the scene as .sni without dialogs.

    path: full path to save to (becomes the scene's file name). Empty = save to
    the scene's current file name. An existing file other than the scene's own
    current file is only replaced when overwrite=True."""
    def q(h):
        cur = h.SNIFileName()
        target = path or cur
        if not target:
            raise BridgeError("scene has no file name yet; pass `path`")
        if not target.lower().endswith(".sni"):
            raise BridgeError("path must end in .sni")
        same = bool(cur) and os.path.normcase(os.path.abspath(target)) == \
            os.path.normcase(os.path.abspath(cur))
        if os.path.exists(target) and not same and not overwrite:
            raise BridgeError(f"{target} exists; pass overwrite=true to replace it")
        if not os.path.isdir(os.path.dirname(os.path.abspath(target))):
            raise BridgeError("destination folder does not exist")
        before = os.path.getmtime(target) if os.path.exists(target) else None
        if not same:
            h.SetSNIFileName(target)
        idno = h.ActionID("Save")
        h.PerformActionByIDAndContinue(idno)
        for _ in range(40):                      # up to ~10 s
            time.sleep(0.25)
            if os.path.exists(target) and not h.HasChanged() and \
                    os.path.getmtime(target) != before:
                return {"saved": True, "path": target,
                        "bytes": os.path.getsize(target)}
        return {"saved": False, "path": target, "popup": _popup(h),
                "note": "no completed write seen; a dialog may be waiting"}
    return bridge.call(q)


@mcp.tool()
def new_scene_and_shot(path: str, aspect: float = 0.0) -> dict:
    """Discard the current scene and start a new one with this shot (movie,
    .ifl, or first image of a sequence; full path). aspect=0 means automatic."""
    def q(h):
        shot = h.NewSceneAndShot(path, aspect)
        return {"shot": to_json(shot), "frames": [h.AnimStart(), h.AnimEnd()]}
    return bridge.call(q)


@mcp.tool()
def add_shot(path: str, aspect: float = 0.0) -> dict:
    """Add another shot to the current scene (full path)."""
    def q(h):
        return {"shot": to_json(h.AddShot(path, aspect))}
    return bridge.call(q)


@mcp.tool()
def export(export_type: str, export_file: str) -> dict:
    """Run an exporter and wait for the file to be written.

    export_type: the exporter's name exactly as in File > Export, which is the
    title on the first line of its script in the SynthEyes `scripts` folder
    (e.g. "Nuke (Current)", "Blender (Python)", "Alembic 1.5+", "Filmbox FBX",
    "Maya ASCII Updated", "Plain Camera Path"). export_file: full output path.
    Some exporters show an options dialog: if `written` is false, check
    `popup`, answer it with popup_click, then call export again."""
    def q(h):
        if not os.path.isdir(os.path.dirname(os.path.abspath(export_file))):
            raise BridgeError("destination folder does not exist")
        before = os.path.getmtime(export_file) if os.path.exists(export_file) else None
        h.ConfigureExport(export_type, export_file)
        h.ClickMainMenuAndContinue("Export Again")
        last = -1
        for _ in range(80):                       # up to ~20 s
            time.sleep(0.25)
            if os.path.exists(export_file) and os.path.getmtime(export_file) != before:
                size = os.path.getsize(export_file)
                if size == last and size > 0:      # stable across two polls
                    return {"written": True, "path": export_file, "bytes": size,
                            "export_type": export_type}
                last = size
            elif _popup(h).get("open"):
                break
        return {"written": False, "export_type": export_type,
                "popup": _popup(h),
                "note": "no completed file seen; a dialog may be waiting or the "
                        "export_type name may not match File > Export exactly"}
    return bridge.call(q)


@mcp.tool()
def set_ui(frame: Optional[int] = None, room: Optional[str] = None) -> dict:
    """Move the current frame and/or switch UI room (e.g. "Summary", "Solver",
    "Tracker"). UI changes are not undoable and are not in an undo block."""
    def q(h):
        if room is not None:
            h.SetRoom(room)
        if frame is not None:
            h.SetFrame(frame)
        return {"room": h.Room(), "frame": h.Frame()}
    return bridge.call(q)


_NS: dict[str, Any] = {}


@mcp.tool()
def run_python(code: str, undo_title: str = "") -> dict:
    """Run Python against the live SynthEyes. `hlev` (SyPy3 SyLevel), `SyPy3`,
    `undo(title)` and `to_json` are in scope; variables persist between calls.
    If undo_title is given the whole snippet runs in one undo block. The value
    of a final expression is returned as `result`; print() output as `stdout`.
    Errors come back as `error` with a traceback rather than failing the call.
    """
    def q(h):
        _NS.update(hlev=h, SyPy3=SyPy3, to_json=to_json,
                   undo=lambda title: Bridge.undo(h, title),
                   __name__="syntheyes_mcp")
        out = io.StringIO()
        res: dict[str, Any] = {}
        try:
            tree = ast.parse(code, mode="exec")
            last = None
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                last = ast.Expression(tree.body.pop().value)
            body = compile(tree, "<run_python>", "exec")
            ctx = Bridge.undo(h, undo_title) if undo_title else contextlib.nullcontext()
            with contextlib.redirect_stdout(out), ctx:
                exec(body, _NS)
                if last is not None:
                    res["result"] = to_json(eval(compile(last, "<run_python>", "eval"), _NS))
        except (BridgeError, OSError):
            raise
        except BaseException as e:
            if h.core is None or not h.core.OK():
                raise
            res["error"] = _err(e)
            res["traceback"] = traceback.format_exc(limit=6)
        res["stdout"] = out.getvalue()
        if Bridge.close_stray_undo(h):
            res["warning"] = "code left an undo block open; it was cancelled"
        return res
    return bridge.call(q)


def main() -> None:
    try:
        mcp.run()  # stdio
    finally:
        # Never quit SynthEyes on the way out: the artist may have unsaved work.
        bridge.disconnect()


if __name__ == "__main__":
    main()
