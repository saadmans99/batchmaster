"""Stage 2 tests: synchronization primitives and the classic problems."""
import glob
import json
import os
import unittest

from toyos import SimulationError, run, scenario
from toyos.metrics import summarize
from toyos.program import make_process

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name):
    return scenario.load(os.path.join(ROOT, "scenarios", name + ".json"))


def scn(procs, sync=None, sched="fcfs", **kw):
    """procs: (pid, program[, arrival])"""
    return {"scheduler": sched, **kw, "subsystems": {"sync": sync or {}}, "processes": [
        {"pid": p[0], "program": p[1], "arrival": p[2] if len(p) > 2 else 0} for p in procs]}


def sync_of(result):
    return result.extras["sync"]


def finished(result):
    return all(p.completion is not None for p in result.processes)


class RaceCondition(unittest.TestCase):
    def test_unprotected_counter_loses_updates(self):
        r = run(load("race_condition"))
        self.assertTrue(finished(r))
        self.assertLess(sync_of(r)["variables"]["counter"], 10)
        self.assertTrue(sync_of(r)["violations"])

    def test_mutex_makes_it_correct_for_any_quantum(self):
        for q in (1, 2, 3, 5, 8):
            r = run(load("race_fixed_mutex"), f"rr:quantum={q}")
            self.assertEqual(sync_of(r)["variables"]["counter"], 10, q)
            self.assertEqual(sync_of(r)["violations"], [], q)

    def test_semaphore_as_mutex_also_works(self):
        s = scn([("A", "wait m; load c; add 1; store c; signal m"), ("B", "wait m; load c; add 1; store c; signal m")],
                {"semaphores": {"m": 1}, "variables": {"c": 0}}, sched={"name": "rr", "quantum": 1})
        s["processes"][0]["repeat"] = s["processes"][1]["repeat"] = 6
        self.assertEqual(sync_of(run(s))["variables"]["c"], 12)


class Semaphores(unittest.TestCase):
    def test_waiters_wake_in_fifo_order(self):
        r = run(scn([("A", "wait s"), ("B", "wait s"), ("C", "wait s"), ("D", "cpu 5; signal s; signal s; signal s")],
                    {"semaphores": {"s": 0}}))
        self.assertEqual([e.pid for e in r.events if e.kind == "wake"], ["A", "B", "C"])
        self.assertTrue(finished(r))

    def test_signal_before_wait_is_remembered(self):
        r = run(scn([("A", "signal s"), ("B", "wait s")], {"semaphores": {"s": 0}}))
        self.assertTrue(finished(r))
        self.assertEqual(sync_of(r)["semaphores"]["s"]["value"], 0)

    def test_undeclared_semaphore_is_an_error(self):
        with self.assertRaises(SimulationError):
            run(scn([("A", "wait nope")]))

    def test_sync_calls_cost_one_tick_and_count_as_burst(self):
        p = make_process({"pid": "A", "program": "wait s; cpu 2; signal s"})
        self.assertEqual(p.total_cpu, 4)


class BoundedBuffer(unittest.TestCase):
    def test_semaphore_version_is_safe_for_any_quantum(self):
        for q in (1, 2, 3, 6, 10):
            r = run(load("bounded_buffer_semaphores"), f"rr:quantum={q}")
            self.assertTrue(finished(r), q)
            self.assertEqual(sync_of(r)["violations"], [], q)
            self.assertEqual(sync_of(r)["variables"]["items"], 0, q)

    def test_missing_empty_semaphore_overflows(self):
        r = run(load("bounded_buffer_broken"))
        self.assertTrue(any(v["what"] == "limit" for v in sync_of(r)["violations"]))

    def test_swapping_the_two_waits_deadlocks(self):
        """Producer sleeps on `empty` while holding `mutex`, so the consumer can never make room."""
        s = load("bounded_buffer_semaphores")
        s["processes"][0]["program"] = s["processes"][0]["program"].replace("wait empty; wait mutex", "wait mutex; wait empty")
        r = run(s)
        self.assertIsNotNone(r.deadlock)
        self.assertEqual({b["pid"]: b["on"] for b in r.deadlock["blocked"]},
                         {"Producer": "sem:empty", "Consumer": "sem:mutex"})

    def test_monitor_version_is_safe_for_any_quantum(self):
        for q in (1, 2, 3, 6, 10):
            r = run(load("bounded_buffer_monitor"), f"rr:quantum={q}")
            self.assertTrue(finished(r), q)
            self.assertEqual(sync_of(r)["violations"], [], q)
            self.assertEqual(sync_of(r)["variables"]["items"], 0, q)


class Monitors(unittest.TestCase):
    def test_signal_with_nobody_waiting_is_lost(self):
        r = run(scn([("Sig", "enter m; csignal c; leave m"), ("Wait", "enter m; cwait c m; leave m", 5)]))
        self.assertIsNotNone(r.deadlock)
        self.assertEqual(r.deadlock["blocked"], [{"pid": "Wait", "on": "cond:c"}])

    def test_cwait_then_csignal_resumes_and_reacquires_monitor(self):
        r = run(scn([("Wait", "enter m; cwait c m; cpu 1; leave m"), ("Sig", "cpu 3; enter m; csignal c; leave m")]))
        self.assertTrue(finished(r))
        self.assertIsNone(r.deadlock)

    def test_cbroadcast_wakes_everyone(self):
        r = run(scn([("A", "enter m; cwait c m; leave m"), ("B", "enter m; cwait c m; leave m"),
                     ("C", "enter m; cwait c m; leave m"), ("S", "cpu 6; enter m; cbroadcast c; leave m")]))
        self.assertTrue(finished(r))

    def test_cwait_without_the_monitor_is_an_error(self):
        with self.assertRaises(SimulationError):
            run(scn([("A", "cwait c m")]))

    def test_unlock_by_non_owner_and_double_lock_are_errors(self):
        with self.assertRaises(SimulationError):
            run(scn([("A", "unlock m")]))
        with self.assertRaises(SimulationError):
            run(scn([("A", "lock m; lock m")]))


class ReadersWriters(unittest.TestCase):
    def cts(self, name):
        return {p.pid: p.completion for p in run(load(name)).processes}

    def test_reader_preference_starves_the_writer(self):
        ct = self.cts("readers_writers_reader_pref")
        self.assertEqual(ct["W"], max(ct.values()))

    def test_writer_preference_lets_the_writer_in_early(self):
        ct = self.cts("readers_writers_writer_pref")
        self.assertLess(ct["W"], min(ct["R2"], ct["R3"], ct["R4"]))

    def test_readers_share_but_writers_are_exclusive(self):
        s = scn([("W1", "wlock db; csin db; cpu 3; csout db; wunlock db"),
                 ("W2", "wlock db; csin db; cpu 3; csout db; wunlock db"),
                 ("R1", "rlock db; cpu 3; runlock db"), ("R2", "rlock db; cpu 3; runlock db")],
                sched={"name": "rr", "quantum": 1})
        for pol in ("reader_pref", "writer_pref"):
            s["subsystems"]["sync"] = {"rwlock": pol}
            r = run(s)  # the lock raises SimulationError if it ever grants read+write together
            self.assertTrue(finished(r), pol)
            self.assertEqual(sync_of(r)["violations"], [], pol)

    def test_unlock_without_lock_is_an_error(self):
        with self.assertRaises(SimulationError):
            run(scn([("A", "runlock db")]))


class DiningPhilosophers(unittest.TestCase):
    def test_naive_solution_deadlocks_under_round_robin(self):
        r = run(load("dining_naive_deadlock"))
        self.assertIsNotNone(r.deadlock)
        self.assertEqual(len(r.deadlock["blocked"]), 5)
        waits = {b["pid"]: b["on"] for b in r.deadlock["blocked"]}
        self.assertEqual(waits["Ph0"], "sem:f1")  # circular wait: Ph0 -> f1 (held by Ph1) -> ... -> Ph4 -> f0
        self.assertEqual(waits["Ph4"], "sem:f0")
        self.assertTrue(any(e.kind == "deadlock" for e in r.events))
        m = summarize(r)
        self.assertIsNone(m["avg_ct"])
        self.assertEqual(m["throughput"], 0)

    def test_naive_solution_is_fine_without_preemption(self):
        r = run(load("dining_naive_deadlock"), "fcfs")
        self.assertIsNone(r.deadlock)
        self.assertTrue(finished(r))

    def test_both_fixes_never_deadlock(self):
        for name in ("dining_asymmetric", "dining_room_limit"):
            for q in (1, 2, 3):
                r = run(load(name), f"rr:quantum={q}")
                self.assertIsNone(r.deadlock, (name, q))
                self.assertTrue(finished(r), (name, q))


class BusyWaiting(unittest.TestCase):
    def test_peterson_keeps_mutual_exclusion(self):
        for q in (1, 2, 3, 4, 7):
            r = run(load("peterson"), f"rr:quantum={q}")
            self.assertTrue(finished(r), q)
            self.assertEqual(sync_of(r)["violations"], [], q)

    def test_without_the_await_there_is_no_exclusion(self):
        s = scn([("P0", "set flag0 1; csin cs; cpu 2; csout cs; set flag0 0"),
                 ("P1", "set flag1 1; csin cs; cpu 2; csout cs; set flag1 0")], sched={"name": "rr", "quantum": 1})
        self.assertTrue(sync_of(run(s))["violations"])

    def test_spinlock_is_correct_but_wastes_cpu(self):
        spin, sem = run(load("spinlock")), run(load("semaphore_lock"))
        self.assertTrue(finished(spin))
        self.assertEqual(sync_of(spin)["violations"], [])
        self.assertGreater(sync_of(spin)["spin_ticks"], 0)
        self.assertEqual(sync_of(sem)["spin_ticks"], 0)
        self.assertLess(summarize(sem)["end_time"], summarize(spin)["end_time"])


class Platform(unittest.TestCase):
    def test_deadlock_result_serializes(self):
        d = run(load("dining_naive_deadlock")).to_dict()
        self.assertEqual(json.loads(json.dumps(d))["deadlock"]["time"], d["deadlock"]["time"])

    def test_repeat_expands_the_program(self):
        p = make_process({"pid": "A", "program": "cpu 2; io 1", "repeat": 3})
        self.assertEqual(len(p.program), 6)

    def test_every_shipped_scenario_runs(self):
        files = sorted(glob.glob(os.path.join(ROOT, "scenarios", "*.json")))
        self.assertGreaterEqual(len(files), 16)
        for f in files:
            with self.subTest(os.path.basename(f)):
                run(scenario.load(f))

    def test_scheduler_choice_does_not_break_correct_solutions(self):
        for sched in ("fcfs", "sjf", "srtf", "priority", "mlfq", "rr:quantum=2"):
            r = run(load("race_fixed_mutex"), sched)
            self.assertEqual(sync_of(r)["variables"]["counter"], 10, sched)


if __name__ == "__main__":
    unittest.main()
