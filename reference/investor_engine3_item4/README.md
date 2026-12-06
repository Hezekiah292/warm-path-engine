Reference for item 4 only (user, 6 Dec): build the approval lock and the 600-calls-in-flight guard the way the investor sourcing engine (engine3, commit e3d902e+) does.

- guard.py: 600 platform-wide in-flight credits (first calling step gets all 600, then the step with most calls waiting), spend, stop rule, same-call reuse, BLOCKED re-post.
- proc.py / supervisor.py: each step its own OS process; code-hash check on every item; changed code refused without the user's Approve (only the user's pop-up answer writes an approval).
- monid.py: POST /v1/run, poll /v1/runs/<id>, own thread pool of 1,200 (no hidden ~32 cap), Retry-After per endpoint.
- core.py: append-only sealed logs, read by "\n" only.
