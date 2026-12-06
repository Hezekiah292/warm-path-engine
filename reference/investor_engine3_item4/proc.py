"""One step = one separate client process (user, 6 Dec).

    python -m engine3.proc --step NAME --port P --run-dir D --t0 WALL --hash H

Own OS process, own state folder (<run>/steps/NAME/), own lock
(fcntl lock on <state>/lock), own raw output (<state>/out.jsonl). Hand-off
is instant: the row is appended to this client's file, then sent to the hub
on a local socket, and the hub notifies each consumer at once. Monid is
reached only through the hub's guard (guard.py). Not a step file.
"""
import argparse
import asyncio
import fcntl
import importlib
import json
import os
import sys
import time
from pathlib import Path

from .core import MONID_TIME, CodeLock, Log, Watchdog, Worker, out_path, read_rows, state_dir

ENGINE_DIR = Path(__file__).parent
LIMIT = 2 ** 28


class _Peer:
    """Read-only, incremental view of another client's append-only output:
    only bytes appended since the last look are read (in-memory index)."""

    def __init__(self, run_dir, name):
        self.path = out_path(run_dir, name)
        self.pos = 0
        self.rows = []
        self.keys = set()

    def _catch_up(self):
        if not self.path.exists():
            return
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            chunk = f.read()
        end = chunk.rfind(b"\n") + 1  # leave a half-written last line for next time
        for line in chunk[:end].split(b"\n"):
            if line.strip():
                r = json.loads(line)
                self.rows.append(r)
                self.keys.add(r.get("key"))
        self.pos += end

    @property
    def out(self):
        self._catch_up()
        return self

    @property
    def seen(self):
        self._catch_up()
        return self.keys


class _Peers(dict):
    def __init__(self, run_dir):
        super().__init__()
        self.run_dir = run_dir

    def __missing__(self, name):
        self[name] = _Peer(self.run_dir, name)
        return self[name]


class _GuardProxy:
    def __init__(self, sup):
        self.sup = sup

    def tally(self, provider, endpoint, status, names=0):
        self.sup.send({"op": "tally", "args": [provider, endpoint, status, names]})


class ProcSup:
    def __init__(self, a):
        self.name = a.step
        self.run_dir = Path(a.run_dir)
        self.t0_wall = a.t0
        self.settings = json.loads((self.run_dir / "settings.json").read_text())
        self.stopping = False
        self.errors = []
        self.watchdog = Watchdog()
        self.guard = _GuardProxy(self)
        self.workers = _Peers(self.run_dir)
        self.lock = CodeLock(ENGINE_DIR, self.run_dir, a.hash)
        self.refusals = Log(state_dir(self.run_dir, self.name) / "refusals.jsonl")
        self.pending = {}
        self.refused_logged = False
        self.n_call = 0
        self.writer = None
        mod = importlib.import_module("engine3." + a.module)
        self.w = Worker(self, self.name, mod, calls_monid=False)
        self.w.state["pass"] = a.pss

    def clock(self):
        return time.time() - self.t0_wall

    def send(self, msg):
        self.writer.write((json.dumps(msg, ensure_ascii=False, default=str) + "\n").encode())

    def publish(self, row):
        self.send({"op": "emit", "row": row, "t": time.time()})

    def on_load(self, w):
        self.send({"op": "load", "taken": w.n_in, "tasks": len(w.tasks)})

    def code_gate(self, w, row):
        """Code hash checked on every step start (user, 6 Dec)."""
        verdict = self.lock.check()
        if verdict == "approved":
            w.mod = importlib.reload(w.mod)
            self.refusals.append({"event": "user-approved code applied", "hash": self.lock.hash})
            return True
        if verdict == "refused":
            # the edit is refused: this client keeps running the code it started
            # with (frozen); the changed files are not loaded without the user's Approve
            if not self.refused_logged:
                self.refused_logged = True
                self.refusals.append({"event": "refused: code changed without the user's Approve; running frozen code",
                                      "hash": self.lock.current(), "item": row.get("key")})
                self.send({"op": "refused", "step": self.name, "hash": self.lock.current()})
            return True
        return True

    async def call(self, w, provider, endpoint, inp, origin):
        acc = MONID_TIME.get()
        t0 = time.monotonic()
        self.n_call += 1
        cid = self.n_call
        fut = asyncio.get_running_loop().create_future()
        self.pending[cid] = fut
        self.send({"op": "call", "id": cid, "provider": provider, "endpoint": endpoint, "input": inp, "origin": origin})
        try:
            return await fut  # the hub's guard answers when Monid has (Monid time)
        finally:
            self.pending.pop(cid, None)
            if acc is not None:
                acc[0] += time.monotonic() - t0

    def report(self):
        w = self.w
        return {"op": "report", "step": self.name, "pid": os.getpid(), "first_out": w.first_out, "last_out": w.last_out,
                "n_out": w.n_out, "n_in": w.n_in, "flags": self.watchdog.flags, "max_handoff": self.watchdog.max_handoff,
                "max_nonmonid": self.watchdog.max_nonmonid, "errors": self.errors, "code_applied": self.lock.applied}


async def main(a):
    sd = state_dir(a.run_dir, a.step)
    lockf = open(sd / "lock", "w")
    fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one live client per step
    sup = ProcSup(a)
    reader, writer = await asyncio.open_connection("127.0.0.1", a.port, limit=LIMIT)
    sup.writer = writer
    sup.send({"op": "hello", "step": a.step, "pid": os.getpid()})
    w = sup.w
    while True:
        line = await reader.readline()
        if not line:
            break
        m = json.loads(line)
        op = m["op"]
        if op in ("item", "emit"):  # "emit" = a producer's line forwarded as written
            w.take(m["row"], m["t"])
        elif op == "reply":
            fut = sup.pending.get(m["id"])
            if fut and not fut.done():
                fut.set_result(m["result"])
        elif op == "start":
            if m.get("rebuild") is not None:
                rows = [r for src in m["rebuild"] for r in read_rows(out_path(a.run_dir, src))]
                w.rebuilding = True  # rows arriving from now on wait for the rebuild
                asyncio.get_running_loop().create_task(w.rebuild(rows))
            fn = getattr(w.mod, "start_client", None)
            if fn:
                fn(w)
            sup.on_load(w)
        elif op == "resume":
            if sup.code_gate(w, m["arg"] if isinstance(m["arg"], dict) else {}):
                w.spawn(getattr(w.mod, m["fn"])(w, m["arg"]), m["arg"])
        elif op == "reload":  # the user approved a change to this client's step file
            for t in list(w.tasks):
                t.cancel()
            sup.lock.check()
            w.mod = importlib.reload(w.mod)
            sup.refusals.append({"event": "user-approved code applied", "hash": sup.lock.hash})
            sup.on_load(w)
        elif op == "stop":
            sup.stopping = True
            for t in list(w.tasks):
                t.cancel()
            sup.send(sup.report())
            await writer.drain()
            break
    writer.close()
    lockf.close()


def cli(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--step")
    ap.add_argument("--module")
    ap.add_argument("--pass", dest="pss", type=int, default=1)
    ap.add_argument("--port", type=int)
    ap.add_argument("--run-dir")
    ap.add_argument("--t0", type=float)
    ap.add_argument("--hash")
    asyncio.run(main(ap.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(cli())
