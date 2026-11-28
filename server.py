"""SynthEyes MCP server.

Lets an MCP client (Claude) drive a local SynthEyes Pro instance through the
SyPy3 Python API. Launch:  <venv>\\Scripts\\python.exe server.py   (stdio)

Environment:
  SYNTHEYES_EXE          path to SynthEyes64.exe
  SYNTHEYES_LAUNCH_WAIT  seconds to wait for a fresh instance (default 60)
  SYNTHEYES_TIMEOUT      per-command socket timeout seconds (default 300)
  NUKE_EXE               Nuke executable for build_nuke_comp (headless, -t)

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
from typing import Any, Optional, Union

from mcp.server.fastmcp import FastMCP

from bridge import (Bridge, BridgeError, Config, _pid_alive, bridge,  # patches SyPy3
                    spawn_outside_job, to_json)
import SyPy3
import win32dlg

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
  isFar, errorHpix (solve error in hpix: the user-visible unit; use this),
  error (same error in normalized U units, NOT pixels), wx/wy/wz/wvec (solved world 3D pos), ox/oy/oz
  (position relative to host camera/object), isSeed, isZWT, obj, shot, isDone.
- camera/object ("OBJ"): nm, isCamera, isSolved, isFOVSolved, rmserr (overall
  solve error, hpix), lensMode (0=known: fov is held, 1=fixed: solver solves
  one FOV [default], 2=zoom, 3=estimate from seed), fov, fl, mode (solve mode,
  settable), trans
  (solved transform; per-frame, read with get_attr_frames), x/y/z, rx/ry/rz,
  shot, cam, isSelected, color.  trans returns an XFM: rows + pos.
- shot: nm (file), length, start, height, width, aspect, cam, imageName.
- scene: exportType, exportFile (used by `export`).
Per-frame values: get_attr_frames(frame range). Animated attrs are keyed by frame.
Attribute names are case sensitive. CAUTION: a misspelled/unknown attribute does
NOT raise; it silently reads as null. A null can therefore mean "no such
attribute". Verify names against the list above (or the Sizzle manual) when a
value is unexpectedly null. Most numeric attributes come back as floats
(booleans are 0.0/1.0). Reads are cheap (~0.3 ms, ~3000/s), so sampling many frames is fine.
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


def _dialogs() -> list:
    try:
        return win32dlg.dialogs(bridge.pid)
    except Exception:
        return []


def _crash_dialog() -> Optional[str]:
    """Title of a SynthEyes crash warning ("SynthEyes Imminent Crash"), if shown."""
    for d in _dialogs():
        if "crash" in d["title"].lower():
            return d["title"]
    return None


def _refuse_if_crashing() -> None:
    """Scene-changing tools call this first. After a crash warning the scene in
    memory may be corrupt: saving it would overwrite good work with bad, and
    exports from it cannot be trusted."""
    t = _crash_dialog()
    if t:
        raise BridgeError(
            f"SynthEyes is showing {t!r}: the scene in memory may be corrupt. "
            "Refusing to save, export or change the scene. Tell the artist; let "
            "them read the dialog and decide (usually: note what was being done, "
            "close SynthEyes without saving, reopen the last good .sni).")


def _popup(h) -> dict:
    try:
        w = h.Popup()
        if not w.IsValid():
            res: dict = {"open": False}
        else:
            children = []
            for c in w.BreadthFirst()[1:200]:
                children.append({"name": c.Name(), "class": c.Class(), "id": c.ID(),
                                 "enabled": bool(c.IsEnabled())})
            res = {"open": True, "title": w.Name(), "class": w.Class(),
                   "enabled": bool(w.IsEnabled()), "children": children}
    except BridgeError:
        raise
    except Exception as e:
        return {"open": False, "note": _err(e)}
    # SyPy reports one dialog; SynthEyes can stack two (the one SyPy returns
    # may be disabled underneath a question). Report all of them when it matters.
    dl = _dialogs()
    if len(dl) > 1 or (dl and not res["open"]) or (res["open"] and not res["enabled"]):
        res["dialogs"] = [{"title": d["title"], "enabled": d["enabled"]} for d in dl]
        active = [d for d in dl if d["enabled"] and d["title"] != res.get("title")]
        if active and res["open"] and not res["enabled"]:
            res["blocked_by"] = active[0]["title"]
            res["hint"] = ("another dialog is on top waiting for an answer; "
                           "answer it with popup_click(control, "
                           f"dialog={active[0]['title']!r})")
        elif active and not res["open"]:
            res["note"] = ("a dialog is opening/closing and SyPy does not see it "
                           "yet; poll popup_info again in a moment")
    return res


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
    if bridge.lost and not info["connected"]:
        info["lost"] = bridge.lost
        info["hint"] = ("unsaved work in that instance is gone; call launch, then "
                        "open_scene the last saved .sni")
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
        crash = _crash_dialog()
        if crash:
            d["crash_warning"] = crash
            d["hint"] = ("scene may be corrupt; save/export tools refuse until "
                         "the artist has dealt with it")
        return d

    info.update(bridge.call(q, auto_launch=False))
    return info


@mcp.tool()
def launch(scene_file: str = "") -> dict:
    """Start SynthEyes (or reattach to the one this server started).

    scene_file: optional .sni (or movie/image) to open on startup.
    After SynthEyes crashed or was killed, other tools refuse until this is
    called (so nothing runs on a fresh empty scene by accident)."""
    was_lost = bridge.lost
    bridge.acknowledge_loss()
    bridge.launch(scene_file)
    st = status()
    if was_lost:
        st["previous_instance"] = was_lost
    return st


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
def prune_trackers(max_error_hpix: float, object: str = "",
                   include_unsolved: bool = True, dry_run: bool = True,
                   max_fraction: float = 0.25, undo_title: str = "") -> dict:
    """Delete trackers whose solved error is too high (then re-solve yourself).

    Targets trackers with `errorHpix` > max_error_hpix (hpix, the unit shown in
    SynthEyes) and, if include_unsolved, trackers that did not solve. object:
    camera/object name (default: first camera). dry_run=True (the default) only
    reports what WOULD go: counts, the worst 20 and their errors. Review that,
    then call again with dry_run=False. The delete is one undo block. It refuses
    (deleting nothing) if it would remove more than max_fraction of the
    object's trackers; raise max_fraction only with the artist's agreement.
    After deleting, run_action("Any/Go!") to re-solve and re-check `rmserr`:
    deleting trackers does not update the solve by itself.
    """
    if not 0 < max_fraction <= 1:
        raise BridgeError("max_fraction must be in (0, 1]")
    title = undo_title or f"MCP prune trackers > {max_error_hpix:g} hpix"

    def q(h):
        if object:
            host = h.FindObjByName(object)
            if host is None:
                raise BridgeError(f"no camera/object named {object!r}")
        else:
            cams = h.Cameras()
            if not cams:
                raise BridgeError("no camera in the scene")
            host = cams[0]
        trs = host.Trackers()
        total = len(trs)
        high, unsolved = [], []
        for t in trs:
            if t.Get("isSolved") == 1.0:
                err = t.Get("errorHpix")
                if isinstance(err, (int, float)) and err > max_error_hpix:
                    high.append((err, t))
            elif include_unsolved:
                unsolved.append(t)
        high.sort(key=lambda p: -p[0])
        n = len(high) + len(unsolved)
        res = {
            "object": host.Get("nm"), "trackers_total": total,
            "over_threshold": len(high), "unsolved": len(unsolved),
            "would_delete" if dry_run else "targeted": n,
            "fraction": round(n / total, 3) if total else 0.0,
            "worst": [{"nm": t.Get("nm"), "errorHpix": round(e, 3)}
                      for e, t in high[:20]],
        }
        if n == 0:
            return {**res, "deleted": 0}
        if n > max_fraction * total:
            return {**res, "deleted": 0, "refused":
                    f"would remove {n}/{total} trackers (> max_fraction "
                    f"{max_fraction}); raise the threshold, or pass a higher "
                    "max_fraction with the artist's agreement"}
        if dry_run:
            return {**res, "deleted": 0, "dry_run": True}
        with Bridge.undo(h, title):
            for _, t in high:
                h.Delete(t)
            for t in unsolved:
                h.Delete(t)
        return {**res, "deleted": n, "trackers_left": len(host.Trackers()),
                "next": "re-solve (Any/Go!) and re-check rmserr"}
    return bridge.call(q)


CONE_PREFIX = "cone_"


def _cone_geometry(height: float, radius: float, segs: int, up: int, tip_down: bool):
    """Vertices (mesh-local, tip at the origin) and 1-based triangles of a
    closed cone whose axis is coordinate `up` (2 = Z-up, 1 = Y-up)."""
    import math
    a1, a2 = [i for i in range(3) if i != up]
    hh = height if tip_down else -height          # base above (tip down) or below

    def v(u, w, hgt):
        p = [0.0, 0.0, 0.0]
        p[a1], p[a2], p[up] = u, w, hgt
        return p
    verts = [v(0, 0, 0), v(0, 0, hh)]               # 1 tip, 2 base centre
    for i in range(segs):
        ang = 2 * math.pi * i / segs
        verts.append(v(radius * math.cos(ang), radius * math.sin(ang), hh))
    faces = []
    for i in range(segs):
        a, b = 3 + i, 3 + (i + 1) % segs
        faces.append([1, b, a] if tip_down else [1, a, b])     # side
        faces.append([2, a, b] if tip_down else [2, b, a])     # base cap
    return verts, faces


def _pick_spread(cands: list[dict], count: int) -> list[dict]:
    """Choose `count` layout points: reliable AND spread out.

    cands: dicts with nm, pos (xyz), err (errorHpix), life (0..1 fraction of
    the shot tracked), dist (to the nearest camera position). Steps:
    1. reliable pool: tracked >= 25% of the shot, error in the better half,
       not a far outlier (> 3x median camera distance: sky/far background
       does not help layout). Relaxed step by step if the pool is too small.
    2. quality q in 0..1 from error rank and lifetime.
    3. farthest-point sampling: start at the best q, then repeatedly take the
       point maximising (distance to the nearest chosen point) x (0.5 + 0.5 q).
    """
    import statistics
    if count <= 0 or len(cands) <= count:
        return sorted(cands, key=lambda c: c["err"])
    med_d = statistics.median(c["dist"] for c in cands)
    med_e = statistics.median(c["err"] for c in cands)
    pools = [
        [c for c in cands if c["life"] >= 0.25 and c["err"] <= med_e and c["dist"] <= 3 * med_d],
        [c for c in cands if c["life"] >= 0.25 and c["dist"] <= 3 * med_d],
        [c for c in cands if c["dist"] <= 3 * med_d],
        cands,
    ]
    pool = next(p for p in pools if len(p) >= count)
    by_err = sorted(pool, key=lambda c: c["err"])
    n = max(1, len(by_err) - 1)
    for i, c in enumerate(by_err):
        c["q"] = 0.5 * (1 - i / n) + 0.5 * min(1.0, c["life"])
    first = max(pool, key=lambda c: c["q"])
    chosen = [first]
    rest = [c for c in pool if c is not first]

    def d2(a, b):
        return sum((a["pos"][i] - b["pos"][i]) ** 2 for i in range(3)) ** 0.5
    while len(chosen) < count and rest:
        best = max(rest, key=lambda c: min(d2(c, s) for s in chosen) * (0.5 + 0.5 * c["q"]))
        chosen.append(best)
        rest.remove(best)
    return chosen


def _add_cones(h, count, trackers, object, max_error_hpix, size, tip_down,
               segments, replace, max_count, title) -> dict:
    import statistics
    from SyPy3 import sytrans
    if object:
        host = h.FindObjByName(object)
        if host is None:
            raise BridgeError(f"no camera/object named {object!r}")
    else:
        cams = h.Cameras()
        if not cams:
            raise BridgeError("no camera in the scene")
        host = cams[0]
    is_cam = (not object) or any(c.Get("nm") == host.Get("nm") for c in h.Cameras())
    if not is_cam:
        raise BridgeError("cones on moving-object trackers are not supported yet "
                          "(only camera trackers, which are in world space)")
    trs = host.Trackers()
    by_name = {t.Get("nm"): t for t in trs}
    if trackers:
        missing = [n for n in trackers if n not in by_name]
        if missing:
            raise BridgeError(f"no tracker(s) {missing[:10]} on {host.Get('nm')!r}")
        pick = [by_name[n] for n in trackers]
    else:
        pick = trs
    chosen, skipped = [], {"unsolved": 0, "over_error": 0}
    for t in pick:
        if t.Get("isSolved") != 1.0:
            skipped["unsolved"] += 1
            continue
        if max_error_hpix > 0:
            e = t.Get("errorHpix")
            if isinstance(e, (int, float)) and e > max_error_hpix:
                skipped["over_error"] += 1
                continue
        chosen.append((t, t.Get("nm"), t.Get("wvec")))  # camera trackers: world
    if not chosen:
        raise BridgeError(f"no solved trackers to mark (skipped: {skipped})")
    a, b = int(h.AnimStart()), int(h.AnimEnd())
    frames = sorted({a, b, (a + b) // 2, a + (b - a) // 4, a + 3 * (b - a) // 4})
    cps = [host.GetF(f, "trans").Pos() for f in frames]

    def cam_dist(p):
        return min(sum((p[i] - c[i]) ** 2 for i in range(3)) ** 0.5 for c in cps)
    picked_info = None
    n_solved = len(chosen)
    if count and not trackers and len(chosen) > count:
        samples = sorted({a + round(i * (b - a) / 15) for i in range(16)})
        cands = []
        for t, nm, pos in chosen:
            life = sum(1 for f in samples if t.GetF(f, "valid")) / len(samples)
            e = t.Get("errorHpix")
            cands.append({"nm": nm, "pos": pos, "life": life, "dist": cam_dist(pos),
                          "err": e if isinstance(e, (int, float)) else 1e9})
        sel = _pick_spread(cands, count)
        keep = {c["nm"] for c in sel}
        chosen = [c for c in chosen if c[1] in keep]
        picked_info = [{"nm": c["nm"], "errorHpix": round(c["err"], 3),
                        "tracked": f"{round(100 * c['life'])}%",
                        "cam_dist": round(c["dist"], 2)} for c in sel]
    if len(chosen) > max_count:
        raise BridgeError(f"{len(chosen)} trackers > max_count {max_count}; pass "
                          "`trackers` or max_error_hpix, or raise max_count")
    axis_mode = int(h.Scene().Get("axisMode") or 0)
    up = 2 if axis_mode == 0 else 1
    height = float(size)
    if height <= 0:
        height = 0.025 * statistics.median(cam_dist(p) for _, _, p in chosen)
        if not height > 0:
            height = 1.0
    radius = 0.35 * height
    verts, faces = _cone_geometry(height, radius, segments, up, tip_down)
    removed: list[str] = []
    made = []
    with Bridge.undo(h, title):
        if replace:
            for m in list(h.Meshes()):
                nm_ = str(m.Get("nm"))
                if nm_.startswith(CONE_PREFIX):
                    h.Delete(m)
                    removed.append(nm_)
        for _, nm, pos in chosen:
            m = h.CreateNew("MESH")
            m.Set("nm", CONE_PREFIX + nm)
            for i, p in enumerate(verts, 1):
                m.Call("SetVtx", i, p)
            for i, f in enumerate(faces, 1):
                m.Call("SetFace", i, f)
            m.Call("UpdateVtxs")
            m.Set("trans", sytrans.SyTrans([float(pos[0]), float(pos[1]), float(pos[2])]))
            made.append(CONE_PREFIX + nm)
    res = {"object": host.Get("nm"), "added": len(made), "removed_old": len(removed),
           "removed_names": removed[:50],
           "skipped": skipped, "height": round(height, 4), "radius": round(radius, 4),
           "up_axis": "Z" if up == 2 else "Y", "tip_down": tip_down,
           "names": made[:50], "next": "deliver_track (or save_scene + export_layout_alembic)"}
    if picked_info is not None:
        res["picked"] = picked_info
        med = statistics.median(p["errorHpix"] for p in picked_info)
        if med > 1.0:
            res["warning"] = (f"the best-spread points still have a median error of {med:.2f} "
                              "hpix: the solve is not layout quality (aim for < ~1). Fix "
                              "the solve before handing off, or tell the artist.")
        res["selection"] = (f"auto: {len(made)} of {n_solved} solved trackers, "
                            "well solved and spread across the scene")
    return res


@mcp.tool()
def add_layout_cones(count: int = 12, trackers: Optional[list[str]] = None,
                     object: str = "", max_error_hpix: float = 0.0,
                     size: float = 0.0, tip_down: bool = True, segments: int = 12,
                     replace: bool = True, max_count: int = 500,
                     undo_title: str = "") -> dict:
    """Put small cone meshes on solved trackers as layout markers; they go out
    with the camera in Alembic (also Blender (Python), FBX).

    By default it CHOOSES `count` (12) trackers on its own, no input needed:
    well-solved ones (low errorHpix, tracked for a good part of the shot, no
    far/sky outliers) spread out across the set (farthest-point sampling), so
    the dozen cones cover the scene instead of clustering. `picked` in the
    result says why each was chosen. count=0 = every solved tracker.
    trackers: exact names instead of the automatic choice.
    max_error_hpix > 0: hard error limit before choosing.

    One mesh per tracker, "cone_<tracker>", pivot = the solved 3D point.
    tip_down=True: the tip touches the point and the cone opens upward along
    the scene's up axis (Z-up / Y-up), so ground contacts read clearly.
    size: cone height in scene units; 0 = automatic (2.5% of the median
    camera-to-point distance; radius = 0.35 x height). replace=True first
    deletes meshes named cone_* (listed in removed_names). One undo block.
    Run it on the FINAL scene (after any lens workflow), then save and export.
    Camera trackers only (moving-object trackers are refused for now)."""
    if count < 0:
        raise BridgeError("count must be >= 0 (0 = all solved trackers)")
    if not 3 <= segments <= 64:
        raise BridgeError("segments must be 3..64")
    title = undo_title or "MCP add layout cones"

    return bridge.call(lambda h: _add_cones(
        h, count, trackers, object, max_error_hpix, size, tip_down,
        segments, replace, max_count, title))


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


def _ensure_room_for(h, action: str) -> Optional[str]:
    """Panel-button actions named "Summary/..." only exist while the Summary room
    is showing (clicking them elsewhere silently does nothing). Switch to it and
    return the room to restore, or None if nothing changed."""
    if action.startswith("Summary/"):
        prev = h.Room()
        if prev != "Summary":
            h.SetRoom("Summary")
            return prev
    return None


@mcp.tool()
def run_action(name: str, wait: bool = False) -> dict:
    """Perform a named action (see list_actions). By default returns right
    away (AndContinue) so dialogs cannot hang the call; check `popup` in the
    result. wait=True blocks until SynthEyes finishes, including any dialog,
    and can hang if a dialog needs a human."""
    _refuse_if_crashing()

    def q(h):
        idno = h.ActionID(name)
        if idno <= 0:
            raise BridgeError(f"unknown action {name!r}; use list_actions")
        switched = _ensure_room_for(h, name)
        if idno < 30000:      # control-panel button
            w = h.Main().ByID(idno)
            w.ClickAndWait() if wait else w.ClickAndContinue()
        elif wait:
            h.PerformActionByIDAndWait(idno)
        else:
            h.PerformActionByIDAndContinue(idno)
        if not wait:
            time.sleep(0.5)   # let any dialog the action raises actually appear
        res = {"action": name, "id": idno, "waited": wait, "popup": _popup(h),
               "status_text": _status_text(h)}
        if switched:
            res["switched_room"] = {"from": switched, "to": "Summary"}
        return res
    return bridge.call(q)


@mcp.tool()
def popup_info() -> dict:
    """Describe the active modal dialog (title and child controls), if any."""
    return bridge.call(lambda h: _popup(h))


BUTTON_CLASSES = ("Button", "Butt")            # Win32 buttons / SynthEyes' own
STATIC_CLASSES = ("Textr", "Groupr", "Static")  # labels, never the target
SETTABLE_CLASSES = ("REdit", "Edit", "Spinner", "Chekr", "Boxer", "ComboBox",
                    "ListBox")
# Clicking these normally ends (or advances) the dialog: give it time to react.
_CLOSING_LABELS = {"ok", "cancel", "close", "yes", "no", "start", "done",
                   "save", "open", "stop"}


def _norm(s: Any) -> str:
    return str(s).replace("&", "").strip().lower()


def _is_id(control: Any) -> bool:
    return isinstance(control, int) or str(control).strip().lstrip("-").isdigit()


def _find_controls(p, control: Any, classes: Optional[tuple] = None) -> list:
    """Controls of popup `p` matching `control`: a numeric id, a control's own
    label, or (if none) the first non-label control after a matching text label."""
    ctrls = p.BreadthFirst()[1:]
    if _is_id(control):
        cid = int(control)
        hits = [c for c in ctrls if c.ID() == cid]
        if classes:
            hits = [c for c in hits if c.Class() in classes] or hits
        return hits
    want = _norm(control)
    hits = [c for c in ctrls if c.Class() not in STATIC_CLASSES
            and _norm(c.Name()) == want and (not classes or c.Class() in classes)]
    if not hits:
        for i, c in enumerate(ctrls):
            if c.Class() == "Textr" and _norm(c.Name()) == want:
                for d in ctrls[i + 1:]:
                    if d.Class() not in STATIC_CLASSES:
                        if not classes or d.Class() in classes:
                            hits.append(d)
                        break
    if any(c.Class() == "REdit" for c in hits):      # REdit wraps an inner Edit
        hits = [c for c in hits if c.Class() != "Edit"]
    return hits


def _read_control(c) -> Any:
    cls = c.Class()
    if cls == "Chekr":
        return bool(c.IsChecked())
    if cls == "Spinner":
        try:
            return float(c.Name())
        except ValueError:
            return c.Name()
    if cls in ("Boxer", "ComboBox", "ListBox"):
        try:
            return c.Option()
        except Exception:
            return c.Name()
    return c.Name()


def _describe(c) -> dict:
    return {"class": c.Class(), "name": c.Name(), "id": c.ID(),
            "enabled": bool(c.IsEnabled())}


def _settle(h, before_title: Optional[str], expect: str = "none") -> dict:
    """Popup state after a click. SynthEyes script dialogs and Windows file
    dialogs react a beat late, so wait for the expected change: "closes" (OK,
    Cancel...: dialog gone or replaced), "opens" ("..." style: a different dialog
    appears, up to 4 s) or "none" (brief settle only)."""
    deadline = time.time() + {"closes": 2.0, "opens": 4.0}.get(expect, 0.25)
    time.sleep(0.15)
    while True:
        pop = _popup(h)
        if expect == "closes":
            done = (not pop.get("open")) or pop.get("title") != before_title
        elif expect == "opens":
            done = pop.get("open") and pop.get("title") != before_title
        else:
            done = False
        if done or time.time() >= deadline:
            return pop
        time.sleep(0.15)


@mcp.tool()
def popup_click(control: Union[str, int], dialog: str = "") -> dict:
    """Click a button in the active popup by its label ("Yes", "OK", "Cancel",
    "..."; case-insensitive, accelerator '&' ignored) or by numeric id from
    popup_info (use the id for buttons with no label). Works on both Windows
    buttons and SynthEyes' own ("Butt") ones. For OK/Cancel/Close/Start-type
    buttons it waits up to 2 s for the dialog to react, so the returned
    `popup` is current. Note progress dialogs (e.g. "Computing Blips") count as
    popups and their Stop button cancels the job: for those, wait.

    dialog: title of a specific dialog, for when popup_info reports
    `blocked_by` (SynthEyes stacked two dialogs and the question on top is not
    the one SyPy returns). Then only standard Windows buttons, by label."""
    def by_title(h):
        dl = _dialogs()
        match = [d for d in dl if d["title"].strip().lower() == dialog.strip().lower()]
        if not match:
            raise BridgeError(f"no dialog titled {dialog!r}; open: {[d['title'] for d in dl]}")
        try:
            label = win32dlg.click_button(match[0]["hwnd"], str(control))
        except LookupError as e:
            raise BridgeError(str(e))
        time.sleep(0.6)
        return {"clicked": label, "dialog": match[0]["title"], "popup": _popup(h)}

    def q(h):
        p = h.Popup()
        if dialog and (not p.IsValid() or p.Name().strip().lower() != dialog.strip().lower()
                       or not p.IsEnabled()):
            return by_title(h)
        if not p.IsValid():
            raise BridgeError("no popup is open")
        title = p.Name()
        hits = _find_controls(p, control)
        hits = [c for c in hits if c.Class() in BUTTON_CLASSES] or \
               (hits if _is_id(control) else [])
        if not hits:
            names = [c.Name() for c in p.BreadthFirst()[1:]
                     if c.Class() in BUTTON_CLASSES]
            raise BridgeError(f"no button {control!r} in popup; buttons: {names}")
        target = hits[0]
        label = target.Name()
        target.ClickAndContinue()
        if label.strip().endswith("..."):
            expect = "opens"
        elif _norm(label) in _CLOSING_LABELS:
            expect = "closes"
        else:
            expect = "none"
        return {"clicked": label, "popup": _settle(h, title, expect)}
    return bridge.call(q)


@mcp.tool()
def set_dialog_value(control: Union[str, int], value: Any, index: int = 0) -> dict:
    """Set a field in the active popup: text/number boxes, spinners, checkboxes
    and drop-down lists, including Windows file dialogs' filename box.

    control: numeric id from popup_info (most reliable; many controls share
    names or have none), or the control's own label, or the text label printed
    next to it ("Gamma", "Margin"). index picks among several matches.
    value: str for edits, number for spinners/edits, bool for checkboxes, str
    (option text) or int (option number) for drop-downs.
    Returns the control, what it reads back as (`now`) and the popup state.
    Buttons are not settable: use popup_click. Always check `now`."""
    def q(h):
        p = h.Popup()
        if not p.IsValid():
            raise BridgeError("no popup is open")
        hits = _find_controls(p, control, SETTABLE_CLASSES)
        if not hits:
            avail = [{"id": c.ID(), "class": c.Class(), "name": c.Name()}
                     for c in p.BreadthFirst()[1:] if c.Class() in SETTABLE_CLASSES]
            raise BridgeError(f"no settable control {control!r}; settable: {avail}")
        if index >= len(hits):
            raise BridgeError(f"index {index} out of range: {len(hits)} match(es)")
        c = hits[index]
        now = _set_control(c, value)
        pop = _popup(h)
        return {"control": _describe(c), "set": value, "now": now,
                "popup": {"open": pop.get("open"), "title": pop.get("title")}}
    return bridge.call(q)


def _set_control(c, value: Any) -> Any:
    """Set one dialog control by class; returns the value read back."""
    cls = c.Class()
    if cls == "Chekr":
        c.SetChecked(1 if value else 0)
        time.sleep(0.2)
    elif cls == "Spinner":
        c.SetSpnValue(float(value))
    elif cls == "REdit":
        c.SetEditValue(str(value))
    elif cls == "Edit":                      # plain Win32 edit (file dialogs)
        c.SetName(str(value))
    elif cls in ("Boxer", "ComboBox", "ListBox"):
        if isinstance(value, int) and not isinstance(value, bool):
            c.SetOptionNo(value)
        elif not c.SetOption(str(value)):
            n = int(float(c.OptionCount()))
            raise BridgeError(f"no option {value!r}; options: "
                              f"{[c.OptionText(i) for i in range(n)]}")
    else:
        raise BridgeError(f"cannot set a {cls!r} control")
    time.sleep(0.15)
    return _read_control(c)


SEQ_DIALOG = "Save Processed Image Sequence"
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr", ".dpx", ".bmp",
              ".tga", ".cin")


def _seq_files(first: str, since: float = 0.0) -> list:
    """Files in first's folder that belong to its numbered sequence (same prefix
    and extension, same frame-number width), modified at/after `since`."""
    import re
    d, base = os.path.split(first)
    m = re.match(r"^(.*?)(\d+)(\.[^.]+)$", base)
    if not m or not os.path.isdir(d):
        return []
    pre, num, ext = m.groups()
    rx = re.compile(r"^" + re.escape(pre) + r"\d{%d}" % len(num) + re.escape(ext) + "$",
                    re.IGNORECASE)
    out = []
    for f in sorted(os.listdir(d)):
        if rx.match(f):
            fp = os.path.join(d, f)
            if os.path.getmtime(fp) >= since:
                out.append(fp)
    return out


def _png_info(path: str) -> Optional[dict]:
    try:
        import struct
        with open(path, "rb") as f:
            hd = f.read(26)
        if hd[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        w, hgt = struct.unpack(">II", hd[16:24])
        ctype = {0: "gray", 2: "rgb", 3: "palette", 4: "gray+alpha", 6: "rgba"}.get(hd[25])
        return {"width": w, "height": hgt, "bit_depth": hd[24], "color": ctype}
    except Exception:
        return None


@mcp.tool()
def save_image_sequence(first_frame: str, rgb: bool = True, alpha: bool = False,
                        meshes: bool = False, burn_in: bool = False,
                        prepset: str = "", overwrite: bool = False,
                        wait: bool = True, timeout_s: float = 600.0) -> dict:
    """Write the shot's processed image sequence (SynthEyes "Save Sequence":
    the Image Preprocessor's output, i.e. undistorted/stabilized/adjusted
    frames) to disk. Needs a shot; undistortion only happens if the Image
    Preprocessor is set up for it (see the lens workflow in the skill).

    first_frame: full path of the FIRST frame, e.g. D:\\out\\shot_undist.1001.png.
    The extension picks the format (png, jpg, tif, exr, dpx, ...); the number
    is the first frame number and sets the padding. Folder is created if
    missing. Refuses if frames of that sequence already exist unless
    overwrite=True.
    rgb/alpha/meshes/burn_in: the dialog's checkboxes. prepset: optional output
    prepset name to apply while writing.
    wait=True polls until SynthEyes is done (up to timeout_s) and returns what
    was written (count, expected, first/last file, PNG size/bit depth).
    wait=False returns right after Start; poll `status`."""
    import re
    _refuse_if_crashing()
    path = os.path.abspath(first_frame)
    ext = os.path.splitext(path)[1].lower()
    if ext not in IMAGE_EXTS:
        raise BridgeError(f"extension {ext!r} not supported; use one of {IMAGE_EXTS}")
    if not re.match(r"^(.*?)(\d+)(\.[^.]+)$", os.path.basename(path)):
        raise BridgeError("file name needs a frame number, e.g. shot.1001.png")
    existing = _seq_files(path)
    if existing and not overwrite:
        raise BridgeError(f"{len(existing)} frame(s) of this sequence already exist "
                          f"(e.g. {existing[0]}); pass overwrite=true or use a new name")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    t_start = time.time()
    room_before: list = [None]

    def restore_room():
        if room_before[0]:
            with contextlib.suppress(Exception):
                bridge.call(lambda h: h.SetRoom(room_before[0]))

    def setup(h):
        cur = h.Popup()
        if cur.IsValid():
            raise BridgeError(f"a dialog is open ({cur.Name()!r}); resolve it first")
        idno = h.ActionID("Summary/Save sequence")
        if idno <= 0:
            raise BridgeError("action 'Summary/Save sequence' not found")
        room_before[0] = _ensure_room_for(h, "Summary/Save sequence")
        (h.Main().ByID(idno).ClickAndContinue() if idno < 30000
         else h.PerformActionByIDAndContinue(idno))
        pop = _settle(h, None, "opens")
        if pop.get("title") != SEQ_DIALOG:
            raise BridgeError(f"expected {SEQ_DIALOG!r}, got {pop}")

        def dlg():
            p = h.Popup()
            if not p.IsValid():
                raise BridgeError("dialog disappeared")
            return p

        # filename via the standard file dialog
        dlg().ByID(1334).ClickAndContinue()
        pop = _settle(h, SEQ_DIALOG, "opens")
        if not pop.get("open") or pop.get("title") == SEQ_DIALOG:
            raise BridgeError(f"file dialog did not open: {pop}")
        fd = h.Popup()
        edits = [c for c in fd.BreadthFirst()[1:] if c.Class() == "Edit" and c.ID() == 1001]
        if not edits:
            raise BridgeError(f"no filename box in {pop.get('title')!r}")
        edits[0].SetName(path)
        time.sleep(0.2)
        if os.path.normcase(edits[0].Name()) != os.path.normcase(path):
            raise BridgeError(f"could not set filename (reads {edits[0].Name()!r})")
        fd.ByID(1).ClickAndContinue()
        for _ in range(4):                       # maybe "replace existing?" prompts
            pop = _settle(h, pop.get("title"), "closes")
            if pop.get("title") == SEQ_DIALOG:
                break
            yes = [c for c in h.Popup().BreadthFirst()[1:]
                   if c.Class() in BUTTON_CLASSES and _norm(c.Name()) == "yes"]
            if not yes:
                raise BridgeError(f"unexpected dialog after filename: {pop}")
            yes[0].ClickAndContinue()
        else:
            raise BridgeError("save dialog did not return")
        shown = dlg().ByID(1333).Name()
        if os.path.normcase(os.path.normpath(shown)) != os.path.normcase(path):
            raise BridgeError(f"dialog shows file {shown!r}, wanted {path!r}")

        # options
        applied = {}
        for label, cid, want in (("rgb", 1346, rgb), ("alpha", 1570, alpha),
                                 ("meshes", 2250, meshes), ("burn_in", 2352, burn_in)):
            c = dlg().ByID(cid)
            if bool(c.IsChecked()) != bool(want):
                if not c.IsEnabled():
                    raise BridgeError(f"option {label!r} cannot be changed here "
                                      "(e.g. the shot has no alpha channel)")
                c.ClickAndContinue()
                time.sleep(0.25)
            applied[label] = bool(dlg().ByID(cid).IsChecked())
            if applied[label] != bool(want):
                raise BridgeError(f"could not set option {label!r} to {want}")
        if prepset:
            bx = dlg().ByID(1400)
            if not bx.SetOption(prepset):
                n = int(float(bx.OptionCount()))
                raise BridgeError(f"no output prepset {prepset!r}; "
                                  f"available: {[bx.OptionText(i) for i in range(n)]}")
        info = ""
        for c in dlg().BreadthFirst()[1:]:
            if c.Class() == "Textr" and c.Name().startswith("Output size"):
                info = c.Name()
        m = re.search(r"(\d+)x(\d+),\s*(\d+)\s*frames", info)
        expected = int(m.group(3)) if m else None
        dlg().ByID(1).ClickAndContinue()          # Start
        return {"options": applied, "output_size": info,
                "expected_frames": expected}

    try:
        started = bridge.call(setup)
    except Exception:
        restore_room()
        raise
    res = {"first_frame": path, **started, "started": True}
    if not wait:
        return res

    deadline = time.time() + timeout_s
    full_for = 0
    while True:
        time.sleep(0.5)
        pop = bridge.call(lambda h: _popup(h))
        files = _seq_files(path, t_start - 1)
        exp = started["expected_frames"]
        if pop.get("open") and pop.get("title") != SEQ_DIALOG:
            return {**res, "finished": False, "needs_attention": pop,
                    "written": len(files)}   # room left as is: a dialog needs you
        if not pop.get("open"):
            break
        if exp and len(files) >= exp:
            full_for += 1
            if full_for >= 6:                     # all frames out, dialog lingers
                bridge.call(lambda h: h.Popup().ByID(2).ClickAndContinue())
                time.sleep(0.5)
                break
        if time.time() > deadline:
            return {**res, "finished": False, "timed_out": True,
                    "written": len(files)}
    restore_room()
    files = _seq_files(path, t_start - 1)
    out = {**res, "finished": True, "written": len(files)}
    if files:
        out["last_file"] = files[-1]
        out["bytes_total"] = sum(os.path.getsize(f) for f in files)
        if ext == ".png":
            out["png"] = _png_info(files[0])
    exp = started["expected_frames"]
    if exp is not None and len(files) != exp:
        out["warning"] = f"expected {exp} frames, found {len(files)}"
    return out


@mcp.tool()
def open_scene(path: str) -> dict:
    """Open an existing .sni scene (full path). Unsaved changes in the current
    scene are NOT saved; check status().unsaved_changes first."""
    _refuse_if_crashing()
    if not os.path.isfile(path):
        raise BridgeError(f"no such file: {path}")

    def q(h):
        ok = h.OpenSNI(path)
        cur = h.SNIFileName()
        same = bool(cur) and os.path.normcase(os.path.abspath(cur)) == \
            os.path.normcase(os.path.abspath(path))
        out = {"opened": bool(ok) and same, "scene_file": cur}
        if ok and not same:
            out["warning"] = "SynthEyes reports success but a different scene is loaded"
        return out
    return bridge.call(q)


@mcp.tool()
def save_scene(path: str = "", overwrite: bool = False) -> dict:
    """Save the scene as .sni without dialogs.

    path: full path to save to (becomes the scene's file name). Empty = save to
    the scene's current file name. An existing file other than the scene's own
    current file is only replaced when overwrite=True."""
    _refuse_if_crashing()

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
    _refuse_if_crashing()

    def q(h):
        shot = h.NewSceneAndShot(path, aspect)
        return {"shot": to_json(shot), "frames": [h.AnimStart(), h.AnimEnd()]}
    return bridge.call(q)


@mcp.tool()
def add_shot(path: str, aspect: float = 0.0) -> dict:
    """Add another shot to the current scene (full path)."""
    _refuse_if_crashing()

    def q(h):
        return {"shot": to_json(h.AddShot(path, aspect))}
    return bridge.call(q)


def _export_menu_id(h, export_type: str) -> int:
    """Menu id of File > Export > ... > <export_type> (searched recursively)."""
    h.InitMenu()

    def walk(m, depth):
        for i in range(int(m.Count())):
            if m.NameByPos(i) == export_type and not m.HasSubMenu(i):
                return int(m.IDByPos(i))
            if m.HasSubMenu(i) and depth < 3:
                r = walk(m.SubMenuByPos(i), depth + 1)
                if r:
                    return r
        return 0

    exp = h.TopMenu("File").SubMenuByName("Export")
    mid = walk(exp, 0)
    if not mid:
        raise BridgeError(f"no exporter {export_type!r} in File > Export")
    return mid


# Options that would pop windows/apps or touch the clipboard: off unless asked.
_EXPORT_QUIET = {"Open the exported file": False, "Message at end": False,
                 "Export to clipboard?": False}


def _export_with_options(h, export_type: str, export_file: str, options: dict,
                         optional: frozenset = frozenset()) -> dict:
    """SynthEyes deletes an existing target file when an export is cancelled
    after its file dialog, so keep a copy and put it back if nothing new lands."""
    import shutil
    import tempfile
    backup = None
    if os.path.isfile(export_file):
        fd, backup = tempfile.mkstemp(prefix="synmcp_", suffix="_" + os.path.basename(export_file))
        os.close(fd)
        shutil.copy2(export_file, backup)
    try:
        res = _export_with_options_inner(h, export_type, export_file, options, optional)
    except BaseException:
        if backup:                                     # we cancelled: previous file back
            time.sleep(1.0)                            # let SynthEyes finish its abort
            shutil.move(backup, export_file)
        raise
    if backup:
        if res.get("written") is not True and not os.path.exists(export_file):
            shutil.move(backup, export_file)           # aborted by SynthEyes
            res["restored_previous_file"] = True
        else:                                          # (a slow export may still be writing)
            with contextlib.suppress(OSError):
                os.remove(backup)
    return res


def _export_with_options_inner(h, export_type: str, export_file: str, options: dict,
                                optional: frozenset = frozenset()) -> dict:
    if h.Popup().IsValid():
        raise BridgeError(f"a dialog is open ({h.Popup().Name()!r}); resolve it first")
    mid = _export_menu_id(h, export_type)
    before = os.path.getmtime(export_file) if os.path.exists(export_file) else None
    h.ConfigureExport(export_type, export_file)
    h.PerformActionByIDAndContinue(mid)
    pop = _settle(h, None, "opens")
    if not pop.get("open"):
        raise BridgeError(f"exporter dialog did not appear: {pop}")
    # 1) file name dialog (standard Windows one)
    p = h.Popup()
    edits = [c for c in p.BreadthFirst()[1:] if c.Class() == "Edit" and c.ID() == 1001]
    if edits:
        edits[0].SetName(export_file)
        time.sleep(0.15)
        p.ByID(1).ClickAndContinue()
        title = pop.get("title")
        for _ in range(4):
            pop = _settle(h, title, "closes")
            confirm = [d for d in _dialogs() if d["enabled"]
                       and d["title"].lower().startswith("confirm save")]
            if confirm:                                # "already exists. Replace it?"
                win32dlg.taskdialog_yes(confirm[0]["hwnd"])
                time.sleep(0.4)
                pop = _settle(h, None, "opens")
                continue
            if not pop.get("open"):
                pop = _settle(h, None, "opens")      # settings dialog comes next
            yes = [c for c in pop.get("children", []) if _norm(c["name"]) == "yes"
                   and c["class"] in BUTTON_CLASSES]
            if yes:                                    # "replace existing file?"
                h.Popup().ByID(yes[0]["id"]).ClickAndContinue()
                title = pop.get("title")
                continue
            break
    # 2) settings dialog
    applied = {}
    if pop.get("open"):
        p = h.Popup()
        wanted = {**{k: v for k, v in _EXPORT_QUIET.items()}, **(options or {})}
        for label, val in wanted.items():
            hits = _find_controls(p, label, SETTABLE_CLASSES)
            if not hits:
                if label in (options or {}) and label not in optional:
                    avail = [c.Name() for c in p.BreadthFirst()[1:] if c.Class() == "Textr" and c.Name()]
                    p.ByID(2).ClickAndContinue()       # Cancel: nothing half-done
                    _settle(h, pop.get("title"), "closes")
                    raise BridgeError(f"no option {label!r} in {pop.get('title')!r}; "
                                      f"labels: {avail}")
                continue
            try:
                now = _set_control(hits[0], val)
            except Exception as e:
                p.ByID(2).ClickAndContinue()           # Cancel: never leave it open
                _settle(h, pop.get("title"), "closes")
                raise BridgeError(f"option {label!r}: {_err(e)}; export cancelled") from e
            ok = (now == val) if isinstance(val, bool) else str(now).strip() == str(val).strip()
            if not ok and not isinstance(val, bool):
                with contextlib.suppress(ValueError):
                    ok = abs(float(now) - float(val)) < 1e-9
            if not ok:
                p.ByID(2).ClickAndContinue()
                _settle(h, pop.get("title"), "closes")
                raise BridgeError(f"option {label!r}: set {val!r}, reads {now!r}; export cancelled")
            applied[label] = now
        p.ByID(1).ClickAndContinue()                   # OK
    # 3) wait for the file
    last = -1
    for _ in range(240):                               # up to ~60 s
        time.sleep(0.25)
        if os.path.exists(export_file) and os.path.getmtime(export_file) != before:
            size = os.path.getsize(export_file)
            if size == last and size > 0 and not h.Popup().IsValid():
                return {"written": True, "path": export_file, "bytes": size,
                        "export_type": export_type, "options": applied,
                        "files_in_folder": sorted(os.listdir(os.path.dirname(export_file)))}
            last = size
    return {"written": False, "export_type": export_type, "options": applied,
            "popup": _popup(h)}


LAYOUT_ABC_OPTIONS = {
    "Timeline setup": "Match frames",           # plate frame numbers (e.g. 1001-)
    "Export which shots:": "Only active shot",
    "Output Axis Setting": "Y Up (normal)",     # Alembic convention; Blender converts
    "Image Orientation": "Normal (Blender)",
    "Create tracker chisels": False,
    "Create screen": False,
    "Additional scene scaling": 1,
    "Remove Lens Workflow:": "None",            # keep the (overscan) camera as solved
}


@mcp.tool()
def export_layout_alembic(export_file: str, cones: int = 12,
                          overwrite: bool = False) -> dict:
    """The layout hand-off: ONE Alembic with just the solved camera and the
    layout cones (no tracker locators, no projection screen, no other meshes).

    If the scene has no cones yet, it first adds `cones` (12) automatically,
    choosing well-solved trackers spread across the set (see add_layout_cones;
    those cones stay in the scene, so save it afterwards). To use other cones,
    run add_layout_cones yourself first. Trackers and non-cone meshes are
    hidden from the export only for its duration (one undo step, undone
    right after; `restored` confirms). Frames follow the plate numbers (Match
    frames), Y-up as Alembic expects. For a distorted shot run it on the
    two-pass (Redistorted(2)) scene so the camera is the overscan one that
    matches the undistorted plates. Refuses to replace an existing file unless
    overwrite=True."""
    _refuse_if_crashing()
    path = os.path.abspath(export_file)
    if not path.lower().endswith(".abc"):
        raise BridgeError("export_file must end in .abc")
    if not os.path.isdir(os.path.dirname(path)):
        raise BridgeError("destination folder does not exist")
    if os.path.exists(path) and not overwrite:
        raise BridgeError(f"{path} exists; pass overwrite=true to replace it")

    def q(h):
        if h.Popup().IsValid():
            raise BridgeError(f"a dialog is open ({h.Popup().Name()!r}); resolve it first")
        added = None
        if not any(str(m.Get("nm")).startswith(CONE_PREFIX) for m in h.Meshes()):
            added = _add_cones(h, cones, None, "", 0.0, 0.0, True, 12, True, 500,
                               "MCP add layout cones")
        trk_on = [t for t in h.Trackers() if t.Get("isExported") == 1.0]
        mesh_on = [m for m in h.Meshes()
                   if not str(m.Get("nm")).startswith(CONE_PREFIX) and m.Get("isExported") == 1.0]
        cone_names = sorted(str(m.Get("nm")) for m in h.Meshes()
                            if str(m.Get("nm")).startswith(CONE_PREFIX))
        hid = bool(trk_on or mesh_on)
        if hid:
            with Bridge.undo(h, "MCP layout export: hide trackers/meshes"):
                for o in trk_on + mesh_on:
                    o.Set("isExported", 0)
        try:
            # no lens workflow -> the dialog shows "Camera has no lens distortion" instead
            res = _export_with_options(h, "Alembic 1.5+", path, dict(LAYOUT_ABC_OPTIONS),
                                       optional=frozenset({"Remove Lens Workflow:"}))
        finally:
            if hid:                          # Undo() does NOT revert isExported: set it back
                with Bridge.undo(h, "MCP layout export: restore trackers/meshes"):
                    for o in trk_on + mesh_on:
                        o.Set("isExported", 1)
        restored = (all(t.Get("isExported") == 1.0 for t in trk_on)
                    and all(m.Get("isExported") == 1.0 for m in mesh_on))
        rate = h.Shots()[0].Get("rate") if h.Shots() else None
        res.update({"camera": h.Cameras()[0].Get("nm"), "cones": cone_names,
                    "fps": rate,
                    "blender_note": (f"Alembic stores time in seconds: set the Blender scene to "
                                     f"{rate:.6g} fps (23.976 = fps 24, fps_base 1.001) or the "
                                     "camera drifts off the plate over the shot")
                                    if isinstance(rate, (int, float)) else None,
                    "hidden_during_export": {"trackers": len(trk_on), "meshes": len(mesh_on)},
                    "restored": restored,
                    "frames_0based": [h.AnimStart(), h.AnimEnd()],
                    "frames_note": "SynthEyes 0-based frames; the file uses plate numbers "
                                   "(Match frames)"})
        if added:
            res["cones_added"] = {k: added[k] for k in ("added", "picked", "selection", "height",
                                                         "warning") if k in added}
            if "warning" in added:
                res["warning"] = added["warning"]
            res["next"] = "save_scene: the new cones are part of the scene now"
        if not restored:
            res["warning"] = "export flags not fully restored; check trackers' Exportable"
        return res
    return bridge.call(q)


# ------------------------------------------------------------ lens workflow

def _lens_state(h) -> dict:
    """Where the lens distortion lives. Verified discriminator: after the
    Lens Workflow the solver's lens params read 0 and the shot's output
    (width/height/backPlateWidth) differs from the source plate
    (rawWidth/rawHeight/rawBackPlateWidth)."""
    sh = h.Shots()[0]
    c = h.Cameras()[0]
    w, hh = sh.Get("width"), sh.Get("height")
    rw, rh = sh.Get("rawWidth"), sh.Get("rawHeight")
    bp, rbp = sh.Get("backPlateWidth"), sh.Get("rawBackPlateWidth")
    resized = (w, hh) != (rw, rh) or abs((bp or 0) - (rbp or 0)) > 1e-6
    return {"solver_distortion": c.Get("lensHasDistortion") == 1.0,
            "prep_changed": resized,
            "plate_resolution": [int(rw), int(rh)], "output_resolution": [int(w), int(hh)],
            "overscan": round(w / rw, 6) if rw else None,
            "raw_back_plate_mm": rbp, "back_plate_mm": bp,
            "fov": c.Get("fov"), "rmserr": c.Get("rmserr")}


@mcp.tool()
def lens_state() -> dict:
    """Is there lens distortion, and where: in the solver (needs the Lens
    Workflow before Blender/Alembic layout delivery), or already moved into the
    image prep by a Lens Workflow run (output size/back plate != plate)."""
    return bridge.call(_lens_state)


@mcp.tool()
def apply_lens_workflow(save_before: str, overwrite: bool = False) -> dict:
    """Run SynthEyes' Lens Workflow in TWO-PASS mode (Redistorted(2)) on a
    solve that has lens distortion, so the camera becomes the overscan,
    undistorted camera that matches undistorted plates (Blender/Alembic), and
    Nuke gets LensDistortion undistort/redistort nodes.

    Decide first that the distortion is REAL (lens grid, known lens, clear
    improvement in the solve); a weak-parallax fit can "find" distortion that
    is noise, and this tool cannot tell. Guards: refuses if the solver holds
    no distortion, if a Lens Workflow already ran (it must not run twice), if
    cone_* meshes exist (add cones after), or with a dialog open. Saves the
    scene to `save_before` (.sni) FIRST, then runs, then verifies: no crash
    warning, solver distortion 0, output larger than the plate, rmserr
    unchanged. Does not save the result: save/deliver afterwards."""
    _refuse_if_crashing()
    path = os.path.abspath(save_before)
    if not path.lower().endswith(".sni"):
        raise BridgeError("save_before must be a .sni path")
    if not os.path.isdir(os.path.dirname(path)):
        raise BridgeError("save_before folder does not exist")
    if os.path.exists(path) and not overwrite:
        raise BridgeError(f"{path} exists; pass overwrite=true to replace it")

    def check(h):
        if h.Popup().IsValid():
            raise BridgeError(f"a dialog is open ({h.Popup().Name()!r}); resolve it first")
        st = _lens_state(h)
        if st["prep_changed"]:
            raise BridgeError(f"a Lens Workflow (or other image-prep resize) is already in "
                              f"place: output {st['output_resolution']} vs plate "
                              f"{st['plate_resolution']}; it must not run twice")
        if not st["solver_distortion"]:
            raise BridgeError("the solver has no lens distortion: nothing to do "
                              "(deliver the shot as is)")
        if any(str(m.Get("nm")).startswith(CONE_PREFIX) for m in h.Meshes()):
            raise BridgeError("cone_* meshes exist: run the Lens Workflow first, then add cones")
        return st
    before = bridge.call(check)
    saved = save_scene(path, overwrite=overwrite)
    if not saved.get("saved"):
        raise BridgeError(f"could not save {path} before the Lens Workflow: {saved}")

    def run(h):
        name = "Summary/Lens workflow"
        prev_room = _ensure_room_for(h, name)
        h.Main().ByID(h.ActionID(name)).ClickAndContinue()
        pop = _settle(h, None, "opens")
        if pop.get("title") != "Advanced Lens Workflow":
            raise BridgeError(f"Lens Workflow dialog did not open: {pop}")
        p = h.Popup()
        want = {1001: False, 1002: True, 1003: False, 1004: False, 1005: True}
        for cid, val in want.items():
            now = _set_control(p.ByID(cid), val)
            if now is not val:
                p.ByID(2).ClickAndContinue()
                raise BridgeError(f"Lens Workflow control {cid}: set {val}, reads {now}; cancelled")
        p.ByID(1).ClickAndContinue()                       # OK
        for _ in range(240):                               # up to ~60 s
            time.sleep(0.25)
            if _crash_dialog():
                break
            if not h.Popup().IsValid():
                break
        if prev_room:
            h.SetRoom(prev_room)
        # save_scene named the scene after the backup: rename it (no save) so a
        # later Ctrl+S / save_scene() / auto-save cannot overwrite the pre-lens file
        h.SetSNIFileName(post_name)
        return _lens_state(h)
    base = path[:-4]
    post_name = (base[:-len("_prelens")] if base.lower().endswith("_prelens")
                 else base + "_2pass") + ".sni"
    after = bridge.call(run)
    after["scene_file"] = post_name
    crash = _crash_dialog()
    problems = []
    if crash:
        problems.append(f"SynthEyes shows {crash!r}")
    else:
        if after["solver_distortion"]:
            problems.append("solver still holds distortion")
        if not after["output_resolution"][0] > before["output_resolution"][0]:
            problems.append("output did not grow (not an overscan two-pass result)")
        if abs((after["rmserr"] or 0) - (before["rmserr"] or 0)) > 1e-6 * max(1.0, before["rmserr"] or 1):
            problems.append(f"rmserr changed {before['rmserr']} -> {after['rmserr']}")
    if problems:
        raise BridgeError("Lens Workflow result failed checks: " + "; ".join(problems)
                          + f". Nothing saved; the pre-lens scene is {path} (the open scene "
                          f"is now named {os.path.basename(post_name)}: don't save it)")
    return {"applied": "two_pass", "saved_before": path, "scene_file": post_name,
            "before": before, "after": after,
            "note": f"scene renamed to {os.path.basename(post_name)} (not saved yet) so the "
                    "pre-lens backup stays untouched",
            "next": "deliver_track (it saves the result)"}


# ------------------------------------------------------------ delivery

def _solve_grade(rmserr, solved, total) -> dict:
    """Solve quality from the skill's rules of thumb (not SynthEyes limits; the
    show's tolerance wins): rmserr <= 1 hpix good, <= 2 review, above: fix."""
    rule = "rules of thumb: rmserr <= 1 hpix good, 1-2 review, > 2 fix before layout"
    if not isinstance(rmserr, (int, float)):
        return {"grade": "unknown", "grade_rule": rule,
                "warning": "solve error unknown: check the solve before layout"}
    grade = "good" if rmserr <= 1.0 else "review" if rmserr <= 2.0 else "fix"
    out = {"grade": grade, "grade_rule": rule}
    unsolved = (total - solved) / total if total else 0.0
    if grade == "good" and unsolved > 0.2:
        out["grade"] = grade = "review"
    if grade == "review":
        out["warning"] = (f"solve needs a look: rmserr {rmserr:.2f} hpix, "
                          f"{solved}/{total} trackers solved")
    elif grade == "fix":
        out["warning"] = (f"solve is NOT layout quality: rmserr {rmserr:.2f} hpix "
                          "(> 2); fix the track before layout")
    return out


AXIS_NAMES = {0: "Z-up", 1: "Y-up", 2: "Y-up-left"}


def _axis_name(mode) -> str:
    return AXIS_NAMES.get(int(mode or 0), str(mode))


# frame_step=0 (auto) estimates the read per shot: solved trackers x frames x 3
# GetF calls (valid, u, v) at the measured rate. Measured on the rooftop shot
# (62 trackers x 179 frames, SynthEyes 2026.2): ~3,000 calls/s, ~11 s -> step 1.
POINTCLOUD_CALLS_PER_S = 3000.0
POINTCLOUD_BUDGET_S = 60.0
POINTCLOUD_SPARSE_STEP = 5


def _pointcloud_auto_step(n_trackers: int, n_frames: int) -> int:
    """Auto frame step: every frame unless the estimated full read exceeds the
    budget, then every 5th (plus first, middle, last)."""
    est = n_trackers * n_frames * 3 / POINTCLOUD_CALLS_PER_S
    return POINTCLOUD_SPARSE_STEP if est > POINTCLOUD_BUDGET_S else 1


def _rebase_frames(raw: list[dict], sampled: list[int], a0: int) -> tuple[list[dict], list[int]]:
    """Absolute SynthEyes frames -> f0 relative to the exported range start a0
    (pure), so plate frame = first_frame + f0 whatever AnimStart is."""
    out = [dict(r, uv={int(f) - a0: uv for f, uv in r["uv"].items()}) for r in raw]
    return out, [int(f) - a0 for f in sampled]


def _sampled_frames(a: int, b: int, step: int) -> list[int]:
    """Frames a..b read for pointcloud.json: every frame for step 1,
    else every `step`-th frame plus the first, middle and last."""
    if step < 1:
        raise BridgeError("frame_step must be >= 1 (0 = auto)")
    if step == 1:
        return list(range(a, b + 1))
    return sorted(set(range(a, b + 1, step)) | {a, (a + b) // 2, b})


def _pointcloud_doc(raw: list[dict], first_frame: int, image_size: tuple[int, int],
                    meta: dict) -> dict:
    """pointcloud.json from collected tracker data (pure). raw items:
    {nm, wvec, errorHpix, isFar, uv: {f0: (u, v)}} with 0-based frame keys and
    u, v in -1..1. uv goes out in render-image pixels (origin top-left), keyed
    by plate frame number first_frame + f0; lifetime = valid / sampled frames."""
    W, H = int(image_size[0]), int(image_size[1])
    a, b = meta["frames"]
    sampled = meta.get("sampled")
    if sampled is None:
        sampled = list(range(0, b - a + 1))
    n = len(sampled)
    trackers = []
    for r in raw:
        uv = {}
        for f0 in sorted(r["uv"]):
            u, v = r["uv"][f0]
            uv[str(first_frame + int(f0))] = [round((u + 1) / 2 * W, 2),
                                              round((v + 1) / 2 * H, 2)]
        trackers.append({"name": r["nm"], "pos": list(r["wvec"]),
                         "error_hpix": r["errorHpix"],
                         "lifetime": len(r["uv"]) / n if n else 0.0,
                         "far": bool(r["isFar"]), "uv": uv})
    return {"shot": meta["shot"], "version": meta["version"], "frames": [a, b],
            "image_size": [W, H],
            "coords": f"SynthEyes world, axis mode {meta['axis']}, scene units",
            "sampling": {"step": meta["step"],
                         "frames": [first_frame + int(f) for f in sampled]},
            "trackers": trackers}


def _solved_camera_trackers(h) -> list:
    cams = h.Cameras()
    if not cams:
        raise BridgeError("no camera in the scene")
    return [t for t in cams[0].Trackers() if t.Get("isSolved") == 1.0]


def _collect_pointcloud(trackers: list, frames: list[int]) -> list[dict]:
    """World position (wvec) and u, v on the given (absolute SynthEyes) frames
    where each tracker is valid; uv keys are those absolute frames."""
    out = []
    for t in trackers:
        uv = {}
        for f in frames:
            if t.GetF(f, "valid"):
                uv[f] = (t.GetF(f, "u"), t.GetF(f, "v"))
        out.append({"nm": t.Get("nm"), "wvec": [float(x) for x in t.Get("wvec")],
                    "errorHpix": t.Get("errorHpix"), "isFar": t.Get("isFar"), "uv": uv})
    return out


def _scene_pointcloud(h, frame_step: int, plate_frames: list, image_size, shot: str,
                      version: str) -> dict:
    """frame_step 0 = auto (_pointcloud_auto_step for this shot)."""
    if frame_step < 0:
        raise BridgeError("frame_step must be >= 0 (0 = auto)")
    a0, b0 = int(h.AnimStart()), int(h.AnimEnd())
    a, b = int(plate_frames[0]), int(plate_frames[1])
    if b0 - a0 != b - a:
        raise BridgeError(f"scene range {a0}-{b0} does not match the plate frames {a}-{b}")
    trs = _solved_camera_trackers(h)
    step = frame_step or _pointcloud_auto_step(len(trs), b0 - a0 + 1)
    frames = _sampled_frames(a0, b0, step)
    raw, sampled = _rebase_frames(_collect_pointcloud(trs, frames), frames, a0)
    meta = {"shot": shot, "version": version, "frames": [a, b],
            "axis": _axis_name(h.Scene().Get("axisMode")), "step": step,
            "sampled": sampled}
    return _pointcloud_doc(raw, a, image_size, meta)


def _fps_ratio(rate) -> str:
    if not isinstance(rate, (int, float)) or rate <= 0:
        return "unknown"
    for base in (24, 30, 48, 60, 120):
        if abs(rate - base * 1000 / 1001) < 1e-4:
            return f"{base}/1.001"
    return f"{rate:g}/1"


def _parse_nk(path: str) -> dict:
    """Facts from the SynthEyes Nuke export that the layout needs."""
    import re
    txt = open(path, encoding="utf-8", errors="replace").read()
    out: dict = {}

    def first(pat, cast=str, blob=txt):
        m = re.search(pat, blob, re.M)
        return cast(m.group(1)) if m else None
    root = txt[txt.find("Root {"):]
    root = root[:root.find("\n}")]
    out["first_frame"] = first(r"^\s*first_frame (-?\d+)", int, root)
    out["last_frame"] = first(r"^\s*last_frame (-?\d+)", int, root)
    out["root_format"] = first(r'^\s*format "(\d+ \d+)', str, root)
    rd = txt[txt.find("\nRead {"):]
    out["plate_file"] = first(r'^\s*file "([^"]+)"', str, rd[:rd.find("\n}")])
    out["plate_format"] = first(r'^\s*format "(\d+ \d+)', str, rd[:rd.find("\n}")])
    cam = txt[txt.find("\nCamera2 {"):]
    cam = cam[:cam.find("\n}")]
    out["focal_mm"] = first(r"focal \{\{y x-?\d+ ([\d.]+)", float, cam) or first(r"^\s*focal ([\d.]+)", float, cam)
    out["haperture_mm"] = first(r"^\s*haperture ([\d.]+)", float, cam)
    out["vaperture_mm"] = first(r"^\s*vaperture ([\d.]+)", float, cam)
    out["lens_nodes"] = re.findall(r'^\s*distortionModelPreset "([^"]+)"', txt, re.M)
    out["has_undistort"] = "output Undistort" in txt
    out["has_redistort"] = "output Redistort" in txt
    return out


NUKE_TRACK_OPTIONS = {
    "Timeline setup": "Match frames",
    "Use LensDistort node": True,
    "Allow solver distortion": True,
    "Remove Lens Workflow:": "None",            # only shown when a Lens Workflow ran
    "Export meshes as OBJ/USD": "Never",        # cones etc. stay out of Nuke
    "Projection screens": "None",
    "Output trackers as:": "Axis cloud",
}


@mcp.tool()
def deliver_track(project_root: str, shot: str, version: int = 1,
                  cones: int = 12, overwrite: bool = False, frame_step: int = 0) -> dict:
    """Write the tracking delivery for one shot (step after a good solve):

    <project_root>/shots/<shot>/track/v001/
        <shot>_track_v001.sni            final scene (with the cones)
        camera/<shot>_layout_v001.abc    PRIMARY: camera + layout cones
        camera/<shot>_cam_v001_blender.py  backup only (see manifest)
        nuke/<shot>_track_v001.nk        Nuke camera (+ LensDistortion nodes)
        pointcloud.json                  solved trackers: 3D + per-frame 2D px
        manifest.json                    the contract for comp/layout

    Refuses while the solver still holds lens distortion: decide whether it is
    real, then apply_lens_workflow(save_before=<that folder>/<shot>_track_v001
    _prelens.sni) or zero the distortion and re-solve. Adds `cones` (12)
    automatically if none exist. Refuses a non-empty version folder (other
    than a *_prelens.sni) unless overwrite=True. Stops at the first failure;
    manifest.json is written last, with status "complete" or "failed".
    frame_step: pointcloud.json sampling (0 = auto: every frame unless the read
    would take > 60 s, then every 5th plus first, middle, last)."""
    import datetime
    import json
    import re
    _refuse_if_crashing()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", shot or ""):
        raise BridgeError("shot must be a plain name (letters, digits, _ . -)")
    if version < 1:
        raise BridgeError("version must be >= 1")
    if frame_step < 0:
        raise BridgeError("frame_step must be >= 0 (0 = auto)")
    if not os.path.isdir(project_root):
        raise BridgeError(f"project_root does not exist: {project_root}")
    v = f"v{version:03d}"
    root = os.path.join(os.path.abspath(project_root), "shots", shot, "track", v)
    prelens = os.path.join(root, f"{shot}_track_{v}_prelens.sni")
    if os.path.isdir(root):
        other = [f for f in os.listdir(root) if os.path.join(root, f) != prelens]
        if other and not overwrite:
            raise BridgeError(f"{root} already has files {other[:6]}; use the next version "
                              "or overwrite=true")

    def pre(h):
        if h.Popup().IsValid():
            raise BridgeError(f"a dialog is open ({h.Popup().Name()!r}); resolve it first")
        cams = h.Cameras()
        if not cams or cams[0].Get("isSolved") != 1.0:
            raise BridgeError("the camera is not solved")
        st = _lens_state(h)
        if st["solver_distortion"]:
            raise BridgeError(
                "the solver still holds lens distortion, which Blender/Alembic cannot "
                "carry. If it is real: apply_lens_workflow(save_before="
                f"{prelens!r}), then deliver_track again. If it is noise: zero "
                "the lens parameters, re-solve, re-check.")
        trs = cams[0].Trackers()
        solved = sum(1 for t in trs if t.Get("isSolved") == 1.0)
        return {"lens": st, "trackers_total": len(trs), "trackers_solved": solved,
                "camera_name": cams[0].Get("nm"),
                "version": h.Version(), "fps": h.Shots()[0].Get("rate"),
                "plate_seq": h.Shots()[0].Get("nm"), "axis_mode": h.Scene().Get("axisMode")}
    info = bridge.call(pre)
    for sub in ("", "camera", "nuke"):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    files = {
        "sni": os.path.join(root, f"{shot}_track_{v}.sni"),
        "layout_abc": os.path.join(root, "camera", f"{shot}_layout_{v}.abc"),
        "blender_py": os.path.join(root, "camera", f"{shot}_cam_{v}_blender.py"),
        "nuke_nk": os.path.join(root, "nuke", f"{shot}_track_{v}.nk"),
        "pointcloud": os.path.join(root, "pointcloud.json"),
    }
    manifest: dict = {"status": "failed", "shot": shot, "version": v,
                      "created": datetime.datetime.now().isoformat(timespec="seconds"),
                      "syntheyes": info["version"], "folder": root}
    step = "start"

    def rel(p):
        return os.path.relpath(p, root).replace("\\", "/")
    try:
        step = "cones"
        cone_res = bridge.call(lambda h: None if any(
            str(m.Get("nm")).startswith(CONE_PREFIX) for m in h.Meshes()) else _add_cones(
            h, cones, None, "", 0.0, 0.0, True, 12, True, 500, "MCP add layout cones"))
        if cone_res is None:            # cones were already there: describe them
            def existing(h):
                trs = {t.Get("nm"): t for t in h.Cameras()[0].Trackers()}
                out = []
                for m in h.Meshes():
                    nm = str(m.Get("nm"))
                    t = trs.get(nm[len(CONE_PREFIX):]) if nm.startswith(CONE_PREFIX) else None
                    if t is not None:
                        out.append({"nm": t.Get("nm"), "errorHpix": round(t.Get("errorHpix"), 3)})
                return {"picked": out, "existing": True}
            cone_res = bridge.call(existing)
        step = "save scene (before exports)"
        # an unsaved scene makes some exporters ask "use auto-save?"; also gives
        # the exporters a scene name next to the delivery
        sv = save_scene(files["sni"], overwrite=True)
        if not sv.get("saved"):
            raise BridgeError(f"saving the scene failed: {sv}")
        step = "layout alembic"
        abc = export_layout_alembic(files["layout_abc"], cones=cones, overwrite=True)
        if not abc.get("written") or not abc.get("restored"):
            raise BridgeError(f"layout Alembic failed: {abc}")
        step = "nuke export"
        nk = bridge.call(lambda h: _export_with_options(
            h, "Nuke (Current)", files["nuke_nk"], dict(NUKE_TRACK_OPTIONS),
            optional=frozenset({"Remove Lens Workflow:"})))
        if not nk.get("written"):
            raise BridgeError(f"Nuke export failed: {nk}")
        step = "blender export"
        bl = export("Blender (Python)", files["blender_py"], options={})
        if not bl.get("written"):
            raise BridgeError(f"Blender export failed: {bl}")
        step = "save scene"
        sv = save_scene(files["sni"], overwrite=True)
        if not sv.get("saved") and bridge.call(lambda h: h.HasChanged()):
            raise BridgeError(f"saving the scene failed: {sv}")
        step = "pointcloud"
        nkf = _parse_nk(files["nuke_nk"])
        lens = info["lens"]
        rw, rh = lens["output_resolution"]
        if nkf.get("first_frame") is None or nkf.get("last_frame") is None:
            raise BridgeError("no first/last frame in the Nuke export")
        pc = bridge.call(lambda h: _scene_pointcloud(
            h, frame_step, [nkf["first_frame"], nkf["last_frame"]], (rw, rh), shot, v))
        _write_json_atomic(files["pointcloud"], pc)
        step = "manifest"
        distorted = bool(lens["prep_changed"])
        picked = (cone_res or {}).get("picked") or abc.get("cones_added", {}).get("picked")
        manifest.update({
            "status": "complete",
            "plate": {"sequence": nkf.get("plate_file") or info["plate_seq"],
                      "resolution": lens["plate_resolution"],
                      "frames": [nkf.get("first_frame"), nkf.get("last_frame")],
                      "fps": info["fps"], "fps_ratio": _fps_ratio(info["fps"])},
            "camera": {"name": info["camera_name"], "render_resolution": [rw, rh],
                       "focal_mm": nkf.get("focal_mm"),     # for this sensor width
                       "sensor_mm": [lens["back_plate_mm"],
                                     round(lens["back_plate_mm"] * rh / rw, 6)],
                       "fov_deg": lens["fov"],
                       "alembic_axis": "Y-up (Blender's importer converts to Z-up)",
                       "syntheyes_axis": _axis_name(info["axis_mode"]),
                       "units": "SynthEyes scene units (whatever scale the solve was set to)"},
            "lens": {"distorted": distorted,
                     "workflow": "two_pass (Redistorted(2))" if distorted else None,
                     "overscan": lens["overscan"],
                     "nuke": ("nuke .nk holds LensDistortion2 Undistort/Redistort ("
                              + ", ".join(sorted(set(nkf["lens_nodes"]))) + ")")
                     if nkf["lens_nodes"] else "no lens nodes (undistorted plate)",
                     "prelens_sni": rel(prelens) if os.path.exists(prelens) else None},
            "solve": dict({"rmserr_hpix": lens["rmserr"],
                           "trackers_solved": info["trackers_solved"],
                           "trackers_total": info["trackers_total"]},
                          **_solve_grade(lens["rmserr"], info["trackers_solved"],
                                         info["trackers_total"])),
            "cones": {"names": abc.get("cones"), "picked": picked,
                      "height": (cone_res or {}).get("height")
                      or (abc.get("cones_added") or {}).get("height"),
                      "median_error_hpix": (sorted(p["errorHpix"] for p in picked)[len(picked) // 2]
                                            if picked else None),
                      "tip": "on the solved point, opening up"},
            "files": {"note": "paths are relative to this manifest's folder",
                      "sni": rel(files["sni"]),
                      "layout_abc": {"path": rel(files["layout_abc"]), "primary": True,
                                     "contains": "camera + cone_* meshes only"},
                      "nuke_nk": rel(files["nuke_nk"]),
                      "pointcloud": rel(files["pointcloud"]),
                      "blender_py": {"path": rel(files["blender_py"]), "primary": False,
                                     "known_issues": ["background image points at the original "
                                                      "(distorted) plate",
                                                      "background image_user frame_start is 1"]}},
            "layout_instructions": [
                f"Set the Blender scene to {_fps_ratio(info['fps'])} fps "
                "(Alembic time is in seconds; a wrong rate drifts the camera).",
                f"Render resolution {rw}x{rh}"
                + (f" (overscan {lens['overscan']}x of the {lens['plate_resolution'][0]}x"
                   f"{lens['plate_resolution'][1]} plate)" if distorted else "") + ".",
                f"Frames {nkf.get('first_frame')}-{nkf.get('last_frame')} (plate numbering).",
                "Use the undistorted PNG plates (step 6) as the camera background"
                if distorted else "Use the plate (PNG sequence from step 6) as the background",
            ],
        })
        warns = [w for w in (abc.get("warning"), (cone_res or {}).get("warning"),
                             manifest["solve"].get("warning")) if w]
        if warns:
            manifest["warnings"] = list(dict.fromkeys(warns))
    except Exception as e:
        manifest.update({"status": "failed", "failed_step": step, "error": _err(e)})
        raise BridgeError(f"deliver_track stopped at '{step}': {_err(e)} "
                          f"(see {os.path.join(root, 'manifest.json')})") from e
    finally:
        with open(os.path.join(root, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
    return {"status": "complete", "folder": root, "manifest": os.path.join(root, "manifest.json"),
            "files": {k: os.path.basename(p) for k, p in files.items()},
            "summary": {k: manifest[k] for k in ("plate", "camera", "lens", "solve")},
            "cones": manifest["cones"]["names"], "warnings": manifest.get("warnings", [])}


@mcp.tool()
def export_pointcloud(project_root: str, shot: str, version: int = 1,
                      frame_step: int = 0, overwrite: bool = False) -> dict:
    """(Re)write track/vNNN/pointcloud.json for an existing complete delivery
    (deliver_track writes it already; use this for older deliveries).

    Opens the delivery's .sni (refuses if the open scene has unsaved changes),
    reads every solved camera tracker: world position, solve error, far flag and
    u,v as render-image pixels (camera.render_resolution, origin top-left) on the
    sampled frames, keyed by plate frame number. frame_step: 0 = auto (every
    frame unless the read would take > 60 s, then 5), N = every Nth frame plus
    first, middle and last; only sampled frames
    have 2D data (sampling.frames). Refuses an existing pointcloud.json unless
    overwrite=True. Updates only manifest files.pointcloud. Never saves the scene."""
    import json
    import re
    _refuse_if_crashing()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", shot or ""):
        raise BridgeError("shot must be a plain name (letters, digits, _ . -)")
    if version < 1:
        raise BridgeError("version must be >= 1")
    if frame_step < 0:
        raise BridgeError("frame_step must be >= 0 (0 = auto)")
    v = f"v{version:03d}"
    tdir = os.path.join(os.path.abspath(project_root), "shots", shot, "track", v)
    mpath = os.path.join(tdir, "manifest.json")
    if not os.path.isfile(mpath):
        raise BridgeError(f"no track delivery manifest at {mpath}; run deliver_track first")
    with open(mpath, encoding="utf-8") as f:
        man = json.load(f)
    if man.get("status") != "complete":
        raise BridgeError(f"track delivery {v} is not complete (status {man.get('status')!r})")
    if bridge.call(lambda h: h.HasChanged()):
        raise BridgeError("the open scene has unsaved changes; save it first "
                          "(export_pointcloud opens the delivered .sni)")
    out_path = os.path.join(tdir, "pointcloud.json")
    if os.path.exists(out_path) and not overwrite:
        raise BridgeError(f"{out_path} exists; pass overwrite=true to replace it")
    sni = os.path.join(tdir, man["files"]["sni"])
    op = open_scene(sni)
    if not op.get("opened"):
        raise BridgeError(f"could not open the delivered scene: {op}")
    frames = man["plate"]["frames"]
    size = man["camera"]["render_resolution"]
    pc = bridge.call(lambda h: _scene_pointcloud(h, frame_step, frames, size, shot, v))
    _write_json_atomic(out_path, pc)
    with open(mpath, encoding="utf-8") as f:
        man = json.load(f)
    man.setdefault("files", {})["pointcloud"] = "pointcloud.json"
    _write_json_atomic(mpath, man)
    out = {"written": True, "path": out_path, "trackers": len(pc["trackers"]),
           "sampling": {"step": pc["sampling"]["step"], "count": len(pc["sampling"]["frames"])},
           "image_size": pc["image_size"], "scene_file": op.get("scene_file")}
    if bridge.call(lambda h: h.HasChanged()):
        out["warning"] = "the scene reports unsaved changes after reading (nothing was saved)"
    return out


# ------------------------------------------------------------ Nuke comp (headless)

NUKE_EXE = os.environ.get("NUKE_EXE", r"L:\Apps\Nuke17.0v1\Nuke17.0.exe")
NUKE_BUILDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nuke_comp.py")
PNG_DISPLAY, PNG_VIEW = "sRGB - Display", "ACES 1.0 - SDR Video"


def _write_json_atomic(path: str, data: dict) -> None:
    import json
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _comp_paths(project_root: str, shot: str, track_version: int, comp_version: int) -> dict:
    import json
    tv, cv = f"v{track_version:03d}", f"v{comp_version:03d}"
    sroot = os.path.join(os.path.abspath(project_root), "shots", shot)
    tdir = os.path.join(sroot, "track", tv)
    mpath = os.path.join(tdir, "manifest.json")
    if not os.path.isfile(mpath):
        raise BridgeError(f"no track delivery manifest at {mpath}; run deliver_track first")
    man = json.load(open(mpath, encoding="utf-8"))
    if man.get("status") != "complete":
        raise BridgeError(f"track delivery {tv} is not complete (status {man.get('status')!r})")
    cdir = os.path.join(sroot, "comp", cv)
    kind = "undist" if man["lens"]["distorted"] else "plate"
    return {"manifest": man, "manifest_path": mpath, "track_dir": tdir, "comp_dir": cdir,
            "tv": tv, "cv": cv,
            "syntheyes_nk": os.path.join(tdir, man["files"]["nuke_nk"]),
            "comp_nk": os.path.join(cdir, f"{shot}_comp_{cv}.nk"),
            "png_first": os.path.join(tdir, "plates", f"{shot}_{kind}_{tv}.{man['plate']['frames'][0]}.png"),
            "png_path": os.path.join(tdir, "plates", f"{shot}_{kind}_{tv}.####.png"),
            "qc_path": os.path.join(cdir, "qc", f"{shot}_qc_{cv}.####.png"),
            "exr_path": os.path.join(cdir, "render", f"{shot}_comp_{cv}.####.exr"),
            "status": os.path.join(cdir, "_nuke_build_status.json"),
            "job": os.path.join(cdir, "_nuke_build_job.json")}


@mcp.tool()
def build_nuke_comp(project_root: str, shot: str, track_version: int = 1,
                    comp_version: int = 0, render_pngs: bool = True,
                    overwrite: bool = False, wait_s: float = 0.0) -> dict:
    """Step after deliver_track: build the v000 Nuke comp in a HEADLESS Nuke
    (never the artist's open session) and render the layout PNG plates.

    Reads shots/<shot>/track/vNNN/manifest.json (must be complete) and writes
      shots/<shot>/comp/v000/<shot>_comp_v000.nk   ACES 1.3 OCIO (studio config),
          EXR Read as ACES2065-1, the SynthEyes camera/lens tree, Root =
          render resolution, plate frames, 23.976 etc.; Write_comp_exr
          (ACES2065-1, final redistorted comp; NOT rendered), Write_layout_png,
          Write_qc_png
      shots/<shot>/comp/v000/qc/  3 QC frames: SynthEyes cubes over the
          undistorted plate
      shots/<shot>/track/vNNN/plates/<shot>_undist_vNNN.####.png  (or _plate_
          when there is no distortion): the layout background, render size,
          sRGB - Display / ACES 1.0 - SDR Video, 8 bit
    Runs in the background (about 3-4 s a frame at 3072x1620). Poll
    nuke_comp_status: it verifies everything (reopens the comp, counts and
    checks PNGs) and only then records the plates in the track manifest.
    wait_s > 0 polls here for up to that many seconds first."""
    import json
    import shutil
    import re
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", shot or ""):
        raise BridgeError("shot must be a plain name (letters, digits, _ . -)")
    if not os.path.isfile(NUKE_EXE):
        raise BridgeError(f"Nuke not found at {NUKE_EXE} (set NUKE_EXE)")
    p = _comp_paths(project_root, shot, track_version, comp_version)
    man = p["manifest"]
    if os.path.isfile(p["status"]):
        st = json.load(open(p["status"], encoding="utf-8"))
        if st.get("stage") not in ("done", "failed", "verified") and _pid_alive(int(st.get("pid") or 0)):
            raise BridgeError(f"a Nuke build is already running (pid {st['pid']}, stage "
                              f"{st.get('stage')}); poll nuke_comp_status")
    pngs = _seq_files(p["png_first"])
    if (os.path.exists(p["comp_nk"]) or pngs) and not overwrite:
        raise BridgeError(f"comp or plates exist ({os.path.basename(p['comp_nk'])}, "
                          f"{len(pngs)} PNGs); use a new comp_version or overwrite=true")
    if overwrite:
        for f in pngs:
            os.remove(f)
        shutil.rmtree(os.path.join(p["comp_dir"], "qc"), ignore_errors=True)
    os.makedirs(p["comp_dir"], exist_ok=True)
    # the manifest must never claim plates that are being re-rendered
    if man.get("layout_plates"):
        man["layout_plates"] = {"status": "rendering"}
        _write_json_atomic(p["manifest_path"], man)
    a, b = man["plate"]["frames"]
    w, h = man["camera"]["render_resolution"]
    fwd = lambda s: s.replace("\\", "/")
    note = (f"{shot} comp {p['cv']}  (built by SynthEyes MCP, headless)\n"
            f"plate: {man['plate']['sequence']}\n  ACES2065-1, {a}-{b}, {man['plate']['fps_ratio']} fps\n"
            f"camera/lens: SynthEyes track {p['tv']}"
            + (f", two-pass lens workflow, overscan {man['lens']['overscan']}x "
               f"({w}x{h})" if man["lens"]["distorted"] else ", no lens distortion")
            + "\nWrite_comp_exr = final comp (not rendered yet)")
    job = {"mode": "build", "shot": shot, "syntheyes_nk": fwd(p["syntheyes_nk"]),
           "format": [w, h], "frames": [a, b], "fps": man["plate"]["fps"],
           "comp_nk": fwd(p["comp_nk"]),
           "png_path": fwd(p["png_path"]), "qc_path": fwd(p["qc_path"]),
           "exr_path": fwd(p["exr_path"]), "qc_frames": [a, (a + b) // 2, b],
           "render_png": bool(render_pngs), "note": note, "status_file": fwd(p["status"])}
    _write_json_atomic(p["job"], job)
    _write_json_atomic(p["status"], {"mode": "build", "stage": "launching", "pid": 0,
                                     "started": time.time()})
    pid, detached = spawn_outside_job([NUKE_EXE, "-t", NUKE_BUILDER, p["job"]],
                                      p["comp_dir"], hidden=True)
    try:                                       # don't clobber the builder's own status
        cur = json.load(open(p["status"], encoding="utf-8"))
        if cur.get("stage") == "launching":
            _write_json_atomic(p["status"], dict(cur, pid=pid))
    except (OSError, ValueError):
        pass
    out = {"started": True, "pid": pid, "survives_server_exit": detached,
           "frames": [a, b], "render_size": [w, h], "nuke": NUKE_EXE,
           "next": "poll nuke_comp_status(project_root, shot) until state is complete"}
    if wait_s > 0:
        end = time.time() + wait_s
        while time.time() < end:
            time.sleep(5)
            st = nuke_comp_status(project_root, shot, track_version, comp_version)
            if st["state"] in ("complete", "failed"):
                return st
        out["note"] = f"still running after {wait_s:g} s"
    return out


def _nuke_verify(p: dict) -> dict:
    import json
    vjob = dict(json.load(open(p["job"], encoding="utf-8")), mode="verify",
                status_file=p["status"].replace("_status", "_verify").replace("\\", "/"))
    vjob_path = p["job"].replace("_job", "_verify_job")
    _write_json_atomic(vjob_path, vjob)
    if os.path.exists(vjob["status_file"]):
        os.remove(vjob["status_file"])
    # Launched like the build (WMI, outside the MCP job): MCP clients hand servers a
    # trimmed environment, and a Nuke started from it fails its RLM license check.
    pid, _ = spawn_outside_job([NUKE_EXE, "-t", NUKE_BUILDER, vjob_path], p["comp_dir"],
                               hidden=True)
    end = time.time() + 300
    while time.time() < end and _pid_alive(pid) and not os.path.isfile(vjob["status_file"]):
        time.sleep(0.5)
    for _ in range(20):                        # the file may land just as Nuke exits
        if os.path.isfile(vjob["status_file"]):
            break
        time.sleep(0.25)
    if not os.path.isfile(vjob["status_file"]):
        raise BridgeError("comp verify: the headless Nuke wrote no result (license? run "
                          f"'{NUKE_EXE} -t' by hand to see why)")
    st = json.load(open(vjob["status_file"], encoding="utf-8"))
    if st.get("stage") != "verified":
        raise BridgeError(f"comp verify failed: {st.get('error')}")
    return st["verify"]


@mcp.tool()
def nuke_comp_status(project_root: str, shot: str, track_version: int = 1,
                     comp_version: int = 0) -> dict:
    """Progress of build_nuke_comp. When Nuke has finished it verifies the
    result (reopens the comp headless: OCIO config, Root format/frames/fps,
    Read = ACES2065-1, node sizes, Write settings; PNG count, frame numbers,
    size, 8 bit) and only then records `layout_plates` in the track manifest
    and writes comp/vNNN/comp_manifest.json. state: running / complete / failed."""
    import json
    p = _comp_paths(project_root, shot, track_version, comp_version)
    man = p["manifest"]
    if not os.path.isfile(p["status"]):
        raise BridgeError("no Nuke build for this shot/version; run build_nuke_comp")
    st = json.load(open(p["status"], encoding="utf-8"))
    stage = st.get("stage")

    def mark_failed(err):
        if (man.get("layout_plates") or {}).get("status") == "rendering":
            man["layout_plates"] = {"status": "failed", "error": err}
            _write_json_atomic(p["manifest_path"], man)
        return {"state": "failed", "error": err}
    if stage == "failed":
        return dict(mark_failed(st.get("error")), trace=st.get("trace"))
    if stage != "done":
        if not _pid_alive(int(st.get("pid") or 0)) and time.time() - st.get("started", 0) > 20:
            return mark_failed(f"Nuke (pid {st.get('pid')}) exited during "
                               f"stage {stage!r} without finishing")
        return {"state": "running", "stage": stage, "frame": st.get("frame"),
                "done": st.get("done"), "total": st.get("total"),
                "elapsed_s": round(time.time() - st.get("started", time.time()))}
    job = json.load(open(p["job"], encoding="utf-8"))
    a, b = man["plate"]["frames"]
    w, h = man["camera"]["render_resolution"]
    pw, ph = man["plate"]["resolution"]
    bpid = int(st.get("pid") or 0)
    for _ in range(120):                       # let the build Nuke exit (license) first
        if not _pid_alive(bpid):
            break
        time.sleep(0.5)
    else:
        return {"state": "running", "stage": "finishing (Nuke still exiting)"}
    v = _nuke_verify(p)
    problems = []

    def want(label, got, exp):
        if got != exp:
            problems.append(f"{label}: {got!r}, expected {exp!r}")
    want("colour management", v["color_management"], "OCIO")
    if "aces-v1.3" not in (v["ocio_config"] or ""):
        problems.append(f"OCIO config {v['ocio_config']!r} is not ACES 1.3")
    want("Root format", v["format"], [w, h])
    want("Root frames", v["frames"], [a, b])
    if abs(v["fps"] - man["plate"]["fps"]) > 1e-3:
        problems.append(f"Root fps {v['fps']} vs plate {man['plate']['fps']}")
    want("Read colourspace", v["read_colorspace"], "ACES2065-1")
    want("final comp size", v["final"], [pw, ph])
    if man["lens"]["distorted"]:
        want("Undistort size", v["undistort"], [w, h])
        want("ScanlineRender size", v["scanline"], [w, h])
    wp = v["Write_layout_png"] or {}
    want("PNG write transform", [wp.get("transform"), wp.get("display"), wp.get("view"),
                                 wp.get("datatype")], ["display", PNG_DISPLAY, PNG_VIEW, "8 bit"])
    want("PNG write size", wp.get("size"), [w, h])
    we = v["Write_comp_exr"] or {}
    want("EXR write colourspace", we.get("colorspace"), "ACES2065-1")
    want("enabled writes [png, qc, exr]",
         [wp.get("disabled"), (v["Write_qc_png"] or {}).get("disabled"), we.get("disabled")],
         [True, True, False])
    want("SynthEyes cube merge disabled (clean final comp)", v.get("final_disabled"), True)
    rt = v.get("exr_roundtrip") or {}
    if not rt or rt.get("max_rel_diff", 1) > 2e-3 or rt["sizes"][0] != rt["sizes"][1]:
        problems.append(f"final EXR does not give back the plate: {rt}")
    pngs = _seq_files(p["png_first"]) if job["render_png"] else []
    if job["render_png"]:
        nums = sorted(int(os.path.basename(f).split(".")[-2]) for f in pngs)
        want("PNG frames", [len(nums), nums[0] if nums else None, nums[-1] if nums else None],
             [b - a + 1, a, b])
        for f in (pngs[:1] + pngs[-1:]):
            info = _png_info(f) or {}
            want(f"{os.path.basename(f)} size/depth",
                 [info.get("width"), info.get("height"), info.get("bit_depth")], [w, h, 8])
    qc = _seq_files(p["qc_path"].replace("####", str(a)))
    if len(qc) != 3:
        problems.append(f"{len(qc)} QC frames, expected 3")
    if problems:
        return dict(mark_failed("verification failed: " + "; ".join(problems)), verify=v)
    rel = lambda x: os.path.relpath(x, p["track_dir"]).replace("\\", "/")
    plates = {"status": "complete" if job["render_png"] else "not_rendered",
              "path": rel(p["png_path"]), "frames": [a, b], "count": len(pngs),
              "resolution": [w, h], "undistorted": bool(man["lens"]["distorted"]),
              "colorspace": f"{PNG_DISPLAY} / {PNG_VIEW} (OCIO {v['ocio_config']})",
              "bit_depth": 8, "source": "plate EXR (ACES2065-1) -> "
              + ("SynthEyes LensDistortion2 Undistort (two-pass overscan) -> " if
                 man["lens"]["distorted"] else "") + "display transform",
              "comp_nk": rel(p["comp_nk"]), "nuke": st.get("nuke")}
    man["layout_plates"] = plates
    _write_json_atomic(p["manifest_path"], man)
    comp_man = {"status": "complete", "shot": shot, "version": p["cv"], "nuke": st.get("nuke"),
                "ocio_config": v["ocio_config"], "comp_nk": os.path.basename(p["comp_nk"]),
                "track_manifest": os.path.relpath(p["manifest_path"], p["comp_dir"]).replace("\\", "/"),
                "root": {"format": v["format"], "frames": v["frames"], "fps": v["fps"]},
                "plate_read": {"file": v["read_file"], "colorspace": v["read_colorspace"]},
                "writes": {"Write_comp_exr": "final redistorted comp, ACES2065-1 EXR "
                           "16-bit half (not rendered)",
                           "Write_layout_png": "layout plates (rendered, see track manifest)",
                           "Write_qc_png": "QC: SynthEyes cubes over the undistorted plate"},
                "qc_frames": [os.path.basename(f) for f in qc],
                "opens_in": f"Nuke {st.get('nuke')} or later (its built-in OCIO config)"}
    _write_json_atomic(os.path.join(p["comp_dir"], "comp_manifest.json"), comp_man)
    return {"state": "complete", "comp_nk": p["comp_nk"], "layout_plates": plates,
            "qc": [os.path.join(os.path.dirname(p["qc_path"]), os.path.basename(f)) for f in qc],
            "verify": v}


# ------------------------------------------------------------ hand-off note

LAYOUT_SETUP_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "layout_setup_blender.py")


def _handoff_status(man: dict) -> tuple[str, list]:
    solve = man.get("solve", {})
    g = solve.get("grade") and solve or dict(solve, **_solve_grade(
        solve.get("rmserr_hpix"), solve.get("trackers_solved", 0), solve.get("trackers_total", 0)))
    warns = list(dict.fromkeys([w for w in (man.get("warnings") or []) + [g.get("warning")] if w]))
    if g["grade"] in ("fix", "unknown"):
        return "NOT LAYOUT QUALITY", warns
    return ("READY WITH WARNINGS" if warns else "READY"), warns


def _handoff_md(man: dict, comp: Optional[dict], status: str, warns: list, notes: str) -> str:
    import datetime
    sh, tv = man["shot"], man["version"]
    pl, cam, lens, solve = man["plate"], man["camera"], man["lens"], man["solve"]
    a, b = pl["frames"]
    w, h = cam["render_resolution"]
    pw, ph = pl["resolution"]
    lp = man["layout_plates"]
    files = man["files"]
    num, _, base = pl["fps_ratio"].partition("/")
    dist = lens["distorted"]
    grade = solve.get("grade") or _solve_grade(solve.get("rmserr_hpix"), solve.get("trackers_solved", 0),
                                               solve.get("trackers_total", 0))["grade"]
    cones = man.get("cones", {})
    focal = round(cam["focal_mm"], 3) if isinstance(cam.get("focal_mm"), (int, float)) else "?"
    L = []
    add = L.append
    add(f"# {sh} - tracking hand-off ({tv})")
    add("")
    add(f"**Status: {status}**  ")
    add(f"Written {datetime.datetime.now():%Y-%m-%d %H:%M} by the SynthEyes MCP. "
        "Machine-readable contract: `manifest.json` (same folder). All paths here are "
        "relative to this folder.")
    add("")
    if warns:
        add("## Warnings")
        add("")
        for x in warns:
            add(f"- {x}")
        add("")
    add("## Shot")
    add("")
    add("| | |")
    add("|---|---|")
    add(f"| Plate | `{pl['sequence']}` (EXR, ACES2065-1) |")
    add(f"| Frames | {a}-{b} ({b - a + 1} frames, plate numbering) |")
    add(f"| Frame rate | {pl['fps']:.6g} fps = `{pl['fps_ratio']}` |")
    add(f"| Plate size | {pw}x{ph} |")
    add(f"| Render / layout size | **{w}x{h}**" + (f" (overscan {lens['overscan']}x)" if dist else "")
        + " |")
    add(f"| Lens | " + (f"distorted; two-pass lens workflow: plates and camera are undistorted "
                        f"overscan, Nuke redistorts the CG" if dist else "no distortion solved")
        + " |")
    add(f"| Camera | `{cam.get('name') or '(first camera in the Alembic)'}`: focal "
        f"{focal} mm, sensor {cam['sensor_mm'][0]} x {round(cam['sensor_mm'][1], 3)} mm "
        f"(horizontal), FOV {cam.get('fov_deg', 0):.2f} deg |")
    add(f"| Solve | rmserr {solve['rmserr_hpix']:.3f} hpix, {solve['trackers_solved']}/"
        f"{solve['trackers_total']} trackers solved: **{grade}** "
        f"({solve.get('grade_rule') or _solve_grade(0, 1, 1)['grade_rule']}) |")
    add("")
    add("## Files")
    add("")
    add(f"- `{files['layout_abc']['path']}`: **use this**. Camera + {len(cones.get('names') or [])} "
        "cone markers (Alembic, Y-up; Blender converts on import).")
    add(f"- `{lp['path']}`: **camera background**, {lp['count']} PNGs {lp['frames'][0]}-"
        f"{lp['frames'][1]}, {lp['resolution'][0]}x{lp['resolution'][1]}"
        + (", undistorted overscan (same framing as the camera)" if dist else "") + ".")
    add("- `layout_setup_blender.py`: optional reference setup (below).")
    add(f"- `{files['nuke_nk']}`: SynthEyes Nuke export (camera" + (", LensDistortion" if dist else "")
        + ").")
    if comp:
        add(f"- `{lp.get('comp_nk')}`: Nuke start comp (v000).")
    add(f"- `{files['sni']}`: final SynthEyes scene."
        + (f" `{lens['prelens_sni']}`: scene before the lens workflow." if lens.get("prelens_sni") else ""))
    add(f"- `{files['blender_py']['path']}`: backup only, **don't use**: "
        + "; ".join(files["blender_py"].get("known_issues", [])) + ".")
    add("")
    add("## Blender setup")
    add("")
    add("Either run `layout_setup_blender.py` (adds and sets only; deletes nothing, saves "
        "nothing), or by hand:")
    add("")
    add(f"1. Output > Frame rate: **{num} / {base or 1}** (fps {num}, base {base or 1}). Alembic "
        "time is in seconds: at the wrong rate the camera drifts off the plate (3.7 px by "
        "mid-shot at 24 vs 23.976).")
    add(f"2. Frame range **{a}-{b}**.")
    add(f"3. Resolution **{w}x{h}**, 100%, pixel aspect 1."
        + (f" Render CG at this overscan size, never {pw}x{ph}: the Nuke comp redistorts it "
           "and crops to the plate." if dist else ""))
    add(f"4. File > Import > Alembic: `{files['layout_abc']['path']}`. Make its camera the "
        f"scene camera. Keep its lens/sensor: expect focal {focal} mm, sensor "
        f"width {cam['sensor_mm'][0]} mm.")
    add(f"5. Camera background: image sequence `{lp['path']}` with Start {a}, Offset {a - 1}, "
        f"Frames {b - a + 1}, Fit (scene frame N shows file N).")
    add("6. Scrub: every cone tip should stay on its feature in the background.")
    add("")
    add("## Scale, axes, markers")
    add("")
    hgt = cones.get("height")
    add("- Units are SynthEyes scene units: real-world only if the tracking artist set a "
        "coordinate system. Cones are 2.5% of the median camera distance tall"
        + (f" ({hgt:.4g} units)" if isinstance(hgt, (int, float)) else "")
        + ", which gives a feel for the scale.")
    add(f"- SynthEyes axis mode: {cam.get('syntheyes_axis')}; the Alembic is Y-up and Blender "
        "imports it Z-up.")
    add("- Cones (`cone_<tracker>`): tip on the solved 3D point, opening up the scene's up "
        "axis; chosen automatically as well-solved, long-lived and spread out. Markers only: "
        "the setup script puts them in `SynthEyes_cones` with render off.")
    if cones.get("picked"):
        add(f"- Cone trackers' median error {cones.get('median_error_hpix')} hpix.")
    add("")
    add("## Colour")
    add("")
    add(f"- Layout PNGs: {lp['colorspace']}, {lp.get('bit_depth', 8)} bit. Display-referred, "
        "for viewing and framing only, **not** lighting reference.")
    add("- Plate EXRs: ACES2065-1 (scene-linear). Use those for lighting or comp.")
    add("")
    if comp:
        add("## Nuke comp (v000)")
        add("")
        add(f"- `{lp.get('comp_nk')}`: OCIO `{comp.get('ocio_config')}`, Read = ACES2065-1, Root "
            f"{comp['root']['format'][0]}x{comp['root']['format'][1]}, {a}-{b}.")
        add("- `Write_comp_exr`: final output, ACES2065-1 EXR at plate size; not rendered. It is "
            "a clean plate until CG goes in (SynthEyes' cube merge is disabled).")
        add("- `Write_layout_png` / `Write_qc_png`: disabled after delivery.")
        add(f"- Opens in Nuke {comp.get('nuke')} or later; Nuke 16.1 needs the OCIO config "
            "switched (it ships the ocio-v2.3 variant).")
        add("")
    add("## Known issues")
    add("")
    add("- FBX camera exports import with the wrong focal length in Blender: use the Alembic.")
    add("- The SynthEyes Blender .py backup points at the distorted plate and starts at frame 1.")
    if dist:
        add("- Nuke vs SynthEyes undistort agree to ~0.15 px median (sub-pixel).")
    if notes:
        add("")
        add("## Notes from tracking")
        add("")
        add(notes.strip())
    add("")
    return "\n".join(L)


@mcp.tool()
def write_handoff(project_root: str, shot: str, track_version: int = 1,
                  comp_version: int = 0, notes: str = "", overwrite: bool = False) -> dict:
    """Last step: write shots/<shot>/track/vNNN/HANDOFF.md for the layout
    artist / Blender layout skill, plus layout_setup_blender.py (reference
    setup: fps, range, render size, imports the Alembic, PNG background with
    matching frame numbers; adds/sets only). Needs a complete deliver_track and
    complete layout PNGs (build_nuke_comp). The note's status is READY, READY
    WITH WARNINGS or NOT LAYOUT QUALITY (solve grade + manifest warnings).
    `notes`: free text from the tracking artist, added at the end. The
    manifest gets a `handoff` pointer last."""
    import json
    import shutil
    p = _comp_paths(project_root, shot, track_version, comp_version)
    man = p["manifest"]
    lp = man.get("layout_plates") or {}
    if lp.get("status") != "complete":
        raise BridgeError(f"layout PNG plates are not complete ({lp.get('status') or 'missing'}): "
                          "run build_nuke_comp and wait for nuke_comp_status = complete")
    out = os.path.join(p["track_dir"], "HANDOFF.md")
    if os.path.exists(out) and not overwrite:
        raise BridgeError(f"{out} exists; pass overwrite=true to rewrite it")
    cm = os.path.join(p["comp_dir"], "comp_manifest.json")
    comp = json.load(open(cm, encoding="utf-8")) if os.path.isfile(cm) else None
    status, warns = _handoff_status(man)
    text = _handoff_md(man, comp, status, warns, notes)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, out)
    shutil.copy2(LAYOUT_SETUP_SCRIPT, os.path.join(p["track_dir"], "layout_setup_blender.py"))
    man["handoff"] = {"note": "HANDOFF.md", "setup_script": "layout_setup_blender.py",
                      "status": status}
    _write_json_atomic(p["manifest_path"], man)
    return {"handoff": out, "status": status, "warnings": warns,
            "setup_script": os.path.join(p["track_dir"], "layout_setup_blender.py"),
            "lines": text.count("\n")}


@mcp.tool()
def export(export_type: str, export_file: str, options: Optional[dict] = None) -> dict:
    """Run an exporter and wait for the file to be written.

    export_type: the exporter's name exactly as in File > Export, which is the
    title on the first line of its script in the SynthEyes `scripts` folder
    (e.g. "Nuke (Current)", "Blender (Python)", "Alembic 1.5+", "Filmbox FBX",
    "Maya ASCII Updated", "Plain Camera Path"). export_file: full output path.

    options=None: quick path (File > Export Again) using the exporter's last
    settings, no dialog. options={...}: runs the exporter from its menu entry,
    fills its settings dialog by LABEL (the text next to each control, e.g.
    {"Timeline setup": "Match frames", "Use LensDistort node": true}), verifies
    each value reads back, then exports. Pass {} to export through the dialog
    with its current values. "Open the exported file", "Message at end" and
    "Export to clipboard?" are forced off unless you set them. An unknown label
    cancels the export and lists the labels. Without options, if `written` is
    false, check `popup`."""
    _refuse_if_crashing()
    if options is not None:
        if not os.path.isdir(os.path.dirname(os.path.abspath(export_file))):
            raise BridgeError("destination folder does not exist")
        return bridge.call(lambda h: _export_with_options(
            h, export_type, os.path.abspath(export_file), options))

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
