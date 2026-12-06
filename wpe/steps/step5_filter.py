"""Step 5: Opus final filter. One Opus agent per investor. It has no tools and
cannot call Monid (rule 12); code writes the file from its decisions.

The agent:
- keeps people whose data indicates a personal relationship (no exact proof
  needed; no sign of a two-way interaction -> not qualified);
- register check: drops investors, other targets and their contacts, celebrities,
  billionaires;
- moves people linked only by the target's investment to a separate sheet;
- merges people who are the same person (rule 22).
"""
import json
import os
import urllib.request

from ..io import append_jsonl
from .step3_sort import CONTEXT_UNKNOWN

STEP = "s5"
MODEL = "claude-opus-5-5"
DECISIONS = {"keep", "drop", "investment_only"}
DROP_REASONS = {"no_two_way_sign", "register_investor", "register_other_target",
                "register_target_contact", "register_celebrity", "register_billionaire"}

PROMPT = """You are the final filter for warm-path introductions to the investor below.
For every candidate decide exactly one of: keep, drop, investment_only.
- keep: the data indicates a personal relationship with the investor. Exact proof is not needed.
- drop with reason no_two_way_sign: there is no sign of any two-way interaction.
- drop with reason register_investor | register_other_target | register_target_contact |
  register_celebrity | register_billionaire: register check.
- investment_only: the only link is the investor's investment in them / their company.
Unknown or missing data is never a reason to drop: flag it instead.
Candidates whose flags include "%s" are never dropped for that: if you keep them, give each
a "position" (1 = first) in the final kept list; everyone else keeps the given order.
Also list groups of keys that are the same person (merge).
Reply with JSON only:
{"decisions":[{"key":..., "decision":..., "reason":..., "flags":[...], "position": n}], "merge":[[key, key, ...]]}

Investor: %s
Other targets in this run (drop them and their contacts): %s
Candidates (ranked): %s
"""


class AnthropicAgent:
    def __init__(self, api_key=None):
        self.key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")

    def __call__(self, prompt):
        body = json.dumps({"model": MODEL, "max_tokens": 16000,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
            "x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as r:
            msg = json.loads(r.read())
        return "".join(b.get("text", "") for b in msg["content"] if b.get("type") == "text")


def _parse(text):
    s, e = text.find("{"), text.rfind("}")
    return json.loads(text[s:e + 1])


def apply_decisions(people, result):
    by_key = {p["key"]: dict(p) for p in people}
    # merge same person: the first key in rank order survives, evidence combined
    order = {p["key"]: i for i, p in enumerate(people)}
    for group in result.get("merge", []):
        group = sorted([k for k in group if k in by_key], key=order.get)
        if len(group) < 2:
            continue
        head = by_key[group[0]]
        for k in group[1:]:
            other = by_key.pop(k)
            head["evidence"] = head["evidence"] + other["evidence"]
            head["tier"] = min(head["tier"], other["tier"])
            head.setdefault("merged_from", []).append(other["name"])
            head["linkedin"] = head["linkedin"] or other["linkedin"]
    keep, inv_only, dropped = [], [], []
    dec = {d["key"]: d for d in result.get("decisions", [])}
    for p in sorted(by_key.values(), key=lambda p: order[p["key"]]):
        d = dec.get(p["key"])
        if d is None:
            p["flags"] = p.get("flags", []) + ["no decision from filter: kept, unknown"]
            keep.append(p)  # rule 19: unknown never disqualifies
            continue
        p["flags"] = p.get("flags", []) + list(d.get("flags", []))
        p["filter_reason"] = d.get("reason")
        if d["decision"] == "keep":
            keep.append(p)
        elif d["decision"] == "investment_only":
            inv_only.append(p)
        elif d["decision"] == "drop" and d.get("reason") in DROP_REASONS:
            dropped.append(p)
        else:
            p["flags"].append(f"drop without an allowed reason ({d.get('reason')}): kept")
            keep.append(p)
    return place_context_unknown(keep, dec), inv_only, dropped


def place_context_unknown(keep, dec):
    """Context-unknown people are ranked by this step (Opus 'position'), never dropped for it."""
    fixed = [p for p in keep if CONTEXT_UNKNOWN not in p.get("flags", [])]
    floating = [p for p in keep if CONTEXT_UNKNOWN in p.get("flags", [])]
    placed, unplaced = [], []
    for p in floating:
        pos = (dec.get(p["key"]) or {}).get("position")
        if isinstance(pos, int) and pos >= 1:
            placed.append((pos, p))
        else:
            p["flags"] = p["flags"] + ["no position from final step: placed after the ranked list"]
            unplaced.append(p)
    out = list(fixed)
    for pos, p in sorted(placed, key=lambda x: x[0]):
        out.insert(min(pos - 1, len(out)), p)
    return out + unplaced


def run(ctx, agent=None):
    agent = agent or ctx.agent or AnthropicAgent()
    out = os.path.join(ctx.run_dir, "s5_final.jsonl")
    people = {}
    targets = [i.get("name") for i in ctx.all_investors()]
    for item in ctx.upstream("s4_ranked.jsonl"):
        ctx.check_code()
        inv_id = item["investor"]
        if item["type"] == "ranked_person":
            people.setdefault(inv_id, {})[item["key"]] = item
            continue
        latest = people.pop(inv_id, {})
        ranked = [latest[k] for k in item["order"] if k in latest]
        inv = ctx.investor(inv_id)
        if not ranked:
            append_jsonl(out, {"type": "investor_final", "investor": inv_id, "kept": 0})
            continue
        slim = [{"key": p["key"], "name": p["name"], "linkedin": p["linkedin"], "tier": p["tier_name"],
                 "flags": p.get("flags", []),
                 "invested": p["invested"], "evidence": [e.get("record") for e in p["evidence"]][:40]}
                for p in ranked]
        others = [t for t in targets if t != inv.get("name")]
        text = agent(PROMPT % (CONTEXT_UNKNOWN, json.dumps(inv), json.dumps(others), json.dumps(slim)))
        append_jsonl(os.path.join(ctx.run_dir, "s5_agent_raw.jsonl"), {"investor": inv_id, "text": text})
        keep, inv_only, dropped = apply_decisions(ranked, _parse(text))
        limit = ctx.intake["warm_paths_per_target"]
        for rank, p in enumerate(keep[:limit], 1):
            append_jsonl(out, {"type": "row", "sheet": "warm_paths", "investor": inv_id, "rank": rank, **_row(p, inv)})
        for p in inv_only:
            append_jsonl(out, {"type": "row", "sheet": "investment_only", "investor": inv_id, **_row(p, inv)})
        for p in dropped:
            append_jsonl(out, {"type": "row", "sheet": "dropped", "investor": inv_id, **_row(p, inv)})
        append_jsonl(out, {"type": "investor_final", "investor": inv_id, "kept": min(len(keep), limit)})


def _row(p, inv):
    return {"investor_name": inv.get("name"), "firm": inv.get("firm"), "person": p["name"],
            "linkedin": p["linkedin"], "tier": p["tier"], "tier_name": p["tier_name"],
            "invested": p["invested"], "evidence_count": len(p["evidence"]),
            "sources": sorted({e["category"] for e in p["evidence"]}),
            "raw_keys": sorted({e["raw_key"] for e in p["evidence"] if e.get("raw_key")}),
            "flags": p.get("flags", []), "merged_from": p.get("merged_from", []),
            "filter_reason": p.get("filter_reason")}
