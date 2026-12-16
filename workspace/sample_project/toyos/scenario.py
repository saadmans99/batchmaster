"""Scenario files (JSON) -> kernel -> result.

{"name": "...", "description": "...", "scheduler": "rr" | {"name": "rr", "quantum": 2},
 "context_switch": 0, "processes": [{"pid": "P1", "arrival": 0, "priority": 1, "program": "cpu 5", "repeat": 1}],
 "subsystems": {"sync": {"semaphores": {"mutex": 1}, "variables": {"counter": 0}}}}   (subsystems optional)
"""
import json

from .kernel import Kernel
from .program import make_process
from .registry import registry
from .schedulers import make_scheduler


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _value(text):
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if "/" in text:
        return [int(x) for x in text.split("/")]
    try:
        return int(text)
    except ValueError:
        return text


def parse_spec(text):
    """"rr:quantum=2" / "priority:preemptive=true,high_is_better=true" / "mlfq:quanta=2/4"."""
    name, _, rest = text.partition(":")
    spec = {"name": name.strip()}
    for item in filter(None, rest.split(",")):
        k, _, v = item.partition("=")
        spec[k.strip()] = _value(v.strip())
    return spec


def build_kernel(scn, scheduler=None, log=None):
    spec = scheduler if scheduler is not None else scn["scheduler"]
    if isinstance(spec, str):
        spec = parse_spec(spec)
    procs = [make_process(d) for d in scn["processes"]]  # fresh PCBs every run
    kernel = Kernel(make_scheduler(spec), procs, context_switch=scn.get("context_switch", 0),
                    max_ticks=scn.get("max_ticks", 100_000), log=log)
    # subsystems: whatever the scenario configures, plus any registered with always=True (sync)
    cfg = scn.get("subsystems", {})
    for name in sorted(set(cfg) | {n for n in registry.names("subsystem")
                                   if getattr(registry.get("subsystem", n), "always", False)}):
        kernel.attach(name, registry.create("subsystem", name, **cfg.get(name, {})))
    return kernel


def run(scn, scheduler=None):
    return build_kernel(scn, scheduler).run()
