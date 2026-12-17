"""Exploratory: read the solver log from the dialog; try a known (fixed) FOV."""
import asyncio, json, os, statistics, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
T0 = time.time()
log = lambda *a: print(f"[{time.time()-T0:6.1f}s]", *a, flush=True)

READ_LISTS = """
w = hlev.Popup()
out = {}
if w.IsValid():
    out['title'] = w.Name()
    for c in w.BreadthFirst()[1:]:
        if c.Class() in ('Lister', 'ListBox', 'SysListView32'):
            try:
                n = c.OptionCount()
                out[c.Class()] = [c.OptionText(i) for i in range(min(n, 60))]
            except Exception as e:
                out[c.Class()] = 'ERR ' + repr(e)
out
"""


async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try:
        return r.isError, json.loads(t)
    except Exception:
        return r.isError, t


async def wait_idle(s, label, grab=False):
    grabbed = False
    for _ in range(150):
        await asyncio.sleep(1.5)
        _, st = await call(s, "status")
        pop = st["popup"]
        if pop.get("open") and any(c["name"] == "&No" for c in pop["children"]):
            await call(s, "popup_click", control="no"); continue
        if pop.get("open") and grab and not grabbed and any(c["class"] == "Lister" for c in pop["children"]):
            _, rp = await call(s, "run_python", code=READ_LISTS)
            log(label, "dialog", pop["title"], "->", json.dumps(rp.get("result"))[:1500], rp.get("error", ""))
            grabbed = True
        if not pop.get("open"):
            return True
    return False


async def qc(s, label):
    cam = {a: (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1]
           for a in ["rmserr", "fov", "fl", "mode", "lensMode"]}
    _, tl = await call(s, "list_objects", kind="trackers", object="Camera01", limit=500, attrs=["isSolved", "errorHpix"])
    eh = sorted(t["errorHpix"] for t in tl["items"] if isinstance(t["errorHpix"], (int, float)) and t["isSolved"] == 1.0)
    uns = sum(1 for t in tl["items"] if t["isSolved"] != 1.0)
    log(f"QC[{label}] {cam} trackers={tl['total']} unsolved={uns} errorHpix med/p90/max="
        f"{statistics.median(eh):.2f}/{eh[int(len(eh)*.9)]:.2f}/{eh[-1]:.2f} >1.0:{sum(1 for x in eh if x>1.0)}")


async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
                              args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            # Known lens BEFORE solving: ~35 mm on a 24.892 mm back plate => ~39 deg
            for attr, val in [("lensMode", 0), ("fov", 39.0)]:
                e, v = await call(s, "set_attr", kind="camera", name="Camera01", attr=attr, value=val, undo_title="MCP: known lens")
                log("set", attr, val, "->", e, v)
            await call(s, "run_action", name="Summary/AUTO")
            ok = await wait_idle(s, "AUTO(known fov)", grab=True)
            log("done:", ok)
            await qc(s, "known FOV 39")
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
