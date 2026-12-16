"""Name -> object registry. Scheduling policies plug in here
so the engine never has to import (or know about) a concrete policy."""


class Registry:
    def __init__(self):
        self._items = {}

    def register(self, kind, name):
        def deco(obj):
            self._items.setdefault(kind, {})[name] = obj
            return obj
        return deco

    def get(self, kind, name):
        try:
            return self._items[kind][name]
        except KeyError:
            have = ", ".join(self.names(kind)) or "none"
            raise KeyError(f"unknown {kind} '{name}' (available: {have})") from None

    def create(self, kind, name, **opts):
        return self.get(kind, name)(**opts)

    def names(self, kind):
        return sorted(self._items.get(kind, {}))


registry = Registry()
