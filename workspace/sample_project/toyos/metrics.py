"""Per-process and aggregate scheduling metrics (the standard scheduling measures).

CT  completion time          TAT turnaround = CT - arrival
WT  time spent READY          RT  response  = first dispatch - arrival
For CPU-only workloads with no context-switch cost, WT == TAT - burst.
"""


def process_rows(procs):
    rows = []
    for p in procs:
        ct = p.completion
        rows.append({
            "pid": p.pid, "arrival": p.arrival, "burst": p.total_cpu, "priority": p.priority,
            "first_run": p.first_run, "ct": ct, "killed": p.ext.get("killed"),
            "tat": None if ct is None else ct - p.arrival,
            "wt": p.wait_time,
            "rt": None if p.first_run is None else p.first_run - p.arrival,
        })
    return rows


def summarize(result):
    rows = process_rows(result.processes)

    def avg(key):  # unfinished processes (deadlock) have no ct/tat/rt; average over the rest
        vals = [r[key] for r in rows if r[key] is not None]
        return sum(vals) / len(vals) if vals else None

    busy = sum(s.end - s.start for s in result.timeline if s.label not in ("idle", "CS"))
    total = result.end_time or 1
    return {
        "rows": rows,
        "avg_ct": avg("ct"), "avg_tat": avg("tat"), "avg_wt": avg("wt"), "avg_rt": avg("rt"),
        "cpu_utilization": busy / total,
        "throughput": sum(r["ct"] is not None for r in rows) / total,
        "context_switches": result.context_switches,
        "end_time": result.end_time,
    }
