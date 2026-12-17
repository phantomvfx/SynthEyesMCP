"""Exploratory: Lens Workflow 'Redistorted(2)' (two-pass) then Blender + Nuke exports; what sizes/cameras result."""
import asyncio, json, os, re
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "exr_lenstest_v001.sni")
OUT = os.path.join(HERE, "data", "out", "twopass"); os.makedirs(OUT, exist_ok=True)
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 300)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "\n   ->", r.isError, json.dumps(v)[:900], flush=True)
    return r.isError, v
INFO = """
c = hlev.Cameras()[0]; sh = hlev.Shots()[0]
{'fov': c.Get('fov'), 'lensHasDistortion': c.Get('lensHasDistortion'), 'backPlateWidth': sh.Get('backPlateWidth'),
 'shot_w': sh.Get('width'), 'shot_h': sh.Get('height'), 'rmserr': c.Get('rmserr'),
 'params': [round(c.Call('LensParam', i), 4) for i in range(1, int(c.Call('LensNParam')) + 1)]}
"""
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            e, pi = await call(s, "popup_info")
            if pi.get("open"): await call(s, "popup_click", control="OK")
            e, v = await call(s, "open_scene", path=SNI)
            if e or not v.get("opened"):
                print("ABORT: scene did not open"); return
            await call(s, "run_python", code=INFO)
            await call(s, "run_action", name="Summary/Lens workflow")
            for cid, val in ((1001, False), (1002, True), (1003, False), (1004, False), (1005, True)):
                await call(s, "set_dialog_value", control=cid, value=val)
            await call(s, "popup_click", control="OK")
            await asyncio.sleep(2)
            e, pi = await call(s, "popup_info")
            e, st = await call(s, "status")
            if st.get("crash_warning"):
                print("ABORT: crash warning:", st["crash_warning"]); return
            await call(s, "run_python", code=INFO)
            await call(s, "save_scene", path=os.path.join(OUT, "exr_twopass_v002.sni"), overwrite=True)
            await call(s, "export", export_type="Blender (Python)", export_file=os.path.join(OUT, "cam_blender.py"), options={})
            await call(s, "export", export_type="Nuke (Current)", export_file=os.path.join(OUT, "comp.nk"),
                       options={"Timeline setup": "Match frames", "Use LensDistort node": True, "Lens Workflow:": "Redistorted (2)"})
            await call(s, "export", export_type="Alembic 1.5+", export_file=os.path.join(OUT, "cam.abc"), options={})
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
