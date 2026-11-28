"""Reference Blender scene setup for a SynthEyes MCP tracking delivery.

Copied next to manifest.json by write_handoff. Run it in Blender (Text editor >
Open > Run Script, or `blender --python layout_setup_blender.py`). It reads
manifest.json from its own folder, so the folder can be moved.

It only ADDS and SETS: scene fps / frame range / render size, imports the
layout Alembic (camera + cone_* markers), makes that camera active, and puts
the layout PNG plates in the camera background with matching frame numbers.
It never deletes objects and never saves. The imported focal length / sensor
are left as the Alembic sets them (the manifest has the expected values).
"""
import json
import os

import bpy


def _here():
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:                       # Text editor: use the text's file path
        txt = bpy.context.space_data.text if bpy.context.space_data else None
        return os.path.dirname(bpy.path.abspath(txt.filepath)) if txt else os.getcwd()


def setup():
    here = _here()
    man = json.load(open(os.path.join(here, "manifest.json"), encoding="utf-8"))
    if man.get("status") != "complete":
        raise RuntimeError(f"delivery is not complete: {man.get('status')}")
    sc = bpy.context.scene
    num, _, base = man["plate"]["fps_ratio"].partition("/")
    sc.render.fps, sc.render.fps_base = int(round(float(num))), float(base or 1)
    a, b = man["plate"]["frames"]
    sc.frame_start, sc.frame_end = a, b
    w, h = man["camera"]["render_resolution"]
    sc.render.resolution_x, sc.render.resolution_y = w, h
    sc.render.resolution_percentage = 100
    sc.render.pixel_aspect_x = sc.render.pixel_aspect_y = 1.0

    abc = os.path.join(here, man["files"]["layout_abc"]["path"])
    before = set(bpy.data.objects)
    bpy.ops.wm.alembic_import(filepath=abc, as_background_job=False)
    new = [o for o in bpy.data.objects if o not in before]
    cams = [o for o in new if o.type == "CAMERA"]
    want = man["camera"].get("name")
    cam = next((o for o in cams if want and o.name.startswith(want)), cams[0] if cams else None)
    if cam is None:
        raise RuntimeError(f"no camera in {abc}")
    sc.camera = cam

    cones = [o for o in new if o.name.startswith("cone_")]
    col = bpy.data.collections.get("SynthEyes_cones") or bpy.data.collections.new("SynthEyes_cones")
    if col.name not in sc.collection.children:
        sc.collection.children.link(col)
    for o in cones:
        for c in list(o.users_collection):
            c.objects.unlink(o)
        col.objects.link(o)
        o.hide_render = True                # markers only: never in a render

    lp = man.get("layout_plates") or {}
    bg_path = None
    if lp.get("status") == "complete":
        pattern = os.path.normpath(os.path.join(here, lp["path"]))
        bg_path = pattern.replace("####", f"{a:04d}")
        img = bpy.data.images.load(bg_path, check_existing=True)
        img.source = "SEQUENCE"
        cam.data.show_background_images = True
        bg = cam.data.background_images.new()
        bg.image = img
        iu = bg.image_user
        iu.frame_start = a                  # scene frame a shows file number a
        iu.frame_duration = b - a + 1
        iu.frame_offset = a - 1
        iu.use_auto_refresh = True
        bg.frame_method = "FIT"
        bg.alpha = 1.0
    sc.frame_set(a)
    out = {"camera": cam.name, "fps": [sc.render.fps, sc.render.fps_base], "frames": [a, b],
           "resolution": [w, h], "lens_mm": round(cam.data.lens, 4),
           "sensor_mm": round(cam.data.sensor_width, 4), "sensor_fit": cam.data.sensor_fit,
           "cones": len(cones), "background": bg_path}
    print("HANDOFF_SETUP " + json.dumps(out))
    return out


if __name__ == "__main__":
    setup()
