"""Command line: `python -m batchmaster <command>` (run with no command for help)."""
import argparse
import json
import os
import shutil
import sys
import time
import webbrowser

from . import __version__
from . import batches
from .client import ApiError, Client, ServerNotRunning, default_home
from .fmt import c, dur, res, state, table

STATE_ORDER = {"running": 0, "ready": 1, "blocked": 2, "paused": 3, "waiting": 4}


def open_browser(url):
    """Open the dashboard, unless BATCHMASTER_NO_BROWSER is set (automated runs)."""
    if not os.environ.get("BATCHMASTER_NO_BROWSER"):
        webbrowser.open(url)


def kv_list(items, what):
    out = {}
    for it in items or []:
        k, eq, v = it.partition("=")
        if not eq or not v.isdigit():
            raise SystemExit(f"{what} must look like name=number, got '{it}'")
        out[k.strip()] = int(v)
    return out


# ====================================================================== server
def cmd_serve(a):
    from .engine import Engine
    from .server import Server
    home = os.path.abspath(a.state or default_home())
    try:
        running = Client(home)
        running.get("/api/state", timeout=1)
    except (ServerNotRunning, ApiError):
        running = None
    if running:
        print(f"Batchmaster is already running at {running.url}/")
        if a.open:
            open_browser(running.url + "/")
            print("opened the dashboard in your browser")
        return 0
    if a.fresh and os.path.exists(home):
        old = os.path.join(home, time.strftime("old-%Y%m%d-%H%M%S"))
        moved = []
        for name in ("state.json", "events.jsonl", "logs"):
            p = os.path.join(home, name)
            if os.path.exists(p):
                os.makedirs(old, exist_ok=True)
                shutil.move(p, os.path.join(old, name))
                moved.append(name)
        if moved:
            print(f"previous state moved to {old}")
    resources = None
    if a.resource or a.ram:
        resources = kv_list(a.resource, "--resource")
        if a.ram:
            resources["ram_mb"] = a.ram
    try:
        engine = Engine(home, slots=a.slots, policy=a.policy, deadlock=a.deadlock, resources=resources)
    except (ValueError, RuntimeError) as e:
        raise SystemExit(f"cannot start: {e}")
    try:
        server = Server(engine, port=a.port)
    except OSError as e:
        engine.stop()
        raise SystemExit(f"cannot listen on port {a.port}: {e}")
    cfg = engine.config()
    recovered = sum(1 for j in engine.jobs.values() if not j.finished)
    print(c(f"Batchmaster {__version__}", "bold") + f"  serving {c(server.url, 'cyan')}")
    print(f"  state     {home}")
    print(f"  slots     {cfg['slots']}    policy {cfg['policy']}    deadlock {cfg['deadlock']}")
    print(f"  resources {res(cfg['resources'])}")
    if recovered:
        print(c(f"  recovered {recovered} unfinished job(s) from the last run", "yellow"))
    print("  keep this window open; Ctrl+C or closing it stops the server (unfinished jobs are re-run on the next start)")
    if a.open:
        open_browser(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        print("stopping...")
        engine.stop()
    return 0


# ====================================================================== jobs
def _client(a):
    return Client(a.state)


def _print_job_line(j):
    print(f"#{j['id']} {j['name']}: {state(j['state'])}" + (f" ({j['reason']})" if j.get("reason") else ""))


def cmd_submit(a):
    if not a.cmd:
        raise SystemExit("give the command after --, e.g.  submit --name build -- python build.py")
    cmd = a.cmd[1:] if a.cmd[0] == "--" else a.cmd
    spec = {"cmd": cmd[0] if len(cmd) == 1 else cmd, "priority": a.priority, "retries": a.retries,
            "cwd": os.path.abspath(a.cwd or os.getcwd())}
    for key, val in (("name", a.name), ("estimate", a.estimate), ("timeout", a.timeout)):
        if val is not None:
            spec[key] = val
    if a.mem:
        spec["mem_mb"] = a.mem
    if a.needs:
        spec["needs"] = kv_list(a.needs, "--needs")
    if a.after:
        spec["after"] = a.after
    _print_job_line(_client(a).post("/api/jobs", spec)["job"])
    return 0


def load_batch(path):
    """Read a batch file. {python} becomes this Python interpreter and {here} the file's folder."""
    return batches.load_file(path, cwd=os.getcwd())[0]


def cmd_batch(a):
    try:
        jobs, requires, _ = batches.load_file(a.file, cwd=os.getcwd())
    except (OSError, ValueError) as e:
        raise SystemExit(f"error: {e}")
    out = _client(a).post("/api/batch", {"jobs": jobs, "requires": requires})
    for msg in out.get("changed", []):
        print(c(f"({msg} for this batch)", "yellow"))
    print(f"submitted {len(out['jobs'])} job(s):")
    for j in out["jobs"]:
        _print_job_line(j)
    return 0


def _sorted_jobs(st):
    order = {jid: i for i, jid in enumerate(st["ready_order"])}
    active = [j for j in st["jobs"] if j["state"] in STATE_ORDER]
    active.sort(key=lambda j: (STATE_ORDER[j["state"]], order.get(j["id"], 0), j["id"]))
    done = [j for j in st["jobs"] if j["state"] not in STATE_ORDER]
    return active, done


def job_rows(jobs):
    rows = []
    for j in jobs:
        where = f"slot {j['slot']}" if j["slot"] is not None else (f"q{j['queue_pos']}" if j.get("queue_pos") else "")
        rows.append([f"#{j['id']}", j["name"], state(j["state"]), j["priority"], f"{j['stage']}/{j['stages']}",
                     where, dur(j["run"]), dur(j["wait"]), dur(j["tat"]), res(j["held"]), j["reason"]])
    return rows


HEAD = ["ID", "NAME", "STATE", "PRI", "STAGE", "WHERE", "RUN", "WAIT", "TAT", "HOLDS", "NOTE"]


def cmd_list(a):
    st = _client(a).get("/api/state")
    active, done = _sorted_jobs(st)
    shown = active + (done if a.all else done[-a.last:])
    if not shown:
        print("no jobs yet")
        return 0
    print(table(job_rows(shown), HEAD, shutil.get_terminal_size((120, 20)).columns))
    hidden = len(done) - (len(done) if a.all else min(len(done), a.last))
    if hidden > 0:
        print(c(f"({hidden} older finished job(s) hidden; use --all)", "grey"))
    return 0


def cmd_status(a):
    j = _client(a).get(f"/api/jobs/{a.id}")
    print(c(f"#{j['id']} {j['name']}", "bold") + f"  {state(j['state'])}" + (f"  ({j['reason']})" if j["reason"] else ""))
    rows = [("priority", j["priority"]), ("stage", f"{j['stage']}/{j['stages']}"), ("command", j["cmd"]),
            ("expected run", dur(j["expected"])), ("running", dur(j["run"])), ("waiting (ready)", dur(j["wait"])),
            ("blocked", dur(j["blocked"])), ("turnaround", dur(j["tat"])), ("response", dur(j["rt"])),
            ("holds", res(j["held"])), ("waiting for", res(j["request"])), ("claim", res(j["claim"])),
            ("memory", f"limit {j['mem_mb']} MB, peak {j['peak_mem_mb']} MB" if j["mem_mb"] else f"peak {j['peak_mem_mb']} MB"),
            ("after", ", ".join(f"#{d}" for d in j["after"]) or "-"),
            ("preemptions", j["preemptions"]), ("attempts failed", f"{j['attempts']} (retries allowed {j['retries']})"),
            ("rollbacks", j["rollbacks"]), ("exit code", j["exit_code"]), ("pid", j["pid"]), ("log", j["log"])]
    for k, v in rows:
        print(f"  {k:<16} {'-' if v is None else v}")
    if j["stages"] > 1:
        print("  stages:")
        for i, s in enumerate(j["stages_detail"], 1):
            cmd = s["cmd"] if isinstance(s["cmd"], str) else " ".join(s["cmd"])
            print(f"    {i}. {cmd}" + (f"   acquire {res(s['acquire'])}" if s["acquire"] else "")
                  + (f"   release {res(s['release'])}" if s["release"] else ""))
    return 0


def cmd_logs(a):
    cl = _client(a)
    out = cl.get(f"/api/jobs/{a.id}/log?offset={0 if a.follow else -a.bytes}")
    sys.stdout.write(out["text"])
    while a.follow:
        if cl.get(f"/api/jobs/{a.id}")["state"] in ("done", "failed", "killed", "cancelled"):
            out = cl.get(f"/api/jobs/{a.id}/log?offset={out['offset']}")
            sys.stdout.write(out["text"])
            break
        time.sleep(0.5)
        out = cl.get(f"/api/jobs/{a.id}/log?offset={out['offset']}")
        sys.stdout.write(out["text"])
        sys.stdout.flush()
    return 0


def _action(name):
    def run(a):
        cl, rc = _client(a), 0
        for jid in a.ids:
            try:
                _print_job_line(cl.post(f"/api/jobs/{jid}/{name}")["job"])
            except ApiError as e:
                print(f"#{jid}: {e}", file=sys.stderr)
                rc = 1
        return rc
    return run


def cmd_policy(a):
    cl = _client(a)
    if a.spec:
        print("policy is now " + c(cl.post("/api/policy", {"policy": a.spec})["policy"], "bold"))
        return 0
    st = cl.get("/api/state")
    print("current policy: " + c(st["policy"], "bold"))
    print("available (options after a colon, e.g. rr:quantum=1.5, priority:preemptive=1,aging=5, mlfq:quanta=1/2):")
    for name, doc in st["policies"].items():
        print(f"  {name:<9} {doc}")
    return 0


def cmd_deadlock(a):
    cl = _client(a)
    if a.mode == "check":
        r = cl.post("/api/deadlock/check", {"recover": False})
        if r["deadlocked"]:
            print(c("DEADLOCK: ", "red", "bold") + " -> ".join(f"#{j}" for j in (r["cycle"] or r["deadlocked"])))
            print("  deadlocked jobs: " + ", ".join(f"#{j}" for j in r["deadlocked"]))
        else:
            print("no deadlock")
        if r["graph"]:
            print("  wait-for graph: " + "; ".join(f"#{k} waits for {', '.join('#' + str(v) for v in vs)}"
                                                   for k, vs in r["graph"].items()))
        return 0
    if a.mode:
        print("deadlock handling is now " + c(cl.post("/api/deadlock", {"mode": a.mode})["mode"], "bold"))
        return 0
    st = cl.get("/api/state")
    print("deadlock handling: " + c(st["mode"], "bold") + "   (none | avoid = Banker's | detect = detect + roll back)")
    return 0


def cmd_resources(a):
    st = _client(a).get("/api/state")
    r = st["resources"]
    names = {j["id"]: j["name"] for j in st["jobs"]}
    rows = []
    for name in sorted(r["total"]):
        holders = [f"#{j} {names.get(int(j), '')} ({a_[name]})" for j, a_ in r["allocation"].items() if a_.get(name)]
        waiters = [f"#{j} ({w[name]})" for j, w in r["waiting"].items() if w.get(name)]
        rows.append([name, r["total"][name], r["available"][name], ", ".join(holders) or "-", ", ".join(waiters) or "-"])
    print(f"deadlock handling: {c(r['mode'], 'bold')}")
    print(table(rows, ["RESOURCE", "TOTAL", "FREE", "HELD BY", "WAITED FOR BY"]))
    return 0


def cmd_stats(a):
    st = _client(a).get("/api/state")
    m = st["metrics"]
    if not m:
        print("no jobs yet")
        return 0
    k = st["counters"]
    print(c(f"policy {st['policy']}   deadlock {st['mode']}   slots {len(st['slots'])}", "bold"))
    print(f"  jobs {m['jobs']}  done {m['done']}  failed/killed {m['failed']}")
    print(f"  average waiting {dur(m['avg_wait'])}   turnaround {dur(m['avg_tat'])}   response {dur(m['avg_rt'])}"
          f"   longest wait {dur(m['max_wait'])}")
    util = f"{m['utilization'] * 100:.0f}%" if m["utilization"] is not None else "-"
    thr = f"{m['throughput_per_min']:.1f}/min" if m["throughput_per_min"] is not None else "-"
    print(f"  slot utilisation {util}   throughput {thr}   context switches {m['context_switches']}"
          f"   preemptions {m['preemptions']}")
    print(f"  deadlocks detected {k['deadlocks_detected']}   rollbacks {k['rollbacks']}   "
          f"Banker's delays {k['unsafe_delays']}")
    print(f"  memory kills {k['memory_kills']}   timeouts {k['timeouts']}   "
          f"leftover processes killed {k['orphans_killed']}")
    done = [j for j in st["jobs"] if j["state"] == "done"]
    if done and a.jobs:
        rows = [[f"#{j['id']}", j["name"], j["priority"], dur(j["run"]), dur(j["wait"]), dur(j["rt"]), dur(j["tat"]),
                 j["preemptions"]] for j in done]
        print(table(rows, ["ID", "NAME", "PRI", "RUN", "WAIT", "RESPONSE", "TURNAROUND", "PREEMPTED"]))
    return 0


def cmd_top(a):
    from .top import run_top
    return run_top(_client(a), a.interval)


def cmd_bench(a):
    from .bench import main as bench_main
    return bench_main(a)


def cmd_start(a):
    """Run `serve` in the background (no window) and return, so one terminal is enough for everything."""
    import subprocess
    home = os.path.abspath(a.state or default_home())
    try:
        cl = Client(home)
        cl.get("/api/state", timeout=1)
        print(f"Batchmaster is already running at {cl.url}/")
        return 0
    except (ServerNotRunning, ApiError):
        pass
    os.makedirs(home, exist_ok=True)
    argv = [sys.executable, "-m", "batchmaster", "--state", home, "serve", "--port", str(a.port)]
    for flag, val in (("--slots", a.slots), ("--policy", a.policy), ("--deadlock", a.deadlock), ("--ram", a.ram)):
        if val is not None:
            argv += [flag, str(val)]
    for r in a.resource or []:
        argv += ["--resource", r]
    if a.fresh:
        argv.append("--fresh")
    log_path = os.path.join(home, "server.log")
    flags = (0x00000008 | 0x00000200 | 0x08000000) if os.name == "nt" else 0   # detached, own group, no window
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=flags, start_new_session=os.name != "nt", close_fds=True,
                                env=dict(os.environ, PYTHONUNBUFFERED="1", NO_COLOR="1"))
    end = time.time() + 20
    while True:
        try:
            cl = Client(home)
            cl.get("/api/state", timeout=1)
            break
        except (ServerNotRunning, ApiError):
            if proc.poll() is not None:
                with open(log_path, encoding="utf-8", errors="replace") as f:
                    raise SystemExit("the server did not start:\n" + f.read())
            if time.time() > end:
                raise SystemExit(f"the server did not answer within 20 s; see {log_path}")
            time.sleep(0.25)
    time.sleep(0.2)
    with open(log_path, encoding="utf-8", errors="replace") as f:
        for line in f.read().splitlines():
            if line.strip() and "Ctrl+C" not in line:
                print(line)
    print(c(f"  running in the background; stop it with: batchmaster stop", "green"))
    if a.open:
        open_browser(cl.url + "/")
    return 0


def cmd_shutdown(a):
    _client(a).post("/api/shutdown")
    print("server is shutting down")
    return 0


def cmd_open(a):
    cl = _client(a)
    open_browser(cl.url + "/")
    print(cl.url + "/")
    return 0


# ====================================================================== parser
def build_parser():
    p = argparse.ArgumentParser(prog="batchmaster", description="Job orchestration server: queue real commands, "
                                "schedule them on worker slots, share resources without deadlock.")
    p.add_argument("--version", action="version", version=f"batchmaster {__version__}")
    p.add_argument("--state", help=f"state folder (default {default_home()} or $BATCHMASTER_HOME)")
    sub = p.add_subparsers(dest="command", metavar="command")

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.set_defaults(fn=fn)
        sp.add_argument("--state", help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        return sp

    s = add("serve", cmd_serve, "start the server (and the web dashboard)")
    s.add_argument("--port", type=int, default=7878)
    s.add_argument("--slots", type=int, help="how many jobs may run at the same time")
    s.add_argument("--policy", help="scheduling policy, e.g. fcfs, sjf, srtf, priority:aging=5, rr:quantum=2, mlfq")
    s.add_argument("--deadlock", choices=["none", "avoid", "detect"], help="deadlock handling (default avoid)")
    s.add_argument("--resource", action="append", metavar="NAME=N", help="a shared resource, e.g. gpu=1 (repeatable)")
    s.add_argument("--ram", type=int, metavar="MB", help="memory pool for job reservations (default: half of RAM)")
    s.add_argument("--fresh", action="store_true", help="start with an empty queue (old state is kept in a backup folder)")
    s.add_argument("--open", action="store_true", help="open the dashboard in the browser")

    s = add("submit", cmd_submit, "queue a command:  submit [options] -- command args...")
    s.add_argument("--name")
    s.add_argument("-p", "--priority", type=int, default=5, help="lower = more urgent (default 5)")
    s.add_argument("-e", "--estimate", type=float, help="expected run time in seconds (for sjf / srtf)")
    s.add_argument("--mem", type=int, metavar="MB", help="memory to reserve; the job is killed if it uses more")
    s.add_argument("--needs", action="append", metavar="NAME=N", help="resource held for the whole job (repeatable)")
    s.add_argument("--after", action="append", type=int, metavar="ID", help="only start after this job succeeded")
    s.add_argument("--retries", type=int, default=0)
    s.add_argument("--timeout", type=float, metavar="SECONDS")
    s.add_argument("--cwd", help="working folder (default: the current one)")
    s.add_argument("cmd", nargs=argparse.REMAINDER)

    s = add("batch", cmd_batch, "queue every job in a JSON batch file (stages, resources, dependencies)")
    s.add_argument("file")

    s = add("list", cmd_list, "show the queue")
    s.add_argument("--all", action="store_true", help="include every finished job")
    s.add_argument("--last", type=int, default=10, help="finished jobs to show (default 10)")

    s = add("status", cmd_status, "details of one job")
    s.add_argument("id", type=int)

    s = add("logs", cmd_logs, "output of a job")
    s.add_argument("id", type=int)
    s.add_argument("-f", "--follow", action="store_true", help="keep printing until the job ends")
    s.add_argument("--bytes", type=int, default=8000, help="how much of the end to show (default 8000)")

    for name, help_ in (("kill", "stop jobs for good"), ("pause", "pause jobs (their processes are suspended)"),
                        ("resume", "continue paused jobs")):
        s = add(name, _action(name), help_)
        s.add_argument("ids", type=int, nargs="+")

    s = add("policy", cmd_policy, "show or change the scheduling policy while running")
    s.add_argument("spec", nargs="?")

    s = add("deadlock", cmd_deadlock, "show or change deadlock handling, or check for a deadlock now")
    s.add_argument("mode", nargs="?", choices=["none", "avoid", "detect", "check"])

    add("resources", cmd_resources, "who holds and who waits for each resource")
    s = add("stats", cmd_stats, "scheduling measures: waiting, turnaround, response time, utilisation")
    s.add_argument("--jobs", action="store_true", help="also list every finished job")
    s = add("top", cmd_top, "live view in the terminal")
    s.add_argument("--interval", type=float, default=1.0)
    s = add("start", cmd_start, "start the server in the background and return (same options as serve)")
    s.add_argument("--port", type=int, default=7878)
    s.add_argument("--slots", type=int)
    s.add_argument("--policy")
    s.add_argument("--deadlock", choices=["none", "avoid", "detect"])
    s.add_argument("--resource", action="append", metavar="NAME=N")
    s.add_argument("--ram", type=int, metavar="MB")
    s.add_argument("--fresh", action="store_true")
    s.add_argument("--open", action="store_true", help="open the dashboard in the browser")
    add("open", cmd_open, "open the web dashboard")
    add("shutdown", cmd_shutdown, "stop the server")
    add("stop", cmd_shutdown, "stop the server (same as shutdown)")

    s = add("bench", cmd_bench, "run one workload under every policy and write a comparison report")
    s.add_argument("--policies", default="fcfs,sjf,srtf,priority,rr:quantum=1,mlfq:quanta=0.5/1",
                   help="comma-separated, e.g. fcfs,sjf,rr:quantum=1 (separate options with ';')")
    s.add_argument("--slots", type=int, default=2)
    s.add_argument("--workload", help="JSON file with jobs [{name, arrival, cpu, priority}]")
    s.add_argument("--scale", type=float, default=1.0, help="multiply every job's length")
    s.add_argument("--out", default="bench-report.html")
    return p


def main(argv=None):
    p = build_parser()
    a = p.parse_args(argv)
    if not getattr(a, "fn", None):
        p.print_help()
        return 0
    try:
        return a.fn(a) or 0
    except (ServerNotRunning, ApiError) as e:
        print(c("error: ", "red") + str(e), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
