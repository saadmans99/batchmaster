from ..registry import registry
from . import basic, mlfq  # noqa: F401  (importing registers them)
from .base import KeyedScheduler, Scheduler, next_burst  # noqa: F401


def make_scheduler(spec):
    """spec: "rr" | {"name": "rr", "quantum": 2}. The spec is kept on the instance for reporting."""
    if isinstance(spec, str):
        spec = {"name": spec}
    opts = dict(spec)
    name = opts.pop("name")
    sched = registry.create("scheduler", name, **opts)
    sched.spec = {"name": name, **opts}
    return sched
