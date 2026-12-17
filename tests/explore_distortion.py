"""Exploratory: does the rooftop plate have measurable lens distortion? What does the
'Write Undistortion Sequence' dialog look like?"""
import asyncio, json, os, statistics, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
T0 = time.time()
log = lambda *a: print(f"[{time.time()-T0:6.1f}s]", *a, flush=True)

PRUNE = """
cam = hlev.Cameras()[0]
trs = cam.Trackers()
rows = [(t.Get('errorHpix'), t) for t in trs if t.Get('isSolved') == 1.0]
bad = [t for e, t in rows if e > %(cut)s] + [t for t in trs if t.Get('isSolved') != 1.0]
for t in bad: hlev.Delete(t)
len(cam.Trackers())
"""
DUMP = """
w = hlev.Popup()
out = []
if w.IsValid():
    out.append(['TITLE', w.Name(), w.Class()])
    for c in w.BreadthFirst()[1:100]:
        row = [c.Class(), c.Name(), c.ID()]
        out.append(row)
out
"""


async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try:
        return r.isError, json.loads(t)
    except Exception:
        return r.isError, t


async def wait_idle(s):
    for _ in range(200):
        await asyncio.sleep(1.5)
        _, st = await call(s, "status")
        pop = st["popup"]
        if pop.get("open") and any(c["name"] == "&No" for c in pop["children"]):
            await call(s, "popup_click", control="no"); continue
        if not pop.get("open"):
            return True
    return False


async def cam_attrs(s, names):
    return {a: (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1] for a in names}


async def qc(s, label):
    cam = await cam_attrs(s, ["rmserr", "fov", "distortion", "cubic", "quartic", "lensHasDistortion", "lensType"])
    _, tl = await call(s, "list_objects", kind="trackers", object="Camera01", limit=500, attrs=["isSolved", "errorHpix"])
    eh = sorted(t["errorHpix"] for t in tl["items"] if t["isSolved"] == 1.0)
    log(f"QC[{label}] {cam} n={tl['total']} med/p90={statistics.median(eh):.2f}/{eh[int(len(eh)*.9)]:.2f}")


async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
                              args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            await call(s, "set_attr", kind="camera", name="Camera01", attr="lensMode", value=0)
            await call(s, "set_attr", kind="camera", name="Camera01", attr="fov", value=65.0)
            await call(s, "run_action", name="Summary/AUTO"); await wait_idle(s)
            for cut in (3.0, 2.0):
                await call(s, "run_python", undo_title="prune", code=PRUNE % {"cut": cut})
                await call(s, "run_action", name="Any/Go!"); await wait_idle(s)
            await qc(s, "baseline, no distortion solve")

            for attrs in [["calcDistortion"], ["calcDistortion", "calcCubic"]]:
                for a in ("calcDistortion", "calcCubic", "calcQuartic"):
                    e, v = await call(s, "set_attr", kind="camera", name="Camera01", attr=a, value=1.0 if a in attrs else 0.0)
                    if e: log("set", a, "->", v)
                await call(s, "run_action", name="Any/Go!"); await wait_idle(s)
                await qc(s, "solve " + "+".join(attrs))

            _, la = await call(s, "list_actions", filter="ndistort", limit=40)
            log("actions *ndistort*:", la["actions"])
            _, la = await call(s, "list_actions", filter="Write", limit=60)
            log("actions *Write*:", [a for a in la["actions"] if "ist" in a or "equence" in a or "mage" in a])

            e, v = await call(s, "run_action", name="Write Undistortion Sequence")
            log("Write Undistortion Sequence ->", e, json.dumps(v)[:300])
            await asyncio.sleep(2)
            _, rp = await call(s, "run_python", code=DUMP)
            log("dialog:", json.dumps(rp.get("result"))[:2500], rp.get("error", ""))
            await call(s, "popup_click", control="cancel")
            _, st = await call(s, "status"); log("after cancel popup:", st["popup"].get("open"), st["popup"].get("title"))
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
