#!/usr/bin/env python3
"""Live run (real Monid calls through the engine only; Opus only at step 5).
Every question for the user is written to <root>/QUESTION.txt and waits for <root>/ANSWER.txt;
code never answers a question meant for the user.
Usage: live_run.py ROOT INTAKE_JSON INVESTORS_JSON CLIENT [EARLIER_RUN_DIR]
Continue a failed run (spend reset): live_run.py resume ROOT RUN_DIR CLIENT [BELL_MIN] [BUDGET] [CAP]
With EARLIER_RUN_DIR, every reply saved there is reused: the same call is free, never paid again."""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from wpe import run  # noqa: E402
from wpe.steps.step5_filter import FileAgent  # noqa: E402


def make_agent(root):
    """WPE_AGENT=files: step 5's prompts go to <root>/agent_inbox for the session's Opus agents (no API)."""
    if os.environ.get("WPE_AGENT") == "files":
        return FileAgent(os.path.join(os.path.abspath(root), "agent_inbox"))
    return None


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


def main(root, intake_path, investors, client, reuse_from=None):
    answers = json.load(open(intake_path))
    if "bell_minutes" in answers:
        answers["bell_time"] = time.time() + 60 * float(answers.pop("bell_minutes"))
    ask = make_ask(root)
    s = run.Session(root, client)
    try:
        d = s.new_run()
        with open(os.path.join(root, "RUN_DIR.txt"), "w") as f:
            f.write(d + "\n")
        if reuse_from:
            n = run.seed_saved_replies(d, reuse_from)
            print(f"reused {n} saved replies from {reuse_from}", flush=True)
        res = run.start(d, investors, answers, ask, "http", agent=make_agent(root))
        while res["status"] == "bell":
            new_bell = ask(f"The bell rang: {res.get('unfinished')} investors unfinished. New bell time (ISO)?")
            res = run.after_bell(d, ask, new_bell, "http", agent=make_agent(root))
        json.dump(res, open(os.path.join(root, "RESULT.json"), "w"), indent=2, default=str)
    finally:
        s.close()


def resume(root, run_dir, client, bell_minutes="30", total_budget="12.50", cost_cap="0.25"):
    """Continue a failed run in its own folder with the spend reset to a fresh budget."""
    ask = make_ask(root)
    s = run.Session(root, client)
    try:
        bell = time.time() + 60 * float(bell_minutes)
        res = run.resume_failed(run_dir, ask, bell, "http", total_budget=float(total_budget),
                                cost_cap=float(cost_cap), reset_spend=True, agent=make_agent(root))
        while res["status"] == "bell":
            new_bell = ask(f"The bell rang: {res.get('unfinished')} investors unfinished. New bell time (ISO)?")
            res = run.after_bell(run_dir, ask, new_bell, "http", agent=make_agent(root))
        json.dump(res, open(os.path.join(root, "RESULT.json"), "w"), indent=2, default=str)
    finally:
        s.close()


if __name__ == "__main__":
    if sys.argv[1] == "resume":  # live_run.py resume ROOT RUN_DIR CLIENT [BELL_MIN] [BUDGET] [CAP]
        resume(*sys.argv[2:8])
    else:
        main(*sys.argv[1:6])
