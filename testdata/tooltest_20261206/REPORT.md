# Tool test, 6 Dec 2026, through the engine only

Every Monid request was made by engine code (`wpe/tooltest.py`, `wpe/caller.py`, `wpe/monid.py`). No agent called Monid.
Budget signed by the user: $0.25 hard stop. **Actual spend: $0.02017** (sum of `cost.value` in all 16 saved replies; the 12 inspects are free).
Every raw reply is in `raw/` (`run-<runId>.json` = each reply verbatim, empty ones included), sealed in `raw_manifest.jsonl` (0 broken).

| Item | Result |
|---|---|
| 1. apify full profile: names endorsers / recommendation writers | **FALSE** |
| 2. socials: names found per call | **TRUE for the 3 calls made; 4 tools not called (no investor known on the site / endpoint missing)** |
| 3. reviews name the investor or a linked person | **FALSE** |
| 4. re-asking 10 saved calls costs $0 and posts nothing | **TRUE** |

## 1. apify:/harvestapi/linkedin-profile-search-by-name (Full, maxItems 1, strictSearch, currentCompanies)
| Investor | Reply | Cost |
|---|---|---|
| Paul Grossinger | **Wrong person**: `linkedinUrl` = linkedin.com/in/paul-grossinger-645446312 (ours: paul-grossinger-41b82825). `sectionTotals`: skills 0, receivedRecommendations 0. | $0.008 |
| Dima Kuzmin | Right person (kuzmindmitry). `skills` 34; `skills[].endorsements` = counts only ("72 endorsements"); `skills[].positions` names only 2 endorsers, partly: "Endorsed by Antonio A. who is highly skilled at this", "Endorsed by Eugeny Kuznetsov and 1 other…"; the rest "Endorsed by 2 colleagues at 4BIO Capital". `receivedRecommendations` = [] (sectionTotals 0). `givenRecommendations` names the people **he** recommended: Dmitry Mordvintsev, Sergei Filkin (with `givenToLink`). | $0.008 |

Endorsers: FALSE (only the 1–2 "highly skilled" endorsers per skill are named, the rest are counts). Recommendation writers: not shown (0 received for both); given recommendations do name the other person and link them.

## 2. Socials (only investors known to be on the site, from page titles in the raw data)
| Tool | Investor / handle | Names found (engine extractor) | Cost |
|---|---|---|---|
| litescrape:/bluesky/posts | Shahram Seyedin-Noor / shahramsn.bsky.social | 0 besides himself (`posts[].text` are shared articles) | $0.00015 |
| anyapi:/instagram.user_posts | Holly Maloney / hollsmaloney | 23 besides her, incl. brands and hotels; people e.g. Jill Maloney, Jess Fiaschetti, Kevin Cimo (from `posts[].coauthors`, `taggedUsers`, captions) | $0.00051 |
| anyapi:/instagram.user_posts | Andrej Petrus / a_petrvs | 11 besides him, e.g. Boris Benedikovic, Jerguš Lejko, Marek Mihók, Tomas Scavnicky | $0.00051 |
| litescrape:/substack/posts | — | not called: `inspect` 404, endpoint does not exist | $0 |
| litescrape:/facebook/page-posts, /tiktok/profile-videos; anyapi:/threads.user_posts, /reddit.user_posts | — | not called: no Meridius investor is known to be on these sites in the raw data | $0 |

## 3. Reviews of a company the investor leads (from profile positions; domain only where the raw data states it)
| Tool | Company | Reply | Cost |
|---|---|---|---|
| trustpilot:/get_company_reviews | Gaingels (gaingels.com), 4BIO Capital (4biocapital.com) | `output: null` (Paul's empty first reply + a second after a 429 poll; Dima's after a 429 poll) | $0 |
| dataforseo:/trustpilot/reviews | same | `items_count: 0`, `items: null`, `reviews_count: null` | $0.0015 each |
| dataforseo:/google-business/reviews | "Gaingels" (New York), "4BIO Capital" (London) | first try 400: location + language required; with them `output: null` ×3 each (empty, left) | $0 |

No review names the investor or a linked person: there are no reviews for these companies.

## 4. Offline: saved replies answer exact calls
`all_calls.jsonl.gz` loaded as saved replies (6,780 `tinyfish:/search` replies whose input is stated in the reply: `{"queryParams": {"query": <output.query>}}`; the file keeps no inputs, so other replies cannot be re-asked exactly). 10 of those calls re-asked through the engine Caller with a transport that fails on any post: **10 answered, 0 posted, $0.00**.

## Engine fixes from this test
- A 429 "Retry after Ns" on poll or post now waits and retries (was: the call was given up). A rate-limited post creates no run, so it is not a second post.
- A reply recovered by run ID now has its cost counted (spend log + ledger); $0.0015 was missed.
- Every reply is saved verbatim (`raw/run-<runId>.json`), empty replies included.
