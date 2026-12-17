"""Exploratory (step 6 fixtures): SynthEyes' own two-pass undistorted PNGs, and an
undistorted delivery (real plate auto-solve, no lens workflow)."""
import asyncio, json, os, shutil
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "data", "out")
TWOPASS = os.path.join(OUT, "deliver_proj", "shots", "PF0018_010", "track", "v001", "PF0018_010_track_v001.sni")
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
UPROJ = os.path.join(OUT, "deliver_undist")
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 1200)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, a, "\n   ->", r.isError, json.dumps(v)[:800], flush=True)
    return r.isError, v
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "open_scene", path=TWOPASS)
            if e or not v.get("opened"): return
            await call(s, "save_image_sequence", first_frame=os.path.join(OUT, "twopass_png", "se_undist.1001.png"),
                       overwrite=True, timeout_s=1200)
            await call(s, "new_scene_and_shot", path=PLATE)
            await call(s, "run_action", name="Summary/AUTO")
            lingering = 0
            for _ in range(300):
                await asyncio.sleep(1.0)
                e, st = await call(s, "status")
                pop = st["popup"]
                if pop.get("open") and any(c["name"] == "&No" for c in pop.get("children", [])):
                    await call(s, "popup_click", control="no"); continue
                lingering = lingering + 1 if pop.get("title") == "Cancelled" else 0
                if lingering >= 5:
                    await call(s, "popup_click", control="OK"); lingering = 0; continue
                e, sm = await call(s, "scene_summary")
                if sm["counts"]["trackers"] > 0 and all(o["solved"] for o in sm["objects"] if o["camera"]) and not pop.get("open"):
                    break
            await call(s, "lens_state")
            if os.path.isdir(UPROJ): shutil.rmtree(UPROJ)
            os.makedirs(UPROJ)
            await call(s, "deliver_track", project_root=UPROJ, shot="PF0018_020")
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
