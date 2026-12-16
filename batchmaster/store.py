"""Durable state: the job table, the run-time history and the configuration, in one JSON file.

Writes are atomic: the new state goes to a temporary file which is flushed to disk and then renamed
over the old one (os.replace). A crash at any moment leaves either the old or the new file, never a
half-written one. The engine takes a snapshot under its lock and the save happens outside it.
"""
import json
import os
import time

STATE = "state.json"


class Store:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.logs = os.path.join(self.root, "logs")
        os.makedirs(self.logs, exist_ok=True)
        self.path = os.path.join(self.root, STATE)
        self.saves = 0

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            bad = self.path + f".corrupt-{int(time.time())}"
            try:
                os.replace(self.path, bad)
            except OSError:
                pass
            raise RuntimeError(f"state file was unreadable ({e}); moved it to {bad}") from None

    def save(self, data):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(20):
            try:
                os.replace(tmp, self.path)
                self.saves += 1
                return
            except PermissionError:               # Windows: a reader (or a virus scanner) has it open
                time.sleep(0.05 * (attempt + 1))
        raise OSError(f"could not replace {self.path}")

    def log_path(self, job_id):
        return os.path.join(self.logs, f"job-{job_id}.log")

    def file(self, name):
        return os.path.join(self.root, name)
