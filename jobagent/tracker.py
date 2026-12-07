"""Application tracker and posting history, stored as JSON in the private data folder.

applications.json  key -> record (one per application, with a status history)
seen.json          "company|normalized title" -> list of {job_id, first_seen}  (repost detection)
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import Job

# Pipeline states, in funnel order. A record's furthest stage is what counts for grading.
STAGES = ["queued", "approved", "submitted", "response", "screen", "interview", "offer"]
TERMINAL = {"rejected", "ghosted", "skipped", "withdrawn", "manual_skipped"}
ALL_STATUSES = set(STAGES) | TERMINAL | {"manual"}
GHOST_DAYS = 21


def _now() -> datetime:
    return datetime.now(timezone.utc)


def norm_title(t: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t.lower())
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return " ".join(t.split())


class Tracker:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir) / "tracker"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.apps_path = self.dir / "applications.json"
        self.seen_path = self.dir / "seen.json"
        self.apps: dict[str, dict] = json.loads(self.apps_path.read_text()) if self.apps_path.exists() else {}
        self.seen: dict[str, list] = json.loads(self.seen_path.read_text()) if self.seen_path.exists() else {}

    def save(self) -> None:
        self.apps_path.write_text(json.dumps(self.apps, indent=1, sort_keys=True))
        self.seen_path.write_text(json.dumps(self.seen, indent=1, sort_keys=True))

    # ---------- history / dedupe ----------

    def note_seen(self, jobs: list[Job], now: datetime | None = None) -> None:
        now = now or _now()
        for j in jobs:
            k = f"{j.company}|{norm_title(j.title)}"
            ids = self.seen.setdefault(k, [])
            if not any(e["job_id"] == j.job_id for e in ids):
                ids.append({"job_id": j.job_id, "first_seen": now.isoformat()})

    def repost_count(self, job: Job, days: int = 90, now: datetime | None = None) -> int:
        now = now or _now()
        cutoff = now - timedelta(days=days)
        return sum(1 for e in self.seen.get(f"{job.company}|{norm_title(job.title)}", [])
                   if datetime.fromisoformat(e["first_seen"]) >= cutoff)

    def blocked(self, job: Job, dedupe_days: int = 90, per_company_week: int = 2,
                now: datetime | None = None) -> str | None:
        """Reason to skip because of earlier applications or reposting, else None."""
        now = now or _now()
        if job.key in self.apps:
            return "already in tracker"
        nt = norm_title(job.title)
        week = 0
        for r in self.apps.values():
            if r["company"] != job.company or r["status"] in ("skipped",):
                continue
            created = datetime.fromisoformat(r["created"])
            if norm_title(r["title"]) == nt and now - created < timedelta(days=dedupe_days):
                return f"applied to this role {(now - created).days}d ago"
            if now - created < timedelta(days=7):
                week += 1
        if week >= per_company_week:
            return f"{week} applications to {job.company} this week"
        if self.repost_count(job, now=now) >= 3:
            return "reposted 3+ times (likely stale)"
        return None

    # ---------- applications ----------

    def add(self, job: Job, status: str = "queued", **extra) -> dict:
        now = _now().isoformat()
        rec = {
            "key": job.key, "company": job.company, "title": job.title, "tier": job.tier, "ats": job.ats,
            "url": job.url, "apply_url": job.apply_url, "location": job.location,
            "posted_at": job.posted_at.isoformat() if job.posted_at else None,
            "score": job.score, "score_reasons": job.score_reasons,
            "role_type": extra.pop("role_type", None), "track": extra.pop("track", "A"),
            "resume_variant": None, "facts_used": [], "projects_used": [],
            "status": status, "history": [{"status": status, "at": now}], "notes": [],
            "created": now, **extra,
        }
        self.apps[job.key] = rec
        return rec

    def set_status(self, key: str, status: str, note: str | None = None, at: datetime | None = None) -> dict:
        if status not in ALL_STATUSES:
            raise ValueError(f"unknown status {status!r}; use one of {sorted(ALL_STATUSES)}")
        rec = self.apps[key]
        when = (at or _now()).isoformat()
        rec["status"] = status
        rec["history"].append({"status": status, "at": when})
        if status == "submitted":
            rec["submitted_at"] = when
            if rec.get("posted_at"):
                rec["hours_after_posting"] = round(
                    (datetime.fromisoformat(when) - datetime.fromisoformat(rec["posted_at"])).total_seconds() / 3600, 1)
        if note:
            rec["notes"].append({"at": when, "text": note})
        return rec

    def mark_ghosted(self, now: datetime | None = None) -> list[str]:
        now = now or _now()
        out = []
        for k, r in self.apps.items():
            if r["status"] == "submitted" and r.get("submitted_at") and \
                    now - datetime.fromisoformat(r["submitted_at"]) > timedelta(days=GHOST_DAYS):
                self.set_status(k, "ghosted", at=now)
                out.append(k)
        return out


# ---------- grading ----------

def furthest_stage(rec: dict) -> str:
    reached = [h["status"] for h in rec["history"] if h["status"] in STAGES]
    return max(reached, key=STAGES.index) if reached else "queued"


def funnel(apps: dict[str, dict]) -> dict[str, int]:
    """How many applications reached each stage (a screen also counts as a response, etc.)."""
    sent = [r for r in apps.values() if any(h["status"] == "submitted" for h in r["history"])]
    c = Counter()
    for r in sent:
        idx = STAGES.index(furthest_stage(r))
        for s in STAGES[2: idx + 1]:
            c[s] += 1
    return {s: c[s] for s in STAGES[2:]}


def segment(apps: dict[str, dict], field: str, min_n: int = 8) -> list[dict]:
    """Response and screen rates by a field (tier, role_type, ats, resume_variant, score band...).
    Rows with fewer than min_n submissions are flagged as too small to act on."""
    groups = defaultdict(list)
    for r in apps.values():
        if not any(h["status"] == "submitted" for h in r["history"]):
            continue
        if field == "score_band":
            v = f"{int(r['score'] // 10 * 10)}s"
        elif field == "hours_band":
            h = r.get("hours_after_posting")
            v = "unknown" if h is None else "<24h" if h < 24 else "24-48h" if h < 48 else "48h+"
        else:
            v = r.get(field) or "unknown"
        if isinstance(v, list):
            for x in v:
                groups[x].append(r)
        else:
            groups[v].append(r)
    rows = []
    for v, rs in groups.items():
        n = len(rs)
        resp = sum(STAGES.index(furthest_stage(r)) >= STAGES.index("response") for r in rs)
        scr = sum(STAGES.index(furthest_stage(r)) >= STAGES.index("screen") for r in rs)
        rows.append({"value": v, "sent": n, "responses": resp, "screens": scr,
                     "response_rate": round(resp / n, 3), "small_sample": n < min_n})
    return sorted(rows, key=lambda x: (-x["sent"], str(x["value"])))
