"""Page-replacement algorithms and a reference-string simulator.

The same policy objects are used by the kernel's `vm` subsystem and by `simulate()`, so the classic numbers
(15 / 12 / 9 faults for FIFO / LRU / OPT, Belady's anomaly) can be checked on bare reference strings.

Policy interface (keys are pages, or (pid, page) for global replacement):
    load(key, t)            a page was brought into a frame
    touch(key, t, write)    a resident page was referenced
    forget(key)             a page left memory (evicted or its process ended)
    victim(candidates, t, future)  choose which resident candidate to evict; `future` = upcoming references (OPT only)
"""
from ..registry import registry


class Policy:
    name = "base"

    def __init__(self):
        self.seq = 0
        self.loaded = {}

    def load(self, key, t):
        self.seq += 1
        self.loaded[key] = self.seq

    def touch(self, key, t, write=False):
        pass

    def forget(self, key):
        self.loaded.pop(key, None)

    def victim(self, candidates, t, future=None):
        raise NotImplementedError


@registry.register("replacer", "fifo")
class FIFO(Policy):
    """Evict the page that has been in memory longest."""

    def victim(self, candidates, t, future=None):
        return min(candidates, key=lambda k: self.loaded[k])


@registry.register("replacer", "lru")
class LRU(Policy):
    """Evict the page not used for the longest time."""

    def __init__(self):
        super().__init__()
        self.last = {}

    def load(self, key, t):
        super().load(key, t)
        self.last[key] = t

    def touch(self, key, t, write=False):
        self.last[key] = t

    def forget(self, key):
        super().forget(key)
        self.last.pop(key, None)

    def victim(self, candidates, t, future=None):
        return min(candidates, key=lambda k: (self.last[k], self.loaded[k]))


@registry.register("replacer", "opt")
class OPT(Policy):
    """Belady's optimal: evict the page whose next use is farthest in the future (needs the future, so it is only a yardstick)."""

    def victim(self, candidates, t, future=None):
        future = future or []

        def next_use(k):
            page = k[1] if isinstance(k, tuple) else k
            try:
                return future.index(page)
            except ValueError:
                return len(future) + 1                      # never used again
        return max(candidates, key=lambda k: (next_use(k), -self.loaded[k]))


class _Counting(Policy):
    def __init__(self):
        super().__init__()
        self.count = {}

    def load(self, key, t):
        super().load(key, t)
        self.count[key] = 1

    def touch(self, key, t, write=False):
        self.count[key] = self.count.get(key, 0) + 1

    def forget(self, key):
        super().forget(key)
        self.count.pop(key, None)


@registry.register("replacer", "lfu")
class LFU(_Counting):
    """Least frequently used (ties: oldest)."""

    def victim(self, candidates, t, future=None):
        return min(candidates, key=lambda k: (self.count[k], self.loaded[k]))


@registry.register("replacer", "mfu")
class MFU(_Counting):
    """Most frequently used: the page with the smallest count was probably just brought in (ties: oldest)."""

    def victim(self, candidates, t, future=None):
        return max(candidates, key=lambda k: (self.count[k], -self.loaded[k]))


@registry.register("replacer", "clock")
class Clock(Policy):
    """Second chance: a circular list with a reference bit; the hand clears bits until it finds a 0."""

    def __init__(self):
        super().__init__()
        self.ring, self.ref, self.hand, self.slot = [], {}, 0, None

    def load(self, key, t):
        super().load(key, t)
        self.ref[key] = 1
        if self.slot is not None:
            self.ring[self.slot] = key
            self.slot = None
        else:
            self.ring.append(key)

    def touch(self, key, t, write=False):
        self.ref[key] = 1

    def forget(self, key):
        super().forget(key)
        self.ref.pop(key, None)
        if key in self.ring:
            i = self.ring.index(key)
            if i == self.slot:                              # the victim's slot is about to be refilled
                return
            self.ring.pop(i)
            if i < self.hand:
                self.hand -= 1
            self.hand = self.hand % len(self.ring) if self.ring else 0

    def victim(self, candidates, t, future=None):
        allowed = set(candidates)
        n = len(self.ring)
        while True:
            key = self.ring[self.hand % n]
            if key in allowed and not self.ref.get(key):
                self.slot = self.hand % n
                self.hand = (self.slot + 1) % n
                return key
            if key in allowed:
                self.ref[key] = 0
            self.hand = (self.hand + 1) % n


def make_policy(name):
    return registry.create("replacer", name)


def simulate(refs, frames, algo):
    """Run a reference string through `frames` frames. Returns {"faults", "steps"}; each step is
    {"page", "fault", "victim", "frames": [page | None per frame slot]} (the classic frame-by-frame table)."""
    pol, slots, steps, faults = make_policy(algo), [None] * frames, [], 0
    for t, page in enumerate(refs):
        victim = None
        if page in slots:
            pol.touch(page, t)
            fault = False
        else:
            fault, faults = True, faults + 1
            if None in slots:
                i = slots.index(None)
                pol.load(page, t)
            else:
                victim = pol.victim([s for s in slots], t, refs[t + 1:])
                i = slots.index(victim)
                pol.forget(victim)
                pol.load(page, t)
            slots[i] = page
        steps.append({"page": page, "fault": fault, "victim": victim, "frames": list(slots)})
    return {"faults": faults, "steps": steps}


def working_set_sizes(refs, window):
    """|{pages referenced in the last `window` references}| at every point once the window is full."""
    return [len(set(refs[i - window:i])) for i in range(window, len(refs) + 1)]
