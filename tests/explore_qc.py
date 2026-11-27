"""Exploratory: which attributes give solve-quality numbers on a real solve."""
import asyncio, json, os, statistics
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.environ["SYN_TEST_PLATE"]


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
            for a in ["rmserr", "isSolved", "isFOVSolved", "fov", "fl", "lensMode", "isFOVSolved"]:
                print("camera", a, "=", (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1])
            _, tl = await call(s, "list_objects", kind="trackers", object="Camera01", limit=500,
                               attrs=["nm", "isSolved", "error", "errorHpix", "isFar"])
            eh = [t["errorHpix"] for t in tl["items"] if isinstance(t["errorHpix"], (int, float))]
            print("n trackers:", tl["total"], "errorHpix min/median/max:",
                  min(eh), statistics.median(eh), max(eh))
            worst = sorted(tl["items"], key=lambda t: -t["errorHpix"])[:3]
            print("worst:", worst)
            print("scene attrs:", {a: (await call(s, "get_attr", kind="scene", attr=a))[1]
                                    for a in ["cleanupHiErr", "cleanupNetErr", "exportType"]})
            _, la = await call(s, "list_actions", filter="clean", limit=20)
            print("cleanup actions:", la["actions"])
            _, la = await call(s, "list_actions", filter="Go", limit=20)
            print("go actions:", la["actions"])
            _, la = await call(s, "list_actions", filter="Coordinate", limit=20)
            print("coord actions:", la["actions"])
            _, la = await call(s, "list_actions", filter="Version", limit=20)
            print("version actions:", la["actions"])
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
