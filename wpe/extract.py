"""Pull people out of a raw reply, whatever its shape. Nothing is invented:
a field we cannot read stays unknown and is flagged (rule 19)."""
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
