"""Every default tool's real input matches its saved Monid schema; a 400 is logged, that tool skipped, run goes on."""
import os
import sys

from tests.fake_monid import posts
from tests.fake_opus import FakeOpus
from tests.test_rules import Q, ask_with, caller_for
from wpe import run
from wpe.io import read_jsonl

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import check_inputs  # noqa: E402


def test_every_default_tool_input_matches_its_schema():
    assert check_inputs.problems() == []


def test_checker_catches_number_sent_as_text(tmp_path):
    import json
    d = json.load(open(os.path.join(check_inputs.ROOT, "tools", "default_tools.json")))
    d["web"]["input"]["queryParams"]["m"] = "20"
    p = tmp_path / "tools.json"
    p.write_text(json.dumps(d))
    assert any("queryParams.m" in x and "integer" in x for x in check_inputs.problems(str(p)))


def test_400_logged_tool_skipped_no_crash(tmp_path):
    c, led, sd = caller_for(tmp_path, **{"web.search": {"status_400": True}})
    assert c.call("i1", "web.search", Q, 0.01) is None
    assert c.call("i1", "web.search", {"queryParams": {"q": "y"}}, 0.01) is None  # skipped: not posted again
    assert posts(sd) == [] and c.stats["invalid_input"] == 1
    errs = read_jsonl(os.path.join(c.run_dir, "call_errors.jsonl"))
    assert len(errs) == 1 and "VALIDATION_FAILED" in errs[0]["error"] and errs[0]["action"].startswith("tool skipped")
    assert c.call("i1", "li.comments", Q, 0.01) is not None  # other tools still run


def test_run_finishes_when_one_tool_refuses_input(env):
    e = env(**{"web.search": {"status_400": True}})
    res = run.start(e["run_dir"], e["investors"], e["answers"], ask_with(invested="no"),
                    e["scenario"], FakeOpus(), workers=20)
    assert res["status"] == "done" and res["tools_skipped"] == ["web.search"]
    errs = [x for x in read_jsonl(os.path.join(e["run_dir"], "call_errors.jsonl")) if x.get("tool") == "web.search"]
    assert errs and all("VALIDATION_FAILED" in x["error"] for x in errs)
    rows = [r for r in read_jsonl(os.path.join(e["run_dir"], "s5_final.jsonl")) if r.get("type") == "row"]
    assert any("twoway" in (r.get("linkedin") or "") for r in rows)  # the other sources' people are delivered
