"""Exploratory/dev: full pipeline on the EXR plate -> solve, estimate lens, Lens workflow (undistort), PNG sequence.
NOTE: the lens here is a weak estimate (see skill); output is a pipeline test, not a delivery."""
import asyncio, json, os, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
OUT = os.path.join(HERE, "data", "out"); os.makedirs(OUT, exist_ok=True)
SNI = os.path.join(OUT, "exr_lenstest_v001.sni")
FIRST = os.path.join(OUT, "undistorted_png", "exr_undist.1001.png")
T0 = time.time()
def log(*a): print(f"[{time.time()-T0:6.1f}s]", *a, flush=True)
async def call(s, tool, quiet=False, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 900)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    if not quiet or r.isError: log(f"{tool} {({k: x for k, x in a.items() if k != 'code'})} -> err={r.isError} {json.dumps(v)[:500]}")
    return r.isError, v
async def wait_idle(s):
    for _ in range(300):
        await asyncio.sleep(1.5)
        _, st = await call(s, "status", quiet=True)
        pop = st["popup"]
        if pop.get("open") and any(c["name"] == "&No" for c in pop["children"]):
            await call(s, "popup_click", control="no"); continue
        if not pop.get("open"): return
PARAMS = """
c = hlev.Cameras()[0]
n = int(c.Call('LensNParam'))
[(c.Call('LensParamName', i), round(c.Call('LensParam', i), 5)) for i in range(1, n + 1)]
"""
async def cam(s, a): return (await call(s, "get_attr", quiet=True, kind="camera", name="Camera01", attr=a))[1]
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            await call(s, "set_attr", kind="camera", name="Camera01", attr="lensMode", value=0)
            await call(s, "set_attr", kind="camera", name="Camera01", attr="fov", value=65.0)
            await call(s, "run_action", name="Summary/AUTO", quiet=True); await wait_idle(s)
            for cut in (3.0, 2.0):
                await call(s, "prune_trackers", max_error_hpix=cut, dry_run=False, max_fraction=0.4)
                await call(s, "run_action", name="Any/Go!", quiet=True); await wait_idle(s)
            log("pruned solve rmserr", await cam(s, "rmserr"))
            await call(s, "set_attr", kind="camera", name="Camera01", attr="lensMode", value=1)
            await call(s, "run_python", undo_title="calc lens params", quiet=True,
                       code="c=hlev.Cameras()[0]\nfor i in range(1,int(c.Call('LensNParam'))+1): c.Set('lensmode%d'%i, 1)")
            await call(s, "run_action", name="Any/Go!", quiet=True); await wait_idle(s)
            _, rp = await call(s, "run_python", quiet=True, code=PARAMS)
            log("lens solved: rmserr", await cam(s, "rmserr"), "fov", await cam(s, "fov"), "params", rp.get("result"))
            await call(s, "save_scene", path=SNI, overwrite=True)

            e, v = await call(s, "run_action", name="Summary/Lens workflow")
            for c in v["popup"]["children"]:
                if c["class"] in ("Chekr", "REdit"): print("     ", c)
            for cid, want in ((1001, True), (1002, False), (1003, False), (1004, False), (1005, True)):
                await call(s, "set_dialog_value", control=cid, value=want)
            e, v = await call(s, "popup_click", control="OK")
            await asyncio.sleep(2)
            _, pi = await call(s, "popup_info")
            if pi.get("open"):                        # any follow-up dialog: show it
                log("follow-up dialog:", [(c["class"], c["name"], c["id"]) for c in pi["children"] if c["name"]][:12])
            await call(s, "run_python", code="c=hlev.Cameras()[0]\nsh=hlev.Shots()[0]\n[('fov', c.Get('fov')), ('backPlateWidth', sh.Get('backPlateWidth')), ('lensHasDistortion', c.Get('lensHasDistortion')), ('rmserr', c.Get('rmserr'))]")
            await call(s, "save_image_sequence", first_frame=FIRST, overwrite=True, timeout_s=900)
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
