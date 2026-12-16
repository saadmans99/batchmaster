"""Scheduler interface. The kernel only ever calls these methods.

add(p, now, reason)   p became ready. reason: "new" | "wakeup" | "preempt" | "quantum"
pick(now)             remove and return the next process to run (None if nothing is ready)
should_preempt(r, now) should the running process r give up the CPU right now?
time_slice(p)         quantum for p, or None for no time slicing
"""
import itertools

from ..process import COST


class Scheduler:
    name = "base"

    def add(self, p, now, reason):
        raise NotImplementedError

    def pick(self, now):
        raise NotImplementedError

    def should_preempt(self, running, now):
        return False

    def time_slice(self, p):
        return None

    def ready(self):
        """Ready processes, for introspection / UI."""
        return []


def next_burst(p):
    """Length of the CPU burst p is on (remaining if started) or about to start."""
    ins = p.current()
    if ins is None or ins.op not in COST:
        return 0
    return p.remaining if p.started else COST[ins.op](ins.args)


class KeyedScheduler(Scheduler):
    """Picks the ready process with the smallest key(); ties go to whoever became ready first."""
    preemptive = False
    now = 0

    def __init__(self):
        self._ready = []
        self._seq = itertools.count()

    def key(self, p):
        raise NotImplementedError

    def add(self, p, now, reason):
        self.now = now
        self._ready.append((next(self._seq), p))

    def _best(self):
        return min(self._ready, key=lambda e: (self.key(e[1]), e[0]), default=None)

    def pick(self, now):
        self.now = now
        best = self._best()
        if best is None:
            return None
        self._ready.remove(best)
        return best[1]

    def should_preempt(self, running, now):
        self.now = now
        if not self.preemptive:
            return False
        best = self._best()
        return best is not None and self.key(best[1]) < self.key(running)

    def ready(self):
        return [p for _, p in self._ready]
