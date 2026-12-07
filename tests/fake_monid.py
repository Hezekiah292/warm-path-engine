"""Fake Monid for offline tests: no network, $0. State lives on disk so every step
process sees the same fake. Scenario JSON:
{"state_dir": ..., "tools": {"<tool>": {
    "output": <default output>, "by_input": {"<json input>": <output>},
    "pages": {"<page>": <output>}, "cost": 0.01, "delay": 0.0,
    "empty_first": 0, "blocked_first": 0, "low_balance_first": 0, "status_404": false}}}
"""
import fcntl
import json
import os
import time
import uuid


class FakeTransport:
    def __init__(self, scenario):
        self.s = scenario
        self.dir = scenario["state_dir"]
        os.makedirs(os.path.join(self.dir, "runs"), exist_ok=True)

    @classmethod
    def from_file(cls, path):
        with open(path) as f:
            return cls(json.load(f))

    def _bump(self, name):
        p = os.path.join(self.dir, "counters.json")
        with open(p, "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            txt = f.read()
            c = json.loads(txt) if txt else {}
            c[name] = c.get(name, 0) + 1
            f.seek(0)
            f.truncate()
            f.write(json.dumps(c))
            return c[name]

    def _log(self, rec):
        with open(os.path.join(self.dir, "posts.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")

    def post(self, tool, inp):
        spec = self.s["tools"].get(tool)
        if spec is None or spec.get("status_404"):
            return 404, b'{"error":"not found"}'
        if spec.get("status_400"):  # the endpoint refuses the input (VALIDATION_FAILED)
            return 400, b'{"error":"VALIDATION_FAILED","message":"Invalid input: expected number, received string"}'
        if self._bump("low:" + tool) <= spec.get("low_balance_first", 0):
            return 402, b'{"error":"insufficient balance"}'
        rid = uuid.uuid4().hex
        n = self._bump("post:" + tool + json.dumps(inp, sort_keys=True))
        key = json.dumps(inp, sort_keys=True)
        if n <= spec.get("blocked_first", 0):
            status, out = "BLOCKED", None
        elif n <= spec.get("blocked_first", 0) + spec.get("empty_first", 0):
            status, out = "COMPLETED", []
        else:
            status = "COMPLETED"
            page = str((inp.get("queryParams") or {}).get("page", ""))
            out = spec.get("by_input", {}).get(key, spec.get("pages", {}).get(page, spec.get("output")))
            if spec.get("echo"):  # answers about whatever was asked (name -> a profile; page -> its text)
                qp = inp.get("queryParams") or {}
                if spec["echo"] == "profile":
                    q = qp.get("q", "")
                    out = [{"name": q, "url": "https://www.linkedin.com/in/" + "-".join(q.lower().split())}]
                else:
                    out = {"results": [{"text": " | ".join(str(v) for v in qp.values())}]}
        run = {"id": rid, "status": status, "output": out, "cost": spec.get("cost", 0.0),
               "ready_at": time.time() + spec.get("delay", 0.0)}
        with open(os.path.join(self.dir, "runs", rid + ".json"), "w") as f:
            json.dump(run, f)
        self._log({"id": rid, "tool": tool, "input": inp, "t": time.time()})
        return 200, json.dumps({"id": rid}).encode()

    def get(self, rid):
        p = os.path.join(self.dir, "runs", rid + ".json")
        if not os.path.exists(p):
            return 404, b'{"error":"no run"}'
        with open(p) as f:
            run = json.load(f)
        if time.time() < run["ready_at"]:
            return 200, json.dumps({"id": rid, "status": "RUNNING"}).encode()
        run.pop("ready_at")
        return 200, json.dumps(run).encode()


def posts(state_dir):
    p = os.path.join(state_dir, "posts.jsonl")
    if not os.path.exists(p):
        return []
    with open(p) as f:
        return [json.loads(l) for l in f.read().split("\n") if l]
