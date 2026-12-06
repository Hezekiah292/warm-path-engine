"""Step 4d: only social-media two-way people go deeper; every call for them is sent at once;
nobody is held back or lost; the final step reads Part A through 4d."""
import os
import threading
import time

from wpe.io import append_jsonl, read_jsonl
from wpe.steps import step4d_social

INV = {"id": "inv0001", "name": "Ivy Investor", "linkedin": "https://www.linkedin.com/in/ivy", "fit_rank": 1}


class Caller:
    def __init__(self):
        self.now = self.peak = 0
        self.lock = threading.Lock()
        self.calls = []

    def call(self, inv, tool, inp, price):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
            self.calls.append((tool, inp))
        time.sleep(0.3)
        with self.lock:
            self.now -= 1
        if "comments" in tool:
            return {"output": {"data": {"items": [
                {"commentary": "Congrats Ivy!", "createdUtc": 1, "url": "https://www.linkedin.com/posts/ivy_x-activity-1"},
                {"commentary": "elsewhere", "url": "https://www.linkedin.com/posts/other_y-activity-2"}]}}}
        if "reactions" in tool:
            return {"output": {"data": {"items": [{"post": {"author": {"name": "Ivy Investor"}}}]}}}
        return {"output": {"data": {"items": [{"actor": {"name": "Ivy Investor"}, "commentary": "thanks Pat!"},
                                              {"actor": {"name": "Pat"}, "commentary": "anytime"}]}}}


class Ledger:
    def bell_rang(self):
        return False


class Ctx:
    def __init__(self, rd):
        self.run_dir, self.workers, self.caller, self.ledger = rd, 600, Caller(), Ledger()
        spec = lambda t: {"tool": t, "price": 0.003, "input": {"body": {"url": "{person_linkedin}"}}}
        self.intake = {"tools": {"social_deeper": [spec("anyapi:/linkedin.profile_comments"),
                                                   spec("anyapi:/linkedin.profile_reactions")],
                                 "linkedin_replies": {"tool": "anyapi:/linkedin.comment_replies", "price": 0.0026,
                                                      "input": {"body": {"url": "{comment_url}"}}}},
                       "free_tools_approved": []}

    def check_code(self):
        pass

    def investor(self, i):
        return INV

    def upstream(self, name):
        yield from read_jsonl(os.path.join(self.run_dir, name))


CU = ("https://www.linkedin.com/feed/update/urn:li:activity:11?commentUrn=urn%3Ali%3Acomment%3A"
      "(activity%3A11%2C22)")


def person(key, tier, cats, cu=None):
    return {"type": "ranked_person", "investor": "inv0001", "key": key, "name": key, "tier": tier,
            "linkedin": f"https://www.linkedin.com/in/{key}", "flags": [],
            "evidence": [{"category": c, "record": {"comment_url": cu} if cu else {}} for c in cats]}


def test_only_two_way_social_go_deeper_all_calls_at_once_nothing_lost(tmp_path):
    rd = str(tmp_path)
    up = os.path.join(rd, "s4_ranked.jsonl")
    append_jsonl(up, person("pat", 1, ["linkedin_comments", "linkedin_post_comments"], CU))
    append_jsonl(up, person("quinn", 1, ["linkedin_two_way"], CU.replace("22", "33")))
    append_jsonl(up, person("rec", 2, ["linkedin_recommendations"]))
    append_jsonl(up, person("web", 6, ["web"]))
    append_jsonl(up, {"type": "investor_ranked", "investor": "inv0001", "order": ["pat", "quinn", "rec", "web"]})
    open(os.path.join(rd, "s4.done"), "w").close()
    ctx = Ctx(rd)
    t0 = time.time()
    step4d_social.run(ctx)
    took = time.time() - t0
    assert len(ctx.caller.calls) == 6  # pat + quinn: comments, reactions, their thread
    assert ctx.caller.peak == 6 and took < 1.0  # all at once, not one after another (6 x 0.3s)
    rows = read_jsonl(os.path.join(rd, "sd_ranked.jsonl"))
    people = {r["key"]: r for r in rows if r["type"] == "ranked_person"}
    assert set(people) == {"pat", "quinn", "rec", "web"}  # nobody lost
    assert "relationship" not in people["rec"] and "relationship" not in people["web"]  # untouched
    rel = people["pat"]["relationship"]
    assert rel["person_comments_on_investor"][0]["text"] == "Congrats Ivy!"  # only the one on Ivy's post
    assert rel["person_reactions_to_investor"] == 1
    assert rel["exchanges"][0]["said"][0] == {"who": "Ivy Investor", "text": "thanks Pat!"}
    assert rows[-1]["type"] == "investor_ranked"  # passed on only after its people


def test_final_step_reads_part_a_through_4d():
    import inspect
    from wpe import run
    from wpe.steps import step5_filter
    assert run.PART_STEPS["A"][-1] == "sd" and "sd" in run.CALLING
    assert '"sd_ranked.jsonl", "sd.done"' in inspect.getsource(step5_filter.run)
