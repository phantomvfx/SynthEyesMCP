"""Run in headless Blender:
  blender -b --factory-startup --python tests/blender_check_handoff.py -- <track_dir>

Runs the hand-off's layout_setup_blender.py from <track_dir> and checks the
scene it builds against manifest.json: fps, frame range, render size, active
camera from the Alembic, cones hidden from render, and that the camera
background shows file number N on scene frame N (first / mid / last frame;
the resolved frame must actually change between them)."""
import json
import os
import sys

import bpy

tdir = os.path.abspath(sys.argv[sys.argv.index("--") + 1])
script = os.path.join(tdir, "layout_setup_blender.py")
exec(compile(open(script, encoding="utf-8").read(), script, "exec"),
     {"__name__": "__main__", "__file__": script})
man = json.load(open(os.path.join(tdir, "manifest.json"), encoding="utf-8"))
sc = bpy.context.scene
a, b = man["plate"]["frames"]
fails = []


def check(label, ok, detail=""):
    print(f"RESULT {'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f"  [{detail}]"))
    if not ok:
        fails.append(label)


fps = sc.render.fps / sc.render.fps_base
check("fps matches the plate", abs(fps - man["plate"]["fps"]) < 1e-4, fps)
check("frame range", (sc.frame_start, sc.frame_end) == (a, b), (sc.frame_start, sc.frame_end))
check("render size, 100%", [sc.render.resolution_x, sc.render.resolution_y,
                            sc.render.resolution_percentage]
      == man["camera"]["render_resolution"] + [100])
cam = sc.camera
check("scene camera is the imported Alembic camera", cam is not None and cam.type == "CAMERA"
      and cam.name.startswith(man["camera"].get("name") or ""), cam and cam.name)
cones = [o for o in bpy.data.objects if o.name.startswith("cone_")]
check("cones imported, hidden from render", len(cones) == len(man["cones"]["names"])
      and all(o.hide_render for o in cones), len(cones))
bg = cam.data.background_images[-1] if cam and cam.data.background_images else None
check("camera background set", bg is not None and bg.image is not None)
seen = []
for f in (a, (a + b) // 2, b):
    sc.frame_set(f)
    iu = bg.image_user
    path = bg.image.filepath_from_user(image_user=iu)
    seen.append(iu.frame_current)
    print(f"RESULT   scene {f}: image_user.frame_current={iu.frame_current} file={os.path.basename(path)}")
    check(f"scene frame {f} shows file {f}", path.endswith(f".{f:04d}.png") and os.path.isfile(path), path)
check("resolved frame changes with the scene frame (mapping really observed)",
      len(set(seen)) == 3, seen)
print("RESULT " + ("ALL PASSED" if not fails else f"FAILED {fails}"))
