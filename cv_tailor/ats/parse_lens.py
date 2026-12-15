"""ATS parseability lens: verifies document structure, heading detection, and plaintext extractability."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..format_checks import HEADINGS, _heading_present
from ..models import CVData, Gap
from ..parse_cv import CID_PATTERN, ParsedCV
from ..textnorm import contains_form, normalize

if TYPE_CHECKING:
    from .profiles import AtsRules

DATE_RANGE_RE = re.compile(
    r"\b(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|\d{1,2}/\d{4}|\d{4})\s*[-–—to]+\s*"
    r"(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|\d{1,2}/\d{4}|\d{4}|Present|Current|Now)\b",
    re.I,
)
SINGLE_DATE_RE = re.compile(
    r"^(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|\d{1,2}/\d{4}|\d{4})$",
    re.I,
)


def parse_lens(
    parsed: ParsedCV | None,
    cv: CVData,
    rules: AtsRules,
    formatting_issues: list[str],
) -> tuple[float, list[Gap]]:
    gaps: list[Gap] = []
    penalty = 0.0

    # Date formatting check on CV entries (strict ranges on experience; single dates allowed on projects/education)
    def _is_valid_range(s: str) -> bool:
        return bool(
            DATE_RANGE_RE.search(s)
            or re.match(r"^\d{4}\s*[-–—]\s*(?:\d{4}|Present)$", s, re.I)
        )

    date_penalties = 0.0
    date_checks = (
        [(e.dates, False) for e in cv.experience if e.dates]
        + [(p.dates, True) for p in cv.projects if p.dates]
        + [(ed.dates, True) for ed in cv.education if ed.dates]
    )
    for d, allow_single in date_checks:
        ds = d.strip()
        if d and not _is_valid_range(ds) and not (allow_single and SINGLE_DATE_RE.match(ds)):
            date_penalties += 2.0
            gaps.append(Gap(kind="date_format", detail=f"Non-standard date format '{d}': use Mon YYYY – Mon YYYY or MM/YYYY", points=2.0))
            if date_penalties >= 10.0:
                break
    penalty += min(10.0, date_penalties)

    # Required section headings
    req_groups = {
        "Experience/Projects": ["experience", "projects", "work experience", "professional experience"],
        "Education": ["education", "academic background"],
        "Skills": ["skills", "technical skills"],
    }
    custom_headings = [normalize(h) for h in rules.headings.values()]

    if parsed is not None:
        lines = [line.strip() for line in parsed.text.splitlines() if line.strip()]
        for grp, names in req_groups.items():
            all_names = names + [h for h in custom_headings if any(n in h for n in names)]
            if not _heading_present(lines, all_names):
                penalty += 10.0
                gaps.append(Gap(kind="parse", detail=f"Missing standard heading for {grp} in parsed document", points=10.0))

        if parsed.multi_column:
            penalty += 25.0
            gaps.append(Gap(kind="parse", detail="Multi-column layout detected: real ATS often interleave columns", points=25.0))

        if parsed.tables > 0:
            penalty += 15.0
            gaps.append(Gap(kind="parse", detail=f"Document contains {parsed.tables} table(s): tables flatten unpredictably in ATS", points=15.0))

        if parsed.images > 0:
            img_pen = min(15.0, 5.0 * parsed.images)
            penalty += img_pen
            gaps.append(Gap(kind="parse", detail=f"Document contains {parsed.images} image(s) or graphic(s)", points=img_pen))

        txt_n = normalize(parsed.text)

        if cv.contact.email and not contains_form(txt_n, normalize(cv.contact.email)):
            penalty += 15.0
            gaps.append(Gap(kind="parse", detail="Email address not found in extracted document text", points=15.0))

        if cv.contact.phone and not contains_form(txt_n, normalize(cv.contact.phone)):
            penalty += 5.0
            gaps.append(Gap(kind="parse", detail="Phone number not found in extracted document text", points=5.0))

        cid_matches = CID_PATTERN.findall(parsed.text)
        has_repl = "\ufffd" in parsed.text
        if cid_matches or has_repl:
            penalty += 10.0
            if cid_matches and has_repl:
                detail = (
                    f"Document contains {len(cid_matches)} (cid:NNN) glyph corruption token(s) "
                    f"(e.g. {cid_matches[0]}) and unreadable unicode replacement character(s) (\\uFFFD)"
                )
            elif cid_matches:
                detail = (
                    f"Document contains {len(cid_matches)} (cid:NNN) glyph corruption token(s) "
                    f"(e.g. {cid_matches[0]}): PDF font encoding failed to map glyphs to text"
                )
            else:
                detail = "Document contains unreadable unicode replacement character(s) (\\uFFFD)"
            gaps.append(Gap(kind="parse", detail=detail, points=10.0))

        # Role & company extractability
        exp_pen = 0.0
        for e in cv.experience:
            if e.title and not contains_form(txt_n, normalize(e.title)):
                exp_pen += 5.0
            elif e.org and not contains_form(txt_n, normalize(e.org)):
                exp_pen += 5.0
            if exp_pen >= 20.0:
                break
        if exp_pen > 0:
            penalty += min(20.0, exp_pen)
            gaps.append(Gap(kind="parse", detail="Experience title or employer not extracted on its own line", points=min(20.0, exp_pen)))

        if parsed.pages > rules.max_pages:
            penalty += 10.0
            gaps.append(Gap(kind="parse", detail=f"Document has {parsed.pages} pages (exceeds {rules.max_pages}-page target)", points=10.0))

        fmt_pen = min(10.0, 2.0 * len(formatting_issues))
        if fmt_pen > 0:
            penalty += fmt_pen
            for fi in formatting_issues[:3]:
                gaps.append(Gap(kind="parse", detail=fi, points=2.0))

        score = max(0.0, 100.0 - penalty)
        return round(score, 1), gaps

    # Structured CV only (no parsed PDF/DOCX)
    has_exp = bool(cv.experience or cv.projects)
    has_edu = bool(cv.education)
    has_sk = bool(cv.skills)
    if not has_exp:
        penalty += 10.0
        gaps.append(Gap(kind="parse", detail="CV has no experience or projects section", points=10.0))
    if not has_edu:
        penalty += 10.0
        gaps.append(Gap(kind="parse", detail="CV has no education section", points=10.0))
    if not has_sk:
        penalty += 10.0
        gaps.append(Gap(kind="parse", detail="CV has no skills section", points=10.0))

    fmt_pen = min(10.0, 2.0 * len(formatting_issues))
    penalty += fmt_pen
    score = min(90.0, max(0.0, 100.0 - penalty))
    return round(score, 1), gaps
