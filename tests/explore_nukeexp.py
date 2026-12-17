"""Exploratory: Nuke (Current) export with its options dialog, on the lens-test scene."""
import asyncio, json, os, re, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
SNI = os.path.join(HERE, "data", "out", "exr_lenstest_v001.sni")
OUT = os.path.join(HERE, "data", "out", "nuke_exp"); os.makedirs(OUT, exist_ok=True)
async def call(s, tool, **a):
    r = await asyncio.wait_for(s.call_tool(tool, a), 120)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print(">>", tool, {k: x for k, x in a.items() if k != "code"}, "->", r.isError, json.dumps(v)[:300], flush=True)
    return r.isError, v
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "open_scene", path=SNI)
            await call(s, "run_python", code="c=hlev.Cameras()[0]\n[c.Get('lensTypeName'), c.Get('fov'), [round(c.Call('LensParam', i),4) for i in range(1, int(c.Call('LensNParam'))+1)]]")
            e, v = await call(s, "run_python", code="hlev.ConfigureExport('Nuke (Current)', r'%s')\nhlev.PerformActionByIDAndContinue(52067)" % os.path.join(OUT, "shot.nk"))
            await asyncio.sleep(2)
            e, pi = await call(s, "popup_info")
            await call(s, "popup_click", control="&Save")
            await asyncio.sleep(1.5)
            e, pi = await call(s, "popup_info")
            print("TITLE", pi.get("title"))
            for c in pi.get("children", []):
                print("   ", c["class"], repr(c["name"]), c["id"], c["enabled"])
            # list option texts of every Boxer
            e, v = await call(s, "run_python", code="""
w = hlev.Popup()
out = {}
for c in w.BreadthFirst()[1:]:
    if c.Class() == 'Boxer':
        n = c.OptionCount()
        try:
            out[c.ID()] = [c.OptionText(i) for i in range(int(float(n)))]
        except Exception as ex:
            out[c.ID()] = repr(n)
out""")
            print("BOXERS", json.dumps(v.get("result"))[:2500])
            print("1028 options:", json.dumps(v.get("result", {}).get("1028")))
            for cid, val in ((1000, "Match frames"), (1007, True), (1008, True), (1011, "EXR"), (1024, False), (1027, False), (1026, False), (1023, False)):
                await call(s, "set_dialog_value", control=cid, value=val)
            nk = os.path.join(OUT, "shot.nk")
            before = os.path.getmtime(nk) if os.path.exists(nk) else None
            await call(s, "popup_click", control="OK")
            for _ in range(40):
                await asyncio.sleep(0.5)
                if os.path.exists(nk) and os.path.getmtime(nk) != before: break
            await asyncio.sleep(1.5)
            e, pi = await call(s, "popup_info")
            print("written:", os.path.exists(nk), os.listdir(OUT))
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
