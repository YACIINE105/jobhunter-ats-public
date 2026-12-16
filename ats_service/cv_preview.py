"""Deterministic annotated CV preview builder for the standalone ATS service.

ADR 0005 compliant: zero ``job_hunter`` imports, 100% deterministic (no LLM),
bounded line count for low-memory deployments.
"""
from __future__ import annotations

import re
from typing import Any

# ---------------------------------------------------------------------------
# Section & line classification patterns
# ---------------------------------------------------------------------------

_SECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "summary": (
        "summary",
        "professional summary",
        "executive summary",
        "profile",
        "professional profile",
        "about me",
        "about",
        "objective",
        "career objective",
    ),
    "experience": (
        "experience",
        "work experience",
        "professional experience",
        "employment",
        "employment history",
        "work history",
        "internships",
        "internship experience",
        "relevant experience",
        "career history",
    ),
    "projects": (
        "projects",
        "personal projects",
        "academic projects",
        "selected projects",
        "key projects",
        "notable projects",
        "open source",
    ),
    "skills": (
        "skills",
        "technical skills",
        "core skills",
        "skills and tools",
        "tools and technologies",
        "technologies",
        "core competencies",
        "competencies",
        "tech stack",
    ),
    "education": (
        "education",
        "academic background",
        "education and training",
        "academic qualifications",
    ),
    "other": (
        "languages",
        "language skills",
        "certifications",
        "certificates",
        "licenses",
        "awards",
        "honors",
        "publications",
        "volunteering",
        "volunteer experience",
        "activities",
        "interests",
        "references",
    ),
}

_BULLET_RE = re.compile(r"^(\s*(?:[-*•●▪◦‣–—]|\d+[.)])\s+)(.+)$")

_WEAK_VERB_RE = re.compile(
    r"^(?:"
    r"contributing\s+to|"
    r"working\s+(?:on|with)|"
    r"assisting\s+(?:with|in)|"
    r"helping\s+(?:with|to)|"
    r"supporting|"
    r"responsible\s+for|"
    r"participated\s+in|"
    r"assisted\s+(?:with|in)|"
    r"assisted|"
    r"helped\s+(?:with|to)|"
    r"helped|"
    r"worked\s+(?:on|with)|"
    r"tasked\s+with|"
    r"involved\s+in|"
    r"duties\s+included"
    r")\b",
    re.I,
)

_DATE_RANGE_RE = re.compile(
    r"(?:\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|"
    r"\b\d{4}\s*[-–—]\s*(?:\d{4}|Present)\b)",
    re.I,
)

_ACTION_VERB_START_RE = re.compile(
    r"^\s*(?:"
    r"Built|Developed|Designed|Engineered|Applied|Contributing|Worked|Working|"
    r"Responsible|Helped|Helping|Assisted|Assisting|Extended|Created|Implemented|"
    r"Led|Managed|Supported|Supporting|Collaborated|Maintained|Improved|Reduced|"
    r"Automated|Deployed|Integrated|Architected|Trained|Evaluated|Optimized|"
    r"Migrated|Refactored|Analyzed|Tasked|Participated"
    r")\b"
)

_METRIC_RE = re.compile(
    r"(?:"
    r"\d+(?:\.\d+)?\s*%|"
    r"[$€£]\s*\d|"
    r"\b\d+(?:\.\d+)?[xXkKmMbB]\b|"
    r"\b\d+(?:\.\d+)?\s*(?:ms|s|sec|secs|min|mins|hr|hrs|hours|days|weeks|months|years|"
    r"users|clients|customers|engineers|teams|services|endpoints|pipelines|models|repos|requests|rps|qps)\b|"
    r"\bR(?:²|\^2)(?!\w)|"
    r"\b(?:F1|precision|recall)\b|"
    r"\b(?!(?:19|20)\d{2}(?!\+|\d)\b)\d+(?:\.\d+)?\+?\b"
    r")",
    re.I,
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_WS_RE = re.compile(r"\s+")
_LEADING_CID_RE = re.compile(r"^(\s*)(?:\(cid:\d+\)\s*)+")
_CID_TOKEN_RE = re.compile(r"\(cid:\d+\)")
_CID_FULL_RE = re.compile(r"^\(cid:\d+\)$")
_HEADING_SPLIT_RE = re.compile(r"\s*(?:,|&|/|\||·|\band\b)\s*", re.IGNORECASE)

_CORE_SECTIONS: tuple[str, ...] = ("Summary", "Experience", "Skills", "Education")
_MISSING_SECTION_SUGGESTIONS: dict[str, str] = {
    "Summary": "Add a 2-3 sentence Summary below your contact header tailored to the target role.",
    "Experience": "Add an Experience section with reverse-chronological roles and quantified achievement bullets.",
    "Skills": "Add a dedicated Skills section grouped by category so ATS parsers extract your stack cleanly.",
    "Education": "Add an Education section with your degree, institution, and graduation year.",
}

_MISSING_HEADINGS_ISSUE_RE = re.compile(
    r"Missing\s+standard\s+section\s+heading\(s\):\s*(.+)$",
    re.I,
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _norm_heading(text: str) -> str:
    cleaned = _NON_ALNUM_RE.sub(" ", text.lower())
    return _WS_RE.sub(" ", cleaned).strip()


def _indefinite_article(word: str) -> str:
    clean = word.strip().lower()
    return "an" if clean[:1] in {"a", "e", "i", "o", "u"} else "a"


def _normalize_cid_line(line: str) -> str:
    if _LEADING_CID_RE.match(line):
        line = _LEADING_CID_RE.sub(r"\1• ", line, count=1)
    if _CID_TOKEN_RE.search(line):
        line = _CID_TOKEN_RE.sub("", line)
    return line


def _is_bold_line(word_spans: list[tuple[int, int, dict[str, Any]]] | None) -> bool:
    if not word_spans:
        return False
    bold_count = sum(1 for _, _, w in word_spans if w.get("b"))
    return (bold_count / len(word_spans)) >= 0.5


def _is_role_or_project_header(
    line: str,
    word_spans: list[tuple[int, int, dict[str, Any]]] | None = None,
) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if _is_bold_line(word_spans):
        return True
    if _DATE_RANGE_RE.search(stripped):
        return True
    if (
        len(stripped) < 35
        and not _ACTION_VERB_START_RE.match(stripped)
        and not _BULLET_RE.match(line)
    ):
        return True
    return False


def _bullet_body_span(line: str, bullet_match: re.Match[str] | None) -> tuple[int, int, str]:
    if bullet_match is not None:
        body_start = bullet_match.start(2)
        body_end = len(line.rstrip())
        return body_start, body_end, line[body_start:body_end]
    body_start = len(line) - len(line.lstrip())
    body_end = len(line.rstrip())
    return body_start, body_end, line[body_start:body_end]


def _detect_heading_section(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or len(stripped) > 64:
        return None
    if _BULLET_RE.match(line):
        return None
    # Exclude lines that look like full sentences or contact lines
    if "@" in stripped or "http" in stripped.lower():
        return None
    norm = _norm_heading(stripped)
    if not norm:
        return None
    for section, aliases in _SECTION_ALIASES.items():
        for alias in aliases:
            if norm == alias or (norm.startswith(alias + " ") and len(norm) <= len(alias) + 12):
                return section
    parts = _HEADING_SPLIT_RE.split(stripped)
    if len(parts) > 1:
        part_norms = [pn for pn in (_norm_heading(p) for p in parts) if pn]
        for section, aliases in _SECTION_ALIASES.items():
            for p_norm in part_norms:
                for alias in aliases:
                    if p_norm == alias or (p_norm.startswith(alias + " ") and len(p_norm) <= len(alias) + 12):
                        return section
    return None


def _compile_skill_patterns(skills: list[str] | None) -> list[tuple[str, re.Pattern[str]]]:
    if not skills:
        return []
    seen: set[str] = set()
    unique: list[str] = []
    for raw in skills:
        clean = str(raw or "").strip()
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            unique.append(clean)
    # Longest first so multi-word or symbol-suffixed tokens (e.g. C++, CI/CD) match before shorter ones
    unique.sort(key=len, reverse=True)

    compiled: list[tuple[str, re.Pattern[str]]] = []
    for skill in unique:
        escaped = re.escape(skill)
        lead = r"(?<![A-Za-z0-9_.])" if skill[0] == "." else r"(?<![A-Za-z0-9_])"
        trail = r"(?![A-Za-z0-9_+#])" if skill[-1].isalnum() else r"(?![A-Za-z0-9_])"
        compiled.append((skill, re.compile(f"{lead}{escaped}{trail}", re.I)))
    return compiled


def _overlaps(start: int, end: int, existing: list[dict[str, Any]]) -> bool:
    for span in existing:
        if start < span["end"] and end > span["start"]:
            return True
    return False


def _largest_uncovered_span(
    body_start: int,
    body_end: int,
    line: str,
    existing: list[dict[str, Any]],
) -> tuple[int, int] | None:
    occupied = sorted(
        (
            (max(body_start, h["start"]), min(body_end, h["end"]))
            for h in existing
            if h["end"] > body_start and h["start"] < body_end
        ),
        key=lambda pair: pair[0],
    )
    gaps: list[tuple[int, int]] = []
    cursor = body_start
    for occ_start, occ_end in occupied:
        if occ_start > cursor:
            gaps.append((cursor, occ_start))
        cursor = max(cursor, occ_end)
    if cursor < body_end:
        gaps.append((cursor, body_end))

    best: tuple[int, int] | None = None
    best_len = 0
    for g_start, g_end in gaps:
        segment = line[g_start:g_end]
        ltrim = len(segment) - len(segment.lstrip())
        rtrim = len(segment) - len(segment.rstrip())
        t_start = g_start + ltrim
        t_end = g_end - rtrim
        if t_end > t_start and (t_end - t_start) > best_len:
            best = (t_start, t_end)
            best_len = t_end - t_start
    return best


def _extract_missing_core_sections(
    sections_missing: list[str] | None,
    formatting_issues: list[str] | None,
) -> list[str]:
    raw_missing: list[str] = []
    if sections_missing:
        raw_missing.extend(str(s).strip() for s in sections_missing if str(s).strip())
    elif formatting_issues:
        for issue in formatting_issues:
            m = _MISSING_HEADINGS_ISSUE_RE.search(str(issue or ""))
            if m:
                raw_missing.extend(part.strip() for part in m.group(1).split(",") if part.strip())

    lower_set = {s.lower() for s in raw_missing}
    return [sec for sec in _CORE_SECTIONS if sec.lower() in lower_set]


def _group_page_words_into_lines(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group PDF word boxes into visual lines within +/-3.5pt vertical tolerance."""
    if not words:
        return []

    sorted_words = sorted(words, key=lambda w: (float(w.get("top", 0.0)), float(w.get("x0", 0.0))))
    raw_lines: list[tuple[float, list[dict[str, Any]]]] = []

    for w in sorted_words:
        w_top = float(w.get("top", 0.0))
        if raw_lines and abs(w_top - raw_lines[-1][0]) <= 3.5:
            raw_lines[-1][1].append(w)
        else:
            raw_lines.append((w_top, [w]))

    visual_lines: list[dict[str, Any]] = []
    for _anchor_top, line_words in raw_lines:
        ordered = sorted(line_words, key=lambda w: float(w.get("x0", 0.0)))
        parts: list[str] = []
        word_spans: list[tuple[int, int, dict[str, Any]]] = []
        cursor = 0
        for _idx_w, w in enumerate(ordered):
            word_text = str(w.get("t") or "")
            if not word_text:
                continue
            if not parts and _CID_FULL_RE.fullmatch(word_text.strip()):
                word_text = "•"
            elif _CID_TOKEN_RE.search(word_text):
                word_text = _CID_TOKEN_RE.sub("", word_text).strip()
                if not word_text:
                    continue
            if parts:
                parts.append(" ")
                cursor += 1
            start = cursor
            parts.append(word_text)
            cursor += len(word_text)
            word_spans.append((start, cursor, w))
        if not word_spans:
            continue
        text = "".join(parts)
        x0 = round(min(float(w["x0"]) for _, _, w in word_spans), 1)
        x1 = round(max(float(w["x1"]) for _, _, w in word_spans), 1)
        top = round(min(float(w["top"]) for _, _, w in word_spans), 1)
        bottom = round(max(float(w["bottom"]) for _, _, w in word_spans), 1)
        sizes = [float(w.get("s", bottom - top)) for _, _, w in word_spans]
        avg_size = sum(sizes) / len(sizes) if sizes else max(0.0, bottom - top)
        visual_lines.append(
            {
                "text": text,
                "word_spans": word_spans,
                "x0": x0,
                "x1": x1,
                "top": top,
                "bottom": bottom,
                "size": avg_size,
            }
        )
    visual_lines.sort(key=lambda ln: (ln["top"], ln["x0"]))
    return visual_lines


def _union_box_for_span(
    word_spans: list[tuple[int, int, dict[str, Any]]],
    char_start: int,
    char_end: int,
) -> tuple[float, float, float, float] | None:
    matched = [w for s, e, w in word_spans if s < char_end and e > char_start]
    if not matched:
        return None
    return (
        round(min(float(w["x0"]) for w in matched), 1),
        round(min(float(w["top"]) for w in matched), 1),
        round(max(float(w["x1"]) for w in matched), 1),
        round(max(float(w["bottom"]) for w in matched), 1),
    )


def _annotate_pages_layout(
    pages_layout: list[dict[str, Any]],
    skill_patterns: list[tuple[str, re.Pattern[str]]],
    insertion_hints: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach exact bounding-box overlays to PDF pages and coordinates to insertion hints."""
    annotated_pages: list[dict[str, Any]] = []
    page_margins: dict[int, tuple[float, float, float]] = {}
    section_heading_vline: dict[str, dict[str, Any]] = {}
    section_last_vline: dict[str, dict[str, Any]] = {}
    first_page_vlines: list[dict[str, Any]] = []
    last_vline: dict[str, Any] | None = None

    current_section = "header"
    global_line_no = 0
    overlay_counter = 0

    for idx_p, raw_page in enumerate(pages_layout, start=1):
        page_no = int(raw_page.get("page_no") or idx_p)
        width = round(float(raw_page.get("width") or 612.0), 2)
        height = round(float(raw_page.get("height") or 792.0), 2)
        words = list(raw_page.get("words") or [])
        rules = list(raw_page.get("rules") or [])

        if words:
            margin_x0 = round(min(float(w.get("x0", 36.0)) for w in words), 1)
            margin_x1 = round(max(float(w.get("x1", width - 36.0)) for w in words), 1)
        else:
            margin_x0 = 36.0
            margin_x1 = round(max(36.0, width - 36.0), 1)
        page_margins[page_no] = (margin_x0, margin_x1, height)

        vlines = _group_page_words_into_lines(words)
        for vl in vlines:
            global_line_no += 1
            line_text = vl["text"]
            word_spans = vl["word_spans"]
            bullet_match = _BULLET_RE.match(line_text)
            detected_sec = _detect_heading_section(line_text)
            if detected_sec is not None:
                current_section = detected_sec
                kind = "heading"
            elif bullet_match is not None:
                kind = "bullet"
            elif current_section in ("experience", "projects"):
                if _is_role_or_project_header(line_text, word_spans):
                    kind = "header"
                elif _ACTION_VERB_START_RE.match(line_text):
                    kind = "bullet"
                else:
                    kind = "text"
            else:
                kind = "text"

            vl["page_no"] = page_no
            vl["line_no"] = global_line_no
            vl["section"] = current_section
            vl["kind"] = kind
            vl["bullet_match"] = bullet_match

            if kind == "heading":
                section_heading_vline.setdefault(current_section, vl)
            section_last_vline[current_section] = vl
            if page_no == 1:
                first_page_vlines.append(vl)
            last_vline = vl

        overlays: list[dict[str, Any]] = []

        # Pass 1: Weak opening verbs and matched JD skills per visual line
        for vl in vlines:
            line_text = vl["text"]
            word_spans = vl["word_spans"]
            line_spans: list[dict[str, Any]] = []

            if vl["kind"] == "bullet":
                body_start, _body_end, body_text = _bullet_body_span(line_text, vl["bullet_match"])
                weak_match = _WEAK_VERB_RE.match(body_text)
                if weak_match is not None:
                    w_start = body_start + weak_match.start()
                    w_end = body_start + weak_match.end()
                    box = _union_box_for_span(word_spans, w_start, w_end)
                    if box is not None:
                        overlay_counter += 1
                        line_spans.append({"start": w_start, "end": w_end})
                        overlays.append(
                            {
                                "id": f"ov-{overlay_counter}",
                                "page_no": page_no,
                                "line_no": vl["line_no"],
                                "section": vl["section"],
                                "x0": box[0],
                                "top": box[1],
                                "x1": box[2],
                                "bottom": box[3],
                                "severity": "edit",
                                "category": "weak_verb",
                                "title": "Upgrade passive opening",
                                "suggestion": (
                                    "Replace with a direct ownership verb (Built, Led, Designed, Reduced) "
                                    "and state the measurable result."
                                ),
                            }
                        )

            if skill_patterns:
                for skill, pattern in skill_patterns:
                    for m in pattern.finditer(line_text):
                        s_start, s_end = m.start(), m.end()
                        if _overlaps(s_start, s_end, line_spans):
                            continue
                        box = _union_box_for_span(word_spans, s_start, s_end)
                        if box is not None:
                            overlay_counter += 1
                            line_spans.append({"start": s_start, "end": s_end})
                            overlays.append(
                                {
                                    "id": f"ov-{overlay_counter}",
                                    "page_no": page_no,
                                    "line_no": vl["line_no"],
                                    "section": vl["section"],
                                    "x0": box[0],
                                    "top": box[1],
                                    "x1": box[2],
                                    "bottom": box[3],
                                    "severity": "good",
                                    "category": "matched_skill",
                                    "title": f"Matched JD skill: {skill}",
                                    "suggestion": (
                                        "Verified in your CV — keep this exact phrasing visible to ATS parsers."
                                    ),
                                }
                            )

        # Pass 2: Unquantified experience/project bullets (including wrapped continuation lines)
        i = 0
        while i < len(vlines):
            vl = vlines[i]
            if vl["kind"] == "bullet" and vl["section"] in ("experience", "projects"):
                _b_start, _b_end, first_body = _bullet_body_span(vl["text"], vl["bullet_match"])
                group = [vl]
                bullet_body_parts = [first_body.strip()]
                bullet_x0 = vl["x0"]
                bullet_size = vl["size"]

                j = i + 1
                while j < len(vlines):
                    nxt = vlines[j]
                    prev = group[-1]
                    if nxt["kind"] != "text" or nxt["section"] != vl["section"]:
                        break
                    prev_h = max(8.0, prev["bottom"] - prev["top"])
                    v_gap = nxt["top"] - prev["bottom"]
                    if v_gap < -2.0 or v_gap > max(8.0, prev_h * 0.9):
                        break
                    if nxt["x0"] < bullet_x0 - 6.0:
                        break
                    if abs(nxt["size"] - bullet_size) > 1.5:
                        break
                    group.append(nxt)
                    bullet_body_parts.append(nxt["text"].strip())
                    j += 1

                full_body = " ".join(bullet_body_parts)
                if len(full_body) >= 35 and not _METRIC_RE.search(full_body):
                    overlay_counter += 1
                    overlays.append(
                        {
                            "id": f"ov-{overlay_counter}",
                            "page_no": page_no,
                            "line_no": vl["line_no"],
                            "section": vl["section"],
                            "x0": round(min(g["x0"] for g in group), 1),
                            "top": round(min(g["top"] for g in group), 1),
                            "x1": round(max(g["x1"] for g in group), 1),
                            "bottom": round(max(g["bottom"] for g in group), 1),
                            "severity": "edit",
                            "category": "unquantified_bullet",
                            "title": "Add measurable impact (Google XYZ)",
                            "suggestion": (
                                "Add a concrete metric (%, $, latency, users, or scale) "
                                "using Google XYZ format."
                            ),
                        }
                    )
                i = j
            else:
                i += 1

        annotated_pages.append(
            {
                "page_no": page_no,
                "width": width,
                "height": height,
                "words": words,
                "rules": rules,
                "overlays": overlays,
            }
        )

    # Attach PDF coordinates to insertion hints
    fallback_line = last_vline or (first_page_vlines[-1] if first_page_vlines else None)
    for hint in insertion_hints:
        cat = hint.get("category")
        sec = str(hint.get("target_section") or "")
        target_vl: dict[str, Any] | None = None

        if cat == "title_gap":
            target_vl = section_heading_vline.get("summary")
            if target_vl is None and first_page_vlines:
                target_vl = first_page_vlines[min(1, len(first_page_vlines) - 1)]
        elif cat == "missing_placement":
            target_vl = section_heading_vline.get("skills") or fallback_line
        elif cat == "missing_section":
            if sec == "summary" and first_page_vlines:
                target_vl = first_page_vlines[min(1, len(first_page_vlines) - 1)]
            elif sec == "experience":
                target_vl = section_last_vline.get("summary") or (
                    first_page_vlines[min(3, len(first_page_vlines) - 1)] if first_page_vlines else None
                )
            elif sec == "skills":
                target_vl = (
                    section_heading_vline.get("experience")
                    or section_heading_vline.get("projects")
                    or fallback_line
                )
            else:
                target_vl = fallback_line
        else:
            target_vl = section_heading_vline.get(sec) or fallback_line

        if target_vl is not None:
            t_page = int(target_vl["page_no"])
            mx0, mx1, p_height = page_margins.get(t_page, (36.0, 576.0, 792.0))
            hint["page_no"] = t_page
            hint["y"] = round(min(float(target_vl["bottom"]) + 5.0, max(0.0, p_height - 16.0)), 1)
            hint["x0"] = mx0
            hint["x1"] = mx1
        elif annotated_pages:
            first_p = annotated_pages[0]
            t_page = int(first_p["page_no"])
            mx0, mx1, _p_height = page_margins.get(t_page, (36.0, 576.0, 792.0))
            hint["page_no"] = t_page
            hint["y"] = 36.0
            hint["x0"] = mx0
            hint["x1"] = mx1

    return annotated_pages


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def build_cv_preview(
    raw_text: str,
    *,
    matched_skills: list[str] | None = None,
    missing_skills: list[str] | None = None,
    target_title: str = "",
    formatting_issues: list[str] | None = None,
    sections_missing: list[str] | None = None,
    max_lines: int = 600,
    pages_layout: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, line-by-line annotated CV preview structure."""
    cap = max(1, int(max_lines))
    all_lines = (raw_text or "").splitlines()
    total_lines = len(all_lines)
    truncated = total_lines > cap
    visible_lines = all_lines[:cap]

    skill_patterns = _compile_skill_patterns(matched_skills)

    lines_out: list[dict[str, Any]] = []
    section_heading_lines: dict[str, int] = {}
    section_last_line: dict[str, int] = {}
    current_section = "header"
    last_non_blank_line_no = 1

    inline_edit_count = 0
    matched_count = 0

    for idx, raw_line in enumerate(visible_lines, start=1):
        line = _normalize_cid_line(raw_line)
        stripped = line.strip()
        if not stripped:
            lines_out.append(
                {
                    "line_no": idx,
                    "text": line,
                    "section": current_section,
                    "kind": "blank",
                    "highlights": [],
                }
            )
            continue

        last_non_blank_line_no = idx
        bullet_match = _BULLET_RE.match(line)
        detected_section = _detect_heading_section(line)

        is_role_header = False
        if detected_section is not None:
            current_section = detected_section
            kind = "heading"
            section_heading_lines.setdefault(detected_section, idx)
        elif bullet_match is not None:
            kind = "bullet"
        elif current_section in ("experience", "projects"):
            if _is_role_or_project_header(line):
                kind = "text"
                is_role_header = True
            elif _ACTION_VERB_START_RE.match(line):
                kind = "bullet"
            else:
                kind = "text"
        else:
            kind = "text"

        section_last_line[current_section] = idx
        highlights: list[dict[str, Any]] = []

        # 1. Weak/passive opening verbs on bullets (highest priority edit)
        if kind == "bullet":
            body_start, _body_end, body_text = _bullet_body_span(line, bullet_match)
            weak_match = _WEAK_VERB_RE.match(body_text)
            if weak_match is not None:
                w_start = body_start + weak_match.start()
                w_end = body_start + weak_match.end()
                highlights.append(
                    {
                        "start": w_start,
                        "end": w_end,
                        "severity": "edit",
                        "category": "weak_verb",
                        "title": "Upgrade passive opening",
                        "suggestion": (
                            "Replace with a direct ownership verb (Built, Led, Designed, Reduced) "
                            "and state the measurable result."
                        ),
                    }
                )
                inline_edit_count += 1

        # 2. Matched JD skills (good spans, non-overlapping)
        if skill_patterns:
            for skill, pattern in skill_patterns:
                for m in pattern.finditer(line):
                    s_start, s_end = m.start(), m.end()
                    if not _overlaps(s_start, s_end, highlights):
                        highlights.append(
                            {
                                "start": s_start,
                                "end": s_end,
                                "severity": "good",
                                "category": "matched_skill",
                                "title": f"Matched JD skill: {skill}",
                                "suggestion": (
                                    "Verified in your CV — keep this exact phrasing visible to ATS parsers."
                                ),
                            }
                        )
                        matched_count += 1

        highlights.sort(key=lambda h: h["start"])
        lines_out.append(
            {
                "line_no": idx,
                "text": line,
                "section": current_section,
                "kind": kind,
                "highlights": highlights,
                "_bullet_match": bullet_match,
                "_is_role_header": is_role_header,
            }
        )

    # 3. Unquantified experience/project bullet blocks (including wrapped continuations)
    i = 0
    while i < len(lines_out):
        entry = lines_out[i]
        if entry["kind"] == "bullet" and entry["section"] in ("experience", "projects"):
            body_start, body_end, first_body = _bullet_body_span(
                entry["text"], entry.get("_bullet_match")
            )
            block = [entry]
            body_parts = [first_body.strip()]
            j = i + 1
            while j < len(lines_out):
                nxt = lines_out[j]
                if (
                    nxt["kind"] != "text"
                    or nxt["section"] != entry["section"]
                    or nxt.get("_is_role_header")
                ):
                    break
                block.append(nxt)
                body_parts.append(nxt["text"].strip())
                j += 1

            full_body = " ".join(body_parts)
            if len(full_body) >= 35 and not _METRIC_RE.search(full_body):
                target_entry = entry
                target_span = (
                    (body_start, body_end)
                    if not entry["highlights"]
                    else _largest_uncovered_span(
                        body_start, body_end, entry["text"], entry["highlights"]
                    )
                )
                if target_span is None or (target_span[1] - target_span[0]) < 6:
                    for cont in block[1:]:
                        c_start, c_end, _ = _bullet_body_span(cont["text"], None)
                        c_span = (
                            (c_start, c_end)
                            if not cont["highlights"]
                            else _largest_uncovered_span(
                                c_start, c_end, cont["text"], cont["highlights"]
                            )
                        )
                        if c_span is not None and (c_span[1] - c_span[0]) >= 6:
                            target_entry = cont
                            target_span = c_span
                            break
                if target_span is not None and (target_span[1] - target_span[0]) >= 6:
                    target_entry["highlights"].append(
                        {
                            "start": target_span[0],
                            "end": target_span[1],
                            "severity": "edit",
                            "category": "unquantified_bullet",
                            "title": "Add measurable impact (Google XYZ)",
                            "suggestion": (
                                "Add a concrete metric (%, $, latency, users, or scale) "
                                "using Google XYZ format."
                            ),
                        }
                    )
                    target_entry["highlights"].sort(key=lambda h: h["start"])
                    inline_edit_count += 1
            i = j
        else:
            i += 1

    for entry in lines_out:
        entry.pop("_bullet_match", None)
        entry.pop("_is_role_header", None)

    # -----------------------------------------------------------------------
    # Insertion hints
    # -----------------------------------------------------------------------
    insertion_hints: list[dict[str, Any]] = []

    def _add_hint(
        target_line_no: int,
        target_section: str,
        category: str,
        title: str,
        suggestion: str,
    ) -> None:
        clamped_line = max(1, min(target_line_no, max(1, len(lines_out))))
        insertion_hints.append(
            {
                "id": f"hint-{len(insertion_hints) + 1}",
                "target_line_no": clamped_line,
                "target_section": target_section,
                "severity": "edit",
                "category": category,
                "title": title,
                "suggestion": suggestion,
            }
        )

    # Hint 1: Target role title gap in header/summary (first 15 lines)
    clean_title = _WS_RE.sub(" ", (target_title or "").strip())
    if clean_title:
        top_text = _WS_RE.sub(" ", " ".join(visible_lines[:15])).lower()
        if clean_title.lower() not in top_text:
            if "summary" in section_heading_lines:
                t_line = section_heading_lines["summary"]
                t_sec = "summary"
            else:
                t_line = min(2, max(1, len(lines_out)))
                t_sec = "summary" if len(lines_out) >= 2 and lines_out[t_line - 1]["section"] == "summary" else "header"
            _add_hint(
                target_line_no=t_line,
                target_section=t_sec,
                category="title_gap",
                title="Align headline with target role",
                suggestion=(
                    f"Include '{clean_title}' in your top headline or first summary sentence if accurate."
                ),
            )

    # Hint 2: Missing JD skills placement
    clean_missing: list[str] = []
    seen_missing: set[str] = set()
    for sk in missing_skills or []:
        s = str(sk or "").strip()
        if s and s.lower() not in seen_missing:
            seen_missing.add(s.lower())
            clean_missing.append(s)
    if clean_missing:
        if "skills" in section_heading_lines:
            s_line = section_heading_lines["skills"]
            s_sec = "skills"
        else:
            s_line = last_non_blank_line_no
            s_sec = lines_out[s_line - 1]["section"] if lines_out else "skills"
        _add_hint(
            target_line_no=s_line,
            target_section=s_sec,
            category="missing_placement",
            title="Place missing JD keywords here",
            suggestion=(
                "Add truthful missing skills here and back each with an Experience bullet: "
                + ", ".join(clean_missing[:6])
            ),
        )

    # Hint 3: Missing core sections
    core_missing = _extract_missing_core_sections(sections_missing, formatting_issues)
    for sec in core_missing:
        sec_key = sec.lower()
        if sec_key in section_heading_lines:
            continue
        if sec == "Summary":
            m_line = min(2, max(1, len(lines_out)))
        elif sec == "Experience":
            m_line = section_last_line.get("summary", min(4, max(1, len(lines_out))))
        elif sec == "Skills":
            m_line = section_heading_lines.get(
                "experience",
                section_heading_lines.get("projects", last_non_blank_line_no),
            )
        else:  # Education
            m_line = last_non_blank_line_no
        _add_hint(
            target_line_no=m_line,
            target_section=sec_key,
            category="missing_section",
            title=f"Add {_indefinite_article(sec)} {sec} section",
            suggestion=_MISSING_SECTION_SUGGESTIONS[sec],
        )

    annotated_pages: list[dict[str, Any]] = []
    if pages_layout:
        annotated_pages = _annotate_pages_layout(pages_layout, skill_patterns, insertion_hints)

    if annotated_pages:
        pdf_edit_count = sum(
            1
            for page in annotated_pages
            for ov in page.get("overlays") or []
            if ov.get("severity") in ("edit", "warn")
        )
        pdf_matched_count = sum(
            1
            for page in annotated_pages
            for ov in page.get("overlays") or []
            if ov.get("severity") == "good"
        )
        edit_count = pdf_edit_count + len(insertion_hints)
        final_matched_count = pdf_matched_count
    else:
        edit_count = inline_edit_count + len(insertion_hints)
        final_matched_count = matched_count

    return {
        "lines": lines_out,
        "insertion_hints": insertion_hints,
        "pages_layout": annotated_pages,
        "summary": {
            "total_lines": total_lines,
            "truncated": truncated,
            "edit_count": edit_count,
            "matched_count": final_matched_count,
        },
    }
