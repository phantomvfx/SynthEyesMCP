"""Exploratory: drive 'Save Processed Image Sequence' to PNG with set_dialog_value (synthetic plate)."""
import asyncio, json, os, sys, tempfile, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "plate", "plate.0001.png")
OUT = os.path.join(tempfile.gettempdir(), "undist_syn"); os.makedirs(OUT, exist_ok=True)
FIRST = os.path.join(OUT, "plate_undist.0001.png")
async def call(s, tool, **a):
    print("  >>", tool, {k: (v if k != "code" else "...") for k, v in a.items()}, flush=True)
    r = await asyncio.wait_for(s.call_tool(tool, a), 90)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try: v = json.loads(t)
    except Exception: v = t
    print("     ", r.isError, json.dumps(v)[:420], flush=True)
    return r.isError, v
async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"), args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            await call(s, "run_action", name="Summary/Save sequence")
            await call(s, "popup_click", control="1334")                # '...'
            _, pi = await call(s, "popup_info")
            await call(s, "set_dialog_value", control=1001, value=FIRST)
            await call(s, "popup_click", control="&Save")
            _, pi = await call(s, "popup_info")
            for c in pi.get("children", []): print("      ", c)
            t0 = time.time()
            await call(s, "popup_click", control="Start")
            last = None
            for _ in range(80):
                await asyncio.sleep(0.5)
                files = sorted(f for f in os.listdir(OUT))
                _, st = await call(s, "status")
                pop = st["popup"]
                key = (len(files), pop.get("open"), pop.get("title"))
                if key != last:
                    print(f"   t={time.time()-t0:5.1f}s files={len(files)} popup={pop.get('title')!r} status={st.get('status_text')!r}", flush=True)
                    last = key
                if len(files) >= 24 and not pop.get("open"): break
                if len(files) >= 24 and pop.get("open") and _ > 20: break
            print("files:", files[:3], "...", files[-2:], "sizes:", [os.path.getsize(os.path.join(OUT, f)) for f in files[:3]])
            _, pi = await call(s, "popup_info")
            await call(s, "close_syntheyes", discard_changes=True)
asyncio.run(main())
