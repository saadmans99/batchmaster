"""The `fs` subsystem: file-system instructions for processes, with real disk costs.

  fcreate PATH BYTES | fmkdir PATH | fread PATH [BLOCK] | fappend PATH BYTES | fdelete PATH
  flink SRC DST (hard link) | fsymlink TARGET PATH | fls PATH | fchmod PATH MODE   (MODE in octal digits, e.g. 640)

Each call does its work immediately, then the process sleeps while the resulting block accesses are performed:
through the `disk` subsystem if one is configured (block -> cylinder = block // blocks_per_cylinder, scheduled by the
disk policy), otherwise as a plain delay of access_ticks per block. Errors (no such file, permission denied, no space)
are logged and counted, the process carries on.

Config under "subsystems": {"fs": {...}}:
  blocks, block_size, method (contiguous|linked|fat|indexed), cache_blocks, fat_cached, direct, inodes
  users {"P1": "alice"}  groups {"alice": ["staff"]}   (processes without a user run as root)
  access_ticks, blocks_per_cylinder, preload [{"op": "mkdir", "path": "/home"}, {"op": "create", "path": "/a", "bytes": 3000, "user": "alice"}]
"""
from ..errors import SimulationError
from ..ops import Outcome
from ..process import COST
from ..registry import registry
from ..sync import UnitOp
from .filesystem import FileSystem, FsError


@registry.register("subsystem", "fs")
class Files:
    always = False

    def __init__(self, blocks=256, block_size=512, method="indexed", cache_blocks=0, fat_cached=True, direct=12, inodes=64,
                 users=None, groups=None, access_ticks=2, blocks_per_cylinder=4, preload=None):
        self.fs = FileSystem(blocks, block_size, method, cache_blocks, fat_cached, direct, inodes)
        self.users, self.groups = users or {}, groups or {}
        self.access_ticks, self.bpc, self.preload = access_ticks, blocks_per_cylinder, preload or []
        self.errors, self.denied, self.ops = [], 0, 0
        self.k = None

    def attach(self, kernel):
        self.k = kernel
        for item in self.preload:
            user = self._user(item.get("user", "root"))
            try:
                self._call(item["op"], user, item)
            except FsError as e:
                raise SimulationError(f"fs preload step {item} failed: {e.msg}") from None
        self.fs.stats = {k: 0 for k in self.fs.stats}   # set-up work is not part of the experiment
        self.fs.cache.clear()

    def _user(self, name):
        return (name, self.groups.get(name, []))

    @staticmethod
    def _call_args(op, item):
        if op == "create":
            return (item["path"], int(item["bytes"]))
        if op == "append":
            return (item["path"], int(item["bytes"]))
        if op == "read":
            return (item["path"],) + ((int(item["block"]),) if "block" in item else ())
        if op in ("link", "symlink"):
            return (item["src"] if op == "link" else item["target"], item["dst"] if op == "link" else item["path"])
        if op == "chmod":
            return (item["path"], int(str(item["mode"]), 8))
        return (item["path"],)

    def _call(self, op, user, item):
        args = self._call_args(op, item)
        fn = getattr(self.fs, op)
        if op == "read":
            return fn(args[0], user, args[1] if len(args) > 1 else None)
        if op in ("create", "append"):
            return fn(args[0], args[1], user)
        if op in ("link", "symlink", "chmod"):
            return fn(args[0], args[1], user)
        return fn(args[0], user)

    def run(self, p, op, args):
        item = {"op": op}
        try:
            keys = {"create": ("path", "bytes"), "append": ("path", "bytes"), "read": ("path", "block"), "link": ("src", "dst"),
                    "symlink": ("target", "path"), "chmod": ("path", "mode")}.get(op, ("path",))
            item.update(zip(keys, args))
            res = self._call(op, self._user(self.users.get(p.pid, "root")), item)
        except FsError as e:
            self.ops += 1
            self.errors.append({"t": self.k.now, "pid": p.pid, "op": op, "error": e.msg})
            self.denied += e.msg.startswith("permission denied")
            self.k.log.emit(self.k.now, "fs", p.pid, op=op, ok=False, error=e.msg, args=list(args))
            return Outcome.NEXT
        except (KeyError, ValueError, IndexError) as e:
            raise SimulationError(f"{p.pid}: bad arguments for {op}: {list(args)} ({e})") from None
        self.ops += 1
        acc = res["accesses"]
        self.k.log.emit(self.k.now, "fs", p.pid, op=op, ok=True, args=list(args), reads=sum(1 for a in acc if a[0] == "r"), writes=sum(1 for a in acc if a[0] == "w"))
        if not acc:
            return Outcome.NEXT
        disk = self.k.subsystems.get("disk")
        if disk:
            return disk.submit(p, [b // self.bpc for _, b in acc], ordered=True)
        self.k.devices.request(p, "fsdisk", len(acc) * self.access_ticks)
        self.k.block_reason(p, f"file system: {len(acc)} block access(es)")
        return Outcome.BLOCK

    def summary(self):
        return {**self.fs.stats_summary(), "tree": self.fs.tree(), "errors": self.errors, "denied": self.denied, "ops": self.ops,
                "fsck": self.fs.fsck()}


def fs_of(kernel):
    try:
        return kernel.subsystems["fs"]
    except KeyError:
        raise SimulationError("no 'fs' subsystem is configured (add subsystems.fs to the scenario)") from None


def _op(name, fs_op):
    class _Op(UnitOp):
        def act(self, k, p, ins, s):
            return fs_of(k).run(p, fs_op, ins.args)
    _Op.__name__ = name
    registry.register("op", name)(_Op)
    COST[name] = lambda args: 1


for _name, _fs in [("fcreate", "create"), ("fmkdir", "mkdir"), ("fread", "read"), ("fappend", "append"), ("fdelete", "delete"),
                   ("flink", "link"), ("fsymlink", "symlink"), ("fls", "ls"), ("fchmod", "chmod")]:
    _op(_name, _fs)
