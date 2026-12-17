"""Exploratory: solve ADVANCED lens parameters (Std. Radial-4th) and read them via LensParam."""
import asyncio, json, os, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
T0 = time.time()
log = lambda *a: print(f"[{time.time()-T0:6.1f}s]", *a, flush=True)
PRUNE = """
cam = hlev.Cameras()[0]
trs = cam.Trackers()
bad = [t for t in trs if t.Get('isSolved') == 1.0 and t.Get('errorHpix') > %(cut)s] + [t for t in trs if t.Get('isSolved') != 1.0]
for t in bad: hlev.Delete(t)
len(cam.Trackers())
"""
PARAMS = """
c = hlev.Cameras()[0]
n = int(c.Call('LensNParam'))
[(i, c.Call('LensParamName', i), c.Call('LensParam', i), c.Get('lensmode%d' % i)) for i in range(1, n + 1)] + [('typeName', c.Get('lensTypeName'))]
"""
async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: return r.isError, json.loads(t)
    except Exception: return r.isError, t
async def wait_idle(s):
    for _ in range(200):
        await asyncio.sleep(1.5)
        _, st = await call(s, "status")
        pop = st["popup"]
        if pop.get("open") and any(c["name"] == "&No" for c in pop["children"]):
            await call(s, "popup_click", control="no"); continue
        if not pop.get("open"): return True
async def cam(s, a): return (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1]
async def params(s, label):
    _, rp = await call(s, "run_python", code=PARAMS)
    log(label, "rmserr", await cam(s, "rmserr"), "fov", await cam(s, "fov"), "\n   params:", rp.get("result"), rp.get("error", ""))
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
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
            await params(s, "baseline (fov 65 known)")
            # fixed FOV (solved) + calculate every advanced lens parameter
            await call(s, "set_attr", kind="camera", name="Camera01", attr="lensMode", value=1)
            _, rp = await call(s, "run_python", undo_title="calc lens params",
                               code="c=hlev.Cameras()[0]\nn=int(c.Call('LensNParam'))\nfor i in range(1,n+1): c.Set('lensmode%d'%i, 1)\nn")
            log("enabled calc on", rp)
            await call(s, "run_action", name="Any/Go!"); await wait_idle(s)
            await params(s, "fixed FOV + all lens params calculated")
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
