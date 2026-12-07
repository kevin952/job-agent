"""Hard filters. Each returns a reason string when a job should be dropped, else None.

Rules are deliberately conservative on the "drop" side for sponsorship and clearance (a wasted
application is cheap; an application that can never succeed wastes a daily slot) and permissive on
unknowns (missing salary, missing location detail).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .models import Job


@dataclass
class FilterConfig:
    max_age_hours: int = 72              # preferred window
    backfill_age_hours: int = 168        # allowed only to fill slots the preferred window leaves empty
    salary_floor: int = 120_000          # drop if the TOP of the posted range is below this
    max_years_required: int = 7          # drop if the posting's minimum years is above this
    needs_sponsorship: bool = True
    remote_us_ok: bool = True
    metros: dict[str, list[str]] = field(default_factory=lambda: {
        "chicago": ["chicago", "evanston"],
        "sf_bay": ["san francisco", "sf,", "bay area", "palo alto", "mountain view", "menlo park",
                   "san mateo", "redwood city", "sunnyvale", "san jose", "oakland", "berkeley",
                   "south san francisco", "foster city", "burlingame", "santa clara", "cupertino"],
        "nyc": ["new york", "nyc", "brooklyn", "manhattan"],
        "seattle": ["seattle", "bellevue", "redmond", "kirkland"],
    })


# ---------- role ----------

INCLUDE = re.compile(r"""(?ix)
    forward[\s-]deployed | \bFDE\b | deployment\s+(software\s+)?engineer | deployed\s+engineer
  | solutions?\s+engineer | customer\s+engineer | implementation\s+engineer | field\s+engineer
  | applied\s+ai\s+engineer | ai\s+engineer | llm | agent
  | backend | back[\s-]end | platform\s+engineer | infrastructure\s+engineer | full[\s-]?stack
  | (systems|integrations?|api|reliability|developer\s+success)\s+engineer | \bSRE\b
  | software\s+engineer | software\s+developer | product\s+engineer | member\s+of\s+technical\s+staff
""")

EXCLUDE = re.compile(r"""(?ix)
    \b(iot|embedded|firmware|hardware|rf\b|fpga|asic|plc|mechanical|electrical|robotics\s+hardware)
  | (?<!technical\s)\bstaff\b | \b(principal|distinguished|director|manager|head\s+of|vp\b|vice\s+president|chief)
  | \b(intern|internship|new\s+grad|university\s+grad|junior|apprentice|co-?op)\b
  | \b(sales\s+engineer|pre[\s-]?sales|account\s+executive|business\s+development)
  | \b(qa\b|quality\s+assurance|test\s+engineer|sdet|help\s*desk|it\s+support|technician)
  | \b(android|ios)\b
""")


ENGINEERING = re.compile(r"(?i)engineer|developer|\bSWE\b|\bSRE\b|\bFDE\b|technical\s+staff|\bMTS\b")
NON_ENGINEERING = re.compile(r"(?i)\b(analyst|specialist|strategist|recruiter|counsel|designer|writer|scientist|"
                            r"researcher|architect\s+sales|enablement|instructor|program\s+manager|operations)\b")


def role(job: Job, _cfg: FilterConfig) -> str | None:
    t = job.title
    if EXCLUDE.search(t):
        return f"role excluded: {EXCLUDE.search(t).group(0).strip().lower()}"
    if NON_ENGINEERING.search(t):
        return f"role excluded: {NON_ENGINEERING.search(t).group(0).lower()}"
    if not INCLUDE.search(t) or not ENGINEERING.search(t):
        return "role not targeted"
    return None


# ---------- location ----------

_NON_US = re.compile(r"(?i)\b(canada|toronto|vancouver|london|uk\b|united kingdom|ireland|dublin|germany|berlin|"
                     r"munich|france|paris|netherlands|amsterdam|spain|india|bangalore|bengaluru|singapore|"
                     r"japan|tokyo|korea|seoul|australia|sydney|brazil|mexico|poland|israel|tel aviv|emea|apac|latam)\b")
_REMOTE_US = re.compile(r"(?i)remote.{0,25}(us\b|u\.s\.|usa|united states|north america|americas)|"
                        r"(us|u\.s\.|usa|united states).{0,10}remote|^remote$|^remote\s*[-–(]")


def location(job: Job, cfg: FilterConfig) -> str | None:
    parts = [p.strip() for p in re.split(r";|\||/| or ", job.location or "") if p.strip()] or [""]
    for p in parts:
        low = p.lower()
        if _NON_US.search(p):
            continue
        if any(k in low for kws in cfg.metros.values() for k in kws):
            return None
        if cfg.remote_us_ok and (_REMOTE_US.search(p) or job.remote):
            return None
        if cfg.remote_us_ok and low in ("united states", "usa", "us", "anywhere in the us"):
            return None
    return f"location: {job.location or 'unknown'}"


# ---------- freshness ----------

def fresh(job: Job, cfg: FilterConfig, now: datetime | None = None) -> str | None:
    if job.posted_at is None:
        return "too old: no posting date"
    now = now or datetime.now(timezone.utc)
    age = now - job.posted_at
    if age > timedelta(hours=max(cfg.max_age_hours, cfg.backfill_age_hours)):
        return f"too old: posted {age.days}d ago"
    return None


def is_backfill(job: Job, cfg: FilterConfig, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    return job.posted_at is not None and now - job.posted_at > timedelta(hours=cfg.max_age_hours)


# ---------- pay ----------

def pay(job: Job, cfg: FilterConfig) -> str | None:
    if job.salary_max and job.salary_max < cfg.salary_floor:
        return f"pay: tops out at ${job.salary_max:,}"
    return None


# ---------- sponsorship / clearance ----------

SPONSOR_BLOCK = re.compile(r"""(?ix)
    (unable|not\s+able|will\s+not|won'?t|cannot|can\s*not|do(es)?\s+not|are\s+not\s+able)\s+(to\s+)?(provide\s+|offer\s+)?
        (visa\s+|immigration\s+|employment\s+)?sponsor
  | no\s+(visa\s+|immigration\s+)?sponsorship
  | (without|not\s+require)\s+(the\s+need\s+for\s+)?(current\s+or\s+future\s+|now\s+or\s+in\s+the\s+future\s+)?
        (visa\s+|employer\s+|employment\s+|immigration\s+)?sponsorship
  | sponsorship\s+(is\s+)?not\s+(available|offered|provided)
  | (u\.?s\.?|united\s+states)\s+citizen(ship)?\s+(is\s+)?(required|only)
  | must\s+be\s+a\s+(u\.?s\.?|united\s+states)\s+citizen
  | (active|current|existing)\s+(security\s+)?clearance
  | (ability|able|eligib\w*)\s+to\s+(obtain|get|hold|maintain)\s+(and\s+maintain\s+)?(a\s+)?(u\.?s\.?\s+)?(government\s+|security\s+)?clearance
  | (secret|top\s+secret|ts/sci|ts\s*/\s*sci)\s+clearance
  | \bitar\b | \bu\.?s\.?\s+persons?\b
""")


def sponsorship(job: Job, cfg: FilterConfig) -> str | None:
    if not cfg.needs_sponsorship:
        return None
    m = SPONSOR_BLOCK.search(job.description or "")
    if m:
        return f"sponsorship/clearance: \"{' '.join(m.group(0).split())[:60]}\""
    return None


# ---------- seniority ----------

_YEARS = re.compile(r"(?i)(\d{1,2})\s*\+?\s*(?:-\s*\d{1,2}\s*)?(?:\+\s*)?years?(?:'|’)?\s+(?:of\s+)?(?:\w+\s+){0,4}?(?:experience|exp\b)")


def min_years(text: str) -> int | None:
    found = [int(n) for n in _YEARS.findall(text or "") if 0 < int(n) < 30]
    return min(found) if found else None


def seniority(job: Job, cfg: FilterConfig) -> str | None:
    y = min_years(job.description)
    if y is not None and y > cfg.max_years_required:
        return f"seniority: asks for {y}+ years"
    return None


ALL = [role, location, fresh, pay, sponsorship, seniority]


def apply(jobs: list[Job], cfg: FilterConfig, now: datetime | None = None) -> tuple[list[Job], list[Job]]:
    """Run every filter; a job is kept only if none fires. All reasons are recorded for the run log."""
    kept, dropped = [], []
    for j in jobs:
        j.rejected_by = []
        for f in ALL:
            r = f(j, cfg, now) if f is fresh else f(j, cfg)
            if r:
                j.rejected_by.append(r)
                if f in (role, fresh):   # cheap, decisive: skip the rest
                    break
        (dropped if j.rejected_by else kept).append(j)
    return kept, dropped
