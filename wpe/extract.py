"""Pull people out of a raw reply, whatever its shape. Nothing is invented:
a field we cannot read stays unknown and is flagged (rule 19)."""
import json
import re

NAME_KEYS = ("name", "full_name", "fullName", "display_name", "author", "authorName", "displayName")
URL_KEYS = ("linkedin", "linkedinUrl", "linkedin_url", "profileUrl", "profile_url", "url")
LI_PROFILE = re.compile(r"(https?://)?([a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?", re.I)


def linkedin_profile(value):
    """Only a real profile link counts; a search link never does."""
    if not isinstance(value, str):
        return None
    m = LI_PROFILE.search(value)
    if not m or "/search/" in value:
        return None
    path = m.group(0).lower().split("linkedin.com", 1)[1].rstrip("/")
    return "https://www.linkedin.com" + path


def _name(d):
    for k in NAME_KEYS:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, dict):
            n = _name(v)
            if n:
                return n
    first, last = d.get("firstName") or d.get("first_name"), d.get("lastName") or d.get("last_name")
    if isinstance(first, str) and isinstance(last, str) and (first.strip() or last.strip()):
        return " ".join(x.strip() for x in (first, last) if x.strip())  # Sales Navigator gives the parts
    return None


def _li(d):
    for k in URL_KEYS:
        li = linkedin_profile(d.get(k))
        if li:
            return li
    for v in d.values():
        if isinstance(v, dict):
            li = _li(v)
            if li:
                return li
    return None


def people(output):
    """Walk any JSON and yield (name, linkedin_or_None, the dict it came from)."""
    stack = [output]
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack.extend(reversed(x))
        elif isinstance(x, dict):
            n = _name(x)
            if n:
                yield n, _li(x), x
            for k, v in x.items():
                if isinstance(v, (list, dict)) and k not in NAME_KEYS:
                    stack.append(v)


CREDENTIALS = re.compile(r"\b(md|phd|mba|cfa|cpa|jd|msc|ms|ma|bsc|mph|dphil|frcp\w*|facc|jr|sr|ii|iii|iv|dr|prof)\b\.?", re.I)


def clean_name(n):
    """'Paul Kudlow, MD, PhD' -> 'Paul Kudlow': credentials and anything after a comma are not the name."""
    n = (n or "").split(",")[0]
    n = CREDENTIALS.sub("", n)
    return re.sub(r"\s+", " ", n).strip()


def norm_name(n):
    return re.sub(r"[^a-z ]", "", n.lower()).strip()


POSITION_KEYS = ("experience", "experiences", "positions", "position_history")
COMPANY_KEYS = ("company", "company_name", "companyName", "current_company", "organization", "employer")
C_LEVEL = re.compile(r"\bc[a-z]?o\b|chief|founder|president|chair|managing partner|managing director|owner", re.I)


def norm_company(c):
    c = re.sub(r"\.(com|io|ai|co|vc)$", "", (c or "").strip().lower())
    c = re.sub(r"\b(inc|llc|ltd|gmbh|bv|sa|ag|plc|corp|corporation|limited)\b\.?", "", c)
    return re.sub(r"[^a-z0-9]", "", c)


def positions(output):
    """The investor's own positions, from a profile reply: [{"company", "title", "c_level"}]."""
    found = []
    stack = [output]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            for k in POSITION_KEYS:
                if isinstance(x.get(k), list):
                    for p in x[k]:
                        if isinstance(p, dict):
                            comp = next((p[c] for c in COMPANY_KEYS if isinstance(p.get(c), str) and p[c].strip()), None)
                            if comp:
                                t = str(p.get("title") or "")
                                found.append({"company": comp.strip(), "title": t,
                                              "c_level": bool(C_LEVEL.search(t))})
                    return found
            stack.extend(v for v in x.values() if isinstance(v, (dict, list)))
        elif isinstance(x, list):
            stack.extend(x)
    return found


def person_companies(record):
    """Companies a candidate record names for the person. Unknown -> empty (flagged later)."""
    out = set()
    stack = [record]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            for k in COMPANY_KEYS:
                v = x.get(k)
                if isinstance(v, str) and v.strip():
                    out.add(v.strip())
                elif isinstance(v, dict) and isinstance(v.get("name"), str):
                    out.add(v["name"].strip())
            h = x.get("headline")
            if isinstance(h, str):
                m = re.search(r"\bat\s+(.+?)(?:\s*[|,(]|$)", h)
                if m:
                    out.add(m.group(1).strip())
    return out


ID_KEYS = ("linkedinUrl", "linkedin_url", "profileUrl", "profile_url", "url", "linkedin")
SLUG_KEYS = ("publicIdentifier", "public_identifier", "username", "vanityName")


def _profile_items(output):
    if isinstance(output, list):
        for x in output:
            yield from _profile_items(x)
    elif isinstance(output, dict):
        if any(k in output for k in ID_KEYS + SLUG_KEYS):
            yield output
        for k in ("results", "items", "data", "profile", "person"):
            if isinstance(output.get(k), (dict, list)):
                yield from _profile_items(output[k])


def item_link(d):
    for k in ID_KEYS:
        li = linkedin_profile(d.get(k))
        if li:
            return li
    for k in SLUG_KEYS:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return linkedin_profile("linkedin.com/in/" + v.strip())
    return None


def own_profile(output, my_link):
    """Identity by the person's own link: keep only profile items whose link is theirs.
    Returns (kept_output_or_None, links_seen). A company link is never an identity."""
    my = linkedin_profile(my_link or "")
    items = list(_profile_items(output))
    seen = sorted({l for l in (item_link(i) for i in items) if l})
    if not my:
        return None, seen
    keep = [i for i in items if item_link(i) == my]
    if not keep:
        return None, seen
    return (keep[0] if len(keep) == 1 else keep), seen


_CMT = re.compile(r"activity:(\d+)\?commentUrn=urn%3Ali%3Acomment%3A(?:%28|\()activity%3A\1%2C(\d+)(?:%29|\))")


def comment_reply_url(url):
    """The replies tool needs dashCommentUrn; some post_comments sources leave it out.
    It is built only from the two ids already in the link, else None."""
    if not isinstance(url, str) or "dashCommentUrn=" in url:
        return url if isinstance(url, str) else None
    m = _CMT.search(url)
    if not m:
        return None
    act, cmt = m.groups()
    return url + f"&dashCommentUrn=urn%3Ali%3Afsd_comment%3A%28{cmt}%2Curn%3Ali%3Aactivity%3A{act}%29"


ENDORSED_BY = re.compile(r"Endorsed by (.+?)(?: who | and \d+ other| \(|$)")
REC_KEYS = {"receivedRecommendations": "recommendation_received", "recommendationsReceived": "recommendation_received",
            "received_recommendations": "recommendation_received", "recommendations": "recommendation_received",
            "givenRecommendations": "recommendation_given", "recommendationsGiven": "recommendation_given",
            "given_recommendations": "recommendation_given"}
REC_TEXT_KEYS = ("text", "recommendation", "description", "content", "body")


def _walk_dicts(x):
    stack = [x]
    while stack:
        v = stack.pop()
        if isinstance(v, list):
            stack.extend(reversed(v))
        elif isinstance(v, dict):
            yield v
            stack.extend(reversed([c for c in v.values() if isinstance(c, (list, dict))]))


def endorsements(output):
    """Recommendations only (received and given), with the exact text and the other person's
    name and link. Skill endorsements are not taken (user, 6 Dec).
    Yields (name, linkedin_or_None, record)."""
    for d in _walk_dicts(output):
        for key, kind in REC_KEYS.items():
            if key == "recommendations" and "recommendationsReceived" in d:
                kind = "recommendation_given"  # dev_fusion: 'recommendations' are the ones given
            recs = d.get(key)
            if not isinstance(recs, list):
                continue
            for r in recs:
                if not isinstance(r, dict):
                    continue
                who, n = None, None
                for k in ("author", "recommender", "givenBy", "from", "givenTo", "to", "recommendee"):
                    if isinstance(r.get(k), dict) and _name(r[k]):
                        who = r[k]
                        break
                    if isinstance(r.get(k), str) and r[k].strip():
                        n = r[k].strip()
                        break
                n = n or (_name(who) if who else _name(r))
                if not n:
                    continue
                li = (_li(who) if who else None) or _li(r) or linkedin_profile(
                    r.get("givenToLink") or r.get("givenByLink") or r.get("authorLink"))
                text = next((r[k] for k in REC_TEXT_KEYS if isinstance(r.get(k), str) and r[k].strip()), None)
                yield n, li, {"kind": kind, "text": text, "relationship": r.get("relationship") or r.get("caption")}


def comments_of(output):
    """Comment items with actor name/link, text, url and reply count."""
    for d in _walk_dicts(output):
        actor = d.get("actor") if isinstance(d.get("actor"), dict) else (
            d.get("author") if isinstance(d.get("author"), dict) else None)
        if actor is None or not _name(actor):
            continue
        text = d.get("commentary") or d.get("text") or d.get("comment")
        eng = d.get("engagement") if isinstance(d.get("engagement"), dict) else {}
        yield {"name": _name(actor), "linkedin": _li(actor), "text": text, "url": d.get("url"),
               "replies": eng.get("comments", d.get("replies_count", d.get("repliesCount")))}


def post_urls(output):
    """Post links from the investor's own posts reply, with their comment counts (None = unknown)."""
    out = []
    for d in _walk_dicts(output):
        u = d.get("url") or d.get("postUrl") or d.get("post_url")
        if isinstance(u, str) and ("/posts/" in u or "activity" in u or "/feed/update/" in u):
            eng = d.get("engagement") if isinstance(d.get("engagement"), dict) else {}
            out.append((u, eng.get("comments", d.get("comments_count", d.get("commentsCount")))))
    return out


def post_tags(output):
    """People the post's author tagged (LinkedIn PROFILE_MENTION annotations, Instagram coauthors /
    tagged users, X @mentions). Yields (name, linkedin_or_None, record)."""
    for d in _walk_dicts(output):
        if d.get("type") == "PROFILE_MENTION":
            n = " ".join(x for x in (d.get("profileFirstName"), d.get("profileLastName")) if x)
            if n:
                yield n, linkedin_profile(d.get("profileUrl") or d.get("hyperlink") or ""), {"tag": d}


COLLAB_KEYS = {"publications": "publication co-author", "projects": "project contributor",
               "honorsAndAwards": "honor / award shared", "honors": "honor / award shared",
               "awards": "honor / award shared"}
COLLAB_PEOPLE_KEYS = ("authors", "coAuthors", "co_authors", "contributors", "members", "teamMembers",
                      "otherAuthors", "other_authors", "collaborators", "recipients", "coRecipients",
                      "people", "associatedPeople")


def collaborators(output):
    """Publication co-authors, project contributors and the people named in an honor or award, from a full
    profile (user, 7 Dec): straight into warm paths. An award that names no person gives no one.
    Yields (name, linkedin_or_None, record) with the publication or project title and description."""
    for d in _walk_dicts(output):
        for key, kind in COLLAB_KEYS.items():
            items = d.get(key)
            if not isinstance(items, list):
                continue
            for it in items:
                if not isinstance(it, dict):
                    continue
                title = next((it[k] for k in ("title", "name") if isinstance(it.get(k), str)), None)
                text = next((it[k] for k in ("description", "summary", "publisher") if isinstance(it.get(k), str)), None)
                for pk in COLLAB_PEOPLE_KEYS:
                    ppl = it.get(pk)
                    if isinstance(ppl, dict):
                        ppl = [ppl]
                    if not isinstance(ppl, list):
                        continue
                    for x in ppl:
                        n = x.strip() if isinstance(x, str) else (_name(x) if isinstance(x, dict) else None)
                        if not n:
                            continue
                        li = _li(x) if isinstance(x, dict) else None
                        yield n, li, {"kind": kind, "title": title, "text": text, "date": it.get("date") or it.get("startDate")}
