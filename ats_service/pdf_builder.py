"""Clean-room ATS PDF builder and sandboxed self-verification pipeline.

ADR 0005 compliant: zero ``job_hunter`` imports, 100% deterministic (no LLM),
zero disk writes (streams to ``io.BytesIO``), and bounded for 1 GB RAM
Lightsail deployments as well as ``VERCEL=1`` serverless execution.
"""
from __future__ import annotations

import ctypes
import io
import multiprocessing
import os
import re
import resource
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fpdf import FPDF
from fpdf.output import OutputProducer

from ats_service.cv_ast import (  # noqa: E402
    CVDocumentAST,
    EducationEntry,
    ProjectEntry,
    RoleEntry,
    StyleTokens,
    ast_to_plain_text,
    validate_payload_size,
)

# ---------------------------------------------------------------------------
# Sandbox & Rendering Constants
# ---------------------------------------------------------------------------

BUILDER_RLIMIT_AS_BYTES = 384 * 1024 * 1024  # 384 MiB
BUILDER_RLIMIT_CPU_SECONDS = 5
BUILDER_WALL_TIMEOUT_SECONDS = 8.0
_PR_SET_NO_NEW_PRIVS = 38

ERR_BUILD_TIMEOUT = "ERR_BUILD_TIMEOUT"
ERR_BUILD_FAILED = "ERR_BUILD_FAILED"

_FONT_SEARCH_DIRS: tuple[Path, ...] = (
    Path("/usr/share/fonts/liberation"),
    Path("/usr/share/fonts/truetype/liberation"),
    Path("/usr/share/fonts/TTF"),
    Path("/usr/share/fonts/truetype/dejavu"),
)

_FONT_CANDIDATES: tuple[tuple[str, dict[str, str]], ...] = (
    (
        "LiberationSans",
        {
            "": "LiberationSans-Regular.ttf",
            "B": "LiberationSans-Bold.ttf",
            "I": "LiberationSans-Italic.ttf",
            "BI": "LiberationSans-BoldItalic.ttf",
        },
    ),
    (
        "DejaVuSans",
        {
            "": "DejaVuSans.ttf",
            "B": "DejaVuSans-Bold.ttf",
            "I": "DejaVuSans-Oblique.ttf",
            "BI": "DejaVuSans-BoldOblique.ttf",
        },
    ),
)

_DEFAULT_ACCENT_HEX = "#1e3a5f"
_TEXT_PRIMARY_RGB = (17, 24, 39)      # #111827
_TEXT_SECONDARY_RGB = (55, 65, 81)    # #374151
_TEXT_MUTED_RGB = (75, 85, 99)        # #4b5563
_RULE_MUTED_RGB = (203, 213, 225)     # #cbd5e1

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_URL_SCHEME_STRIP_RE = re.compile(r"^(?:https?://(?:www\.)?|mailto:)", re.IGNORECASE)
_LATIN1_REPLACEMENTS: dict[str, str] = {
    "\u2022": "-",
    "\u25cf": "-",
    "\u25aa": "-",
    "\u25e6": "-",
    "\u2013": "-",
    "\u2014": "-",
    "\u2212": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2026": "...",
    "\u00a0": " ",
}


class PdfBuildError(Exception):
    """Structured error raised when PDF build or sandbox verification fails."""

    def __init__(self, code: str, message: str, http_status: int = 422) -> None:
        self.code = code
        self.message = message
        self.http_status = http_status
        super().__init__(message)


@dataclass(frozen=True)
class _DensitySpec:
    name_pt: float
    headline_pt: float
    meta_pt: float
    section_pt: float
    entry_title_pt: float
    entry_sub_pt: float
    body_pt: float
    line_h: float
    meta_line_h: float
    section_gap: float
    entry_gap: float
    bullet_gap: float
    rule_gap: float


_DENSITY_PRESETS: dict[str, _DensitySpec] = {
    "compact": _DensitySpec(
        name_pt=16.5,
        headline_pt=9.6,
        meta_pt=8.4,
        section_pt=9.8,
        entry_title_pt=9.4,
        entry_sub_pt=8.8,
        body_pt=9.0,
        line_h=4.0,
        meta_line_h=3.8,
        section_gap=3.2,
        entry_gap=2.0,
        bullet_gap=0.5,
        rule_gap=1.6,
    ),
    "standard": _DensitySpec(
        name_pt=18.0,
        headline_pt=10.4,
        meta_pt=9.0,
        section_pt=10.6,
        entry_title_pt=10.0,
        entry_sub_pt=9.4,
        body_pt=9.8,
        line_h=4.5,
        meta_line_h=4.2,
        section_gap=4.4,
        entry_gap=2.8,
        bullet_gap=0.8,
        rule_gap=2.0,
    ),
    "comfortable": _DensitySpec(
        name_pt=19.5,
        headline_pt=11.0,
        meta_pt=9.5,
        section_pt=11.4,
        entry_title_pt=10.6,
        entry_sub_pt=9.8,
        body_pt=10.5,
        line_h=5.0,
        meta_line_h=4.6,
        section_gap=5.5,
        entry_gap=3.5,
        bullet_gap=1.1,
        rule_gap=2.4,
    ),
}


# ---------------------------------------------------------------------------
# Color, Font, and Text Helpers
# ---------------------------------------------------------------------------


def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    raw = (hex_color or _DEFAULT_ACCENT_HEX).strip()
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", raw):
        return (int(raw[1:3], 16), int(raw[3:5], 16), int(raw[5:7], 16))
    return (30, 58, 95)


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _chan(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _chan(r) + 0.7152 * _chan(g) + 0.0722 * _chan(b)


def _contrast_against_white(rgb: tuple[int, int, int]) -> float:
    return 1.05 / (_relative_luminance(rgb) + 0.05)


def _wcag_safe_accent_rgb(accent_hex: str, min_contrast: float = 4.5) -> tuple[int, int, int]:
    """Ensure accent color meets WCAG AA contrast (>= 4.5:1) against white."""
    r, g, b = _parse_hex_rgb(accent_hex)
    if _contrast_against_white((r, g, b)) >= min_contrast:
        return (r, g, b)

    # Iteratively darken while preserving hue until contrast >= min_contrast.
    for step in range(1, 21):
        factor = 1.0 - (step * 0.045)
        cand = (max(0, int(r * factor)), max(0, int(g * factor)), max(0, int(b * factor)))
        if _contrast_against_white(cand) >= min_contrast:
            return cand
    return (30, 58, 95)


def _discover_ttf_family() -> tuple[str, dict[str, Path]] | None:
    """Auto-discover LiberationSans or DejaVuSans TTF font files on disk."""
    for family_name, style_files in _FONT_CANDIDATES:
        for base_dir in _FONT_SEARCH_DIRS:
            if not base_dir.is_dir():
                continue
            found: dict[str, Path] = {}
            for style_key, filename in style_files.items():
                candidate = base_dir / filename
                if candidate.is_file():
                    found[style_key] = candidate
            if "" in found:
                # Fill any missing style with Regular so set_font never fails.
                reg = found[""]
                for style_key in ("B", "I", "BI"):
                    found.setdefault(style_key, reg)
                return family_name, found
    return None


def _safe_text(text: str, *, unicode_font: bool) -> str:
    if not text:
        return ""
    if unicode_font:
        return text
    out = text
    for src, dst in _LATIN1_REPLACEMENTS.items():
        if src in out:
            out = out.replace(src, dst)
    return out.encode("latin-1", errors="replace").decode("latin-1")


def _display_link_label(url: str) -> str:
    clean = _URL_SCHEME_STRIP_RE.sub("", url.strip()).rstrip("/")
    return clean or url.strip()


_MAX_INLINE_LINKS = 64
_MAX_INLINE_ANCHOR_CHARS = 240
_MAX_INLINE_URL_CHARS = 500
_INLINE_CONTROL_BIDI_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_URL_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_MAILBOX_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


def _is_safe_clickable_url(url: str) -> bool:
    if not isinstance(url, str):
        return False
    cleaned = url.strip()
    if not cleaned or len(cleaned) > _MAX_INLINE_URL_CHARS:
        return False
    if _URL_CONTROL_RE.search(cleaned) or any(ch.isspace() for ch in cleaned):
        return False
    try:
        parsed = urlparse(cleaned)
        _ = parsed.port
    except ValueError:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme in {"http", "https"}:
        hostname = parsed.hostname
        if not hostname or any(ch.isspace() for ch in hostname):
            return False
        if hostname.startswith(".") or hostname.endswith(".") or ".." in hostname:
            return False
        return True
    if scheme == "mailto":
        if parsed.netloc:
            return False
        mailbox = (parsed.path or "").strip()
        return bool(mailbox and _MAILBOX_RE.match(mailbox))
    return False


def _normalize_inline_links(raw_links: Any) -> list[tuple[str, str]]:
    """Validate and deduplicate (anchor, url) pairs from dicts or InlineLink models."""
    if not raw_links or not isinstance(raw_links, (list, tuple)):
        return []
    ordered: list[tuple[str, str]] = []
    seen_url_by_anchor: dict[str, str] = {}
    conflicted_anchors: set[str] = set()
    for item in raw_links:
        if isinstance(item, dict):
            raw_anchor = item.get("anchor")
            raw_url = item.get("url")
        else:
            raw_anchor = getattr(item, "anchor", None)
            raw_url = getattr(item, "url", None)
        if not isinstance(raw_anchor, str) or not isinstance(raw_url, str):
            continue
        anchor = _INLINE_CONTROL_BIDI_RE.sub("", raw_anchor)
        anchor = re.sub(r"[\r\n\t]+", " ", anchor).strip()
        url = raw_url.strip()
        if not anchor or len(anchor) > _MAX_INLINE_ANCHOR_CHARS:
            continue
        if not _is_safe_clickable_url(url):
            continue
        if anchor in conflicted_anchors:
            continue
        prev = seen_url_by_anchor.get(anchor)
        if prev is not None:
            if prev != url:
                conflicted_anchors.add(anchor)
                ordered = [(a, u) for a, u in ordered if a != anchor]
            continue
        seen_url_by_anchor[anchor] = url
        ordered.append((anchor, url))
    return ordered[:_MAX_INLINE_LINKS]


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _build_anchor_pattern(anchor: str) -> re.Pattern[str] | None:
    tokens = [re.escape(tok) for tok in anchor.split() if tok]
    if not tokens:
        return None
    return re.compile(r"\s+".join(tokens))


def _find_unclaimed_whole_token_matches(
    text: str,
    pattern: re.Pattern[str],
    occupied: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    matches: list[tuple[int, int]] = []
    text_len = len(text)
    for m in pattern.finditer(text):
        start, end = m.span()
        if start == end:
            continue
        if start > 0 and _is_word_char(text[start - 1]):
            continue
        if end < text_len and _is_word_char(text[end]):
            continue
        if any(start < occ_end and end > occ_start for occ_start, occ_end in occupied):
            continue
        matches.append((start, end))
    return matches


def _resolve_inline_spans(
    text: str,
    inline_links: list[tuple[str, str]] | None,
) -> list[tuple[int, int, str]]:
    """Return sorted non-overlapping (start, end, url) spans matching ``text`` uniquely."""
    if not text or not inline_links:
        return []
    ranked = sorted(
        enumerate(inline_links),
        key=lambda item: (-len(item[1][0]), item[0]),
    )
    occupied: list[tuple[int, int]] = []
    spans: list[tuple[int, int, str]] = []
    for _idx, (anchor, url) in ranked:
        if not anchor or not _is_safe_clickable_url(url):
            continue
        pattern = _build_anchor_pattern(anchor)
        if pattern is None:
            continue
        hits = _find_unclaimed_whole_token_matches(text, pattern, occupied)
        if len(hits) == 1:
            start, end = hits[0]
            occupied.append((start, end))
            spans.append((start, end, url))
    spans.sort(key=lambda s: s[0])
    return spans


def _map_lines_to_source_offsets(source: str, lines: list[str]) -> list[tuple[int, int]]:
    """Map dry-run wrapped lines monotonically to [start, end) offsets in ``source``."""
    spans: list[tuple[int, int]] = []
    pos = 0
    src_len = len(source)
    for line in lines:
        if not line:
            spans.append((pos, pos))
            continue
        while pos < src_len and source[pos] in (" ", "\t", "\r", "\n") and not source.startswith(line, pos):
            pos += 1
        if source.startswith(line, pos):
            end = pos + len(line)
            spans.append((pos, end))
            pos = end
            continue
        idx = source.find(line, pos)
        if idx >= 0:
            spans.append((idx, idx + len(line)))
            pos = idx + len(line)
            continue
        stripped = line.rstrip(" ")
        if stripped and source.startswith(stripped, pos):
            end = pos + len(stripped)
            spans.append((pos, end))
            pos = end
            continue
        idx2 = source.find(stripped, pos) if stripped else -1
        if idx2 >= 0:
            spans.append((idx2, idx2 + len(stripped)))
            pos = idx2 + len(stripped)
            continue
        spans.append((pos, pos))
    return spans


def _collect_rendered_body_texts(pdf: _ATSPDF, ast: CVDocumentAST) -> list[str]:
    """Collect sanitized body text fields matching what render_ats_pdf_bytes emits."""
    texts: list[str] = []
    if ast.summary.strip():
        for para in ast.summary.splitlines():
            p = para.strip()
            if p:
                texts.append(pdf.txt(p))

    for role in ast.experience:
        primary = role.title or role.company or "Role"
        texts.append(pdf.txt(primary))
        sub_parts = [p for p in (role.company if role.title else "", role.location) if p]
        if sub_parts:
            texts.append(pdf.txt(" — ".join(sub_parts)))
        for b in role.bullets:
            texts.append(pdf.txt(b))

    for proj in ast.projects:
        has_explicit_url = bool(proj.url and _is_safe_clickable_url(proj.url))
        if not has_explicit_url:
            primary = proj.name or proj.role or "Project"
            texts.append(pdf.txt(primary))
        sub_parts = []
        if proj.role and proj.name:
            sub_parts.append(proj.role)
        if proj.tech_stack:
            sub_parts.append("Tech: " + ", ".join(proj.tech_stack))
        if has_explicit_url:
            sub_parts.append(_display_link_label(proj.url))
        if sub_parts:
            texts.append(pdf.txt(" | ".join(sub_parts)))
        for b in proj.bullets:
            texts.append(pdf.txt(b))

    valid_skill_groups = [g for g in ast.skill_groups if g.category and g.items]
    if valid_skill_groups:
        for group in valid_skill_groups:
            texts.append(pdf.txt(f"{group.category}: ") + pdf.txt(", ".join(group.items)))
    elif ast.skills:
        texts.append(pdf.txt(", ".join(ast.skills)))

    for edu in ast.education:
        primary = edu.degree or edu.institution or "Education"
        texts.append(pdf.txt(primary))
        sub_parts = [p for p in (edu.institution if edu.degree else "", edu.location) if p]
        if sub_parts:
            texts.append(pdf.txt(" — ".join(sub_parts)))
        for item in edu.details:
            texts.append(pdf.txt(item))

    for cert in ast.certifications:
        texts.append(pdf.txt(cert))
    for item in ast.additional:
        texts.append(pdf.txt(item))
    for block in ast.unclassified_blocks:
        t = block.text.strip()
        if t:
            texts.append(pdf.txt(t))
    return texts


def _filter_inline_links_for_ast(
    pdf: _ATSPDF,
    ast: CVDocumentAST,
    raw_links: Any,
) -> list[tuple[str, str]]:
    """Normalize inline links against pdf.txt() and keep unique non-overlapping matches."""
    normalized = _normalize_inline_links(raw_links)
    if not normalized:
        return []
    prepared: list[tuple[str, str]] = []
    seen_url_by_anchor: dict[str, str] = {}
    conflicted: set[str] = set()
    for anchor, url in normalized:
        safe_anchor = pdf.txt(anchor).strip()
        if not safe_anchor or safe_anchor in conflicted:
            continue
        prev = seen_url_by_anchor.get(safe_anchor)
        if prev is not None:
            if prev != url:
                conflicted.add(safe_anchor)
                prepared = [(a, u) for a, u in prepared if a != safe_anchor]
            continue
        seen_url_by_anchor[safe_anchor] = url
        prepared.append((safe_anchor, url))
    if not prepared:
        return []

    texts = _collect_rendered_body_texts(pdf, ast)
    if not texts:
        return []
    claimed: list[list[tuple[int, int]]] = [[] for _ in texts]
    ranked = sorted(enumerate(prepared), key=lambda item: (-len(item[1][0]), item[0]))
    kept: list[tuple[int, tuple[str, str]]] = []
    for orig_idx, (anchor, url) in ranked:
        pattern = _build_anchor_pattern(anchor)
        if pattern is None:
            continue
        hit_ti = -1
        hit_span: tuple[int, int] | None = None
        match_count = 0
        for ti, text in enumerate(texts):
            hits = _find_unclaimed_whole_token_matches(text, pattern, claimed[ti])
            match_count += len(hits)
            if match_count == 1 and len(hits) == 1:
                hit_ti = ti
                hit_span = hits[0]
            elif match_count > 1:
                break
        if match_count == 1 and hit_ti >= 0 and hit_span is not None:
            claimed[hit_ti].append(hit_span)
            kept.append((orig_idx, (anchor, url)))
    kept.sort(key=lambda item: item[0])
    return [pair for _idx, pair in kept[:_MAX_INLINE_LINKS]]


# ---------------------------------------------------------------------------
# PDF Layout & Pagination Helpers
# ---------------------------------------------------------------------------


class _ATSOutputProducer(OutputProducer):
    """OutputProducer that omits /OpenAction so generated PDFs pass strict active-content checks."""

    def _finalize_catalog(self, catalog_obj: Any, *args: Any, **kwargs: Any) -> None:
        super()._finalize_catalog(catalog_obj, *args, **kwargs)
        catalog_obj.open_action = None


class _ATSPDF(FPDF):
    """Thin FPDF subclass with typography and pagination helpers."""

    def __init__(
        self,
        *,  # keyword-only
        page_size: str,
        margin_left: float,
        margin_top: float,
        margin_right: float,
        margin_bottom: float,
        density: _DensitySpec,
        accent_rgb: tuple[int, int, int],
    ) -> None:
        super().__init__(orientation="P", unit="mm", format=page_size)
        self.set_margins(margin_left, margin_top, margin_right)
        self.set_auto_page_break(auto=True, margin=margin_bottom)
        self.density = density
        self.accent_rgb = accent_rgb
        self.unicode_font = False
        self.font_family_name = "Helvetica"
        self._register_fonts()

    def _register_fonts(self) -> None:
        discovered = _discover_ttf_family()
        if discovered is None:
            self.font_family_name = "Helvetica"
            self.unicode_font = False
            return
        family_name, style_map = discovered
        for style_key, font_path in style_map.items():
            self.add_font(family_name, style=style_key, fname=str(font_path))
        self.font_family_name = family_name
        self.unicode_font = True

    def txt(self, value: str) -> str:
        return _safe_text(value, unicode_font=self.unicode_font)

    def usable_height(self) -> float:
        return float(self.h - self.t_margin - self.b_margin)

    def tall_block_threshold(self) -> float:
        return 0.35 * self.usable_height()

    def measure_wrapped_height(self, text: str, width: float, line_h: float) -> float:
        safe = self.txt(text)
        if not safe or width <= 1.0:
            return 0.0
        lines = self.multi_cell(width, line_h, safe, dry_run=True, output="LINES")
        return max(1, len(lines)) * line_h

    def render_section_heading(self, title: str, *, is_first_section: bool = False) -> None:
        if not is_first_section:
            self.ln(self.density.section_gap)
        self.set_x(self.l_margin)
        self.set_font(self.font_family_name, "B", self.density.section_pt)
        self.set_text_color(*self.accent_rgb)
        self.set_draw_color(*self.accent_rgb)
        self.set_line_width(0.35)
        self.cell(
            self.epw,
            self.density.line_h + 0.6,
            self.txt(title.upper()),
            border="B",
            new_x="LMARGIN",
            new_y="NEXT",
        )
        self.ln(self.density.rule_gap)
        self.set_text_color(*_TEXT_PRIMARY_RGB)

    def estimate_section_heading_height(self, *, is_first_section: bool = False) -> float:
        gap = 0.0 if is_first_section else self.density.section_gap
        return gap + self.density.line_h + 0.6 + self.density.rule_gap

    def _emit_line_links(
        self,
        line_x: float,
        origin_y: float,
        line_h: float,
        line_text: str,
        line_start: int,
        line_end: int,
        spans: list[tuple[int, int, str]],
    ) -> None:
        if not line_text or not spans:
            return
        for span_start, span_end, url in spans:
            if span_end <= line_start or span_start >= line_end:
                continue
            if not _is_safe_clickable_url(url):
                continue
            frag_start = max(span_start, line_start) - line_start
            frag_end = min(span_end, line_end) - line_start
            if frag_end <= frag_start:
                continue
            prefix = line_text[:frag_start]
            frag = line_text[frag_start:frag_end]
            if not frag:
                continue
            link_x = line_x + self.c_margin + self.get_string_width(prefix)
            link_w = self.get_string_width(frag)
            if link_w > 0:
                self.link(link_x, origin_y, link_w, line_h, url)

    def render_linked_multi_cell(
        self,
        width: float,
        line_h: float,
        text: str,
        *,
        inline_links: list[tuple[str, str]] | None = None,
    ) -> None:
        """Render wrapped text with optional inline link rectangles, keeping unlinked fast path."""
        safe = self.txt(text)
        spans = _resolve_inline_spans(safe, inline_links)
        if not spans:
            self.multi_cell(width, line_h, safe, new_x="LMARGIN", new_y="NEXT")
            return
        lines = self.multi_cell(width, line_h, safe, dry_run=True, output="LINES") or [safe]
        line_offsets = _map_lines_to_source_offsets(safe, lines)
        line_x = self.l_margin
        for line_text, (line_start, line_end) in zip(lines, line_offsets, strict=True):
            self.set_x(line_x)
            self.cell(width, line_h, line_text, new_x="LMARGIN", new_y="NEXT")
            # Use actual self.y after cell() so automatic page breaks land on the new page.
            origin_y = self.y - line_h
            self._emit_line_links(line_x, origin_y, line_h, line_text, line_start, line_end, spans)

    def render_linked_write_pair(
        self,
        line_h: float,
        bold_prefix: str,
        regular_body: str,
        *,
        inline_links: list[tuple[str, str]] | None = None,
    ) -> None:
        """Render bold category prefix + regular items with optional inline links."""
        safe_prefix = self.txt(bold_prefix)
        safe_body = self.txt(regular_body)
        combined = safe_prefix + safe_body
        spans = _resolve_inline_spans(combined, inline_links)
        if not spans:
            self.set_font(self.font_family_name, "B", self.density.body_pt)
            self.set_text_color(*_TEXT_PRIMARY_RGB)
            self.write(line_h, safe_prefix)
            self.set_font(self.font_family_name, "", self.density.body_pt)
            self.write(line_h, safe_body)
            return

        def _write_slice(seg_text: str, base_offset: int, style: str) -> None:
            if not seg_text:
                return
            self.set_font(self.font_family_name, style, self.density.body_pt)
            self.set_text_color(*_TEXT_PRIMARY_RGB)
            seg_end = base_offset + len(seg_text)
            cursor = base_offset
            for span_start, span_end, url in spans:
                if span_end <= cursor or span_start >= seg_end:
                    continue
                if not _is_safe_clickable_url(url):
                    continue
                if span_start > cursor:
                    self.write(line_h, seg_text[cursor - base_offset : span_start - base_offset])
                link_end = min(span_end, seg_end)
                link_start = max(span_start, cursor)
                if link_end > link_start:
                    self.write(line_h, seg_text[link_start - base_offset : link_end - base_offset], link=url)
                cursor = link_end
            if cursor < seg_end:
                self.write(line_h, seg_text[cursor - base_offset :])

        _write_slice(safe_prefix, 0, "B")
        _write_slice(safe_body, len(safe_prefix), "")

    def render_bullet(self, text: str, *, inline_links: list[tuple[str, str]] | None = None) -> None:
        bullet_glyph = "•" if self.unicode_font else "-"
        indent = 4.6
        bullet_offset = 1.2
        bullet_w = indent - bullet_offset
        orig_lm = self.l_margin
        text_w = max(10.0, self.epw - indent)

        self.set_font(self.font_family_name, "", self.density.body_pt)
        self.set_text_color(*_TEXT_PRIMARY_RGB)
        self.set_x(orig_lm + bullet_offset)
        self.cell(bullet_w, self.density.line_h, bullet_glyph, new_x="RIGHT", new_y="TOP")
        self.l_margin = orig_lm + indent
        try:
            self.render_linked_multi_cell(text_w, self.density.line_h, text, inline_links=inline_links)
        finally:
            self.l_margin = orig_lm
        self.set_x(orig_lm)
        if self.density.bullet_gap > 0:
            self.ln(self.density.bullet_gap)

    def estimate_bullet_height(self, text: str) -> float:
        self.set_font(self.font_family_name, "", self.density.body_pt)
        text_w = max(10.0, self.epw - 4.6)
        return self.measure_wrapped_height(text, text_w, self.density.line_h) + self.density.bullet_gap

    def ensure_space(self, needed_h: float) -> None:
        """Pre-advance page before unbreakable blocks so fpdf2 rollback never drops /URI links."""
        if (
            needed_h > 0.0
            and (self.y + needed_h) > self.page_break_trigger
            and self.y > (self.t_margin + 1.0)
        ):
            self.add_page()

    def render_header_row_with_date(
        self,
        left_primary: str,
        dates: str,
        *,
        left_secondary: str = "",
        link_url: str = "",
        inline_links: list[tuple[str, str]] | None = None,
    ) -> None:
        """Render primary title + optional right-aligned dates + optional subtitle."""
        safe_left = self.txt(left_primary)
        safe_dates = self.txt(dates)
        self.set_x(self.l_margin)

        date_w = 0.0
        if safe_dates:
            self.set_font(self.font_family_name, "", self.density.meta_pt)
            date_w = min(self.epw * 0.42, self.get_string_width(safe_dates) + 4.0)

        left_w = max(20.0, self.epw - date_w)
        clickable = bool(link_url and _is_safe_clickable_url(link_url))
        # Explicit project/entry link wins over overlapping inline annotations on primary title.
        primary_spans = [] if clickable else _resolve_inline_spans(safe_left, inline_links)

        self.set_font(self.font_family_name, "B", self.density.entry_title_pt)
        wrapped = self.multi_cell(left_w, self.density.line_h, safe_left, dry_run=True, output="LINES") or [safe_left]
        wrapped_offsets = _map_lines_to_source_offsets(safe_left, wrapped) if primary_spans else []
        line_x = self.l_margin
        self.set_text_color(*(self.accent_rgb if clickable else _TEXT_PRIMARY_RGB))
        self.set_x(line_x)
        self.cell(
            left_w,
            self.density.line_h,
            wrapped[0],
            link=link_url if clickable else "",
            new_x="RIGHT" if safe_dates else "LMARGIN",
            new_y="TOP" if safe_dates else "NEXT",
        )
        if primary_spans:
            origin_y = self.y if safe_dates else (self.y - self.density.line_h)
            self._emit_line_links(
                line_x,
                origin_y,
                self.density.line_h,
                wrapped[0],
                wrapped_offsets[0][0],
                wrapped_offsets[0][1],
                primary_spans,
            )

        if safe_dates:
            self.set_font(self.font_family_name, "", self.density.meta_pt)
            self.set_text_color(*_TEXT_MUTED_RGB)
            self.cell(date_w, self.density.line_h, safe_dates, align="R", new_x="LMARGIN", new_y="NEXT")

        if len(wrapped) > 1:
            self.set_font(self.font_family_name, "B", self.density.entry_title_pt)
            self.set_text_color(*(self.accent_rgb if clickable else _TEXT_PRIMARY_RGB))
            for idx, extra_line in enumerate(wrapped[1:], start=1):
                self.set_x(line_x)
                self.cell(
                    left_w,
                    self.density.line_h,
                    extra_line,
                    link=link_url if clickable else "",
                    new_x="LMARGIN",
                    new_y="NEXT",
                )
                if primary_spans:
                    origin_y = self.y - self.density.line_h
                    self._emit_line_links(
                        line_x,
                        origin_y,
                        self.density.line_h,
                        extra_line,
                        wrapped_offsets[idx][0],
                        wrapped_offsets[idx][1],
                        primary_spans,
                    )

        if left_secondary:
            self.set_x(self.l_margin)
            self.set_font(self.font_family_name, "I", self.density.entry_sub_pt)
            self.set_text_color(*_TEXT_SECONDARY_RGB)
            self.render_linked_multi_cell(
                self.epw,
                self.density.meta_line_h,
                left_secondary,
                inline_links=inline_links,
            )

        self.set_text_color(*_TEXT_PRIMARY_RGB)

    def estimate_header_row_height(self, left_primary: str, dates: str, left_secondary: str = "") -> float:
        date_w = 0.0
        if dates:
            self.set_font(self.font_family_name, "", self.density.meta_pt)
            date_w = min(self.epw * 0.42, self.get_string_width(self.txt(dates)) + 4.0)
        left_w = max(20.0, self.epw - date_w)
        self.set_font(self.font_family_name, "B", self.density.entry_title_pt)
        h = self.measure_wrapped_height(left_primary, left_w, self.density.line_h)
        if left_secondary:
            self.set_font(self.font_family_name, "I", self.density.entry_sub_pt)
            h += self.measure_wrapped_height(left_secondary, self.epw, self.density.meta_line_h)
        return h


# ---------------------------------------------------------------------------
# Section Renderers
# ---------------------------------------------------------------------------


def _render_header(pdf: _ATSPDF, ast: CVDocumentAST) -> None:
    hdr = ast.header
    d = pdf.density

    if hdr.full_name:
        pdf.set_x(pdf.l_margin)
        pdf.set_font(pdf.font_family_name, "B", d.name_pt)
        pdf.set_text_color(*_TEXT_PRIMARY_RGB)
        pdf.multi_cell(pdf.epw, d.line_h + 2.2, pdf.txt(hdr.full_name), new_x="LMARGIN", new_y="NEXT")

    if hdr.headline:
        pdf.set_x(pdf.l_margin)
        pdf.set_font(pdf.font_family_name, "", d.headline_pt)
        pdf.set_text_color(*pdf.accent_rgb)
        pdf.multi_cell(pdf.epw, d.meta_line_h + 0.5, pdf.txt(hdr.headline), new_x="LMARGIN", new_y="NEXT")

    # Build contact + clickable link segments
    segments: list[tuple[str, str | None]] = []
    if hdr.email:
        email_link = f"mailto:{hdr.email}" if "@" in hdr.email else None
        segments.append((hdr.email, email_link))
    if hdr.phone:
        segments.append((hdr.phone, None))
    if hdr.location:
        segments.append((hdr.location, None))
    for url in hdr.links:
        if _is_safe_clickable_url(url):
            segments.append((_display_link_label(url), url))

    if segments:
        pdf.ln(0.8)
        pdf.set_font(pdf.font_family_name, "", d.meta_pt)
        sep = "  |  "
        sep_w = pdf.get_string_width(sep)
        cursor_x = pdf.l_margin
        pdf.set_x(cursor_x)
        first_on_line = True

        for label, link_url in segments:
            safe_label = pdf.txt(label)
            item_w = pdf.get_string_width(safe_label)
            if item_w > pdf.epw:
                if not first_on_line:
                    pdf.ln(d.meta_line_h)
                    cursor_x = pdf.l_margin
                    pdf.set_x(cursor_x)
                    first_on_line = True
                wrapped_label = (
                    pdf.multi_cell(pdf.epw, d.meta_line_h, safe_label, dry_run=True, output="LINES")
                    or [safe_label]
                )
                safe_link = bool(link_url and _is_safe_clickable_url(link_url))
                pdf.set_text_color(*(pdf.accent_rgb if safe_link else _TEXT_SECONDARY_RGB))
                for li, chunk in enumerate(wrapped_label):
                    is_last = li == len(wrapped_label) - 1
                    chunk_w = min(pdf.get_string_width(chunk) + 0.4, pdf.epw)
                    pdf.set_x(pdf.l_margin)
                    pdf.cell(
                        chunk_w,
                        d.meta_line_h,
                        chunk,
                        link=link_url if safe_link else "",
                        new_x="RIGHT" if is_last else "LMARGIN",
                        new_y="TOP" if is_last else "NEXT",
                    )
                    cursor_x = pdf.l_margin + chunk_w
                first_on_line = False
                continue

            needed_w = item_w if first_on_line else (sep_w + item_w)

            if not first_on_line and (cursor_x + needed_w) > (pdf.w - pdf.r_margin + 0.2):
                pdf.ln(d.meta_line_h)
                cursor_x = pdf.l_margin
                pdf.set_x(cursor_x)
                first_on_line = True

            if not first_on_line:
                pdf.set_text_color(*_TEXT_MUTED_RGB)
                pdf.cell(sep_w, d.meta_line_h, sep)
                cursor_x += sep_w

            if link_url and _is_safe_clickable_url(link_url):
                pdf.set_text_color(*pdf.accent_rgb)
                pdf.cell(min(item_w + 0.4, pdf.epw), d.meta_line_h, safe_label, link=link_url)
            else:
                pdf.set_text_color(*_TEXT_SECONDARY_RGB)
                pdf.cell(min(item_w + 0.4, pdf.epw), d.meta_line_h, safe_label)
            cursor_x += min(item_w + 0.4, pdf.epw)
            first_on_line = False

        pdf.ln(d.meta_line_h)

    # Subtle header bottom rule
    if hdr.full_name or hdr.headline or segments:
        rule_y = pdf.get_y() + 1.2
        pdf.set_draw_color(*_RULE_MUTED_RGB)
        pdf.set_line_width(0.25)
        pdf.line(pdf.l_margin, rule_y, pdf.w - pdf.r_margin, rule_y)
        pdf.set_y(rule_y + d.rule_gap)
    pdf.set_text_color(*_TEXT_PRIMARY_RGB)


def _render_role_entry(
    pdf: _ATSPDF,
    role: RoleEntry,
    *,
    heading_title: str | None = None,
    is_first_section: bool = False,
    inline_links: list[tuple[str, str]] | None = None,
) -> None:
    primary = role.title or role.company or "Role"
    sub_parts = [p for p in (role.company if role.title else "", role.location) if p]
    secondary = " — ".join(sub_parts)

    head_h = pdf.estimate_header_row_height(primary, role.dates, secondary)
    sec_h = pdf.estimate_section_heading_height(is_first_section=is_first_section) if heading_title else 0.0
    first_two = role.bullets[:2]
    first_two_h = sum(pdf.estimate_bullet_height(b) for b in first_two)
    threshold = pdf.tall_block_threshold()

    if (sec_h + head_h + first_two_h) <= threshold:
        pdf.ensure_space(sec_h + head_h + first_two_h)
        with pdf.unbreakable():
            if heading_title:
                pdf.render_section_heading(heading_title, is_first_section=is_first_section)
            pdf.render_header_row_with_date(
                primary,
                role.dates,
                left_secondary=secondary,
                inline_links=inline_links,
            )
            for b in first_two:
                pdf.render_bullet(b, inline_links=inline_links)
        remaining = role.bullets[2:]
    elif (sec_h + head_h + (pdf.estimate_bullet_height(role.bullets[0]) if role.bullets else 0.0)) <= threshold:
        pdf.ensure_space(sec_h + head_h + (pdf.estimate_bullet_height(role.bullets[0]) if role.bullets else 0.0))
        with pdf.unbreakable():
            if heading_title:
                pdf.render_section_heading(heading_title, is_first_section=is_first_section)
            pdf.render_header_row_with_date(
                primary,
                role.dates,
                left_secondary=secondary,
                inline_links=inline_links,
            )
            if role.bullets:
                pdf.render_bullet(role.bullets[0], inline_links=inline_links)
        remaining = role.bullets[1:]
    else:
        # Tall-block fallback: keep heading + entry header together, render bullets individually
        with pdf.unbreakable():
            if heading_title:
                pdf.render_section_heading(heading_title, is_first_section=is_first_section)
            pdf.render_header_row_with_date(
                primary,
                role.dates,
                left_secondary=secondary,
                inline_links=inline_links,
            )
        remaining = role.bullets

    for b in remaining:
        pdf.render_bullet(b, inline_links=inline_links)


def _render_project_entry(
    pdf: _ATSPDF,
    proj: ProjectEntry,
    *,
    heading_title: str | None = None,
    is_first_section: bool = False,
    inline_links: list[tuple[str, str]] | None = None,
) -> None:
    primary = proj.name or proj.role or "Project"
    sub_parts: list[str] = []
    if proj.role and proj.name:
        sub_parts.append(proj.role)
    if proj.tech_stack:
        sub_parts.append("Tech: " + ", ".join(proj.tech_stack))
    if proj.url and _is_safe_clickable_url(proj.url):
        sub_parts.append(_display_link_label(proj.url))
    secondary = " | ".join(sub_parts)

    head_h = pdf.estimate_header_row_height(primary, proj.dates, secondary)
    sec_h = pdf.estimate_section_heading_height(is_first_section=is_first_section) if heading_title else 0.0
    first_two = proj.bullets[:2]
    first_two_h = sum(pdf.estimate_bullet_height(b) for b in first_two)
    threshold = pdf.tall_block_threshold()

    if (sec_h + head_h + first_two_h) <= threshold:
        pdf.ensure_space(sec_h + head_h + first_two_h)
        with pdf.unbreakable():
            if heading_title:
                pdf.render_section_heading(heading_title, is_first_section=is_first_section)
            pdf.render_header_row_with_date(
                primary,
                proj.dates,
                left_secondary=secondary,
                link_url=proj.url,
                inline_links=inline_links,
            )
            for b in first_two:
                pdf.render_bullet(b, inline_links=inline_links)
        remaining = proj.bullets[2:]
    else:
        with pdf.unbreakable():
            if heading_title:
                pdf.render_section_heading(heading_title, is_first_section=is_first_section)
            pdf.render_header_row_with_date(
                primary,
                proj.dates,
                left_secondary=secondary,
                link_url=proj.url,
                inline_links=inline_links,
            )
        remaining = proj.bullets

    for b in remaining:
        pdf.render_bullet(b, inline_links=inline_links)


def _render_education_entry(
    pdf: _ATSPDF,
    edu: EducationEntry,
    *,
    heading_title: str | None = None,
    is_first_section: bool = False,
    inline_links: list[tuple[str, str]] | None = None,
) -> None:
    primary = edu.degree or edu.institution or "Education"
    sub_parts = [p for p in (edu.institution if edu.degree else "", edu.location) if p]
    secondary = " — ".join(sub_parts)

    head_h = pdf.estimate_header_row_height(primary, edu.dates, secondary)
    sec_h = pdf.estimate_section_heading_height(is_first_section=is_first_section) if heading_title else 0.0
    first_two = edu.details[:2]
    first_two_h = sum(pdf.estimate_bullet_height(item) for item in first_two)
    threshold = pdf.tall_block_threshold()

    if (sec_h + head_h + first_two_h) <= threshold:
        pdf.ensure_space(sec_h + head_h + first_two_h)
        with pdf.unbreakable():
            if heading_title:
                pdf.render_section_heading(heading_title, is_first_section=is_first_section)
            pdf.render_header_row_with_date(
                primary,
                edu.dates,
                left_secondary=secondary,
                inline_links=inline_links,
            )
            for item in first_two:
                pdf.render_bullet(item, inline_links=inline_links)
        remaining = edu.details[2:]
    else:
        with pdf.unbreakable():
            if heading_title:
                pdf.render_section_heading(heading_title, is_first_section=is_first_section)
            pdf.render_header_row_with_date(
                primary,
                edu.dates,
                left_secondary=secondary,
                inline_links=inline_links,
            )
        remaining = edu.details

    for item in remaining:
        pdf.render_bullet(item, inline_links=inline_links)


def _render_bullet_section(
    pdf: _ATSPDF,
    title: str,
    items: list[str],
    *,
    is_first_section: bool,
    inline_links: list[tuple[str, str]] | None = None,
) -> None:
    if not items:
        return
    sec_h = pdf.estimate_section_heading_height(is_first_section=is_first_section)
    first_h = pdf.estimate_bullet_height(items[0])
    if (sec_h + first_h) <= pdf.tall_block_threshold():
        pdf.ensure_space(sec_h + first_h)
        with pdf.unbreakable():
            pdf.render_section_heading(title, is_first_section=is_first_section)
            pdf.render_bullet(items[0], inline_links=inline_links)
        rest = items[1:]
    else:
        pdf.render_section_heading(title, is_first_section=is_first_section)
        rest = items
    for item in rest:
        pdf.render_bullet(item, inline_links=inline_links)


# ---------------------------------------------------------------------------
# Public API 1: Pure-Python ATS PDF Renderer (Zero Disk Writes)
# ---------------------------------------------------------------------------


def render_ats_pdf_bytes(
    ast_dict: dict[str, Any] | CVDocumentAST,
    style_dict: dict[str, Any] | StyleTokens | None = None,
) -> tuple[bytes, int]:
    """Render a validated CV AST to clean-room ATS PDF bytes in memory.

    Returns ``(pdf_bytes, page_count)``. Performs zero disk writes.
    """
    raw_inline_links: Any = None
    if isinstance(ast_dict, CVDocumentAST):
        ast = ast_dict
        raw_inline_links = getattr(ast, "inline_links", None)
    else:
        validate_payload_size(ast_dict)
        if "inline_links" in CVDocumentAST.model_fields:
            ast = CVDocumentAST.model_validate(ast_dict)
            raw_inline_links = getattr(ast, "inline_links", None)
        else:
            raw_inline_links = ast_dict.get("inline_links") if isinstance(ast_dict, dict) else None
            filtered_dict = (
                {k: v for k, v in ast_dict.items() if k != "inline_links"}
                if isinstance(ast_dict, dict)
                else ast_dict
            )
            ast = CVDocumentAST.model_validate(filtered_dict)

    if isinstance(style_dict, StyleTokens):
        style = style_dict
    else:
        style = StyleTokens.model_validate(style_dict or {})

    density = _DENSITY_PRESETS.get(style.density, _DENSITY_PRESETS["standard"])
    accent_rgb = _wcag_safe_accent_rgb(style.accent_hex)

    def _m(override: float | None) -> float:
        val = style.margin_mm if override is None else override
        return max(10.0, min(25.0, float(val)))

    pdf = _ATSPDF(
        page_size=style.page_size,
        margin_left=_m(style.margin_left_mm),
        margin_top=_m(style.margin_top_mm),
        margin_right=_m(style.margin_right_mm),
        margin_bottom=_m(style.margin_bottom_mm),
        density=density,
        accent_rgb=accent_rgb,
    )
    pdf.set_title(pdf.txt(ast.header.full_name or "Resume"))
    pdf.set_author(pdf.txt(ast.header.full_name or ""))
    pdf.set_creator("ATS Clean-Room PDF Builder")
    pdf.add_page()

    active_inline_links = _filter_inline_links_for_ast(pdf, ast, raw_inline_links)

    _render_header(pdf, ast)
    first_section = True

    # Summary
    if ast.summary.strip():
        paragraphs = [p.strip() for p in ast.summary.splitlines() if p.strip()]
        sec_h = pdf.estimate_section_heading_height(is_first_section=first_section)
        pdf.set_font(pdf.font_family_name, "", density.body_pt)
        first_p_h = pdf.measure_wrapped_height(paragraphs[0], pdf.epw, density.line_h) if paragraphs else 0.0
        if paragraphs and (sec_h + first_p_h) <= pdf.tall_block_threshold():
            with pdf.unbreakable():
                pdf.render_section_heading("Summary", is_first_section=first_section)
                pdf.set_font(pdf.font_family_name, "", density.body_pt)
                pdf.set_text_color(*_TEXT_PRIMARY_RGB)
                pdf.render_linked_multi_cell(
                    pdf.epw,
                    density.line_h,
                    paragraphs[0],
                    inline_links=active_inline_links,
                )
            rest_p = paragraphs[1:]
        else:
            pdf.render_section_heading("Summary", is_first_section=first_section)
            rest_p = paragraphs
        for para in rest_p:
            pdf.ln(density.bullet_gap)
            pdf.set_font(pdf.font_family_name, "", density.body_pt)
            pdf.set_text_color(*_TEXT_PRIMARY_RGB)
            pdf.render_linked_multi_cell(
                pdf.epw,
                density.line_h,
                para,
                inline_links=active_inline_links,
            )
        first_section = False

    # Experience
    if ast.experience:
        for idx, role in enumerate(ast.experience):
            if idx > 0:
                pdf.ln(density.entry_gap)
            _render_role_entry(
                pdf,
                role,
                heading_title="Experience" if idx == 0 else None,
                is_first_section=first_section if idx == 0 else False,
                inline_links=active_inline_links,
            )
        first_section = False

    # Projects
    if ast.projects:
        for idx, proj in enumerate(ast.projects):
            if idx > 0:
                pdf.ln(density.entry_gap)
            _render_project_entry(
                pdf,
                proj,
                heading_title="Projects" if idx == 0 else None,
                is_first_section=first_section if idx == 0 else False,
                inline_links=active_inline_links,
            )
        first_section = False

    # Skills
    valid_skill_groups = [g for g in ast.skill_groups if g.category and g.items]
    if valid_skill_groups:
        pdf.render_section_heading("Skills", is_first_section=first_section)
        for idx, group in enumerate(valid_skill_groups):
            with pdf.unbreakable():
                pdf.set_x(pdf.l_margin)
                pdf.render_linked_write_pair(
                    density.line_h,
                    f"{group.category}: ",
                    ", ".join(group.items),
                    inline_links=active_inline_links,
                )
                pdf.ln(density.line_h + (0.8 if idx < len(valid_skill_groups) - 1 else 0.0))
        first_section = False
    elif ast.skills:
        skills_text = ", ".join(ast.skills)
        sec_h = pdf.estimate_section_heading_height(is_first_section=first_section)
        pdf.set_font(pdf.font_family_name, "", density.body_pt)
        skills_h = pdf.measure_wrapped_height(skills_text, pdf.epw, density.line_h)
        if (sec_h + skills_h) <= pdf.tall_block_threshold():
            with pdf.unbreakable():
                pdf.render_section_heading("Skills", is_first_section=first_section)
                pdf.set_font(pdf.font_family_name, "", density.body_pt)
                pdf.set_text_color(*_TEXT_PRIMARY_RGB)
                pdf.render_linked_multi_cell(
                    pdf.epw,
                    density.line_h,
                    skills_text,
                    inline_links=active_inline_links,
                )
        else:
            pdf.render_section_heading("Skills", is_first_section=first_section)
            pdf.set_font(pdf.font_family_name, "", density.body_pt)
            pdf.set_text_color(*_TEXT_PRIMARY_RGB)
            pdf.render_linked_multi_cell(
                pdf.epw,
                density.line_h,
                skills_text,
                inline_links=active_inline_links,
            )
        first_section = False

    # Education
    if ast.education:
        for idx, edu in enumerate(ast.education):
            if idx > 0:
                pdf.ln(density.entry_gap)
            _render_education_entry(
                pdf,
                edu,
                heading_title="Education" if idx == 0 else None,
                is_first_section=first_section if idx == 0 else False,
                inline_links=active_inline_links,
            )
        first_section = False

    # Certifications
    if ast.certifications:
        _render_bullet_section(
            pdf,
            "Certifications",
            list(ast.certifications),
            is_first_section=first_section,
            inline_links=active_inline_links,
        )
        first_section = False

    # Additional + kept unclassified_blocks
    additional_items: list[str] = list(ast.additional)
    for block in ast.unclassified_blocks:
        text = block.text.strip()
        if text:
            additional_items.append(text)
    if additional_items:
        _render_bullet_section(
            pdf,
            "Additional Information",
            additional_items,
            is_first_section=first_section,
            inline_links=active_inline_links,
        )
        first_section = False

    buf = io.BytesIO()
    pdf.output(buf, output_producer_class=_ATSOutputProducer)
    return buf.getvalue(), int(pdf.page_no())


# ---------------------------------------------------------------------------
# Sandboxed Build + Self-Verification Pipeline
# ---------------------------------------------------------------------------


def _apply_builder_child_limits() -> None:
    """Apply best-effort resource limits and NO_NEW_PRIVS inside the child process."""
    for res_id, val in (
        (resource.RLIMIT_AS, BUILDER_RLIMIT_AS_BYTES),
        (resource.RLIMIT_CPU, BUILDER_RLIMIT_CPU_SECONDS),
    ):
        try:
            soft, hard = resource.getrlimit(res_id)
            target = val if hard == resource.RLIM_INFINITY else min(val, hard)
            resource.setrlimit(res_id, (target, target))
        except (ValueError, OSError):
            pass

    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
    except Exception:
        pass


def _extract_pdf_text_and_links(pdf_bytes: bytes) -> tuple[str, list[dict[str, Any]], str]:
    """Extract text and clickable URI annotations from PDF bytes (pypdf, fallback pdfplumber)."""
    chunks: list[str] = []
    links: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        for page in reader.pages:
            page_text = page.extract_text() or ""
            if page_text:
                chunks.append(page_text)
            annots_obj = page.get("/Annots") or []
            annots = annots_obj.get_object() if hasattr(annots_obj, "get_object") else annots_obj
            for annot_ref in annots:
                try:
                    annot = annot_ref.get_object() if hasattr(annot_ref, "get_object") else annot_ref
                    action_obj = annot.get("/A")
                    action = action_obj.get_object() if hasattr(action_obj, "get_object") else action_obj
                    if action and "/URI" in action:
                        uri = str(action["/URI"]).strip()
                        if uri and uri not in seen_urls and _is_safe_clickable_url(uri):
                            seen_urls.add(uri)
                            links.append({"url": uri, "anchor": _display_link_label(uri), "visible_as_url": True})
                except Exception:
                    continue
        return "\n".join(chunks), links, "pypdf"
    except ImportError:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text() or ""
                if page_text:
                    chunks.append(page_text)
                for hl in getattr(page, "hyperlinks", None) or []:
                    uri = str(hl.get("uri") or "").strip()
                    if uri and uri not in seen_urls and _is_safe_clickable_url(uri):
                        seen_urls.add(uri)
                        links.append({"url": uri, "anchor": _display_link_label(uri), "visible_as_url": True})
        return "\n".join(chunks), links, "pdfplumber"


def _compute_token_retention_pct(reference_text: str, extracted_text: str) -> float:
    """Compute percentage of unique alphanumeric tokens retained in extracted PDF text."""
    ref_tokens = set(_TOKEN_RE.findall((reference_text or "").lower()))
    if not ref_tokens:
        return 100.0
    ext_tokens = set(_TOKEN_RE.findall((extracted_text or "").lower()))
    retained = len(ref_tokens & ext_tokens)
    return round(min(100.0, max(0.0, (retained / len(ref_tokens)) * 100.0)), 1)


def _normalize_score_dict(raw: dict[str, Any] | None) -> tuple[float | None, dict[str, float] | None]:
    if not isinstance(raw, dict):
        return None, None
    overall_raw = raw.get("overall_score", raw.get("overall"))
    overall = float(overall_raw) if isinstance(overall_raw, (int, float)) else None
    lenses_raw = raw.get("lenses")
    lenses: dict[str, float] | None = None
    if isinstance(lenses_raw, dict):
        lenses = {
            k: float(lenses_raw[k])
            for k in ("parse", "keyword", "evidence", "title", "qualifications")
            if isinstance(lenses_raw.get(k), (int, float))
        }
    return overall, lenses


_CID_FULL_RE = re.compile(r"^\(cid:(\d+)\)$")
_CID_TOKEN_RE = re.compile(r"\(cid:\d+\)")
_BULLET_CID_NUMS = frozenset({"127", "149", "183", "8226"})
_MAX_LAYOUT_PAGES = 10
_MAX_LAYOUT_WORDS_PER_PAGE = 1500
_MAX_LAYOUT_RULES_PER_PAGE = 40


def _extract_pdf_pages_layout_bytes(pdf_bytes: bytes) -> list[dict[str, Any]]:
    """Extract per-page word geometry and horizontal rules from PDF bytes (render.js schema)."""
    import pdfplumber

    pages_layout: list[dict[str, Any]] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page_no, page in enumerate(pdf.pages[:_MAX_LAYOUT_PAGES], start=1):
            width = round(float(page.width), 2)
            height = round(float(page.height), 2)

            words: list[dict[str, Any]] = []
            raw_words = page.extract_words(extra_attrs=["fontname", "size"]) or []
            for w in raw_words:
                if len(words) >= _MAX_LAYOUT_WORDS_PER_PAGE:
                    break
                text = str(w.get("text") or "")
                if not text:
                    continue
                x0 = float(w.get("x0", 0.0))
                x1 = float(w.get("x1", 0.0))
                top = float(w.get("top", 0.0))
                bottom = float(w.get("bottom", 0.0))

                cid_match = _CID_FULL_RE.fullmatch(text.strip())
                if cid_match is not None:
                    has_following_word = any(
                        other is not w
                        and abs(float(other.get("top", 0.0)) - top) <= 3.5
                        and float(other.get("x0", 0.0)) > x0
                        for other in raw_words
                    )
                    if cid_match.group(1) in _BULLET_CID_NUMS or has_following_word:
                        text = "•"
                    else:
                        continue
                elif _CID_TOKEN_RE.search(text):
                    text = _CID_TOKEN_RE.sub("", text).strip()
                    if not text:
                        continue

                size_raw = w.get("size")
                size = float(size_raw) if size_raw is not None else max(0.0, bottom - top)
                fontname = str(w.get("fontname") or "").lower()
                words.append(
                    {
                        "t": text,
                        "x0": round(x0, 1),
                        "x1": round(x1, 1),
                        "top": round(top, 1),
                        "bottom": round(bottom, 1),
                        "s": round(size, 1),
                        "b": "bold" in fontname,
                        "i": ("italic" in fontname or "oblique" in fontname),
                    }
                )

            rules: list[dict[str, Any]] = []
            seen_rules: set[tuple[float, float, float]] = set()
            for obj in (*(page.lines or ()), *(page.rects or ())):
                if len(rules) >= _MAX_LAYOUT_RULES_PER_PAGE:
                    break
                x0 = float(obj.get("x0", 0.0))
                x1 = float(obj.get("x1", 0.0))
                top = float(obj.get("top", 0.0))
                bottom = float(obj.get("bottom", 0.0))
                w_span = abs(x1 - x0)
                h_span = abs(bottom - top)
                if h_span <= 3.0 and w_span >= 80.0:
                    key = (
                        round(min(x0, x1), 1),
                        round(max(x0, x1), 1),
                        round(min(top, bottom), 1),
                    )
                    if key in seen_rules:
                        continue
                    seen_rules.add(key)
                    rules.append({"x0": key[0], "x1": key[1], "y": key[2]})

            pages_layout.append(
                {
                    "page_no": page_no,
                    "width": width,
                    "height": height,
                    "words": words,
                    "rules": rules,
                    "overlays": [],
                    "inserts": [],
                }
            )
    return pages_layout


def _build_and_verify_pipeline(
    ast_dict: dict[str, Any],
    style_dict: dict[str, Any] | None,
    jd_text: str | None,
    ats_profile: str,
    source_text: str | None,
    before_scores: dict[str, Any] | None,
    include_layout: bool = False,
) -> dict[str, Any]:
    """Run render + pypdf extraction + CID check + token retention + 5-lens scoring."""
    from cv_tailor import ats_score
    from cv_tailor.ats.profiles import load_profiles
    from cv_tailor.jd_fallback import fallback_extract_jd
    from cv_tailor.parse_cv import ParsedCV, ParsedLink, count_glyph_corruption
    from cv_tailor.xyz import fallback_extract_cv
    from jh_core.posting_guard import sanitize_posting_text

    pdf_bytes, page_count = render_ats_pdf_bytes(ast_dict, style_dict)
    extracted_text, raw_links, extractor_name = _extract_pdf_text_and_links(pdf_bytes)
    extracted_chars = len(extracted_text.strip())
    cid_issues = count_glyph_corruption(extracted_text)
    cid_clean = cid_issues == 0

    reference_text = source_text if (source_text and source_text.strip()) else ast_to_plain_text(ast_dict)
    token_retention_pct = _compute_token_retention_pct(reference_text, extracted_text)

    parsed_links = [
        ParsedLink(
            url=str(item["url"]),
            anchor=str(item.get("anchor", "")),
            visible_as_url=bool(item.get("visible_as_url", True)),
        )
        for item in raw_links
    ]
    parsed_cv = ParsedCV(
        text=extracted_text,
        links=parsed_links,
        source="clean_room_pdf",
        pages=page_count,
        images=0,
        tables=0,
        multi_column=False,
        cid_issues=cid_issues,
        extractor=extractor_name,
    )

    warnings: list[str] = []
    if _discover_ttf_family() is None:
        warnings.append("System TrueType fonts not found; fell back to core Helvetica (ASCII/Latin-1).")
    if not cid_clean:
        warnings.append(f"Detected {cid_issues} CID/glyph corruption issue(s) in extracted PDF text.")
    if extracted_chars < 50:
        warnings.append("Extracted PDF text is unusually short; verify AST content.")
    if token_retention_pct < 85.0:
        warnings.append(f"Token retention is {token_retention_pct:.1f}% vs source text.")
    if page_count > 2:
        warnings.append(f"Generated PDF is {page_count} pages; consider compact density or trimming bullets.")

    after_scores: dict[str, Any] | None = None
    delta_overall: float | None = None
    delta_lenses: dict[str, float] | None = None

    clean_jd = sanitize_posting_text(jd_text).text if (jd_text and jd_text.strip()) else ""
    cv_data, _cv_warnings = fallback_extract_cv(extracted_text, links=parsed_links)
    jd_data = fallback_extract_jd(clean_jd)
    profiles = load_profiles()
    profile_key = (ats_profile or "generic").strip().lower()
    ats_obj = profiles.get(profile_key) or profiles.get("generic")

    report = ats_score.score(
        cv_data,
        jd_data,
        parsed_cv,
        use_llm=False,
        ats=ats_obj,
        jd_text=clean_jd,
    )
    after_lenses = {
        "parse": round(float(report.lenses.get("parse", 0.0)), 2),
        "keyword": round(float(report.lenses.get("keyword", 0.0)), 2),
        "evidence": round(float(report.lenses.get("evidence", 0.0)), 2),
        "title": round(float(report.lenses.get("title", 0.0)), 2),
        "qualifications": round(float(report.lenses.get("qualifications", 0.0)), 2),
    }
    after_scores = {
        "overall_score": round(float(report.score), 2),
        "lenses": after_lenses,
    }

    before_overall, before_lenses = _normalize_score_dict(before_scores)
    if before_overall is not None:
        delta_overall = round(after_scores["overall_score"] - before_overall, 2)
    if before_lenses:
        delta_lenses = {
            k: round(after_lenses[k] - before_lenses[k], 2)
            for k in after_lenses
            if k in before_lenses
        }

    out: dict[str, Any] = {
        "pdf_bytes": pdf_bytes,
        "page_count": page_count,
        "token_retention_pct": token_retention_pct,
        "cid_clean": cid_clean,
        "extracted_chars": extracted_chars,
        "before_scores": before_scores,
        "after_scores": after_scores,
        "delta_overall": delta_overall,
        "delta_lenses": delta_lenses,
        "warnings": warnings,
    }
    if include_layout:
        try:
            out["pages_layout"] = _extract_pdf_pages_layout_bytes(pdf_bytes)
        except Exception:
            out["pages_layout"] = []
    return out


def _child_build_worker(
    ast_dict: dict[str, Any],
    style_dict: dict[str, Any] | None,
    jd_text: str | None,
    ats_profile: str,
    source_text: str | None,
    before_scores: dict[str, Any] | None,
    conn: Any,
    include_layout: bool = False,
) -> None:
    """Isolated child entrypoint executed via multiprocessing 'spawn'."""
    try:
        _apply_builder_child_limits()
        result = _build_and_verify_pipeline(
            ast_dict=ast_dict,
            style_dict=style_dict,
            jd_text=jd_text,
            ats_profile=ats_profile,
            source_text=source_text,
            before_scores=before_scores,
            include_layout=include_layout,
        )
        conn.send({"ok": True, "result": result})
    except Exception as err:
        detail = str(err) or type(err).__name__
        conn.send({"ok": False, "code": ERR_BUILD_FAILED, "message": f"PDF build failed: {detail}", "http_status": 422})
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Public API 2: Sandboxed Build & Verification
# ---------------------------------------------------------------------------

_SPAWN_ENV_LOCK = threading.Lock()


def build_and_verify_pdf_sandboxed(
    ast_dict: dict[str, Any],
    style_dict: dict[str, Any] | None,
    jd_text: str | None,
    ats_profile: str = "generic",
    source_text: str | None = None,
    before_scores: dict[str, Any] | None = None,
    include_layout: bool = False,
) -> dict[str, Any]:
    """Build ATS PDF and run full pypdf + 5-lens verification in one isolated child.

    When ``VERCEL=1`` is set, runs the identical pipeline in-process.
    """
    if isinstance(ast_dict, CVDocumentAST):
        ast_payload = ast_dict.model_dump()
    else:
        validate_payload_size(ast_dict)
        ast_payload = CVDocumentAST.model_validate(ast_dict).model_dump()

    if isinstance(style_dict, StyleTokens):
        style_payload: dict[str, Any] | None = style_dict.model_dump()
    elif style_dict is not None:
        style_payload = StyleTokens.model_validate(style_dict).model_dump()
    else:
        style_payload = None

    if os.environ.get("VERCEL") == "1":
        try:
            return _build_and_verify_pipeline(
                ast_dict=ast_payload,
                style_dict=style_payload,
                jd_text=jd_text,
                ats_profile=ats_profile,
                source_text=source_text,
                before_scores=before_scores,
                include_layout=include_layout,
            )
        except PdfBuildError:
            raise
        except Exception as err:
            raise PdfBuildError(
                ERR_BUILD_FAILED,
                "Unable to build and verify ATS PDF.",
                http_status=422,
            ) from err

    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(
        target=_child_build_worker,
        args=(
            ast_payload,
            style_payload,
            jd_text,
            ats_profile,
            source_text,
            before_scores,
            child_conn,
            include_layout,
        ),
        daemon=True,
    )
    # Cap glibc arenas and BLAS/OMP thread pools in the spawned child so VmSize stays well under RLIMIT_AS.
    child_env_overrides = {
        "MALLOC_ARENA_MAX": "2",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
    }
    with _SPAWN_ENV_LOCK:
        prev_env = {k: os.environ.get(k) for k in child_env_overrides}
        try:
            os.environ.update(child_env_overrides)
            proc.start()
        finally:
            for k, prev_val in prev_env.items():
                if prev_val is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = prev_val
    child_conn.close()

    try:
        if not parent_conn.poll(BUILDER_WALL_TIMEOUT_SECONDS):
            proc.kill()
            proc.join(timeout=2.0)
            raise PdfBuildError(
                ERR_BUILD_TIMEOUT,
                f"PDF build and verification exceeded {BUILDER_WALL_TIMEOUT_SECONDS:.0f}s timeout.",
                http_status=408,
            )
        payload = parent_conn.recv()
    except EOFError as err:
        proc.join(timeout=2.0)
        raise PdfBuildError(
            ERR_BUILD_FAILED,
            "PDF builder subprocess terminated unexpectedly without output.",
            http_status=422,
        ) from err
    finally:
        parent_conn.close()
        if proc.is_alive():
            proc.kill()
        proc.join(timeout=2.0)

    if not payload.get("ok"):
        raise PdfBuildError(
            payload.get("code", ERR_BUILD_FAILED),
            payload.get("message", "PDF build failed."),
            http_status=int(payload.get("http_status", 422)),
        )

    return payload["result"]


__all__ = [
    "BUILDER_RLIMIT_AS_BYTES",
    "BUILDER_RLIMIT_CPU_SECONDS",
    "BUILDER_WALL_TIMEOUT_SECONDS",
    "ERR_BUILD_TIMEOUT",
    "ERR_BUILD_FAILED",
    "PdfBuildError",
    "render_ats_pdf_bytes",
    "build_and_verify_pdf_sandboxed",
]
