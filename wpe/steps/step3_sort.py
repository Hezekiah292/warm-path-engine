"""Step 3: sort candidates + LinkedIn resolution (the last calling step).

Order: 1 two-way interaction outside work, 2 endorsements/recommendations,
3 worked directly together (co-authors, patents), 4 podcasts/panels/events led
together, 5 co-founders of other companies (outside the firm and investing),
6 everyone else (including people they invested in).
Resolution never runs on someone who already has a linkedin.com/in/ link.
People with no LinkedIn do not qualify.
"""
import os
import re
import threading
import time

from ..extract import linkedin_profile, norm_company, norm_name, people, person_companies
from ..io import append_jsonl
from ..toolstats import order_tools
from .step1_intake import RESOLVE, VERIFY, tools_for
from .step2_source import fill_input

STEP = "s3"

INV_TO_PERSON = {"linkedin_comments", "linkedin_reactions", "linkedin_replies"}
PERSON_TO_INV = {"linkedin_post_comments", "linkedin_mentions"}
CONTEXT_UNKNOWN = "two-way: outside-work context unknown"
TIER_NAMES = {1: "two-way interaction outside work", 2: "endorsement / recommendation",
              3: "worked together (co-author, patent, project)", 4: "podcast / panel / event together",
              5: "co-founder of another company", 6: "other"}
RX = {
    "endorse": re.compile(r"endors|recommend", re.I),
    "collab": re.compile(r"co-?author|patent|inventor|co-?wrote|project", re.I),
    "stage": re.compile(r"podcast|panel|webinar|summit|keynote|moderat|\bhost|\bevent", re.I),
    "cofounder": re.compile(r"co-?\s?founder|co-?\s?founded", re.I),
    "invested": re.compile(r"portfolio|invested in|investment in|backed by", re.I),
    "work": re.compile(r"\b(?:colleagues?|coworkers?|co-workers?|our team|at work|hiring)\b", re.I),
}


# One-way rule (does not qualify) stays on LinkedIn's interactions, as before.
SOCIAL = INV_TO_PERSON | PERSON_TO_INV | {"linkedin_two_way"}
# Every social interaction, on every social the engine pulls (step 4d takes all of them).
SOCIAL_INV_TO_PERSON = {"linkedin_post_tags", "instagram_tags_by_investor", "x_mentions_by_investor",
                        "web_social_by_investor"}
SOCIAL_PERSON_TO_INV = {"instagram_tagged_by_person", "youtube_with_investor", "web_social_by_person"}
ALL_SOCIAL = SOCIAL | SOCIAL_INV_TO_PERSON | SOCIAL_PERSON_TO_INV
ONE_WAY = "social media one-way: does not qualify"


def qualifies(person, tier):
    """A social-media interaction qualifies only when it is two-way (tier 1): the investor commented
    on / replied to / reacted to them AND they commented on / mentioned the investor, on any posts,
    matched by LinkedIn link. Evidence that is only one-way social activity does not qualify."""
    cats = {e["category"] for e in person["evidence"]}
    return tier == 1 or not cats <= SOCIAL


def classify(person, investor, held=None):
    """held: normalised companies the investor holds a position in (None = unknown)."""
    cats = {e["category"] for e in person["evidence"]}
    text = " ".join(str(e.get("record", "")) for e in person["evidence"])
    flags = []
    # the investor replied under this person's comment on their own post = two-way
    two_way = (bool(cats & (INV_TO_PERSON | SOCIAL_INV_TO_PERSON)) and bool(cats & (PERSON_TO_INV | SOCIAL_PERSON_TO_INV))
               or "linkedin_two_way" in cats)
    if two_way and RX["work"].search(text):
        two_way = False
    elif two_way:
        flags.append(CONTEXT_UNKNOWN)
    cofounder = bool(RX["cofounder"].search(text))
    firm = (investor.get("firm") or "").strip().lower()
    if cofounder and firm and firm in text.lower():
        cofounder = False
    if cofounder and not firm:
        flags.append("co-founder: investor firm unknown")
    tier = 6
    if cofounder:
        tier = 5
    if RX["stage"].search(text):
        tier = 4
    if RX["collab"].search(text):
        tier = 3
    if "linkedin_recommendations" in cats or RX["endorse"].search(text):
        tier = 2
    if two_way:
        tier = 1
    invested = bool(RX["invested"].search(text))
    comps = set()
    for e in person["evidence"]:
        comps |= person_companies(e.get("record"))
    if held is None:
        flags.append("investor positions unknown")
    elif not comps:
        flags.append("person's company unknown")
    else:
        hit = sorted(c for c in comps if norm_company(c) and norm_company(c) in held)
        if hit:
            invested = True  # the investor holds a position in this person's company
            flags.append("invested: investor holds a position at " + ", ".join(hit))
    return tier, invested, flags


class Book:
    """Per-investor people, one per LinkedIn profile (a name-only mention waits for resolution)."""

    def __init__(self):
        self.people = {}

    def add(self, c):
        n = norm_name(c["name"])
        # a name-only mention is never attached to a same-named profile found earlier
        # (that would depend on arrival order); it is resolved on its own (cached, free
        # when repeated) and same-person merging happens at the final step
        key = c["linkedin"] or ("name:" + n)
        p = self.people.get(key)
        if p is None:
            p = self.people[key] = {"name": c["name"], "linkedin": c["linkedin"], "evidence": []}
        ev = {k: c[k] for k in ("category", "tool", "raw_key", "record")}
        if c.get("warm_no_screen"):
            ev["warm_no_screen"] = True
        if ev not in p["evidence"]:  # a replayed (cached) reply adds nothing new
            p["evidence"].append(ev)
        return key, p

    def rekey(self, old, li):
        p = self.people.pop(old)
        p["linkedin"] = li
        if li in self.people:
            self.people[li]["evidence"] += [e for e in p["evidence"] if e not in self.people[li]["evidence"]]
        else:
            self.people[li] = p
        return li, self.people[li]


def run(ctx):
    a = ctx.intake
    out = os.path.join(ctx.run_dir, "s3_sorted.jsonl")
    flags = os.path.join(ctx.run_dir, "flags.jsonl")
    investors, held = {}, {}
    books, open_res, pend_done = {}, {}, {}
    lock = threading.Lock()
    resolvers = order_tools(tools_for(RESOLVE, a), ctx.tool_stats)
    verifiers = tools_for(VERIFY, a)

    def verified(inv_id, li, name):
        """engine3 step 9: scrape the found profile; keep the link only if it is the named person.
        No verify tool, or the check gives no reply: the name-matched link is kept."""
        for spec in verifiers:
            inp = fill_input(spec, {"linkedin_url": li})
            if inp is None:
                continue
            reply = ctx.caller.call(inv_id, spec["tool"], inp, spec["price"])
            if not reply:
                return True
            top = next((n for n, _, _ in people(reply.get("output")) if n), None)  # the profile's own name
            return top is None or norm_name(top) == norm_name(name)
        return True

    emit_lock = threading.RLock()

    def emit(inv_id, key, p, inv):
        # snapshot + write as one step: a person's evidence only grows, so the last line written
        # for a person is always the fullest (steps 4 and 5 use the last one)
        with emit_lock:
            _emit(inv_id, key, dict(p, evidence=list(p["evidence"])), inv)

    def _emit(inv_id, key, p, inv):
        tier, invested, fl = classify(p, inv, held.get(inv_id))
        ok = qualifies(p, tier)
        if not ok:
            fl = fl + [ONE_WAY]
        # re-emitted whenever new evidence arrives: a one-way person becomes two-way when the
        # other direction turns up later (any post); step 4 uses the latest
        append_jsonl(out, {"type": "person", "t": time.time(), "investor": inv_id, "key": key, "name": p["name"],
                           "linkedin": p["linkedin"], "tier": tier, "tier_name": TIER_NAMES[tier],
                           "invested": invested, "flags": fl, "evidence": p["evidence"], "qualifies": ok})

    def close_if_ready(inv_id):
        with lock:
            ready = inv_id in pend_done and open_res.get(inv_id, 0) == 0
            msg = pend_done.pop(inv_id, None) if ready else None
        if msg:
            left = ctx.ledger.finish_investor(inv_id)
            append_jsonl(out, dict(msg, leftover_returned=left))

    def resolve(inv_id, key, p, inv):
        try:
            li = None
            for spec in resolvers:
                nm = p["name"].split()
                fields = {"person_" + k: v for k, v in (p["evidence"][0].get("record") or {}).items()
                          if isinstance(v, str)}
                comps = sorted({c for e in p["evidence"] for c in person_companies(e.get("record")) if c})
                if comps:  # the candidate's own company (the firm-and-name search needs it; else skipped)
                    fields["person_company"] = comps[0]
                fields.pop("person_company", None) if not fields.get("person_company") else None
                inp = fill_input(spec, dict(inv, person=p["name"], person_first=nm[0] if nm else "",
                                            person_last=nm[-1] if len(nm) > 1 else "", **fields))
                if inp is None:
                    continue
                reply = ctx.caller.call(inv_id, spec["tool"], inp, spec["price"])
                if reply:
                    for name, cand_li, _ in people(reply.get("output")):
                        if cand_li and norm_name(name) == norm_name(p["name"]):
                            li = cand_li
                            break
                    if not li:
                        li = next((linkedin_profile(v) for v in _strings(reply.get("output")) if linkedin_profile(v)), None)
                if li and not verified(inv_id, li, p["name"]):
                    append_jsonl(flags, {"investor": inv_id, "name": p["name"], "tool": spec["tool"], "link": li,
                                         "flag": "found link is a different person: next tool tried"})
                    li = None
                if li:
                    break
            with lock:
                if li:
                    key2, p2 = books[inv_id].rekey(key, li)
                else:
                    p["unresolved"] = True
            if li:
                emit(inv_id, key2, p2, inv)
            else:
                append_jsonl(flags, {"investor": inv_id, "name": p["name"], "flag": "no LinkedIn: does not qualify"})
        finally:
            with lock:
                open_res[inv_id] -= 1
            close_if_ready(inv_id)

    threads = []
    for item in ctx.upstream("s2_candidates.jsonl"):
        ctx.check_code()
        inv_id = item["investor"]
        if inv_id not in investors:
            investors[inv_id] = ctx.investor(inv_id)
            books[inv_id] = Book()
            open_res[inv_id] = 0
        inv = investors[inv_id]
        if item["type"] == "investor_positions":
            held[inv_id] = {norm_company(x["company"]) for x in item["positions"] if norm_company(x["company"])}
            with lock:
                ready = [(k, p) for k, p in books[inv_id].people.items() if p["linkedin"]]
            for k, p in ready:  # re-sort everyone already passed on
                emit(inv_id, k, p, inv)
            continue
        if item["type"] == "investor_done":
            with lock:
                pend_done[inv_id] = item
            close_if_ready(inv_id)
            continue
        with lock:
            key, p = books[inv_id].add(item)
            needs = not p["linkedin"] and not p.get("resolving") and not p.get("unresolved")
            if needs:
                p["resolving"] = True
                open_res[inv_id] += 1
        if p["linkedin"]:
            emit(inv_id, key, p, inv)
        elif needs:
            if not resolvers:
                with lock:
                    open_res[inv_id] -= 1
                    p["unresolved"] = True
                append_jsonl(flags, {"investor": inv_id, "name": p["name"],
                                     "flag": "no LinkedIn and no resolution tool allowed"})
                continue
            t = threading.Thread(target=resolve, args=(inv_id, key, p, inv), daemon=True)
            t.start()
            threads.append(t)
    for t in threads:
        t.join()
    for inv_id in list(pend_done):
        close_if_ready(inv_id)


def _strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from _strings(v)
