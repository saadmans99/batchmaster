"""Terminal formatting helpers shared by the CLI, `top` and the benchmark."""
import os
import sys

_COLOR = None
CODES = {"red": "31", "green": "32", "yellow": "33", "blue": "34", "magenta": "35", "cyan": "36",
         "grey": "90", "bold": "1", "dim": "2"}
STATE_COLOR = {"running": "green", "ready": "cyan", "blocked": "red", "waiting": "yellow", "paused": "magenta",
               "done": "grey", "failed": "red", "killed": "red", "cancelled": "grey"}


def use_color():
    global _COLOR
    if _COLOR is None:
        _COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
        if _COLOR and os.name == "nt":
            os.system("")                         # turns on ANSI escape handling in the Windows console
    return _COLOR


def c(text, *styles):
    if not styles or not use_color():
        return str(text)
    return "\x1b[" + ";".join(CODES[s] for s in styles) + "m" + str(text) + "\x1b[0m"


def state(s):
    return c(s, STATE_COLOR.get(s, "bold"))


def dur(s):
    if s is None:
        return "-"
    if s < 60:
        return f"{s:.1f}s"
    m, s = divmod(int(s), 60)
    return f"{m}m{s:02d}s" if m < 60 else f"{m // 60}h{m % 60:02d}m"


def res(d):
    return ", ".join(f"{n} {r}" for r, n in sorted(d.items())) if d else "-"


def bar(frac, width=12):
    if frac is None:
        return " " * width
    full = int(round(max(0.0, min(1.0, frac)) * width))
    return "█" * full + "░" * (width - full)


def _visible(s):
    import re
    return len(re.sub(r"\x1b\[[0-9;]*m", "", str(s)))


def table(rows, headers, max_width=None):
    """Plain text table; cells may contain ANSI colours."""
    cols = len(headers)
    widths = [_visible(h) for h in headers]
    for r in rows:
        for i in range(cols):
            widths[i] = max(widths[i], _visible(r[i]))
    if max_width:                                 # squeeze the last column to fit the screen
        over = sum(widths) + 2 * (cols - 1) - max_width
        if over > 0:
            widths[-1] = max(10, widths[-1] - over)

    def line(cells):
        out = []
        for i, cell in enumerate(cells):
            cell = str(cell)
            if i == cols - 1 and _visible(cell) > widths[i]:
                cell = cell[: widths[i] - 1] + "…"
            out.append(cell + " " * (widths[i] - _visible(cell)))
        return "  ".join(out).rstrip()

    return "\n".join([c(line(headers), "bold")] + [line(r) for r in rows])
