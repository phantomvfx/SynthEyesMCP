"""Exploratory: build a cone mesh at a tracker; check indexing, trans, and which exporters carry meshes."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "twopass", "exr_twopass_v002.sni")
OUT = os.path.join(HERE, "data", "out", "cones"); os.makedirs(OUT, exist_ok=True)
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 300)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:1800], flush=True)
    return r.isError, v
BUILD = r'''
import math
from SyPy3 import sytrans
c = hlev.Cameras()[0]
trk = [t for t in c.Call("Trackers") if t.Get("isSolved")]
t0 = trk[0]
p = t0.Get("wvec")
m = hlev.CreateNew("MESH")
m.Set("nm", "cone_" + t0.Get("nm"))
n, r, h = 12, 0.5, 1.0
m.SetVtx(1, [0.0, 0.0, 0.0])          # tip
m.SetVtx(2, [0.0, 0.0, h])            # base centre
for i in range(n):
    a = 2 * math.pi * i / n
    m.SetVtx(3 + i, [r * math.cos(a), r * math.sin(a), h])
for i in range(n):
    a, b = 3 + i, 3 + (i + 1) % n
    m.SetFace(1 + i, [1, b, a])            # side
    m.SetFace(1 + n + i, [2, a, b])        # cap
m.Call("UpdateVtxs")
m.Set("trans", sytrans.SyTrans([p[0], p[1], p[2]]))
res = {"trk": t0.Get("nm"), "p": p, "nV": m.Get("nVertex"), "nF": m.Get("nFace"),
       "trans_pos": m.Get("trans").Pos(), "v1": m.Call("Vtx", 1) if True else None, "nm": m.Get("nm"),
       "n_trk_solved": len(trk), "axisMode": hlev.Scene().Get("axisMode"),
       "cam0": c.GetF(0, "trans").Pos()}
res
'''
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "open_scene", path=SNI)
            if e or not v.get("opened"): return
            await call(s, "run_python", code=BUILD, undo_title="cone test")
            await call(s, "run_python", code="[ (m.Get('nm'), m.Get('nVertex'), m.Get('nFace')) for m in hlev.Meshes()]")
            for et, fn in (("Blender (Python)", "cones_blender.py"), ("Alembic 1.5+", "cones.abc"), ("Filmbox FBX", "cones.fbx")):
                await call(s, "export", export_type=et, export_file=os.path.join(OUT, fn), options={})
            await call(s, "save_scene", path=os.path.join(OUT, "cones_test.sni"), overwrite=True)
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
