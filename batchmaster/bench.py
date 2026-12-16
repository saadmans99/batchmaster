"""`bench`: run the same workload under several scheduling policies and compare them.

Each policy gets a fresh engine with the same number of slots. The jobs are real processes that burn a
fixed amount of CPU time (demos/work.py) and arrive at the same moments every time, so the only thing
that changes between runs is the policy. The result is a table in the terminal and an HTML report with
charts of average waiting / turnaround / response time and a timeline (Gantt chart) per policy.
"""
import html
import json
import os
import sys
import threading
import time

from .engine import Engine
from .fmt import c, dur, table

WORK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demos", "work.py")

# name, arrival (s after start), CPU seconds, priority (lower = more urgent)
DEFAULT_WORKLOAD = [
    {"name": "video-encode", "arrival": 0.0, "cpu": 4.0, "priority": 5},
    {"name": "unit-tests", "arrival": 0.2, "cpu": 0.6, "priority": 2},
    {"name": "report", "arrival": 0.4, "cpu": 2.0, "priority": 4},
    {"name": "lint", "arrival": 0.6, "cpu": 0.4, "priority": 1},
    {"name": "backup", "arrival": 0.8, "cpu": 3.0, "priority": 5},
    {"name": "thumbnail", "arrival": 1.0, "cpu": 0.5, "priority": 3},
    {"name": "data-import", "arrival": 1.2, "cpu": 1.5, "priority": 2},
    {"name": "email-digest", "arrival": 1.4, "cpu": 0.7, "priority": 1},
]


def run_policy(policy, workload, slots, scale=1.0):
    eng = Engine(slots=slots, policy=policy, deadlock="none")
    t0 = time.time()
    by_name = {}

    def feeder():
        for w in sorted(workload, key=lambda w: w["arrival"]):
            delay = t0 + w["arrival"] * scale - time.time()
            if delay > 0:
                time.sleep(delay)
            cpu = w["cpu"] * scale
            job = eng.submit({"name": w["name"], "cmd": [sys.executable, WORK, "--cpu", f"{cpu:.3f}", "--label", w["name"]],
                              "priority": w.get("priority", 5), "estimate": cpu})
            by_name[w["name"]] = job.id

    f = threading.Thread(target=feeder, daemon=True)
    f.start()
    f.join()
    total = sum(w["cpu"] for w in workload) * scale
    ok = eng.wait_idle(timeout=total * 4 + 30)
    view = eng.view()
    eng.stop()
    jobs = [j for j in view["jobs"]]
    for j in jobs:
        for k in ("submitted", "first_run", "finished"):
            if j[k] is not None:
                j[k] -= t0
    segs = [{**s, "start": s["start"] - t0, "end": (s["end"] or view["now"]) - t0} for s in view["timeline"]]
    return {"policy": view["policy"], "ok": ok, "metrics": view["metrics"], "jobs": jobs, "timeline": segs,
            "slots": slots}


def compare(policies, workload, slots, scale=1.0, progress=print):
    results = []
    for p in policies:
        progress(f"running {p} ...")
        results.append(run_policy(p, workload, slots, scale))
    return results


def summary_rows(results):
    rows = []
    for r in results:
        m = r["metrics"]
        rows.append([r["policy"], dur(m["avg_wait"]), dur(m["avg_tat"]), dur(m["avg_rt"]), dur(m["max_wait"]),
                     m["preemptions"], m["context_switches"], dur(m["span"]),
                     "ok" if r["ok"] else "TIMED OUT"])
    return rows


HEAD = ["POLICY", "AVG WAIT", "AVG TURNAROUND", "AVG RESPONSE", "LONGEST WAIT", "PREEMPTIONS", "SWITCHES",
        "MAKESPAN", ""]


# ---------------------------------------------------------------------------------------------- report
PALETTE = ["#2f6fdf", "#e0772c", "#2a9d6f", "#c43c5a", "#7b5ad6", "#b8901a", "#1f9bb4", "#8a5a3b",
           "#d64fa8", "#5d7d2a", "#4a62a8", "#a8432a"]


def _bars(results, key, label):
    vals = [(r["policy"], r["metrics"][key] or 0.0) for r in results]
    top = max((v for _, v in vals), default=1.0) or 1.0
    bw, gap, h, left, pad = 46, 22, 180, 40, 22          # pad: room above the tallest bar for its value
    w = left + len(vals) * (bw + gap) + 10
    base = pad + h
    parts = [f'<svg viewBox="0 0 {w} {base + 50}" class="chart" role="img" aria-label="{html.escape(label)}">']
    best = min(v for _, v in vals) if vals else 0
    for i, (name, v) in enumerate(vals):
        x = left + i * (bw + gap)
        bh = v / top * h
        cls = "bar best" if v == best else "bar"
        parts.append(f'<rect class="{cls}" x="{x}" y="{base - bh:.1f}" width="{bw}" height="{bh:.1f}" rx="3"/>')
        parts.append(f'<text class="val" x="{x + bw / 2}" y="{base - bh - 6:.1f}">{v:.2f}s</text>')
        parts.append(f'<text class="lbl" x="{x + bw / 2}" y="{base + 18}">{html.escape(name.split(":")[0])}</text>')
        if ":" in name:
            parts.append(f'<text class="lbl small" x="{x + bw / 2}" y="{base + 32}">{html.escape(name.split(":", 1)[1])}</text>')
    parts.append(f'<line class="axis" x1="{left - 6}" y1="{base}" x2="{w}" y2="{base}"/></svg>')
    return f'<figure><figcaption>{html.escape(label)}</figcaption>{"".join(parts)}</figure>'


def _gantt(r, names, colors, span):
    rowh, left, width = 26, 60, 900
    slots = r["slots"]
    h = slots * rowh + 30
    scale = width / span if span else 1
    parts = [f'<svg viewBox="0 0 {left + width + 10} {h}" class="gantt" role="img" aria-label="timeline {html.escape(r["policy"])}">']
    for s in range(slots):
        y = 4 + s * rowh
        parts.append(f'<text class="lbl left" x="{left - 8}" y="{y + rowh / 2 + 4}">slot {s}</text>')
        parts.append(f'<rect class="lane" x="{left}" y="{y}" width="{width}" height="{rowh - 4}"/>')
    for seg in r["timeline"]:
        x, w = left + seg["start"] * scale, max(1.0, (seg["end"] - seg["start"]) * scale)
        y = 4 + seg["slot"] * rowh
        col = colors[names.index(seg["name"]) % len(colors)] if seg["name"] in names else "#888"
        parts.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="{rowh - 4}" fill="{col}" rx="2">'
                     f'<title>{html.escape(seg["name"])}: {seg["start"]:.2f}s - {seg["end"]:.2f}s</title></rect>')
        if w > 34:
            parts.append(f'<text class="seg" x="{x + 4:.1f}" y="{y + rowh / 2 + 3}">{html.escape(seg["name"][:int(w / 7)])}</text>')
    step = 1 if span <= 12 else (2 if span <= 25 else 5)
    t = 0
    while t <= span + 1e-9:
        x = left + t * scale
        parts.append(f'<line class="tick" x1="{x:.1f}" y1="{slots * rowh + 2}" x2="{x:.1f}" y2="{slots * rowh + 8}"/>')
        parts.append(f'<text class="lbl" x="{x:.1f}" y="{slots * rowh + 22}">{t}s</text>')
        t += step
    parts.append("</svg>")
    return "".join(parts)


def write_report(results, workload, path, scale=1.0):
    names = [w["name"] for w in workload]
    span = max((s["end"] for r in results for s in r["timeline"]), default=1.0)
    rows = "".join("<tr>" + "".join(f"<td>{html.escape(str(x))}</td>" for x in row[:-1]) + "</tr>"
                   for row in summary_rows(results))
    wl = "".join(f"<tr><td>{html.escape(w['name'])}</td><td>{w['arrival'] * scale:.2f}s</td>"
                 f"<td>{w['cpu'] * scale:.2f}s</td><td>{w.get('priority', 5)}</td></tr>" for w in workload)
    legend = "".join(f'<span class="key"><i style="background:{PALETTE[i % len(PALETTE)]}"></i>{html.escape(n)}</span>'
                     for i, n in enumerate(names))
    gantts = "".join(f"<h3>{html.escape(r['policy'])}</h3>" + _gantt(r, names, PALETTE, span) for r in results)
    per_job = ""
    for r in results:
        trs = "".join(f"<tr><td>{html.escape(j['name'])}</td><td>{dur(j['wait'])}</td><td>{dur(j['rt'])}</td>"
                      f"<td>{dur(j['tat'])}</td><td>{j['preemptions']}</td></tr>"
                      for j in sorted(r["jobs"], key=lambda j: j["id"]))
        per_job += (f"<details><summary>{html.escape(r['policy'])}</summary><table><tr><th>job</th><th>waiting</th>"
                    f"<th>response</th><th>turnaround</th><th>preemptions</th></tr>{trs}</table></details>")
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Scheduling comparison</title><style>{REPORT_CSS}</style></head><body><main>
<h1>Scheduling policy comparison</h1>
<p class="sub">{len(workload)} real CPU-bound jobs on {results[0]['slots'] if results else '?'} worker slots, identical arrivals for every policy.
Generated {time.strftime('%Y-%m-%d %H:%M')}. Lower is better; the best bar in each chart is highlighted.</p>
<section class="charts">{_bars(results, 'avg_wait', 'Average waiting time')}{_bars(results, 'avg_tat', 'Average turnaround time')}{_bars(results, 'avg_rt', 'Average response time')}</section>
<h2>Summary</h2><table><tr>{''.join(f'<th>{h}</th>' for h in HEAD[:-1])}</tr>{rows}</table>
<h2>Timelines</h2><div class="legend">{legend}</div>{gantts}
<h2>Per job</h2>{per_job}
<h2>Workload</h2><table><tr><th>job</th><th>arrives</th><th>CPU needed</th><th>priority</th></tr>{wl}</table>
</main></body></html>"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(page)
    with open(os.path.splitext(path)[0] + ".json", "w", encoding="utf-8") as f:
        json.dump({"workload": workload, "scale": scale, "results": results}, f, indent=1)


REPORT_CSS = """
:root{--bg:#f7f8fa;--fg:#1c2330;--muted:#5d6676;--card:#fff;--line:#d9dee7;--bar:#9fb3d9;--best:#2f6fdf;--lane:#eef1f6}
@media (prefers-color-scheme: dark){:root{--bg:#12151b;--fg:#e6e9ef;--muted:#9aa3b2;--card:#1b2029;--line:#303846;--bar:#4c5f86;--best:#6c9cff;--lane:#222834}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1060px;margin:0 auto;padding:24px 16px 60px}h1{margin:0 0 4px;font-size:26px}
.sub{color:var(--muted);margin:0 0 20px}h2{margin:32px 0 10px;font-size:19px}h3{margin:18px 0 4px;font-size:14px;color:var(--muted)}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:14px}
figure{margin:0;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
figcaption{font-weight:600;margin-bottom:6px}svg{width:100%;height:auto;display:block}
.bar{fill:var(--bar)}.bar.best{fill:var(--best)}.val{font-size:11px;text-anchor:middle;fill:var(--fg)}
.lbl{font-size:11px;text-anchor:middle;fill:var(--muted)}.lbl.small{font-size:9px}.lbl.left{text-anchor:end}
.axis,.tick{stroke:var(--line)}.lane{fill:var(--lane)}.seg{font-size:10px;fill:#fff}
table{border-collapse:collapse;width:100%;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}
th,td{padding:6px 10px;border-bottom:1px solid var(--line);text-align:left;font-variant-numeric:tabular-nums}
th{font-size:13px;color:var(--muted)}.legend{display:flex;flex-wrap:wrap;gap:12px;font-size:13px}
.key i{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:5px;vertical-align:-1px}
details{margin:8px 0}summary{cursor:pointer;font-weight:600}
.gantt{background:var(--card);border:1px solid var(--line);border-radius:8px}
"""


def main(a):
    policies = [p.strip().replace(";", ",") for p in a.policies.split(",") if p.strip()]
    workload = DEFAULT_WORKLOAD
    if a.workload:
        with open(a.workload, encoding="utf-8") as f:
            workload = json.load(f)
            workload = workload.get("jobs", workload) if isinstance(workload, dict) else workload
    total = sum(w["cpu"] for w in workload) * a.scale
    print(f"benchmark: {len(workload)} jobs, {total:.1f}s of CPU work, {a.slots} slots, {len(policies)} policies "
          f"(about {total / a.slots * len(policies):.0f}s)")
    results = compare(policies, workload, a.slots, a.scale, progress=lambda m: print(c("  " + m, "grey")))
    print()
    print(table(summary_rows(results), HEAD))
    write_report(results, workload, a.out, a.scale)
    print(f"\nreport written to {os.path.abspath(a.out)}")
    return 0
