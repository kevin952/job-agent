from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime


@dataclass
class Job:
    """One job posting, normalized across Greenhouse, Lever and Ashby."""

    ats: str                      # greenhouse | lever | ashby
    company: str                  # board slug
    job_id: str
    title: str
    location: str
    url: str                      # posting page
    apply_url: str                # application form
    posted_at: datetime | None    # first published (not "last edited")
    description: str              # plain text
    remote: bool = False
    salary_min: int | None = None  # USD per year
    salary_max: int | None = None
    tier: str = "other"           # tech | healthcare | other
    # filled in by filters / scoring
    rejected_by: list[str] = field(default_factory=list)
    score: float = 0.0
    score_reasons: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.ats}:{self.company}:{self.job_id}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["posted_at"] = self.posted_at.isoformat() if self.posted_at else None
        d["key"] = self.key
        return d
