#!/usr/bin/env python3
"""Tool test through the engine only (6 Dec). Usage: tool_test.py OUT_DIR [--live]
Without --live only item 4 (offline) runs. With --live, the planned calls run through
the engine Caller with a $0.25 hard stop. Every reply is saved verbatim and sealed."""
import gzip
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from wpe import monid, tooltest  # noqa: E402
from wpe.caller import Caller  # noqa: E402
from wpe.ledger import Ledger  # noqa: E402
from wpe.rawstore import RawStore, call_key  # noqa: E402

HARD_STOP = 0.25
PAUL, DIMA = "Paul Grossinger", "Dima Kuzmin"

PLAN = [
    # 1. endorsements + recommendations, full mode, maxItems 1
    {"item": 1, "investor": PAUL, "tool": "apify:/harvestapi/linkedin-profile-search-by-name", "price": 0.008,
     "input": {"body": {"profileScraperMode": "Full", "firstName": "Paul", "lastName": "Grossinger",
                        "strictSearch": True, "maxItems": 1,
                        "currentCompanies": ["https://www.linkedin.com/company/quvy"]}}},
    {"item": 1, "investor": DIMA, "tool": "apify:/harvestapi/linkedin-profile-search-by-name", "price": 0.008,
     "input": {"body": {"profileScraperMode": "Full", "firstName": "Dima", "lastName": "Kuzmin",
                        "strictSearch": True, "maxItems": 1,
                        "currentCompanies": ["https://www.linkedin.com/company/4bio-capital"]}}},
    # 2. socials, only where the investor is known to be on the site
    {"item": 2, "investor": "Shahram Seyedin-Noor", "tool": "litescrape:/bluesky/posts", "price": 0.00015,
     "input": {"queryParams": {"actor": "shahramsn.bsky.social", "limit": 50}}},
    {"item": 2, "investor": "Holly Maloney", "tool": "anyapi:/instagram.user_posts", "price": 0.001,
     "input": {"body": {"handle": "hollsmaloney"}}},
    {"item": 2, "investor": "Andrej Petrus", "tool": "anyapi:/instagram.user_posts", "price": 0.001,
     "input": {"body": {"handle": "a_petrvs"}}},
    # 3. reviews of a company the investor leads (from profile positions)
    {"item": 3, "investor": PAUL, "tool": "trustpilot:/get_company_reviews", "price": 0.03,
     "input": {"queryParams": {"domain": "gaingels.com"}}},
    {"item": 3, "investor": DIMA, "tool": "trustpilot:/get_company_reviews", "price": 0.03,
     "input": {"queryParams": {"domain": "4biocapital.com"}}},
    {"item": 3, "investor": PAUL, "tool": "dataforseo:/trustpilot/reviews", "price": 0.0015,
     "input": {"body": {"domain": "gaingels.com", "depth": 20}}},
    {"item": 3, "investor": DIMA, "tool": "dataforseo:/trustpilot/reviews", "price": 0.0015,
     "input": {"body": {"domain": "4biocapital.com", "depth": 20}}},
    {"item": 3, "investor": PAUL, "tool": "dataforseo:/google-business/reviews", "price": 0.0015,
     "input": {"body": {"keyword": "Gaingels", "depth": 10}}},
    {"item": 3, "investor": DIMA, "tool": "dataforseo:/google-business/reviews", "price": 0.0015,
     "input": {"body": {"keyword": "4BIO Capital", "depth": 10}}},
]


class NoPost:
    """Item 4 transport: any post or poll is a failure (proves nothing is sent)."""
    posts = 0

    def post(self, tool, inp):
        NoPost.posts += 1
        raise AssertionError("posted")

    def get(self, rid):
        raise AssertionError("polled")


def item4(out):
    """Load all_calls.jsonl.gz as saved replies; re-ask 10 exact calls; cost $0, nothing posted.
    The file keeps no inputs, so only calls whose input is stated in the reply are used:
    tinyfish /search replies carry their query, and those calls were sent as {"queryParams": {"query": q}}."""
    d = os.path.join(out, "item4")
    os.makedirs(d, exist_ok=True)
    rs = RawStore(d)
    rows = [json.loads(l) for l in gzip.open(os.path.join(ROOT, "testdata/meridius/all_calls.jsonl.gz")).read().split(b"\n") if l.strip()]
    loaded, picked = 0, []
    for r in rows:
        if r.get("provider") == "tinyfish" and r.get("endpoint") == "/search" and (r.get("output") or {}).get("query"):
            tool, inp = "tinyfish:/search", {"queryParams": {"query": r["output"]["query"]}}
            k = call_key(tool, inp)
            if rs.get(k) is None:
                rs.put(k, json.dumps(r).encode(), {"tool": tool, "from": "all_calls.jsonl.gz"})
            loaded += 1
            if len(picked) < 10 and all(p[1] != inp for p in picked):
                picked.append((tool, inp, r.get("cost") or r.get("price")))
    led = Ledger(["t"], ["t"], HARD_STOP, 4e9)
    c = Caller(d, monid.MonidClient(NoPost()), led, "t")
    led.open_investor("x", HARD_STOP)
    results = []
    for tool, inp, orig_cost in picked:
        before = led.snapshot()["total_spent"]
        reply = c.call("x", tool, inp, 0.0018)
        results.append({"input": inp, "answered": reply is not None, "cost": led.snapshot()["total_spent"] - before,
                        "originally_billed": orig_cost})
    ok = len(results) == 10 and all(r["answered"] and r["cost"] == 0 for r in results) and NoPost.posts == 0
    return {"item": 4, "TRUE": ok, "saved_replies_loaded": loaded, "re_asked": len(results),
            "posted": NoPost.posts, "spend": led.snapshot()["total_spent"], "cache_hits": c.stats["cache_hits"],
            "calls": results}


def live(out):
    res, snap, stats = tooltest.run_calls([dict(p) for p in PLAN], os.path.join(out, "live"), HARD_STOP)
    return [dict(row, item=p["item"]) for (row, _), p in zip(res, PLAN)], snap, stats, res


if __name__ == "__main__":
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    r4 = item4(out)
    print(json.dumps({k: v for k, v in r4.items() if k != "calls"}))
    if "--live" in sys.argv:
        rows, snap, stats, res = live(out)
        json.dump({"rows": rows, "ledger": snap, "stats": stats}, open(os.path.join(out, "live_summary.json"), "w"),
                  indent=2)
        for r in rows:
            print(json.dumps(r))
        print("TOTAL SPENT", snap["total_spent"], "stats", stats)
