"""Paging building blocks: address splitting, page-table structures, the TLB and effective access time."""
from collections import OrderedDict


def log2(n):
    if n <= 0 or n & (n - 1):
        raise ValueError(f"{n} is not a power of two")
    return n.bit_length() - 1


def split(addr, page_size):
    """Logical address -> (page number, offset)."""
    return addr // page_size, addr % page_size


def translate(page_table, page_size, addr):
    """The classic one-liner: frame number from a list-style page table, then frame * page_size + offset."""
    page, off = split(addr, page_size)
    return page_table[page] * page_size + off


def eat(hit_ratio, tlb_ns, mem_ns, table_refs=1):
    """Effective access time with a TLB. A hit costs tlb + mem; a miss costs tlb + table_refs*mem (walk the page
    table) + mem. table_refs is 1 for a single-level table, 2 for two-level, ..."""
    hit = tlb_ns + mem_ns
    miss = tlb_ns + table_refs * mem_ns + mem_ns
    return hit_ratio * hit + (1 - hit_ratio) * miss


class TLB:
    """Fully associative translation cache. policy: lru | fifo."""

    def __init__(self, size=0, policy="lru"):
        if policy not in ("lru", "fifo"):
            raise ValueError("tlb policy must be lru or fifo")
        self.size, self.policy = size, policy
        self.entries = OrderedDict()
        self.hits = self.misses = self.flushes = 0

    def lookup(self, key):
        if key in self.entries:
            self.hits += 1
            if self.policy == "lru":
                self.entries.move_to_end(key)
            return self.entries[key]
        self.misses += 1
        return None

    def insert(self, key, value):
        if self.size <= 0:
            return
        if key not in self.entries and len(self.entries) >= self.size:
            self.entries.popitem(last=False)
        self.entries[key] = value
        if self.policy == "lru":
            self.entries.move_to_end(key)

    def invalidate(self, pred):
        for k in [k for k in self.entries if pred(k)]:
            del self.entries[k]

    def flush(self):
        self.entries.clear()
        self.flushes += 1

    @property
    def hit_ratio(self):
        total = self.hits + self.misses
        return self.hits / total if total else 0.0


# ---------------------------------------------------------------- page-table structures
class _Base:
    """Common API. Entries are (frame, read_only). lookup() returns (entry | None, memory references used)."""
    kind = "base"

    def __init__(self, va_bits=32, page_size=4096, entry_bytes=4, frames=0):
        self.va_bits, self.page_size, self.entry_bytes, self.frames = va_bits, page_size, entry_bytes, frames
        self.offset_bits = log2(page_size)
        self.page_bits = va_bits - self.offset_bits
        if self.page_bits <= 0:
            raise ValueError("va_bits too small for this page size")


class SinglePT(_Base):
    kind = "single"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.t = {}

    def map(self, pid, page, frame, ro=False):
        self.t.setdefault(pid, {})[page] = (frame, ro)

    def unmap_all(self, pid):
        self.t.pop(pid, None)

    def lookup(self, pid, page):
        return self.t.get(pid, {}).get(page), 1

    def size_bytes(self, pid):  # a flat table must cover the whole virtual address space
        return (1 << self.page_bits) * self.entry_bytes if pid in self.t else 0


class TwoLevelPT(_Base):
    kind = "two_level"

    def __init__(self, **kw):
        super().__init__(**kw)
        self.inner_bits = self.page_bits // 2
        self.outer_bits = self.page_bits - self.inner_bits
        self.t = {}

    def map(self, pid, page, frame, ro=False):
        self.t.setdefault(pid, {}).setdefault(page >> self.inner_bits, {})[page & ((1 << self.inner_bits) - 1)] = (frame, ro)

    def unmap_all(self, pid):
        self.t.pop(pid, None)

    def lookup(self, pid, page):
        inner = self.t.get(pid, {}).get(page >> self.inner_bits)
        if inner is None:
            return None, 1                                  # outer entry empty: one reference
        return inner.get(page & ((1 << self.inner_bits) - 1)), 2

    def size_bytes(self, pid):  # outer table + only the inner tables that exist
        if pid not in self.t:
            return 0
        return ((1 << self.outer_bits) + len(self.t[pid]) * (1 << self.inner_bits)) * self.entry_bytes


class HashedPT(_Base):
    kind = "hashed"
    BUCKETS = 16

    def __init__(self, **kw):
        super().__init__(**kw)
        self.t = {}

    def map(self, pid, page, frame, ro=False):
        b = self.t.setdefault(pid, [[] for _ in range(self.BUCKETS)])[page % self.BUCKETS]
        b[:] = [e for e in b if e[0] != page] + [(page, frame, ro)]

    def unmap_all(self, pid):
        self.t.pop(pid, None)

    def lookup(self, pid, page):
        chain = self.t.get(pid, [[] for _ in range(self.BUCKETS)])[page % self.BUCKETS]
        for i, (pg, fr, ro) in enumerate(chain):
            if pg == page:
                return (fr, ro), 1 + i                        # bucket head + chain steps
        return None, 1 + len(chain)

    def size_bytes(self, pid):  # bucket heads + (page, frame, next) per entry
        if pid not in self.t:
            return 0
        return self.BUCKETS * self.entry_bytes + sum(len(b) for b in self.t[pid]) * 3 * self.entry_bytes


class InvertedPT(_Base):
    """One entry per physical frame, shared by all processes. Plain version searches the table (slow);
    hashed=True adds a hash anchor table so a lookup costs about two references."""
    kind = "inverted"

    def __init__(self, hashed=False, **kw):
        super().__init__(**kw)
        self.hashed = hashed
        self.kind = "inverted_hash" if hashed else "inverted"
        self.frame_of = {}                                   # (pid, page) -> (frame, ro)

    def map(self, pid, page, frame, ro=False):
        self.frame_of[(pid, page)] = (frame, ro)

    def unmap_all(self, pid):
        for k in [k for k in self.frame_of if k[0] == pid]:
            del self.frame_of[k]

    def lookup(self, pid, page):
        e = self.frame_of.get((pid, page))
        if self.hashed:
            return e, 2
        return e, (e[0] + 1) if e else max(self.frames, 1)    # scan frames 0..n until the (pid, page) tag matches

    def size_bytes(self, pid):
        return self.frames * self.entry_bytes * (3 if self.hashed else 2)  # (pid, page[, hash anchor]) per frame


def make_page_table(kind, **kw):
    kinds = {"single": SinglePT, "two_level": TwoLevelPT, "hashed": HashedPT,
             "inverted": lambda **k: InvertedPT(hashed=False, **k), "inverted_hash": lambda **k: InvertedPT(hashed=True, **k)}
    if kind not in kinds:
        raise ValueError(f"unknown page table '{kind}' (have: {', '.join(kinds)})")
    return kinds[kind](**kw)
