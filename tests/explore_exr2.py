"""Exploratory: diagnose the bad solve on the rooftop plate; try Tripod mode + re-solve."""
import asyncio, json, os, statistics, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
T0 = time.time()


def log(*a):
    print(f"[{time.time()-T0:6.1f}s]", *a, flush=True)


async def call(s, tool, **a):
    r = await s.call_tool(tool, a)
    t = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
    try:
        return r.isError, json.loads(t)
    except Exception:
        return r.isError, t


async def wait_idle(s, label, limit=300):
    """Poll until no popup and (re)solve finished; log every change of dialog/status."""
    last = None
    for _ in range(limit // 2):
        await asyncio.sleep(2)
        _, st = await call(s, "status")
        pop = st["popup"]
        key = (pop.get("title"), tuple(c["name"] for c in pop.get("children", []))[:6], st["status_text"][:60] if st["status_text"] else "")
        if key != last:
            log(label, "popup=", pop.get("title"), [(c["name"], c["class"]) for c in pop.get("children", [])][:6],
                "| status:", (st["status_text"] or "")[:70])
            last = key
        if pop.get("open") and any(c["name"] == "&No" for c in pop["children"]):
            await call(s, "popup_click", control="no"); continue
        if not pop.get("open"):
            return True
    return False


async def qc(s, label):
    cam = {a: (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1]
           for a in ["isSolved", "rmserr", "fov", "fl", "mode"]}
    _, tl = await call(s, "list_objects", kind="trackers", object="Camera01", limit=500,
                       attrs=["nm", "isSolved", "errorHpix", "isFar"])
    eh = sorted(t["errorHpix"] for t in tl["items"] if isinstance(t["errorHpix"], (int, float)) and t["isSolved"] == 1.0)
    uns = sum(1 for t in tl["items"] if t["isSolved"] != 1.0)
    log(f"QC[{label}] cam={cam} trackers={tl['total']} unsolved={uns} solved errorHpix "
        f"med/p90/max={statistics.median(eh):.2f}/{eh[int(len(eh)*.9)]:.2f}/{eh[-1]:.2f} >1.0:{sum(1 for x in eh if x>1.0)}" if eh else f"QC[{label}] {cam} no solved trackers")


async def main():
    p = StdioServerParameters(command=os.path.join(ROOT, ".venv", "Scripts", "python.exe"),
                              args=[os.path.join(ROOT, "server.py")])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            await call(s, "new_scene_and_shot", path=PLATE)
            log("loaded")
            await call(s, "run_action", name="Summary/AUTO")
            ok = await wait_idle(s, "AUTO")
            log("auto done:", ok)
            await qc(s, "automatic")

            e, v = await call(s, "set_attr", kind="camera", name="Camera01", attr="mode", value="Tripod",
                              undo_title="MCP: tripod solve")
            log("set mode Tripod:", e, v)
            e, r = await call(s, "run_action", name="Any/Go!")
            log("Any/Go! ->", e, json.dumps(r)[:240])
            ok = await wait_idle(s, "SOLVE")
            log("tripod solve done:", ok)
            await qc(s, "tripod")
            _, fr = await call(s, "get_attr_frames", kind="camera", name="Camera01", attr="trans", start=0, end=178, step=30)
            log("tripod camera pos samples:", [[round(x, 3) for x in v["pos"]] for v in fr["values"]][:4])
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
