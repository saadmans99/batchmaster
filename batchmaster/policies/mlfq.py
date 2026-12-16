"""Multilevel feedback queue.

quanta=[q0, q1, ...] gives the time slice (seconds) of each round-robin level; one extra last level is FCFS.
New jobs enter level 0. A job that uses up its whole quantum is demoted one level; a job that blocks
for resources keeps its level; a job arriving in a higher level preempts one running in a lower level.
Short jobs therefore finish quickly in the top levels while long jobs sink to the bottom.
"""
from collections import deque

from ..registry import registry
from .base import Policy


@registry.register("policy", "mlfq")
class MLFQ(Policy):
    """Multilevel feedback queue: short jobs finish in the fast top levels, long ones sink to the bottom."""
    name = "mlfq"
    preemptive = True

    def __init__(self, quanta=(1.0, 2.0)):
        if isinstance(quanta, (int, float)):
            quanta = [quanta]
        self.quanta = [float(q) for q in quanta]
        if not self.quanta or any(q <= 0 for q in self.quanta):
            raise ValueError("quanta must be positive numbers")
        self._queues = [deque() for _ in range(len(self.quanta) + 1)]

    @staticmethod
    def level(job):
        return job.ext.get("mlfq_level", 0)

    def add(self, job, now, reason):
        lvl = min(self.level(job), len(self._queues) - 1)
        if reason == "quantum":
            lvl = min(lvl + 1, len(self._queues) - 1)
        job.ext["mlfq_level"] = lvl
        self._queues[lvl].append(job)

    def pick(self, now):
        for q in self._queues:
            if q:
                return q.popleft()
        return None

    def remove(self, job):
        for q in self._queues:
            for j in q:
                if j is job:
                    q.remove(j)
                    return True
        return False

    def should_preempt(self, job, now):
        return any(self._queues[i] for i in range(min(self.level(job), len(self._queues))))

    def badness(self, job):
        return self.level(job)

    def time_slice(self, job):
        lvl = self.level(job)
        return self.quanta[lvl] if lvl < len(self.quanta) else None

    def ready(self, now=None):
        return [j for q in self._queues for j in q]

    def options(self):
        return {"quanta": "/".join(f"{q:g}" for q in self.quanta)}
