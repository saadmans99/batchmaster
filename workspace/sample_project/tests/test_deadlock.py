"""Stage 3 tests: deadlock characterization, avoidance, prevention, detection and recovery.
Expected values are classic, well-known results."""
import json
import os
import unittest

from toyos import SimulationError, run, scenario
from toyos.deadlock import algorithms as alg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name):
    return scenario.load(os.path.join(ROOT, "scenarios", name + ".json"))


def dl(result):
    return result.extras["deadlock"]


def finished(result):
    return all(p.completion is not None for p in result.processes)


def scn(procs, cfg, sched="fcfs"):
    return {"scheduler": sched, "subsystems": {"deadlock": cfg},
            "processes": [{"pid": p[0], "program": p[1], "arrival": p[2] if len(p) > 2 else 0} for p in procs]}


# ---- classic states -------------------------------------------------------------------------
V = lambda a, b, c: {"A": a, "B": b, "C": c}  # noqa: E731
BANKER_MAX = {"P0": V(7, 5, 3), "P1": V(3, 2, 2), "P2": V(9, 0, 2), "P3": V(2, 2, 2), "P4": V(4, 3, 3)}
BANKER_ALLOC = {"P0": V(0, 1, 0), "P1": V(2, 0, 0), "P2": V(3, 0, 2), "P3": V(2, 1, 1), "P4": V(0, 0, 2)}
DET_ALLOC = {"P0": V(0, 1, 0), "P1": V(2, 0, 0), "P2": V(3, 0, 3), "P3": V(2, 1, 1), "P4": V(0, 0, 2)}
DET_REQ = {"P0": V(0, 0, 0), "P1": V(2, 0, 2), "P2": V(0, 0, 0), "P3": V(1, 0, 0), "P4": V(0, 0, 2)}


class BankersAlgorithm(unittest.TestCase):
    def test_initial_state_is_safe_with_the_classic_sequence(self):
        safe, seq, steps = alg.safety(V(3, 3, 2), BANKER_MAX, BANKER_ALLOC)
        self.assertTrue(safe)
        self.assertEqual(seq, ["P1", "P3", "P4", "P0", "P2"])
        self.assertEqual(steps[0], {"process": "P1", "work": V(5, 3, 2)})
        self.assertEqual(steps[-1]["work"], V(10, 5, 7))  # everything returned at the end

    def test_p1_requests_1_0_2_is_granted(self):
        r = alg.check_request(V(3, 3, 2), BANKER_MAX, BANKER_ALLOC, "P1", V(1, 0, 2))
        self.assertEqual(r["result"], "grant")
        self.assertEqual(r["sequence"], ["P1", "P3", "P4", "P0", "P2"])

    def test_after_that_p4_must_wait_and_p0_is_unsafe(self):
        alloc = {**BANKER_ALLOC, "P1": V(3, 0, 2)}
        avail = V(2, 3, 0)
        self.assertEqual(alg.check_request(avail, BANKER_MAX, alloc, "P4", V(3, 3, 0)),
                         {"result": "wait", "reason": "unavailable"})
        self.assertEqual(alg.check_request(avail, BANKER_MAX, alloc, "P0", V(0, 2, 0)),
                         {"result": "wait", "reason": "unsafe"})

    def test_request_over_declared_maximum_is_an_error(self):
        self.assertEqual(alg.check_request(V(3, 3, 2), BANKER_MAX, BANKER_ALLOC, "P1", V(4, 0, 0))["result"], "error")

    def test_an_unsafe_state_is_recognised(self):
        # the classic state after P1's (1,0,2) was granted, then P0 takes (0,2,0): nobody can finish
        alloc = {**BANKER_ALLOC, "P1": V(3, 0, 2), "P0": V(0, 3, 0)}
        safe, seq, _ = alg.safety(V(2, 1, 0), BANKER_MAX, alloc)
        self.assertFalse(safe)
        self.assertEqual(seq, [])


class DetectionAlgorithm(unittest.TestCase):
    AVAIL = V(0, 0, 0)

    def test_no_deadlock_in_the_classic_first_state(self):
        self.assertEqual(alg.detect(self.AVAIL, DET_ALLOC, DET_REQ), [])

    def test_p2_requesting_one_more_c_deadlocks_p1_to_p4(self):
        req = {**DET_REQ, "P2": V(0, 0, 1)}
        self.assertEqual(alg.detect(self.AVAIL, DET_ALLOC, req), ["P1", "P2", "P3", "P4"])


class Graphs(unittest.TestCase):
    def test_find_cycle(self):
        self.assertEqual(alg.find_cycle({"a": {"b"}, "b": {"c"}, "c": {"a"}}), ["a", "b", "c", "a"])
        self.assertIsNone(alg.find_cycle({"a": {"b"}, "b": {"c"}, "c": set()}))

    def test_wait_for_graph_of_two_processes(self):
        g = alg.wait_for_graph({"P1": {"A": 1}, "P2": {"B": 1}}, {"P1": {"B": 1}, "P2": {"A": 1}})
        self.assertEqual(g, {"P1": {"P2"}, "P2": {"P1"}})

    def test_cycle_in_the_rag_is_not_always_a_deadlock(self):
        alloc = {"P1": {"R": 1}, "P2": {"S": 1}, "P3": {"R": 1}}
        req = {"P1": {"S": 1}, "P2": {"R": 1}}
        self.assertIsNotNone(alg.find_cycle(alg.rag_graph(alloc, req)))        # cycle P1-S-P2-R-P1 exists...
        self.assertEqual(alg.detect({"R": 0, "S": 0}, alloc, req), [])          # ...but P3 will release R

    def test_rag_edges(self):
        e = alg.rag_edges({"P1": {"A": 1}}, {"P1": {"B": 2}})
        self.assertIn({"kind": "request", "from": "P1", "to": "B", "n": 2}, e)
        self.assertIn({"kind": "assign", "from": "A", "to": "P1", "n": 1}, e)


class CharacterizationAndAvoidance(unittest.TestCase):
    def test_opposite_order_deadlocks_and_reports_the_cycle(self):
        r = run(load("deadlock_two_process"))
        self.assertIsNotNone(r.deadlock)
        self.assertEqual(set(dl(r)["wait_for_cycle"]), {"P1", "P2"})
        self.assertEqual(len(dl(r)["rag"]), 4)

    def test_banker_avoids_it_for_every_schedule(self):
        for sched in ("fcfs", "rr:quantum=1", "rr:quantum=2", "rr:quantum=3", "srtf"):
            r = run(load("deadlock_banker_avoids"), sched)
            self.assertIsNone(r.deadlock, sched)
            self.assertTrue(finished(r), sched)

    def test_banker_example_scenario_keeps_every_state_safe(self):
        r = run(load("banker_example"))
        self.assertTrue(finished(r))
        allocs = [e for e in r.events if e.kind == "res" and e.data["op"] == "alloc"]
        self.assertTrue(allocs and all(e.data["safe"] for e in allocs))
        denied = [e for e in r.events if e.kind == "res" and e.data["op"] == "banker"]
        self.assertEqual([e.pid for e in denied], ["P0"])  # (0,2,0) held back as unsafe, as in the classic example
        self.assertEqual(dl(r)["banker_denials"], 1)
        p1 = next(e for e in allocs if e.pid == "P1")
        self.assertEqual(p1.data["n"], {"A": 1, "C": 2})   # (1,0,2) granted immediately

    def test_banker_rejects_a_request_over_the_declared_claim(self):
        with self.assertRaises(SimulationError):
            run(scn([("P1", "request A 2")], {"resources": {"A": 5}, "mode": "banker", "max": {"P1": {"A": 1}}}))

    def test_banker_needs_declared_claims(self):
        with self.assertRaises(SimulationError):
            run(scn([("P1", "request A 1")], {"resources": {"A": 5}, "mode": "banker"}))


class Detection(unittest.TestCase):
    def test_finds_p1_to_p4_like_the_classic_and_the_run_stalls(self):
        r = run(load("detect_example"))
        found = [d["processes"] for d in dl(r)["detections"]]
        self.assertEqual(found, [["P1", "P2", "P3", "P4"]])
        self.assertIsNotNone(r.deadlock)
        self.assertNotIn("P0", {b["pid"] for b in r.deadlock["blocked"]})  # P0 finished normally

    def test_cycle_without_deadlock_is_not_reported_and_everyone_finishes(self):
        r = run(load("cycle_but_no_deadlock"))
        checks = [e for e in r.events if e.kind == "detection"]
        self.assertTrue(any(e.data["rag_cycle"] and e.data["deadlocked"] == [] for e in checks))
        self.assertEqual(dl(r)["detections"], [])
        self.assertIsNone(r.deadlock)
        self.assertTrue(finished(r))

    def test_interval_detection_runs_on_the_clock(self):
        s = load("detect_terminate")
        s["subsystems"]["deadlock"]["detect"] = 4
        r = run(s)
        self.assertTrue(finished(r))
        self.assertEqual([d["t"] % 4 for d in dl(r)["detections"]], [0])


class Recovery(unittest.TestCase):
    def test_terminate_kills_one_cheapest_victim_only(self):
        r = run(load("detect_terminate"))
        self.assertEqual(dl(r)["killed"], ["P1"])
        self.assertTrue(finished(r))
        self.assertEqual([p.pid for p in r.processes if p.ext.get("killed")], ["P1"])

    def test_terminate_all_kills_every_deadlocked_process(self):
        r = run(load("detect_terminate_all"))
        self.assertEqual(dl(r)["killed"], ["P1", "P2", "P3", "P4"])
        self.assertIsNone(next(p for p in r.processes if p.pid == "P0").ext.get("killed"))
        self.assertTrue(finished(r))

    def test_rollback_kills_nobody_and_everyone_still_finishes(self):
        r = run(load("detect_rollback"))
        self.assertEqual(dl(r)["killed"], [])
        self.assertGreaterEqual(sum(dl(r)["rollbacks"].values()), 1)
        self.assertTrue(any(e.kind == "restart" for e in r.events))
        self.assertTrue(finished(r))
        self.assertTrue(all(not p.ext.get("killed") for p in r.processes))

    def test_dining_philosophers_rescued_by_rollback(self):
        r = run(load("dining_res_rollback"))
        self.assertTrue(finished(r))
        self.assertEqual(dl(r)["detections"][0]["processes"], [f"Ph{i}" for i in range(5)])


class Prevention(unittest.TestCase):
    def test_naive_philosophers_deadlock_with_a_five_cycle(self):
        r = run(load("dining_res_deadlock"))
        self.assertIsNotNone(r.deadlock)
        self.assertEqual(len(dl(r)["wait_for_cycle"]), 6)  # Ph0 -> ... -> Ph4 -> Ph0

    def test_resource_ordering_removes_circular_wait(self):
        for q in (1, 2, 3, 5):
            r = run(load("dining_res_ordered"), f"rr:quantum={q}")
            self.assertIsNone(r.deadlock, q)
            self.assertTrue(finished(r), q)

    def test_ordering_is_enforced_by_the_kernel(self):
        s = load("dining_res_deadlock")           # Ph4 asks for f4 and then f0: out of order
        s["subsystems"]["deadlock"]["order"] = [f"f{i}" for i in range(5)]
        with self.assertRaises(SimulationError):
            run(s)

    def test_atomic_request_removes_hold_and_wait(self):
        for q in (1, 2, 3, 5):
            r = run(load("dining_res_request_all"), f"rr:quantum={q}")
            self.assertIsNone(r.deadlock, q)
            self.assertTrue(finished(r), q)


class ResourceRules(unittest.TestCase):
    def test_resources_are_released_when_a_process_exits(self):
        r = run(scn([("P1", "request A 1; cpu 2"), ("P2", "request A 1; cpu 1", 1)], {"resources": {"A": 1}}))
        self.assertTrue(finished(r))
        self.assertIsNone(r.deadlock)

    def test_request_for_more_than_exists_is_an_error(self):
        with self.assertRaises(SimulationError):
            run(scn([("P1", "request A 3")], {"resources": {"A": 2}}))

    def test_unknown_resource_and_over_release_are_errors(self):
        with self.assertRaises(SimulationError):
            run(scn([("P1", "request Z 1")], {"resources": {"A": 2}}))
        with self.assertRaises(SimulationError):
            run(scn([("P1", "request A 1; release A 2")], {"resources": {"A": 2}}))

    def test_resource_instructions_need_the_subsystem(self):
        with self.assertRaises(SimulationError):
            run({"scheduler": "fcfs", "processes": [{"pid": "P1", "program": "request A 1"}]})

    def test_waiters_are_served_in_arrival_order(self):
        r = run(scn([("H", "request A 2; cpu 4; release_all"), ("W1", "request A 1; cpu 1", 1), ("W2", "request A 1; cpu 1", 2)],
                    {"resources": {"A": 2}}))
        granted = [e.pid for e in r.events if e.kind == "res" and e.data["op"] == "alloc"]
        self.assertEqual(granted, ["H", "W1", "W2"])


class Platform(unittest.TestCase):
    def test_results_serialize_and_are_deterministic(self):
        a, b = run(load("detect_rollback")).to_dict(), run(load("detect_rollback")).to_dict()
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_stage_1_and_2_scenarios_still_work_with_the_new_kernel_hooks(self):
        self.assertTrue(finished(run(load("race_fixed_mutex"))))
        self.assertIsNotNone(run(load("dining_naive_deadlock")).deadlock)  # sync-level deadlock still reported


if __name__ == "__main__":
    unittest.main()
