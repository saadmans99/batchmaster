"""Threads: fork/join style, kernel-level (one-to-one) threads.

  spawn NAME instr | instr | ...   create a thread of the calling process (1 tick). Instructions are separated by "|",
                                   e.g.  spawn T1 cpu 3 | io 4 disk | cpu 2   -> a new schedulable entity "P.T1"
  join NAME                        sleep until thread NAME has finished (returns at once if it already has)

Every thread is an ordinary kernel process (own PCB, own scheduling) that remembers its parent, so while one thread
waits for I/O the others can use the CPU. The many-to-one model (all user threads share ONE kernel thread, so a
blocking call stops them all) is what you get by running the same instructions as a single process: see
scenarios/threads_many_to_one.json versus threads_one_to_one.json.
"""
from .errors import SimulationError
from .ops import Outcome
from .process import COST
from .program import parse_program
from .registry import registry
from .sync import UnitOp


@registry.register("subsystem", "threads")
class Threads:
    always = True

    def __init__(self):
        self.joiners = {}      # thread pid -> [waiting processes]
        self.k = None

    def attach(self, kernel):
        self.k = kernel
        kernel.log.subscribe(self._on_exit, kinds=["exit"])

    def _on_exit(self, event):
        for p in self.joiners.pop(event.pid, []):
            self.k.wake(p)

    def summary(self):
        threads = [p for p in self.k.procs if p.ext.get("parent")]
        if not threads:
            return None
        return {"threads": [{"pid": p.pid, "parent": p.ext["parent"], "spawned_at": p.arrival, "finished_at": p.completion} for p in threads]}


def threads_of(kernel):
    return kernel.subsystems["threads"]


@registry.register("op", "spawn")
class Spawn(UnitOp):
    def act(self, k, p, ins, s):
        name, *tokens = ins.args
        parts, cur = [], []
        for t in tokens:
            if t == "|":
                parts.append(cur)
                cur = []
            else:
                cur.append(str(t))
        parts.append(cur)
        if not any(parts):
            raise SimulationError(f"{p.pid}: spawn {name} needs a program (spawn NAME cpu 3 | io 2 | ...)")
        program = parse_program([" ".join(part) for part in parts if part])
        k.spawn(f"{p.pid}.{name}", program, priority=p.priority, parent=p.pid)
        return Outcome.NEXT


@registry.register("op", "join")
class Join(UnitOp):
    def act(self, k, p, ins, s):
        pid = f"{p.pid}.{ins.args[0]}"
        target = next((q for q in k.procs if q.pid == pid), None)
        if target is None:
            raise SimulationError(f"{p.pid}: join {ins.args[0]}: no such thread (spawn it first)")
        if target.state.value == "terminated":
            return Outcome.NEXT
        threads_of(k).joiners.setdefault(pid, []).append(p)
        k.block_reason(p, f"join:{pid}")
        return Outcome.BLOCK


COST["spawn"] = lambda args: 1
COST["join"] = lambda args: 1
