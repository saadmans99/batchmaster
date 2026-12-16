"""Jobs, their stages and their life cycle.

A job is a list of stages. Each stage is one real command; before it starts the job may acquire named
resources (and may release some after it ends). Everything still held is released when the job ends.

    waiting --(dependencies done / back-off over)--> ready --(dispatched)--> running --> done | failed
                                                        ^                      |
                                     (quantum / preempt)|----------------------|
                                                        |                      v
                                                        +----(resources freed)-- blocked

A blocked job holds no worker slot (it has no live process: blocking only happens between stages),
but it keeps every resource it already holds, which is what makes deadlock possible.
"""
import subprocess
from dataclasses import dataclass, field, fields

WAITING = "waiting"      # dependencies not finished yet, or a retry / restart back-off
READY = "ready"          # in the scheduling policy's queue
RUNNING = "running"      # owns a worker slot and its process is executing
BLOCKED = "blocked"      # waiting for resources that cannot be granted yet
PAUSED = "paused"        # stopped by the user
DONE = "done"
FAILED = "failed"
KILLED = "killed"
CANCELLED = "cancelled"  # never ran to completion because a dependency did not succeed

ACTIVE = (WAITING, READY, RUNNING, BLOCKED, PAUSED)
FINISHED = (DONE, FAILED, KILLED, CANCELLED)

RAM = "ram_mb"           # the memory pool; a job's mem_mb is reserved from it for the whole run


def _vec(d, what):
    if not d:
        return {}
    if not isinstance(d, dict):
        raise ValueError(f"{what} must be an object like {{\"gpu\": 1}}")
    out = {}
    for r, n in d.items():
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise ValueError(f"{what}: amount of '{r}' must be a whole number >= 0")
        if n:
            out[str(r)] = n
    return out


def show_cmd(cmd):
    return cmd if isinstance(cmd, str) else subprocess.list2cmdline(cmd)


@dataclass
class Stage:
    cmd: object                                  # str or argv list
    acquire: dict = field(default_factory=dict)  # taken before the command starts
    release: dict = field(default_factory=dict)  # given back after the command ends

    def to_dict(self):
        return {"cmd": self.cmd, "acquire": dict(self.acquire), "release": dict(self.release)}


@dataclass
class Job:
    id: int
    name: str
    stages: list
    priority: int = 5                 # lower number = more urgent (like nice values)
    estimate: float = None            # expected run time in seconds; None = predicted from history
    mem_mb: int = 0                   # memory reservation and hard limit (0 = none)
    timeout: float = None             # seconds of running time before the job is killed
    retries: int = 0                  # extra attempts after a failure
    after: list = field(default_factory=list)   # ids of jobs that must finish successfully first
    claim: dict = field(default_factory=dict)   # most it may hold at once (declared for Banker's)
    cwd: str = None

    state: str = WAITING
    reason: str = ""
    stage: int = 0                    # index of the current stage
    granted: bool = False             # current stage's resources have been acquired
    held: dict = field(default_factory=dict)
    request: dict = field(default_factory=dict)  # what a blocked job is waiting for
    attempts: int = 0                 # failed attempts so far
    rollbacks: int = 0                # times restarted as a deadlock victim
    preemptions: int = 0
    dispatches: int = 0
    suspended: bool = False           # its process exists but is stopped (preempted or paused)
    pid: int = None
    pid_created: float = None         # process creation time, to recognise the same process after a restart
    exit_code: int = None
    peak_mem_mb: float = 0.0
    predicted: float = None           # estimate from history, filled in by the engine
    not_before: float = None          # earliest time a waiting job may become ready (back-off)
    slot: int = None

    submitted_at: float = 0.0
    first_run_at: float = None
    finished_at: float = None
    state_since: float = 0.0
    times: dict = field(default_factory=dict)   # seconds spent in each state (finished intervals)
    ext: dict = field(default_factory=dict)     # scratch space for scheduling policies

    # ------------------------------------------------------------------ time accounting
    def set_state(self, state, now, reason=""):
        if self.state != state:
            self.times[self.state] = self.times.get(self.state, 0.0) + max(0.0, now - self.state_since)
            self.state, self.state_since = state, now
        self.reason = reason

    def time_in(self, state, now):
        t = self.times.get(state, 0.0)
        if self.state == state:
            t += max(0.0, now - self.state_since)
        return t

    def expected(self):
        """Expected total run time: the user's estimate, else the prediction, else None."""
        return self.estimate if self.estimate is not None else self.predicted

    @property
    def finished(self):
        return self.state in FINISHED

    @property
    def current(self):
        return self.stages[self.stage] if self.stage < len(self.stages) else None

    # ------------------------------------------------------------------ (de)serialisation
    def to_dict(self):
        d = {f.name: getattr(self, f.name) for f in fields(self)}
        d["stages"] = [s.to_dict() for s in self.stages]
        for k in ("held", "request", "claim", "times", "ext"):
            d[k] = dict(d[k])
        d["after"] = list(self.after)
        return d

    @classmethod
    def from_dict(cls, d):
        d = dict(d)
        d["stages"] = [Stage(**s) for s in d["stages"]]
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})

    def label(self):
        return f"#{self.id} {self.name}"


def peak_claim(stages):
    """Most of each resource held at the same time while walking through the stages."""
    held, peak = {}, {}
    for s in stages:
        for r, n in s.acquire.items():
            held[r] = held.get(r, 0) + n
            peak[r] = max(peak.get(r, 0), held[r])
        for r, n in s.release.items():
            held[r] = held.get(r, 0) - n
    return peak


def make_job(spec, job_id, now):
    """Build a Job from a submitted spec (a dict from the CLI, API or a batch file). Raises ValueError.

    spec keys: name, cmd | stages[{cmd, acquire, release}], needs (held for the whole job), priority,
               estimate, mem_mb (or mem), timeout, retries, after (job ids), claim, cwd
    """
    if not isinstance(spec, dict):
        raise ValueError("a job must be an object")
    unknown = set(spec) - {"name", "cmd", "stages", "needs", "priority", "estimate", "mem_mb", "mem",
                           "timeout", "retries", "after", "claim", "cwd"}
    if unknown:
        raise ValueError(f"unknown job field(s): {', '.join(sorted(unknown))}")
    if ("cmd" in spec) == ("stages" in spec):
        raise ValueError("give exactly one of 'cmd' or 'stages'")
    raw = [{"cmd": spec["cmd"]}] if "cmd" in spec else spec["stages"]
    if not isinstance(raw, list) or not raw:
        raise ValueError("'stages' must be a non-empty list")
    stages = []
    for i, s in enumerate(raw, 1):
        if not isinstance(s, dict) or "cmd" not in s:
            raise ValueError(f"stage {i} needs a 'cmd'")
        cmd = s["cmd"]
        if not cmd or not (isinstance(cmd, str) or (isinstance(cmd, list) and all(isinstance(a, str) for a in cmd))):
            raise ValueError(f"stage {i}: 'cmd' must be a string or a list of strings")
        extra = set(s) - {"cmd", "acquire", "release"}
        if extra:
            raise ValueError(f"stage {i}: unknown field(s): {', '.join(sorted(extra))}")
        stages.append(Stage(cmd, _vec(s.get("acquire"), f"stage {i} acquire"), _vec(s.get("release"), f"stage {i} release")))

    mem = spec.get("mem_mb", spec.get("mem", 0)) or 0
    if not isinstance(mem, int) or mem < 0:
        raise ValueError("mem_mb must be a whole number of megabytes >= 0")
    needs = _vec(spec.get("needs"), "needs")
    if RAM in needs or any(RAM in s.acquire or RAM in s.release for s in stages):
        raise ValueError(f"reserve memory with mem_mb, not with '{RAM}'")
    if mem:
        needs[RAM] = mem
    for r, n in needs.items():                      # job-wide needs are taken with the first stage
        stages[0].acquire[r] = stages[0].acquire.get(r, 0) + n
    held = {}
    for i, s in enumerate(stages, 1):               # a stage cannot release what the job does not hold
        for r, n in s.acquire.items():
            held[r] = held.get(r, 0) + n
        for r, n in s.release.items():
            if n > held.get(r, 0):
                raise ValueError(f"stage {i} releases more '{r}' than the job holds")
            held[r] -= n

    def num(key):
        v = spec.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            raise ValueError(f"{key} must be a number of seconds >= 0")
        return float(v)

    priority = spec.get("priority", 5)
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ValueError("priority must be a whole number (lower = more urgent)")
    estimate = num("estimate")
    timeout = num("timeout")
    retries = spec.get("retries", 0)
    if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
        raise ValueError("retries must be a whole number >= 0")
    after = spec.get("after", [])
    if not isinstance(after, list) or not all(isinstance(a, int) and not isinstance(a, bool) for a in after):
        raise ValueError("after must be a list of job ids")

    peak = peak_claim(stages)
    claim = _vec(spec.get("claim"), "claim") or peak
    for r, n in peak.items():
        if claim.get(r, 0) < n:
            raise ValueError(f"claim for '{r}' ({claim.get(r, 0)}) is less than the job will hold ({n})")
    name = spec.get("name") or show_cmd(stages[0].cmd).split()[0].replace("\\", "/").rsplit("/", 1)[-1]
    return Job(id=job_id, name=str(name)[:60], stages=stages, priority=priority, estimate=estimate, mem_mb=mem,
               timeout=timeout or None, retries=retries, after=sorted(set(after)), claim=claim,
               cwd=spec.get("cwd"), submitted_at=now, state_since=now)
