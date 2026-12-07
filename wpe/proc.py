"""Rule 1: each step is its own OS process with its own client, state, lock and output.
Items pass the moment they are written; no queues, no batches."""
import fcntl
import os
import traceback

from . import monid
from .caller import Caller
from .codelock import CodeLock
from .io import append_jsonl, read_jsonl, tail_forever

CALLING = ("s2", "s3", "sd", "b2", "b3", "s5r")


def done_name(step):
    """Part B's steps write the same markers as Part A's, inside Part B's own folder."""
    return "s" + step[1:] + ".done"


UPSTREAM_DONE = {"s1_investors.jsonl": "s1.done", "s2_candidates.jsonl": "s2.done",
                 "s3_sorted.jsonl": "s3.done", "s4_ranked.jsonl": "s4.done",
                 "sd_ranked.jsonl": "sd.done", "s5_final.jsonl": "s5.done"}


class StepContext:
    def __init__(self, step, run_dir, intake, ledger, frozen_hash, transport_spec, agent=None, workers=600):
        self.step, self.run_dir, self.intake, self.ledger = step, run_dir, intake, ledger
        self.workers = workers
        if agent is not None and step != "s5":
            raise RuntimeError("only the final step (s5) may have an agent")
        self.agent = agent
        self.lock = CodeLock(frozen_hash, intake.get("_leader_dir", run_dir), check_token=ledger.is_approved)
        self.caller = Caller(run_dir, monid.MonidClient(monid.make_transport(transport_spec, run_dir)), ledger, step) \
            if step in CALLING else None
        self._inv = None
        from .toolstats import measure
        client_dir = os.path.dirname(os.path.dirname(os.path.abspath(run_dir)))
        self.tool_stats = measure(client_dir) if step in CALLING else {}

    def check_code(self):
        return self.lock.check()  # refused -> logged once; the step keeps its frozen code

    def upstream(self, name):
        done = os.path.join(self.run_dir, UPSTREAM_DONE[name])
        yield from tail_forever(os.path.join(self.run_dir, name), lambda: os.path.exists(done))

    def all_investors(self):
        return read_jsonl(os.path.join(self.run_dir, "s1_investors.jsonl"))

    def investor(self, inv_id):
        if self._inv is None or inv_id not in self._inv:
            self._inv = {i["id"]: i for i in self.all_investors()}
        return self._inv[inv_id]


def step_main(step, run_dir, intake, ledger, frozen_hash, transport_spec, agent=None, workers=600):
    from .steps import step2_source, step3_sort, step4_rank, step4d_social, step5_filter, step5r_resolve, stepb2_raw
    mod = {"s2": step2_source, "s3": step3_sort, "s4": step4_rank, "sd": step4d_social, "s5": step5_filter,
           "b2": stepb2_raw, "b3": step3_sort, "b4": step4_rank,
           "s5r": step5r_resolve}[step]
    lockf = open(os.path.join(run_dir, f"{step}.lock"), "w")
    fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one process per step per run
    with open(os.path.join(run_dir, f"{step}.pid"), "w") as f:
        f.write(str(os.getpid()))
    try:
        ctx = StepContext(step, run_dir, intake, ledger, frozen_hash, transport_spec, agent, workers)
        if ctx.caller is not None:
            ctx.caller.resume_open()  # rule 7
        mod.run(ctx)
        if ctx.caller is not None:
            append_jsonl(os.path.join(run_dir, "caller_stats.jsonl"), {"step": step, **ctx.caller.stats})
    except Exception as e:
        append_jsonl(os.path.join(run_dir, "errors.jsonl"), {"step": step, "error": repr(e),
                                                             "trace": traceback.format_exc()})
        raise
    finally:
        open(os.path.join(run_dir, done_name(step)), "w").close()
        fcntl.flock(lockf, fcntl.LOCK_UN)
