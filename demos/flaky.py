"""Fails on its first run and succeeds on the next (remembers the attempt in a small state file)."""
import os
import sys
import time

state = sys.argv[1] if len(sys.argv) > 1 else ".flaky-state"
time.sleep(0.5)
if not os.path.exists(state):
    open(state, "w").close()
    print("upload failed: connection reset (simulated)", flush=True)
    sys.exit(1)
os.remove(state)
print("upload succeeded", flush=True)
