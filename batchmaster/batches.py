"""Batch files and the built-in demos.

A batch file is {"about": "...", "requires": {...}, "jobs": [...]} (or just the list of jobs). In commands,
{python} becomes the Python running Batchmaster and {here} the batch file's folder. `requires` lets a demo ask for
the slots and resources it needs, e.g. {"slots": 3, "resources": {"db": 1}}.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMOS = os.path.join(ROOT, "demos")


def fill(value, here):
    subs = {"{python}": sys.executable, "{here}": here}
    if isinstance(value, str):
        for k, v in subs.items():
            value = value.replace(k, v)
        return value
    if isinstance(value, list):
        return [fill(v, here) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, here) for k, v in value.items()}
    return value


def parse(data, here, cwd=None):
    """data: the decoded JSON of a batch file. Returns (jobs, requires, about)."""
    if isinstance(data, list):
        data = {"jobs": data}
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError("a batch file must contain a list of jobs: {\"jobs\": [...]}")
    jobs = fill(data["jobs"], here)
    for j in jobs:
        if isinstance(j, dict) and cwd:
            j.setdefault("cwd", cwd)
    return jobs, data.get("requires") or {}, data.get("about", "")


def load_file(path, cwd=None):
    with open(path, encoding="utf-8") as f:
        try:
            data = json.load(f)
        except ValueError as e:
            raise ValueError(f"{os.path.basename(path)} is not valid JSON: {e}") from None
    return parse(data, os.path.dirname(os.path.abspath(path)), cwd)


DEMO_TITLES = {"scheduling": "Scheduling mix", "deadlock": "Deadlock (3 jobs)", "pipeline": "Pipeline",
               "bad-cycle": "Broken batch (cycle)"}


def list_demos():
    out = []
    for name in sorted(DEMO_TITLES, key=list(DEMO_TITLES).index):
        path = os.path.join(DEMOS, name + ".json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            out.append({"name": name, "title": DEMO_TITLES[name], "about": data.get("about", ""),
                        "jobs": len(data.get("jobs", [])), "requires": data.get("requires") or {}})
    return out


WORKSPACE = os.path.join(ROOT, "workspace")
PRESETS = os.path.join(WORKSPACE, "presets.json")


def _workspace(value):
    if isinstance(value, str):
        return value.replace("{workspace}", WORKSPACE)
    if isinstance(value, list):
        return [_workspace(v) for v in value]
    if isinstance(value, dict):
        return {k: _workspace(v) for k, v in value.items()}
    return value


def list_presets():
    """The preset jobs of workspace/presets.json, with {workspace} filled in."""
    try:
        with open(PRESETS, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    out = []
    for p in data.get("presets", []):
        out.append({"name": p["name"], "title": p.get("title", p["name"]), "about": p.get("about", ""),
                    "requires": p.get("requires") or {}, "job": _workspace(fill(p["job"], WORKSPACE))})
    return out


def get_preset(name):
    for p in list_presets():
        if p["name"] == name:
            return p
    raise ValueError(f"unknown preset '{name}'")


def load_demo(name):
    if name not in DEMO_TITLES:
        raise ValueError(f"unknown demo '{name}' (have: {', '.join(DEMO_TITLES)})")
    return load_file(os.path.join(DEMOS, name + ".json"), cwd=ROOT)
