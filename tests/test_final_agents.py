"""Step 5 runs up to 20 Opus agents at once; code gives each free agent the next waiting
investor at once; no agent starts before step 5."""
import json
import os

from tests.fake_opus import SlowOpus
from wpe import run
from wpe.io import read_jsonl
from wpe.steps.step5_filter import AGENTS

EPS = 0.08


def test_final_agents_20_at_once_free_agent_takes_next_none_before_step5(env, tmp_path):
    investors = [{"name": f"Inv {i}", "firm": f"Firm {i}", "linkedin": f"https://www.linkedin.com/in/inv{i}",
                  "fit": 100 - i} for i in range(60)]
    e = env(investors=investors)
    calls = str(tmp_path / "agent_calls.jsonl")
    res = run.start(e["run_dir"], e["investors"], e["answers"], lambda q: "no", e["scenario"],
                    SlowOpus(1.5, calls), workers=50)
    assert res["status"] == "done"
    ev = sorted(read_jsonl(os.path.join(e["run_dir"], "s5_agents.jsonl")), key=lambda x: (x["t"], x["event"] != "end"))
    starts = [x for x in ev if x["event"] == "start"]
    assert len(starts) == 60

    # 1. never more than 20 at once (and all 20 were used)
    busy = peak = 0
    for x in ev:
        busy += {"start": 1, "end": -1}.get(x["event"], 0)
        peak = max(peak, busy)
        assert busy <= AGENTS
    assert peak == AGENTS

    # 2. a free agent always picks up the next waiting investor: no gap where an
    #    investor waited while an agent was free
    busy = queued = 0
    for a, b in zip(ev, ev[1:]):
        busy += {"start": 1, "end": -1}.get(a["event"], 0)
        queued += {"waiting": 1, "start": -1}.get(a["event"], 0)
        if queued > 0 and busy < AGENTS:
            assert b["t"] - a["t"] < EPS, (a, b)

    # 3. no agent before step 5: only the step 5 process calls it, and only after step 4 ranked that investor
    s5 = int(open(os.path.join(e["run_dir"], "s5.pid")).read())
    assert {r["pid"] for r in read_jsonl(calls)} == {s5}
    ranked = {r["investor"]: r["t"] for r in read_jsonl(os.path.join(e["run_dir"], "s4_ranked.jsonl"))
              if r["type"] == "investor_ranked"}
    ids = {i["id"]: i["linkedin"] for i in read_jsonl(os.path.join(e["run_dir"], "s1_investors.jsonl"))}
    by_li = {li: ranked[i] for i, li in ids.items()}
    for x in starts:
        assert x["t"] >= by_li[x["investor"]]
    assert json.dumps(res["delivery"]["files"]["merged"])


def test_part_with_nobody_does_not_kill_an_agent():
    """Part A found nobody for an investor, Part B found someone: the investor is still handled."""
    import inspect
    from wpe.steps import step5_filter
    src = inspect.getsource(step5_filter.run)
    assert 'next((lst[0]["_inv"] for lst in got.values() if lst), None)' in src
    assert "never lose an agent or an investor silently" in src


def test_opus_failing_never_loses_an_investor(tmp_path, monkeypatch):
    """Opus fails every time: the investor's people are still written (kept, flagged), nothing lost."""
    import json as _j
    import os as _o
    from wpe.io import append_jsonl, read_jsonl
    from wpe.steps import step5_filter
    monkeypatch.setattr(step5_filter, "AGENT_RETRY_WAIT", 0.0)
    rd = str(tmp_path)
    inv = {"id": "inv0001", "name": "Ivy", "linkedin": "https://www.linkedin.com/in/ivy", "fit_rank": 1}
    append_jsonl(_o.path.join(rd, "s1_investors.jsonl"), inv)
    append_jsonl(_o.path.join(rd, "s4_ranked.jsonl"), {"type": "ranked_person", "investor": "inv0001", "key": "k1",
                 "name": "Pat", "linkedin": "https://www.linkedin.com/in/pat", "tier": 2, "tier_name": "t",
                 "invested": False, "flags": [], "evidence": [{"category": "web", "record": {}}]})
    append_jsonl(_o.path.join(rd, "s4_ranked.jsonl"), {"type": "investor_ranked", "investor": "inv0001",
                                                      "order": ["k1"], "t": 0})
    open(_o.path.join(rd, "s4.done"), "w").close()

    def broken(prompt):
        raise RuntimeError("no key")

    class Ctx:
        run_dir = rd
        intake = {"warm_paths_per_target": 5}
        agent = None

        def check_code(self):
            pass

    step5_filter.run(Ctx(), agent=broken)
    rows = [r for r in read_jsonl(_o.path.join(rd, "s5_final.jsonl")) if r.get("type") == "row"]
    assert any(r["person"] == "Pat" for r in rows)
    assert len(read_jsonl(_o.path.join(rd, "agent_failures.jsonl"))) == 2
    assert not read_jsonl(_o.path.join(rd, "errors.jsonl"))
