"""Supervisor (hub). Launches every step as its own OS process, all at once
(user, 6 Dec), forwards each written row to its consumers the moment it
arrives, and hosts the one platform-wide guard. It also runs the run clock,
the time bell, the low-balance question and the code lock. Not a step file.

Rules (user, 5/6 Dec): no step ever waits. At the bell, unfinished calls are
dropped and each is logged once (unique); then the user is asked
resume/restart. A code change mid-run is logged and the user is asked once
("Approve"). Only the user's answer to that pop-up is recorded as an
approval: no agent may approve. On Approve the same run continues; otherwise
every step refuses new work on changed code. No git inside the engine.
"""
import asyncio
import fcntl
import importlib
import inspect
import json
import re
import sys
import time
from pathlib import Path

from .core import Log, code_hash, out_path, sha
from .guard import PLATFORM_MAX, Guard, tool_id
from .monid import Monid

ENGINE_DIR = Path(__file__).parent
LIMIT = 2 ** 28

# client name, module, calls Monid, pass
WORKERS = [
    ("s01_plan", "s01_plan", False, 1), ("s02_clock", "s02_clock", False, 1),
    ("s03_calls", "s03_calls", True, 1), ("s04_writeup", "s04_writeup", False, 1),
    ("s05a_company", "s05_company", True, 1), ("s06a_people", "s06_people", True, 1),
    ("s07a_filter", "s07_filter", False, 1), ("s08a_pick", "s08_pick", False, 1),
    ("s09_profile", "s09_profile", True, 1), ("s10_pass2", "s10_pass2", False, 2),
    ("s05b_company", "s05_company", True, 2), ("s06b_people", "s06_people", True, 2),
    ("s07b_filter", "s07_filter", False, 2), ("s08b_pick", "s08_pick", False, 2),
    ("s11_confirm", "s11_confirm", False, 2), ("s12_merge", "s12_merge", False, 0),
    ("s12b_reapply", "s12b_reapply", False, 0), ("s13_final", "s13_final", False, 0),
]
WIRES = {
    "s01_plan": ["s03_calls"], "s03_calls": ["s04_writeup"], "s04_writeup": ["s05a_company", "s06a_people"],
    "s05a_company": ["s06a_people", "s07a_filter"], "s06a_people": ["s05a_company", "s07a_filter"],
    "s07a_filter": ["s08a_pick", "s09_profile"], "s08a_pick": ["s12_merge"],
    "s09_profile": ["s10_pass2", "s12_merge"], "s10_pass2": ["s05b_company", "s06b_people"],
    "s05b_company": ["s06b_people", "s07b_filter"], "s06b_people": ["s07b_filter"],
    "s07b_filter": ["s08b_pick", "s12_merge"], "s08b_pick": ["s11_confirm"], "s11_confirm": ["s12_merge"],
    "s12_merge": ["s12b_reapply", "s13_final"], "s12b_reapply": ["s13_final"],
}


class ClientLocked(Exception):
    pass


class _Name:
    def __init__(self, name):
        self.name = name


class _Found(Exception):
    pass


class _DrySup:
    def __init__(self, settings):
        self.settings = settings or {}


class _DryWorker:
    def __init__(self, settings=None):
        self.state, self.got = {}, None
        self.sup = _DrySup(settings)

    def emit(self, row):
        return False

    def spawn(self, coro, row=None):
        coro.close()

    async def call(self, provider, endpoint, inp, origin):
        from .core import call_key
        self.got = (call_key(provider, endpoint, inp), origin)
        raise _Found()


def _dry_origin(fn, arg, settings=None):
    w = _DryWorker(settings)
    co = fn(w, arg)
    try:
        co.send(None)
    except (_Found, StopIteration):
        pass
    except Exception:
        return None
    finally:
        co.close()
    return w.got


class Supervisor:
    def __init__(self, run_dir, settings, transport, asker, resume=False, platform_max=PLATFORM_MAX):
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.settings = settings
        self.asker = asker
        self.resume = resume
        self.t0_wall = time.time()
        self.low_balance = None
        self.low_balance_asked = False
        self.events = Log(self.run_dir / "supervisor.jsonl")
        Log(self.run_dir / "settings_log.jsonl").append({"t": self.t0_wall, "settings": settings})
        (self.run_dir / "settings.json").write_text(json.dumps(settings))  # snapshot read by the clients
        self.guard = Guard(self, Monid(transport), settings["budget"], settings["stop_rule"],
                           resume=resume, platform_max=platform_max, tools=settings["tools"],
                           free_tools_approved=settings["free_tools"],
                           hard_stop=settings.get("hard_stop", False), limit=settings.get("limit"))
        self.guard.register([n for n, _, calls, _ in WORKERS if calls])
        self.conns = {}
        self.sent = {n: 0 for n, *_ in WORKERS}
        self.load = {n: {"taken": 0, "tasks": 0} for n, *_ in WORKERS}
        self.reports = {}
        self.refused = []
        self.call_tasks = set()
        self.call_owner = {}
        self.file_hashes = self._file_hashes()
        self.procs = []
        self.hellos = 0

    def clock(self):
        return time.time() - self.t0_wall

    def on_low_balance(self, why):
        if not self.low_balance:
            self.low_balance = why
            self.events.append({"event": "low balance", "why": why})

    # ---- hub ------------------------------------------------------------------
    def _send(self, name, msg):
        self.conns[name].write((json.dumps(msg, ensure_ascii=False, default=str) + "\n").encode())

    async def _serve(self, reader, writer):
        name = None
        while True:
            line = await reader.readline()
            if not line:
                return
            if line.startswith(b'{"op": "emit"'):
                # audit 6 Dec: the hub decoded and re-encoded every row once per
                # consumer, a single-loop CPU bottleneck. The written line is now
                # forwarded byte for byte to every consumer at once: removed.
                for d in WIRES.get(name, []):
                    self.sent[d] += 1
                    self.conns[d].write(line)
                continue
            m = json.loads(line)
            op = m["op"]
            if op == "hello":
                name = m["step"]
                self.conns[name] = writer
                self.hellos += 1
            elif op == "emit":  # notify every consumer at once
                for d in WIRES.get(name, []):
                    self.sent[d] += 1
                    self._send(d, {"op": "item", "row": m["row"], "t": m["t"]})
            elif op == "load":
                self.load[name] = {"taken": m["taken"], "tasks": m["tasks"]}
            elif op == "call":
                t = asyncio.get_running_loop().create_task(self._call(name, m))
                self.call_tasks.add(t)
                self.call_owner[t] = name
                t.add_done_callback(self._call_done)
            elif op == "tally":
                self.guard.tally(*m["args"])
            elif op == "refused":
                self.refused.append(m)
            elif op == "report":
                self.reports[name] = m

    def _call_done(self, t):
        self.call_tasks.discard(t)
        self.call_owner.pop(t, None)

    async def _call(self, name, m):
        res = await self.guard.call(_Name(name), m["provider"], m["endpoint"], m["input"], m["origin"])
        if name in self.conns and not self.conns[name].is_closing():
            self._send(name, {"op": "reply", "id": m["id"], "result": res})

    def busy(self):
        if self.call_tasks or self.guard.live:
            return True
        return any(self.load[n]["tasks"] or self.load[n]["taken"] < self.sent[n] for n in self.load)

    # ---- run --------------------------------------------------------------------
    def _lock_client(self):
        """One session per client (user, 6 Dec): the client folder is locked for the run."""
        self.client_lock = open(self.run_dir.parent / "session.lock", "w")
        try:
            fcntl.flock(self.client_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.client_lock.close()
            raise ClientLocked(f"another session is running for client {self.run_dir.parent}")

    async def run(self, bell_seconds=None, poll=0.02):
        self._lock_client()
        try:
            return await self._run(bell_seconds, poll)
        finally:
            fcntl.flock(self.client_lock, fcntl.LOCK_UN)
            self.client_lock.close()

    async def _run(self, bell_seconds=None, poll=0.02):
        bell = self.settings["bell_seconds"] if bell_seconds is None else bell_seconds
        self.code_hash = code_hash(ENGINE_DIR)
        server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=LIMIT)
        port = server.sockets[0].getsockname()[1]
        root = str(ENGINE_DIR.parent)
        # launch all clients at once (audit 6 Dec: they were spawned one after
        # another, each spawn awaited before the next; removed)
        spawns = [asyncio.create_subprocess_exec(
            sys.executable, "-m", "engine3.proc", "--step", name, "--module", mod, "--pass", str(pss),
            "--port", str(port), "--run-dir", str(self.run_dir), "--t0", repr(self.t0_wall),
            "--hash", self.code_hash, cwd=root) for name, mod, _, pss in WORKERS]
        self.procs = list(await asyncio.gather(*spawns))
        while self.hellos < len(WORKERS):
            await asyncio.sleep(poll)
        self.t_ready = self.clock()
        self.events.append({"event": "start", "resume": self.resume, "code_hash": self.code_hash,
                            "bell_seconds": bell, "clients": len(self.procs), "ready_s": self.t_ready})
        feeds = {}
        for src, dsts in WIRES.items():
            for d in dsts:
                feeds.setdefault(d, []).append(src)
        for name, _, calls, _ in WORKERS:
            msg = {"op": "start"}
            if self.resume and not calls:
                # resume: a step's working memory is rebuilt from what it already took
                # (its upstream rows, in written order) before new rows are handled
                msg["rebuild"] = feeds.get(name, [])
            self._send(name, msg)
        if self.resume:
            self._resume_unfinished()
        res = await self._monitor(bell, poll)
        await self._shutdown(server)
        res["report"] = self.report()
        return res

    async def _monitor(self, bell, poll):
        asked_code = set()
        last_code = 0.0
        await asyncio.sleep(0.2)  # let the start messages reach every client
        while True:
            await asyncio.sleep(poll)
            if self.clock() >= bell:
                return await self._ring()
            if self.low_balance and not self.low_balance_asked:
                self.low_balance_asked = True
                ans = await self._ask("low_balance", "Monid refused for balance; new calls stopped. Top up and reply.")
                self.events.append({"event": "low balance asked", "answer": ans})
            if self.clock() - last_code > 0.5:
                last_code = self.clock()
                h = code_hash(ENGINE_DIR)
                if h != self.code_hash and h not in asked_code:
                    asked_code.add(h)
                    await self._code_change(h)
            if not self.busy():
                await asyncio.sleep(0.1)  # confirm quiet (messages in transit)
                if not self.busy():
                    self.events.append({"event": "done", "clock": self.clock()})
                    return {"finished": True}

    # ---- code change mid-run (user, 6 Dec) ----------------------------------------
    # Code stays frozen during a run. A change is put to the user ("Approve") only
    # if it does not stop the whole run; the pop-up first lists exactly which
    # calls, replies and rows would be lost. Only the user's own Approve applies it.
    def _file_hashes(self):
        return {p.name: sha(p.read_text()) for p in sorted(ENGINE_DIR.glob("*.py"))}

    def change_plan(self):
        now = self._file_hashes()
        changed = sorted(f for f in set(now) | set(self.file_hashes) if now.get(f) != self.file_hashes.get(f))
        # only step files can be swapped inside their own client; anything else
        # (hub, guard, Monid client, shared code) would stop the whole run
        whole_stop = [f for f in changed if not re.match(r"^s\d\d\w*\.py$", f)]
        clients = [n for n, mod, _, _ in WORKERS if mod + ".py" in changed]
        calls, replies, rows = [], [], []
        for key, v in self.guard.live.items():
            e = v["entry"]
            if e["worker"] in clients:
                calls.append({"client": e["worker"], "call": e["provider"] + e["endpoint"], "input": e["input"],
                              "runId": e.get("runId")})
                if e.get("runId"):
                    replies.append({"runId": e["runId"], "call": e["provider"] + e["endpoint"]})
                arg = (e.get("origin") or {}).get("arg") or {}
                rows.append({"client": e["worker"], "item": arg.get("key") or arg.get("person_key") or arg.get("firm_key")})
        busy = {n: self.load[n]["tasks"] for n in clients if self.load[n]["tasks"]}
        return {"changed": changed, "stops_whole_run": whole_stop, "clients": clients,
                "lost": {"calls": calls, "replies": replies, "rows": rows, "items_in_progress": busy}}

    async def _code_change(self, h):
        plan = self.change_plan()
        self.events.append({"event": "code change mid-run", "old": self.code_hash, "new": h, "plan": plan})
        if plan["stops_whole_run"]:
            self.events.append({"event": "code stays frozen: change would stop the whole run; applies next run",
                                "files": plan["stops_whole_run"]})
            return
        lost = plan["lost"]
        msg = ("Code changed mid-run in " + ", ".join(plan["changed"]) + ". It does not stop the whole run.\n"
               "Approve applies it now; this exact data would be lost:\n"
               f"calls in flight dropped ({len(lost['calls'])}): {json.dumps(lost['calls'])}\n"
               f"replies not received ({len(lost['replies'])}): {json.dumps(lost['replies'])}\n"
               f"rows not written ({len(lost['rows'])}): {json.dumps(lost['rows'])}; "
               f"items in progress: {json.dumps(lost['items_in_progress'])}\n"
               "Type Approve to apply now; anything else keeps the code frozen until next run.")
        ans = await self._ask("code_change", msg)
        if str(ans).strip() != "Approve":
            self.events.append({"event": "not approved: code stays frozen; applies next run", "hash": h})
            return
        Log(self.run_dir / "approvals.jsonl").append({"hash": h, "by": "user", "t": time.time(), "lost": lost})
        self.guard.drop_and_log(workers=set(plan["clients"]))  # the listed calls: logged once, dropped
        for t, owner in list(self.call_owner.items()):
            if owner in plan["clients"] and not t.done():
                t.cancel()
        for n in plan["clients"]:
            self._send(n, {"op": "reload"})
        self.code_hash = h
        self.file_hashes = self._file_hashes()
        self.events.append({"event": "code change approved by user and applied", "hash": h, "lost": lost})

    async def _ask(self, kind, message):
        ans = self.asker(kind, message)
        if asyncio.iscoroutine(ans):
            ans = await ans
        return ans

    async def _ring(self):
        n = self.guard.drop_and_log()  # no new calls; each unfinished call logged once
        self.events.append({"event": "bell", "clock": self.clock(), "unfinished_logged": n})
        ans = await self._ask("bell", "Bell rang. Resume where it left off, or restart?")
        self.events.append({"event": "bell answer", "answer": ans})
        drained = 0
        if str(ans).strip().lower().startswith("restart"):
            # restart safety (user, 6 Dec): drain the calls already posted to Monid so
            # their replies are saved before the restart. Calling stays all-at-a-time.
            pending = [t for t in self.call_tasks if not t.done()]
            drained = len(pending)
            if pending:
                await asyncio.wait(pending, timeout=600)
            self.events.append({"event": "drained before restart", "calls": drained})
        for t in list(self.call_tasks):
            t.cancel()
        return {"finished": False, "bell": True, "answer": ans, "unfinished_logged": n, "drained": drained}

    async def _shutdown(self, server):
        for name in list(self.conns):
            try:
                self._send(name, {"op": "stop"})
            except Exception:
                pass
        for p in self.procs:
            try:
                await asyncio.wait_for(p.wait(), 10)
            except asyncio.TimeoutError:
                p.kill()
        for _ in range(50):
            if len(self.reports) >= len(self.conns):
                break
            await asyncio.sleep(0.02)
        server.close()

    def _resume_unfinished(self):
        done = Log(self.run_dir / "resumed.jsonl")
        already = {r["key"] for r in done.rows}
        self._resume_posted(done, already)
        self._resume_capped(done)
        for e in self.guard.unfinished.rows:
            if e["key"] in already:
                continue
            already.add(e["key"])
            done.append({"key": e["key"], "worker": e["worker"], "fn": e["origin"]["fn"]})
            self.sent[e["worker"]] += 0
            self._send(e["worker"], {"op": "resume", "fn": e["origin"]["fn"], "arg": e["origin"]["arg"]})

    def _resume_posted(self, done, already):
        """Every runId in runs_posted.jsonl with no reply in raw_replies.jsonl is handed
        back to the worker that posted it, through its normal handler (user, 6 Dec).
        The guard knows the runId, so the call is polled (GET /v1/runs/<id>), never
        re-posted, and its charge is counted in spend. Whether or not unfinished.jsonl
        has the call."""
        orphans = self.guard.posted_no_reply
        if not orphans:
            return
        need = {k: r for k, r in orphans.items() if not r.get("origin")}
        found = self._find_origins(need) if need else {}
        tokens = {r.get("token") for r in done.rows}
        for k, r in orphans.items():
            origin = r.get("origin") or found.get(k)
            # once per posted runId; a cancelled run is handed back once more, to re-post
            tok = k + "|" + r["runId"] + ("|repost" if r.get("repost") else "")
            if tok in tokens:
                continue
            if not origin:
                self.events.append({"event": "posted, no reply, origin not found", "key": k, "runId": r["runId"]})
                continue
            already.add(k)
            tokens.add(tok)
            done.append({"key": k, "worker": r["worker"], "fn": origin["fn"], "runId": r["runId"], "token": tok,
                         "why": "cancelled at Monid: re-post as a new call" if r.get("repost") else "posted, no reply"})
            self._send(r["worker"], {"op": "resume", "fn": origin["fn"], "arg": origin["arg"]})

    def _resume_capped(self, done):
        """Calls refused by the spend cap are tried again on resume (user, 6 Dec): every
        call a step would make for an item that has a "spend-cap" row, never posted and
        with no reply, is handed back to its own handler. Each re-made call follows the
        normal rules; a call capped again is tried again on the next resume."""
        mods = {name: mod for name, mod, *_ in WORKERS}
        feeds = {}
        for src, dsts in WIRES.items():
            for d in dsts:
                feeds.setdefault(d, []).append(src)
        g = self.guard
        posted = set(g.runid_of) | {r["key"] for r in g.runs.rows}
        sent = set()
        for wname, _, calls, _ in WORKERS:
            if not calls:
                continue
            own = Log(out_path(self.run_dir, wname)).rows
            capped = {r.get("firm_key") or r.get("person_key") for r in own if "spend-cap" in json.dumps(r)}
            capped.discard(None)
            if not capped:
                continue
            m = importlib.import_module("." + mods[wname], __package__)
            fns = [n for n, f in vars(m).items() if n.startswith("_") and inspect.iscoroutinefunction(f)]
            cands = []
            for r in own:
                if r.get("source") == "base" and (r.get("firm_key") or r.get("person_key")) in capped:
                    arg = {k: v for k, v in r.items() if k not in ("key", "kind", "source", "step", "ts")}
                    cands += [(n, arg) for n in fns]
            for src in feeds.get(wname, []):
                for r in Log(out_path(self.run_dir, src)).rows:
                    if (r.get("firm_key") or r.get("person_key")) in capped:
                        cands.append(("handle", r))
            for fn, arg in cands:
                got = _dry_origin(getattr(m, fn), arg, self.settings)
                if not got:
                    continue
                k, origin = got
                if k in g.done or k in posted or (wname, k) in sent:
                    continue
                if tool_id(k.split("|")[0]) not in g.allowed:
                    continue  # never entered at intake: it would be refused again
                if tool_id(k.split("|")[0]) in g.free and tool_id(k.split("|")[0]) not in g.free_ok:
                    continue
                sent.add((wname, k))
                done.append({"key": k, "worker": wname, "fn": origin["fn"], "why": "spend-cap: tried again on resume"})
                self._send(wname, {"op": "resume", "fn": origin["fn"], "arg": origin["arg"]})
        self.events.append({"event": "spend-capped calls handed back", "n": len(sent)})

    def _find_origins(self, need):
        """Older runs_posted rows carry no origin. Rebuild it exactly: each candidate
        (fn, arg) is run once with a dry worker whose call() records the origin it was
        given and stops right there (no call, no output, no tally)."""
        found = {}
        mods = {name: mod for name, mod, *_ in WORKERS}
        feeds = {}
        for src, dsts in WIRES.items():
            for d in dsts:
                feeds.setdefault(d, []).append(src)
        for wname in sorted({r["worker"] for r in need.values()}):
            m = importlib.import_module("." + mods[wname], __package__)
            cands = [("handle", r) for src in feeds.get(wname, []) for r in Log(out_path(self.run_dir, src)).rows]
            fns = [n for n, f in vars(m).items() if n.startswith("_") and inspect.iscoroutinefunction(f)]
            for r in Log(out_path(self.run_dir, wname)).rows:
                if r.get("source") == "base":
                    arg = {k: v for k, v in r.items() if k not in ("key", "kind", "source", "step", "ts")}
                    cands += [(n, arg) for n in fns]
            for fn, arg in cands:
                k = _dry_origin(getattr(m, fn), arg)
                if k and k[0] in need and need[k[0]]["worker"] == wname and k[0] not in found:
                    found[k[0]] = k[1]
        return found

    def report(self):
        steps, flags, errors = {}, [], []
        for name, *_ in WORKERS:
            r = self.reports.get(name, {})
            steps[name] = {"first_item_s": None if r.get("first_out") is None else round(r["first_out"], 3),
                           "last_item_s": None if r.get("last_out") is None else round(r["last_out"], 3),
                           "items_out": r.get("n_out", 0), "items_in": r.get("n_in", 0), "pid": r.get("pid")}
            flags += r.get("flags", [])
            errors += r.get("errors", [])
        return {"clock_s": round(self.clock(), 3), "ready_s": getattr(self, "t_ready", None), "steps": steps,
                "guard": self.guard.report(), "refused": self.refused,
                "watchdog": {"flags": flags[:20], "n_flags": len(flags),
                             "max_handoff_s": max([r.get("max_handoff", 0) for r in self.reports.values()] or [0]),
                             "max_non_monid_s": max([r.get("max_nonmonid", 0) for r in self.reports.values()] or [0])},
                "errors": errors[:20], "n_errors": len(errors)}
