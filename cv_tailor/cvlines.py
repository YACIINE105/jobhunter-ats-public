"""Stable ids for every CV line (E0.B1 = experience 0, bullet 1) used by prompts and checks."""
from __future__ import annotations

from .models import CVData


def line_index(cv: CVData) -> dict[str, str]:
    """id -> text for every bullet-like line."""
    idx: dict[str, str] = {}
    if cv.summary:
        idx["SUM"] = cv.summary
    for i, e in enumerate(cv.experience):
        for j, b in enumerate(e.bullets):
            idx[f"E{i}.B{j}"] = b
    for i, p in enumerate(cv.projects):
        for j, b in enumerate(p.bullets):
            idx[f"P{i}.B{j}"] = b
    for i, e in enumerate(cv.education):
        if e.grad_project:
            idx[f"ED{i}.GP"] = e.grad_project
        for j, d in enumerate(e.details):
            idx[f"ED{i}.D{j}"] = d
    for i, a in enumerate(cv.achievements):
        idx[f"A{i}"] = a
    for i, c in enumerate(cv.certificates):
        idx[f"C{i}"] = c
    return idx


def entry_header(cv: CVData, line_id: str) -> str:
    """Header text of the entry a line belongs to (title/org/tag), used as extra context."""
    head = line_id.split(".")[0]
    try:
        if head.startswith("ED"):
            e = cv.education[int(head[2:])]
            return f"{e.degree} {e.school}"
        if head.startswith("E"):
            e = cv.experience[int(head[1:])]
            return f"{e.title} {e.org}"
        if head.startswith("P"):
            p = cv.projects[int(head[1:])]
            return f"{p.name} {p.tag}"
    except (ValueError, IndexError):
        pass
    return ""


def render_cv_lines(cv: CVData) -> str:
    out = [f"NAME: {cv.name}"]
    if cv.headline:
        out.append(f"HEADLINE: {cv.headline}")
    if cv.summary:
        out.append(f"[SUM] {cv.summary}")
    if cv.experience:
        out.append("EXPERIENCE")
    for i, e in enumerate(cv.experience):
        out.append(f"[E{i}] {e.title} | {e.org} | {e.location} | {e.dates}")
        out += [f"  [E{i}.B{j}] {b}" for j, b in enumerate(e.bullets)]
    if cv.projects:
        out.append("PROJECTS")
    for i, p in enumerate(cv.projects):
        out.append(f"[P{i}] {p.name}" + (f" ({p.tag})" if p.tag else "") + (f" {p.url}" if p.url else ""))
        out += [f"  [P{i}.B{j}] {b}" for j, b in enumerate(p.bullets)]
    if cv.education:
        out.append("EDUCATION")
    for i, e in enumerate(cv.education):
        out.append(f"[ED{i}] {e.degree} | {e.school} | {e.dates}" + (f" | GPA {e.gpa}" if e.gpa else ""))
        if e.grad_project:
            out.append(f"  [ED{i}.GP] Graduation project: {e.grad_project}")
        out += [f"  [ED{i}.D{j}] {d}" for j, d in enumerate(e.details)]
    if cv.skills:
        out.append("SKILLS")
        out += [f"  {g}: {', '.join(items)}" for g, items in cv.skills.items()]
    if cv.familiar_with:
        out.append("  Familiar with: " + ", ".join(cv.familiar_with))
    if cv.certificates:
        out.append("CERTIFICATES")
        out += [f"  [C{i}] {c}" for i, c in enumerate(cv.certificates)]
    if cv.achievements:
        out.append("ACHIEVEMENTS")
        out += [f"  [A{i}] {a}" for i, a in enumerate(cv.achievements)]
    if cv.languages:
        out.append("LANGUAGES: " + ", ".join(cv.languages))
    return "\n".join(out)
