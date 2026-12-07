"""Heuristic pre-score (0-100) with a reason for every point.

This is a fast first pass so the daily run only spends LLM effort on the best candidates. The
Claude session then re-reads the top jobs against the fact bank and can adjust the requirements
part, writing down why.

Weights (from the plan):
  35 requirements covered   20 company tier   15 role type   10 seniority fit
  10 pay vs target           5 H-1B history     5 learned (set by weekly review)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .filters import min_years
from .models import Job

ROLE_TYPES = [  # (name, pattern, points) - first match wins
    ("fde", r"forward[\s-]deployed|\bFDE\b|deployed\s+engineer", 15),
    ("deployment", r"deployment|solutions?\s+engineer|customer\s+engineer|implementation|field\s+engineer", 12),
    ("ai", r"\bai\b|llm|agent|machine\s+learning|\bml\b", 11),
    ("backend", r"backend|back[\s-]end|platform|infrastructure|distributed|systems", 10),
    ("swe", r"software|full[\s-]?stack|product\s+engineer|technical\s+staff|developer", 7),
]
TIER_POINTS = {"tech": 20, "healthcare": 12, "other": 5}

# Requirement vocabulary: terms worth checking in a posting. Matched case-insensitively on word edges.
VOCAB = [
    "python", "c++", "c#", "javascript", "typescript", "golang", "java", "rust", "sql", "scala", "kotlin",
    "django", "flask", "fastapi", "react", "node", "electron", "rest", "graphql", "grpc", "websockets", "mqtt",
    "postgresql", "postgres", "mysql", "redis", "kafka", "spark", "airflow", "dbt", "snowflake",
    "aws", "azure", "gcp", "docker", "kubernetes", "terraform", "linux", "ci/cd",
    "datadog", "grafana", "prometheus", "observability",
    "llm", "llms", "rag", "langchain", "pytorch", "tensorflow", "embeddings", "vector", "agents", "evals", "prompt",
    "customer-facing", "customers", "on-site", "travel", "integration", "integrations", "deployments",
    "healthcare", "hospital", "clinical", "hipaa", "ehr", "epic", "hl7", "fhir",
    "networking", "debugging", "reliability", "production",
]


@dataclass
class ScoreConfig:
    candidate_terms: set[str] = field(default_factory=set)   # what the fact bank can back up
    pay_target: int = 200_000
    h1b_companies: dict[str, bool] = field(default_factory=dict)  # slug -> known sponsor?
    learned: dict[str, float] = field(default_factory=dict)       # e.g. {"role:fde": 3, "tier:healthcare": -2}


def _terms_in(text: str) -> set[str]:
    low = text.lower()
    return {t for t in VOCAB if re.search(r"(?<![\w+#])" + re.escape(t) + r"(?![\w+#])", low)}


def role_type(title: str) -> tuple[str, int]:
    for name, pat, pts in ROLE_TYPES:
        if re.search(pat, title, re.I):
            return name, pts
    return "other", 4


def score(job: Job, cfg: ScoreConfig) -> Job:
    reasons, total = [], 0.0

    asked = _terms_in(job.title + "\n" + job.description)
    if asked:
        have = asked & cfg.candidate_terms
        pts = 35 * len(have) / len(asked)
        missing = sorted(asked - have)[:5]
        reasons.append(f"requirements {len(have)}/{len(asked)}" + (f" (missing: {', '.join(missing)})" if missing else ""))
    else:
        pts = 20
        reasons.append("requirements: none recognised")
    total += pts

    total += TIER_POINTS.get(job.tier, 5)
    reasons.append(f"tier {job.tier}")

    rname, rpts = role_type(job.title)
    total += rpts
    reasons.append(f"role {rname}")

    y = min_years(job.description)
    if y is None:
        total += 6
    elif 3 <= y <= 6:
        total += 10
        reasons.append(f"{y}+ yrs fits")
    elif y < 3:
        total += 7
    else:
        total += 3
        reasons.append(f"{y}+ yrs is a stretch")

    if job.salary_max:
        if job.salary_max >= cfg.pay_target:
            total += 10
            reasons.append(f"pay to ${job.salary_max // 1000}K")
        elif job.salary_max >= 160_000:
            total += 7
        else:
            total += 4
            reasons.append(f"pay tops at ${job.salary_max // 1000}K")
    else:
        total += 5

    sponsor = cfg.h1b_companies.get(job.company)
    total += 5 if sponsor else 0 if sponsor is False else 2.5

    learned = cfg.learned.get(f"role:{rname}", 0) + cfg.learned.get(f"tier:{job.tier}", 0) + cfg.learned.get(f"company:{job.company}", 0)
    if learned:
        total += max(-5, min(5, learned))
        reasons.append(f"learned {learned:+g}")

    job.score = round(max(0, min(100, total)), 1)
    job.score_reasons = reasons
    return job


BACKFILL_PENALTY = 10   # ranking-only penalty for postings older than the preferred window


def pick_daily(jobs: list[Job], cap: int, shares: dict[str, float], min_score: float,
               backfill: set[str] | None = None) -> list[Job]:
    """Best jobs per tier by share; unused slots roll down to the next tier, then to anyone left.
    Postings older than the preferred window (keys in `backfill`) rank 10 points lower, so a fresh
    job wins a close call but a much better older one still gets in."""
    backfill = backfill or set()
    eligible = [j for j in jobs if j.score >= min_score]
    rank = {j.key: j.score - (BACKFILL_PENALTY if j.key in backfill else 0) for j in eligible}
    return _pick(eligible, cap, shares, rank)


def _pick(jobs: list[Job], cap: int, shares: dict[str, float], rank: dict[str, float]) -> list[Job]:
    pool = sorted(jobs, key=lambda j: -rank[j.key])
    by_tier = {t: [j for j in pool if j.tier == t] for t in shares}
    picked: list[Job] = []
    carry = 0
    for tier, share in shares.items():
        want = round(cap * share) + carry
        take = by_tier.get(tier, [])[:want]
        picked += take
        carry = want - len(take)
    rest = [j for j in pool if j not in picked]
    picked += rest[: max(0, cap - len(picked))]
    return sorted(picked, key=lambda j: -rank[j.key])[:cap]
