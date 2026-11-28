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

argv = sys.argv[sys.argv.index("--") + 1:]
export_py, uv_json = argv[0], argv[1]
first = int(argv[2]) if len(argv) > 2 else 1001

exec(compile(open(export_py, encoding="utf-8").read(), export_py, "exec"), {"__name__": "__main__"})
sc = bpy.context.scene
cam = sc.camera
W, H = sc.render.resolution_x, sc.render.resolution_y
data = json.load(open(uv_json))
cones = {o.name[len("cone_"):]: o for o in bpy.data.objects if o.name.startswith("cone_")}
errs, n_missing = [], 0
for name, d in data.items():
    ob = cones.get(name)
    if ob is None:
        n_missing += 1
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
up = [o.matrix_world.to_3x3().col[2].normalized() for o in list(cones.values())[:1]]
print("RESULT cone_axis_world(first)=", [round(x, 3) for x in up[0]] if up else None)
sys.exit(0 if errs and errs[0][0] < 2.0 and n_missing == 0 else 1)
