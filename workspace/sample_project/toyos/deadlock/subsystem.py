"""The `deadlock` subsystem: multi-instance resources, and the four ways of dealing with deadlock.

Instructions (1 tick each):
  request R n              take n units of R, or block until they are free
  request_all R1 n1 R2 n2  take several resources atomically (all or nothing = no "hold and wait")
  release R n | release_all  give units back (everything a process still holds is also released when it exits)

Scenario config, under "subsystems": {"deadlock": {...}}:
  resources   {"A": 10, "B": 5}                 total units of each resource                   (required)
  max         {"P0": {"A": 7, "B": 5}}          declared maximum claims (required for mode banker)
  allocation  {"P1": {"A": 2}}                  units already held at t=0 (to reproduce classic states)
  mode        "none" | "banker"                 banker = deadlock AVOIDANCE: only grant requests that keep the state safe
  order       ["A", "B", "C"]                   deadlock PREVENTION (circular wait): resources must be requested in this order
  detect      0 | N | "on_block"               DETECTION: run the detection algorithm every N ticks / whenever a request blocks
  recovery    "none" | "terminate" | "terminate_all" | "rollback"
"""
from ..errors import SimulationError
from ..ops import Outcome
from ..process import COST, State
from ..registry import registry
from ..sync import UnitOp
from . import algorithms as alg

MODES = ("none", "banker")
RECOVERIES = ("none", "terminate", "terminate_all", "rollback")


@registry.register("subsystem", "deadlock")
class Deadlock:
    always = False

    def __init__(self, resources, max=None, allocation=None, mode="none", order=None, detect=0, recovery="none"):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        if recovery not in RECOVERIES:
            raise ValueError(f"recovery must be one of {RECOVERIES}")
        self.total = {r: int(n) for r, n in resources.items()}
        self.max = {p: dict(v) for p, v in (max or {}).items()}
        self.init_alloc = allocation or {}
        self.mode, self.order, self.detect_cfg, self.recovery = mode, list(order or []), detect, recovery
        self.waiting = {}                 # pid -> {resource: n}  (blocked requests, in the order they blocked)
        self.denials = 0                  # banker: requests held back because granting would be unsafe
        self.detections, self.recoveries, self.killed = [], [], []
        self.rollbacks = {}
        self._flag = False                # a request blocked since the last detection run
        self._reported = None
        self._recovering = False
        self.k = None

    def attach(self, kernel):
        self.k = kernel
        self.procs = {p.pid: p for p in kernel.procs}
        self.alloc = {pid: {r: 0 for r in self.total} for pid in self.procs}
        for pid, held in self.init_alloc.items():
            if pid not in self.procs:
                raise SimulationError(f"deadlock config: unknown process '{pid}' in allocation")
            for r, n in held.items():
                self._check_resource(r)
                self.alloc[pid][r] = n
        for r, tot in self.total.items():
            if sum(a[r] for a in self.alloc.values()) > tot:
                raise SimulationError(f"deadlock config: more units of '{r}' allocated than exist")
        if self.mode == "banker":
            for pid in self.procs:
                if pid not in self.max:
                    raise SimulationError(f"banker mode needs a declared maximum claim for '{pid}'")
                if any(self.alloc[pid][r] > self.max[pid].get(r, 0) for r in self.total):
                    raise SimulationError(f"'{pid}' holds more than its declared maximum")
        kernel.log.subscribe(self._on_exit, kinds=["exit"])

    # -- state ------------------------------------------------------------
    @property
    def available(self):
        return {r: self.total[r] - sum(a[r] for a in self.alloc.values()) for r in self.total}

    def held(self, pid):
        return {r: n for r, n in self.alloc[pid].items() if n}

    def _live_alloc(self):
        return {pid: a for pid, a in self.alloc.items() if self.procs[pid].state is not State.TERMINATED}

    def _check_resource(self, r):
        if r not in self.total:
            raise SimulationError(f"unknown resource '{r}' (declared: {', '.join(self.total)})")

    def log(self, p, op, obj, **kw):
        self.k.log.emit(self.k.now, "res", p.pid if hasattr(p, "pid") else p, op=op, obj=obj, **kw)

    # -- request / release ------------------------------------------------
    def request(self, p, vec):
        vec = {r: n for r, n in vec.items() if n > 0}
        for r, n in vec.items():
            self._check_resource(r)
            if n > self.total[r]:
                raise SimulationError(f"{p.pid} requests {n} of '{r}' but only {self.total[r]} exist")
        if self.order:
            rank = {r: i for i, r in enumerate(self.order)}
            top = max((rank[r] for r, n in self.alloc[p.pid].items() if n and r in rank), default=-1)
            for r in vec:
                if rank.get(r, -1) <= top:
                    raise SimulationError(f"{p.pid} breaks the resource ordering: requests '{r}' while holding "
                                          f"'{self.order[top]}' (order: {' < '.join(self.order)})")
        if self.mode == "banker":
            if p.pid not in self.max:
                raise SimulationError(f"banker mode needs a declared maximum claim for '{p.pid}'")
            chk = alg.check_request(self.available, self.max, self.alloc, p.pid, vec)
            if chk["result"] == "error":
                raise SimulationError(f"{p.pid} requested {vec}, more than its declared maximum claim")
        ok, why = self._attempt(p.pid, vec, first=True)
        if ok:
            self._allocate(p, vec)
            return Outcome.NEXT
        self.waiting[p.pid] = vec
        self.k.block_reason(p, why)
        self.log(p, "request", ",".join(vec), result="blocked", reason=why, n=vec)
        self._flag = True
        return Outcome.BLOCK

    def _attempt(self, pid, vec, first):
        avail = self.available
        if not alg.fits(vec, avail):
            need_txt = ", ".join(f"{n} of {r} (free {avail[r]})" for r, n in vec.items() if n > avail[r])
            return False, f"res: needs {need_txt}"
        if self.mode == "banker":
            chk = alg.check_request(avail, self.max, self.alloc, pid, vec)
            if chk["result"] != "grant":
                if first:
                    self.denials += 1
                    self.log(pid, "banker", ",".join(vec), result="denied", reason="unsafe state", n=vec)
                return False, "banker: granting would leave an unsafe state"
        return True, ""

    def _allocate(self, p, vec):
        for r, n in vec.items():
            self.alloc[p.pid][r] += n
        extra = {}
        if self.mode == "banker":
            extra["safe"] = alg.safety(self.available, self.max, self.alloc)[0]
        self.log(p, "alloc", ",".join(vec), result="granted", n=vec, **extra)

    def release(self, p, vec):
        for r, n in vec.items():
            self._check_resource(r)
            if self.alloc[p.pid][r] < n:
                raise SimulationError(f"{p.pid} releases {n} of '{r}' but holds {self.alloc[p.pid][r]}")
            self.alloc[p.pid][r] -= n
        self.log(p, "release", ",".join(vec), result="released", n=vec)
        self._grant_waiters()

    def _grant_waiters(self):
        for pid in list(self.waiting):
            vec = self.waiting[pid]
            ok, why = self._attempt(pid, vec, first=False)
            p = self.procs[pid]
            if ok:
                del self.waiting[pid]
                self._allocate(p, vec)
                self.k.wake(p)
            else:
                self.k.block_reason(p, why)

    def _on_exit(self, event):
        pid = event.pid
        if pid not in self.alloc:
            return
        self.waiting.pop(pid, None)
        held = self.held(pid)
        if held:
            for r in held:
                self.alloc[pid][r] = 0
            self.log(pid, "release", ",".join(held), result="released at exit", n=held)
        if not self._recovering:
            self._grant_waiters()

    # -- detection + recovery --------------------------------------------
    def on_tick(self, kernel, t):
        due = self._flag and self.detect_cfg == "on_block"
        if isinstance(self.detect_cfg, int) and self.detect_cfg > 0 and t > 0 and t % self.detect_cfg == 0:
            due = True
        self._flag = False
        if due and self.waiting:
            self.run_detection()

    def on_stall(self, kernel):
        """The kernel found every live process blocked. A configured detector is what would notice: let it run
        (for interval detection the clock first moves on to its next scheduled run). True = it recovered something."""
        if not self.detect_cfg or not self.waiting:
            return False
        if isinstance(self.detect_cfg, int):
            nxt = -(-kernel.now // self.detect_cfg) * self.detect_cfg
            kernel.idle_until(nxt)
        return self.run_detection() > 0

    def run_detection(self):
        """Returns how many recovery actions it took."""
        actions = 0
        for _ in range(len(self.procs) + 1):
            alloc = self._live_alloc()
            req = {pid: v for pid, v in self.waiting.items() if pid in alloc}
            dead = alg.detect(self.available, alloc, req)
            rag_cycle = alg.find_cycle(alg.rag_graph(alloc, req))
            self.k.log.emit(self.k.now, "detection", None, deadlocked=dead, rag_cycle=bool(rag_cycle))
            if not dead:
                self._reported = None
                return actions
            if tuple(dead) != self._reported:
                self._reported = tuple(dead)
                cyc = alg.find_cycle(alg.wait_for_graph(alloc, req))
                rec = {"t": self.k.now, "processes": dead, "cycle": cyc, "edges": alg.rag_edges(alloc, req)}
                self.detections.append(rec)
                self.k.log.emit(self.k.now, "deadlock_detected", None, processes=dead, cycle=cyc)
            if self.recovery == "none":
                return actions
            self._recover(dead)
            actions += 1
        return actions

    def _victim(self, dead):
        """Cheapest victim: fewest earlier rollbacks (avoid starvation), then fewest resources held, then least CPU used."""
        return min(dead, key=lambda pid: (self.rollbacks.get(pid, 0), sum(self.alloc[pid].values()),
                                          self.procs[pid].cpu_time, pid))

    def _recover(self, dead):
        victims = list(dead) if self.recovery == "terminate_all" else [self._victim(dead)]
        self._recovering = True  # don't wake waiters (which may be other victims) until every victim is dealt with
        for pid in victims:
            p = self.procs[pid]
            freed = self.held(pid)
            self.waiting.pop(pid, None)
            if self.recovery == "rollback":
                for r in freed:
                    self.alloc[pid][r] = 0
                self.rollbacks[pid] = self.rollbacks.get(pid, 0) + 1
                self.recoveries.append({"t": self.k.now, "action": "rollback", "victim": pid, "freed": freed})
                self.k.log.emit(self.k.now, "recovery", pid, action="rollback", freed=freed)
                self.k.restart(p)
            else:
                self.killed.append(pid)
                self.recoveries.append({"t": self.k.now, "action": "terminate", "victim": pid, "freed": freed})
                self.k.log.emit(self.k.now, "recovery", pid, action="terminate", freed=freed)
                self.k.terminate(p, "deadlock recovery")  # exit event releases its resources
        self._recovering = False
        self._grant_waiters()

    def summary(self):
        alloc = self._live_alloc()
        req = {pid: v for pid, v in self.waiting.items() if pid in alloc}
        cyc = alg.find_cycle(alg.wait_for_graph(alloc, req))
        return {"mode": self.mode, "resources": dict(self.total), "available": self.available,
                "allocation": {pid: self.held(pid) for pid in self.alloc if self.held(pid)},
                "waiting": {pid: dict(v) for pid, v in self.waiting.items()},
                "wait_for_cycle": cyc, "rag": alg.rag_edges(alloc, req),
                "banker_denials": self.denials, "detections": self.detections, "recoveries": self.recoveries,
                "killed": list(self.killed), "rollbacks": dict(self.rollbacks)}


def dl_of(kernel):
    try:
        return kernel.subsystems["deadlock"]
    except KeyError:
        raise SimulationError("the 'deadlock' subsystem is not configured (add subsystems.deadlock.resources to the scenario)") from None


def _op(name):
    def deco(cls):
        registry.register("op", name)(cls)
        COST[name] = lambda args: 1
        return cls
    return deco


def _pairs(args, who):
    if len(args) % 2:
        raise SimulationError(f"{who}: expected RESOURCE COUNT pairs, got {list(args)}")
    vec = {}
    for r, n in zip(args[::2], args[1::2]):
        vec[r] = vec.get(r, 0) + int(n)
    return vec


@_op("request")
class Request(UnitOp):
    def act(self, k, p, ins, s):
        return dl_of(k).request(p, _pairs(ins.args, "request"))


@_op("request_all")
class RequestAll(UnitOp):
    def act(self, k, p, ins, s):
        return dl_of(k).request(p, _pairs(ins.args, "request_all"))


@_op("release")
class Release(UnitOp):
    def act(self, k, p, ins, s):
        dl_of(k).release(p, _pairs(ins.args, "release"))
        return Outcome.NEXT


@_op("release_all")
class ReleaseAll(UnitOp):
    def act(self, k, p, ins, s):
        d = dl_of(k)
        held = d.held(p.pid)
        if held:
            d.release(p, held)
        return Outcome.NEXT
