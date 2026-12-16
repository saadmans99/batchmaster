"""Segmentation: a logical address is (segment, offset); the segment table holds (base, limit)."""


class SegmentFault(Exception):
    pass


class SegmentTable:
    def __init__(self):
        self.segs = {}

    def add(self, name, base, limit):
        self.segs[name] = (base, limit)

    def remove_all(self):
        self.segs.clear()

    def translate(self, seg, offset):
        if seg not in self.segs:
            raise SegmentFault(f"no segment '{seg}'")
        base, limit = self.segs[seg]
        if not 0 <= offset < limit:
            raise SegmentFault(f"offset {offset} is beyond the limit {limit} of segment '{seg}'")
        return base + offset
