"""Step 2: pull everything, in the user's fill order, per investor.

Recommendations received and given (exact text, name, link) are warm and skip screening.
Posts: no names are taken from post text. Their own last 50 posts only give the post links;
comments on those posts are pulled, then the replies under each comment that has replies.
A commenter is a two-way candidate only when the investor replied in that thread.

Stops per investor at 500 candidates, at the step cap (80% of the investor's cap),
or at the bell. A call type stops after 20 calls in a row with 0 new names and
0 warm-path candidates. Each candidate is written the moment it is found.
"""
import heapq
import itertools
import os
import threading
import time

from ..extract import (clean_name, collaborators, comment_reply_url, comments_of, endorsements, linkedin_profile, norm_name, own_profile,
                       people, positions, post_urls)
from ..io import append_jsonl
from .stepb2_raw import cue_names
from ..toolstats import order_tools
from .step1_intake import ACTIVITY_POSTS, POSITION_CATS, SOURCE_ORDER, tools_for

STEP = "s2"
MAX_CANDIDATES = 500
DRY_STOP = 20


class MissingField(Exception):
    pass


def fill(template, ctx):
    if isinstance(template, str):
        try:
            return template.format(**ctx)
        except KeyError as e:
            raise MissingField(str(e))
    if isinstance(template, dict):
        return {k: fill(v, ctx) for k, v in template.items()}
    if isinstance(template, list):
        return [fill(v, ctx) for v in template]
    return template


def fill_input(spec, ctx):
    try:
        return fill(spec["input"], ctx)
    except MissingField:
        return None


def fill_ctx(inv, **extra):
    """Investor fields a tool input may use, plus first/last name."""
    parts = clean_name(inv.get("name") or "").split()
    li = linkedin_profile(inv.get("linkedin") or "")
    if li:  # the investor's own link, always in one standard form (https://www.linkedin.com/in/...)
        inv = dict(inv, linkedin=li)
    return dict(inv, first=parts[0] if parts else "", last=parts[-1] if len(parts) > 1 else "", **extra)


def plan_calls(inv, a, stats=None, lead_companies=None):
    """Yield (order, calltype_id, tool, input, price) in the user's fill order.
    Reviews are planned only once the investor's positions are known (lead_companies)."""
    seq = itertools.count()
    for ci, cat in enumerate(SOURCE_ORDER):
        if (cat == "reviews") != (lead_companies is not None):
            continue
        for ti, spec in enumerate(order_tools(tools_for(cat, a), stats or {})):
            if is_chained(spec):
                continue  # pulled from the posts / comments found, never up front
            ctype = f"{cat}#{ti}"
            ctxs = [fill_ctx(inv)]
            if cat == "reviews":
                ctxs = [dict(inv, item=v, company=v) for v in lead_companies]
            if spec.get("queries"):
                ctxs = [dict(c, query=q.format(**{k: v for k, v in c.items() if isinstance(v, str)}))
                        for c in ctxs for q in spec["queries"]]
            # activity = their own last 50 posts only: one page, never more
            pages = range(1, 2 if cat == "linkedin_posts" else int(spec.get("max_pages", 1)) + 1)
            for c in ctxs:
                for p in pages:
                    try:
                        inp = fill(spec["input"], dict(c, page=p))
                    except MissingField as e:
                        yield (ci, next(seq)), ctype, None, {"missing": str(e)}, 0.0
                        break
                    yield (ci, next(seq)), ctype, spec["tool"], inp, spec["price"]


CHAIN_FIELDS = ("{post_url}", "{comment_url}", "{page_url}")


SOCIAL_HOSTS = ("x.com", "twitter.com", "instagram.com", "facebook.com", "tiktok.com", "youtube.com",
                "threads.net", "bsky.app", "linkedin.com/posts/", "linkedin.com/feed/")


def social_direction(url, inv):
    """A web hit on a social site: "web_social_by_investor" when it is the investor's own content
    (their handle / LinkedIn slug in the link), else "web_social_by_person". None if not social."""
    u = (url or "").lower()
    if not any(h in u for h in SOCIAL_HOSTS):
        return None
    mine = linkedin_profile(inv.get("linkedin") or "")
    handles = [h.lower() for h in (inv.get("instagram"), inv.get("x_handle")) if h]
    if mine:
        handles.append(mine.rsplit("/", 1)[-1])
    return "web_social_by_investor" if any(("/" + h) in u for h in handles) else "web_social_by_person"


def _mentions(text):
    """@handles named in a social snippet, as (handle, context)."""
    import re as _re
    return [(m.group(1), text[max(0, m.start() - 120): m.end() + 120])
            for m in _re.finditer(r"@([A-Za-z0-9_.]{3,30})", text or "")]


def social_category(cat, tool):
    """Social pulls get a direction: the investor tagged / mentioned them, or they tagged / featured
    the investor. Other categories are unchanged."""
    if cat == "socials":
        return "instagram_tagged_by_person" if "tagged" in (tool or "") else "instagram_tags_by_investor"
    if cat == "x":
        return "x_mentions_by_investor"
    if cat == "youtube":
        return "youtube_with_investor"
    return cat


def search_results(output):
    """(url, title, snippet) for every search hit, whatever the reply's shape."""
    from ..extract import _walk_dicts
    for d in _walk_dicts(output):
        u = d.get("url") or d.get("link") or d.get("href")
        if isinstance(u, str) and u.startswith("http"):
            yield u, str(d.get("title") or ""), str(d.get("snippet") or d.get("description") or d.get("body") or "")


def page_text(output):
    from ..extract import _walk_dicts
    out = [output] if isinstance(output, str) else []
    for d in _walk_dicts(output):
        for k in ("content", "markdown", "text", "html"):
            if isinstance(d.get(k), str):
                out.append(d[k])
    return "\n".join(out)


def is_chained(spec):
    import json
    t = json.dumps(spec.get("input"))
    return any(f in t for f in CHAIN_FIELDS)


def is_investor(name, li, inv):
    mine = linkedin_profile(inv.get("linkedin") or "")
    if li and mine:
        return linkedin_profile(li) == mine
    return bool(name) and norm_name(name) == norm_name(clean_name(inv.get("name", "")))


def last_posts(output, n=ACTIVITY_POSTS):
    """Their own last 50 posts only (replies list newest first)."""
    if isinstance(output, list):
        return output[:n]
    if isinstance(output, dict):
        for k in ("posts", "data", "results", "items", "elements"):
            v = output.get(k)
            if isinstance(v, list):
                return dict(output, **{k: v[:n]})
            if isinstance(v, dict):
                inner = last_posts(v, n)
                if inner is not v:
                    return dict(output, **{k: inner})
    return output


class RawFirst:
    """What the saved raw file already holds: the investor's profile (by their own link)
    and web searches (by the exact query text)."""

    def __init__(self, path):
        from .stepb2_raw import Index, load_rows
        idx = Index(load_rows(path))
        self.profiles = idx.profiles
        self.searches = {}
        for r in idx.searches:
            self.searches.setdefault(" ".join(r["output"]["query"].lower().split()), r)

    def answer(self, cat, inv, inp):
        if cat == "linkedin_profile":
            return self.profiles.get(linkedin_profile(inv.get("linkedin") or ""))
        if cat in ("web", "industry"):
            for part in (inp or {}).values():
                if isinstance(part, dict):
                    q = part.get("q") or part.get("query")
                    if isinstance(q, str):
                        return self.searches.get(" ".join(q.lower().split()))
        return None


class InvestorState:
    def __init__(self, inv):
        self.inv = inv
        self.names = set()
        self.definite = set()  # definite warm paths with a LinkedIn link (recommendation, co-author, contributor, award)
        self.dry = {}
        self.stopped_types = set()
        self.pending = 0
        self.done = False
        self.reason = None
        self.lock = threading.Lock()
        self.positions = None
        self.seq = itertools.count(10 ** 6)
        self.chain = {}  # call key -> what a chained call was made for (post, comment)


def run(ctx):
    """ctx: StepContext (see proc.py)."""
    a = ctx.intake
    out = os.path.join(ctx.run_dir, "s2_candidates.jsonl")
    heap, cv = [], threading.Condition()
    states = {}
    upstream_done = threading.Event()

    def finish(st, reason):
        with st.lock:
            if st.done:
                return
            st.done, st.reason = True, reason
        if st.positions is None and tools_for("reviews", a):
            append_jsonl(os.path.join(ctx.run_dir, "flags.jsonl"), {"investor": st.inv["id"],
                         "flag": "positions unknown: reviews not pulled, invested-by-position unknown"})
        append_jsonl(out, {"type": "investor_done", "investor": st.inv["id"], "reason": reason,
                           "names": len(st.names)})

    def maybe_finish(st):
        if st.pending == 0 and not st.done and not ctx.ledger.bell_rang():
            finish(st, "sourced")

    def take_positions(st, output):
        pos = positions(output)
        with st.lock:
            if not pos or st.positions is not None or st.done:
                return
            st.positions = pos
        append_jsonl(out, {"type": "investor_positions", "investor": st.inv["id"], "positions": pos})
        leads = sorted({p["company"] for p in pos if p["c_level"]})
        calls = list(plan_calls(st.inv, a, ctx.tool_stats, leads))
        with cv:
            for order, ct, tl, ip, pr in calls:
                if tl is None:
                    continue
                heapq.heappush(heap, ((st.inv["fit_rank"],) + order, next(st.seq), st.inv["id"], ct, tl, ip, pr))
                with st.lock:
                    st.pending += 1
            cv.notify_all()

    def queue(st, cat, extra, meta):
        from ..rawstore import call_key
        ci = SOURCE_ORDER.index(cat)
        with cv:
            for ti, spec in enumerate(tools_for(cat, a)):
                if not is_chained(spec):
                    continue
                inp = fill_input(spec, fill_ctx(st.inv, **extra))
                if inp is None:
                    continue
                with st.lock:
                    if st.done:
                        return
                    st.chain[call_key(spec["tool"], inp)] = meta
                    st.pending += 1
                heapq.heappush(heap, ((st.inv["fit_rank"], ci, next(st.seq)), next(st.seq), st.inv["id"],
                                      f"{cat}#c{ti}", spec["tool"], inp, spec["price"]))
            cv.notify_all()

    def emit(st, name, li, cat, tool, raw_key, rec, warm=False):
        n = norm_name(name)
        if not n or is_investor(name, li, st.inv):
            return 0
        with st.lock:
            if st.done or len(st.names) >= MAX_CANDIDATES and n not in st.names:
                return 0
            is_new = n not in st.names
            st.names.add(n)
        row = {"type": "candidate", "t": time.time(), "investor": st.inv["id"], "name": name, "linkedin": li,
               "category": cat, "tool": tool, "raw_key": raw_key, "record": rec}
        if warm:
            row["warm_no_screen"] = True
        append_jsonl(out, row)
        if warm and linkedin_profile(li):
            with st.lock:
                st.definite.add(n)
                full = len(st.definite) >= a["warm_paths_per_target"]
            if full:  # user, 7 Dec: enough definite warm paths with a LinkedIn link: no new calls for them
                finish(st, f"{a['warm_paths_per_target']} definite warm paths")
        return is_new

    def chained(st, ctype, tool, inp, reply, raw_key):
        """Posts -> comments -> replies. Returns new names, or None when this is no chained step."""
        cat = ctype.split("#")[0]
        output = reply.get("output") if reply else None
        if cat == "linkedin_posts":
            if reply is not None:
                from ..extract import post_tags
                for name, li, rec in post_tags(last_posts(output)):  # the investor tagged them in a post
                    emit(st, name, li, "linkedin_post_tags", tool, raw_key, rec)
                for url, n in post_urls(last_posts(output)):
                    if n != 0:  # unknown count is still pulled
                        queue(st, "linkedin_post_comments", {"post_url": url}, {"post_url": url})
            return 0
        if cat in ("web", "industry"):
            if reply is not None:
                from .stepb2_raw import _li_title_name
                me = norm_name(st.inv.get("name", ""))
                mine = linkedin_profile(st.inv.get("linkedin") or "")
                new = 0
                for url, title, snip in search_results(output):
                    soc = social_direction(url, st.inv)
                    if soc:  # a social interaction / tag found via the web: social, not "other"
                        text = f"{title} {snip}"
                        if me and me in norm_name(text):
                            for name, ctxt in cue_names(text) + _mentions(text):
                                new += emit(st, name, None, soc, tool, raw_key, {"url": url, "text": ctxt})
                        continue
                    li = linkedin_profile(url)
                    if li and li != mine:  # a LinkedIn profile among the results
                        n = _li_title_name(title)
                        if n:
                            new += emit(st, n, li, cat, tool, raw_key, {"url": url, "title": title, "snippet": snip})
                        continue
                    text = f"{title} {snip}"
                    if me and me in norm_name(text):
                        for name, ctxt in cue_names(text):
                            new += emit(st, name, None, cat, tool, raw_key, {"url": url, "text": ctxt})
                        queue(st, "industry_page", {"page_url": url}, {"page_url": url, "from": cat})
                return new
            return 0
        meta = st.chain.get(raw_key)
        if meta is None:
            return None
        if cat == "industry_page":
            text = page_text(output)
            new = 0
            if reply is not None and st.inv.get("name") and st.inv["name"] in text:
                for name, ctxt in cue_names(text):
                    new += emit(st, name, None, meta.get("from", "industry"), tool, raw_key,
                                {"url": meta["page_url"], "text": ctxt})
            return new
        if reply is None:
            return 0
        if cat == "linkedin_post_comments":
            new = 0
            for c in comments_of(output):
                if is_investor(c["name"], c["linkedin"], st.inv):
                    continue
                # person -> investor: they commented on the investor's post. One-way on its own; it is
                # two-way when the investor commented on / replied to them anywhere (step 3 matches by link)
                new += emit(st, c["name"], c["linkedin"], "linkedin_post_comments", tool, raw_key,
                            {"post_url": meta["post_url"], "comment": c["text"], "comment_url": c["url"]})
                if c["replies"] == 0:
                    continue
                cu = comment_reply_url(c["url"])
                if cu:
                    queue(st, "linkedin_replies", {"comment_url": cu, "post_url": meta["post_url"]},
                          dict(meta, comment=c))
            return new
        if cat == "linkedin_replies":
            c = meta["comment"]
            mine = [r for r in comments_of(output) if is_investor(r["name"], r["linkedin"], st.inv)]
            if not mine:
                return 0
            return emit(st, c["name"], c["linkedin"], "linkedin_two_way", tool, raw_key,
                        {"post_url": meta["post_url"], "comment": c["text"], "comment_url": c["url"],
                         "investor_reply": [r["text"] for r in mine]})
        return None

    def handle(st, ctype, tool, inp, reply, raw_key):
        new = 0
        cat = ctype.split("#")[0]
        ch = chained(st, ctype, tool, inp, reply, raw_key)
        if ch is not None:
            reply = None
            new = ch
        if reply is not None:
            output = reply.get("output")
            if cat in POSITION_CATS:
                # identity is the investor's own linkedin.com/in/ link, never a name or company link
                output, seen = own_profile(output, st.inv.get("linkedin"))
                if output is None:
                    append_jsonl(os.path.join(ctx.run_dir, "flags.jsonl"), {
                        "investor": st.inv["id"], "flag": "identity mismatch: reply dropped" if linkedin_profile(
                            st.inv.get("linkedin")) else "no personal linkedin.com/in/ link: profile reply not used",
                        "ours": st.inv.get("linkedin"), "reply_links": seen, "tool": tool})
                    reply = None
            if reply is not None and cat in POSITION_CATS:
                take_positions(st, output)
        warm_names = set()
        if reply is not None and cat in POSITION_CATS:
            # recommendations received / given: warm, no screening, with the exact text
            for name, li, rec in endorsements(output):
                warm_names.add(norm_name(name))
                new += emit(st, name, li, "linkedin_recommendations", tool, raw_key, rec, warm=True)
            # publication co-authors and project contributors: worked together (user, 7 Dec)
            for name, li, rec in collaborators(output):
                if norm_name(name) == norm_name(clean_name(st.inv.get("name", ""))):
                    continue
                warm_names.add(norm_name(name))
                new += emit(st, name, li, "linkedin_coauthors", tool, raw_key, rec, warm=True)  # straight to warm paths
        if reply is not None:
            for name, li, src in people(output):
                if norm_name(name) in warm_names:
                    continue
                n = norm_name(name)
                if not n or n == norm_name(st.inv.get("name", "")):
                    continue
                with st.lock:
                    if st.done or len(st.names) >= MAX_CANDIDATES and n not in st.names:
                        continue
                    is_new = n not in st.names
                    st.names.add(n)
                new += is_new
                if cat in POSITION_CATS and li and li == linkedin_profile(st.inv.get("linkedin")):
                    continue
                append_jsonl(out, {"type": "candidate", "t": time.time(), "investor": st.inv["id"], "name": name,
                                   "linkedin": li, "category": social_category(cat, tool), "tool": tool,
                                   "raw_key": raw_key, "record": src})
        if ch is not None and cat == "linkedin_posts":
            return  # these only lead to the replies; a dry run is counted on the replies
        with st.lock:
            st.dry[ctype] = 0 if new else st.dry.get(ctype, 0) + 1
            if st.dry[ctype] >= DRY_STOP:
                st.stopped_types.add(ctype)
            full = len(st.names) >= MAX_CANDIDATES
        if full:
            finish(st, "500 candidates")

    raw_path = a.get("raw_calls") or (a.get("partb") or {}).get("raw_calls")
    raw_idx = RawFirst(raw_path) if raw_path else None

    def from_raw(st, ctype, inp):
        """Raw data first: a call the saved raw file already answers is never made."""
        if raw_idx is None:
            return None
        row = raw_idx.answer(ctype.split("#")[0], st.inv, inp)
        if row is None:
            return None
        from .stepb2_raw import raw_key as src_key
        key = src_key(row)
        if ctx.caller.raw.get(key) is None:
            import json as _j
            ctx.caller.raw.put(key, _j.dumps(row).encode(), {"tool": "saved-raw", "investor": st.inv["id"]})
        return {"output": row.get("output")}, key

    def worker():
        from ..rawstore import call_key
        while True:
            with cv:
                while not heap and not (upstream_done.is_set() and all(s.done or s.pending == 0 for s in states.values())):
                    cv.wait(0.05)
                    if ctx.ledger.bell_rang():
                        break
                if not heap:
                    return
                prio, _, inv_id, ctype, tool, inp, price = heapq.heappop(heap)
            st = states[inv_id]
            try:
                if st.done or ctype in st.stopped_types or ctx.ledger.bell_rang():
                    if ctx.ledger.bell_rang() and not st.done:
                        ctx.caller._log_dropped(call_key(tool, inp), {"investor": inv_id, "tool": tool,
                                                                     "stage": "not_started"})
                    continue
                ctx.check_code()
                got = from_raw(st, ctype, inp)
                if got is not None:
                    handle(st, ctype, "saved-raw", inp, got[0], got[1])
                    continue
                reply = ctx.caller.call(inv_id, tool, inp, price)
                if reply is None and not ctx.ledger.bell_rang() and ctx.ledger.total_refuses(ctx.ledger.estimate(tool, inp)):
                    finish(st, "budget refused")  # not sourced: a resume sources this investor again
                elif reply is None and not ctx.ledger.bell_rang():
                    snap = ctx.ledger.snapshot()
                    spent = snap["spent"].get(inv_id, {}).get(STEP, 0.0)
                    # real spend only: estimates still held by other calls in flight are not spend
                    real = spent - min(ctx.ledger.reserved_in_flight(inv_id), spent)
                    if real + ctx.ledger.estimate(tool, inp) > 0.8 * snap["caps"][inv_id] + 1e-12:
                        finish(st, "step cap")
                handle(st, ctype, tool, inp, reply, call_key(tool, inp))
            finally:
                with st.lock:
                    st.pending -= 1
                maybe_finish(st)
                with cv:
                    cv.notify_all()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(ctx.workers)]
    for t in threads:
        t.start()

    from ..io import read_jsonl
    finished = {r["investor"] for r in read_jsonl(out) if r.get("type") == "investor_done"
                and r.get("reason") != "budget refused"}
    prior = {}
    for p in read_jsonl(os.path.join(ctx.run_dir, "prior_paths.jsonl")):
        prior.setdefault(p["investor"], []).append(p)
    for inv in ctx.upstream("s1_investors.jsonl"):
        ctx.check_code()
        if inv["id"] in finished:  # resume: already sourced A to Z
            ctx.ledger.register_investor(inv["id"], a["cost_cap"])
            continue
        st = states[inv["id"]] = InvestorState(inv)
        ctx.ledger.open_investor(inv["id"], a["cost_cap"])
        for p in prior.get(inv["id"], ()):  # found before this engine run: counted as found
            n_ = norm_name(p.get("name"))
            st.names.add(n_)
            if linkedin_profile(p.get("linkedin")):
                st.definite.add(n_)
        if len(st.definite) >= a["warm_paths_per_target"]:
            finish(st, f"{a['warm_paths_per_target']} definite warm paths (prior)")
            continue
        if raw_idx is not None:  # raw data first: the saved profile (positions, about, featured)
            got = from_raw(st, "linkedin_profile#raw", None)
            if got is not None:
                handle(st, "linkedin_profile#raw", "saved-raw", None, got[0], got[1])
        n = 0
        with cv:
            for order, ctype, tool, inp, price in plan_calls(inv, a, ctx.tool_stats):
                if tool is None:
                    append_jsonl(os.path.join(ctx.run_dir, "flags.jsonl"),
                                 {"investor": inv["id"], "calltype": ctype, "flag": f"unknown field {inp['missing']}"})
                    continue
                heapq.heappush(heap, ((inv["fit_rank"],) + order, id(inp), inv["id"], ctype, tool, inp, price))
                n += 1
            st.pending = n
            cv.notify_all()
        if n == 0:
            finish(st, "no allowed calls")
    upstream_done.set()
    with cv:
        cv.notify_all()
    for t in threads:
        t.join()
    for st in states.values():
        if not st.done:
            if ctx.ledger.bell_rang():  # unfinished: not passed on; resumable
                append_jsonl(os.path.join(ctx.run_dir, "unfinished_at_bell.jsonl"), {"investor": st.inv["id"]})
            else:
                finish(st, "sourced")
