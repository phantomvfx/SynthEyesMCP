"""Exploratory (untracked): run export_pointcloud on the rooftop fixture
(deliver_proj, PF0018_010, v1) so the Blender layout tasks have pointcloud.json,
then close SynthEyes. Run: .venv\\Scripts\\python.exe tests\\explore_pointcloud_rooftop.py"""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import server  # noqa: E402

PROJ = os.path.join(HERE, "data", "out", "deliver_proj")
V = os.path.join(PROJ, "shots", "PF0018_010", "track", "v001")
sni = os.path.join(V, "PF0018_010_track_v001.sni")
man_before = json.load(open(os.path.join(V, "manifest.json")))
m0 = os.path.getmtime(sni)
try:
    r = server.export_pointcloud(PROJ, "PF0018_010", 1, overwrite=os.path.exists(os.path.join(V, "pointcloud.json")))
    print(json.dumps(r, indent=1))
finally:
    print(server.close_syntheyes(discard_changes=False))
man = json.load(open(os.path.join(V, "manifest.json")))
pc = json.load(open(os.path.join(V, "pointcloud.json")))
print("sni untouched:", os.path.getmtime(sni) == m0)
print("manifest: only files.pointcloud added:",
      {k: v for k, v in man.items() if k != "files"} == {k: v for k, v in man_before.items() if k != "files"},
      man["files"].get("pointcloud"), sorted(set(man["files"]) - set(man_before["files"])))
print("frames", pc["frames"], "image_size", pc["image_size"], "coords", pc["coords"],
      "step", pc["sampling"]["step"], "sampled", len(pc["sampling"]["frames"]),
      "trackers", len(pc["trackers"]), "far", sum(t["far"] for t in pc["trackers"]))
t = pc["trackers"][0]
print(t["name"], t["pos"], t["error_hpix"], round(t["lifetime"], 3), list(t["uv"].items())[:2])
