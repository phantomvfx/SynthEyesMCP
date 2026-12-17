"""Exploratory: what does 'Save Sequence' (Image Preprocessor output) present? Cancels everything."""
import asyncio, json, os
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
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
            for act in ["Image Preprocessor", "Save Sequence", "Summary/Save sequence"]:
                e, v = await call(s, "run_action", name=act)
                await asyncio.sleep(1.5)
                _, st = await call(s, "status")
                pop = st["popup"]
                print(f"--- {act}: open={pop.get('open')} title={pop.get('title')!r}")
                if pop.get("open"):
                    print("   ", [(c["class"], c["name"]) for c in pop["children"] if c["name"] or c["class"] in ("Button","Edit","ComboBox")][:40])
                    for b in ("cancel", "close", "ok"):
                        e2, v2 = await call(s, "popup_click", control=b)
                        if not e2: print("    closed via", b); break
                _, st = await call(s, "status"); print("    popup now:", st["popup"].get("open"), st["popup"].get("title"))
            _, rp = await call(s, "run_python", code="sh=hlev.Shots()[0]\n[(a, sh.Get(a)) for a in ['backPlateWidth','is16Bit','exposure','imageName','hasAlpha','prepName']]")
            print("shot:", rp)
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
