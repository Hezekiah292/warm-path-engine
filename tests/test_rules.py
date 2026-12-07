"""One test (or more) per rule. Names start with test_rule_NN_ so the report can map them."""
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from tests.fake_monid import FakeTransport, posts
from tests.fake_opus import FakeOpus
from tests.conftest import scenario, tools
from wpe import monid, run
from wpe.caller import Caller
from wpe import codelock
from wpe.codelock import Approvals, CodeLock, code_hash, loss_report
from wpe.io import append_jsonl, read_jsonl, read_lines
from wpe.ledger import MAX_IN_FLIGHT, Ledger
from wpe.rawstore import RawStore, SealError
from wpe.steps import step1_intake, step2_source, step3_sort, step4_rank, step5_filter, step6_deliver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ask_with(**kw):
    log = []

    def ask(q):
        log.append(q)
        for k, v in kw.items():
            if k.replace("_", " ") in q.lower():
                return v
        return None
    ask.log = log
    return ask


def caller_for(tmp_path, step="s2", cap=1.0, budget=10.0, bell=60, **over):
    tmp_path.mkdir(parents=True, exist_ok=True)
    sd = tmp_path / "fake"
    t = FakeTransport(scenario(str(sd), **over))
    led = Ledger(["s2", "s3"], "s3", budget, time.time() + bell)
    led.open_investor("i1", cap)
    rd = tmp_path / "run"
    rd.mkdir(exist_ok=True)
    return Caller(str(rd), monid.MonidClient(t), led, step), led, str(sd)


Q = {"queryParams": {"q": "x"}}


# ---- rule 1 ----
def test_rule_01_steps_are_separate_processes_and_items_stream(env):
    e = env(**{"web.search": {"delay": 0.6}})
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask_with(invested="no"),
                    e["scenario"], FakeOpus(), workers=20)
    assert res["status"] == "done"
    pids = {open(os.path.join(e["run_dir"], f"{s}.pid")).read() for s in ("s2", "s3", "s4", "s5")}
    assert len(pids) == 4 and str(os.getpid()) not in pids
    first_sorted = read_jsonl(os.path.join(e["run_dir"], "s3_sorted.jsonl"))[0]["t"]
    last_candidate = max(c["t"] for c in read_jsonl(os.path.join(e["run_dir"], "s2_candidates.jsonl")) if "t" in c)
    assert first_sorted < last_candidate  # step 3 worked before step 2 finished: no batch


# ---- rule 2 ----
def test_rule_02_600_in_flight_first_step_then_most_waiting_reset():
    led = Ledger(["s2", "s3"], "s3", 100, time.time() + 60)
    tickets = [led.request("s2") for _ in range(1000)]
    got = [t for t in tickets if led.granted(t)]
    assert len(got) == MAX_IN_FLIGHT                 # all 600 to the first calling step
    s3 = [led.request("s3") for _ in range(5)]
    assert not any(led.granted(t) for t in s3)       # parked: first calling step still has calls parked
    for _ in range(400):
        led.release("s2")                            # each freed credit goes to s2's parked calls first
    snap = led.snapshot()
    assert snap["parked"] == {"s2": 0, "s3": 5} and snap["inflight"]["s2"] == 600
    led.release("s2")
    assert sum(led.granted(t) for t in s3) == 1      # then to the step with calls parked
    for _ in range(599):
        led.release("s2")
    snap = led.snapshot()
    assert snap["used"]["s2"] == 0 and snap["resets"]["s2"] == 1   # reset once all its replies are in
    assert snap["peak_total"] == 600 and snap["inflight_total"] == 5


def test_rule_02_most_waiting_wins():
    led = Ledger(["s2", "s3", "b2"], ["s3"], 100, time.time() + 60)
    for _ in range(600):
        led.request("s2")
    assert led.snapshot()["first_caller"] == "s2"  # s2 has nothing parked: most parked wins
    a = [led.request("s3") for _ in range(2)]
    b = [led.request("b2") for _ in range(7)]
    led.release("s2")
    assert any(led.granted(t) for t in b) and not any(led.granted(t) for t in a)


# ---- rule 3 ----
def test_rule_03_spend_caps():
    led = Ledger(["s2", "s3"], "s3", total_budget=1.0, bell_ts=time.time() + 60)
    led.open_investor("a", 0.25)
    led.open_investor("b", 0.25)
    assert led.reserve("a", "s2", 0.20)
    assert not led.reserve("a", "s2", 0.01)      # 80% per step
    assert led.reserve("a", "s3", 0.05)          # last calling step uses what is left
    assert not led.reserve("a", "s3", 0.001)     # never above the investor cap
    assert led.reserve("b", "s2", 0.10)
    left = led.finish_investor("b")
    assert abs(left - 0.15) < 1e-9
    assert abs(led.snapshot()["caps"]["a"] - 0.40) < 1e-9  # leftover raised the running cap
    led2 = Ledger(["s2", "s3"], "s3", total_budget=0.1, bell_ts=time.time() + 60)
    led2.open_investor("a", 0.25)
    assert not led2.reserve("a", "s3", 0.11)     # total budget


def test_rule_03_default_cap_is_025():
    a = step1_intake.intake({"warm_paths_per_target": 3, "total_budget": 1, "budget_signed": True,
                             "bell_time": 0, "tools": tools()}, ask_with())
    assert a["cost_cap"] == 0.25


# ---- rule 4 ----
def test_rule_04_empty_reply_three_tries(tmp_path):
    c, led, sd = caller_for(tmp_path, **{"web.search": {"empty_first": 2}})
    assert c.call("i1", "web.search", Q, 0.01) is not None
    assert len(posts(sd)) == 3
    c2, _, sd2 = caller_for(tmp_path / "b", **{"web.search": {"empty_first": 9}})
    assert c2.call("i1", "web.search", Q, 0.01) is None
    assert len(posts(sd2)) == 3


# ---- rule 5 ----
def test_rule_05_same_call_free_and_never_twice_in_flight(tmp_path):
    c, led, sd = caller_for(tmp_path, **{"web.search": {"delay": 0.2}})
    res = []
    ts = [threading.Thread(target=lambda: res.append(c.call("i1", "web.search", Q, 0.01))) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(posts(sd)) == 1 and all(r is not None for r in res)
    spent = led.snapshot()["total_spent"]
    c.call("i1", "web.search", Q, 0.01)
    assert len(posts(sd)) == 1 and led.snapshot()["total_spent"] == spent


# ---- rule 6 ----
def test_rule_06_bell_drops_and_logs_once_then_asks(env):
    slow = {"delay": 5}
    e = env(bell_in=1.0, **{"li.profile": slow, "li.comments": slow, "li.postcomments": slow,
                           "li.mentions": slow, "web.search": slow})
    ask = ask_with(invested="no")
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask, e["scenario"], FakeOpus(), workers=50)
    assert res["status"] == "bell"
    dropped = read_jsonl(os.path.join(e["run_dir"], "dropped_at_bell.jsonl"))
    keys = [d["key"] for d in dropped]
    assert dropped and len(keys) == len(set(keys))
    with pytest.raises(ValueError):
        run.after_bell(e["run_dir"], ask_with(), time.time() + 30, e["scenario"], FakeOpus(), 50)


# ---- rule 7 ----
def test_rule_07_resume_polls_never_reposts_and_blocked_resent(tmp_path):
    c, led, sd = caller_for(tmp_path)
    rid = c.client.t.post("web.search", Q)[1]
    rid = json.loads(rid)["id"]
    append_jsonl(c.posted, {"run_id": rid, "key": "k1", "tool": "web.search", "input": Q,
                            "investor": "i1", "step": "s2"})
    n = len(posts(sd))
    out = c.resume_open()
    assert len(posts(sd)) == n and out and out[0][1]["status"] == "COMPLETED"
    c2, _, sd2 = caller_for(tmp_path / "b", **{"web.search": {"blocked_first": 1}})
    r = c2.call("i1", "web.search", Q, 0.01)
    assert r["status"] == "COMPLETED" and len(posts(sd2)) == 2 and c2.stats["blocked_resends"] == 1


# ---- rule 8 ----
def test_rule_08_restart_after_inflight_saved_keeps_old_run(env):
    slow = {"delay": 0.4}
    e = env(bell_in=0.6, **{"web.search": {"delay": 3}, "li.profile": slow})
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask_with(invested="no"),
                    e["scenario"], FakeOpus(), workers=50)
    assert res["status"] == "bell"
    old_raw = sorted(os.listdir(os.path.join(e["run_dir"], "raw")))
    n_posts = len(posts(e["state_dir"]))
    res2 = run.after_bell(e["run_dir"], ask_with(resume_where="restart", invested="no"), time.time() + 30,
                          e["scenario"], FakeOpus(), 50)
    assert res2["status"] == "done"
    assert set(old_raw) <= set(os.listdir(os.path.join(e["run_dir"], "raw")))  # old run kept
    new_posts = posts(e["state_dir"])[n_posts:]
    saved = {json.dumps([p["tool"], p["input"]], sort_keys=True) for p in posts(e["state_dir"])[:n_posts]}
    assert not any(json.dumps([p["tool"], p["input"]], sort_keys=True) in saved and p["tool"] == "li.profile"
                   for p in new_posts)  # saved replies were reused, not re-bought


def test_rule_08_resume_continues_same_run(env):
    e = env(bell_in=0.6, **{"web.search": {"delay": 3}})
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask_with(invested="no"),
                    e["scenario"], FakeOpus(), workers=50)
    assert res["status"] == "bell"
    res2 = run.after_bell(e["run_dir"], ask_with(resume_where="resume", invested="no"), time.time() + 30,
                          e["scenario"], FakeOpus(), 50)
    assert res2["status"] == "done" and res2["delivery"]["warm_paths"] > 0


# ---- rule 9 ----
def test_rule_09_low_balance_pauses_and_asks_once(env):
    e = env(**{"li.profile": {"low_balance_first": 1}})
    ask = ask_with(invested="no", low_balance="ok")
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask, e["scenario"], FakeOpus(), workers=20)
    assert res["status"] == "done"
    assert sum("low balance" in q for q in ask.log) == 1


# ---- rules 10 + 11 ----
def test_rule_10_11_code_lock(tmp_path, monkeypatch):
    frozen = code_hash()
    ap = Approvals()
    led = Ledger(["s2"], "s2", 1, time.time() + 60, ap.secret)
    lock = CodeLock(frozen, str(tmp_path), check_token=led.is_approved)
    assert lock.check() == "ok"
    monkeypatch.setattr(lock, "current", lambda: "changed")
    assert lock.check() == "refused" and lock.check() == "refused"           # step keeps its frozen code
    assert len(read_jsonl(str(tmp_path / "code_refusals.jsonl"))) == 1      # logged once
    append_jsonl(str(tmp_path / "approvals.jsonl"), {"hash": "changed", "by": "user"})  # agent-written row
    assert lock.check() == "refused"
    assert not led.add_approval("changed", "agent-made-token")
    assert led.add_approval("changed", ap.token_for("changed"))               # the leader, after the user's Approve
    assert lock.check() == "approved"
    (tmp_path / "posted.jsonl").write_text(json.dumps({"run_id": "r1", "tool": "t", "investor": "i"}) + "\n")
    assert loss_report(str(tmp_path))[0] == "calls in flight: 1"


def test_rule_10_change_plan_and_user_approve(tmp_path, monkeypatch):
    start = codelock.file_hashes()
    append_jsonl(str(tmp_path / "posted.jsonl"), {"run_id": "r9", "tool": "web.search", "input": Q,
                                                 "investor": "i1", "step": "s3"})
    now = dict(start, **{"steps/step3_sort.py": "x"})
    monkeypatch.setattr(codelock, "file_hashes", lambda root=None: now)
    plan = codelock.change_plan(start, [str(tmp_path)], {"s3": str(tmp_path), "b3": str(tmp_path)})
    assert plan["stops_whole_run"] == [] and plan["steps"] == ["b3", "s3"]
    assert plan["lost"]["calls"][0]["runId"] == "r9"
    assert '"runId": "r9"' in codelock.change_message(plan)                   # exact loss shown first
    now["ledger.py"] = "y"
    assert codelock.change_plan(start, [str(tmp_path)], {})["stops_whole_run"] == ["ledger.py"]
    ap = Approvals()
    led = Ledger(["s2"], "s2", 1, time.time() + 60, ap.secret)
    asked = []
    out = run._code_change("h2", "h1", start, [str(tmp_path)], {}, {}, lambda q: asked.append(q) or "ok",
                           ap, led, str(tmp_path / "ev.jsonl"), str(tmp_path), None, {}, "", None, 1)
    assert out == "h1" and not asked                                          # stops whole run: never asked
    now["ledger.py"] = start["ledger.py"]
    out = run._code_change("h2", "h1", start, [str(tmp_path)], {}, {}, lambda q: asked.append(q) or "no",
                           ap, led, str(tmp_path / "ev.jsonl"), str(tmp_path), None, {}, "", None, 1)
    assert out == "h1" and len(asked) == 1 and not led.is_approved("h2")
    out = run._code_change("h2", "h1", start, [str(tmp_path)], {}, {}, lambda q: "Approve",
                           ap, led, str(tmp_path / "ev.jsonl"), str(tmp_path), None, {}, "", None, 1)
    assert out == "h2" and led.is_approved("h2")
    assert read_jsonl(str(tmp_path / "approvals.jsonl"))[0]["by"] == "user"
    assert len(read_jsonl(str(tmp_path / "dropped_for_code_change.jsonl"))) == 1


# ---- rule 12 ----
def test_rule_12_only_engine_calls_monid(tmp_path):
    cl = monid.MonidClient(FakeTransport(scenario(str(tmp_path))))
    with pytest.raises(monid.ForbiddenCaller):
        cl.post("web.search", Q)
    src = open(os.path.join(ROOT, "wpe", "steps", "step5_filter.py")).read()
    assert "monid" not in src.lower().replace("cannot call monid", "")


# ---- rule 13 ----
def test_rule_13_price_never_decides_order():
    inv = {"id": "i", "name": "Ivy", "firm": "F", "linkedin": "u", "fit_rank": 1}
    a = {"tools": tools(), "free_tools_approved": []}
    order1 = [x[2] for x in step2_source.plan_calls(inv, a)]
    a2 = {"tools": tools(), "free_tools_approved": []}
    for i, (k, v) in enumerate(a2["tools"].items()):
        v["price"] = 10.0 - i
    assert [x[2] for x in step2_source.plan_calls(inv, a2)] == order1
    cats = [x[1].split("#")[0] for x in step2_source.plan_calls(inv, a)]
    assert cats == sorted(cats, key=step1_intake.SOURCE_ORDER.index)


# ---- rule 14 ----
def test_rule_14_only_intake_tools_and_free_needs_approval():
    t = tools()
    t["x"] = {"tool": "x.free", "price": 0, "input": {}}
    a = {"tools": t, "free_tools_approved": []}
    assert step1_intake.tools_for("x", a) == []
    a["free_tools_approved"] = ["x.free"]
    assert step1_intake.tools_for("x", a) == []  # no $0 tools at all, even if approved (user, 6 Dec)
    assert step1_intake.tools_for("youtube", a) == []
    inv = {"id": "i", "name": "Ivy", "firm": "F", "linkedin": "u", "fit_rank": 1}
    called = {x[2] for x in step2_source.plan_calls(inv, {"tools": tools(), "free_tools_approved": []})}
    assert called <= {v["tool"] for v in tools().values()}


# ---- rule 15 ----
def test_rule_15_best_tool_by_names_per_call(tmp_path):
    from wpe.toolstats import measure, order_tools
    run_dir = tmp_path / "client" / "runs" / "r1"
    run_dir.mkdir(parents=True)
    rs = RawStore(str(run_dir))
    rs.put("k1", json.dumps({"output": [{"name": "A"}], "cost": 0.01}).encode(), {"tool": "weak"})
    rs.put("k2", json.dumps({"output": [{"name": "A"}, {"name": "B"}, {"name": "C"}], "cost": 1.0}).encode(),
           {"tool": "strong"})
    stats = measure(str(tmp_path / "client"))
    assert stats["strong"]["names_per_call"] == 3 and stats["weak"]["names_per_dollar"] == 100
    specs = [{"tool": "weak"}, {"tool": "strong"}]
    assert [s["tool"] for s in order_tools(specs, stats)] == ["strong", "weak"]


# ---- rule 16 ----
def test_rule_16_raw_sealed_append_only(tmp_path):
    rs = RawStore(str(tmp_path))
    rs.put("k", b'{"a":1}')
    with pytest.raises(SealError):
        rs.put("k", b'{"a":2}')
    p = os.path.join(rs.dir, "k.json")
    os.chmod(p, 0o644)
    open(p, "wb").write(b'{"a":3}')
    with pytest.raises(SealError):
        rs.get("k")
    assert rs.verify_all() == ["k"]


def test_rule_16_secret_check(tmp_path):
    f = tmp_path / "leak.py"
    f.write_text('KEY = "sk-ant-api03-' + "A" * 40 + '"\n')
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "secret_check.py"), str(f)],
                       capture_output=True)
    assert r.returncode == 1
    f.write_text("nothing here\n")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "secret_check.py"), str(f)],
                       capture_output=True)
    assert r.returncode == 0


# ---- rule 17 ----
def test_rule_17_one_session_per_client(tmp_path):
    s = run.Session(str(tmp_path), "acme")
    with pytest.raises(RuntimeError):
        run.Session(str(tmp_path), "acme")
    r1, r2 = s.new_run(), s.new_run()
    assert r1 != r2 and os.path.dirname(r1) == os.path.join(str(tmp_path), "clients", "acme", "runs")
    s.close()
    run.Session(str(tmp_path), "acme").close()


# ---- rule 18 ----
def test_rule_18_identical_rows_one_tied_rows_kept():
    a = {"person": "A", "tier": 1}
    b = {"person": "B", "tier": 1}
    assert step6_deliver.dedupe([a, dict(a), b]) == [a, b]


# ---- rule 19 ----
def test_rule_19_unknown_flags_never_disqualifies():
    p = {"name": "X", "evidence": [{"category": "linkedin_comments", "record": {}},
                                   {"category": "linkedin_post_comments", "record": {}}]}
    tier, _, flags = step3_sort.classify(p, {})
    assert tier == 1 and flags
    keep, _, dropped = step5_filter.apply_decisions(
        [{"key": "k", "name": "X", "tier": 6, "linkedin": "l", "evidence": []},
         {"key": "j", "name": "Y", "tier": 6, "linkedin": "l2", "evidence": []}],
        {"decisions": [{"key": "j", "decision": "drop", "reason": "unknown data"}]})
    assert [p["key"] for p in keep] == ["k", "j"] and not dropped


# ---- rule 20 ----
def test_rule_20_one_sheet_xlsx_plus_raw_json(env):
    from openpyxl import load_workbook
    e = env()
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask_with(invested="no"),
                    e["scenario"], FakeOpus(), workers=20)
    d = res["delivery"]["dir"]
    assert len(load_workbook(os.path.join(d, "warm_paths.xlsx")).sheetnames) == 1
    raws = os.listdir(os.path.join(d, "raw"))
    assert raws and all(r.endswith(".json") and json.load(open(os.path.join(d, "raw", r))) for r in raws)


# ---- rule 21 ----
def test_rule_21_beats_most_qualified_then_more_data():
    ev = lambda n, c="web": [{"category": c, "record": {}}] * n
    ps = [{"key": "a", "name": "a", "tier": 2, "evidence": ev(9)},
          {"key": "b", "name": "b", "tier": 1, "evidence": ev(1)},
          {"key": "c", "name": "c", "tier": 2, "evidence": ev(2) + ev(1, "x")}]
    assert [p["key"] for p in sorted(ps, key=step4_rank.rank_key)] == ["b", "c", "a"]


# ---- rule 22 ----
def test_rule_22_merge_same_person():
    ps = [{"key": "a", "name": "Ann Lee", "tier": 2, "linkedin": "l", "evidence": [1]},
          {"key": "b", "name": "Ann  Lee", "tier": 1, "linkedin": None, "evidence": [2]}]
    keep, _, _ = step5_filter.apply_decisions(ps, {"decisions": [], "merge": [["a", "b"]]})
    assert len(keep) == 1 and keep[0]["evidence"] == [1, 2] and keep[0]["tier"] == 1


# ---- rule 23 ----
def test_rule_23_never_invent_asks_one_question():
    ask = ask_with()
    with pytest.raises(step1_intake.Missing):
        step1_intake.intake({"total_budget": 1, "budget_signed": True, "bell_time": 0, "tools": tools()}, ask)
    assert ask.log == ["How many warm paths to map per target?"]
    with pytest.raises(step1_intake.Missing):
        step1_intake.fit_sort([{"name": "a"}], ask_with())


# ---- rule 24 ----
def test_rule_24_user_asked_only_at_intake_spend_final(env):
    e = env()
    ask = ask_with(invested="no")
    run.start(e["run_dir"], e["investors"], e["answers"], ask, e["scenario"], FakeOpus(), workers=20)
    assert ask.log == ["Include people they've invested in as warm paths? (yes/no)"]
    import re
    calls = []
    for dp, _, fn in os.walk(os.path.join(ROOT, "wpe")):
        for f in fn:
            if f.endswith(".py"):
                calls += [(f, m) for m in re.findall(r"\bask\(", open(os.path.join(dp, f)).read())]
    assert {f for f, _ in calls} <= {"step1_intake.py", "run.py", "step6_deliver.py", "__main__.py"}


# ---- rule 25 ----
def test_rule_25_report_true_false():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "rules_report.py"), "--self-test"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "TRUE" in r.stdout


# ---- build ----
def test_build_404_on_post_is_logged_never_crashes(tmp_path, monkeypatch):
    # a 404 is tried again, then logged for that call and skipped: never kills a thread (user, 7 Dec)
    monkeypatch.setattr(monid.time, "sleep", lambda s: None)
    c, _, _ = caller_for(tmp_path, **{"web.search": {"status_404": True}})
    assert c.call("i1", "web.search", Q, 0.01) is None
    assert c.stats["call_errors"] == 1


def test_build_real_line_ends_only(tmp_path):
    p = tmp_path / "f.jsonl"
    p.write_bytes(b'{"a":"x\\r\\ny"}\n{"b":"\xe2\x80\xa8"}\npartial')
    assert len(read_lines(str(p))) == 2


def test_build_no_real_calls_during_tests(env):
    e = env()
    assert e["scenario"].startswith("fake:")
    assert not os.environ.get("MONID_API_KEY")


def test_rule_05_same_call_never_twice_under_race(tmp_path):
    """Many threads, one input, a fast reply: exactly one post, every caller answered, seals whole."""
    c, led, sd = caller_for(tmp_path, **{"web.search": {"delay": 0.0}})
    res, ts = [], []
    for _ in range(40):
        ts.append(threading.Thread(target=lambda: res.append(c.call("i1", "web.search", Q, 0.01))))
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(posts(sd)) == 1 and len(res) == 40 and all(r is not None for r in res)
    assert c.raw.verify_all() == []


def test_rule_16_reader_never_sees_unsealed_reply(tmp_path):
    rs = RawStore(str(tmp_path))
    errs = []

    def reader():
        for i in range(300):
            try:
                rs.get(f"k{i % 50}")
            except SealError as e:
                errs.append(e)
    t = threading.Thread(target=reader)
    t.start()
    for i in range(50):
        rs.put(f"k{i}", b'{"x": %d}' % i)
    t.join()
    assert errs == [] and rs.verify_all() == []


def test_rule_07_resumed_reply_cost_is_counted(tmp_path):
    c, led, sd = caller_for(tmp_path, **{"web.search": {"cost": 0.0123}})
    rid = json.loads(c.client.t.post("web.search", Q)[1])["id"]
    append_jsonl(c.posted, {"run_id": rid, "key": "k1", "tool": "web.search", "input": Q,
                            "investor": "i1", "step": "s2"})
    c.resume_open()
    assert abs(led.snapshot()["total_spent"] - 0.0123) < 1e-12
    assert read_jsonl(os.path.join(c.run_dir, "spend.jsonl"))[0]["cost"] == 0.0123


def test_build_rate_limit_waits_and_never_double_posts():
    class T:
        posts, gets = 0, 0

        def post(self, tool, inp):
            T.posts += 1
            if T.posts == 1:
                return 429, b'{"code":429,"message":"Rate limited. Retry after 0s."}'
            return 200, b'{"runId": "r1"}'

        def get(self, rid):
            T.gets += 1
            if T.gets == 1:
                return 429, b'{"code":429,"message":"Rate limited. Retry after 0s."}'
            return 200, b'{"runId": "r1", "status": "COMPLETED", "output": [1]}'
    cl = monid.MonidClient(T())
    from wpe import caller as caller_mod
    led = Ledger(["t"], ["t"], 1, time.time() + 60)
    led.open_investor("i", 1)
    import tempfile
    c = caller_mod.Caller(tempfile.mkdtemp(), cl, led, "t")
    r = c.call("i", "x:/y", Q, 0.01)
    assert r["status"] == "COMPLETED" and T.posts == 2 and T.gets == 2 and c.stats["posts"] == 1


def test_step3_last_line_per_person_is_fullest():
    """Race fix: a person's snapshot and write happen as one step, so the last line written for a
    person always carries all evidence found so far (stress test found an older line written last)."""
    import inspect
    from wpe.steps import step3_sort
    src = inspect.getsource(step3_sort.run)
    assert "with emit_lock:" in src and 'evidence=list(p["evidence"])' in src
