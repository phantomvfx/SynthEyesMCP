"""Offline test of server._pick_spread (the automatic layout-cone choice)."""
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server import _pick_spread  # noqa: E402

fails = []


def check(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        fails.append(label)


random.seed(7)
cands = []
# 4 well-separated clusters of 15 good points each, camera at the origin
for ci, centre in enumerate([(20, 0, 0), (0, 40, 0), (-30, 10, 0), (10, 60, 5)]):
    for k in range(15):
        p = [centre[i] + random.uniform(-1, 1) for i in range(3)]
        cands.append({"nm": f"c{ci}_{k}", "pos": p, "err": random.uniform(0.1, 0.4),
                      "life": random.uniform(0.6, 1.0), "dist": sum(x * x for x in p) ** 0.5})
# bad ones: high error, short-lived, and a far "sky" outlier with a great error
cands += [{"nm": f"bad{k}", "pos": [5 * k, 5, 0], "err": 5.0, "life": 1.0, "dist": 10.0} for k in range(5)]
cands += [{"nm": f"short{k}", "pos": [0, 5 * k, 3], "err": 0.05, "life": 0.1, "dist": 10.0} for k in range(5)]
for c in cands:
    if c["nm"] in ("bad0", "bad1", "bad2", "bad3", "bad4", "short0", "short1", "short2", "short3", "short4"):
        c["dist"] = sum(x * x for x in c["pos"]) ** 0.5
cands.append({"nm": "sky", "pos": [0, 5000, 800], "err": 0.01, "life": 1.0, "dist": 5064.0})

sel = _pick_spread([dict(c) for c in cands], 12)
names = [c["nm"] for c in sel]
check("picks exactly 12", len(sel) == 12, names)
check("every cluster is covered (spread, not clustered)",
      all(any(n.startswith(f"c{ci}_") for n in names) for ci in range(4)), names)
check("high-error points are not picked", not any(n.startswith("bad") for n in names), names)
check("short-lived points are not picked", not any(n.startswith("short") for n in names), names)
check("far outlier (sky) is not picked despite a tiny error", "sky" not in names, names)
check("no duplicates", len(set(names)) == len(names))

few = _pick_spread([dict(c) for c in cands[:5]], 12)
check("fewer candidates than count: returns them all", len(few) == 5)
check("count=0 returns all", len(_pick_spread([dict(c) for c in cands], 0)) == len(cands))

# tiny pool after filtering: relaxes instead of failing
weak = [{"nm": f"w{k}", "pos": [k, 0, 0], "err": 1.0 + k, "life": 0.1, "dist": 10.0 + k} for k in range(20)]
check("relaxes the filters when the strict pool is too small", len(_pick_spread(weak, 12)) == 12)

from server import _solve_grade  # noqa: E402
check("grade: 0.28 hpix is good, no warning", _solve_grade(0.28, 62, 62)["grade"] == "good"
      and "warning" not in _solve_grade(0.28, 62, 62))
check("grade: 1.5 hpix is review", _solve_grade(1.5, 62, 62)["grade"] == "review")
check("grade: 2.13 hpix is fix, with a warning",
      _solve_grade(2.13, 120, 120)["grade"] == "fix" and "NOT layout" in _solve_grade(2.13, 120, 120)["warning"])
check("grade: good error but most trackers unsolved -> review", _solve_grade(0.3, 10, 40)["grade"] == "review")
check("grade: unknown error", _solve_grade(None, 0, 0)["grade"] == "unknown")


def check_pointcloud_doc():
    from server import _pointcloud_doc
    raw = [{"nm": "T1", "wvec": [1, 2, 3], "errorHpix": 0.2, "isFar": 0,
            "uv": {0: (-1.0, -1.0), 2: (0.0, 0.5)}},
           {"nm": "T2", "wvec": [0, 0, 0], "errorHpix": 0.4, "isFar": 1, "uv": {}}]
    d = _pointcloud_doc(raw, 1001, (3072, 1620), {"shot": "S", "version": "v001",
                        "frames": [1001, 1179], "axis": "Z-up", "step": 1})
    t1 = d["trackers"][0]
    assert t1["uv"] == {"1001": [0.0, 0.0], "1003": [1536.0, 1215.0]}
    assert t1["pos"] == [1, 2, 3] and t1["far"] is False and t1["lifetime"] == 2 / 179
    assert d["trackers"][1]["far"] is True and d["image_size"] == [3072, 1620]
    # sampled: lifetime is over the SAMPLED frames, and the sampled list is recorded
    raw5 = [{"nm": "T1", "wvec": [0, 0, 0], "errorHpix": 0.1, "isFar": 0,
             "uv": {f: (0.0, 0.0) for f in (0, 5, 10)}}]
    d5 = _pointcloud_doc(raw5, 1001, (100, 100), {"shot": "S", "version": "v001",
                         "frames": [1001, 1011], "axis": "Z-up", "step": 5,
                         "sampled": [0, 5, 10]})
    assert d5["trackers"][0]["lifetime"] == 1.0
    assert d5["sampling"]["frames"] == [1001, 1006, 1011]


def check_sampled_frames():
    from server import _sampled_frames
    assert _sampled_frames(0, 178, 1) == list(range(179))
    s5 = _sampled_frames(0, 178, 5)
    assert s5[:3] == [0, 5, 10] and 89 in s5 and s5[-1] == 178 and s5 == sorted(set(s5))
    assert _sampled_frames(0, 10, 5) == [0, 5, 10]


def check_nonzero_anim_start():
    from server import _pointcloud_doc, _rebase_frames, _sampled_frames
    frames = _sampled_frames(10, 20, 5)                 # scene range starts at frame 10
    raw = [{"nm": "T1", "wvec": [0, 0, 0], "errorHpix": 0.1, "isFar": 0,
            "uv": {10: (-1.0, -1.0), 15: (0.0, 0.0)}}]
    raw0, sampled0 = _rebase_frames(raw, frames, 10)
    assert sampled0 == [0, 5, 10] and set(raw0[0]["uv"]) == {0, 5}
    d = _pointcloud_doc(raw0, 1001, (100, 100), {"shot": "S", "version": "v001",
                        "frames": [1001, 1011], "axis": "Z-up", "step": 5,
                        "sampled": sampled0})
    assert list(d["trackers"][0]["uv"]) == ["1001", "1006"]
    assert d["sampling"]["frames"] == [1001, 1006, 1011]
    assert raw[0]["uv"] == {10: (-1.0, -1.0), 15: (0.0, 0.0)}   # input untouched


def check_auto_step():
    from server import _pointcloud_auto_step
    assert _pointcloud_auto_step(62, 179) == 1           # rooftop: ~11 s
    assert _pointcloud_auto_step(300, 1000) == 5         # ~300 s > 60 s
    assert _pointcloud_auto_step(100, 600) == 1          # exactly 60 s: not over
    assert _pointcloud_auto_step(101, 600) == 5


for label, fn in [("pointcloud doc: pixels, plate-numbered keys, lifetime over sampled frames",
                   check_pointcloud_doc),
                  ("sampled frames: every Nth plus first, middle, last", check_sampled_frames),
                  ("pointcloud keys start at first_frame when AnimStart != 0", check_nonzero_anim_start),
                  ("pointcloud auto step: every frame unless the read is > 60 s", check_auto_step)]:
    try:
        fn()
        check(label, True)
    except Exception as e:  # noqa: BLE001
        check(label, False, repr(e))

print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
sys.exit(1 if fails else 0)
