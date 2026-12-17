"""Exploratory: add_layout_cones in a Y-up scene (axisMode 1); export Blender + 2D dump for the Blender check."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "twopass", "exr_twopass_v002.sni")
OUT = os.path.join(HERE, "data", "out", "cones_yup"); os.makedirs(OUT, exist_ok=True)
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 600)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:700], flush=True)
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
            await call(s, "run_python", code="t=hlev.Cameras()[0].Trackers()[0]; [hlev.Scene().Get('axisMode'), t.Get('wvec')]")
            await call(s, "run_python", code="hlev.Scene().Set('axisMode', 1)", undo_title="Y up")
            await call(s, "run_python", code="t=hlev.Cameras()[0].Trackers()[0]; [hlev.Scene().Get('axisMode'), t.Get('wvec')]")
            e, v = await call(s, "add_layout_cones")
            await call(s, "run_python", code="m=hlev.Meshes()[0]; [m.Get('nm'), m.Get('trans').Pos(), m.Call('Vtx', 2) if False else None]")
            e, v = await call(s, "run_python", code=DUMP)
            json.dump(v.get("result"), open(os.path.join(OUT, "trackers_2d.json"), "w"), indent=1)
            await call(s, "export", export_type="Blender (Python)", export_file=os.path.join(OUT, "cones_blender.py"), options={})
            await call(s, "export", export_type="Alembic 1.5+", export_file=os.path.join(OUT, "cones.abc"), options={})
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
