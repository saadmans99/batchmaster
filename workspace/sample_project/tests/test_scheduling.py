"""Stage 1 tests. Expected values are classic, well-known results."""
import unittest

from toyos import SimulationError, registry, run
from toyos.kernel import Kernel
from toyos.metrics import summarize
from toyos.ops import Op, Outcome
from toyos.process import PCB
from toyos.program import make_process, parse_program
from toyos.schedulers import make_scheduler
from toyos.schedulers.base import Scheduler


def scn(sched, procs, **kw):
    """procs: (pid, arrival, burst_or_program[, priority])"""
    return {"scheduler": sched, **kw, "processes": [
        {"pid": p[0], "arrival": p[1], "program": p[2], "priority": p[3] if len(p) > 3 else 0} for p in procs]}


def by_pid(result):
    return {r["pid"]: r for r in summarize(result)["rows"]}


class ClassicSchedules(unittest.TestCase):
    PROCS = [("P1", 0, 5, 1), ("P2", 1, 4, 2), ("P3", 2, 2, 3), ("P4", 4, 1, 4)]

    def test_preemptive_priority(self):
        r = run(scn({"name": "priority", "preemptive": True, "high_is_better": True}, self.PROCS))
        rows = by_pid(r)
        self.assertEqual([rows[p]["ct"] for p in ("P1", "P2", "P3", "P4")], [12, 8, 4, 5])
        self.assertEqual([rows[p]["wt"] for p in ("P1", "P2", "P3", "P4")], [7, 3, 0, 0])
        self.assertEqual([rows[p]["rt"] for p in ("P1", "P2", "P3", "P4")], [0, 0, 0, 0])
        m = summarize(r)
        self.assertEqual((m["avg_ct"], m["avg_tat"], m["avg_wt"], m["avg_rt"]), (7.25, 5.5, 2.5, 0))
        self.assertEqual([(s.start, s.end, s.label) for s in r.timeline],
                         [(0, 1, "P1"), (1, 2, "P2"), (2, 4, "P3"), (4, 5, "P4"), (5, 8, "P2"), (8, 12, "P1")])

    def test_round_robin_q2(self):
        r = run(scn({"name": "rr", "quantum": 2}, self.PROCS))
        rows = by_pid(r)
        self.assertEqual([rows[p]["ct"] for p in ("P1", "P2", "P3", "P4")], [12, 11, 6, 9])
        self.assertEqual([rows[p]["wt"] for p in ("P1", "P2", "P3", "P4")], [7, 6, 2, 4])
        self.assertEqual([rows[p]["rt"] for p in ("P1", "P2", "P3", "P4")], [0, 1, 2, 4])
        m = summarize(r)
        self.assertEqual((m["avg_ct"], m["avg_tat"], m["avg_wt"], m["avg_rt"]), (9.5, 7.75, 4.75, 1.75))
        self.assertEqual([s.label for s in r.timeline], ["P1", "P2", "P3", "P1", "P4", "P2", "P1"])


class ClassicExamples(unittest.TestCase):
    def avg_wt(self, sched, procs):
        return summarize(run(scn(sched, procs)))["avg_wt"]

    def test_fcfs(self):
        self.assertEqual(self.avg_wt("fcfs", [("P1", 0, 24), ("P2", 0, 3), ("P3", 0, 3)]), 17)

    def test_sjf_non_preemptive(self):
        self.assertEqual(self.avg_wt("sjf", [("P1", 0, 6), ("P2", 0, 8), ("P3", 0, 7), ("P4", 0, 3)]), 7)

    def test_srtf(self):
        self.assertEqual(self.avg_wt("srtf", [("P1", 0, 8), ("P2", 1, 4), ("P3", 2, 9), ("P4", 3, 5)]), 6.5)

    def test_round_robin_q4(self):
        self.assertAlmostEqual(self.avg_wt({"name": "rr", "quantum": 4},
                                           [("P1", 0, 24), ("P2", 0, 3), ("P3", 0, 3)]), 17 / 3)

    def test_priority_non_preemptive(self):
        procs = [("P1", 0, 10, 3), ("P2", 0, 1, 1), ("P3", 0, 2, 4), ("P4", 0, 1, 5), ("P5", 0, 5, 2)]
        self.assertAlmostEqual(self.avg_wt("priority", procs), 8.2)


class IoAndContextSwitch(unittest.TestCase):
    def test_single_process_io(self):
        r = run(scn("fcfs", [("A", 0, "cpu 2; io 3; cpu 2")]))
        self.assertEqual(by_pid(r)["A"]["ct"], 7)
        self.assertEqual([(s.label, s.start, s.end) for s in r.timeline],
                         [("A", 0, 2), ("idle", 2, 5), ("A", 5, 7)])

    def test_shared_device_is_fifo(self):
        r = run(scn("fcfs", [("A", 0, "cpu 1; io 3; cpu 1"), ("B", 0, "cpu 1; io 3; cpu 1")]))
        rows = by_pid(r)
        self.assertEqual((rows["A"]["ct"], rows["B"]["ct"]), (5, 8))  # B waits for the disk until t=4

    def test_separate_devices_overlap(self):
        r = run(scn("fcfs", [("A", 0, "cpu 1; io 3 disk; cpu 1"), ("B", 0, "cpu 1; io 3 net; cpu 1")]))
        rows = by_pid(r)
        self.assertEqual((rows["A"]["ct"], rows["B"]["ct"]), (5, 6))  # B's io runs 2-5 in parallel; shared disk gave 8

    def test_context_switch_cost(self):
        r = run(scn("fcfs", [("P1", 0, 2), ("P2", 0, 2)], context_switch=1))
        self.assertEqual(by_pid(r)["P2"]["ct"], 5)
        self.assertEqual([s.label for s in r.timeline], ["P1", "CS", "P2"])
        self.assertEqual(r.context_switches, 1)

    def test_idle_before_first_arrival(self):
        r = run(scn("fcfs", [("A", 3, 2)]))
        self.assertEqual([(s.label, s.start, s.end) for s in r.timeline], [("idle", 0, 3), ("A", 3, 5)])
        self.assertEqual(by_pid(r)["A"]["rt"], 0)


class Mlfq(unittest.TestCase):
    def test_demotion(self):
        r = run(scn({"name": "mlfq", "quanta": [2, 4]}, [("P1", 0, 10)]))
        self.assertEqual(by_pid(r)["P1"]["ct"], 10)
        self.assertEqual(len([e for e in r.events if e.kind == "quantum"]), 2)  # L0 -> L1 -> L2 (fcfs)

    def test_new_short_job_preempts_demoted_long_job(self):
        r = run(scn({"name": "mlfq", "quanta": [2, 4]}, [("LONG", 0, 20), ("SHORT", 5, 2)]))
        self.assertEqual(by_pid(r)["SHORT"]["ct"], 7)


class Robustness(unittest.TestCase):
    def test_conserves_cpu_work(self):
        for sched in ("fcfs", "sjf", "srtf", "priority", {"name": "rr", "quantum": 3}, "mlfq"):
            r = run(scn(sched, [("A", 0, "cpu 4; io 2; cpu 3"), ("B", 1, 6), ("C", 2, "cpu 1; io 1; cpu 1")]))
            busy = sum(s.end - s.start for s in r.timeline if s.label in {"A", "B", "C"})
            self.assertEqual(busy, 4 + 3 + 6 + 1 + 1, sched)
            self.assertTrue(all(p.completion is not None for p in r.processes), sched)

    def test_deterministic(self):
        s = scn({"name": "rr", "quantum": 2}, [("A", 0, "cpu 4; io 2; cpu 3"), ("B", 1, 6)])
        self.assertEqual(run(s).to_dict(), run(s).to_dict())

    def test_bad_input(self):
        with self.assertRaises(ValueError):
            run(scn("fcfs", [("A", 0, 1), ("A", 0, 1)]))
        with self.assertRaises(ValueError):
            run(scn("fcfs", [("A", 0, "teleport 3")]))
        with self.assertRaises(KeyError):
            run(scn("nope", [("A", 0, 1)]))

    def test_max_ticks_guard(self):
        with self.assertRaises(SimulationError):
            run(scn("fcfs", [("A", 0, 50)], max_ticks=10))

    def test_parse_program(self):
        self.assertEqual([(i.op, i.args) for i in parse_program("CPU 3; io 2 net\ncpu 1")],
                         [("cpu", (3,)), ("io", (2, "net")), ("cpu", (1,))])


class Extensibility(unittest.TestCase):
    """The point of the architecture: new schedulers / instructions need no kernel changes."""

    def test_custom_scheduler_and_op(self):
        @registry.register("op", "spin")
        class Spin(Op):
            def start(self, kernel, proc, instr):
                proc.remaining = instr.args[0]
                return Outcome.RUN

            def tick(self, kernel, proc, instr):
                proc.remaining -= 1
                return Outcome.NEXT if proc.remaining == 0 else Outcome.RUN

        @registry.register("scheduler", "lifo")
        class LIFO(Scheduler):
            def __init__(self):
                self.stack = []

            def add(self, p, now, reason):
                self.stack.append(p)

            def pick(self, now):
                return self.stack.pop() if self.stack else None

        r = run(scn("lifo", [("A", 0, "spin 2"), ("B", 0, "spin 3"), ("C", 0, "spin 1")]))
        self.assertEqual([s.label for s in r.timeline], ["C", "B", "A"])

    def test_subsystem_hook(self):
        ticks = []

        class Probe:
            def attach(self, kernel):
                self.attached = True

            def on_tick(self, kernel, t):
                ticks.append(t)

        k = Kernel(make_scheduler("fcfs"), [make_process({"pid": "A", "burst": 3})])
        probe = k.attach("probe", Probe())
        k.run()
        self.assertTrue(probe.attached)
        self.assertEqual(ticks, [0, 1, 2])


if __name__ == "__main__":
    unittest.main()
