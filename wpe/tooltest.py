"""Tool test through the engine only: every Monid request is made here, by engine code.
Inspect (free) -> plan -> runs through the engine Caller (cache, spend cap, raw saved)."""
import json
import os
import sys
import time

from . import monid
from .caller import Caller
from .io import append_jsonl
from .ledger import Ledger


def inspect_all(tools, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    client = monid.MonidClient(monid.HttpTransport("hyviva"))
    res = {}
    for tool in tools:
        try:
            code, raw = client.inspect(tool)
        except monid.CodeError as e:
            code, raw = 404, json.dumps({"error": str(e)}).encode()
        name = tool.replace(":", "_").replace("/", "_").replace(".", "_")
        with open(os.path.join(out_dir, f"inspect_{name}.json"), "wb") as f:
            f.write(raw)
        res[tool] = (code, raw.decode("utf-8", "replace"))
    return res


def run_calls(plan, run_dir, hard_stop, transport=None):
    """plan: [{"tool", "input", "investor", "price"}]. Spend can never pass hard_stop."""
    os.makedirs(run_dir, exist_ok=True)
    led = Ledger(["t"], ["t"], hard_stop, time.time() + 1800)
    client = monid.MonidClient(transport or monid.HttpTransport("hyviva"))
    c = Caller(run_dir, client, led, "t")
    out = []
    for i, call in enumerate(plan):
        inv = call["investor"]
        led.open_investor(inv, hard_stop)
        before = led.snapshot()["total_spent"]
        try:
            reply = c.call(inv, call["tool"], call["input"], call["price"])
            err = None
        except Exception as e:  # report every outcome; never stop silently
            reply, err = None, repr(e)
        after = led.snapshot()["total_spent"]
        row = {"i": i, "tool": call["tool"], "investor": inv, "input": call["input"],
               "spent": round(after - before, 6), "error": err,
               "status": (reply or {}).get("status"), "empty": reply is None}
        append_jsonl(os.path.join(run_dir, "tooltest_results.jsonl"), row)
        out.append((row, reply))
    return out, led.snapshot(), c.stats


if __name__ == "__main__":
    print(json.dumps({k: v[0] for k, v in inspect_all(sys.argv[2:], sys.argv[1]).items()}))


def recover(run_dir, hard_stop):
    """Rule 7: every posted run ID with no reply is asked for again, never posted again."""
    led = Ledger(["t"], ["t"], hard_stop, time.time() + 1800)
    c = Caller(run_dir, monid.MonidClient(monid.HttpTransport("hyviva")), led, "t")
    return [(p["run_id"], p["tool"], p["investor"], (r or {}).get("status"), monid.reply_cost(r, 0.0) if r else None)
            for p, r in c.resume_open()], c.stats


def discover_all(queries, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    client = monid.MonidClient(monid.HttpTransport("hyviva"))
    res = {}
    for i, q in enumerate(queries):
        code, raw = client.discover(q)
        with open(os.path.join(out_dir, f"discover_{i:02d}.json"), "wb") as f:
            f.write(raw)
        res[q] = (code, raw.decode("utf-8", "replace"))
    return res
