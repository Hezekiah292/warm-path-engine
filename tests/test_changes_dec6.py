"""Changes asked for on 6 Dec: context-unknown ranked by Opus, positions -> reviews + invested,
tools file at intake, endorsements + activity first (last 50 posts), two-way a separate pull."""
import json

from tests.conftest import tools
from wpe.extract import positions
from wpe.steps import step1_intake, step2_source, step3_sort, step5_filter

CU = step3_sort.CONTEXT_UNKNOWN


def test_change_1_context_unknown_ranked_by_final_step_not_dropped():
    ps = [{"key": k, "name": k, "tier": 1 if k == "cu" else 2, "linkedin": "l" + k, "evidence": [],
           "flags": [CU] if k in ("cu", "cu2") else []} for k in ("a", "b", "cu", "cu2")]
    keep, _, dropped = step5_filter.apply_decisions(ps, {"decisions": [
        {"key": "a", "decision": "keep"}, {"key": "b", "decision": "keep"},
        {"key": "cu", "decision": "keep", "position": 2},
        {"key": "cu2", "decision": "drop", "reason": "unknown context"}]})
    assert [p["key"] for p in keep] == ["a", "cu", "b", "cu2"] and not dropped


def test_change_2_positions_mark_invested_and_drive_reviews():
    prof = {"results": {"display_name": "Ivy", "experience": [
        {"title": "Founder & CEO", "company": "Acme Bio"}, {"title": "Board Member", "company": "Zeta.com"}]}}
    pos = positions(prof)
    assert [(p["company"], p["c_level"]) for p in pos] == [("Acme Bio", True), ("Zeta.com", False)]
    held = {"acmebio", "zeta"}
    p = {"name": "X", "evidence": [{"category": "web", "record": {"name": "X", "company": "Zeta Inc"}}]}
    tier, invested, flags = step3_sort.classify(p, {}, held)
    assert invested and any("Zeta" in f for f in flags)
    _, invested2, flags2 = step3_sort.classify(p, {}, None)
    assert not invested2 and "investor positions unknown" in flags2
    a = {"tools": dict(tools(), reviews={"tool": "rv:/reviews", "price": 0.01,
                                        "input": {"queryParams": {"company": "{company}"}}}),
         "free_tools_approved": []}
    inv = {"id": "i", "name": "Ivy", "firm": "F", "linkedin": "u", "fit_rank": 1}
    assert not [c for c in step2_source.plan_calls(inv, a) if c[1].startswith("reviews")]
    rv = list(step2_source.plan_calls(inv, a, None, ["Acme Bio"]))
    assert [c[3] for c in rv] == [{"queryParams": {"company": "Acme Bio"}}]


def test_change_3_tools_file_entered_at_intake(tmp_path):
    f = tmp_path / "tools.json"
    t = tools()
    t["web"] = {"provider": "tinyfish", "endpoint": "/search", "price": 0.001,
                "input": {"queryParams": {"query": "{name}"}}}
    f.write_text(json.dumps(dict(t, _note="ignored")))
    asked = []
    a = step1_intake.intake({"warm_paths_per_target": 3, "total_budget": 1, "budget_signed": True,
                             "bell_time": 0}, lambda q: asked.append(q) or str(f))
    assert asked == ["Tools file (path to the JSON of allowed tools)?"]
    assert a["tools"]["web"]["tool"] == "tinyfish:/search" and "_note" not in a["tools"]


def test_change_5_endorsements_and_activity_first_two_way_separate_last_50_posts():
    order = step1_intake.SOURCE_ORDER
    # endorsements/recommendations, then activity (own section), then own posts -> comments -> replies
    assert order[:6] == ["linkedin_recommendations", "linkedin_comments", "linkedin_reactions",
                         "linkedin_posts", "linkedin_post_comments", "linkedin_replies"]
    assert order[-2:] == ["industry", "industry_page"]  # industry sites last
    a = {"tools": {"linkedin_posts": {"tool": "p:/posts", "price": 0.01, "max_pages": 9,
                                      "input": {"queryParams": {"u": "{linkedin}", "page": "{page}"}}}},
         "free_tools_approved": []}
    inv = {"id": "i", "name": "Ivy", "linkedin": "u", "fit_rank": 1}
    assert len(list(step2_source.plan_calls(inv, a))) == 1
    posts = [{"id": i} for i in range(120)]
    assert len(step2_source.last_posts(posts)) == 50
    assert len(step2_source.last_posts({"data": {"posts": posts}})["data"]["posts"]) == 50
