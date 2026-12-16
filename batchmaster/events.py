"""Event log: a bounded buffer between the threads that produce events and one writer thread.

Producers (the engine, worker threads, request handlers) call emit(); it never does file I/O, it only
appends to an in-memory ring (for the dashboard) and puts the event on a bounded queue. The writer
thread takes events off the queue and appends them to events.jsonl. If the disk falls behind and the
queue is full, emit() drops the oldest pending event instead of blocking the caller (counted in `dropped`).
"""
import json
import queue
import threading
import time
from collections import deque


class EventLog:
    def __init__(self, path=None, keep=400, capacity=10000):
        self.path = path
        self.recent = deque(maxlen=keep)      # ring buffer read by the dashboard
        self._q = queue.Queue(maxsize=capacity)
        self._ring_lock = threading.Lock()
        self.dropped = 0
        self._seq = 0
        self._writer = None
        if path:
            self._writer = threading.Thread(target=self._write_loop, name="event-writer", daemon=True)
            self._writer.start()

    def emit(self, kind, job=None, **data):
        ev = {"t": round(time.time(), 3), "kind": kind}
        if job is not None:
            ev["job"] = job.id
            ev["name"] = job.name
        ev.update(data)
        with self._ring_lock:
            self._seq += 1
            ev["seq"] = self._seq
            self.recent.append(ev)
        if self._writer:
            while True:
                try:
                    self._q.put_nowait(ev)
                    break
                except queue.Full:                    # keep producers fast: drop the oldest pending event
                    try:
                        self._q.get_nowait()
                        self.dropped += 1
                    except queue.Empty:
                        pass
        return ev

    def since(self, seq=0, limit=200):
        with self._ring_lock:
            return [e for e in self.recent if e["seq"] > seq][-limit:]

    def _write_loop(self):
        while True:
            ev = self._q.get()
            if ev is None:
                return
            batch = [ev]
            while len(batch) < 500:                   # write whatever else is already waiting in one go
                try:
                    nxt = self._q.get_nowait()
                except queue.Empty:
                    break
                if nxt is None:
                    self._append(batch)
                    return
                batch.append(nxt)
            self._append(batch)

    def _append(self, batch):
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write("".join(json.dumps(e) + "\n" for e in batch))
        except OSError:
            self.dropped += len(batch)

    def close(self, timeout=2.0):
        if self._writer:
            try:
                self._q.put(None, timeout=timeout)
            except queue.Full:
                pass
            self._writer.join(timeout)
            self._writer = None
