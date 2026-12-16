"""Protection: domains, the access matrix, copy/owner/switch rights, ACL and capability views.

Rights are plain strings ("read", "write", "execute", ...). A trailing * means the right may be COPIED ("read*");
"owner" lets a domain add or remove any right on that object; "switch" on a domain-object lets a process move
to that domain. Scenario config under "subsystems": {"protection": {...}}:

  matrix        {"D1": {"F1": ["read"], "F2": ["read*", "write"], "D2": ["switch"]}, "D2": {...}}
  domain_of     {"P1": "D1"}              start domain per process (default: the first domain)
  on_violation  "log" (default) | "kill"  what a denied access does

Instructions (1 tick each):  use OBJ RIGHT | switch DOMAIN | grant RIGHT OBJ DOMAIN | revoke RIGHT OBJ DOMAIN
"""
from .errors import SimulationError
from .ops import Outcome
from .process import COST
from .registry import registry
from .sync import UnitOp


class AccessMatrix:
    def __init__(self, matrix):
        self.m = {d: {o: set(r) for o, r in objs.items()} for d, objs in matrix.items()}

    def rights(self, domain, obj):
        return self.m.get(domain, {}).get(obj, set())

    def allowed(self, domain, obj, right):
        r = self.rights(domain, obj)
        return right in r or right + "*" in r

    def can_copy(self, domain, obj, right):
        r = self.rights(domain, obj)
        return right + "*" in r or "owner" in r

    def grant(self, by, right, obj, to):
        """Copy `right` on `obj` into domain `to`. Needs the copyable right (right*) or ownership of obj."""
        if not self.can_copy(by, obj, right):
            return False
        self.m.setdefault(to, {}).setdefault(obj, set()).add(right)
        return True

    def revoke(self, by, right, obj, frm):
        """Only the owner of obj may remove a right from a domain."""
        if "owner" not in self.rights(by, obj):
            return False
        r = self.m.get(frm, {}).get(obj, set())
        r.discard(right)
        r.discard(right + "*")
        return True

    def acl(self, obj):
        """Access-control list: the matrix column for one object: {domain: rights}."""
        return {d: sorted(objs[obj]) for d, objs in self.m.items() if objs.get(obj)}

    def capabilities(self, domain):
        """Capability list: the matrix row for one domain: {object: rights}."""
        return {o: sorted(r) for o, r in self.m.get(domain, {}).items() if r}

    def snapshot(self):
        return {d: {o: sorted(r) for o, r in objs.items() if r} for d, objs in self.m.items()}


@registry.register("subsystem", "protection")
class Protection:
    always = False

    def __init__(self, matrix, domain_of=None, on_violation="log"):
        if on_violation not in ("log", "kill"):
            raise ValueError("on_violation must be log or kill")
        self.matrix = AccessMatrix(matrix)
        self.first = next(iter(matrix), None)
        self.domain_of, self.on_violation = dict(domain_of or {}), on_violation
        self.log_, self.denied = [], 0
        self.k = None

    def attach(self, kernel):
        self.k = kernel

    def domain(self, p):
        return p.ext.setdefault("domain", self.domain_of.get(p.pid, self.first))

    def _record(self, p, op, ok, **kw):
        rec = {"t": self.k.now, "pid": p.pid, "domain": self.domain(p), "op": op, "ok": ok, **kw}
        self.log_.append(rec)
        self.k.log.emit(self.k.now, "prot", p.pid, **{k: v for k, v in rec.items() if k not in ("t", "pid")})
        if not ok:
            self.denied += 1
            if self.on_violation == "kill":
                p.ext["killed"] = f"protection violation: {op} {kw}"
                return Outcome.EXIT
        return Outcome.NEXT

    def use(self, p, obj, right):
        return self._record(p, "use", self.matrix.allowed(self.domain(p), obj, right), obj=obj, right=right)

    def switch(self, p, target):
        ok = "switch" in self.matrix.rights(self.domain(p), target)
        out = self._record(p, "switch", ok, to=target)
        if ok:
            p.ext["domain"] = target
        return out

    def grant(self, p, right, obj, to):
        return self._record(p, "grant", self.matrix.grant(self.domain(p), right, obj, to), right=right, obj=obj, to=to)

    def revoke(self, p, right, obj, frm):
        return self._record(p, "revoke", self.matrix.revoke(self.domain(p), right, obj, frm), right=right, obj=obj, frm=frm)

    def summary(self):
        return {"matrix": self.matrix.snapshot(), "denied": self.denied, "log": self.log_,
                "domains": {p.pid: p.ext.get("domain", self.domain_of.get(p.pid, self.first)) for p in self.k.procs}}


def prot_of(kernel):
    try:
        return kernel.subsystems["protection"]
    except KeyError:
        raise SimulationError("no 'protection' subsystem is configured (add subsystems.protection.matrix)") from None


def _op(name, fn):
    class _Op(UnitOp):
        def act(self, k, p, ins, s):
            return fn(prot_of(k), p, *[str(a) for a in ins.args])
    registry.register("op", name)(_Op)
    COST[name] = lambda args: 1


_op("use", lambda s, p, obj, right: s.use(p, obj, right))
_op("switch", lambda s, p, dom: s.switch(p, dom))
_op("grant", lambda s, p, right, obj, dom: s.grant(p, right, obj, dom))
_op("revoke", lambda s, p, right, obj, dom: s.revoke(p, right, obj, dom))
