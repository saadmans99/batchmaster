"""Structured event log. Metrics, the future UI and the report all read from this."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Event:
    t: int
    kind: str
    pid: str | None = None
    data: dict = field(default_factory=dict)

    def to_dict(self):
        return {"t": self.t, "kind": self.kind, "pid": self.pid, **self.data}


class EventLog:
    def __init__(self):
        self.events = []
        self._subs = []

    def subscribe(self, fn, kinds=None):
        """fn(event) is called for every emitted event (or only the given kinds)."""
        self._subs.append((fn, set(kinds) if kinds else None))

    def emit(self, t, kind, pid=None, **data):
        ev = Event(t, kind, pid, data)
        self.events.append(ev)
        for fn, kinds in self._subs:
            if kinds is None or kind in kinds:
                fn(ev)
        return ev

    def filter(self, kind=None, pid=None):
        return [e for e in self.events
                if (kind is None or e.kind == kind) and (pid is None or e.pid == pid)]
