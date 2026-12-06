"""Monid HTTP client, written from the reply shapes only.

Base https://api.monid.ai/v1, header "Authorization: Bearer $MONID_API_KEY".
POST /runs {provider, endpoint, input} -> {runId, status, ...}
GET  /runs/{runId} -> run record {provider, endpoint, input, runId, status,
     output, providerResponse, price, cost, resultCount, billedUnits, ...}

Only this module touches the network. Polling: 0.25 s then backoff
(user, 5 Dec). A 429 "Rate limited. Retry after Ns." pauses that endpoint
only for N s (user, 5 Dec). Not a step file: Monid time may pass here.
"""
import asyncio
import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = "https://api.monid.ai/v1"
# BLOCKED (user, 6 Dec): Monid blocked the run (balance ran low). Terminal: not a
# reply, not empty, no charge; the call is re-posted as a new call.
BLOCKED = "BLOCKED"
DONE = {"COMPLETED", "FAILED", "ERROR", "CANCELLED", "TIMED_OUT", BLOCKED}
# Poll every 0.25 s, no backoff growth (audit 6 Dec: a growing backoff, up to 4 s,
# held each landed reply back; removed).
POLL_EVERY = 0.25


class UnknownRunId(Exception):
    """POST outcome unknown: never re-posted (no double charge)."""


class CodeError(Exception):
    """The engine called a path Monid does not have (404/405 on post): a bug in our code, not an empty reply."""


def wire_input(inp):
    """Monid input shape: {"body", "queryParams", "pathParams"} (saved hint: POST /v1/run)."""
    inp = dict(inp or {})
    inp.setdefault("body", {})
    inp.setdefault("queryParams", {})
    inp.setdefault("pathParams", {})
    return inp


RUN_PATH = "/run"          # POST https://api.monid.ai/v1/run
RESULT_PATH = "/runs/"     # GET  https://api.monid.ai/v1/runs/<runId>
# Stop/cancel a run: NOT in any saved hint (only /run, /runs/<id>, /discover,
# /inspect, /wallet/topup/sessions are). Not guessed: None until the user gives it.
STOP_PATH = None


class NoStopEndpoint(Exception):
    """No Monid stop-run endpoint is known from the saved hints."""


class LowBalance(Exception):
    pass


class HttpTransport:
    def __init__(self, base=BASE, key=None):
        self.base = base
        self.key = key if key is not None else os.environ.get("MONID_API_KEY", "")
        # audit 6 Dec: asyncio.to_thread's default pool has min(32, cpus+4) threads,
        # a hidden cap of ~32 HTTP requests at a time. Own pool sized for 600 calls
        # in flight, each with a post or a poll open: removed.
        self.pool = ThreadPoolExecutor(max_workers=1200, thread_name_prefix="monid")

    def _do(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.key)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw or b"{}")
            except ValueError:
                return e.code, {"error": raw.decode(errors="replace")}

    async def post(self, path, body):
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._do, "POST", path, body)

    async def get(self, path):
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._do, "GET", path)


def retry_after(body):
    m = re.search(r"Retry after (\d+(?:\.\d+)?)\s*s", json.dumps(body))
    return float(m.group(1)) if m else None


def is_low_balance(code, body):
    text = json.dumps(body).lower()
    return code == 402 or "insufficient balance" in text or "low balance" in text or "insufficient funds" in text


class Monid:
    def __init__(self, transport):
        self.t = transport
        self.hold = {}  # endpoint -> monotonic time its Retry-After ends

    async def _respect_hold(self, ep):
        # re-check after each pause: another 429 may have extended the hold meanwhile
        while (left := self.hold.get(ep, 0) - time.monotonic()) > 0:
            await asyncio.sleep(left)

    async def get_run(self, run_id):
        """One look at a posted run: GET /v1/runs/<runId> (no polling loop)."""
        code, rec = await self.t.get(RESULT_PATH + run_id)
        if code in (404, 405):
            raise CodeError("GET %s%s answered HTTP %s" % (RESULT_PATH, run_id, code))
        return code, rec

    async def stop_run(self, run_id, stop_path=None):
        """Cancel one posted run at Monid. stop_path ("/..../{runId}") must be known."""
        path = stop_path or STOP_PATH
        if not path:
            raise NoStopEndpoint("no Monid stop-run endpoint in the saved hints")
        code, body = await self.t.post(path.replace("{runId}", run_id), {})
        if code in (404, 405):
            raise CodeError("POST %s answered HTTP %s: %s" % (path, code, json.dumps(body)[:300]))
        return code, body

    async def post_run(self, provider, endpoint, inp):
        ep = provider + endpoint
        while True:
            await self._respect_hold(ep)
            try:
                code, body = await self.t.post(RUN_PATH, {"provider": provider, "endpoint": endpoint, "input": wire_input(inp)})
            except Exception as e:
                raise UnknownRunId(repr(e))
            if code == 429:
                ra = retry_after(body) or 1.0
                self.hold[ep] = max(self.hold.get(ep, 0), time.monotonic() + ra)
                continue
            if code in (404, 405):
                raise CodeError("POST %s answered HTTP %s: %s" % (RUN_PATH, code, json.dumps(body)[:300]))
            if is_low_balance(code, body):
                raise LowBalance(json.dumps(body)[:300])
            run_id = (body or {}).get("runId")
            if not run_id:
                if code >= 400 and code != 500 and code < 600:
                    # refused before a run existed: nothing charged
                    return None, {"status": "REFUSED", "providerResponse": {"httpStatus": code}, "output": None, "error": body}
                raise UnknownRunId(json.dumps(body)[:300])
            return run_id, body

    async def poll(self, run_id, first=None):
        rec = first or {}
        while rec.get("status") not in DONE:
            await asyncio.sleep(POLL_EVERY)
            try:
                code, rec = await self.t.get(RESULT_PATH + run_id)
            except Exception:
                rec = {"status": "RUNNING"}
                continue
            if code == 429:
                await asyncio.sleep(retry_after(rec) or 1.0)
                rec = {"status": "RUNNING"}
        return rec
