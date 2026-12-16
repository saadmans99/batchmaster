"""Local web UI for ToyOS: a standard-library HTTP server with a small JSON API and a single-page front end.

    python -m toyos serve [--port 8765] [--no-browser]

API (all JSON):
    GET  /api/scenarios            -> [{name, title, description, topic, subsystems, scheduler}]
    GET  /api/scenario/<name>      -> the scenario file
    GET  /api/registry             -> names of schedulers, subsystems, instructions, replacement / disk policies
    POST /api/run                  {"scenario": "<name>" | {...}, "scheduler": "rr:quantum=2"?} -> SimulationResult.to_dict()
    POST /api/compare              {"scenario": ..., "schedulers": ["fcfs", "rr:quantum=4"]}      -> metrics per scheduler

Security: binds to 127.0.0.1 only, serves nothing outside scenarios/ and web/static/, limits request size and run length.
"""
import json
import os
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from .. import registry, scenario
from ..errors import SimulationError
from ..metrics import summarize

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
ROOT = os.path.dirname(os.path.dirname(HERE))
MAX_BODY = 1_000_000
MAX_TICKS = 20_000
NAME_RE = re.compile(r"^[A-Za-z0-9_\-]+$")
TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}

# subsystem -> topic label shown in the UI (first match wins); TOPIC_ORDER is the order topics are listed in
TOPICS = [("protection", "Protection"), ("sync", "Synchronization"), ("deadlock", "Deadlocks"), ("memory", "Main memory"), ("vm", "Virtual memory"),
          ("disk", "Disk scheduling"), ("fs", "File systems")]
TOPIC_ORDER = ["Threads", "CPU scheduling", "Synchronization", "Deadlocks", "Main memory", "Virtual memory", "File systems", "Disk scheduling",
               "I/O systems", "Protection"]


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def classify(scn, name=""):
    if name.startswith("threads_"):
        return "Threads"
    if name.startswith("io_"):
        return "I/O systems"
    subs = list(scn.get("subsystems", {}))
    # the sync subsystem is always attached, so only count it when the scenario actually configures something in it
    if "sync" in subs and not scn["subsystems"]["sync"] and len(subs) > 1:
        subs.remove("sync")
    for key, label in TOPICS:
        if key in subs:
            return label
    return "CPU scheduling"


def scenarios_dir():
    return os.path.join(ROOT, "scenarios")


def list_scenarios():
    out = []
    for fn in sorted(os.listdir(scenarios_dir())):
        if fn.endswith(".json") and fn != "manifest.json":
            try:
                scn = scenario.load(os.path.join(scenarios_dir(), fn))
            except (OSError, ValueError):
                continue
            sched = scn.get("scheduler")
            out.append({"name": fn[:-5], "title": scn.get("name", fn[:-5]), "description": scn.get("description", ""),
                        "topic": classify(scn, fn[:-5]), "subsystems": list(scn.get("subsystems", {})),
                        "scheduler": sched if isinstance(sched, str) else (sched or {}).get("name")})
    return out


def load_named(name):
    if not NAME_RE.match(name or ""):
        raise ApiError(400, "invalid scenario name")
    path = os.path.join(scenarios_dir(), name + ".json")
    if not os.path.isfile(path):
        raise ApiError(404, f"no such scenario: {name}")
    return scenario.load(path)


def resolve_scenario(body):
    scn = body.get("scenario")
    if isinstance(scn, str):
        scn = load_named(scn)
    if not isinstance(scn, dict) or "processes" not in scn:
        raise ApiError(400, "'scenario' must be a scenario name or an object with a 'processes' list")
    scn = dict(scn)
    scn["max_ticks"] = min(int(scn.get("max_ticks", MAX_TICKS)), MAX_TICKS)
    return scn


def run_scenario(scn, spec=None):
    try:
        return scenario.run(scn, spec)
    except SimulationError as e:
        raise ApiError(422, f"simulation error: {e}") from None
    except (KeyError, ValueError, TypeError, IndexError) as e:
        raise ApiError(400, f"bad scenario: {e}") from None


def api_run(body):
    scn = resolve_scenario(body)
    result = run_scenario(scn, body.get("scheduler") or None)
    out = result.to_dict()
    out["scenario"] = {"name": scn.get("name", ""), "description": scn.get("description", "")}
    return out


def api_compare(body):
    scn = resolve_scenario(body)
    specs = body.get("schedulers") or ["fcfs", "sjf", "srtf", "priority", "rr:quantum=4", "mlfq:quanta=4/8"]
    if not isinstance(specs, list) or len(specs) > 12:
        raise ApiError(400, "'schedulers' must be a list of at most 12 scheduler specs")
    rows = []
    for spec in specs:
        r = run_scenario(scn, spec)
        m = summarize(r)
        rows.append({"scheduler": spec, **{k: m[k] for k in ("avg_ct", "avg_tat", "avg_wt", "avg_rt", "cpu_utilization", "context_switches", "end_time")}})
    return {"rows": rows}


def api_registry():
    return {k: registry.names(k) for k in ("scheduler", "subsystem", "op", "replacer", "disk_policy")}


class Handler(BaseHTTPRequestHandler):
    server_version = "ToyOS"

    def log_message(self, *a):  # keep the console quiet
        pass

    def _send(self, status, payload, ctype="application/json; charset=utf-8"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _guard(self, fn):
        try:
            self._send(200, fn())
        except ApiError as e:
            self._send(e.status, {"error": e.message})
        except Exception as e:  # never leak a traceback to the browser
            self._send(500, {"error": f"internal error: {type(e).__name__}"})

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/api/scenarios":
            return self._guard(list_scenarios)
        if path == "/api/registry":
            return self._guard(api_registry)
        if path.startswith("/api/scenario/"):
            return self._guard(lambda: load_named(path[len("/api/scenario/"):]))
        if path.startswith("/api/"):
            return self._send(404, {"error": "unknown endpoint"})
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC, name))
        if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
            return self._send(404, {"error": "not found"})
        with open(full, "rb") as f:
            self._send(200, f.read(), TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/api/run", "/api/compare"):
            return self._send(404, {"error": "unknown endpoint"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._send(400, {"error": "bad Content-Length"})
        if length > MAX_BODY:
            return self._send(413, {"error": "request too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._send(400, {"error": "body must be a JSON object"})
        self._guard(lambda: api_run(body) if path == "/api/run" else api_compare(body))


def make_server(port=8765):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(port=8765, open_browser=True):
    srv = make_server(port)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"ToyOS web UI running at {url}   (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        srv.server_close()
