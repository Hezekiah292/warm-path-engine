import os

from openpyxl import load_workbook

from tests.fake_opus import FakeOpus
from wpe import run
from wpe.io import read_jsonl


def asker(answers):
    asked = []

    def ask(q):
        asked.append(q)
        for k, v in answers.items():
            if k in q:
                return v
        return None
    ask.asked = asked
    return ask


def test_full_run_offline(env):
    e = env()
    ask = asker({"invested in": "no"})
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask, e["scenario"], FakeOpus(), workers=20)
    assert res["status"] == "done", res
    assert not read_jsonl(os.path.join(e["run_dir"], "errors.jsonl"))
    wb = load_workbook(os.path.join(res["delivery"]["dir"], "warm_paths.xlsx"))
    assert len(wb.sheetnames) == 1
    rows = list(wb.active.iter_rows(values_only=True))
    people = {(r[0], r[3]) for r in rows[1:]}
    assert ("Ivy Investor", "Two Way") in people
    assert ("Ivy Investor", "Rec Person") in people
    assert ("Ivy Investor", "No Link Guy") not in people  # only commented on her post: one-way, does not qualify
    assert not any(p == "Famous Celebrity" for _, p in people)
    assert not any(p == "Portfolio Founder" for _, p in people)
    assert os.path.exists(os.path.join(res["delivery"]["dir"], "investment_only.xlsx"))
    # sort order: two-way first
    ivy = [r for r in rows[1:] if r[0] == "Ivy Investor"]
    assert ivy[0][3] == "Two Way" and ivy[0][5] == 1
    assert ask.asked == ["Include people they've invested in as warm paths? (yes/no)"]
