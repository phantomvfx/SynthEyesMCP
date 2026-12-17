"""Exploratory: which actions/scripts exist for GeoH (head/body) and lens work."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)


async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try:
        return r.isError, json.loads(t)
    except Exception:
        return r.isError, t


async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
                              args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            for f in ["geo", "lens", "grid", "distort", "undistort", "checker", "calib", "pin", "rig", "mocap", "face", "Run script", "Rez"]:
                _, a = await call(s, "list_actions", filter=f, limit=40)
                print(f"[{f}] {a['total_matches']}:", a["actions"][:40])
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
