"""Compresses every web-server log in data/logs into output/archive/*.gz (maximum compression) and reports the savings.

    python tools/compress_logs.py              one archive set
    python tools/compress_logs.py --copies 8   eight archive sets (archive-1 ... archive-8), a longer disk + CPU job
"""
import argparse
import gzip
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "tools"))
import make_data  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--copies", type=int, default=1)
    a = ap.parse_args()
    make_data.ensure()
    src = os.path.join(HERE, "data", "logs")
    t0, before, after = time.time(), 0, 0
    for copy in range(1, a.copies + 1):
        dst = os.path.join(HERE, "output", "archive" if a.copies == 1 else f"archive-{copy}")
        os.makedirs(dst, exist_ok=True)
        for name in sorted(os.listdir(src)):
            plain, packed = os.path.join(src, name), os.path.join(dst, name + ".gz")
            with open(plain, "rb") as fin, gzip.open(packed, "wb", compresslevel=9) as fout:
                shutil.copyfileobj(fin, fout, 1 << 20)
            before += os.path.getsize(plain)
            after += os.path.getsize(packed)
            print(f"[compress] set {copy}/{a.copies} {name}: {os.path.getsize(plain) / 2**20:.1f} MB -> "
                  f"{os.path.getsize(packed) / 2**20:.2f} MB", flush=True)
    print(f"[compress] {before / 2**20:.1f} MB -> {after / 2**20:.2f} MB ({100 - after * 100 / before:.0f}% smaller) "
          f"in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
