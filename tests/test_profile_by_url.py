"""Investor profile pulled by LinkedIn URL, never by name; co-authors and project contributors are
'worked together'; credential suffixes are not part of a name (user, 7 Dec)."""
import json
import os

from wpe.extract import clean_name, collaborators, endorsements
from wpe.steps.step2_source import fill_ctx, fill_input, is_investor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_profile_pulled_by_url():
    t = json.load(open(os.path.join(ROOT, "tools", "default_tools.json")))["linkedin_recommendations"]
    assert len(t) == 1 and t[0]["endpoint"] == "/dev_fusion/linkedin-profile-scraper"
    inv = {"name": "Paul Kudlow, MD, PhD", "firm": "North South Ventures", "linkedin": "https://linkedin.com/in/paulkudlow"}
    assert fill_input(t[0], fill_ctx(inv)) == {"body": {"profileUrls": ["https://www.linkedin.com/in/paulkudlow"]}}


def test_clean_name():
    assert clean_name("Paul Kudlow, MD, PhD") == "Paul Kudlow"
    assert clean_name("Tom Haywood, CFA") == "Tom Haywood"
    assert clean_name("Dr. Jane Roe MD") == "Jane Roe"
    assert fill_ctx({"name": "Paul Kudlow, MD, PhD"})["last"] == "Kudlow"
    assert is_investor("Paul Kudlow", None, {"name": "Paul Kudlow, MD, PhD"})


def test_coauthors_and_contributors():
    out = [{"fullName": "Paul Kudlow",
            "publications": [{"title": "Online distribution channel increases article usage on Mendeley",
                              "authors": [{"name": "Gunther Eysenbach", "linkedinUrl": "https://www.linkedin.com/in/eysenbach"}]}],
            "projects": [{"title": "Infovigil Project", "description": "infodemiology methods",
                          "contributors": ["Ian Moore", {"fullName": "Joshua Flowers"}]}]}]
    got = {(n, li, r["kind"]) for n, li, r in collaborators(out)}
    assert got == {("Gunther Eysenbach", "https://www.linkedin.com/in/eysenbach", "publication co-author"),
                   ("Ian Moore", None, "project contributor"), ("Joshua Flowers", None, "project contributor")}


def test_dev_fusion_given_vs_received():
    out = {"recommendations": [{"name": "Tom Hill", "text": "I have worked with Tom"}],
           "recommendationsReceived": [{"name": "Ann Lee", "text": "Paul is great"}]}
    kinds = {n: r["kind"] for n, _, r in endorsements(out)}
    assert kinds == {"Tom Hill": "recommendation_given", "Ann Lee": "recommendation_received"}
