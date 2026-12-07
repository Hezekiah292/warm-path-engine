"""Step 4d takes every social interaction: investor tags in their own posts, X / Instagram / YouTube
interactions, and social interactions found via web search. Non-social people still skip 4d."""
from wpe.extract import post_tags
from wpe.steps.step2_source import social_category, social_direction
from wpe.steps.step3_sort import classify
from wpe.steps.step4d_social import needs_deeper

INV = {"name": "Holly Maloney", "firm": "GC", "linkedin": "https://www.linkedin.com/in/holly-maloney-7365847",
       "instagram": "hollsmaloney", "x_handle": "hollym"}


def person(*cats):
    return {"name": "Aniq Rahman", "evidence": [{"category": c, "record": {}} for c in cats]}


def test_1_investor_tags_them_in_her_own_linkedin_post():
    posts = {"data": {"items": [{"text": "I asked Aniq Rahman how...", "contentAnnotations": [
        {"type": "PROFILE_MENTION", "profileFirstName": "Aniq", "profileLastName": "Rahman",
         "profileUrl": "https://www.linkedin.com/in/aniqrahman"},
        {"type": "COMPANY_MENTION", "companyName": "Fabric"}]}]}}
    got = list(post_tags(posts))
    assert [(n, li) for n, li, _ in got] == [("Aniq Rahman", "https://www.linkedin.com/in/aniqrahman")]
    # investor tagged him + he commented on her post = two-way social -> step 4d
    p = person("linkedin_post_tags", "linkedin_post_comments")
    tier = classify(p, INV, set())[0]
    assert tier == 1 and needs_deeper(dict(p, tier=tier))


def test_2_x_instagram_youtube_are_social_with_a_direction():
    assert social_category("socials", "anyapi:/instagram.user_posts") == "instagram_tags_by_investor"
    assert social_category("socials", "anyapi:/instagram.tagged_posts") == "instagram_tagged_by_person"
    assert social_category("x", "litescrape:/x/user-posts") == "x_mentions_by_investor"
    assert social_category("youtube", "litescrape:/youtube/search") == "youtube_with_investor"
    assert social_category("web", "t") == "web"  # nothing else changes
    # she tagged him on Instagram + he tagged her on Instagram = two-way -> 4d
    p = person("instagram_tags_by_investor", "instagram_tagged_by_person")
    tier = classify(p, INV, set())[0]
    assert tier == 1 and needs_deeper(dict(p, tier=tier))
    # cross-platform: she mentioned him on X + he commented on her LinkedIn post
    p = person("x_mentions_by_investor", "linkedin_post_comments")
    assert classify(p, INV, set())[0] == 1


def test_3_web_finds_of_social_interactions_are_social_not_other():
    assert social_direction("https://www.instagram.com/hollsmaloney/p/abc", INV) == "web_social_by_investor"
    assert social_direction("https://x.com/aniq/status/1", INV) == "web_social_by_person"
    assert social_direction("https://www.linkedin.com/posts/holly-maloney-7365847_x-activity-1", INV) == \
        "web_social_by_investor"
    assert social_direction("https://www.fiercebiotech.com/x", INV) is None  # not social: unchanged
    p = person("web_social_by_investor", "web_social_by_person")
    tier = classify(p, INV, set())[0]
    assert tier == 1 and needs_deeper(dict(p, tier=tier))


def test_non_social_still_skips_4d():
    for cats in (("linkedin_recommendations",), ("web",), ("industry",), ("fundable_deal",)):
        p = person(*cats)
        assert not needs_deeper(dict(p, tier=classify(p, INV, set())[0]))
