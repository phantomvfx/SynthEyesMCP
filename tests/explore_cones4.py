"""Exploratory: add_layout_cones on the two-pass scene, save, export; dump tracker 2D for a Blender check."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "twopass", "exr_twopass_v002.sni")
OUT = os.path.join(HERE, "data", "out", "cones"); os.makedirs(OUT, exist_ok=True)
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 600)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:1200], flush=True)
    return r.isError, v
DUMP = r'''
c = hlev.Cameras()[0]
out = {}
for t in c.Trackers():
    if t.Get("isSolved") != 1.0: continue
    d = {}
    for f in (0, 89, 178):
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
            import time; t0 = time.time()
            e, v = await call(s, "add_layout_cones")
            print("cones took %.1fs" % (time.time() - t0))
            e, v = await call(s, "add_layout_cones", max_error_hpix=0.5)   # replace test
            e, v = await call(s, "add_layout_cones")
            e, v = await call(s, "run_python", code=DUMP)
            json.dump(v.get("result"), open(os.path.join(OUT, "trackers_2d.json"), "w"), indent=1)
            await call(s, "save_scene", path=os.path.join(OUT, "exr_cones_v003.sni"), overwrite=True)
            for et, fn in (("Blender (Python)", "cones_blender.py"), ("Alembic 1.5+", "cones.abc"), ("Filmbox FBX", "cones.fbx")):
                await call(s, "export", export_type=et, export_file=os.path.join(OUT, fn), options={})
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
