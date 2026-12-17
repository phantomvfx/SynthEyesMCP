"""Exploratory: bisect which mesh-building call crashes SynthEyes."""
import asyncio, json, os, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "twopass", "exr_twopass_v002.sni")
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 120)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, a.get("code", "")[:90].replace("\n", "; "), "\n   ->", r.isError, json.dumps(v)[:500], flush=True)
    return r.isError, v
STEPS = [
 "from SyPy3 import sytrans\nimport math\nc=hlev.Cameras()[0]\ntrk=[t for t in c.Trackers() if t.Get('isSolved')]\np=trk[0].Get('wvec'); [len(trk), p]",
 "m=hlev.CreateNew('MESH'); [m.Get('nVertex'), m.Get('nFace'), m.Get('typeno')]",
 "m.Set('nm','cone_test'); m.Get('nm')",
 "m.Call('SetVtx', 1, [0.0,0.0,0.0]); m.Get('nVertex')",
 "m.Call('SetVtx', 2, [0.0,0.0,1.0]); m.Call('SetVtx', 3, [0.5,0.0,1.0]); m.Get('nVertex')",
 "m.Call('SetFace', 1, [1,2,3]); m.Get('nFace')",
 "m.Call('UpdateVtxs'); 'ok'",
 "m.Set('trans', sytrans.SyTrans([p[0],p[1],p[2]])); m.Get('trans').Pos()",
]
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "open_scene", path=SNI)
            if e or not v.get("opened"): return
            for i, code in enumerate(STEPS):
                e, v = await call(s, "run_python", code=code, undo_title="step%d" % i)
                if e and "lost" in str(v):
                    print("CRASHED AT STEP", i); return
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
