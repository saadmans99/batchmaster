"""A stand-in workload for demos and tests.

    python demos/work.py --cpu 3                burn 3 seconds of CPU time (not wall time), printing progress
    python demos/work.py --cpu 2 --mem 300      also hold 300 MB of memory while working
    python demos/work.py --cpu 5 --leak 100     allocate 100 MB more every second (a memory leak)
    python demos/work.py --cpu 1 --fail 3       exit with code 3 at the end
    python demos/work.py --sleep 2              just wait 2 seconds

CPU time is used instead of a sleep so that a paused (suspended) job really makes no progress: a job
that needs 3 s of CPU finishes only after it has actually been given 3 s on a processor.
"""
import argparse
import sys
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cpu", type=float, default=0.0, help="seconds of CPU time to burn")
    ap.add_argument("--sleep", type=float, default=0.0, help="seconds to sleep first")
    ap.add_argument("--mem", type=int, default=0, help="MB to allocate and hold")
    ap.add_argument("--leak", type=int, default=0, help="MB to allocate per second of work")
    ap.add_argument("--fail", type=int, default=0, help="exit code to finish with")
    ap.add_argument("--label", default="work")
    a = ap.parse_args()

    hold = [b"\x01" * (a.mem * 2**20)] if a.mem else []
    if a.sleep:
        print(f"[{a.label}] sleeping {a.sleep:g}s", flush=True)
        time.sleep(a.sleep)
    start, last_report, last_leak = time.process_time(), -1, 0.0
    while a.cpu and (used := time.process_time() - start) < a.cpu:
        for _ in range(20000):
            pass
        pct = int(used / a.cpu * 10)
        if pct != last_report:
            last_report = pct
            print(f"[{a.label}] {pct * 10:3d}%  cpu {used:5.2f}/{a.cpu:g}s"
                  + (f"  holding {sum(len(b) for b in hold) // 2**20} MB" if hold else ""), flush=True)
        if a.leak and used - last_leak >= 0.25:
            last_leak = used
            hold.append(b"\x01" * (a.leak * 2**20 // 4))
    print(f"[{a.label}] finished", flush=True)
    sys.exit(a.fail)


if __name__ == "__main__":
    main()
