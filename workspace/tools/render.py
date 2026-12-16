"""Renders a Mandelbrot fractal to output/mandelbrot.bmp using several worker processes.

    python tools/render.py --workers 4 --width 1600 --iter 1500

The job itself starts child processes (one per worker), so pausing it in Batchmaster suspends the whole process tree
and killing it ends every worker. Open the .bmp in Windows Photos when it is done.
"""
import argparse
import multiprocessing as mp
import os
import struct
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_ITER = 220                                     # changed by --iter


def row(args):
    y, width, height, max_iter = args
    global MAX_ITER
    MAX_ITER = max_iter
    out = bytearray()
    ci = (y / height) * 2.4 - 1.2
    for x in range(width):
        cr = (x / width) * 3.4 - 2.4
        zr = zi = 0.0
        n = 0
        while zr * zr + zi * zi < 4.0 and n < MAX_ITER:
            zr, zi = zr * zr - zi * zi + cr, 2 * zr * zi + ci
            n += 1
        if n == MAX_ITER:
            out += b"\x18\x10\x10"                               # inside: dark (BMP stores blue, green, red)
        else:
            t = n / MAX_ITER
            out += bytes((int(255 * min(1, 3 * t)), int(255 * t ** 0.5), int(120 + 135 * t) % 256))
    return y, bytes(out)


def write_bmp(path, width, height, rows):
    pad = (4 - width * 3 % 4) % 4
    size = 54 + (width * 3 + pad) * height
    with open(path, "wb") as f:
        f.write(b"BM" + struct.pack("<IHHI", size, 0, 0, 54))
        f.write(struct.pack("<IiiHHIIiiII", 40, width, height, 1, 24, 0, size - 54, 2835, 2835, 0, 0))
        for y in range(height):                                  # BMP rows go bottom-up
            f.write(rows[y] + b"\x00" * pad)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--width", type=int, default=1200)
    ap.add_argument("--iter", type=int, default=220, help="detail: more iterations = more CPU work")
    a = ap.parse_args()
    width, height = a.width, a.width * 2 // 3
    t0 = time.time()
    print(f"[render] {width}x{height} pixels on {a.workers} worker processes", flush=True)
    rows = [None] * height
    with mp.Pool(a.workers) as pool:
        for i, (y, data) in enumerate(pool.imap_unordered(row, [(y, width, height, a.iter) for y in range(height)], chunksize=8), 1):
            rows[y] = data
            if i % (height // 10) == 0:
                print(f"[render] {i * 100 // height:3d}%  ({time.time() - t0:.1f}s)", flush=True)
    out = os.path.join(HERE, "output")
    os.makedirs(out, exist_ok=True)
    write_bmp(os.path.join(out, "mandelbrot.bmp"), width, height, rows)
    print(f"[render] wrote output/mandelbrot.bmp in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
