"""Deterministic posting reality and advisory ghost-signal classification.

MIT attribution: Evergreen phrase dictionary, age/repost convergence thresholds
(oldAgeDays=90, repostThreshold=3, massThreshold=5, convergence=2), fake-freshness
detection, and hedged ghost criteria adapted from freehire
([https://github.com/strelov1/freehire](https://github.com/strelov1/freehire), internal/job/jobreality/{classify,dictionary}.go
and internal/job/ghost/classify.go).
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

CLASS_FRESH = "fresh"
CLASS_STALE = "stale"
CLASS_LIKELY_EVERGREEN = "likely-evergreen"

FRESH_WINDOW_DAYS = 14
OLD_AGE_DAYS = 90
REPOST_THRESHOLD = 3
MASS_THRESHOLD = 5
CONVERGENCE = 2

GHOST_NONE = "none"
GHOST_POSSIBLE = "possible"
GHOST_LIKELY = "likely"

EVERGREEN_PHRASES: tuple[str, ...] = (
    "always hiring",
    "always looking for",
    "always accepting applications",
    "we are always",
    "we're always",
    "talent community",
    "talent pool",
    "talent network",
    "future opportunities",
    "future openings",
    "general application",
    "open application",
    "ongoing recruitment",
    "ongoing hiring",
    "evergreen requisition",
    "pipeline requisition",
    # RU (from freehire dictionary.go)
    "всегда в поиске",
    "постоянно ищем",
    "постоянно в поиске",
    "кадровый резерв",
    "будущие вакансии",
)

__all__ = [
    "CLASS_FRESH",
    "CLASS_STALE",
    "CLASS_LIKELY_EVERGREEN",
    "FRESH_WINDOW_DAYS",
    "OLD_AGE_DAYS",
    "REPOST_THRESHOLD",
    "MASS_THRESHOLD",
    "CONVERGENCE",
    "GHOST_NONE",
    "GHOST_POSSIBLE",
    "GHOST_LIKELY",
    "EVERGREEN_PHRASES",
    "has_evergreen_marker",
    "detect_legitimacy_red_flags",
    "classify_reality",
    "classify_ghost",
]


def _parse_dt(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def has_evergreen_marker(description: str, title: str = "") -> str | None:
    """Return the matched evergreen phrase if present, else None."""
    haystack = f"{title or ''}\n{description or ''}".lower()
    for phrase in EVERGREEN_PHRASES:
        if phrase in haystack:
            return phrase
    return None


_AGENCY_RE = re.compile(
    r"\b(?:staffing|recruiting|recruitment|talent\s+agency|headhunt(?:er|ing)|placement\s+agency|hr\s+consultancy)\b",
    re.I,
)
_FREEMAIL_EMAIL_RE = re.compile(
    r"\b[a-z0-9._%+-]+@(?:gmail|yahoo|hotmail|outlook|aol|protonmail|proton|gmx|yandex|mail)\.com\b",
    re.I,
)
_APPLY_CONTACT_RE = re.compile(
    r"\b(?:apply|send|email|e-mail|contact|reach\s+out|submit|resume|cv|application|inquir(?:e|y)|hr|recruiter|hiring)\b|mailto:",
    re.I,
)
_MESSAGING_APPS_PATTERN = r"(?:whatsapp|telegram|viber|wechat|signal\s+(?:app|messenger))"
_MESSAGING_DIRECT_RE = re.compile(
    rf"(?:"
    rf"\bapply(?:\s+(?:now|here|today|directly|for\s+this\s+(?:role|job|position|opening)))?\s+(?:via|on|through|over|using)\s+{_MESSAGING_APPS_PATTERN}\b"
    rf"|\b(?:interview(?:s|ing)?|onboarding)\b[^.!?\n;]{{0,35}}\b(?:via|on|through|over|using)\s+{_MESSAGING_APPS_PATTERN}\b"
    rf"|\b(?:contact|reach\s+out\s+to|message|text|dm|chat\s+with)\s+(?:us|me|hr|our\s+(?:hr|team|recruiter|hiring\s+manager)|the\s+(?:recruiter|hiring\s+manager)|recruiter|hiring\s+manager|@[a-z0-9_.-]+|\+?\d[\d\s-]{{6,}})\b[^.!?\n;]{{0,30}}\b(?:via|on|through|over|using)\s+{_MESSAGING_APPS_PATTERN}\b"
    rf"|\b(?:send|submit)\s+(?:your\s+)?(?:resume|cv|application|details)\b[^.!?\n;]{{0,35}}\b(?:via|on|through|over|using|to)\s+{_MESSAGING_APPS_PATTERN}\b"
    rf"|\b{_MESSAGING_APPS_PATTERN}\s+only\b"
    rf")",
    re.I,
)
_MESSAGING_LINK_RE = re.compile(r"(?:wa\.me|t\.me)/", re.I)
_MESSAGING_ACTION_RE = re.compile(
    r"\b(?:apply|interview(?:s|ing)?|send\s+(?:your\s+)?(?:resume|cv|application|details)|submit|resume|cv|contact\s+(?:us|me|hr|recruiter|hiring)|reach\s+out|(?:message|text|dm)\s+(?:us|me|hr|recruiter|@)|add\s+(?:us|me)|chat\s+with)\b",
    re.I,
)
_SCAM_NEGATION_RE = re.compile(
    r"\b(?:never|zero|without|neither|nor|don't|doesn't|won't|(?:do|does|will|would)\s+not"
    r"|not\s+(?:charge|ask|require|collect|request|need|pay|send)"
    r"|no\s+(?!experience\b)(?:\w+\s+){0,3}(?:fee|fees|payment|payments|charge|charges|cost|costs|deposit|deposits|upfront|money|check|crypto|wire|gift))\b"
    r"|\bno\s*$",
    re.I,
)
_UPFRONT_FEE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:training|application|registration|processing|onboarding|upfront)\s+(?:fee|fees|payment)\b",
        re.I,
    ),
    re.compile(r"\b(?:pay|fee)\s+to\s+apply\b", re.I),
    re.compile(
        r"\bpay\s+(?:a\s+)?(?:small\s+)?(?:[\$€£]\s*\d[\d,]*(?:\.\d+)?\s+)?(?:training|application|registration|processing|onboarding|upfront|starter|kit)?\s*fee\b",
        re.I,
    ),
    re.compile(
        r"\b(?:candidates?|applicants?|new\s+hires?|you)\b[^.!?\n;]{0,40}\b(?:must|need\s+to|required\s+to|have\s+to|asked\s+to)\s+(?:pay|send|transfer|deposit)\b[^.!?\n;]{0,40}\b(?:fee|deposit|payment|money|funds|crypto|bitcoin|usdt|wire\s+transfer|gift\s+cards?)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:security|refundable|initial)\s+deposit\b[^.!?\n;]{0,50}\b(?:required|must\s+be|pay|paid|settled|before|onboarding|training|start|apply|wire\s+transfer|crypto)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:mail|send|issue|deposit|cash)\s+(?:you\s+)?(?:a\s+)?(?:cashier'?s\s+)?check\b[^.!?\n;]{0,60}\b(?:purchase|buy|order|pay\s+for|vendor|equipment|home\s+office|supplies|software)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:purchase|buy)\s+equipment\s+(?:via|with|by)\s+(?:a\s+)?(?:cashier'?s\s+)?check\b|\bcheck\s+to\s+(?:purchase|buy)\s+equipment\b|\bcashier'?s\s+check\b",
        re.I,
    ),
    re.compile(
        r"\b(?:send|pay|transfer|deposit|settle|settled|cover|purchase|buy)\b[^.!?\n;]{0,50}\b(?:wire\s+transfer|western\s+union|moneygram|gift\s+cards?|crypto(?:\s+payment)?|bitcoin|usdt)\b[^.!?\n;]{0,50}\b(?:fee|deposit|onboarding|training|equipment|apply|application|start|vendor|hiring|background\s+check|starter\s+kit)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:initial\s+deposit|onboarding|training|application|registration|processing|equipment|starter\s+kit)\b[^.!?\n;]{0,50}\b(?:wire\s+transfer|western\s+union|moneygram|gift\s+cards?|crypto(?:\s+payment)?|bitcoin|usdt)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:pay|paid|payment)\s+in\s+(?:gift\s+cards?|western\s+union|moneygram)\b",
        re.I,
    ),
)
_CONCRETE_ROLE_TERMS: frozenset[str] = frozenset({
    "build", "develop", "design", "implement", "architect", "deploy", "maintain", "debug",
    "test", "testing", "analyze", "manage", "coordinate", "write", "automate", "optimize",
    "integrate", "monitor", "troubleshoot", "deliver", "python", "java", "javascript",
    "typescript", "golang", "rust", "sql", "nosql", "aws", "gcp", "azure", "docker",
    "kubernetes", "react", "node", "api", "apis", "microservices", "backend", "frontend",
    "fullstack", "devops", "cloud", "linux", "git", "analytics", "excel", "figma",
    "salesforce", "crm", "erp", "accounting", "audit", "budget", "engineering", "engineer",
    "developer", "software", "systems", "database", "data", "machine", "learning",
    "security", "qa", "product", "roadmap", "infrastructure", "pipeline", "service",
    "services", "application", "applications", "code", "codebase", "review",
    "documentation", "reports", "clients", "customers", "revenue", "research", "model",
    "models", "ml", "ai",
})
_MLM_HYPE_PHRASES: tuple[str, ...] = (
    "unlimited earning",
    "be your own boss",
    "your own boss",
    "financial freedom",
    "no experience needed",
    "no experience required",
    "easy money",
    "start today",
    "make money fast",
    "earn thousands",
    "sky is the limit",
    "dream job",
    "passive income",
    "get rich",
)
_SHELL_BUZZWORDS: tuple[str, ...] = (
    "rockstar", "ninja", "guru", "wizard", "synergy", "wear many hats",
    "exciting opportunity", "disruptive", "world-class", "cutting-edge",
    "game-changer", "hustle", "motivated individual", "go-getter",
    "hit the ground running", "amazing opportunity",
)


def _has_unnegated_scam_match(desc: str) -> bool:
    for pat in _UPFRONT_FEE_PATTERNS:
        for m in pat.finditer(desc):
            clause_before = re.split(r"[.!?\n;]", desc[:m.start()])[-1][-80:]
            if not _SCAM_NEGATION_RE.search(clause_before):
                return True
    return False


def detect_legitimacy_red_flags(
    title: str,
    description: str,
    *,
    company: str = "",
) -> list[str]:
    """Return deterministic legitimacy/scam red-flag identifiers for a job posting."""
    desc = (description or "").strip()
    if not desc:
        return []
    flags: list[str] = []
    desc_low = desc.lower()
    company_and_desc = f"{company or ''}\n{desc}"

    if not _AGENCY_RE.search(company_and_desc):
        for m in _FREEMAIL_EMAIL_RE.finditer(desc):
            start = max(0, m.start() - 120)
            end = min(len(desc), m.end() + 120)
            if _APPLY_CONTACT_RE.search(desc[start:end]):
                flags.append("freemail_contact")
                break

    if _MESSAGING_DIRECT_RE.search(desc):
        flags.append("messaging_app_only")
    else:
        for m in _MESSAGING_LINK_RE.finditer(desc):
            start = max(0, m.start() - 80)
            end = min(len(desc), m.end() + 80)
            if _MESSAGING_ACTION_RE.search(desc[start:end]):
                flags.append("messaging_app_only")
                break

    if _has_unnegated_scam_match(desc):
        flags.append("upfront_fee_or_payment_scam")

    unicode_words = re.findall(r"[^\W_]{2,}", desc_low, flags=re.UNICODE)
    ascii_words = re.findall(r"[a-z0-9+#]{2,}", desc_low)
    if unicode_words and (len(ascii_words) / len(unicode_words)) >= 0.7:
        concrete_hits = sum(1 for w in ascii_words if w in _CONCRETE_ROLE_TERMS)
        if concrete_hits == 0:
            mlm_hits = sum(1 for phrase in _MLM_HYPE_PHRASES if phrase in desc_low)
            buzz_hits = sum(1 for phrase in _SHELL_BUZZWORDS if phrase in desc_low)
            unique_ratio = len(set(unicode_words)) / len(unicode_words)
            if (
                (mlm_hits >= 2 and (mlm_hits + buzz_hits) >= 3)
                or (len(unicode_words) >= 15 and unique_ratio <= 0.35 and (mlm_hits >= 1 or buzz_hits >= 2))
            ):
                flags.append("extreme_shell_posting")

    return flags


def classify_reality(
    title: str,
    description: str,
    *,
    company: str = "",
    posted_at: datetime | str | None = None,
    first_seen_at: datetime | str | None = None,
    repost_count: int = 0,
    mass_post_count: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Assign an advisory reality class ('fresh' | 'stale' | 'likely-evergreen') and reasons.

    Requires at least ``CONVERGENCE`` (2) independent signals to classify as
    ``likely-evergreen``; a single evergreen phrase or age alone never escalates.
    """
    ref_now = _parse_dt(now) or datetime.now(timezone.utc)
    seen_dt = _parse_dt(first_seen_at)
    posted_dt = _parse_dt(posted_at)

    seen_age_days = max(0, int((ref_now - seen_dt).total_seconds() // 86400)) if seen_dt else None
    posted_age_days = max(0, int((ref_now - posted_dt).total_seconds() // 86400)) if posted_dt else None

    if seen_age_days is not None and posted_age_days is not None:
        # BD-5: never let a smaller local seen_age_days mask an older posted_age_days.
        age_days = max(seen_age_days, posted_age_days)
    elif seen_age_days is not None:
        age_days = seen_age_days
    elif posted_age_days is not None:
        age_days = posted_age_days
    else:
        age_days = 0

    old = age_days >= OLD_AGE_DAYS
    mass_n = max(0, int(mass_post_count or 0))
    repost_n = max(0, int(repost_count or 0))
    mass_posted = mass_n >= MASS_THRESHOLD
    reposted = max(0, repost_n - mass_n) >= REPOST_THRESHOLD
    evergreen_phrase = has_evergreen_marker(description, title)
    has_evergreen = evergreen_phrase is not None

    reasons: list[str] = []
    if old:
        reasons.append(f"age_{age_days}d")
    if reposted:
        reasons.append(f"reposted_{repost_n}x")
    if mass_posted:
        reasons.append(f"mass_posted_{mass_n}x")
    if evergreen_phrase:
        reasons.append(f"evergreen_text:{evergreen_phrase}")

    signals = sum((old, reposted, mass_posted, has_evergreen))
    fake_freshness = bool(
        seen_age_days is not None
        and seen_age_days >= OLD_AGE_DAYS
        and posted_age_days is not None
        and posted_age_days <= FRESH_WINDOW_DAYS
    )
    if fake_freshness:
        reasons.append("fake_freshness")

    if signals >= CONVERGENCE:
        classification = CLASS_LIKELY_EVERGREEN
    elif age_days <= FRESH_WINDOW_DAYS and not has_evergreen:
        classification = CLASS_FRESH
    else:
        classification = CLASS_STALE

    legitimacy_flags = detect_legitimacy_red_flags(title, description, company=company)
    for flag in legitimacy_flags:
        reasons.append(f"legitimacy:{flag}")
    if "upfront_fee_or_payment_scam" in legitimacy_flags or len(legitimacy_flags) >= 2:
        scam_risk = "high"
    elif legitimacy_flags:
        scam_risk = "low"
    else:
        scam_risk = "none"

    return {
        "classification": classification,
        "age_days": age_days,
        "repost_count": repost_n,
        "fake_freshness": fake_freshness,
        "legitimacy_flags": legitimacy_flags,
        "scam_risk": scam_risk,
        "reasons": reasons,
    }


def classify_ghost(
    reality_class: str | None,
    *,
    fake_freshness: bool = False,
    silent_company_apps: int = 0,
    existing_ghost_level: str | None = None,
    existing_ghost_reasons: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Combine advisory structural reality and local silent-application evidence."""
    reasons: list[str] = [str(r) for r in (existing_ghost_reasons or []) if r]
    if reality_class == CLASS_LIKELY_EVERGREEN and "evergreen_posting" not in reasons:
        reasons.append("evergreen_posting")
    if fake_freshness and "fake_freshness" not in reasons:
        reasons.append("fake_freshness")
    if silent_company_apps > 0 and "silent_applications" not in reasons:
        reasons.append("silent_applications")

    structural_hits = sum((reality_class == CLASS_LIKELY_EVERGREEN, bool(fake_freshness)))
    if existing_ghost_level == GHOST_LIKELY or (
        silent_company_apps >= 1 and (structural_hits >= 1 or silent_company_apps >= 2)
    ):
        level = GHOST_LIKELY
    elif existing_ghost_level == GHOST_POSSIBLE or len(reasons) >= CONVERGENCE:
        level = GHOST_POSSIBLE
    else:
        level = existing_ghost_level or GHOST_NONE
    return level, reasons
