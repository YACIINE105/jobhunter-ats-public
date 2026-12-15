"""Deterministic ATS formatting and acronym rewrites applied after fact verification.

Spelling alignment (`align_skill_spellings`) is adapted from freehire (MIT, https://github.com/strelov1/freehire).
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..models import CVData, JDData
from ..textnorm import (
    _BARE_DOMAIN_PATTERN,
    _DOTTED_SKILL_NEG,
    _EMAIL_PATTERN,
    _MAILTO_PATTERN,
    _URL_SCHEME_PATTERN,
    _WWW_PATTERN,
    contains_form,
    is_known_skill_token,
    load_synonyms,
    normalize,
    skills_vocabulary,
)

if TYPE_CHECKING:
    from .profiles import AtsRules

MONTH_MAP = {
    "january": ("Jan", "01"), "jan": ("Jan", "01"),
    "february": ("Feb", "02"), "feb": ("Feb", "02"),
    "march": ("Mar", "03"), "mar": ("Mar", "03"),
    "april": ("Apr", "04"), "apr": ("Apr", "04"),
    "may": ("May", "05"),
    "june": ("Jun", "06"), "jun": ("Jun", "06"),
    "july": ("Jul", "07"), "jul": ("Jul", "07"),
    "august": ("Aug", "08"), "aug": ("Aug", "08"),
    "september": ("Sep", "09"), "sep": ("Sep", "09"), "sept": ("Sep", "09"),
    "october": ("Oct", "10"), "oct": ("Oct", "10"),
    "november": ("Nov", "11"), "nov": ("Nov", "11"),
    "december": ("Dec", "12"), "dec": ("Dec", "12"),
}


def _norm_date_token(tok: str, fmt: str) -> str:
    t = tok.strip()
    if re.match(r"^(present|current|now)$", t, re.I):
        return "Present"
    # Format MM/YYYY or M/YYYY
    m_num = re.match(r"^(\d{1,2})[/\-.](\d{4})$", t)
    if m_num:
        m, y = int(m_num.group(1)), m_num.group(2)
        if 1 <= m <= 12:
            if fmt == "mm_yyyy":
                return f"{m:02d}/{y}"
            month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
            return f"{month_names[m - 1]} {y}"
    # Format Month YYYY
    m_word = re.match(r"^([A-Za-z]+)\.?\s+(\d{4})$", t)
    if m_word:
        w, y = m_word.group(1).lower(), m_word.group(2)
        if w in MONTH_MAP:
            mon_str, mm_str = MONTH_MAP[w]
            return f"{mm_str}/{y}" if fmt == "mm_yyyy" else f"{mon_str} {y}"
    return t


def normalize_dates(text: str, fmt: str = "mon_yyyy", sep: str = " - ") -> str:
    """Normalize date ranges into standard ATS format (mon_yyyy or mm_yyyy).

    ``sep`` is the range separator; it defaults to the ASCII hyphen used by every
    ATS profile. Bare years stay bare (no months are invented).
    """
    s = text.strip()
    if not s:
        return s
    # Check if it is a range with separator
    parts = re.split(r"\s*(?:[-–—]+|\bto\b)\s*", s, maxsplit=1)
    if len(parts) == 2:
        start = _norm_date_token(parts[0], fmt)
        end = _norm_date_token(parts[1], fmt)
        # Bare years (e.g. "2023 - 2024") keep their shape; no months are invented.
        return f"{start}{sep}{end}"
    return _norm_date_token(s, fmt)


def pair_acronyms(cv: CVData, jd: JDData) -> CVData:
    """If JD keyword has acronym + long form, and CV has only one form, expand the first occurrence to 'Long Form (ACR)'."""
    syn = load_synonyms()
    c = cv.model_copy(deep=True)
    all_txt = normalize(c.all_text())

    kws = jd.must_have + jd.nice_to_have
    for kw in kws:
        canon = syn.canonical(kw)
        if canon not in syn.interchangeable:
            continue
        forms = syn.groups.get(canon, set())
        if _is_degree_group(forms):
            continue
        shorts = sorted((f for f in forms if len(f) <= 5 and f.isalpha()), key=lambda s: (len(s), s))
        if not shorts:
            continue
        short_set = set(shorts)
        longs = sorted(
            (f for f in forms if len(f) > 5 and f.replace(" ", "") not in short_set),
            key=lambda s: (0 if s == canon else 1, -len(s), s),
        )
        if not longs:
            continue

        short_canon = shorts[0].upper()
        long_canon = longs[0].title()

        has_s = any(contains_form(all_txt, s) for s in shorts)
        has_l = any(contains_form(all_txt, l) for l in longs)

        # Only pair if exactly one is present in CV
        if has_s != has_l:
            expanded = f"{long_canon} ({short_canon})"
            candidates = sorted(shorts if has_s else longs, key=lambda s: (-len(s), s))
            replaced = False

            # Replace first occurrence in summary
            if c.summary and not replaced:
                for cand in candidates:
                    pattern = re.compile(rf"\b{re.escape(cand)}\b", re.I)
                    if pattern.search(c.summary):
                        c.summary = pattern.sub(expanded, c.summary, count=1)
                        replaced = True
                        break

            # Replace in experience bullets
            if not replaced:
                for exp in c.experience:
                    for idx, bullet in enumerate(exp.bullets):
                        for cand in candidates:
                            pattern = re.compile(rf"\b{re.escape(cand)}\b", re.I)
                            if pattern.search(bullet):
                                exp.bullets[idx] = pattern.sub(expanded, bullet, count=1)
                                replaced = True
                                break
                        if replaced:
                            break
                    if replaced:
                        break

    return c


# Degree words are ordinary English too ("master data", "bachelor party"): never rewrite them.
_DEGREE_WORDS = ("master", "bachelor", "phd", "doctor", "degree", "diploma", "msc", "bsc")

# Ordinary English words / short tokens that collide with tech names: never rewrite inside prose
# (adapted from freehire's `ambiguousWords`, MIT).
_PROSE_AMBIGUOUS = {
    "rest", "go", "r", "excel", "lambda", "production", "transformer", "gemini", "claude",
    "unity", "spark", "git", "tf", "ts", "cv", "pd", "np", "hf", "dl", "js", "ai", "ml", "s3", "t5",
    "torch", "react", "swift", "rust", "spring", "express", "ruby", "gin", "fiber", "ember",
    "elixir", "rails", "groovy", "gorilla", "koa", "remix", "astro", "shell", "apex", "julia",
    "maven", "soap", "agile", "backbone", "restful", "assembly", "scrum", "sap", "sentry",
    "vault", "firewall", "firewalls", "rancher", "postman", "braze", "sketch", "maya", "blender",
    "invision", "prototyping", "accessibility", "typography", "illustrator", "canva", "lottie",
    "wireframes", "houdini", "bootstrap", "hibernate", "eclipse", "slack", "zoom", "notion",
    "asana", "puppet", "bicep", "athena", "aurora", "parquet", "loki", "prefect", "flux",
    "prompting", "master", "bachelor",
}


def _is_degree_group(forms: set[str]) -> bool:
    return any(w in f for f in forms for w in _DEGREE_WORDS)


def _is_acronym_pair(a: str, b: str) -> bool:
    """True when one form is a short alphabetic acronym (<=5 letters) that ``pair_acronyms`` handles."""
    if (len(a) <= 5) == (len(b) <= 5):
        return False
    short, long_ = (a, b) if len(a) <= 5 else (b, a)
    return short.isalpha() and short != long_.replace(" ", "")


def _is_shouty(text: str) -> bool:
    return len(text) > 5 and any(ch.isalpha() for ch in text) and text == text.upper()


def _spelling_rank(text: str) -> tuple[int, int]:
    """Prefer non-SHOUTY and longest normalized spelling when JD names multiple variants."""
    return (1 if _is_shouty(text) else 0, -len(normalize(text)))


# URLs, e-mail addresses, file paths, and real-TLD domains must never be rewritten inside CV prose.
_FILE_PATH_PATTERN = rf"(?:[A-Za-z0-9_-]+/)+{_DOTTED_SKILL_NEG}[A-Za-z0-9_.-]+\.[A-Za-z0-9]{{1,10}}"
_PROSE_PROTECTED_RE = re.compile(
    rf"{_URL_SCHEME_PATTERN}|{_MAILTO_PATTERN}|{_WWW_PATTERN}|{_EMAIL_PATTERN}"
    rf"|{_FILE_PATH_PATTERN}|{_BARE_DOMAIN_PATTERN}",
    re.I,
)


def _is_prose_safe(form: str, kw_norm: str) -> bool:
    if len(form) < 3 or form in _PROSE_AMBIGUOUS:
        return False
    return not _is_acronym_pair(form, kw_norm)


def align_skill_spellings(cv: CVData, jd: JDData) -> tuple[CVData, list[tuple[str, str]]]:
    """Rewrite equivalent spellings to the JD's own (``k8s`` -> ``Kubernetes``), deterministically, no LLM.

    Adapted from freehire's ``cv.Align`` (MIT, https://github.com/strelov1/freehire). Only spellings from one
    interchangeable synonyms.yaml group are swapped, so the claim never changes; non-interchangeable search
    alias groups (e.g. ``ci/cd`` vs ``continuous integration``) are never aligned. Skill chips always align to
    the JD's preferred spelling (longest non-SHOUTY when multiple appear) even if another CV section already
    uses it; ``familiar_with`` is untouched. Prose (summary, bullets) skips ambiguous English words and
    alphabetic acronym <-> long-form pairs (handled by ``pair_acronyms``), while allowing unambiguous
    numeronyms like ``k8s`` <-> ``Kubernetes``. One left-to-right pass, longest spelling first, so it is
    idempotent. Returns the CV and the (from, to) swaps.
    """
    syn = load_synonyms()
    c = cv.model_copy(deep=True)
    preferred: dict[str, str] = {}
    for kw in jd.must_have + jd.nice_to_have:
        target = " ".join((kw or "").split()).strip()
        if not target:
            continue
        canon = syn.canonical(target)
        group = syn.groups.get(canon)
        if not group or len(group) < 2 or canon not in syn.interchangeable or _is_degree_group(group):
            continue
        prev = preferred.get(canon)
        if prev is None or _spelling_rank(target) < _spelling_rank(prev):
            preferred[canon] = target

    chip_map: dict[str, str] = {}
    prose_map: dict[str, str] = {}
    for canon, target in preferred.items():
        kw_norm = normalize(target)
        for form in syn.groups[canon]:
            if form != kw_norm:
                chip_map[form] = target
                if _is_prose_safe(form, kw_norm):
                    prose_map[form] = target
    swaps: list[tuple[str, str]] = []
    if not chip_map:
        return c, swaps
    for group_name, items in c.skills.items():
        seen: set[str] = set()
        out: list[str] = []
        for item in items:
            new = chip_map.get(normalize(item), item)
            if new != item:
                swaps.append((item, new))
            if normalize(new) not in seen:
                seen.add(normalize(new))
                out.append(new)
        c.skills[group_name] = out
    if prose_map:
        forms = sorted(prose_map, key=len, reverse=True)
        rx = re.compile(
            r"(?<![^\W_]|[.+#_-])("
            + "|".join(re.escape(f).replace(r"\ ", r"[\s\-_/]+") for f in forms)
            + r")(?![\w+#]|\.(?=\w)|-(?=\w))",
            re.I,
        )

        def sub(text: str) -> str:
            if not text:
                return text
            masked: list[str] = []
            sentinel = "XJHPROSEMASK"
            while sentinel in text:
                sentinel += "X"

            def mask(m: re.Match) -> str:
                tok = m.group(0)
                if (
                    "@" not in tok
                    and not re.match(r"^(?:https?|ftp|mailto):", tok, re.I)
                    and not tok.lower().startswith("www.")
                ):
                    head, _, tail = tok.partition("/")
                    if is_known_skill_token(tok, syn) or (
                        tail and "." not in head and "." in tail and normalize(tail) in skills_vocabulary(syn)
                    ):
                        return tok
                idx = len(masked)
                masked.append(tok)
                return f"{sentinel}{idx}X"

            def one(m: re.Match) -> str:
                new = prose_map.get(normalize(m.group(0)), m.group(0))
                if new != m.group(0):
                    swaps.append((m.group(0), new))
                return new

            protected = _PROSE_PROTECTED_RE.sub(mask, text)
            aligned = rx.sub(one, protected)
            for idx, original in enumerate(masked):
                aligned = aligned.replace(f"{sentinel}{idx}X", original)
            return aligned

        c.summary = sub(c.summary)
        for e in c.experience:
            e.bullets = [sub(b) for b in e.bullets]
        for p in c.projects:
            p.bullets = [sub(b) for b in p.bullets]
    return c, swaps


def apply_ats_rules(cv: CVData, jd: JDData, rules: AtsRules | None) -> CVData:
    c = cv.model_copy(deep=True)
    # 1. Normalize dates
    fmt = getattr(rules, "date_format", "mon_yyyy")
    sep = getattr(rules, "date_separator", " - ")
    for e in c.experience:
        if e.dates:
            e.dates = normalize_dates(e.dates, fmt, sep)
    for p in c.projects:
        if p.dates:
            p.dates = normalize_dates(p.dates, fmt, sep)
    for ed in c.education:
        if ed.dates:
            ed.dates = normalize_dates(ed.dates, fmt, sep)

    # 2. Use the JD's own spelling for equivalent skills (deterministic, claim unchanged)
    c, _swaps = align_skill_spellings(c, jd)
    # 3. Pair acronyms
    c = pair_acronyms(c, jd)
    return c
