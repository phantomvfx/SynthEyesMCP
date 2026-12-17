"""Exploratory: full production-style pass on the ACES2065-1 EXR plate."""
import asyncio, json, os, re, statistics, tempfile, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
PLATE = os.path.join(HERE, "data", "exr_aces2065", "PF0018-01_Clip-1_REC709_2K_ACES2065-1.1001.exr")
OUT = os.path.join(tempfile.gettempdir(), "syn_mcp_exr"); os.makedirs(OUT, exist_ok=True)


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
            t0 = time.time()
            e, r = await call(s, "new_scene_and_shot", path=PLATE)
            print(f"load: {time.time()-t0:.1f}s err={e}", json.dumps(r)[:300])
            _, st = await call(s, "status")
            print("anim_range:", st["anim_range"], "popup:", st["popup"].get("title"))
            _, sm = await call(s, "scene_summary")
            print("shot:", sm["shots"])
            for a in ["frameFirstOffset", "frameMatchOffset", "frameUIOffset", "matchFrameNumbers",
                      "start", "length", "actualLength", "aspect", "exposure", "exposureAdjust", "is16Bit",
                      "backPlateWidth", "interlace", "imageName"]:
                print(f"  shot.{a} =", (await call(s, "get_attr", kind="shot", name=sm["shots"][0]["name"], attr=a))[1])
            print("camera:", {a: (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1]
                              for a in ["fov", "fl", "lensMode"]})

            t0 = time.time()
            print("AUTO:", json.dumps((await call(s, "run_action", name="Summary/AUTO"))[1])[:200])
            done = False
            for i in range(150):
                await asyncio.sleep(2)
                _, st = await call(s, "status")
                pop = st["popup"]
                if pop.get("open") and any(c["name"] == "&No" for c in pop["children"]):
                    print("  dialog:", [c["name"] for c in pop["children"]][-1][:100]); await call(s, "popup_click", control="no"); continue
                if pop.get("open"):
                    if i % 5 == 0: print(f"  t={time.time()-t0:5.0f}s progress dialog: {pop['title']!r}")
                    continue
                _, sm = await call(s, "scene_summary")
                if sm["counts"]["trackers"] > 0 and all(o["solved"] for o in sm["objects"] if o["camera"]):
                    done = True; break
                if i % 5 == 0: print(f"  t={time.time()-t0:5.0f}s trackers={sm['counts']['trackers']} status={st['status_text']!r}")
            print(f"done={done} after {time.time()-t0:.0f}s; counts={sm['counts']}")

            cam = {a: (await call(s, "get_attr", kind="camera", name="Camera01", attr=a))[1]
                   for a in ["isSolved", "rmserr", "fov", "fl", "isFOVSolved"]}
            print("camera:", cam)
            _, tl = await call(s, "list_objects", kind="trackers", object="Camera01", limit=500,
                               attrs=["nm", "isSolved", "errorHpix"])
            eh = sorted([t["errorHpix"] for t in tl["items"] if isinstance(t["errorHpix"], (int, float))])
            uns = sum(1 for t in tl["items"] if t["isSolved"] != 1.0)
            if eh:
                print(f"trackers={tl['total']} unsolved={uns} errorHpix min/med/p90/max = "
                      f"{eh[0]:.2f}/{statistics.median(eh):.2f}/{eh[int(len(eh)*.9)]:.2f}/{eh[-1]:.2f}; >1.0: {sum(1 for x in eh if x>1.0)}")
            _, fr = await call(s, "get_attr_frames", kind="camera", name="Camera01", attr="trans", start=0, end=178, step=1)
            pos = [v["pos"] for v in fr["values"]]
            jumps = [max(abs(a - b) for a, b in zip(pos[i], pos[i+1])) for i in range(len(pos) - 1)]
            print(f"camera path: {len(pos)} frames; first pos {pos[0]}; last pos {pos[-1]}; "
                  f"max frame-to-frame step {max(jumps):.3f} (median {statistics.median(jumps):.3f})")

            for typ, fn in [("Nuke (Current)", "shot.nk"), ("Alembic 1.5+", "shot.abc")]:
                path = os.path.join(OUT, fn)
                if os.path.exists(path): os.remove(path)
                e, r = await call(s, "export", export_type=typ, export_file=path)
                print("export", typ, e, json.dumps(r)[:200])
            nk = os.path.join(OUT, "shot.nk")
            if os.path.exists(nk):
                txt = open(nk, errors="replace").read()
                print("nk first_frame/last_frame/frame lines:", re.findall(r"(?:first_frame|last_frame|origfirst|origlast)\s+\S+", txt)[:8])
                print("nk Camera nodes:", len(re.findall(r"^Camera", txt, re.M)), " has translate keys:", "translate" in txt)
                m = re.search(r"translate \{\{curve[^}]*\}", txt); print("translate sample:", (m.group(0)[:160] if m else None))
            await call(s, "save_scene", path=os.path.join(OUT, "exr_test_v001.sni"), overwrite=True)
            await call(s, "close_syntheyes", discard_changes=True)

asyncio.run(main())
