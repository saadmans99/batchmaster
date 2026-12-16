"""Multilevel feedback queue.

quanta=[q0, q1, ...] gives the time slice of each RR level; one extra last level is FCFS.
New processes enter level 0, burn through their quantum -> demoted one level, a process that
blocks for I/O keeps its level, and a process arriving in a higher queue preempts a lower one.
"""
from collections import deque

from ..registry import registry
from .base import Scheduler


@registry.register("scheduler", "mlfq")
class MLFQ(Scheduler):
    def __init__(self, quanta=(4, 8)):
        self.quanta = list(quanta)
        self._queues = [deque() for _ in range(len(self.quanta) + 1)]

    @staticmethod
    def level(p):
        return p.ext.get("mlfq_level", 0)

    def add(self, p, now, reason):
        lvl = self.level(p)
        if reason == "quantum":
            lvl = min(lvl + 1, len(self._queues) - 1)
        p.ext["mlfq_level"] = lvl
        self._queues[lvl].append(p)

    def pick(self, now):
        for q in self._queues:
            if q:
                return q.popleft()
        return None

    def should_preempt(self, running, now):
        return any(self._queues[i] for i in range(self.level(running)))

    def time_slice(self, p):
        lvl = self.level(p)
        return self.quanta[lvl] if lvl < len(self.quanta) else None

    def ready(self):
        return [p for q in self._queues for p in q]
