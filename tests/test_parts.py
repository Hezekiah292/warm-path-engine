"""Part B (from the saved raw file) on its own, and Part A + Part B together. Offline: fake Monid, $0."""
import importlib.util
import json
import os

import pytest
from openpyxl import load_workbook

from wpe.io import read_jsonl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B_SOURCES = {"web", "profile_about", "profile_featured", "profile_experience", "fundable_deal"}


def _script():
    spec = importlib.util.spec_from_file_location("po", os.path.join(ROOT, "scripts", "parts_offline.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    m = _script()
    return {mode: m.main(str(tmp_path_factory.mktemp(mode)), mode) for mode in ("B", "AB")}


def _final(rep):
    return [r for r in read_jsonl(os.path.join(rep["run_dir"], "s5_final.jsonl")) if r.get("type") == "row"]


@pytest.mark.parametrize("mode", ["B", "AB"])
def test_parts_run_offline_all_investors_no_errors(runs, mode):
    rep = runs[mode]
    assert rep["status"] == "done" and rep["errors"] == [] and rep["errors_final"] == []
    for label, p in rep["parts"].items():
        assert p["investors"] == 165 and p["investors_finished"] == 165, label
        assert p["errors"] == [] and p["seals_broken"] == [], label


@pytest.mark.parametrize("mode", ["B", "AB"])
def test_partb_finds_candidates_only_in_the_raw_file(runs, mode):
    d = os.path.join(runs[mode]["run_dir"], "B")
    cands = [c for c in read_jsonl(os.path.join(d, "s2_candidates.jsonl")) if c["type"] == "candidate"]
    found = {(c["investor"], c["name"]) for c in cands if c["category"] in B_SOURCES}
    assert found
    for c in cands:
        assert c["category"] in B_SOURCES | {"deeper"}
        if c["category"] == "deeper":  # deeper only on a relationship already found
            assert (c["investor"], c["name"]) in found
    tools = {(p["step"], p["tool"]) for p in read_jsonl(os.path.join(d, "posted.jsonl"))}
    assert tools <= {("b2", "fetch.deeper"), ("b3", "li.resolve")}  # no call to find candidates


def test_parts_are_independent(runs):
    alone = sorted(json.dumps(r, sort_keys=True) for r in _final(runs["B"]) if r["part"] == "B")
    together = sorted(json.dumps(r, sort_keys=True) for r in _final(runs["AB"]) if r["part"] == "B")
    a, t = set(alone), set(together)
    assert alone == together, (sorted(a - t), sorted(t - a))  # Part B's own result does not depend on Part A
    rd = runs["AB"]["run_dir"]
    pids = {open(os.path.join(d, f"{s}.pid")).read() for d, steps in ((rd, "s2 s3 s4 s5"), (rd + "/B", "b2 b3 b4"))
            for s in steps.split()}
    assert len(pids) == 7  # every step of each part is its own process


def test_delivery_three_files_one_sheet_each_plus_raw_and_merge(runs):
    rep = runs["AB"]
    assert set(rep["delivery"]) == {"A", "B", "merged"}
    for label, f in rep["delivery"].items():
        wb = load_workbook(os.path.join(f["dir"], "warm_paths.xlsx"))
        # the warm paths sheet, plus "Extras (over N)" when kept people go beyond the limit
        assert wb.sheetnames[0] == "Warm paths" and all(n.startswith("Extras (over ") for n in wb.sheetnames[1:]), label
        assert len(wb.sheetnames) == (2 if f["extras"] else 1), label
        raws = os.listdir(os.path.join(f["dir"], "raw"))
        assert raws and all(n.endswith(".json") for n in raws), label
    merged = [r for r in _final(rep) if r["part"] == "merged" and r["sheet"] == "warm_paths"]
    seen = set()
    for r in merged:  # same people merged: one row per person per investor
        k = (r["investor_name"], r["linkedin"])
        assert k not in seen
        seen.add(k)
    a_raw = set(os.listdir(os.path.join(rep["delivery"]["A"]["dir"], "raw")))
    b_raw = set(os.listdir(os.path.join(rep["delivery"]["B"]["dir"], "raw")))
    assert set(os.listdir(os.path.join(rep["delivery"]["merged"]["dir"], "raw"))) == a_raw | b_raw


def test_parts_no_real_calls(runs):
    for rep in runs.values():
        assert rep["real_calls"] == 0
    assert not os.environ.get("MONID_API_KEY") and not os.environ.get("ANTHROPIC_API_KEY")
