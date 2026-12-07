"""Command line.

  python -m jobagent discover [--no-save]   fetch, filter, score, pick today's shortlist
  python -m jobagent probe SLUG             which job system hosts this company's board
  python -m jobagent status                 funnel so far
  python -m jobagent track KEY STATUS [--note TEXT]
  python -m jobagent report                 grades by segment (for the weekly review)
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone

from . import boards, filters
from .config import data_dir, load_companies, load_settings
from .score import pick_daily, role_type, score
from .tracker import Tracker, funnel, segment


def cmd_discover(args) -> int:
    ddir = data_dir()
    s = load_settings(ddir)
    tr = Tracker(ddir)
    companies = load_companies()
    if args.only:
        companies = [c for c in companies if c["slug"] in args.only.split(",")]
    now = datetime.now(timezone.utc)

    jobs, errors = boards.fetch_all(companies)
    kept, dropped = filters.apply(jobs, s.filters, now)
    tr.note_seen(jobs, now)

    ok = []
    for j in kept:
        why = tr.blocked(j, s.dedupe_days, now=now)
        if why:
            j.rejected_by.append(why)
            dropped.append(j)
        else:
            ok.append(score(j, s.scoring))
    backfill = {j.key for j in ok if filters.is_backfill(j, s.filters, now)}
    picked = pick_daily(ok, s.daily_cap, s.shares, s.min_score, backfill)
    for j in picked:
        if j.key in backfill:
            j.score_reasons.append("backfill (older than 72h)")

    drop_reasons = Counter(r.split(":")[0] for j in dropped for r in j.rejected_by[:1])
    summary = {
        "run_at": now.isoformat(), "companies": len(companies), "fetch_errors": errors,
        "postings": len(jobs), "passed_filters": len(ok), "above_min_score": sum(j.score >= s.min_score for j in ok),
        "picked": len(picked), "dropped_by": dict(drop_reasons.most_common()),
    }
    out = {"summary": summary,
           "picked": [j.to_dict() | {"role_type": role_type(j.title)[0]} for j in picked],
           "runners_up": [j.to_dict() | {"role_type": role_type(j.title)[0]}
                          for j in sorted(ok, key=lambda j: -j.score) if j not in picked][:15]}

    if not args.no_save:
        run_dir = ddir / "runs" / now.strftime("%Y-%m-%d")
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "candidates.json").write_text(json.dumps(out, indent=1, default=str))
        (run_dir / "digest.md").write_text(digest(out))
        tr.save()
        print(f"saved {run_dir}", file=sys.stderr)
    print(digest(out))
    return 0


def digest(out: dict) -> str:
    s = out["summary"]
    lines = [f"# Shortlist {s['run_at'][:10]}", "",
             f"{s['postings']} postings from {s['companies']} companies → {s['passed_filters']} passed filters → "
             f"{s['above_min_score']} scored ≥ min → **{s['picked']} picked**", "",
             "Dropped by: " + ", ".join(f"{k} {v}" for k, v in s["dropped_by"].items()), ""]
    if s["fetch_errors"]:
        lines += [f"Fetch errors: {', '.join(s['fetch_errors'])}", ""]
    lines += ["| # | Score | Company | Role | Location | Posted | Pay | Why |", "|---|---|---|---|---|---|---|---|"]
    for i, j in enumerate(out["picked"], 1):
        pay = f"${j['salary_min'] // 1000}–{j['salary_max'] // 1000}K" if j.get("salary_max") else "—"
        posted = j["posted_at"][:16].replace("T", " ") if j["posted_at"] else "?"
        lines.append(f"| {i} | {j['score']} | {j['company']} ({j['tier']}) | [{j['title']}]({j['url']}) | "
                     f"{j['location'][:40]} | {posted} | {pay} | {'; '.join(j['score_reasons'])} |")
    if out.get("runners_up"):
        lines += ["", "Runners-up: " + "; ".join(f"{j['company']} – {j['title']} ({j['score']})" for j in out["runners_up"][:8])]
    return "\n".join(lines) + "\n"


def cmd_probe(args) -> int:
    hits = boards.probe(args.slug)
    print("\n".join(f"{args.slug}: {a} ({n} postings)" for a, n in hits) or f"{args.slug}: no public board found")
    return 0


def cmd_status(_args) -> int:
    tr = Tracker(data_dir())
    print(json.dumps({"by_status": Counter(r["status"] for r in tr.apps.values()), "funnel": funnel(tr.apps)}, indent=1))
    return 0


def cmd_track(args) -> int:
    tr = Tracker(data_dir())
    rec = tr.set_status(args.key, args.status, args.note)
    tr.save()
    print(f"{rec['company']} – {rec['title']}: {rec['status']}")
    return 0


def cmd_resume(args) -> int:
    """Verify a resume spec and render it. Exit 1 if the verifier or the one-page check fails."""
    import yaml
    from pathlib import Path
    from .resume import build
    st = load_settings(data_dir())
    spec = yaml.safe_load(Path(args.spec).read_text())
    out = Path(args.out) if args.out else Path(args.spec).parent
    rep, pdf = build(spec, st.profile, st.facts, out)
    for i in rep.issues:
        print(f"FAIL {i}")
    if rep.ok:
        print(f"OK {pdf} (facts used: {', '.join(rep.facts_used)})")
    return 0 if rep.ok else 1


def cmd_report(_args) -> int:
    tr = Tracker(data_dir())
    tr.mark_ghosted()
    tr.save()
    rep = {"funnel": funnel(tr.apps)}
    for f in ["tier", "track", "role_type", "ats", "score_band", "hours_band", "resume_variant", "facts_used", "projects_used"]:
        rep[f] = segment(tr.apps, f)
    print(json.dumps(rep, indent=1))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="jobagent")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover")
    d.add_argument("--no-save", action="store_true")
    d.add_argument("--only", help="comma-separated company slugs")
    d.set_defaults(fn=cmd_discover)
    pr = sub.add_parser("probe")
    pr.add_argument("slug")
    pr.set_defaults(fn=cmd_probe)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    t = sub.add_parser("track")
    t.add_argument("key")
    t.add_argument("status")
    t.add_argument("--note")
    t.set_defaults(fn=cmd_track)
    sub.add_parser("report").set_defaults(fn=cmd_report)
    rs = sub.add_parser("resume")
    rs.add_argument("spec")
    rs.add_argument("--out")
    rs.set_defaults(fn=cmd_resume)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
