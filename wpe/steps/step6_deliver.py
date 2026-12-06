"""Step 6: final question + delivery.
Rule 18: identical rows become one row; tied but different rows are all kept.
Rule 20: a one-sheet xlsx plus every raw file as JSON."""
import json
import os
import shutil

from openpyxl import Workbook

from ..io import read_jsonl

COLUMNS = ["investor_name", "firm", "rank", "person", "linkedin", "tier", "tier_name", "invested",
           "evidence_count", "sources", "flags", "merged_from", "raw_keys"]


def dedupe(rows):
    seen, out = set(), []
    for r in rows:
        sig = json.dumps(r, sort_keys=True)
        if sig not in seen:
            seen.add(sig)
            out.append(r)
    return out


def _sheet(path, rows, title):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    ws.append(COLUMNS)
    from .step1_intake import LABELS
    for r in rows:
        r = dict(r, sources=[LABELS.get(x, x) for x in r.get("sources") or []])  # labelled sections
        ws.append([", ".join(map(str, v)) if isinstance(v, list) else v for v in (r.get(c) for c in COLUMNS)])
    wb.save(path)


def _copy_raw(src_dirs, dst):
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    os.makedirs(dst)
    for d in src_dirs:
        r = os.path.join(d, "raw")
        if os.path.isdir(r):
            for f in os.listdir(r):
                shutil.copy(os.path.join(r, f), os.path.join(dst, f))


def deliver(run_dir, ask, parts=None):
    """Three deliveries: each part's own final file and the merged final file
    (both parts, same people merged). Each is one sheet plus its raw JSON."""
    parts = parts or [["A", run_dir]]
    ans = ask("Include people they've invested in as warm paths? (yes/no)")
    if ans is None or ans.strip().lower() not in ("yes", "no", "y", "n"):
        raise ValueError("final question not answered")
    include_invested = ans.strip().lower() in ("yes", "y")
    rows = [r for r in read_jsonl(os.path.join(run_dir, "s5_final.jsonl")) if r.get("type") == "row"]
    clean = lambda r: {k: v for k, v in r.items() if k not in ("type", "sheet", "investor", "part")}
    out = os.path.join(run_dir, "delivery")
    summary = {"include_invested": include_invested, "files": {}}
    views = [(label, [d]) for label, d in parts] + [("merged", [d for _, d in parts])]
    for label, dirs in views:
        mine = [r for r in rows if r.get("part", "A") == label]
        main = [clean(r) for r in mine if r["sheet"] == "warm_paths" and (include_invested or not r["invested"])]
        inv_only = [clean(r) for r in mine if r["sheet"] == "investment_only"]
        if include_invested:
            main += inv_only
            inv_only = []
        main = dedupe(main)
        d = os.path.join(out, label)
        os.makedirs(d, exist_ok=True)
        _sheet(os.path.join(d, "warm_paths.xlsx"), main, "Warm paths")
        if inv_only:
            _sheet(os.path.join(d, "investment_only.xlsx"), dedupe(inv_only), "Investment only")
        _copy_raw(dirs, os.path.join(d, "raw"))
        summary["files"][label] = {"dir": d, "warm_paths": len(main), "investment_only": len(inv_only)}
    m = summary["files"]["merged"]
    summary.update({"dir": m["dir"], "warm_paths": m["warm_paths"], "investment_only": m["investment_only"]})
    return summary
