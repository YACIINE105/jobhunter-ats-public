"""Pre-tailoring hard eligibility gates: work authorization, permit timing, and CEFR languages.

Pure ``cv_tailor`` module (ADR 0005 compliant — zero ``job_hunter`` imports).
All gate verdicts carry deterministic reasons and exact quoted snippets from the JD.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

from .models import CVData, JDData

CEFR_RANKS: dict[str, int] = {
    "a1": 1,
    "a2": 2,
    "b1": 3,
    "b2": 4,
    "c1": 5,
    "c2": 6,
    "native": 6,
    "mother tongue": 6,
    "bilingual": 6,
    "fluent": 5,
    "proficient": 5,
    "business fluent": 5,
    "professional": 4,
    "working": 4,
    "conversational": 3,
    "intermediate": 3,
    "basic": 2,
    "elementary": 1,
}

# Ordered longest-first for phrase matching (with hyphen/space normalization).
_LEVEL_KEYS_BY_LEN = sorted(CEFR_RANKS.keys(), key=len, reverse=True)
_LEVEL_TOKEN_RX = re.compile(
    r"(?<![a-z0-9])(" + "|".join(re.escape(k) for k in _LEVEL_KEYS_BY_LEN) + r")(?![a-z0-9])",
    re.I,
)

LANGUAGES = (
    "English", "German", "French", "Spanish", "Italian", "Dutch", "Portuguese",
    "Arabic", "Mandarin", "Chinese", "Cantonese", "Japanese", "Korean", "Polish",
    "Swedish", "Norwegian", "Danish", "Finnish", "Turkish", "Russian", "Hindi",
    "Hebrew", "Czech", "Greek", "Hungarian", "Romanian", "Ukrainian",
    "Vietnamese", "Thai", "Indonesian", "Malay",
)
_LANG_ALT = "|".join(LANGUAGES)
_LANG_LIST = (
    rf"(?:(?:either\s+)?(?:{_LANG_ALT})"
    rf"(?:\s*(?:,\s*(?:and|&|\bor\b)|,|and|&|/|\bor\b)\s*(?:either\s+)?(?:{_LANG_ALT}))*)"
)
_LEVEL_ADJ = (
    r"(?:a1|a2|b1|b2|c1|c2|native|mother[- ]tongue|bilingual|"
    r"business[- ](?:level|fluent)|fluent|fluency|proficient|proficiency|"
    r"full\s+professional|professional|working|conversational|intermediate|"
    r"basic|elementary|excellent|strong|very\s+good)"
)

_LANG_LEVEL_BEFORE_RX = re.compile(
    rf"\b(?P<lvl>{_LEVEL_ADJ})\s+"
    rf"(?:level\s+)?(?:(?:command|knowledge|skills?|proficiency)\s+(?:of|in)\s+)?"
    rf"(?:(?:written|spoken|written\s+and\s+spoken)\s+)?(?:(?:of|in)\s+)?(?P<langs>{_LANG_LIST})",
    re.I,
)
_LANG_PAREN_OR_REQ_RX = re.compile(
    rf"\b(?P<langs>{_LANG_LIST})\s+(?:language\s+)?(?:skills?\s+)?"
    rf"(?:\((?P<paren>[^)]+)\)|(?:at\s+(?:least\s+)?)?(?P<lvl_after>a1|a2|b1|b2|c1|c2)\b(?:\s+level)?|"
    rf"(?P<req>(?:is|are)\s+(?:required|mandatory|essential|a\s+must)|(?:required|mandatory|essential)\b))",
    re.I,
)
_LANG_PREFERRED_RX = re.compile(
    rf"\b(?P<lang>{_LANG_ALT})\s+(?:\([^)]*\)\s+)?(?:language\s+)?(?:skills?\s+|knowledge\s+)?"
    r"(?:is|are|would\s+be)\s+(?:a\s+plus|an?\s+(?:advantage|asset|bonus)|"
    r"nice\s+to\s+have|preferred|desirable|beneficial)",
    re.I,
)
_LANG_OPTIONAL_HINT_RX = re.compile(
    r"\b(?:nice\s+to\s+have|is\s+a\s+plus|a\s+plus|preferred|an\s+advantage|"
    r"advantageous|bonus|desirable|beneficial|optional)\b",
    re.I,
)
_LANG_NEGATED_RX = re.compile(
    rf"\b(?:no|not|without)\s+(?:prior\s+)?(?P<l1>{_LANG_LIST})\s+(?:skills?\s+|knowledge\s+)?(?:is\s+|are\s+)?(?:required|needed|necessary)"
    rf"|\b(?P<l2>{_LANG_LIST})\s+(?:skills?\s+|knowledge\s+)?(?:is|are)\s+not\s+(?:required|needed|necessary)",
    re.I,
)

# Sponsorship & work auth patterns
_NEG_SPONSOR = (
    r"(?:not|unable\s+to|cannot|can\s?not|will\s+not|won't|do\s+not|does\s+not|"
    r"don't|doesn't|(?:is|are|will\s+be)?\s*not\s+(?:able|willing)\s+to)"
)
_SPONSOR_PRED = (
    r"(?:offer(?:ing)?|provide|providing|grant(?:ing)?|support(?:ing)?|"
    r"extend(?:ing)?|sponsor(?:ing)?|cover(?:ing)?|arrang(?:e|ing)|do|"
    r"eligible\s+for|open\s+to|come\s+with|including)"
)
_NOT_A_LIMIT = (
    r"(?!\s+(?:caps?|limits?|limitations?|limiting|quotas?|lottery|lotteries|"
    r"restrictions?|ceilings?|thresholds?|needs?|requirements?)\b)"
)
_SPONSOR_NOT_OFFERED_RX = [
    re.compile(
        rf"\bno\s+(?:any\s+)?(?:current\s+or\s+future\s+)?(?:relocation\s+or\s+)?"
        rf"(?:visa\s+|work\s+permit\s+|employer\s+)?sponsorship\b{_NOT_A_LIMIT}",
        re.I,
    ),
    re.compile(
        rf"\b{_NEG_SPONSOR}\s+(?:{_SPONSOR_PRED}\s+)?(?:any\s+)?(?:current\s+or\s+future\s+)?"
        rf"(?:visa\s+|work\s+permit\s+|employer\s+)?sponsor(?:ship|ing)?\b{_NOT_A_LIMIT}",
        re.I,
    ),
    re.compile(
        rf"\bwithout\s+(?:the\s+need\s+for\s+|requiring\s+|needing\s+)?"
        rf"(?:current\s+or\s+future\s+)?(?:visa\s+|employer\s+)?sponsorship\b{_NOT_A_LIMIT}",
        re.I,
    ),
    re.compile(
        r"\bsponsorship\s+(?:is\s+|will\s+)?(?:not\s+(?:be\s+)?(?:available|offered|provided|possible)|unavailable)\b",
        re.I,
    ),
]
_SPONSOR_OFFERED_RX = [
    re.compile(r"\b(?:visa|work\s+permit)\s+sponsorship\s+(?:is\s+)?(?:available|provided|offered|possible)\b", re.I),
    re.compile(r"\bwe\s+(?:can|will|do|are\s+able\s+to)\s+sponsor\b", re.I),
    re.compile(r"\b(?:offer|offers|offering|provide|provides|providing)\s+(?:visa|work\s+permit)\s+sponsorship\b", re.I),
    re.compile(r"\bsponsorship\s+(?:is\s+)?available\b", re.I),
]

_PLACE = r"(?:the\s+)?((?-i:[A-Z][A-Za-z]*(?:\.[A-Z])*\.?(?:\s+[A-Z][A-Za-z]*(?:\.[A-Z])*\.?){0,3}))"
_WORK_AUTH_RX = [
    re.compile(
        rf"\b(?:must|need\s+to|required\s+to|should)\s+(?:be|have)\s+(?:legally\s+)?"
        rf"(?:authori[sz]ed|eligible|permitted)\s+to\s+work\s+in\s+{_PLACE}",
        re.I,
    ),
    re.compile(rf"\b(?:the\s+)?right\s+to\s+work\s+in\s+{_PLACE}", re.I),
    re.compile(rf"\bvalid\s+work\s+(?:permit|authori[sz]ation|visa)\s+(?:for|in)\s+{_PLACE}", re.I),
]
_CITIZENS_ONLY_RX = [
    re.compile(
        r"(?<!non[\-‐-―−\s])\b(U\.?S\.?|US|American|British|UK|EU|Canadian|Australian|"
        r"German|French|Saudi|Emirati|Qatari)\s+(?:citizens?|nationals?)(?:hip)?\s+(?:only|required|is\s+required)\b",
        re.I,
    ),
    re.compile(
        r"\bmust\s+be\s+an?\s+(?!non[\-‐-―−\s])(U\.?S\.?|US|American|British|UK|EU|Canadian|Australian|"
        r"German|French|Saudi|Emirati|Qatari)\s+(?:citizen|national)\b",
        re.I,
    ),
]
_CLEARANCE_RX = re.compile(
    r"\b(?:active\s+)?(?:security\s+clearance|SC\s+clearance|DV\s+clearance|TS/SCI(?:\s+clearance)?)\s+"
    r"(?:is\s+)?(?:required|needed|mandatory)\b"
    r"|\brequires?\s+(?:an?\s+)?(?:active\s+)?(?:security\s+clearance|SC\s+clearance|DV\s+clearance|TS/SCI)\b",
    re.I,
)

# Permit timing patterns
_HOURS_RANGE_RX = re.compile(
    r"\b(?P<up_to>up\s+to|max(?:imum)?(?:\s+of)?\s*)?"
    r"(?P<h1_lo>\d+(?:[.,]\d+)?)\s*(?:-|–|—|to)\s*(?P<h1_hi>\d+(?:[.,]\d+)?)\s*"
    r"(?:hours?|hrs?|h|stunden?)\s*(?:/|per|a|pro)?\s*(?:week|wk|woche)\b"
    r"|\b(?P<up_to2>up\s+to|max(?:imum)?(?:\s+of)?\s*)?"
    r"(?P<h2_single>\d+(?:[.,]\d+)?)\s*"
    r"(?:hours?|hrs?|h|stunden?)\s*(?:/|per|a|pro)\s*(?:week|wk|woche)\b",
    re.I,
)
_FULL_TIME_RX = re.compile(r"\b(?:full[\s-]+time|vollzeit)\b", re.I)
_PART_TIME_HINT_RX = re.compile(
    r"\b(?:part[\s-]+time|working\s+student|werkstudent(?:en)?|teilzeit)\b",
    re.I,
)
_NEG_FULL_TIME_RX = re.compile(r"\b(?:not|non)[\s-]+full[\s-]+time\b", re.I)
_DURATION_MIN_RX = re.compile(
    r"\b(?:minimum(?:\s+of)?|at\s+least|min\.?)\s+(?P<n1>\d+)\s*(?P<u1>months?|mos?|years?|yrs?)\b"
    r"|\b(?P<n2>\d+)\s*\+\s*(?P<u2>months?|mos?|years?|yrs?)\b"
    r"|\b(?P<n3>\d+)[\s-]+(?P<u3>month|year)\s+(?:minimum|contract|commitment)\b",
    re.I,
)
_START_DATE_RX = re.compile(
    r"\b(?:must\s+start\s+(?:by|before|on)|start\s+date\s*[:\-]?)\s*(?P<d>\d{4}-\d{2}(?:-\d{2})?)\b",
    re.I,
)

# Country/region canonicalization
_EU_STATES = frozenset({
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU",
    "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
})
_COUNTRY_ALIASES: dict[str, tuple[str, ...]] = {
    "EU": ("eu", "european union", "european", "eea"),
    "DE": ("germany", "german", "deutschland", "berlin", "munich", "münchen", "hamburg", "frankfurt", "de"),
    "US": ("united states of america", "united states", "u.s.a.", "u.s.", "usa", "american", "us"),
    "UK": ("united kingdom", "great britain", "british", "britain", "england", "london", "uk", "u.k."),
    "FR": ("france", "french", "paris", "fr"),
    "NL": ("the netherlands", "netherlands", "holland", "dutch", "amsterdam", "nl"),
    "CH": ("switzerland", "swiss", "zurich", "zürich", "geneva", "ch"),
    "CA": ("canada", "canadian", "toronto", "vancouver", "ca"),
    "AU": ("australia", "australian", "sydney", "melbourne", "au"),
    "AT": ("austria", "austrian", "vienna", "at"),
    "BE": ("belgium", "belgian", "brussels", "be"),
    "ES": ("spain", "spanish", "madrid", "barcelona", "es"),
    "IT": ("italy", "italian", "milan", "rome", "it"),
    "IE": ("ireland", "irish", "dublin", "ie"),
    "SE": ("sweden", "swedish", "stockholm", "se"),
    "NO": ("norway", "norwegian", "oslo", "no"),
    "DK": ("denmark", "danish", "copenhagen", "dk"),
    "PL": ("poland", "polish", "warsaw", "pl"),
    "PT": ("portugal", "portuguese", "lisbon", "pt"),
    "SG": ("singapore", "singaporean", "sg"),
    "AE": ("united arab emirates", "emirati", "uae", "dubai", "abu dhabi", "ae"),
    "SA": ("saudi arabia", "saudi", "riyadh", "sa"),
    "QA": ("qatar", "qatari", "doha", "qa"),
    "EG": ("egypt", "egyptian", "cairo", "alexandria", "eg"),
    "IN": ("india", "indian", "bangalore", "bengaluru", "in"),
}
_ALIAS_TO_COUNTRY = {alias: code for code, aliases in _COUNTRY_ALIASES.items() for alias in aliases}
_ISO2_CODES = frozenset(_COUNTRY_ALIASES.keys())
_LONG_COUNTRY_ALIASES = sorted((a for a in _ALIAS_TO_COUNTRY if len(a) > 2), key=len, reverse=True)
_COUNTRY_LONG_RX = re.compile(
    rf"(?<!\w)({'|'.join(re.escape(a) for a in _LONG_COUNTRY_ALIASES)})(?!\w)",
    re.I,
)
# Two-letter ISO codes (IN, BE, AT, IT, NO, US, DE, ...) must ONLY match uppercase inside
# prose so lowercase English words like "in", "be", "at", "it", "no", "us" never false-match!
_COUNTRY_ISO2_RX = re.compile(
    rf"(?<!\w)({'|'.join(sorted(_ISO2_CODES))})(?!\w)"
)
_NEG_COUNTRY_PREFIX = re.compile(r"(?:\bnon[\-‐-―−\s]+|\bnot\s+(?:an?\s+)?)$", re.I)


class GateVerdict(BaseModel):
    gate: Literal["work_auth", "permit_timing", "language"]
    status: Literal["PASS", "FLAG", "FAIL"]
    reason: str
    quote: str = ""


class EligibilityGateReport(BaseModel):
    overall: Literal["PASS", "FLAG", "FAIL"] = "PASS"
    verdicts: list[GateVerdict] = Field(default_factory=list)


def _quote_span(text: str, start: int, end: int, pad: int = 40) -> str:
    lo, hi = max(0, start - pad), min(len(text), end + pad)
    snippet = re.sub(r"\s+", " ", text[lo:hi]).strip()
    return ("..." if lo > 0 else "") + snippet + ("..." if hi < len(text) else "")


def _sentence_at(text: str, start: int, end: int) -> str:
    lo = max(text.rfind(".", 0, start), text.rfind("\n", 0, start), text.rfind(";", 0, start)) + 1
    ends = [i for i in (text.find(".", end), text.find("\n", end), text.find(";", end)) if i != -1]
    return text[lo:min(ends) if ends else len(text)]


def _is_question(text: str, end: int) -> bool:
    ends = [i for i in (text.find(".", end), text.find("\n", end), text.find("?", end), text.find("!", end)) if i != -1]
    return bool(ends) and text[min(ends)] == "?"


def _canon_lang(name: str) -> str:
    low = name.strip().lower()
    for lang in LANGUAGES:
        if lang.lower() == low:
            return "Mandarin" if lang == "Chinese" else lang
    return name.strip().title()


def parse_cefr_rank(text: str | int | float | None) -> int | None:
    """Resolve a CEFR or proficiency label (e.g. 'B1', 'Business fluent', 'Native') to rank 1..6."""
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        val = int(round(text))
        return max(1, min(6, val)) if 1 <= val <= 6 else None
    cleaned = re.sub(r"[-_/]+", " ", str(text).strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return None
    if cleaned in CEFR_RANKS:
        return CEFR_RANKS[cleaned]
    # Exact CEFR code inside a longer phrase, e.g. "C1/C2" or "at B2 level"
    cefr_matches = re.findall(r"(?<![a-z0-9])(a1|a2|b1|b2|c1|c2)(?![a-z0-9])", cleaned)
    if cefr_matches:
        # For a range like "B2/C1", requiring at least the lower bound is conservative; take min for JD/CV?
        # Wait: if single match (common case), min == max.
        return min(CEFR_RANKS[m] for m in cefr_matches)
    if "fluency" in cleaned:
        return CEFR_RANKS["fluent"]
    if "proficiency" in cleaned:
        return CEFR_RANKS["proficient"]
    m = _LEVEL_TOKEN_RX.search(cleaned)
    if m:
        return CEFR_RANKS.get(m.group(1).lower())
    return None


def _extract_level_str(raw: str) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"[-_]+", " ", raw.strip())
    cefr = re.search(r"(?<![a-z0-9])(A1|A2|B1|B2|C1|C2)(?![a-z0-9])", cleaned, re.I)
    if cefr:
        return cefr.group(1).upper()
    low = cleaned.lower()
    if "fluency" in low:
        return "fluent"
    if "proficiency" in low:
        return "proficient"
    m = _LEVEL_TOKEN_RX.search(low)
    if m:
        return m.group(1).lower()
    return ""


def _split_lang_and_level(entry: str) -> tuple[str, str]:
    """Parse an entry like 'German (C1)', 'Fluent English', or 'Arabic' -> (canon_lang, level_str)."""
    s = entry.strip()
    if not s:
        return "", ""
    # Extract parenthetical level if present
    paren = re.search(r"\(([^)]+)\)", s)
    lvl_str = _extract_level_str(paren.group(1)) if paren else ""
    lang_m = re.search(rf"\b({_LANG_ALT})\b", s, re.I)
    if lang_m:
        canon = _canon_lang(lang_m.group(1))
        if not lvl_str:
            remainder = (s[:lang_m.start()] + " " + s[lang_m.end():]).strip()
            lvl_str = _extract_level_str(remainder)
        return canon, lvl_str
    return "", ""


def _extract_language_requirements_full(
    jd: JDData,
    jd_text: str = "",
) -> tuple[list[tuple[str, str, str]], list[tuple[list[str], str, str]]]:
    """Return (required_conjunctive, required_any_of) from JDData and jd_text."""
    text = jd_text or ""
    negated: set[str] = set()
    for m in _LANG_NEGATED_RX.finditer(text):
        grp = m.group("l1") or m.group("l2") or ""
        for n in re.findall(rf"\b({_LANG_ALT})\b", grp, re.I):
            negated.add(_canon_lang(n))

    by_lang: dict[str, tuple[str, str]] = {}  # canon -> (level_str, quote)
    any_of_groups: list[tuple[list[str], str, str]] = []

    def _record(lang: str, lvl: str, quote: str) -> None:
        if lang in negated:
            return
        prev = by_lang.get(lang)
        if prev is None:
            by_lang[lang] = (lvl, quote)
            return
        prev_lvl, prev_q = prev
        prev_r = parse_cefr_rank(prev_lvl) or 0
        new_r = parse_cefr_rank(lvl) or 0
        if new_r > prev_r or (not prev_lvl and lvl):
            by_lang[lang] = (lvl, quote or prev_q)

    # 1. Scan jd_text for level-before-language patterns ("Fluent German", "C1 German", "Business fluent English")
    for m in _LANG_LEVEL_BEFORE_RX.finditer(text):
        sentence = _sentence_at(text, m.start(), m.end())
        if _LANG_OPTIONAL_HINT_RX.search(sentence):
            continue
        lvl = _extract_level_str(m.group("lvl"))
        quote = _quote_span(text, m.start(), m.end())
        for chunk in re.split(r"\s*(?:\band\b|&)\s*", m.group("langs"), flags=re.I):
            names = []
            for n in re.findall(rf"\b({_LANG_ALT})\b", chunk, re.I):
                canon = _canon_lang(n)
                if canon not in negated and canon not in names:
                    names.append(canon)
            if not names:
                continue
            if re.search(r"\bor\b", chunk, re.I) and len(names) >= 2:
                any_of_groups.append((names, lvl, quote))
            else:
                for name in names:
                    _record(name, lvl, quote)

    # 2. Scan jd_text for language-(level)-or-required patterns ("German (C1)", "German required")
    for m in _LANG_PAREN_OR_REQ_RX.finditer(text):
        sentence = _sentence_at(text, m.start(), m.end())
        if _LANG_OPTIONAL_HINT_RX.search(sentence):
            continue
        paren = m.group("paren") or ""
        lvl_after = m.group("lvl_after") or ""
        req_kw = m.group("req") or ""
        lvl = _extract_level_str(paren or lvl_after)
        # If parenthetical didn't carry a level and isn't explicitly required, e.g. "English (US)", skip unless req_kw
        if paren and not lvl and not req_kw and not re.search(r"\b(?:required|mandatory|essential|fluent|native)\b", paren, re.I):
            continue
        quote = _quote_span(text, m.start(), m.end())
        for chunk in re.split(r"\s*(?:\band\b|&)\s*", m.group("langs"), flags=re.I):
            names = []
            for n in re.findall(rf"\b({_LANG_ALT})\b", chunk, re.I):
                canon = _canon_lang(n)
                if canon not in negated and canon not in names:
                    names.append(canon)
            if not names:
                continue
            if re.search(r"\bor\b", chunk, re.I) and len(names) >= 2:
                any_of_groups.append((names, lvl, quote))
            else:
                for name in names:
                    _record(name, lvl, quote)

    # Drop preferred-only languages that weren't matched as required
    preferred_only: set[str] = set()
    for m in _LANG_PREFERRED_RX.finditer(text):
        preferred_only.add(_canon_lang(m.group("lang")))

    # 3. Merge structured jd.languages
    for raw_lang in getattr(jd, "languages", None) or []:
        raw_s = str(raw_lang).strip()
        if not raw_s:
            continue
        canon, lvl = _split_lang_and_level(raw_s)
        if not canon:
            canon = _canon_lang(raw_s)
        if canon in negated:
            continue
        # Only skip if it appeared exclusively as preferred in jd_text and wasn't explicitly required
        if canon in preferred_only and canon not in by_lang:
            continue
        # Find quote in jd_text if available, else fall back to raw_s
        quote = raw_s
        if text:
            m_txt = re.search(rf"\b{re.escape(canon)}\b", text, re.I)
            if m_txt:
                quote = _quote_span(text, m_txt.start(), m_txt.end())
        _record(canon, lvl, quote)

    conjunctive = [(lang, lvl, quote) for lang, (lvl, quote) in by_lang.items()]
    return conjunctive, any_of_groups


def extract_language_requirements(jd: JDData, jd_text: str = "") -> list[tuple[str, str, str]]:
    """Extract required ``(language_name, required_level_str_or_empty, quote)`` tuples."""
    conjunctive, _ = _extract_language_requirements_full(jd, jd_text)
    return conjunctive


def parse_cv_language_levels(cv: CVData, candidate_profile: dict[str, Any] | None = None) -> dict[str, int]:
    """Return ``{lowercase_language: cefr_rank_1_to_6}`` from CV languages and profile."""
    levels: dict[str, int] = {}

    for entry in getattr(cv, "languages", None) or []:
        raw = str(entry).strip()
        if not raw:
            continue
        canon, lvl_str = _split_lang_and_level(raw)
        if not canon:
            continue
        rank = parse_cefr_rank(lvl_str) if lvl_str else 4
        levels[canon.lower()] = rank if rank is not None else 4

    prof = candidate_profile or {}
    raw_map = prof.get("language_levels")
    if isinstance(raw_map, dict):
        for k, v in raw_map.items():
            lang_s = str(k).strip()
            if not lang_s:
                continue
            canon, _ = _split_lang_and_level(lang_s)
            key = (canon or _canon_lang(lang_s)).lower()
            rank = parse_cefr_rank(v)
            if rank is not None:
                levels[key] = rank
            elif key not in levels:
                levels[key] = 4

    return levels


def _extract_countries(text: str) -> list[str]:
    if not text:
        return []
    stripped = text.strip()
    if len(stripped) == 2 and stripped.upper() in _ISO2_CODES:
        return [stripped.upper()]
    matches: list[tuple[int, str]] = []
    for m in _COUNTRY_LONG_RX.finditer(text):
        if _NEG_COUNTRY_PREFIX.search(text[:m.start()]):
            continue
        matches.append((m.start(), _ALIAS_TO_COUNTRY[m.group(1).lower()]))
    for m in _COUNTRY_ISO2_RX.finditer(text):
        if _NEG_COUNTRY_PREFIX.search(text[:m.start()]):
            continue
        matches.append((m.start(), m.group(1)))
    matches.sort(key=lambda item: item[0])
    found: list[str] = []
    for _, code in matches:
        if code not in found:
            found.append(code)
    return found


def _known_citizenships(prof: dict[str, Any]) -> set[str]:
    raw_items: list[str] = []
    for key in ("citizenship", "citizenship_demonym"):
        if prof.get(key):
            raw_items.append(str(prof[key]))
    cits = prof.get("citizenships")
    if isinstance(cits, list):
        raw_items.extend(str(x) for x in cits if x)
    elif isinstance(cits, str) and cits.strip():
        raw_items.append(cits)
    codes = set(_extract_countries(" ".join(raw_items)))
    work_auths = prof.get("work_authorizations")
    if isinstance(work_auths, dict):
        for country_key, entry in work_auths.items():
            status = str(entry.get("status") if isinstance(entry, dict) else entry or "").strip().lower()
            if status == "citizen":
                codes.update(_extract_countries(str(country_key)))
    if codes & _EU_STATES:
        codes.add("EU")
    return codes


def _lookup_work_auth(work_auths: dict[str, Any], target_countries: list[str]) -> tuple[str, bool] | None:
    """Resolve matching work_authorizations entry -> (status, needs_sponsorship) or None."""
    if not isinstance(work_auths, dict) or not work_auths:
        return None
    normalized_map: dict[str, Any] = {}
    for raw_k, val in work_auths.items():
        k_str = str(raw_k).strip()
        if not k_str:
            continue
        codes = _extract_countries(k_str)
        if codes:
            for c in codes:
                normalized_map[c] = val
                if c in _EU_STATES and "EU" not in normalized_map:
                    # Wait: holding a work permit in DE doesn't grant EU-wide permit unless EU/citizen,
                    # so only promote citizen to EU above. Keep exact code here.
                    pass
        else:
            normalized_map[k_str.upper()] = val

    def _parse_entry(entry: Any) -> tuple[str, bool]:
        if isinstance(entry, dict):
            st = str(entry.get("status") or "").strip().lower()
            ns = entry.get("needs_sponsorship")
            if ns is None:
                ns = st == "needs_sponsorship"
            return st, bool(ns)
        st = str(entry or "").strip().lower()
        return st, st == "needs_sponsorship"

    for c in target_countries:
        if c in normalized_map:
            return _parse_entry(normalized_map[c])
        if c == "EU":
            # EU work auth satisfied if any EU member citizen in work_authorizations
            for eu_c in _EU_STATES:
                if eu_c in normalized_map:
                    st, ns = _parse_entry(normalized_map[eu_c])
                    if st == "citizen":
                        return st, ns
        if c in _EU_STATES and "EU" in normalized_map:
            return _parse_entry(normalized_map["EU"])

    for fallback_k in ("GLOBAL", "DEFAULT", "*"):
        if fallback_k in normalized_map:
            return _parse_entry(normalized_map[fallback_k])

    return None


def _evaluate_work_auth_gate(
    jd: JDData,
    jd_text: str,
    candidate_profile: dict[str, Any] | None,
) -> GateVerdict:
    prof = candidate_profile or {}
    combined = "\n".join(p for p in (getattr(jd, "work_authorization", "") or "", jd_text or "") if p)
    if not combined.strip():
        return GateVerdict(gate="work_auth", status="PASS", reason="No work authorization restrictions stated")

    # 1. Sponsorship signals
    refusals = [m for rx in _SPONSOR_NOT_OFFERED_RX for m in rx.finditer(combined)]
    offer = next(
        (
            m
            for rx in _SPONSOR_OFFERED_RX
            for m in rx.finditer(combined)
            if not any(m.start() < r.end() and r.start() < m.end() for r in refusals)
        ),
        None,
    )
    no_sponsorship = bool(refusals and offer is None)
    no_sponsor_quote = _quote_span(combined, refusals[0].start(), refusals[0].end()) if refusals else ""

    # 2. Citizenship & security clearance signals
    citizenship_reqs: list[str] = []
    citizen_quote = ""
    for rx in _CITIZENS_ONLY_RX:
        m = next((x for x in rx.finditer(combined) if not _is_question(combined, x.end())), None)
        if m:
            codes = _extract_countries(m.group(1))
            for code in codes:
                if code not in citizenship_reqs:
                    citizenship_reqs.append(code)
            if not citizen_quote:
                citizen_quote = _quote_span(combined, m.start(), m.end())

    clearance_m = next((m for m in _CLEARANCE_RX.finditer(combined) if not _is_question(combined, m.end())), None)
    clearance_quote = _quote_span(combined, clearance_m.start(), clearance_m.end()) if clearance_m else ""

    # 3. Work auth location signals
    work_auth_places: list[str] = []
    work_auth_quote = ""
    for rx in _WORK_AUTH_RX:
        for m in rx.finditer(combined):
            for c in _extract_countries(m.group(1)):
                if c not in work_auth_places:
                    work_auth_places.append(c)
            if not work_auth_quote:
                work_auth_quote = _quote_span(combined, m.start(), m.end())
    if getattr(jd, "work_authorization", ""):
        wa_str = str(jd.work_authorization).strip()
        if not work_auth_quote:
            work_auth_quote = wa_str
        for c in _extract_countries(wa_str):
            if c not in work_auth_places:
                work_auth_places.append(c)

    target_countries: list[str] = []
    for c in work_auth_places + citizenship_reqs + _extract_countries(getattr(jd, "location", "") or ""):
        if c not in target_countries:
            target_countries.append(c)

    work_auths = prof.get("work_authorizations") if isinstance(prof.get("work_authorizations"), dict) else {}
    country_entry = _lookup_work_auth(work_auths, target_countries) if target_countries else None

    # Determine candidate sponsorship need for this role
    global_needs_sponsor = prof.get("needs_sponsorship")
    if country_entry is not None:
        cand_status, cand_needs_sponsor = country_entry
    elif not target_countries and work_auths:
        # No country inferred from JD: if any entry explicitly needs sponsorship and none is authorized without sponsorship
        parsed_entries = []
        for val in work_auths.values():
            if isinstance(val, dict):
                st = str(val.get("status") or "").lower()
                ns = val.get("needs_sponsorship")
                parsed_entries.append((st, st == "needs_sponsorship" if ns is None else bool(ns)))
            else:
                st = str(val or "").lower()
                parsed_entries.append((st, st == "needs_sponsorship"))
        if parsed_entries and all(ns for _, ns in parsed_entries):
            cand_status, cand_needs_sponsor = parsed_entries[0]
        else:
            cand_status, cand_needs_sponsor = "", bool(global_needs_sponsor)
    else:
        cand_status, cand_needs_sponsor = "", bool(global_needs_sponsor)

    # Check explicit FAIL conditions first:
    # A) Citizenship-only requirement not held by candidate
    if citizenship_reqs:
        cand_cits = _known_citizenships(prof)
        if cand_cits:
            missing = [c for c in citizenship_reqs if c not in cand_cits]
            if missing:
                return GateVerdict(
                    gate="work_auth",
                    status="FAIL",
                    reason=f"Role requires {missing[0]} citizenship, not held by candidate",
                    quote=citizen_quote,
                )
        else:
            return GateVerdict(
                gate="work_auth",
                status="FLAG",
                reason=f"Role requires {citizenship_reqs[0]} citizenship; candidate citizenship not declared",
                quote=citizen_quote,
            )

    # B) Security clearance requirement
    if clearance_m:
        has_clearance = prof.get("security_clearance")
        clearances = prof.get("security_clearances") or prof.get("clearances")
        if has_clearance is True or (isinstance(clearances, (list, tuple)) and len(clearances) > 0):
            pass
        elif has_clearance is False or (isinstance(clearances, (list, tuple)) and len(clearances) == 0):
            return GateVerdict(
                gate="work_auth",
                status="FAIL",
                reason="Role requires security clearance not held by candidate",
                quote=clearance_quote,
            )
        else:
            return GateVerdict(
                gate="work_auth",
                status="FLAG",
                reason="Role requires security clearance; not declared in candidate profile",
                quote=clearance_quote,
            )

    # C) No sponsorship offered vs candidate needs sponsorship
    if no_sponsorship and cand_needs_sponsor:
        return GateVerdict(
            gate="work_auth",
            status="FAIL",
            reason="Role does not offer visa sponsorship while candidate requires sponsorship",
            quote=no_sponsor_quote,
        )

    # D) Work authorization required in a specific country/region
    if work_auth_places or getattr(jd, "work_authorization", ""):
        if country_entry is not None:
            if cand_needs_sponsor or cand_status == "needs_sponsorship":
                return GateVerdict(
                    gate="work_auth",
                    status="FAIL" if no_sponsorship else "FLAG",
                    reason="Candidate requires sponsorship for required work authorization",
                    quote=work_auth_quote or no_sponsor_quote,
                )
            if cand_status in ("citizen", "permanent_resident", "work_permit", "student_visa"):
                return GateVerdict(
                    gate="work_auth",
                    status="PASS",
                    reason=f"Candidate holds '{cand_status}' work authorization",
                    quote=work_auth_quote,
                )
        # Check if legacy citizenship satisfies EU/country requirement
        cand_cits = _known_citizenships(prof)
        if work_auth_places and cand_cits and any(p in cand_cits for p in work_auth_places):
            return GateVerdict(
                gate="work_auth",
                status="PASS",
                reason="Candidate citizenship satisfies work authorization requirement",
                quote=work_auth_quote,
            )
        # No matching country declaration
        if not prof.get("work_authorizations") and prof.get("needs_sponsorship") is False:
            return GateVerdict(
                gate="work_auth",
                status="PASS",
                reason="Candidate declared no sponsorship needed",
                quote=work_auth_quote,
            )
        return GateVerdict(
            gate="work_auth",
            status="FLAG",
            reason="Role requires work authorization; no matching country declaration in profile",
            quote=work_auth_quote,
        )

    return GateVerdict(gate="work_auth", status="PASS", reason="Work authorization constraints satisfied")


def _evaluate_permit_timing_gate(
    jd: JDData,
    jd_text: str,
    candidate_profile: dict[str, Any] | None,
) -> GateVerdict:
    prof = candidate_profile or {}
    constraints = prof.get("permit_constraints")
    if not isinstance(constraints, dict) or not constraints:
        return GateVerdict(gate="permit_timing", status="PASS", reason="No permit timing constraints configured")

    full_text = "\n".join(p for p in (getattr(jd, "title", "") or "", jd_text or "") if p)
    if not full_text.strip():
        return GateVerdict(gate="permit_timing", status="PASS", reason="Permit timing constraints satisfied")

    raw_max_hours = constraints.get("max_weekly_hours")
    max_hours: float | None = None
    if raw_max_hours is not None and not isinstance(raw_max_hours, bool):
        try:
            max_hours = float(raw_max_hours)
        except (TypeError, ValueError):
            max_hours = None

    if max_hours is not None and max_hours > 0:
        for m in _HOURS_RANGE_RX.finditer(full_text):
            quote = _quote_span(full_text, m.start(), m.end())
            if m.group("h1_lo") and m.group("h1_hi"):
                lo = float(m.group("h1_lo").replace(",", "."))
                hi = float(m.group("h1_hi").replace(",", "."))
                req_min = min(lo, hi)
                if req_min > max_hours:
                    return GateVerdict(
                        gate="permit_timing",
                        status="FAIL",
                        reason=f"Role requires {req_min:g}-{max(lo, hi):g}h/week, exceeding permit cap of {max_hours:g}h/week",
                        quote=quote,
                    )
            elif m.group("h2_single"):
                val = float(m.group("h2_single").replace(",", "."))
                is_up_to = bool(m.group("up_to2"))
                if not is_up_to and val > max_hours:
                    return GateVerdict(
                        gate="permit_timing",
                        status="FAIL",
                        reason=f"Role requires {val:g}h/week, exceeding permit cap of {max_hours:g}h/week",
                        quote=quote,
                    )

        # Full-time without explicit compatible hours when student/restricted permit (<35h)
        if max_hours < 35:
            ft_m = _FULL_TIME_RX.search(full_text)
            if ft_m and not _NEG_FULL_TIME_RX.search(full_text[max(0, ft_m.start() - 10):ft_m.end()]):
                if not _PART_TIME_HINT_RX.search(full_text):
                    return GateVerdict(
                        gate="permit_timing",
                        status="FLAG",
                        reason=f"Role is full-time while permit limits weekly hours to {max_hours:g}h/week",
                        quote=_quote_span(full_text, ft_m.start(), ft_m.end()),
                    )

    raw_max_months = constraints.get("max_duration_months")
    max_months: float | None = None
    if raw_max_months is not None and not isinstance(raw_max_months, bool):
        try:
            max_months = float(raw_max_months)
        except (TypeError, ValueError):
            max_months = None

    if max_months is not None and max_months > 0:
        for m in _DURATION_MIN_RX.finditer(full_text):
            n_raw = m.group("n1") or m.group("n2") or m.group("n3")
            u_raw = (m.group("u1") or m.group("u2") or m.group("u3") or "").lower()
            months = float(n_raw) * (12.0 if u_raw.startswith("y") else 1.0)
            if months > max_months:
                return GateVerdict(
                    gate="permit_timing",
                    status="FLAG",
                    reason=f"Role requires minimum {months:g} months, exceeding permit cap of {max_months:g} months",
                    quote=_quote_span(full_text, m.start(), m.end()),
                )

    raw_earliest = constraints.get("earliest_start_date")
    if isinstance(raw_earliest, str) and raw_earliest.strip():
        try:
            e_parts = [int(x) for x in raw_earliest.strip().split("-")]
            if len(e_parts) >= 2:
                earliest_dt = date(e_parts[0], e_parts[1], e_parts[2] if len(e_parts) >= 3 else 1)
                for m in _START_DATE_RX.finditer(full_text):
                    d_parts = [int(x) for x in m.group("d").split("-")]
                    req_dt = date(d_parts[0], d_parts[1], d_parts[2] if len(d_parts) >= 3 else 1)
                    if req_dt < earliest_dt:
                        return GateVerdict(
                            gate="permit_timing",
                            status="FLAG",
                            reason=f"Role start date ({m.group('d')}) is earlier than earliest start ({raw_earliest.strip()})",
                            quote=_quote_span(full_text, m.start(), m.end()),
                        )
        except ValueError:
            pass

    return GateVerdict(gate="permit_timing", status="PASS", reason="Permit timing constraints satisfied")


def _evaluate_language_gate(
    cv: CVData,
    jd: JDData,
    jd_text: str,
    candidate_profile: dict[str, Any] | None,
) -> list[GateVerdict]:
    conjunctive, any_of_groups = _extract_language_requirements_full(jd, jd_text)
    cand_levels = parse_cv_language_levels(cv, candidate_profile)
    issues: list[GateVerdict] = []

    for lang, req_lvl_str, quote in conjunctive:
        cand_rank = cand_levels.get(lang.lower())
        if cand_rank is None:
            issues.append(
                GateVerdict(
                    gate="language",
                    status="FAIL",
                    reason=f"Required language '{lang}' is not declared in CV or profile",
                    quote=quote,
                )
            )
            continue
        if req_lvl_str:
            req_rank = parse_cefr_rank(req_lvl_str)
            if req_rank is not None and req_rank > cand_rank:
                issues.append(
                    GateVerdict(
                        gate="language",
                        status="FLAG",
                        reason=f"Role requires {lang} ({req_lvl_str}), exceeding candidate level",
                        quote=quote,
                    )
                )

    for group, req_lvl_str, quote in any_of_groups:
        req_rank = parse_cefr_rank(req_lvl_str) if req_lvl_str else None
        declared = [(lang, cand_levels[lang.lower()]) for lang in group if lang.lower() in cand_levels]
        if not declared:
            issues.append(
                GateVerdict(
                    gate="language",
                    status="FAIL",
                    reason=f"Requires one of {' or '.join(group)}, none declared in CV or profile",
                    quote=quote,
                )
            )
        elif req_rank is not None and not any(rank >= req_rank for _, rank in declared):
            issues.append(
                GateVerdict(
                    gate="language",
                    status="FLAG",
                    reason=f"Requires {' or '.join(group)} ({req_lvl_str}), exceeding candidate level",
                    quote=quote,
                )
            )

    if issues:
        return issues
    return [GateVerdict(gate="language", status="PASS", reason="Language requirements satisfied")]


def evaluate_pre_tailoring_gates(
    cv: CVData,
    jd: JDData,
    jd_text: str = "",
    candidate_profile: dict[str, Any] | None = None,
) -> EligibilityGateReport:
    """Evaluate work auth, permit timing, and CEFR language gates before tailoring."""
    verdicts: list[GateVerdict] = [
        _evaluate_work_auth_gate(jd, jd_text, candidate_profile),
        _evaluate_permit_timing_gate(jd, jd_text, candidate_profile),
        *_evaluate_language_gate(cv, jd, jd_text, candidate_profile),
    ]
    statuses = {v.status for v in verdicts}
    overall: Literal["PASS", "FLAG", "FAIL"] = (
        "FAIL" if "FAIL" in statuses else ("FLAG" if "FLAG" in statuses else "PASS")
    )
    return EligibilityGateReport(overall=overall, verdicts=verdicts)
