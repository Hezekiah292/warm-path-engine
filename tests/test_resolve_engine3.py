"""LinkedIn resolution copies engine3 (user, 7 Dec): Sales Navigator, Apollo, outbound.dev, fuseai;
every found link is checked with everyinfra person_profile."""
import json
import os

from wpe.extract import people
from wpe.steps.step2_source import fill_input

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tools():
    return json.load(open(os.path.join(ROOT, "tools", "default_tools.json")))


def test_resolve_tools_are_engine3s():
    eps = [(t["provider"], t["endpoint"]) for t in tools()["linkedin_resolve"]]
    assert eps[0] == ("anyapi", "/linkedin.search_leads")
    assert {("apollo", "/people/match"), ("outbound.dev", "/people/search"), ("fuseai", "/people/search")} <= set(eps)
    assert all("harvestapi" not in e and "search_profiles" not in e for _, e in eps)
    v = tools()["linkedin_verify"]
    assert (v["provider"], v["endpoint"]) == ("everyinfra", "/linkedin/person_profile")


def test_apollo_skipped_without_domain_and_company_search_without_company():
    by = {t["provider"] + t["endpoint"] + t["input"]["body"].get("query", ""): t for t in tools()["linkedin_resolve"]}
    ctx = {"person": "Ann Lee"}
    assert fill_input(by["apollo/people/match"], ctx) is None
    assert fill_input(by["outbound.dev/people/search{person} {person_company}"], ctx) is None
    assert fill_input(by["outbound.dev/people/search{person}"], ctx) == {"body": {"query": "Ann Lee", "limit": 10}}


def test_sales_navigator_first_last_name_is_read():
    out = {"data": {"items": [{"firstName": "Ann", "lastName": "Lee", "url": "https://www.linkedin.com/in/annlee"}]}}
    assert [(n, li) for n, li, _ in people(out)] == [("Ann Lee", "https://www.linkedin.com/in/annlee")]


class FakeCaller:
    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def call(self, inv, tool, inp, price):
        self.calls.append(tool)
        return self.replies.get((tool, json_key(inp)))


def json_key(inp):
    return json.dumps(inp, sort_keys=True)


def intake():
    t = tools()
    for s in t["linkedin_resolve"] + [t["linkedin_verify"]]:
        s["tool"] = s["provider"] + ":" + s["endpoint"]
    return {"tools": {"linkedin_resolve": t["linkedin_resolve"], "linkedin_verify": t["linkedin_verify"]}}


def test_resolver_tries_next_tool_and_checks_profile(tmp_path):
    from wpe.resolve import Resolver
    a = intake()
    ann = "https://www.linkedin.com/in/annlee"
    other = "https://www.linkedin.com/in/someoneelse"
    sn = {"body": {"query": "Ann Lee"}}
    ob = {"body": {"query": "Ann Lee", "limit": 10}}
    v = lambda u: {"body": {"username": u}}
    replies = {
        ("anyapi:/linkedin.search_leads", json_key(sn)): {"output": {"data": {"items": [
            {"firstName": "Ann", "lastName": "Lee", "url": other}]}}},
        ("everyinfra:/linkedin/person_profile", json_key(v(other))): {"output": {"results": {"display_name": "Bob Roe"}}},
        ("outbound.dev:/people/search", json_key(ob)): {"output": {"data": [{"full_name": "Ann Lee", "linkedin_url": ann}]}},
        ("everyinfra:/linkedin/person_profile", json_key(v(ann))): {"output": {"results": {"display_name": "Ann Lee"}}},
    }
    c = FakeCaller(replies)
    li, tool = Resolver(c, a, {}, str(tmp_path / "flags.jsonl")).resolve("i1", {}, "Ann Lee")
    assert (li, tool) == (ann, "outbound.dev:/people/search")
    assert "found link is a different person" in open(tmp_path / "flags.jsonl").read()


def test_resolver_nothing_found(tmp_path):
    from wpe.resolve import Resolver
    li, tool = Resolver(FakeCaller({}), intake(), {}, str(tmp_path / "f.jsonl")).resolve("i1", {}, "Zed Q")
    assert li is None and tool is None


def test_file_agent_round_trip(tmp_path):
    import glob
    import threading
    from wpe.steps.step5_filter import FileAgent
    inbox = str(tmp_path / "inbox")
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", FileAgent(inbox)("PROMPT")))
    t.start()
    import time
    for _ in range(50):
        got = glob.glob(inbox + "/*.prompt.txt")
        if got:
            break
        time.sleep(0.05)
    assert open(got[0]).read() == "PROMPT"
    open(got[0].replace(".prompt.txt", ".reply.txt"), "w").write('{"decisions": []}')
    t.join(5)
    assert out["r"] == '{"decisions": []}'


def test_unresolved_warm_path_is_dropped(tmp_path, monkeypatch):
    from wpe.steps import step5r_resolve as s
    rows = [{"type": "row", "part": "A", "sheet": "warm_paths", "investor": "i1", "person": "Zed Q", "linkedin": None},
            {"type": "row", "part": "A", "sheet": "warm_paths", "investor": "i1", "person": "Ann Lee",
             "linkedin": "https://www.linkedin.com/in/annlee"}]

    class L:
        def open_investor(self, *a): pass
        def finish_investor(self, *a): pass

    class Ctx:
        run_dir = str(tmp_path)
        intake = dict(intake(), cost_cap=0.25)
        caller = FakeCaller({})
        tool_stats = {}
        workers = 2
        ledger = L()
        def upstream(self, name): return iter(rows)
        def all_investors(self): return [{"id": "i1"}]

    s.run(Ctx())
    out = [json.loads(l) for l in open(tmp_path / "s5r_final.jsonl")]
    by = {r["person"]: r for r in out}
    assert by["Zed Q"]["sheet"] == "dropped" and by["Zed Q"]["filter_reason"] == "LinkedIn not found"
    assert by["Ann Lee"]["sheet"] == "warm_paths"
