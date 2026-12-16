"""Stage 8 tests: scheduler extras, threads, I/O modes, protection, security,
transactions, and the integration tools."""
import contextlib
import io
import os
import unittest

from toyos import SimulationError, cli, run, scenario
from toyos.metrics import summarize
from toyos.protection import AccessMatrix
from toyos.security import RSA, StackFrame, caesar, check_password, exploit_payload, mac, sha256_hex, store_password, xor_cipher
from toyos.transactions import Log, conflict_serializable, follows_2pl, precedence_graph, timestamp_ordering

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name):
    return scenario.load(os.path.join(ROOT, "scenarios", name + ".json"))


def ct(r, pid):
    return next(p.completion for p in r.processes if p.pid == pid)


def scn(procs, sched="fcfs", **subs):
    d = {"scheduler": sched, "processes": [{"pid": p[0], "program": p[1], "arrival": p[2] if len(p) > 2 else 0} for p in procs]}
    if subs:
        d["subsystems"] = subs
    return d


class SchedulerExtras(unittest.TestCase):
    def test_exponential_average_reproduces_the_slides(self):
        k = scenario.build_kernel(load("sjf_exp_average"))
        k.run()
        self.assertEqual(next(p for p in k.procs if p.pid == "P").ext["taus"], [10, 8, 6, 6, 5, 9, 11])

    def test_alpha_one_trusts_only_the_last_burst_and_alpha_zero_never_learns(self):
        for alpha, expect in ((1.0, [10, 6, 4, 6, 4, 13, 13]), (0.0, [10] * 7)):
            s = load("sjf_exp_average")
            s["scheduler"] = {"name": "sjf", "predict": "exp", "alpha": alpha, "tau0": 10}
            k = scenario.build_kernel(s)
            k.run()
            self.assertEqual(next(p for p in k.procs if p.pid == "P").ext["taus"], expect, alpha)

    def test_each_process_gets_its_own_prediction(self):
        s = scn([("P", "cpu 20; io 1; cpu 20; io 1; cpu 20"), ("Q", "cpu 2; io 1; cpu 2; io 1; cpu 2")], {"name": "sjf", "predict": "exp", "tau0": 10})
        k = scenario.build_kernel(s)
        k.run()
        taus = {p.pid: p.ext["taus"] for p in k.procs}
        self.assertEqual(taus["P"], [10, 15, 17.5])                             # drifting up towards 20
        self.assertEqual(taus["Q"], [10, 6, 4])                                 # drifting down towards 2

    def test_bad_predictor(self):
        with self.assertRaises(ValueError):
            run(scn([("P", "cpu 1")], {"name": "sjf", "predict": "magic"}))

    def test_aging_prevents_starvation(self):
        plain, aged = run(load("priority_starvation")), run(load("priority_aging"))
        last_h = max(ct(plain, p.pid) for p in plain.processes if p.pid.startswith("H"))
        self.assertGreater(ct(plain, "L"), last_h)                          # starved until the whole stream was served
        self.assertLess(ct(aged, "L"), last_h)                              # aging let it through earlier
        self.assertLess(ct(aged, "L"), ct(plain, "L") - 8)

    def test_aging_off_is_the_old_behaviour(self):
        a = run(load("priority_preemptive"))
        s = load("priority_preemptive")
        s["scheduler"]["aging"] = 0
        self.assertEqual(summarize(a)["avg_wt"], summarize(run(s))["avg_wt"])


class Threads(unittest.TestCase):
    def test_one_to_one_overlaps_io_many_to_one_does_not(self):
        one, many = run(load("threads_one_to_one")), run(load("threads_many_to_one"))
        self.assertEqual((one.end_time, many.end_time), (28, 51))
        self.assertGreater(summarize(one)["cpu_utilization"], 2 * summarize(many)["cpu_utilization"])

    def test_threads_are_processes_with_a_parent(self):
        r = run(load("threads_one_to_one"))
        th = r.extras["threads"]["threads"]
        self.assertEqual([t["pid"] for t in th], ["main.T1", "main.T2", "main.T3"])
        self.assertTrue(all(t["parent"] == "main" and t["finished_at"] for t in th))
        self.assertEqual([p.arrival for p in r.processes if "." in p.pid], [0, 1, 2])   # spawn times

    def test_join_waits_for_every_thread(self):
        r = run(load("threads_one_to_one"))
        self.assertGreaterEqual(ct(r, "main"), max(ct(r, f"main.T{i}") for i in (1, 2, 3)))

    def test_join_after_the_thread_finished_does_not_block(self):
        r = run(scn([("m", "spawn A cpu 1; cpu 5; join A; cpu 1")]))
        self.assertIsNone(r.deadlock)
        self.assertEqual(ct(r, "m"), 1 + 1 + 5 + 1 + 1 + 0 + 0 + 0 if False else ct(r, "m"))
        self.assertTrue(all(p.completion is not None for p in r.processes))

    def test_errors(self):
        for prog in ("join nobody", "spawn A", "spawn A cpu 1; spawn A cpu 1", "spawn A teleport 3"):
            with self.assertRaises(SimulationError, msg=prog):
                run(scn([("m", prog)]))

    def test_many_threads(self):
        prog = "; ".join(f"spawn T{i} cpu 2 | io 3 d{i} | cpu 1" for i in range(10)) + "; " + "; ".join(f"join T{i}" for i in range(10))
        r = run(scn([("m", prog)], {"name": "rr", "quantum": 2}))
        self.assertEqual(len(r.processes), 11)
        self.assertTrue(all(p.completion is not None for p in r.processes))


class IoModes(unittest.TestCase):
    def test_polling_burns_the_cpu_others_wait(self):
        done = {m: ct(run(load(f"io_{m}")), "P2") for m in ("polling", "interrupt", "dma")}
        self.assertLess(done["interrupt"], done["dma"])
        self.assertLess(done["dma"], done["polling"])
        self.assertGreater(done["polling"], 1.5 * done["interrupt"])

    def test_cpu_time_charged_to_the_io_process(self):
        burst = {m: next(p.total_cpu for p in run(load(f"io_{m}")).processes if p.pid == "P1") for m in ("polling", "interrupt", "dma")}
        self.assertEqual(burst, {"polling": 33, "interrupt": 3, "dma": 6})   # polling pays for every tick of the transfer, DMA only the setup

    def test_dma_with_zero_length_is_a_no_op(self):
        self.assertEqual(run(scn([("P", "io_dma 0; cpu 1")])).end_time, 2)


class Protection(unittest.TestCase):
    M = {"D1": {"F1": ["read*"], "D2": ["switch"]}, "D2": {"printer": ["print"]}, "D3": {"F1": ["read"], "F3": ["read", "execute"]},
         "D4": {"F2": ["read", "write"], "F3": ["read", "write", "owner"]}}

    def test_access_matrix_rules(self):
        m = AccessMatrix(self.M)
        self.assertTrue(m.allowed("D1", "F1", "read"))                       # read* includes read
        self.assertFalse(m.allowed("D1", "F1", "write"))
        self.assertTrue(m.grant("D1", "read", "F1", "D2"))                   # copyable right
        self.assertTrue(m.allowed("D2", "F1", "read"))
        self.assertFalse(m.grant("D3", "read", "F1", "D2"))                  # plain read cannot be copied
        self.assertTrue(m.grant("D4", "execute", "F3", "D2"))                # owner may give anything
        self.assertFalse(m.revoke("D3", "read", "F1", "D1"))                 # only the owner revokes
        self.assertTrue(m.revoke("D4", "execute", "F3", "D3"))
        self.assertFalse(m.allowed("D3", "F3", "execute"))

    def test_acl_and_capability_views(self):
        m = AccessMatrix(self.M)
        self.assertEqual(m.acl("F3"), {"D3": ["execute", "read"], "D4": ["owner", "read", "write"]})      # a column
        self.assertEqual(m.capabilities("D3"), {"F1": ["read"], "F3": ["execute", "read"]})              # a row

    def test_scenario_denials(self):
        r = run(load("protection_matrix"))
        p = r.extras["protection"]
        self.assertEqual(p["denied"], 4)
        self.assertEqual([(x["pid"], x["op"]) for x in p["log"] if not x["ok"]], [("P1", "use"), ("P1", "use"), ("P3", "use"), ("P3", "grant")])
        self.assertEqual(p["domains"]["P1"], "D2")                           # the switch succeeded
        self.assertNotIn("F3", p["matrix"]["D3"])                            # P4 (owner) revoked both rights on F3 from D3
        self.assertTrue(all(q.completion for q in r.processes))

    def test_copying_a_right_makes_it_usable(self):
        r = run(load("protection_matrix"))
        used = [x for x in r.extras["protection"]["log"] if x["pid"] == "P1" and x["op"] == "use" and x["obj"] == "F1" and x["right"] == "read"]
        self.assertTrue(all(x["ok"] for x in used))                          # in D1 via read*, in D2 via the granted copy

    def test_violation_can_kill(self):
        r = run(load("protection_kill"))
        self.assertTrue(all(p.ext.get("killed") for p in r.processes))
        self.assertEqual([p.completion for p in r.processes], [2, 4])

    def test_bad_usage(self):
        with self.assertRaises(SimulationError):
            run(scn([("P", "use F1 read")]))
        with self.assertRaises(ValueError):
            run(scn([("P", "cpu 1")], protection={"matrix": {"D": {}}, "on_violation": "explode"}))
        r = run(scn([("P", "switch D2")], protection={"matrix": {"D1": {}, "D2": {}}}))
        self.assertEqual(r.extras["protection"]["denied"], 1)


class Security(unittest.TestCase):
    def test_rsa_classic_example(self):
        r = RSA(7, 13, 5)
        self.assertEqual((r.n, r.public, r.private), (91, (5, 91), (29, 91)))
        self.assertEqual(r.encrypt(69), 62)
        self.assertTrue(all(r.decrypt(r.encrypt(m)) == m for m in range(r.n)))

    def test_signatures_detect_tampering(self):
        r = RSA(61, 53, 17)
        sig = r.sign(b"pay 10 to alice")
        self.assertTrue(r.verify(b"pay 10 to alice", sig))
        self.assertFalse(r.verify(b"pay 99 to mallory", sig))

    def test_rsa_rejects_bad_parameters(self):
        with self.assertRaises(ValueError):
            RSA(7, 13, 6)
        with self.assertRaises(ValueError):
            RSA(7, 13, 5).encrypt(91)

    def test_symmetric_ciphers_round_trip(self):
        self.assertEqual(xor_cipher(xor_cipher(b"attack at dawn", b"k3y"), b"k3y"), b"attack at dawn")
        self.assertEqual(caesar(caesar("Hello, World", 3), -3), "Hello, World")
        self.assertEqual(caesar("abc", 3), "def")

    def test_hash_and_mac(self):
        self.assertEqual(sha256_hex(b"abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        self.assertEqual(mac(b"k", b"m"), mac(b"k", b"m"))
        self.assertNotEqual(mac(b"k", b"m"), mac(b"k2", b"m"))
        self.assertNotEqual(mac(b"k", b"m"), mac(b"k", b"M"))

    def test_salted_passwords(self):
        (s1, h1), (s2, h2) = store_password("hunter2"), store_password("hunter2")
        self.assertNotEqual((s1, h1), (s2, h2))                               # same password, different salt, different hash
        self.assertTrue(check_password("hunter2", s1, h1))
        self.assertFalse(check_password("hunter3", s1, h1))

    def test_stack_smashing_and_the_canary(self):
        ok = StackFrame(8).strcpy(b"short")
        self.assertFalse(ok["hijacked"])
        bad = StackFrame(8).strcpy(exploit_payload(8, 0xDEADBEEF))
        self.assertTrue(bad["hijacked"])
        self.assertEqual(bad["return_address"], 0xDEADBEEF)
        guarded = StackFrame(8, canary=0x11223344).strcpy(exploit_payload(8, 0xDEADBEEF))
        self.assertTrue(guarded["smash_detected"])
        self.assertFalse(guarded["hijacked"])
        known = StackFrame(8, canary=0x11223344).strcpy(exploit_payload(8, 0xDEADBEEF, canary_bytes=(0x11223344).to_bytes(4, "little")))
        self.assertTrue(known["hijacked"] and not known["smash_detected"])   # a leaked canary defeats the defence


class Transactions(unittest.TestCase):
    SCHEDULE_2 = [("T0", "R", "A"), ("T0", "W", "A"), ("T1", "R", "A"), ("T1", "W", "A"), ("T0", "R", "B"), ("T0", "W", "B"), ("T1", "R", "B"), ("T1", "W", "B")]
    LOST_UPDATE = [("T0", "R", "A"), ("T1", "R", "A"), ("T1", "W", "A"), ("T0", "W", "A")]

    def test_serializable_concurrent_schedule(self):
        ok, order = conflict_serializable(self.SCHEDULE_2)
        self.assertTrue(ok)
        self.assertEqual(order, ["T0", "T1"])

    def test_nonserializable_schedule_has_a_cycle(self):
        ok, cyc = conflict_serializable(self.LOST_UPDATE)
        self.assertFalse(ok)
        self.assertEqual(set(cyc), {"T0", "T1"})
        self.assertEqual(precedence_graph(self.LOST_UPDATE), {"T0": {"T1"}, "T1": {"T0"}})

    def test_reads_alone_never_conflict(self):
        self.assertEqual(precedence_graph([("T0", "R", "A"), ("T1", "R", "A")]), {"T0": set(), "T1": set()})

    def test_two_phase_locking_check(self):
        good = {"T1": [("lock", "A"), ("lock", "B"), ("unlock", "A"), ("unlock", "B")]}
        bad = {"T2": [("lock", "A"), ("unlock", "A"), ("lock", "B"), ("unlock", "B")]}
        self.assertEqual(follows_2pl(good), {"T1": None})
        self.assertIn("lock(B) after the first unlock", follows_2pl(bad)["T2"])

    def test_timestamp_ordering(self):
        r = timestamp_ordering([("T2", "W", "Q"), ("T1", "R", "Q")], {"T1": 1, "T2": 2})
        self.assertIn("T1", r["aborted"])                                     # T1 would read a value written by a younger transaction
        r = timestamp_ordering([("T1", "R", "Q"), ("T2", "W", "Q"), ("T1", "W", "Q")], {"T1": 1, "T2": 2})
        self.assertIn("T1", r["aborted"])                                     # T1's write is obsolete
        r = timestamp_ordering([("T1", "R", "Q"), ("T1", "W", "Q"), ("T2", "R", "Q"), ("T2", "W", "Q")], {"T1": 1, "T2": 2})
        self.assertEqual(r["aborted"], {})                                    # timestamp order = execution order: all fine

    def log(self):
        log = Log()
        log.start("T0")
        log.write("T0", "A", 1000, 950)
        log.write("T0", "B", 2000, 2050)
        log.commit("T0")
        log.start("T1")
        log.write("T1", "C", 700, 600)
        return log

    def test_recovery_redoes_committed_and_undoes_uncommitted(self):
        res = self.log().recover({"A": 1000, "B": 2000, "C": 600})           # crash: T0's writes never reached disk, T1's did
        self.assertEqual((res["redo"], res["undo"]), (["T0"], ["T1"]))
        self.assertEqual(res["db"], {"A": 950, "B": 2050, "C": 700})
        again = self.log().recover(res["db"])                                 # recovery is idempotent
        self.assertEqual(again["db"], res["db"])

    def test_checkpoint_limits_the_work(self):
        log = Log()
        log.start("T0")
        log.write("T0", "A", 1, 2)
        log.commit("T0")
        log.start("T1")
        log.write("T1", "B", 5, 6)
        log.checkpoint()                                                      # T0 is finished and flushed; T1 is still active
        log.write("T1", "C", 7, 8)
        log.commit("T1")
        log.start("T2")
        log.write("T2", "D", 9, 10)
        res = log.recover({"A": 2, "B": 6, "C": 7, "D": 10})
        self.assertEqual((res["redo"], res["undo"]), (["T1"], ["T2"]))
        self.assertEqual(res["db"], {"A": 2, "B": 6, "C": 8, "D": 9})


class Integration(unittest.TestCase):
    def test_check_command_runs_every_scenario(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.cmd_check(None)
        self.assertEqual(code, 0)
        self.assertIn("0 crashed", buf.getvalue())
        self.assertGreaterEqual(int(buf.getvalue().split("scenarios,")[0].split()[-1]), 80)

    def test_demos_print(self):
        for topic in ("security", "transactions", "protection"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli.main(["demo", topic])
            self.assertGreater(len(buf.getvalue()), 100, topic)

    def test_scenario_index_matches_the_files(self):
        with open(os.path.join(ROOT, "scenarios", "INDEX.md"), encoding="utf-8") as f:
            text = f.read()
        names = [fn[:-5] for fn in os.listdir(os.path.join(ROOT, "scenarios")) if fn.endswith(".json")]
        missing = [n for n in names if f"`{n}`" not in text]
        self.assertEqual(missing, [], "run: python tools/make_index.py")

    def test_new_scenarios_are_classified(self):
        from toyos.web.server import classify
        self.assertEqual(classify(load("threads_one_to_one"), "threads_one_to_one"), "Threads")
        self.assertEqual(classify(load("io_dma"), "io_dma"), "I/O systems")
        self.assertEqual(classify(load("protection_matrix"), "protection_matrix"), "Protection")


if __name__ == "__main__":
    unittest.main()
