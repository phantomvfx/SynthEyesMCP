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

print("\nFAILED:" if fails else "\nALL PASSED", fails if fails else "")
sys.exit(1 if fails else 0)
