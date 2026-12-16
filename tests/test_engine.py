"""The engine with real processes: scheduling order, preemption, deadlock handling, failures, control."""
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

import psutil

from batchmaster.engine import Engine
from tests.helpers import PY, ROOT, finish_order, jobs_by_name, work


class EngineCase(unittest.TestCase):
    engines = []

    def engine(self, **kw):
        kw.setdefault("retry_backoff", 0.1)
        kw.setdefault("restart_backoff", 0.2)
        kw.setdefault("detect_every", 0.3)
        e = Engine(**kw)
        self.addCleanup(e.stop)
        return e

    def run_all(self, e, timeout=30):
        self.assertTrue(e.wait_idle(timeout), "jobs did not finish in time")

    def wait_running(self, e, name, timeout=5):
        """Jobs submitted together arrive together; wait until `name` really has a slot."""
        end = time.time() + timeout
        while time.time() < end:
            if jobs_by_name(e)[name].state == "running":
                return
            time.sleep(0.01)
        self.fail(f"{name} never started")


class Scheduling(EngineCase):
    def test_fcfs_runs_in_arrival_order(self):
        e = self.engine(slots=1, policy="fcfs")
        for name, cpu in (("a", 0.4), ("b", 0.1), ("c", 0.1)):
            e.submit({"name": name, "cmd": work(cpu)})
            if name == "a":
                self.wait_running(e, "a")
        self.run_all(e)
        self.assertEqual(finish_order(e), ["a", "b", "c"])

    def test_sjf_runs_short_jobs_first(self):
        e = self.engine(slots=1, policy="sjf")
        e.submit({"name": "first", "cmd": work(0.4), "estimate": 0.4})
        self.wait_running(e, "first")
        e.submit({"name": "long", "cmd": work(0.3), "estimate": 3})
        e.submit({"name": "short", "cmd": work(0.1), "estimate": 0.1})
        self.run_all(e)
        self.assertEqual(finish_order(e), ["first", "short", "long"])

    def test_priority_runs_urgent_jobs_first(self):
        e = self.engine(slots=1, policy="priority")
        e.submit({"name": "first", "cmd": work(0.4)})
        self.wait_running(e, "first")
        for name, pri in (("p5", 5), ("p1", 1), ("p3", 3)):
            e.submit({"name": name, "cmd": work(0.1), "priority": pri})
        self.run_all(e)
        self.assertEqual(finish_order(e), ["first", "p1", "p3", "p5"])

    def test_preemptive_priority_suspends_the_running_job(self):
        e = self.engine(slots=1, policy="priority:preemptive=1")
        e.submit({"name": "low", "cmd": work(1.5), "priority": 9})
        time.sleep(0.6)
        e.submit({"name": "urgent", "cmd": work(0.2), "priority": 1})
        self.run_all(e)
        j = jobs_by_name(e)
        self.assertEqual(finish_order(e), ["urgent", "low"])
        self.assertGreaterEqual(j["low"].preemptions, 1)
        self.assertLess(j["urgent"].finished_at - j["urgent"].submitted_at, 1.2)

    def test_round_robin_takes_turns(self):
        e = self.engine(slots=1, policy="rr:quantum=0.2")
        e.submit({"name": "a", "cmd": work(0.8)})
        e.submit({"name": "b", "cmd": work(0.8)})
        self.run_all(e)
        j = jobs_by_name(e)
        self.assertGreaterEqual(j["a"].preemptions, 2)
        self.assertGreaterEqual(j["b"].preemptions, 1)
        self.assertLess(abs(j["a"].finished_at - j["b"].finished_at), 0.9)   # interleaved, not one after the other

    def test_a_suspended_process_makes_no_progress(self):
        e = self.engine(slots=1, policy="rr:quantum=0.3")
        e.submit({"name": "a", "cmd": work(2)})
        e.submit({"name": "b", "cmd": work(2)})
        deadline = time.time() + 5
        while time.time() < deadline:
            with e.lock:
                a = jobs_by_name(e)["a"]
                if a.state == "ready" and a.suspended and a.pid:
                    pid = a.pid
                    break
            time.sleep(0.02)
        else:
            self.fail("a was never preempted")
        p = psutil.Process(pid)
        t0 = sum(p.cpu_times()[:2])
        time.sleep(0.15)
        with e.lock:
            still = jobs_by_name(e)["a"].state == "ready"
        if still:
            self.assertAlmostEqual(sum(p.cpu_times()[:2]), t0, delta=0.02)
        e.kill(1)
        e.kill(2)

    def test_mlfq_demotes_long_jobs_and_short_newcomers_preempt_them(self):
        e = self.engine(slots=1, policy="mlfq:quanta=0.2/0.4")
        e.submit({"name": "long", "cmd": work(1.6)})
        time.sleep(1.0)                              # long has used both quanta: now in the bottom level
        e.submit({"name": "short", "cmd": work(0.1)})
        self.run_all(e)
        j = jobs_by_name(e)
        self.assertEqual(j["long"].ext["mlfq_level"], 2)
        self.assertGreaterEqual(j["long"].preemptions, 1)
        self.assertEqual(finish_order(e), ["short", "long"])

    def test_srtf_preempts_for_a_shorter_job(self):
        e = self.engine(slots=1, policy="srtf")
        e.submit({"name": "long", "cmd": work(1.5), "estimate": 1.5})
        time.sleep(0.5)
        e.submit({"name": "short", "cmd": work(0.1), "estimate": 0.1})
        self.run_all(e)
        self.assertEqual(finish_order(e), ["short", "long"])

    def test_switching_policy_reorders_the_queue(self):
        e = self.engine(slots=1, policy="fcfs")
        e.submit({"name": "blocker", "cmd": work(0.5)})
        self.wait_running(e, "blocker")
        for name, est in (("slow", 3), ("quick", 0.1)):
            e.submit({"name": name, "cmd": work(0.1), "estimate": est})
        self.assertEqual(e.set_policy("sjf"), "sjf")
        with e.lock:
            self.assertEqual([j.name for j in e.policy.ready(time.time())], ["quick", "slow"])
        self.run_all(e)

    def test_metrics_are_recorded(self):
        e = self.engine(slots=1)
        e.submit({"name": "a", "cmd": work(0.3)})
        e.submit({"name": "b", "cmd": work(0.1)})
        self.run_all(e)
        b = [r for r in e.view()["jobs"] if r["name"] == "b"][0]
        self.assertGreater(b["wait"], 0.2)                # waited for a
        self.assertAlmostEqual(b["tat"], b["wait"] + b["run"], delta=0.1)
        self.assertEqual(e.view()["metrics"]["done"], 2)


DL = {"db": 1, "gpu": 1}


def opposite_order_jobs(e):
    e.submit({"name": "x", "stages": [{"cmd": work(0.5), "acquire": {"db": 1}}, {"cmd": work(0.1), "acquire": {"gpu": 1}}]})
    e.submit({"name": "y", "stages": [{"cmd": work(0.5), "acquire": {"gpu": 1}}, {"cmd": work(0.1), "acquire": {"db": 1}}]})


class Deadlocks(EngineCase):
    def test_without_handling_opposite_orders_really_deadlock(self):
        e = self.engine(slots=2, deadlock="none", resources=DL)
        opposite_order_jobs(e)
        self.assertFalse(e.wait_idle(3))
        res = e.check_deadlock()
        self.assertEqual(sorted(res["deadlocked"]), [1, 2])
        self.assertEqual(res["cycle"][0], res["cycle"][-1])
        e.kill(2)                                          # killing one job frees its resource
        self.run_all(e, 10)
        self.assertEqual(jobs_by_name(e)["x"].state, "done")

    def test_bankers_algorithm_avoids_it(self):
        e = self.engine(slots=2, deadlock="avoid", resources=DL)
        opposite_order_jobs(e)
        self.run_all(e, 15)
        self.assertEqual({j.state for j in e.jobs.values()}, {"done"})
        self.assertGreaterEqual(e.counters["unsafe_delays"], 1)
        self.assertEqual(e.counters["deadlocks_detected"], 0)

    def test_detection_rolls_back_a_victim(self):
        e = self.engine(slots=2, deadlock="detect", resources=DL)
        opposite_order_jobs(e)
        self.run_all(e, 15)
        self.assertEqual({j.state for j in e.jobs.values()}, {"done"})
        self.assertEqual(e.counters["deadlocks_detected"], 1)
        self.assertEqual(sum(j.rollbacks for j in e.jobs.values()), 1)

    def test_three_way_cycle_is_reported_in_order(self):
        e = self.engine(slots=3, deadlock="none", resources={"a": 1, "b": 1, "c": 1})
        for name, first, second in (("p", "a", "b"), ("q", "b", "c"), ("r", "c", "a")):
            e.submit({"name": name, "stages": [{"cmd": work(0.4), "acquire": {first: 1}},
                                               {"cmd": work(0.1), "acquire": {second: 1}}]})
        self.assertFalse(e.wait_idle(3))
        res = e.check_deadlock()
        self.assertEqual(len(res["cycle"]), 4)
        e.set_deadlock_mode("detect")
        self.run_all(e, 15)

    def test_resources_are_released_between_stages(self):
        e = self.engine(slots=2, deadlock="avoid", resources={"db": 1})
        e.submit({"name": "a", "stages": [{"cmd": work(0.3), "acquire": {"db": 1}, "release": {"db": 1}},
                                          {"cmd": work(0.6)}]})
        time.sleep(0.15)
        e.submit({"name": "b", "needs": {"db": 1}, "cmd": work(0.1)})
        self.run_all(e)
        j = jobs_by_name(e)
        self.assertLess(j["b"].finished_at, j["a"].finished_at)   # b got db while a was still running

    def test_resources_in_use_cannot_be_taken_away(self):
        e = self.engine(slots=1, resources={"gpu": 2})
        e.submit({"name": "g", "needs": {"gpu": 2}, "cmd": work(1)})
        time.sleep(0.4)
        with self.assertRaisesRegex(ValueError, "in use"):
            e.set_resources({"gpu": 1})
        self.assertEqual(e.set_resources({"gpu": 3, "disk": 1}), {"gpu": 3, "disk": 1, "ram_mb": e.ledger.total["ram_mb"]})
        self.run_all(e)
        with self.assertRaisesRegex(ValueError, "may need"):         # a queued job's claim also protects it
            e2 = self.engine(slots=1, resources={"gpu": 2})
            e2.submit({"name": "a", "cmd": work(0.5)})
            e2.submit({"name": "b", "needs": {"gpu": 2}, "cmd": work(0.1)})
            e2.set_resources({"gpu": 1})

    def test_lowering_slots_never_interrupts_running_jobs(self):
        e = self.engine(slots=3)
        for i in range(4):
            e.submit({"name": f"j{i}", "cmd": work(0.8)})
        time.sleep(0.4)
        e.set_slots(1)
        self.assertEqual(len(e.running), 3)                          # the three running jobs keep going
        self.run_all(e)
        self.assertEqual({j.state for j in e.jobs.values()}, {"done"})
        self.assertEqual(e.view()["slots"], [{"slot": 0, "job": None, "closing": False}])

    def test_impossible_claims_are_rejected_at_submit(self):
        e = self.engine(resources={"gpu": 1})
        with self.assertRaises(ValueError):
            e.submit({"cmd": work(), "needs": {"gpu": 2}})
        with self.assertRaises(ValueError):
            e.submit({"cmd": work(), "needs": {"tpu": 1}})


class FailuresAndControl(EngineCase):
    def test_dependencies_wait_and_failures_cascade(self):
        e = self.engine(slots=2)
        jobs = e.submit_batch([
            {"name": "a", "cmd": work(0.1)},
            {"name": "bad", "cmd": work(0.1, "--fail", 3)},
            {"name": "after-a", "after": ["a"], "cmd": work(0.1)},
            {"name": "after-bad", "after": ["bad"], "cmd": work(0.1)},
            {"name": "after-after-bad", "after": ["after-bad"], "cmd": work(0.1)}])
        self.assertEqual(len(jobs), 5)
        self.run_all(e)
        st = {n: j.state for n, j in jobs_by_name(e).items()}
        self.assertEqual(st, {"a": "done", "bad": "failed", "after-a": "done", "after-bad": "cancelled",
                              "after-after-bad": "cancelled"})

    def test_batch_with_a_cycle_submits_nothing(self):
        e = self.engine()
        with self.assertRaisesRegex(ValueError, "cycle"):
            e.submit_batch([{"name": "a", "after": ["b"], "cmd": "x"}, {"name": "b", "after": ["a"], "cmd": "x"}])
        self.assertEqual(e.jobs, {})

    def test_failed_jobs_are_retried(self):
        e = self.engine(slots=1)
        e.submit({"name": "f", "cmd": work(0.05, "--fail", 1), "retries": 2})
        self.run_all(e)
        f = jobs_by_name(e)["f"]
        self.assertEqual((f.state, f.attempts, f.exit_code), ("failed", 3, 1))
        with open(e.store.log_path(f.id), encoding="utf-8") as fh:
            self.assertEqual(fh.read().count("=== stage 1/1, attempt"), 3)

    def test_timeout_kills_the_job(self):
        e = self.engine(slots=1)
        e.submit({"name": "slow", "cmd": work(10), "timeout": 0.5})
        self.run_all(e, 10)
        j = jobs_by_name(e)["slow"]
        self.assertEqual(j.state, "failed")
        self.assertIn("timed out", j.reason)

    def test_memory_limit_kills_a_leaking_job(self):
        e = self.engine(slots=1)
        e.submit({"name": "leak", "cmd": work(10, "--leak", 200), "mem_mb": 120})
        e.submit({"name": "fine", "cmd": work(0.2, "--mem", 30), "mem_mb": 120})
        self.run_all(e, 15)
        j = jobs_by_name(e)
        self.assertEqual(j["leak"].state, "failed")
        self.assertIn("memory limit", j["leak"].reason)
        self.assertEqual(j["fine"].state, "done")
        self.assertEqual(e.ledger.available["ram_mb"], e.ledger.total["ram_mb"])

    def test_kill_pause_resume(self):
        e = self.engine(slots=1)
        e.submit({"name": "a", "cmd": work(5)})
        e.submit({"name": "b", "cmd": work(0.2)})
        deadline = time.time() + 5
        while time.time() < deadline and not jobs_by_name(e)["a"].pid:
            time.sleep(0.02)
        pid = jobs_by_name(e)["a"].pid
        e.pause(1)                                         # a's slot goes to b
        self.assertEqual(jobs_by_name(e)["a"].state, "paused")
        time.sleep(0.8)
        self.assertEqual(jobs_by_name(e)["b"].state, "done")
        e.resume(1)
        time.sleep(0.3)
        self.assertEqual(jobs_by_name(e)["a"].state, "running")
        e.kill(1)
        self.run_all(e)
        self.assertEqual(jobs_by_name(e)["a"].state, "killed")
        self.assertFalse(psutil.pid_exists(pid) and psutil.Process(pid).is_running()
                         and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE)

    def test_bad_command_fails_cleanly(self):
        e = self.engine()
        e.submit({"name": "nope", "cmd": ["definitely-not-a-program-xyz"]})
        self.run_all(e)
        self.assertIn("cannot start", jobs_by_name(e)["nope"].reason)


class Concurrency(EngineCase):
    def test_many_clients_submitting_at_once(self):
        """200 jobs from 8 threads at the same time; a resource with 3 units limits concurrency."""
        e = self.engine(slots=8, deadlock="avoid", resources={"tok": 3})
        errors = []

        def client():
            try:
                for _ in range(25):
                    e.submit({"cmd": [PY, "-c", "pass"], "needs": {"tok": 1}})
            except Exception as ex:                         # pragma: no cover
                errors.append(ex)

        threads = [threading.Thread(target=client) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.run_all(e, 120)
        self.assertEqual(sorted(e.jobs), list(range(1, 201)))
        self.assertTrue(all(j.state == "done" for j in e.jobs.values()))
        self.assertEqual(e.ledger.available, e.ledger.total)
        self.assertEqual(e.running, {})
        edges = sorted([(s["start"], 1) for s in e.timeline] + [(s["end"], -1) for s in e.timeline],
                       key=lambda x: (x[0], x[1]))
        level = peak = 0
        for _, d in edges:
            level += d
            peak = max(peak, level)
        self.assertLessEqual(peak, 3)                       # never more than 3 holders of 'tok'


CRASHER = textwrap.dedent("""
    import os, sys, time
    sys.path.insert(0, {root!r})
    from batchmaster.engine import Engine
    e = Engine({state!r}, slots=1, policy="fcfs", deadlock="avoid", resources={{"db": 1}})
    e.submit({{"name": "long", "cmd": {cmd!r}, "needs": {{"db": 1}}}})
    e.submit({{"name": "queued", "cmd": {cmd2!r}}})
    while not e.jobs[1].pid:
        time.sleep(0.02)
    time.sleep(0.6)                      # let the persister save the running state
    print(e.jobs[1].pid, flush=True)
    os._exit(1)                          # crash: no cleanup at all
""")


class Recovery(EngineCase):
    def test_restart_after_a_crash_recovers_the_queue(self):
        state = tempfile.mkdtemp(prefix="bm-crash-")
        cmd = [PY, os.path.join(ROOT, "demos", "work.py"), "--cpu", "1.2"]
        cmd2 = [PY, os.path.join(ROOT, "demos", "work.py"), "--cpu", "0.1"]
        script = CRASHER.format(root=ROOT, state=state, cmd=cmd, cmd2=cmd2)
        out = subprocess.run([PY, "-c", script], capture_output=True, text=True, timeout=30)
        orphan_pid = int(out.stdout.strip().splitlines()[-1])
        self.assertTrue(psutil.pid_exists(orphan_pid))          # the crashed server left its child running

        e = self.engine(state_dir=state)                        # restart from the saved state
        self.assertEqual(e.counters["orphans_killed"], 1)
        self.assertEqual(e.ledger.allocation, {1: {"db": 1}})   # 'long' still holds db
        self.run_all(e, 20)
        j = jobs_by_name(e)
        self.assertEqual((j["long"].state, j["queued"].state), ("done", "done"))
        self.assertEqual(e.ledger.available, e.ledger.total)
        self.assertEqual(e.config()["resources"]["db"], 1)      # configuration came back too
        time.sleep(0.2)
        self.assertFalse(psutil.pid_exists(orphan_pid) and psutil.Process(orphan_pid).is_running()
                         and psutil.Process(orphan_pid).status() != psutil.STATUS_ZOMBIE)

    def test_clean_stop_keeps_unfinished_jobs(self):
        state = tempfile.mkdtemp(prefix="bm-stop-")
        e = Engine(state, slots=1)
        e.submit({"name": "a", "cmd": work(3)})
        e.submit({"name": "b", "cmd": work(0.1)})
        time.sleep(0.5)
        e.stop()
        e2 = self.engine(state_dir=state)
        with e2.lock:                                     # both came back unfinished; a starts over
            self.assertEqual(sorted(j.name for j in e2.jobs.values() if not j.finished), ["a", "b"])
        self.run_all(e2, 20)
        self.assertEqual({j.state for j in e2.jobs.values()}, {"done"})


if __name__ == "__main__":
    unittest.main()
