"""The kernel: a discrete-time loop (1 tick = 1 time unit).

Order of work at the start of every time t (this fixes tie-breaking and matches the classic scheduling
examples: a new arrival joins the ready queue *before* a process whose quantum just expired):
  1. admit processes with arrival == t
  2. complete I/O due at t, wake those processes
  3. subsystem on_tick hooks
  4. quantum expiry / preemption of the running process
  5. dispatch if the CPU is free (zero-time instructions are settled here)
  6. execute one tick (CPU, context-switch overhead, or idle)
"""
from dataclasses import dataclass, field

from . import ops as _ops  # noqa: F401  (registers the built-in instructions)
from . import sync as _sync  # noqa: F401  (registers the synchronization instructions + subsystem)
from . import deadlock as _deadlock  # noqa: F401  (registers the deadlock subsystem + resource instructions)
from . import memory as _memory  # noqa: F401  (registers the memory subsystem + malloc/mfree/access)
from . import vm as _vm  # noqa: F401  (registers the demand-paging subsystem + replacement policies)
from . import storage as _storage  # noqa: F401  (registers the disk subsystem + diskio + scheduling policies)
from . import fs as _fs  # noqa: F401  (registers the file-system subsystem + f* instructions)
from . import threads as _threads, iomodes as _iomodes, protection as _protection  # noqa: F401  (stage 8 extras)
from .devices import DeviceManager
from .errors import SimulationError  # noqa: F401  (re-exported)
from .events import EventLog
from .ops import Outcome
from .process import PCB, State
from .registry import registry
from .timeline import Timeline


@dataclass
class SimulationResult:
    scheduler: dict
    processes: list
    timeline: list
    events: list
    context_switches: int
    end_time: int
    deadlock: dict | None = None            # set when the run ended with every unfinished process blocked forever
    extras: dict = field(default_factory=dict)  # per-subsystem summaries (sync: variables, violations, ...)

    def to_dict(self):
        from .metrics import summarize
        m = summarize(self)
        return {"scheduler": self.scheduler, "metrics": m, "deadlock": self.deadlock, "extras": self.extras,
                "timeline": [s.to_dict() for s in self.timeline],
                "events": [e.to_dict() for e in self.events]}


class Kernel:
    def __init__(self, scheduler, processes, context_switch=0, max_ticks=100_000, log=None):
        pids = [p.pid for p in processes]
        if len(set(pids)) != len(pids):
            raise ValueError("duplicate pid in scenario")
        self.scheduler = scheduler
        self.procs = list(processes)
        self.context_switch = context_switch
        self.max_ticks = max_ticks
        self.log = log or EventLog()
        self.devices = DeviceManager(self)
        self.subsystems = {}
        self.timeline = Timeline()

        self.now = 0
        self.running = None
        self.slice_left = None
        self.cs_left = 0
        self.last_pid = None
        self.ctx_switches = 0

        self._ops = {n: registry.create("op", n) for n in registry.names("op")}
        for p in self.procs:
            for ins in p.program:
                if ins.op not in self._ops:
                    raise ValueError(f"{p.pid}: unknown instruction '{ins.op}' (have: {', '.join(self._ops)})")
        self._pending = sorted(self.procs, key=lambda p: p.arrival)  # stable: input order breaks ties
        self._next = 0

    # -- extension points -------------------------------------------------
    def attach(self, name, subsystem):
        """Plug in a subsystem (memory manager, lock table, ...). Optional hooks: attach(kernel), on_tick(kernel, t)."""
        self.subsystems[name] = subsystem
        if hasattr(subsystem, "attach"):
            subsystem.attach(self)
        return subsystem

    # -- main loop --------------------------------------------------------
    def run(self):
        deadlock = None
        while any(p.state is not State.TERMINATED for p in self.procs):
            if self.now >= self.max_ticks:
                raise SimulationError(f"exceeded max_ticks={self.max_ticks} (stuck or too long)")
            if self._stalled() and not any(s.on_stall(self) for s in list(self.subsystems.values())
                                           if hasattr(s, "on_stall")):
                blocked = [{"pid": p.pid, "on": p.ext.get("blocked_on", "?")}
                           for p in self.procs if p.state is State.WAITING]
                deadlock = {"time": self.now, "blocked": blocked}
                self.log.emit(self.now, "deadlock", None, blocked=blocked)
                break
            self._step()
        return SimulationResult(
            scheduler=getattr(self.scheduler, "spec", {"name": self.scheduler.name}),
            processes=self.procs, timeline=self.timeline.segments, events=self.log.events,
            context_switches=self.ctx_switches, end_time=self.now, deadlock=deadlock,
            extras={n: s.summary() for n, s in self.subsystems.items() if hasattr(s, "summary")})

    def _stalled(self):
        """Nothing can ever run again: no arrivals left, nothing running/ready, no I/O in flight, yet some
        processes are blocked. Subsystems get an `on_stall` chance to resolve it (stage 3's detector + recovery);
        if none does, the run ends with SimulationResult.deadlock."""
        if self._next < len(self._pending) or self.running is not None or self.devices.busy():
            return False
        if any(s.busy() for s in self.subsystems.values() if hasattr(s, "busy")):   # e.g. a disk still serving requests
            return False
        if any(p.state is State.READY for p in self.procs):
            return False
        return any(p.state is State.WAITING for p in self.procs)

    def _step(self):
        t = self.now
        while self._next < len(self._pending) and self._pending[self._next].arrival <= t:
            p = self._pending[self._next]
            self._next += 1
            p.state = State.READY
            self.log.emit(t, "arrive", p.pid, priority=p.priority)
            self.scheduler.add(p, t, "new")
        for p in self.devices.tick(t):
            self._wake(p)
        for sub in self.subsystems.values():
            if hasattr(sub, "on_tick"):
                sub.on_tick(self, t)

        r = self.running
        if r is not None and self.cs_left == 0:
            if self.slice_left is not None and self.slice_left <= 0:
                self._requeue(r, "quantum")
            elif self.scheduler.should_preempt(r, t):
                self._requeue(r, "preempt")
        if self.running is None:
            self._dispatch(t)

        if self.running is None:
            self.timeline.add(t, "idle")
            self._account_waiting()
            self.now = t + 1
        elif self.cs_left > 0:
            self.cs_left -= 1
            self.timeline.add(t, "CS")
            self._account_waiting()
            self.now = t + 1
        else:
            self._run_tick(t)

    # -- helpers ----------------------------------------------------------
    def _account_waiting(self):
        for p in self.procs:
            if p.state is State.READY:
                p.wait_time += 1

    def _requeue(self, p, reason):
        p.state = State.READY
        self.running = None
        self.log.emit(self.now, reason, p.pid)
        self.scheduler.add(p, self.now, reason)

    def _wake(self, p):
        # A blocked instruction normally completes when its process is woken (pc moves on). An op that must
        # re-test a condition after waking (condition variables) sets ext["wake_advance"] = False to retry it.
        if p.ext.pop("wake_advance", True):
            p.pc += 1
        p.ext.pop("blocked_on", None)
        p.started = False
        p.state = State.READY
        self.log.emit(self.now, "wake", p.pid)
        self.scheduler.add(p, self.now, "wakeup")

    def wake(self, p):
        """For subsystems: wake a process that blocked on something (lock, page fault, ...)."""
        self._wake(p)

    def spawn(self, pid, program, priority=0, parent=None):
        """For subsystems (threads): create a new process at run time; it is admitted at the next tick."""
        if any(p.pid == pid for p in self.procs):
            raise SimulationError(f"cannot spawn {pid}: that process id already exists")
        for ins in program:
            if ins.op not in self._ops:
                raise SimulationError(f"{pid}: unknown instruction '{ins.op}'")
        p = PCB(pid=pid, program=program, arrival=self.now, priority=priority)
        p.ext["parent"] = parent
        self.procs.append(p)
        self._pending.insert(self._next, p)
        self.log.emit(self.now, "spawn", pid, parent=parent)
        return p

    def idle_until(self, t):
        """For subsystems: let the (idle) CPU wait until time t, e.g. for a periodic detector's next run."""
        while self.now < t:
            self.timeline.add(self.now, "idle")
            self.now += 1

    def terminate(self, p, reason="killed"):
        """For subsystems (deadlock recovery): kill a blocked process. It counts as finished at the current time."""
        if p.state is not State.WAITING:
            raise SimulationError(f"can only terminate a blocked process ({p.pid} is {p.state.value})")
        p.state = State.TERMINATED
        p.completion = self.now
        p.ext["killed"] = reason
        self.log.emit(self.now, "exit", p.pid, killed=reason)

    def restart(self, p):
        """For subsystems (rollback): throw away a blocked process's progress; it re-runs its program from the start."""
        if p.state is not State.WAITING:
            raise SimulationError(f"can only restart a blocked process ({p.pid} is {p.state.value})")
        p.pc, p.started, p.remaining = 0, False, 0
        for key in ("blocked_on", "wake_advance", "reg"):
            p.ext.pop(key, None)
        p.state = State.READY
        self.log.emit(self.now, "restart", p.pid)
        self.scheduler.add(p, self.now, "wakeup")

    def block_reason(self, p, reason):
        """For ops that return BLOCK: say what the process waits on (shown in deadlock reports)."""
        p.ext["blocked_on"] = reason

    def _dispatch(self, t):
        while True:
            p = self.scheduler.pick(t)
            if p is None:
                return
            out = self._settle(p)
            if out is Outcome.RUN:
                break
            self._after(p, out, t)
        p.state = State.RUNNING
        self.running = p
        self.slice_left = self.scheduler.time_slice(p)
        if p.first_run is None:
            p.first_run = t
        if self.last_pid is not None and self.last_pid != p.pid:
            self.ctx_switches += 1
            self.cs_left = self.context_switch
        self.last_pid = p.pid
        self.log.emit(t, "dispatch", p.pid, slice=self.slice_left)

    def _run_tick(self, t):
        p = self.running
        ins = p.current()
        out = self._ops[ins.op].tick(self, p, ins)
        if self.slice_left is not None:
            self.slice_left -= 1
        self.timeline.add(t, p.pid)
        self._account_waiting()
        self.now = t + 1
        if out is Outcome.NEXT:
            p.pc += 1
            p.started = False
            out = self._settle(p)
        if out is not Outcome.RUN:
            self._after(p, out, self.now)

    def _settle(self, p):
        """Run zero-time instructions until p sits on a timed one, blocks, or exits."""
        while True:
            ins = p.current()
            if ins is None:
                return Outcome.EXIT
            if p.started:
                return Outcome.RUN
            out = self._ops[ins.op].start(self, p, ins)
            p.started = True
            if out is Outcome.NEXT:
                p.pc += 1
                p.started = False
                continue
            return out

    def _after(self, p, out, t):
        self.running = None
        if out is Outcome.BLOCK:
            p.state = State.WAITING
            self.log.emit(t, "block", p.pid)
        else:
            p.state = State.TERMINATED
            p.completion = t
            self.log.emit(t, "exit", p.pid)
