"""Exploratory: two-pass scene, Nuke export with Remove Lens Workflow 'None' vs 'Undo earlier run'; Save-sequence output size."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "data", "out", "twopass"); SNI = os.path.join(OUT, "exr_twopass_v002.sni")
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 300)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:700], flush=True)
    return r.isError, v
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "open_scene", path=SNI)
            if e or not v.get("opened"): return
            base = {"Timeline setup": "Match frames", "Use LensDistort node": True, "Allow solver distortion": True}
            await call(s, "export", export_type="Nuke (Current)", export_file=os.path.join(OUT, "comp_none.nk"),
                       options={**base, "Remove Lens Workflow:": "None"})
            await call(s, "export", export_type="Nuke (Current)", export_file=os.path.join(OUT, "comp_undo.nk"),
                       options={**base, "Remove Lens Workflow:": "Undo earlier run"})
            e, v = await call(s, "run_action", name="Summary/Save sequence")
            e, v = await call(s, "run_python", code="w=hlev.Popup(); [w.Name(), w.ByID(1341).Name(), w.ByID(1333).Name()]")
            await call(s, "popup_click", control=2)
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
