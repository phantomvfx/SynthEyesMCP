"""Exploratory: Summary/Lens workflow dialog + Save Processed Image Sequence dialog, synthetic plate."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "plate", "plate.0001.png")
DUMP = """
w = hlev.Popup()
rows = []
if w.IsValid():
    for c in w.BreadthFirst():
        rows.append((c.Class(), c.Name(), c.ID(), int(c.IsEnabled())))
(w.Name(), rows)
"""
async def call(s, tool, **a):
    print("  >>", tool, {k: v for k, v in a.items() if k != "code"}, flush=True)
    r = await asyncio.wait_for(s.call_tool(tool, a), 60)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: return r.isError, json.loads(t)
    except Exception: return r.isError, t
async def dump(s, label):
    await asyncio.sleep(1.2)
    _, rp = await call(s, "run_python", code=DUMP)
    if "error" in rp: print(label, rp); return []
    title, rows = rp["result"]
    print(f"=== {label}: {title!r} ({len(rows)})")
    for r in rows: print("   ", r)
    return rows
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            e, v = await call(s, "run_action", name="Summary/Lens workflow")
            print("action ->", e, str(v)[:200])
            await dump(s, "Lens workflow")
            await call(s, "popup_click", control="cancel")
            _, st = await call(s, "status"); print("after cancel:", st["popup"].get("open"), st["popup"].get("title"))
            e, v = await call(s, "run_action", name="Summary/Save sequence")
            await dump(s, "Save sequence")
            e, v = await call(s, "popup_click", control="...")
            print("click ... ->", e, str(v)[:200])
            await dump(s, "after '...'")
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
