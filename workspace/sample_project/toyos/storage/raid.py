"""RAID: capacity / fault-tolerance table plus a working block-level simulation of levels 0, 1 and 5
with real bytes, so you can fail a disk and watch data be reconstructed from parity."""

LEVELS = ("raid0", "raid1", "raid5")


def raid_info(level, disks, disk_blocks):
    """Usable capacity (in blocks), how many disk failures are survivable, and the minimum disks needed."""
    if level == "raid0":
        return {"capacity": disks * disk_blocks, "survives": 0, "min_disks": 2}
    if level == "raid1":
        return {"capacity": disk_blocks * (disks // 2), "survives": 1, "min_disks": 2}
    if level == "raid5":
        return {"capacity": (disks - 1) * disk_blocks, "survives": 1, "min_disks": 3}
    raise ValueError(f"level must be one of {LEVELS}")


def _xor(blocks):
    out = bytearray(len(blocks[0]))
    for b in blocks:
        for i, v in enumerate(b):
            out[i] ^= v
    return bytes(out)


class DiskFailure(Exception):
    pass


class Raid:
    """Logical blocks (bytes objects of `block_size`) striped over `disks` disks.
    raid0: striping.  raid1: mirrored pairs.  raid5: striping with rotating parity."""

    def __init__(self, level, disks, disk_blocks, block_size=4):
        if level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}")
        if disks < raid_info(level, disks, disk_blocks)["min_disks"] or (level == "raid1" and disks % 2):
            raise ValueError(f"{level} cannot be built from {disks} disks")
        self.level, self.n, self.rows, self.bs = level, disks, disk_blocks, block_size
        self.disk = [[bytes(block_size)] * disk_blocks for _ in range(disks)]
        self.failed = set()
        self.io = {"reads": 0, "writes": 0}
        self.capacity = raid_info(level, disks, disk_blocks)["capacity"]

    # -- addressing -----------------------------------------------------------
    def _locate(self, lba):
        if not 0 <= lba < self.capacity:
            raise IndexError("logical block out of range")
        if self.level == "raid0":
            return lba % self.n, lba // self.n, None
        if self.level == "raid1":
            pair = lba % (self.n // 2)
            return 2 * pair, lba // (self.n // 2), 2 * pair + 1
        row, k = divmod(lba, self.n - 1)
        parity = (self.n - 1 - row) % self.n                      # parity rotates one disk per stripe
        data = k if k < parity else k + 1
        return data, row, parity

    def _r(self, d, row):
        if d in self.failed:
            raise DiskFailure(f"disk {d} has failed")
        self.io["reads"] += 1
        return self.disk[d][row]

    def _w(self, d, row, data):
        if d in self.failed:
            return
        self.io["writes"] += 1
        self.disk[d][row] = data

    # -- API ----------------------------------------------------------------------
    def write(self, lba, data):
        data = data.ljust(self.bs, b"\0")[: self.bs]
        d, row, other = self._locate(lba)
        if self.level == "raid0":
            if d in self.failed:
                raise DiskFailure(f"disk {d} has failed (RAID 0 has no redundancy)")
            self._w(d, row, data)
        elif self.level == "raid1":
            self._w(d, row, data)
            self._w(other, row, data)
        else:  # raid5 small write: read old data + old parity, write new data + new parity (4 I/Os)
            if d not in self.failed and other not in self.failed:
                new_parity = _xor([self._r(d, row), self._r(other, row), data])
                self._w(d, row, data)
                self._w(other, row, new_parity)
            elif d in self.failed:                               # degraded: fold the new data into parity from the survivors
                survivors = [self._r(x, row) for x in range(self.n) if x not in (d, other)]
                self._w(other, row, _xor(survivors + [data]))
            else:                                                 # parity disk is gone: just write the data
                self._w(d, row, data)

    def read(self, lba):
        d, row, other = self._locate(lba)
        if d not in self.failed:
            return self._r(d, row)
        if self.level == "raid1":
            return self._r(other, row)
        if self.level == "raid5":
            return _xor([self._r(x, row) for x in range(self.n) if x != d])  # data = XOR of everything that survives
        raise DiskFailure(f"disk {d} has failed (RAID 0 has no redundancy)")

    def fail(self, disk):
        self.failed.add(disk)
        if len(self.failed) > raid_info(self.level, self.n, self.rows)["survives"]:
            self.lost = True

    def rebuild(self, disk):
        """Replace a failed disk and recompute its contents from the survivors."""
        if disk not in self.failed:
            return
        for row in range(self.rows):
            if self.level == "raid1":
                src = disk ^ 1
                data = self.disk[src][row]
            elif self.level == "raid5":
                data = _xor([self.disk[x][row] for x in range(self.n) if x != disk])
            else:
                raise DiskFailure("RAID 0 cannot be rebuilt")
            self.disk[disk][row] = data
        self.failed.discard(disk)
