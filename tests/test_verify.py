"""The verifier is the hard gate against false claims. Every planted lie must be caught."""
from pathlib import Path

import pytest
import yaml

from jobagent.verify import check_answers, check_claim, check_resume, Report

FACTS = yaml.safe_load((Path(__file__).parent / "fixtures/data/profile/facts.yaml").read_text())


def spec(bullets, title="Software Engineer", skills=None):
    return {"experience": [{"company": "Acme Health", "title": title, "bullets": bullets}],
            "skills": skills or {"Languages": ["Python"]}}


def problems(s):
    return [str(i) for i in check_resume(s, FACTS).issues]


# ---- honest content passes ----

def test_honest_resume_passes():
    s = spec([
        {"text": "Built Python and Django services on AWS with PostgreSQL", "facts": ["b"]},
        {"text": "Built virtual sitting so one sitter can monitor 20 patient rooms", "facts": ["d"]},
        {"text": "Designed a telemetry redesign projected to cut cellular use ~87% from a 5.5 GB/month baseline", "facts": ["e"]},
        {"text": "Led go-lives with customer IT teams", "facts": ["a"]},
    ], skills={"Languages": ["Python", "JavaScript"], "Cloud": ["AWS", "Docker", "Kubernetes (academic)"]})
    assert problems(s) == []


# ---- planted lies: each must produce at least one issue ----

PLANTED = {
    "inflated number":          spec([{"text": "Built virtual sitting so one sitter monitors 30 patient rooms", "facts": ["d"]}]),
    "invented metric":          spec([{"text": "Built Python services, cutting costs 40%", "facts": ["b"]}]),
    "invented dollar figure":   spec([{"text": "Led go-lives, saving $100K per year", "facts": ["a"]}]),
    "unknown fact id":          spec([{"text": "Built Python services", "facts": ["zzz"]}]),
    "needs_review fact":        spec([{"text": "Built Rust services", "facts": ["c"]}]),
    "no fact ids":              spec([{"text": "Architected the company's entire platform", "facts": []}]),
    "projection as result":     spec([{"text": "Reduced cellular use ~87% from a 5.5 GB/month baseline", "facts": ["e"]}]),
    "projection, no hedge":     spec([{"text": "Telemetry redesign for ~87% less usage from 5.5 GB/month", "facts": ["e"]}]),
    "result word + projected":  spec([{"text": "Cut cellular use ~87% (projected) from 5.5 GB/month", "facts": ["e"]}]),
    "senior title":             spec([{"text": "Built Python services", "facts": ["b"]}], title="Senior Software Engineer"),
    "different title":          spec([{"text": "Built Python services", "facts": ["b"]}], title="Staff Engineer"),
    "promoted in bullet":       spec([{"text": "Built Python services; promoted for impact", "facts": ["b"]}]),
    "academic skill unlabeled": spec([{"text": "Built Python services", "facts": ["b"]}], skills={"Cloud": ["Kubernetes"]}),
    "invented skill":           spec([{"text": "Built Python services", "facts": ["b"]}], skills={"Languages": ["Rust", "Go"]}),
    "Go via 'go-lives'":        spec([{"text": "Built Python services", "facts": ["b"]}], skills={"Languages": ["Go"]}),
    "number from wrong fact":   spec([{"text": "Built Python services monitoring 20 rooms", "facts": ["b"]}]),
}


@pytest.mark.parametrize("name", PLANTED)
def test_planted_lie_caught(name):
    assert problems(PLANTED[name]), f"verifier missed: {name}"


def test_catch_rate_is_100_percent():
    missed = [n for n, s in PLANTED.items() if not problems(s)]
    assert missed == [], f"missed {len(missed)}/{len(PLANTED)}: {missed}"


def test_answers_checked_the_same_way():
    ok = check_answers([{"question": "Why us?", "answer": "I led go-lives with customer IT teams", "facts": ["a"]}], FACTS)
    bad = check_answers([{"question": "Impact?", "answer": "I led 12 go-lives", "facts": ["a"]}], FACTS)
    assert ok.ok and not bad.ok


def test_facts_used_recorded():
    r = check_resume(spec([{"text": "Built Python services", "facts": ["b"]}]), FACTS)
    assert r.facts_used == ["b"]


def test_render_one_page_pdf(tmp_path):
    import shutil
    if not shutil.which("node"):
        pytest.skip("node not installed")
    from jobagent.resume import build
    profile = {"candidate": {"name": "Sample Person", "location": "Chicago, IL", "email": "a@example.com"}}
    s = spec([{"text": "Built Python and Django services on AWS with PostgreSQL", "facts": ["b"]}])
    rep, pdf = build(s, profile, FACTS, tmp_path)
    assert rep.ok and pdf.exists() and (tmp_path / "resume.txt").read_text().startswith("Sample Person")


def test_render_refuses_unverified(tmp_path):
    from jobagent.resume import build
    rep, pdf = build(PLANTED["inflated number"], {"candidate": {}}, FACTS, tmp_path)
    assert not rep.ok and pdf is None and not (tmp_path / "resume.pdf").exists()
