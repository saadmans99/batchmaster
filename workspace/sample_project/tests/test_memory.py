"""Stage 4 tests: contiguous allocation, paging + TLB, page-table structures, segmentation.
Expected values are classic, well-known results."""
import os
import unittest

from toyos import SimulationError, run, scenario
from toyos.memory.allocators import ContiguousAllocator
from toyos.memory.paging import TLB, eat, log2, make_page_table, split, translate
from toyos.memory.segmentation import SegmentFault, SegmentTable
from toyos.metrics import summarize

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name):
    return scenario.load(os.path.join(ROOT, "scenarios", name + ".json"))


def mem(result):
    return result.extras["memory"]


def finished(result):
    return all(p.completion is not None for p in result.processes)


def scn(procs, cfg, sched="fcfs"):
    return {"scheduler": sched, "subsystems": {"memory": cfg},
            "processes": [{"pid": p[0], "program": p[1], "arrival": p[2] if len(p) > 2 else 0} for p in procs]}


class ContiguousAllocation(unittest.TestCase):
    HOLES = [(0, 100), (200, 500), (800, 200), (1100, 300), (1500, 600)]  # the classic 100K,500K,200K,300K,600K

    def place(self, fit):
        a = ContiguousAllocator(2100, fit, holes=self.HOLES)
        return [a.alloc(i, n) for i, n in enumerate((212, 417, 112, 426))]

    def test_first_fit_cannot_place_426(self):
        self.assertEqual(self.place("first"), [200, 1500, 412, None])

    def test_best_fit_places_all_four(self):
        self.assertEqual(self.place("best"), [1100, 200, 800, 1500])

    def test_worst_fit_cannot_place_426(self):
        self.assertEqual(self.place("worst"), [1500, 200, 1712, None])

    def test_free_merges_neighbouring_holes(self):
        a = ContiguousAllocator(1000)
        for k, n in (("A", 300), ("B", 300), ("C", 300)):
            a.alloc(k, n)
        a.free("A")
        a.free("C")
        self.assertEqual(a.holes, [[0, 300], [600, 400]])
        a.free("B")
        self.assertEqual(a.holes, [[0, 1000]])

    def test_external_fragmentation_and_compaction(self):
        a = ContiguousAllocator(1000)
        for k, n in (("A", 250), ("B", 150), ("C", 200), ("D", 100), ("E", 150)):
            a.alloc(k, n)
        a.free("B")
        a.free("D")
        st = a.stats()
        self.assertEqual((a.free_total, a.largest_hole, st["holes"]), (400, 150, 3))
        self.assertIsNone(a.alloc("F", 220))                       # 400 bytes free in total, but no hole fits
        self.assertEqual(st["external_fragmentation"], round(1 - 150 / 400, 4))
        moves = a.compact()
        self.assertEqual(a.holes, [[600, 400]])
        self.assertEqual(sorted(m[0] for m in moves), ["C", "E"])  # A is already at 0
        self.assertEqual(a.alloc("F", 220), 600)

    def test_bad_requests(self):
        a = ContiguousAllocator(100)
        a.alloc("A", 10)
        with self.assertRaises(ValueError):
            a.alloc("A", 5)
        with self.assertRaises(ValueError):
            a.alloc("B", 0)
        with self.assertRaises(ValueError):
            ContiguousAllocator(100, "next")


class PagingMath(unittest.TestCase):
    def test_classic_translation_32_byte_memory_4_byte_pages(self):
        table = [5, 6, 1, 2]
        self.assertEqual([translate(table, 4, a) for a in (0, 3, 4, 13)], [20, 23, 24, 9])
        self.assertEqual(split(13, 4), (3, 1))

    def test_effective_access_time(self):
        self.assertAlmostEqual(eat(0.8, 20, 100), 140)
        self.assertAlmostEqual(eat(0.98, 20, 100), 122)
        self.assertAlmostEqual(eat(0.5, 20, 100, table_refs=2), 0.5 * 120 + 0.5 * 320)

    def test_tlb_lru_vs_fifo(self):
        lru, fifo = TLB(2, "lru"), TLB(2, "fifo")
        for t in (lru, fifo):
            t.insert("a", 1)
            t.insert("b", 2)
            t.lookup("a")
            t.insert("c", 3)
        self.assertIsNone(lru.lookup("b"))     # b was least recently used
        self.assertIsNone(fifo.lookup("a"))    # a was first in
        self.assertEqual(lru.hits, 1)

    def test_log2_only_accepts_powers_of_two(self):
        self.assertEqual(log2(4096), 12)
        with self.assertRaises(ValueError):
            log2(1000)


class PageTableStructures(unittest.TestCase):
    KW = dict(va_bits=32, page_size=4096, entry_bytes=4, frames=1024)

    def test_flat_table_covers_the_whole_address_space(self):
        pt = make_page_table("single", **self.KW)
        pt.map("P", 0, 7)
        self.assertEqual(pt.size_bytes("P"), 4 * 1024 * 1024)      # 2**20 entries * 4 bytes

    def test_two_level_table_only_pays_for_what_is_used(self):
        pt = make_page_table("two_level", **self.KW)
        for page in (0, 1, 2):
            pt.map("P", page, page)
        self.assertEqual(pt.size_bytes("P"), (1024 + 1024) * 4)    # outer table + one inner table
        self.assertEqual(pt.lookup("P", 1), ((1, False), 2))       # two memory references per walk

    def test_hashed_and_inverted_lookup_costs(self):
        h = make_page_table("hashed", **self.KW)
        h.map("P", 5, 9)
        h.map("P", 21, 10)                                          # same bucket as 5 (mod 16)
        self.assertEqual(h.lookup("P", 5)[1], 1)
        self.assertEqual(h.lookup("P", 21)[1], 2)
        inv = make_page_table("inverted", **self.KW)
        inv.map("P", 3, 40)
        self.assertEqual(inv.lookup("P", 3), ((40, False), 41))     # linear search up to frame 40
        self.assertEqual(make_page_table("inverted_hash", **self.KW).lookup("P", 3)[1], 2)
        self.assertEqual(inv.size_bytes("P"), 1024 * 8)             # one entry per FRAME, not per page

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            make_page_table("trie", **self.KW)


class Segmentation(unittest.TestCase):
    def table(self):
        t = SegmentTable()
        for name, base, limit in ((0, 1400, 1000), (1, 6300, 400), (2, 4300, 400), (3, 3200, 1100), (4, 4700, 1000)):
            t.add(name, base, limit)
        return t

    def test_classic_example(self):
        t = self.table()
        self.assertEqual((t.translate(2, 53), t.translate(3, 852), t.translate(0, 999)), (4353, 4052, 2399))

    def test_trap_beyond_the_limit(self):
        with self.assertRaises(SegmentFault):
            self.table().translate(0, 1222)
        with self.assertRaises(SegmentFault):
            self.table().translate(9, 0)


class MemoryInTheKernel(unittest.TestCase):
    def test_compaction_removes_the_wait(self):
        a, b = run(load("frag_no_compaction")), run(load("frag_compaction"))
        self.assertTrue(finished(a) and finished(b))
        self.assertEqual((mem(a)["malloc_blocks"], mem(a)["compactions"]), (1, 0))
        self.assertEqual((mem(b)["malloc_blocks"], mem(b)["compactions"]), (0, 1))
        self.assertGreater(mem(b)["compaction_bytes"], 0)
        self.assertGreater(mem(a)["peak"]["external_fragmentation"], 0.5)

    def test_fit_strategies_really_differ_on_the_shared_workload(self):
        tat = {f: summarize(run(load(f"fit_{f}")))["avg_tat"] for f in ("first", "best", "worst")}
        self.assertEqual(len(set(round(v, 3) for v in tat.values())), 3)
        self.assertEqual(min(tat, key=tat.get), "best")

    def test_everything_is_freed_at_exit(self):
        for name in ("frag_no_compaction", "mem_wait", "segmentation_basic", "paging_tlb"):
            m = mem(run(load(name)))
            self.assertEqual(m.get("used", 0) if "used" in m else m["frames_used"], 0, name)

    def test_a_process_waits_for_memory_instead_of_failing(self):
        r = run(load("mem_wait"))
        self.assertTrue(finished(r))
        self.assertEqual(mem(r)["malloc_blocks"], 1)
        self.assertTrue(any(e.kind == "mem" and e.data["op"] == "block" and e.pid == "C" for e in r.events))

    def test_tlb_hit_ratio_and_measured_eat(self):
        m = mem(run(load("paging_tlb")))
        self.assertEqual((m["tlb"]["hits"], m["tlb"]["misses"]), (7, 13))
        self.assertAlmostEqual(m["measured_eat_ns"], eat(7 / 20, 20, 100), places=6)

    def test_bigger_tlb_means_more_hits(self):
        ratios = []
        for size in (0, 2, 4, 8):
            s = load("paging_tlb")
            s["subsystems"]["memory"]["tlb"]["size"] = size
            ratios.append(mem(run(s))["tlb"]["hit_ratio"])
        self.assertEqual(ratios, sorted(ratios))
        self.assertGreater(ratios[-1], ratios[0])

    def test_asid_avoids_flushes(self):
        flush, keep = load("paging_asid"), load("paging_asid")
        keep["subsystems"]["memory"]["tlb"]["asid"] = True
        a, b = mem(run(flush)), mem(run(keep))
        self.assertGreater(a["tlb"]["flushes"], 5)
        self.assertEqual(b["tlb"]["flushes"], 0)
        self.assertGreater(b["tlb"]["hits"], a["tlb"]["hits"])
        self.assertLess(b["measured_eat_ns"], a["measured_eat_ns"])

    def test_internal_fragmentation_is_the_unused_tail_of_the_last_page(self):
        m = mem(run(load("paging_internal_fragmentation")))
        self.assertEqual(m["peak"]["internal_fragmentation_bytes"], 512 - 100)   # P1: 100 bytes in one 512-byte page

    def test_protection_faults_kill_only_the_offender(self):
        r = run(load("paging_protection"))
        kills = {p.pid: p.ext.get("killed") for p in r.processes}
        self.assertIn("invalid page", kills["P1"])
        self.assertIn("read-only", kills["P2"])
        self.assertIsNone(kills["P3"])
        self.assertEqual(mem(r)["faults"], 2)

    def test_segmentation_limit_trap(self):
        r = run(load("segmentation_basic"))
        killed = [p.pid for p in r.processes if p.ext.get("killed")]
        self.assertEqual(killed, ["P1"])
        self.assertIn("limit 250", next(p for p in r.processes if p.pid == "P1").ext["killed"])

    def test_table_structure_changes_the_cost_of_a_tlb_miss(self):
        refs, sizes = {}, {}
        for kind in ("single", "two_level", "hashed", "inverted", "inverted_hash"):
            s = load("paging_tlb")
            s["subsystems"]["memory"].update({"table": kind, "va_bits": 32, "page_size": 256})
            m = mem(run(s))
            refs[kind], sizes[kind] = m["table_refs"], m["table_bytes"]
        misses = 13
        self.assertEqual(refs["single"], misses)
        self.assertEqual(refs["two_level"], 2 * misses)
        self.assertEqual(refs["inverted_hash"], 2 * misses)
        self.assertGreater(refs["inverted"], refs["two_level"])

    def test_errors(self):
        with self.assertRaises(SimulationError):
            run(scn([("P", "malloc 5000")], {"mode": "contiguous", "size": 1000}))
        with self.assertRaises(SimulationError):
            run(scn([("P", "malloc 10; malloc 10")], {"mode": "contiguous", "size": 1000}))
        with self.assertRaises(SimulationError):
            run({"scheduler": "fcfs", "processes": [{"pid": "P", "program": "malloc 10"}]})
        with self.assertRaises(ValueError):
            run(scn([("P", "cpu 1")], {"mode": "virtual"}))

    def test_access_without_memory_is_a_fault(self):
        r = run(scn([("P", "access 5")], {"mode": "contiguous", "size": 100}))
        self.assertIn("no memory", r.processes[0].ext["killed"])


if __name__ == "__main__":
    unittest.main()
