"""Program text -> list[Instr].  "cpu 3; io 2 disk; cpu 4"  (separators: ; , newline)."""
import re

from .process import PCB, Instr


def _conv(tok):
    try:
        return int(tok)
    except ValueError:
        return tok


def parse_program(spec):
    if isinstance(spec, int):
        return [Instr("cpu", (spec,))]
    if isinstance(spec, str):
        parts = [s.strip() for s in re.split(r"[;\n,]", spec) if s.strip()]
        items = [p.split() for p in parts]
    else:
        items = [i.split() if isinstance(i, str) else list(i) for i in spec]
    return [Instr(str(t[0]).lower(), tuple(_conv(a) for a in t[1:])) for t in items]


def make_process(d):
    """Build a PCB from a scenario dict: pid, arrival, priority, program | burst, and optional repeat
    (the whole program runs `repeat` times, handy for loops like "produce 6 items")."""
    program = d["program"] if "program" in d else d["burst"]
    return PCB(pid=str(d["pid"]), program=parse_program(program) * int(d.get("repeat", 1)),
               arrival=int(d.get("arrival", 0)), priority=int(d.get("priority", 0)))
