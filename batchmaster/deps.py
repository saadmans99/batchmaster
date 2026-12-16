"""Job dependencies ("run B after A"). A batch file names its jobs and refers to them by name; a cycle
(A after B, B after A) could never start, so the whole batch is rejected with the cycle spelled out."""
from .deadlock.algorithms import find_cycle


def resolve_batch(specs, existing_ids):
    """Check a batch of job specs before any of them is submitted.

    specs: list of job dicts; `after` may hold names of jobs in this batch or ids of existing jobs.
    Returns the specs in an order where every job comes after the batch jobs it depends on, with each
    `after` split into ("names", [...]) and ("ids", [...]). Raises ValueError on unknown names or a cycle.
    """
    if not isinstance(specs, list) or not specs:
        raise ValueError("a batch needs a non-empty 'jobs' list")
    names = {}
    for i, s in enumerate(specs, 1):
        if not isinstance(s, dict):
            raise ValueError(f"job {i} must be an object")
        n = s.get("name")
        if n is not None:
            if n in names:
                raise ValueError(f"two jobs are named '{n}'")
            names[n] = i - 1
    graph, out = {}, []
    for i, s in enumerate(specs):
        after = s.get("after", [])
        if not isinstance(after, list):
            raise ValueError(f"job {i + 1}: 'after' must be a list")
        dep_names, dep_ids = [], []
        for a in after:
            if isinstance(a, str):
                if a not in names:
                    raise ValueError(f"job '{s.get('name', i + 1)}' depends on unknown job '{a}'")
                if names[a] == i:
                    raise ValueError(f"job '{a}' depends on itself")
                dep_names.append(a)
            elif isinstance(a, int) and not isinstance(a, bool):
                if a not in existing_ids:
                    raise ValueError(f"job '{s.get('name', i + 1)}' depends on unknown job id {a}")
                dep_ids.append(a)
            else:
                raise ValueError("'after' entries must be job names or ids")
        graph[i] = {names[n] for n in dep_names}
        out.append((s, dep_names, dep_ids))
    cycle = find_cycle(graph)
    if cycle:
        label = lambda k: specs[k].get("name", f"job {k + 1}")  # noqa: E731
        raise ValueError("dependency cycle: " + " -> ".join(label(k) for k in cycle))
    order, seen = [], set()

    def visit(k):                       # depth-first topological order
        if k in seen:
            return
        seen.add(k)
        for d in sorted(graph[k]):
            visit(d)
        order.append(k)

    for k in range(len(specs)):
        visit(k)
    return [out[k] for k in order]
