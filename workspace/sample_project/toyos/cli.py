"""python -m toyos run <scenario.json> [--scheduler rr:quantum=2] [--json out.json]
   python -m toyos compare <scenario.json> [--schedulers fcfs,sjf,rr:quantum=4]
   python -m toyos list"""
import argparse
import json
import sys

from . import registry, scenario
from .metrics import summarize
from .timeline import render_gantt

DEFAULT_COMPARE = ["fcfs", "sjf", "srtf", "priority", "rr:quantum=4", "mlfq:quanta=4/8"]


def _fmt(v):
    return "-" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v))


def _table(headers, rows):
    cols = list(zip(headers, *rows))
    widths = [max(len(str(c)) for c in col) for col in cols]
    line = lambda r: "  ".join(str(c).rjust(w) for c, w in zip(r, widths))  # noqa: E731
    return "\n".join([line(headers), "  ".join("-" * w for w in widths)] + [line(r) for r in rows])


def _spec_label(spec):
    extra = ",".join(f"{k}={v}" for k, v in spec.items() if k != "name")
    return spec["name"] + (f"({extra})" if extra else "")


def _print_deadlock(dl, result):
    held = {r: f"{n}/{dl['resources'][r]} free" for r, n in dl["available"].items()}
    print("resources free:", "  ".join(f"{r}={n}/{dl['resources'][r]}" for r, n in dl["available"].items()), f"  (mode: {dl['mode']})")
    if dl["banker_denials"]:
        print(f"banker's algorithm held back {dl['banker_denials']} request(s) that would have left an unsafe state")
    for d in dl["detections"]:
        cyc = f", cycle {' -> '.join(d['cycle'])}" if d["cycle"] else ""
        print(f"detection at t={d['t']}: deadlocked {', '.join(d['processes'])}{cyc}")
    for r in dl["recoveries"]:
        freed = " ".join(f"{k}={v}" for k, v in r["freed"].items()) or "nothing"
        print(f"recovery at t={r['t']}: {r['action']} {r['victim']} (freed {freed})")
    if result.deadlock:
        if dl["wait_for_cycle"]:
            print("wait-for cycle:", " -> ".join(dl["wait_for_cycle"]))
        print("resource-allocation graph:")
        for e in dl["rag"]:
            arrow = f"{e['from']} --requests--> {e['to']}" if e["kind"] == "request" else f"{e['from']} --held by--> {e['to']}"
            print(f"    {arrow}  x{e['n']}")


def _print_vm(v):
    print(f"virtual memory: {v['frames']} frames, {v['replacement']} replacement ({v['scope']}), {v['accesses']} accesses -> {v['faults']} page faults "
          f"(fault rate {v['fault_rate']:.1%}); {v['evictions']} evictions, {v['writebacks']} write-backs")
    print(f"effective access time {v['effective_access_ns']:,.0f} ns   (memory {100} ns when no fault; the fault service time dominates)")
    for pid, d in v["per_process"].items():
        q = f", quota {v['quota'][pid]} frames" if pid in v["quota"] else ""
        ws = v["working_set"].get(pid)
        print(f"    {pid:<6} {d['accesses']:>4} accesses, {d['faults']:>4} faults ({d['fault_rate']:.0%}){q}" + (f", working set (last {v['ws_window']}): max {ws['max']} mean {ws['mean']}" if ws else ""))


def _print_memory(m):
    if m["mode"] == "paging":
        t = m["tlb"]
        print(f"paging: {m['frames_used']}/{m['frames']} frames in use (page {m['page_size']} B), internal fragmentation {m['internal_fragmentation_bytes']} B, "
              f"page table: {m['table']}")
        if t["size"]:
            print(f"TLB: {t['hits']} hits / {t['misses']} misses (ratio {t['hit_ratio']:.0%}, {t['flushes']} flushes);  measured EAT {m['measured_eat_ns']} ns")
    else:
        print(f"{m['mode']} ({m['fit']}-fit): {m['used']}/{m['size']} bytes used, {m['holes']} hole(s), largest {m['largest_hole']}, "
              f"external fragmentation {m['external_fragmentation']:.0%}, compactions {m['compactions']}")
        print("map: " + " ".join(f"[{(s['owner'] if isinstance(s['owner'], str) else '-' if s['owner'] is None else '.'.join(map(str, s['owner']))) or 'free'}:{s['size']}]" for s in m["map"]))
    pk = m["peak"]
    extra = f", peak external fragmentation {pk['external_fragmentation']:.0%}" if m["mode"] != "paging" else f", peak internal fragmentation {pk['internal_fragmentation_bytes']} B"
    print(f"peak memory in use {pk['used']}{' frames' if m['mode'] == 'paging' else ' bytes'}{extra}; malloc calls that had to wait: {m['malloc_blocks']}")
    if m["waiting"]:
        print("waiting for memory:", ", ".join(m["waiting"]))


def _print_extras(result):
    if result.deadlock:
        d = result.deadlock
        print(f"\n*** DEADLOCK at t={d['time']}: every unfinished process is blocked forever ***")
        for b in d["blocked"]:
            print(f"    {b['pid']:<5} waits on {b['on']}")
    for p in result.processes:
        if p.ext.get("killed") and "deadlock recovery" not in p.ext["killed"]:
            print(f"KILLED {p.pid} at t={p.completion}: {p.ext['killed']}")
    mem = result.extras.get("memory")
    if mem:
        _print_memory(mem)
    vm = result.extras.get("vm")
    if vm:
        _print_vm(vm)
    disk = result.extras.get("disk")
    if disk:
        more = " ..." if len(disk["order"]) > 16 else ""
        print(f"disk ({disk['policy']}): {disk['requests']} requests served in order {disk['order'][:16]}{more}")
        print(f"    total head movement {disk['head_movement']} cylinders; request wait: mean {disk['mean_wait']}, max {disk['max_wait']} ticks")
    fsx = result.extras.get("fs")
    if fsx:
        print(f"file system ({fsx['method']}): {fsx['files']} files, {fsx['free_blocks']}/{fsx['blocks']} blocks free (largest free run {fsx['largest_free_run']}); "
              f"{fsx['disk_accesses']} disk accesses ({fsx['reads']} reads, {fsx['writes']} writes)"
              + (f", cache hit ratio {fsx['cache_hit_ratio']:.0%}" if fsx["cache_blocks"] else ""))
        for e in fsx["errors"]:
            print(f"    t={e['t']:<4} {e['pid']:<6} {e['op']}: {e['error']}")
        print("    fsck:", "clean" if not fsx["fsck"] else "; ".join(fsx["fsck"]))
    pr = result.extras.get("protection")
    if pr:
        print(f"protection: {pr['denied']} access(es) denied")
        for r_ in pr["log"]:
            if not r_["ok"]:
                extra = " ".join(f"{k}={v}" for k, v in r_.items() if k not in ("t", "pid", "domain", "op", "ok"))
                print(f"    t={r_['t']:<4} {r_['pid']:<6} (domain {r_['domain']}) DENIED {r_['op']} {extra}")
    th = result.extras.get("threads")
    if th:
        for t_ in th["threads"]:
            print(f"thread {t_['pid']}: spawned at t={t_['spawned_at']}, finished at t={t_['finished_at']}")
    dl = result.extras.get("deadlock")
    if dl:
        _print_deadlock(dl, result)
    sync = result.extras.get("sync")
    if not sync:
        return
    if sync["variables"]:
        print("shared variables:", "  ".join(f"{k}={v}" for k, v in sync["variables"].items()))
    if sync["spin_ticks"]:
        print(f"busy-waiting: {sync['spin_ticks']} CPU ticks wasted spinning")
    for v in sync["violations"]:
        detail = " ".join(f"{k}={val}" for k, val in v.items() if k not in ("t", "what", "pid"))
        print(f"VIOLATION t={v['t']}: {v['what']} by {v['pid']} ({detail})")
    if not sync["violations"] and (sync["variables"] or sync["semaphores"]):
        print("no mutual-exclusion / limit violations")


def cmd_run(args):
    scn = scenario.load(args.scenario)
    result = scenario.run(scn, args.scheduler)
    m = summarize(result)
    print(f"{scn.get('name', args.scenario)}  --  scheduler: {_spec_label(result.scheduler)}")
    if scn.get("description"):
        print(scn["description"])
    print("\n" + render_gantt(result.timeline) + "\n")
    keys = ["pid", "arrival", "burst", "priority", "ct", "tat", "wt", "rt"]
    print(_table([k.upper() for k in keys], [[_fmt(r[k]) for k in keys] for r in m["rows"]]))
    print(f"\navg CT {_fmt(m['avg_ct'])}   avg TAT {_fmt(m['avg_tat'])}   avg WT {_fmt(m['avg_wt'])}   "
          f"avg RT {_fmt(m['avg_rt'])}")
    print(f"CPU utilization {m['cpu_utilization']:.0%}   throughput {m['throughput']:.3f}/tick   "
          f"context switches {m['context_switches']}   finished at t={m['end_time']}")
    _print_extras(result)
    if args.trace:
        print("\nevent log:")
        for e in result.events:
            extra = " ".join(f"{k}={v}" for k, v in e.data.items())
            print(f"  t={e.t:<4} {e.kind:<10} {e.pid or '-':<5} {extra}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result.to_dict(), f, indent=2)
        print(f"wrote {args.json}")


def cmd_compare(args):
    scn = scenario.load(args.scenario)
    specs = args.schedulers or DEFAULT_COMPARE
    rows = []
    for text in specs:
        result = scenario.run(scn, text)
        m = summarize(result)
        rows.append([_spec_label(result.scheduler), _fmt(m["avg_wt"]), _fmt(m["avg_tat"]), _fmt(m["avg_rt"]),
                     f"{m['cpu_utilization']:.0%}", m["context_switches"], m["end_time"]])
    print(f"{scn.get('name', args.scenario)}\n")
    print(_table(["SCHEDULER", "AVG_WT", "AVG_TAT", "AVG_RT", "CPU", "CTX_SW", "END"], rows))


def cmd_check(_):
    """Run every shipped scenario; exit status 1 if any of them crashes (a deadlock or a killed process is a result, not a crash)."""
    import glob
    import os
    from .web.server import classify
    rows, failures = [], 0
    for path in sorted(glob.glob(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scenarios", "*.json"))):
        name = os.path.basename(path)[:-5]
        try:
            scn = scenario.load(path)
            r = scenario.run(scn)
            notes = []
            if r.deadlock:
                notes.append("deadlock")
            killed = [p.pid for p in r.processes if p.ext.get("killed")]
            if killed:
                notes.append(f"{len(killed)} killed")
            fsx = r.extras.get("fs")
            if fsx and fsx["errors"]:
                notes.append(f"{len(fsx['errors'])} fs errors")
            rows.append([name, classify(scn, name), r.end_time, ", ".join(notes) or "ok"])
        except Exception as e:  # noqa: BLE001 - report and keep going
            failures += 1
            rows.append([name, "?", "-", f"CRASH: {type(e).__name__}: {e}"])
    print(_table(["SCENARIO", "TOPIC", "END", "RESULT"], rows))
    print(f"\n{len(rows)} scenarios, {failures} crashed")
    return 1 if failures else 0


def cmd_demo(args):
    if args.topic == "security":
        from . import security as sec
        r = sec.RSA(7, 13, 5)
        print(f"RSA (p=7, q=13, e=5): n={r.n}, public key {r.public}, private key {r.private}")
        print(f"  encrypt 69 -> {r.encrypt(69)}, decrypt -> {r.decrypt(r.encrypt(69))}")
        msg = b"pay 10 to alice"
        sig = r.sign(msg)
        print(f"  signature of {msg!r}: {sig}; verifies: {r.verify(msg, sig)}; tampered message verifies: {r.verify(b'pay 99 to mallory', sig)}")
        print("  (toy-sized keys: anyone can factor n = 91; this only shows the mechanics)")
        print("xor cipher:", sec.xor_cipher(b"attack at dawn", b"k3y").hex(), "-> back:", sec.xor_cipher(sec.xor_cipher(b"attack at dawn", b"k3y"), b"k3y"))
        print("MAC of a message:", sec.mac(b"secret", b"transfer 100")[:32], "...  (change one byte and it changes completely)")
        salt, h = sec.store_password("hunter2")
        print(f"salted password hash: salt={salt} hash={h[:24]}...  correct: {sec.check_password('hunter2', salt, h)}  wrong: {sec.check_password('hunter3', salt, h)}")
        for canary in (None, 0x11223344):
            f = sec.StackFrame(8, canary)
            res = f.strcpy(sec.exploit_payload(8, 0xDEADBEEF))
            print(f"stack smashing ({'no canary' if canary is None else 'with canary'}): overflow {res['overflow']} bytes, return address {res['return_address']:#x}, "
                  f"hijacked={res['hijacked']}, smash detected={res['smash_detected']}")
    elif args.topic == "transactions":
        from . import transactions as tx
        s2 = [("T0", "R", "A"), ("T0", "W", "A"), ("T1", "R", "A"), ("T1", "W", "A"), ("T0", "R", "B"), ("T0", "W", "B"), ("T1", "R", "B"), ("T1", "W", "B")]
        bad = [("T0", "R", "A"), ("T1", "R", "A"), ("T1", "W", "A"), ("T0", "W", "A")]
        print("classic concurrent schedule 2 serializable:", tx.conflict_serializable(s2))
        print("lost-update schedule serializable:", tx.conflict_serializable(bad))
        print("timestamp ordering (T1 older than T2):", tx.timestamp_ordering([("T2", "W", "Q"), ("T1", "R", "Q")], {"T1": 1, "T2": 2})["aborted"])
        log = tx.Log()
        log.start("T0")
        log.write("T0", "A", 1000, 950)
        log.write("T0", "B", 2000, 2050)
        log.commit("T0")
        log.start("T1")
        log.write("T1", "C", 700, 600)
        res = log.recover({"A": 950, "B": 2000, "C": 600})
        print("crash before T1 commits: redo", res["redo"], "undo", res["undo"], "->", res["db"])
        for a in res["actions"]:
            print("   ", a)
    else:
        from .protection import AccessMatrix
        m = AccessMatrix({"D1": {"F1": ["read"]}, "D2": {"printer": ["print"]}, "D3": {"F1": ["read"], "F3": ["read", "execute"]}, "D4": {"F2": ["read", "write"], "F3": ["read", "write"]}})
        print("access control list for F1:", m.acl("F1"))
        print("capability list for D3:", m.capabilities("D3"))
        print("access control list for F3:", m.acl("F3"))


def cmd_serve(args):
    from .web import serve
    serve(args.port, not args.no_browser)


def cmd_list(_):
    for kind in ("scheduler", "op", "subsystem"):
        print(f"{kind}s: {', '.join(registry.names(kind))}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="toyos", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("scenario")
    r.add_argument("--scheduler", help='override, e.g. "rr:quantum=2"')
    r.add_argument("--json", help="also write the full result (metrics, timeline, events) here")
    r.add_argument("--trace", action="store_true", help="print the full event log")
    r.set_defaults(fn=cmd_run)
    c = sub.add_parser("compare")
    c.add_argument("scenario")
    c.add_argument("--schedulers", nargs="*", help='specs, e.g. --schedulers fcfs rr:quantum=2 (default: a standard set)')
    c.set_defaults(fn=cmd_compare)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    sub.add_parser("check", help="run every scenario in scenarios/ as a health check").set_defaults(fn=cmd_check)
    d = sub.add_parser("demo", help="print a demonstration of a topic that has no scenario")
    d.add_argument("topic", choices=["security", "transactions", "protection"])
    d.set_defaults(fn=cmd_demo)
    w = sub.add_parser("serve", help="start the local web UI")
    w.add_argument("--port", type=int, default=8765)
    w.add_argument("--no-browser", action="store_true")
    w.set_defaults(fn=cmd_serve)
    args = ap.parse_args(argv)
    code = args.fn(args)
    if code:
        sys.exit(code)


if __name__ == "__main__":
    sys.exit(main())
