"""Monid busy (5xx) replies are sent again instead of dropping the call; a 404 on post is tried again,
then raised (and logged per call by the caller, never killing a thread). 429 keeps its own wait."""
import json

import pytest

from wpe import monid


class T:
    def __init__(self, codes):
        self.codes = list(codes)
        self.calls = 0

    def post(self, tool, inp):
        self.calls += 1
        c = self.codes.pop(0)
        return c, json.dumps({"runId": "r1"} if c == 200 else {"error": "x"}).encode()

    def get(self, run_id):
        self.calls += 1
        c = self.codes.pop(0)
        return c, json.dumps({"status": "COMPLETED"} if c == 200 else {"error": "x"}).encode()


@pytest.fixture(autouse=True)
def nosleep(monkeypatch):
    monkeypatch.setattr(monid.time, "sleep", lambda s: None)
    monkeypatch.setattr(monid, "_check_caller", lambda: None)


def test_503_then_ok_is_not_dropped():
    t = T([503, 502, 200])
    assert monid.MonidClient(t).post("apify:/x", {"body": {}}) == "r1"
    assert t.calls == 3


def test_poll_503_then_ok_keeps_paid_run():
    t = T([503, 200])
    reply, _ = monid.MonidClient(t).get("r1")
    assert reply["status"] == "COMPLETED"


def test_503_forever_gives_up_after_waits():
    t = T([503] * 10)
    with pytest.raises(RuntimeError):
        monid.MonidClient(t).post("apify:/x", {"body": {}})
    assert t.calls == len(monid.BUSY_WAITS) + 1


def test_404_once_then_ok():
    t = T([404, 200])
    assert monid.MonidClient(t).post("apify:/x", {"body": {}}) == "r1"


def test_404_always_raises_after_retries():
    t = T([404] * 10)
    with pytest.raises(monid.CodeError):
        monid.MonidClient(t).post("apify:/x", {"body": {}})
    assert t.calls == monid.NOTFOUND_TRIES + 1
