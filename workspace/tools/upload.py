"""Pretends to upload the results to a server. The first attempt fails (a simulated network error), the next one
succeeds, so in Batchmaster it is retried automatically. It remembers the failed attempt in output/.upload-attempt.

    python tools/upload.py
"""
import os
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARK = os.path.join(HERE, "output", ".upload-attempt")

os.makedirs(os.path.dirname(MARK), exist_ok=True)
files = [n for n in os.listdir(os.path.dirname(MARK)) if not n.startswith(".")]
print(f"[upload] uploading {len(files)} result file(s): {', '.join(files) or 'none yet'}", flush=True)
time.sleep(1.5)
if not os.path.exists(MARK):
    open(MARK, "w").close()
    print("[upload] ERROR: connection reset by server (simulated)", flush=True)
    raise SystemExit(1)
os.remove(MARK)
print("[upload] upload complete", flush=True)
