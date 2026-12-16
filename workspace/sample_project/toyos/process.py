"""Process control block and the tiny instruction format processes run."""
from dataclasses import dataclass, field
from enum import Enum


class State(str, Enum):
    NEW = "new"
    READY = "ready"
    RUNNING = "running"
    WAITING = "waiting"
    TERMINATED = "terminated"


# Ticks of CPU time an instruction costs, by op name: op -> f(args). Ops with a fixed cost register here
# (cpu does below; stage 2's one-tick synchronization instructions do too). Variable-cost ops (spinning) don't.
COST = {"cpu": lambda args: args[0]}


@dataclass(frozen=True)
class Instr:
    op: str
    args: tuple = ()


@dataclass
class PCB:
    pid: str
    program: list
    arrival: int = 0
    priority: int = 0
    state: State = State.NEW
    pc: int = 0
    started: bool = False      # has the instruction at `pc` been started (see Kernel._settle)
    remaining: int = 0         # ticks left in the current timed instruction
    first_run: int | None = None
    completion: int | None = None
    cpu_time: int = 0
    wait_time: int = 0         # ticks spent in the ready queue
    io_time: int = 0
    # per-subsystem scratch space (mlfq level, held locks, page table, ...). Later stages use this
    # instead of adding fields here.
    ext: dict = field(default_factory=dict)

    def current(self):
        return self.program[self.pc] if self.pc < len(self.program) else None

    @property
    def total_cpu(self):
        return sum(COST[i.op](i.args) for i in self.program if i.op in COST)
