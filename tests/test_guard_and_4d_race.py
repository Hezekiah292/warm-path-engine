"""Spend guard copied from the investor engine (estimates, real charges, never listed prices);
search_profiles removed from LinkedIn resolution; the step 4d bookkeeping race; saved replies reused."""
import json
import os
import threading
import time

from tests.fake_monid import FakeTransport, posts
from tests.conftest import scenario
from tests.test_social_deeper import Ctx, person
from wpe import monid
from wpe.caller import Caller
from wpe.io import append_jsonl, read_jsonl
from wpe.ledger import Ledger, first_estimate
from wpe.steps import step4d_social

Q = lambda i: {"queryParams": {"q": f"x{i}"}}


def _caller(tmp_path, budget, cap, cost, overspend=5.0, investors=("i1",)):
    sd = tmp_path / "fake"
    t = FakeTransport(scenario(str(sd), **{"web.search": {"cost": cost, "delay": 0.05}}))
    led = Ledger(["s2", "s3"], "s3", budget, time.time() + 60, overspend_ok=overspend)
    for i in investors:
        led.open_investor(i, cap)
    rd = tmp_path / "run"
    rd.mkdir(exist_ok=True)
    return Caller(str(rd), monid.MonidClient(t), led, "s3"), led


def _blast(c, investors, n):
    ths = [threading.Thread(target=c.call, args=(inv, "web.search", Q(f"{inv}-{k}"), 0.01))
           for inv in investors for k in range(n)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()


def test_20x_listed_price_stops_within_budget_plus_5(tmp_path):
    invs = [f"i{k}" for k in range(40)]
    c, led = _caller(tmp_path, budget=2.0, cap=100.0, cost=0.2, investors=invs)  # listed 0.01, charged 0.20
    _blast(c, invs, 10)
    total = led.snapshot()["total_spent"]
    assert total <= 2.0 + 5.0 + 1e-9
    assert led.estimate("web.search") == 0.2  # the endpoint's estimate is raised to the real charge


def test_hard_stop_keeps_total_close_to_budget(tmp_path):
    invs = [f"i{k}" for k in range(40)]
    c, led = _caller(tmp_path, budget=2.0, cap=100.0, cost=0.2, overspend=0.0, investors=invs)
    _blast(c, invs, 10)
    total = led.snapshot()["total_spent"]
    # only the first wave (sent before any real charge was seen, at the 0.10 first guess) can pass the budget
    assert total <= 2.0 + 0.2 * (2.0 / 0.10) + 1e-9
    assert total < 0.2 * 400  # listed prices would have let every call through


def test_investor_cap_uses_real_charges_not_listed_price(tmp_path):
    c, led = _caller(tmp_path, budget=100.0, cap=0.25, cost=0.2)
    _blast(c, ["i1"], 30)
    spent = sum(led.snapshot()["spent"]["i1"].values())
    # listed price 0.01 would allow 25 calls ($5.00); estimates allow the first wave only (0.25 / 0.10 = 2)
    assert spent <= 0.25 + 0.2 * 2 + 1e-9


def test_first_estimates_and_charge_of():
    assert first_estimate("anyapi:/linkedin.post_comments", {"body": {"limit": 100}}) == 0.07 * 100
    assert first_estimate("anyapi:/linkedin.profile_comments", {"body": {"url": "u"}}) == 0.07
    assert first_estimate("litescrape:/duckduckgo/search", {}) == 0.10
    assert monid.charge_of({"cost": {"value": 0.33}}) == 0.33
    assert monid.charge_of({"price": {"amount": {"value": 0.002}}, "billedUnits": 50}) == 0.1
    assert monid.charge_of({"status": "REFUSED"}) == 0.0
    assert monid.charge_of({"status": "COMPLETED"}) is None  # unknown: the caller keeps its estimate


def test_no_listed_price_in_spend_decisions():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "wpe", "caller.py")).read()
    assert "self.ledger.estimate(tool, inp)" in src and "reply_cost(reply, price)" not in src
    s2 = open(os.path.join(root, "wpe", "steps", "step2_source.py")).read()
    assert "spent + price >" not in s2



def test_4d_first_lookup_done_before_rest_queued_no_keyerror(tmp_path, monkeypatch):
    rd = str(tmp_path)
    up = os.path.join(rd, "s4_ranked.jsonl")
    keys = [f"p{k}" for k in range(6)]
    for k in keys:
        append_jsonl(up, person(k, 1, ["linkedin_two_way"]))
    append_jsonl(up, {"type": "investor_ranked", "investor": "inv0001", "order": keys})
    open(os.path.join(rd, "s4.done"), "w").close()
    ctx = Ctx(rd)
    ctx.caller.call = lambda *a: {"output": {"data": {"items": []}}}  # instant replies
    real = step4d_social.needs_deeper

    def slow(p):  # the first person's lookup finishes before the next one is queued
        time.sleep(0.05)
        return real(p)
    monkeypatch.setattr(step4d_social, "needs_deeper", slow)
    step4d_social.run(ctx)  # used to raise KeyError: 'inv0001'
    rows = read_jsonl(os.path.join(rd, "sd_ranked.jsonl"))
    assert {r["key"] for r in rows if r["type"] == "ranked_person"} == set(keys)
    assert rows[-1]["type"] == "investor_ranked"


def test_same_call_reused_from_saved_replies_never_repaid(tmp_path):
    c, led = _caller(tmp_path, budget=10.0, cap=10.0, cost=0.05)
    assert c.call("i1", "web.search", Q(1), 0.01) is not None
    n = len(posts(str(tmp_path / "fake")))
    c2 = Caller(c.run_dir, c.client, led, "s3")  # a re-run on the same run folder
    assert c2.call("i1", "web.search", Q(1), 0.01) is not None
    assert len(posts(str(tmp_path / "fake"))) == n
    assert abs(sum(led.snapshot()["spent"]["i1"].values()) - 0.05) < 1e-9


def test_rerun_seeded_from_earlier_run_pays_nothing_again(tmp_path):
    from wpe import run
    c, led = _caller(tmp_path, budget=10.0, cap=10.0, cost=0.05)
    for k in range(3):
        assert c.call("i1", "web.search", Q(k), 0.01) is not None
    n = len(posts(str(tmp_path / "fake")))
    new = tmp_path / "run2"
    new.mkdir()
    assert run.seed_saved_replies(str(new), c.run_dir) >= 3
    led2 = Ledger(["s2", "s3"], "s3", 10.0, time.time() + 60)
    led2.open_investor("i1", 10.0)
    c2 = Caller(str(new), c.client, led2, "s3")
    for k in range(3):
        assert c2.call("i1", "web.search", Q(k), 0.01) is not None
    assert len(posts(str(tmp_path / "fake"))) == n  # nothing posted again
    assert sum(led2.snapshot()["spent"]["i1"].values()) == 0.0  # nothing paid again


def test_4d_starts_only_after_every_investor_finished_steps_2_to_4(tmp_path):
    import json as _j
    rd = str(tmp_path)
    up = os.path.join(rd, "s4_ranked.jsonl")
    ctx = Ctx(rd)
    ctx.investor = lambda i: dict(ctx_inv, id=i)
    ctx_inv = {"name": "Ivy Investor", "linkedin": "https://www.linkedin.com/in/ivy"}
    t_calls = []
    ctx.caller.call = lambda *a: (t_calls.append(time.time()), {"output": {"data": {"items": []}}})[1]

    def feed():
        for n in range(3):
            p = person(f"p{n}", 1, ["linkedin_two_way"])
            p["investor"] = f"inv{n}"
            append_jsonl(up, p)
            append_jsonl(up, {"type": "investor_ranked", "investor": f"inv{n}", "order": [f"p{n}"]})
            time.sleep(0.3)  # investors reach the end of step 4 one after another
        open(os.path.join(rd, "s4.done"), "w").close()
    def upstream(name):  # streams like the real step: reads new lines until step 4 is done
        from wpe.io import Tail
        t = Tail(os.path.join(rd, name))
        while True:
            done = os.path.exists(os.path.join(rd, "s4.done"))
            items = t.poll()
            yield from items
            if done and not items:
                return
            time.sleep(0.01)
    ctx.upstream = upstream
    th = threading.Thread(target=feed)
    t_done = time.time()
    th.start()
    step4d_social.run(ctx)
    th.join()
    t_done = os.path.getmtime(os.path.join(rd, "s4.done"))
    start = _j.load(open(os.path.join(rd, "sd_start.json")))
    assert start["investors"] == ["inv0", "inv1", "inv2"]
    assert t_calls and min(t_calls) >= t_done  # no 4d call before step 4 finished for every investor
    assert max(t_calls) - min(t_calls) < 0.3  # then everyone at once
    rows = read_jsonl(os.path.join(rd, "sd_ranked.jsonl"))
    assert sum(r["type"] == "investor_ranked" for r in rows) == 3


def test_resume_failed_run_resets_spend_keeps_replies(env):
    from tests.fake_opus import FakeOpus
    from tests.test_rules import ask_with
    from wpe import run
    e = env()
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask_with(invested="no"),
                    e["scenario"], FakeOpus(), workers=20)
    assert res["status"] == "done"
    n_posts = len(posts(e["state_dir"]))
    spent_before = sum(r["cost"] for r in read_jsonl(os.path.join(e["run_dir"], "spend.jsonl")))
    assert spent_before > 0
    append_jsonl(os.path.join(e["run_dir"], "errors.jsonl"), {"step": "sd", "error": "KeyError('inv0002')"})
    res2 = run.resume_failed(e["run_dir"], ask_with(invested="no"), time.time() + 30, e["scenario"], FakeOpus(),
                             workers=20, total_budget=12.5, cost_cap=0.25)
    assert res2["status"] == "done", res2
    assert len(posts(e["state_dir"])) == n_posts  # every saved call reused: nothing posted or paid again
    assert res2["ledger"]["total_spent"] == 0.0  # the spend starts again from $0
    intake = _j_load(os.path.join(e["run_dir"], "intake.json"))
    assert intake["total_budget"] == 12.5 and intake["cost_cap"] == 0.25
    arch = os.path.join(e["run_dir"], "before_resume")
    assert any("spend.jsonl" in fs for _, _, fs in os.walk(arch))  # earlier spend archived, not deleted
    assert res2["delivery"]["warm_paths"] == res["delivery"]["warm_paths"]  # same result, nothing lost


def _j_load(p):
    return json.load(open(p))


def test_linkedin_resolve_uses_apify_name_search_not_search_profiles():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = json.load(open(os.path.join(root, "tools", "default_tools.json")))
    res = d["linkedin_resolve"]
    assert all(s["endpoint"] == "/harvestapi/linkedin-profile-search-by-name" and s["provider"] == "apify"
               for s in res)
    first = res[0]["input"]["body"]
    assert first["currentCompanies"] == ["{person_company}"] and first["maxItems"] == 1 and first["strictSearch"]
    assert all(s["endpoint"] != "/linkedin.search_profiles" for v in d.values() if isinstance(v, (list, dict))
               for s in (v if isinstance(v, list) else [v]))
    from wpe.steps.step2_source import fill_input
    inv = {"name": "Ivy Investor", "firm": "Acme"}
    with_co = fill_input(res[0], dict(inv, person_first="Pat", person_last="Lee", person_company="Beta Bio"))
    assert with_co["body"]["currentCompanies"] == ["Beta Bio"] and with_co["body"]["firstName"] == "Pat"
    assert fill_input(res[0], dict(inv, person_first="Pat", person_last="Lee")) is None  # no company: next resolver
    assert fill_input(res[1], dict(inv, person_first="Pat", person_last="Lee"))["body"]["lastName"] == "Lee"
