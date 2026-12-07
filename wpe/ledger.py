"""Platform-wide coordinator shared by every step process (served by a Manager).

Rule 2: 600 calls in flight platform-wide; credits first to the first calling step,
        then to whichever step has the most calls waiting; a step's credits reset
        once all its replies are in.
Rule 3: per-investor cap, 80% per calling step (last calling step may use the rest),
        leftover from finished investors raises running investors' caps, total budget.
Rule 5: the same input is never in flight twice.
Rule 9: low balance pauses all calls.
"""
import threading
import time
from multiprocessing.managers import BaseManager

MAX_IN_FLIGHT = 600
STEP_SHARE = 0.80
# Spend guard, copied from the investor engine (engine3/guard.py): listed prices are never trusted.
# Before a call, reserve an ESTIMATE = the highest real charge seen for that endpoint, else a high first
# guess (times the rows asked for, for tools that may bill per row/result). After the reply the real
# charge is booked and that endpoint's estimate raised to it.
OVERSPEND_OK = 5.0
FIRST_ESTIMATE = {"anyapi": 0.07, "fundable": 0.06, "everyinfra": 0.001, "outbound.dev": 0.002, "fuseai": 0.002}
UNKNOWN_ESTIMATE = 0.10
ROW_FIELDS = ("limit", "maxItems", "page_size", "count", "max_results")


def rows_asked(inp):
    for part in ("body", "queryParams"):
        d = (inp or {}).get(part) or {}
        for f in ROW_FIELDS:
            v = d.get(f)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 1:
                return int(v)
    return 1


def first_estimate(tool, inp):
    provider = tool.split(":", 1)[0]
    base = FIRST_ESTIMATE.get(provider, UNKNOWN_ESTIMATE)
    return base * rows_asked(inp)


class Ledger:
    def __init__(self, calling_steps, last_calling_step, total_budget, bell_ts, approval_secret=b"",
                 overspend_ok=0.0):
        self.lock = threading.RLock()
        self.overspend_ok = float(overspend_ok)  # total budget may be passed by at most this ($0 = hard stop)
        self.est_ep = {}  # tool -> highest real charge seen
        self.reserved = {}  # investor -> estimates of calls in flight (not yet replaced by real charges)
        self._secret = approval_secret
        self.approved = set()
        self.calling_steps = list(calling_steps)
        self.last_calling = set([last_calling_step] if isinstance(last_calling_step, str) else last_calling_step)
        self.total_budget = float(total_budget)
        self.bell_ts = float(bell_ts)
        # credits, the investor sourcing engine's way: a step asks for a credit; if
        # one is free and nobody is parked it is granted at once, otherwise the call
        # is parked (first in, first out) and handed a credit the moment one frees.
        self.inflight = {s: 0 for s in calling_steps}
        self.used = {s: 0 for s in calling_steps}
        self.resets = {s: 0 for s in calling_steps}
        self.parked = {s: [] for s in calling_steps}
        self.granted_tickets = set()
        self.first_caller = None
        self.inflight_total = 0
        self._ticket = 0
        self.peak_total = 0
        self.caps, self.spent, self.running = {}, {}, set()
        self.claims = set()
        self.paused = False
        self.low_balance_msg = None

    # ---- credits (rule 2) ----
    def _grant(self, step):
        self.inflight[step] += 1
        self.used[step] += 1
        self.inflight_total += 1
        self.peak_total = max(self.peak_total, self.inflight_total)
        assert self.inflight_total <= MAX_IN_FLIGHT

    def _neediest(self):
        """First calling step first; then the step with the most calls parked now."""
        fc = self.first_caller
        if fc is not None and self.parked[fc]:
            return fc
        best = max(self.calling_steps, key=lambda s: len(self.parked[s]))
        return best if self.parked[best] else None

    def _hand_out(self):
        while self.inflight_total < MAX_IN_FLIGHT and not self.paused:
            who = self._neediest()
            if who is None:
                return
            t = self.parked[who].pop(0)
            self._grant(who)
            self.granted_tickets.add(t)

    def request(self, step):
        """Returns a ticket; poll granted(ticket). Granted at once if a credit is free and nobody is parked."""
        with self.lock:
            if self.first_caller is None:
                self.first_caller = step
            self._ticket += 1
            t = self._ticket
            if not self.paused and self.inflight_total < MAX_IN_FLIGHT and self._neediest() is None:
                self._grant(step)
                self.granted_tickets.add(t)
            else:
                self.parked[step].append(t)
            return t

    def granted(self, ticket):
        with self.lock:
            if ticket in self.granted_tickets:
                self.granted_tickets.discard(ticket)
                return True
            return False

    def cancel(self, step, ticket):
        """Bell or pause: a parked call is given up. A credit it already got is given back."""
        with self.lock:
            if ticket in self.parked[step]:
                self.parked[step].remove(ticket)
                return
        if self.granted(ticket):
            self.release(step)

    def acquire(self, step):
        """Single non-blocking try (tests and simple callers)."""
        t = self.request(step)
        if self.granted(t):
            return True
        self.cancel(step, t)
        return False

    def release(self, step):
        with self.lock:
            self.inflight[step] -= 1
            self.inflight_total -= 1
            if self.inflight[step] == 0 and not self.parked[step]:
                self.used[step] = 0  # every reply of the calls this step sent is in
                self.resets[step] += 1
            self._hand_out()

    def snapshot(self):
        with self.lock:
            return {"inflight": dict(self.inflight), "used": dict(self.used), "resets": dict(self.resets),
                    "parked": {k: len(v) for k, v in self.parked.items()}, "first_caller": self.first_caller,
                    "inflight_total": self.inflight_total, "peak_total": self.peak_total,
                    "caps": dict(self.caps), "spent": {k: dict(v) for k, v in self.spent.items()},
                    "paused": self.paused, "total_spent": self._total_spent()}

    # ---- spend (rule 3) ----
    def open_investor(self, inv, cap):
        with self.lock:
            self.caps.setdefault(inv, float(cap))
            self.spent.setdefault(inv, {})
            self.running.add(inv)

    def register_investor(self, inv, cap):
        """Resume: an investor already past step 2 is known to the ledger (cap and spend) without being
        marked running, so later steps can still reserve spend for it."""
        with self.lock:
            self.caps.setdefault(inv, float(cap))
            self.spent.setdefault(inv, {})

    def seed_spent(self, rows):
        """Resume: money already spent in this run still counts."""
        with self.lock:
            for r in rows:
                self.spent.setdefault(r["investor"], {})
                self.spent[r["investor"]][r["step"]] = self.spent[r["investor"]].get(r["step"], 0.0) + r["cost"]

    def _total_spent(self):
        return sum(sum(v.values()) for v in self.spent.values())

    # ---- spend guard (estimates, never listed prices) ----
    def estimate(self, tool, inp=None):
        with self.lock:
            if tool in self.est_ep:
                return self.est_ep[tool]
            return first_estimate(tool, inp)

    def record_charge(self, tool, charge):
        """Raise this endpoint's estimate to the real charge seen."""
        with self.lock:
            if charge and charge > 0:
                self.est_ep[tool] = max(self.est_ep.get(tool, 0.0), float(charge))

    def reserve(self, inv, step, amount):
        """spent (real charges) + reserved (estimates in flight) + this estimate must fit the total budget
        (+ the overspend allowance) and the investor's cap."""
        with self.lock:
            amount = float(amount)
            if self._total_spent() >= self.total_budget:
                return False
            if self._total_spent() + amount > self.total_budget + self.overspend_ok + 1e-12:
                return False
            inv_spent = sum(self.spent[inv].values())
            if inv_spent + amount > self.caps[inv] + 1e-12:
                return False
            if step not in self.last_calling:
                if self.spent[inv].get(step, 0.0) + amount > STEP_SHARE * self.caps[inv] + 1e-12:
                    return False
            self.spent[inv][step] = self.spent[inv].get(step, 0.0) + amount
            self.reserved[inv] = self.reserved.get(inv, 0.0) + amount
            return True

    def total_refuses(self, amount):
        """True when the run's total budget (not the investor's cap) refuses a call of this estimate."""
        with self.lock:
            t = self._total_spent()
            return t >= self.total_budget or t + float(amount) > self.total_budget + self.overspend_ok + 1e-12

    def reserved_in_flight(self, inv=None):
        """Estimates still held by calls in flight (for one investor, or in total)."""
        with self.lock:
            if inv is not None:
                return max(self.reserved.get(inv, 0.0), 0.0)
            return max(sum(self.reserved.values()), 0.0)

    def settle(self, inv, step, reserved, actual):
        """Replace a reservation with the actual charge (0 for a cache hit)."""
        with self.lock:
            self.spent[inv][step] = self.spent[inv].get(step, 0.0) - float(reserved) + float(actual)
            self.reserved[inv] = self.reserved.get(inv, 0.0) - float(reserved)
            if abs(self.reserved[inv]) < 1e-12:
                self.reserved[inv] = 0.0

    def finish_investor(self, inv):
        with self.lock:
            if inv not in self.running:
                return 0.0
            self.running.discard(inv)
            left = self.caps[inv] - sum(self.spent[inv].values())
            if left > 0 and self.running:
                share = left / len(self.running)
                for r in self.running:
                    self.caps[r] += share
                self.caps[inv] -= left
            return max(left, 0.0)

    # ---- dedupe (rule 5) ----
    def claim(self, key):
        with self.lock:
            if key in self.claims:
                return False
            self.claims.add(key)
            return True

    def unclaim(self, key):
        with self.lock:
            self.claims.discard(key)

    # ---- code-edit lock (rule 11) ----
    def add_approval(self, code_hash, token):
        import hmac
        good = hmac.new(self._secret, code_hash.encode(), "sha256").hexdigest()
        if self._secret and token and hmac.compare_digest(good, token):
            self.approved.add(code_hash)
            return True
        return False

    def is_approved(self, code_hash):
        return code_hash in self.approved

    # ---- bell / pause ----
    def bell_rang(self):
        return time.time() >= self.bell_ts

    def bell_ts_value(self):
        return self.bell_ts

    def pause(self, msg):
        with self.lock:
            first = not self.paused
            self.paused = True
            if first:
                self.low_balance_msg = msg
            return first

    def resume(self):
        with self.lock:
            self.paused = False
            self.low_balance_msg = None
            self._hand_out()

    def is_paused(self):
        return self.paused

    def pending_low_balance(self):
        return self.low_balance_msg


class LedgerManager(BaseManager):
    pass


LedgerManager.register("Ledger", Ledger)
