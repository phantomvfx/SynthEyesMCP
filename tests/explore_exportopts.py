"""Dev check: export(options=...) for Nuke (Current) and Blender (Python) on the lens-test scene."""
import asyncio, json, os, re
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "exr_lenstest_v001.sni")
OUT = os.path.join(HERE, "data", "out", "nuke_exp2"); os.makedirs(OUT, exist_ok=True)
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 180)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items()}, "\n   ->", r.isError, json.dumps(v)[:700], flush=True)
    return r.isError, v
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "open_scene", path=SNI)
            await call(s, "export", export_type="Nuke (Current)", export_file=os.path.join(OUT, "shot.nk"),
                       options={"Timeline setup": "Match frames", "Use LensDistort node": True,
                                "Allow solver distortion": True, "STMap File Type": "EXR"})
            await call(s, "export", export_type="Nuke (Current)", export_file=os.path.join(OUT, "bad.nk"),
                       options={"No such option": 1})
            await call(s, "status")
            await call(s, "export", export_type="Blender (Python)", export_file=os.path.join(OUT, "shot_blender.py"), options={})
            await call(s, "close_syntheyes", discard_changes=True)
    nk = open(os.path.join(OUT, "shot.nk")).read()
    print("nk:", re.findall(r"first_frame \d+|last_frame \d+|output \w+", nk))
asyncio.run(main())
