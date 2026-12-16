"""Deadlock algorithms (pure functions) checked against classic, well-known examples."""
import unittest

from batchmaster.deadlock import algorithms as alg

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
        self.assertEqual(steps[-1]["work"], V(10, 5, 7))

    def test_p1_requests_1_0_2_is_granted(self):
        r = alg.check_request(V(3, 3, 2), BANKER_MAX, BANKER_ALLOC, "P1", V(1, 0, 2))
        self.assertEqual(r["result"], "grant")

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
        alloc = {**BANKER_ALLOC, "P1": V(3, 0, 2), "P0": V(0, 3, 0)}
        safe, seq, _ = alg.safety(V(2, 1, 0), BANKER_MAX, alloc)
        self.assertFalse(safe)
        self.assertEqual(seq, [])


class DetectionAlgorithm(unittest.TestCase):
    def test_no_deadlock_in_the_classic_first_state(self):
        self.assertEqual(alg.detect(V(0, 0, 0), DET_ALLOC, DET_REQ), [])

    def test_p2_requesting_one_more_c_deadlocks_p1_to_p4(self):
        req = {**DET_REQ, "P2": V(0, 0, 1)}
        self.assertEqual(alg.detect(V(0, 0, 0), DET_ALLOC, req), ["P1", "P2", "P3", "P4"])


class Graphs(unittest.TestCase):
    def test_find_cycle(self):
        self.assertEqual(alg.find_cycle({"a": {"b"}, "b": {"c"}, "c": {"a"}}), ["a", "b", "c", "a"])
        self.assertIsNone(alg.find_cycle({"a": {"b"}, "b": {"c"}, "c": set()}))

    def test_wait_for_graph_of_two_jobs(self):
        g = alg.wait_for_graph({"P1": {"A": 1}, "P2": {"B": 1}}, {"P1": {"B": 1}, "P2": {"A": 1}})
        self.assertEqual(g, {"P1": {"P2"}, "P2": {"P1"}})

    def test_cycle_in_the_allocation_graph_is_not_always_a_deadlock(self):
        alloc = {"P1": {"R": 1}, "P2": {"S": 1}, "P3": {"R": 1}}
        req = {"P1": {"S": 1}, "P2": {"R": 1}}
        self.assertIsNotNone(alg.find_cycle(alg.rag_graph(alloc, req)))
        self.assertEqual(alg.detect({"R": 0, "S": 0}, alloc, req), [])   # P3 will release R


if __name__ == "__main__":
    unittest.main()
