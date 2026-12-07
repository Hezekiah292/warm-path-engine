"""Polling like the investor engine; Opus gets all evidence (batched); nobody kept is left out."""
import json
import os
import threading
import time

from openpyxl import load_workbook

from wpe import monid
from wpe.steps import step5_filter, step6_deliver


def test_poll_is_fixed_quarter_second():
    assert monid.POLL == 0.25
    import inspect
    assert inspect.signature(monid.MonidClient.wait).parameters["poll"].default == 0.25
    src = open(os.path.join(os.path.dirname(monid.__file__), "caller.py")).read()
    assert "poll=monid.POLL" in src and "poll=0.01" not in src


def test_poll_no_backoff(monkeypatch):
    class T:
        n = 0
        def get(self, rid):
            T.n += 1
            return 200, json.dumps({"status": "RUNNING" if T.n < 4 else "COMPLETED"}).encode()
    c = monid.MonidClient(T())
    monkeypatch.setattr(monid, "_check_caller", lambda: None)
    sleeps = []
    monkeypatch.setattr(monid.time, "sleep", lambda s: sleeps.append(s))
    c.wait("r1")
    monkeypatch.undo()
    assert sleeps == [0.25, 0.25, 0.25]


def test_http_pool_1200_and_600_in_flight():
    t = monid.HttpTransport("hyviva", api_key="x")
    ad = t.session.get_adapter("https://api.monid.ai")
    assert monid.POOL == 1200 and ad._pool_maxsize == 1200 and ad._pool_connections == 1200
    assert monid.IN_FLIGHT == 600 and t.gate._value == 600


def test_429_waits_that_endpoint_only():
    calls = []

    class T:
        hit = False
        def post(self, tool, inp):
            calls.append((tool, time.time()))
            if tool == "a:slow" and not T.hit:
                T.hit = True
                return 429, b"Retry after 0.5s"
            return 200, b'{"id": "1"}'
    c = monid.MonidClient(T())
    t0 = time.time()
    th = threading.Thread(target=c._send, args=(c.t.post, "a:slow", {}))
    th.start()
    time.sleep(0.05)
    c._send(c.t.post, "b:fast", {})          # another endpoint is not held
    fast = [t for tool, t in calls if tool == "b:fast"][0]
    assert fast - t0 < 0.3
    c._send(c.t.post, "a:slow", {})          # the same endpoint waits for Retry-After
    th.join()
    slow = [t for tool, t in calls if tool == "a:slow"]
    assert len(slow) == 3 and slow[1] - t0 >= 0.5 and slow[2] - t0 >= 0.5


def test_opus_gets_all_evidence_and_batches():
    people = [{"key": f"k{i}", "evidence": ["x" * 1000] * 100} for i in range(10)]  # 100 records each, never cut
    batches = step5_filter.batch_people(people, limit=250_000)
    assert [p["key"] for b in batches for p in b] == [p["key"] for p in people]  # everyone, in order
    assert len(batches) > 1 and all(len(p["evidence"]) == 100 for b in batches for p in b)
    big = [{"key": "huge", "evidence": ["y" * 1000] * 500}]
    assert step5_filter.batch_people(big, limit=1000) == [big]  # alone, whole
    src = open(step5_filter.__file__).read()
    assert '[e.get("record") for e in p["evidence"]][:40]' not in src


def test_extras_sheet_keeps_everyone_over_limit(tmp_path):
    rows = []
    for inv in ("i1", "i2"):
        for r in range(1, 36):
            rows.append({"type": "row", "part": "A", "sheet": "warm_paths" if r <= 30 else "extras",
                         "investor": inv, "rank": r, "investor_name": inv, "person": f"{inv}-p{r}",
                         "linkedin": f"https://www.linkedin.com/in/{inv}-{r}", "tier": 1, "invested": r == 2,
                         "evidence_count": 1, "sources": [], "flags": [], "raw_keys": []})
    with open(tmp_path / "s5_final.jsonl", "w") as f:
        f.write("\n".join(json.dumps(r) for r in rows) + "\n")
    for ans, main_n, extra_n in (("yes", 60, 10), ("no", 60, 8)):
        s = step6_deliver.deliver(str(tmp_path), lambda q: ans, limit=30)
        wb = load_workbook(os.path.join(s["files"]["A"]["dir"], "warm_paths.xlsx"))
        assert wb.sheetnames == ["Warm paths", "Extras (over 30)"]
        main = [r[3] for r in wb["Warm paths"].iter_rows(min_row=2, values_only=True)]
        extra = [r[3] for r in wb["Extras (over 30)"].iter_rows(min_row=2, values_only=True)]
        assert len(main) == main_n and len(extra) == extra_n
        for inv in ("i1", "i2"):  # highest rated first, 30 per investor
            mine = [p for p in main if p.startswith(inv + "-")]
            ranks = [int(p.split("-p")[1]) for p in mine]
            assert len(mine) == 30 and ranks == sorted(ranks)
        kept = set(main) | set(extra)
        expect = {r["person"] for r in rows if ans == "yes" or not r["invested"]}
        assert kept == expect  # nothing kept is left out
