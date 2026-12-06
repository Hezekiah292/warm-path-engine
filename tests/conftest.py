import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

IVY = "https://www.linkedin.com/in/ivy"


def tools():
    q = {"queryParams": {"url": "{linkedin}", "page": "{page}"}}
    return {
        "linkedin_profile": {"tool": "li.profile", "price": 0.01, "input": q},
        "linkedin_comments": {"tool": "li.comments", "price": 0.01, "input": q},
        "linkedin_post_comments": {"tool": "li.postcomments", "price": 0.01, "input": q},
        "linkedin_mentions": {"tool": "li.mentions", "price": 0.01,
                              "queries": ["{name}", "{name} {firm}", "@{name}"],
                              "input": {"queryParams": {"q": "{query}"}}},
        "web": {"tool": "web.search", "price": 0.01, "input": {"queryParams": {"q": "{name}"}}},
        "linkedin_resolve": {"tool": "li.resolve", "price": 0.01,
                             "input": {"queryParams": {"q": "{person}"}}},
    }


def scenario(state_dir, **over):
    t = {
        "li.profile": {"cost": 0.01, "output": [
            {"name": "Ivy Investor", "linkedinUrl": "https://www.linkedin.com/in/ivy", "recommendations": [
                {"name": "Rec Person", "linkedinUrl": "https://linkedin.com/in/rec", "text": "I recommend Ivy"}]},
            {"name": "Bob Backer", "linkedinUrl": "https://www.linkedin.com/in/bob", "recommendations": [
                {"name": "Rec Person", "linkedinUrl": "https://linkedin.com/in/rec", "text": "I recommend Bob"}]}]},
        "li.comments": {"cost": 0.01, "output": [
            {"author": {"name": "Two Way", "url": "https://www.linkedin.com/in/twoway"}, "text": "great post"}]},
        "li.postcomments": {"cost": 0.01, "output": [
            {"author": {"name": "Two Way", "url": "https://www.linkedin.com/in/twoway"}, "text": "thanks Ivy"},
            {"name": "No Link Guy", "text": "we spoke on a podcast together"}]},
        "li.mentions": {"cost": 0.01, "output": [
            {"name": "Famous Celebrity", "linkedin": "https://linkedin.com/in/celeb"}]},
        "web.search": {"cost": 0.01, "output": {"results": [  # a search reply: url, title, snippet
            {"url": "https://www.linkedin.com/in/pf", "title": "Portfolio Founder - CEO | LinkedIn",
             "snippet": "Ivy invested in our company, portfolio"}]}},
        "li.resolve": {"cost": 0.01, "output": [
            {"name": "No Link Guy", "url": "https://linkedin.com/in/nolink"}]},
    }
    for k, v in over.items():
        t.setdefault(k, {}).update(v)
    return {"state_dir": state_dir, "tools": t}


@pytest.fixture
def env(tmp_path):
    def make(bell_in=30, cap=0.25, budget=5.0, investors=None, **over):
        sd = tmp_path / "fake"
        sc = tmp_path / "scenario.json"
        sc.write_text(json.dumps(scenario(str(sd), **over)))
        inv = tmp_path / "investors.json"
        inv.write_text(json.dumps(investors or [
            {"name": "Ivy Investor", "firm": "Acme Ventures", "linkedin": IVY, "fit": 9},
            {"name": "Bob Backer", "firm": "Beta Capital", "linkedin": "https://www.linkedin.com/in/bob", "fit": 3}]))
        answers = {"warm_paths_per_target": 5, "cost_cap": cap, "total_budget": budget, "budget_signed": True,
                   "bell_time": time.time() + bell_in, "tools": tools(), "free_tools_approved": []}
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        return {"scenario": "fake:" + str(sc), "state_dir": str(sd), "investors": str(inv),
                "answers": answers, "run_dir": str(run_dir)}
    return make
