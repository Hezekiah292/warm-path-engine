"""Pull people out of a raw reply, whatever its shape. Nothing is invented:
a field we cannot read stays unknown and is flagged (rule 19)."""
import re

NAME_KEYS = ("name", "full_name", "fullName", "author", "authorName", "displayName")
URL_KEYS = ("linkedin", "linkedinUrl", "linkedin_url", "profileUrl", "profile_url", "url")
LI_PROFILE = re.compile(r"https?://([a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?", re.I)


def linkedin_profile(value):
    """Only a real profile link counts; a search link never does."""
    if not isinstance(value, str):
        return None
    m = LI_PROFILE.search(value)
    if not m or "/search/" in value:
        return None
    return m.group(0).rstrip("/").lower()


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
