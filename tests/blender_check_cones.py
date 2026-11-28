"""Run INSIDE Blender (headless): blender -b --factory-startup --python tests/blender_check_cones.py -- <export.py> <trackers_2d.json> [first_frame]

Loads a SynthEyes "Blender (Python)" export, then projects each cone_* mesh's
pivot (the cone tip = the tracker's solved 3D point) through the exported
camera and compares it with the tracker's 2D position from SynthEyes.
SynthEyes u,v are -1..1 (left->right, top->bottom) on the shot as the solver
saw it, so with the two-pass scene that is the overscan undistorted image the
Blender camera also uses. Prints the error in pixels and exits 1 on failure.
"""
import json
import sys

import bpy
from bpy_extras.object_utils import world_to_camera_view

import os  # noqa: E402

argv = sys.argv[sys.argv.index("--") + 1:]
res_arg = None
if "--res" in argv:                      # needed when the primary file is .abc
    i = argv.index("--res")
    res_arg = [int(x) for x in argv[i + 1].lower().split("x")]
    del argv[i:i + 2]
fps_arg = None
if "--fps" in argv:                      # e.g. 23.976 -> "24/1.001"
    i = argv.index("--fps")
    num, _, base = argv[i + 1].partition("/")
    fps_arg = (int(num), float(base or 1.0))
    del argv[i:i + 2]
export_py, uv_json = os.path.abspath(argv[0]), argv[1]
first = int(argv[2]) if len(argv) > 2 else 1001

if export_py.lower().endswith(".abc"):
    bpy.ops.wm.read_homefile(use_empty=True)
    bpy.ops.wm.alembic_import(filepath=export_py, as_background_job=False)
    sc = bpy.context.scene
    cams = [o for o in bpy.data.objects if o.type == "CAMERA"]
    sc.camera = cams[0]
    if res_arg:
        sc.render.resolution_x, sc.render.resolution_y = res_arg
    sc.render.resolution_percentage = 100
    if fps_arg:                          # Alembic time is seconds: match the shot rate
        sc.render.fps, sc.render.fps_base = fps_arg
    print("RESULT abc contents:", sorted((o.type, o.name) for o in bpy.data.objects))
else:
    # a SynthEyes "Blender (Python)" export, or the hand-off's layout_setup_blender.py
    # (then the scene's fps/size/camera come from that script, not from --fps/--res)
    exec(compile(open(export_py, encoding="utf-8").read(), export_py, "exec"),
         {"__name__": "__main__", "__file__": export_py})
sc = bpy.context.scene
cam = sc.camera
W, H = sc.render.resolution_x, sc.render.resolution_y
data = json.load(open(uv_json))
cones = {o.name[len("cone_"):]: o for o in bpy.data.objects if o.name.startswith("cone_")}
errs = []
n_missing = sum(1 for n in cones if n not in data)      # a cone with no tracker = wrong
for name, d in data.items():
    ob = cones.get(name)
    if ob is None:
        continue
    for f, (u, v) in d["uv"].items():
        sc.frame_set(first + int(f))
        p = world_to_camera_view(sc, cam, ob.matrix_world.translation)
        px = ((p.x - (u + 1) / 2) * W, (p.y - (1 - v) / 2) * H)
        errs.append(((px[0] ** 2 + px[1] ** 2) ** 0.5, name, int(f)))
errs.sort(reverse=True)
mean = sum(e for e, _, _ in errs) / max(1, len(errs))
print(f"RESULT cones={len(cones)} trackers={len(data)} missing={n_missing} samples={len(errs)} "
      f"res={W}x{H} mean_px={mean:.3f} max_px={errs[0][0] if errs else -1:.3f} worst={errs[:3]}")

# Shape in WORLD space (mesh data, not just the object's rotation): tip at the
# pivot, every other vertex above it by the cone height (Blender is Z-up),
# base ring radius = 0.35 x height.
shape_bad = []
heights, radii = [], []
for name, ob in cones.items():
    tip = ob.matrix_world.translation
    ws = [ob.matrix_world @ v.co for v in ob.data.vertices]
    lowest = min(ws, key=lambda p: p.z)
    others = [p for p in ws if (p - tip).length > 1e-6]
    dz = [p.z - tip.z for p in others]
    h = max(dz)
    ring = [p for p in others if abs(p.z - tip.z - h) < 1e-4 * max(1.0, h)]
    centre = sum((p for p in ring), tip * 0) / len(ring)
    r = max(((p.x - centre.x) ** 2 + (p.y - centre.y) ** 2) ** 0.5 for p in ring)
    axis_off = ((centre.x - tip.x) ** 2 + (centre.y - tip.y) ** 2) ** 0.5
    heights.append(h); radii.append(r)
    if (lowest - tip).length > 1e-5 or min(dz) < h * 0.999 or abs(r - 0.35 * h) > 1e-3 * h \
            or axis_off > 1e-4 * h:
        shape_bad.append((name, round(h, 4), round(r, 4), round(axis_off, 5)))
print(f"RESULT shape: height={min(heights):.4f}..{max(heights):.4f} radius={min(radii):.4f}..{max(radii):.4f} "
      f"bad={len(shape_bad)} {shape_bad[:3]}")

# Same cones from Alembic / FBX (optional extra args): compare world pivots.
locs = {n: o.matrix_world.translation.copy() for n, o in cones.items()}
fmt_ok = True
for path in [os.path.abspath(p) for p in argv[3:]]:
    bpy.ops.wm.read_homefile(use_empty=True)
    if path.lower().endswith(".abc"):
        bpy.ops.wm.alembic_import(filepath=path, as_background_job=False)
    else:
        bpy.ops.import_scene.fbx(filepath=path)
    bpy.context.scene.frame_set(first)
    got = {}
    for o in bpy.data.objects:
        if o.type == "MESH" and o.name.startswith("cone_"):
            got[o.name.split(".")[0][len("cone_"):]] = o
    tips = {}
    for n in locs:
        o = got.get(n)
        if o is not None:      # tip = lowest vertex in world space
            tips[n] = min((o.matrix_world @ v.co for v in o.data.vertices), key=lambda q: q.z)
    # a uniform unit scale is allowed (FBX is written in inches): estimate it
    ratios = sorted(tips[n].length / locs[n].length for n in tips if locs[n].length > 1e-6)
    k = ratios[len(ratios) // 2] if ratios else float("nan")
    d = sorted((((tips[n] / k) - locs[n]).length if n in tips else float("inf"), n) for n in locs)[::-1]
    print(f"RESULT {path.rsplit('.', 1)[-1]}: cones={len(got)} unit_scale={k:.6f} "
          f"max_dist_after_scale={d[0][0]:.6f} worst={d[:2]}")
    fmt_ok = fmt_ok and d[0][0] < 1e-3

ok = errs and errs[0][0] < 2.0 and n_missing == 0 and not shape_bad and fmt_ok
print("RESULT", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
