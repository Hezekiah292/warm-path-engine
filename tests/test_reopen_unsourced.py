"""Investors step 2 marked done without sourcing (total budget spent) are sourced again on resume."""
import json
import time

from wpe import run
from wpe.ledger import Ledger
from wpe.run import CALLING, LAST_CALLING


def w(p, rows):
    with open(p, "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def test_reopen_sourced_without_calls_and_budget_refused(tmp_path):
    d = str(tmp_path)
    rows = [{"type": "candidate", "investor": "i1", "name": "A"},
            {"type": "investor_done", "investor": "i1", "reason": "500 candidates"},  # real end: stays done
            {"type": "investor_done", "investor": "i2", "reason": "sourced"},   # reopened
            {"type": "investor_done", "investor": "i3", "reason": "budget refused"},
            {"type": "investor_done", "investor": "i4", "reason": "step cap"}]
    w(tmp_path / "s2_candidates.jsonl", rows)
    w(tmp_path / "posted.jsonl", [{"step": "s2", "investor": "i1"}, {"step": "s2", "investor": "i4"}])
    assert run.reopen_unsourced(d) == ["i2", "i3"]  # 'sourced' may have been cut short by the budget
    left = [json.loads(l) for l in open(tmp_path / "s2_candidates.jsonl")]
    assert {r["investor"] for r in left if r["type"] == "investor_done"} == {"i1", "i4"}
    assert any(r["type"] == "candidate" for r in left)  # candidates kept
    import glob
    assert len(open(glob.glob(d + "/before_resume/s2_reopen_*/s2_candidates.jsonl")[0]).readlines()) == 5  # nothing lost


def test_total_refuses():
    led = Ledger(CALLING, LAST_CALLING, 1.0, time.time() + 60)
    led.register_investor("i1", 5.0)
    assert not led.total_refuses(0.5)
    assert led.reserve("i1", "s3", 0.9)
    assert led.total_refuses(0.5)
