"""Shared plumbing: append-only logs, the per-step Worker, the no-idle watchdog.

Not a step file. Rules (all "user, 5 Dec"): raw data append-only, never
deleted/overwritten; in-memory indexes; no re-sorting of rows mid-run; the
moment a step writes an item the next step acts on it (synchronous hand-on,
no queue).
"""
import asyncio
import contextvars
import hashlib
import json
import time
from pathlib import Path

IDLE_LIMIT = 0.100  # seconds of non-Monid time an item may sit idle (user, 5 Dec)

# Monid seconds spent by the current task (network time + stated Retry-After).
MONID_TIME = contextvars.ContextVar("MONID_TIME", default=None)


def call_key(provider, endpoint, inp):
    """Repeat identity: same endpoint + exact same input (user, 5 Dec)."""
    return provider + endpoint + "|" + json.dumps(inp, sort_keys=True, separators=(",", ":"))


def norm(s):
    return " ".join(str(s or "").lower().replace(",", " ").split())


def norm_url(u):
    u = str(u or "").strip().lower()
    for p in ("https://", "http://", "www."):
        if u.startswith(p):
            u = u[len(p):]
    return u.rstrip("/")


def domain_of(u):
    u = norm_url(u)
    return u.split("/")[0] if u else ""


def cat(parts, sep=" "):
    return sep.join(str(p) for p in parts if p)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def code_hash(folder):
    h = hashlib.sha256()
    for p in sorted(Path(folder).glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


class SealBroken(Exception):
    """A sealed raw file was edited: refused (user, 6 Dec)."""


def check_seal(path):
    """Size + fingerprint check: the sealed prefix of the file must be unchanged.
    Returns the file bytes; raises SealBroken on any edit."""
    path = Path(path)
    seal = Path(str(path) + ".seal")
    data = path.read_bytes() if path.exists() else b""
    last = None
    if seal.exists():
        for line in seal.read_text(encoding="utf-8").split("\n"):
            if line.strip():
                last = json.loads(line)
    if last:
        size = last["size"]
        if len(data) < size or hashlib.sha256(data[:size]).hexdigest() != last["sha256"]:
            raise SealBroken(f"{path.name}: sealed size {size} / fingerprint changed - edit refused")
    elif data:
        raise SealBroken(f"{path.name}: data without a seal - edit refused")
    return data


class Log:
    """Append-only jsonl, sealed: after each append the file's size and sha256
    fingerprint are appended to <file>.seal. Opening a file whose sealed part
    changed is refused (user, 6 Dec). Nothing is ever rewritten."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.rows = []
        data = check_seal(self.path)
        for line in data.decode("utf-8").split("\n"):
            if line.strip():
                self.rows.append(json.loads(line))
        self.h = hashlib.sha256(data)
        self.size = len(data)
        self.f = open(self.path, "ab")
        self.s = open(str(self.path) + ".seal", "a", encoding="utf-8")

    def append(self, obj):
        b = (json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        self.f.write(b)
        self.f.flush()
        self.h.update(b)
        self.size += len(b)
        self.s.write(json.dumps({"size": self.size, "sha256": self.h.hexdigest()}) + "\n")
        self.s.flush()
        self.rows.append(obj)

    def close(self):
        self.f.close()
        self.s.close()


class Watchdog:
    """Flags any item idle > 100 ms of non-Monid time (user, 5 Dec)."""

    def __init__(self):
        self.flags = []
        self.handoffs = 0
        self.max_handoff = 0.0
        self.max_nonmonid = 0.0

    def handoff(self, step, key, latency):
        self.handoffs += 1
        self.max_handoff = max(self.max_handoff, latency)
        if latency > IDLE_LIMIT:
            self.flags.append({"step": step, "item": key, "idle": latency, "what": "hand-on"})

    def finished(self, step, key, wall, monid):
        idle = max(0.0, wall - monid)
        self.max_nonmonid = max(self.max_nonmonid, idle)
        if idle > IDLE_LIMIT:
            self.flags.append({"step": step, "item": key, "idle": idle, "what": "non-Monid time"})


def state_dir(run_dir, name):
    """Each step is its own client: own state folder, own lock, own raw output."""
    d = Path(run_dir) / "steps" / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def out_path(run_dir, name):
    return state_dir(run_dir, name) / "out.jsonl"


def read_rows(path):
    """Read another client's append-only output (skips a half-written last line)."""
    rows = []
    p = Path(path)
    if p.exists():
        for line in p.read_text(encoding="utf-8").split("\n"):
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


class CodeLock:
    """Refuses any code edit during a run without the user's Approve (user, 6 Dec).

    The code hash is checked on every step start. A mismatch is accepted only
    if approvals.jsonl holds that hash approved by the user (by == "user");
    no agent may approve.
    """

    def __init__(self, engine_dir, run_dir, start_hash):
        self.engine_dir = Path(engine_dir)
        self.approvals = Path(run_dir) / "approvals.jsonl"
        self.hash = start_hash
        self._sig = None
        self._cur = start_hash
        self.applied = []

    def _signature(self):
        return tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in sorted(self.engine_dir.glob("*.py")))

    def current(self):
        sig = self._signature()
        if sig != self._sig:
            self._sig = sig
            self._cur = code_hash(self.engine_dir)
        return self._cur

    def check(self):
        """'ok' | 'approved' (new code, user approved: apply now) | 'refused'."""
        cur = self.current()
        if cur == self.hash:
            return "ok"
        approved = {r.get("hash") for r in read_rows(self.approvals) if r.get("by") == "user"}
        if cur in approved:
            self.hash = cur
            self.applied.append(cur)
            return "approved"
        return "refused"


def _caps(row):
    return json.dumps(row, ensure_ascii=False).count("spend-cap")


class Worker:
    """One step = one worker with its own state, own output file, own tasks.

    emit() writes the row first (append-only) then hands it to every
    subscriber at once; take() starts the subscriber's handler for that one
    item immediately as its own task.
    """

    def __init__(self, sup, name, mod, calls_monid=False):
        self.sup, self.name, self.mod = sup, name, mod
        self.calls_monid = calls_monid
        self.out = Log(out_path(sup.run_dir, name))
        # key -> how many "spend-cap" marks the latest row with that key carries
        self.seen = {}
        for r in self.out.rows:
            if "key" in r:
                self.seen[r["key"]] = _caps(r)
        self.rebuilding = False
        self.waiting = []
        self.state = {}
        self.tasks = set()
        self.first_out = None
        self.last_out = None
        self.n_out = 0
        self.n_in = 0

    # --- output -----------------------------------------------------------
    def emit(self, row):
        # a key is written once; it is written again only when the new row carries
        # fewer "spend-cap" marks (a call refused by the spend cap was made later)
        n = _caps(row)
        if row["key"] in self.seen and not n < self.seen[row["key"]]:
            return False
        self.seen[row["key"]] = n
        row = dict(row, step=self.name, ts=time.time())
        self.out.append(row)
        t = self.sup.clock()
        self.n_out += 1
        if self.first_out is None:
            self.first_out = t
        self.last_out = t
        self.sup.publish(row)  # hand-on: the hub notifies every consumer at once
        return True

    # --- input ------------------------------------------------------------
    def take(self, row, written_at):
        """written_at: wall-clock time the producer wrote the row (other process)."""
        if self.rebuilding:
            self.waiting.append((row, written_at))
            return
        self.sup.watchdog.handoff(self.name, row.get("key"), time.time() - written_at)
        self.n_in += 1
        if self.sup.code_gate(self, row):
            self.spawn(self.mod.handle(self, row), row)

    async def rebuild(self, rows):
        """Resume: rebuild working memory by handling again, in written order, the rows
        this step already took. Rows it already wrote are not written twice (same key);
        new rows arriving meanwhile wait and are handled right after."""
        self.rebuilding = True
        try:
            for r in sorted(rows, key=lambda r: r.get("ts") or 0):
                try:
                    await self.mod.handle(self, r)
                except Exception as e:
                    self.sup.errors.append("rebuild: " + repr(e))
        finally:
            self.rebuilding = False
            waiting, self.waiting = self.waiting, []
            for row, t in waiting:
                self.take(row, t)

    def spawn(self, coro, row=None):
        """Start one independent unit of work (an item or one of its calls)."""
        if self.sup.stopping:
            coro.close()
            return None
        t = asyncio.get_running_loop().create_task(self._run(coro, row))
        self.tasks.add(t)
        t.add_done_callback(self._done)
        self.sup.on_load(self)
        return t

    def _done(self, t):
        self.tasks.discard(t)
        self.sup.on_load(self)

    async def _run(self, coro, row):
        acc = [0.0]
        MONID_TIME.set(acc)
        t0 = time.monotonic()
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:  # keep the run going; record the defect
            self.sup.errors.append({"step": self.name, "error": repr(e), "row": (row or {}).get("key")})
        finally:
            self.sup.watchdog.finished(self.name, (row or {}).get("key"), time.monotonic() - t0, acc[0])

    async def call(self, provider, endpoint, inp, origin):
        return await self.sup.call(self, provider, endpoint, inp, origin)
