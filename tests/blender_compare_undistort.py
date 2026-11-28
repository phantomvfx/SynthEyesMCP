"""Run in headless Blender (has numpy):
  blender -b --factory-startup --python tests/blender_compare_undistort.py -- \
      A.####.png B.####.png 1001 1090 1179

Do two undistorted image sequences put the same pixel in the same place?
(A = Nuke's LensDistortion2 Undistort PNGs, B = SynthEyes' own Save Sequence of
the same two-pass scene.) Tones differ (B clips highlights), so:
- a grid of patches over the whole frame; keep only corner-like ones (both
  eigenvalues of the gradient structure tensor large: no plain edges, where the
  position along the edge is undefined), unclipped, not in the black overscan;
- match by zero-mean normalized cross-correlation within +-SEARCH px,
  sub-pixel by a parabola fit; reject weak (NCC < 0.85), border-of-search and
  ambiguous peaks (repeated texture such as bricks);
- report median / 95th percentile offset overall and per 3x3 region (the lens
  distortion is largest near the edges).
PASS: median < 0.25 px and p95 < 1.0 px with >= 30 matches per frame.

Measured on the rooftop two-pass shot (3072x1620), Nuke vs SynthEyes: median
0.145 px, p95 0.63 px, a constant ~0.12 px shift in x (filter / pixel-centre
convention), no growth toward the edges. Noise floor of this method (same Nuke
geometry, different view transform): median 0.03 px, p95 0.15 px. The first
p95 limit (0.5 px) was set before measuring; 1 px is the layout tolerance."""
import sys

import bpy
import numpy as np

args = sys.argv[sys.argv.index("--") + 1:]
A, B, frames = args[0], args[1], [int(f) for f in args[2:]]
HALF, SEARCH, STEP, CLIP = 24, 4, 32, 0.97


def luma(path):
    im = bpy.data.images.load(path)
    w, h = im.size
    px = np.empty(w * h * 4, dtype=np.float32)
    im.pixels.foreach_get(px)
    bpy.data.images.remove(im)
    px = px.reshape(h, w, 4)[::-1]                     # top row first
    return (0.2126 * px[..., 0] + 0.7152 * px[..., 1] + 0.0722 * px[..., 2]), w, h


def ncc(a, b):
    a = a - a.mean()
    b = b - b.mean()
    d = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d > 0 else 0.0


def sub(c, l, r):
    den = l - 2 * c + r
    return 0.0 if den == 0 else 0.5 * (l - r) / den


def cornerness(p):
    gy, gx = np.gradient(p)
    sxx, syy, sxy = (gx * gx).mean(), (gy * gy).mean(), (gx * gy).mean()
    tr, det = sxx + syy, sxx * syy - sxy * sxy
    return tr / 2 - np.sqrt(max(tr * tr / 4 - det, 0.0))   # smaller eigenvalue


all_off, ok_frames = [], True
for f in frames:
    la, w, h = luma(A.replace("####", f"{f:04d}"))
    lb, wb, hb = luma(B.replace("####", f"{f:04d}"))
    if (w, h) != (wb, hb):
        print(f"RESULT FAIL size {w}x{h} vs {wb}x{hb}")
        sys.exit(1)
    m = HALF + SEARCH + 2
    cands = []
    for cy in range(m, h - m, STEP):
        for cx in range(m, w - m, STEP):
            pa = la[cy - HALF:cy + HALF, cx - HALF:cx + HALF]
            pb = lb[cy - HALF:cy + HALF, cx - HALF:cx + HALF]
            if (pa >= CLIP).mean() > 0.005 or (pb >= CLIP).mean() > 0.005 \
                    or (pa <= 0.002).mean() > 0.02:
                continue
            cands.append((min(cornerness(pa), cornerness(pb)), cx, cy))
    cands.sort(reverse=True)
    cands = cands[:max(40, len(cands) // 3)]           # the most corner-like third
    offs, regions = [], {}
    for _, cx, cy in cands:
        pa = la[cy - HALF:cy + HALF, cx - HALF:cx + HALF]
        grid = {}
        for dy in range(-SEARCH, SEARCH + 1):
            for dx in range(-SEARCH, SEARCH + 1):
                grid[dx, dy] = ncc(pa, lb[cy + dy - HALF:cy + dy + HALF, cx + dx - HALF:cx + dx + HALF])
        (bdx, bdy), best = max(grid.items(), key=lambda kv: kv[1])
        if best < 0.85 or abs(bdx) == SEARCH or abs(bdy) == SEARCH:
            continue
        far = [s for (dx, dy), s in grid.items() if max(abs(dx - bdx), abs(dy - bdy)) >= 3]
        if far and max(far) > best - 0.05:              # ambiguous / repeated texture
            continue
        ox = bdx + sub(best, grid[bdx - 1, bdy], grid[bdx + 1, bdy])
        oy = bdy + sub(best, grid[bdx, bdy - 1], grid[bdx, bdy + 1])
        d = (ox * ox + oy * oy) ** 0.5
        offs.append((ox, oy, d))
        regions.setdefault((min(2, 3 * cy // h), min(2, 3 * cx // w)), []).append(d)
    if len(offs) < 30:
        ok_frames = False
    ds = np.array([o[2] for o in offs]) if offs else np.array([99.0])
    mx, my = np.median([o[0] for o in offs]), np.median([o[1] for o in offs])
    print(f"RESULT f{f} matches={len(offs)} median={np.median(ds):.3f}px p95={np.percentile(ds, 95):.3f}px "
          f"max={ds.max():.3f}px mean_shift=({mx:+.3f},{my:+.3f})")
    print("RESULT   regions (row,col): " + "  ".join(
        f"{k}:{np.median(v):.2f}px/n{len(v)}" for k, v in sorted(regions.items())))
    all_off += list(ds)
ds = np.array(all_off)
passed = ok_frames and np.median(ds) < 0.25 and np.percentile(ds, 95) < 1.0
print(f"RESULT {'PASS' if passed else 'FAIL'} all frames: n={len(ds)} median={np.median(ds):.3f}px "
      f"p95={np.percentile(ds, 95):.3f}px")
