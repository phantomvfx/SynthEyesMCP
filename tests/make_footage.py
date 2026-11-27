"""Generate a tiny synthetic test plate (pure stdlib): a textured background
with high-contrast squares that drift to the right, 24 frames, 320x180 PNG.
Good enough to exercise shot creation, trackers and attribute access.
"""
import os
import struct
import sys
import zlib

W, H, N = 320, 180, 24


def png(path, rows):
    raw = b"".join(b"\x00" + bytes(r) for r in rows)  # filter 0, grayscale 8bit

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 0, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw, 6)))
        f.write(chunk(b"IEND", b""))


def frame(i):
    # deterministic noisy background
    rows = [[(x * 7 + y * 13 + (x * y) % 29) % 40 + 100 for x in range(W)]
            for y in range(H)]
    # squares at fixed world spots, parallax-shifted by frame
    spots = [(40, 40, 18), (120, 110, 22), (220, 50, 16), (260, 130, 20),
             (170, 75, 14), (70, 140, 16)]
    for k, (cx, cy, s) in enumerate(spots):
        dx = int(i * (1 + k % 3))
        for y in range(max(0, cy - s // 2), min(H, cy + s // 2)):
            for x in range(max(0, cx - s // 2 + dx), min(W, cx + s // 2 + dx)):
                rows[y][x] = 20 if (k % 2 == 0) else 235
    return rows


def main(outdir):
    os.makedirs(outdir, exist_ok=True)
    for i in range(N):
        png(os.path.join(outdir, f"plate.{i + 1:04d}.png"), frame(i))
    print(f"wrote {N} frames to {outdir}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else
         os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "plate"))
