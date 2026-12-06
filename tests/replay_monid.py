"""Replay Monid: answers only from saved raw replies (gzipped JSON / JSONL). No network, $0.
A call that has no saved reply gets an empty COMPLETED reply at $0 and is logged as a miss."""
import gzip
import json
import os
import uuid

from wpe.extract import linkedin_profile


def canon(x):
    if isinstance(x, dict):
        return {k: canon(v) for k, v in sorted(x.items())}
    if isinstance(x, list):
        return [canon(v) for v in x]
    if isinstance(x, str):
        return linkedin_profile(x) or x.strip()
    return x


def key(tool, inp):
    return tool + " " + json.dumps(canon(inp), sort_keys=True)


def load(raw_dir):
    idx = {}
    for f in sorted(os.listdir(raw_dir)):
        raw = gzip.open(os.path.join(raw_dir, f)).read()
        try:
            recs = [json.loads(raw)]
        except ValueError:
            recs = [json.loads(l) for l in raw.split(b"\n") if l.strip()]
        for r in recs:
            if isinstance(r, dict) and r.get("provider") and r.get("endpoint") and "output" in r:
                idx.setdefault(key(f"{r['provider']}:{r['endpoint']}", r.get("input") or {}), (f, r))
    return idx


class ReplayTransport:
    def __init__(self, scenario):
        self.dir = scenario["state_dir"]
        os.makedirs(os.path.join(self.dir, "runs"), exist_ok=True)
        self.idx = load(scenario["raw_dir"])

    @classmethod
    def from_file(cls, path):
        with open(path) as f:
            return cls(json.load(f))

    def _log(self, rec):
        with open(os.path.join(self.dir, "posts.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")

    def post(self, tool, inp):
        hit = self.idx.get(key(tool, inp))
        rid = uuid.uuid4().hex
        if hit:
            f, r = hit
            run = dict(r, runId=rid, status="COMPLETED")
        else:
            f, run = None, {"runId": rid, "status": "COMPLETED", "output": None, "cost": {"value": 0.0}}
        with open(os.path.join(self.dir, "runs", rid + ".json"), "w") as fh:
            json.dump(run, fh)
        self._log({"id": rid, "tool": tool, "input": inp, "hit": f})
        return 200, json.dumps({"runId": rid}).encode()

    def get(self, rid):
        with open(os.path.join(self.dir, "runs", rid + ".json"), "rb") as f:
            return 200, f.read()
