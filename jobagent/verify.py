"""Deterministic checks that a tailored resume (or set of answers) says nothing the fact bank can't back up.

This is the hard gate. It does not judge wording or fit (Claude does that); it catches the failures
that would hurt in a background check or an interview:

  - a bullet with no fact ids, or ids that don't exist / aren't usable (needs_review)
  - a number that doesn't appear in the referenced facts (invented or inflated metrics)
  - a projection described as a result ("reduced 87%" instead of "projected to cut ~87%")
  - the current employer's title not matching the agreed resume title, or banned title words
  - a skill that isn't in the fact bank, or an academic-only skill presented as production
  - more than one page (checked on the rendered PDF)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

USABLE = {"verified", "projection"}
PROJECTION_WORDS = re.compile(r"(?i)\b(project(ed|s|ion)?|design(ed|ing)?|estimat\w*|expect\w*|target\w*|plan(ned)?)\b")
RESULT_WORDS = re.compile(r"(?i)\b(reduc\w*|cut|cutting|sav(ed|ing)|lower(ed|ing)?|eliminat\w*|improv\w*|increas\w*|achiev\w*)\b")
# numbers: 1,000 | 5.5 | 87 | 4x | HTTP/2 (the "2" is still a number to trace)
NUM = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?")


@dataclass
class Issue:
    where: str
    problem: str

    def __str__(self) -> str:
        return f"{self.where}: {self.problem}"


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)
    facts_used: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def add(self, where: str, problem: str) -> None:
        self.issues.append(Issue(where, problem))


def _numbers(s: str) -> set[str]:
    return {n.replace(",", "") for n in NUM.findall(s)}


def _fact_index(facts: dict) -> dict[str, dict]:
    return {f["id"]: f for f in facts.get("facts", [])}


def _strip_markup(s: str) -> str:
    """Drop link URLs and bold markers so only the visible words are checked."""
    return re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s).replace("**", "")


def check_claim(text: str, ids: list[str], facts: dict, where: str, rep: Report) -> None:
    """One bullet or one answer sentence-group, with the fact ids it rests on."""
    text = _strip_markup(text)
    idx = _fact_index(facts)
    if not ids:
        rep.add(where, "no fact ids")
        return
    refs = []
    for i in ids:
        f = idx.get(i)
        if not f:
            rep.add(where, f"unknown fact id '{i}'")
        elif f.get("status") not in USABLE:
            rep.add(where, f"fact '{i}' is {f.get('status')}, not usable")
        else:
            refs.append(f)
            rep.facts_used.append(i)
    if not refs:
        return
    source = " ".join(f["text"] for f in refs)
    extra = _numbers(text) - _numbers(source)
    if extra:
        rep.add(where, f"number(s) not in the facts: {', '.join(sorted(extra))}")
    if any(f.get("status") == "projection" for f in refs):
        if not PROJECTION_WORDS.search(text):
            rep.add(where, "rests on a projection but doesn't say so (use 'projected', 'designed'...)")
        for m in RESULT_WORDS.finditer(text):
            # "projected to cut" is fine; "reduced usage 87% (projected)" is not
            if not re.search(r"(?i)\b(project\w*|expect\w*|design\w*|target\w*|plan\w*)\s+to\s+$", text[: m.start()]):
                rep.add(where, f"projection worded as a result ('{m.group(0)}')")
                break


def _skill_pool(facts: dict) -> tuple[set[str], set[str]]:
    skills = facts.get("skills") or {}
    pool, academic = set(), {s.lower() for s in skills.get("academic_only", [])}
    for k, v in skills.items():
        if k in ("academic_only", "publications") or not isinstance(v, list):
            continue
        for s in v:
            s = str(s)
            pool.add(s.lower())
            pool.add(re.sub(r"\s*\(.*?\)", "", s).lower())          # "AWS (Greengrass, IoT)" -> "aws"
            for inner in re.findall(r"\((.*?)\)", s):
                pool |= {x.strip().lower() for x in inner.split(",")}
    usable_text = " ".join(f["text"] for f in facts.get("facts", []) if f.get("status") in USABLE).lower()
    return pool | {"__text__:" + usable_text}, academic


def check_resume(spec: dict, facts: dict) -> Report:
    rep = Report()
    titles = facts.get("titles") or {}
    employer, banned = titles.get("employer"), titles.get("banned_words") or []

    for e in spec.get("experience", []):
        where = f"{e.get('company')}"
        if employer and e.get("company") == employer:
            if e.get("title") != titles.get("resume_title"):
                rep.add(where, f"title must be '{titles.get('resume_title')}', got '{e.get('title')}'")
            blob = " ".join([e.get("title", "")] + [b.get("text", "") for b in e.get("bullets", [])])
            for w in banned:
                if re.search(r"\b" + re.escape(w) + r"\b", blob):
                    rep.add(where, f"banned word '{w}'")
        for n, b in enumerate(e.get("bullets", []), 1):
            check_claim(b.get("text", ""), b.get("facts", []), facts, f"{where} bullet {n}", rep)

    for p in spec.get("projects", []):
        for n, b in enumerate(p.get("bullets", []), 1):
            check_claim(b.get("text", ""), b.get("facts", []), facts, f"project '{p.get('name')}' bullet {n}", rep)

    pool, academic = _skill_pool(facts)
    text_pool = next(x for x in pool if x.startswith("__text__:"))[9:]
    for group, items in (spec.get("skills") or {}).items():
        for s in items:
            low = str(s).lower()
            base = re.sub(r"\s*\(.*?\)", "", low)
            if base in academic and "academic" not in low:
                rep.add(f"skills/{group}", f"'{s}' is academic-only; label it '(academic)' or drop it")
            elif base not in pool and low not in pool and base not in academic and \
                    not re.search(r"(?<![\w-])" + re.escape(base) + r"(?![\w-])", text_pool):
                rep.add(f"skills/{group}", f"'{s}' is not in the fact bank")
    return rep


def check_answers(answers: list[dict], facts: dict) -> Report:
    """Free-text form answers: [{question, answer, facts: [...]}]. Same rules as bullets."""
    rep = Report()
    for n, a in enumerate(answers, 1):
        check_claim(a.get("answer", ""), a.get("facts", []), facts, f"answer {n} ({a.get('question', '')[:40]})", rep)
    return rep
