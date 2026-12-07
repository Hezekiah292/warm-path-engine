"""Part B, step 2: candidates come only from the saved raw file (no calls to find them):
web pages (search results, fetched pages), the investor's profile experience, about and
featured, and Fundable deals. Its only calls go deeper on a relationship already found
(the "deeper" tool, e.g. reading the page the relationship was found on).
Code only.
"""
import gzip
import hashlib
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from ..extract import linkedin_profile, norm_company, norm_name, positions
from ..io import append_jsonl, read_jsonl
from .step1_intake import tools_for

STEP = "b2"
MAX_CANDIDATES = 500

NAME = r"([A-Z][a-z]+(?:[ \-][A-Z][a-z'\-]+){1,2})"
CUES = [re.compile(p) for p in (
    r"co-?founded (?:[\w&.\- ]{0,40}? )?with " + NAME,
    NAME + r" and I\b",
    r"with my (?:co-?founder|partner|friend|colleague|mentor|business partner) " + NAME,
    r"(?:together|alongside) with " + NAME,
    r"\balongside " + NAME,
    r"co-?founders?,? " + NAME,
    NAME + r",? (?:my|our) (?:co-?founder|partner|friend|mentor)",
    r"(?:hosted|interviewed|joined) by " + NAME,
    r"(?:co-?authored|co-?wrote|co-?invented) (?:[\w ]{0,30}? )?with " + NAME,
)]
NOT_NAMES = {"the", "our", "my", "and", "we", "i"}


def cue_names(text):
    out = []
    for rx in CUES:
        for m in rx.finditer(text or ""):
            n = m.group(1).strip()
            if n.split()[0].lower() not in NOT_NAMES:
                out.append((n, text[max(0, m.start() - 160): m.end() + 160]))
    return out


def load_rows(path):
    raw = gzip.open(path).read() if path.endswith(".gz") else open(path, "rb").read()
    return [json.loads(l) for l in raw.split(b"\n") if l.strip()]


def _li_title_name(title):
    n = re.split(r" [-|–] | \| ", title or "")[0].strip()
    return n if 1 < len(n.split()) <= 4 and not any(ch.isdigit() for ch in n) else None


class Index:
    """Which saved replies are about which investor. Matching is by the reply's own content."""

    def __init__(self, rows):
        self.profiles, self.searches, self.pages, self.deals = {}, [], [], []
        for r in rows:
            ep, out = r.get("endpoint"), r.get("output")
            if not isinstance(out, dict):
                continue
            if ep == "/linkedin/person_profile":
                res = out.get("results") or {}
                li = linkedin_profile(res.get("url") or "") or linkedin_profile("linkedin.com/in/" + str(res.get("username", "")))
                if li:
                    self.profiles.setdefault(li, r)
            elif ep in ("/search", "/free/search") and out.get("query"):
                self.searches.append(r)
            elif ep == "/free/fetch":
                self.pages.append(r)
            elif r.get("provider") == "fundable":
                self.deals.append(r)


def raw_key(r):
    return "src-" + hashlib.sha256(json.dumps(r, sort_keys=True).encode()).hexdigest()


def find(inv, idx):
    """Yield (name, linkedin, category, record, source_row) for one investor. Code only."""
    me = norm_name(inv.get("name", ""))
    firm = (inv.get("firm") or "").strip()
    fn = norm_company(firm)
    my_li = linkedin_profile(inv.get("linkedin") or "")
    prof = idx.profiles.get(my_li)
    if prof:
        res = prof["output"]["results"]
        for n, ctxt in cue_names(res.get("about")):
            yield n, None, "profile_about", {"text": ctxt}, prof
        for f in res.get("featured") or []:
            t = " ".join(str(f.get(k) or "") for k in ("title", "description"))
            for n, ctxt in cue_names(t):
                yield n, None, "profile_featured", {"text": ctxt, "url": f.get("url")}, prof
        for e in res.get("experience") or []:
            for n, ctxt in cue_names(str(e.get("description") or "")):
                yield n, None, "profile_experience", {"text": ctxt, "company": e.get("company")}, prof
    for r in idx.searches:
        q = r["output"]["query"].lower()
        if not (me and me in norm_name(q)) and not (fn and fn in norm_company(q.replace(" ", ""))):
            continue
        for res in r["output"].get("results") or []:
            li = linkedin_profile(res.get("url") or "")
            text = f"{res.get('title', '')} {res.get('snippet', '')}"
            if li and li != my_li:
                n = _li_title_name(res.get("title"))
                if n and norm_name(n) != me:
                    yield n, li, "web", {"title": res.get("title"), "snippet": res.get("snippet"),
                                         "url": res.get("url"), "query": r["output"]["query"]}, r
            elif me and me in norm_name(text):
                for n, ctxt in cue_names(text):
                    yield n, None, "web", {"text": ctxt, "url": res.get("url"), "query": r["output"]["query"]}, r
    for r in idx.pages:
        for page in r["output"].get("results") or []:
            text = page.get("text") or ""
            if not me or inv.get("name", "") not in text:
                continue
            for n, ctxt in cue_names(text):
                yield n, None, "web", {"text": ctxt, "url": page.get("final_url") or page.get("url")}, r
    for r in idx.deals:
        data = r["output"].get("data") or {}
        firms = (data.get("investors") or []) + (data.get("angel_investors") or [])
        if not fn or not any(norm_company(f.get("name")) == fn for f in firms):
            continue
        for f in firms:
            if norm_company(f.get("name")) == fn:
                continue
            for p in f.get("personnel") or []:
                n = p.get("name") if isinstance(p, dict) else p
                if isinstance(n, str) and n.strip():
                    yield n.strip(), linkedin_profile((p.get("linkedin") if isinstance(p, dict) else "") or ""), \
                        "fundable_deal", {"co_investor": f.get("name"), "financing_type": f.get("financing_type"),
                                          "person": p}, r


def run(ctx):
    a = ctx.intake
    out = os.path.join(ctx.run_dir, "s2_candidates.jsonl")
    idx = Index(load_rows(a["partb"]["raw_calls"]))
    deeper = tools_for("deeper", a)
    pool = ThreadPoolExecutor(max_workers=ctx.workers)
    finished = {r["investor"] for r in read_jsonl(out) if r.get("type") == "investor_done"}
    for inv in ctx.upstream("s1_investors.jsonl"):
        ctx.check_code()
        if inv["id"] in finished:
            ctx.ledger.register_investor(inv["id"], a["cost_cap"])
            continue
        ctx.ledger.open_investor(inv["id"], a["cost_cap"])
        prof = idx.profiles.get(linkedin_profile(inv.get("linkedin") or ""))
        if prof:
            pos = positions(prof["output"])
            if pos:
                append_jsonl(out, {"type": "investor_positions", "investor": inv["id"], "positions": pos})
        names, futs, lock = set(), [], threading.Lock()
        for name, li, cat, rec, src in find(inv, idx):
            n = norm_name(name)
            if n not in names and len(names) >= MAX_CANDIDATES:
                continue
            names.add(n)
            key = raw_key(src)
            if ctx.caller.raw.get(key) is None:
                ctx.caller.raw.put(key, json.dumps(src).encode(), {"tool": "saved-raw", "investor": inv["id"]})
            cand = {"type": "candidate", "investor": inv["id"], "name": name, "linkedin": li, "category": cat,
                    "tool": "saved-raw", "raw_key": key, "record": rec}
            append_jsonl(out, cand)
            url = rec.get("url")
            if url and deeper and not ctx.ledger.bell_rang():
                futs.append(pool.submit(_deeper, ctx, inv, cand, deeper, url, out, lock))
        for f in futs:
            f.result()
        if ctx.ledger.bell_rang():
            append_jsonl(os.path.join(ctx.run_dir, "unfinished_at_bell.jsonl"), {"investor": inv["id"]})
            continue
        append_jsonl(out, {"type": "investor_done", "investor": inv["id"], "reason": "raw file read",
                           "names": len(names)})
    pool.shutdown()


def _deeper(ctx, inv, cand, deeper, url, out, lock):
    """Go deeper on a relationship already found: read where it was found; keep what it adds."""
    from ..rawstore import call_key
    from .step2_source import fill_input
    for spec in deeper:
        inp = fill_input(spec, dict(inv, url=url, person=cand["name"]))
        if inp is None:
            continue
        reply = ctx.caller.call(inv["id"], spec["tool"], inp, spec["price"])
        if not reply:
            continue
        text = json.dumps(reply.get("output"))
        if cand["name"] in text and inv.get("name", "") in text:
            i = text.find(cand["name"])
            with lock:
                append_jsonl(out, dict(cand, category="deeper", tool=spec["tool"], raw_key=call_key(spec["tool"], inp),
                                       record={"text": text[max(0, i - 200): i + 200], "url": url,
                                               "from": cand["category"]}))
        return
