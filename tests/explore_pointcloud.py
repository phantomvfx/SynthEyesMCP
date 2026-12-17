"""Exploratory (untracked): SyPy throughput of per-frame tracker reads, to pick
the pointcloud.json sampling rule. Opens a COPY of the rooftop delivery .sni,
times GetF(f, valid/u/v) for every solved camera tracker x every frame, closes.
Run: .venv\\Scripts\\python.exe tests\\explore_pointcloud.py <scratch dir>"""
import os, shutil, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import server  # noqa: E402

SRC = os.path.join(HERE, "data", "out", "deliver_proj", "shots", "PF0018_010", "track", "v001",
                   "PF0018_010_track_v001.sni")
dst_dir = sys.argv[1]
os.makedirs(dst_dir, exist_ok=True)
SNI = os.path.join(dst_dir, "rooftop_copy.sni")
shutil.copy2(SRC, SNI)
print(server.open_scene(SNI), file=sys.stderr)


def measure(h):
    trs = h.Cameras()[0].Trackers()
    a, b = int(h.AnimStart()), int(h.AnimEnd())
    frames = list(range(a, b + 1))
    out = {"trackers": len(trs), "frames": len(frames), "anim": [a, b]}
    t0 = time.perf_counter(); n = 0
    for t in trs:
        for f in frames:
            t.GetF(f, "valid"); t.GetF(f, "u"); t.GetF(f, "v"); n += 3
    dt = time.perf_counter() - t0
    out["all3"] = {"calls": n, "s": round(dt, 2), "calls_per_s": round(n / dt)}
    t0 = time.perf_counter(); n = 0; nvalid = 0
    for t in trs:
        if t.Get("isSolved") != 1.0:
            n += 1; continue
        n += 1
        for f in frames:
            n += 1
            if t.GetF(f, "valid"):
                t.GetF(f, "u"); t.GetF(f, "v"); n += 2; nvalid += 1
    dt = time.perf_counter() - t0
    out["gated"] = {"calls": n, "valid": nvalid, "s": round(dt, 2), "calls_per_s": round(n / dt)}
    return out


try:
    print(server.bridge.call(measure))
finally:
    print(server.close_syntheyes(discard_changes=False), file=sys.stderr)
