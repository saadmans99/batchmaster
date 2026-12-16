"""Stage 5 tests: demand paging, page replacement, thrashing, buddy system.
Expected values are classic, well-known results."""
import os
import unittest

from toyos import SimulationError, run, scenario
from toyos.metrics import summarize
from toyos.vm.buddy import BuddyAllocator
from toyos.vm.replacement import make_policy, simulate, working_set_sizes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLASSIC = [7, 0, 1, 2, 0, 3, 0, 4, 2, 3, 0, 3, 2, 1, 2, 0, 1, 7, 0, 1]
BELADY = [1, 2, 3, 4, 1, 2, 5, 1, 2, 3, 4, 5]


def load(name):
    return scenario.load(os.path.join(ROOT, "scenarios", name + ".json"))


def vm(result):
    return result.extras["vm"]


def finished(result):
    return all(p.completion is not None for p in result.processes)


def faults(algo, refs, frames):
    return simulate(refs, frames, algo)["faults"]


class ReplacementAlgorithms(unittest.TestCase):
    def test_classic_reference_string(self):
        self.assertEqual((faults("fifo", CLASSIC, 3), faults("lru", CLASSIC, 3), faults("opt", CLASSIC, 3)), (15, 12, 9))

    def test_opt_is_never_beaten(self):
        for algo in ("fifo", "lru", "clock", "lfu", "mfu"):
            for frames in (2, 3, 4, 5):
                self.assertLessEqual(faults("opt", CLASSIC, frames), faults(algo, CLASSIC, frames), (algo, frames))

    def test_beladys_anomaly_for_fifo(self):
        self.assertEqual([faults("fifo", BELADY, f) for f in (1, 2, 3, 4, 5)], [12, 12, 9, 10, 5])

    def test_stack_algorithms_never_get_worse_with_more_frames(self):
        for algo in ("lru", "opt"):
            seq = [faults(algo, BELADY, f) for f in range(1, 7)]
            self.assertEqual(seq, sorted(seq, reverse=True), algo)

    def test_step_table_matches_the_classic_picture(self):
        steps = simulate(CLASSIC, 3, "fifo")["steps"]
        self.assertEqual(steps[2]["frames"], [7, 0, 1])
        self.assertTrue(steps[3]["fault"] and steps[3]["victim"] == 7 and steps[3]["frames"] == [2, 0, 1])
        self.assertFalse(steps[4]["fault"])                       # page 0 is already resident

    def test_second_chance_clock(self):
        def evictions(refs):
            return [s["victim"] for s in simulate(refs, 3, "clock")["steps"] if s["victim"] is not None]
        self.assertEqual(evictions([1, 2, 3, 4, 5]), [1, 2])
        self.assertEqual(evictions([1, 2, 3, 4, 2, 5]), [1, 3])    # page 2 was referenced again: it gets a second chance

    def test_lfu_and_mfu_choose_opposite_ends(self):
        lfu = [s["victim"] for s in simulate([1, 1, 1, 2, 2, 3, 4], 3, "lfu")["steps"] if s["victim"]]
        mfu = [s["victim"] for s in simulate([1, 1, 1, 2, 2, 3, 4], 3, "mfu")["steps"] if s["victim"]]
        self.assertEqual((lfu, mfu), ([3], [1]))

    def test_working_set_sizes(self):
        self.assertEqual(working_set_sizes([1, 2, 1, 3, 4, 4, 4], 3), [2, 3, 3, 2, 1])

    def test_unknown_policy(self):
        with self.assertRaises(KeyError):
            make_policy("random")


class BuddySystem(unittest.TestCase):
    def test_21k_request_gets_a_32k_block(self):
        b = BuddyAllocator(256)
        r = b.alloc("A", 21)
        self.assertEqual((r["start"], r["block"]), (0, 32))
        self.assertEqual(r["splits"], [(256, 0), (128, 0), (64, 0)])
        self.assertEqual(b.internal_fragmentation, 11)

    def test_buddies_merge_back_into_the_whole_block(self):
        b = BuddyAllocator(256)
        b.alloc("A", 21)
        b.alloc("B", 30)
        b.alloc("C", 60)
        b.release("A")
        self.assertNotIn(256, b.free)
        for k in ("B", "C"):
            b.release(k)
        self.assertEqual(b.free, {256: [0]})

    def test_too_big_and_bad_size(self):
        self.assertIsNone(BuddyAllocator(64).alloc("X", 65))
        with self.assertRaises(ValueError):
            BuddyAllocator(100)


class DemandPagingInTheKernel(unittest.TestCase):
    def test_kernel_fault_counts_equal_the_pure_simulation_for_every_algorithm(self):
        for algo in ("fifo", "lru", "opt", "clock", "lfu", "mfu"):
            s = load("vm_fifo")
            s["subsystems"]["vm"]["replacement"] = algo
            self.assertEqual(vm(run(s))["faults"], faults(algo, CLASSIC, 3), algo)

    def test_belady_in_the_kernel(self):
        self.assertEqual((vm(run(load("vm_belady_3")))["faults"], vm(run(load("vm_belady_4")))["faults"]), (9, 10))

    def test_a_page_fault_blocks_the_process_for_the_swap_time(self):
        r = run(load("vm_opt"))
        self.assertTrue(finished(r))
        self.assertTrue(any(e.kind == "io_request" and e.data["device"] == "swap" for e in r.events))
        self.assertEqual(sum(1 for e in r.events if e.kind == "vm" and e.data["op"] == "access" and e.data["fault"]), 9)

    def test_effective_access_time_formula(self):
        v = vm(run(load("vm_lru")))
        pf = v["faults"] / v["accesses"]
        self.assertAlmostEqual(v["effective_access_ns"], (1 - pf) * 100 + pf * 8_000_000, places=0)

    def test_thrashing_collapses_cpu_utilization(self):
        ok, bad = run(load("vm_thrash_3")), run(load("vm_thrash_6"))
        self.assertEqual(vm(bad)["fault_rate"], 1.0)
        self.assertLess(vm(ok)["fault_rate"], 0.2)
        self.assertLess(summarize(bad)["cpu_utilization"], 0.2)
        self.assertGreater(summarize(ok)["cpu_utilization"], 0.5)
        self.assertGreater(summarize(bad)["end_time"], 5 * summarize(ok)["end_time"])

    def test_working_set_is_measured(self):
        self.assertEqual(vm(run(load("vm_thrash_3")))["working_set"]["P1"]["max"], 6)

    def test_global_replacement_beats_local_when_demands_differ(self):
        loc, glo = vm(run(load("vm_local"))), vm(run(load("vm_global")))
        self.assertEqual(loc["per_process"]["P1"]["faults"], 60)
        self.assertLess(glo["faults"], loc["faults"] / 3)

    def test_proportional_allocation_beats_equal_here(self):
        eq, pr = run(load("vm_alloc_equal")), run(load("vm_alloc_proportional"))
        self.assertEqual(vm(pr)["quota"], {"Big": 8, "Small": 2})
        self.assertEqual(vm(eq)["quota"], {"Big": 5, "Small": 5})
        self.assertLess(vm(pr)["faults"], vm(eq)["faults"])
        self.assertLess(pr.end_time, eq.end_time)

    def test_modified_pages_cost_a_write_back(self):
        rd, wr = run(load("vm_dirty_read")), run(load("vm_dirty_write"))
        self.assertEqual((vm(rd)["writebacks"], vm(wr)["writebacks"]), (0, 22))
        self.assertGreater(wr.end_time, rd.end_time)

    def test_invalid_address_kills_the_process(self):
        s = load("vm_lru")
        s["processes"][0]["program"] = "malloc 512; access 0; access 9999; access 256"
        r = run(s)
        self.assertIn("invalid page", r.processes[0].ext["killed"])
        self.assertEqual(vm(r)["accesses"], 1)

    def test_frames_are_released_at_exit(self):
        s = load("vm_thrash_3")
        k = scenario.build_kernel(s)
        k.run()
        v = k.subsystems["vm"]
        self.assertEqual((len(v.resident), len(v.free_frames)), (0, 24))

    def test_global_stress_with_tiny_memory_never_evicts_a_loading_page(self):
        import random
        rnd = random.Random(3)
        procs = [{"pid": f"P{i}", "program": "malloc 2048; " + "; ".join(f"access {rnd.randrange(8) * 256}" for _ in range(40))}
                 for i in range(4)]
        for algo in ("fifo", "lru", "clock", "lfu", "mfu"):
            s = {"scheduler": {"name": "rr", "quantum": 1}, "processes": procs,
                 "subsystems": {"vm": {"size": 4 * 256, "page_size": 256, "replacement": algo, "scope": "global", "fault_ticks": 5}}}
            self.assertTrue(finished(run(s)), algo)

    def test_configuration_errors(self):
        s = load("vm_lru")
        with self.assertRaises(ValueError):
            run({**s, "subsystems": {"vm": {"size": 1024, "replacement": "random"}}})
        with self.assertRaises(ValueError):
            run({**s, "subsystems": {"vm": {"size": 1024, "replacement": "opt", "scope": "global"}}})
        two = {"scheduler": "fcfs", "subsystems": {"vm": {"size": 1024, "page_size": 256, "allocation": "fixed", "frames_per_process": 3}},
               "processes": [{"pid": "A", "program": "malloc 100"}, {"pid": "B", "program": "malloc 100"}]}
        with self.assertRaises(SimulationError):
            run(two)


if __name__ == "__main__":
    unittest.main()
