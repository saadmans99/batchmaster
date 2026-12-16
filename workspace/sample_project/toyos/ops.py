"""Instruction set. Each op is registered under kind "op"; later stages add more
(wait/signal, request/release, access, ...) without touching the kernel.

start() runs when the pc arrives at the instruction; tick() runs once per CPU tick for timed ops.
Outcomes tell the kernel what happened:
  RUN    instruction still in progress, stay on the CPU
  NEXT   instruction finished, advance to the next one
  BLOCK  process is now waiting; the kernel advances pc when it is woken
  EXIT   process terminates
"""
from enum import Enum

from .registry import registry


class Outcome(Enum):
    RUN = "run"
    NEXT = "next"
    BLOCK = "block"
    EXIT = "exit"


class Op:
    def start(self, kernel, proc, instr):
        return Outcome.NEXT

    def tick(self, kernel, proc, instr):  # only called for ops whose start() returned RUN
        raise NotImplementedError


@registry.register("op", "cpu")
class CpuOp(Op):
    """cpu N - compute for N ticks."""

    def start(self, kernel, proc, instr):
        proc.remaining = instr.args[0]
        return Outcome.RUN if proc.remaining > 0 else Outcome.NEXT

    def tick(self, kernel, proc, instr):
        proc.remaining -= 1
        proc.cpu_time += 1
        return Outcome.NEXT if proc.remaining == 0 else Outcome.RUN


@registry.register("op", "io")
class IoOp(Op):
    """io N [device] - block for N ticks on a device (one request served at a time, FIFO)."""

    def start(self, kernel, proc, instr):
        duration = instr.args[0]
        if duration <= 0:
            return Outcome.NEXT
        device = instr.args[1] if len(instr.args) > 1 else "disk"
        kernel.devices.request(proc, device, duration)
        return Outcome.BLOCK


@registry.register("op", "exit")
class ExitOp(Op):
    def start(self, kernel, proc, instr):
        return Outcome.EXIT
