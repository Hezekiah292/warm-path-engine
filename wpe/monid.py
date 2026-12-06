"""Monid client. Rule 12: only engine code calls Monid.

POST https://api.monid.ai/v1/run  -> {"id": ...}
GET  https://api.monid.ai/v1/runs/<id> -> {"status", "output", "cost"}
Input shape: {"body", "queryParams", "pathParams"}.
"""
import inspect
import json
import os
import time
import urllib.error
import urllib.request

BASE = "https://api.monid.ai/v1"
# A tool id is "provider:endpoint" (e.g. "everyinfra:/linkedin/person_profile"), the
# pair recorded replies carry. POST /run sends them as two fields.


def split_tool(tool):
    provider, _, endpoint = tool.partition(":")
    return provider, endpoint


def reply_cost(reply, default):
    c = (reply or {}).get("cost", default)
    if isinstance(c, dict):
        c = c.get("value", default)
    return float(c if c is not None else default)


def run_id_of(reply):
    return reply.get("runId") or reply.get("id")

DONE, RUNNING, BLOCKED, FAILED = "COMPLETED", "RUNNING", "BLOCKED", "FAILED"


class CodeError(Exception):
    """A 404 on post means our code is wrong (bad path/tool id), never a data gap."""


class LowBalance(Exception):
    pass


class ForbiddenCaller(Exception):
    pass


ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
ALLOWED_CALLERS = {os.path.join(ENGINE_DIR, "steps", "step2_source.py"),
                   os.path.join(ENGINE_DIR, "steps", "step3_sort.py"),
                   os.path.join(ENGINE_DIR, "caller.py"),
                   os.path.join(ENGINE_DIR, "tooltest.py")}


def _check_caller():
    for fr in inspect.stack()[2:6]:
        if os.path.abspath(fr.filename) in ALLOWED_CALLERS:
            return
    raise ForbiddenCaller("rule 12: only engine calling steps may call Monid")


def _is_low_balance(code, body):
    text = (body or "").lower()
    return code == 402 or "insufficient balance" in text or "low balance" in text


KEY_CLIENTS = {"hyviva", "meridius"}  # live key: these clients only; tests (fake/replay) any client


class WrongClient(Exception):
    pass


def client_of(run_dir):
    """<root>/clients/<client>/runs/<run> -> client (Part B runs one level deeper)."""
    parts = os.path.abspath(run_dir).split(os.sep)
    return parts[parts.index("clients") + 1] if "clients" in parts[:-1] else None


def check_key_client(client):
    if (client or "").strip().lower() not in KEY_CLIENTS:
        raise WrongClient(f"the live Monid key is for Hyviva and Meridius warm paths only; client {client!r} refused")


class HttpTransport:
    def __init__(self, client, api_key=None):
        check_key_client(client)
        self.api_key = api_key or os.environ.get("MONID_API_KEY", "")

    def _req(self, method, url, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def post(self, tool, inp):
        provider, endpoint = split_tool(tool)
        return self._req("POST", f"{BASE}/run", {"provider": provider, "endpoint": endpoint, "input": inp})

    def get(self, run_id):
        return self._req("GET", f"{BASE}/runs/{run_id}")

    def discover(self, query):
        return self._req("POST", f"{BASE}/discover", {"query": query})

    def inspect(self, provider, endpoint):
        return self._req("POST", f"{BASE}/inspect", {"provider": provider, "endpoint": endpoint})


def _retry_after(code, text):
    """Seconds to wait on a rate limit (Monid says "Retry after Ns"), else None."""
    if code != 429:
        return None
    import re
    m = re.search(r"[Rr]etry after (\d+(?:\.\d+)?)s", text or "")
    return float(m.group(1)) if m else 1.0


class MonidClient:
    def __init__(self, transport):
        self.t = transport

    def _send(self, fn, *args):
        """A rate-limited request is sent again after Retry-After. A rate-limited post
        created no run, so sending it again is not a second post."""
        while True:
            code, raw = fn(*args)
            text = raw.decode("utf-8", "replace")
            wait = _retry_after(code, text)
            if wait is None:
                return code, raw, text
            time.sleep(wait)

    def post(self, tool, inp):
        _check_caller()
        assert set(inp) <= {"body", "queryParams", "pathParams"}, "bad input shape"
        code, raw, text = self._send(self.t.post, tool, inp)
        if code == 404:
            raise CodeError(f"404 on post for tool {tool!r}: fix the code")
        if _is_low_balance(code, text):
            raise LowBalance(text)
        if code >= 400:
            raise RuntimeError(f"post {code}: {text[:200]}")
        return run_id_of(json.loads(text))

    def get(self, run_id):
        _check_caller()
        code, raw, text = self._send(self.t.get, run_id)
        if _is_low_balance(code, text):
            raise LowBalance(text)
        if code >= 400:
            raise RuntimeError(f"get {code}: {text[:200]}")
        return json.loads(text), raw

    def discover(self, query):
        """Free: endpoints that match a plain-language need."""
        _check_caller()
        code, raw, text = self._send(self.t.discover, query)
        return code, raw

    def inspect(self, tool):
        """Free: the endpoint's input schema and price. Never charged."""
        _check_caller()
        code, raw = self.t.inspect(*split_tool(tool))
        if code == 404:
            raise CodeError(f"404 on inspect for {tool!r}")
        return code, raw

    def wait(self, run_id, poll=0.5, deadline=None):
        while True:
            reply, raw = self.get(run_id)
            if reply.get("status") != RUNNING:
                return reply, raw
            if deadline and time.time() >= deadline:
                return None, None
            time.sleep(poll)


def make_transport(spec, run_dir=None):
    if spec == "http":
        return HttpTransport(client_of(run_dir) if run_dir else None)
    if spec.startswith("fake:"):
        from tests.fake_monid import FakeTransport
        return FakeTransport.from_file(spec[5:])
    if spec.startswith("replay:"):
        from tests.replay_monid import ReplayTransport
        return ReplayTransport.from_file(spec[7:])
    raise ValueError(spec)
