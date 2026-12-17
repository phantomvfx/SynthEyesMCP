"""Exploratory (step 6): build_nuke_comp + nuke_comp_status in-process on both
fixtures (distorted two-pass and undistorted)."""
import json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import server  # noqa: E402
OUT = os.path.join(HERE, "data", "out")
for proj, shot in [(os.path.join(OUT, "deliver_proj"), "PF0018_010"),
                   (os.path.join(OUT, "deliver_undist"), "PF0018_020")]:
    t0 = time.time()
    r = server.build_nuke_comp(proj, shot, overwrite=True)
    print("BUILD", shot, json.dumps(r), flush=True)
    while True:
        time.sleep(15)
        st = server.nuke_comp_status(proj, shot)
        if st["state"] != "running":
            print("STATUS", shot, round(time.time() - t0), json.dumps(st)[:3000], flush=True)
            break
        print("  ..", st.get("stage"), st.get("done"), "/", st.get("total"), flush=True)
