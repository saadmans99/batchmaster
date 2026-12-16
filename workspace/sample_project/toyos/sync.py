"""Process synchronization: the `sync` subsystem + its instructions.

Every synchronization call costs one CPU tick (a system call), which is what makes races and deadlocks
appear naturally under preemptive scheduling. Instructions (all registered under kind "op"):

  shared data     load V | add N | store V | set V N          1 tick each; `load/add/store` is the classic
                                                              non-atomic counter++ (the race-condition demo)
  semaphores      wait S | signal S                           S must be declared in the scenario
  mutex / monitor lock M | unlock M   (aliases: enter / leave)
                  cwait C M [VAR OP VAL]                      condition-variable wait; with a condition it is
                                                              "while not (VAR OP VAL): wait" (Mesa semantics)
                  csignal C | cbroadcast C
  reader/writer   rlock L | runlock L | wlock L | wunlock L  policy: reader_pref (default) | writer_pref
  busy waiting    acquire_spin V | release_spin V             test-and-set spin lock on variable V
                  await VAR OP VAL [or VAR OP VAL ...]        spin until the condition holds (Peterson)
  verification    csin NAME | csout NAME                      zero-time probes: two processes inside the same
                                                              section at once is recorded as a violation

Scenario config (under "subsystems": {"sync": {...}}):
  {"semaphores": {"empty": 3}, "variables": {"items": 0}, "limits": {"items": [0, 3]}, "rwlock": "writer_pref"}
"""
import operator
from collections import deque

from .errors import SimulationError
from .ops import Op, Outcome
from .process import COST
from .registry import registry

_CMP = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le,
        ">": operator.gt, ">=": operator.ge}


class Semaphore:
    def __init__(self, name, value):
        self.name, self.value, self.queue = name, value, deque()


class Mutex:
    def __init__(self, name):
        self.name, self.owner, self.queue = name, None, deque()


class RWLock:
    def __init__(self, name):
        self.name, self.readers, self.writer, self.queue = name, set(), None, deque()  # queue: (proc, "r"|"w")


@registry.register("subsystem", "sync")
class Sync:
    always = True  # attached to every kernel so the instructions always work

    def __init__(self, semaphores=None, variables=None, limits=None, rwlock="reader_pref"):
        if rwlock not in ("reader_pref", "writer_pref"):
            raise ValueError("rwlock must be reader_pref or writer_pref")
        self.sems = {n: Semaphore(n, int(v)) for n, v in (semaphores or {}).items()}
        self.vars = dict(variables or {})
        self.limits = {n: tuple(v) for n, v in (limits or {}).items()}
        self.rw_policy = rwlock
        self.mutexes, self.conds, self.rwlocks = {}, {}, {}
        self.in_cs = {}
        self.violations = []
        self.spin_ticks = 0
        self.k = None

    def attach(self, kernel):
        self.k = kernel

    # -- lookups ----------------------------------------------------------
    def sem(self, name):
        try:
            return self.sems[name]
        except KeyError:
            raise SimulationError(f"semaphore '{name}' is not declared (declare it under subsystems.sync.semaphores)") from None

    def mutex(self, name):
        return self.mutexes.setdefault(name, Mutex(name))

    def cond(self, name):
        return self.conds.setdefault(name, deque())

    def rw(self, name):
        return self.rwlocks.setdefault(name, RWLock(name))

    # -- logging / checks -------------------------------------------------
    def log(self, p, op, obj, **kw):
        self.k.log.emit(self.k.now, "sync", p.pid, op=op, obj=obj, **kw)

    def violation(self, what, pid, **kw):
        self.violations.append({"t": self.k.now, "what": what, "pid": pid, **kw})
        self.k.log.emit(self.k.now, "violation", pid, what=what, **kw)

    def set_var(self, name, value, p):
        self.vars[name] = value
        self.k.log.emit(self.k.now, "var", p.pid, name=name, value=value)
        if name in self.limits and not self.limits[name][0] <= value <= self.limits[name][1]:
            self.violation("limit", p.pid, var=name, value=value, limit=list(self.limits[name]))

    def eval_cond(self, tokens):
        """`VAR OP VAL [or VAR OP VAL ...]` against the shared variables (undeclared variables read as 0)."""
        clauses = [[]]
        for t in tokens:
            if t == "or":
                clauses.append([])
            else:
                clauses[-1].append(t)
        for c in clauses:
            if len(c) != 3 or c[1] not in _CMP:
                raise SimulationError(f"bad condition: {' '.join(map(str, tokens))}")
            if _CMP[c[1]](self.vars.get(c[0], 0), c[2]):
                return True
        return False

    # -- mutex / reader-writer helpers --------------------------------------
    def release_mutex(self, m):
        if m.queue:
            w = m.queue.popleft()
            m.owner = w.pid
            self.k.wake(w)
        else:
            m.owner = None

    def rw_grant(self, lock):
        """Admit queued readers/writers according to the policy (called whenever the lock is released)."""
        if lock.writer is not None:
            return
        q, granted = lock.queue, []
        if self.rw_policy == "writer_pref":
            if not lock.readers:
                writers = [e for e in q if e[1] == "w"]
                batch = writers[:1] or [e for e in q if e[1] == "r"]
                granted = batch
        else:  # reader_pref: readers always go first; a writer only gets in when no reader is active or waiting
            granted = [e for e in q if e[1] == "r"]
            if not granted and not lock.readers:
                granted = [e for e in q if e[1] == "w"][:1]
        for entry in granted:
            q.remove(entry)
            proc, mode = entry
            if mode == "w":
                lock.writer = proc.pid
            else:
                lock.readers.add(proc.pid)
            self.k.wake(proc)
        if lock.writer is not None and lock.readers:
            raise SimulationError(f"internal error: reader/writer lock '{lock.name}' granted to both")

    def enter_cs(self, name, p):
        inside = self.in_cs.setdefault(name, set())
        if inside:
            self.violation("mutual_exclusion", p.pid, section=name, also_inside=sorted(inside))
        inside.add(p.pid)

    def leave_cs(self, name, p):
        self.in_cs.setdefault(name, set()).discard(p.pid)

    def summary(self):
        return {"variables": dict(self.vars),
                "semaphores": {n: {"value": s.value, "waiting": [p.pid for p in s.queue]} for n, s in self.sems.items()},
                "violations": list(self.violations), "spin_ticks": self.spin_ticks}


def sync_of(kernel):
    try:
        return kernel.subsystems["sync"]
    except KeyError:
        raise SimulationError("the 'sync' subsystem is not attached to this kernel") from None


def sync_op(name, cost=True):
    """Register an op; cost=True declares it a fixed 1-tick instruction (counts toward the process's burst)."""
    def deco(cls):
        registry.register("op", name)(cls)
        if cost:
            COST[name] = lambda args: 1
        return cls
    return deco


class UnitOp(Op):
    """One-tick instruction: runs once the process is on the CPU for that tick. act() returns an Outcome;
    RUN means "not done yet, try again next tick" (spinning)."""

    def start(self, kernel, proc, instr):
        proc.remaining = 1
        return Outcome.RUN

    def tick(self, kernel, proc, instr):
        proc.cpu_time += 1
        out = self.act(kernel, proc, instr, sync_of(kernel))
        if out is not Outcome.RUN:
            proc.remaining = 0
        return out

    def act(self, kernel, proc, instr, s):
        raise NotImplementedError


# ---------------------------------------------------------------- shared data
@sync_op("load")
class Load(UnitOp):
    def act(self, k, p, ins, s):
        p.ext["reg"] = s.vars.get(ins.args[0], 0)
        return Outcome.NEXT


@sync_op("add")
class Add(UnitOp):
    def act(self, k, p, ins, s):
        p.ext["reg"] = p.ext.get("reg", 0) + ins.args[0]
        return Outcome.NEXT


@sync_op("store")
class Store(UnitOp):
    def act(self, k, p, ins, s):
        s.set_var(ins.args[0], p.ext.get("reg", 0), p)
        return Outcome.NEXT


@sync_op("set")
class SetVar(UnitOp):
    def act(self, k, p, ins, s):
        s.set_var(ins.args[0], ins.args[1], p)
        return Outcome.NEXT


# ---------------------------------------------------------------- semaphores
@sync_op("wait")
class Wait(UnitOp):
    def act(self, k, p, ins, s):
        sem = s.sem(ins.args[0])
        if sem.value > 0:
            sem.value -= 1
            s.log(p, "wait", sem.name, result="acquired", value=sem.value)
            return Outcome.NEXT
        sem.queue.append(p)
        k.block_reason(p, f"sem:{sem.name}")
        s.log(p, "wait", sem.name, result="blocked", value=sem.value)
        return Outcome.BLOCK


@sync_op("signal")
class Signal(UnitOp):
    def act(self, k, p, ins, s):
        sem = s.sem(ins.args[0])
        if sem.queue:  # hand the unit straight to the longest waiter
            w = sem.queue.popleft()
            s.log(p, "signal", sem.name, result="woke", woke=w.pid, value=sem.value)
            k.wake(w)
        else:
            sem.value += 1
            s.log(p, "signal", sem.name, result="stored", value=sem.value)
        return Outcome.NEXT


# ---------------------------------------------------------------- mutex / monitor
@sync_op("lock")
class Lock(UnitOp):
    def act(self, k, p, ins, s):
        m = s.mutex(ins.args[0])
        if m.owner is None:
            m.owner = p.pid
            s.log(p, "lock", m.name, result="acquired")
            return Outcome.NEXT
        if m.owner == p.pid:
            raise SimulationError(f"{p.pid} locked '{m.name}' twice (self-deadlock)")
        m.queue.append(p)
        k.block_reason(p, f"mutex:{m.name} (held by {m.owner})")
        s.log(p, "lock", m.name, result="blocked", owner=m.owner)
        return Outcome.BLOCK


@sync_op("enter")
class Enter(Lock):
    pass


@sync_op("unlock")
class Unlock(UnitOp):
    def act(self, k, p, ins, s):
        m = s.mutex(ins.args[0])
        if m.owner != p.pid:
            raise SimulationError(f"{p.pid} unlocked '{m.name}' but the owner is {m.owner}")
        s.release_mutex(m)
        s.log(p, "unlock", m.name, result="released", next_owner=m.owner)
        return Outcome.NEXT


@sync_op("leave")
class Leave(Unlock):
    pass


@sync_op("cwait")
class CWait(UnitOp):
    """cwait COND MONITOR [VAR OP VAL]: must hold MONITOR. Releases it and sleeps on COND; after a csignal the
    process re-acquires MONITOR before continuing. With a condition the instruction re-tests it after waking."""

    def act(self, k, p, ins, s):
        cond, mon, *test = ins.args
        m = s.mutex(mon)
        if m.owner != p.pid:
            raise SimulationError(f"{p.pid} did cwait {cond} without holding monitor '{mon}'")
        if test and s.eval_cond(test):
            return Outcome.NEXT
        s.release_mutex(m)
        s.cond(cond).append((p, mon))
        k.block_reason(p, f"cond:{cond}")
        p.ext["wake_advance"] = not test
        s.log(p, "cwait", cond, result="blocked", monitor=mon)
        return Outcome.BLOCK


def _resume(s, p, mon):
    """A signalled waiter must re-take its monitor lock before it may run again."""
    m = s.mutex(mon)
    if m.owner is None:
        m.owner = p.pid
        s.k.wake(p)
    else:
        m.queue.append(p)
        s.k.block_reason(p, f"mutex:{mon} (held by {m.owner})")


@sync_op("csignal")
class CSignal(UnitOp):
    def act(self, k, p, ins, s):
        q = s.cond(ins.args[0])
        if q:
            w, mon = q.popleft()
            s.log(p, "csignal", ins.args[0], result="woke", woke=w.pid)
            _resume(s, w, mon)
        else:
            s.log(p, "csignal", ins.args[0], result="lost")  # nobody waiting: the signal is not remembered
        return Outcome.NEXT


@sync_op("cbroadcast")
class CBroadcast(UnitOp):
    def act(self, k, p, ins, s):
        q = s.cond(ins.args[0])
        woken = []
        while q:
            w, mon = q.popleft()
            woken.append(w.pid)
            _resume(s, w, mon)
        s.log(p, "cbroadcast", ins.args[0], result="woke", woke=woken)
        return Outcome.NEXT


# ---------------------------------------------------------------- reader / writer lock
@sync_op("rlock")
class RLock(UnitOp):
    def act(self, k, p, ins, s):
        lock = s.rw(ins.args[0])
        barge = s.rw_policy == "reader_pref" or not any(m == "w" for _, m in lock.queue)
        if lock.writer is None and barge:
            lock.readers.add(p.pid)
            s.log(p, "rlock", lock.name, result="acquired", readers=len(lock.readers))
            return Outcome.NEXT
        lock.queue.append((p, "r"))
        k.block_reason(p, f"rwlock:{lock.name} (read)")
        s.log(p, "rlock", lock.name, result="blocked")
        return Outcome.BLOCK


@sync_op("wlock")
class WLock(UnitOp):
    def act(self, k, p, ins, s):
        lock = s.rw(ins.args[0])
        if lock.writer is None and not lock.readers:
            lock.writer = p.pid
            s.log(p, "wlock", lock.name, result="acquired")
            return Outcome.NEXT
        lock.queue.append((p, "w"))
        k.block_reason(p, f"rwlock:{lock.name} (write)")
        s.log(p, "wlock", lock.name, result="blocked")
        return Outcome.BLOCK


@sync_op("runlock")
class RUnlock(UnitOp):
    def act(self, k, p, ins, s):
        lock = s.rw(ins.args[0])
        if p.pid not in lock.readers:
            raise SimulationError(f"{p.pid} runlock '{lock.name}' without holding a read lock")
        lock.readers.discard(p.pid)
        s.log(p, "runlock", lock.name, result="released", readers=len(lock.readers))
        if not lock.readers:
            s.rw_grant(lock)
        return Outcome.NEXT


@sync_op("wunlock")
class WUnlock(UnitOp):
    def act(self, k, p, ins, s):
        lock = s.rw(ins.args[0])
        if lock.writer != p.pid:
            raise SimulationError(f"{p.pid} wunlock '{lock.name}' without holding the write lock")
        lock.writer = None
        s.log(p, "wunlock", lock.name, result="released")
        s.rw_grant(lock)
        return Outcome.NEXT


# ---------------------------------------------------------------- busy waiting
@sync_op("acquire_spin", cost=False)
class AcquireSpin(UnitOp):
    """Atomic test-and-set on variable V (0 = free). A failed attempt burns the tick (busy waiting)."""

    def act(self, k, p, ins, s):
        if s.vars.get(ins.args[0], 0) == 0:
            s.set_var(ins.args[0], 1, p)
            return Outcome.NEXT
        s.spin_ticks += 1
        return Outcome.RUN


@sync_op("release_spin")
class ReleaseSpin(UnitOp):
    def act(self, k, p, ins, s):
        s.set_var(ins.args[0], 0, p)
        return Outcome.NEXT


@sync_op("await", cost=False)
class Await(UnitOp):
    """await VAR OP VAL [or ...]: one test per tick until true (busy waiting, as in Peterson's solution)."""

    def act(self, k, p, ins, s):
        if s.eval_cond(ins.args):
            return Outcome.NEXT
        s.spin_ticks += 1
        return Outcome.RUN


# ---------------------------------------------------------------- verification probes
@sync_op("csin", cost=False)
class CsIn(Op):
    def start(self, kernel, proc, instr):
        sync_of(kernel).enter_cs(instr.args[0], proc)
        return Outcome.NEXT


@sync_op("csout", cost=False)
class CsOut(Op):
    def start(self, kernel, proc, instr):
        sync_of(kernel).leave_cs(instr.args[0], proc)
        return Outcome.NEXT
