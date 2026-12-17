"""Exploratory: which shot attributes tell a lens-workflow-applied scene apart."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
A = os.path.join(HERE, "data", "out", "exr_lenstest_v001.sni")
B = os.path.join(HERE, "data", "out", "twopass", "exr_twopass_v002.sni")
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 60)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    return r.isError, v
DUMP = r'''
sh = hlev.Shots()[0]; c = hlev.Cameras()[0]
names = ["width","height","rawWidth","rawHeight","backPlateWidth","rawBackPlateWidth","savedWidth","savedHeight",
         "pixasp","squeeze","processFormat","storeFormat","rate","start","stop","rawLength","nm"]
d = {n: sh.Get(n) for n in names}
d.update({"cam_fov": c.Get("fov"), "lensHasDistortion": c.Get("lensHasDistortion"), "rmserr": c.Get("rmserr"),
          "lensType": c.Get("lensType"), "nparams": c.Call("LensNParam")})
d
'''
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            res = {}
            for k, path in (("before", A), ("after", B)):
                e, v = await call(s, "open_scene", path=path)
                if e or not v.get("opened"): print("open failed", v); return
                e, v = await call(s, "run_python", code=DUMP)
                res[k] = v.get("result") if isinstance(v, dict) else v
            for key in res["before"]:
                a, b = res["before"].get(key), res["after"].get(key)
                print(("  DIFF " if a != b else "       ") + f"{key:22} {a!r:>32}  {b!r}")
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
