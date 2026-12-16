"""Scheduling policy interface. The engine only ever calls these methods, always while holding its lock.

add(job, now, reason)     job became ready. reason: "new" | "wakeup" | "preempt" | "quantum"
pick(now)                 remove and return the job that should get the next free slot (None if none ready)
remove(job)               take a job out of the ready queue (killed / paused / policy switch)
should_preempt(job, now)  is a ready job better than the running `job`, so `job` should give up its slot?
badness(job)              among running jobs, the one with the largest badness is preempted first
time_slice(job)           seconds the job may run before it must yield (None = until it finishes)
ready(now)                the ready queue in the order jobs would be picked (for display)

Time is real (seconds, as floats). A policy may keep per-job state in job.ext.
"""
import itertools


class Policy:
    name = "base"
    preemptive = False

    def add(self, job, now, reason):
        raise NotImplementedError

    def pick(self, now):
        raise NotImplementedError

    def remove(self, job):
        raise NotImplementedError

    def should_preempt(self, job, now):
        return False

    def badness(self, job):
        return 0

    def time_slice(self, job):
        return None

    def ready(self, now=None):
        return []

    def options(self):
        return {}

    def describe(self):
        opts = ",".join(f"{k}={v}" for k, v in self.options().items())
        return f"{self.name}:{opts}" if opts else self.name


class KeyedPolicy(Policy):
    """Picks the ready job with the smallest key(); ties go to whoever became ready first."""
    now = 0.0

    def __init__(self):
        self._ready = []
        self._seq = itertools.count()

    def key(self, job):
        raise NotImplementedError

    def add(self, job, now, reason):
        self.now = now
        self._ready.append((next(self._seq), job))

    def _best(self):
        return min(self._ready, key=lambda e: (self.key(e[1]), e[0]), default=None)

    def pick(self, now):
        self.now = now
        best = self._best()
        if best is None:
            return None
        self._ready.remove(best)
        return best[1]

    def remove(self, job):
        for e in self._ready:
            if e[1] is job:
                self._ready.remove(e)
                return True
        return False

    def should_preempt(self, job, now):
        self.now = now
        if not self.preemptive:
            return False
        best = self._best()
        return best is not None and self.key(best[1]) < self.key(job)

    def badness(self, job):
        return self.key(job)

    def ready(self, now=None):
        if now is not None:
            self.now = now
        return [j for _, j in sorted(self._ready, key=lambda e: (self.key(e[1]), e[0]))]
