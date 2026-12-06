"""Endorsements/recommendations: named, with the words said, warm, never screened out.
Posts give no names: they lead to comments, then replies; two-way = investor replied in the thread."""
from wpe.extract import comment_reply_url, comments_of, endorsements, post_urls
from wpe.steps.step2_source import is_chained
from wpe.steps.step5_filter import apply_decisions


def test_endorsers_and_recommendations_named_with_words():
    out = {"skills": [{"name": "Start-ups", "endorsements": "29 endorsements",
                       "positions": ["Endorsed by Roberto Ricci who is highly skilled at this"]},
                      {"name": "M&A", "endorsements": "19 endorsements",
                       "positions": ["Endorsed by 2 colleagues at ZAKA VC"]}],
           "givenRecommendations": [{"givenTo": "Dmitry M", "givenToLink": "https://www.linkedin.com/in/dm",
                                     "description": "I worked under Dmitry for a year"}],
           "receivedRecommendations": [{"author": {"name": "Ann Lee", "linkedinUrl": "linkedin.com/in/annlee"},
                                        "text": "Andrej is a great partner"}]}
    got = {(n, li, r["kind"], r.get("text")) for n, li, r in endorsements(out)}
    assert not any(k == "endorsement" for _, _, k, _ in got)  # endorsements are not taken
    assert ("Dmitry M", "https://www.linkedin.com/in/dm", "recommendation_given", "I worked under Dmitry for a year") in got
    assert ("Ann Lee", "https://www.linkedin.com/in/annlee", "recommendation_received", "Andrej is a great partner") in got
    assert not any("colleague" in n for n, *_ in got)  # a count is not a person


def test_job_positions_are_not_endorsers():
    out = {"positions": [{"name": "Partner", "company": "ZAKA"}]}
    assert list(endorsements(out)) == []


def test_warm_no_screen_never_dropped_by_final_step():
    ppl = [{"key": "a", "name": "E", "linkedin": "x", "tier": 2, "evidence": [{"warm_no_screen": True}]},
           {"key": "b", "name": "F", "linkedin": "y", "tier": 6, "evidence": [{}]}]
    keep, inv_only, dropped = apply_decisions(ppl, {"decisions": [
        {"key": "a", "decision": "drop", "reason": "no_two_way_sign"},
        {"key": "b", "decision": "drop", "reason": "no_two_way_sign"}]})
    assert [p["key"] for p in keep] == ["a"] and [p["key"] for p in dropped] == ["b"]


def test_comment_link_gets_dash_urn_from_its_own_ids():
    u = ("https://www.linkedin.com/feed/update/urn:li:activity:7534501443056345088?commentUrn=urn%3Ali%3Acomment%3A"
         "(activity%3A7534501443056345088%2C7534581927559827456)")
    assert comment_reply_url(u).endswith(
        "&dashCommentUrn=urn%3Ali%3Afsd_comment%3A%287534581927559827456%2Curn%3Ali%3Aactivity%3A7534501443056345088%29")
    assert comment_reply_url("https://www.linkedin.com/feed/update/x") is None


def test_posts_give_links_not_names_and_comments_carry_reply_counts():
    posts = {"data": {"items": [{"url": "https://www.linkedin.com/posts/a-activity-1", "text": "Thanks John Smith",
                                 "engagement": {"comments": 3}}]}}
    assert post_urls(posts) == [("https://www.linkedin.com/posts/a-activity-1", 3)]
    cm = {"data": {"items": [{"actor": {"name": "Hubert Hu", "linkedinUrl": "https://www.linkedin.com/in/hh"},
                              "commentary": "great", "url": "u", "engagement": {"comments": 1}}]}}
    assert list(comments_of(cm)) == [{"name": "Hubert Hu", "linkedin": "https://www.linkedin.com/in/hh",
                                      "text": "great", "url": "u", "replies": 1}]
    assert is_chained({"input": {"body": {"url": "{post_url}"}}})
    assert not is_chained({"input": {"body": {"url": "{linkedin}"}}})


def test_two_way_across_different_posts_and_one_way_does_not_qualify():
    from wpe.steps.step3_sort import classify, qualifies
    inv = {"name": "Ivy", "firm": "Acme"}
    # Ivy commented on Pat's post (activity) and Pat commented on a different post of Ivy's
    pat = {"name": "Pat", "evidence": [
        {"category": "linkedin_comments", "record": {"post_url": "pat-post-1", "text": "great work"}},
        {"category": "linkedin_post_comments", "record": {"post_url": "ivy-post-7", "comment": "thanks Ivy"}}]}
    tier, _, _ = classify(pat, inv, set())
    assert tier == 1 and qualifies(pat, tier)
    # only Pat commenting on Ivy's post: one-way, does not qualify
    one = {"name": "Pat", "evidence": [{"category": "linkedin_post_comments", "record": {"comment": "nice"}}]}
    tier, _, _ = classify(one, inv, set())
    assert not qualifies(one, tier)
    # only Ivy reacting to their post: one-way, does not qualify
    react = {"name": "Q", "evidence": [{"category": "linkedin_reactions", "record": {}}]}
    assert not qualifies(react, classify(react, inv, set())[0])
    # one-way social plus a non-social source (e.g. a recommendation) still qualifies on that source
    rec = {"name": "R", "evidence": [{"category": "linkedin_post_comments", "record": {}},
                                     {"category": "linkedin_recommendations", "record": {"text": "recommend"}}]}
    assert qualifies(rec, classify(rec, inv, set())[0])
