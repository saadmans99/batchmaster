"""The `vm` subsystem: demand paging. Uses the same instructions as the `memory` subsystem
(malloc N / access ADDR [w] / mfree) but physical frames are only filled when a page is first touched.

A page fault blocks the process while the page is read in (a request to the FIFO device "swap"; a dirty victim
costs extra for the write-back), then the access completes. Pages are never evicted while being loaded.

Scenario config under "subsystems": {"vm": {...}}:
  size            physical memory in bytes (frames = size // page_size)
  page_size       bytes per page
  replacement     fifo | lru | opt | clock | lfu | mfu            (opt = oracle, needs scope local)
  scope           local  -> a fault replaces one of the process's own pages (each process has a frame quota)
                  global -> a fault may take any process's page
  allocation      equal | proportional | fixed  (how local quotas are set); frames_per_process for fixed; min_frames
  fault_ticks     time to read a page from the swap device; dirty_ticks extra to write back a modified victim
  mem_ns, fault_ns   used for the effective-access-time figure;  ws_window = working-set window in references
"""
from ..errors import SimulationError
from ..ops import Outcome
from ..registry import registry
from .replacement import make_policy, working_set_sizes


@registry.register("subsystem", "vm")
class VirtualMemory:
    always = False

    def __init__(self, size=4096, page_size=256, replacement="lru", scope="local", allocation="equal",
                 frames_per_process=None, min_frames=1, fault_ticks=8, dirty_ticks=4, mem_ns=100,
                 fault_ns=8_000_000, ws_window=10):
        if replacement not in registry.names("replacer"):
            raise ValueError(f"replacement must be one of {registry.names('replacer')}")
        if scope not in ("local", "global") or allocation not in ("equal", "proportional", "fixed"):
            raise ValueError("scope is local|global, allocation is equal|proportional|fixed")
        if replacement == "opt" and scope == "global":
            raise ValueError("opt needs a per-process future, so it only works with scope local")
        self.page_size, self.frames = int(page_size), int(size) // int(page_size)
        self.replacement, self.scope, self.allocation = replacement, scope, allocation
        self.frames_per_process, self.min_frames = frames_per_process, min_frames
        self.fault_ticks, self.dirty_ticks, self.mem_ns, self.fault_ns, self.ws_window = fault_ticks, dirty_ticks, mem_ns, fault_ns, ws_window
        self.free_frames = list(range(self.frames))
        self.resident = {}                 # (pid, page) -> {"frame", "dirty"}
        self.loading = set()
        self.space, self.quota, self.pol, self.trace = {}, {}, {}, {}
        self.cursor, self.refs = {}, {}
        self.per = {}                      # pid -> {"accesses", "faults"}
        self.clock = 0
        self.evictions = self.writebacks = 0
        self.gpol = make_policy(replacement) if scope == "global" else None
        self.k = None

    def attach(self, kernel):
        self.k = kernel
        sizes = {}
        for p in kernel.procs:
            sizes[p.pid] = sum(int(i.args[0]) for i in p.program if i.op == "malloc")
            self.refs[p.pid] = [int(i.args[0]) // self.page_size for i in p.program if i.op == "access"]
            self.cursor[p.pid] = 0
            self.per[p.pid] = {"accesses": 0, "faults": 0}
            self.trace[p.pid] = []
            if self.scope == "local":
                self.pol[p.pid] = make_policy(self.replacement)
        users = {pid: s for pid, s in sizes.items() if s > 0}
        if self.scope == "local" and users:
            for pid, s in users.items():
                if self.allocation == "fixed":
                    if not self.frames_per_process:
                        raise SimulationError("allocation 'fixed' needs frames_per_process")
                    q = self.frames_per_process
                elif self.allocation == "equal":
                    q = self.frames // len(users)
                else:
                    q = self.frames * s // sum(users.values())
                self.quota[pid] = max(self.min_frames, q)
            if sum(self.quota.values()) > self.frames:
                raise SimulationError(f"frame quotas {self.quota} need more than the {self.frames} frames that exist")
        kernel.log.subscribe(self._on_exit, kinds=["exit"])
        kernel.log.subscribe(self._on_wake, kinds=["wake"])

    def log(self, p, op, **kw):
        self.k.log.emit(self.k.now, "vm", getattr(p, "pid", p), op=op, **kw)

    def _pk(self, key):
        return key if self.scope == "global" else key[1]

    def _policy(self, pid):
        return self.gpol if self.scope == "global" else self.pol[pid]

    # -- instructions ----------------------------------------------------------
    def malloc(self, p, args):
        n = int(args[0])
        if n <= 0:
            raise SimulationError(f"{p.pid}: malloc {n} is not a valid size")
        pages = -(-n // self.page_size)
        sp = self.space.setdefault(p.pid, {"pages": 0, "bytes": 0})
        sp["pages"] += pages
        sp["bytes"] += n
        self.log(p, "alloc", bytes=n, pages=pages)
        return Outcome.NEXT

    def access(self, p, args):
        pid, addr = p.pid, int(args[0])
        write = len(args) > 1 and str(args[1]) == "w"
        page = addr // self.page_size
        sp = self.space.get(pid)
        if sp is None or page >= sp["pages"]:
            self.log(p, "fault_invalid", addr=addr)
            p.ext["killed"] = f"memory fault: address {addr} is outside the address space (invalid page {page})"
            return Outcome.EXIT
        self.clock += 1
        self.cursor[pid] += 1
        self.per[pid]["accesses"] += 1
        self.trace[pid].append(page)
        key = (pid, page)
        if key in self.resident:
            self._policy(pid).touch(self._pk(key), self.clock, write)
            if write:
                self.resident[key]["dirty"] = True
            self.log(p, "access", page=page, frame=self.resident[key]["frame"], fault=False)
            return Outcome.NEXT
        # page fault
        self.per[pid]["faults"] += 1
        frame, victim = self._get_frame(p)
        self.resident[key] = {"frame": frame, "dirty": write}
        self._policy(pid).load(self._pk(key), self.clock)
        self.loading.add(key)
        ticks = self.fault_ticks + (self.dirty_ticks if victim and victim["dirty"] else 0)
        self.k.devices.request(p, "swap", ticks)
        self.k.block_reason(p, f"page fault on page {page}")
        self.log(p, "access", page=page, frame=frame, fault=True, ticks=ticks,
                 **({"victim": list(victim["key"]), "victim_dirty": victim["dirty"]} if victim else {}))
        return Outcome.BLOCK

    def _get_frame(self, p):
        pid = p.pid
        mine = [k for k in self.resident if k[0] == pid]
        if self.free_frames and (self.scope == "global" or len(mine) < self.quota.get(pid, self.frames)):
            return self.free_frames.pop(0), None
        pool = mine if self.scope == "local" else list(self.resident)
        cands = [k for k in pool if k not in self.loading]
        if not cands:
            if self.free_frames:
                return self.free_frames.pop(0), None
            raise SimulationError(f"{pid}: no page can be evicted (every candidate is still loading)")
        future = self.refs[pid][self.cursor[pid]:]
        pick = self._policy(pid).victim([self._pk(k) for k in cands], self.clock, future)
        vkey = pick if self.scope == "global" else (pid, pick)
        info = self.resident.pop(vkey)
        self._policy(vkey[0]).forget(pick)
        self.evictions += 1
        self.writebacks += info["dirty"]
        return info["frame"], {"key": vkey, "dirty": info["dirty"]}

    def free(self, p):
        pid = p.pid
        for key in [k for k in self.resident if k[0] == pid]:
            info = self.resident.pop(key)
            self._policy(pid).forget(self._pk(key))
            self.free_frames.append(info["frame"])
        self.free_frames.sort()
        self.loading = {k for k in self.loading if k[0] != pid}
        if self.space.pop(pid, None):
            self.log(p, "free")

    def _on_exit(self, event):
        p = next((q for q in self.k.procs if q.pid == event.pid), None)
        if p is not None:
            self.free(p)

    def _on_wake(self, event):
        self.loading = {k for k in self.loading if k[0] != event.pid}

    # -- reporting ---------------------------------------------------------------
    def summary(self):
        acc = sum(v["accesses"] for v in self.per.values())
        faults = sum(v["faults"] for v in self.per.values())
        pf = faults / acc if acc else 0.0
        ws = {}
        for pid, tr in self.trace.items():
            sizes = working_set_sizes(tr, self.ws_window) if len(tr) >= self.ws_window else []
            if sizes:
                ws[pid] = {"max": max(sizes), "mean": round(sum(sizes) / len(sizes), 2)}
        return {"replacement": self.replacement, "scope": self.scope, "allocation": self.allocation, "frames": self.frames,
                "page_size": self.page_size, "accesses": acc, "faults": faults, "fault_rate": round(pf, 4),
                "evictions": self.evictions, "writebacks": self.writebacks,
                "effective_access_ns": round((1 - pf) * self.mem_ns + pf * self.fault_ns, 1),
                "quota": dict(self.quota), "working_set": ws, "ws_window": self.ws_window,
                "per_process": {pid: {**v, "fault_rate": round(v["faults"] / v["accesses"], 4) if v["accesses"] else 0.0}
                                for pid, v in self.per.items()}}
