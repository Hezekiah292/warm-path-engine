"""Step 4d (Part A): go deeper on social-media two-way warm paths only, the last workflow
before the final step. Code only, its own process and its own tools ("social_deeper").

For every person step 3 confirmed two-way on social media (tier 1 with social evidence), all
calls are sent at once (up to the 600 in flight):
  - the person's own comments on other people's posts  -> how often they comment on the investor
  - the person's own reactions                            -> how often they react to the investor
  - the replies under every comment thread both appear in -> the exact words both ways
Then counts per direction, dates and the exact exchanges are attached as one evidence record
("social deeper"), which the final step reads. Everyone else passes through untouched.
"""
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from ..extract import comment_reply_url, comments_of, linkedin_profile, norm_name
from ..io import append_jsonl
from .step1_intake import tools_for
from .step2_source import fill_input
from .step3_sort import ALL_SOCIAL

STEP = "sd"
DEEPER = "social_deeper"
REPLIES = "linkedin_replies"


def needs_deeper(p):
    cats = {e.get("category") for e in p.get("evidence", []) if isinstance(e, dict)}
    return p.get("tier") == 1 and bool(cats & ALL_SOCIAL)  # every social, every platform


def _strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from _strings(v)


def _items(output):
    if isinstance(output, dict):
        for k in ("data", "items", "results", "comments", "reactions", "elements"):
            v = output.get(k)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                got = _items(v)
                if got:
                    return got
    return output if isinstance(output, list) else []


def about_investor(item, inv):
    """An activity item is on the investor's content when it carries the investor's own link
    (or their profile slug in a post link), or names them as the post's author."""
    mine = linkedin_profile(inv.get("linkedin") or "")
    slug = mine.rsplit("/", 1)[-1] if mine else None
    for s in _strings(item):
        if mine and linkedin_profile(s) == mine:
            return True
        if slug and "/posts/" + slug + "_" in s:
            return True
    for d in (item.get("post") if isinstance(item, dict) else None, item):
        if isinstance(d, dict):
            for k in ("author", "postAuthor", "actor"):
                a = d.get(k)
                n = a.get("name") if isinstance(a, dict) else a
                if isinstance(n, str) and norm_name(n) == norm_name(inv.get("name", "")):
                    return True
    return False


def _when(item):
    for k in ("createdUtc", "created_at", "date", "postedAt", "time"):
        if isinstance(item, dict) and item.get(k):
            return item[k]
    return None


def summarise(p, inv, deeper):
    """Counts per direction, dates, and exact exchanges, from step 2 evidence + the deeper replies."""
    to_person = [e for e in p["evidence"] if e.get("category") in ("linkedin_comments", "linkedin_reactions",
                                                                   "linkedin_replies", "linkedin_two_way")]
    to_inv = [e for e in p["evidence"] if e.get("category") in ("linkedin_post_comments", "linkedin_mentions",
                                                                "linkedin_two_way")]
    rel = {"investor_to_person": len(to_person), "person_to_investor": len(to_inv),
           "person_comments_on_investor": [], "person_reactions_to_investor": 0, "exchanges": []}
    for kind, item in deeper:
        if kind == "comments":
            rel["person_comments_on_investor"].append({"text": item.get("commentary") or item.get("text"),
                                                       "when": _when(item), "url": item.get("url")})
        elif kind == "reactions":
            rel["person_reactions_to_investor"] += 1
        elif kind == "thread":
            rel["exchanges"].append(item)
    rel["person_to_investor"] += len(rel["person_comments_on_investor"]) + rel["person_reactions_to_investor"]
    return rel


def run(ctx):
    a = ctx.intake
    out = os.path.join(ctx.run_dir, "sd_ranked.jsonl")
    tools = tools_for(DEEPER, a)
    replies = [t for t in tools_for(REPLIES, a)]
    pool = ThreadPoolExecutor(max_workers=ctx.workers)
    lock = threading.Lock()
    pending = {}   # investor -> futures still running
    held = {}      # investor -> investor_ranked item waiting for its people

    def deeper(inv_id, p):
        inv = ctx.investor(inv_id)
        calls = []
        for spec in tools:
            inp = fill_input(spec, dict(inv, person=p["name"], person_linkedin=p["linkedin"]))
            if inp is not None:
                calls.append(("activity", spec, inp))
        seen = set()
        for e in p["evidence"]:
            cu = comment_reply_url((e.get("record") or {}).get("comment_url"))
            if cu and cu not in seen:
                seen.add(cu)
                for spec in replies:
                    inp = fill_input(spec, dict(inv, comment_url=cu))
                    if inp is not None:
                        calls.append(("thread", spec, inp))
        # every call for this person at once
        futs = [(kind, spec, inp, pool.submit(ctx.caller.call, inv_id, spec["tool"], inp, spec["price"]))
                for kind, spec, inp in calls]
        found = []
        for kind, spec, inp, f in futs:
            reply = f.result()
            if not reply:
                continue
            outp = reply.get("output")
            if kind == "thread":
                cs = list(comments_of(outp))
                if any(norm_name(c["name"]) == norm_name(inv.get("name", "")) for c in cs):
                    found.append(("thread", {"url": inp, "said": [{"who": c["name"], "text": c["text"]} for c in cs]}))
                continue
            what = "reactions" if "reaction" in spec["tool"] else "comments"
            for it in _items(outp):
                if about_investor(it, inv):
                    found.append((what, it))
        rel = summarise(p, inv, found)
        from ..rawstore import call_key
        ev = {"category": "social_deeper", "tool": "step 4d", "raw_key": None,
              "record": {"relationship": rel, "calls": [call_key(s["tool"], i) for _, s, i, _ in futs]}}
        return dict(p, evidence=p["evidence"] + [ev], relationship=rel)

    def release(inv_id):
        with lock:
            if pending.get(inv_id) or inv_id not in held:
                return
            item = held.pop(inv_id)
            pending.pop(inv_id, None)
        append_jsonl(out, item)

    def done_one(inv_id, fut):
        try:
            p = fut.result()
        except Exception as e:  # nothing is lost: the person passes on without the deeper record
            p = dict(fut.person, flags=list(fut.person.get("flags", [])) + [f"social deeper failed: {e!r}"])
        append_jsonl(out, dict(p, type="ranked_person"))
        with lock:
            pending[inv_id].discard(fut)
        release(inv_id)

    for item in ctx.upstream("s4_ranked.jsonl"):
        ctx.check_code()
        inv_id = item["investor"]
        if item["type"] == "ranked_person":
            if needs_deeper(item) and tools and not ctx.ledger.bell_rang():
                fut = pool.submit(deeper, inv_id, item)
                fut.person = item
                with lock:
                    pending.setdefault(inv_id, set()).add(fut)
                fut.add_done_callback(lambda f, i=inv_id: done_one(i, f))
            else:
                append_jsonl(out, item)
            continue
        if item["type"] == "investor_ranked":
            with lock:
                held[inv_id] = item
            release(inv_id)
            continue
        append_jsonl(out, item)
    pool.shutdown(wait=True)
    for inv_id in list(held):
        release(inv_id)
