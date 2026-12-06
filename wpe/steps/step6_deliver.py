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
    for r in rows:
        ws.append([", ".join(map(str, v)) if isinstance(v, list) else v for v in (r.get(c) for c in COLUMNS)])
    wb.save(path)


def deliver(run_dir, ask):
    ans = ask("Include people they've invested in as warm paths? (yes/no)")
    if ans is None or ans.strip().lower() not in ("yes", "no", "y", "n"):
        raise ValueError("final question not answered")
    include_invested = ans.strip().lower() in ("yes", "y")
    rows = [r for r in read_jsonl(os.path.join(run_dir, "s5_final.jsonl")) if r.get("type") == "row"]
    clean = lambda r: {k: v for k, v in r.items() if k not in ("type", "sheet", "investor")}
    main = [clean(r) for r in rows if r["sheet"] == "warm_paths" and (include_invested or not r["invested"])]
    inv_only = [clean(r) for r in rows if r["sheet"] == "investment_only"]
    if include_invested:
        main += inv_only
        inv_only = []
    main = dedupe(main)
    out = os.path.join(run_dir, "delivery")
    os.makedirs(out, exist_ok=True)
    _sheet(os.path.join(out, "warm_paths.xlsx"), main, "Warm paths")
    if inv_only:
        _sheet(os.path.join(out, "investment_only.xlsx"), dedupe(inv_only), "Investment only")
    raw_out = os.path.join(out, "raw")
    if os.path.isdir(raw_out):
        shutil.rmtree(raw_out)
    shutil.copytree(os.path.join(run_dir, "raw"), raw_out)
    return {"warm_paths": len(main), "investment_only": len(inv_only), "dir": out,
            "include_invested": include_invested}
