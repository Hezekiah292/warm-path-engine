"""Rule 15: best tool per step, measured from past raw replies (names per call,
names per dollar). Rule 13: price never decides the order, so tools are ordered
by names per call; names per dollar is reported only."""
import glob
import json
import os

from .extract import people
from .io import read_jsonl


def measure(client_dir):
    stats = {}
    for man in glob.glob(os.path.join(client_dir, "runs", "*", "raw_manifest.jsonl")):
        run = os.path.dirname(man)
        cost = {}
        for s in read_jsonl(os.path.join(run, "spend.jsonl")):
            cost[s.get("run_id")] = s["cost"]
        for e in read_jsonl(man):
            if e["meta"].get("every_reply") or e["key"].startswith("src-"):
                continue  # one count per call: the reply copy and saved source rows are not calls
            tool = e["meta"].get("tool")
            with open(os.path.join(run, "raw", e["key"] + ".json"), "rb") as f:
                reply = json.loads(f.read())
            n = len({p[0] for p in people(reply.get("output"))})
            st = stats.setdefault(tool, {"calls": 0, "names": 0, "dollars": 0.0})
            st["calls"] += 1
            st["names"] += n
            from .monid import reply_cost, run_id_of
            st["dollars"] += reply_cost(reply, cost.get(run_id_of(reply), 0.0))
    for st in stats.values():
        st["names_per_call"] = st["names"] / st["calls"] if st["calls"] else 0.0
        st["names_per_dollar"] = st["names"] / st["dollars"] if st["dollars"] else None
    return stats


def order_tools(specs, stats):
    """Most names per call first; unmeasured tools keep the user's order after measured ones tie."""
    idx = {id(s): i for i, s in enumerate(specs)}
    return sorted(specs, key=lambda s: (-(stats.get(s["tool"], {}).get("names_per_call", 0.0)), idx[id(s)]))
