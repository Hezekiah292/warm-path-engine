"""Default tools (worked, paid only), raw data first, industry sites last via search + page reader,
labelled sections."""
import json
import os

from wpe.steps import step1_intake, step2_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULTS = os.path.join(ROOT, "tools", "default_tools.json")
REMOVED = ("/substack/", "/bluesky/", "/facebook/", "/tiktok/", "threads.", "reddit.",
           "get_company_reviews", "/trustpilot/", "/google-business/")


def _intake():
    a = {"warm_paths_per_target": 30, "cost_cap": 0.25, "total_budget": 12.5, "budget_signed": True,
         "bell_time": 0, "tools_file": DEFAULTS}
    return step1_intake.intake(a, lambda q: None)


def test_defaults_load_paid_only_failed_tools_removed():
    a = _intake()
    tools = [t for v in a["tools"].values() if v for t in (v if isinstance(v, list) else [v])]
    assert tools and all(t["price"] > 0 for t in tools)
    assert not any(r in t["tool"] for t in tools for r in REMOVED)
    assert "reviews" not in a["tools"]


def test_order_endorsements_activity_posts_then_industry_last():
    a = _intake()
    inv = {"id": "i", "name": "Ivy Investor", "firm": "Acme", "linkedin": "https://www.linkedin.com/in/ivy",
           "fit_rank": 1}
    cats = []
    for _, ct, tool, inp, _ in step2_source.plan_calls(inv, a):
        if tool and ct.split("#")[0] not in cats:
            cats.append(ct.split("#")[0])
    assert cats[:4] == ["linkedin_recommendations", "linkedin_comments", "linkedin_reactions", "linkedin_posts"]
    assert cats[-1] == "industry"
    assert "linkedin_post_comments" not in cats and "industry_page" not in cats  # chained, never up front
    q = [inp["queryParams"]["q"] for _, ct, tool, inp, _ in step2_source.plan_calls(inv, a)
         if ct.startswith("industry")]
    assert q[0].startswith("site:pubmed") and q[2].startswith("site:patents.google.com")
    prof = [inp for _, ct, tool, inp, _ in step2_source.plan_calls(inv, a) if "dev_fusion" in (tool or "")]
    assert prof[0]["body"]["profileUrls"] == ["https://www.linkedin.com/in/ivy"]  # by URL, never by name


def test_raw_first_answers_from_the_saved_file(tmp_path):
    import gzip
    rows = [{"provider": "everyinfra", "endpoint": "/linkedin/person_profile",
             "output": {"results": {"url": "https://www.linkedin.com/in/ivy", "experience": []}}},
            {"provider": "tinyfish", "endpoint": "/search",
             "output": {"query": "\"Ivy Investor\" Acme", "results": []}}]
    p = tmp_path / "raw.jsonl.gz"
    with gzip.open(p, "wt") as f:
        f.write("\n".join(json.dumps(r) for r in rows) + "\n")
    rf = step2_source.RawFirst(str(p))
    inv = {"name": "Ivy Investor", "linkedin": "linkedin.com/in/ivy/"}
    assert rf.answer("linkedin_profile", inv, None) is rows[0] or rf.answer("linkedin_profile", inv, None)["endpoint"]
    assert rf.answer("web", inv, {"queryParams": {"q": "\"ivy  investor\" acme"}})["endpoint"] == "/search"
    assert rf.answer("web", inv, {"queryParams": {"q": "something else"}}) is None
    assert rf.answer("linkedin_posts", inv, {"body": {"url": "x"}}) is None


def test_search_results_and_page_text_any_shape():
    out = {"results": [{"url": "https://pubmed.ncbi.nlm.nih.gov/1", "title": "T", "snippet": "S"}]}
    assert list(step2_source.search_results(out)) == [("https://pubmed.ncbi.nlm.nih.gov/1", "T", "S")]
    assert "hello" in step2_source.page_text({"data": {"content": "hello"}})


def test_sections_are_labelled_in_the_final_sheet(tmp_path):
    from openpyxl import load_workbook
    from wpe.steps.step6_deliver import _sheet
    p = str(tmp_path / "s.xlsx")
    _sheet(p, [{"person": "A", "sources": ["linkedin_comments", "linkedin_reactions", "linkedin_posts",
                                           "linkedin_two_way"]}], "warm_paths")
    row = list(load_workbook(p).active.iter_rows(values_only=True))[1]
    assert "activity: commented on" in row[9] and "activity: reacted to" in row[9]
    assert "own posts (last 50)" in row[9] and "two-way thread" in row[9]
