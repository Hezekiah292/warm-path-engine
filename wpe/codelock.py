"""Rules 10 + 11: code frozen during a run; every step checks the code on each item.

A changed engine is refused unless the user typed "Approve" at a real terminal.
The approval token is an HMAC made with a secret that exists only in the leader
process's memory, so an approval written to disk (or by an agent) is refused.
"""
import hashlib
import hmac
import os
import json
import secrets

PKG = os.path.dirname(os.path.abspath(__file__))


def code_hash(root=PKG):
    h = hashlib.sha256()
    for dp, dn, fn in sorted(os.walk(root)):
        dn[:] = sorted(d for d in dn if d != "__pycache__")
        for f in sorted(fn):
            if f.endswith(".py"):
                p = os.path.join(dp, f)
                h.update(os.path.relpath(p, root).encode())
                with open(p, "rb") as fh:
                    h.update(fh.read())
    return h.hexdigest()


class Approvals:
    """Lives in the leader. Holds the secret; an approval row needs its signature."""

    def __init__(self, secret=None):
        self._secret = secret or secrets.token_bytes(32)

    @property
    def secret(self):
        return self._secret

    def token_for(self, h):
        return hmac.new(self._secret, h.encode(), "sha256").hexdigest()

    def verify(self, h, token):
        return bool(token) and hmac.compare_digest(self.token_for(h), token)


def file_hashes(root=PKG):
    out = {}
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d != "__pycache__"]
        for f in fn:
            if f.endswith(".py"):
                p = os.path.join(dp, f)
                with open(p, "rb") as fh:
                    out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


# step files can be swapped inside their own steps; anything else (ledger, caller,
# Monid client, shared code) would stop the whole run, so it stays frozen until next run
STEP_FILES = {"steps/step2_source.py": ["s2"], "steps/stepb2_raw.py": ["b2"],
              "steps/step3_sort.py": ["s3", "b3"], "steps/step4_rank.py": ["s4", "b4"],
              "steps/step4d_social.py": ["sd"], "steps/step5_filter.py": ["s5"]}


def change_plan(start_hashes, part_dirs, step_dirs):
    """What a mid-run code change touches, and exactly which calls, replies and rows it would lose."""
    from .io import read_jsonl
    now = file_hashes()
    changed = sorted(f for f in set(now) | set(start_hashes) if now.get(f) != start_hashes.get(f))
    whole = [f for f in changed if f not in STEP_FILES]
    steps = sorted({st for f in changed if f in STEP_FILES for st in STEP_FILES[f]})
    calls, replies, rows = [], [], []
    for d in part_dirs:
        replied = {r["run_id"] for r in read_jsonl(os.path.join(d, "replied.jsonl"))}
        for p in read_jsonl(os.path.join(d, "posted.jsonl")):
            if p.get("step") in steps and p["run_id"] not in replied:
                calls.append({"step": p["step"], "call": p["tool"], "input": p["input"], "runId": p["run_id"]})
                replies.append({"runId": p["run_id"], "call": p["tool"]})
                rows.append({"step": p["step"], "investor": p["investor"]})
    busy = {st: step_dirs[st] for st in steps if st in step_dirs and not os.path.exists(
        os.path.join(step_dirs[st], ("s" + st[1:]) + ".done"))}
    return {"changed": changed, "stops_whole_run": whole, "steps": steps,
            "lost": {"calls": calls, "replies": replies, "rows": rows, "steps_in_progress": sorted(busy)}}


def change_message(plan):
    lost = plan["lost"]
    return ("Code changed mid-run in " + ", ".join(plan["changed"]) + ". It does not stop the whole run.\n"
            "Approve applies it now; this exact data would be lost:\n"
            f"calls in flight dropped ({len(lost['calls'])}): {json.dumps(lost['calls'])}\n"
            f"replies not received ({len(lost['replies'])}): {json.dumps(lost['replies'])}\n"
            f"rows not written ({len(lost['rows'])}): {json.dumps(lost['rows'])}; "
            f"steps in progress: {json.dumps(lost['steps_in_progress'])}\n"
            "Type Approve to apply now; anything else keeps the code frozen until next run.")


class CodeLock:
    """Code hash checked on every item. A changed hash is accepted only if approvals.jsonl
    holds it approved by the user AND the leader confirms the signature (no agent may
    approve). Otherwise the change is refused: the step keeps running its frozen code."""

    def __init__(self, frozen_hash, run_dir=None, check_token=None):
        self.hash = frozen_hash
        self.run_dir = run_dir
        self.check_token = check_token
        self.refused = []
        self._sig, self._cur = None, frozen_hash

    def current(self):
        sig = tuple(sorted((os.path.join(dp, f), os.stat(os.path.join(dp, f)).st_mtime_ns,
                            os.stat(os.path.join(dp, f)).st_size)
                           for dp, dn, fn in os.walk(PKG) if "__pycache__" not in dp
                           for f in fn if f.endswith(".py")))
        if sig != self._sig:
            self._sig, self._cur = sig, code_hash()
        return self._cur

    def check(self):
        cur = self.current()
        if cur == self.hash:
            return "ok"
        from .io import read_jsonl
        rows = read_jsonl(os.path.join(self.run_dir, "approvals.jsonl")) if self.run_dir else []
        by_user = any(r.get("hash") == cur and r.get("by") == "user" for r in rows)
        if by_user and self.check_token and self.check_token(cur):
            self.hash = cur
            return "approved"
        if cur not in self.refused:
            self.refused.append(cur)
            if self.run_dir:
                from .io import append_jsonl
                append_jsonl(os.path.join(self.run_dir, "code_refusals.jsonl"),
                             {"event": "refused: code changed without the user's Approve; running frozen code",
                              "hash": cur})
        return "refused"


def loss_report(run_dir):
    """Exact data that a code change mid-run would put at risk."""
    from .io import read_jsonl
    posted = read_jsonl(os.path.join(run_dir, "posted.jsonl"))
    replied = {r["run_id"] for r in read_jsonl(os.path.join(run_dir, "replied.jsonl"))}
    open_calls = [p for p in posted if p["run_id"] not in replied]
    lines = [f"calls in flight: {len(open_calls)}"]
    lines += [f"  call {p['run_id']} {p['tool']} investor={p['investor']}" for p in open_calls]
    for name in ("s2_candidates.jsonl", "s3_sorted.jsonl", "s4_ranked.jsonl"):
        lines.append(f"rows in {name}: {len(read_jsonl(os.path.join(run_dir, name)))}")
    return lines
