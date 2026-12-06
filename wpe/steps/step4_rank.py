"""Step 4: code ranks. By the step 3 order, then by more data ("beats":
most qualified first, then more data). Each person is passed on as soon as ranked."""
import os
import time

from ..io import append_jsonl

STEP = "s4"


def data_score(p):
    cats = {e["category"] for e in p["evidence"]}
    return (len(cats), len(p["evidence"]))


def rank_key(p):
    d = data_score(p)
    return (p["tier"], -d[0], -d[1], p["name"].lower(), p["key"])


def run(ctx):
    out = os.path.join(ctx.run_dir, "s4_ranked.jsonl")
    latest = {}
    for item in ctx.upstream("s3_sorted.jsonl"):
        ctx.check_code()
        inv = item["investor"]
        if item["type"] == "person":
            latest.setdefault(inv, {})[item["key"]] = item
            append_jsonl(out, dict(item, type="ranked_person", data=list(data_score(item))))
        elif item["type"] == "investor_done":
            allp = latest.pop(inv, {}).values()
            people = sorted((p for p in allp if p.get("qualifies", True)), key=rank_key)
            # one-way social only: does not qualify; kept on record, never passed to step 5
            append_jsonl(out, {"type": "investor_ranked", "t": time.time(), "investor": inv,
                               "order": [p["key"] for p in people], "reason": item.get("reason"),
                               "not_qualified": sorted(p["key"] for p in allp if not p.get("qualifies", True))})
