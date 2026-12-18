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

_ROLE_SEPARATOR_RE = re.compile(r"(?:\s(?:\||·)\s|\s[–—]\s(?=[A-Z]))")
_PAGE_NUMBER_RE = re.compile(r"^(?:page\s*)?\d+(?:\s*/\s*\d+)?$", re.I)

_EMOJI_RE = re.compile(
    r"[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0000200D]+"
)
_TITLE_LEADING_NOISE_RE = re.compile(
    r"^(?:we(?:'|’)?re\s+hiring|we\s+are\s+hiring|now\s+hiring|urgently\s+hiring|"
    r"hiring\s+now|hiring|immediate\s+opening|open\s+role|job\s+title|position|role)"
    r"\s*[:!\-–—|·]*\s*",
    re.I,
)
_TITLE_TRAILING_NOISE_RE = re.compile(
    r"\s*(?:[-–—|·!]\s*(?:join\b.*|apply\s+now\b.*|come\s+build\b.*|"
    r"we(?:'|’)?re\s+hiring\b.*|hiring\b.*))$",
    re.I,
)
_TITLE_EDGE_PUNCT_RE = re.compile(r"^[\s\-–—|·!:]+|[\s\-–—|·!:]+$")

_SENIORITY_TOKENS: frozenset[str] = frozenset(
    {
        "junior",
        "senior",
        "staff",
        "principal",
        "lead",
        "intern",
        "internship",
        "trainee",
        "entry",
        "level",
        "mid",
        "associate",
        "graduate",
        "founding",
        "head",
        "chief",
        "vp",
        "director",
        "i",
        "ii",
        "iii",
        "iv",
        "v",
        "jr",
        "sr",
    }
)
_TITLE_STOPWORDS: frozenset[str] = frozenset(
    {"of", "in", "for", "and", "the", "a", "an", "to", "with", "at", "on"}
)
_TITLE_ALIAS_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bmachine\s+learning\b", re.I), "ml"),
    (re.compile(r"\bartificial\s+intelligence\b", re.I), "ai"),
    (re.compile(r"\bnatural\s+language\s+processing\b", re.I), "nlp"),
    (re.compile(r"\bsite\s+reliability\s+engineer(?:ing)?\b", re.I), "sre"),
    (re.compile(r"\bfull[\s-]+stack\b", re.I), "fullstack"),
    (re.compile(r"\bback[\s-]+end\b", re.I), "backend"),
    (re.compile(r"\bfront[\s-]+end\b", re.I), "frontend"),
    (re.compile(r"\bdev[\s-]+ops\b", re.I), "devops"),
    (re.compile(r"\bswe\b", re.I), "software engineer"),
    (re.compile(r"\bmle\b", re.I), "ml engineer"),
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


def _is_all_caps_heading(stripped: str) -> bool:
    letters = [ch for ch in stripped if ch.isalpha()]
    return len(letters) >= 3 and all(ch.isupper() for ch in letters)


def _is_role_or_project_header(
    line: str,
    word_spans: list[tuple[int, int, dict[str, Any]]] | None = None,
) -> bool:
    stripped = line.strip()
    if not stripped or _BULLET_RE.match(line):
        return False
    if _is_bold_line(word_spans):
        return True
    if _DATE_RANGE_RE.search(stripped):
        return True
    if _ROLE_SEPARATOR_RE.search(stripped):
        return True
    if (
        len(stripped) < 35
        and not _ACTION_VERB_START_RE.match(stripped)
        and not stripped[0].islower()
        and not stripped.endswith((".", ",", ";", "!", "?"))
    ):
        return True
    return False


def _clean_target_title(raw_title: str) -> str:
    text = _EMOJI_RE.sub(" ", raw_title or "")
    text = _WS_RE.sub(" ", text).strip()
    if not text:
        return ""
    for _ in range(3):
        updated = _TITLE_LEADING_NOISE_RE.sub("", text).strip()
        if updated == text:
            break
        text = updated
    text = _TITLE_TRAILING_NOISE_RE.sub("", text).strip()
    text = _TITLE_EDGE_PUNCT_RE.sub("", text).strip()
    return _WS_RE.sub(" ", text).strip()


def _canonicalize_role_text(text: str) -> str:
    norm = text.lower()
    for pat, repl in _TITLE_ALIAS_PATTERNS:
        norm = pat.sub(repl, norm)
    norm = _NON_ALNUM_RE.sub(" ", norm)
    return _WS_RE.sub(" ", norm).strip()


def _is_headline_aligned(clean_title: str, visible_lines: list[str]) -> bool:
    if not clean_title:
        return True
    top_raw = _WS_RE.sub(" ", " ".join(visible_lines[:15])).strip()
    if not top_raw:
        return False
    if clean_title.lower() in top_raw.lower():
        return True

    title_canon = _canonicalize_role_text(clean_title)
    core_tokens = [
        tok
        for tok in title_canon.split()
        if tok not in _SENIORITY_TOKENS and tok not in _TITLE_STOPWORDS
    ]
    if not core_tokens:
        return True

    top_canon = _canonicalize_role_text(top_raw)
    if " ".join(core_tokens) in top_canon:
        return True
    top_token_set = set(top_canon.split())
    return all(tok in top_token_set for tok in core_tokens)


def _bullet_body_x0(vl: dict[str, Any]) -> float:
    word_spans = vl.get("word_spans") or []
    bullet_match = vl.get("bullet_match")
    if bullet_match is not None and word_spans:
        body_start = bullet_match.start(2)
        for s, e, w in word_spans:
            if e > body_start:
                return round(float(w.get("x0", vl["x0"])), 1)
    return float(vl["x0"])


def _is_pdf_bullet_continuation(
    vl: dict[str, Any],
    active_bullet: dict[str, Any] | None,
    active_bullet_last: dict[str, Any] | None,
) -> bool:
    if active_bullet is None or active_bullet_last is None:
        return False
    if vl["section"] != active_bullet["section"]:
        return False
    stripped = vl["text"].strip()
    if not stripped or _PAGE_NUMBER_RE.fullmatch(stripped):
        return False
    if vl.get("bullet_match") is not None:
        return False
    if _is_bold_line(vl.get("word_spans")) or _is_all_caps_heading(stripped):
        return False
    if _DATE_RANGE_RE.search(stripped) or _ROLE_SEPARATOR_RE.search(stripped):
        return False
    if abs(float(vl["size"]) - float(active_bullet["size"])) > 1.5:
        return False

    bullet_x0 = float(active_bullet["x0"])
    body_x0 = _bullet_body_x0(active_bullet)
    vl_x0 = float(vl["x0"])
    if vl_x0 < bullet_x0 - 6.0 or vl_x0 > body_x0 + 24.0:
        return False

    prev_text = str(active_bullet_last["text"] or "").rstrip()
    ends_sentence = prev_text.endswith((".", "!", "?"))

    if vl["page_no"] == active_bullet_last["page_no"]:
        prev_h = max(8.0, float(active_bullet_last["bottom"]) - float(active_bullet_last["top"]))
        v_gap = float(vl["top"]) - float(active_bullet_last["bottom"])
        line_step = float(vl["top"]) - float(active_bullet_last["top"])
        if v_gap < -2.0 or line_step > max(16.0, prev_h * 1.8):
            return False
        if (
            active_bullet.get("bullet_match") is None
            and _ACTION_VERB_START_RE.match(stripped)
            and ends_sentence
        ):
            return False
        return True

    if vl["page_no"] == active_bullet_last["page_no"] + 1:
        starts_cont = stripped[0].islower() or stripped[0] in ",;)"
        if ends_sentence and not starts_cont:
            return False
        if _ACTION_VERB_START_RE.match(stripped) and ends_sentence:
            return False
        return True

    return False


def _is_text_bullet_continuation(
    line: str,
    active_bullet_entry: dict[str, Any] | None,
    prev_entry: dict[str, Any] | None,
) -> bool:
    if active_bullet_entry is None or prev_entry is None:
        return False
    if prev_entry.get("kind") == "blank":
        return False
    stripped = line.strip()
    if not stripped or _PAGE_NUMBER_RE.fullmatch(stripped):
        return False
    if _BULLET_RE.match(line) or _is_all_caps_heading(stripped):
        return False
    if _DATE_RANGE_RE.search(stripped) or _ROLE_SEPARATOR_RE.search(stripped):
        return False
    prev_text = str(prev_entry.get("text") or "").rstrip()
    ends_sentence = prev_text.endswith((".", "!", "?"))
    if (
        active_bullet_entry.get("_bullet_match") is None
        and _ACTION_VERB_START_RE.match(stripped)
        and ends_sentence
    ):
        return False
    return True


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
    page_records: list[dict[str, Any]] = []
    overlays_by_page: dict[int, list[dict[str, Any]]] = {}
    page_margins: dict[int, tuple[float, float, float]] = {}
    section_heading_vline: dict[str, dict[str, Any]] = {}
    section_last_vline: dict[str, dict[str, Any]] = {}
    first_page_vlines: list[dict[str, Any]] = []
    all_vlines: list[dict[str, Any]] = []
    last_vline: dict[str, Any] | None = None

    current_section = "header"
    global_line_no = 0
    overlay_counter = 0
    active_bullet: dict[str, Any] | None = None
    active_bullet_last: dict[str, Any] | None = None

    # Stage A: Group words into visual lines and classify across pages with continuation tracking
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
        overlays_by_page[page_no] = []

        vlines = _group_page_words_into_lines(words)
        for vl in vlines:
            global_line_no += 1
            line_text = vl["text"]
            stripped = line_text.strip()
            word_spans = vl["word_spans"]
            bullet_match = _BULLET_RE.match(line_text)
            detected_sec = _detect_heading_section(line_text)

            vl["page_no"] = page_no
            vl["line_no"] = global_line_no
            vl["bullet_match"] = bullet_match
            vl["_continues_bullet"] = False
            vl["_is_page_number"] = bool(_PAGE_NUMBER_RE.fullmatch(stripped))

            if detected_sec is not None:
                current_section = detected_sec
                kind = "heading"
                active_bullet = None
                active_bullet_last = None
            elif vl["_is_page_number"]:
                kind = "text"
            elif bullet_match is not None:
                kind = "bullet"
                if current_section in ("experience", "projects"):
                    active_bullet = vl
                    active_bullet_last = vl
                else:
                    active_bullet = None
                    active_bullet_last = None
            elif current_section in ("experience", "projects"):
                vl["section"] = current_section
                if _is_pdf_bullet_continuation(vl, active_bullet, active_bullet_last):
                    kind = "text"
                    vl["_continues_bullet"] = True
                    active_bullet_last = vl
                elif _is_role_or_project_header(line_text, word_spans):
                    kind = "header"
                    active_bullet = None
                    active_bullet_last = None
                elif _ACTION_VERB_START_RE.match(line_text):
                    kind = "bullet"
                    active_bullet = vl
                    active_bullet_last = vl
                else:
                    kind = "text"
                    active_bullet = None
                    active_bullet_last = None
            else:
                kind = "text"
                active_bullet = None
                active_bullet_last = None

            vl["section"] = current_section
            vl["kind"] = kind

            if kind == "heading":
                section_heading_vline.setdefault(current_section, vl)
            section_last_vline[current_section] = vl
            if page_no == 1:
                first_page_vlines.append(vl)
            last_vline = vl
            all_vlines.append(vl)

        page_records.append(
            {
                "page_no": page_no,
                "width": width,
                "height": height,
                "words": words,
                "rules": rules,
                "vlines": vlines,
            }
        )

    # Stage B: Assemble full bullet groups across lines and page breaks
    bullet_groups: list[tuple[dict[str, Any], list[dict[str, Any]], str]] = []
    i = 0
    while i < len(all_vlines):
        vl = all_vlines[i]
        if vl["kind"] == "bullet" and vl["section"] in ("experience", "projects"):
            _b_start, _b_end, first_body = _bullet_body_span(vl["text"], vl["bullet_match"])
            group = [vl]
            bullet_body_parts = [first_body.strip()]
            j = i + 1
            while j < len(all_vlines):
                nxt = all_vlines[j]
                if nxt.get("_is_page_number"):
                    j += 1
                    continue
                if not nxt.get("_continues_bullet") or nxt["section"] != vl["section"]:
                    break
                group.append(nxt)
                bullet_body_parts.append(nxt["text"].strip())
                j += 1
            full_body = " ".join(p for p in bullet_body_parts if p)
            vl["_full_body"] = full_body
            bullet_groups.append((vl, group, full_body))
            i = j
        else:
            i += 1

    # Stage C1 (Pass 1): Precise weak opening verbs and matched JD skills per visual line
    for rec in page_records:
        page_no = rec["page_no"]
        overlays = overlays_by_page[page_no]
        for vl in rec["vlines"]:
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
                                "rects": [
                                    {"x0": box[0], "top": box[1], "x1": box[2], "bottom": box[3]}
                                ],
                                "severity": "edit",
                                "category": "weak_verb",
                                "title": "Upgrade passive opening",
                                "source_text": str(vl.get("_full_body") or body_text.strip()),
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
                                    "rects": [
                                        {"x0": box[0], "top": box[1], "x1": box[2], "bottom": box[3]}
                                    ],
                                    "severity": "good",
                                    "category": "matched_skill",
                                    "title": f"Matched JD skill: {skill}",
                                    "suggestion": (
                                        "Verified in your CV — keep this exact phrasing visible to ATS parsers."
                                    ),
                                }
                            )

    # Stage C2 (Pass 2): Unquantified experience/project bullets evaluated over full joined text
    for vl, group, full_body in bullet_groups:
        if len(full_body) >= 35 and not _METRIC_RE.search(full_body):
            overlay_counter += 1
            ov_id = f"ov-{overlay_counter}"
            by_page: dict[int, list[dict[str, Any]]] = {}
            for g in group:
                by_page.setdefault(int(g["page_no"]), []).append(g)
            for seg_page_no, seg_lines in by_page.items():
                rects = [
                    {
                        "x0": g["x0"],
                        "top": g["top"],
                        "x1": g["x1"],
                        "bottom": g["bottom"],
                    }
                    for g in seg_lines
                ]
                overlays_by_page[seg_page_no].append(
                    {
                        "id": ov_id,
                        "page_no": seg_page_no,
                        "line_no": seg_lines[0]["line_no"],
                        "section": vl["section"],
                        "x0": round(min(r["x0"] for r in rects), 1),
                        "top": round(min(r["top"] for r in rects), 1),
                        "x1": round(max(r["x1"] for r in rects), 1),
                        "bottom": round(max(r["bottom"] for r in rects), 1),
                        "rects": rects,
                        "severity": "edit",
                        "category": "unquantified_bullet",
                        "title": "Add measurable impact (Google XYZ)",
                        "source_text": full_body,
                        "suggestion": (
                            "Add a concrete metric (%, $, latency, users, or scale) "
                            "using Google XYZ format."
                        ),
                    }
                )

    annotated_pages: list[dict[str, Any]] = [
        {
            "page_no": rec["page_no"],
            "width": rec["width"],
            "height": rec["height"],
            "words": rec["words"],
            "rules": rec["rules"],
            "overlays": overlays_by_page[rec["page_no"]],
        }
        for rec in page_records
    ]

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
    headline_aligned: bool | None = None,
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
    active_text_bullet: dict[str, Any] | None = None
    prev_text_entry: dict[str, Any] | None = None

    for idx, raw_line in enumerate(visible_lines, start=1):
        line = _normalize_cid_line(raw_line)
        stripped = line.strip()
        if not stripped:
            blank_entry = {
                "line_no": idx,
                "text": line,
                "section": current_section,
                "kind": "blank",
                "highlights": [],
            }
            lines_out.append(blank_entry)
            active_text_bullet = None
            prev_text_entry = blank_entry
            continue

        last_non_blank_line_no = idx
        bullet_match = _BULLET_RE.match(line)
        detected_section = _detect_heading_section(line)

        is_role_header = False
        if detected_section is not None:
            current_section = detected_section
            kind = "heading"
            section_heading_lines.setdefault(detected_section, idx)
            active_text_bullet = None
        elif bullet_match is not None:
            kind = "bullet"
        elif current_section in ("experience", "projects"):
            if _is_text_bullet_continuation(line, active_text_bullet, prev_text_entry):
                kind = "text"
            elif _is_role_or_project_header(line):
                kind = "text"
                is_role_header = True
                active_text_bullet = None
            elif _ACTION_VERB_START_RE.match(line):
                kind = "bullet"
            else:
                kind = "text"
                active_text_bullet = None
        else:
            kind = "text"
            active_text_bullet = None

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
        line_entry = {
            "line_no": idx,
            "text": line,
            "section": current_section,
            "kind": kind,
            "highlights": highlights,
            "_bullet_match": bullet_match,
            "_is_role_header": is_role_header,
        }
        lines_out.append(line_entry)
        if kind == "bullet" and current_section in ("experience", "projects"):
            active_text_bullet = line_entry
        prev_text_entry = line_entry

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
    clean_title = _clean_target_title(target_title)
    if clean_title:
        is_aligned = (
            headline_aligned
            if headline_aligned is not None
            else _is_headline_aligned(clean_title, visible_lines)
        )
        if not is_aligned:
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
        pdf_edit_ids = {
            str(ov.get("id") or f"{page.get('page_no')}:{idx_ov}")
            for page in annotated_pages
            for idx_ov, ov in enumerate(page.get("overlays") or [])
            if ov.get("severity") in ("edit", "warn")
        }
        pdf_matched_ids = {
            str(ov.get("id") or f"{page.get('page_no')}:{idx_ov}")
            for page in annotated_pages
            for idx_ov, ov in enumerate(page.get("overlays") or [])
            if ov.get("severity") == "good"
        }
        pdf_edit_count = len(pdf_edit_ids)
        pdf_matched_count = len(pdf_matched_ids)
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


# ---------------------------------------------------------------------------
# Metric-prompt binding (P3A-WP1)
# ---------------------------------------------------------------------------

_ALNUM_TOKEN_RE = re.compile(r"[a-z0-9]+")
_METRIC_BIND_MIN_SCORE = 0.45
_METRIC_BIND_AMBIGUITY_MARGIN = 0.08
_METRIC_BIND_EXACT_MIN_CHARS = 24
_METRIC_BIND_EXACT_MIN_OVERLAP = 0.92


def _is_exact_substring_match(source_norm: str, prompt_norm: str) -> bool:
    if not source_norm or not prompt_norm or source_norm == prompt_norm:
        return False
    if len(source_norm) >= _METRIC_BIND_EXACT_MIN_CHARS and source_norm in prompt_norm:
        return (len(source_norm) / len(prompt_norm)) >= _METRIC_BIND_EXACT_MIN_OVERLAP
    if len(prompt_norm) >= _METRIC_BIND_EXACT_MIN_CHARS and prompt_norm in source_norm:
        return (len(prompt_norm) / len(source_norm)) >= _METRIC_BIND_EXACT_MIN_OVERLAP
    return False


def _normalize_for_binding(text: str) -> tuple[str, list[str]]:
    cleaned = _CID_TOKEN_RE.sub(" ", text or "").strip()
    bullet_match = _BULLET_RE.match(cleaned)
    if bullet_match is not None:
        cleaned = bullet_match.group(2)
    tokens = _ALNUM_TOKEN_RE.findall(cleaned.lower())
    return " ".join(tokens), tokens


def _prompt_section(mp: dict[str, Any]) -> str:
    sec = str(mp.get("section") or "").strip().lower()
    if sec:
        return sec
    target_path = str(mp.get("target_path") or "").strip().lower()
    if target_path:
        return target_path.split("[", 1)[0].split(".", 1)[0]
    return ""


def _score_bullet_match(
    source_norm: str,
    source_tokens: list[str],
    prompt_norm: str,
    prompt_tokens: list[str],
    source_section: str = "",
    prompt_section: str = "",
) -> float:
    if not source_tokens or not prompt_tokens:
        return 0.0

    if source_norm == prompt_norm:
        score = 1.0
    else:
        sub_score = 0.0
        if len(source_norm) >= 12 and source_norm in prompt_norm:
            sub_score = min(0.95, 0.55 + 0.40 * (len(source_norm) / len(prompt_norm)))
        elif len(prompt_norm) >= 12 and prompt_norm in source_norm:
            sub_score = min(0.95, 0.55 + 0.40 * (len(prompt_norm) / len(source_norm)))

        set_a = set(source_tokens)
        set_b = set(prompt_tokens)
        inter = len(set_a & set_b)
        if inter == 0:
            token_score = 0.0
        else:
            dice = (2.0 * inter) / (len(set_a) + len(set_b))
            min_len = min(len(set_a), len(set_b))
            if min_len >= 4:
                containment = inter / min_len
                token_score = 0.5 * dice + 0.5 * containment
            else:
                token_score = inter / len(set_a | set_b)
        score = max(sub_score, token_score)

    if score > 0.0 and source_section and prompt_section and source_section != prompt_section:
        score = max(0.0, score - 0.08)
    return score


def _overlay_bbox_text(overlay: dict[str, Any], words: list[dict[str, Any]]) -> str:
    if not words:
        return ""
    try:
        ox0 = float(overlay.get("x0", 0.0)) - 2.0
        otop = float(overlay.get("top", 0.0)) - 2.0
        ox1 = float(overlay.get("x1", 0.0)) + 2.0
        obottom = float(overlay.get("bottom", 0.0)) + 2.0
    except (TypeError, ValueError):
        return ""
    if ox1 <= ox0 or obottom <= otop:
        return ""
    matched: list[tuple[float, float, str]] = []
    for w in words:
        if not isinstance(w, dict):
            continue
        wt = str(w.get("t") or w.get("text") or "").strip()
        if not wt:
            continue
        try:
            wx0 = float(w.get("x0", 0.0))
            wx1 = float(w.get("x1", wx0))
            wtop = float(w.get("top", 0.0))
            wbottom = float(w.get("bottom", wtop))
        except (TypeError, ValueError):
            continue
        cx = (wx0 + wx1) / 2.0
        cy = (wtop + wbottom) / 2.0
        if ox0 <= cx <= ox1 and otop <= cy <= obottom:
            matched.append((round(wtop / 3.0), wx0, wt))
    matched.sort(key=lambda item: (item[0], item[1]))
    return " ".join(t for _, _, t in matched)


def _build_line_block_texts(lines: list[dict[str, Any]]) -> dict[int, str]:
    """Map each line_no to its full bullet-block text (joining wrapped continuations)."""
    block_texts: dict[int, str] = {}
    n = len(lines)
    i = 0
    while i < n:
        entry = lines[i]
        if not isinstance(entry, dict):
            i += 1
            continue
        line_no = entry.get("line_no")
        text = str(entry.get("text") or "").strip()
        if entry.get("kind") == "bullet":
            parts = [text]
            group_nos: list[int] = [line_no] if isinstance(line_no, int) else []
            sec = str(entry.get("section") or "")
            j = i + 1
            while j < n:
                nxt = lines[j]
                if not isinstance(nxt, dict):
                    break
                if nxt.get("kind") != "text" or str(nxt.get("section") or "") != sec:
                    break
                nxt_text = str(nxt.get("text") or "").strip()
                if not nxt_text:
                    break
                parts.append(nxt_text)
                nxt_no = nxt.get("line_no")
                if isinstance(nxt_no, int):
                    group_nos.append(nxt_no)
                j += 1
            full_text = " ".join(parts)
            for ln_no in group_nos:
                block_texts[ln_no] = full_text
            i = j
        else:
            if isinstance(line_no, int) and text:
                block_texts[line_no] = text
            i += 1
    return block_texts


def _bind_target(
    target: dict[str, Any],
    source_text: str,
    source_section: str,
    indexed_prompts: list[tuple[str, str, str, list[str], str]],
) -> None:
    source_norm, source_tokens = _normalize_for_binding(source_text)
    if not source_tokens:
        return

    scored: list[tuple[float, bool, bool, str, str]] = []
    for mp_id, mp_orig, mp_norm, mp_tokens, mp_sec in indexed_prompts:
        score = _score_bullet_match(
            source_norm,
            source_tokens,
            mp_norm,
            mp_tokens,
            source_section=source_section,
            prompt_section=mp_sec,
        )
        section_conflict = bool(source_section and mp_sec and source_section != mp_sec)
        is_identical = (source_norm == mp_norm) and not section_conflict
        is_exact_sub = _is_exact_substring_match(source_norm, mp_norm) and not section_conflict
        if score >= _METRIC_BIND_MIN_SCORE or is_identical or is_exact_sub:
            scored.append((score, is_identical, is_exact_sub, mp_id, mp_orig))

    if not scored:
        return

    scored.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    best_score, best_identical, best_exact_sub, best_id, best_orig = scored[0]
    exact_matches = [item for item in scored if item[1]]
    close_candidates = [
        item for item in scored if (best_score - item[0]) < _METRIC_BIND_AMBIGUITY_MARGIN
    ]

    can_auto_bind = best_identical and len(exact_matches) == 1 and len(close_candidates) == 1
    if can_auto_bind:
        target.pop("metric_prompt_candidates", None)
        target["metric_prompt_id"] = best_id
        target["original_bullet_text"] = best_orig
    else:
        target.pop("metric_prompt_id", None)
        target.pop("original_bullet_text", None)
        target["metric_prompt_candidates"] = [mp_id for _, _, _, mp_id, _ in scored]


def _is_edit_item(item: dict[str, Any]) -> bool:
    return item.get("kind") == "edit" or item.get("severity") == "edit"


def bind_preview_metric_prompts(
    cv_preview: dict[str, Any] | None,
    cv_ast: dict[str, Any] | None,
) -> None:
    """Bind edit overlays/lines/notes in ``cv_preview`` to ``cv_ast['metric_prompts']``."""
    if not isinstance(cv_preview, dict) or not isinstance(cv_ast, dict):
        return
    raw_prompts = cv_ast.get("metric_prompts")
    if not isinstance(raw_prompts, list) or not raw_prompts:
        return

    indexed_prompts: list[tuple[str, str, str, list[str], str]] = []
    for mp in raw_prompts:
        if not isinstance(mp, dict):
            continue
        mp_id = str(mp.get("id") or "").strip()
        mp_orig = str(mp.get("original_text") or mp.get("bullet_text") or "").strip()
        if not mp_id or not mp_orig:
            continue
        mp_norm, mp_tokens = _normalize_for_binding(mp_orig)
        if not mp_tokens:
            continue
        indexed_prompts.append((mp_id, mp_orig, mp_norm, mp_tokens, _prompt_section(mp)))

    if not indexed_prompts:
        return

    raw_lines = cv_preview.get("lines")
    lines_list = raw_lines if isinstance(raw_lines, list) else []
    line_block_texts = _build_line_block_texts(lines_list)

    # 1. Bind pages_layout[*].overlays
    pages_layout = cv_preview.get("pages_layout")
    if isinstance(pages_layout, list):
        for page in pages_layout:
            if not isinstance(page, dict):
                continue
            overlays = page.get("overlays")
            if not isinstance(overlays, list):
                continue
            words = page.get("words") if isinstance(page.get("words"), list) else []
            for ov in overlays:
                if not isinstance(ov, dict) or not _is_edit_item(ov):
                    continue
                source_text = str(
                    ov.get("source_text")
                    or ov.get("bullet_text")
                    or ov.get("original_bullet_text")
                    or ov.get("text")
                    or ""
                ).strip()
                if not source_text:
                    source_text = _overlay_bbox_text(ov, words)
                if not source_text and isinstance(ov.get("line_no"), int):
                    source_text = line_block_texts.get(ov["line_no"], "")
                if not source_text:
                    continue
                ov_sec = str(ov.get("section") or "").strip().lower()
                _bind_target(ov, source_text, ov_sec, indexed_prompts)

    # 2. Bind lines[*].highlights (and edit-kind line entries if present)
    for entry in lines_list:
        if not isinstance(entry, dict):
            continue
        line_no = entry.get("line_no")
        line_text = (
            line_block_texts.get(line_no, "")
            if isinstance(line_no, int)
            else str(entry.get("text") or "").strip()
        )
        if not line_text:
            line_text = str(entry.get("text") or "").strip()
        entry_sec = str(entry.get("section") or "").strip().lower()
        highlights = entry.get("highlights")
        if isinstance(highlights, list):
            for hl in highlights:
                if not isinstance(hl, dict) or not _is_edit_item(hl):
                    continue
                hl_text = str(hl.get("source_text") or hl.get("text") or line_text).strip()
                if hl_text:
                    _bind_target(hl, hl_text, entry_sec, indexed_prompts)
        elif _is_edit_item(entry) and line_text:
            _bind_target(entry, line_text, entry_sec, indexed_prompts)

    # 3. Bind optional notes[*]
    raw_notes = cv_preview.get("notes")
    if isinstance(raw_notes, list):
        for note in raw_notes:
            if not isinstance(note, dict) or not _is_edit_item(note):
                continue
            note_text = str(
                note.get("source_text")
                or note.get("bullet_text")
                or note.get("original_bullet_text")
                or note.get("text")
                or ""
            ).strip()
            if not note_text and isinstance(note.get("line_no"), int):
                note_text = line_block_texts.get(note["line_no"], "")
            if not note_text:
                continue
            note_sec = str(note.get("section") or "").strip().lower()
            _bind_target(note, note_text, note_sec, indexed_prompts)
