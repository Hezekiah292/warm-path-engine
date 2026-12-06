#!/usr/bin/env python3
"""Nothing gets lost: run Part A + Part B N times, P at once, some forced to stop at the bell and
resume (crash/restart). Each run is checked against the raw file and against a clean baseline run.
Usage: stress_noloss.py OUT_DIR N P            (fails with exit 1 on any loss)
       stress_noloss.py --one OUT_DIR crash|clean"""
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def one(out, kind):
    import importlib.util
    spec = importlib.util.spec_from_file_location("po", os.path.join(ROOT, "scripts", "parts_offline.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    import contextlib, io
    with contextlib.redirect_stdout(io.StringIO()):
        if kind == "crash":
            rep = m.main(out, "AB", bell_in=2.0, resume_after=900)
        else:
            rep = m.main(out, "AB")
    json.dump(rep, open(os.path.join(out, "report.json"), "w"))


def final_rows(rd):
    from wpe.io import read_jsonl
    rows = [r for r in read_jsonl(os.path.join(rd, "s5_final.jsonl")) if r.get("type") == "row"]
    return sorted(json.dumps(r, sort_keys=True) for r in rows)


def expected_b(d):
    """Part B candidates straight from the raw file (code only, same rules as step b2)."""
    from wpe.extract import norm_name
    from wpe.io import read_jsonl
    from wpe.steps.stepb2_raw import Index, MAX_CANDIDATES, find, load_rows
    idx = Index(load_rows(os.path.join(ROOT, "testdata", "meridius", "all_calls.jsonl.gz")))
    exp = set()
    for inv in read_jsonl(os.path.join(d, "s1_investors.jsonl")):
        names = set()
        for name, li, cat, rec, src in find(inv, idx):
            n = norm_name(name)
            if n not in names and len(names) >= MAX_CANDIDATES:
                continue
            names.add(n)
            exp.add((inv["id"], name, cat))
    return exp


def check(rep, baseline_rows, exp_b):
    from wpe.io import read_jsonl
    from wpe.rawstore import RawStore
    rd, bad = rep["run_dir"], []
    if rep["status"] != "done":
        bad.append(f"status {rep['status']}")
    for label in ("A", "B"):
        d = rd if label == "A" else os.path.join(rd, "B")
        rs = RawStore(d)
        if rs.verify_all():
            bad.append(f"{label}: broken seals {rs.verify_all()[:3]}")
        replied = {r["run_id"] for r in read_jsonl(os.path.join(d, "replied.jsonl"))}
        for p in read_jsonl(os.path.join(d, "posted.jsonl")):  # every reply saved before use
            if p["run_id"] not in replied or rs.get("run-" + str(p["run_id"])) is None:
                bad.append(f"{label}: reply lost for run {p['run_id']}")
        cands = [c for c in read_jsonl(os.path.join(d, "s2_candidates.jsonl")) if c["type"] == "candidate"]
        for c in cands:
            if c.get("raw_key") and rs.get(c["raw_key"]) is None:
                bad.append(f"{label}: candidate {c['name']} has no saved raw reply")
        invs = {i["id"] for i in read_jsonl(os.path.join(d, "s1_investors.jsonl"))}
        done = {c["investor"] for c in read_jsonl(os.path.join(d, "s2_candidates.jsonl")) if c["type"] == "investor_done"}
        if invs - done:
            bad.append(f"{label}: {len(invs - done)} investors never finished step 2")
        if label == "B":
            got = {(c["investor"], c["name"], c["category"]) for c in cands if c["category"] != "deeper"}
            if exp_b - got:
                bad.append(f"B: {len(exp_b - got)} raw-file candidates missing, e.g. {sorted(exp_b - got)[:2]}")
    finals = [r for r in read_jsonl(os.path.join(rd, "s5_final.jsonl")) if r.get("type") == "investor_final"]
    keys = {r["investor"] for r in finals}
    if len(keys) != rep["n_final_expected"]:
        bad.append(f"final step handled {len(keys)} of {rep['n_final_expected']} investors")
    if baseline_rows is not None and final_rows(rd) != baseline_rows:
        a, b = set(final_rows(rd)), set(baseline_rows)
        bad.append(f"final rows differ from baseline: {len(b - a)} missing, {len(a - b)} extra")
    return bad


def main(out, n, p):
    from wpe.io import read_jsonl
    from wpe.steps.step5_filter import _inv_key
    os.makedirs(out, exist_ok=True)
    py = sys.executable

    def launch(i, kind):
        d = os.path.join(out, f"r{i:03d}-{kind}")
        return d, subprocess.Popen([py, __file__, "--one", d, kind], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    base_dir, proc = launch(0, "clean")
    proc.wait()
    base = json.load(open(os.path.join(base_dir, "report.json")))
    rd = base["run_dir"]
    invs = read_jsonl(os.path.join(rd, "s1_investors.jsonl")) + read_jsonl(os.path.join(rd, "B", "s1_investors.jsonl"))
    n_final = len({_inv_key(i) for i in invs})
    exp_b = expected_b(os.path.join(rd, "B"))
    base["n_final_expected"] = n_final
    results = {"r000-clean": check(base, None, exp_b)}
    baseline_rows = final_rows(rd)
    todo = [(i, "crash" if i % 3 == 0 else "clean") for i in range(1, n)]
    running = []
    while todo or running:
        while todo and len(running) < p:
            i, kind = todo.pop(0)
            running.append(launch(i, kind))
        time.sleep(0.5)
        for d, pr in list(running):
            if pr.poll() is None:
                continue
            running.remove((d, pr))
            name = os.path.basename(d)
            try:
                rep = json.load(open(os.path.join(d, "report.json")))
                rep["n_final_expected"] = n_final
                results[name] = check(rep, baseline_rows, exp_b) + (
                    ["crash run was never stopped by the bell"] if name.endswith("crash") and not rep.get("resumed") else [])
            except Exception as e:
                results[name] = [f"run failed: {e!r} {pr.stderr.read().decode()[-400:]}"]
    summary = {"runs": len(results), "crash_resume_runs": sum(k.endswith("crash") for k in results),
               "parallel": p, "failed": {k: v for k, v in results.items() if v},
               "baseline_rows": len(baseline_rows), "partb_raw_candidates_expected": len(exp_b)}
    json.dump(summary, open(os.path.join(out, "summary.json"), "w"), indent=2)
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    if sys.argv[1] == "--one":
        one(sys.argv[2], sys.argv[3])
    else:
        s = main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
        sys.exit(1 if s["failed"] else 0)
