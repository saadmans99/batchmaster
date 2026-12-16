"""Resource ledger: how much of each named resource exists, who holds what, who waits for what.

Three deadlock modes:
  none    grant a request whenever enough is free. Jobs that take resources in opposite orders can
          deadlock for real; nothing is done about it (detection can still be run on demand).
  avoid   Banker's algorithm: every job declares its maximum claim; a request is granted only if the
          state afterwards is safe (some order exists in which every job can still finish).
  detect  grant whenever enough is free, and let the engine run the detection algorithm periodically;
          a deadlocked victim is rolled back (its resources are taken away and it restarts).

The ledger has its own lock so it is safe on its own; the engine always takes its lock first and the
ledger's lock second (a fixed order, so the two locks can never deadlock each other).
"""
import threading

from .deadlock import algorithms as alg

MODES = ("none", "avoid", "detect")


def _add(a, b, sign=1):
    out = dict(a)
    for r, n in b.items():
        out[r] = out.get(r, 0) + sign * n
    return out


class ResourceLedger:
    def __init__(self, total, mode="avoid"):
        if mode not in MODES:
            raise ValueError(f"deadlock mode must be one of {', '.join(MODES)}")
        for r, n in total.items():
            if not isinstance(n, int) or n < 0:
                raise ValueError(f"total of '{r}' must be a whole number >= 0")
        self.mode = mode
        self.total = dict(total)
        self.available = dict(total)
        self.allocation = {}     # job id -> {resource: units held}
        self.claims = {}         # job id -> {resource: most it may hold at once}
        self.waiting = {}        # job id -> {resource: units it is blocked waiting for}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ admission
    def check_claim(self, claim):
        """Reject jobs that could never run: an unknown resource or more than exists."""
        for r, n in claim.items():
            if r not in self.total:
                raise ValueError(f"unknown resource '{r}' (have: {', '.join(sorted(self.total)) or 'none'})")
            if n > self.total[r]:
                raise ValueError(f"needs {n} {r} but only {self.total[r]} exist")

    def admit(self, job_id, claim):
        with self._lock:
            self.check_claim(claim)
            self.claims[job_id] = dict(claim)

    def forget(self, job_id):
        """Job left the system: give back everything it holds and drop its claim. Returns what was freed."""
        with self._lock:
            freed = self.release(job_id)
            self.claims.pop(job_id, None)
            self.waiting.pop(job_id, None)
            return freed

    # ------------------------------------------------------------------ requests
    def request(self, job_id, req):
        """Try to take `req` for a job. Returns {"result": "grant"|"wait"|"error", "reason": ...}."""
        req = {r: n for r, n in req.items() if n}
        with self._lock:
            for r, n in req.items():
                if r not in self.total:
                    return {"result": "error", "reason": f"unknown resource '{r}'"}
                if n > self.total[r]:
                    return {"result": "error", "reason": f"needs {n} {r} but only {self.total[r]} exist"}
            held = self.allocation.get(job_id, {})
            claim = self.claims.get(job_id, {})
            if any(held.get(r, 0) + n > claim.get(r, 0) for r, n in req.items()):
                return {"result": "error", "reason": "request exceeds the job's declared claim"}
            if self.mode == "avoid":
                holders = [j for j, a in self.allocation.items() if any(a.values())]
                maximum = {j: self.claims.get(j, {}) for j in holders + [job_id]}
                res = alg.check_request(self.available, maximum, self.allocation, job_id, req)
            else:
                res = ({"result": "grant", "reason": "free"} if alg.fits(req, self.available)
                       else {"result": "wait", "reason": "unavailable"})
            if res["result"] == "grant":
                self.available = _add(self.available, req, -1)
                self.allocation[job_id] = _add(held, req)
                self.waiting.pop(job_id, None)
            elif res["result"] == "wait":
                self.waiting[job_id] = req
            return res

    def cancel_wait(self, job_id):
        with self._lock:
            self.waiting.pop(job_id, None)

    def release(self, job_id, what=None):
        """Give back `what` (default: everything the job holds). Returns what was actually released."""
        with self._lock:
            held = self.allocation.get(job_id, {})
            what = dict(held) if what is None else {r: min(n, held.get(r, 0)) for r, n in what.items()}
            what = {r: n for r, n in what.items() if n}
            if what:
                self.allocation[job_id] = {r: n for r, n in _add(held, what, -1).items() if n}
                self.available = _add(self.available, what)
            if not self.allocation.get(job_id):
                self.allocation.pop(job_id, None)
            return what

    def restore(self, job_id, held, claim):
        """Re-enter a job's holdings after a restart (no checks: the holdings were granted before)."""
        with self._lock:
            self.claims[job_id] = dict(claim)
            if held:
                self.allocation[job_id] = _add(self.allocation.get(job_id, {}), held)
                self.available = _add(self.available, held, -1)

    # ------------------------------------------------------------------ deadlock
    def set_total(self, name, total):
        """Change how much of a resource exists (0 removes it). Refused if that is less than what is in use or
        than an unfinished job has declared it may need."""
        if not isinstance(total, int) or isinstance(total, bool) or total < 0:
            raise ValueError(f"amount of '{name}' must be a whole number >= 0")
        with self._lock:
            in_use = sum(a.get(name, 0) for a in self.allocation.values())
            if total < in_use:
                raise ValueError(f"{in_use} {name} are in use right now; cannot lower it to {total}")
            need = max((cl.get(name, 0) for cl in self.claims.values()), default=0)
            if total < need:
                who = [j for j, cl in self.claims.items() if cl.get(name, 0) == need][0]
                raise ValueError(f"job #{who} may need {need} {name}; cannot lower it to {total}")
            old = self.total.get(name, 0)
            if total == 0:
                self.total.pop(name, None)
                self.available.pop(name, None)
            else:
                self.total[name] = total
                self.available[name] = self.available.get(name, 0) + total - old

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError(f"deadlock mode must be one of {', '.join(MODES)}")
        with self._lock:
            self.mode = mode

    def detect(self):
        """Run the detection algorithm on the current state.
        Returns {"deadlocked": [job ids], "cycle": [job ids, first repeated] or None, "graph": wait-for graph}."""
        with self._lock:
            alloc = {j: dict(a) for j, a in self.allocation.items()}
            for j in self.waiting:
                alloc.setdefault(j, {})
            dead = alg.detect(self.available, alloc, self.waiting)
            graph = alg.wait_for_graph(alloc, self.waiting)
            sub = {j: {k for k in graph.get(j, ()) if k in dead} for j in dead}
            return {"deadlocked": dead, "cycle": alg.find_cycle(sub) if dead else None,
                    "graph": {j: sorted(v) for j, v in graph.items() if v}}

    def is_safe(self):
        with self._lock:
            maximum = {j: self.claims.get(j, {}) for j in self.allocation}
            return alg.safety(self.available, maximum, self.allocation)[0]

    def snapshot(self):
        with self._lock:
            return {"mode": self.mode, "total": dict(self.total), "available": dict(self.available),
                    "allocation": {str(j): dict(a) for j, a in self.allocation.items()},
                    "waiting": {str(j): dict(w) for j, w in self.waiting.items()}}
