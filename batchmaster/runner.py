"""Real process control: start a command, stop / continue / kill its whole process tree, measure memory.

Pausing uses psutil: on Windows it suspends every thread of the process (NtSuspendProcess), on Linux /
macOS it sends SIGSTOP / SIGCONT. A command may start children (a build tool, a shell), so every
operation is applied to the process and all of its descendants.
"""
import os
import subprocess
import sys

import psutil

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW: no console pop-ups


def launch(cmd, cwd, log_path, env=None):
    """Start `cmd` with stdout and stderr appended to log_path. Returns (Popen, psutil.Process)."""
    log = open(log_path, "ab", buffering=0)
    try:
        proc = subprocess.Popen(cmd, cwd=cwd or None, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env, creationflags=_NO_WINDOW,
                                shell=False)
    finally:
        log.close()                               # the child has its own handle now
    try:
        ps = psutil.Process(proc.pid)
    except psutil.Error:                          # already gone (very short command)
        ps = None
    return proc, ps


def _tree(ps):
    if ps is None:
        return []
    try:
        return [ps] + ps.children(recursive=True)
    except psutil.Error:
        return [ps]


def suspend(ps):
    """Stop the process tree. Children first, so a parent cannot start new work while we go."""
    ok = False
    for p in reversed(_tree(ps)):
        try:
            p.suspend()
            ok = True
        except psutil.Error:
            pass
    return ok


def resume(ps):
    ok = False
    for p in _tree(ps):
        try:
            p.resume()
            ok = True
        except psutil.Error:
            pass
    return ok


def kill_tree(ps):
    for p in reversed(_tree(ps)):
        try:
            p.kill()
        except psutil.Error:
            pass


def memory_mb(ps):
    """Resident memory of the whole tree in MB (working set on Windows), or None if it is gone."""
    total, alive = 0, False
    for p in _tree(ps):
        try:
            total += p.memory_info().rss
            alive = True
        except psutil.Error:
            pass
    return total / 2**20 if alive else None


def find(pid, created):
    """The process with this pid *and* creation time (pids are reused), or None."""
    if not pid:
        return None
    try:
        p = psutil.Process(pid)
        if created is None or abs(p.create_time() - created) < 0.01:
            return p
    except psutil.Error:
        pass
    return None


def created_at(ps):
    try:
        return ps.create_time()
    except (psutil.Error, AttributeError):
        return None


def system_memory_mb():
    return psutil.virtual_memory().total // 2**20


def default_env():
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")       # Python jobs: log lines appear immediately
    return env
