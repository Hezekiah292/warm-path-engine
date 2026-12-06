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
                d = {"key": c["key"], "decision": "keep", "reason": "personal link"}
                if any("context unknown" in f for f in c.get("flags", [])):
                    d["position"] = 1
                out.append(d)
        return "```json\n" + json.dumps({"decisions": out, "merge": merge}) + "\n```"


class RecordingOpus(FakeOpus):
    """Writes which process called the agent, so a test can prove only step 5 did."""

    def __init__(self, log_path):
        self.log_path = log_path

    def __call__(self, prompt):
        import os
        with open(self.log_path, "a") as f:
            f.write(json.dumps({"pid": os.getpid()}) + "\n")
        return super().__call__(prompt)


class SlowOpus(FakeOpus):
    """Takes `delay` seconds per investor and logs its process id, so tests can see concurrency."""

    def __init__(self, delay, log_path):
        self.delay, self.log_path = delay, log_path

    def __call__(self, prompt):
        import os
        import time
        with open(self.log_path, "a") as f:
            f.write(json.dumps({"pid": os.getpid(), "t": time.time()}) + "\n")
        time.sleep(self.delay)
        return super().__call__(prompt)
