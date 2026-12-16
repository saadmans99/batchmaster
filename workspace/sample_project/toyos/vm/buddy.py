"""Buddy system for kernel memory: power-of-two blocks, split on allocate, merge buddies on free."""


def _next_pow2(n):
    p = 1
    while p < n:
        p <<= 1
    return p


class BuddyAllocator:
    def __init__(self, size, min_block=1):
        if size & (size - 1):
            raise ValueError("size must be a power of two")
        self.size, self.min_block = size, min_block
        self.free = {size: [0]}                      # block size -> sorted list of start addresses
        self.blocks = {}                             # key -> (start, block size, requested)

    def alloc(self, key, n):
        """Returns {"start", "block", "splits"} or None. `splits` lists each halving done: (from size, start)."""
        want = max(_next_pow2(n), self.min_block)
        size = next((s for s in sorted(self.free) if s >= want and self.free[s]), None)
        if size is None:
            return None
        start = self.free[size].pop(0)
        if not self.free[size]:
            del self.free[size]
        splits = []
        while size > want:
            size //= 2
            splits.append((size * 2, start))
            self.free.setdefault(size, []).append(start + size)   # upper half becomes a free buddy
            self.free[size].sort()
        self.blocks[key] = (start, want, n)
        return {"start": start, "block": want, "splits": splits}

    def release(self, key):
        start, size, _ = self.blocks.pop(key)
        merges = []
        while size < self.size:
            buddy = start ^ size
            if buddy in self.free.get(size, []):
                self.free[size].remove(buddy)
                if not self.free[size]:
                    del self.free[size]
                start = min(start, buddy)
                size *= 2
                merges.append((size, start))
            else:
                break
        self.free.setdefault(size, []).append(start)
        self.free[size].sort()
        return merges

    @property
    def internal_fragmentation(self):
        return sum(block - req for _, block, req in self.blocks.values())

    def snapshot(self):
        segs = [{"start": s, "size": b, "owner": k, "requested": r} for k, (s, b, r) in self.blocks.items()]
        segs += [{"start": s, "size": sz, "owner": None} for sz, starts in self.free.items() for s in starts]
        return sorted(segs, key=lambda d: d["start"])
