"""`top`: a live view of the server in the terminal, redrawn every second."""
import shutil
import time

from .client import ServerNotRunning
from .fmt import bar, c, dur, res, state


def render(st, width):
    out = []
    jobs = {j["id"]: j for j in st["jobs"]}
    up = st["now"] - st["started_at"]
    out.append(c(" BATCHMASTER ", "bold") + f" policy {c(st['policy'], 'cyan')}   deadlock {c(st['mode'], 'cyan')}"
               f"   slots {len(st['slots'])}   up {dur(up)}")
    out.append("")
    out.append(c("SLOTS", "bold"))
    for s in st["slots"]:
        j = jobs.get(s["job"])
        if not j:
            out.append(f"  [{s['slot']}] " + c("idle", "grey"))
            continue
        pct = f"{j['progress'] * 100:3.0f}%" if j["progress"] is not None else "  ? "
        lvl = f" L{j['level']}" if j["level"] is not None else ""
        out.append(f"  [{s['slot']}] {c('#' + str(j['id']), 'green')} {j['name'][:18]:<18} {bar(j['progress'])} {pct}"
                   f"  run {dur(j['run']):>6}  stage {j['stage']}/{j['stages']}  pri {j['priority']}{lvl}"
                   + (f"  holds {res(j['held'])}" if j["held"] else ""))
    out.append("")
    r = st["resources"]
    parts = []
    for name in sorted(r["total"]):
        tot, free = r["total"][name], r["available"][name]
        frac = (tot - free) / tot if tot else 0
        col = "red" if free == 0 and tot else "green"
        parts.append(f"{name} {c(bar(frac, 8), col)} {tot - free}/{tot}")
    out.append(c("RESOURCES  ", "bold") + "   ".join(parts))
    dl = st["deadlock"]
    if dl.get("deadlocked"):
        cyc = " -> ".join(f"#{j}" for j in (dl.get("cycle") or dl["deadlocked"]))
        out.append(c(f"  DEADLOCK: {cyc}", "red", "bold") + ("   (mode 'none': nothing will resolve it; try "
                                                            "'deadlock detect' or kill a job)" if st["mode"] == "none" else ""))
    out.append("")
    ready = [jobs[i] for i in st["ready_order"] if i in jobs]
    out.append(c(f"READY QUEUE ({len(ready)})", "bold") + c("  in the order the policy will pick them", "grey"))
    line = "  "
    for j in ready[:14]:
        lvl = f" L{j['level']}" if j["level"] is not None else ""
        tag = f"#{j['id']} {j['name'][:14]} (p{j['priority']}{lvl}{', paused' if j['suspended'] else ''})"
        if len(line) + len(tag) > width - 4:
            out.append(line)
            line = "  "
        line += c(tag, "cyan") + "  "
    if ready:
        out.append(line)
    if len(ready) > 14:
        out.append(c(f"  ... and {len(ready) - 14} more", "grey"))
    for st_name, title in (("blocked", "BLOCKED (waiting for resources)"), ("waiting", "WAITING"), ("paused", "PAUSED")):
        group = [j for j in st["jobs"] if j["state"] == st_name]
        if group:
            out.append(c(f"{title} ({len(group)})", "bold"))
            for j in group[:6]:
                out.append(f"  {state('#' + str(j['id']))} {j['name'][:18]:<18} {j['reason'][:width - 28]}")
            if len(group) > 6:
                out.append(c(f"  ... and {len(group) - 6} more", "grey"))
    out.append("")
    m = st["metrics"]
    if m:
        util = f"{m['utilization'] * 100:.0f}%" if m["utilization"] is not None else "-"
        out.append(c("METRICS  ", "bold") + f"done {m['done']}/{m['jobs']}   avg wait {dur(m['avg_wait'])}   "
                   f"avg turnaround {dur(m['avg_tat'])}   avg response {dur(m['avg_rt'])}   utilisation {util}   "
                   f"preemptions {m['preemptions']}")
        k = st["counters"]
        out.append(f"          deadlocks {k['deadlocks_detected']}   rollbacks {k['rollbacks']}   "
                   f"Banker's delays {k['unsafe_delays']}   memory kills {k['memory_kills']}   timeouts {k['timeouts']}")
    out.append("")
    out.append(c("EVENTS", "bold"))
    for ev in st["events"][-8:]:
        t = time.strftime("%H:%M:%S", time.localtime(ev["t"]))
        col = {"deadlock": "red", "rollback": "yellow", "preempt": "magenta", "block": "red", "done": "green",
               "failed": "red", "memory": "red", "timeout": "red"}.get(ev["kind"])
        msg = ev.get("msg", ev["kind"])[: width - 12]
        out.append(f"  {c(t, 'grey')} " + (c(msg, col) if col else msg))
    return "\n".join(out)


def run_top(client, interval=1.0):
    try:
        while True:
            try:
                st = client.get("/api/state")
            except ServerNotRunning as e:
                print("\n" + str(e))
                return 1
            width = shutil.get_terminal_size((120, 40)).columns
            frame = render(st, width)
            print("\x1b[H\x1b[2J" + frame + "\n" + c("  Ctrl+C to quit", "grey"), end="", flush=True)
            time.sleep(interval)
    except KeyboardInterrupt:
        print()
        return 0
