"""The `disk` subsystem: a single-arm disk serving cylinder requests under a scheduling policy.

  diskio C1 [C2 ...]   issue one request per cylinder (the scheduler may serve them in any order); the process
                       sleeps until ALL of them are done.  Serving a request costs
                       transfer + ceil(distance / seek_div) ticks, where distance is how far the arm moves.

Config under "subsystems": {"disk": {...}}:  cylinders, policy (fcfs|sstf|scan|cscan|look|clook), head (start
cylinder), direction (up|down), seek_div (cylinders crossed per tick), transfer (ticks per request).
"""
import math

from ..errors import SimulationError
from ..ops import Outcome
from ..process import COST
from ..registry import registry
from ..sync import UnitOp
from .policies import make_disk_policy


@registry.register("subsystem", "disk")
class Disk:
    always = False

    def __init__(self, cylinders=200, policy="fcfs", head=0, direction="up", seek_div=10, transfer=1):
        self.cylinders, self.policy_name, self.head, self.seek_div, self.transfer = cylinders, policy, head, seek_div, transfer
        self.policy = make_disk_policy(policy, cylinders, direction)
        self.pending, self.current = [], None           # pending: [{"proc","cyl","batch","t"}]
        self.batches, self.next_id = {}, 0
        self.movement = 0
        self.served = []                                # [{"cyl","t_start","t_done","pid","wait"}]
        self.trace = [(0, head)]
        self.k = None

    def attach(self, kernel):
        self.k = kernel

    def log(self, op, pid, **kw):
        self.k.log.emit(self.k.now, "disk", pid, op=op, **kw)

    # -- API used by instructions / the file system ---------------------------------
    def submit(self, p, cyls, ordered=False):
        for c in cyls:
            if not 0 <= c < self.cylinders:
                raise SimulationError(f"{p.pid}: cylinder {c} is outside the disk (0..{self.cylinders - 1})")
        if not cyls:
            return Outcome.NEXT
        self.next_id += 1
        b = {"proc": p, "remaining": len(cyls), "queue": list(cyls) if ordered else [], "ordered": ordered}
        self.batches[self.next_id] = b
        for c in (cyls[:1] if ordered else cyls):
            self._enqueue(self.next_id, p, c)
        if ordered:
            b["queue"].pop(0)
        self.k.block_reason(p, f"disk: {len(cyls)} request(s) queued")
        return Outcome.BLOCK

    def _enqueue(self, batch, p, cyl):
        self.pending.append({"proc": p, "cyl": cyl, "batch": batch, "t": self.k.now})
        self.log("request", p.pid, cyl=cyl)

    def busy(self):
        return bool(self.pending) or self.current is not None

    # -- time -----------------------------------------------------------------------
    def on_tick(self, kernel, t):
        if self.current and self.current["done"] <= t:
            req = self.current
            self.current = None
            self.head = req["cyl"]
            self.trace.append((t, self.head))
            self.log("done", req["proc"].pid, cyl=req["cyl"])
            b = self.batches[req["batch"]]
            b["remaining"] -= 1
            if b["ordered"] and b["queue"]:
                self._enqueue(req["batch"], b["proc"], b["queue"].pop(0))
            if b["remaining"] == 0:
                del self.batches[req["batch"]]
                kernel.wake(b["proc"])
        if self.current is None and self.pending:
            self._start(t)

    def _start(self, t):
        i, via = self.policy.choose(self.head, [r["cyl"] for r in self.pending])
        req = self.pending.pop(i)
        dist, pos = 0, self.head
        for stop in via + [req["cyl"]]:
            dist += abs(stop - pos)
            pos = stop
        self.movement += dist
        ticks = self.transfer + math.ceil(dist / self.seek_div)
        self.current = {**req, "done": t + ticks}
        self.served.append({"cyl": req["cyl"], "pid": req["proc"].pid, "t_start": t, "t_done": t + ticks, "wait": t - req["t"], "moved": dist})
        self.log("start", req["proc"].pid, cyl=req["cyl"], moved=dist, ticks=ticks)

    def summary(self):
        waits = [s["wait"] for s in self.served]
        return {"policy": self.policy_name, "cylinders": self.cylinders, "requests": len(self.served), "head_movement": self.movement,
                "order": [s["cyl"] for s in self.served], "max_wait": max(waits, default=0),
                "mean_wait": round(sum(waits) / len(waits), 2) if waits else 0.0, "trace": self.trace, "served": self.served}


def disk_of(kernel):
    try:
        return kernel.subsystems["disk"]
    except KeyError:
        raise SimulationError("no 'disk' subsystem is configured (add subsystems.disk to the scenario)") from None


@registry.register("op", "diskio")
class DiskIo(UnitOp):
    def act(self, k, p, ins, s):
        return disk_of(k).submit(p, [int(a) for a in ins.args])


COST["diskio"] = lambda args: 1
