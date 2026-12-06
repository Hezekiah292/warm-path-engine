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


class Ledger:
    def __init__(self, calling_steps, last_calling_step, total_budget, bell_ts, approval_secret=b""):
        self.lock = threading.RLock()
        self._secret = approval_secret
        self.approved = set()
        self.calling_steps = list(calling_steps)
        self.last_calling = last_calling_step
        self.total_budget = float(total_budget)
        self.bell_ts = float(bell_ts)
        self.allot = {s: 0 for s in calling_steps}
        self.inflight = {s: 0 for s in calling_steps}
        self.waiting = {s: 0 for s in calling_steps}   # calls blocked on a credit right now
        self.backlog = {s: 0 for s in calling_steps}   # calls queued inside the step
        self.peak_total = 0
        self.caps, self.spent, self.running = {}, {}, set()
        self.claims = set()
        self.paused = False
        self.low_balance_msg = None

    # ---- credits (rule 2) ----
    def _free(self):
        return MAX_IN_FLIGHT - sum(self.allot.values())

    def _hand_out(self):
        free = self._free()
        if free <= 0:
            return
        w = {s: self.waiting[s] + self.backlog[s] for s in self.calling_steps}
        cands = [s for s in self.calling_steps if w[s] > 0]
        if not cands:
            return
        # most waiting wins; on a tie the earlier step (first calling step first)
        target = max(cands, key=lambda s: (w[s], -self.calling_steps.index(s)))
        need = w[target] - (self.allot[target] - self.inflight[target])
        if need > 0:
            self.allot[target] += min(free, need)

    def set_backlog(self, step, n):
        with self.lock:
            self.backlog[step] = n
            self._hand_out()

    def want(self, step, n=1):
        with self.lock:
            self.waiting[step] += n
            self._hand_out()

    def acquire(self, step):
        with self.lock:
            if self.paused:
                return False
            self._hand_out()
            if self.inflight[step] < self.allot[step]:
                self.inflight[step] += 1
                self.waiting[step] = max(0, self.waiting[step] - 1)
                self.peak_total = max(self.peak_total, sum(self.inflight.values()))
                return True
            return False

    def release(self, step):
        with self.lock:
            self.inflight[step] -= 1
            if self.inflight[step] == 0:
                self.allot[step] = 0  # all replies in -> credits reset
            self._hand_out()

    def snapshot(self):
        with self.lock:
            return {"allot": dict(self.allot), "inflight": dict(self.inflight),
                    "waiting": dict(self.waiting), "backlog": dict(self.backlog), "peak_total": self.peak_total,
                    "caps": dict(self.caps), "spent": {k: dict(v) for k, v in self.spent.items()},
                    "paused": self.paused, "total_spent": self._total_spent()}

    # ---- spend (rule 3) ----
    def open_investor(self, inv, cap):
        with self.lock:
            self.caps.setdefault(inv, float(cap))
            self.spent.setdefault(inv, {})
            self.running.add(inv)

    def seed_spent(self, rows):
        """Resume: money already spent in this run still counts."""
        with self.lock:
            for r in rows:
                self.spent.setdefault(r["investor"], {})
                self.spent[r["investor"]][r["step"]] = self.spent[r["investor"]].get(r["step"], 0.0) + r["cost"]

    def _total_spent(self):
        return sum(sum(v.values()) for v in self.spent.values())

    def reserve(self, inv, step, amount):
        with self.lock:
            amount = float(amount)
            if self._total_spent() + amount > self.total_budget + 1e-12:
                return False
            inv_spent = sum(self.spent[inv].values())
            if inv_spent + amount > self.caps[inv] + 1e-12:
                return False
            if step != self.last_calling:
                if self.spent[inv].get(step, 0.0) + amount > STEP_SHARE * self.caps[inv] + 1e-12:
                    return False
            self.spent[inv][step] = self.spent[inv].get(step, 0.0) + amount
            return True

    def settle(self, inv, step, reserved, actual):
        """Replace a reservation with the actual charge (0 for a cache hit)."""
        with self.lock:
            self.spent[inv][step] = self.spent[inv].get(step, 0.0) - float(reserved) + float(actual)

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

    def is_paused(self):
        return self.paused

    def pending_low_balance(self):
        return self.low_balance_msg


class LedgerManager(BaseManager):
    pass


LedgerManager.register("Ledger", Ledger)
