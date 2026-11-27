"""Lifecycle test: SynthEyes must outlive the MCP server, and the next server
must reattach to it (same PID, same unsaved scene) instead of launching a
second instance.

Covers: client exits normally; server process tree hard-killed; stale session
file; clean shutdown via close_syntheyes. Run:
    .venv\\Scripts\\python.exe tests\\test_lifecycle.py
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
STATE = os.path.join(os.environ.get("LOCALAPPDATA", ""), "SynthEyesMCP", "session.json")
fails = []


def check(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        fails.append(label)


def syn_pids():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SynthEyes64.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    return [int(l.split(",")[1].strip('"')) for l in out.splitlines() if "SynthEyes64" in l]


def server_pids():
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*SynthEyesMCP*server.py*' } | "
          "ForEach-Object { $_.ProcessId }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout
    return [int(x) for x in out.split()]


async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try:
        return r.isError, json.loads(t)
    except Exception:
        return r.isError, t


def params():
    return StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
                                 args=[os.path.join(ROOT, "server.py")])


async def main():
    assert not syn_pids(), "close SynthEyes before running"
    assert not server_pids(), "stop other SynthEyes MCP servers before running"
    if os.path.exists(STATE):
        os.remove(STATE)

    # ---- A: launch, dirty the scene, client exits normally ---------------
    async with stdio_client(params()) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "new_scene_and_shot", path=PLATE)
            await call(s, "run_python", undo_title="lifecycle dirty",
                       code="hlev.CreateNewTracker(hlev.Cameras()[0])")
            e, st = await call(s, "status")
            pid = st["pid"]
            check("A: launched and dirty", st["connected"] and st["unsaved_changes"] and pid in syn_pids(), st)
            check("A: session file written", os.path.exists(STATE))
    t0 = time.time()
    await asyncio.sleep(1.5)
    check("A: server process gone after client exit", not server_pids(), server_pids())
    check("A: SynthEyes survived client exit (same pid)", syn_pids() == [pid], (pid, syn_pids()))
    check("A: SynthEyes is not holding our stdio (we got here promptly)", time.time() - t0 < 10)

    # ---- B: new server reattaches; then server tree is hard-killed -------
    async with stdio_client(params()) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, st = await call(s, "status")
            check("B: status reattaches to same pid, no launch",
                  not e and st["connected"] and st["pid"] == pid and syn_pids() == [pid], (st, syn_pids()))
            e, sm = await call(s, "scene_summary")
            check("B: scene and unsaved tracker preserved",
                  not e and sm["counts"]["trackers"] == 1 and sm["unsaved_changes"] is True, sm)
            e, v = await call(s, "set_attr", kind="tracker", name="Tracker1", object="Camera01",
                              attr="nm", value="Survivor")
            check("B: can edit after reattach", not e and v.get("now") == "Survivor", v)
            spids = server_pids()
            check("B: found server pid(s)", len(spids) >= 1, spids)
            for sp in spids:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(sp)], capture_output=True)
            await asyncio.sleep(1.5)
            check("B: SynthEyes survived hard kill of server tree", syn_pids() == [pid], (pid, syn_pids()))
        # exiting the context after the server was killed may raise: ignore
    await asyncio.sleep(0.5)

    # ---- C: another server reattaches again; stale file handling ----------
    async with stdio_client(params()) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, sm = await call(s, "scene_summary")   # not status: tool call auto-attaches
            check("C: tool call reattaches (no second instance), edit survived",
                  not e and syn_pids() == [pid] and sm["counts"]["trackers"] == 1, (sm, syn_pids()))
            e, v = await call(s, "get_attr", kind="tracker", name="Survivor", object="Camera01", attr="nm")
            check("C: renamed tracker visible", not e and v == "Survivor", v)
            e, v = await call(s, "close_syntheyes", discard_changes=True)
            check("C: close_syntheyes", not e, v)
            await asyncio.sleep(2.5)
            check("C: SynthEyes gone, session file removed", not syn_pids() and not os.path.exists(STATE),
                  (syn_pids(), os.path.exists(STATE)))

    # ---- D: stale session file must not break or hang anything ------------
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump({"pid": 4, "port": 59999, "pin": "stale", "exe": "x"}, f)   # pid 4 = System
    async with stdio_client(params()) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, st = await call(s, "status")
            check("D: stale session ignored (not connected, no crash, no launch)",
                  not e and st["connected"] is False and not syn_pids(), st)
            check("D: stale file cleared", not os.path.exists(STATE))

    print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
