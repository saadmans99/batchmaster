"""Stage 6 tests: disk scheduling, RAID, file-system allocation, directories, protection."""
import os
import unittest

from toyos import SimulationError, run, scenario
from toyos.fs.filesystem import FileSystem, FsError
from toyos.storage.policies import schedule
from toyos.storage.raid import DiskFailure, Raid, raid_info

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE = [98, 183, 37, 122, 14, 124, 65, 67]
ROOTU = ("root", [])


def load(name):
    return scenario.load(os.path.join(ROOT, "scenarios", name + ".json"))


def ct(r, pid):
    return next(p.completion for p in r.processes if p.pid == pid)


class DiskPolicies(unittest.TestCase):
    def mv(self, pol, d="up"):
        return schedule(QUEUE, 53, pol, 200, d)

    def test_classic_head_movement(self):
        self.assertEqual(self.mv("fcfs")["movement"], 640)
        self.assertEqual(self.mv("sstf")["movement"], 236)
        self.assertEqual(self.mv("sstf")["order"], [65, 67, 37, 14, 98, 122, 124, 183])
        self.assertEqual(self.mv("scan", "down")["movement"], 236)       # 53 -> 0 -> 183
        self.assertEqual(self.mv("scan", "up")["movement"], 331)         # 53 -> 199 -> 14
        self.assertEqual(self.mv("cscan")["movement"], 382)              # 53 -> 199, jump to 0, -> 37
        self.assertEqual(self.mv("look", "down")["movement"], 208)
        self.assertEqual(self.mv("look", "up")["movement"], 299)
        self.assertEqual(self.mv("clook")["movement"], 322)

    def test_service_orders(self):
        self.assertEqual(self.mv("scan", "down")["order"], [37, 14, 65, 67, 98, 122, 124, 183])
        self.assertEqual(self.mv("cscan")["order"], [65, 67, 98, 122, 124, 183, 14, 37])

    def test_every_policy_serves_every_request_once(self):
        for pol in ("fcfs", "sstf", "scan", "cscan", "look", "clook"):
            self.assertEqual(sorted(self.mv(pol)["order"]), sorted(QUEUE), pol)

    def test_kernel_disk_matches_the_pure_schedule(self):
        for pol, d in (("fcfs", "up"), ("sstf", "up"), ("scan", "down"), ("cscan", "up"), ("look", "down"), ("clook", "up")):
            r = run(load(f"disk_{pol}"))
            disk = r.extras["disk"]
            ref = schedule(QUEUE, 53, pol, 200, d)
            self.assertEqual((disk["head_movement"], disk["order"]), (ref["movement"], ref["order"]), pol)
            self.assertIsNone(r.deadlock, pol)                           # a busy disk must not look like a deadlock

    def test_sstf_starves_the_far_request(self):
        far = {p: ct(run(load(f"disk_starvation_{p}")), "FAR") for p in ("fcfs", "sstf", "scan")}
        self.assertGreater(far["sstf"], 4 * far["fcfs"])
        self.assertEqual(far["fcfs"], far["scan"])

    def test_disk_errors(self):
        s = load("disk_fcfs")
        s["processes"][0]["program"] = "diskio 500"
        with self.assertRaises(SimulationError):
            run(s)
        with self.assertRaises(SimulationError):
            run({"scheduler": "fcfs", "processes": [{"pid": "P", "program": "diskio 3"}]})


class RaidArrays(unittest.TestCase):
    def test_capacity_and_fault_tolerance(self):
        self.assertEqual(raid_info("raid0", 4, 100), {"capacity": 400, "survives": 0, "min_disks": 2})
        self.assertEqual(raid_info("raid1", 4, 100)["capacity"], 200)
        self.assertEqual(raid_info("raid5", 4, 100), {"capacity": 300, "survives": 1, "min_disks": 3})

    def filled(self, level, disks=4, rows=6):
        r = Raid(level, disks, rows)
        data = [bytes([i + 1, i + 2, i + 3, i + 4]) for i in range(r.capacity)]
        for i, d in enumerate(data):
            r.write(i, d)
        return r, data

    def test_raid0_has_no_redundancy(self):
        r, data = self.filled("raid0")
        self.assertEqual([r.read(i) for i in range(r.capacity)], data)
        r.fail(1)
        with self.assertRaises(DiskFailure):
            r.read(1)

    def test_raid1_survives_one_failure_per_mirror_pair(self):
        r, data = self.filled("raid1")
        r.fail(0)
        r.fail(3)
        self.assertEqual([r.read(i) for i in range(r.capacity)], data)

    def test_raid5_reconstructs_from_parity_and_rebuilds(self):
        r, data = self.filled("raid5")
        for dead in range(4):
            r2, _ = self.filled("raid5")
            r2.fail(dead)
            self.assertEqual([r2.read(i) for i in range(r2.capacity)], data, dead)
            r2.rebuild(dead)
            self.assertEqual(r2.failed, set())
            self.assertEqual([r2.read(i) for i in range(r2.capacity)], data, dead)

    def test_raid5_second_failure_loses_data(self):
        r, _ = self.filled("raid5")
        r.fail(0)
        r.fail(1)
        with self.assertRaises(DiskFailure):
            [r.read(i) for i in range(r.capacity)]

    def test_raid5_small_write_costs_four_ios_and_parity_rotates(self):
        r = Raid("raid5", 4, 6)
        r.write(0, b"abcd")
        self.assertEqual(r.io, {"reads": 2, "writes": 2})
        self.assertEqual(len({r._locate(k * 3)[2] for k in range(4)}), 4)   # first block of each stripe: 4 different parity disks

    def test_writing_while_degraded_keeps_data_readable(self):
        r, data = self.filled("raid5")
        r.fail(2)
        r.write(4, b"WXYZ")
        data[4] = b"WXYZ"
        self.assertEqual([r.read(i) for i in range(r.capacity)], data)

    def test_bad_configurations(self):
        with self.assertRaises(ValueError):
            Raid("raid5", 2, 4)
        with self.assertRaises(ValueError):
            Raid("raid1", 3, 4)


class AllocationMethods(unittest.TestCase):
    def make(self, method, **kw):
        fs = FileSystem(blocks=256, block_size=512, method=method, **kw)
        fs.mkdir("/d", ROOTU)
        fs.create("/d/f", 512 * 20, ROOTU)
        return fs, fs.inodes[fs.root.entries["d"]].entries["f"]

    def cost(self, method, i, **kw):
        fs, ino = self.make(method, **kw)
        return len(fs._read_cost(fs.inodes[ino], i))

    def test_cost_of_reading_block_i(self):
        self.assertEqual([self.cost("contiguous", i) for i in (0, 5, 19)], [1, 1, 1])
        self.assertEqual([self.cost("linked", i) for i in (0, 5, 19)], [1, 6, 20])        # follow i pointers
        self.assertEqual([self.cost("fat", i) for i in (0, 5, 19)], [1, 1, 1])            # FAT is cached in memory
        # uncached FAT: entries are packed 128 per block, so even the chain walk to block 19 touches just one FAT block
        self.assertEqual([self.cost("fat", i, fat_cached=False) for i in (0, 19)], [2, 2])
        self.assertEqual([self.cost("indexed", i) for i in (0, 11, 12, 19)], [2, 2, 3, 3])  # inode (+ single-indirect) + data

    def test_whole_file_costs(self):
        for m, expect in (("contiguous", 20), ("linked", 20), ("fat", 20), ("indexed", 22)):
            fs, ino = self.make(m)
            self.assertEqual(len(fs._read_cost(fs.inodes[ino])), expect, m)

    def test_index_blocks_needed(self):
        fs = FileSystem(method="indexed", block_size=512)
        self.assertEqual([fs._index_needed(n) for n in (1, 12, 13, 140, 141)], [0, 0, 1, 1, 3])

    def test_contiguous_allocation_fragments_but_linked_does_not(self):
        for method, ok in (("contiguous", False), ("linked", True)):
            fs = FileSystem(blocks=128, block_size=512, method=method)
            for i in range(12):
                fs.create(f"/f{i}", 5120, ROOTU)
            for i in (1, 3, 5, 7, 9):
                fs.delete(f"/f{i}", ROOTU)
            if ok:
                fs.create("/big", 10240, ROOTU)
                self.assertEqual(fs.fsck(), [])
            else:
                with self.assertRaises(FsError) as e:
                    fs.create("/big", 10240, ROOTU)
                self.assertIn("largest run 10", e.exception.msg)

    def test_files_never_overlap_and_fsck_is_clean_after_churn(self):
        import random
        rnd = random.Random(5)
        for method in ("contiguous", "linked", "fat", "indexed"):
            fs = FileSystem(blocks=200, block_size=512, method=method)
            names = []
            for i in range(60):
                try:
                    if names and rnd.random() < 0.4:
                        fs.delete(names.pop(rnd.randrange(len(names))), ROOTU)
                    elif names and rnd.random() < 0.3:
                        fs.append(rnd.choice(names), rnd.randrange(1, 1500), ROOTU)
                    else:
                        fs.create(f"/f{i}", rnd.randrange(0, 3000), ROOTU)
                        names.append(f"/f{i}")
                except FsError:
                    pass
            self.assertEqual(fs.fsck(), [], method)

    def test_append_costs(self):
        fs = FileSystem(blocks=64, block_size=512, method="contiguous")
        fs.create("/a", 1000, ROOTU)                      # 2 blocks, last half full
        r = fs.append("/a", 100, ROOTU)                   # fits in the last block: read + write of that block (plus the directory read)
        self.assertIn(("w", fs.inodes[fs.root.entries["a"]].blocks[-1]), r["accesses"])
        fs.create("/b", 512, ROOTU)                       # sits right after /a
        before = list(fs.inodes[fs.root.entries["a"]].blocks)
        r = fs.append("/a", 2000, ROOTU)                  # needs more blocks but /b is in the way: the file must MOVE
        after = fs.inodes[fs.root.entries["a"]].blocks
        self.assertNotEqual(before[0], after[0])
        self.assertGreaterEqual(sum(1 for k, _ in r["accesses"] if k == "r"), len(before))   # the old data was copied
        self.assertEqual(fs.fsck(), [])

    def test_delete_frees_blocks(self):
        fs = FileSystem(blocks=64, block_size=512, method="indexed")
        free0 = fs.free_blocks
        fs.create("/a", 512 * 30, ROOTU)
        self.assertEqual(free0 - fs.free_blocks, 30 + 1)   # data + one single-indirect block
        fs.delete("/a", ROOTU)
        self.assertEqual(fs.free_blocks, free0)

    def test_fsck_finds_planted_corruption(self):
        fs, ino = self.make("indexed")
        node = fs.inodes[ino]
        fs.free[200] = False                                   # leaked block
        node.blocks.append(node.blocks[0])                      # double-claimed block
        node.nlink = 3                                          # wrong link count
        text = "; ".join(fs.fsck())
        self.assertIn("leaked", text)
        self.assertIn("claimed by", text)
        self.assertIn("link count 3", text)


class DirectoriesProtectionCache(unittest.TestCase):
    def test_hard_and_symbolic_links(self):
        fs = FileSystem(blocks=64, method="indexed")
        fs.create("/a", 1000, ROOTU)
        fs.link("/a", "/b", ROOTU)
        fs.symlink("/a", "/s", ROOTU)
        self.assertEqual(fs.inodes[fs.root.entries["a"]].nlink, 2)
        used = fs.free_blocks
        fs.delete("/a", ROOTU)
        self.assertEqual(fs.free_blocks, used)                  # data survives through the hard link
        fs.read("/b", ROOTU)
        with self.assertRaises(FsError):
            fs.read("/s", ROOTU)                                # symlink now dangles
        fs.delete("/b", ROOTU)
        self.assertGreater(fs.free_blocks, used)
        self.assertEqual(fs.fsck(), [])

    def test_symlink_loop_is_detected(self):
        fs = FileSystem(blocks=64)
        fs.symlink("/y", "/x", ROOTU)
        fs.symlink("/x", "/y", ROOTU)
        with self.assertRaises(FsError) as e:
            fs.read("/x", ROOTU)
        self.assertIn("symbolic links", e.exception.msg)

    def test_directory_rules(self):
        fs = FileSystem(blocks=64)
        fs.mkdir("/d", ROOTU)
        fs.create("/d/x", 10, ROOTU)
        with self.assertRaises(FsError):
            fs.mkdir("/d", ROOTU)                               # exists
        with self.assertRaises(FsError):
            fs.delete("/d", ROOTU)                              # not empty
        with self.assertRaises(FsError):
            fs.create("/nodir/x", 10, ROOTU)
        self.assertEqual(fs.ls("/d", ROOTU)["names"], ["x"])
        self.assertEqual([t["path"] for t in fs.tree()], ["/d", "/d/x"])

    def test_permission_bits(self):
        fs = FileSystem(blocks=64)
        alice, bob, carol = ("alice", ["staff"]), ("bob", ["guests"]), ("carol", ["staff"])
        fs.mkdir("/h", ROOTU)
        fs.chmod("/h", 0o777, ROOTU)
        fs.create("/h/f", 100, alice)
        fs.chmod("/h/f", 0o640, alice)
        fs.read("/h/f", alice)
        fs.read("/h/f", carol)                                  # same group: read allowed
        with self.assertRaises(FsError):
            fs.read("/h/f", bob)                                # other: nothing
        with self.assertRaises(FsError):
            fs.append("/h/f", 10, carol)                        # group has no write
        with self.assertRaises(FsError):
            fs.chmod("/h/f", 0o777, bob)                        # only the owner
        fs.read("/h/f", ROOTU)                                  # root bypasses everything
        fs.chmod("/h", 0o700, ROOTU)
        with self.assertRaises(FsError):
            fs.read("/h/f", alice)                              # alice owns /h? no: root does, so she cannot search it

    def test_cache_cuts_disk_reads(self):
        a, b = FileSystem(blocks=64, cache_blocks=0), FileSystem(blocks=64, cache_blocks=16)
        for fs in (a, b):
            fs.create("/f", 2048, ROOTU)
            fs.cache.clear()                                   # writes warm a write-through cache; measure cold reads
            fs.stats = {k: 0 for k in fs.stats}
            for _ in range(8):
                fs.read("/f", ROOTU)
        self.assertEqual(a.stats["reads"], 8 * 6)
        self.assertEqual(b.stats["reads"], 6)
        self.assertGreater(b.stats_summary()["cache_hit_ratio"], 0.85)

    def test_cache_is_lru(self):
        fs = FileSystem(blocks=64, cache_blocks=2)
        fs.create("/a", 512 * 3, ROOTU)
        fs.stats = {k: 0 for k in fs.stats}
        fs.read("/a", ROOTU, 0)
        fs.read("/a", ROOTU, 0)
        self.assertGreater(fs.stats["cache_hits"], 0)


class FileSystemInTheKernel(unittest.TestCase):
    def accesses(self, name):
        return run(load(name)).extras["fs"]["disk_accesses"]

    def test_methods_rank_as_expected(self):
        a = {m: self.accesses(f"fs_{m}") for m in ("contiguous", "linked", "fat", "indexed")}
        self.assertEqual(min(a, key=a.get), "contiguous")
        self.assertEqual(max(a, key=a.get), "linked")
        self.assertLess(a["fat"], a["indexed"])

    def test_workload_time_follows_access_count(self):
        t = {m: run(load(f"fs_{m}")).end_time for m in ("contiguous", "linked")}
        self.assertLess(t["contiguous"], t["linked"])

    def test_fragmentation_scenarios(self):
        c, l = run(load("fs_fragmentation_contiguous")), run(load("fs_fragmentation_linked"))
        self.assertEqual([e["op"] for e in c.extras["fs"]["errors"]], ["create"])
        self.assertEqual(l.extras["fs"]["errors"], [])
        self.assertEqual(c.extras["fs"]["largest_free_run"], 10)

    def test_permission_scenario(self):
        fs = run(load("fs_permissions")).extras["fs"]
        self.assertEqual([(e["pid"], e["op"]) for e in fs["errors"]], [("bob", "read"), ("bob", "read"), ("carol", "read")])
        self.assertEqual(fs["denied"], 3)

    def test_link_scenario(self):
        fs = run(load("fs_links")).extras["fs"]
        self.assertEqual(len(fs["errors"]), 1)
        self.assertIn("dangling", fs["errors"][0]["error"])
        self.assertEqual(fs["fsck"], [])

    def test_cache_scenarios(self):
        no, yes = run(load("fs_nocache")), run(load("fs_cache"))
        self.assertEqual((no.extras["fs"]["disk_accesses"], yes.extras["fs"]["disk_accesses"]), (56, 7))
        self.assertLess(yes.end_time, no.end_time / 3)

    def test_disk_policy_changes_head_movement_under_contention(self):
        mv = {}
        for pol in ("fcfs", "sstf", "look"):
            s = load("fs_disk_contention")
            s["subsystems"]["disk"]["policy"] = pol
            mv[pol] = run(s).extras["disk"]["head_movement"]
        self.assertLess(mv["sstf"], mv["fcfs"])
        self.assertLess(mv["look"], mv["fcfs"])

    def test_without_a_disk_subsystem_io_is_a_plain_delay(self):
        s = load("fs_indexed")
        del s["subsystems"]["disk"]
        r = run(s)
        self.assertIsNone(r.deadlock)
        self.assertTrue(all(p.completion is not None for p in r.processes))

    def test_bad_usage(self):
        with self.assertRaises(SimulationError):
            run({"scheduler": "fcfs", "processes": [{"pid": "P", "program": "fcreate /a 10"}]})
        with self.assertRaises(SimulationError):
            run({"scheduler": "fcfs", "subsystems": {"fs": {"preload": [{"op": "create", "path": "/x/y", "bytes": 1}]}},
                 "processes": [{"pid": "P", "program": "cpu 1"}]})


if __name__ == "__main__":
    unittest.main()
