"""Stage 7 tests: the local web UI's HTTP API, static files and safety limits."""
import http.client
import json
import os
import shutil
import subprocess
import threading
import unittest

from toyos.web import make_server
from toyos.web.server import MAX_TICKS, STATIC, classify

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class WebCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = make_server(0)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def call(self, method, path, body=None, raw=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        h = {"Content-Type": "application/json", **(headers or {})}
        conn.request(method, path, body=data, headers=h)
        res = conn.getresponse()
        payload = res.read()
        conn.close()
        ctype = res.getheader("Content-Type", "")
        return res.status, (json.loads(payload) if "json" in ctype else payload), ctype


class StaticFiles(WebCase):
    def test_index_and_assets(self):
        for path, needle, ctype in (("/", b"ToyOS", "text/html"), ("/app.js", b"buildSnaps", "javascript"), ("/style.css", b":root", "text/css")):
            status, body, ct = self.call("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn(needle, body)
            self.assertIn(ctype, ct)

    def test_nothing_outside_the_static_folder_is_served(self):
        for path in ("/..%2f..%2fREADME.md", "/%2e%2e/%2e%2e/README.md", "/../../README.md", "/nope.txt", "/api"):
            status, _, _ = self.call("GET", path)
            self.assertEqual(status, 404, path)

    def test_only_loopback_is_bound(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_front_end_javascript_has_valid_syntax(self):
        r = subprocess.run(["node", "--check", os.path.join(STATIC, "app.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class ScenarioApi(WebCase):
    def test_listing_is_grouped_by_topic(self):
        status, items, _ = self.call("GET", "/api/scenarios")
        self.assertEqual(status, 200)
        by = {i["name"]: i for i in items}
        self.assertGreaterEqual(len(items), 70)
        self.assertEqual(len(by), len(items))
        expect = {"round_robin_q2": "CPU scheduling", "race_condition": "Synchronization", "deadlock_two_process": "Deadlocks",
                  "paging_tlb": "Main memory", "vm_fifo": "Virtual memory", "disk_sstf": "Disk scheduling", "fs_links": "File systems"}
        for name, topic in expect.items():
            self.assertEqual(by[name]["topic"], topic, name)
        self.assertTrue(all(i["title"] for i in items))

    def test_classify_ignores_the_always_attached_sync_subsystem(self):
        self.assertEqual(classify({"subsystems": {"sync": {}, "memory": {}}}), "Main memory")
        self.assertEqual(classify({}), "CPU scheduling")

    def test_fetch_one_scenario(self):
        status, scn, _ = self.call("GET", "/api/scenario/round_robin_q2")
        self.assertEqual(status, 200)
        self.assertEqual(len(scn["processes"]), 4)

    def test_bad_names(self):
        self.assertEqual(self.call("GET", "/api/scenario/does_not_exist")[0], 404)
        for bad in ("..%2fREADME", "a.b", "x%2f..%2f..%2fREADME"):
            self.assertEqual(self.call("GET", f"/api/scenario/{bad}")[0], 400, bad)

    def test_registry(self):
        status, reg, _ = self.call("GET", "/api/registry")
        self.assertEqual(status, 200)
        self.assertIn("rr", reg["scheduler"])
        self.assertIn("deadlock", reg["subsystem"])
        self.assertIn("lru", reg["replacer"])
        self.assertIn("cscan", reg["disk_policy"])


class RunApi(WebCase):
    def test_run_by_name_reproduces_a_classic_schedule(self):
        status, r, _ = self.call("POST", "/api/run", {"scenario": "round_robin_q2"})
        self.assertEqual(status, 200)
        m = r["metrics"]
        self.assertEqual((m["avg_ct"], m["avg_tat"], m["avg_wt"], m["avg_rt"]), (9.5, 7.75, 4.75, 1.75))
        self.assertTrue(r["events"] and r["timeline"])
        self.assertEqual(r["scenario"]["name"], "Round Robin, q = 2")

    def test_scheduler_override(self):
        _, a, _ = self.call("POST", "/api/run", {"scenario": "round_robin_q2", "scheduler": "fcfs"})
        _, b, _ = self.call("POST", "/api/run", {"scenario": "round_robin_q2", "scheduler": "rr:quantum=1"})
        self.assertEqual(a["scheduler"]["name"], "fcfs")
        self.assertNotEqual(a["metrics"]["avg_wt"], b["metrics"]["avg_wt"])

    def test_inline_scenario(self):
        scn = {"scheduler": "fcfs", "processes": [{"pid": "A", "program": "cpu 3"}]}
        status, r, _ = self.call("POST", "/api/run", {"scenario": scn})
        self.assertEqual((status, r["metrics"]["end_time"]), (200, 3))

    def test_subsystem_results_are_included(self):
        _, r, _ = self.call("POST", "/api/run", {"scenario": "deadlock_two_process"})
        self.assertEqual(r["deadlock"]["time"], 6)
        self.assertEqual(set(r["extras"]["deadlock"]["wait_for_cycle"]), {"P1", "P2"})

    def test_every_shipped_scenario_runs_through_the_api(self):
        _, items, _ = self.call("GET", "/api/scenarios")
        for it in items:
            status, r, _ = self.call("POST", "/api/run", {"scenario": it["name"]})
            self.assertEqual(status, 200, it["name"])
            self.assertIn("metrics", r, it["name"])

    def test_errors_are_json_with_useful_status_codes(self):
        s, e, _ = self.call("POST", "/api/run", {"scenario": "round_robin_q2", "scheduler": "nope"})
        self.assertEqual(s, 400)
        self.assertIn("unknown scheduler", e["error"])
        s, e, _ = self.call("POST", "/api/run", {"scenario": {"scheduler": "fcfs", "processes": [{"pid": "A", "program": "unlock m"}]}})
        self.assertEqual(s, 422)
        self.assertIn("simulation error", e["error"])
        self.assertEqual(self.call("POST", "/api/run", {"scenario": {"processes": [{"pid": "A", "program": "teleport 3"}], "scheduler": "fcfs"}})[0], 400)
        self.assertEqual(self.call("POST", "/api/run", {"scenario": 42})[0], 400)
        self.assertEqual(self.call("POST", "/api/run", {})[0], 400)
        self.assertEqual(self.call("POST", "/api/run", raw=b"{not json")[0], 400)
        self.assertEqual(self.call("POST", "/api/run", raw=b"[1,2]")[0], 400)
        self.assertEqual(self.call("POST", "/api/nowhere", {})[0], 404)

    def test_oversized_requests_are_rejected(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("POST", "/api/run")
        conn.putheader("Content-Length", str(5_000_000))
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)
        conn.close()

    def test_run_length_is_capped(self):
        scn = {"scheduler": "fcfs", "max_ticks": 10 ** 9, "processes": [{"pid": "A", "program": f"cpu {MAX_TICKS * 5}"}]}
        status, e, _ = self.call("POST", "/api/run", {"scenario": scn})
        self.assertEqual(status, 422)
        self.assertIn("max_ticks", e["error"])

    def test_compare(self):
        status, r, _ = self.call("POST", "/api/compare", {"scenario": "srtf_example", "schedulers": ["fcfs", "srtf", "rr:quantum=4"]})
        self.assertEqual(status, 200)
        rows = {x["scheduler"]: x for x in r["rows"]}
        self.assertEqual(rows["srtf"]["avg_wt"], 6.5)
        self.assertEqual(self.call("POST", "/api/compare", {"scenario": "srtf_example", "schedulers": ["fcfs"] * 13})[0], 400)
        s, r, _ = self.call("POST", "/api/compare", {"scenario": "srtf_example"})
        self.assertEqual(len(r["rows"]), 6)


if __name__ == "__main__":
    unittest.main()
