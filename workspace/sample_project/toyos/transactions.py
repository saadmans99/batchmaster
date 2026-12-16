"""Atomic transactions: write-ahead-log recovery, conflict serializability,
two-phase locking and timestamp ordering. Pure functions / classes, checked against the classic examples.

A schedule is a list of (txn, op, item) with op "R" or "W", in the order the operations ran.
"""
from .deadlock.algorithms import find_cycle


# ---------------------------------------------------------------- serializability
def precedence_graph(schedule):
    """Edge Ti -> Tj when an operation of Ti conflicts with (same item, at least one write) and precedes one of Tj."""
    g = {t: set() for t, _, _ in schedule}
    for i, (ti, oi, xi) in enumerate(schedule):
        for tj, oj, xj in schedule[i + 1:]:
            if ti != tj and xi == xj and "W" in (oi, oj):
                g[ti].add(tj)
    return g


def conflict_serializable(schedule):
    """Returns (True, an equivalent serial order) or (False, a cycle in the precedence graph)."""
    g = precedence_graph(schedule)
    cyc = find_cycle(g)
    if cyc:
        return False, cyc
    order, seen = [], set()

    def visit(t):
        if t in seen:
            return
        seen.add(t)
        for u in sorted(g[t]):
            visit(u)
        order.append(t)
    for t in sorted(g):
        visit(t)
    return True, order[::-1]


# ---------------------------------------------------------------- two-phase locking
def follows_2pl(txn_ops):
    """txn_ops: {txn: [("lock", item) | ("unlock", item), ...]}. 2PL = a growing phase (locks only) then a shrinking
    phase (unlocks only): a lock requested after the first unlock is a violation. Returns {txn: first_violation | None}."""
    out = {}
    for t, ops in txn_ops.items():
        shrinking, bad = False, None
        for kind, item in ops:
            if kind == "unlock":
                shrinking = True
            elif shrinking:
                bad = f"lock({item}) after the first unlock"
                break
        out[t] = bad
    return out


# ---------------------------------------------------------------- timestamp ordering
def timestamp_ordering(schedule, ts):
    """Run a schedule under the timestamp-ordering protocol. ts: {txn: timestamp}. Returns
    {"decisions": [(txn, op, item, "ok" | "rollback: reason")], "aborted": {txn: reason}, "r_ts", "w_ts"}."""
    r_ts, w_ts, aborted, decisions = {}, {}, {}, []
    for t, op, x in schedule:
        if t in aborted:
            continue
        r, w = r_ts.get(x, 0), w_ts.get(x, 0)
        if op == "R":
            if ts[t] < w:
                aborted[t] = f"read({x}) needs a value already overwritten by a younger transaction (TS {ts[t]} < W-ts {w})"
            else:
                r_ts[x] = max(r, ts[t])
        else:
            if ts[t] < r:
                aborted[t] = f"write({x}) would invalidate a read by a younger transaction (TS {ts[t]} < R-ts {r})"
            elif ts[t] < w:
                aborted[t] = f"write({x}) is already obsolete (TS {ts[t]} < W-ts {w})"
            else:
                w_ts[x] = ts[t]
        decisions.append((t, op, x, "ok" if t not in aborted else "rollback: " + aborted[t]))
    return {"decisions": decisions, "aborted": aborted, "r_ts": r_ts, "w_ts": w_ts}


# ---------------------------------------------------------------- write-ahead logging
class Log:
    """Write-ahead log with records  <T start>  <T, item, old, new>  <T commit>  <checkpoint, active transactions>."""

    def __init__(self):
        self.records = []

    def start(self, t):
        self.records.append(("start", t))

    def write(self, t, item, old, new):
        self.records.append(("write", t, item, old, new))

    def commit(self, t):
        self.records.append(("commit", t))

    def checkpoint(self):
        active = [r[1] for r in self.records if r[0] == "start"
                  and ("commit", r[1]) not in self.records]
        self.records.append(("checkpoint", tuple(active)))

    def recover(self, db):
        """After a crash: REDO every transaction that has both start and commit, UNDO those with start but no commit.
        Only transactions after the last checkpoint (and those active at it) need to be examined.
        Returns {"db", "redo", "undo", "actions"} with `db` the recovered state."""
        db, recs = dict(db), self.records
        cp = max((i for i, r in enumerate(recs) if r[0] == "checkpoint"), default=None)
        scope = set(recs[cp][1]) if cp is not None else set()
        tail = recs[cp + 1:] if cp is not None else recs
        scope |= {r[1] for r in tail if r[0] == "start"}
        committed = {r[1] for r in recs if r[0] == "commit"}
        redo = [t for t in scope if t in committed]
        undo = [t for t in scope if t not in committed]
        actions = []
        for r in recs:                                         # redo forward, in log order
            if r[0] == "write" and r[1] in redo:
                db[r[2]] = r[4]
                actions.append(f"redo {r[1]}: {r[2]} = {r[4]}")
        for r in reversed(recs):                               # undo backward
            if r[0] == "write" and r[1] in undo:
                db[r[2]] = r[3]
                actions.append(f"undo {r[1]}: {r[2]} = {r[3]}")
        return {"db": db, "redo": sorted(redo), "undo": sorted(undo), "actions": actions}
