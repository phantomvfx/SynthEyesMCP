"""Exploratory: Nuke export of the two-pass scene with 'Remove Lens Workflow:'."""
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
    print(">>", tool, a, "\n   ->", r.isError, json.dumps(v)[:1500], flush=True)
    return r.isError, v
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, v = await call(s, "open_scene", path=SNI)
            if e or not v.get("opened"): return
            e, v = await call(s, "export", export_type="Nuke (Current)", export_file=os.path.join(OUT, "comp.nk"),
                       options={"Timeline setup": "Match frames", "Use LensDistort node": True, "Remove Lens Workflow:": "??"})
            e, st = await call(s, "status")
            print("POPUP AFTER BAD VALUE:", st.get("popup"))
            for name in ("comp_undo.nk", "comp_undo.nk"):          # second run overwrites
                e, v = await call(s, "export", export_type="Nuke (Current)", export_file=os.path.join(OUT, name),
                           options={"Timeline setup": "Match frames", "Use LensDistort node": True,
                                    "Remove Lens Workflow:": "Undo earlier run"})
            e, v = await call(s, "export", export_type="Nuke (Current)", export_file=os.path.join(OUT, "comp_keep.nk"),
                       options={"Timeline setup": "Match frames", "Use LensDistort node": True})
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
