"""Fetch postings from public job board APIs and normalize them into Job objects.

All three APIs are public, read-only and need no login:
  Greenhouse  https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
  Lever       https://api.lever.co/v0/postings/{slug}?mode=json
  Ashby       https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true
"""
from __future__ import annotations

import html
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .models import Job

URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true",
}
UA = "job-agent/0.1 (personal job search tool)"


def fetch_json(url: str, timeout: int = 30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ---------- text helpers ----------

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\r\f\v]+")


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    s = html.unescape(s)            # Greenhouse double-escapes its HTML
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>", "\n", s)
    s = _TAG.sub(" ", s)
    s = html.unescape(s)
    s = _WS.sub(" ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


_MONEY = re.compile(r"\$\s?(\d{2,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?\s?[kK])")


def _money(tok: str) -> int:
    t = tok.replace(",", "").replace(" ", "").lower()
    return int(float(t[:-1]) * 1000) if t.endswith("k") else int(t)


def parse_salary(text: str) -> tuple[int | None, int | None]:
    """Find a yearly USD range like '$150,000 - $200,000' or '$150K–$200K'. Ignores hourly rates."""
    vals = [_money(m) for m in _MONEY.findall(text or "")]
    vals = [v for v in vals if 30_000 <= v <= 1_500_000]
    if not vals:
        return None, None
    return min(vals), max(vals)


def _iso(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


# ---------- normalizers ----------

def from_greenhouse(slug: str, data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs", []):
        desc = html_to_text(j.get("content"))
        lo, hi = parse_salary(desc)
        loc = (j.get("location") or {}).get("name", "") or ""
        jobs.append(Job(
            ats="greenhouse", company=slug, job_id=str(j["id"]), title=j.get("title", "").strip(),
            location=loc, url=j.get("absolute_url", ""), apply_url=j.get("absolute_url", ""),
            posted_at=_iso(j.get("first_published") or j.get("updated_at")),
            description=desc, remote="remote" in loc.lower(), salary_min=lo, salary_max=hi,
        ))
    return jobs


def from_lever(slug: str, data: list) -> list[Job]:
    jobs = []
    for j in data:
        parts = [j.get("descriptionPlain") or html_to_text(j.get("description"))]
        for lst in j.get("lists") or []:
            parts.append(lst.get("text", ""))
            parts.append(html_to_text(lst.get("content")))
        parts.append(j.get("additionalPlain") or html_to_text(j.get("additional")))
        desc = "\n".join(p for p in parts if p)
        sr = j.get("salaryRange") or {}
        if sr.get("min") and (sr.get("interval") in (None, "per-year-salary")) and sr.get("currency", "USD") == "USD":
            lo, hi = int(sr["min"]), int(sr.get("max") or sr["min"])
        else:
            lo, hi = parse_salary(desc)
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or [cats.get("location", "")]
        loc = "; ".join(l for l in locs if l)
        created = j.get("createdAt")
        jobs.append(Job(
            ats="lever", company=slug, job_id=j["id"], title=j.get("text", "").strip(), location=loc,
            url=j.get("hostedUrl", ""), apply_url=j.get("applyUrl", ""),
            posted_at=datetime.fromtimestamp(created / 1000, tz=timezone.utc) if created else None,
            description=desc, remote=(j.get("workplaceType") == "remote") or "remote" in loc.lower(),
            salary_min=lo, salary_max=hi,
        ))
    return jobs


def from_ashby(slug: str, data: dict) -> list[Job]:
    jobs = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        desc = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml"))
        lo = hi = None
        for c in ((j.get("compensation") or {}).get("summaryComponents") or []):
            if c.get("compensationType") == "Salary" and c.get("currencyCode") == "USD" and c.get("interval") == "1 YEAR":
                lo, hi = c.get("minValue"), c.get("maxValue")
        if lo is None:
            lo, hi = parse_salary(desc)
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        loc = "; ".join(l for l in locs if l)
        jobs.append(Job(
            ats="ashby", company=slug, job_id=j["id"], title=j.get("title", "").strip(), location=loc,
            url=j.get("jobUrl", ""), apply_url=j.get("applyUrl", ""), posted_at=_iso(j.get("publishedAt")),
            description=desc, remote=bool(j.get("isRemote")) or j.get("workplaceType") == "Remote",
            salary_min=lo, salary_max=hi,
        ))
    return jobs


NORMALIZERS = {"greenhouse": from_greenhouse, "lever": from_lever, "ashby": from_ashby}


def fetch_company(slug: str, ats: str, tier: str = "other") -> list[Job]:
    data = fetch_json(URLS[ats].format(slug=slug))
    jobs = NORMALIZERS[ats](slug, data)
    for j in jobs:
        j.tier = tier
    return jobs


def fetch_all(companies: list[dict], workers: int = 12) -> tuple[list[Job], dict[str, str]]:
    """companies: [{slug, ats, tier}]. Returns (jobs, errors by slug). One failing board never stops the run."""
    jobs: list[Job] = []
    errors: dict[str, str] = {}

    def one(c):
        try:
            return fetch_company(c["slug"], c["ats"], c.get("tier", "other")), None
        except Exception as e:  # noqa: BLE001 - report and continue
            return [], f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for c, (js, err) in zip(companies, ex.map(one, companies)):
            jobs.extend(js)
            if err:
                errors[c["slug"]] = err
    return jobs, errors


def probe(slug: str) -> list[tuple[str, int]]:
    """Which job systems host a board for this slug, and how many postings each has."""
    hits = []
    for ats in URLS:
        try:
            n = len(NORMALIZERS[ats](slug, fetch_json(URLS[ats].format(slug=slug), timeout=15)))
            if n:
                hits.append((ats, n))
        except Exception:  # noqa: BLE001
            pass
    return hits
