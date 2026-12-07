"""No agent anywhere in the middle of the workflow: steps 1-4 are code only;
the only agent (or model) call is the Opus final step (step 5)."""
import json
import os
import re

import pytest

from tests.fake_opus import RecordingOpus
from wpe import proc, run

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_RX = re.compile(r"anthropic|claude|openai|gemini|/v1/messages|\bllm\b|completions|step5_filter|"
                      r"\bagent\s*\(|ctx\.agent|AnthropicAgent|MODEL\b", re.I)
CODE_ONLY = ["steps/step1_intake.py", "steps/step2_source.py", "steps/step3_sort.py", "steps/step4_rank.py", "steps/stepb2_raw.py",
             "caller.py", "ledger.py", "extract.py", "io.py", "rawstore.py", "toolstats.py", "monid.py"]


@pytest.mark.parametrize("rel", CODE_ONLY)
def test_no_agent_steps_1_to_4_code_has_no_agent_or_model(rel):
    src = open(os.path.join(ROOT, "wpe", rel)).read()
    hits = [m.group(0) for m in MODEL_RX.finditer(src)]
    assert not hits, f"{rel} references an agent/model: {hits}"


def test_no_agent_only_final_step_gets_an_agent():
    with pytest.raises(RuntimeError):
        proc.StepContext("s3", "/nonexistent", {}, None, "h", "fake:x", agent=lambda p: "")
    with pytest.raises(RuntimeError):  # LinkedIn resolution after Opus is code only
        proc.StepContext("s5r", "/nonexistent", {}, None, "h", "fake:x", agent=lambda p: "")
    # the agent step is the last step before the code-only LinkedIn resolution of its kept people
    assert run.FINAL_AGENT_STEP == "s5" and run.PROCESS_STEPS[-2:] == ["s5", "s5r"]


def test_no_agent_runtime_only_step5_process_calls_the_agent(env, tmp_path):
    e = env()
    log = str(tmp_path / "agent_calls.jsonl")
    res = run.start(e["run_dir"], e["investors"], e["answers"], lambda q: "no", e["scenario"],
                    RecordingOpus(log), workers=20)
    assert res["status"] == "done"
    pids = {json.loads(l)["pid"] for l in open(log).read().split("\n") if l}
    s5 = int(open(os.path.join(e["run_dir"], "s5.pid")).read())
    assert pids == {s5}
    others = {int(open(os.path.join(e["run_dir"], f"{s}.pid")).read()) for s in ("s2", "s3", "s4")}
    assert not pids & others and os.getpid() not in pids
