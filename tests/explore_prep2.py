"""Exploratory: walk every tab of the Image Preprocessor."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "plate", "plate.0001.png")
CODE = """
w = hlev.Popup()
tab = w.ByID(1515)
n = int(tab.OptionCount())
names = [tab.OptionText(i) for i in range(n)]
out = {'tabs': names, 'cur': tab.OptionNo(), 'per': {}}
base = set(c.ID() for c in w.BreadthFirst())
for i in range(n):
    tab.SetOptionNo(i)
    rows = []
    for c in w.BreadthFirst():
        if (c.Name() or c.Class() in ('Spinner','Boxer','Chekr')) and c.ID() not in (1,2):
            rows.append((c.Class(), c.Name(), c.ID(), int(c.IsEnabled())))
    out['per'][names[i]] = rows
out
"""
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
            await call(s, "run_action", name="Image Preprocessor"); await asyncio.sleep(1.5)
            _, rp = await call(s, "run_python", code=CODE)
            if "error" in rp: print(rp); 
            else:
                r = rp["result"]; print("tabs:", r["tabs"], "cur:", r["cur"])
                seen = set()
                for name, rows in r["per"].items():
                    print(f"=== tab {name!r}")
                    for row in rows:
                        key = tuple(row[:3])
                        if key in seen: continue
                        seen.add(key); print("  ", row)
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
