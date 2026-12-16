"""FCFS, SJF / SRTF, Priority (with aging), Round Robin."""
from collections import deque

from ..registry import registry
from .base import KeyedPolicy, Policy

DEFAULT_GUESS = 5.0   # seconds assumed for a job with no estimate and no history


class _Queue(Policy):
    """Plain FIFO ready queue."""

    def __init__(self):
        self._q = deque()

    def add(self, job, now, reason):
        self._q.append(job)

    def pick(self, now):
        return self._q.popleft() if self._q else None

    def remove(self, job):
        for j in self._q:
            if j is job:
                self._q.remove(j)
                return True
        return False

    def ready(self, now=None):
        return list(self._q)


@registry.register("policy", "fcfs")
class FCFS(_Queue):
    """First come, first served: run jobs in the order they became ready, each to completion."""
    name = "fcfs"


@registry.register("policy", "sjf")
class SJF(KeyedPolicy):
    """Shortest job first. A job's length is its --estimate, or else the exponential average of the
    measured run times of earlier jobs with the same name: tau(n+1) = alpha * t(n) + (1 - alpha) * tau(n)."""
    name = "sjf"

    def __init__(self, preemptive=False):
        super().__init__()
        self.preemptive = bool(preemptive)

    def length(self, job):
        e = job.expected()
        return DEFAULT_GUESS if e is None else e

    def key(self, job):
        return self.length(job)

    def options(self):
        return {"preemptive": int(self.preemptive)} if self.preemptive else {}


@registry.register("policy", "srtf")
class SRTF(SJF):
    """Shortest remaining time first = preemptive SJF: a newly ready job with less work left than
    a running job's remaining time takes its slot."""
    name = "srtf"

    def __init__(self):
        super().__init__(preemptive=True)

    def key(self, job):
        return self.length(job) - job.time_in("running", self.now)

    def options(self):
        return {}


@registry.register("policy", "priority")
class Priority(KeyedPolicy):
    """Lowest priority number first. aging=N: every N seconds a job waits in the ready queue its
    priority improves by one step, so low-priority jobs cannot starve."""
    name = "priority"

    def __init__(self, preemptive=False, aging=0):
        super().__init__()
        if aging < 0:
            raise ValueError("aging must be >= 0")
        self.preemptive, self.aging, self.enqueued = bool(preemptive), aging, {}

    def add(self, job, now, reason):
        self.enqueued[job.id] = now
        super().add(job, now, reason)

    def pick(self, now):
        job = super().pick(now)
        if job is not None:
            self.enqueued.pop(job.id, None)                     # a running job does not age
        return job

    def remove(self, job):
        self.enqueued.pop(job.id, None)
        return super().remove(job)

    def boost(self, job):
        if not self.aging or job.id not in self.enqueued:
            return 0
        return int((self.now - self.enqueued[job.id]) // self.aging)

    def key(self, job):
        return job.priority - self.boost(job)

    def options(self):
        o = {}
        if self.preemptive:
            o["preemptive"] = 1
        if self.aging:
            o["aging"] = self.aging
        return o


@registry.register("policy", "rr")
class RoundRobin(_Queue):
    """Round robin: jobs take turns, each running for at most `quantum` seconds before the next one."""
    name = "rr"

    def __init__(self, quantum=2.0):
        super().__init__()
        if quantum <= 0:
            raise ValueError("quantum must be > 0")
        self.quantum = quantum

    def time_slice(self, job):
        return self.quantum

    def options(self):
        return {"quantum": self.quantum}
