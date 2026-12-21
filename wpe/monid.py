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


def charge_of(rec):
    """The real charge of a reply (as the investor engine): cost.value, else price.amount * billedUnits;
    0 for a refused or non-200 reply; None when the reply says nothing (the caller then keeps its estimate)."""
    rec = rec or {}
    cost = rec.get("cost")
    if isinstance(cost, dict) and cost.get("value") is not None:
        return float(cost["value"])
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        return float(cost)
    if rec.get("status") == "REFUSED":
        return 0.0
    http = (rec.get("providerResponse") or {}).get("httpStatus")
    if http not in (None, 200):
        return 0.0
    amt = ((rec.get("price") or {}).get("amount") or {}).get("value")
    if amt is not None:
        return float(amt) * float(rec.get("billedUnits") or 1)
    return None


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


class InvalidInput(Exception):
    """A 400 on post: the endpoint refused our input (e.g. a wrong type). No run, no charge."""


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


KEY_CLIENTS = {"hyviva", "meridius", "qikdx", "telldus"}  # live key: these clients only (each on its own environment and key); tests (fake/replay) any client


class WrongClient(Exception):
    pass


def client_of(run_dir):
    """<root>/clients/<client>/runs/<run> -> client (Part B runs one level deeper)."""
    parts = os.path.abspath(run_dir).split(os.sep)
    return parts[parts.index("clients") + 1] if "clients" in parts[:-1] else None


def check_key_client(client):
    if (client or "").strip().lower() not in KEY_CLIENTS:
        raise WrongClient(f"the live Monid key is for Hyviva, Meridius, QikDx and Telldus warm paths only; client {client!r} refused")


POLL = 0.25          # every run is checked every 0.25 s, fixed, no backoff (as the investor engine)
BUSY_WAITS = (1, 2, 4, 8, 16)  # a 5xx is sent again after these waits (31 s in all), then logged
NOTFOUND_TRIES = 3             # a 404 on post is sent again this many times, then logged and skipped
POOL = 1200          # own HTTP pool of 1200 connections
IN_FLIGHT = 600      # at most 600 requests open at once (each a post or a poll)


class HttpTransport:
    def __init__(self, client, api_key=None):
        check_key_client(client)
        self.api_key = api_key or os.environ.get("MONID_API_KEY", "")
        import threading
        import requests
        from requests.adapters import HTTPAdapter
        self.session = requests.Session()
        ad = HTTPAdapter(pool_connections=POOL, pool_maxsize=POOL, max_retries=0)
        self.session.mount("https://", ad)
        self.session.mount("http://", ad)
        self.gate = threading.BoundedSemaphore(IN_FLIGHT)

    def _req(self, method, url, payload=None):
        with self.gate:
            r = self.session.request(method, url, json=payload, timeout=60, headers={
                "Authorization": f"Bearer {self.api_key}"})
            return r.status_code, r.content

    def post(self, tool, inp):
        provider, endpoint = split_tool(tool)
        return self._req("POST", f"{BASE}/run", {"provider": provider, "endpoint": endpoint, "input": inp})

    def get(self, run_id):
        return self._req("GET", f"{BASE}/runs/{run_id}")

    def discover(self, query):
        return self._req("POST", f"{BASE}/discover", {"query": query})

    def whoami(self):  # free: which workspace this key belongs to
        return self._req("GET", f"{BASE}/auth/whoami")

    def balance(self):  # free: the workspace wallet balance
        return self._req("GET", f"{BASE}/wallet/balance")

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
        import threading
        self._blocked = {}  # endpoint -> time its 429 Retry-After ends (that endpoint only)
        self._blk_lock = threading.Lock()

    def _endpoint_of(self, fn, args):
        if fn == getattr(self.t, "post", None) and args:
            return args[0]
        return None  # a poll has no endpoint: never held by another endpoint's 429

    def _send(self, fn, *args):
        """A rate-limited request is sent again after Retry-After. Only that endpoint waits;
        other endpoints keep going. A rate-limited post created no run, so sending it again
        is not a second post."""
        ep = self._endpoint_of(fn, args)
        busy = missing = 0
        while True:
            if ep is not None:
                with self._blk_lock:
                    until = self._blocked.get(ep, 0)
                if until > time.time():
                    time.sleep(until - time.time())
            code, raw = fn(*args)
            text = raw.decode("utf-8", "replace")
            wait = _retry_after(code, text)
            if wait is None and code >= 500 and busy < len(BUSY_WAITS):
                # Monid busy (503 or other 5xx): no run was made or the reply was not given;
                # wait and send the same request again instead of dropping the call
                time.sleep(BUSY_WAITS[busy])
                busy += 1
                continue
            if wait is None and code == 404 and fn == getattr(self.t, "post", None) and missing < NOTFOUND_TRIES:
                # a 404 on a tool that works for other calls is Monid's, not ours: try again
                time.sleep(1.0)
                missing += 1
                continue
            if wait is None:
                return code, raw, text
            if ep is not None:
                with self._blk_lock:
                    self._blocked[ep] = max(self._blocked.get(ep, 0), time.time() + wait)
            else:
                time.sleep(wait)

    def post(self, tool, inp):
        _check_caller()
        assert set(inp) <= {"body", "queryParams", "pathParams"}, "bad input shape"
        code, raw, text = self._send(self.t.post, tool, inp)
        if code == 404:
            raise CodeError(f"404 on post for tool {tool!r}: fix the code")
        if _is_low_balance(code, text):
            raise LowBalance(text)
        if code == 400:
            raise InvalidInput(f"400 on post for tool {tool!r}: {text[:300]}")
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

    def wait(self, run_id, poll=POLL, deadline=None):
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
