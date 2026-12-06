"""The one platform-wide guard: 600 calls in flight, per-step credits, spend,
stop rule, empties x3, no double charge, raw replies saved verbatim first.

Rules (all "user, 5 Dec"):
* max 600 calls in flight across all steps; no other throttle.
* credits (user, 6 Dec): all 600 go to the first calling step first; after
  that each freed credit goes to the step that needs most at that moment
  (most calls parked), every other step gets whatever is left - dynamic, no
  fixed split. A step's credit count resets once every reply of the calls it
  sent is in.
* repeats (user, 6 Dec): the exact same call (same endpoint + exact same
  input) is answered free from the saved reply; anything else is a new call.
* each call has its own budget; cap = 80 % of the signed total; keep calling
  until 80 % is spent (or the bell); overspend <= $5 is fine; no other spend
  stop. Any Monid charge, empty replies included, counts.
* never double-charge: the same input is never in flight twice; a call whose
  run id is unknown is never re-posted.
* low balance (Monid refuses for balance): stop new calls, ask the user.
* empty reply: try 3 times, then leave it.
* stop rule per call type (user, 6 Dec): >20 % repeats (checked only after
  20 calls), or 20 calls with 0 names (default calls=20 names=0 unless the
  user states another). "proven" is removed.
* price never decides call order (nothing here orders by price).
"""
import asyncio
import json
import time

from .core import MONID_TIME, Log, call_key
from .monid import BLOCKED, CodeError, LowBalance, UnknownRunId

PLATFORM_MAX = 600


def tool_id(t):
    """'fundable /investors' or 'fundable/investors' -> 'fundable/investors'."""
    return "".join(str(t).split()).lower()


def _known_free():
    """Tools measured free ($0 charged) in past raw replies (tool_choice.json)."""
    try:
        import json as _j
        from pathlib import Path as _P
        table = _j.loads((_P(__file__).parent / "tool_choice.json").read_text())["table"]
        return {tool_id(k) for k, v in table.items() if "#" not in k and v["calls"] and v["cost"] == 0}
    except (OSError, ValueError, KeyError):
        return set()


KNOWN_FREE = _known_free()
OVERSPEND_OK = 5.0
EMPTY_TRIES = 3
# Only used to keep in-flight spend inside cap + $5 before a price is seen.
FIRST_ESTIMATE = {"anyapi": 0.07, "fundable": 0.06, "everyinfra": 0.001, "outbound.dev": 0.002, "fuseai": 0.002}
UNKNOWN_ESTIMATE = 0.10


def has_content(out):
    if not out:
        return False
    if isinstance(out, list):
        return len(out) > 0
    if isinstance(out, dict):
        if out.get("found") is False or out.get("status") == "not_found":
            return False
        lists = []
        stack = [out]
        while stack:
            d = stack.pop()
            for v in d.values():
                if isinstance(v, list):
                    lists.append(v)
                elif isinstance(v, dict):
                    stack.append(v)
        if lists:
            return any(len(x) > 0 for x in lists)
        return True
    return True


def charge_of(rec):
    cost = rec.get("cost")
    if isinstance(cost, dict) and cost.get("value") is not None:
        return float(cost["value"])
    if rec.get("status") == "REFUSED":
        return 0.0
    http = (rec.get("providerResponse") or {}).get("httpStatus")
    if http not in (None, 200):
        return 0.0
    amt = ((rec.get("price") or {}).get("amount") or {}).get("value")
    return float(amt) * float(rec.get("billedUnits") or 1) if amt is not None else 0.0


class CallType:
    def __init__(self, ct):
        self.ct = ct
        self.posted = 0
        self.repeats = 0
        self.names = 0
        self.stopped = None
        self.replied = 0

    @property
    def requests(self):
        return self.posted + self.repeats


class Credits:
    def __init__(self):
        self.used = 0
        self.inflight = 0
        self.resets = 0
        self.parked = []
        self.max_inflight = 0
        self.granted = 0


def posted_no_reply(runs_rows, raw_rows):
    """key -> latest runs row, for every posted runId whose key has no reply yet."""
    replied = {r["key"] for r in raw_rows}
    out = {}
    for r in runs_rows:
        if r.get("runId") and r["key"] not in replied:
            out[r["key"]] = dict(r)
    return out


class Guard:
    def __init__(self, sup, monid, budget_total, stop_rule, resume=False, platform_max=PLATFORM_MAX,
                 tools=(), free_tools_approved=(), hard_stop=False, limit=None):
        self.sup = sup
        # only tools the user entered at intake are ever called (user, 6 Dec)
        self.allowed = {tool_id(t) for t in tools}
        # free tools are never used unless the user approved them at intake (user, 6 Dec)
        self.free_ok = {tool_id(t) for t in free_tools_approved}
        self.free = set(KNOWN_FREE)
        self.refused_tools = {}
        self.platform_max = min(platform_max, PLATFORM_MAX)
        self.first_caller = None
        self.grant_log = []
        self.monid = monid
        self.total = float(budget_total)
        # cap = 80% of the signed total, or after a top-up: spent before it + amount added
        self.cap = float(limit) if limit is not None else 0.8 * self.total
        self.hard_stop = bool(hard_stop)
        self.overspend_ok = 0.0 if self.hard_stop else OVERSPEND_OK  # hard stop: no overspend at all
        self.stop_rule = stop_rule  # {"calls":20,"names":0}
        self.spent = 0.0
        self.reserved = 0.0
        self.est = dict(FIRST_ESTIMATE)
        self.est_ep = {}
        self.types = {}
        self.credits = {}
        self.inflight_total = 0
        self.max_inflight_total = 0
        self.live = {}  # key -> {"future","entry"}
        self.done = {}
        self.unknown = set()
        self.runid_of = {}
        self.halted = None
        self.spend_reached = False
        self.dropping = False
        rd = sup.run_dir
        self.raw = Log(rd / "raw_replies.jsonl")
        self.runs = Log(rd / "runs_posted.jsonl")
        self.unfinished = Log(rd / "unfinished.jsonl")
        self.spendlog = Log(rd / "spend.jsonl")
        self.cancelled = Log(rd / "cancelled.jsonl")
        self.unfinished_keys = {r["key"] for r in self.unfinished.rows}
        self.posts = 0
        self.posted_no_reply = {}
        self.attempt_base = {}  # key -> highest attempt already logged; re-posts number on from it
        if resume:
            for r in self.spendlog.rows:
                self.spent += r.get("charge", 0.0)
                ep = str(r.get("key", "")).split("|")[0]
                if r.get("charge", 0.0) > 0 and ep:
                    self.est_ep[ep] = max(self.est_ep.get(ep, 0.0), r["charge"])
            for r in self.raw.rows:
                if has_content((r.get("record") or {}).get("output")) or r["key"] not in self.done:
                    self.done[r["key"]] = r["record"]
            # posted, never answered (user, 6 Dec)
            self.posted_no_reply = posted_no_reply(self.runs.rows, self.raw.rows)
            cancelled = {r["runId"] for r in self.cancelled.rows if r.get("status") == "cancelled" or r.get("repost")}
            for r in self.runs.rows:
                if r.get("runId"):
                    self.runid_of[r["key"]] = r["runId"]
                if r.get("unknown"):
                    self.unknown.add(r["key"])
                self.attempt_base[r["key"]] = max(self.attempt_base.get(r["key"], 0), r.get("attempt") or 0)
            for k, r in self.posted_no_reply.items():
                if r["runId"] in cancelled:
                    # cancelled at Monid by the user's cancel-repost command: posted
                    # again as a NEW call with a new attempt number; old runId not polled
                    self.runid_of.pop(k, None)
                    r["repost"] = True

    def _n(self, key, attempt, known):
        """Logged attempt number: a polled posted run keeps its number; a re-post numbers on."""
        return attempt if known else self.attempt_base.get(key, 0) + attempt

    # ---- registration ----------------------------------------------------
    def register(self, names):
        for n in names:
            self.credits[n] = Credits()

    def ctype(self, provider, endpoint):
        ct = provider + endpoint
        if ct not in self.types:
            self.types[ct] = CallType(ct)
        return self.types[ct]

    # ---- stop rule ---------------------------------------------------------
    def tally(self, provider, endpoint, status, names=0):
        """Called by a step after it has read one reply. Only fresh replies count."""
        t = self.ctype(provider, endpoint)
        if status not in ("ok", "empty"):
            return
        t.replied += 1
        t.names += names
        self._check_stop(t)

    def _check_stop(self, t):
        if t.stopped:
            return
        if t.requests >= 20 and t.repeats / t.requests > 0.20:
            t.stopped = f"repeats {t.repeats}/{t.requests} > 20%"
        r = self.stop_rule
        # calls counted once their reply has been read, so names are never behind
        if t.replied >= r["calls"] and t.names <= r["names"]:
            t.stopped = f"calls={t.replied} names={t.names}"

    # ---- credits -----------------------------------------------------------
    def _grant(self, wname):
        c = self.credits[wname]
        c.used += 1
        c.granted += 1
        c.inflight += 1
        c.max_inflight = max(c.max_inflight, c.inflight)
        self.inflight_total += 1
        self.max_inflight_total = max(self.max_inflight_total, self.inflight_total)
        self.grant_log.append(wname)
        assert self.inflight_total <= self.platform_max

    def _neediest(self):
        """First calling step first; then the step with the most calls parked now."""
        fc = self.credits.get(self.first_caller)
        if fc and fc.parked:
            return self.first_caller
        best = max(self.credits.items(), key=lambda kv: len(kv[1].parked), default=(None, None))
        return best[0] if best[1] and best[1].parked else None

    async def _take_credit(self, wname):
        if self.first_caller is None:
            self.first_caller = wname
        if self.inflight_total < self.platform_max and self._neediest() is None:
            self._grant(wname)
            return
        fut = asyncio.get_running_loop().create_future()
        self.credits[wname].parked.append(fut)
        await fut  # granted by _give_back the moment a credit frees (Monid time)

    def _give_back(self, wname):
        c = self.credits[wname]
        c.inflight -= 1
        self.inflight_total -= 1
        if c.inflight == 0 and not c.parked:
            c.used = 0  # every reply of the calls this step sent is in
            c.resets += 1
        while self.inflight_total < self.platform_max:
            who = self._neediest()
            if who is None:
                break
            fut = self.credits[who].parked.pop(0)
            if not fut.done():
                self._grant(who)
                fut.set_result(True)

    # ---- spend ---------------------------------------------------------------
    def _estimate(self, provider, endpoint, inp):
        """Highest charge seen for this endpoint (or a first guess) - per row when
        the call asks for a page of rows - so in-flight spend stays inside cap + $5.
        (Replay 6 Dec: a flat $0.06 guess for a $0.60 ten-row Fundable call let 49
        calls fly at once and overspend by $5.14; fixed.)"""
        ep = provider + endpoint
        rows = ((inp or {}).get("body") or {}).get("page_size") or 1
        if ep in self.est_ep:
            return self.est_ep[ep]
        return self.est.get(provider, UNKNOWN_ESTIMATE) * (rows if provider == "fundable" else 1)

    def _spend_ok(self, provider, endpoint="", inp=None):
        if self.spent >= self.cap:
            self.spend_reached = True
            return False
        est = self._estimate(provider, endpoint, inp)
        return self.spent + self.reserved + est <= self.cap + self.overspend_ok

    def _charge(self, provider, key, rec, wname):
        ch = charge_of(rec)
        cost = rec.get("cost")
        if (isinstance(cost, dict) and cost.get("value") == 0 and rec.get("status") == "COMPLETED"
                and (rec.get("providerResponse") or {}).get("httpStatus") in (None, 200)):
            self.free.add(tool_id(rec.get("provider", provider) + rec.get("endpoint", "")))
        self.spent += ch
        if ch > 0:
            ep = rec.get("provider", provider) + rec.get("endpoint", "")
            self.est_ep[ep] = max(self.est_ep.get(ep, 0.0), ch)
        self.spendlog.append({"key": key, "runId": rec.get("runId"), "charge": ch, "spent": self.spent, "worker": wname})
        if self.spent >= self.cap:
            self.spend_reached = True

    # ---- the call ------------------------------------------------------------
    async def call(self, w, provider, endpoint, inp, origin):
        acc = MONID_TIME.get()
        t0 = time.monotonic()
        try:
            return await self._call(w, provider, endpoint, inp, origin)
        finally:
            if acc is not None:
                acc[0] += time.monotonic() - t0

    async def _call(self, w, provider, endpoint, inp, origin):
        t = self.ctype(provider, endpoint)
        key = call_key(provider, endpoint, inp)
        tool = tool_id(provider + endpoint)
        if tool not in self.allowed:
            self.refused_tools[tool] = "not entered at intake"
            return {"status": "tool not entered at intake", "tool": tool}
        if tool in self.free and tool not in self.free_ok:
            self.refused_tools[tool] = "free tool not approved"
            return {"status": "free tool not approved", "tool": tool}
        if self.halted:
            return {"status": "halted", "why": self.halted}
        if self.dropping:
            return {"status": "dropped"}
        if key in self.done:
            t.repeats += 1
            self._check_stop(t)
            return {"status": "repeat", "record": self.done[key], "key": key}
        if key in self.live:  # same input never in flight twice
            return await asyncio.shield(self.live[key]["future"])
        if key in self.unknown:
            return {"status": "unknown-run-id", "key": key}
        if t.stopped and key not in self.runid_of:
            return {"status": "stopped", "why": t.stopped}
        fut = asyncio.get_running_loop().create_future()
        entry = {"key": key, "provider": provider, "endpoint": endpoint, "input": inp,
                 "worker": w.name, "origin": origin, "runId": self.runid_of.get(key), "attempt": 0}
        self.live[key] = {"future": fut, "entry": entry}
        result = {"status": "left"}
        try:
            result = await self._attempts(w, t, provider, endpoint, inp, key, entry)
        finally:
            self.live.pop(key, None)
            if not fut.done():
                fut.set_result(result)
        return result

    async def _attempts(self, w, t, provider, endpoint, inp, key, entry):
        rec = None
        attempt, empties = 0, 0
        while empties < EMPTY_TRIES:
            attempt += 1  # every post (or poll of a known run) is its own attempt
            entry["attempt"] = attempt
            if self.dropping:
                return {"status": "dropped"}
            if self.halted:
                return {"status": "halted", "why": self.halted}
            known = entry.get("runId") if attempt == 1 else None
            if t.stopped and not known:  # a run already posted is always fetched, never dropped
                return {"status": "stopped", "why": t.stopped}
            if not known and not self._spend_ok(provider, endpoint, inp):
                return {"status": "spend-cap", "spent": self.spent}
            await self._take_credit(w.name)
            if not known and (self.dropping or not self._spend_ok(provider, endpoint, inp)):
                self._give_back(w.name)
                return {"status": "dropped"} if self.dropping else {"status": "spend-cap", "spent": self.spent}
            est = self._estimate(provider, endpoint, inp)
            self.reserved += est
            t_post = self.sup.clock()
            try:
                if known:
                    rec = await self.monid.poll(known)
                else:
                    try:
                        run_id, first = await self.monid.post_run(provider, endpoint, inp)
                    except UnknownRunId as e:
                        self.unknown.add(key)
                        self.runs.append({"key": key, "runId": None, "unknown": True, "why": str(e), "worker": w.name})
                        return {"status": "unknown-run-id", "key": key}
                    except CodeError as e:
                        # a wrong path is our bug: stop calling, never count it as an empty reply
                        self.halted = "code error: " + str(e)
                        self.runs.append({"key": key, "runId": None, "code_error": str(e), "worker": w.name})
                        self.sup.on_low_balance(self.halted)
                        return {"status": "code-error", "why": self.halted}
                    except LowBalance as e:
                        self.halted = "low balance: " + str(e)
                        self.sup.on_low_balance(self.halted)
                        return {"status": "halted", "why": self.halted}
                    self.posts += 1
                    t.posted += 1
                    entry["runId"] = run_id
                    self.runs.append({"key": key, "runId": run_id, "attempt": self._n(key, attempt, known), "worker": w.name,
                                      "provider": provider, "endpoint": endpoint, "input": inp,
                                      "origin": entry.get("origin")})
                    rec = await self.monid.poll(run_id, first) if run_id else first
            finally:
                self.reserved -= est
                self._give_back(w.name)
            if rec.get("status") == BLOCKED:
                # Monid blocked this run: not a reply, not empty, no charge. Logged,
                # then posted again as a NEW call (new attempt number), normal rules.
                self.cancelled.append({"key": key, "runId": entry.get("runId") or known, "worker": w.name,
                                       "attempt": self._n(key, attempt, known), "status": "blocked",
                                       "repost": True, "by": "engine", "record": rec})
                entry["runId"] = None
                if known:
                    self.attempt_base[key] = self.attempt_base.get(key, 0) - 1  # next post numbers on from the old one
                continue
            # raw reply saved verbatim, append-only, before anybody parses it
            self.raw.append({"key": key, "provider": provider, "endpoint": endpoint, "input": inp,
                             "attempt": self._n(key, attempt, known), "worker": w.name, "t_post": t_post, "t_reply": self.sup.clock(),
                             "record": rec})
            self._charge(provider, key, rec, w.name)
            self._check_stop(t)
            if has_content(rec.get("output")):
                self.done[key] = rec
                return {"status": "ok", "record": rec, "key": key, "attempts": attempt}
            if rec.get("status") == "REFUSED":
                # refused before any run existed (no reply to give): not an empty
                # reply, so it is not re-tried
                self.done[key] = rec
                return {"status": "refused", "record": rec, "key": key, "attempts": attempt}
            empties += 1
            entry["runId"] = None
        self.done[key] = rec
        return {"status": "empty", "record": rec, "key": key, "attempts": attempt}

    # ---- bell ----------------------------------------------------------------
    def drop_and_log(self, workers=None):
        """At the bell (workers=None): stop new calls, log each unfinished call once,
        uniquely. With workers: only those clients' calls (approved code change)."""
        if workers is None:
            self.dropping = True
        n = 0
        for key, v in list(self.live.items()):
            if workers is not None and v["entry"]["worker"] not in workers:
                continue
            if key in self.unfinished_keys:
                continue
            self.unfinished_keys.add(key)
            e = v["entry"]
            self.unfinished.append({k: e[k] for k in ("key", "provider", "endpoint", "input", "worker", "origin", "runId", "attempt")})
            n += 1
        for name, c in self.credits.items():
            if workers is not None and name not in workers:
                continue
            for fut in c.parked:
                if not fut.done():
                    fut.cancel()
            c.parked.clear()
        return n

    def report(self):
        return {
            "spent": round(self.spent, 6), "cap": self.cap, "total": self.total, "posts": self.posts,
            "max_inflight": self.max_inflight_total,
            "credits": {k: {"granted": c.granted, "resets": c.resets, "max_inflight": c.max_inflight} for k, c in self.credits.items()},
            "first_caller": self.first_caller,
            "types": {k: {"posted": t.posted, "replied": t.replied, "repeats": t.repeats, "names": t.names, "stopped": t.stopped} for k, t in self.types.items()},
            "halted": self.halted, "refused_tools": self.refused_tools,
        }
