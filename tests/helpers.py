"""Shared helpers for the tests."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
WORK = os.path.join(ROOT, "demos", "work.py")


def work(cpu=0.1, *extra, label="w"):
    """Command for a job that burns `cpu` seconds of CPU time."""
    return [PY, WORK, "--cpu", str(cpu), "--label", label, *map(str, extra)]


def finish_order(engine):
    with engine.lock:
        done = [j for j in engine.jobs.values() if j.finished_at is not None]
        return [j.name for j in sorted(done, key=lambda j: j.finished_at)]


def jobs_by_name(engine):
    with engine.lock:
        return {j.name: j for j in engine.jobs.values()}
