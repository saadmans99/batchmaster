"""I/O devices: each serves one request at a time, FIFO. """
from collections import deque


class Device:
    def __init__(self, name):
        self.name = name
        self.queue = deque()      # (proc, duration)
        self.current = None       # (proc, finish_time)


class DeviceManager:
    def __init__(self, kernel):
        self.k = kernel
        self.devices = {}

    def _get(self, name):
        return self.devices.setdefault(name, Device(name))

    def request(self, proc, name, duration):
        dev = self._get(name)
        dev.queue.append((proc, duration))
        self.k.log.emit(self.k.now, "io_request", proc.pid, device=name, duration=duration)
        self._start_next(dev)

    def _start_next(self, dev):
        if dev.current is None and dev.queue:
            proc, duration = dev.queue.popleft()
            dev.current = (proc, self.k.now + duration)
            proc.io_time += duration
            self.k.log.emit(self.k.now, "io_start", proc.pid, device=dev.name, until=self.k.now + duration)

    def busy(self):
        """True while any device is serving or has queued requests (those processes will wake up)."""
        return any(d.current or d.queue for d in self.devices.values())

    def tick(self, now):
        """Complete due requests, start queued ones; returns the processes to wake."""
        woken = []
        for name in sorted(self.devices):
            dev = self.devices[name]
            if dev.current and dev.current[1] <= now:
                proc = dev.current[0]
                dev.current = None
                self.k.log.emit(now, "io_done", proc.pid, device=name)
                woken.append(proc)
            self._start_next(dev)
        return woken
