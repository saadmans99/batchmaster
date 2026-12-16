"""I/O methods: polling, interrupt-driven (the existing `io`), and DMA.

  io N [dev]        interrupt-driven: the process sleeps, the CPU is free for others, a wake-up (interrupt) ends the wait
  io_poll N [dev]   polling: the process stays on the CPU asking "done yet?" for N ticks (all of it counts as CPU time)
  io_dma N [dev]    DMA: 1 tick of CPU to set up the transfer, then the process sleeps like `io` while the controller moves the data
"""
from .ops import CpuOp, Outcome
from .process import COST
from .registry import registry
from .sync import UnitOp


@registry.register("op", "io_poll")
class IoPoll(CpuOp):
    """Busy-wait for the transfer: identical to `cpu N`, but named for what it is."""


@registry.register("op", "io_dma")
class IoDma(UnitOp):
    def act(self, k, p, ins, s):
        duration = ins.args[0]
        dev = ins.args[1] if len(ins.args) > 1 else "disk"
        if duration <= 0:
            return Outcome.NEXT
        k.devices.request(p, dev, duration)
        return Outcome.BLOCK


COST["io_poll"] = lambda args: args[0]
COST["io_dma"] = lambda args: 1
