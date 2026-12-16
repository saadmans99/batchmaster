"""Disk-scheduling algorithms: FCFS, SSTF, SCAN, C-SCAN, LOOK, C-LOOK.

One class per algorithm answers "which pending request next?" and reports the cylinders the head must pass on the
way (the edge for SCAN, the return jump for C-SCAN). The kernel's `disk` subsystem and the pure `schedule()`
function both use them, so classic head-movement totals can be checked on bare request queues.
"""
from ..registry import registry


class DiskPolicy:
    name = "base"

    def __init__(self, cylinders=200, direction="up"):
        self.max = cylinders - 1
        self.dir = direction

    def choose(self, head, pending):
        """pending: list of cylinders (oldest first). Returns (index, via) where via = cylinders visited on the way."""
        raise NotImplementedError


@registry.register("disk_policy", "fcfs")
class FCFS(DiskPolicy):
    def choose(self, head, pending):
        return 0, []


@registry.register("disk_policy", "sstf")
class SSTF(DiskPolicy):
    """Shortest seek time first: closest request to the head (ties: oldest). Can starve far-away requests."""

    def choose(self, head, pending):
        return min(range(len(pending)), key=lambda i: (abs(pending[i] - head), i)), []


class _Elevator(DiskPolicy):
    edge = False      # SCAN goes to the end of the disk before reversing; LOOK only to the last request

    def choose(self, head, pending):
        ahead = [i for i, c in enumerate(pending) if (c >= head if self.dir == "up" else c <= head)]
        via = []
        if not ahead:
            if self.edge:
                via = [self.max if self.dir == "up" else 0]
            self.dir = "down" if self.dir == "up" else "up"
            ahead = [i for i, c in enumerate(pending) if (c >= head if self.dir == "up" else c <= head)]
        key = (lambda i: (pending[i], i)) if self.dir == "up" else (lambda i: (-pending[i], i))
        return min(ahead, key=key), via


@registry.register("disk_policy", "scan")
class SCAN(_Elevator):
    """Elevator: sweep to one end of the disk, then back."""
    edge = True


@registry.register("disk_policy", "look")
class LOOK(_Elevator):
    """Like SCAN but only goes as far as the last request in each direction."""
    edge = False


class _Circular(DiskPolicy):
    edge = False      # C-SCAN travels to the end, then jumps to the start; C-LOOK jumps straight to the lowest request

    def choose(self, head, pending):
        ahead = [i for i, c in enumerate(pending) if c >= head]
        via = []
        if not ahead:
            via = [self.max, 0] if self.edge else []
            ahead = list(range(len(pending)))
        return min(ahead, key=lambda i: (pending[i], i)), via


@registry.register("disk_policy", "cscan")
class CSCAN(_Circular):
    """Circular SCAN: service in one direction only; at the end return to 0 without servicing."""
    edge = True


@registry.register("disk_policy", "clook")
class CLOOK(_Circular):
    edge = False


def make_disk_policy(name, cylinders=200, direction="up"):
    return registry.create("disk_policy", name, cylinders=cylinders, direction=direction)


def schedule(requests, head, policy, cylinders=200, direction="up"):
    """Serve `requests` (cylinders, all queued at once) from `head`. Returns {"order", "path", "movement"} where
    movement counts every cylinder the arm crosses, including SCAN's trip to the edge and C-SCAN's return jump."""
    pol, pending, pos, order, path, movement = make_disk_policy(policy, cylinders, direction), list(requests), head, [], [head], 0
    while pending:
        i, via = pol.choose(pos, pending)
        target = pending.pop(i)
        for stop in via + [target]:
            movement += abs(stop - pos)
            pos = stop
            path.append(pos)
        order.append(target)
    return {"order": order, "path": path, "movement": movement}
