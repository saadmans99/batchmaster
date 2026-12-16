"""The `memory` subsystem: contiguous allocation, paging with a TLB, or segmentation.

Instructions (1 tick each, shared with stage 5's `vm` subsystem):
  malloc ...    contiguous:   malloc N               paging: malloc N [ro]        segmentation: malloc SEG N
                blocks (waits) until enough memory is free
  mfree         give back everything the process holds (also done automatically at exit)
  access ...    contiguous:   access ADDR            paging: access ADDR [w]      segmentation: access SEG OFFSET
                an illegal address is a fault: the process is killed (the trap to the OS in the classic example)

Scenario config under "subsystems": {"memory": {...}}:
  mode        "contiguous" | "paging" | "segmentation"
  size        total physical memory in bytes
  fit         "first" | "best" | "worst"      (contiguous / segmentation)
  compaction  true -> squeeze holes together when a request fits in total free space but in no single hole
  page_size   bytes per page/frame (power of two)                                   (paging)
  tlb         {"size": 4, "policy": "lru" | "fifo", "asid": false}   asid=false -> TLB is flushed on every process switch
  mem_ns, tlb_ns   memory and TLB access times used for the effective-access-time figures
  table       "single" | "two_level" | "hashed" | "inverted" | "inverted_hash";  va_bits, entry_bytes
"""
from ..errors import SimulationError
from ..ops import Outcome
from ..process import COST
from ..registry import registry
from ..sync import UnitOp
from .allocators import ContiguousAllocator
from .paging import TLB, eat, make_page_table, split
from .segmentation import SegmentFault, SegmentTable

MODES = ("contiguous", "paging", "segmentation")


@registry.register("subsystem", "memory")
class Memory:
    always = False

    def __init__(self, mode="contiguous", size=1024, fit="first", compaction=False, page_size=256, tlb=None,
                 mem_ns=100, tlb_ns=10, table="single", va_bits=16, entry_bytes=4):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.mode, self.size, self.compaction = mode, int(size), bool(compaction)
        self.page_size, self.mem_ns, self.tlb_ns = int(page_size), mem_ns, tlb_ns
        tlb = tlb or {}
        self.tlb_cfg = {"size": 0, "policy": "lru", "asid": False, **tlb}
        self.tlb = TLB(self.tlb_cfg["size"], self.tlb_cfg["policy"])
        self.tlb_owner = None
        self.waiting = []                      # (proc, request) blocked in malloc
        self.peak = {"used": 0, "external_fragmentation": 0.0, "internal_fragmentation_bytes": 0, "waiting": 0}
        self.stats = {"malloc_blocks": 0, "accesses": 0, "total_ns": 0, "faults": 0, "compactions": 0, "compaction_bytes": 0, "refs": 0}
        self.table_kind = table
        self._cfg_pt = {"va_bits": va_bits, "page_size": self.page_size, "entry_bytes": entry_bytes}
        if mode == "paging":
            self.frames = self.size // self.page_size
            self.free_frames = list(range(self.frames))
            self.pt = make_page_table(table, frames=self.frames, **self._cfg_pt)
            self.space = {}                    # pid -> {"pages": n, "bytes": requested, "frames": [..]}
        else:
            self.alloc = ContiguousAllocator(self.size, fit)
            self.segtab = {}                   # pid -> SegmentTable (segmentation)
        self.k = None

    def attach(self, kernel):
        self.k = kernel
        kernel.log.subscribe(self._on_exit, kinds=["exit"])

    def log(self, p, op, **kw):
        self.k.log.emit(self.k.now, "mem", getattr(p, "pid", p), op=op, **kw)

    # -- malloc ---------------------------------------------------------------
    def malloc(self, p, args):
        req = self._parse_malloc(p, args)
        if self._try_alloc(p, req):
            return Outcome.NEXT
        self.waiting.append((p, req))
        self.stats["malloc_blocks"] += 1
        self._update_peak()
        self.k.block_reason(p, f"mem: waiting for {self._describe(req)} (free {self._free_txt()})")
        self.log(p, "block", request=self._describe(req))
        return Outcome.BLOCK

    def _parse_malloc(self, p, args):
        try:
            if self.mode == "segmentation":
                return {"seg": str(args[0]), "n": int(args[1])}
            return {"n": int(args[0]), "ro": len(args) > 1 and str(args[1]) == "ro"}
        except (IndexError, ValueError):
            raise SimulationError(f"{p.pid}: bad malloc arguments {list(args)} for mode {self.mode}") from None

    def _update_peak(self):
        pk = self.peak
        pk["waiting"] = max(pk["waiting"], len(self.waiting))
        if self.mode == "paging":
            pk["used"] = max(pk["used"], self.frames - len(self.free_frames))
            pk["internal_fragmentation_bytes"] = max(pk["internal_fragmentation_bytes"], sum(
                sp["pages"] * self.page_size - sp["bytes"] for sp in self.space.values()))
        else:
            st = self.alloc.stats()
            pk["used"] = max(pk["used"], st["used"])
            pk["external_fragmentation"] = max(pk["external_fragmentation"], st["external_fragmentation"])

    def _describe(self, req):
        return f"{req['n']} bytes" + (f" for segment {req['seg']}" if "seg" in req else "")

    def _free_txt(self):
        if self.mode == "paging":
            return f"{len(self.free_frames)} frames"
        return f"{self.alloc.free_total} bytes, largest hole {self.alloc.largest_hole}"

    def _try_alloc(self, p, req):
        n = req["n"]
        if n <= 0 or n > self.size:
            raise SimulationError(f"{p.pid}: malloc {n} can never be satisfied (memory is {self.size} bytes)")
        if self.mode == "paging":
            need = -(-n // self.page_size)
            if need > len(self.free_frames):
                return False
            sp = self.space.setdefault(p.pid, {"pages": 0, "bytes": 0, "frames": []})
            for _ in range(need):
                frame = self.free_frames.pop(0)
                self.pt.map(p.pid, sp["pages"], frame, req["ro"])
                sp["frames"].append(frame)
                sp["pages"] += 1
            sp["bytes"] += n
            self.log(p, "alloc", bytes=n, pages=need, frames=sp["frames"][-need:], internal_waste=need * self.page_size - n)
            self._update_peak()
            return True
        key = (p.pid, req["seg"]) if self.mode == "segmentation" else p.pid
        if self.mode == "contiguous" and key in self.alloc.blocks:
            raise SimulationError(f"{p.pid} already holds a block (contiguous mode allows one malloc per process)")
        start = self.alloc.alloc(key, n)
        if start is None and self.compaction and self.alloc.free_total >= n:
            moves = self.alloc.compact()
            self.stats["compactions"] += 1
            moved = sum(self.alloc.blocks[k][1] for k, _, _ in moves)
            self.stats["compaction_bytes"] += moved
            self._sync_segments()
            self.log(p, "compact", moved=len(moves), bytes=moved, moves=[(str(k), a, b) for k, a, b in moves])
            start = self.alloc.alloc(key, n)
        if start is None:
            return False
        if self.mode == "segmentation":
            self.segtab.setdefault(p.pid, SegmentTable()).add(req["seg"], start, n)
        self.log(p, "alloc", bytes=n, start=start, **({"seg": req["seg"]} if "seg" in req else {}))
        self._update_peak()
        return True

    def _sync_segments(self):
        if self.mode == "segmentation":
            for pid, tab in self.segtab.items():
                for seg in list(tab.segs):
                    tab.segs[seg] = (self.alloc.blocks[(pid, seg)][0], tab.segs[seg][1])

    # -- free -------------------------------------------------------------------
    def free(self, p):
        pid = p.pid
        if self.mode == "paging":
            sp = self.space.pop(pid, None)
            if not sp:
                return
            self.free_frames = sorted(self.free_frames + sp["frames"])
            self.pt.unmap_all(pid)
            self.tlb.invalidate(lambda k: (k[0] if isinstance(k, tuple) else self.tlb_owner) == pid)
            self.log(p, "free", pages=sp["pages"], frames=sp["frames"])
        else:
            keys = [k for k in self.alloc.blocks if (k[0] if isinstance(k, tuple) else k) == pid]
            if not keys:
                return
            freed = sum(self.alloc.blocks[k][1] for k in keys)
            for k in keys:
                self.alloc.free(k)
            self.segtab.pop(pid, None)
            self.log(p, "free", bytes=freed)
        self._update_peak()
        self._retry()

    def _retry(self):
        for item in list(self.waiting):
            p, req = item
            if p.state.value == "terminated":
                self.waiting.remove(item)
            elif self._try_alloc(p, req):
                self.waiting.remove(item)
                self.k.wake(p)

    def _on_exit(self, event):
        self.waiting = [(p, r) for p, r in self.waiting if p.pid != event.pid]
        p = next((q for q in self.k.procs if q.pid == event.pid), None)
        if p is not None:
            self.free(p)

    # -- access -------------------------------------------------------------------
    def access(self, p, args):
        self.stats["accesses"] += 1
        try:
            if self.mode == "paging":
                phys, ns, info = self._access_paging(p, args)
            elif self.mode == "segmentation":
                tab = self.segtab.get(p.pid)
                if tab is None:
                    raise SegmentFault("process has no segments")
                phys, ns, info = tab.translate(str(args[0]), int(args[1])), self.mem_ns * 2, {"seg": args[0], "offset": args[1]}
                ns = self.mem_ns * 2  # segment-table lookup + the access itself
            else:
                if p.pid not in self.alloc.blocks:
                    raise SegmentFault("process has no memory")
                base, limit = self.alloc.blocks[p.pid]
                if not 0 <= int(args[0]) < limit:
                    raise SegmentFault(f"address {args[0]} is beyond the limit {limit}")
                phys, ns, info = base + int(args[0]), self.mem_ns, {"base": base, "limit": limit}
        except SegmentFault as e:
            return self._fault(p, str(e))
        self.stats["total_ns"] += ns
        self.log(p, "access", addr=list(args), phys=phys, ns=ns, **info)
        return Outcome.NEXT

    def _fault(self, p, why):
        self.stats["faults"] += 1
        self.log(p, "fault", reason=why)
        p.ext["killed"] = f"memory fault: {why}"
        return Outcome.EXIT

    def _access_paging(self, p, args):
        addr, write = int(args[0]), len(args) > 1 and str(args[1]) == "w"
        page, off = split(addr, self.page_size)
        sp = self.space.get(p.pid)
        if sp is None or page >= sp["pages"]:
            raise SegmentFault(f"address {addr} is outside the address space (invalid page {page})")
        key = (p.pid, page) if self.tlb_cfg["asid"] else page
        if not self.tlb_cfg["asid"] and self.tlb_owner not in (None, p.pid):
            self.tlb.flush()                                   # no address-space ids: other process's entries are stale
        self.tlb_owner = p.pid
        entry = self.tlb.lookup(key) if self.tlb.size else None
        if entry is not None:
            ns, hit, refs = self.tlb_ns + self.mem_ns, True, 0
        else:
            entry, refs = self.pt.lookup(p.pid, page)
            if entry is None:
                raise SegmentFault(f"page {page} is not mapped")
            ns, hit = (self.tlb_ns if self.tlb.size else 0) + (refs + 1) * self.mem_ns, False
            if self.tlb.size:
                self.tlb.insert(key, entry)
        frame, ro = entry
        if write and ro:
            raise SegmentFault(f"write to read-only page {page}")
        self.stats["refs"] += refs
        return frame * self.page_size + off, ns, {"page": page, "frame": frame, "tlb": "hit" if hit else ("miss" if self.tlb.size else "off")}

    # -- reporting -----------------------------------------------------------------
    def summary(self):
        s = {"mode": self.mode, "size": self.size, "accesses": self.stats["accesses"], "faults": self.stats["faults"],
             "total_ns": self.stats["total_ns"],
             "measured_eat_ns": round(self.stats["total_ns"] / max(self.stats["accesses"] - self.stats["faults"], 1), 2),
             "waiting": [p.pid for p, _ in self.waiting], "peak": dict(self.peak), "malloc_blocks": self.stats["malloc_blocks"]}
        if self.mode == "paging":
            used = self.frames - len(self.free_frames)
            waste = sum(sp["pages"] * self.page_size - sp["bytes"] for sp in self.space.values())
            s.update({"page_size": self.page_size, "frames": self.frames, "frames_used": used,
                      "internal_fragmentation_bytes": waste, "table": self.table_kind,
                      "table_bytes": {pid: self.pt.size_bytes(pid) for pid in self.space},
                      "tlb": {"size": self.tlb.size, "hits": self.tlb.hits, "misses": self.tlb.misses,
                              "hit_ratio": round(self.tlb.hit_ratio, 4), "flushes": self.tlb.flushes},
                      "table_refs": self.stats["refs"],
                      "page_tables": {pid: {pg: fr for pg, fr in enumerate(sp["frames"])} for pid, sp in self.space.items()}})
        else:
            s.update({"fit": self.alloc.fit, **self.alloc.stats(), "map": self.alloc.snapshot(),
                      "compactions": self.stats["compactions"], "compaction_bytes": self.stats["compaction_bytes"]})
        return s


def mem_of(kernel):
    for name in ("memory", "vm"):
        if name in kernel.subsystems:
            return kernel.subsystems[name]
    raise SimulationError("no memory subsystem is configured (add subsystems.memory or subsystems.vm to the scenario)")


def _op(name):
    def deco(cls):
        registry.register("op", name)(cls)
        COST[name] = lambda args: 1
        return cls
    return deco


@_op("malloc")
class Malloc(UnitOp):
    def act(self, k, p, ins, s):
        return mem_of(k).malloc(p, ins.args)


@_op("mfree")
class MFree(UnitOp):
    def act(self, k, p, ins, s):
        mem_of(k).free(p)
        return Outcome.NEXT


@_op("access")
class Access(UnitOp):
    def act(self, k, p, ins, s):
        return mem_of(k).access(p, ins.args)
