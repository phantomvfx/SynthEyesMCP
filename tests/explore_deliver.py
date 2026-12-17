"""Exploratory: distorted path end to end:
lenstest .sni -> lens_state -> deliver_track (must refuse) -> apply_lens_workflow
-> apply again (must refuse) -> deliver_track -> dump 2D for the Blender check."""
import asyncio, json, os, shutil
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SRC = os.path.join(HERE, "data", "out", "exr_lenstest_v001.sni")
PROJ = os.path.join(HERE, "data", "out", "deliver_proj")
if os.path.isdir(PROJ): shutil.rmtree(PROJ)
os.makedirs(PROJ)
SNI = os.path.join(PROJ, "lenstest_input.sni"); shutil.copy2(SRC, SNI)
SHOT = "PF0018_010"
V = os.path.join(PROJ, "shots", SHOT, "track", "v001")
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 900)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:2500], flush=True)
    return r.isError, v
DUMP = r'''
c = hlev.Cameras()[0]
out = {}
for t in c.Trackers():
    if t.Get("isSolved") != 1.0: continue
    d = {}
    for f in (0, 45, 89, 134, 178):
        if t.GetF(f, "valid"):
            d[f] = [t.GetF(f, "u"), t.GetF(f, "v")]
    out[t.Get("nm")] = {"w": t.Get("wvec"), "uv": d}
out
'''
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "open_scene", path=SNI)
            if e or not v.get("opened"): return
            await call(s, "lens_state")
            await call(s, "deliver_track", project_root=PROJ, shot=SHOT)          # must refuse
            os.makedirs(V, exist_ok=True)
            pre = os.path.join(V, f"{SHOT}_track_v001_prelens.sni")
            e, v = await call(s, "apply_lens_workflow", save_before=pre)
            if e: return
            await call(s, "apply_lens_workflow", save_before=pre, overwrite=True)  # must refuse
            e, v = await call(s, "deliver_track", project_root=PROJ, shot=SHOT)
            e2, d = await call(s, "run_python", code=DUMP)
            json.dump(d.get("result"), open(os.path.join(PROJ, "trackers_2d.json"), "w"), indent=1)
            await call(s, "deliver_track", project_root=PROJ, shot=SHOT)          # must refuse (non-empty)
            await call(s, "status")
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
