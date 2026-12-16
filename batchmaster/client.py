"""Talks to a running server. The server's address and token are read from <state>/server.json."""
import json
import os
import urllib.error
import urllib.request


def default_home():
    return os.environ.get("BATCHMASTER_HOME") or os.path.join(os.path.expanduser("~"), ".batchmaster")


class ServerNotRunning(Exception):
    pass


class ApiError(Exception):
    pass


class Client:
    def __init__(self, home=None, url=None, token=None):
        if url is None:
            info = os.path.join(home or default_home(), "server.json")
            try:
                with open(info, encoding="utf-8") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                raise ServerNotRunning("no server is running (start one with: python -m batchmaster serve)") from None
            url, token = d["url"], d["token"]
        self.url, self.token = url.rstrip("/"), token

    def call(self, method, path, body=None, timeout=10):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"X-Token": self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error", str(e))
            except ValueError:
                msg = str(e)
            raise ApiError(msg) from None
        except urllib.error.URLError:
            raise ServerNotRunning(f"cannot reach the server at {self.url} (is it still running?)") from None

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body or {}, **kw)
