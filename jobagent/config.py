"""Load the engine's public config (company list) and the private profile + fact bank.

The private data folder is found via $JOB_AGENT_DATA, defaulting to ../job-agent-data next to this repo.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .filters import FilterConfig
from .score import VOCAB, ScoreConfig

REPO = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    return Path(os.environ.get("JOB_AGENT_DATA", REPO.parent / "job-agent-data")).resolve()


def load_companies(path: Path | None = None) -> list[dict]:
    raw = yaml.safe_load((path or REPO / "data" / "companies.yaml").read_text())
    out = []
    for tier, entries in raw.items():
        for e in entries or []:
            out.append({**e, "tier": tier})
    return out


@dataclass
class Settings:
    filters: FilterConfig
    scoring: ScoreConfig
    daily_cap: int
    min_score: float
    shares: dict[str, float]
    dedupe_days: int
    profile: dict
    facts: dict


def candidate_terms(facts: dict) -> set[str]:
    """Vocabulary terms the fact bank backs up. Only verified/projection facts and production skills count;
    `academic_only` skills (e.g. Kubernetes) are deliberately excluded."""
    texts = [f["text"] for f in facts.get("facts", []) if f.get("status") in ("verified", "projection")]
    texts += [" ".join(f.get("tags", [])) for f in facts.get("facts", []) if f.get("status") in ("verified", "projection")]
    for k, v in (facts.get("skills") or {}).items():
        if k in ("academic_only", "publications"):
            continue
        if isinstance(v, list):
            texts += [str(x) for x in v]
    blob = " ".join(texts).lower()
    have = {t for t in VOCAB if re.search(r"(?<![\w+#])" + re.escape(t) + r"(?![\w+#])", blob)}
    # Things the facts show in other words.
    synonyms = {"postgres": "postgresql", "llms": "llm", "customers": "customer", "customer-facing": "customer",
                "on-site": "go-live", "deployments": "rollout", "integrations": "integration", "hospital": "health system",
                "production": "rollout", "debugging": "root cause", "agents": "claude code", "evals": "eval"}
    for term, evidence in synonyms.items():
        if evidence in blob:
            have.add(term)
    # "go" only counts if Go is listed as a language (otherwise "go-live" would match).
    if "go" not in [str(x).lower() for x in (facts.get("skills") or {}).get("languages", [])]:
        have -= {"go", "golang"}
    blocked = {s.lower() for s in (facts.get("skills") or {}).get("academic_only", [])}
    return have - blocked


def load_settings(ddir: Path | None = None) -> Settings:
    ddir = ddir or data_dir()
    profile = yaml.safe_load((ddir / "profile" / "profile.yaml").read_text())
    facts = yaml.safe_load((ddir / "profile" / "facts.yaml").read_text())
    jf = profile.get("job_filters", {})
    comp = profile.get("targeting", {}).get("compensation", {})
    tiers = profile.get("targeting", {}).get("company_tiers", {})
    shares = {t: float(v.get("share", 0)) for t, v in tiers.items()} or {"tech": .7, "healthcare": .2, "other": .1}
    learned_path = ddir / "tracker" / "learned_weights.yaml"
    learned = yaml.safe_load(learned_path.read_text()) if learned_path.exists() else {}
    fc = FilterConfig(
        max_age_hours=int(jf.get("max_posting_age_hours", 72)),
        salary_floor=int(comp.get("floor_total_usd", 120_000)),
        needs_sponsorship=bool(profile.get("work_authorization", {}).get("needs_sponsorship", True)),
    )
    terms = candidate_terms(facts)
    if str(profile.get("application_answers", {}).get("willing_to_travel", "")).lower().startswith("yes"):
        terms.add("travel")
    sc = ScoreConfig(candidate_terms=terms,
                     pay_target=int(comp.get("target_total_usd", 200_000)),
                     learned=learned or {})
    return Settings(filters=fc, scoring=sc, daily_cap=int(jf.get("daily_application_cap", 10)),
                    min_score=float(jf.get("min_fit_score", 70)), shares=shares,
                    dedupe_days=int(jf.get("dedupe_window_days", 90)), profile=profile, facts=facts)
