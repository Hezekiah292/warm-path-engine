#!/usr/bin/env python3
"""Live run (real Monid calls through the engine only; Opus only at step 5).
Every question for the user is written to <root>/QUESTION.txt and waits for <root>/ANSWER.txt;
code never answers a question meant for the user.
Usage: live_run.py ROOT INTAKE_JSON INVESTORS_JSON CLIENT"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from wpe import run  # noqa: E402


def make_ask(root):
    def ask(q):
        qf, af = os.path.join(root, "QUESTION.txt"), os.path.join(root, "ANSWER.txt")
        if os.path.exists(af):
            os.remove(af)
        with open(qf, "w") as f:
            f.write(q + "\n")
        while not os.path.exists(af):
            time.sleep(2)
        ans = open(af).read().strip()
        os.remove(qf)
        with open(os.path.join(root, "qa_log.jsonl"), "a") as f:
            f.write(json.dumps({"q": q, "a": ans, "t": time.time()}) + "\n")
        return ans
    return ask


def main(root, intake_path, investors, client):
    answers = json.load(open(intake_path))
    if "bell_minutes" in answers:
        answers["bell_time"] = time.time() + 60 * float(answers.pop("bell_minutes"))
    ask = make_ask(root)
    s = run.Session(root, client)
    try:
        d = s.new_run()
        with open(os.path.join(root, "RUN_DIR.txt"), "w") as f:
            f.write(d + "\n")
        res = run.start(d, investors, answers, ask, "http")
        while res["status"] == "bell":
            new_bell = ask(f"The bell rang: {res.get('unfinished')} investors unfinished. New bell time (ISO)?")
            res = run.after_bell(d, ask, new_bell, "http")
        json.dump(res, open(os.path.join(root, "RESULT.json"), "w"), indent=2, default=str)
    finally:
        s.close()


if __name__ == "__main__":
    main(*sys.argv[1:5])
