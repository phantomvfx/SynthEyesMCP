"""Exploratory: can we save an .sni without a dialog?"""
import asyncio, json, os, tempfile
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "plate", "plate.0001.png")
OUT = os.path.join(tempfile.gettempdir(), "syn_mcp_save_test.sni")


async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try:
        return r.isError, json.loads(t)
    except Exception:
        return r.isError, t


async def main():
    if os.path.exists(OUT):
        os.remove(OUT)
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
                              args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            _, a = await call(s, "list_actions", filter="save")
            print("save actions:", a["actions"])
            print(await call(s, "run_python", code=f"hlev.SetSNIFileName({OUT!r}); hlev.SNIFileName()"))
            for name in ["Save"]:
                e, r = await call(s, "run_action", name=name, wait=False)
                print(name, e, json.dumps(r)[:400])
            await asyncio.sleep(1.5)
            print("popup:", (await call(s, "popup_info"))[1])
            print("exists:", os.path.exists(OUT), os.path.getsize(OUT) if os.path.exists(OUT) else None)
            print("status:", {k: v for k, v in (await call(s, "status"))[1].items() if k in ("scene_file", "unsaved_changes")})
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
