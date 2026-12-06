#!/usr/bin/env python3
"""Offline run on the 72 Meridius investors, answered only from their saved raw files.
No real Monid calls, no real Opus call. Usage: meridius_offline.py OUT_DIR"""
import collections
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.fake_opus import FakeOpus  # noqa: E402
from wpe import run  # noqa: E402
from wpe.io import read_jsonl  # noqa: E402

TD = os.path.join(ROOT, "testdata")


def main(out):
    os.makedirs(out, exist_ok=True)
    os.environ.pop("MONID_API_KEY", None)
    os.environ.pop("ANTHROPIC_API_KEY", None)
    q = json.load(open(os.path.join(TD, "meridius", "qualified_investors.json")))
    investors = [{"name": r["Contact"], "firm": r["Investor"], "linkedin": r["LinkedIn"], "fit": r["Score"]}
                 for r in q]
    inv_path = os.path.join(out, "investors.json")
    json.dump(investors, open(inv_path, "w"))
    state = os.path.join(out, "replay_state")
    sc = os.path.join(out, "replay.json")
    json.dump({"state_dir": state, "raw_dir": os.path.join(TD, "meridius", "raw")}, open(sc, "w"))
    s = run.Session(out, "meridius")
    try:
        rd = s.new_run()
        answers = {"warm_paths_per_target": 5, "cost_cap": 0.25, "total_budget": 18.0, "budget_signed": True,
                   "bell_time": time.time() + 600, "tools_file": os.path.join(TD, "meridius_replay_tools.json"),
                   "free_tools_approved": []}
        t0 = time.time()
        res = run.start(rd, inv_path, answers, lambda q: "no" if "invested" in q else None,
                        "replay:" + sc, FakeOpus(), workers=100)
        secs = time.time() - t0
    finally:
        s.close()
    posts = read_jsonl(os.path.join(state, "posts.jsonl"))
    cands = read_jsonl(os.path.join(rd, "s2_candidates.jsonl"))
    final = [r for r in read_jsonl(os.path.join(rd, "s5_final.jsonl")) if r.get("type") == "row"]
    flags = collections.Counter(f["flag"] for f in read_jsonl(os.path.join(rd, "flags.jsonl")))
    rep = {
        "status": res["status"], "seconds": round(secs, 1), "investors": len(investors),
        "investors_finished": sum(1 for c in cands if c["type"] == "investor_done"),
        "calls_posted": len(posts), "answered_from_raw": sum(1 for p in posts if p["hit"]),
        "no_saved_reply": sum(1 for p in posts if not p["hit"]),
        "calls_by_tool": dict(collections.Counter(p["tool"] for p in posts)),
        "positions_found": sum(1 for c in cands if c["type"] == "investor_positions"),
        "candidates": sum(1 for c in cands if c["type"] == "candidate"),
        "final_rows": dict(collections.Counter(r["sheet"] for r in final)),
        "flags": dict(flags), "errors": read_jsonl(os.path.join(rd, "errors.jsonl")),
        "raw_seals_broken": __import__("wpe.rawstore", fromlist=["RawStore"]).RawStore(rd).verify_all(),
        "real_calls": 0, "run_dir": rd,
    }
    if res["status"] == "done":
        rep["delivery"] = res["delivery"]
    json.dump(rep, open(os.path.join(out, "report.json"), "w"), indent=2)
    print(json.dumps(rep, indent=2))
    return rep


if __name__ == "__main__":
    main(sys.argv[1])
