"""Step 5r: LinkedIn resolution for the warm paths the Opus filter kept (user, 7 Dec).

Reads every row of s5_final.jsonl. A kept row (warm paths, extras, investment only) with no LinkedIn
is resolved the engine3 way (wpe/resolve.py); every row is written on to s5r_final.jsonl, with the
link found; a kept row whose LinkedIn is not found is moved to the dropped sheet. Dropped rows pass through unchanged. Code only."""
import os
from concurrent.futures import ThreadPoolExecutor

from ..io import append_jsonl, read_jsonl
from ..resolve import Resolver

STEP = "s5r"
KEPT = ("warm_paths", "extras", "investment_only")


def run(ctx):
    src = os.path.join(ctx.run_dir, "s5_final.jsonl")
    out = os.path.join(ctx.run_dir, "s5r_final.jsonl")
    flags = os.path.join(ctx.run_dir, "flags.jsonl")
    done = {(r.get("investor"), r.get("part"), r.get("person"), r.get("sheet"))
            for r in read_jsonl(out) if r.get("type") == "row"}  # resume: rows already written stay
    rows = list(ctx.upstream("s5_final.jsonl"))
    invs = {i["id"]: i for i in ctx.all_investors()}
    res = Resolver(ctx.caller, ctx.intake, ctx.tool_stats, flags)
    opened = set()

    def one(r):
        if r.get("type") != "row" or (r.get("investor"), r.get("part"), r.get("person"), r.get("sheet")) in done:
            return
        if r.get("sheet") in KEPT and not r.get("linkedin"):
            inv = invs.get(r["investor"], {})
            li, tool = res.resolve(r["investor"], inv, r["person"], r.get("person_company"), r.get("person_domain"))
            if li:
                r = dict(r, linkedin=li, linkedin_found_by=tool)
            else:  # no LinkedIn found: dropped (user, 7 Dec), kept on the dropped sheet with the reason
                r = dict(r, sheet="dropped", dropped_from=r.get("sheet"), filter_reason="LinkedIn not found",
                         flags=list(r.get("flags") or []) + ["LinkedIn not found"])
        append_jsonl(out, r)

    for r in rows:
        if r.get("type") == "row" and r["investor"] not in opened:
            ctx.ledger.open_investor(r["investor"], ctx.intake["cost_cap"])
            opened.add(r["investor"])
    with ThreadPoolExecutor(max(1, ctx.workers)) as pool:
        list(pool.map(one, rows))
    for r in rows:
        if r.get("type") != "row":
            append_jsonl(out, r)
    for inv_id in opened:
        ctx.ledger.finish_investor(inv_id)
