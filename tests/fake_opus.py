"""Fake Opus agent for offline tests. Picklable, deterministic, no network."""
import json
import re


class FakeOpus:
    def __call__(self, prompt):
        cands = json.loads(prompt.rsplit("Candidates (ranked): ", 1)[1])
        out, seen = [], {}
        merge = []
        for c in cands:
            n = re.sub(r"[^a-z]", "", c["name"].lower())
            if n in seen:
                merge.append([seen[n], c["key"]])
            seen.setdefault(n, c["key"])
            if "celebrity" in c["name"].lower():
                out.append({"key": c["key"], "decision": "drop", "reason": "register_celebrity"})
            elif c["invested"]:
                out.append({"key": c["key"], "decision": "investment_only", "reason": "only investment"})
            else:
                out.append({"key": c["key"], "decision": "keep", "reason": "personal link"})
        return "```json\n" + json.dumps({"decisions": out, "merge": merge}) + "\n```"
