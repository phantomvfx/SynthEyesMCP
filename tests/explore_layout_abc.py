"""Exploratory: export_layout_alembic end to end on the two-pass scene."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "twopass", "exr_twopass_v002.sni")
OUT = os.path.join(HERE, "data", "out", "layout_abc"); os.makedirs(OUT, exist_ok=True)
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 600)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:1600], flush=True)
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
            abc = os.path.join(OUT, "shot_layout_v001.abc")
            if os.path.exists(abc): os.remove(abc)
            await call(s, "export_layout_alembic", export_file=abc)
            await call(s, "export_layout_alembic", export_file=abc)        # must refuse
            await call(s, "run_python", code="[sum(1 for t in hlev.Trackers() if t.Get('isExported')==1.0), len(hlev.Trackers()), len([m for m in hlev.Meshes() if m.Get('nm').startswith('cone_')])]")
            e, v = await call(s, "run_python", code=DUMP)
            json.dump(v.get("result"), open(os.path.join(OUT, "trackers_2d.json"), "w"), indent=1)
            await call(s, "export_layout_alembic", export_file=abc, overwrite=True)   # cones exist now: no re-add
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
