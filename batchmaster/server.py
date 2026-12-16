"""HTTP server: a JSON API for the CLI and the web dashboard, served on 127.0.0.1 only.

Every request is handled on its own thread (ThreadingHTTPServer), so many clients can submit at once;
all of them go through the engine's lock. Because the server runs commands, the API is protected:
  - it listens on the loopback interface only,
  - every /api call must carry the secret token (X-Token header) that the server writes into its state
    folder for the CLI and embeds in the dashboard page; other web sites cannot read either, and the
    custom header makes browsers refuse cross-site requests,
  - the Host header must be localhost / 127.0.0.1, which stops DNS-rebinding tricks.
"""
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import batches

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
STATIC = {"/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}
MAX_BODY = 1 << 20
BENCH_POLICIES = ["fcfs", "sjf", "srtf", "priority", "rr:quantum=1", "mlfq:quanta=0.5/1"]


class BenchRunner:
    """Runs the policy benchmark on a background thread so the dashboard can start it and poll its progress."""

    def __init__(self, out_path):
        self.out = out_path
        self.lock = threading.Lock()
        self.state, self.progress, self.error, self.summary = "idle", "", None, None
        self.started_at = self.finished_at = None

    def start(self, slots=2, scale=1.0, policies=None):
        policies = policies or BENCH_POLICIES
        if isinstance(slots, bool) or not isinstance(slots, int) or not 1 <= slots <= 16:
            raise ValueError("benchmark slots must be 1 to 16")
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0.05 <= scale <= 10:
            raise ValueError("benchmark scale must be between 0.05 and 10")
        with self.lock:
            if self.state == "running":
                raise ValueError("a benchmark is already running")
            self.state, self.progress, self.error, self.summary = "running", "starting", None, None
            self.started_at, self.finished_at = time.time(), None
        threading.Thread(target=self._run, args=(policies, slots, float(scale)), name="bench", daemon=True).start()
        return self.status()

    def _run(self, policies, slots, scale):
        from .bench import DEFAULT_WORKLOAD, compare, write_report
        done = [0]

        def progress(msg):
            done[0] += 1
            self.progress = f"running policy {msg.replace('running ', '').rstrip(' .')} ({done[0]}/{len(policies)})"
        try:
            results = compare(policies, DEFAULT_WORKLOAD, slots, scale, progress=progress)
            write_report(results, DEFAULT_WORKLOAD, self.out, scale)
            self.summary = [{"policy": r["policy"], **{k: r["metrics"][k] for k in
                             ("avg_wait", "avg_tat", "avg_rt", "max_wait", "preemptions", "context_switches", "span")}}
                            for r in results]
            self.state, self.progress = "done", "finished"
        except Exception as e:                                 # report it on the page instead of dying silently
            self.state, self.error = "error", f"{type(e).__name__}: {e}"
        self.finished_at = time.time()

    def status(self):
        return {"state": self.state, "progress": self.progress, "error": self.error, "summary": self.summary,
                "started_at": self.started_at, "finished_at": self.finished_at,
                "report": "/bench-report.html" if os.path.exists(self.out) else None}


class _HTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """A browser closing its connection mid-request is normal; report only real errors."""
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class Server:
    def __init__(self, engine, host="127.0.0.1", port=7878):
        self.engine = engine
        self.token = secrets.token_urlsafe(18)
        self.httpd = _HTTPServer((host, port), _handler(self))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self.info_path = engine.store.file("server.json")
        self.hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.bench = BenchRunner(engine.store.file("bench-report.html"))

    def write_info(self):
        with open(self.info_path, "w", encoding="utf-8") as f:
            json.dump({"url": self.url, "token": self.token, "pid": os.getpid()}, f)

    def serve_forever(self):
        self.write_info()
        try:
            self.httpd.serve_forever(poll_interval=0.25)
        finally:
            try:
                os.remove(self.info_path)
            except OSError:
                pass

    def shutdown(self):
        threading.Thread(target=self.httpd.shutdown, daemon=True).start()


def _handler(server):
    engine = server.engine

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "Batchmaster"

        def log_message(self, *args):          # keep the console quiet
            pass

        # ---------------------------------------------------------------- plumbing
        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("request too large")
            raw = self.rfile.read(n) if n else b"{}"
            try:
                return json.loads(raw or b"{}")
            except ValueError:
                raise ValueError("body must be JSON") from None

        def _guard(self, api):
            if self.headers.get("Host", "") not in server.hosts:
                self._send(403, {"error": "bad host"})
                return False
            if api and not secrets.compare_digest(self.headers.get("X-Token", ""), server.token):
                self._send(401, {"error": "missing or wrong token"})
                return False
            return True

        def _run(self, fn):
            try:
                self._send(200, fn())
            except KeyError as e:
                self._send(404, {"error": str(e).strip("'\"")})
            except ValueError as e:
                self._send(400, {"error": str(e)})
            except Exception as e:                       # never kill the server thread
                self._send(500, {"error": f"{type(e).__name__}: {e}"})

        # ---------------------------------------------------------------- routes
        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            if not u.path.startswith("/api/"):
                if not self._guard(False):
                    return
                if u.path in ("/", "/index.html"):
                    with open(os.path.join(WEB, "index.html"), encoding="utf-8") as f:
                        page = f.read().replace("{{TOKEN}}", server.token)
                    return self._send(200, page.encode(), "text/html")
                if u.path == "/bench-report.html" and os.path.exists(server.bench.out):
                    with open(server.bench.out, "rb") as f:
                        return self._send(200, f.read(), "text/html")
                if u.path in STATIC:
                    name, ctype = STATIC[u.path]
                    with open(os.path.join(WEB, name), "rb") as f:
                        return self._send(200, f.read(), ctype)
                return self._send(404, {"error": "not found"})
            if not self._guard(True):
                return
            if u.path == "/api/state":
                return self._run(lambda: engine.view(events_since=int(q.get("since", 0))))
            if u.path == "/api/demos":
                return self._run(lambda: {"demos": batches.list_demos()})
            if u.path == "/api/presets":
                return self._run(lambda: {"presets": batches.list_presets()})
            if u.path == "/api/bench":
                return self._run(server.bench.status)
            m = re.fullmatch(r"/api/jobs/(\d+)", u.path)
            if m:
                return self._run(lambda: engine.job_detail(int(m.group(1))))
            m = re.fullmatch(r"/api/jobs/(\d+)/log", u.path)
            if m:
                return self._run(lambda: read_log(engine, int(m.group(1)), int(q.get("offset", -65536))))
            self._send(404, {"error": "no such endpoint"})

        def do_POST(self):
            u = urlparse(self.path)
            if not self._guard(True):
                return
            try:
                body = self._body()
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            now_view = lambda j: engine.job_detail(j.id)  # noqa: E731
            if u.path == "/api/jobs":
                return self._run(lambda: submit_copies(engine, body, now_view))
            if u.path == "/api/batch":
                return self._run(lambda: submit_batch(engine, body, now_view))
            if u.path == "/api/demo":
                return self._run(lambda: run_demo(engine, body.get("name", ""), now_view))
            if u.path == "/api/preset":
                return self._run(lambda: load_preset(engine, body.get("name", "")))
            if u.path == "/api/slots":
                return self._run(lambda: {"slots": engine.set_slots(body.get("slots"))})
            if u.path == "/api/resources":
                return self._run(lambda: {"resources": engine.set_resources(body.get("resources"))})
            if u.path == "/api/clear":
                return self._run(lambda: {"cleared": engine.clear_finished()})
            if u.path == "/api/bench":
                return self._run(lambda: server.bench.start(body.get("slots", 2), body.get("scale", 1.0),
                                                            body.get("policies")))
            m = re.fullmatch(r"/api/jobs/(\d+)/(kill|pause|resume)", u.path)
            if m:
                action = getattr(engine, m.group(2))
                return self._run(lambda: {"job": now_view(action(int(m.group(1))))})
            if u.path == "/api/policy":
                return self._run(lambda: {"policy": engine.set_policy(body.get("policy", ""))})
            if u.path == "/api/deadlock":
                return self._run(lambda: {"mode": engine.set_deadlock_mode(body.get("mode", ""))})
            if u.path == "/api/deadlock/check":
                return self._run(lambda: engine.check_deadlock(recover=bool(body.get("recover"))))
            if u.path == "/api/shutdown":
                self._send(200, {"ok": True})
                server.shutdown()
                return
            self._send(404, {"error": "no such endpoint"})

    return Handler


def submit_copies(engine, body, view):
    """POST /api/jobs: one job, or `copies` identical ones named name-1, name-2, ..."""
    if not isinstance(body, dict):
        raise ValueError("a job must be an object")
    spec = dict(body)
    copies = spec.pop("copies", 1)
    if isinstance(copies, bool) or not isinstance(copies, int) or not 1 <= copies <= 50:
        raise ValueError("copies must be a whole number from 1 to 50")
    if copies == 1:
        job = engine.submit(spec)
        return {"job": view(job), "jobs": [view(job)]}
    base = spec.get("name") or "job"
    jobs = engine.submit_batch([dict(spec, name=f"{base}-{i}") for i in range(1, copies + 1)])
    return {"job": view(jobs[0]), "jobs": [view(j) for j in jobs]}


def submit_batch(engine, body, view):
    """POST /api/batch. Either {"jobs": [...], "requires": {...}} with placeholders already filled (the CLI), or
    {"data": <a whole batch file>} as uploaded from the dashboard ({here} = the demos folder)."""
    if isinstance(body, dict) and "data" in body:
        jobs, requires, _ = batches.parse(body["data"], batches.DEMOS, batches.ROOT)
    else:
        jobs = body.get("jobs") if isinstance(body, dict) else body
        requires = (body.get("requires") if isinstance(body, dict) else None) or {}
    if not isinstance(jobs, list) or not jobs:
        raise ValueError("the batch has no jobs")
    changed = engine.ensure(requires.get("slots"), requires.get("resources")) if requires else []
    return {"jobs": [view(j) for j in engine.submit_batch(jobs)], "changed": changed}


def run_demo(engine, name, view):
    jobs, requires, about = batches.load_demo(name)
    changed = engine.ensure(requires.get("slots"), requires.get("resources")) if requires else []
    return {"jobs": [view(j) for j in engine.submit_batch(jobs)], "changed": changed, "about": about}


def load_preset(engine, name):
    """POST /api/preset: make sure the preset's resources exist and return its job for the Submit form (not submitted)."""
    p = batches.get_preset(name)
    req = p["requires"]
    changed = engine.ensure(req.get("slots"), req.get("resources")) if req else []
    return {"preset": p, "job": p["job"], "changed": changed}


def read_log(engine, job_id, offset):
    """A job's output. offset >= 0 reads from that byte; a negative offset reads the last -offset bytes."""
    engine.job_detail(job_id)                     # 404 for unknown jobs
    path = engine.store.log_path(job_id)
    try:
        size = os.path.getsize(path)
    except OSError:
        return {"offset": 0, "size": 0, "text": ""}
    start = max(0, size + offset) if offset < 0 else min(offset, size)
    with open(path, "rb") as f:
        f.seek(start)
        data = f.read(min(size - start, 1 << 20))
    return {"offset": start + len(data), "size": size, "text": data.decode("utf-8", "replace")}
