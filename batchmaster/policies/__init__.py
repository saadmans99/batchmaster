"""Scheduling policies. make_policy("rr:quantum=1.5") or make_policy({"name": "rr", "quantum": 1.5})."""
from ..registry import registry
from . import basic, mlfq  # noqa: F401  (registers the policies)
from .predict import BurstPredictor  # noqa: F401


def _value(v):
    if "/" in v:
        return [_value(x) for x in v.split("/")]
    for conv in (int, float):
        try:
            return conv(v)
        except ValueError:
            pass
    if v.lower() in ("true", "yes", "on"):
        return True
    if v.lower() in ("false", "no", "off"):
        return False
    return v


def parse_spec(spec):
    """'priority:preemptive=1,aging=5' -> ('priority', {'preemptive': 1, 'aging': 5})"""
    if isinstance(spec, dict):
        spec = dict(spec)
        return spec.pop("name"), spec
    name, _, rest = str(spec).strip().partition(":")
    opts = {}
    for part in filter(None, (p.strip() for p in rest.split(","))):
        k, eq, v = part.partition("=")
        if not eq:
            raise ValueError(f"policy option '{part}' must look like key=value")
        opts[k.strip()] = _value(v.strip())
    return name.strip().lower(), opts


def make_policy(spec):
    name, opts = parse_spec(spec)
    try:
        return registry.create("policy", name, **opts)
    except TypeError as e:
        raise ValueError(f"bad options for policy '{name}': {e}") from None


def policy_names():
    return registry.names("policy")


def policy_help():
    return {n: ((registry.get("policy", n).__doc__ or "").strip().splitlines() or [""])[0] for n in policy_names()}
