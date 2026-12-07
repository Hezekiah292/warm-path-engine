#!/usr/bin/env python3
"""Offline run of Part B alone, or Part A and Part B together, on the Meridius data.
Fake Monid ($0, no network) and fake Opus. Usage: parts_offline.py OUT_DIR [B|AB]"""
import collections
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.conftest import scenario, tools  # noqa: E402
from tests.fake_monid import posts  # noqa: E402
from tests.fake_opus import FakeOpus  # noqa: E402
from wpe import run  # noqa: E402
from wpe.io import read_jsonl  # noqa: E402
from wpe.rawstore import RawStore  # noqa: E402

TD = os.path.join(ROOT, "testdata", "meridius")
COLUMNS = {"name": "Contact", "firm": "Investor", "linkedin": "LinkedIn", "fit": "Score"}


def main(out, mode="B", bell_in=900, resume_after=None):
    os.makedirs(out, exist_ok=True)
    for k in ("MONID_API_KEY", "ANTHROPIC_API_KEY"):
        os.environ.pop(k, None)
    state = os.path.join(out, "fake_monid")
    sc = os.path.join(out, "scenario.json")
    json.dump(scenario(state, **{"fetch.deeper": {"cost": 0.0005, "echo": "page"},
                                 "li.resolve": {"cost": 0.01, "echo": "profile"}}), open(sc, "w"))
    q = json.load(open(os.path.join(TD, "qualified_investors.json")))
    inv_a = os.path.join(out, "investors_a.json")
    json.dump([{k: r[v] for k, v in COLUMNS.items()} for r in q], open(inv_a, "w"))
    t = dict(tools(), deeper={"tool": "fetch.deeper", "price": 0.0005,
                              "input": {"queryParams": {"url": "{url}", "person": "{person}", "investor": "{name}"}}})
    s = run.Session(out, "meridius")
    try:
        rd = s.new_run()
        answers = {"warm_paths_per_target": 5, "cost_cap": 0.25, "total_budget": 100.0, "budget_signed": True,
                   "bell_time": time.time() + bell_in, "tools": t, "free_tools_approved": [],
                   "parts": list(mode),
                   "partb": {"raw_calls": os.path.join(TD, "all_calls.jsonl.gz"),
                             "investors": os.path.join(TD, "qualified_investors.json"), "columns": COLUMNS}}
        t0 = time.time()
        res = run.start(rd, inv_a, answers, lambda q: "no" if "invested" in q else None,
                        "fake:" + sc, FakeOpus(), workers=100)
        if res["status"] == "bell" and resume_after is not None:  # forced stop, then resume
            res = run.after_bell(rd, lambda q: "resume" if "Resume" in q else ("no" if "invested" in q else None),
                                 time.time() + resume_after, "fake:" + sc, FakeOpus(), workers=100)
            res["resumed"] = True
        secs = time.time() - t0
    finally:
        s.close()
    rep = {"mode": mode, "status": res["status"], "resumed": bool(res.get("resumed")), "seconds": round(secs, 1), "fake_calls": len(posts(state)),
           "real_calls": 0, "spent_fake": round(res["ledger"]["total_spent"], 4), "errors": res.get("errors", []), "parts": {}}
    for label, d in run.part_dirs(rd, list(mode)):
        cands = read_jsonl(os.path.join(d, "s2_candidates.jsonl"))
        rep["parts"][label] = {
            "investors": len(read_jsonl(os.path.join(d, "s1_investors.jsonl"))),
            "investors_finished": sum(c["type"] == "investor_done" for c in cands),
            "candidates": sum(c["type"] == "candidate" for c in cands),
            "by_source": dict(collections.Counter(c["category"] for c in cands if c["type"] == "candidate")),
            "positions_found": sum(c["type"] == "investor_positions" for c in cands),
            "calls_by_step": dict(collections.Counter(p["step"] for p in read_jsonl(os.path.join(d, "posted.jsonl")))),
            "errors": read_jsonl(os.path.join(d, "errors.jsonl")),
            "seals_broken": RawStore(d).verify_all(),
        }
    rep["errors_final"] = read_jsonl(os.path.join(rd, "errors.jsonl"))
    rep["delivery"] = {k: {"warm_paths": v["warm_paths"], "investment_only": v["investment_only"], "extras": v.get("extras", 0), "dir": v["dir"]}
                       for k, v in res.get("delivery", {}).get("files", {}).items()}
    rep["run_dir"] = rd
    json.dump(rep, open(os.path.join(out, "report.json"), "w"), indent=2)
    print(json.dumps(rep, indent=2))
    return rep


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "B")
