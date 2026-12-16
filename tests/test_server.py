"""The HTTP API and the CLI's argument handling."""
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from batchmaster.cli import build_parser, load_batch
from batchmaster.client import ApiError, Client
from batchmaster.engine import Engine
from batchmaster.server import Server
from tests.helpers import ROOT, work


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine(slots=2, resources={"gpu": 1})
        cls.server = Server(cls.engine, port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.client = Client(url=cls.server.url, token=cls.server.token)

    @classmethod
    def tearDownClass(cls):
        cls.server.httpd.shutdown()
        cls.engine.stop()

    def raw(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        try:
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def test_submit_and_read_back(self):
        job = self.client.post("/api/jobs", {"name": "hello", "cmd": work(0.1)})["job"]
        self.assertTrue(self.engine.wait_idle(10))
        detail = self.client.get(f"/api/jobs/{job['id']}")
        self.assertEqual(detail["state"], "done")
        log = self.client.get(f"/api/jobs/{job['id']}/log?offset=0")
        self.assertIn("finished", log["text"])
        state = self.client.get("/api/state")
        self.assertIn(job["id"], [j["id"] for j in state["jobs"]])

    def test_token_is_required(self):
        status, _ = self.raw("GET", "/api/state", {"Host": f"127.0.0.1:{self.server.port}"})
        self.assertEqual(status, 401)
        status, _ = self.raw("POST", "/api/jobs", {"Host": f"127.0.0.1:{self.server.port}", "X-Token": "guess"},
                             json.dumps({"cmd": "calc"}))
        self.assertEqual(status, 401)

    def test_foreign_host_header_is_refused(self):
        status, _ = self.raw("GET", "/", {"Host": "evil.example:80"})
        self.assertEqual(status, 403)
        status, _ = self.raw("GET", "/api/state", {"Host": "evil.example", "X-Token": self.server.token})
        self.assertEqual(status, 403)

    def test_dashboard_page_carries_the_token(self):
        status, body = self.raw("GET", "/", {"Host": f"localhost:{self.server.port}"})
        self.assertEqual(status, 200)
        self.assertIn(self.server.token.encode(), body)

    def test_errors_are_reported(self):
        with self.assertRaisesRegex(ApiError, "give exactly one"):
            self.client.post("/api/jobs", {"name": "x"})
        with self.assertRaisesRegex(ApiError, "no job 999"):
            self.client.get("/api/jobs/999")
        with self.assertRaisesRegex(ApiError, "cycle"):
            self.client.post("/api/batch", {"jobs": [{"name": "a", "after": ["b"], "cmd": "x"},
                                                      {"name": "b", "after": ["a"], "cmd": "x"}]})
        with self.assertRaisesRegex(ApiError, "unknown policy|unknown"):
            self.client.post("/api/policy", {"policy": "lottery"})

    def test_terminal_view_renders(self):
        from batchmaster.top import render
        self.client.post("/api/jobs", {"name": "shown", "cmd": work(0.1)})
        frame = render(self.client.get("/api/state"), 120)
        self.assertIn("SLOTS", frame)
        self.assertIn("METRICS", frame)
        self.engine.wait_idle(10)

    def test_demo_adds_the_slots_and_resources_it_needs(self):
        r = self.client.post("/api/demo", {"name": "deadlock"})
        self.assertEqual(len(r["jobs"]), 3)
        self.assertIn("slots raised to 3", r["changed"])
        total = self.client.get("/api/state")["resources"]["total"]
        self.assertEqual((total["db"], total["gpu"], total["license"]), (1, 1, 1))
        self.assertTrue(self.engine.wait_idle(30))                  # avoid mode: they all finish
        self.client.post("/api/slots", {"slots": 2})
        names = [d["name"] for d in self.client.get("/api/demos")["demos"]]
        self.assertEqual(names, ["scheduling", "deadlock", "pipeline", "bad-cycle"])
        with self.assertRaisesRegex(ApiError, "cycle"):
            self.client.post("/api/demo", {"name": "bad-cycle"})

    def test_settings_change_live(self):
        self.assertEqual(self.client.post("/api/slots", {"slots": 3})["slots"], 3)
        self.assertEqual(len(self.client.get("/api/state")["slots"]), 3)
        self.client.post("/api/slots", {"slots": 2})
        self.assertEqual(self.client.post("/api/resources", {"resources": {"printer": 2}})["resources"]["printer"], 2)
        self.assertNotIn("printer", self.client.post("/api/resources", {"resources": {"printer": 0}})["resources"])
        for bad in ({"slots": 0}, {"slots": "x"}):
            with self.assertRaises(ApiError):
                self.client.post("/api/slots", bad)
        with self.assertRaisesRegex(ApiError, "bad resource name"):
            self.client.post("/api/resources", {"resources": {"a b": 1}})

    def test_copies_and_uploaded_batches(self):
        r = self.client.post("/api/jobs", {"name": "c", "cmd": work(0.05), "copies": 3})
        self.assertEqual([j["name"] for j in r["jobs"]], ["c-1", "c-2", "c-3"])
        up = {"data": {"jobs": [{"name": "up", "cmd": ["{python}", "{here}/work.py", "--cpu", "0.05"]}]}}
        self.assertEqual(self.client.post("/api/batch", up)["jobs"][0]["name"], "up")
        self.assertTrue(self.engine.wait_idle(20))
        self.assertEqual({j["state"] for j in self.client.get("/api/state")["jobs"] if j["name"] in ("c-1", "up")}, {"done"})

    def test_clear_finished_resets_the_measures(self):
        self.client.post("/api/jobs", {"name": "z", "cmd": work(0.05)})
        self.assertTrue(self.engine.wait_idle(20))
        self.assertGreaterEqual(self.client.post("/api/clear")["cleared"], 1)
        st = self.client.get("/api/state")
        self.assertEqual(st["jobs"], [])
        self.assertEqual(set(st["counters"].values()), {0})

    def test_benchmark_runs_in_the_background(self):
        self.assertEqual(self.client.post("/api/bench", {"scale": 0.1, "policies": ["fcfs", "rr:quantum=0.2"]})["state"], "running")
        with self.assertRaisesRegex(ApiError, "already running"):
            self.client.post("/api/bench", {})
        b = None
        for _ in range(120):
            b = self.client.get("/api/bench")
            if b["state"] != "running":
                break
            time.sleep(0.25)
        self.assertEqual(b["state"], "done", b)
        self.assertEqual([s["policy"] for s in b["summary"]], ["fcfs", "rr:quantum=0.2"])
        status, body = self.raw("GET", "/bench-report.html", {"Host": f"127.0.0.1:{self.server.port}"})
        self.assertEqual(status, 200)
        self.assertIn(b"Scheduling policy comparison", body)

    def test_presets_fill_the_form_and_add_their_resources(self):
        presets = self.client.get("/api/presets")["presets"]
        self.assertEqual(len(presets), 9)
        r = self.client.post("/api/preset", {"name": "train"})
        self.assertEqual(r["job"]["needs"], {"gpu": 1})
        self.assertTrue(os.path.isdir(r["job"]["cwd"]))                # {workspace} was filled in
        text = json.dumps([p["job"] for p in presets])
        self.assertNotIn("{workspace}", text)
        self.assertNotIn("{python}", text)
        r = self.client.post("/api/preset", {"name": "backup"})
        self.assertIn("added 1 disk", r["changed"])
        with self.assertRaisesRegex(ApiError, "unknown preset"):
            self.client.post("/api/preset", {"name": "nope"})

    def test_every_preset_is_a_valid_job(self):
        from batchmaster.model import make_job
        for p in self.client.get("/api/presets")["presets"]:
            with self.subTest(p["name"]):
                job = make_job(p["job"], 1, 0.0)
                self.assertTrue(job.name)

    def test_dashboard_has_every_control(self):
        status, body = self.raw("GET", "/", {"Host": f"127.0.0.1:{self.server.port}"})
        for part in (b"Get started", b"Upload batch file", b"Check for deadlock", b"Clear finished jobs",
                     b"Run benchmark", b"Stop server", b"Worker slots", b"Copies", b"job-dlg"):
            self.assertIn(part, body)
        status, _ = self.raw("GET", "/app.js", {"Host": f"127.0.0.1:{self.server.port}"})
        self.assertEqual(status, 200)

    def test_policy_and_mode_can_change_live(self):
        self.assertEqual(self.client.post("/api/policy", {"policy": "rr:quantum=0.5"})["policy"], "rr:quantum=0.5")
        self.assertEqual(self.client.post("/api/deadlock", {"mode": "detect"})["mode"], "detect")
        self.assertEqual(self.client.post("/api/deadlock/check")["deadlocked"], [])
        self.client.post("/api/policy", {"policy": "fcfs"})
        self.client.post("/api/deadlock", {"mode": "avoid"})


class CommandLine(unittest.TestCase):
    def test_submit_arguments(self):
        a = build_parser().parse_args(["submit", "--name", "b", "-p", "2", "--needs", "gpu=1", "--after", "3",
                                       "--", "python", "x.py", "--flag"])
        self.assertEqual((a.name, a.priority, a.needs, a.after), ("b", 2, ["gpu=1"], [3]))
        self.assertEqual(a.cmd[-3:], ["python", "x.py", "--flag"])

    def test_batch_placeholders(self):
        jobs = load_batch(os.path.join(ROOT, "demos", "deadlock.json"))
        cmd = jobs[0]["stages"][0]["cmd"]
        self.assertNotIn("{python}", cmd[0])
        self.assertTrue(os.path.exists(cmd[1]))

    def test_start_and_stop_in_one_window(self):
        """`start` runs the server in the background and returns; `stop` ends it."""
        home = tempfile.mkdtemp(prefix="bm-start-")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        base = [sys.executable, "-m", "batchmaster", "--state", home]
        out = subprocess.run(base + ["start", "--port", str(port), "--slots", "1"], capture_output=True, text=True,
                             timeout=60, cwd=ROOT)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("running in the background", out.stdout)
        again = subprocess.run(base + ["start"], capture_output=True, text=True, timeout=60, cwd=ROOT)
        self.assertIn("already running", again.stdout)
        self.assertEqual(Client(home).get("/api/state")["config"]["slots"], 1)
        stop = subprocess.run(base + ["stop"], capture_output=True, text=True, timeout=60, cwd=ROOT)
        self.assertIn("shutting down", stop.stdout)
        time.sleep(1.5)
        with self.assertRaises(Exception):
            Client(home).get("/api/state", timeout=2)

    def test_every_demo_batch_is_valid(self):
        e = Engine(slots=1, resources={"db": 1, "gpu": 1, "license": 1}, start=False)
        try:
            for name in ("deadlock.json", "pipeline.json", "scheduling.json"):
                with self.subTest(name):
                    self.assertTrue(e.submit_batch(load_batch(os.path.join(ROOT, "demos", name))))
        finally:
            with e.lock:
                e.jobs.clear()
            e.events.close()


if __name__ == "__main__":
    unittest.main()
