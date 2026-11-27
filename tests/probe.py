"""Live in-process probe of the bridge against a real SynthEyes (dev aid)."""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from bridge import bridge, to_json, Bridge  # noqa: E402

PLATE = os.path.join(HERE, "data", "plate", "plate.0001.png")


def show(label, v):
    print(f"--- {label}\n{json.dumps(v, indent=1, default=str)[:1500]}", flush=True)


def probe(h):
    show("version", h.Version())
    show("popup valid (expect none)", None)
    p = h.Popup()
    try:
        show("popup.IsValid", p.IsValid())
        show("popup.Name", p.Name())
    except Exception as e:
        show("popup error", repr(e))
    try:
        show("status window name", h.Status().Name())
    except Exception as e:
        show("status err", repr(e))
    show("ActionID Summary/AUTO", h.ActionID("Summary/AUTO"))
    show("ActionID Any/Go!", h.ActionID("Any/Go!"))
    show("ActionID bogus", h.ActionID("No/Such/Action"))
    acts = list(h.Actions())
    show("n actions", len(acts))
    show("sample actions", acts[:15])

    print("=== new scene + shot", flush=True)
    shot = h.NewSceneAndShot(PLATE, 0.0)
    show("shot", to_json(shot))
    for a in ["nm", "length", "width", "height", "aspect", "start", "frameCount"]:
        try:
            show(f"shot.{a}", to_json(shot.Get(a)))
        except Exception as e:
            show(f"shot.{a} ERR", repr(e))
    show("anim range", [h.AnimStart(), h.AnimEnd()])
    cam = h.Cameras()[0]
    for a in ["nm", "isCamera", "isSolved", "fov", "fl", "trans", "x", "isFOVSolved"]:
        try:
            show(f"cam.{a}", to_json(cam.Get(a)))
        except Exception as e:
            show(f"cam.{a} ERR", repr(e))
    show("bogus attr", None)
    try:
        show("cam.noSuchAttr", to_json(cam.Get("noSuchAttr")))
    except Exception as e:
        show("cam.noSuchAttr raised", repr(e))
    print("connection still ok:", h.core.OK(), flush=True)

    print("=== create tracker, set/get", flush=True)
    with Bridge.undo(h, "probe tracker"):
        t = h.CreateNewTracker(cam)
        t.Set("nm", "ProbeTrk")
    for a in ["nm", "u", "v", "isEnabled", "isSolved", "error", "wvec", "ox", "obj"]:
        try:
            show(f"trk.{a}", to_json(t.Get(a)))
        except Exception as e:
            show(f"trk.{a} ERR", repr(e))
    print("trackers on cam:", len(cam.Trackers()), "global:", len(h.Trackers()))
    print("by name:", to_json(h.FindTrackerOnObjectByName(cam, "ProbeTrk")))

    print("=== timing 300 Gets", flush=True)
    t0 = time.time()
    for _ in range(300):
        t.Get("u")
    dt = time.time() - t0
    print(f"300 Gets in {dt:.3f}s -> {dt / 300 * 1000:.2f} ms each")
    t0 = time.time()
    for f in range(0, 24):
        cam.GetF(f, "trans")
    print(f"24 GetF(trans) in {time.time() - t0:.3f}s")
    return True


if __name__ == "__main__":
    bridge.launch()
    try:
        bridge.call(probe)
    finally:
        # leave SynthEyes open? no: close it so tests are clean
        def q(h):
            h.ClearChanged()
            h.CloseSynthEyes()
        try:
            bridge.call(q, auto_launch=False)
        except Exception as e:
            print("close err", e)
