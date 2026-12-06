# Warm Path Engine

Maps warm paths (people with a personal relationship) to each target investor.
Written from scratch; no code from other repos.

## Run

```bash
pip install -r requirements.txt
MONID_API_KEY=... ANTHROPIC_API_KEY=... python -m wpe --client acme --investors investors.csv --intake intake.json
```

`investors.csv` needs `name`, `linkedin`, `fit` (plus `firm` and any field your tool inputs use).
`intake.json` may hold `warm_paths_per_target`, `cost_cap` (default 0.25), `total_budget`,
`budget_signed`, `bell_time`, `tools`, `free_tools_approved`. Anything missing is asked.

`tools` maps a category (`linkedin_profile`, `linkedin_posts`, `linkedin_comments`,
`linkedin_reactions`, `linkedin_post_comments`, `linkedin_replies`, `linkedin_mentions`
(≥3 `queries`), `linkedin_recommendations`, `reviews`, `web`, `x`, `socials`, `youtube`,
`linkedin_resolve`) to `{"tool", "price", "input", "max_pages"?, "for_each"?, "queries"?}`.
`input` is the Monid `{body, queryParams, pathParams}` with `{name}`, `{linkedin}`, `{firm}`,
`{page}`, `{query}`, `{item}`, `{person}` placeholders.

## Layout

| Step | Code | Process |
|---|---|---|
| 1 intake + fit sort | `wpe/steps/step1_intake.py` | leader |
| 2 pull everything | `wpe/steps/step2_source.py` | own process |
| 3 sort + LinkedIn resolution | `wpe/steps/step3_sort.py` | own process |
| 4 code ranks | `wpe/steps/step4_rank.py` | own process |
| 5 Opus final filter | `wpe/steps/step5_filter.py` | own process |
| 6 final question + delivery | `wpe/steps/step6_deliver.py` | leader |

Shared: `ledger.py` (credits, spend, dedupe, pause), `caller.py` (one call end to end),
`rawstore.py` (sealed raw replies), `codelock.py`, `monid.py`, `run.py` (session, bell, resume/restart).

## Tests and rule report (offline, fake Monid, $0)

```bash
python -m pytest -q tests
python scripts/rules_report.py
sh scripts/install_hooks.sh   # pre-commit secret check
```
