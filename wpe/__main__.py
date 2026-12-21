"""python -m wpe --client NAME --investors list.csv --intake intake.json"""
import argparse
import json
import os

from . import run


def ask(q):
    return input(q + " ")


def main():
    ap = argparse.ArgumentParser(prog="wpe")
    ap.add_argument("--client", required=True)
    ap.add_argument("--investors", required=True)
    ap.add_argument("--intake", help="JSON with any intake answers already given; the rest is asked")
    ap.add_argument("--root", default=os.getcwd())
    ap.add_argument("--prior-paths", help="CSV of warm paths found before: investor_linkedin or investor_name, name, linkedin, ...")
    ap.add_argument("--check-key", action="store_true", help="free: show the key's workspace and wallet balance, then stop")
    a = ap.parse_args()
    if a.check_key:
        from . import monid
        t = monid.HttpTransport(a.client)
        for what, fn in (("workspace", t.whoami), ("balance", t.balance)):
            code, body = fn()
            print(what, code, body.decode(errors="replace"))
        return
    answers = json.load(open(a.intake)) if a.intake else {}
    s = run.Session(a.root, a.client)
    try:
        d = s.new_run()
        print("run folder:", d)
        agent = None
        if os.environ.get("WPE_AGENT") == "files":  # step 5 answered by the session's own Claude via agent_inbox
            from .steps.step5_filter import FileAgent
            agent = FileAgent(os.path.join(d, "agent_inbox"))
            print("step 5 prompts go to:", os.path.join(d, "agent_inbox"))
        res = run.start(d, a.investors, answers, ask, "http", agent=agent, prior_paths=a.prior_paths)
        while res["status"] == "bell":
            print(f"Bell: {res['unfinished']} investors unfinished, {res['dropped']} calls dropped (logged).")
            new_bell = ask("New bell time (ISO)?")
            res = run.after_bell(d, ask, new_bell, "http", agent=agent)
            d = res.get("delivery", {}).get("dir", d)
        print(json.dumps(res["delivery"], indent=2))
    finally:
        s.close()


if __name__ == "__main__":
    main()
