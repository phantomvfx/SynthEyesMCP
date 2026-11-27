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
                      "open_scene", "export", "disconnect", "close_syntheyes", "set_ui"]:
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

            # optional: real auto-track + solve on user-provided footage
            real = os.environ.get("SYN_TEST_PLATE")
            if real:
                err, v = await call(s, "new_scene_and_shot", path=real)
                check("real plate loads", not err, v)
                err, v = await call(s, "run_action", name="Summary/AUTO")
                check("auto-track starts without blocking", not err, v)
                done = False
                for _ in range(120):
                    await asyncio.sleep(1.0)
                    err, st = await call(s, "status")
                    if st["popup"].get("open") and any(c["name"] == "&No" for c in st["popup"]["children"]):
                        await call(s, "popup_click", control="no")
                        continue
                    err, sm = await call(s, "scene_summary")
                    if sm["counts"]["trackers"] > 0 and all(o["solved"] for o in sm["objects"] if o["camera"]) \
                            and not st["popup"].get("open"):
                        done = True
                        break
                check("auto-track + solve finished with trackers", done, sm)
                err, tl = await call(s, "list_objects", kind="trackers", object="Camera01",
                                     attrs=["isSolved", "error", "wvec"], limit=5)
                check("solved trackers have 3D positions", not err and tl["total"] > 10 and
                      all(it["isSolved"] == 1.0 and len(it["wvec"]) == 3 for it in tl["items"]), tl)
                err, fr = await call(s, "get_attr_frames", kind="camera", name="Camera01", attr="trans",
                                     start=0, end=10, step=5)
                check("solved camera path readable per frame", not err and len(fr["values"]) == 3
                      and fr["values"][0]["_type"] == "XFM", fr)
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
            check("status reports truthfully after loss", not err2 and isinstance(st.get("connected"), bool), st)
            err3, v3 = await call(s, "scene_summary")
            check("recovers: relaunches and answers", not err3 and "shots" in v3, v3)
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
