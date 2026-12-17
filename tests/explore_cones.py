"""Exploratory: mesh primitives (cone) via SyPy: typeno values, geometry, placement."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "twopass", "exr_twopass_v002.sni")
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 300)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:2500], flush=True)
    return r.isError, v
PROBE = r'''
m = hlev.CreateNew("MESH")
out = {"kind0": m.Get("kind"), "typeno0": m.Get("typeno"), "seg0": str(m.Get("segments"))}
kinds = {}
for t in range(0, 20):
    m.Set("typeno", t); m.Call("Regenerate")
    kinds[t] = [m.Get("kind"), m.Get("nVertex"), m.Get("nFace")]
out["kinds"] = kinds
out["mesh_attrs"] = {a: str(m.Get(a)) for a in ("nm","svec","trans","obj","parentTracker","isExported","show","segments")}
hlev.Delete(m)
out
'''
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "open_scene", path=SNI)
            if e or not v.get("opened"): return
            await call(s, "run_python", code=PROBE, undo_title="probe cones")
            await call(s, "run_python", code="sc=hlev.Scene(); {a: str(sc.Get(a)) for a in ('axisMode','worldScale','units','coordMode')}")
            await call(s, "run_python", code="c=hlev.Cameras()[0]; ts=[t for t in c.Call('Trackers') if t.Get('isSolved')] if False else None; [m.Get('nm') for m in hlev.Meshes()]")
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
