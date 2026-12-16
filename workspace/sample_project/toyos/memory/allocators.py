"""Contiguous (variable-partition) memory allocation: first / best / worst fit, fragmentation, compaction.
Pure data structure, no kernel needed. Addresses are byte offsets from 0."""

FITS = ("first", "best", "worst")


class ContiguousAllocator:
    def __init__(self, size, fit="first", holes=None):
        """holes=[(start, size), ...] pre-defines the free list (everything else counts as occupied); used to
        reproduce classic examples such as 'holes of 100K, 500K, 200K, 300K, 600K'."""
        if fit not in FITS:
            raise ValueError(f"fit must be one of {FITS}")
        self.size, self.fit = size, fit
        self.blocks = {}                                   # key -> (start, size)
        self.holes = [[0, size]] if holes is None else sorted([list(h) for h in holes])

    # -- core ---------------------------------------------------------------
    def _pick(self, n):
        cands = [i for i, (_, sz) in enumerate(self.holes) if sz >= n]
        if not cands:
            return None
        if self.fit == "first":
            return cands[0]
        key = (lambda i: (self.holes[i][1], self.holes[i][0])) if self.fit == "best" else (lambda i: (-self.holes[i][1], self.holes[i][0]))
        return min(cands, key=key)

    def alloc(self, key, n):
        """Reserve n bytes for `key`; returns the start address or None if no single hole is big enough."""
        if n <= 0:
            raise ValueError("size must be positive")
        if key in self.blocks:
            raise ValueError(f"{key!r} already holds a block")
        i = self._pick(n)
        if i is None:
            return None
        start = self.holes[i][0]
        self.holes[i][0] += n
        self.holes[i][1] -= n
        if self.holes[i][1] == 0:
            del self.holes[i]
        self.blocks[key] = (start, n)
        return start

    def free(self, key):
        start, n = self.blocks.pop(key)
        self.holes.append([start, n])
        self.holes.sort()
        merged = [self.holes[0]]
        for s, sz in self.holes[1:]:
            if merged[-1][0] + merged[-1][1] == s:
                merged[-1][1] += sz
            else:
                merged.append([s, sz])
        self.holes = merged
        return start, n

    def compact(self):
        """Slide every block down to address 0 so all free space becomes one hole. Returns [(key, old, new)]."""
        moves, cur = [], 0
        for key, (start, n) in sorted(self.blocks.items(), key=lambda kv: kv[1][0]):
            if start != cur:
                moves.append((key, start, cur))
                self.blocks[key] = (cur, n)
            cur += n
        self.holes = [[cur, self.size - cur]] if cur < self.size else []
        return moves

    # -- inspection -----------------------------------------------------------
    @property
    def free_total(self):
        return sum(sz for _, sz in self.holes)

    @property
    def largest_hole(self):
        return max((sz for _, sz in self.holes), default=0)

    def stats(self):
        free = self.free_total
        return {"size": self.size, "used": self.size - free, "free": free, "holes": len(self.holes),
                "largest_hole": self.largest_hole,
                # share of the free memory that is NOT in the largest hole (unusable for a big request)
                "external_fragmentation": 0.0 if free == 0 else round(1 - self.largest_hole / free, 4)}

    def snapshot(self):
        """Address-ordered map: [{"start", "size", "owner"}] where owner is None for a hole and "(reserved)" for
        space occupied by something that is not tracked (only with pre-defined holes)."""
        segs = [{"start": s, "size": n, "owner": k} for k, (s, n) in self.blocks.items()]
        segs += [{"start": s, "size": n, "owner": None} for s, n in self.holes]
        segs.sort(key=lambda d: d["start"])
        out, cur = [], 0
        for d in segs:
            if d["start"] > cur:
                out.append({"start": cur, "size": d["start"] - cur, "owner": "(reserved)"})
            out.append(d)
            cur = d["start"] + d["size"]
        if cur < self.size:
            out.append({"start": cur, "size": self.size - cur, "owner": "(reserved)"})
        return out
