"""The engine: job table, worker slots, scheduling, resources, and the threads that drive them.

Threads
  dispatcher   the only thread that makes scheduling decisions: promotes waiting jobs, ends quanta,
               preempts, fills free slots, runs deadlock detection. Sleeps on a condition variable
               until something changes or the next deadline (quantum end, back-off end) is due.
  worker       one per running job: starts the stage's process (outside the lock), waits for it to
               exit, then reports the result under the lock and, if the job can go straight on to its
               next stage, starts that too.
  monitor      samples memory of running processes (outside the lock) and enforces memory limits and
               timeouts.
  persister    saves a snapshot of the state to disk whenever something changed (outside the lock).
  callers      request handlers (submit, kill, pause, ...) from the HTTP server or tests.

Synchronisation: one re-entrant lock guards every job, the policy's ready queue, the slots and the
ledger. `cond` (a condition variable on that lock) wakes the dispatcher; `_kick` records that a change
happened so a notification sent while the dispatcher was busy is not lost. Slow work (starting a
process, sampling memory, writing files) is never done while holding the lock. Process suspend /
resume / kill are single quick system calls and are done under the lock so that a job's recorded
state and its process's real state always change together.
"""
import os
import tempfile
import threading
import time
from collections import deque

from . import runner
from .deps import resolve_batch
from .events import EventLog
from .metrics import job_row, summarize
from .model import (ACTIVE, BLOCKED, CANCELLED, DONE, FAILED, KILLED, PAUSED, RAM, READY, RUNNING, WAITING,
                    make_job, show_cmd, Job)
from .policies import BurstPredictor, make_policy, policy_help
from .resources import ResourceLedger
from .store import Store

USER_KILL = "killed by user"
INF = float("inf")


def fmt_res(d):
    return ", ".join(f"{n} {r}" for r, n in sorted(d.items())) or "nothing"


class Engine:
    def __init__(self, state_dir=None, slots=None, policy=None, deadlock=None, resources=None, persist=True,
                 detect_every=1.0, monitor_every=0.25, retry_backoff=1.0, restart_backoff=1.0, start=True):
        if state_dir is None:
            state_dir, persist = tempfile.mkdtemp(prefix="batchmaster-"), False
        self.store = Store(state_dir)
        self.persist = persist
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.events = EventLog(self.store.file("events.jsonl") if persist else None)
        self.detect_every, self.monitor_every = detect_every, monitor_every
        self.retry_backoff, self.restart_backoff = retry_backoff, restart_backoff

        saved = self.store.load() if persist else None
        cfg = (saved or {}).get("config", {})
        self.slots = int(slots if slots is not None else cfg.get("slots", min(4, os.cpu_count() or 2)))
        if self.slots < 1:
            raise ValueError("slots must be >= 1")
        self.policy = make_policy(policy if policy is not None else cfg.get("policy", "fcfs"))
        total = dict(resources if resources is not None else cfg.get("resources", {}))
        total.setdefault(RAM, runner.system_memory_mb() // 2)
        self.ledger = ResourceLedger(total, deadlock if deadlock is not None else cfg.get("deadlock", "avoid"))
        self.predictor = BurstPredictor(history=(saved or {}).get("history"))

        self.jobs = {}                  # id -> Job, in submission order
        self.next_id = 1
        self.running = {}               # slot index -> Job
        self.timeline = deque(maxlen=4000)   # finished run segments
        self.counters = {"deadlocks_detected": 0, "rollbacks": 0, "unsafe_delays": 0, "preemptions": 0,
                         "memory_kills": 0, "timeouts": 0, "orphans_killed": 0}
        self.deadlock = {"deadlocked": [], "cycle": None, "graph": {}}
        self.started_at = time.time()
        self.env = runner.default_env()
        self._procs = {}                # job id -> (Popen, psutil.Process) while its process exists
        self._token = {}                # job id -> launch number; exits from older launches are ignored
        self._kill_reason = {}          # job id -> why we killed its process ourselves
        self._pause_pending = set()     # paused while its process was still starting
        self._seg_start = {}            # job id -> when its current run segment began
        self._slice_end = {}            # job id -> when its quantum runs out
        self._run_base = {}             # job id -> running seconds at the start of this attempt
        self._next_detect = 0.0
        self._kick = False
        self._stopping = False
        self._stop_evt = threading.Event()
        self._dirty = threading.Event()
        self._threads = []
        if saved:
            self._recover(saved)
        if start:
            self.start()

    # ================================================================== life cycle
    def start(self):
        for name, fn in (("dispatcher", self._dispatch_loop), ("monitor", self._monitor_loop),
                         ("persister", self._persist_loop)):
            t = threading.Thread(target=fn, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        self.events.emit("start", msg=f"engine started: {self.slots} slots, policy {self.policy.describe()}, "
                                       f"deadlock mode {self.ledger.mode}")

    def stop(self, kill=True):
        """Stop the threads. kill=True kills running processes; the jobs stay 'running' in the saved
        state and are re-run on the next start."""
        with self.cond:
            self._stopping = True
            self._stop_evt.set()
            self._dirty.set()
            self.cond.notify_all()
            if kill:
                for jid, (proc, ps) in list(self._procs.items()):
                    self._token[jid] = self._token.get(jid, 0) + 1     # its exit is not a failure
                    runner.kill_tree(ps)
        for t in self._threads:
            t.join(5)
        self._threads = []
        self.save()
        self.events.emit("stop", msg="engine stopped")
        self.events.close()

    def save(self):
        if not self.persist:
            return
        with self.lock:
            data = self._snapshot()
        self.store.save(data)

    def _changed(self):
        self._kick = True
        self.cond.notify_all()
        self._dirty.set()

    # ================================================================== requests (any thread)
    def submit(self, spec):
        with self.cond:
            now = time.time()
            job = make_job(spec, self.next_id, now)
            self._validate(job)
            self.next_id += 1
            self._admit(job, now)
            self._changed()
            return job

    def submit_batch(self, specs):
        """Submit several jobs at once; `after` may name other jobs of the batch. All or nothing."""
        with self.cond:
            now = time.time()
            ordered = resolve_batch(specs, set(self.jobs))
            ids, jobs = {}, []
            for i, (spec, dep_names, dep_ids) in enumerate(ordered):
                spec = dict(spec)
                spec["after"] = dep_ids + [ids[n] for n in dep_names]
                job = make_job(spec, self.next_id + i, now)
                self._validate(job, batch_ids=set(ids.values()))
                if spec.get("name"):
                    ids[spec["name"]] = job.id
                jobs.append(job)
            self.next_id += len(jobs)
            for job in jobs:
                self._admit(job, now)
            self._changed()
            return jobs

    def _validate(self, job, batch_ids=()):
        self.ledger.check_claim(job.claim)
        for d in job.after:
            if d not in self.jobs and d not in batch_ids:
                raise ValueError(f"unknown job id {d} in 'after'")

    def _admit(self, job, now):
        job.predicted = self.predictor.predict(job.name)
        self.jobs[job.id] = job
        self.ledger.admit(job.id, job.claim)
        self.events.emit("submit", job, msg=f"{job.label()} submitted ({len(job.stages)} stage(s), priority "
                                            f"{job.priority}, claim {fmt_res(job.claim)})")
        self._settle(job, now)

    def kill(self, job_id):
        with self.cond:
            job = self._get(job_id)
            if job.finished:
                raise ValueError(f"job {job_id} already {job.state}")
            if job.id in self._procs or job.state == RUNNING:
                self._kill_reason[job.id] = USER_KILL        # the worker finishes it when the process exits
                if job.id in self._procs:
                    runner.kill_tree(self._procs[job.id][1])
            else:
                self._finish(job, KILLED, USER_KILL, time.time())
            self.events.emit("kill", job, msg=f"{job.label()} kill requested")
            self._changed()
            return job

    def pause(self, job_id):
        with self.cond:
            job, now = self._get(job_id), time.time()
            if job.state == RUNNING:
                if job.id not in self._procs:
                    self._pause_pending.add(job.id)
                else:
                    self._do_pause(job, now)
            elif job.state == READY:
                self.policy.remove(job)
                job.set_state(PAUSED, now, "paused by user")
            elif job.state == BLOCKED:
                self.ledger.cancel_wait(job.id)
                job.request = {}
                job.set_state(PAUSED, now, "paused by user")
            elif job.state == WAITING:
                job.set_state(PAUSED, now, "paused by user")
            else:
                raise ValueError(f"cannot pause a {job.state} job")
            self.events.emit("pause", job, msg=f"{job.label()} paused")
            self._changed()
            return job

    def _do_pause(self, job, now):
        runner.suspend(self._procs[job.id][1])
        self._leave_slot(job, now)
        job.suspended = True
        job.set_state(PAUSED, now, "paused by user")

    def resume(self, job_id):
        with self.cond:
            job = self._get(job_id)
            if job.state != PAUSED:
                raise ValueError(f"job {job_id} is {job.state}, not paused")
            self.events.emit("resume", job, msg=f"{job.label()} resumed by user")
            self._settle(job, time.time())
            self._changed()
            return job

    def set_policy(self, spec):
        new = make_policy(spec)
        with self.cond:
            now = time.time()
            old = self.policy
            queued = sorted(old.ready(now), key=lambda j: (j.state_since, j.id))
            for j in queued:
                old.remove(j)
            self.policy = new
            for j in queued:
                new.add(j, now, "new")
            for j in self.running.values():
                q = new.time_slice(j)
                self._slice_end[j.id] = now + q if q else INF
            self.events.emit("policy", msg=f"policy changed: {old.describe()} -> {new.describe()}")
            self._changed()
            return new.describe()

    def set_deadlock_mode(self, mode):
        with self.cond:
            self.ledger.set_mode(mode)
            self._wake_blocked(time.time())               # let waiters try again under the new rules
            self.events.emit("mode", msg=f"deadlock handling: {mode}")
            self._changed()
            return mode

    def set_slots(self, n):
        """Change how many jobs may run at once. Lowering it never interrupts a running job: extra slots close
        when their job leaves them."""
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 64:
            raise ValueError("slots must be a whole number from 1 to 64")
        with self.cond:
            old, self.slots = self.slots, n
            self.events.emit("slots", msg=f"worker slots: {old} -> {n}")
            self._changed()
            return n

    def set_resources(self, totals):
        """totals {name: amount}; 0 removes a resource. All changes are checked before any is applied."""
        if not isinstance(totals, dict) or not totals:
            raise ValueError("give resources as {name: amount}")
        with self.cond:
            for name in totals:
                if not isinstance(name, str) or not name.strip() or not name.replace("_", "").replace("-", "").isalnum():
                    raise ValueError(f"bad resource name '{name}' (letters, digits, - and _ only)")
            trial = ResourceLedger(dict(self.ledger.total), self.ledger.mode)
            trial.allocation = {j: dict(a) for j, a in self.ledger.allocation.items()}
            trial.available = dict(self.ledger.available)
            trial.claims = {j: dict(c) for j, c in self.ledger.claims.items()}
            for name, n in totals.items():
                trial.set_total(name.strip(), n)                   # raises without touching the real ledger
            for name, n in totals.items():
                self.ledger.set_total(name.strip(), n)
            self.events.emit("resources", msg="resources: " + fmt_res(self.ledger.total))
            self._wake_blocked(time.time())
            self._changed()
            return dict(self.ledger.total)

    def ensure(self, slots=None, resources=None):
        """Make sure at least `slots` slots and the given resources exist (used by demos). Returns what changed."""
        changed = []
        if slots and self.slots < slots:
            self.set_slots(slots)
            changed.append(f"slots raised to {slots}")
        missing = {r: n for r, n in (resources or {}).items() if self.ledger.total.get(r, 0) < n}
        if missing:
            self.set_resources(missing)
            changed.append("added " + fmt_res(missing))
        return changed

    def clear_finished(self):
        """Forget finished jobs and reset the measures and counters (a clean start for a new comparison)."""
        with self.cond:
            gone = [j for j in self.jobs.values() if j.finished]
            for j in gone:
                del self.jobs[j.id]
                self._token.pop(j.id, None)
            self.timeline.clear()
            for k in self.counters:
                self.counters[k] = 0
            self.deadlock = self.ledger.detect()
            self.events.emit("clear", msg=f"cleared {len(gone)} finished job(s); measures reset")
            self._changed()
            return len(gone)

    def check_deadlock(self, recover=False):
        with self.cond:
            res = self._detect(time.time(), recover=recover)
            self._changed()
            return res

    def wait_idle(self, timeout=60.0):
        """Block until no job is active (tests and benchmarks). Returns False on timeout."""
        end = time.time() + timeout
        with self.cond:
            while any(j.state in ACTIVE for j in self.jobs.values()):
                left = end - time.time()
                if left <= 0:
                    return False
                self.cond.wait(min(left, 0.2))
            return True

    def _get(self, job_id):
        job = self.jobs.get(int(job_id))
        if job is None:
            raise KeyError(f"no job {job_id}")
        return job

    # ================================================================== state transitions (lock held)
    def _settle(self, job, now):
        """Put a not-yet-started (or resumed) job where it belongs: cancelled, waiting or ready."""
        deps = [self.jobs[d] for d in job.after if d in self.jobs]
        bad = [d for d in deps if d.state in (FAILED, KILLED, CANCELLED)]
        if bad:
            self._finish(job, CANCELLED, f"dependency {bad[0].label()} {bad[0].state}", now)
            return
        pending = [d for d in deps if d.state != DONE]
        if pending:
            job.set_state(WAITING, now, "waiting for " + ", ".join(f"#{d.id}" for d in pending))
        elif job.not_before is not None and now < job.not_before:
            if job.state != WAITING:
                job.set_state(WAITING, now, job.reason)
        else:
            job.not_before = None
            job.set_state(READY, now, "preempted, waiting for a slot" if job.suspended else "waiting for a slot")
            self.policy.add(job, now, "new" if job.dispatches == 0 else "wakeup")

    def _take_slot(self, job, now, prefer=None):
        free = [s for s in range(self.slots) if s not in self.running]
        slot = prefer if prefer in free else free[0]
        self.running[slot] = job
        job.slot = slot
        job.dispatches += 1
        if job.first_run_at is None:
            job.first_run_at = now
        job.set_state(RUNNING, now, f"stage {job.stage + 1}/{len(job.stages)}")
        self._seg_start[job.id] = now
        q = self.policy.time_slice(job)
        self._slice_end[job.id] = now + q if q else INF

    def _leave_slot(self, job, now):
        if job.slot is None:
            return
        start = self._seg_start.pop(job.id, now)
        self.timeline.append({"job": job.id, "name": job.name, "slot": job.slot, "start": start, "end": now})
        self.running.pop(job.slot, None)
        job.slot = None
        self._slice_end.pop(job.id, None)

    def _start(self, job, now, prefer=None):
        """Give `job` a slot. Returns (job, token) if a process must be launched, else None."""
        if job.suspended:                                      # preempted mid-stage: just continue it
            self._take_slot(job, now, prefer)
            job.suspended = False
            entry = self._procs.get(job.id)
            if entry:
                runner.resume(entry[1])
            self.events.emit("resume", job, slot=job.slot, msg=f"{job.label()} continues on slot {job.slot}")
            return None
        if not job.granted:
            req = job.current.acquire
            if req:
                res = self.ledger.request(job.id, req)
                if res["result"] == "error":
                    self._finish(job, FAILED, res["reason"], now)
                    return None
                if res["result"] == "wait":
                    why = f"needs {fmt_res(req)} ({'unsafe: Banker' if res['reason'] == 'unsafe' else 'in use'})"
                    if res["reason"] == "unsafe":
                        self.counters["unsafe_delays"] += 1
                    if job.state != BLOCKED or job.reason != why:
                        self.events.emit("block", job, msg=f"{job.label()} blocked: {why}", reason=res["reason"])
                    job.request = dict(req)
                    job.set_state(BLOCKED, now, why)
                    return None
                job.held = dict(self.ledger.allocation.get(job.id, {}))
                job.request = {}
                self.events.emit("acquire", job, msg=f"{job.label()} acquired {fmt_res(req)}")
            job.granted = True
        self._take_slot(job, now, prefer)
        token = self._token[job.id] = self._token.get(job.id, 0) + 1
        self._run_base[job.id] = job.time_in(RUNNING, now)
        self.events.emit("dispatch", job, slot=job.slot,
                         msg=f"{job.label()} stage {job.stage + 1}/{len(job.stages)} started on slot {job.slot}")
        return job, token

    def _preempt(self, job, now, reason):
        entry = self._procs.get(job.id)
        if not entry or not runner.suspend(entry[1]):
            return False                                       # still starting, or already exiting
        self._leave_slot(job, now)
        job.suspended = True
        job.preemptions += 1
        self.counters["preemptions"] += 1
        job.set_state(READY, now, "preempted, waiting for a slot")
        self.policy.add(job, now, reason)
        self.events.emit("preempt", job, reason=reason,
                         msg=f"{job.label()} preempted ({'quantum used up' if reason == 'quantum' else 'a better job is ready'})")
        return True

    def _failed_attempt(self, job, why, now):
        job.attempts += 1
        if job.attempts <= job.retries:
            backoff = self.retry_backoff * 2 ** (job.attempts - 1)
            job.not_before = now + backoff
            job.set_state(WAITING, now, f"{why}; retry {job.attempts}/{job.retries} in {backoff:g}s")
            self.events.emit("retry", job, msg=f"{job.label()} {why}, retrying in {backoff:g}s")
        else:
            self._finish(job, FAILED, why, now)

    def _finish(self, job, state, reason, now):
        if job.state == READY:
            self.policy.remove(job)
        self._leave_slot(job, now)
        freed = self.ledger.forget(job.id)
        job.held, job.request = {}, {}
        job.suspended = False
        self._pause_pending.discard(job.id)
        job.set_state(state, now, reason)
        job.finished_at = now
        if state == DONE:
            tau = self.predictor.observe(job.name, job.time_in(RUNNING, now))
            for j in self.jobs.values():                           # queued jobs of the same kind learn it
                if j.name == job.name and j.first_run_at is None and not j.finished:
                    j.predicted = tau
        self.events.emit(state, job, msg=f"{job.label()} {state}" + (f": {reason}" if reason else ""))
        if freed:
            self._wake_blocked(now)
        for j in self.jobs.values():                               # dependents may start or be cancelled
            if job.id in j.after and j.state == WAITING:
                self._settle(j, now)
        self._changed()

    def _wake_blocked(self, now):
        for j in sorted((j for j in self.jobs.values() if j.state == BLOCKED), key=lambda j: (j.state_since, j.id)):
            self.ledger.cancel_wait(j.id)
            j.set_state(READY, now, "resources freed, trying again")
            self.policy.add(j, now, "wakeup")

    def _stage_ended(self, job, rc, err):
        """A stage's process is gone. Returns a new launch token if the job goes straight on to its
        next stage on the same slot (the calling worker launches it), else None."""
        now = time.time()
        old_slot = job.slot
        self._leave_slot(job, now)
        if job.state == READY:
            self.policy.remove(job)
        job.suspended, job.pid, job.pid_created = False, None, None
        if rc is not None:
            job.exit_code = rc
        kill = self._kill_reason.pop(job.id, None)
        if kill == USER_KILL:
            self._finish(job, KILLED, USER_KILL, now)
        elif kill and kill.startswith("memory"):
            self._finish(job, FAILED, kill, now)
        elif kill:
            self._failed_attempt(job, kill, now)
        elif err:
            self._finish(job, FAILED, err, now)
        elif rc != 0:
            self._failed_attempt(job, f"exit code {rc}", now)
        elif job.stage + 1 >= len(job.stages):
            self._finish(job, DONE, "", now)
        else:
            rel = job.current.release
            job.stage += 1
            job.granted = False
            if rel:
                freed = self.ledger.release(job.id, rel)
                job.held = dict(self.ledger.allocation.get(job.id, {}))
                if freed:
                    self.events.emit("release", job, msg=f"{job.label()} released {fmt_res(freed)}")
                    self._wake_blocked(now)
            if job.state == PAUSED:
                job.reason = f"paused by user (before stage {job.stage + 1})"
            elif old_slot is not None and len(self.running) < self.slots:
                launch = self._start(job, now, prefer=old_slot)
                return launch[1] if launch else None
            else:
                self._settle(job, now)
        return None

    # ================================================================== dispatcher thread
    def _dispatch_loop(self):
        while True:
            with self.cond:
                if not self._kick and not self._stopping:
                    self.cond.wait(self._sleep_time(time.time()))
                if self._stopping:
                    return
                self._kick = False
                launches = self._schedule(time.time())
            for job, token in launches:
                threading.Thread(target=self._worker, args=(job, token), name=f"job-{job.id}", daemon=True).start()

    def _sleep_time(self, now):
        due = [t for t in self._slice_end.values() if t < INF]
        due += [j.not_before for j in self.jobs.values() if j.state == WAITING and j.not_before]
        nxt = min(due, default=now + 0.5)
        return min(max(nxt - now, 0.005), 0.5)

    def _schedule(self, now):
        for j in [j for j in self.jobs.values() if j.state == WAITING]:
            self._settle(j, now)
        if now >= self._next_detect:
            self._next_detect = now + self.detect_every
            if any(j.state == BLOCKED for j in self.jobs.values()) or self.deadlock["deadlocked"]:
                self._detect(now, recover=self.ledger.mode == "detect")
            elif self.deadlock["graph"]:                       # nobody waits any more: clear the old picture
                self.deadlock = {"deadlocked": [], "cycle": None, "graph": {}}
        self._expire_quanta(now)
        launches = []
        while True:
            launches += self._fill_slots(now)
            if not self._preempt_one(now):
                break
        return launches

    def _expire_quanta(self, now):
        for job in list(self.running.values()):
            if self._slice_end.get(job.id, INF) > now or job.id not in self._procs:
                continue
            if not self.policy.ready(now):                     # nobody else wants the slot: keep going
                self.policy.add(job, now, "quantum")           # (MLFQ still demotes it)
                self.policy.pick(now)
                q = self.policy.time_slice(job)
                self._slice_end[job.id] = now + q if q else INF
            else:
                self._preempt(job, now, "quantum")

    def _fill_slots(self, now):
        launches = []
        while len(self.running) < self.slots:
            job = self.policy.pick(now)
            if job is None:
                break
            launch = self._start(job, now)
            if launch:
                launches.append(launch)
        return launches

    def _preempt_one(self, now):
        """With every slot busy, preempt the worst running job if a better one is ready."""
        if not self.policy.preemptive or len(self.running) < self.slots:
            return False
        cands = [j for j in self.running.values() if j.id in self._procs]
        if not cands:
            return False
        self.policy.ready(now)                                  # brings time-dependent keys up to date
        worst = max(cands, key=lambda j: (self.policy.badness(j), -j.id))
        return self.policy.should_preempt(worst, now) and self._preempt(worst, now, "preempt")

    def _detect(self, now, recover):
        res = self.ledger.detect()
        before = set(self.deadlock["deadlocked"])
        self.deadlock = res
        dead = res["deadlocked"]
        if dead and set(dead) != before:
            self.counters["deadlocks_detected"] += 1
            cyc = " -> ".join(f"#{j}" for j in (res["cycle"] or dead))
            self.events.emit("deadlock", jobs=dead, cycle=res["cycle"], msg=f"DEADLOCK detected: {cyc}")
        if dead and recover:
            victims = [self.jobs[j] for j in dead]
            victim = min(victims, key=lambda j: (j.rollbacks, sum(n for r, n in j.held.items() if r != RAM),
                                                 j.time_in(RUNNING, now), -j.id))
            self._rollback(victim, now)
            self.deadlock = self.ledger.detect()
        return res

    def _rollback(self, job, now):
        """Recover from deadlock: take every resource away from the victim and restart it from stage 1."""
        self.ledger.cancel_wait(job.id)
        freed = self.ledger.release(job.id)
        job.held, job.request = {}, {}
        job.stage, job.granted = 0, False
        job.rollbacks += 1
        self.counters["rollbacks"] += 1
        job.not_before = now + self.restart_backoff
        job.set_state(WAITING, now, f"deadlock victim: rolled back, restarting (rollback {job.rollbacks})")
        self.events.emit("rollback", job, msg=f"{job.label()} chosen as victim: released {fmt_res(freed)}, "
                                              f"will restart from stage 1")
        self._wake_blocked(now)

    # ================================================================== worker threads
    def _worker(self, job, token):
        while token is not None:
            with self.lock:
                if self._token.get(job.id) != token:
                    return
                stage, n, total = job.current, job.stage + 1, len(job.stages)
                attempt = job.attempts + 1
            path = self.store.log_path(job.id)
            try:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(f"\n=== stage {n}/{total}, attempt {attempt}: {show_cmd(stage.cmd)}  "
                            f"[{time.strftime('%H:%M:%S')}]\n")
                proc, ps = runner.launch(stage.cmd, job.cwd, path, self.env)
            except OSError as e:
                with self.cond:
                    if self._token.get(job.id) != token:
                        return
                    token = self._stage_ended(job, None, f"cannot start: {e}")
                    self._changed()
                continue
            with self.cond:
                stale = self._token.get(job.id) != token
                if not stale:
                    self._procs[job.id] = (proc, ps)
                    job.pid, job.pid_created = proc.pid, runner.created_at(ps)
                    if job.id in self._kill_reason:
                        runner.kill_tree(ps)
                    elif job.id in self._pause_pending:
                        self._pause_pending.discard(job.id)
                        self._do_pause(job, time.time())
                    self._changed()
            if stale:                                          # killed or rolled back while starting
                runner.kill_tree(ps)
                proc.wait()
                return
            rc = proc.wait()
            with self.cond:
                if self._token.get(job.id) != token:
                    return
                self._procs.pop(job.id, None)
                if rc == 0:
                    self.events.emit("stage", job, msg=f"{job.label()} stage {n}/{total} finished")
                token = self._stage_ended(job, rc, None)
                self._changed()

    # ================================================================== monitor thread
    def _monitor_loop(self):
        while not self._stop_evt.wait(self.monitor_every):
            with self.lock:
                watch = [(j, self._token.get(j.id), e[1]) for j in self.jobs.values()
                         for e in [self._procs.get(j.id)] if e]
            samples = [(j, tok, runner.memory_mb(ps), ps) for j, tok, ps in watch]   # slow part, unlocked
            with self.cond:
                now = time.time()
                for job, tok, mb, ps in samples:
                    if self._token.get(job.id) != tok or job.id not in self._procs or job.id in self._kill_reason:
                        continue
                    if mb is not None:
                        job.peak_mem_mb = max(job.peak_mem_mb, mb)
                    if job.mem_mb and mb is not None and mb > job.mem_mb:
                        self._kill_reason[job.id] = f"memory limit exceeded ({mb:.0f} MB > {job.mem_mb} MB)"
                        self.counters["memory_kills"] += 1
                        runner.kill_tree(ps)
                        self.events.emit("memory", job, msg=f"{job.label()} killed: {self._kill_reason[job.id]}")
                    elif job.timeout and job.state == RUNNING and \
                            job.time_in(RUNNING, now) - self._run_base.get(job.id, 0) > job.timeout:
                        self._kill_reason[job.id] = f"timed out after {job.timeout:g}s"
                        self.counters["timeouts"] += 1
                        runner.kill_tree(ps)
                        self.events.emit("timeout", job, msg=f"{job.label()} killed: timed out after {job.timeout:g}s")

    # ================================================================== persistence
    def _persist_loop(self):
        while not self._stopping:
            self._dirty.wait()
            if self._stopping:
                return
            self._stop_evt.wait(0.2)                           # gather a burst of changes into one save
            self._dirty.clear()
            try:
                self.save()
            except OSError as e:
                self.events.emit("error", msg=f"could not save state: {e}")

    def _snapshot(self):
        return {"version": 1, "saved_at": time.time(), "next_id": self.next_id,
                "config": self.config(), "history": self.predictor.to_dict(),
                "counters": dict(self.counters),
                "jobs": [j.to_dict() for j in self.jobs.values()],
                "timeline": list(self.timeline)[-1000:]}

    def _recover(self, saved):
        """Rebuild the job table after a restart (or a crash). Jobs that were running are started again
        from the beginning of their current stage; anything they still held is held again."""
        now = time.time()
        self.next_id = saved.get("next_id", 1)
        self.counters.update(saved.get("counters", {}))
        self.timeline.extend(saved.get("timeline", []))
        requeue = []
        for d in saved.get("jobs", []):
            job = Job.from_dict(d)
            self.jobs[job.id] = job
            if job.finished:
                continue
            orphan = runner.find(job.pid, job.pid_created)
            if orphan:                                         # still running from before the crash
                runner.kill_tree(orphan)
                self.counters["orphans_killed"] += 1
                self.events.emit("orphan", job, msg=f"{job.label()}: killed leftover process {job.pid}")
            was = job.state
            job.pid = job.pid_created = job.slot = None
            job.suspended = False
            job.state_since = now
            self.ledger.restore(job.id, job.held, job.claim)
            if was == BLOCKED:
                job.request = {}
            if was in (RUNNING, READY, BLOCKED):
                requeue.append(job)
            self.events.emit("recover", job, msg=f"{job.label()} recovered ({was})")
        for job in sorted(requeue, key=lambda j: j.id):
            job.set_state(READY, now, "recovered after restart")
            self.policy.add(job, now, "new")

    # ================================================================== views
    def config(self):
        return {"slots": self.slots, "policy": self.policy.describe(), "deadlock": self.ledger.mode,
                "resources": dict(self.ledger.total)}

    def job_view(self, job, now, order=None):
        cur = job.current
        exp = job.expected()
        run = job.time_in(RUNNING, now)
        v = job_row(job, now)
        v.update({
            "reason": job.reason, "stage": job.stage + 1, "stages": len(job.stages),
            "cmd": show_cmd(cur.cmd) if cur else "", "held": dict(job.held), "request": dict(job.request),
            "claim": dict(job.claim), "mem_mb": job.mem_mb, "expected": exp, "estimate": job.estimate,
            "progress": min(run / exp, 1.0) if exp else None, "after": list(job.after), "slot": job.slot,
            "level": job.ext.get("mlfq_level"), "suspended": job.suspended, "retries": job.retries,
            "timeout": job.timeout, "queue_pos": order.get(job.id) if order else None, "pid": job.pid,
        })
        return v

    def view(self, events_since=0, finished_limit=300):
        with self.lock:
            now = time.time()
            ready = self.policy.ready(now)
            order = {j.id: i + 1 for i, j in enumerate(ready)}
            jobs = list(self.jobs.values())
            active = [j for j in jobs if not j.finished]
            done = [j for j in jobs if j.finished][-finished_limit:]
            live = [{"job": j.id, "name": j.name, "slot": s, "start": self._seg_start.get(j.id, now), "end": None}
                    for s, j in self.running.items()]
            horizon = now - 900
            return {
                "now": now, "started_at": self.started_at, "config": self.config(),
                "policy": self.policy.describe(), "policies": policy_help(), "mode": self.ledger.mode,
                "slots": [{"slot": s, "job": self.running[s].id if s in self.running else None, "closing": s >= self.slots}
                          for s in sorted(set(range(self.slots)) | set(self.running))],
                "ready_order": [j.id for j in ready],
                "jobs": [self.job_view(j, now, order) for j in active + done],
                "resources": self.ledger.snapshot(), "deadlock": dict(self.deadlock),
                "counters": dict(self.counters), "metrics": summarize(jobs, self.slots, now) if jobs else None,
                "timeline": [s for s in self.timeline if s["end"] >= horizon] + live,
                "events": self.events.since(events_since),
            }

    def job_detail(self, job_id):
        with self.lock:
            job = self._get(job_id)
            v = self.job_view(job, time.time())
            v["stages_detail"] = [s.to_dict() for s in job.stages]
            v["log"] = self.store.log_path(job.id)
            return v
