"""Step 1: intake + fit sort.

Intake asks: warm paths per target, cost cap per investor, total budget (signed once
per run), bell time, tools allowed, which free tools are approved.
Rule 23: nothing is invented; a missing answer -> one short question.
Rule 14: only tools entered here are ever called. No $0 tools are ever used (user, 6 Dec).
"""
import csv
import datetime as dt
import json
import os

DEFAULT_CAP = 0.25

# Step 2 fill order (rule 13: order comes only from the user's rules).
# The saved raw data is read first (Part B, and Part A's answers from it); then paid tools; industry sites last.
SOURCE_ORDER = [
    # 1 endorsements + recommendations (warm, no screening)
    "linkedin_recommendations",
    # 2 activity: their comments / reactions on other people's content (own section)
    "linkedin_comments", "linkedin_reactions",
    # 3 own posts (last 50) -> comments on them -> replies: two-way threads
    "linkedin_posts", "linkedin_post_comments", "linkedin_replies",
    "linkedin_mentions", "linkedin_profile",
    "reviews", "web", "x", "socials", "youtube",
    # 4 industry sites last (default web search + page reader)
    "industry", "industry_page",
]
# Section labels in the data and the final file.
LABELS = {"linkedin_recommendations": "recommendation (received / given)",
          "linkedin_comments": "activity: commented on", "linkedin_reactions": "activity: reacted to",
          "linkedin_posts": "own posts (last 50)", "linkedin_post_comments": "own posts (last 50): comments",
          "linkedin_replies": "own posts (last 50): replies", "linkedin_two_way": "own posts (last 50): two-way thread",
          "linkedin_mentions": "mentions", "linkedin_profile": "profile", "web": "web", "x": "X",
          "socials": "socials", "youtube": "YouTube",
          "linkedin_post_tags": "social: investor tagged them (LinkedIn post)",
          "linkedin_coauthors": "worked together: publication co-author / project contributor / award shared",
          "instagram_tags_by_investor": "social: investor tagged them (Instagram)",
          "instagram_tagged_by_person": "social: they tagged the investor (Instagram)",
          "x_mentions_by_investor": "social: investor mentioned them (X)",
          "youtube_with_investor": "social: YouTube with the investor",
          "web_social_by_investor": "social (found via web): investor's post", "web_social_by_person": "social (found via web): their post",
          "social_deeper": "social deeper (step 4d)", "industry": "industry site", "saved-raw": "raw data"}
ACTIVITY_POSTS = 50
# Profile pulls whose reply carries the investor's positions (rule: reviews + invested).
POSITION_CATS = {"linkedin_recommendations", "linkedin_profile"}
RESOLVE = "linkedin_resolve"
VERIFY = "linkedin_verify"
DEEPER = "deeper"  # Part B only: go deeper on a relationship already found
SOCIAL_DEEPER = "social_deeper"  # step 4d: deeper on social-media two-way warm paths only
MIN_MENTION_QUERIES = 3


class Missing(Exception):
    pass


def _ask_until(ask, question, parse):
    ans = ask(question)
    if ans is None or str(ans).strip() == "":
        raise Missing(question)
    return parse(str(ans).strip())


def load_investors(path, columns=None):
    """columns: {"name": ..., "firm": ..., "linkedin": ..., "fit": ...} when the list uses other headers."""
    if path.endswith(".json"):
        with open(path, newline="") as f:
            rows = json.load(f)
    else:
        with open(path, newline="") as f:
            rows = list(csv.DictReader(f))
    if columns:
        rows = [dict(r, **{k: r.get(v) for k, v in columns.items()}) for r in rows]
    return rows


def fit_sort(rows, ask, id_prefix=""):
    if not rows:
        raise Missing("investor list is empty")
    if any(str(r.get("fit", "")).strip() == "" for r in rows):
        col = _ask_until(ask, "Some investors have no 'fit' score. Which column holds fit?", str)
        for r in rows:
            r["fit"] = r.get(col, "")
        if any(str(r.get("fit", "")).strip() == "" for r in rows):
            raise Missing("fit score still missing for some investors")
    ranked = sorted(rows, key=lambda r: -float(r["fit"]))  # stable: list order breaks ties
    for i, r in enumerate(ranked):
        r["fit_rank"] = i + 1
        r["id"] = f"{id_prefix}inv{i + 1:04d}"
    return ranked


def intake(answers, ask):
    """answers: dict possibly partial. Each missing item -> one short question."""
    a = dict(answers)

    def need(key, q, parse):
        if a.get(key) in (None, ""):
            a[key] = _ask_until(ask, q, parse)
        else:
            a[key] = parse(a[key])

    need("warm_paths_per_target", "How many warm paths to map per target?", int)
    if a.get("cost_cap") in (None, ""):
        a["cost_cap"] = DEFAULT_CAP  # the brief's own default
    a["cost_cap"] = float(a["cost_cap"])
    need("total_budget", "Total budget for this run (USD)?", float)
    if a.get("budget_signed") is not True:
        ans = _ask_until(ask, f"Sign the total budget of ${a['total_budget']:.2f} for this run? (yes/no)", str)
        if ans.lower() not in ("yes", "y"):
            raise Missing("total budget not signed")
        a["budget_signed"] = True
    need("bell_time", "Bell time (ISO, e.g. 2026-12-06T18:00:00)?", _parse_time)
    if not a.get("tools"):
        path = a.get("tools_file") or _ask_until(ask, "Tools file (path to the JSON of allowed tools)?", str)
        a["tools_file"] = path
        a["tools"] = load_tools_file(path)
    a["free_tools_approved"] = list(a.get("free_tools_approved") or [])
    _check_tools(a, ask)
    return a


def load_tools_file(path):
    """Tools file: {category: {"tool": "provider:endpoint", "price", "input", ...}} or a list per category.
    "provider" + "endpoint" may be given instead of "tool"."""
    with open(path) as f:
        tools = json.load(f)
    if not isinstance(tools, dict):
        raise Missing("tools file must map each category to its tool(s)")
    for cat, spec in tools.items():
        for t in spec if isinstance(spec, list) else [spec]:
            if isinstance(t, dict) and "tool" not in t and t.get("provider") and t.get("endpoint"):
                t["tool"] = f"{t['provider']}:{t['endpoint']}"
    return {k: v for k, v in tools.items() if not k.startswith("_")}


def _parse_time(v):
    if isinstance(v, (int, float)):
        return float(v)
    return dt.datetime.fromisoformat(str(v)).timestamp()


def _check_tools(a, ask):
    tools = a["tools"]
    for cat, spec in list(tools.items()):
        if cat not in SOURCE_ORDER and cat not in (RESOLVE, VERIFY, DEEPER, SOCIAL_DEEPER):
            raise Missing(f"unknown tool category {cat!r}")
        for t in spec if isinstance(spec, list) else [spec]:
            if "tool" not in t or "input" not in t:
                raise Missing(f"tool for {cat} needs 'tool' and 'input'")
            if "price" not in t:
                t["price"] = _ask_until(ask, f"Price per call for {t['tool']}?", float)
            t["price"] = float(t["price"])
    m = tools.get("linkedin_mentions")
    if m is not None:
        specs = m if isinstance(m, list) else [m]
        for t in specs:
            if len(t.get("queries", [])) < MIN_MENTION_QUERIES:
                raise Missing(f"linkedin_mentions needs at least {MIN_MENTION_QUERIES} queries")
    if RESOLVE not in tools:
        a["tools"][RESOLVE] = None  # resolution impossible; asked about below if needed


def allowed(tool_spec, intake_answers):
    """Rule 14 gate."""
    if tool_spec is None:
        return False
    if tool_spec.get("free") or tool_spec["price"] == 0:
        return False  # no $0 tools at all (user, 6 Dec): only paid tools are used
    return True


def tools_for(cat, a):
    spec = a["tools"].get(cat)
    specs = [] if spec is None else (spec if isinstance(spec, list) else [spec])
    return [t for t in specs if allowed(t, a)]


def write(run_dir, ranked, answers):
    from ..io import append_jsonl
    with open(os.path.join(run_dir, "intake.json"), "w") as f:
        json.dump(answers, f, indent=2, sort_keys=True)
    for r in ranked:
        append_jsonl(os.path.join(run_dir, "s1_investors.jsonl"), r)
