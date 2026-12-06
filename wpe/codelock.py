"""Rules 10 + 11: code frozen during a run; every step checks the code on each item.

A changed engine is refused unless the user typed "Approve" at a real terminal.
The approval token is an HMAC made with a secret that exists only in the leader
process's memory, so an approval written to disk (or by an agent) is refused.
"""
import hashlib
import hmac
import os
import secrets
import sys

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


class CodeChanged(Exception):
    pass


class Approvals:
    """Lives in the leader. Holds the secret; children only see tokens."""

    def __init__(self, secret=None):
        self._secret = secret or secrets.token_bytes(32)

    @property
    def secret(self):
        return self._secret

    def token_for(self, h):
        return hmac.new(self._secret, h.encode(), "sha256").hexdigest()

    def verify(self, h, token):
        return bool(token) and hmac.compare_digest(self.token_for(h), token)

    def approve_interactive(self, h, loss_report, stops_whole_run, inp=input, out=print, isatty=None):
        isatty = sys.stdin.isatty() if isatty is None else isatty
        if not isatty:
            return None  # not a person at a terminal -> refused
        if stops_whole_run:
            out("Refused: this change would stop the whole run.")
            return None
        out("Data that would be lost if this change is applied:")
        for line in loss_report:
            out("  " + line)
        if inp('Type "Approve" to accept the changed code: ').strip() != "Approve":
            return None
        return self.token_for(h)


class CodeLock:
    def __init__(self, frozen_hash, check_token=None):
        self.frozen = frozen_hash
        self.check_token = check_token  # callable(hash) -> bool, asks the leader
        self.accepted = {frozen_hash}

    def check(self):
        now = code_hash()
        if now in self.accepted:
            return True
        if self.check_token and self.check_token(now):
            self.accepted.add(now)
            return True
        raise CodeChanged(f"engine code changed mid-run ({now[:12]}); needs the user's Approve")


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
