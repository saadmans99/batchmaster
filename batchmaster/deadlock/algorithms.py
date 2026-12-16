"""Deadlock algorithms as pure functions over plain dicts (no engine state needed, so they can be checked
directly against classic matrices).

  available   {resource: units free}
  maximum     {pid: {resource: most the process may ever hold}}      (Banker's "Max")
  allocation  {pid: {resource: units currently held}}
  requests    {pid: {resource: units it is blocked waiting for}}

Resources missing from a dict count as 0. Process order = dict order, which fixes tie-breaking.
"""


def _g(d, r):
    return d.get(r, 0)


def fits(vec, avail):
    """vec <= avail, component-wise."""
    return all(n <= _g(avail, r) for r, n in vec.items())


def need(maximum, allocation):
    return {p: {r: n - _g(allocation.get(p, {}), r) for r, n in m.items()} for p, m in maximum.items()}


# ---------------------------------------------------------------- avoidance: Banker's algorithm
def safety(available, maximum, allocation):
    """Safety algorithm. Returns (safe, sequence, steps): `sequence` is a safe order of completion;
    `steps` records Work after each process finishes (the table usually worked out by hand)."""
    nd = need(maximum, allocation)
    work = dict(available)
    done = {p: False for p in maximum}
    seq, steps, progress = [], [], True
    while progress:
        progress = False
        for p in maximum:
            if not done[p] and fits(nd[p], work):
                for r, n in allocation.get(p, {}).items():
                    work[r] = _g(work, r) + n
                done[p] = True
                seq.append(p)
                steps.append({"process": p, "work": dict(work)})
                progress = True
    return all(done.values()), seq, steps


def check_request(available, maximum, allocation, pid, request):
    """Resource-request algorithm for process `pid`. result is one of:
         "error"  request exceeds the declared maximum claim
         "wait"   not enough resources free right now (reason "unavailable") or granting would be unsafe ("unsafe")
         "grant"  safe to grant; `sequence` is a safe order afterwards"""
    nd = need(maximum, allocation)[pid]
    if any(n > _g(nd, r) for r, n in request.items()):
        return {"result": "error", "reason": "exceeds maximum claim"}
    if not fits(request, available):
        return {"result": "wait", "reason": "unavailable"}
    avail2 = {r: _g(available, r) - _g(request, r) for r in set(available) | set(request)}
    alloc2 = {p: dict(a) for p, a in allocation.items()}
    alloc2.setdefault(pid, {})
    for r, n in request.items():
        alloc2[pid][r] = _g(alloc2[pid], r) + n
    ok, seq, _ = safety(avail2, maximum, alloc2)
    return {"result": "grant", "reason": "safe", "sequence": seq} if ok else {"result": "wait", "reason": "unsafe"}


# ---------------------------------------------------------------- detection
def detect(available, allocation, requests):
    """Detection algorithm for several instances per resource. Returns the deadlocked processes (empty = none).
    A process holding nothing cannot be part of a deadlock; a process that is not blocked has an all-zero request."""
    work = dict(available)
    done = {p: not any(a.values()) for p, a in allocation.items()}
    progress = True
    while progress:
        progress = False
        for p in allocation:
            if not done[p] and fits(requests.get(p, {}), work):
                for r, n in allocation[p].items():
                    work[r] = _g(work, r) + n
                done[p] = True
                progress = True
    return [p for p in allocation if not done[p]]


# ---------------------------------------------------------------- graphs
def wait_for_graph(allocation, requests):
    """p -> {q}: p is blocked on a resource that q currently holds (exact for single-instance resources)."""
    g = {p: set() for p in allocation}
    for p, req in requests.items():
        for r, n in req.items():
            if n > 0:
                g[p] |= {q for q, a in allocation.items() if q != p and _g(a, r) > 0}
    return g


def rag_graph(allocation, requests):
    """Resource-allocation graph as adjacency: ('p', pid) -> ('r', R) for a request edge,
    ('r', R) -> ('p', pid) for an assignment edge."""
    g = {}
    for p, req in requests.items():
        for r, n in req.items():
            if n > 0:
                g.setdefault(("p", p), set()).add(("r", r))
    for p, a in allocation.items():
        for r, n in a.items():
            if n > 0:
                g.setdefault(("r", r), set()).add(("p", p))
    return g


def rag_edges(allocation, requests):
    """The same graph as a flat list, for printing / drawing: kind is "request" (P -> R) or "assign" (R -> P)."""
    edges = [{"kind": "request", "from": p, "to": r, "n": n} for p, req in requests.items() for r, n in req.items() if n > 0]
    edges += [{"kind": "assign", "from": r, "to": p, "n": n} for p, a in allocation.items() for r, n in a.items() if n > 0]
    return edges


def find_cycle(graph):
    """First cycle found by depth-first search as a list of nodes (first node repeated at the end), or None."""
    state, stack = {}, []

    def dfs(u):
        state[u] = 1
        stack.append(u)
        for v in sorted(graph.get(u, ()), key=str):
            if state.get(v) == 1:
                return stack[stack.index(v):] + [v]
            if v not in state:
                found = dfs(v)
                if found:
                    return found
        stack.pop()
        state[u] = 2
        return None

    for node in list(graph):
        if node not in state:
            found = dfs(node)
            if found:
                return found
    return None
