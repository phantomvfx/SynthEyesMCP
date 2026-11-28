"""Runs INSIDE headless Nuke (`Nuke17.0.exe -t nuke_comp.py <job.json>`), started by
the SynthEyes MCP tool build_nuke_comp. Never run it in an artist's live Nuke.

mode "build": new script with the ACES 1.3 OCIO config, paste the SynthEyes .nk,
set Root from the delivery manifest, plate Read as ACES2065-1, add
  Write_layout_png : undistorted (overscan) plate -> PNG, sRGB - Display /
                     ACES 1.0 - SDR Video, 8 bit  (rendered: the layout plates)
  Write_qc_png     : SynthEyes' undistorted CG-over-plate merge (a few frames)
  Write_comp_exr   : final redistorted comp -> EXR ACES2065-1 (NOT rendered)
save the comp, render QC + PNGs.
mode "verify": reopen the saved comp and report what it really contains.

Progress and results go to job["status_file"] (JSON, rewritten atomically)."""
import json
import os
import sys
import time
import traceback

import nuke

DISPLAY, VIEW = "sRGB - Display", "ACES 1.0 - SDR Video"
PLATE_CS = "ACES2065-1"

job = json.load(open(sys.argv[-1], encoding="utf-8"))
state = {"mode": job["mode"], "stage": "starting", "pid": os.getpid(),
         "nuke": nuke.NUKE_VERSION_STRING, "started": time.time()}


def put(**kw):
    state.update(kw, updated=time.time())
    tmp = job["status_file"] + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, job["status_file"])


def pick_config():
    vals = [v.split("\t")[0] for v in nuke.root()["OCIO_config"].values()]
    for v in vals:
        if "studio-config" in v and "aces-v1.3" in v:
            return v
    raise RuntimeError(f"no ACES 1.3 studio OCIO config in this Nuke: {vals}")


def fmt(n):
    return [int(n.width()), int(n.height())]


def find_nodes():
    reads = nuke.allNodes("Read")
    und = [n for n in nuke.allNodes("LensDistortion2") if n["output"].value() == "Undistort"]
    v_final = nuke.toNode("Cam1Viewer")
    v_un = nuke.toNode("Cam1UnViewer")
    return {"read": reads[0] if len(reads) == 1 else None,
            "undistort": und[0] if und else None,
            "final": v_final.input(0) if v_final else None,
            "qc": (v_un or v_final).input(0) if (v_un or v_final) else None}


def build():
    r = nuke.root()
    r["colorManagement"].setValue("OCIO")
    cfg = pick_config()
    r["OCIO_config"].setValue(cfg)            # BEFORE paste: real colourspace menus
    nuke.nodePaste(job["syntheyes_nk"])
    w, h = job["format"]
    fname = f"{job['shot']}_{w}x{h}"
    nuke.addFormat(f"{w} {h} 0 0 {w} {h} 1 {fname}")
    r["format"].setValue(fname)
    r["first_frame"].setValue(job["frames"][0])
    r["last_frame"].setValue(job["frames"][1])
    r["lock_range"].setValue(True)
    fps = job["fps"]
    for base in (24, 30, 48, 60, 120):          # snap NTSC rates to the exact ratio
        if abs(fps - base * 1000 / 1001) < 1e-4:
            fps = base * 1000.0 / 1001.0
    r["fps"].setValue(fps)
    nd = find_nodes()
    if nd["read"] is None or nd["final"] is None:
        raise RuntimeError(f"unexpected SynthEyes script: reads={len(nuke.allNodes('Read'))}, "
                           f"Cam1Viewer={'yes' if nd['final'] else 'no'}")
    rd = nd["read"]
    if not any(v.split("\t")[0] == PLATE_CS for v in rd["colorspace"].values()):
        raise RuntimeError(f"{PLATE_CS} not in the Read colourspace menu ({cfg})")
    rd["colorspace"].setValue(PLATE_CS)
    rd["name"].setValue("Read_plate")
    src = nd["undistort"] or rd
    x, y = src.xpos(), src.ypos()

    def display_write(name, inp, path, xoff):
        wr = nuke.nodes.Write(name=name, file=path, file_type="png", channels="rgb")
        wr["datatype"].setValue("8 bit")
        wr["transformType"].setValue("display")
        wr["ocioDisplay"].setValue(DISPLAY)
        wr["ocioView"].setValue(VIEW)
        wr["create_directories"].setValue(True)
        wr.setInput(0, inp)
        wr.setXYpos(x + xoff, y + 120)
        return wr
    wpng = display_write("Write_layout_png", src, job["png_path"], -150)
    wqc = display_write("Write_qc_png", nd["qc"], job["qc_path"], 150)
    wqc.setXYpos(nd["qc"].xpos(), nd["qc"].ypos() + 120)
    wexr = nuke.nodes.Write(name="Write_comp_exr", file=job["exr_path"], file_type="exr",
                            channels="rgb")
    wexr["colorspace"].setValue(PLATE_CS)
    wexr["datatype"].setValue("16 bit half")
    wexr["create_directories"].setValue(True)
    wexr.setInput(0, nd["final"])
    wexr.setXYpos(nd["final"].xpos(), nd["final"].ypos() + 120)
    # SynthEyes' final merge lays its tracker cubes over the plate: a check, not a
    # comp. Disabled, Merge2 passes input B (the plate), so Write_comp_exr renders
    # a clean plate until real CG goes in.
    fin = nd["final"]
    if fin.Class() == "Merge2":
        fin["disable"].setValue(True)
        fin["label"].setValue("SynthEyes cubes over plate\n(enable to check the track)")
    note = nuke.nodes.StickyNote(label=job["note"], xpos=x - 600, ypos=y - 300)
    note["note_font_size"].setValue(14)
    os.makedirs(os.path.dirname(job["comp_nk"]), exist_ok=True)
    nuke.scriptSaveAs(job["comp_nk"], overwrite=1)
    put(stage="saved", comp_nk=job["comp_nk"], ocio_config=cfg,
        png_source=src.name(), final=nd["final"].name(), qc=nd["qc"].name())
    for f in job["qc_frames"]:
        put(stage="qc", frame=f)
        nuke.execute(wqc, f, f)
    if job["render_png"]:
        a, b = job.get("png_frames") or job["frames"]   # png_frames: tests only
        for f in range(a, b + 1):              # frame by frame: progress + resumable
            put(stage="png", frame=f, done=f - a, total=b - a + 1)
            nuke.execute(wpng, f, f)
    # the delivered plates/QC must not be overwritten by a later Render All
    for wr in (wpng, wqc):
        wr["disable"].setValue(True)
        wr["label"].setValue("delivered; re-enable only to re-render")
    nuke.scriptSaveAs(job["comp_nk"], overwrite=1)
    put(stage="done")


def verify():
    if not os.path.isfile(job["comp_nk"]):
        raise RuntimeError(f"no comp to verify: {job['comp_nk']}")
    nuke.scriptOpen(job["comp_nk"])
    r = nuke.root()
    nd = find_nodes()
    out = {"ocio_config": r["OCIO_config"].value(), "color_management": r["colorManagement"].value(),
           "format": [r.format().width(), r.format().height()],
           "frames": [int(r["first_frame"].value()), int(r["last_frame"].value())],
           "fps": r["fps"].value(),
           "read_colorspace": nd["read"]["colorspace"].value() if nd["read"] else None,
           "read_file": nd["read"]["file"].value() if nd["read"] else None,
           "undistort": fmt(nd["undistort"]) if nd["undistort"] else None,
           "final": fmt(nd["final"]) if nd["final"] else None}
    rn = nuke.allNodes("ScanlineRender")
    out["scanline"] = fmt(rn[0]) if rn else None
    for wn in ("Write_layout_png", "Write_qc_png", "Write_comp_exr"):
        w = nuke.toNode(wn)
        out[wn] = None if w is None else {
            "file": w["file"].value(), "input": w.input(0).name() if w.input(0) else None,
            "transform": w["transformType"].value(), "display": w["ocioDisplay"].value(),
            "view": w["ocioView"].value(), "colorspace": w["colorspace"].value(),
            "datatype": w["datatype"].value(), "size": fmt(w),
            "disabled": bool(w["disable"].value())}
    out["final_disabled"] = bool(nd["final"]["disable"].value()) if nd["final"] else None
    out["exr_roundtrip"] = exr_roundtrip(nd)
    put(stage="verified", verify=out)


def exr_roundtrip(nd):
    """Render one frame of Write_comp_exr (to a temp file; the comp is not saved)
    and compare the file's raw values with the plate EXR's: the clean comp must
    give back the plate (ACES2065-1 in -> working space -> ACES2065-1 out)."""
    w = nuke.toNode("Write_comp_exr")
    if w is None or nd["read"] is None:
        return None
    f = int(job["frames"][0] + job["frames"][1]) // 2
    tmp = os.path.join(os.path.dirname(job["status_file"]), "_verify_roundtrip.####.exr")
    w["file"].setValue(tmp.replace("\\", "/"))
    nuke.execute(w, f, f)
    out_file = tmp.replace("####", f"{f:04d}")
    src = nuke.nodes.Read(file=nd["read"]["file"].value(), first=f, last=f, raw=True)
    dst = nuke.nodes.Read(file=out_file.replace("\\", "/"), raw=True)
    W, H = src.width(), src.height()
    worst, n, total, examples = 0.0, 0, 0.0, []
    for i in range(5):
        for j in range(4):
            x, y = (i + 0.5) * W / 5, (j + 0.5) * H / 4
            for ch in ("rgba.red", "rgba.green", "rgba.blue"):
                a = src.sample(ch, x, y, frame=f)
                b = dst.sample(ch, x, y, frame=f)
                worst = max(worst, abs(a - b) / max(abs(a), 0.05))
                total += abs(a)
                n += 1
                if len(examples) < 3:
                    examples.append([round(a, 5), round(b, 5)])
    try:
        os.remove(out_file)
    except OSError:
        pass
    if total == 0:                     # an all-black read would "match" too
        worst = 1.0
    return {"frame": f, "samples": n, "max_rel_diff": worst, "examples_src_out": examples,
            "sizes": [[W, H], [dst.width(), dst.height()]]}


try:
    build() if job["mode"] == "build" else verify()
except Exception as e:
    put(stage="failed", error=f"{type(e).__name__}: {e}", trace=traceback.format_exc()[-2000:])
    sys.exit(1)
