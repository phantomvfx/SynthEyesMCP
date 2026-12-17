"""Exploratory: FOV sweep on the already-tracked plate, then prune worst trackers and re-solve."""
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
vals = sorted(r[0] for r in rows)
cut = max(%(floor)s, vals[int(len(vals) * %(q)s)])
bad = [t for e, t in rows if e > cut]
unsolved = [t for t in trs if t.Get('isSolved') != 1.0]
for t in bad + unsolved:
    hlev.Delete(t)
{'cut': cut, 'deleted': len(bad) + len(unsolved), 'left': len(trs) - len(bad) - len(unsolved)}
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


async def qc(s, label):
    cam = {a: (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1] for a in ["rmserr", "fov"]}
    _, tl = await call(s, "list_objects", kind="trackers", object="Camera01", limit=500, attrs=["isSolved", "errorHpix"])
    eh = sorted(t["errorHpix"] for t in tl["items"] if isinstance(t["errorHpix"], (int, float)) and t["isSolved"] == 1.0)
    uns = sum(1 for t in tl["items"] if t["isSolved"] != 1.0)
    log(f"QC[{label}] rmserr={cam['rmserr']:.2f} fov={cam['fov']:.1f} trackers={tl['total']} unsolved={uns} "
        f"med/p90/max={statistics.median(eh):.2f}/{eh[int(len(eh)*.9)]:.2f}/{eh[-1]:.2f}")
    return cam["rmserr"]


async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
                              args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            await call(s, "set_attr", kind="camera", name="Camera01", attr="lensMode", value=0)
            await call(s, "set_attr", kind="camera", name="Camera01", attr="fov", value=39.0)
            await call(s, "run_action", name="Summary/AUTO"); await wait_idle(s)
            await qc(s, "auto fov39")

            best = (1e9, None)
            for fov in [20, 28, 50, 65]:
                await call(s, "set_attr", kind="camera", name="Camera01", attr="fov", value=float(fov))
                await call(s, "run_action", name="Any/Go!"); await wait_idle(s)
                r = await qc(s, f"fov{fov}")
                best = min(best, (r, fov))
            log("best sweep:", best)

            await call(s, "set_attr", kind="camera", name="Camera01", attr="fov", value=float(best[1]))
            for i, (floor, q) in enumerate([(3.0, 0.75), (2.0, 0.85), (1.5, 0.9)]):
                e, v = await call(s, "run_python", undo_title="MCP: prune", code=PRUNE % {"floor": floor, "q": q})
                log("prune", i, e, json.dumps(v)[:200])
                await call(s, "run_action", name="Any/Go!"); await wait_idle(s)
                await qc(s, f"after prune {i}")
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
