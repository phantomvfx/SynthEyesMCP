"""End-to-end test through the real MCP stdio protocol.

Launches server.py exactly as Claude would (separate process, stdio), then
drives it with the official MCP client. Catches what in-process calls cannot:
stdout pollution of the JSON-RPC channel, threading, and lifecycle problems.

Run:  .venv\\Scripts\\python.exe tests\\test_e2e.py
Requires SynthEyes Pro installed (it launches and closes real instances).
"""
import asyncio
import json
import os
import subprocess
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "plate", "plate.0001.png")
if not os.path.exists(PLATE):  # fresh clone: tests/data is git-ignored
    sys.path.insert(0, HERE)
    import make_footage
    make_footage.main(os.path.dirname(PLATE))

fails = []


def check(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        fails.append(label)


def syn_pids():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SynthEyes64.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    return [l.split(",")[1].strip('"') for l in out.splitlines() if "SynthEyes64" in l]


async def call(session, tool, **args):
    r = await session.call_tool(tool, args)
    text = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try:
        data = json.loads(text)
    except Exception:
        data = text
    return r.isError, data


async def nuke_comp_checks(s, proj, shot, distorted):
    """Headless Nuke comp + PNG plates for a finished delivery (SYN_TEST_NUKE=1)."""
    tag = "distorted" if distorted else "undistorted"
    err, v = await call(s, "write_handoff", project_root=proj, shot=shot)
    check(f"handoff ({tag}): refused before the PNG plates exist", err and "build_nuke_comp" in str(v), v)
    err, v = await call(s, "build_nuke_comp", project_root=proj, shot=shot)
    check(f"nuke comp ({tag}): build starts in the background", not err and v.get("started"), v)
    st = {}
    for _ in range(240):                                  # up to 20 min
        await asyncio.sleep(5)
        err, st = await call(s, "nuke_comp_status", project_root=proj, shot=shot)
        if err or st.get("state") != "running":
            break
    check(f"nuke comp ({tag}): verified complete", not err and st.get("state") == "complete", st)
    vdir = os.path.join(proj, "shots", shot, "track", "v001")
    man = json.load(open(os.path.join(vdir, "manifest.json")))
    lp = man.get("layout_plates") or {}
    a, b = man["plate"]["frames"]
    check(f"nuke comp ({tag}): manifest records all PNG plates at render size",
          lp.get("status") == "complete" and lp.get("count") == b - a + 1
          and lp.get("resolution") == man["camera"]["render_resolution"]
          and lp.get("undistorted") is distorted and "ACES 1.0 - SDR Video" in lp.get("colorspace", ""), lp)
    cm = os.path.join(proj, "shots", shot, "comp", "v000", "comp_manifest.json")
    check(f"nuke comp ({tag}): comp .nk and comp manifest exist",
          os.path.isfile(cm) and os.path.isfile(os.path.join(os.path.dirname(cm), f"{shot}_comp_v000.nk")))
    err, v = await call(s, "build_nuke_comp", project_root=proj, shot=shot)
    check(f"nuke comp ({tag}): refuses to rebuild without overwrite", err and "overwrite" in str(v), v)
    err, v = await call(s, "write_handoff", project_root=proj, shot=shot, notes="e2e note")
    note = os.path.join(vdir, "HANDOFF.md")
    text = open(note, encoding="utf-8").read() if os.path.isfile(note) else ""
    grade = man["solve"].get("grade")
    exp = "NOT LAYOUT QUALITY" if grade in ("fix", "unknown") else ("READY WITH WARNINGS"
                                                                    if man.get("warnings") else "READY")
    check(f"handoff ({tag}): note + setup script written, status follows the solve grade",
          not err and v.get("status") == exp and f"**Status: {exp}**" in text
          and os.path.isfile(os.path.join(vdir, "layout_setup_blender.py")), (v, grade))
    check(f"handoff ({tag}): note has fps, range, render size, background and notes",
          man["plate"]["fps_ratio"] in text and f"{a}-{b}" in text
          and "{}x{}".format(*man["camera"]["render_resolution"]) in text
          and lp["path"] in text and "e2e note" in text)
    m2 = json.load(open(os.path.join(vdir, "manifest.json")))
    check(f"handoff ({tag}): manifest points to it", (m2.get("handoff") or {}).get("note") == "HANDOFF.md", m2.get("handoff"))
    err, v = await call(s, "write_handoff", project_root=proj, shot=shot)
    check(f"handoff ({tag}): refuses to overwrite", err and "overwrite" in str(v), v)


async def pointcloud_checks(s, proj, shot, tag):
    """pointcloud.json written by deliver_track, and export_pointcloud's guards."""
    vdir = os.path.join(proj, "shots", shot, "track", "v001")
    man = json.load(open(os.path.join(vdir, "manifest.json")))
    pp = os.path.join(vdir, "pointcloud.json")
    pc = json.load(open(pp)) if os.path.isfile(pp) else {}
    check(f"pointcloud ({tag}): written, manifest points to it",
          bool(pc) and man["files"].get("pointcloud") == "pointcloud.json", man["files"])
    if not pc:
        return
    a, b = man["plate"]["frames"]
    check(f"pointcloud ({tag}): image_size is the render resolution, frames are the plate's",
          pc["image_size"] == man["camera"]["render_resolution"] and pc["frames"] == [a, b],
          (pc["image_size"], pc["frames"]))
    sampled = set(pc["sampling"]["frames"])
    check(f"pointcloud ({tag}): every uv key is a sampled plate frame, pixels inside the image",
          pc["trackers"] and all(a <= int(k) <= b and int(k) in sampled
                                 and 0 <= x <= pc["image_size"][0] and 0 <= y <= pc["image_size"][1]
                                 for t in pc["trackers"] for k, (x, y) in t["uv"].items()),
          len(pc["trackers"]))
    cone = man["cones"]["names"][0][len("cone_"):]
    err, w = await call(s, "run_python", code="[x for x in hlev.Cameras()[0].Trackers() "
                        f"if x.Get('nm') == {cone!r}][0].Get('wvec')")
    w = w.get("result") if isinstance(w, dict) else w
    t = next((t for t in pc["trackers"] if t["name"] == cone), None)
    check(f"pointcloud ({tag}): a cone tracker's pos is its live wvec",
          not err and t is not None and max(abs(p - q) for p, q in zip(t["pos"], w)) < 1e-6, (t and t["pos"], w))
    err, st = await call(s, "status")
    check(f"pointcloud ({tag}): delivery leaves no unsaved changes", st.get("unsaved_changes") is False, st)
    # export_pointcloud: rewrite on a clean scene, then the guards
    err, v = await call(s, "export_pointcloud", project_root=proj, shot=shot, overwrite=True)
    pc2 = json.load(open(pp)) if os.path.isfile(pp) else {}
    check(f"export_pointcloud ({tag}): rewrites the same trackers and frames, no unsaved changes",
          not err and "warning" not in v and len(pc2.get("trackers", [])) == len(pc["trackers"])
          and pc2["sampling"] == pc["sampling"], v)
    err, v = await call(s, "set_attr", kind="tracker", attr="nm", value=cone + "_dirty", name=cone,
                        object=man["camera"]["name"], undo_title="e2e dirty for pointcloud")
    err2, st = await call(s, "status")
    check(f"export_pointcloud ({tag}): set_attr dirtied the scene",
          not err and st.get("unsaved_changes") is True, (v, st))
    err, v = await call(s, "export_pointcloud", project_root=proj, shot=shot, overwrite=True)
    check(f"export_pointcloud ({tag}): refuses with unsaved changes", err and "unsaved changes" in str(v), v)
    await call(s, "run_python", code="hlev.Undo()\nhlev.ClearChanged()")
    err, st = await call(s, "status")
    err, v = await call(s, "export_pointcloud", project_root=proj, shot=shot)
    check(f"export_pointcloud ({tag}): refuses to overwrite (scene clean)",
          st.get("unsaved_changes") is False and err and "overwrite" in str(v), (st, v))


async def main():
    assert not syn_pids(), "close SynthEyes before running this test"
    params = StdioServerParameters(
        command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
        args=[os.path.join(ROOT, "server.py")], cwd=os.path.expanduser("~"))
    async with stdio_client(params) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            tools = [t.name for t in (await s.list_tools()).tools]
            for t in ["status", "launch", "scene_summary", "list_objects", "get_attr",
                      "get_attr_frames", "set_attr", "list_actions", "run_action",
                      "popup_info", "popup_click", "run_python", "new_scene_and_shot",
                      "open_scene", "export", "disconnect", "close_syntheyes", "set_ui",
                      "save_scene", "prune_trackers", "set_dialog_value",
                      "save_image_sequence", "add_layout_cones", "export_layout_alembic",
                      "lens_state", "apply_lens_workflow", "deliver_track",
                      "build_nuke_comp", "nuke_comp_status", "write_handoff",
                      "export_pointcloud"]:
                check(f"tool registered: {t}", t in tools)

            err, st = await call(s, "status")
            check("status before launch: not connected, no launch", not err and st["connected"] is False and not syn_pids(), st)

            err, ss = await call(s, "new_scene_and_shot", path=PLATE)
            check("new_scene_and_shot auto-launches", not err and "shot" in ss, ss)
            check("exactly one SynthEyes running", len(syn_pids()) == 1, syn_pids())

            err, st = await call(s, "status")
            check("status connected + version", not err and st["connected"] and str(st["version"]).startswith("2026"), st)
            check("anim range 0-23", st.get("anim_range") == [0, 23], st)

            err, sm = await call(s, "scene_summary")
            check("scene_summary shot 320x180x24", not err and sm["shots"][0]["size"] == [320.0, 180.0] and sm["shots"][0]["length"] == 24.0, sm)

            err, cams = await call(s, "list_objects", kind="cameras")
            check("list_objects cameras", not err and cams["total"] == 1 and cams["items"][0]["nm"] == "Camera01", cams)

            # run_python: print must come back in stdout, not corrupt the protocol
            err, rp = await call(s, "run_python", code="print('hello from syn'); 1+2")
            check("run_python stdout captured", not err and rp.get("stdout") == "hello from syn\n" and rp.get("result") == 3, rp)

            err, rp = await call(s, "run_python", undo_title="e2e make tracker", code=(
                "cam = hlev.Cameras()[0]\n"
                "t = hlev.CreateNewTracker(cam)\n"
                "t.nm = 'E2E_T1'\n"
                "t.nm"))
            check("run_python in undo block creates tracker", not err and rp.get("result") == "E2E_T1", rp)

            err, rp = await call(s, "run_python", code="hlev.Begin(); 7")
            check("stray undo block cancelled", not err and "warning" in rp and rp.get("result") == 7, rp)
            err, rp = await call(s, "run_python", code="hlev.InUndo()")
            check("undo balanced afterwards", not err and rp.get("result") == 0, rp)

            err, rp = await call(s, "run_python", code="raise ValueError('boom')")
            check("run_python error reported not fatal", not err and "ValueError" in rp.get("error", ""), rp)
            err, rp = await call(s, "run_python", code="x_persist = 41")
            err, rp = await call(s, "run_python", code="x_persist + 1")
            check("run_python namespace persists", rp.get("result") == 42, rp)

            # typed tools on that tracker
            err, v = await call(s, "set_attr", kind="tracker", name="E2E_T1", object="Camera01", attr="nm", value="E2E_T2")
            check("set_attr renames tracker", not err and v.get("now") == "E2E_T2", v)
            err, v = await call(s, "get_attr", kind="tracker", name="E2E_T2", object="Camera01", attr="isEnabled")
            check("get_attr tracker", not err and v in (0, 1, 0.0, 1.0), v)
            err, tl = await call(s, "list_objects", kind="trackers", object="Camera01")
            check("list trackers on camera", not err and tl["total"] == 1 and tl["items"][0]["nm"] == "E2E_T2", tl)
            # prune_trackers (no solve needed: fresh trackers are unsolved)
            await call(s, "run_python", undo_title="e2e prune setup",
                       code="cam = hlev.Cameras()[0]\nfor _ in range(7): hlev.CreateNewTracker(cam)\nlen(cam.Trackers())")
            err, v = await call(s, "prune_trackers", max_error_hpix=1.0, include_unsolved=False)
            check("prune: unsolved ignored when include_unsolved=False",
                  not err and v["trackers_total"] == 8 and v["deleted"] == 0 and v["unsolved"] == 0, v)
            err, v = await call(s, "prune_trackers", max_error_hpix=1.0, dry_run=False)
            check("prune: refuses to wipe > max_fraction, deletes nothing",
                  not err and v["deleted"] == 0 and "refused" in v and v["unsolved"] == 8, v)
            err, v = await call(s, "prune_trackers", max_error_hpix=1.0, max_fraction=1.0)
            check("prune: dry run reports but deletes nothing",
                  not err and v.get("dry_run") is True and v["would_delete"] == 8 and v["deleted"] == 0, v)
            err, tl = await call(s, "list_objects", kind="trackers", object="Camera01")
            check("prune: dry run / refusal left all 8 trackers", not err and tl["total"] == 8, tl)
            err, v = await call(s, "prune_trackers", max_error_hpix=1.0, max_fraction=1.0, dry_run=False)
            check("prune: real delete removes unsolved trackers",
                  not err and v["deleted"] == 8 and v["trackers_left"] == 0, v)
            err, v = await call(s, "prune_trackers", max_error_hpix=1.0, max_fraction=2.0)
            check("prune: bad max_fraction is an error", err, v)
            err, v = await call(s, "prune_trackers", max_error_hpix=1.0, object="NoSuchCam")
            check("prune: unknown object is an error", err, v)
            err, rp = await call(s, "run_python", code="hlev.Undo(); len(hlev.Cameras()[0].Trackers())")
            check("prune delete is one undo step (Ctrl+Z restores trackers)", not err and rp.get("result") == 8, rp)
            err, tl = await call(s, "list_objects", kind="trackers", object="Camera01")
            check("trackers listable after undo", not err and tl["total"] == 8, tl)

            err, fr = await call(s, "get_attr_frames", kind="camera", name="Camera01", attr="fov", start=0, end=23, step=5)
            check("get_attr_frames", not err and fr["frames"] == [0, 5, 10, 15, 20] and len(fr["values"]) == 5, fr)
            err, v = await call(s, "set_attr", kind="tracker", name="nope", object="Camera01", attr="nm", value="x")
            check("set_attr on missing tracker is an error", err, v)
            err, v = await call(s, "set_attr", kind="camera", name="Camera01", attr="fov", value=[1, 2, 3, 4, 5])
            check("bad value type is an error, server survives", err, v)
            err, st = await call(s, "status")
            check("still connected after errors", not err and st["connected"], st)
            check("unsaved flag set after edits", st.get("unsaved_changes") is True, st)

            # actions / popup
            err, la = await call(s, "list_actions", filter="Summary/AUTO")
            check("list_actions finds Summary/AUTO", not err and "Summary/AUTO" in la["actions"], la)
            err, v = await call(s, "run_action", name="No/Such/Action")
            check("unknown action is an error", err, v)
            err, pi = await call(s, "popup_info")
            check("popup_info: none open", not err and pi.get("open") is False, pi)
            err, v = await call(s, "set_ui", frame=5, room="Solver")
            check("set_ui", not err and v == {"room": "Solver", "frame": 5}, v)

            # real dialog round trip: File>New on a dirty scene asks to save
            err, v = await call(s, "run_action", name="New")
            check("run_action New reports the save prompt", not err and v["popup"].get("open") is True
                  and any("save" in c["name"].lower() for c in v["popup"]["children"]), v)
            err, v = await call(s, "popup_click", control="nonexistent")
            check("popup_click unknown button is an error listing buttons", err and "Cancel" in str(v), v)
            err, v = await call(s, "popup_click", control="cancel")
            check("popup_click 'cancel' (case/&-insensitive) closes it", not err and v["popup"].get("open") is False, v)
            err, st = await call(s, "status")
            check("scene intact after cancel", not err and st["unsaved_changes"] is True and st["popup"]["open"] is False, st)

            # silent save
            import tempfile
            out = os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_save.sni")
            if os.path.exists(out):
                os.remove(out)
            err, v = await call(s, "save_scene", path=out)
            check("save_scene writes a file and clears dirty flag",
                  not err and v.get("saved") is True and os.path.getsize(out) > 1000, v)
            err, st = await call(s, "status")
            check("unsaved flag cleared after save", st["unsaved_changes"] is False and st["scene_file"] == out, st)
            err, v = await call(s, "save_scene", path=out)
            check("re-save to own current file allowed", not err and v.get("saved") is True, v)
            other = os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_other.sni")
            open(other, "wb").write(b"x")
            err, v = await call(s, "save_scene", path=other)
            check("refuses to clobber a different existing file", err and "overwrite" in str(v), v)
            check("other file untouched", open(other, "rb").read() == b"x")
            err, v = await call(s, "save_scene", path=os.path.join(tempfile.gettempdir(), "x.txt"))
            check("rejects non-.sni path", err, v)
            os.remove(other)
            os.remove(out)

            # set_dialog_value + SynthEyes' own dialog classes (Butt/REdit/Chekr)
            err, v = await call(s, "set_dialog_value", control=1, value=1)
            check("set_dialog_value without a popup is an error", err, v)
            err, v = await call(s, "run_action", name="Summary/Lens workflow")
            check("Lens workflow dialog opens", not err and v["popup"].get("title") == "Advanced Lens Workflow", v)
            kids = {c["id"]: c for c in v["popup"]["children"]}
            check("popup_info reports enabled flags and Butt/Chekr/REdit classes",
                  kids[1]["class"] == "Butt" and kids[1001]["class"] == "Chekr" and kids[1008]["class"] == "REdit"
                  and "enabled" in kids[1], list(kids.items())[:4])
            err, v = await call(s, "set_dialog_value", control=1008, value=7)
            check("set_dialog_value REdit by id reads back", not err and v["now"] == "7", v)
            err, v = await call(s, "set_dialog_value", control="Margin", value="9")
            check("set_dialog_value finds the control after a text label", not err and v["now"] == "9"
                  and v["control"]["id"] == 1008, v)
            was = kids[1001]["name"] and None
            err, v1 = await call(s, "set_dialog_value", control=1006, value=True)
            err, v2 = await call(s, "set_dialog_value", control=1006, value=False)
            check("set_dialog_value toggles a checkbox both ways",
                  not err and v1["now"] is True and v2["now"] is False, (v1, v2))
            err, v = await call(s, "set_dialog_value", control="no such thing", value=1)
            check("set_dialog_value unknown control lists settable ones", err and "settable" in str(v), v)
            err, v = await call(s, "set_dialog_value", control=1, value=1)
            check("set_dialog_value refuses buttons", err, v)
            err, v = await call(s, "popup_click", control="Cancel")
            check("popup_click works on Butt controls and waits for close",
                  not err and v["popup"].get("open") is False, v)

            # save_image_sequence -> PNGs (synthetic plate, 24 frames 320x180)
            seq_dir = tempfile.mkdtemp(prefix="syn_mcp_seq_")
            first = os.path.join(seq_dir, "out", "shot_undist.1001.png")
            err, v = await call(s, "save_image_sequence", first_frame=os.path.join(seq_dir, "x.txt"))
            check("save_image_sequence rejects a non-image extension", err, v)
            err, v = await call(s, "save_image_sequence", first_frame=os.path.join(seq_dir, "nonumber.png"))
            check("save_image_sequence needs a frame number in the name", err, v)
            await call(s, "set_ui", room="Solver")
            err, v = await call(s, "save_image_sequence", first_frame=first, timeout_s=120)
            check("save_image_sequence writes all frames as PNG",
                  not err and v.get("finished") is True and v["written"] == 24 and v["expected_frames"] == 24
                  and v["png"]["width"] == 320 and v["png"]["height"] == 180, v)
            names = sorted(os.listdir(os.path.dirname(first))) if os.path.isdir(os.path.dirname(first)) else ["", ""]
            check("frame numbering follows the typed first frame (1001..1024)",
                  names[0] == "shot_undist.1001.png" and names[-1] == "shot_undist.1024.png", names[:2] + names[-1:])
            err, st = await call(s, "status")
            check("save_image_sequence restores the UI room (was Solver)", st.get("room") == "Solver", st.get("room"))
            err, v = await call(s, "run_action", name="Summary/Lens workflow")
            check("run_action Summary/* switches to Summary room and says so", not err and v.get("switched_room") == {"from": "Solver", "to": "Summary"}, v)
            await call(s, "popup_click", control="Cancel")
            err, st = await call(s, "status")
            check("no dialog left open after save_image_sequence", not err and st["popup"].get("open") is False, st["popup"])
            err, v = await call(s, "save_image_sequence", first_frame=first)
            check("save_image_sequence refuses to overwrite existing frames", err and "overwrite" in str(v), v)
            err, v = await call(s, "save_image_sequence", first_frame=first, overwrite=True, timeout_s=120)
            check("save_image_sequence overwrite=True re-renders", not err and v.get("finished") is True and v["written"] == 24, v)
            import shutil
            shutil.rmtree(seq_dir, ignore_errors=True)

            # export(options=...) through the exporter's own settings dialog
            exp_dir = tempfile.mkdtemp(prefix="syn_mcp_exp_")
            nk = os.path.join(exp_dir, "shot.nk")
            err, v = await call(s, "export", export_type="Nuke (Current)", export_file=nk,
                                options={"Timeline setup": "Entire shot", "Starting frame#": 1001})
            check("export(options) fills the dialog by label and writes the file",
                  not err and v.get("written") is True and os.path.getsize(nk) > 500
                  and v["options"].get("Timeline setup") == "Entire shot", v)
            check("export(options) forces 'Open the exported file' off",
                  not err and v["options"].get("Open the exported file") is False, v.get("options") if not err else v)
            txt = open(nk, encoding="utf-8", errors="replace").read() if os.path.exists(nk) else ""
            check("Nuke export honours Starting frame# 1001", "first_frame 1001" in txt,
                  [l.strip() for l in txt.splitlines() if "_frame" in l][:4])
            err, v = await call(s, "export", export_type="Nuke (Current)",
                                export_file=os.path.join(exp_dir, "b.nk"), options={"No such option": 1})
            check("export(options) unknown label is an error listing labels",
                  err and "Timeline setup" in str(v), v)
            err, st = await call(s, "status")
            check("unknown label cancels the dialog (nothing left open)",
                  not err and st["popup"].get("open") is False and not os.path.exists(os.path.join(exp_dir, "b.nk")),
                  st.get("popup"))
            # bad value on an EXISTING file: passes the "Confirm Save As" prompt,
            # cancels the dialog, and the previous file survives (SynthEyes deletes it)
            prev = open(nk, "rb").read() if os.path.exists(nk) else b""
            err, v = await call(s, "export", export_type="Nuke (Current)", export_file=nk,
                                options={"Timeline setup": "No such value"})
            check("export(options) bad dropdown value is an error listing choices",
                  err and "Match frames" in str(v), v)
            err, st = await call(s, "status")
            check("bad value cancels the dialog too (nothing left open)",
                  not err and st["popup"].get("open") is False, st.get("popup"))
            check("cancelled export leaves the previous file intact",
                  prev and os.path.exists(nk) and open(nk, "rb").read() == prev)
            err, v = await call(s, "export", export_type="Nuke (Current)", export_file=nk,
                                options={"Timeline setup": "Entire shot"})
            check("export(options) overwrites an existing file (Confirm Save As answered)",
                  not err and v.get("written") is True, v)
            err, v = await call(s, "export", export_type="No Such Exporter",
                                export_file=os.path.join(exp_dir, "c.nk"), options={})
            check("export(options) unknown exporter is an error", err, v)
            shutil.rmtree(exp_dir, ignore_errors=True)

            # open_scene verifies what got loaded
            err, v = await call(s, "open_scene", path=os.path.join(exp_dir, "missing.sni"))
            check("open_scene on a missing file is an error", err and "no such file" in str(v), v)

            # add_layout_cones argument / state errors (synthetic scene: nothing solved)
            err, v = await call(s, "add_layout_cones")
            check("cones: no solved trackers is an error", err and "no solved trackers" in str(v), v)
            err, v = await call(s, "add_layout_cones", segments=2)
            check("cones: segments out of range is an error", err and "segments" in str(v), v)
            err, v = await call(s, "add_layout_cones", trackers=["NoSuchTracker"])
            check("cones: unknown tracker name is an error", err and "NoSuchTracker" in str(v), v)
            err, v = await call(s, "export_layout_alembic", export_file=os.path.join(tempfile.gettempdir(), "x.fbx"))
            check("layout alembic: must be .abc", err and ".abc" in str(v), v)
            err, v = await call(s, "export_layout_alembic",
                                export_file=os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_layout0.abc"))
            check("layout alembic: no solved trackers is an error (nothing written)",
                  err and "no solved trackers" in str(v)
                  and not os.path.exists(os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_layout0.abc")), v)
            # lens workflow / delivery guards on an unsolved, undistorted scene
            err, v = await call(s, "lens_state")
            check("lens_state reports no distortion, no prep change",
                  not err and v["solver_distortion"] is False and v["prep_changed"] is False, v)
            pre = os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_prelens.sni")
            if os.path.exists(pre):
                os.remove(pre)
            err, v = await call(s, "apply_lens_workflow", save_before=pre)
            check("apply_lens_workflow refuses without solver distortion (nothing saved)",
                  err and "no lens distortion" in str(v) and not os.path.exists(pre), v)
            proj0 = tempfile.mkdtemp(prefix="syn_mcp_e2e_proj0_")
            err, v = await call(s, "deliver_track", project_root=proj0, shot="bad name")
            check("deliver_track rejects a shot name with spaces", err and "plain name" in str(v), v)
            err, v = await call(s, "deliver_track", project_root=proj0, shot="sh010")
            check("deliver_track refuses an unsolved camera", err and "not solved" in str(v), v)
            shutil.rmtree(proj0, ignore_errors=True)

            # optional: real auto-track + solve on user-provided footage
            real = os.environ.get("SYN_TEST_PLATE")
            if real:
                err, v = await call(s, "new_scene_and_shot", path=real)
                check("real plate loads", not err, v)
                err, v = await call(s, "run_action", name="Summary/AUTO")
                check("auto-track starts without blocking", not err, v)
                done = False
                lingering = 0
                for _ in range(120):
                    await asyncio.sleep(1.0)
                    err, st = await call(s, "status")
                    if st["popup"].get("open") and any(c["name"] == "&No" for c in st["popup"]["children"]):
                        await call(s, "popup_click", control="no")
                        continue
                    # solver log titled "Cancelled" sometimes waits for OK (solve already applied)
                    lingering = lingering + 1 if st["popup"].get("title") == "Cancelled" else 0
                    if lingering >= 5:
                        await call(s, "popup_click", control="OK")
                        lingering = 0
                        continue
                    err, sm = await call(s, "scene_summary")
                    if sm["counts"]["trackers"] > 0 and all(o["solved"] for o in sm["objects"] if o["camera"]) \
                            and not st["popup"].get("open"):
                        done = True
                        break
                check("auto-track + solve finished with trackers", done, sm)
                err, tl = await call(s, "list_objects", kind="trackers", object="Camera01",
                                     attrs=["isSolved", "error", "wvec"], limit=5)
                solved = [it for it in tl["items"] if it["isSolved"] == 1.0]
                check("solved trackers have 3D positions", not err and tl["total"] > 10 and solved
                      and all(len(it["wvec"]) == 3 and any(it["wvec"]) for it in solved), tl)
                # prune_trackers on a real solve: impossible threshold finds nothing; real
                # threshold dry-run reports counts consistent with list_objects
                err, v = await call(s, "prune_trackers", max_error_hpix=1e9, include_unsolved=False)
                check("prune on real solve: nothing over an absurd threshold",
                      not err and v["over_threshold"] == 0 and v["deleted"] == 0, v)
                err, v = await call(s, "prune_trackers", max_error_hpix=0.5, max_fraction=1.0)
                err2, tl2 = await call(s, "list_objects", kind="trackers", object="Camera01",
                                       attrs=["isSolved", "errorHpix"], limit=500)
                expect_hi = sum(1 for it in tl2["items"] if it["isSolved"] == 1.0 and it["errorHpix"] > 0.5)
                check("prune dry-run count matches errorHpix listing",
                      not err and v["over_threshold"] == expect_hi and v["trackers_total"] == tl2["total"]
                      and v["deleted"] == 0 and v["worst"] == sorted(v["worst"], key=lambda r: -r["errorHpix"]), (v, expect_hi))
                err, fr = await call(s, "get_attr_frames", kind="camera", name="Camera01", attr="trans",
                                     start=0, end=10, step=5)
                check("solved camera path readable per frame", not err and len(fr["values"]) == 3
                      and fr["values"][0]["_type"] == "XFM", fr)
                # layout cones on the real solve
                n_solved = sum(1 for it in tl2["items"] if it["isSolved"] == 1.0)
                err, v = await call(s, "add_layout_cones", count=0)
                check("cones: one per solved tracker, auto size > 0",
                      not err and v["added"] == n_solved and v["height"] > 0 and v["removed_old"] == 0, (v, n_solved))
                errs = sorted(it["errorHpix"] for it in tl2["items"] if it["isSolved"] == 1.0)
                thr = errs[len(errs) // 2]                      # median of this solve
                keep = sum(1 for e in errs if e <= thr)
                err, v2 = await call(s, "add_layout_cones", max_error_hpix=thr, count=0)
                check("cones: replace removes the earlier set and filters by error",
                      not err and v2["removed_old"] == n_solved and v2["added"] == keep, (v2, keep, thr))
                if err:
                    v2 = {"added": -1}
                check("cones: replace lists the removed mesh names",
                      not err and len(v2.get("removed_names", [])) == min(50, n_solved)
                      and all(n.startswith("cone_") for n in v2["removed_names"]), v2)
                count_cones = "len([m for m in hlev.Meshes() if m.Get('nm').startswith('cone_')])"
                err, u = await call(s, "run_python", code=f"hlev.Undo()\n{count_cones}")
                check("cones: the replace is ONE undo step (Undo brings back the first set)",
                      not err and u["result"] == n_solved, u)
                err, u = await call(s, "run_python", code=f"hlev.Redo()\n{count_cones}")
                check("cones: Redo re-applies it", not err and u["result"] == v2["added"], u)
                err, mv = await call(s, "run_python", code="[m.Get('nm') for m in hlev.Meshes()]")
                cones = [n for n in mv["result"] if n.startswith("cone_")]
                check("cones: meshes in the scene match", len(cones) == v2["added"], len(cones))
                err, mv = await call(s, "run_python",
                                     code="m=[m for m in hlev.Meshes() if m.Get('nm').startswith('cone_')][0]\n"
                                          "t=hlev.Cameras()[0].Trackers()\n"
                                          "w=[x for x in t if 'cone_'+x.Get('nm')==m.Get('nm')][0].Get('wvec')\n"
                                          "[m.Get('trans').Pos(), w, m.Get('nVertex'), m.Get('nFace')]")
                pos, w, nv, nf = mv["result"]
                check("cones: pivot sits on the tracker's solved point, closed 12-seg cone",
                      max(abs(a - b) for a, b in zip(pos, w)) < 1e-6 and nv == 14 and nf == 24, mv["result"])
                abc = os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_cones.abc")
                err, v = await call(s, "export", export_type="Alembic 1.5+", export_file=abc, options={})
                check("cones go out with the Alembic export",
                      not err and v.get("written") and open(abc, "rb").read().count(b"cone_") >= len(cones), v)
                os.remove(abc)
                # the layout hand-off: no cones in the scene -> it picks 12 itself
                await call(s, "run_python", undo_title="e2e drop cones",
                           code="[hlev.Delete(m) for m in list(hlev.Meshes()) if m.Get('nm').startswith('cone_')]")
                lay = os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_layout.abc")
                if os.path.exists(lay):
                    os.remove(lay)
                err, v = await call(s, "export_layout_alembic", export_file=lay)
                check("layout alembic: auto-adds 12 cones and writes the file",
                      not err and v.get("written") is True and len(v["cones"]) == 12
                      and v["cones_added"]["added"] == 12 and len(v["cones_added"]["picked"]) == 12, v)
                check("layout alembic: picked cones are the better-solved half",
                      not err and max(p["errorHpix"] for p in v["cones_added"]["picked"]) <= thr + 1e-3,
                      (v if err else v.get("cones_added"), thr))
                if not err:
                    med_pick = sorted(p["errorHpix"] for p in v["cones_added"]["picked"])[6]
                    check("layout alembic: warns exactly when the picked points are poor (> 1 hpix)",
                          ("warning" in v) == (med_pick > 1.0), (med_pick, v.get("warning")))
                check("layout alembic: tracker export flags restored, fps reported",
                      not err and v["restored"] is True and v["hidden_during_export"]["trackers"] == tl2["total"]
                      and isinstance(v.get("fps"), float), v)
                data = open(lay, "rb").read() if os.path.exists(lay) else b""
                check("layout alembic: no projection screen or chisels in the file",
                      b"Screen" not in data and b"hisel" not in data)
                err, v = await call(s, "export_layout_alembic", export_file=lay)
                check("layout alembic: refuses to overwrite without overwrite=true", err and "overwrite" in str(v), v)
                os.remove(lay)
                # exports: exporter names are the File>Export titles
                for typ, fn in [("Plain Camera Path", "cam.txt"), ("Nuke (Current)", "shot.nk")]:
                    ep = os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_" + fn)
                    if os.path.exists(ep):
                        os.remove(ep)
                    err, v = await call(s, "export", export_type=typ, export_file=ep)
                    check(f"export {typ!r} writes a file", not err and v.get("written") is True
                          and os.path.getsize(ep) > 500, v)
                    os.remove(ep)
                err, v = await call(s, "export", export_type="No Such Exporter",
                                    export_file=os.path.join(tempfile.gettempdir(), "syn_mcp_e2e_bad.txt"))
                check("unknown exporter reports written=false with the dialog",
                      not err and v.get("written") is False and v["popup"].get("open") is True, v)
                err, v = await call(s, "popup_click", control="ok")
                check("unknown-exporter dialog dismissed", not err and v["popup"].get("open") is False, v)
                # the tracking delivery folder
                proj = tempfile.mkdtemp(prefix="syn_mcp_e2e_proj_")
                err, ls = await call(s, "lens_state")
                err, v = await call(s, "deliver_track", project_root=proj, shot="sh010")
                if ls.get("solver_distortion"):
                    check("deliver_track refuses while the solver holds distortion, names apply_lens_workflow",
                          err and "apply_lens_workflow" in str(v), v)
                else:
                    vdir = os.path.join(proj, "shots", "sh010", "track", "v001")
                    man = json.load(open(os.path.join(vdir, "manifest.json"))) if not err else {}
                    check("deliver_track writes a complete delivery",
                          not err and man.get("status") == "complete" and all(
                              os.path.getsize(os.path.join(vdir, p)) > 200 for p in (
                                  man["files"]["sni"], man["files"]["layout_abc"]["path"],
                                  man["files"]["nuke_nk"], man["files"]["blender_py"]["path"])), v)
                    check("delivery manifest: undistorted, plate resolution, fps, 12 cones",
                          not err and man["lens"]["distorted"] is False
                          and man["camera"]["render_resolution"] == man["plate"]["resolution"]
                          and isinstance(man["plate"]["fps"], float) and len(man["cones"]["names"]) == 12
                          and man["camera"]["focal_mm"] and man["plate"]["frames"][0] is not None, man)
                    check("delivery manifest: camera name and a solve grade",
                          not err and man["camera"].get("name") and man["solve"].get("grade")
                          in ("good", "review", "fix")
                          and (man["solve"]["grade"] == "good") == ("warning" not in man["solve"]), man.get("solve"))
                    if not err:
                        await pointcloud_checks(s, proj, "sh010", "undistorted")
                    err, v = await call(s, "deliver_track", project_root=proj, shot="sh010")
                    check("deliver_track refuses a non-empty version folder", err and "already has files" in str(v), v)
                    err, v = await call(s, "build_nuke_comp", project_root=proj, shot="nosuchshot")
                    check("build_nuke_comp needs a track delivery", err and "deliver_track" in str(v), v)
                    if os.environ.get("SYN_TEST_NUKE"):
                        await nuke_comp_checks(s, proj, "sh010", distorted=False)
                shutil.rmtree(proj, ignore_errors=True)

            # optional: distorted path on a COPY of a solved .sni with solver distortion
            lens_src = os.environ.get("SYN_TEST_LENS_SNI")
            if lens_src:
                lproj = tempfile.mkdtemp(prefix="syn_mcp_e2e_lens_")
                lsni = os.path.join(lproj, "input.sni")
                shutil.copy2(lens_src, lsni)
                await call(s, "run_python", code="hlev.ClearChanged()")
                err, v = await call(s, "open_scene", path=lsni)
                check("lens: scene opens", not err and v.get("opened"), v)
                err, ls = await call(s, "lens_state")
                check("lens: solver holds distortion before", not err and ls["solver_distortion"] is True, ls)
                err, v = await call(s, "deliver_track", project_root=lproj, shot="sh020")
                check("lens: deliver_track refuses, names apply_lens_workflow",
                      err and "apply_lens_workflow" in str(v), v)
                vdir = os.path.join(lproj, "shots", "sh020", "track", "v001")
                os.makedirs(vdir)
                pre = os.path.join(vdir, "sh020_track_v001_prelens.sni")
                err, v = await call(s, "apply_lens_workflow", save_before=pre)
                check("lens: two-pass applied (bigger output, no solver distortion, same rmserr)",
                      not err and v["after"]["solver_distortion"] is False
                      and v["after"]["output_resolution"][0] > v["before"]["output_resolution"][0]
                      and v["after"]["rmserr"] == v["before"]["rmserr"]
                      and v["scene_file"].endswith("sh020_track_v001.sni"), v)
                pre_mtime = os.path.getmtime(pre) if os.path.exists(pre) else None
                err, v = await call(s, "apply_lens_workflow", save_before=pre, overwrite=True)
                check("lens: refuses to run twice", err and "must not run twice" in str(v), v)
                err, v = await call(s, "save_scene")
                check("lens: a plain save goes to the renamed scene, not the backup",
                      not err and v.get("path", "").endswith("sh020_track_v001.sni")
                      and os.path.getmtime(pre) == pre_mtime, v)
                err, v = await call(s, "deliver_track", project_root=lproj, shot="sh020", overwrite=True)
                man = json.load(open(os.path.join(vdir, "manifest.json"))) if not err else {}
                check("lens: delivery complete, distorted, overscan render size, prelens kept",
                      not err and man["status"] == "complete" and man["lens"]["distorted"] is True
                      and man["camera"]["render_resolution"][0] > man["plate"]["resolution"][0]
                      and man["lens"]["prelens_sni"] == "sh020_track_v001_prelens.sni"
                      and man["lens"]["nuke"].startswith("nuke .nk holds LensDistortion2")
                      and len(man["cones"]["picked"]) == 12, man or v)
                if not err:
                    await pointcloud_checks(s, lproj, "sh020", "distorted")
                if os.environ.get("SYN_TEST_NUKE") and not err:
                    await nuke_comp_checks(s, lproj, "sh020", distorted=True)
                err, v = await call(s, "open_scene", path=pre)
                err, v = await call(s, "lens_state")
                check("lens: the backup still holds the pre-lens solve",
                      not err and v["solver_distortion"] is True and v["prep_changed"] is False, v)
                shutil.rmtree(lproj, ignore_errors=True)

            # refuse to quit with unsaved changes (dirty the scene again first)
            await call(s, "run_python", undo_title="e2e dirty", code="hlev.CreateNewTracker(hlev.Cameras()[0])")
            err, st = await call(s, "status")
            check("scene dirty again before close test", st["unsaved_changes"] is True, st)
            err, v = await call(s, "close_syntheyes")
            check("close refuses with unsaved changes", err, v)
            check("SynthEyes still running after refusal", len(syn_pids()) == 1)

            # connection loss + recovery: kill SynthEyes behind the server's back
            subprocess.run(["taskkill", "/F", "/IM", "SynthEyes64.exe"], capture_output=True)
            time.sleep(1.5)
            t0 = time.time()
            err, v = await call(s, "scene_summary")
            check("call after SynthEyes killed fails fast with a clear error",
                  err and time.time() - t0 < 20 and ("lost" in str(v) or "closed" in str(v)), (err, v))
            err2, st = await call(s, "status")
            check("status reports truthfully after loss",
                  not err2 and st.get("connected") is False and "exited unexpectedly" in str(st.get("lost")), st)
            err3, v3 = await call(s, "scene_summary")
            check("after a crash, tools refuse instead of auto-launching an empty SynthEyes",
                  err3 and "call `launch`" in str(v3), v3)
            r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SynthEyes64.exe"], capture_output=True, text=True)
            check("no SynthEyes was started behind our back", "SynthEyes64.exe" not in r.stdout)
            err4, v4 = await call(s, "launch")
            check("explicit launch recovers and reports the lost instance",
                  not err4 and v4.get("connected") is True and "exited" in str(v4.get("previous_instance")), v4)
            err3, v3 = await call(s, "scene_summary")
            check("recovers: answers after launch", not err3 and "shots" in v3, v3)
            check("one SynthEyes after recovery", len(syn_pids()) == 1, syn_pids())

            err, v = await call(s, "close_syntheyes", discard_changes=True)
            check("close_syntheyes(discard)", not err, v)
            time.sleep(2.5)
            check("no SynthEyes left running", not syn_pids(), syn_pids())

    time.sleep(1)
    check("still no SynthEyes after client exit", not syn_pids(), syn_pids())
    print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
