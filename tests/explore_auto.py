"""Exploratory: run Auto-track through the MCP and watch async behaviour."""
import asyncio, json, os, sys, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.environ.get("SYN_TEST_PLATE") or os.path.join(HERE, "data", "plate", "plate.0001.png")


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
            print(await call(s, "new_scene_and_shot", path=PLATE))
            t0 = time.time()
            e, r = await call(s, "run_action", name="Summary/AUTO")
            print(f"run_action returned in {time.time()-t0:.2f}s:", e, json.dumps(r)[:600])
            for i in range(120):
                await asyncio.sleep(1.5)
                e, st = await call(s, "status")
                e2, sm = await call(s, "scene_summary")
                pop = st.get("popup", {})
                print(f"t={time.time()-t0:5.1f}s trackers={sm['counts']['trackers']} "
                      f"solved={[o['solved'] for o in sm['objects']]} room={st['room']} "
                      f"status_text={st['status_text']!r} popup={pop.get('open')} "
                      f"{pop.get('title','')!r} {[c['name'] for c in pop.get('children',[])][:8]}")
                if pop.get("open") and any(c["name"] == "&No" for c in pop["children"]):
                    print("   clicking No:", await call(s, "popup_click", control="no"))
                    continue
                if pop.get("open"):
                    continue          # progress dialog: just wait
                if sm["counts"]["trackers"] > 0 and i > 6 and all(o["solved"] for o in sm["objects"]):
                    break
            e, tl = await call(s, "list_objects", kind="trackers", object="Camera01",
                               attrs=["nm", "isSolved", "error", "wvec"], limit=5)
            print(json.dumps(tl)[:900])
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
