"""One call, end to end. Used by the calling steps only (rule 12).

Rule 4: empty reply -> try 3 times, then leave it.
Rule 5: exact same call answered free from the saved reply; never in flight twice.
Rule 6: at the bell, unfinished calls are dropped and logged once each.
Rule 7: on resume, posted-but-unreplied run IDs are polled, never posted again;
        a run Monid marks BLOCKED is re-sent as a new call.
Rule 9: a low-balance refusal pauses all calls and asks the user once.
"""
import json
import os
import threading
import time

from . import monid
from .io import append_jsonl, read_jsonl
from .rawstore import RawStore, call_key

EMPTY_TRIES = 3


def is_empty(reply):
    out = (reply or {}).get("output")
    return out in (None, "", [], {})


class Caller:
    def __init__(self, run_dir, client, ledger, step):
        self.run_dir, self.client, self.ledger, self.step = run_dir, client, ledger, step
        self.raw = RawStore(run_dir)
        self.posted = os.path.join(run_dir, "posted.jsonl")
        self.replied = os.path.join(run_dir, "replied.jsonl")
        self.dropped = os.path.join(run_dir, "dropped_at_bell.jsonl")
        self.events = os.path.join(run_dir, "events.jsonl")
        self._lock = threading.Lock()
        self.stats = {"cache_hits": 0, "posts": 0, "empty_retries": 0, "blocked_resends": 0, "invalid_input": 0,
                      "call_errors": 0}
        self.skipped_tools = set()  # tools whose input the endpoint refused (400): skipped for the rest of the run
        self.errors = os.path.join(run_dir, "call_errors.jsonl")  # refused calls: logged, the run goes on

    # -- logs --
    def _log_dropped(self, key, info):
        with self._lock:
            seen = {d["key"] for d in read_jsonl(self.dropped)}
            if key not in seen:
                append_jsonl(self.dropped, {"key": key, **info})

    def _wait_unpaused(self):
        while self.ledger.is_paused():
            if self.ledger.bell_rang():
                return False
            time.sleep(0.05)
        return True

    def cached(self, tool, inp):
        data = self.raw.get(call_key(tool, inp))
        return None if data is None else json.loads(data)

    def call(self, investor, tool, inp, price):
        """Returns the reply dict, or None if dropped/left/refused by budget."""
        key = call_key(tool, inp)
        if tool in self.skipped_tools:
            return None
        hit = self.cached(tool, inp)
        if hit is not None:
            self.stats["cache_hits"] += 1
            return hit
        if not self.ledger.claim(key):  # someone else has this exact input in flight
            while not self.ledger.bell_rang():
                hit = self.cached(tool, inp)
                if hit is not None:
                    self.stats["cache_hits"] += 1
                    return hit
                if self.ledger.claim(key):
                    break
                time.sleep(0.02)
            else:
                return None
        try:
            hit = self.cached(tool, inp)  # saved while we waited for our turn: answer free
            if hit is not None:
                self.stats["cache_hits"] += 1
                return hit
            return self._call_claimed(key, investor, tool, inp, price)
        finally:
            self.ledger.unclaim(key)

    def _call_claimed(self, key, investor, tool, inp, price):
        # the listed price is never used for spend: reserve the estimate (highest real charge seen)
        for attempt in range(EMPTY_TRIES):
            while True:
                price = self.ledger.estimate(tool, inp)
                if self.ledger.reserve(investor, self.step, price):
                    break
                # refused only because estimates are still held by calls in flight: wait for their real
                # charges, then ask again; refused on real spend alone: cap or budget reached
                if self.ledger.bell_rang() or (self.ledger.reserved_in_flight(investor) <= 0
                                               and self.ledger.reserved_in_flight() <= 0):
                    return None
                time.sleep(0.01)
            charged = False
            ticket = self.ledger.request(self.step)
            try:
                while not self.ledger.granted(ticket):
                    if self.ledger.bell_rang():
                        self.ledger.cancel(self.step, ticket)
                        self._log_dropped(key, {"investor": investor, "tool": tool, "stage": "waiting"})
                        return None
                    time.sleep(0.002)
                try:
                    reply, raw = self._post_and_wait(key, investor, tool, inp)
                except monid.InvalidInput as e:
                    # logged, that call type skipped; never crashes a thread or stops the run
                    with self._lock:
                        first = tool not in self.skipped_tools
                        self.skipped_tools.add(tool)
                        self.stats["invalid_input"] += 1
                    if first:
                        append_jsonl(self.errors, {"step": self.step, "tool": tool, "investor": investor,
                                                   "error": str(e), "action": "tool skipped for this run",
                                                   "t": time.time()})
                    return None
                except (monid.CodeError, RuntimeError, OSError, ValueError) as e:  # any other refused call: logged, run goes on
                    with self._lock:
                        self.stats["call_errors"] += 1
                    append_jsonl(self.errors, {"step": self.step, "tool": tool, "investor": investor,
                                               "key": key, "error": repr(e)[:500], "t": time.time()})
                    return None
                finally:
                    self.ledger.release(self.step)
                if reply is None:
                    return None
                cost = monid.charge_of(reply)
                if cost is None:  # the reply gives no charge: keep the (high) estimate booked
                    cost = price
                self.ledger.record_charge(tool, cost)
                self.ledger.settle(investor, self.step, price, cost)
                charged = True
                append_jsonl(os.path.join(self.run_dir, "spend.jsonl"),
                             {"investor": investor, "step": self.step, "cost": cost, "run_id": monid.run_id_of(reply)})
                if not is_empty(reply):
                    self.raw.put(key, raw, {"tool": tool, "investor": investor, "step": self.step})
                    return reply
                self.stats["empty_retries"] += 1
            finally:
                if not charged:
                    self.ledger.settle(investor, self.step, price, 0.0)
        append_jsonl(self.events, {"left_empty": key, "tool": tool, "investor": investor})
        return None

    def _post_and_wait(self, key, investor, tool, inp):
        while True:
            if not self._wait_unpaused():
                self._log_dropped(key, {"investor": investor, "tool": tool, "stage": "paused"})
                return None, None
            try:
                run_id = self.client.post(tool, inp)
            except monid.LowBalance as e:
                self.ledger.pause(str(e))
                continue
            self.stats["posts"] += 1
            append_jsonl(self.posted, {"run_id": run_id, "key": key, "tool": tool,
                                       "input": inp, "investor": investor, "step": self.step})
            reply, raw = self.poll(run_id, key, investor, tool)
            if reply is not None and reply.get("status") == monid.BLOCKED:
                self.stats["blocked_resends"] += 1
                continue  # rule 7: BLOCKED -> re-sent as a new call
            return reply, raw

    def poll(self, run_id, key, investor, tool):
        while True:
            try:
                reply, raw = self.client.wait(run_id, poll=monid.POLL, deadline=self.ledger.bell_ts_value())
            except monid.LowBalance as e:
                self.ledger.pause(str(e))
                if not self._wait_unpaused():
                    reply = None
                else:
                    continue
            if reply is None:
                self._log_dropped(key, {"run_id": run_id, "investor": investor, "tool": tool,
                                        "stage": "in_flight"})
                return None, None
            append_jsonl(self.replied, {"run_id": run_id, "status": reply.get("status")})
            if self.raw.get("run-" + str(run_id)) is None:  # every reply saved verbatim, sealed, empty ones too
                self.raw.put("run-" + str(run_id), raw, {"tool": tool, "investor": investor, "step": self.step,
                                                         "call_key": key, "every_reply": True})
            return reply, raw

    def resume_open(self):
        """Rule 7: ask again for every posted run ID that has no reply. Never re-post."""
        replied = {r["run_id"] for r in read_jsonl(self.replied)}
        out = []
        for p in read_jsonl(self.posted):
            if p["run_id"] in replied or p.get("step") != self.step:
                continue
            reply, raw = self.poll(p["run_id"], p["key"], p["investor"], p["tool"])
            if reply is None:
                continue
            cost = monid.charge_of(reply) or 0.0  # a recovered reply's charge counts like any other
            self.ledger.record_charge(p["tool"], cost)
            row = {"investor": p["investor"], "step": self.step, "cost": cost, "run_id": p["run_id"], "resumed": True}
            append_jsonl(os.path.join(self.run_dir, "spend.jsonl"), row)
            self.ledger.seed_spent([row])
            if reply.get("status") == monid.BLOCKED:
                reply = self.call(p["investor"], p["tool"], p["input"], 0.0)
                out.append((p, reply))
                continue
            if not is_empty(reply) and self.raw.get(p["key"]) is None:
                self.raw.put(p["key"], raw, {"tool": p["tool"], "investor": p["investor"],
                                              "step": self.step, "resumed": True})
            out.append((p, reply))
        return out


def drain_open(run_dir, transport_spec, max_wait=600):
    """Rule 8: before a restart, every call still in flight is finished and saved.
    Posted run IDs are polled (never re-posted)."""
    from .ledger import Ledger
    led = Ledger(["s2", "s3", "sd", "b2", "b3"], ["s3", "sd", "b3"], 0, time.time() + max_wait)
    client = monid.MonidClient(monid.make_transport(transport_spec, run_dir))
    saved = 0
    for step in ("s2", "s3", "sd", "b2", "b3"):
        c = Caller(run_dir, client, led, step)
        for p, reply in c.resume_open():
            saved += reply is not None
    return saved
