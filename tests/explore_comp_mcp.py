"""Exploratory: build_nuke_comp through the real MCP server, fast polling."""
import asyncio, json, os, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PROJ = os.path.join(HERE, "data", "out", "deliver_undist")
async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: return r.isError, json.loads(t)
    except Exception: return r.isError, t
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
                              args=[os.path.join(ROOT, "server.py")], cwd=os.path.expanduser("~"))
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            print(await call(s, "build_nuke_comp", project_root=PROJ, shot="PF0018_020", overwrite=True), flush=True)
            t0 = time.time()
            while True:
                await asyncio.sleep(3)
                e, st = await call(s, "nuke_comp_status", project_root=PROJ, shot="PF0018_020")
                if e or st.get("state") != "running":
                    print(round(time.time() - t0), e, json.dumps(st)[:700], flush=True); break
                if st.get("stage") != "png": print(st, flush=True)
asyncio.run(main())
