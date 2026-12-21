"""Leader: one session per client (rule 17), starts every step as its own process,
handles the bell (6), resume (7), restart safety (8), low balance (9),
and asks the user only at intake, for spend, and at the final question (24)."""
import csv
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

CALLING = ["s2", "s3", "sd", "b2", "b3", "s5r"]
LAST_CALLING = ["s3", "sd", "b3", "s5r"]  # Part A's social deeper, and LinkedIn resolution after Opus
PART_STEPS = {"A": ["s2", "s3", "s4", "sd"], "B": ["b2", "b3", "b4"]}
PROCESS_STEPS = ["s2", "s3", "s4", "sd", "b2", "b3", "b4", "s5", "s5r"]
FINAL_AGENT_STEP = "s5"  # the only step with an agent; steps 1-4 of both parts are code only
DERIVED = ["s3_sorted.jsonl", "s4_ranked.jsonl", "sd_ranked.jsonl", "s5_final.jsonl", "s5_agent_raw.jsonl", "s5r_final.jsonl"]


def part_dirs(run_dir, labels):
    """Part A works in the run folder; Part B in its own folder inside it."""
    return [[lb, run_dir if lb == "A" else os.path.join(run_dir, lb)] for lb in labels]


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


def write_prior(d, ranked, prior_path):
    """Warm paths already found before this engine run (CSV: investor_linkedin or investor_name, name, linkedin,
    any other columns). Matched to the investor by LinkedIn link, else by full name. Step 2 counts them as found
    (no new calls once the target is reached) and delivery puts them in the warm paths sheet."""
    from .extract import linkedin_profile, norm_name
    from .io import append_jsonl
    by_li = {linkedin_profile(r.get("linkedin")): r["id"] for r in ranked if linkedin_profile(r.get("linkedin"))}
    by_name = {norm_name(r.get("name")): r["id"] for r in ranked if norm_name(r.get("name"))}
    names = {r["id"]: r.get("name") for r in ranked}
    with open(prior_path, newline="") as f:
        rows = list(csv.DictReader(f))
    n = unmatched = 0
    for r in rows:
        inv = by_li.get(linkedin_profile(r.get("investor_linkedin"))) or by_name.get(norm_name(r.get("investor_name")))
        if not inv or not norm_name(r.get("name")):
            unmatched += 1
            append_jsonl(os.path.join(d, "prior_unmatched.jsonl"), r)
            continue
        append_jsonl(os.path.join(d, "prior_paths.jsonl"), dict(r, investor=inv, investor_name=names[inv]))
        n += 1
    return {"loaded": n, "unmatched": unmatched}


def start(run_dir, investors_path, answers, ask, transport_spec="http", agent=None,
          workers=600, poll=0.02, prior_paths=None):
    """answers["parts"]: ["A"], ["B"] or ["A", "B"] (default ["A"]).
    Part B needs answers["partb"] = {"raw_calls", "investors", "columns"?}."""
    labels = list(answers.get("parts") or ["A"])
    ans = step1_intake.intake(answers, ask)
    ans["parts"] = part_dirs(run_dir, labels)
    ans["_leader_dir"] = run_dir
    ans["_a_upstream"] = "sd"  # Part A feeds the final step through step 4d
    for label, d in ans["parts"]:
        os.makedirs(d, exist_ok=True)
        if label == "A":
            rows = step1_intake.load_investors(investors_path)
        else:
            pb = ans["partb"]
            rows = step1_intake.load_investors(pb["investors"], pb.get("columns"))
        ranked = step1_intake.fit_sort(rows, ask, "" if label == "A" else label + "-")
        step1_intake.write(d, ranked, ans)
        if label == "A" and prior_paths:
            print("prior warm paths:", write_prior(d, ranked, prior_paths))
        open(os.path.join(d, "s1.done"), "w").close()
    return drive(run_dir, ans, ask, transport_spec, agent, workers, poll)


def _spawn(ctx, step, ans, ledger, frozen, transport_spec, agent, workers):
    d = dict(ans["parts"])["B" if step.startswith("b") else "A"] if step not in ("s5", "s5r") else ans["_leader_dir"]
    p = ctx.Process(target=step_main, name=step, args=(step, d, ans, ledger, frozen, transport_spec,
                                                     agent if step == FINAL_AGENT_STEP else None, workers))
    p.start()
    return p


def drive(run_dir, ans, ask, transport_spec, agent, workers, poll):
    from .codelock import file_hashes
    approvals = Approvals()
    frozen = code_hash()
    start_hashes = file_hashes()
    with open(os.path.join(run_dir, "frozen_code.txt"), "w") as f:
        f.write(frozen)
    labels = [lb for lb, _ in ans["parts"]]
    dirs = [d for _, d in ans["parts"]]
    steps = [st for lb in labels for st in PART_STEPS[lb]] + ["s5", "s5r"]
    step_dirs = {st: (dict(ans["parts"])["B"] if st.startswith("b") else run_dir) for st in steps}
    events = os.path.join(run_dir, "events.jsonl")
    mgr = LedgerManager()
    mgr.start()
    try:
        ledger = mgr.Ledger(CALLING, LAST_CALLING, ans["total_budget"], ans["bell_time"], approvals.secret,
                            ans.get("overspend_ok", 0.0))  # $0 = hard stop at the signed budget
        for d in dirs:
            ledger.seed_spent(read_jsonl(os.path.join(d, "spend.jsonl")))
            s1 = os.path.join(d, "s1_investors.jsonl")
            if os.path.exists(s1):  # resume: every investor is known before any step makes a call
                for inv in read_jsonl(s1):
                    if inv.get("id"):
                        ledger.register_investor(inv["id"], ans["cost_cap"])
        ctx = mp.get_context("spawn")
        procs = {st: _spawn(ctx, st, ans, ledger, frozen, transport_spec, agent, workers) for st in steps}
        asked_low, asked_code, last_code = False, set(), 0.0
        while any(p.is_alive() for p in procs.values()):
            msg = ledger.pending_low_balance()
            if msg and not asked_low:
                asked_low = True  # rule 9: ask once
                ask(f"Monid refused for low balance ({msg[:120]}). Top up, then answer to resume.")
                ledger.resume()
                asked_low = False
            if time.time() - last_code > 0.5:  # rules 10 + 11, the investor sourcing engine's way
                last_code = time.time()
                h = code_hash()
                if h != frozen and h not in asked_code:
                    asked_code.add(h)
                    frozen = _code_change(h, frozen, start_hashes, dirs, step_dirs, procs, ask, approvals,
                                          ledger, events, run_dir, ctx, ans, transport_spec, agent, workers)
                    start_hashes = file_hashes() if frozen == h else start_hashes
            time.sleep(poll)
        for p in procs.values():
            p.join()
        snap = ledger.snapshot()
        bell = ledger.bell_rang()
    finally:
        mgr.shutdown()
    with open(os.path.join(run_dir, "ledger_final.json"), "w") as f:
        json.dump(snap, f, indent=2, sort_keys=True)
    errors = [e for d in dirs + [run_dir] for e in read_jsonl(os.path.join(d, "errors.jsonl"))]
    if errors:  # a step that failed is never reported as done
        return {"status": "failed", "errors": [{"step": e["step"], "error": e["error"]} for e in errors],
                "ledger": snap}
    unfinished = [u for d in dirs for u in read_jsonl(os.path.join(d, "unfinished_at_bell.jsonl"))]
    if bell and unfinished:
        return {"status": "bell", "unfinished": len(unfinished),
                "dropped": sum(len(read_jsonl(os.path.join(d, "dropped_at_bell.jsonl"))) for d in dirs)}
    call_errors = [e for d in dirs for e in read_jsonl(os.path.join(d, "call_errors.jsonl"))]
    return {"status": "done", "delivery": step6_deliver.deliver(run_dir, ask, ans["parts"], ans["warm_paths_per_target"]),
            "ledger": snap, "call_errors": len(call_errors),
            "tools_skipped": sorted({e["tool"] for e in call_errors if e.get("action")})}


def _code_change(h, frozen, start_hashes, dirs, step_dirs, procs, ask, approvals, ledger, events, run_dir,
                 ctx, ans, transport_spec, agent, workers):
    """Code stays frozen during a run. A change is put to the user only if it does not stop
    the whole run; the question first lists exactly which calls, replies and rows would be
    lost. Only the user's own "Approve" applies it (signed; an agent-written row is refused)."""
    from .codelock import change_message, change_plan
    from .io import append_jsonl
    plan = change_plan(start_hashes, dirs, step_dirs)
    append_jsonl(events, {"event": "code change mid-run", "old": frozen, "new": h, "plan": plan})
    if plan["stops_whole_run"] or not plan["steps"]:
        append_jsonl(events, {"event": "code stays frozen: change would stop the whole run; applies next run",
                              "files": plan["stops_whole_run"]})
        return frozen
    ans_ = ask(change_message(plan))
    if str(ans_).strip() != "Approve":
        append_jsonl(events, {"event": "not approved: code stays frozen; applies next run", "hash": h})
        return frozen
    token = approvals.token_for(h)
    append_jsonl(os.path.join(run_dir, "approvals.jsonl"), {"hash": h, "by": "user", "t": time.time(),
                                                            "lost": plan["lost"]})
    ledger.add_approval(h, token)
    seen = set()
    for c in plan["lost"]["calls"]:  # the listed calls: logged once, dropped
        if c["runId"] not in seen:
            seen.add(c["runId"])
            append_jsonl(os.path.join(run_dir, "dropped_for_code_change.jsonl"), c)
    for st in plan["steps"]:
        p = procs.get(st)
        if p is not None and p.is_alive():
            p.terminate()
            p.join()
            procs[st] = _spawn(ctx, st, ans, ledger, h, transport_spec, agent, workers)
    append_jsonl(events, {"event": "code change approved by user and applied", "hash": h, "steps": plan["steps"]})
    return h


def after_bell(run_dir, ask, new_bell, transport_spec="http", agent=None, workers=600, poll=0.02):
    """Rule 6: ask resume-where-it-left-off or restart."""
    choice = (ask("The bell rang. Resume where it left off, or restart? (resume/restart)") or "").strip().lower()
    with open(os.path.join(run_dir, "intake.json")) as f:
        ans = json.load(f)
    ans["bell_time"] = step1_intake._parse_time(new_bell)
    if choice == "resume":
        for _, d in ans["parts"]:
            _reset_for_resume(d)
        return drive(run_dir, ans, ask, transport_spec, agent, workers, poll)
    if choice == "restart":
        # rule 8: calls still in flight finish and are saved first; then a fresh run
        # folder starts (the old one is kept) and reuses every saved reply for free.
        from .caller import drain_open
        new_dir = run_dir + "-restart"
        old_parts = ans["parts"]
        ans["parts"] = part_dirs(new_dir, [lb for lb, _ in old_parts])
        ans["_leader_dir"] = new_dir
        for (lb, d), (_, nd) in zip(old_parts, ans["parts"]):
            drain_open(d, transport_spec)
            os.makedirs(nd, exist_ok=True)
            if os.path.isdir(os.path.join(d, "raw")):
                shutil.copytree(os.path.join(d, "raw"), os.path.join(nd, "raw"))
                shutil.copy(os.path.join(d, "raw_manifest.jsonl"), nd)
            shutil.copy(os.path.join(d, "s1_investors.jsonl"), nd)
            with open(os.path.join(nd, "intake.json"), "w") as f:
                json.dump(ans, f)
            open(os.path.join(nd, "s1.done"), "w").close()
        return drive(new_dir, ans, ask, transport_spec, agent, workers, poll)
    raise ValueError("answer was neither resume nor restart")


def _reset_for_resume(run_dir):
    for n in ["s2.done", "s3.done", "s4.done", "sd.done", "s5.done", "s5r.done", "unfinished_at_bell.jsonl"]:
        p = os.path.join(run_dir, n)
        if os.path.exists(p):
            os.remove(p)
    arch = os.path.join(run_dir, "before_resume", str(int(time.time() * 1000)))
    os.makedirs(arch)
    for n in DERIVED:
        p = os.path.join(run_dir, n)
        if os.path.exists(p):
            shutil.move(p, arch)


def reopen_unsourced(d):
    """Resume: an investor step 2 marked done without sourcing it is sourced again (user, 7 Dec):
    reason 'budget refused' or 'sourced' (which the spent total budget could also end early). Its done line is removed from s2_candidates.jsonl;
    the file as it was is kept whole in before_resume/. Returns the investors reopened."""
    src = os.path.join(d, "s2_candidates.jsonl")
    if not os.path.exists(src):
        return []
    rows = read_jsonl(src)
    # 'sourced' is also written when the rest of an investor's calls were refused by the spent total
    # budget, so it never proves the investor was sourced to capacity: every 'sourced' investor is
    # sourced again (saved replies answer free; only calls never made are paid). 'step cap',
    # '500 candidates' and 'no allowed calls' are real ends and stay done.
    # every investor (user, 7 Dec: "for all 50 investors any calls that were not made let them be made"):
    # saved replies answer free, only calls never made are paid, under the fresh budget
    reopen = {r["investor"] for r in rows if r.get("type") == "investor_done"}
    if not reopen:
        return []
    arch = os.path.join(d, "before_resume", "s2_reopen_" + str(int(time.time() * 1000)))
    os.makedirs(arch, exist_ok=True)
    shutil.copy(src, arch)
    tmp = src + ".tmp"
    with open(tmp, "w") as f:
        for r in rows:
            if not (r.get("type") == "investor_done" and r["investor"] in reopen):
                f.write(json.dumps(r) + "\n")
    os.replace(tmp, src)
    with open(os.path.join(d, "reopened.jsonl"), "a") as f:
        f.write(json.dumps({"t": time.time(), "investors": sorted(reopen)}) + "\n")
    return sorted(reopen)


def seed_saved_replies(new_dir, prior_dir):
    """A re-run reuses an earlier run's saved replies: each sealed reply (seal checked) is copied into the
    new run's raw store, so the same call is answered free and never paid again. Part B's are copied too."""
    from .rawstore import RawStore
    n = 0
    for sub in ("", "B"):
        src_root = os.path.join(prior_dir, sub) if sub else prior_dir
        if not os.path.exists(os.path.join(src_root, "raw_manifest.jsonl")):
            continue
        dst_root = os.path.join(new_dir, sub) if sub else new_dir
        os.makedirs(dst_root, exist_ok=True)
        src, dst = RawStore(src_root), RawStore(dst_root)
        for e in read_jsonl(src.manifest):
            if dst.get(e["key"]) is not None:
                continue
            data = src.get(e["key"])  # raises if the seal is broken: never reuse a changed reply
            dst.put(e["key"], data, dict(e.get("meta") or {}, reused_from=src_root))
            n += 1
    return n


def resume_failed(run_dir, ask, new_bell, transport_spec="http", agent=None, workers=600, poll=0.02,
                  total_budget=None, cost_cap=None, reset_spend=True):
    """Continue a run that failed or stopped, in the same folder: every saved reply and finished step is
    kept (a saved call is answered free, never paid again); only the calls still missing are made.
    reset_spend: the spend starts again from $0 with a fresh total budget and per-investor cap (the earlier
    spend is archived, not deleted)."""
    from .caller import drain_open
    with open(os.path.join(run_dir, "intake.json")) as f:
        ans = json.load(f)
    ans["bell_time"] = step1_intake._parse_time(new_bell)
    if total_budget is not None:
        ans["total_budget"] = float(total_budget)
    if cost_cap is not None:
        ans["cost_cap"] = float(cost_cap)
    for _, d in ans["parts"]:
        drain_open(d, transport_spec)  # calls posted before the stop are finished and saved first
        _reset_for_resume(d)
        reopen_unsourced(d)  # investors step 2 never sourced (budget already spent) are sourced again
        arch = os.path.join(d, "before_resume", "failed_" + str(int(time.time() * 1000)))
        os.makedirs(arch, exist_ok=True)
        moves = ["errors.jsonl", "call_errors.jsonl", "dropped_at_bell.jsonl"]
        if reset_spend:
            moves.append("spend.jsonl")
        for n in moves:
            pth = os.path.join(d, n)
            if os.path.exists(pth):
                shutil.move(pth, os.path.join(arch, n))
        with open(os.path.join(d, "intake.json"), "w") as f:
            json.dump(ans, f)
    with open(os.path.join(run_dir, "resumes.jsonl"), "a") as f:
        f.write(json.dumps({"t": time.time(), "reset_spend": reset_spend, "total_budget": ans["total_budget"],
                            "cost_cap": ans["cost_cap"]}) + "\n")
    return drive(run_dir, ans, ask, transport_spec, agent, workers, poll)
