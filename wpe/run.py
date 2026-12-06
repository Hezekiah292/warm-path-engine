"""Leader: one session per client (rule 17), starts every step as its own process,
handles the bell (6), resume (7), restart safety (8), low balance (9),
and asks the user only at intake, for spend, and at the final question (24)."""
import datetime as dt
import fcntl
import json
import multiprocessing as mp
import os
import shutil
import time

from .codelock import Approvals, code_hash
from .io import read_jsonl
from .ledger import LedgerManager
from .proc import step_main
from .steps import step1_intake, step6_deliver

CALLING = ["s2", "s3"]
LAST_CALLING = "s3"
PROCESS_STEPS = ["s2", "s3", "s4", "s5"]
FINAL_AGENT_STEP = "s5"  # the only step with an agent; steps 1-4 are code only
DERIVED = ["s3_sorted.jsonl", "s4_ranked.jsonl", "s5_final.jsonl", "s5_agent_raw.jsonl"]


class Session:
    def __init__(self, root, client):
        self.dir = os.path.join(root, "clients", client)
        os.makedirs(os.path.join(self.dir, "runs"), exist_ok=True)
        self._lockf = open(os.path.join(self.dir, "session.lock"), "w")
        try:
            fcntl.flock(self._lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("rule 17: a session for this client is already running")

    def new_run(self):
        rid = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        d = os.path.join(self.dir, "runs", rid)
        os.makedirs(d)
        return d

    def close(self):
        fcntl.flock(self._lockf, fcntl.LOCK_UN)
        self._lockf.close()


def start(run_dir, investors_path, answers, ask, transport_spec="http", agent=None,
          workers=600, poll=0.02):
    ans = step1_intake.intake(answers, ask)
    ranked = step1_intake.fit_sort(step1_intake.load_investors(investors_path), ask)
    step1_intake.write(run_dir, ranked, ans)
    open(os.path.join(run_dir, "s1.done"), "w").close()
    return drive(run_dir, ans, ask, transport_spec, agent, workers, poll)


def drive(run_dir, ans, ask, transport_spec, agent, workers, poll):
    approvals = Approvals()
    frozen = code_hash()
    with open(os.path.join(run_dir, "frozen_code.txt"), "w") as f:
        f.write(frozen)
    mgr = LedgerManager()
    mgr.start()
    try:
        ledger = mgr.Ledger(CALLING, LAST_CALLING, ans["total_budget"], ans["bell_time"], approvals.secret)
        ledger.seed_spent(read_jsonl(os.path.join(run_dir, "spend.jsonl")))
        ctx = mp.get_context("spawn")
        procs = [ctx.Process(target=step_main, name=s, args=(s, run_dir, ans, ledger, frozen,
                                                             transport_spec,
                                                             agent if s == FINAL_AGENT_STEP else None, workers))
                 for s in PROCESS_STEPS]
        for p in procs:
            p.start()
        asked_low = False
        while any(p.is_alive() for p in procs):
            msg = ledger.pending_low_balance()
            if msg and not asked_low:
                asked_low = True  # rule 9: ask once
                ask(f"Monid refused for low balance ({msg[:120]}). Top up, then answer to resume.")
                ledger.resume()
                asked_low = False
            time.sleep(poll)
        for p in procs:
            p.join()
        snap = ledger.snapshot()
        bell = ledger.bell_rang()
    finally:
        mgr.shutdown()
    with open(os.path.join(run_dir, "ledger_final.json"), "w") as f:
        json.dump(snap, f, indent=2, sort_keys=True)
    unfinished = read_jsonl(os.path.join(run_dir, "unfinished_at_bell.jsonl"))
    if bell and unfinished:
        return {"status": "bell", "unfinished": len(unfinished),
                "dropped": len(read_jsonl(os.path.join(run_dir, "dropped_at_bell.jsonl")))}
    return {"status": "done", "delivery": step6_deliver.deliver(run_dir, ask), "ledger": snap}


def after_bell(run_dir, ask, new_bell, transport_spec="http", agent=None, workers=600, poll=0.02):
    """Rule 6: ask resume-where-it-left-off or restart."""
    choice = (ask("The bell rang. Resume where it left off, or restart? (resume/restart)") or "").strip().lower()
    with open(os.path.join(run_dir, "intake.json")) as f:
        ans = json.load(f)
    ans["bell_time"] = step1_intake._parse_time(new_bell)
    if choice == "resume":
        _reset_for_resume(run_dir)
        return drive(run_dir, ans, ask, transport_spec, agent, workers, poll)
    if choice == "restart":
        # rule 8: calls still in flight finish and are saved first; then a fresh run
        # folder starts (the old one is kept) and reuses every saved reply for free.
        from .caller import drain_open
        drain_open(run_dir, transport_spec)
        new_dir = run_dir + "-restart"
        os.makedirs(new_dir)
        shutil.copytree(os.path.join(run_dir, "raw"), os.path.join(new_dir, "raw"))
        shutil.copy(os.path.join(run_dir, "raw_manifest.jsonl"), new_dir)
        shutil.copy(os.path.join(run_dir, "s1_investors.jsonl"), new_dir)
        with open(os.path.join(new_dir, "intake.json"), "w") as f:
            json.dump(ans, f)
        open(os.path.join(new_dir, "s1.done"), "w").close()
        return drive(new_dir, ans, ask, transport_spec, agent, workers, poll)
    raise ValueError("answer was neither resume nor restart")


def _reset_for_resume(run_dir):
    for n in ["s2.done", "s3.done", "s4.done", "s5.done", "unfinished_at_bell.jsonl"]:
        p = os.path.join(run_dir, n)
        if os.path.exists(p):
            os.remove(p)
    arch = os.path.join(run_dir, "before_resume", str(int(time.time() * 1000)))
    os.makedirs(arch)
    for n in DERIVED:
        p = os.path.join(run_dir, n)
        if os.path.exists(p):
            shutil.move(p, arch)
