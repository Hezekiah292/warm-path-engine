#!/usr/bin/env python3
"""Rule 16: secret-key check before each commit. Exit 1 if a key-like string is found.
Usage: secret_check.py [files...]   (no args: staged files)"""
import re
import subprocess
import sys

PATTERNS = [
    re.compile(rb"sk-ant-[A-Za-z0-9_\-]{20,}"),
    re.compile(rb"sk-[A-Za-z0-9]{32,}"),
    re.compile(rb"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]"),
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(rb"AKIA[0-9A-Z]{16}"),
    re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}"),
]


def main(files):
    if not files:
        out = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
                             capture_output=True, text=True).stdout
        files = [f for f in out.split("\n") if f]
    bad = []
    for f in files:
        try:
            data = open(f, "rb").read()
        except OSError:
            continue
        for p in PATTERNS:
            if p.search(data):
                bad.append(f)
                break
    for f in bad:
        print(f"secret check FALSE: possible secret in {f}")
    if not bad:
        print("secret check TRUE")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
