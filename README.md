# job-agent

A personal job-search agent that does the tedious part well: it reads ~20,000 postings a day from
200+ companies' public job boards, keeps the handful that genuinely fit, and tracks every
application through to an outcome so the search improves week over week.

It is built around one constraint: **nothing on a resume that isn't true.** Tailoring draws only
from a fact bank of verified claims, and a separate check rejects any bullet it can't trace back to one.

## How it works

```
discover ─> filter ─> score ─> tailor ─> verify ─> fill form ─> human approves ─> submit ─> track
                                                                                      │
              weekly review: grade outcomes by segment ─> adjust targeting and scoring ─┘
```

| Stage | What it does |
|---|---|
| **Discover** | Polls Greenhouse, Lever and Ashby public board APIs in parallel (~10 s for 200+ companies) |
| **Filter** | Role type, location, freshness (72 h preferred, 7-day backfill), pay floor, visa-sponsorship and clearance language, seniority, repost detection, dedupe |
| **Score** | 0–100 with a reason for every point: requirements the fact bank covers, company tier, role type, seniority fit, pay, sponsorship history, plus weights learned from outcomes |
| **Pick** | Daily cap split across company tiers, with unused slots rolling down |
| **Track** | Every application's status history, time-to-apply, resume variant and the facts it used |
| **Grade** | Funnel and response rates by segment, with small samples flagged so noise isn't mistaken for signal |

Tailoring, verification and form filling are run by Claude in a scheduled session, using the
engine's output; submission always waits for human approval.

## Run it

```bash
pip install pyyaml pytest
export JOB_AGENT_DATA=/path/to/your/private/data   # profile/profile.yaml, profile/facts.yaml
python -m jobagent discover
python -m pytest -q
```

Your data folder is never read into this repo. `tests/fixtures/data` shows the expected shape with a
fake profile.

## Status

- [x] Discovery, filters, scoring, daily pick, tracker, grading (90 tests total)
- [x] Resume verifier (catches 16/16 planted false claims) and one-page PDF rendering
- [ ] Claude-driven tailoring per job
- [ ] Form filling against mock Greenhouse / Lever / Ashby forms
- [ ] Reply classification from email (read-only)
- [ ] Weekly review report
- [ ] Scheduled daily and weekly runs
