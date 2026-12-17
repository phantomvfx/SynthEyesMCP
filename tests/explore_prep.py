"""Exploratory: full control map of the Image Preprocessor, per tab."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "tests") if False else os.path.join(HERE, "data", "plate", "plate.0001.png")
DUMP = """
w = hlev.Popup()
rows = []
if w.IsValid():
    for c in w.BreadthFirst():
        rows.append((c.Class(), c.Name(), c.ID(), int(c.IsEnabled())))
(w.Name(), rows)
"""
async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: return r.isError, json.loads(t)
    except Exception: return r.isError, t
async def dump(s, label):
    _, rp = await call(s, "run_python", code=DUMP)
    title, rows = rp["result"] if "result" in rp else (None, [])
    print(f"=== {label}: {title!r}, {len(rows)} controls")
    for r in rows:
        if r[1] or r[0] in ("Butt", "Spinner", "Boxer", "Chekr"):
            print("  ", r)
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            await call(s, "run_action", name="Image Preprocessor")
            await asyncio.sleep(1.5)
            await dump(s, "Image Preprocessor (default tab)")
            _, tabs = await call(s, "run_python", code="""
w = hlev.Popup()
[(c.Class(), c.Name(), c.ID()) for c in w.BreadthFirst() if c.Class() in ('Tabber','SysTabControl32','TabCtrl') or 'ab' in c.Class()]""")
            print("tab-like controls:", tabs.get("result"), tabs.get("error"))
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
