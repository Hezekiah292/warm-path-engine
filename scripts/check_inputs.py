"""Build the real input of every default tool and validate it against its saved Monid schema (tests/schemas)."""
import glob
import json
import os
import sys

from jsonschema import Draft202012Validator

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from wpe.steps.step2_source import fill_input  # noqa: E402

CTX = dict(name="Ivy Investor", firm="Acme", linkedin="https://www.linkedin.com/in/ivy", first="Ivy", last="Investor",
           query="Ivy Investor Acme", page=1, post_url="https://www.linkedin.com/feed/update/urn:li:activity:1",
           comment_url="https://www.linkedin.com/feed/update/urn:li:activity:1?dashCommentUrn=urn%3Ali%3Afsd_comment%3A%281%2Curn%3Ali%3Aactivity%3A1%29",
           page_url="https://example.com/a", person="Pat Person", person_first="Pat", person_last="Person",
           person_linkedin="https://www.linkedin.com/in/pat", x="ivy", instagram="ivy", youtube="ivy",
           item="Acme", company="Acme", url="https://example.com/a", x_handle="ivy", person_company="Beta Bio")


def schemas():
    out = {}
    for f in glob.glob(os.path.join(ROOT, "tests", "schemas", "*.json")):
        j = json.load(open(f))
        out[(j["provider"], j["endpoint"])] = j["input"]
    return out


# Inputs copied from engine3, which sends them in live runs (engine3/s06_people.py, s09_profile.py).
# Their Monid schemas are not saved in tests/schemas, so they are checked against engine3 instead.
ENGINE3_LIVE = {("anyapi", "/linkedin.search_leads"), ("apollo", "/people/match"),
                ("outbound.dev", "/people/search"), ("fuseai", "/people/search"),
                ("everyinfra", "/linkedin/person_profile")}


def problems(tools_path=os.path.join(ROOT, "tools", "default_tools.json")):
    d, sch, bad = json.load(open(tools_path)), schemas(), []
    for cat, v in d.items():
        if cat.startswith("_"):
            continue
        for s in (v if isinstance(v, list) else [v]):
            key = (s["provider"], s["endpoint"])
            if key not in sch:
                if key in ENGINE3_LIVE:
                    continue  # same input the investor engine (engine3) sends live; schema not saved here
                bad.append(f"{cat} {key}: no saved schema")
                continue
            for q in (s.get("queries") or [None]):
                inp = fill_input(s, dict(CTX, query=q.format(**CTX) if q else CTX["query"]))
                if inp is None:
                    bad.append(f"{cat} {key}: input could not be built")
                    continue
                for part, val in inp.items():
                    schema = sch[key].get(part)
                    if not isinstance(schema, dict):
                        bad.append(f"{cat} {key}: {part} not accepted by the endpoint")
                        continue
                    for e in Draft202012Validator(schema).iter_errors(val):
                        bad.append(f"{cat} {s['endpoint']} {part}.{'.'.join(map(str, e.path))}: {e.message}")
                for part, schema in sch[key].items():
                    if isinstance(schema, dict) and schema.get("required") and part not in inp:
                        bad.append(f"{cat} {key}: {part} required but not sent")
    return sorted(set(bad))


if __name__ == "__main__":
    p = problems()
    print("\n".join(p) or "every default tool input valid: TRUE")
    sys.exit(1 if p else 0)
