"""Render a resume spec (YAML) to a one-page PDF plus a plain-text copy, after it passes the verifier."""
from __future__ import annotations

import html
import re
import subprocess
from pathlib import Path

from pypdf import PdfReader

from .verify import Report, check_resume

REPO = Path(__file__).resolve().parent.parent

CSS = """
@page { size: Letter; }
body { font-family: Caladea, Cambria, Georgia, serif; font-size: 10.2pt; line-height: 1.23; color: #111; margin: 0; }
h1 { font-variant: small-caps; font-weight: normal; font-size: 27pt; letter-spacing: .5px; text-align: center;
     margin: 0 0 1px; line-height: 1.1; }
.contact { text-align: center; font-size: 10pt; margin-bottom: 4px; }
a { color: #1a3d8f; text-decoration: none; }
h2 { font-size: 13.5pt; font-weight: normal; font-variant: small-caps; border-bottom: .8px solid #111;
     margin: 8px 0 3px; padding-bottom: 1px; line-height: 1.15; }
.row { display: flex; justify-content: space-between; align-items: baseline; }
.org { font-weight: bold; font-size: 11pt; }
.when { font-weight: bold; font-size: 10.4pt; }
.role, .sub { font-style: italic; }
.entry { margin-bottom: 6px; }
ul { margin: 1px 0 0; padding-left: 16px; }
li { margin: 0 0 1px; }
.skills div { margin: 0 0 1px; }
.skills b { font-weight: bold; }
"""


def _e(s) -> str:
    return html.escape(str(s or ""))


_MDLINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def _rich(s) -> str:
    """Escape, then turn [label](https://...) into a link. Only http(s) URLs are allowed."""
    out, last = [], 0
    for m in _MDLINK.finditer(str(s or "")):
        out.append(_e(s[last:m.start()]))
        out.append(f'<a href="{_e(m.group(2))}">{_e(m.group(1))}</a>')
        last = m.end()
    out.append(_e(str(s or "")[last:]))
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", "".join(out))


def _plain(s) -> str:
    return _MDLINK.sub(r"\1", str(s or "")).replace("**", "")


def _bullets(items) -> str:
    return "<ul>" + "".join(f"<li>{_rich(b['text'])}</li>" for b in items) + "</ul>" if items else ""


def render_html(spec: dict, profile: dict) -> str:
    c = profile.get("candidate", {})
    links = [c.get("location"), c.get("phone"),
             f'<a href="mailto:{_e(c.get("email"))}">{_e(c.get("email"))}</a>' if c.get("email") else None]
    for label, key in (("LinkedIn", "linkedin"), ("GitHub", "github")):
        url = (c.get(key) or "").split("#")[0].strip()
        if url and url != "TBD":
            links.append(f'<a href="{_e(url)}">{label}</a>')
    contact = " | ".join(x if x and x.startswith("<a") else _e(x) for x in links if x)

    out = [f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>{CSS}</style></head><body>",
           f"<h1>{_e(c.get('name'))}</h1><div class='contact'>{contact}</div>"]

    def section(title, entries, head):
        if not entries:
            return
        out.append(f"<h2>{title}</h2>")
        for e in entries:
            out.append(f"<div class='entry'>{head(e)}{_bullets(e.get('bullets'))}</div>")

    # Experience before education: 4+ years in, experience is the stronger lead.
    section("Experience", spec.get("experience"), lambda e:
            f"<div class='row'><span class='org'>{_e(e['company'])}</span><span class='when'>{_e(e.get('dates'))}</span></div>"
            f"<div class='row'><span class='role'>{_e(e['title'])}</span><span class='sub'>{_e(e.get('location'))}</span></div>")
    section("Projects", spec.get("projects"), lambda p:
            f"<div class='row'><span class='org'>{_e(p['name'])}</span>"
            + (f"<span><a href='{_e(p['link'])}'>{_e(p.get('link_label', 'GitHub'))}</a></span>" if p.get("link") else "")
            + "</div>")
    section("Education", spec.get("education"), lambda e:
            f"<div class='row'><span class='org'>{_e(e['school'])}</span><span class='when'>{_e(e.get('location'))}</span></div>"
            f"<div class='row'><span class='role'>{_e(e['degree'])}</span><span class='sub'>{_e(e.get('dates'))}</span></div>"
            + _bullets([{"text": n} for n in e.get("notes", [])]))
    if spec.get("skills"):
        out.append("<h2>Skills</h2><div class='skills'>")
        out += [f"<div><b>{_e(g)}:</b> {_e(', '.join(map(str, items)))}</div>" for g, items in spec["skills"].items()]
        out.append("</div>")
    out.append("</body></html>")
    return "\n".join(out)


def render_text(spec: dict, profile: dict) -> str:
    """Plain-text copy for forms that want a pasted resume or parse badly."""
    c = profile.get("candidate", {})
    lines = [c.get("name", ""), " | ".join(str(c.get(k)) for k in ("location", "phone", "email", "linkedin", "github") if c.get(k)), ""]
    for e in spec.get("experience", []):
        lines += [f"{e['company']} — {e['title']} ({e.get('dates', '')}, {e.get('location', '')})"]
        lines += [f"- {_plain(b['text'])}" for b in e.get("bullets", [])] + [""]
    for p in spec.get("projects", []):
        lines += [f"{p['name']} {p.get('link', '')}"] + [f"- {_plain(b['text'])}" for b in p.get("bullets", [])] + [""]
    for e in spec.get("education", []):
        lines += [f"{e['school']} — {e['degree']} ({e.get('dates', '')})"] + [f"- {_plain(n)}" for n in e.get("notes", [])] + [""]
    for g, items in (spec.get("skills") or {}).items():
        lines.append(f"{g}: {', '.join(map(str, items))}")
    return "\n".join(lines).strip() + "\n"


def build(spec: dict, profile: dict, facts: dict, out_dir: Path) -> tuple[Report, Path | None]:
    """Verify, then render. Nothing is rendered if the verifier finds a problem."""
    rep = check_resume(spec, facts)
    if not rep.ok:
        return rep, None
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path, pdf_path = out_dir / "resume.html", out_dir / "resume.pdf"
    html_path.write_text(render_html(spec, profile))
    (out_dir / "resume.txt").write_text(render_text(spec, profile))
    subprocess.run(["node", str(REPO / "tools" / "pdf.mjs"), str(html_path), str(pdf_path)], check=True, cwd=REPO / "tools")
    pages = len(PdfReader(str(pdf_path)).pages)
    if pages != 1:
        rep.add("layout", f"resume is {pages} pages; must be 1 (drop or shorten bullets)")
    return rep, pdf_path
