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
from ..extract import person_companies
import json
import time
import os
import urllib.request

from ..io import append_jsonl, read_jsonl
from .step3_sort import CONTEXT_UNKNOWN

STEP = "s5"
MODEL = "claude-opus-5-5"
AGENT_TRIES = 3  # 2 Opus tries, then rows are written unfiltered (never lost)
AGENT_RETRY_WAIT = 2.0
AGENTS = 20  # Opus agents at the same time per session, all started by code at step 5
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
Candidates with "warm_no_screen" are named recommendations, publication co-authors, project contributors or people named in a shared award: they are kept
whatever you decide; only merge them.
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


class FileAgent:
    """Opus agents in the run session instead of the API (user, 7 Dec). Code writes each prompt to
    <inbox>/<id>.prompt.txt and waits for <id>.reply.txt; the session's Opus agents (up to 20, each
    taking the next prompt the moment it is free) write the replies. Nothing else is read from them."""

    def __init__(self, inbox):
        self.inbox = inbox

    def __call__(self, prompt):
        import uuid
        os.makedirs(self.inbox, exist_ok=True)
        rid = uuid.uuid4().hex
        tmp = os.path.join(self.inbox, rid + ".prompt.tmp")
        with open(tmp, "w") as f:
            f.write(prompt)
        os.replace(tmp, os.path.join(self.inbox, rid + ".prompt.txt"))  # appears whole, never half-written
        reply = os.path.join(self.inbox, rid + ".reply.txt")
        while not os.path.exists(reply):
            time.sleep(1)
        time.sleep(0.5)
        return open(reply).read()


BATCH_CHARS = 400_000  # about 100k tokens of candidates per Opus call


def batch_people(slim, limit=BATCH_CHARS):
    """Split one investor's candidates into batches that fit one Opus call, in rank order.
    Evidence is never cut: a person too big on their own is sent alone, whole."""
    batches, cur, size = [], [], 0
    for p in slim:
        n = len(json.dumps(p))
        if cur and size + n > limit:
            batches.append(cur)
            cur, size = [], 0
        cur.append(p)
        size += n
    if cur:
        batches.append(cur)
    return batches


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
        if any(isinstance(e, dict) and e.get("warm_no_screen") for e in p["evidence"]):
            # named endorsement / recommendation: warm, never screened out
            p["flags"] = p.get("flags", []) + ["endorsement/recommendation: warm, not screened"]
            keep.append(p)
            continue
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


def _merge_groups(people, extra):
    """Same person: same LinkedIn profile, plus the groups the filter named. Union-find."""
    parent = {p["key"]: p["key"] for p in people}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k
    by_li = {}
    for p in people:
        if p.get("linkedin"):
            by_li.setdefault(p["linkedin"], []).append(p["key"])
    for g in list(by_li.values()) + [[k for k in g if k in parent] for g in extra]:
        for k in g[1:]:
            parent[find(k)] = find(g[0])
    groups = {}
    for k in parent:
        groups.setdefault(find(k), []).append(k)
    return [g for g in groups.values() if len(g) > 1]


def _inv_key(inv):
    from ..extract import linkedin_profile, norm_name
    return linkedin_profile(inv.get("linkedin") or "") or "name:" + norm_name(inv.get("name") or "")


def run(ctx, agent=None):
    """The only agent in the workflow. Both parts feed it; it writes each part's own rows
    and the merged rows (same people merged)."""
    from ..io import Tail
    from .step4_rank import rank_key
    agent = agent or ctx.agent or AnthropicAgent()
    out = os.path.join(ctx.run_dir, "s5_final.jsonl")
    parts = ctx.intake.get("parts") or [["A", ctx.run_dir]]
    invs, expected = {}, {}
    for label, d in parts:
        for inv in read_jsonl(os.path.join(d, "s1_investors.jsonl")):
            invs[(label, inv["id"])] = inv
            expected.setdefault(_inv_key(inv), set()).add(label)
    targets = sorted({i.get("name") for i in invs.values()})
    # Part A's last step before this one is the social deeper step (4d) when the run has it
    src = {label: (("sd_ranked.jsonl", "sd.done") if label == "A" and ctx.intake.get("_a_upstream") == "sd"
                   else ("s4_ranked.jsonl", "s4.done")) for label, _ in parts}
    tails = {label: Tail(os.path.join(d, src[label][0])) for label, d in parts}
    people = {label: {} for label, _ in parts}
    ready, done_parts, handled = {}, set(), set()
    limit = ctx.intake["warm_paths_per_target"]

    import queue
    import threading
    waiting = queue.Queue()
    log = os.path.join(ctx.run_dir, "s5_agents.jsonl")

    def agent_worker(n):
        """One of the 20 agents: takes the next waiting investor the moment it is free."""
        while True:
            item = waiting.get()
            if item is None:
                return
            ikey, got = item
            append_jsonl(log, {"event": "start", "agent": n, "investor": ikey, "t": time.time()})
            try:
                for attempt in range(AGENT_TRIES):
                    try:
                        work(ikey, got, use_agent=attempt < AGENT_TRIES - 1)
                        break
                    except Exception as e:  # never lose an agent or an investor silently
                        import traceback
                        append_jsonl(os.path.join(ctx.run_dir, "agent_failures.jsonl"),
                                     {"investor": ikey, "attempt": attempt + 1, "error": repr(e),
                                      "trace": traceback.format_exc()})
                        time.sleep(AGENT_RETRY_WAIT)
                else:
                    append_jsonl(os.path.join(ctx.run_dir, "errors.jsonl"),
                                 {"step": "s5", "investor": ikey, "error": "rows not written"})
            finally:
                append_jsonl(log, {"event": "end", "agent": n, "investor": ikey, "t": time.time()})

    agents = [threading.Thread(target=agent_worker, args=(n,), daemon=True) for n in range(AGENTS)]
    for t in agents:
        t.start()

    def finish(ikey):
        got = ready.pop(ikey)
        handled.add(ikey)
        append_jsonl(log, {"event": "waiting", "investor": ikey, "t": time.time()})
        waiting.put((ikey, got))

    def work(ikey, got, use_agent=True):
        union = sorted([p for lst in got.values() for p in lst], key=rank_key)
        inv = next((lst[0]["_inv"] for lst in got.values() if lst), None)  # a part may have found nobody
        if not union:
            append_jsonl(out, {"type": "investor_final", "investor": ikey, "kept": 0})
            return
        slim = [{"key": p["key"], "name": p["name"], "linkedin": p["linkedin"], "tier": p["tier_name"],
                 "flags": p.get("flags", []), "invested": p["invested"],
                 "evidence": [e.get("record") for e in p["evidence"]],  # all evidence, never cut
                 "warm_no_screen": any(e.get("warm_no_screen") for e in p["evidence"])} for p in union]
        others = [t for t in targets if t != inv.get("name")]
        if use_agent:
            result = {"decisions": [], "merge": []}
            batches = batch_people(slim)
            for n, batch in enumerate(batches):
                text = agent(PROMPT % (CONTEXT_UNKNOWN, json.dumps({k: v for k, v in inv.items() if not k.startswith("_")}),
                                       json.dumps(others), json.dumps(batch)))
                append_jsonl(os.path.join(ctx.run_dir, "s5_agent_raw.jsonl"),
                             {"investor": ikey, "batch": n + 1, "batches": len(batches), "text": text})
                r = _parse(text)
                result["decisions"] += r.get("decisions", [])
                result["merge"] += r.get("merge", [])
        else:  # Opus failed every try: nobody is lost; all kept, flagged "no decision from filter"
            result = {"decisions": [], "merge": []}
            append_jsonl(os.path.join(ctx.run_dir, "flags.jsonl"),
                         {"investor": ikey, "flag": "final filter failed: everyone kept unfiltered"})
        views = [(label, [p for p in union if p["_part"] == label]) for label in sorted(got)]
        views.append(("merged", union))
        for label, ps in views:
            if not ps:
                continue
            keys = {p["key"] for p in ps}
            groups = _merge_groups(ps, [[k for k in g if k in keys] for g in result.get("merge", [])])
            keep, inv_only, dropped = apply_decisions(ps, {"decisions": result.get("decisions", []), "merge": groups})
            pinv = inv if label == "merged" else ps[0]["_inv"]
            for rank, p in enumerate(keep, 1):  # highest rated first; nobody kept is left out
                append_jsonl(out, {"type": "row", "part": label,
                                   "sheet": "warm_paths" if rank <= limit else "extras", "investor": ikey,
                                   "rank": rank, **_row(p, pinv)})
            for p in inv_only:
                append_jsonl(out, {"type": "row", "part": label, "sheet": "investment_only", "investor": ikey,
                                   **_row(p, pinv)})
            for p in dropped:
                append_jsonl(out, {"type": "row", "part": label, "sheet": "dropped", "investor": ikey,
                                   **_row(p, pinv)})
        append_jsonl(out, {"type": "investor_final", "investor": ikey, "parts": sorted(got)})

    def try_finish(ikey):
        if ikey in ready and expected[ikey] <= set(ready[ikey]) | done_parts:
            finish(ikey)

    while len(done_parts) < len(parts):
        moved = False
        for label, d in parts:
            if label in done_parts:
                continue
            upstream_done = os.path.exists(os.path.join(d, src[label][1]))  # written after its last row
            items = tails[label].poll()
            moved |= bool(items)
            for item in items:
                ctx.check_code()
                key = (label, item["investor"])
                if item["type"] == "ranked_person":
                    people[label].setdefault(item["investor"], {})[item["key"]] = item
                    continue
                latest = people[label].pop(item["investor"], {})
                inv = invs[key]
                ranked = [dict(latest[k], key=f"{label}:{k}", _part=label, _inv=inv)
                          for k in item["order"] if k in latest]
                ikey = _inv_key(inv)
                ready.setdefault(ikey, {})[label] = ranked
                if not ranked:
                    ready[ikey][label] = []
                try_finish(ikey)
            if upstream_done and not items:
                done_parts.add(label)
                for ikey in list(ready):
                    try_finish(ikey)
        if not moved:
            time.sleep(0.01)
    for ikey in list(ready):
        finish(ikey)
    for _ in agents:
        waiting.put(None)
    for t in agents:
        t.join()


def _row(p, inv):
    return {"investor_name": inv.get("name"), "firm": inv.get("firm"), "person": p["name"],
            "linkedin": p["linkedin"], "tier": p["tier"], "tier_name": p["tier_name"],
            "invested": p["invested"], "evidence_count": len(p["evidence"]),
            "sources": sorted({e["category"] for e in p["evidence"]}),
            "raw_keys": sorted({e["raw_key"] for e in p["evidence"] if e.get("raw_key")}),
            "flags": p.get("flags", []), "merged_from": p.get("merged_from", []),
            "filter_reason": p.get("filter_reason"),
            "person_company": next(iter(sorted({c for e in p["evidence"] for c in person_companies(e.get("record")) if c})), None)}
