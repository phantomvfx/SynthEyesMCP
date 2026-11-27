"""Exploratory: deterministic dialog test (unsaved-changes prompt)."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "plate", "plate.0001.png")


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
            print(await call(s, "new_scene_and_shot", path=PLATE))
            _, a = await call(s, "list_actions", filter="File/")
            print("File actions:", a["actions"][:40])
            _, a = await call(s, "list_actions", filter="New")
            print("New actions:", a["actions"][:20])
            await call(s, "run_python", undo_title="dirty", code="hlev.CreateNewTracker(hlev.Cameras()[0])")
            for name in ["New"]:
                e, r = await call(s, "run_action", name=name)
                print(name, "->", e, json.dumps(r)[:500])
                if not e and r.get("popup", {}).get("open"):
                    break
            e, pi = await call(s, "popup_info")
            print("popup_info:", json.dumps(pi)[:600])
            if pi.get("open"):
                print("click 'cancel':", await call(s, "popup_click", control="cancel"))
                await asyncio.sleep(0.5)
                print("after:", (await call(s, "popup_info"))[1])
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
