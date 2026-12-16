"""A small block-based file system, as a pure class (no kernel needed).

Allocation methods: contiguous | linked | fat | indexed (UNIX-style inode: direct + single + double indirect blocks).
Every operation returns {"ok", "error", "accesses", ...} where `accesses` is the list of ("r"|"w", block) disk
accesses it caused (after the block cache), so the cost of each method can be compared exactly.

Layout: block 0 superblock; then (fat) the FAT, or (indexed) the inode table; then data blocks. Free space is a bitmap.
"""
import math
from collections import OrderedDict

METHODS = ("contiguous", "linked", "fat", "indexed")


class FsError(Exception):
    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg


class Inode:
    def __init__(self, ino, kind, owner, group, mode):
        self.ino, self.kind, self.owner, self.group, self.mode = ino, kind, owner, group, mode
        self.size, self.nlink = 0, 1
        self.blocks, self.index_blocks = [], []
        self.entries, self.target = {}, None


class FileSystem:
    def __init__(self, blocks=256, block_size=512, method="indexed", cache_blocks=0, fat_cached=True, direct=12, inodes=64):
        if method not in METHODS:
            raise ValueError(f"method must be one of {METHODS}")
        self.nblocks, self.bs, self.method = blocks, block_size, method
        self.ptrs, self.direct, self.fat_cached = block_size // 4, direct, fat_cached
        reserved = 1
        self.fat_start = self.inode_start = None
        if method == "fat":
            self.fat_start = reserved
            reserved += math.ceil(blocks * 4 / block_size)
        if method == "indexed":
            self.inode_start = reserved
            reserved += math.ceil(inodes * 32 / block_size)
        self.reserved = reserved
        self.free = [i >= reserved for i in range(blocks)]
        self.inodes, self.next_ino = {}, 1
        self.cache_size, self.cache = cache_blocks, OrderedDict()
        self.stats = {"reads": 0, "writes": 0, "cache_hits": 0, "cache_misses": 0}
        self.root = self._new_inode("dir", "root", "root", 0o755)
        self.root.blocks = [self._alloc_block()]

    # ---------------------------------------------------------------- helpers
    def _new_inode(self, kind, owner, group, mode):
        ino = Inode(self.next_ino, kind, owner, group, mode)
        self.inodes[ino.ino] = ino
        self.next_ino += 1
        return ino

    def _alloc_block(self):
        for i, f in enumerate(self.free):
            if f:
                self.free[i] = False
                return i
        raise FsError("no space left on the device")

    def _alloc_n(self, n):
        if self.free_blocks < n:
            raise FsError(f"no space left: need {n} blocks, {self.free_blocks} free")
        return [self._alloc_block() for _ in range(n)]

    def _alloc_extent(self, n, start_from=0):
        run = 0
        for i in range(start_from, self.nblocks):
            run = run + 1 if self.free[i] else 0
            if run == n:
                for j in range(i - n + 1, i + 1):
                    self.free[j] = False
                return list(range(i - n + 1, i + 1))
        raise FsError(f"no contiguous run of {n} blocks ({self.free_blocks} blocks free in total, largest run {self.largest_free_run})")

    def _free_blocks(self, blocks):
        for b in blocks:
            self.free[b] = True

    @property
    def free_blocks(self):
        return sum(self.free)

    @property
    def largest_free_run(self):
        best = run = 0
        for f in self.free:
            run = run + 1 if f else 0
            best = max(best, run)
        return best

    def _nblocks(self, nbytes):
        return math.ceil(nbytes / self.bs)

    def _inode_block(self, ino):
        return self.inode_start + (ino.ino * 32) // self.bs

    def _fat_block(self, b):
        return self.fat_start + (b * 4) // self.bs

    def _index_needed(self, n):
        """Index blocks an indexed file with n data blocks needs (single indirect, then double indirect)."""
        if n <= self.direct:
            return 0
        rest = n - self.direct
        need = 1
        if rest > self.ptrs:
            need += 1 + math.ceil((rest - self.ptrs) / self.ptrs)
        return need

    def _cache(self, accesses):
        """Filter reads through the LRU block cache; writes always go to disk (write-through) and refresh the cache."""
        out = []
        for kind, b in accesses:
            if kind == "r" and self.cache_size:
                if b in self.cache:
                    self.cache.move_to_end(b)
                    self.stats["cache_hits"] += 1
                    continue
                self.stats["cache_misses"] += 1
            if self.cache_size:
                self.cache[b] = True
                self.cache.move_to_end(b)
                while len(self.cache) > self.cache_size:
                    self.cache.popitem(last=False)
            out.append((kind, b))
            self.stats["reads" if kind == "r" else "writes"] += 1
        return out

    # ---------------------------------------------------------------- permissions + path resolution
    @staticmethod
    def _allowed(ino, user, want):
        name, groups = user
        if name == "root":
            return True
        shift = 6 if ino.owner == name else 3 if ino.group in groups else 0
        bit = {"r": 4, "w": 2, "x": 1}[want]
        return bool((ino.mode >> shift) & bit)

    def _walk(self, path, user, follow_last=True, depth=0):
        """Resolve a path. Returns (inode, parent, name, reads); reading each directory on the way costs one block read."""
        if depth > 8:
            raise FsError("too many levels of symbolic links")
        parts = [p for p in path.split("/") if p]
        cur, parent, reads = self.root, None, [("r", self.root.blocks[0])]
        name = ""
        for i, part in enumerate(parts):
            if cur.kind != "dir":
                raise FsError(f"'{part}': parent is not a directory")
            if not self._allowed(cur, user, "x"):
                raise FsError(f"permission denied: cannot search directory (needs x)")
            parent, name = cur, part
            nxt = cur.entries.get(part)
            if nxt is None:
                if i == len(parts) - 1:
                    return None, parent, name, reads
                raise FsError(f"no such file or directory: {'/' + '/'.join(parts[:i + 1])}")
            cur = self.inodes[nxt]
            if cur.kind == "symlink" and (follow_last or i < len(parts) - 1):
                tgt, _, _, more = self._walk(cur.target, user, True, depth + 1)
                if tgt is None:
                    raise FsError(f"dangling symbolic link to {cur.target}")
                cur, reads = tgt, reads + more
            if cur.kind == "dir":
                reads.append(("r", cur.blocks[0]))
        return cur, parent, name, reads

    def _need(self, ino, user, want, what):
        if not self._allowed(ino, user, want):
            raise FsError(f"permission denied: {what} needs '{want}'")

    def _result(self, accesses, **kw):
        return {"ok": True, "error": None, "accesses": self._cache(accesses), **kw}

    # ---------------------------------------------------------------- operations (each may raise FsError)
    def mkdir(self, path, user):
        ino, parent, name, reads = self._walk(path, user)
        if ino is not None:
            raise FsError(f"'{path}' already exists")
        self._need(parent, user, "w", "creating an entry in the parent directory")
        blk = self._alloc_block()                       # allocate first: a full disk must not leave an orphan inode
        d = self._new_inode("dir", user[0], (user[1] or ["users"])[0], 0o755)
        d.blocks = [blk]
        parent.entries[name] = d.ino
        return self._result(reads + [("w", d.blocks[0]), ("w", parent.blocks[0])])

    def create(self, path, nbytes, user):
        ino, parent, name, reads = self._walk(path, user)
        if ino is not None:
            raise FsError(f"'{path}' already exists")
        self._need(parent, user, "w", "creating an entry in the parent directory")
        f = self._new_inode("file", user[0], (user[1] or ["users"])[0], 0o644)
        n = self._nblocks(nbytes)
        try:
            writes = self._allocate(f, n)
        except FsError:
            del self.inodes[f.ino]
            raise
        f.size = nbytes
        parent.entries[name] = f.ino
        return self._result(reads + writes + [("w", parent.blocks[0])], size=nbytes, blocks=len(f.blocks))

    def _allocate(self, f, n):
        """Give file f n data blocks using the configured method; returns the write accesses (data + metadata)."""
        writes = []
        if n == 0:
            return writes
        if self.method == "contiguous":
            f.blocks = self._alloc_extent(n)
        elif self.method in ("linked", "fat"):
            f.blocks = self._alloc_n(n)
            if self.method == "fat":
                writes += [("w", fb) for fb in sorted({self._fat_block(b) for b in f.blocks})]
        else:
            need = self._index_needed(n)
            if self.free_blocks < n + need:
                raise FsError(f"no space left: need {n + need} blocks, {self.free_blocks} free")
            f.blocks = self._alloc_n(n)
            f.index_blocks = self._alloc_n(need)
            writes += [("w", b) for b in f.index_blocks] + [("w", self._inode_block(f))]
        return [("w", b) for b in f.blocks] + writes

    def _read_cost(self, f, i=None):
        """Disk reads needed to read data block i of f (None = the whole file)."""
        n = len(f.blocks)
        rng = range(n) if i is None else [i]
        if i is not None and not 0 <= i < n:
            raise FsError(f"block {i} is outside the file ({n} blocks)")
        if n == 0:
            return []
        if self.method == "contiguous":
            return [("r", f.blocks[j]) for j in rng]
        if self.method == "linked":      # follow the chain from the first block to reach block i
            last = max(rng)
            return [("r", f.blocks[j]) for j in range(last + 1)] if i is not None else [("r", b) for b in f.blocks]
        if self.method == "fat":
            fat = [] if self.fat_cached else [("r", fb) for fb in sorted({self._fat_block(f.blocks[j]) for j in range(max(rng) + 1)})]
            return fat + [("r", f.blocks[j]) for j in rng]
        idx = f.index_blocks if i is None else f.index_blocks[: self._index_needed(i + 1)]
        return [("r", self._inode_block(f))] + [("r", b) for b in idx] + [("r", f.blocks[j]) for j in rng]

    def read(self, path, user, block=None):
        f, _, _, reads = self._walk(path, user)
        if f is None:
            raise FsError(f"no such file: {path}")
        if f.kind != "file":
            raise FsError(f"'{path}' is not a regular file")
        self._need(f, user, "r", "reading")
        return self._result(reads + self._read_cost(f, block), blocks=len(f.blocks))

    def append(self, path, nbytes, user):
        f, parent, _, reads = self._walk(path, user)
        if f is None or f.kind != "file":
            raise FsError(f"no such file: {path}")
        self._need(f, user, "w", "appending")
        n1, n2 = len(f.blocks), self._nblocks(f.size + nbytes)
        extra, acc = n2 - n1, []
        if n1 and f.size % self.bs:                                     # room left in the last block: read-modify-write
            acc += [("r", f.blocks[-1]), ("w", f.blocks[-1])]
        if extra > 0:
            if self.method == "contiguous":
                nxt = f.blocks[-1] + 1 if f.blocks else None
                if f.blocks and all(nxt + j < self.nblocks and self.free[nxt + j] for j in range(extra)):
                    new = list(range(nxt, nxt + extra))
                    for b in new:
                        self.free[b] = False
                    f.blocks += new
                    acc += [("w", b) for b in new]
                else:                                                   # no room after the file: move it somewhere bigger
                    old = list(f.blocks)
                    self._free_blocks(old)
                    try:
                        f.blocks = self._alloc_extent(n2)
                    except FsError:
                        for b in old:
                            self.free[b] = False
                        f.blocks = old
                        raise
                    acc += [("r", b) for b in old] + [("w", b) for b in f.blocks]   # copy the old data, write the new
            else:
                new = self._alloc_n(extra)
                if self.method == "linked" and f.blocks:
                    acc.append(("w", f.blocks[-1]))                      # old tail must point at the new block
                if self.method == "fat":
                    acc += [("w", fb) for fb in sorted({self._fat_block(b) for b in new + f.blocks[-1:]})]
                if self.method == "indexed":
                    need = self._index_needed(n2) - len(f.index_blocks)
                    if need > 0:
                        f.index_blocks += self._alloc_n(need)
                    acc += [("w", b) for b in f.index_blocks[-max(need, 1):]] + [("w", self._inode_block(f))]
                f.blocks += new
                acc += [("w", b) for b in new]
        elif self.method == "indexed":
            acc.append(("w", self._inode_block(f)))
        f.size += nbytes
        return self._result(reads + acc, size=f.size, blocks=len(f.blocks))

    def delete(self, path, user):
        f, parent, name, reads = self._walk(path, user, follow_last=False)
        if f is None:
            raise FsError(f"no such file: {path}")
        self._need(parent, user, "w", "removing the directory entry")
        if f.kind == "dir" and f.entries:
            raise FsError(f"directory '{path}' is not empty")
        del parent.entries[name]
        acc = [("w", parent.blocks[0])]
        f.nlink -= 1
        if f.nlink <= 0:
            if self.method == "fat":
                acc += [("w", fb) for fb in sorted({self._fat_block(b) for b in f.blocks})]
            if self.method == "indexed" and f.kind == "file":
                acc.append(("w", self._inode_block(f)))
            self._free_blocks(f.blocks + f.index_blocks)
            del self.inodes[f.ino]
        return self._result(reads + acc, freed=len(f.blocks) if f.nlink <= 0 else 0)

    def link(self, src, dst, user):
        f, _, _, r1 = self._walk(src, user)
        if f is None or f.kind != "file":
            raise FsError(f"cannot hard-link '{src}': not a regular file")
        ino, parent, name, r2 = self._walk(dst, user)
        if ino is not None:
            raise FsError(f"'{dst}' already exists")
        self._need(parent, user, "w", "creating the link")
        parent.entries[name] = f.ino
        f.nlink += 1
        return self._result(r1 + r2 + [("w", parent.blocks[0])], nlink=f.nlink)

    def symlink(self, target, path, user):
        ino, parent, name, reads = self._walk(path, user)
        if ino is not None:
            raise FsError(f"'{path}' already exists")
        self._need(parent, user, "w", "creating the link")
        s = self._new_inode("symlink", user[0], (user[1] or ["users"])[0], 0o777)
        s.target = target
        parent.entries[name] = s.ino
        return self._result(reads + [("w", parent.blocks[0])])

    def ls(self, path, user):
        d, _, _, reads = self._walk(path or "/", user)
        if d is None or d.kind != "dir":
            raise FsError(f"'{path}' is not a directory")
        self._need(d, user, "r", "listing")
        return self._result(reads, names=sorted(d.entries))

    def chmod(self, path, mode, user):
        f, _, _, reads = self._walk(path, user)
        if f is None:
            raise FsError(f"no such file: {path}")
        if user[0] not in ("root", f.owner):
            raise FsError("permission denied: only the owner may change the mode")
        f.mode = mode
        return self._result(reads + [("w", self._inode_block(f) if self.method == "indexed" else f.blocks[0] if f.blocks else self.root.blocks[0])])

    # ---------------------------------------------------------------- inspection
    def tree(self, ino=None, prefix=""):
        ino = ino or self.root
        out = []
        for name in sorted(ino.entries):
            c = self.inodes[ino.entries[name]]
            tag = {"dir": "/", "symlink": f" -> {c.target}", "file": ""}[c.kind]
            out.append({"path": f"{prefix}/{name}", "kind": c.kind, "size": c.size, "blocks": len(c.blocks), "nlink": c.nlink, "owner": c.owner, "mode": oct(c.mode)[2:], "tag": tag})
            if c.kind == "dir":
                out += self.tree(c, f"{prefix}/{name}")
        return out

    def fsck(self):
        """Consistency check: every used block must belong to exactly one inode (or be reserved); link counts must match."""
        problems, owner = [], {}
        for ino in self.inodes.values():
            for b in ino.blocks + ino.index_blocks:
                if b in owner:
                    problems.append(f"block {b} is claimed by inodes {owner[b]} and {ino.ino}")
                owner[b] = ino.ino
                if self.free[b]:
                    problems.append(f"block {b} (inode {ino.ino}) is marked free but in use")
        for b in range(self.reserved, self.nblocks):
            if not self.free[b] and b not in owner:
                problems.append(f"block {b} is marked used but belongs to no file (leaked)")
        refs = {}
        for ino in self.inodes.values():
            for child in ino.entries.values():
                refs[child] = refs.get(child, 0) + 1
        for ino in self.inodes.values():
            if ino is not self.root and refs.get(ino.ino, 0) != ino.nlink:
                problems.append(f"inode {ino.ino}: link count {ino.nlink} but {refs.get(ino.ino, 0)} directory entries")
        return problems

    def stats_summary(self):
        files = [i for i in self.inodes.values() if i.kind == "file"]
        total = self.stats["cache_hits"] + self.stats["cache_misses"]
        return {"method": self.method, "block_size": self.bs, "blocks": self.nblocks, "free_blocks": self.free_blocks,
                "largest_free_run": self.largest_free_run, "files": len(files), "reads": self.stats["reads"], "writes": self.stats["writes"],
                "disk_accesses": self.stats["reads"] + self.stats["writes"], "cache_blocks": self.cache_size,
                "cache_hit_ratio": round(self.stats["cache_hits"] / total, 4) if total else 0.0}
