"""Exploratory: do the calc* flags take? solve distortion with a fixed (not known) lens; find the image-prep output path."""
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
bad = [t for t in trs if t.Get('isSolved') == 1.0 and t.Get('errorHpix') > %(cut)s] + [t for t in trs if t.Get('isSolved') != 1.0]
for t in bad: hlev.Delete(t)
len(cam.Trackers())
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
async def attrs(s, names):
    return {a: (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1] for a in names}
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            log("defaults:", await attrs(s, ["lensType", "calcDistortion", "calcCubic", "calcQuartic", "calcCenter", "lensHasDistortion"]))
            await call(s, "set_attr", kind="camera", name="Camera01", attr="lensMode", value=0)
            await call(s, "set_attr", kind="camera", name="Camera01", attr="fov", value=65.0)
            await call(s, "run_action", name="Summary/AUTO"); await wait_idle(s)
            for cut in (3.0, 2.0):
                await call(s, "run_python", undo_title="prune", code=PRUNE % {"cut": cut})
                await call(s, "run_action", name="Any/Go!"); await wait_idle(s)
            log("pruned:", await attrs(s, ["rmserr", "fov"]))
            for mode in (1, 1):
                e, v = await call(s, "set_attr", kind="camera", name="Camera01", attr="lensMode", value=mode)
                for a in ("calcDistortion", "calcCubic"):
                    e, v = await call(s, "set_attr", kind="camera", name="Camera01", attr=a, value=1.0)
                    log("set", a, "->", e, v)
                break
            log("flags now:", await attrs(s, ["lensMode", "calcDistortion", "calcCubic", "calcBits"]))
            await call(s, "run_action", name="Any/Go!"); await wait_idle(s)
            log("fixed lens + distortion:", await attrs(s, ["rmserr", "fov", "distortion", "cubic", "lensHasDistortion", "isFOVSolved"]))
            for f in ["Sequence", "Prep", "Preproc", "Save", "Undist", "Lens", "Output", "Render"]:
                _, la = await call(s, "list_actions", filter=f, limit=60)
                log(f"[{f}] {la['total_matches']}:", la["actions"][:40])
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
