"""FCFS, SJF / SRTF, Priority, Round Robin."""
from collections import deque

from ..registry import registry
from .base import KeyedScheduler, Scheduler, next_burst


@registry.register("scheduler", "fcfs")
class FCFS(Scheduler):
    def __init__(self):
        self._q = deque()

    def add(self, p, now, reason):
        self._q.append(p)

    def pick(self, now):
        return self._q.popleft() if self._q else None

    def ready(self):
        return list(self._q)


@registry.register("scheduler", "sjf")
class SJF(KeyedScheduler):
    """Shortest job first (non-preemptive). Uses the true length of the next burst."""

    def __init__(self, preemptive=False, predict="exact", alpha=0.5, tau0=10):
        """predict="exact" uses the true next burst; predict="exp" uses the classic exponential average
        tau(n+1) = alpha * t(n) + (1 - alpha) * tau(n) of the measured CPU bursts (initial guess tau0)."""
        super().__init__()
        if predict not in ("exact", "exp"):
            raise ValueError("predict must be exact or exp")
        self.preemptive, self.predict, self.alpha, self.tau0 = preemptive, predict, alpha, tau0

    def add(self, p, now, reason):
        if self.predict == "exp" and reason == "wakeup" and p.ext.get("_burst_cpu") is not None:
            actual = p.cpu_time - p.ext.pop("_burst_cpu")                  # the CPU burst that just ended in an I/O wait
            taus = p.ext.setdefault("taus", [self.tau0])
            taus.append(self.alpha * actual + (1 - self.alpha) * taus[-1])
        super().add(p, now, reason)

    def pick(self, now):
        p = super().pick(now)
        if p is not None and self.predict == "exp" and p.ext.get("_burst_cpu") is None:
            p.ext["_burst_cpu"] = p.cpu_time
        return p

    def key(self, p):
        if self.predict == "exp":
            tau = p.ext.get("taus", [self.tau0])[-1]
            return tau - (p.cpu_time - p.ext["_burst_cpu"] if p.ext.get("_burst_cpu") is not None else 0)
        return next_burst(p)


@registry.register("scheduler", "srtf")
class SRTF(SJF):
    """Shortest remaining time first = preemptive SJF."""

    def __init__(self):
        super().__init__(preemptive=True)


@registry.register("scheduler", "priority")
class Priority(KeyedScheduler):
    """Lower number = higher priority (classic) unless high_is_better=True."""

    def __init__(self, preemptive=False, high_is_better=False, aging=0):
        """aging=N: every N ticks a process waits in the ready queue its priority improves by one step (no starvation)."""
        super().__init__()
        self.preemptive = preemptive
        self.sign = -1 if high_is_better else 1
        self.aging, self.enqueued = aging, {}

    def add(self, p, now, reason):
        self.enqueued[p.pid] = now
        super().add(p, now, reason)

    def pick(self, now):
        p = super().pick(now)
        if p is not None:
            self.enqueued.pop(p.pid, None)                                   # a running process does not age
        return p

    def key(self, p):
        boost = (self.now - self.enqueued[p.pid]) // self.aging if self.aging and p.pid in self.enqueued else 0
        return self.sign * p.priority - boost


@registry.register("scheduler", "rr")
class RoundRobin(Scheduler):
    def __init__(self, quantum=4):
        if quantum < 1:
            raise ValueError("quantum must be >= 1")
        self.quantum = quantum
        self._q = deque()

    def add(self, p, now, reason):
        self._q.append(p)

    def pick(self, now):
        return self._q.popleft() if self._q else None

    def time_slice(self, p):
        return self.quantum

    def ready(self):
        return list(self._q)
