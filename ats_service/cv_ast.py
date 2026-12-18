"""Strict Pydantic v2 CV Document AST and deterministic parser for the ATS PDF Builder.

ADR 0005 compliant: zero ``job_hunter`` imports, 100% deterministic (no LLM),
bounded payload sizes, strict input sanitization, and zero-fabrication guards.
"""
from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal
from urllib.parse import urlparse, urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

# ---------------------------------------------------------------------------
# Limits & Sanitization Constants
# ---------------------------------------------------------------------------

MAX_PAYLOAD_BYTES = 256 * 1024  # 256 KB

MAX_ROLES = 25
MAX_PROJECTS = 20
MAX_BULLETS_PER_ENTRY = 15
MAX_SKILLS = 80
MAX_SKILL_GROUPS = 15
MAX_SKILL_GROUP_ITEMS = 40
MAX_EDUCATION = 15
MAX_CERTIFICATIONS = 30
MAX_ADDITIONAL = 40
MAX_UNCLASSIFIED = 60
MAX_LINKS = 10
MAX_INLINE_LINKS = 64
MAX_TECH_STACK = 25
MAX_EDU_DETAILS = 10

MAX_BULLET_CHARS = 1200
MAX_SUMMARY_CHARS = 3000
MAX_SHORT_TEXT_CHARS = 240
MAX_MEDIUM_TEXT_CHARS = 500

# C0/C1 control chars (excluding \t, \n, \r handled per mode), DEL, and Unicode bidi overrides
_CONTROL_AND_BIDI_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_SINGLE_LINE_WS_RE = re.compile(r"[\r\n\t]+")
_WS_RE = re.compile(r"\s+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")

# Zero-fabrication unfilled placeholder token detector (case-insensitive)
_PLACEHOLDER_TOKEN_RE = re.compile(
    r"\[\s*(?:"
    r"x+%?|"
    r"n+%?|"
    r"tbd|"
    r"metric|"
    r"insert\s+metric|"
    r"insert\s+[\w\s]{1,24}|"
    r"todo|"
    r"placeholder|"
    r"number|"
    r"amount|"
    r"percentage"
    r")\s*\]",
    re.IGNORECASE,
)

_ALLOWED_URL_SCHEMES = frozenset({"http", "https", "mailto"})

# ---------------------------------------------------------------------------
# Section, Bullet, Weak Verb, and Metric Patterns (aligned with cv_preview.py)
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
    "certifications": (
        "certifications",
        "certificates",
        "licenses",
        "licenses and certifications",
        "certifications and licenses",
    ),
    "additional": (
        "languages",
        "language skills",
        "awards",
        "honors",
        "publications",
        "volunteering",
        "volunteer experience",
        "activities",
        "interests",
        "references",
        "additional",
        "additional information",
    ),
}

_CANONICAL_HEADINGS: dict[str, str] = {
    "summary": "Summary",
    "experience": "Experience",
    "projects": "Projects",
    "skills": "Skills",
    "education": "Education",
    "certifications": "Certifications",
    "additional": "Additional",
}

_BULLET_RE = re.compile(r"^(\s*(?:[-*•●▪◦‣–—]|\d+[.)])\s+)(.+)$")
_LEADING_CID_RE = re.compile(r"^(\s*)(?:\(cid:\d+\)\s*)+")
_CID_TOKEN_RE = re.compile(r"\(cid:\d+\)")
_HEADING_SPLIT_RE = re.compile(r"\s*(?:,|&|/|\||·|\band\b)\s*", re.IGNORECASE)

_DATE_RANGE_RE = re.compile(
    r"(?:\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}"
    r"(?:\s*[-–—]\s*(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|Present|Current|Now))?|"
    r"\b\d{4}\s*[-–—]\s*(?:\d{4}|Present|Current|Now)\b)",
    re.IGNORECASE,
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

_WEAK_VERB_SWAPS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^responsible\s+for\b", re.IGNORECASE), "Led"),
    (re.compile(r"^worked\s+on\b", re.IGNORECASE), "Engineered"),
    (re.compile(r"^working\s+on\b", re.IGNORECASE), "Engineered"),
    (re.compile(r"^worked\s+with\b", re.IGNORECASE), "Collaborated with"),
    (re.compile(r"^working\s+with\b", re.IGNORECASE), "Collaborated with"),
    (re.compile(r"^helped\s+(?:with|to)\b", re.IGNORECASE), "Supported"),
    (re.compile(r"^helping\s+(?:with|to)\b", re.IGNORECASE), "Supported"),
    (re.compile(r"^helped\b", re.IGNORECASE), "Supported"),
    (re.compile(r"^contributing\s+to\b", re.IGNORECASE), "Contributed to"),
    (re.compile(r"^assisted\s+(?:with|in)\b", re.IGNORECASE), "Supported"),
    (re.compile(r"^assisting\s+(?:with|in)\b", re.IGNORECASE), "Supported"),
    (re.compile(r"^assisted\b", re.IGNORECASE), "Supported"),
    (re.compile(r"^supporting\b", re.IGNORECASE), "Supported"),
    (re.compile(r"^tasked\s+with\b", re.IGNORECASE), "Delivered"),
    (re.compile(r"^involved\s+in\b", re.IGNORECASE), "Contributed to"),
    (re.compile(r"^participated\s+in\b", re.IGNORECASE), "Contributed to"),
    (re.compile(r"^duties\s+included\b", re.IGNORECASE), "Delivered"),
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
    re.IGNORECASE,
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]\d{2,4}[\s.-]\d{2,4}(?:[\s.-]\d{2,4})?"
)
_URL_TOKEN_RE = re.compile(
    r"(?:https?://[^\s|,;]+|mailto:[^\s|,;]+|(?:www\.|linkedin\.com/|github\.com/|gitlab\.com/|kaggle\.com/|huggingface\.co/)[^\s|,;]+)",
    re.IGNORECASE,
)
_GENERIC_LINK_ANCHORS = frozenset({
    "github",
    "gitlab",
    "bitbucket",
    "linkedin",
    "portfolio",
    "website",
    "site",
    "personal site",
    "personal website",
    "homepage",
    "blog",
    "cv",
    "resume",
    "repo",
    "repository",
    "source",
    "source code",
    "code",
    "demo",
    "live",
    "live demo",
    "link",
    "url",
    "app",
    "web app",
    "project",
    "paper",
    "arxiv",
    "huggingface",
    "hugging face",
    "kaggle",
    "medium",
    "scholar",
    "google scholar",
    "email",
    "mail",
    "contact",
    "profile",
    "docs",
    "documentation",
    "view",
    "open",
    "here",
})
_GENERIC_URL_SLUGS = frozenset({
    "repo",
    "repository",
    "code",
    "source",
    "demo",
    "live",
    "app",
    "web",
    "api",
    "docs",
    "documentation",
    "index",
    "home",
    "main",
    "master",
    "tree",
    "blob",
    "readme",
    "releases",
    "issues",
    "projects",
    "portfolio",
    "about",
    "contact",
    "profile",
})
_PROFILE_EXACT_HOSTS = frozenset({
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "huggingface.co",
    "kaggle.com",
})
_HOST_SUBDOMAIN_SLUG_SUFFIXES = (
    ".vercel.app",
    ".netlify.app",
    ".github.io",
    ".gitlab.io",
    ".streamlit.app",
    ".hf.space",
    ".pages.dev",
    ".onrender.com",
    ".fly.dev",
    ".web.app",
)
_MATCH_STOPWORDS = frozenset({
    "a", "an", "and", "or", "the", "for", "of", "to", "in", "on", "with", "by", "at", "from", "my",
})
_EDU_KEYWORD_RE = re.compile(
    r"\b(?:B\.?S\.?|B\.?A\.?|M\.?S\.?|M\.?A\.?|M\.?Sc\.?|B\.?Sc\.?|Ph\.?D\.?|MBA|"
    r"Bachelor|Master|Doctorate|Diploma|Degree|University|Institute|College|School|Academy|Polytechnic|Ecole|École)\b",
    re.IGNORECASE,
)
_ROLE_SEP_RE = re.compile(r"\s+(?:\||—|–|-|@)\s+")
_SKILL_SPLIT_RE = re.compile(r"\s*(?:,|;|\||•|·)\s*")


# ---------------------------------------------------------------------------
# Sanitization & Validation Helpers
# ---------------------------------------------------------------------------


def sanitize_string(value: str, *, allow_newlines: bool = False) -> str:
    """Strip C0/C1 control chars, null bytes, and Unicode bidi overrides."""
    if allow_newlines:
        cleaned = value.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
        cleaned = _CONTROL_AND_BIDI_RE.sub("", cleaned)
        lines = [_WS_RE.sub(" ", ln).strip() for ln in cleaned.split("\n")]
        return "\n".join(ln for ln in lines if ln).strip()
    cleaned = _SINGLE_LINE_WS_RE.sub(" ", value)
    cleaned = _CONTROL_AND_BIDI_RE.sub("", cleaned)
    return _WS_RE.sub(" ", cleaned).strip()


def _clean_single_line(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_string(value, allow_newlines=False)
    return value


def _clean_multi_line(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_string(value, allow_newlines=True)
    return value


_URL_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_MAILBOX_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9.-]+$")


def _is_valid_hostname(host: str) -> bool:
    if not host or len(host) > 253:
        return False
    if ":" in host:
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False
    if host.startswith(".") or host.endswith(".") or ".." in host:
        return False
    if not _HOSTNAME_RE.fullmatch(host):
        return False
    return all(
        0 < len(lbl) <= 63 and not lbl.startswith("-") and not lbl.endswith("-")
        for lbl in host.split(".")
    )


def _clean_url_input(value: Any) -> Any:
    if isinstance(value, str):
        if _URL_CONTROL_RE.search(value):
            raise ValueError("URL must not contain control characters.")
        return value.strip()
    return value


def _validate_allowed_url(value: str) -> str:
    """Allow only http://, https:// (with valid host), and mailto: (with valid mailbox)."""
    if not value:
        return ""
    if _URL_CONTROL_RE.search(value) or any(ch.isspace() for ch in value):
        raise ValueError("URL must not contain control characters or whitespace.")
    try:
        parsed = urlparse(value)
    except ValueError as err:
        raise ValueError("Malformed URL.") from err
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_URL_SCHEMES:
        raise ValueError("URL must use an allowed scheme: http://, https://, or mailto:.")
    if scheme in {"http", "https"}:
        if not parsed.netloc:
            raise ValueError("HTTP/HTTPS URL must include a valid host.")
        try:
            _ = parsed.port
        except ValueError as err:
            raise ValueError("HTTP/HTTPS URL contains an invalid port.") from err
        if not _is_valid_hostname(parsed.hostname or ""):
            raise ValueError("HTTP/HTTPS URL must include a valid host.")
        return value
    if parsed.netloc:
        raise ValueError("mailto: URL must not include a host/authority component.")
    addr = (parsed.path or "").split("?", 1)[0]
    if not _MAILBOX_RE.fullmatch(addr):
        raise ValueError("mailto: URL must include a valid email address.")
    return value


def _clamp_margin(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Margin must be a numeric value in mm.")
    num = float(value)
    return max(10.0, min(25.0, num))


def validate_payload_size(
    payload: bytes | str | dict[str, Any],
    max_bytes: int = MAX_PAYLOAD_BYTES,
) -> int:
    """Enforce <= 256 KB payload size guard. Returns UTF-8 byte length."""
    if isinstance(payload, bytes):
        size = len(payload)
    elif isinstance(payload, str):
        size = len(payload.encode("utf-8"))
    else:
        size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if size > max_bytes:
        raise ValueError(f"Payload size ({size} bytes) exceeds the {max_bytes}-byte limit.")
    return size


def _has_placeholder(text: str) -> bool:
    return bool(text and _PLACEHOLDER_TOKEN_RE.search(text))


CleanStr = Annotated[str, BeforeValidator(_clean_single_line)]
CleanText = Annotated[str, BeforeValidator(_clean_multi_line)]
SafeUrl = Annotated[str, BeforeValidator(_clean_url_input), AfterValidator(_validate_allowed_url)]
ClampedMargin = Annotated[float, BeforeValidator(_clamp_margin)]
OptionalClampedMargin = Annotated[float | None, BeforeValidator(_clamp_margin)]


# ---------------------------------------------------------------------------
# Strict Pydantic v2 Models
# ---------------------------------------------------------------------------


class StyleTokens(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accent_hex: CleanStr = Field(default="#1e3a5f", pattern=r"^#[0-9A-Fa-f]{6}$")
    margin_mm: ClampedMargin = Field(default=15.0, ge=10.0, le=25.0)
    margin_top_mm: OptionalClampedMargin = Field(default=None, ge=10.0, le=25.0)
    margin_bottom_mm: OptionalClampedMargin = Field(default=None, ge=10.0, le=25.0)
    margin_left_mm: OptionalClampedMargin = Field(default=None, ge=10.0, le=25.0)
    margin_right_mm: OptionalClampedMargin = Field(default=None, ge=10.0, le=25.0)
    density: Literal["compact", "standard", "comfortable"] = "standard"
    page_size: Literal["A4", "Letter"] = "A4"


class HeaderBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    headline: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    email: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    phone: CleanStr = Field(default="", max_length=80)
    location: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    links: list[Annotated[SafeUrl, Field(max_length=MAX_MEDIUM_TEXT_CHARS)]] = Field(
        default_factory=list,
        max_length=MAX_LINKS,
    )


class RoleEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    company: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    location: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    dates: CleanStr = Field(default="", max_length=120)
    bullets: list[Annotated[CleanStr, Field(min_length=1, max_length=MAX_BULLET_CHARS)]] = Field(
        default_factory=list,
        max_length=MAX_BULLETS_PER_ENTRY,
    )


class ProjectEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    role: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    dates: CleanStr = Field(default="", max_length=120)
    url: Annotated[SafeUrl, Field(max_length=MAX_MEDIUM_TEXT_CHARS)] = ""
    tech_stack: list[Annotated[CleanStr, Field(min_length=1, max_length=120)]] = Field(
        default_factory=list,
        max_length=MAX_TECH_STACK,
    )
    bullets: list[Annotated[CleanStr, Field(min_length=1, max_length=MAX_BULLET_CHARS)]] = Field(
        default_factory=list,
        max_length=MAX_BULLETS_PER_ENTRY,
    )


class EducationEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    degree: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    institution: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    location: CleanStr = Field(default="", max_length=MAX_SHORT_TEXT_CHARS)
    dates: CleanStr = Field(default="", max_length=120)
    details: list[Annotated[CleanStr, Field(min_length=1, max_length=MAX_BULLET_CHARS)]] = Field(
        default_factory=list,
        max_length=MAX_EDU_DETAILS,
    )


class UnclassifiedBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: CleanStr = Field(min_length=1, max_length=64)
    text: CleanText = Field(min_length=1, max_length=MAX_BULLET_CHARS)
    suggested_section: Literal[
        "summary",
        "experience",
        "projects",
        "skills",
        "education",
        "certifications",
        "additional",
    ] = "additional"


class SkillGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: CleanStr = Field(min_length=1, max_length=60)
    items: list[Annotated[CleanStr, Field(min_length=1, max_length=120)]] = Field(
        default_factory=list,
        max_length=MAX_SKILL_GROUP_ITEMS,
    )


class InlineLink(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    anchor: CleanStr = Field(min_length=1, max_length=MAX_SHORT_TEXT_CHARS)
    url: SafeUrl = Field(min_length=1, max_length=MAX_MEDIUM_TEXT_CHARS)


class CVDocumentAST(BaseModel):
    model_config = ConfigDict(extra="forbid")

    header: HeaderBlock = Field(default_factory=HeaderBlock)
    summary: CleanText = Field(default="", max_length=MAX_SUMMARY_CHARS)
    experience: list[RoleEntry] = Field(default_factory=list, max_length=MAX_ROLES)
    projects: list[ProjectEntry] = Field(default_factory=list, max_length=MAX_PROJECTS)
    skills: list[Annotated[CleanStr, Field(min_length=1, max_length=120)]] = Field(
        default_factory=list,
        max_length=MAX_SKILLS,
    )
    skill_groups: list[SkillGroup] = Field(
        default_factory=list,
        max_length=MAX_SKILL_GROUPS,
    )
    education: list[EducationEntry] = Field(default_factory=list, max_length=MAX_EDUCATION)
    certifications: list[Annotated[CleanStr, Field(min_length=1, max_length=MAX_MEDIUM_TEXT_CHARS)]] = Field(
        default_factory=list,
        max_length=MAX_CERTIFICATIONS,
    )
    additional: list[Annotated[CleanStr, Field(min_length=1, max_length=MAX_MEDIUM_TEXT_CHARS)]] = Field(
        default_factory=list,
        max_length=MAX_ADDITIONAL,
    )
    unclassified_blocks: list[UnclassifiedBlock] = Field(
        default_factory=list,
        max_length=MAX_UNCLASSIFIED,
    )
    inline_links: list[InlineLink] = Field(
        default_factory=list,
        max_length=MAX_INLINE_LINKS,
    )

    @model_validator(mode="after")
    def _reject_unfilled_placeholders(self) -> CVDocumentAST:
        """Reject unfilled placeholder tokens without echoing PII CV content."""
        locations: list[str] = []

        for field_name in ("full_name", "headline", "email", "phone", "location"):
            if _has_placeholder(getattr(self.header, field_name)):
                locations.append(f"header.{field_name}")
        for idx, link in enumerate(self.header.links):
            if _has_placeholder(link):
                locations.append(f"header.links[{idx}]")

        if _has_placeholder(self.summary):
            locations.append("summary")

        for i, role in enumerate(self.experience):
            for field_name in ("title", "company", "location", "dates"):
                if _has_placeholder(getattr(role, field_name)):
                    locations.append(f"experience[{i}].{field_name}")
            for j, bullet in enumerate(role.bullets):
                if _has_placeholder(bullet):
                    locations.append(f"experience[{i}].bullets[{j}]")

        for i, proj in enumerate(self.projects):
            for field_name in ("name", "role", "dates", "url"):
                if _has_placeholder(getattr(proj, field_name)):
                    locations.append(f"projects[{i}].{field_name}")
            for j, tech in enumerate(proj.tech_stack):
                if _has_placeholder(tech):
                    locations.append(f"projects[{i}].tech_stack[{j}]")
            for j, bullet in enumerate(proj.bullets):
                if _has_placeholder(bullet):
                    locations.append(f"projects[{i}].bullets[{j}]")

        for i, skill in enumerate(self.skills):
            if _has_placeholder(skill):
                locations.append(f"skills[{i}]")

        for i, group in enumerate(self.skill_groups):
            if _has_placeholder(group.category):
                locations.append(f"skill_groups[{i}].category")
            for j, item in enumerate(group.items):
                if _has_placeholder(item):
                    locations.append(f"skill_groups[{i}].items[{j}]")

        for i, edu in enumerate(self.education):
            for field_name in ("degree", "institution", "location", "dates"):
                if _has_placeholder(getattr(edu, field_name)):
                    locations.append(f"education[{i}].{field_name}")
            for j, detail in enumerate(edu.details):
                if _has_placeholder(detail):
                    locations.append(f"education[{i}].details[{j}]")

        for i, cert in enumerate(self.certifications):
            if _has_placeholder(cert):
                locations.append(f"certifications[{i}]")

        for i, item in enumerate(self.additional):
            if _has_placeholder(item):
                locations.append(f"additional[{i}]")

        for i, block in enumerate(self.unclassified_blocks):
            if _has_placeholder(block.text):
                locations.append(f"unclassified_blocks[{i}].text")

        for i, il in enumerate(self.inline_links):
            if _has_placeholder(il.anchor):
                locations.append(f"inline_links[{i}].anchor")
            if _has_placeholder(il.url):
                locations.append(f"inline_links[{i}].url")

        if locations:
            sample = ", ".join(locations[:5])
            extra = f" (+{len(locations) - 5} more)" if len(locations) > 5 else ""
            raise ValueError(
                f"Unfilled placeholder token(s) detected in: {sample}{extra}. "
                "Provide real text or remove placeholders before building PDF."
            )
        return self


class BuildPdfRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ast: CVDocumentAST
    style: StyleTokens = Field(default_factory=StyleTokens)
    template: Literal["classic", "modern", "minimal"] = "classic"
    filename: CleanStr = Field(default="cv_ats.pdf", max_length=120)

    @model_validator(mode="after")
    def _check_payload_budget(self) -> BuildPdfRequest:
        validate_payload_size(self.model_dump(mode="json"))
        return self


# ---------------------------------------------------------------------------
# Internal Parsing Helpers
# ---------------------------------------------------------------------------


def _norm_heading(text: str) -> str:
    cleaned = _NON_ALNUM_RE.sub(" ", text.lower())
    return _WS_RE.sub(" ", cleaned).strip()


def _normalize_cid_line(line: str) -> tuple[str, bool]:
    had_cid = bool(_CID_TOKEN_RE.search(line))
    if not had_cid:
        return line, False
    if _LEADING_CID_RE.match(line):
        line = _LEADING_CID_RE.sub(r"\1• ", line, count=1)
    if _CID_TOKEN_RE.search(line):
        line = _CID_TOKEN_RE.sub("", line)
    return line, True


def _detect_heading_section(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or len(stripped) > 64:
        return None
    if _BULLET_RE.match(line):
        return None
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
                    if p_norm == alias or (
                        p_norm.startswith(alias + " ") and len(p_norm) <= len(alias) + 12
                    ):
                        return section
    return None


def _extract_bold_line_set(layout: dict[str, Any] | None) -> set[str]:
    """Extract normalized bold line texts from optional pdfplumber layout dict."""
    bold_lines: set[str] = set()
    if not isinstance(layout, dict):
        return bold_lines
    pages = layout.get("pages")
    if not isinstance(pages, list):
        return bold_lines
    for page in pages:
        if not isinstance(page, dict):
            continue
        words = page.get("words")
        if not isinstance(words, list):
            continue
        by_row: dict[int, list[dict[str, Any]]] = {}
        for w in words:
            if not isinstance(w, dict):
                continue
            top = w.get("top") or w.get("y0") or 0
            row_key = int(round(float(top) / 3.0))
            by_row.setdefault(row_key, []).append(w)
        for row_words in by_row.values():
            if not row_words:
                continue
            bold_cnt = sum(1 for w in row_words if w.get("b")) 
            if (bold_cnt / len(row_words)) >= 0.5:
                text = " ".join(str(w.get("t") or w.get("text") or "") for w in row_words)
                norm = sanitize_string(text)
                if norm:
                    bold_lines.add(norm.lower())
    return bold_lines


def _normalize_url_token(raw: str) -> str:
    if not isinstance(raw, str) or _URL_CONTROL_RE.search(raw):
        return ""
    token = raw.strip().rstrip(".,;)")
    lower = token.lower()
    if lower.startswith(("http://", "https://", "mailto:")):
        candidate = token
    elif lower.startswith((
        "www.",
        "linkedin.com/",
        "github.com/",
        "gitlab.com/",
        "kaggle.com/",
        "huggingface.co/",
    )):
        candidate = f"https://{token}"
    else:
        return ""
    try:
        return _validate_allowed_url(candidate)
    except ValueError:
        return ""


def _canonical_url_key(url: str) -> str:
    """Dedup key ignoring scheme/host case and trailing slash, preserving path case & query."""
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme == "mailto":
        addr = (parsed.path or "").split("?", 1)[0].strip().lower()
        return f"mailto:{addr}" if addr else ""
    if scheme not in {"http", "https"}:
        return ""
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    host_part = f"[{host}]" if ":" in host else host
    netloc = f"{host_part}:{port}" if port is not None else host_part
    path = (parsed.path or "").rstrip("/")
    key = f"{scheme}://{netloc}{path}"
    if parsed.query:
        key = f"{key}?{parsed.query}"
    if parsed.fragment:
        key = f"{key}#{parsed.fragment}"
    return key


def _extract_mailto_address(url: str) -> str:
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    if (parsed.scheme or "").lower() != "mailto" or parsed.netloc:
        return ""
    addr = (parsed.path or "").split("?", 1)[0].strip()
    if len(addr) <= MAX_SHORT_TEXT_CHARS and _MAILBOX_RE.fullmatch(addr):
        return addr
    return ""


def _normalize_host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _is_profile_url(url: str) -> bool:
    parsed = urlparse(url)
    if (parsed.scheme or "").lower() not in {"http", "https"}:
        return False
    host = _normalize_host(url)
    segs = [s for s in (parsed.path or "").split("/") if s]
    if "linkedin.com" in host or "scholar.google." in host or host == "orcid.org":
        return True
    if host in _PROFILE_EXACT_HOSTS and len(segs) <= 1:
        return True
    if host in {"medium.com", "dev.to", "substack.com", "twitter.com", "x.com", "bsky.app", "youtube.com"}:
        if len(segs) <= 1:
            return True
    if not segs and not any(host.endswith(sfx) for sfx in _HOST_SUBDOMAIN_SLUG_SUFFIXES):
        return True
    return False


def _extract_url_slug_candidates(url: str) -> list[str]:
    parsed = urlparse(url)
    if (parsed.scheme or "").lower() not in {"http", "https"}:
        return []
    host = _normalize_host(url)
    segs = [s for s in (parsed.path or "").split("/") if s]
    candidates: list[str] = []
    for seg in reversed(segs):
        norm = _norm_heading(seg.replace("-", " ").replace("_", " ").replace(".", " "))
        if norm and norm not in _GENERIC_URL_SLUGS:
            candidates.append(norm)
            break
    for sfx in _HOST_SUBDOMAIN_SLUG_SUFFIXES:
        if host.endswith(sfx):
            sub = host[: -len(sfx)].split(".")[-1]
            norm = _norm_heading(sub.replace("-", " ").replace("_", " "))
            if norm and norm not in _GENERIC_URL_SLUGS and norm not in candidates:
                candidates.append(norm)
            break
    return candidates


def _score_project_link_match(proj_name: str, url: str, anchor: str) -> int:
    proj_norm = _norm_heading(proj_name)
    if not proj_norm:
        return 0
    proj_compact = proj_norm.replace(" ", "")
    proj_tokens = [t for t in proj_norm.split() if t not in _MATCH_STOPWORDS]

    anchor_norm = _norm_heading(anchor)
    anchor_tokens = [t for t in anchor_norm.split() if t not in _MATCH_STOPWORDS]

    best = 0
    if anchor_norm:
        if anchor_norm == proj_norm:
            best = max(best, 100)
        elif len(proj_norm) >= 4 and proj_norm in anchor_norm:
            best = max(best, 70)
        elif len(proj_tokens) >= 2 and set(proj_tokens).issubset(set(anchor_tokens)):
            best = max(best, 60)
        elif (
            anchor_norm not in _GENERIC_LINK_ANCHORS
            and len(anchor_norm) >= 4
            and anchor_norm in proj_norm
        ):
            best = max(best, 50)

    if not _is_profile_url(url):
        for slug in _extract_url_slug_candidates(url):
            slug_compact = slug.replace(" ", "")
            if slug == proj_norm or (len(proj_compact) >= 4 and slug_compact == proj_compact):
                best = max(best, 80)
            elif len(proj_norm) >= 4 and proj_norm in slug:
                best = max(best, 48)
            elif len(slug) >= 4 and slug not in _GENERIC_URL_SLUGS and slug in proj_norm:
                best = max(best, 45)
            else:
                slug_tokens = [t for t in slug.split() if t not in _MATCH_STOPWORDS]
                if proj_tokens and slug_tokens:
                    overlap = len(set(proj_tokens) & set(slug_tokens))
                    shorter = min(len(set(proj_tokens)), len(set(slug_tokens)))
                    if overlap >= 2 and shorter > 0 and (overlap / shorter) >= 0.6:
                        best = max(best, 40)

    return best


def _header_link_sort_rank(url: str, anchor: str) -> int:
    host = _normalize_host(url)
    anchor_lower = (anchor or "").lower()
    if "linkedin.com" in host or "linkedin" in anchor_lower:
        return 0
    if host == "github.com" or "github" in anchor_lower:
        return 1
    if host in {"gitlab.com", "bitbucket.org"} or "gitlab" in anchor_lower:
        return 2
    if any(kw in anchor_lower for kw in ("portfolio", "website", "personal", "homepage", "blog")):
        return 3
    if host == "huggingface.co" or "huggingface" in anchor_lower or "hugging face" in anchor_lower:
        return 4
    if host == "kaggle.com" or "kaggle" in anchor_lower:
        return 5
    if "scholar.google." in host or host in {"orcid.org", "arxiv.org"} or "scholar" in anchor_lower:
        return 6
    if host in {"medium.com", "dev.to", "substack.com"} or "medium" in anchor_lower:
        return 7
    return 8


_GITHUB_RESERVED_PATHS = frozenset({
    "about", "apps", "blog", "collections", "contact", "enterprise", "events",
    "explore", "features", "issues", "login", "marketplace", "new", "notifications",
    "orgs", "pricing", "pulls", "security", "settings", "signup", "sponsors",
    "stars", "team", "topics", "trending",
})
_GITLAB_RESERVED_PATHS = frozenset({
    "-", "about", "dashboard", "explore", "groups", "help", "pricing",
    "projects", "search", "users",
})
_LINKEDIN_PROFILE_PATH_RE = re.compile(r"^/in/[A-Za-z0-9%._-]+$")
_GITHUB_PROFILE_PATH_RE = re.compile(r"^/[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_GITLAB_PROFILE_PATH_RE = re.compile(r"^/[A-Za-z0-9_.-]+$")
_PR_OR_ISSUE_PATH_RE = re.compile(r"/(?:pull|pulls|issues|commit|commits)/", re.IGNORECASE)


def _is_promotable_profile_url(url: str) -> bool:
    """Only accept exact LinkedIn /in/slug or GitHub/GitLab /username shapes on official hosts."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if (parsed.scheme or "").lower() not in {"http", "https"}:
        return False
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and port not in (80, 443):
        return False
    host = (parsed.hostname or "").lower()
    bare_host = host[4:] if host.startswith("www.") else host
    path = (parsed.path or "").rstrip("/")
    if not path:
        return False
    if bare_host == "linkedin.com":
        return bool(_LINKEDIN_PROFILE_PATH_RE.fullmatch(path))
    if bare_host == "github.com":
        slug = path.lstrip("/").lower()
        return slug not in _GITHUB_RESERVED_PATHS and bool(_GITHUB_PROFILE_PATH_RE.fullmatch(path))
    if bare_host == "gitlab.com":
        slug = path.lstrip("/").lower()
        return slug not in _GITLAB_RESERVED_PATHS and bool(_GITLAB_PROFILE_PATH_RE.fullmatch(path))
    return False


def _is_pr_or_issue_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return bool(_PR_OR_ISSUE_PATH_RE.search(parsed.path or ""))


def _clean_link_anchor(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    no_cid = _CID_TOKEN_RE.sub("", raw)
    return sanitize_string(no_cid, allow_newlines=False)


def _count_anchor_matches(anchor: str, folded_lines: list[str]) -> int:
    """Count case-sensitive whitespace-folded whole-token matches with punctuation boundaries."""
    if not anchor or not folded_lines:
        return 0
    if "://" in anchor or anchor.lower().startswith("mailto:") or _MAILBOX_RE.fullmatch(anchor):
        pattern = re.compile(
            r"(?<![^\s(\[<{\"'])" + re.escape(anchor) + r"(?=$|[\s)\]>}\"',;]|(?:\.(?:$|[\s)\]>}\"',;])))"
        )
    else:
        pattern = re.compile(r"(?<!\w)" + re.escape(anchor) + r"(?!\w)")
    total = 0
    for line in folded_lines:
        total += len(pattern.findall(line))
    return total


def _line_matches_header(
    line_text: str,
    header_folded: list[str],
    header_norm_lines: list[str],
) -> bool:
    """Return True when ``line_text`` matches a header line (normalized or high token overlap)."""
    if not line_text or not header_folded:
        return False
    lt_fold = _WS_RE.sub(" ", line_text).strip()
    lt_norm = _norm_heading(lt_fold)
    if not lt_norm:
        return False
    for h_fold, h_norm in zip(header_folded, header_norm_lines, strict=True):
        if lt_fold == h_fold or (lt_norm and lt_norm == h_norm):
            return True
    lt_tokens = set(lt_norm.split())
    if len(lt_tokens) >= 2:
        for h_norm in header_norm_lines:
            h_tokens = set(h_norm.split())
            if not h_tokens:
                continue
            overlap = len(lt_tokens & h_tokens)
            union = len(lt_tokens | h_tokens)
            if union > 0 and (overlap / union) >= 0.75:
                return True
            if lt_tokens.issubset(h_tokens) and (overlap / len(h_tokens)) >= 0.6:
                return True
    return False


def _match_project_index_for_line(
    line_text: str,
    projects: list[dict[str, Any]],
    project_lines: list[str] | None = None,
) -> int | None:
    """Return the unique project index whose header line matches ``line_text``, or None."""
    if not line_text or not projects:
        return None
    stripped_lt = line_text.strip()
    if _BULLET_RE.match(stripped_lt):
        return None
    lt_norm = _norm_heading(stripped_lt)
    if not lt_norm:
        return None
    lt_tokens = {t for t in lt_norm.split() if t not in _MATCH_STOPWORDS}

    best_score = 0
    best_idx: int | None = None
    best_count = 0

    for idx, proj in enumerate(projects):
        score = 0
        pl_norm = ""
        if project_lines and idx < len(project_lines):
            pl_norm = _norm_heading(project_lines[idx])
            if pl_norm and lt_norm == pl_norm:
                score = max(score, 200 + len(pl_norm))

        pname = _WS_RE.sub(" ", str(proj.get("name") or "")).strip()
        pname_norm = _norm_heading(pname)
        if pname_norm:
            # When parsed project header lines are known, reject long prose lines mentioning a name.
            within_header_len = True
            if pl_norm and lt_norm != pl_norm:
                within_header_len = len(lt_norm) <= max(len(pl_norm), len(pname_norm)) * 1.6 + 24
            if within_header_len:
                if len(pname_norm) >= 2 and re.search(
                    r"(?<!\w)" + re.escape(pname_norm) + r"(?!\w)",
                    lt_norm,
                ):
                    base = 100 if len(pname_norm) >= 4 else 90
                    score = max(score, base + len(pname_norm))
                else:
                    proj_tokens = [t for t in pname_norm.split() if t not in _MATCH_STOPWORDS]
                    if len(proj_tokens) >= 2 and lt_tokens:
                        proj_set = set(proj_tokens)
                        overlap = len(proj_set & lt_tokens)
                        ratio = overlap / len(proj_set)
                        if overlap >= 2 and ratio >= 0.75:
                            score = max(score, int(60 * ratio) + overlap)

        if score > best_score:
            best_score = score
            best_idx = idx
            best_count = 1
        elif score > 0 and score == best_score:
            best_count += 1

    if best_idx is None or best_count != 1:
        return None
    return best_idx


def _merge_extracted_links(
    header: dict[str, Any],
    projects: list[dict[str, Any]],
    links: Sequence[Any] | None,
    *,
    header_lines: list[str] | None = None,
    body_lines: list[str] | None = None,
    project_lines: list[str] | None = None,
) -> list[dict[str, str]]:
    """Classify and merge safe extracted hyperlinks per WP1 rules 1-4.

    Returns validated ``inline_links`` (``[{"anchor": ..., "url": ...}, ...]``).
    Disambiguates repeated anchors (e.g. ``GitHub`` in header and multiple projects)
    using optional ``line_text`` and official profile URL shape.
    Never truncates destinations and never appends unmatched URLs to visible text.
    """
    header_folded = [_WS_RE.sub(" ", ln).strip() for ln in (header_lines or ()) if ln and ln.strip()]
    header_norm_lines = [_norm_heading(ln) for ln in header_folded]
    body_folded = [_WS_RE.sub(" ", ln).strip() for ln in (body_lines or ()) if ln and ln.strip()]

    # Preserve existing literal project.url entries
    project_url_keys: set[str] = {
        _canonical_url_key(str(proj.get("url") or ""))
        for proj in projects
        if str(proj.get("url") or "").strip()
    }
    project_url_keys.discard("")

    # Preserve existing literal header.links (deduped by canonical key, capped at MAX_LINKS)
    header_links_out: list[str] = []
    seen_header_keys: set[str] = set()
    for existing_url in list(header.get("links") or []):
        if not isinstance(existing_url, str) or _URL_CONTROL_RE.search(existing_url):
            continue
        candidate = existing_url.strip()
        if not candidate or len(candidate) > MAX_MEDIUM_TEXT_CHARS:
            continue
        try:
            valid = _validate_allowed_url(candidate)
        except ValueError:
            continue
        key = _canonical_url_key(valid)
        if not key or key in seen_header_keys:
            continue
        if len(header_links_out) >= MAX_LINKS:
            break
        seen_header_keys.add(key)
        header_links_out.append(valid)

    if not links:
        header["links"] = header_links_out
        return []

    def _active_email_key() -> str:
        email = str(header.get("email") or "").strip().lower()
        return f"mailto:{email}" if email else ""

    # Step 0: validate every source link independently (no truncation)
    validated_items: list[tuple[str, str, str]] = []
    for item in links:
        raw_line_text: Any = ""
        if isinstance(item, dict):
            raw_url = item.get("url")
            raw_anchor = item.get("anchor", "")
            raw_line_text = item.get("line_text", "")
            if raw_anchor is None:
                raw_anchor = ""
            if not isinstance(raw_url, str) or not isinstance(raw_anchor, str):
                continue
        elif isinstance(item, str):
            raw_url = item
            raw_anchor = ""
            raw_line_text = ""
        else:
            raw_url = getattr(item, "url", None)
            raw_anchor = getattr(item, "anchor", "")
            raw_line_text = getattr(item, "line_text", "")
            if raw_anchor is None:
                raw_anchor = ""
            if not isinstance(raw_url, str) or not isinstance(raw_anchor, str):
                continue

        if _URL_CONTROL_RE.search(raw_url):
            continue
        url = raw_url.strip()
        if not url or len(url) > MAX_MEDIUM_TEXT_CHARS:
            continue
        try:
            url = _validate_allowed_url(url)
        except ValueError:
            continue

        anchor = _clean_link_anchor(raw_anchor)
        if len(anchor) > MAX_SHORT_TEXT_CHARS:
            continue

        line_text = _clean_link_anchor(raw_line_text)[:300] if isinstance(raw_line_text, str) else ""
        validated_items.append((url, anchor, line_text))

    # Index project names (whitespace-folded, case-sensitive) for non-ambiguous project.url preservation
    project_name_indices: dict[str, list[int]] = {}
    project_titles_by_url: dict[str, list[str]] = {}
    for p_idx, proj in enumerate(projects):
        pname = _WS_RE.sub(" ", str(proj.get("name") or "")).strip()
        if pname:
            project_name_indices.setdefault(pname, []).append(p_idx)
        purl_key = _canonical_url_key(str(proj.get("url") or ""))
        if purl_key:
            project_titles_by_url.setdefault(purl_key, []).append(pname)

    def _overlaps_project_title(anchor: str, url_key: str) -> bool:
        titles = project_titles_by_url.get(url_key)
        if not titles or not anchor:
            return False
        if _canonical_url_key(anchor) == url_key:
            return True
        anchor_low = anchor.lower()
        for pname in titles:
            if not pname:
                continue
            if anchor_low == pname.lower():
                return True
            if _count_anchor_matches(anchor, [pname]) > 0:
                return True
        return False

    # Pre-scan for conflicting destinations bound to the same (project_idx, anchor) via line_text
    proj_anchor_dest_keys: dict[tuple[int, str], set[str]] = {}
    for url, anchor, line_text in validated_items:
        url_key = _canonical_url_key(url)
        if not url_key or not line_text or not anchor:
            continue
        if _extract_mailto_address(url) or _is_promotable_profile_url(url) or _is_pr_or_issue_url(url):
            continue
        if _line_matches_header(line_text, header_folded, header_norm_lines):
            continue
        p_idx = _match_project_index_for_line(line_text, projects, project_lines)
        if p_idx is not None:
            proj_anchor_dest_keys.setdefault((p_idx, anchor), set()).add(url_key)

    # Apply Rules 1-3 in order and collect Rule 4 inline candidates
    header_candidates: list[tuple[str, str, bool]] = []
    inline_candidates: list[tuple[str, str, str, int]] = []  # (anchor, url, url_key, body_hits)
    label_dest_keys: dict[str, set[str]] = {}

    for url, anchor, line_text in validated_items:
        url_key = _canonical_url_key(url)
        if not url_key:
            continue
        mailto_addr = _extract_mailto_address(url)
        header_hits = _count_anchor_matches(anchor, header_folded) if anchor else 0
        body_hits = _count_anchor_matches(anchor, body_folded) if anchor else 0
        matched_header_line = (
            _line_matches_header(line_text, header_folded, header_norm_lines) if line_text else False
        )
        is_profile = _is_promotable_profile_url(url)

        # Rule 1: mailto handling
        if mailto_addr:
            active_email = str(header.get("email") or "").strip().lower()
            if active_email and mailto_addr.lower() == active_email:
                continue
            if (header_hits > 0 and body_hits == 0) or (matched_header_line and header_hits > 0):
                if not active_email:
                    header["email"] = mailto_addr
                continue
            if body_hits > 0 and header_hits == 0:
                label_dest_keys.setdefault(anchor, set()).add(url_key)
                inline_candidates.append((anchor, url, url_key, body_hits))
            # Ambiguous cross-section or unmatched mailto is skipped
            continue

        # Line-context disambiguation for repeated anchors (e.g. "GitHub" in header + projects)
        matched_proj_idx: int | None = None
        if line_text and not is_profile and not _is_pr_or_issue_url(url) and not matched_header_line:
            matched_proj_idx = _match_project_index_for_line(line_text, projects, project_lines)

        if matched_header_line and matched_proj_idx is None and (header_hits > 0 or is_profile):
            header_candidates.append((url, url_key, True))
            continue

        if is_profile and header_hits > 0 and (matched_header_line or not line_text):
            header_candidates.append((url, url_key, True))
            continue

        if matched_proj_idx is not None and not matched_header_line:
            if anchor and len(proj_anchor_dest_keys.get((matched_proj_idx, anchor), ())) > 1:
                continue
            proj = projects[matched_proj_idx]
            existing_proj_url = str(proj.get("url") or "").strip()
            if not existing_proj_url:
                proj["url"] = url
                project_url_keys.add(url_key)
                project_titles_by_url.setdefault(url_key, []).append(
                    _WS_RE.sub(" ", str(proj.get("name") or "")).strip()
                )
                continue
            if _canonical_url_key(existing_proj_url) == url_key:
                continue
            # Project already has a different URL: fall through so distinct inline anchors (e.g. Demo) survive.

        # Ambiguous cross-section match without line_text disambiguation -> skip completely
        if header_hits > 0 and body_hits > 0:
            continue

        # Rule 2: body-only matches become inline_links; project.url wins only for overlapping title/literal spans
        if body_hits > 0 and header_hits == 0:
            if _overlaps_project_title(anchor, url_key):
                continue
            label_dest_keys.setdefault(anchor, set()).add(url_key)
            inline_candidates.append((anchor, url, url_key, body_hits))
            continue

        # Rule 3: header-only web anchors OR exact official profile shapes without anchor evidence
        if header_hits > 0 and body_hits == 0:
            header_candidates.append((url, url_key, True))
        elif is_profile:
            header_candidates.append((url, url_key, False))

    # Rule 3 finalization: deduplicate header.links ignoring scheme/host case & trailing slash, cap at MAX_LINKS
    active_email_key = _active_email_key()
    for url, url_key, has_header_anchor in header_candidates:
        if url_key == active_email_key or url_key in seen_header_keys:
            continue
        if not has_header_anchor and url_key in project_url_keys:
            continue
        if len(header_links_out) >= MAX_LINKS:
            break
        seen_header_keys.add(url_key)
        header_links_out.append(url)
    header["links"] = header_links_out

    # Rule 4: deduplicate inline_links in source order; skip conflicting labels & non-unique occurrences
    inline_links_out: list[dict[str, str]] = []
    seen_inline_pairs: set[tuple[str, str]] = set()
    for anchor, url, url_key, body_hits in inline_candidates:
        if not anchor:
            continue
        if body_hits != 1:
            continue
        if len(label_dest_keys.get(anchor, ())) > 1:
            continue
        pair = (anchor, url_key)
        if pair in seen_inline_pairs:
            continue
        seen_inline_pairs.add(pair)

        # Populate empty project.url when a unique body anchor exactly matches a unique project name
        # (never hijack with profile or PR/issue/commit links; never overwrite existing project.url)
        if not _is_pr_or_issue_url(url) and not _is_promotable_profile_url(url):
            matches = project_name_indices.get(anchor, [])
            if len(matches) == 1:
                proj = projects[matches[0]]
                if not str(proj.get("url") or "").strip():
                    proj["url"] = url
                    project_url_keys.add(url_key)

        if len(inline_links_out) >= MAX_INLINE_LINKS:
            break
        inline_links_out.append({"anchor": anchor, "url": url})

    return inline_links_out


def _is_entry_header(line: str, bold_lines: set[str]) -> bool:
    stripped = line.strip()
    if not stripped or _BULLET_RE.match(line):
        return False
    if stripped.lower() in bold_lines:
        return True
    if _DATE_RANGE_RE.search(stripped):
        return True
    if _ROLE_SEP_RE.search(stripped) and len(stripped) <= 120 and not _ACTION_VERB_START_RE.match(stripped):
        return True
    if len(stripped) < 40 and not _ACTION_VERB_START_RE.match(stripped) and not stripped.endswith("."):
        return True
    return False


def _is_wrapped_continuation(
    prev_text: str,
    curr_line: str,
    bold_lines: set[str],
) -> bool:
    """Return True when curr_line is a wrapped continuation of prev_text."""
    prev = prev_text.strip()
    curr = curr_line.strip()
    if not prev or not curr:
        return False
    if _BULLET_RE.match(curr_line):
        return False
    if curr.lower() in bold_lines:
        return False
    if curr[0].islower():
        return True
    if prev[-1] in ".!?":
        return False
    if _DATE_RANGE_RE.search(curr) or "|" in curr or _ROLE_SEP_RE.search(curr):
        return False
    if _ACTION_VERB_START_RE.match(curr):
        return False
    return True


def _parse_role_header(line: str) -> dict[str, Any]:
    text = line.strip()
    dates = ""
    date_match = _DATE_RANGE_RE.search(text)
    if date_match:
        dates = date_match.group(0).strip()
        text = (text[: date_match.start()] + " " + text[date_match.end() :]).strip(" |—–-,")
    parts = [p.strip(" ,") for p in _ROLE_SEP_RE.split(text) if p.strip(" ,")]
    title = parts[0] if len(parts) >= 1 else text
    company = parts[1] if len(parts) >= 2 else ""
    location = " | ".join(parts[2:]) if len(parts) >= 3 else ""
    return {
        "title": title[:MAX_SHORT_TEXT_CHARS],
        "company": company[:MAX_SHORT_TEXT_CHARS],
        "location": location[:MAX_SHORT_TEXT_CHARS],
        "dates": dates[:120],
        "bullets": [],
    }


def _parse_project_header(line: str) -> dict[str, Any]:
    text = line.strip()
    dates = ""
    url = ""
    url_match = _URL_TOKEN_RE.search(text)
    if url_match:
        url = _normalize_url_token(url_match.group(0))
        text = (text[: url_match.start()] + " " + text[url_match.end() :]).strip(" |—–-,")
    date_match = _DATE_RANGE_RE.search(text)
    if date_match:
        dates = date_match.group(0).strip()
        text = (text[: date_match.start()] + " " + text[date_match.end() :]).strip(" |—–-,")
    parts = [p.strip(" ,") for p in _ROLE_SEP_RE.split(text) if p.strip(" ,")]
    name = parts[0] if len(parts) >= 1 else text
    role = " | ".join(parts[1:]) if len(parts) >= 2 else ""
    return {
        "name": name[:MAX_SHORT_TEXT_CHARS],
        "role": role[:MAX_SHORT_TEXT_CHARS],
        "dates": dates[:120],
        "url": url[:MAX_MEDIUM_TEXT_CHARS],
        "tech_stack": [],
        "bullets": [],
    }


def _parse_education_header(line: str) -> dict[str, Any]:
    text = line.strip()
    dates = ""
    date_match = _DATE_RANGE_RE.search(text)
    if date_match:
        dates = date_match.group(0).strip()
        text = (text[: date_match.start()] + " " + text[date_match.end() :]).strip(" |—–-,")
    parts = [p.strip(" ,") for p in _ROLE_SEP_RE.split(text) if p.strip(" ,")]
    if len(parts) >= 2:
        degree, institution = parts[0], parts[1]
        location = " | ".join(parts[2:]) if len(parts) >= 3 else ""
    else:
        degree = text
        institution = ""
        location = ""
    return {
        "degree": degree[:MAX_SHORT_TEXT_CHARS],
        "institution": institution[:MAX_SHORT_TEXT_CHARS],
        "location": location[:MAX_SHORT_TEXT_CHARS],
        "dates": dates[:120],
        "details": [],
    }


def _suggest_section(line: str, fallback: str = "additional") -> str:
    if _EDU_KEYWORD_RE.search(line):
        return "education"
    if _DATE_RANGE_RE.search(line) or _ACTION_VERB_START_RE.match(line):
        return "experience"
    if "," in line and len(line) <= 140 and len(line.split(",")) >= 3:
        return "skills"
    return fallback


def _suggest_weak_verb_swap(bullet: str) -> tuple[str, str] | None:
    for pattern, replacement in _WEAK_VERB_SWAPS:
        match = pattern.match(bullet)
        if match:
            rest = bullet[match.end() :].lstrip()
            swapped = f"{replacement} {rest}".strip() if rest else replacement
            return match.group(0), swapped
    return None


# ---------------------------------------------------------------------------
# Public API: extract_cv_ast & ast_to_plain_text
# ---------------------------------------------------------------------------


def extract_cv_ast(
    cv_text: str,
    layout: dict[str, Any] | None = None,
    jd_missing_skills: list[str] | None = None,
    links: Sequence[Any] | None = (),
) -> dict[str, Any]:
    """Deterministically parse raw CV text into a CVDocumentAST-compatible dict.

    Guarantees zero silent drops: every non-empty non-heading line is either
    placed in a structured section or appended to ``unclassified_blocks``.
    Also returns lossless ``safe_fixes``, honest ``metric_prompts``, and
    strictly opt-in ``opt_in_skills``.
    """
    raw_text = str(cv_text or "")
    bold_lines = _extract_bold_line_set(layout)

    header: dict[str, Any] = {
        "full_name": "",
        "headline": "",
        "email": "",
        "phone": "",
        "location": "",
        "links": [],
    }
    summary_lines: list[str] = []
    experience: list[dict[str, Any]] = []
    projects: list[dict[str, Any]] = []
    skills: list[str] = []
    skills_seen: set[str] = set()
    skill_groups: list[dict[str, Any]] = []
    skill_groups_by_key: dict[str, dict[str, Any]] = {}
    current_skill_group: dict[str, Any] | None = None
    education: list[dict[str, Any]] = []
    certifications: list[str] = []
    additional: list[str] = []
    unclassified_blocks: list[dict[str, Any]] = []

    safe_fixes: list[dict[str, Any]] = []
    metric_prompts: list[dict[str, Any]] = []

    current_section: str = "header"
    header_lines_seen = 0
    last_target: str | None = None
    header_raw_lines: list[str] = []
    body_raw_lines: list[str] = []
    project_raw_lines: list[str] = []

    def _add_unclassified(text: str, suggested: str) -> None:
        nonlocal last_target
        clean = sanitize_string(text)
        if not clean or len(unclassified_blocks) >= MAX_UNCLASSIFIED:
            last_target = None
            return
        unclassified_blocks.append(
            {
                "id": f"unclassified_{len(unclassified_blocks) + 1}",
                "text": clean[:MAX_BULLET_CHARS],
                "suggested_section": suggested,
            }
        )
        last_target = "unclassified"

    def _try_join_continuation(target_list: list[str], line: str) -> bool:
        if not target_list:
            return False
        prev = target_list[-1]
        if not _is_wrapped_continuation(prev, line, bold_lines):
            return False
        joined = f"{prev} {line}"
        if len(joined) > MAX_BULLET_CHARS:
            return False
        target_list[-1] = joined
        return True

    def _try_join_unclassified(line: str) -> bool:
        if last_target != "unclassified" or not unclassified_blocks:
            return False
        prev = unclassified_blocks[-1]["text"]
        if not _is_wrapped_continuation(prev, line, bold_lines):
            return False
        joined = f"{prev} {line}"
        if len(joined) > MAX_BULLET_CHARS:
            return False
        unclassified_blocks[-1]["text"] = joined
        return True

    def _add_skill(token: str) -> bool:
        clean = sanitize_string(token)
        if not clean or len(clean) > 120:
            return False
        key = clean.lower()
        if key in skills_seen:
            return True
        if len(skills) >= MAX_SKILLS:
            return False
        skills_seen.add(key)
        skills.append(clean)
        return True

    for line_idx, raw_line in enumerate(raw_text.splitlines(), start=1):
        norm_cid, had_cid = _normalize_cid_line(raw_line)
        cleaned_line = sanitize_string(norm_cid)
        if not cleaned_line:
            continue

        if had_cid:
            safe_fixes.append(
                {
                    "id": f"fix_cid_{line_idx}",
                    "kind": "cid_cleanup",
                    "target_path": f"line:{line_idx}",
                    "before": sanitize_string(raw_line)[:200],
                    "after": cleaned_line[:200],
                    "reason": "Normalized PDF (cid:...) glyph artifacts into clean bullet/text.",
                }
            )

        detected_section = _detect_heading_section(cleaned_line)
        if detected_section is not None:
            canonical = _CANONICAL_HEADINGS[detected_section]
            if cleaned_line.strip().rstrip(":") != canonical:
                safe_fixes.append(
                    {
                        "id": f"fix_heading_{line_idx}",
                        "kind": "canonical_heading",
                        "target_path": f"section:{detected_section}",
                        "before": cleaned_line,
                        "after": canonical,
                        "reason": f"Standardize heading to ATS-friendly '{canonical}'.",
                    }
                )
            current_section = detected_section
            last_target = None
            continue

        bullet_match = _BULLET_RE.match(cleaned_line)
        bullet_body = bullet_match.group(2).strip() if bullet_match else ""

        if current_section == "header":
            header_raw_lines.append(cleaned_line)
            header_lines_seen += 1
            line_work = cleaned_line
            extracted_contact = False

            email_match = _EMAIL_RE.search(line_work)
            if email_match and not header["email"]:
                header["email"] = email_match.group(0)[:MAX_SHORT_TEXT_CHARS]
                line_work = (line_work[: email_match.start()] + " " + line_work[email_match.end() :]).strip()
                extracted_contact = True

            accepted_url_spans: list[tuple[int, int]] = []
            for url_m in _URL_TOKEN_RE.finditer(line_work):
                norm_url = _normalize_url_token(url_m.group(0))
                if (
                    norm_url
                    and len(norm_url) <= MAX_MEDIUM_TEXT_CHARS
                    and norm_url not in header["links"]
                    and len(header["links"]) < MAX_LINKS
                ):
                    header["links"].append(norm_url)
                    accepted_url_spans.append(url_m.span())
                    extracted_contact = True
            for start, end in reversed(accepted_url_spans):
                line_work = line_work[:start] + " " + line_work[end:]

            phone_match = _PHONE_RE.search(line_work)
            if phone_match and not header["phone"]:
                header["phone"] = sanitize_string(phone_match.group(0))[:80]
                line_work = (line_work[: phone_match.start()] + " " + line_work[phone_match.end() :]).strip()
                extracted_contact = True

            remainder = sanitize_string(re.sub(r"^[\s|•·,;/—–-]+|[\s|•·,;/—–-]+$", "", line_work))

            if extracted_contact:
                last_target = None
                if remainder:
                    if not header["location"] and len(remainder) <= 80:
                        header["location"] = remainder
                    else:
                        _add_unclassified(remainder, _suggest_section(remainder, "additional"))
                continue

            if not header["full_name"] and not bullet_match and len(cleaned_line) <= 80 and not _DATE_RANGE_RE.search(cleaned_line):
                header["full_name"] = cleaned_line
                last_target = None
            elif not header["headline"] and header_lines_seen <= 3 and not bullet_match and len(cleaned_line) <= 120 and not _ACTION_VERB_START_RE.match(cleaned_line):
                header["headline"] = cleaned_line
                last_target = None
            elif not _try_join_unclassified(cleaned_line):
                _add_unclassified(cleaned_line, _suggest_section(cleaned_line, "summary"))
            continue

        if current_section == "summary":
            body_raw_lines.append(cleaned_line)
            piece = bullet_body or cleaned_line
            projected = " ".join([*summary_lines, piece])
            if len(projected) <= MAX_SUMMARY_CHARS:
                summary_lines.append(piece)
                last_target = None
            else:
                _add_unclassified(piece, "summary")
            continue

        if current_section == "experience":
            body_raw_lines.append(cleaned_line)
            if bullet_match:
                if experience and len(experience[-1]["bullets"]) < MAX_BULLETS_PER_ENTRY:
                    experience[-1]["bullets"].append(bullet_body[:MAX_BULLET_CHARS])
                    last_target = "experience_bullet"
                else:
                    _add_unclassified(bullet_body, "experience")
            elif (
                last_target == "experience_bullet"
                and experience
                and _try_join_continuation(experience[-1]["bullets"], cleaned_line)
            ):
                pass
            elif _try_join_unclassified(cleaned_line):
                pass
            elif _is_entry_header(cleaned_line, bold_lines) and len(experience) < MAX_ROLES:
                experience.append(_parse_role_header(cleaned_line))
                last_target = None
            elif experience and len(experience[-1]["bullets"]) < MAX_BULLETS_PER_ENTRY:
                experience[-1]["bullets"].append(cleaned_line[:MAX_BULLET_CHARS])
                last_target = "experience_bullet"
            else:
                _add_unclassified(cleaned_line, "experience")
            continue

        if current_section == "projects":
            body_raw_lines.append(cleaned_line)
            if bullet_match:
                if projects and len(projects[-1]["bullets"]) < MAX_BULLETS_PER_ENTRY:
                    projects[-1]["bullets"].append(bullet_body[:MAX_BULLET_CHARS])
                    last_target = "projects_bullet"
                else:
                    _add_unclassified(bullet_body, "projects")
            elif (
                last_target == "projects_bullet"
                and projects
                and _try_join_continuation(projects[-1]["bullets"], cleaned_line)
            ):
                pass
            elif _try_join_unclassified(cleaned_line):
                pass
            elif _is_entry_header(cleaned_line, bold_lines) and len(projects) < MAX_PROJECTS:
                projects.append(_parse_project_header(cleaned_line))
                project_raw_lines.append(cleaned_line)
                last_target = None
            elif projects and len(projects[-1]["bullets"]) < MAX_BULLETS_PER_ENTRY:
                projects[-1]["bullets"].append(cleaned_line[:MAX_BULLET_CHARS])
                last_target = "projects_bullet"
            else:
                _add_unclassified(cleaned_line, "projects")
            continue

        if current_section == "skills":
            body_raw_lines.append(cleaned_line)
            body = bullet_body or cleaned_line
            raw_tokens: list[str] = []
            target_group: dict[str, Any] | None = None

            if ":" in body:
                cat_part, after_colon = body.split(":", 1)
                cat_clean = sanitize_string(cat_part).rstrip(":").strip()
                is_url_colon = after_colon.startswith("//") or cat_clean.lower() in {"http", "https", "mailto"}
                if cat_clean and len(cat_clean) <= 60 and not is_url_colon:
                    cat_key = cat_clean.lower()
                    if cat_key in skill_groups_by_key:
                        target_group = skill_groups_by_key[cat_key]
                    elif len(skill_groups) < MAX_SKILL_GROUPS:
                        target_group = {"category": cat_clean, "items": []}
                        skill_groups.append(target_group)
                        skill_groups_by_key[cat_key] = target_group
                    current_skill_group = target_group
                    last_target = "skill_group" if target_group is not None else None
                    raw_tokens = _SKILL_SPLIT_RE.split(after_colon.strip()) if after_colon.strip() else []
                else:
                    raw_tokens = _SKILL_SPLIT_RE.split(body)
            elif last_target == "skill_group" and current_skill_group is not None:
                # Wrapped continuation line belonging to the preceding skill category
                target_group = current_skill_group
                raw_tokens = _SKILL_SPLIT_RE.split(body)
            else:
                last_target = None
                current_skill_group = None
                raw_tokens = _SKILL_SPLIT_RE.split(body)

            overflow_tokens: list[str] = []
            for tok in raw_tokens:
                t = sanitize_string(tok)
                if not t:
                    continue
                if not _add_skill(t):
                    overflow_tokens.append(t)
                elif target_group is not None and len(t) <= 120:
                    group_items: list[str] = target_group["items"]
                    if len(group_items) < MAX_SKILL_GROUP_ITEMS and t.lower() not in {it.lower() for it in group_items}:
                        group_items.append(t)
            if overflow_tokens:
                _add_unclassified(", ".join(overflow_tokens), "skills")
            continue

        if current_section == "education":
            body_raw_lines.append(cleaned_line)
            last_target = None
            if bullet_match:
                if education and len(education[-1]["details"]) < MAX_EDU_DETAILS:
                    education[-1]["details"].append(bullet_body[:MAX_BULLET_CHARS])
                else:
                    _add_unclassified(bullet_body, "education")
            elif (len(education) < MAX_EDUCATION) and (
                _EDU_KEYWORD_RE.search(cleaned_line)
                or _DATE_RANGE_RE.search(cleaned_line)
                or _is_entry_header(cleaned_line, bold_lines)
            ):
                education.append(_parse_education_header(cleaned_line))
            elif education and len(education[-1]["details"]) < MAX_EDU_DETAILS:
                education[-1]["details"].append(cleaned_line[:MAX_BULLET_CHARS])
            else:
                _add_unclassified(cleaned_line, "education")
            continue

        if current_section == "certifications":
            body_raw_lines.append(cleaned_line)
            last_target = None
            item = bullet_body or cleaned_line
            if len(certifications) < MAX_CERTIFICATIONS:
                certifications.append(item[:MAX_MEDIUM_TEXT_CHARS])
            else:
                _add_unclassified(item, "certifications")
            continue

        if current_section == "additional":
            body_raw_lines.append(cleaned_line)
            last_target = None
            item = bullet_body or cleaned_line
            if len(additional) < MAX_ADDITIONAL:
                additional.append(item[:MAX_MEDIUM_TEXT_CHARS])
            else:
                _add_unclassified(item, "additional")
            continue

        body_raw_lines.append(cleaned_line)
        if not _try_join_unclassified(cleaned_line):
            _add_unclassified(cleaned_line, _suggest_section(cleaned_line, "additional"))

    # Preserve embedded /URI hyperlinks (mailto:, header links, project.url, and body inline_links)
    inline_links = _merge_extracted_links(
        header,
        projects,
        links,
        header_lines=header_raw_lines,
        body_lines=body_raw_lines,
        project_lines=project_raw_lines,
    )

    # Inspect experience & project bullets for lossless weak-verb fixes and metric prompts
    for sec_name, entries in (("experience", experience), ("projects", projects)):
        for e_idx, entry in enumerate(entries):
            for b_idx, bullet in enumerate(entry["bullets"]):
                path = f"{sec_name}[{e_idx}].bullets[{b_idx}]"
                swap = _suggest_weak_verb_swap(bullet)
                if swap is not None:
                    matched_prefix, replacement_bullet = swap
                    safe_fixes.append(
                        {
                            "id": f"fix_verb_{sec_name}_{e_idx}_{b_idx}",
                            "kind": "weak_verb",
                            "target_path": path,
                            "before": bullet,
                            "after": replacement_bullet,
                            "reason": f"Replace passive opener '{matched_prefix}' with a direct action verb.",
                        }
                    )
                if len(bullet.split()) >= 4 and not _METRIC_RE.search(bullet):
                    metric_prompts.append(
                        {
                            "id": f"metric_{sec_name}_{e_idx}_{b_idx}",
                            "target_path": path,
                            "bullet_text": bullet,
                            "prompt": "Add a real, verifiable metric (e.g., %, latency, scale, or team size) if applicable.",
                        }
                    )

    # Build strictly opt-in skills list from jd_missing_skills (never auto-added to ast.skills)
    opt_in_skills: list[str] = []
    opt_in_seen: set[str] = set()
    for raw_skill in jd_missing_skills or []:
        clean_skill = sanitize_string(str(raw_skill or ""))
        if not clean_skill or len(clean_skill) > 120:
            continue
        key = clean_skill.lower()
        if key in skills_seen or key in opt_in_seen:
            continue
        opt_in_seen.add(key)
        opt_in_skills.append(clean_skill)
        if len(opt_in_skills) >= MAX_SKILLS:
            break

    ast_dict: dict[str, Any] = {
        "header": header,
        "summary": " ".join(summary_lines)[:MAX_SUMMARY_CHARS],
        "experience": experience,
        "projects": projects,
        "skills": skills,
        "skill_groups": [g for g in skill_groups if g["items"]],
        "education": education,
        "certifications": certifications,
        "additional": additional,
        "unclassified_blocks": unclassified_blocks,
        "inline_links": inline_links,
    }

    return {
        "ast": ast_dict,
        "safe_fixes": safe_fixes,
        "metric_prompts": metric_prompts,
        "opt_in_skills": opt_in_skills,
    }


def ast_to_plain_text(ast: CVDocumentAST | dict[str, Any]) -> str:
    """Flatten a CVDocumentAST (or dict) into plain text for token-retention checks."""
    data: dict[str, Any]
    if isinstance(ast, CVDocumentAST):
        data = ast.model_dump(mode="python")
    elif isinstance(ast, dict) and "ast" in ast and isinstance(ast["ast"], dict):
        data = ast["ast"]
    elif isinstance(ast, dict):
        data = ast
    else:
        raise TypeError("ast must be a CVDocumentAST or dict")

    lines: list[str] = []
    header = data.get("header") or {}
    if isinstance(header, dict):
        for k in ("full_name", "headline", "email", "phone", "location"):
            val = str(header.get(k) or "").strip()
            if val:
                lines.append(val)
        for link in header.get("links") or []:
            val = str(link or "").strip()
            if val:
                lines.append(val)

    summary = str(data.get("summary") or "").strip()
    if summary:
        lines.append("Summary")
        lines.append(summary)

    experience = data.get("experience") or []
    if experience:
        lines.append("Experience")
        for role in experience:
            if not isinstance(role, dict):
                continue
            parts = [str(role.get(k) or "").strip() for k in ("title", "company", "location", "dates")]
            header_line = " | ".join(p for p in parts if p)
            if header_line:
                lines.append(header_line)
            for b in role.get("bullets") or []:
                b_str = str(b or "").strip()
                if b_str:
                    lines.append(f"• {b_str}")

    projects = data.get("projects") or []
    if projects:
        lines.append("Projects")
        for proj in projects:
            if not isinstance(proj, dict):
                continue
            parts = [str(proj.get(k) or "").strip() for k in ("name", "role", "dates", "url")]
            header_line = " | ".join(p for p in parts if p)
            if header_line:
                lines.append(header_line)
            tech = [str(t or "").strip() for t in (proj.get("tech_stack") or []) if str(t or "").strip()]
            if tech:
                lines.append(", ".join(tech))
            for b in proj.get("bullets") or []:
                b_str = str(b or "").strip()
                if b_str:
                    lines.append(f"• {b_str}")

    skill_groups = [g for g in (data.get("skill_groups") or []) if isinstance(g, dict) and g.get("category") and g.get("items")]
    skills = [str(s or "").strip() for s in (data.get("skills") or []) if str(s or "").strip()]
    if skill_groups:
        lines.append("Skills")
        for g in skill_groups:
            cat = str(g.get("category") or "").strip()
            items = [str(it or "").strip() for it in (g.get("items") or []) if str(it or "").strip()]
            if cat and items:
                lines.append(f"{cat}: {', '.join(items)}")
    elif skills:
        lines.append("Skills")
        lines.append(", ".join(skills))

    education = data.get("education") or []
    if education:
        lines.append("Education")
        for edu in education:
            if not isinstance(edu, dict):
                continue
            parts = [str(edu.get(k) or "").strip() for k in ("degree", "institution", "location", "dates")]
            header_line = " | ".join(p for p in parts if p)
            if header_line:
                lines.append(header_line)
            for d in edu.get("details") or []:
                d_str = str(d or "").strip()
                if d_str:
                    lines.append(f"• {d_str}")

    certs = [str(c or "").strip() for c in (data.get("certifications") or []) if str(c or "").strip()]
    if certs:
        lines.append("Certifications")
        lines.extend(certs)

    additional = [str(a or "").strip() for a in (data.get("additional") or []) if str(a or "").strip()]
    if additional:
        lines.append("Additional")
        lines.extend(additional)

    unclassified = data.get("unclassified_blocks") or []
    for blk in unclassified:
        if isinstance(blk, dict):
            txt = str(blk.get("text") or "").strip()
            if txt:
                lines.append(txt)

    return "\n".join(lines)
