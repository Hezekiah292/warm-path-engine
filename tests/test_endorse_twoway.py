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
    assert ("Roberto Ricci", None, "endorsement", "Endorsed by Roberto Ricci who is highly skilled at this") in got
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
