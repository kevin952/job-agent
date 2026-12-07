import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jobagent import boards, filters
from jobagent.config import candidate_terms, load_settings
from jobagent.models import Job
from jobagent.score import ScoreConfig, pick_daily, role_type, score
from jobagent.tracker import Tracker, funnel, segment

FX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
CFG = filters.FilterConfig()


def job(title="Forward Deployed Engineer", location="San Francisco, CA", hours=10, desc="", tier="tech",
        company="acme", jid="1", smax=None, remote=False):
    return Job(ats="ashby", company=company, job_id=jid, title=title, location=location, url="u", apply_url="a",
               posted_at=NOW - timedelta(hours=hours), description=desc, remote=remote, salary_max=smax, tier=tier)


# ---------------- normalizers (real API samples) ----------------

def test_greenhouse_fixture():
    js = boards.from_greenhouse("scaleai", json.loads((FX / "greenhouse_scaleai.json").read_text()))
    assert len(js) == 6 and all(j.title and j.posted_at and j.url for j in js)
    assert "<" not in js[0].description  # HTML stripped


def test_lever_fixture():
    js = boards.from_lever("palantir", json.loads((FX / "lever_palantir.json").read_text()))
    assert len(js) == 6 and all(j.apply_url.endswith("/apply") for j in js)


def test_ashby_fixture_salary():
    js = boards.from_ashby("sierra", json.loads((FX / "ashby_sierra.json").read_text()))
    assert js[0].salary_min == 230000 and js[0].salary_max == 240000


@pytest.mark.parametrize("text,expected", [
    ("The base salary range is $150,000 - $200,000 per year.", (150000, 200000)),
    ("Pay: $165K – $210K + equity", (165000, 210000)),
    ("$45 - $60 per hour", (None, None)),
    ("No salary listed", (None, None)),
])
def test_parse_salary(text, expected):
    assert boards.parse_salary(text) == expected


# ---------------- role ----------------

@pytest.mark.parametrize("title", [
    "Forward Deployed Engineer", "Forward-Deployed Software Engineer, Healthcare", "Senior Backend Engineer",
    "Solutions Engineer", "Software Engineer, Platform", "Customer Engineer", "AI Engineer", "Member of Technical Staff",
    "Systems Engineer, Fleet Infrastructure", "Integration Engineer",
])
def test_role_kept(title):
    assert filters.role(job(title=title), CFG) is None


@pytest.mark.parametrize("title", [
    "Embedded Software Engineer", "Firmware Engineer", "IoT Platform Engineer", "Staff Software Engineer",
    "Engineering Manager, Platform", "Software Engineer Intern", "Sales Engineer", "Account Executive",
    "Learning Specialist, Forward-Deployed Engineering", "Risk Analyst, Agentic Systems", "iOS Engineer",
    "Product Designer", "Recruiter",
])
def test_role_dropped(title):
    assert filters.role(job(title=title), CFG)


# ---------------- location ----------------

@pytest.mark.parametrize("loc,remote", [
    ("San Francisco, CA", False), ("New York, NY", False), ("Chicago, IL", False), ("Bellevue, WA", False),
    ("Remote - US", False), ("Remote (United States)", False), ("Toronto; New York", False),
    ("Remote", True), ("United States", False),
])
def test_location_kept(loc, remote):
    assert filters.location(job(location=loc, remote=remote), CFG) is None


@pytest.mark.parametrize("loc,remote", [
    ("London, UK", False), ("Austin, TX", False), ("Remote - Canada", True), ("Bengaluru, India", False), ("", False),
])
def test_location_dropped(loc, remote):
    assert filters.location(job(location=loc, remote=remote), CFG)


# ---------------- freshness, pay, seniority ----------------

def test_fresh_and_backfill():
    assert filters.fresh(job(hours=10), CFG, NOW) is None
    assert filters.fresh(job(hours=100), CFG, NOW) is None          # inside 7-day backfill window
    assert filters.is_backfill(job(hours=100), CFG, NOW)
    assert filters.fresh(job(hours=200), CFG, NOW)                   # beyond 7 days


def test_pay_floor():
    assert filters.pay(job(smax=110_000), CFG)
    assert filters.pay(job(smax=150_000), CFG) is None
    assert filters.pay(job(smax=None), CFG) is None                  # unknown pay allowed


def test_seniority():
    assert filters.seniority(job(desc="8+ years of experience building systems"), CFG)
    assert filters.seniority(job(desc="4+ years of professional software experience"), CFG) is None


# ---------------- sponsorship (the costly one to get wrong) ----------------

@pytest.mark.parametrize("text", [
    "We are unable to sponsor visas for this role.",
    "This company will not sponsor employment visas.",
    "Candidates must be authorized to work in the US without the need for current or future sponsorship.",
    "No visa sponsorship is available.",
    "Must be a U.S. citizen.",
    "Applicants must be able to obtain and maintain a security clearance.",
    "Active Secret clearance required.",
    "This position requires access to ITAR-controlled data.",
    "Sponsorship is not available for this position.",
])
def test_sponsorship_blocked(text):
    assert filters.sponsorship(job(desc=text), CFG)


@pytest.mark.parametrize("text", [
    "We sponsor visas and support H-1B transfers.",
    "You must be eligible to work in the United States.",
    "Our customers include US federal agencies.",
])
def test_sponsorship_ok(text):
    assert filters.sponsorship(job(desc=text), CFG) is None


# ---------------- scoring ----------------

def test_candidate_terms_respect_fact_status():
    import yaml
    facts = yaml.safe_load((FX / "data/profile/facts.yaml").read_text())
    t = candidate_terms(facts)
    assert {"python", "django", "aws", "postgresql"} <= t
    assert "kubernetes" not in t          # academic only
    assert "rust" not in t                # needs_review fact
    assert "go" not in t and "golang" not in t   # "go-lives" must not count as Go


def test_role_type_order():
    assert role_type("Forward Deployed Engineer")[0] == "fde"
    assert role_type("Solutions Engineer")[0] == "deployment"
    assert role_type("Senior Backend Engineer")[0] == "backend"


def test_score_prefers_tech_and_fde():
    sc = ScoreConfig(candidate_terms={"python"})
    a = score(job(title="Forward Deployed Engineer", tier="tech", desc="python"), sc)
    b = score(job(title="Software Engineer", tier="healthcare", desc="python", jid="2"), sc)
    assert a.score > b.score and a.score_reasons


def test_pick_daily_tiers_rollover_and_backfill():
    jobs = []
    for i in range(10):
        jobs.append(job(jid=f"t{i}", tier="tech"))
    for i in range(3):
        jobs.append(job(jid=f"h{i}", tier="healthcare"))
    for j in jobs:
        j.score = 80
    picked = pick_daily(jobs, 10, {"tech": .7, "healthcare": .2, "other": .1}, 70)
    tiers = [j.tier for j in picked]
    assert len(picked) == 10 and tiers.count("healthcare") == 2    # healthcare gets its 20%
    # the empty "other" slot goes to the best remaining job (here: tech, by order)

    old, new = job(jid="old"), job(jid="new")
    old.score, new.score = 85, 80
    assert pick_daily([old, new], 1, {"tech": 1}, 70, backfill={old.key})[0].job_id == "new"   # 85-10 < 80
    old.score = 95
    assert pick_daily([old, new], 1, {"tech": 1}, 70, backfill={old.key})[0].job_id == "old"   # much better wins


def test_min_score():
    j = job()
    j.score = 60
    assert pick_daily([j], 5, {"tech": 1}, 70) == []


# ---------------- tracker ----------------

def test_tracker_dedupe_and_repost(tmp_path):
    tr = Tracker(tmp_path)
    j = job(jid="1")
    tr.add(j)
    assert tr.blocked(j) == "already in tracker"
    assert "applied to this role" in tr.blocked(job(jid="2"))                 # same title, new id
    j3 = job(jid="3", title="Backend Engineer")
    j4 = job(jid="4", title="Platform Engineer")
    tr.add(j3)
    assert "this week" in tr.blocked(j4)                                      # 2 per company per week

    tr2 = Tracker(tmp_path / "b")
    for i in range(3):
        tr2.note_seen([job(company="zz", jid=f"r{i}", title="Solutions Engineer")])
    assert "reposted" in tr2.blocked(job(company="zz", jid="r9", title="Solutions Engineer"))


def test_tracker_funnel_segments_and_ghosting(tmp_path):
    tr = Tracker(tmp_path)
    for i, end in enumerate(["submitted", "response", "screen", "rejected"]):
        j = job(jid=str(i), company=f"c{i}")
        tr.add(j, role_type="fde")
        tr.set_status(j.key, "submitted", at=NOW - timedelta(days=30))
        if end == "screen":
            tr.set_status(j.key, "response")
        if end != "submitted":
            tr.set_status(j.key, end)
    f = funnel(tr.apps)
    assert f["submitted"] == 4 and f["response"] == 2 and f["screen"] == 1
    seg = segment(tr.apps, "role_type")
    assert seg[0]["value"] == "fde" and seg[0]["small_sample"]
    ghosted = tr.mark_ghosted(now=NOW)
    assert len(ghosted) == 1                                                  # the one with no reply in 21 days
    tr.save()
    assert Tracker(tmp_path).apps[ghosted[0]]["status"] == "ghosted"


def test_tracker_rejects_unknown_status(tmp_path):
    tr = Tracker(tmp_path)
    j = job()
    tr.add(j)
    with pytest.raises(ValueError):
        tr.set_status(j.key, "hired-maybe")


def test_load_settings_from_sample():
    s = load_settings(FX / "data")
    assert s.filters.salary_floor == 120000 and s.daily_cap == 10 and "travel" in s.scoring.candidate_terms
