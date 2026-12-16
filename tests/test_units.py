"""Pure logic without processes: job validation, policies, the resource ledger, dependencies, storage."""
import json
import os
import tempfile
import unittest

from batchmaster.deps import resolve_batch
from batchmaster.model import Job, Stage, make_job, peak_claim
from batchmaster.policies import BurstPredictor, make_policy, parse_spec
from batchmaster.resources import ResourceLedger
from batchmaster.store import Store


def J(i, name=None, priority=5, estimate=None):
    return Job(id=i, name=name or f"j{i}", stages=[Stage("x")], priority=priority, estimate=estimate)


class JobSpecs(unittest.TestCase):
    def test_simple_job(self):
        j = make_job({"cmd": "python x.py", "priority": 2, "needs": {"gpu": 1}, "mem_mb": 100}, 7, 0.0)
        self.assertEqual((j.id, j.name, j.priority), (7, "python", 2))
        self.assertEqual(j.stages[0].acquire, {"gpu": 1, "ram_mb": 100})
        self.assertEqual(j.claim, {"gpu": 1, "ram_mb": 100})

    def test_claim_is_the_peak_held_at_once(self):
        stages = [Stage("a", {"db": 1}), Stage("b", {"gpu": 1}, {"db": 1}), Stage("c", {"db": 1})]
        self.assertEqual(peak_claim(stages), {"db": 1, "gpu": 1})

    def test_bad_specs_are_rejected(self):
        bad = [{}, {"cmd": "x", "stages": []}, {"cmd": ""}, {"cmd": "x", "priority": "high"},
               {"cmd": "x", "retries": -1}, {"cmd": "x", "needs": {"gpu": -1}}, {"cmd": "x", "colour": 1},
               {"stages": [{"cmd": "a", "release": {"db": 1}}]}, {"cmd": "x", "needs": {"ram_mb": 5}},
               {"cmd": "x", "needs": {"gpu": 2}, "claim": {"gpu": 1}}, {"cmd": "x", "after": ["a"]}]
        for spec in bad:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                make_job(spec, 1, 0.0)

    def test_round_trip_through_json(self):
        j = make_job({"name": "n", "stages": [{"cmd": ["a", "b"], "acquire": {"db": 1}}]}, 3, 1.0)
        j.set_state("ready", 2.0)
        k = Job.from_dict(json.loads(json.dumps(j.to_dict())))
        self.assertEqual(k.to_dict(), j.to_dict())

    def test_time_accounting(self):
        j = J(1)
        j.state_since = 0.0
        j.set_state("ready", 1.0)
        j.set_state("running", 4.0)
        self.assertEqual(j.time_in("ready", 10.0), 3.0)
        self.assertEqual(j.time_in("running", 10.0), 6.0)


class Policies(unittest.TestCase):
    def drain(self, pol, now=0.0):
        out = []
        while (j := pol.pick(now)) is not None:
            out.append(j.name)
        return out

    def test_spec_parsing(self):
        self.assertEqual(parse_spec("priority:preemptive=1,aging=2.5"), ("priority", {"preemptive": 1, "aging": 2.5}))
        self.assertEqual(make_policy("mlfq:quanta=0.5/1").quanta, [0.5, 1.0])
        self.assertEqual(make_policy("rr:quantum=1.5").describe(), "rr:quantum=1.5")
        with self.assertRaises(KeyError):
            make_policy("lottery")
        with self.assertRaises(ValueError):
            make_policy("rr:speed=2")

    def test_fcfs_keeps_arrival_order(self):
        p = make_policy("fcfs")
        for i in (1, 2, 3):
            p.add(J(i), 0, "new")
        self.assertEqual(self.drain(p), ["j1", "j2", "j3"])

    def test_sjf_picks_the_shortest_estimate_and_falls_back_to_predictions(self):
        p = make_policy("sjf")
        a, b, c = J(1, estimate=5), J(2, estimate=1), J(3)
        c.predicted = 3
        for j in (a, b, c):
            p.add(j, 0, "new")
        self.assertEqual(self.drain(p), ["j2", "j3", "j1"])

    def test_priority_with_aging_lets_old_jobs_overtake(self):
        p = make_policy("priority:aging=2")
        old, new = J(1, priority=6), J(2, priority=2)
        p.add(old, 0.0, "new")
        p.add(new, 9.0, "new")                       # old has waited 9 s: 4 steps better -> 6 - 4 = 2, and it came first
        self.assertEqual(self.drain(p, 9.0), ["j1", "j2"])

    def test_preemptive_priority_wants_to_preempt_a_worse_running_job(self):
        p = make_policy("priority:preemptive=1")
        running = J(1, priority=5)
        p.add(J(2, priority=1), 0, "new")
        self.assertTrue(p.should_preempt(running, 0))
        self.assertFalse(make_policy("priority").should_preempt(running, 0))

    def test_round_robin_rotates(self):
        p = make_policy("rr:quantum=1")
        a, b = J(1), J(2)
        p.add(a, 0, "new")
        p.add(b, 0, "new")
        first = p.pick(0)
        p.add(first, 1, "quantum")
        self.assertEqual(self.drain(p), ["j2", "j1"])
        self.assertEqual(p.time_slice(a), 1)

    def test_mlfq_demotes_on_quantum_and_prefers_higher_levels(self):
        p = make_policy("mlfq:quanta=1/2")
        a, b = J(1), J(2)
        p.add(a, 0, "new")
        self.assertIs(p.pick(0), a)
        p.add(a, 1, "quantum")                       # used its whole quantum -> level 1
        p.add(b, 1, "new")                           # new job -> level 0
        self.assertEqual((p.level(a), p.level(b)), (1, 0))
        self.assertTrue(p.should_preempt(a, 1))
        self.assertEqual(self.drain(p), ["j2", "j1"])
        self.assertEqual((p.time_slice(a), p.time_slice(b)), (2.0, 1.0))
        a.ext["mlfq_level"] = 2
        self.assertIsNone(p.time_slice(a))           # last level is first come, first served

    def test_remove_and_ready_order(self):
        for spec in ("fcfs", "sjf", "priority", "rr", "mlfq", "srtf"):
            p = make_policy(spec)
            jobs = [J(i, estimate=i, priority=i) for i in (3, 1, 2)]
            for j in jobs:
                p.add(j, 0, "new")
            self.assertTrue(p.remove(jobs[0]))
            self.assertFalse(p.remove(jobs[0]))
            self.assertEqual(len(p.ready(0)), 2, spec)

    def test_exponential_average(self):
        bp = BurstPredictor(alpha=0.5)
        self.assertIsNone(bp.predict("x"))
        bp.observe("x", 6)
        bp.observe("x", 4)
        bp.observe("x", 6)
        self.assertEqual(bp.predict("x"), 5.5)       # 6 -> 0.5*4+0.5*6=5 -> 0.5*6+0.5*5=5.5


class Ledger(unittest.TestCase):
    def test_none_mode_grants_whatever_is_free(self):
        led = ResourceLedger({"db": 1, "gpu": 1}, "none")
        led.admit(1, {"db": 1, "gpu": 1})
        led.admit(2, {"db": 1, "gpu": 1})
        self.assertEqual(led.request(1, {"db": 1})["result"], "grant")
        self.assertEqual(led.request(2, {"gpu": 1})["result"], "grant")
        self.assertEqual(led.request(1, {"gpu": 1})["result"], "wait")
        self.assertEqual(led.request(2, {"db": 1})["result"], "wait")
        d = led.detect()
        self.assertEqual(sorted(d["deadlocked"]), [1, 2])
        self.assertEqual(len(d["cycle"]), 3)

    def test_avoid_mode_refuses_the_unsafe_grant(self):
        led = ResourceLedger({"db": 1, "gpu": 1}, "avoid")
        led.admit(1, {"db": 1, "gpu": 1})
        led.admit(2, {"db": 1, "gpu": 1})
        self.assertEqual(led.request(1, {"db": 1})["result"], "grant")
        self.assertEqual(led.request(2, {"gpu": 1}), {"result": "wait", "reason": "unsafe"})
        self.assertTrue(led.is_safe())

    def test_claims_and_totals_are_enforced(self):
        led = ResourceLedger({"gpu": 1}, "avoid")
        with self.assertRaises(ValueError):
            led.admit(1, {"gpu": 2})
        with self.assertRaises(ValueError):
            led.admit(1, {"tpu": 1})
        led.admit(1, {"gpu": 1})
        self.assertEqual(led.request(1, {"gpu": 1})["result"], "grant")
        self.assertEqual(led.request(1, {"gpu": 1})["result"], "error")   # over its claim

    def test_release_and_forget_return_everything(self):
        led = ResourceLedger({"a": 3, "b": 2}, "none")
        led.admit(1, {"a": 3, "b": 2})
        led.request(1, {"a": 2, "b": 1})
        self.assertEqual(led.release(1, {"a": 1}), {"a": 1})
        self.assertEqual(led.forget(1), {"a": 1, "b": 1})
        self.assertEqual(led.available, {"a": 3, "b": 2})
        self.assertEqual(led.allocation, {})


class Dependencies(unittest.TestCase):
    def test_batch_is_ordered_so_dependencies_come_first(self):
        specs = [{"name": "c", "after": ["a", "b"], "cmd": "x"}, {"name": "a", "cmd": "x"},
                 {"name": "b", "after": ["a"], "cmd": "x"}]
        self.assertEqual([s["name"] for s, _, _ in resolve_batch(specs, set())], ["a", "b", "c"])

    def test_cycles_and_unknown_names_are_rejected(self):
        cyc = [{"name": "a", "after": ["c"], "cmd": "x"}, {"name": "b", "after": ["a"], "cmd": "x"},
               {"name": "c", "after": ["b"], "cmd": "x"}]
        with self.assertRaisesRegex(ValueError, "cycle: a -> c -> b -> a"):
            resolve_batch(cyc, set())
        with self.assertRaisesRegex(ValueError, "unknown job 'zzz'"):
            resolve_batch([{"name": "a", "after": ["zzz"], "cmd": "x"}], set())
        with self.assertRaisesRegex(ValueError, "unknown job id 9"):
            resolve_batch([{"name": "a", "after": [9], "cmd": "x"}], {1, 2})


class Storage(unittest.TestCase):
    def test_atomic_save_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            s = Store(d)
            self.assertIsNone(s.load())
            s.save({"x": 1})
            s.save({"x": 2})
            self.assertEqual(s.load(), {"x": 2})
            self.assertFalse(os.path.exists(s.path + ".tmp"))

    def test_corrupt_state_is_moved_aside(self):
        with tempfile.TemporaryDirectory() as d:
            s = Store(d)
            with open(s.path, "w") as f:
                f.write("{not json")
            with self.assertRaises(RuntimeError):
                s.load()
            self.assertFalse(os.path.exists(s.path))


if __name__ == "__main__":
    unittest.main()
