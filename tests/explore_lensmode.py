"""Exploratory: what do lensMode values mean, and does the FOV stay put per mode?"""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: return r.isError, json.loads(t)
    except Exception: return r.isError, t
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            g = lambda a: call(s, "get_attr", kind="camera", name="Camera01", attr=a)
            print("default:", {a: (await g(a))[1] for a in ["lensMode", "fov", "isFOVSolved"]})
            for v in [0, 1, 2, 3]:
                e, r = await call(s, "set_attr", kind="camera", name="Camera01", attr="lensMode", value=v)
                print("set lensMode", v, "->", e, r, "isFOVSolved:", (await g("isFOVSolved"))[1])
            _, rp = await call(s, "run_python", code="c=hlev.Cameras()[0]; [c.Get(a) for a in ['lensMode','zoomMode','lensType','distortion']]")
            print("misc:", rp)
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
