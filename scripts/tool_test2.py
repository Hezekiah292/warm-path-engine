"""Tool test 2 (6 Dec): through the engine only. Stage 1 = profile by own link (endorsements),
last 50 posts, Instagram tagged. Stage 2 = comments on those posts, replies under comments."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wpe import tooltest

RUN = "testdata/tooltest2_20261206"
INV = {"holly": ("https://www.linkedin.com/in/holly-maloney-7365847", "hollsmaloney"),
       "andrej": ("https://www.linkedin.com/in/andrej-petrus", "a_petrvs")}


def stage1(stop):
    plan = []
    for inv, (li, ig) in INV.items():
        plan += [{"investor": inv, "tool": "anyapi:/linkedin.profile", "price": 0.004,
                  "input": {"body": {"url": li, "route": "hedgehog"}}},
                 {"investor": inv, "tool": "anyapi:/linkedin.profile_posts_full", "price": 0.0025,
                  "input": {"body": {"url": li, "limit": 50, "includeReposts": False}}},
                 {"investor": inv, "tool": "anyapi:/instagram.tagged_posts", "price": 0.0025,
                  "input": {"body": {"handle": ig, "route": "chameleon"}}}]
    return tooltest.run_calls(plan, RUN, stop)


def stage2(plan, stop):
    return tooltest.run_calls(plan, RUN, stop)


if __name__ == "__main__":
    out, snap, stats = stage1(float(sys.argv[1]))
    print(json.dumps({"spent": snap["total_spent"], "stats": stats}))
    for row, reply in out:
        print(json.dumps(row)[:300])
