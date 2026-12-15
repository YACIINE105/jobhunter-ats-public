"""Deterministic ATS formatting checks (code, not LLM)."""
from __future__ import annotations

import re

try:
    from rapidfuzz import fuzz as _rapidfuzz

    def _fuzzy_ratio(a: str, b: str) -> float:
        return float(_rapidfuzz.ratio(a, b))
except ImportError:
    from difflib import SequenceMatcher

    def _fuzzy_ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0

from .models import CVData, JDData
from .parse_cv import ParsedCV
from .textnorm import find_term, load_synonyms, normalize

HEADINGS = {
    "Summary": ["summary", "professional summary", "profile", "about me", "about", "objective", "career objective"],
    "Education": ["education", "academic background", "education and training"],
    "Experience": ["experience", "work experience", "professional experience", "employment", "internships", "internship experience", "work history"],
    "Projects": ["projects", "personal projects", "academic projects", "selected projects", "key projects"],
    "Skills": ["skills", "technical skills", "core skills", "skills and tools", "tools and technologies"],
    "Languages": ["languages", "language skills"],
}


def _heading_present(lines: list[str], names: list[str]) -> bool:
    for line in lines:
        n = normalize(line)
        if n in names or any(n.startswith(x) and len(n) <= len(x) + 12 for x in names):
            return True
    return False


def check_formatting(cv: CVData, parsed: ParsedCV | None = None, jd: JDData | None = None) -> list[str]:
    issues: list[str] = []
    syn = load_synonyms()

    if parsed is not None:
        raw = parsed.text
        # 1. Words broken across lines by hyphenation
        broken = re.findall(r"\b([A-Za-z]{2,})-\n([a-z]{2,})\b", raw)
        if broken:
            ex = ", ".join(f"'{a}-/{b}'" for a, b in broken[:4])
            issues.append(f"Words broken across lines by hyphenation ({len(broken)}): {ex}")
        if "­" in raw:
            issues.append("Soft hyphens found in the text; ATS may split words")
        # 2. Merged skill lines ("Python, SQL Tools: Git")
        merged = [l for l in raw.splitlines() if len(re.findall(r"(?:^|\s)[A-Z][\w &/+-]{1,25}:\s", l)) >= 2]
        if merged:
            issues.append(f"Merged skill lines (two groups on one line): '{merged[0].strip()[:80]}'")
        # 3. Links only visible as words
        from .config import get_config

        labelled = str(get_config()["render"].get("link_style", "label")) == "label"   # your chosen style: not an issue
        hidden = [l for l in parsed.links if not l.visible_as_url and not l.url.lower().startswith("mailto:")]
        if hidden and not labelled:
            ex = ", ".join(f"'{l.anchor or '?'}' -> {l.url}" for l in hidden[:4])
            issues.append(f"Links shown only as words, not full URLs (ATS can't see them): {ex}")
        # 6. Layout
        if parsed.multi_column:
            issues.append("Multi-column layout detected; ATS may scramble the reading order")
        if parsed.tables:
            issues.append(f"{parsed.tables} table(s) detected; use plain text lines instead")
        if parsed.images:
            issues.append(f"{parsed.images} image(s)/icon(s) detected; ATS ignores them (don't put info in images)")
        if parsed.pages > 2:
            issues.append(f"CV is {parsed.pages} pages; keep it to 1-2 pages")
        # 7. Missing section headings
        lines = [l.strip() for l in raw.splitlines() if 0 < len(l.strip()) < 40]
        missing = [h for h, names in HEADINGS.items() if not _heading_present(lines, names)]
    else:
        missing = []
        present = {
            "Summary": cv.summary, "Education": cv.education, "Experience": cv.experience,
            "Projects": cv.projects, "Skills": cv.skills, "Languages": cv.languages,
        }
        missing = [h for h, v in present.items() if not v]
    if missing:
        issues.append("Missing standard section heading(s): " + ", ".join(missing))

    # Merged skill items in structured data
    merged_items = [s for items in cv.skills.values() for s in items if ":" in s or len(s.split()) > 6]
    if merged_items:
        issues.append(f"Skill items that look merged: {merged_items[:3]}")

    # 4. Duplicated skills
    seen: dict[str, str] = {}
    dups = []
    for items in cv.skills.values():
        for s in items:
            c = syn.canonical(s)
            if c in seen:
                dups.append(f"{seen[c]} / {s}")
            else:
                seen[c] = s
    if dups:
        issues.append("Duplicated skills: " + ", ".join(dups[:6]))

    # 5. Misspelled keywords (compare CV tokens with JD vocabulary)
    if jd is not None:
        cv_norm = normalize(cv.all_text())
        cv_tokens = set(cv_norm.split())
        typos = []
        for kw in jd.must_have + jd.nice_to_have:
            k = normalize(kw)
            if " " in k or len(k) < 5 or find_term(kw, cv_norm, syn):
                continue
            for t in cv_tokens:
                if len(t) >= 5 and t != k and abs(len(t) - len(k)) <= 2 and _fuzzy_ratio(t, k) >= 85:
                    typos.append(f"'{t}' (JD: '{kw}')")
                    break
        if typos:
            issues.append("Possible misspelled keywords: " + ", ".join(typos[:6]))
        if jd.languages and not cv.languages:
            issues.append("JD asks for languages (" + ", ".join(jd.languages) + ") but the CV has no Languages section")
    return issues
