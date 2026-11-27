"""Exploratory: solve a real plate, then run real exports via the MCP."""
import asyncio, json, os, sys, tempfile, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.environ["SYN_TEST_PLATE"]
OUT = os.path.join(tempfile.gettempdir(), "syn_mcp_exports"); os.makedirs(OUT, exist_ok=True)
TYPES = [("Plain Camera Path", "cam.txt"), ("Nuke (Current)", "shot.nk"), ("Blender (Python)", "shot.py"),
         ("Alembic 1.5+", "shot.abc"), ("Filmbox FBX", "shot.fbx"), ("Maya ASCII Updated", "shot.ma"),
         ("No Such Exporter", "bad.txt")]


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
            await call(s, "new_scene_and_shot", path=PLATE)
            await call(s, "run_action", name="Summary/AUTO")
            for _ in range(60):
                await asyncio.sleep(1)
                _, st = await call(s, "status")
                if st["popup"].get("open") and any(c["name"] == "&No" for c in st["popup"]["children"]):
                    await call(s, "popup_click", control="no"); continue
                _, sm = await call(s, "scene_summary")
                if sm["counts"]["trackers"] > 0 and all(o["solved"] for o in sm["objects"] if o["camera"]) \
                        and not st["popup"].get("open"):
                    break
            print("solved:", sm["counts"])
            for typ, fn in TYPES:
                path = os.path.join(OUT, fn)
                if os.path.exists(path): os.remove(path)
                t0 = time.time()
                e, r = await call(s, "export", export_type=typ, export_file=path)
                print(f"{typ!r:26} {time.time()-t0:5.1f}s err={e} {json.dumps(r)[:330]}")
                _, pi = await call(s, "popup_info")
                if pi.get("open"):
                    print("   leftover popup:", json.dumps(pi)[:300])
                    for b in ("ok", "cancel", "no"):
                        e2, _r = await call(s, "popup_click", control=b)
                        if not e2: break
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
