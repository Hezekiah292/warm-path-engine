#!/usr/bin/env python3
"""Rule 25: report every rule as TRUE/FALSE, with the test that proves it."""
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RULES = {
    1: "No step ever waits: own OS process per step, items pass when written",
    2: "600 calls in flight platform-wide; first step first, then most waiting; reset",
    3: "Spend: per-investor cap, 80% per step, last step uses rest, leftover, total budget",
    4: "Empty reply: try 3 times, then leave it",
    5: "Exact same call answered free; same input never in flight twice",
    6: "Bell: unfinished calls dropped, logged once; ask resume or restart",
    7: "Resume: posted IDs polled, never re-posted; BLOCKED re-sent",
    8: "Restart safety: in-flight calls finish and are saved first",
    9: "Low balance pauses all calls and asks once",
    10: "Code frozen during a run; change only with Approve, loss shown first",
    11: "Code-edit lock on every item; agent-written approval refused",
    12: "Only the engine code calls Monid",
    13: "Price never decides the order of calls or the choice of tool",
    14: "Only intake tools are called; free tools only if approved",
    15: "Best tool per step from past raw replies",
    16: "Raw replies verbatim, append-only, sealed; secret check before commit",
    17: "One session per client; past runs in their own folders",
    18: "Identical rows become one; tied different rows kept",
    19: "Unknown data never disqualifies; flagged",
    20: "Output: one-sheet xlsx plus every raw file as JSON",
    21: "Beats: most qualified first, then more data",
    22: "Merge people who are the same person at the last step",
    23: "Never invent an answer; ask one short question",
    24: "User asked only at intake, for spend, and at the final question",
    25: "Every check reported as TRUE/FALSE",
}


def main():
    self_test = "--self-test" in sys.argv
    with tempfile.TemporaryDirectory() as td:
        xml = os.path.join(td, "r.xml")
        args = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}",
                os.path.join(ROOT, "tests")]
        if self_test:  # avoid recursion when rule 25's own test calls this script
            args += ["-k", "not rule_25"]
        subprocess.run(args, cwd=ROOT, capture_output=True)
        results = {}
        for tc in ET.parse(xml).getroot().iter("testcase"):
            ok = not any(c.tag in ("failure", "error", "skipped") for c in tc)
            results[tc.get("name")] = ok
    by_rule = {}
    for name, ok in results.items():
        for n in re.findall(r"(?<=_)(\d\d)(?=_)", name.split("rule", 1)[-1]) if "rule_" in name else []:
            by_rule.setdefault(int(n), []).append((name, ok))
    if self_test:
        by_rule.setdefault(25, []).append(("test_rule_25_report_true_false (this report)", True))
    all_ok = True
    for n, text in RULES.items():
        tests = by_rule.get(n, [])
        ok = bool(tests) and all(o for _, o in tests)
        all_ok &= ok
        print(f"Rule {n:2d}: {'TRUE ' if ok else 'FALSE'}  {text}")
        for t, o in tests:
            print(f"          {'TRUE ' if o else 'FALSE'} {t}")
    for name, ok in sorted(results.items()):
        if name.split("[")[0].startswith(("test_build", "test_full", "test_change", "test_no_agent", "test_meridius")):
            print(f"Build  : {'TRUE ' if ok else 'FALSE'}  {name}")
            all_ok &= ok
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
