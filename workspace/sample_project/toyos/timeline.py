"""Gantt-chart data (merged per-tick labels) and a plain-text renderer."""
from dataclasses import dataclass


@dataclass
class Segment:
    start: int
    end: int
    label: str  # a pid, "idle", or "CS" (context switch)

    def to_dict(self):
        return {"start": self.start, "end": self.end, "label": self.label}


class Timeline:
    def __init__(self):
        self.segments = []

    def add(self, t, label):
        """Record that during tick [t, t+1) the CPU was doing `label`."""
        if self.segments and self.segments[-1].label == label and self.segments[-1].end == t:
            self.segments[-1].end = t + 1
        else:
            self.segments.append(Segment(t, t + 1, label))


def render_gantt(segments):
    if not segments:
        return "(empty)"
    cells = []
    for s in segments:
        w = max(len(s.label) + 2, len(str(s.start)) + 1)
        cells.append(s.label.center(w))
    bar = "|" + "|".join(cells) + "|"
    axis = [" "] * (len(bar) + len(str(segments[-1].end)))
    pos = 0
    for s, c in zip(segments, cells):
        for i, ch in enumerate(str(s.start)):
            axis[pos + i] = ch
        pos += len(c) + 1
    for i, ch in enumerate(str(segments[-1].end)):
        axis[pos + i] = ch
    return bar + "\n" + "".join(axis).rstrip()
