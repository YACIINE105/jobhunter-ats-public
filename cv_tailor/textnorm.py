"""Text normalisation, synonyms, keyword and number matching.

Everything here is deterministic: scoring and the honesty checker depend on it.
Strict skill implication (`implies` / `find_implier`) and leading-dot boundary guards are adapted
from freehire (MIT, https://github.com/strelov1/freehire).
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

import yaml

from .config import DATA_DIR

_DASHES = "‐‑‒–—―−"
_NUM_WORDS = {
    "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "eleven": "11", "twelve": "12", "twenty": "20", "hundred": "100",
}


def normalize(text: str) -> str:
    """Lowercase, unify dashes/separators, drop punctuation except + # and inner dots."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    for d in _DASHES:
        t = t.replace(d, "-")
    t = t.replace("&", " and ")
    t = re.sub(r"[-_/\\|]", " ", t)
    t = re.sub(r"(?<![a-z0-9])\.(?=[a-z0-9])", " ", t)  # leading dots: ".net" -> "net"
    t = re.sub(r"(?<=[a-z0-9+#])\.(?![a-z0-9])", " ", t)  # trailing sentence dots (incl. "C++.")
    t = re.sub(r"[^a-z0-9+#. ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def dehyphenate_linebreaks(text: str) -> str:
    """Join words split across lines by hyphenation ("vital-\\nsign" -> "vital-sign")."""
    return re.sub(r"(\w)-\s*\n\s*(\w)", r"\1-\2", text or "")


# ---------------------------------------------------------------- synonyms
class Synonyms:
    def __init__(
        self,
        groups: list[list[str] | dict],
        related: dict[str, list[str]],
        implies: dict[str, list[str]] | None = None,
        non_interchangeable: list[str] | None = None,
    ):
        self.canon: dict[str, str] = {}
        self.groups: dict[str, set[str]] = {}
        self.interchangeable: set[str] = set()
        for g in groups:
            alignable = True
            raw_forms = g
            if isinstance(g, dict):
                alignable = bool(g.get("interchangeable", True))
                raw_forms = g.get("forms") or g.get("terms") or []
            forms = {normalize(x) for x in raw_forms if x}
            if not forms:
                continue
            head = normalize(raw_forms[0])
            self.groups[head] = forms
            if alignable:
                self.interchangeable.add(head)
            for f in forms:
                self.canon[f] = head
        for term in non_interchangeable or ():
            self.interchangeable.discard(self.canonical(term))
        self.related: dict[str, set[str]] = {}
        for k, vals in (related or {}).items():
            key = self.canonical(k)
            self.related.setdefault(key, set()).update(normalize(v) for v in vals)
        # implies: using the key skill strictly entails the listed ones (PostgreSQL -> SQL). Stored as
        # implied canonical -> canonical skills that imply it.
        self.implied_by: dict[str, set[str]] = {}
        for k, vals in (implies or {}).items():
            for v in vals:
                self.implied_by.setdefault(self.canonical(v), set()).add(self.canonical(k))

    def is_interchangeable(self, term: str) -> bool:
        return self.canonical(term) in self.interchangeable

    def canonical(self, term: str) -> str:
        n = normalize(term)
        return self.canon.get(n, n)

    def forms(self, term: str) -> set[str]:
        """All equivalent spellings of a term (including itself)."""
        c = self.canonical(term)
        return self.groups.get(c, set()) | {c, normalize(term)}

    def related_forms(self, term: str) -> set[str]:
        out: set[str] = set()
        for r in self.related.get(self.canonical(term), set()):
            out |= self.forms(r)
        return out

    def equivalent(self, a: str, b: str) -> bool:
        return self.canonical(a) == self.canonical(b)


@lru_cache(maxsize=4)
def load_synonyms(path: str | None = None) -> Synonyms:
    p = Path(path) if path else DATA_DIR / "synonyms.yaml"
    data = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {}
    return Synonyms(
        data.get("groups", []) or [],
        data.get("related", {}) or {},
        data.get("implies", {}) or {},
        data.get("non_interchangeable", []) or [],
    )


# ---------------------------------------------------------------- matching
def _variants(form: str) -> set[str]:
    out = {form}
    if len(form) > 3 and form.endswith("s") and not form.endswith("ss"):
        out.add(form[:-1])
    elif len(form) > 2 and form[-1].isalpha():
        out.add(form + "s")
    if " " in form:
        out.add(form.replace(" ", ""))
    return out


@lru_cache(maxsize=4096)
def _pattern(form: str) -> re.Pattern:
    # Forbid inner dots on either side (e.g. "node.js" must not match "js", "asp.net" must not match "net",
    # "github.com" must not match "github"); trailing sentence periods were already stripped by normalize().
    right_dot = "" if form.endswith(".") else "."
    return re.compile(rf"(?<![a-z0-9+#.]){re.escape(form)}(?![a-z0-9+#{right_dot}])")


def contains_form(norm_text: str, form: str) -> bool:
    return any(_pattern(v).search(norm_text) for v in _variants(form) if v)


def find_term(term: str, norm_text: str, syn: Synonyms | None = None) -> str | None:
    """Return the matching spelling if `term` (or a synonym) is in the normalised text."""
    syn = syn or load_synonyms()
    for form in sorted(syn.forms(term), key=len, reverse=True):
        if form and contains_form(norm_text, form):
            return form
    return None


def find_related(term: str, norm_text: str, syn: Synonyms | None = None) -> str | None:
    syn = syn or load_synonyms()
    for form in syn.related_forms(term):
        if contains_form(norm_text, form):
            return form
    return None


URL_TLDS = (
    "com", "org", "net", "io", "dev", "app", "ai", "co", "me", "de", "uk", "fr", "nl",
    "eu", "us", "ca", "au", "in", "ru", "info", "xyz", "tech", "sh", "gg", "ly", "so",
    "page", "site",
)
_URL_TLD_RE = "(?:" + "|".join(URL_TLDS) + ")"
_URL_TAIL = r"[^\s<>()\[\]{}\"']+"
_BARE_DOMAIN_TAIL = r"(?:/[^\s<>()\[\]{}\"']*)?(?![A-Za-z0-9-]|\.[A-Za-z0-9])"


@lru_cache(maxsize=1)
def _tech_terms_vocab() -> frozenset[str]:
    terms: set[str] = set()
    p = DATA_DIR / "tech_terms.txt"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                norm = normalize(line)
                if norm:
                    terms.add(norm)
    return frozenset(terms)


def skills_vocabulary(syn: Synonyms | None = None) -> set[str]:
    """Normalized terms from data/synonyms.yaml and data/tech_terms.txt."""
    syn = syn or load_synonyms()
    terms = set(_tech_terms_vocab())
    for forms in syn.groups.values():
        terms |= forms
    for k, rel in syn.related.items():
        if k:
            terms.add(k)
        terms |= rel
    for implied, impliers in syn.implied_by.items():
        if implied:
            terms.add(implied)
        terms |= impliers
    terms.discard("")
    return terms


def is_known_skill_token(token: str, syn: Synonyms | None = None) -> bool:
    """True when `token`, or the part before its first `/`, normalizes to a known skill term."""
    vocab = skills_vocabulary(syn)
    if normalize(token) in vocab:
        return True
    head = token.split("/", 1)[0]
    return bool(head) and normalize(head) in vocab


def _dotted_skill_exclusion_pattern() -> str:
    dotted = sorted((t for t in skills_vocabulary() if "." in t), key=len, reverse=True)
    if not dotted:
        return ""
    return r"(?!(?:" + "|".join(re.escape(t) for t in dotted) + r")(?![A-Za-z0-9.-]))"


_DOTTED_SKILL_NEG = _dotted_skill_exclusion_pattern()
_URL_SCHEME_PATTERN = rf"(?:https?|ftp)://{_URL_TAIL}"
_MAILTO_PATTERN = rf"\bmailto:{_URL_TAIL}"
_WWW_PATTERN = rf"\bwww\.{_URL_TAIL}"
_EMAIL_PATTERN = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
_BARE_DOMAIN_PATTERN = (
    rf"(?<![A-Za-z0-9._-]){_DOTTED_SKILL_NEG}(?:[A-Za-z0-9-]+\.)+{_URL_TLD_RE}{_BARE_DOMAIN_TAIL}"
)
_URL_ONLY_RE = re.compile(
    rf"{_URL_SCHEME_PATTERN}|{_WWW_PATTERN}|{_BARE_DOMAIN_PATTERN}",
    re.I,
)
_EMAIL_RE = re.compile(rf"{_EMAIL_PATTERN}|{_MAILTO_PATTERN}", re.I)

_LINKS_BLOCK_RE = re.compile(
    r"(?im)^[^\S\n]*(?:LINKS FOUND IN THE FILE[^\n]*|-\s*(?:https?://|www\.|mailto:)\S*\s*<-\s*.*)$"
)
_MD_LINK_LABEL_RE = re.compile(
    r"\[[^\]]*\b(?:github|gitlab|bitbucket|linkedin|kaggle|huggingface|hugging face|portfolio|website|link|repo|code|demo)\b[^\]]*\]\([^)]*\)",
    re.I,
)
_URL_EMAIL_RE = re.compile(
    rf"{_URL_SCHEME_PATTERN}|{_MAILTO_PATTERN}|{_WWW_PATTERN}|{_EMAIL_PATTERN}|{_BARE_DOMAIN_PATTERN}",
    re.I,
)
_PHONE_RE = re.compile(
    r"(?<!\d)(?:"
    r"\+\d{1,3}(?:[\s.\-]?\(?\d{1,4}\)?){1,5}"
    r"|\(\d{2,4}\)[\s.\-]?\d{2,4}(?:[\s.\-]?\d{2,5})?"
    r"|\d{2,4}[\s.\-]\d{2,4}[\s.\-]\d{2,5}"
    r")(?!\d)"
)
_PROFILE_HOSTS = (
    "github.com",
    "gitlab.com",
    "bitbucket.org",
    "linkedin.com",
    "x.com",
    "twitter.com",
    # Portfolio / developer-profile hosting domains
    "github.io",
    "gitlab.io",
    "bitbucket.io",
    "vercel.app",
    "netlify.app",
    "pages.dev",
    "herokuapp.com",
    "fly.dev",
    "render.com",
    "railway.app",
    "replit.com",
    "glitch.me",
    "webflow.io",
    "wixsite.com",
    "wordpress.com",
    "blogspot.com",
    "carrd.co",
    "read.cv",
    "about.me",
    "linktr.ee",
    "bio.link",
    "notion.site",
    "substack.com",
    "medium.com",
    "dev.to",
    "hashnode.dev",
    "kaggle.com",
    "huggingface.co",
    "behance.net",
    "dribbble.com",
    "codepen.io",
    "codesandbox.io",
    "orcid.org",
    "scholar.google.com",
)
_PORTFOLIO_LINE_HINT_RE = re.compile(
    r"\b(?:portfolio|website|homepage|personal\s+site|linkedin|kaggle|huggingface|hugging\s+face)\b",
    re.I,
)
_HEADER_DELIM_PROFILE_RE = re.compile(
    r"(?:^|[|•·])\s*(?:github|gitlab|bitbucket|linkedin|portfolio)\s*(?:[|•·]|$)",
    re.I,
)
_LABEL_BEFORE_URL_OR_HANDLE_RE = re.compile(
    rf"(?:^|(?<=[\s|•·,;]))[A-Za-z][A-Za-z0-9 _.-]{{0,30}}:\s*"
    rf"((?:{_URL_SCHEME_PATTERN}|{_WWW_PATTERN}|{_BARE_DOMAIN_PATTERN}|@[A-Za-z0-9_.-]+))",
    re.I,
)
_NORM_URL_REMNANT_RE = re.compile(
    r"\b(?:github|gitlab|bitbucket)\s+(?:https?|ftp|www)\s+[a-z0-9.-]+\.[a-z]{2,}\b"
    r"|\b(?:github|gitlab|bitbucket)\s+(?:[a-z0-9-]+\.)*(?:github\.com|gitlab\.com|bitbucket\.org|linkedin\.com|x\.com|twitter\.com|(?:github|gitlab|bitbucket)\.io)\b"
    r"|\b(?:https?|ftp)\s+[a-z0-9.-]+\.[a-z]{2,}\b"
    r"|\b(?:[a-z0-9-]+\.)*(?:github\.com|gitlab\.com|bitbucket\.org|linkedin\.com|x\.com|twitter\.com|(?:github|gitlab|bitbucket)\.io)\b"
)


def _is_bare_skill_url_exception(tok: str, syn: Synonyms | None = None) -> bool:
    if "@" in tok or re.match(r"^(?:https?|ftp|mailto):", tok, re.I) or tok.lower().startswith("www."):
        return False
    return is_known_skill_token(tok, syn)


def strip_urls(text: str, syn: Synonyms | None = None) -> str:
    """Remove URLs and e-mail addresses while preserving tech names like Node.js/Express or ASP.NET."""
    t = text or ""
    if not t:
        return ""
    return _URL_EMAIL_RE.sub(
        lambda m: m.group(0) if _is_bare_skill_url_exception(m.group(0), syn) else " ",
        t,
    )


def _has_phone(line: str) -> bool:
    for m in _PHONE_RE.finditer(line):
        val = m.group(0)
        digits = re.sub(r"\D", "", val)
        if val.lstrip().startswith("+") or "(" in val:
            if 7 <= len(digits) <= 15:
                return True
        elif 10 <= len(digits) <= 15:
            return True
    return False


def _extract_url_host(url_tok: str) -> str:
    s = re.sub(r"^(?:https?|ftp)://", "", url_tok.strip(), flags=re.I)
    authority = s.split("/", 1)[0]
    if "@" in authority:
        authority = authority.rsplit("@", 1)[-1]
    return re.split(r"[?#:]", authority, maxsplit=1)[0].lower().rstrip(".")


def _is_profile_or_portfolio_host(host: str, line: str) -> bool:
    if not host:
        return False
    for ph in _PROFILE_HOSTS:
        if host == ph or host.endswith("." + ph):
            return True
    if "portfolio" in host.split("."):
        return True
    return bool(_PORTFOLIO_LINE_HINT_RE.search(line) or _HEADER_DELIM_PROFILE_RE.search(line))


def _line_has_profile_or_portfolio_url(line: str, syn: Synonyms | None = None) -> bool:
    for m in _URL_ONLY_RE.finditer(line):
        tok = m.group(0)
        if _is_bare_skill_url_exception(tok, syn):
            continue
        if _is_profile_or_portfolio_host(_extract_url_host(tok), line):
            return True
    return False


def strip_urls_and_link_labels(text: str, syn: Synonyms | None = None) -> str:
    """Drop contact/profile-link lines and strip URL/`Label: <URL|@handle>` prefixes before skill implication."""
    t = text or ""
    if not t:
        return ""
    lines: list[str] = []
    for line in t.splitlines():
        if (
            _LINKS_BLOCK_RE.match(line)
            or _EMAIL_RE.search(line)
            or _has_phone(line)
            or _line_has_profile_or_portfolio_url(line, syn)
        ):
            continue
        cleaned = _MD_LINK_LABEL_RE.sub(" ", line)
        cleaned = _LABEL_BEFORE_URL_OR_HANDLE_RE.sub(
            lambda m: m.group(0) if _is_bare_skill_url_exception(m.group(1), syn) else " ",
            cleaned,
        )
        lines.append(strip_urls(cleaned, syn))
    return "\n".join(lines)


def implication_text(text: str, syn: Synonyms | None = None) -> str:
    """Normalize text for strict skill-implication checks after stripping URLs and link labels."""
    return normalize(strip_urls_and_link_labels(text, syn))


def find_implier(term: str, norm_text: str, syn: Synonyms | None = None) -> str | None:
    """A skill in the text that strictly implies ``term`` (``implies`` in synonyms.yaml), longest first."""
    syn = syn or load_synonyms()
    pre = _NORM_URL_REMNANT_RE.sub(" ", norm_text or "")
    cleaned = _NORM_URL_REMNANT_RE.sub(" ", normalize(strip_urls_and_link_labels(pre, syn)))
    for skill in sorted(syn.implied_by.get(syn.canonical(term), set()), key=len, reverse=True):
        if form := find_term(skill, cleaned, syn):
            return form
    return None


STOPWORDS = set(
    "a an and or the of for in on with to at by from as is are be using use experience "
    "knowledge skills skill strong good ability understanding familiarity proficiency "
    "proficient years year basic advanced solid working hands plus".split()
)


def stem(token: str) -> str:
    """Very light stemmer for partial matching only ("forecasting" -> "forecast")."""
    for suf in ("ing", "ed", "es", "s"):
        if token.endswith(suf) and len(token) - len(suf) >= 4:
            return token[: -len(suf)]
    return token


def has_stem(token: str, norm_text: str) -> bool:
    st = stem(token)
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(st) + r"[a-z]{0,4}(?![a-z0-9])", norm_text))


def significant_tokens(term: str) -> list[str]:
    return [t for t in normalize(term).split() if t not in STOPWORDS and len(t) > 1]


# ---------------------------------------------------------------- numbers
_NUM_RE = re.compile(r"(?<![a-z])\d[\d,]*(?:\.\d+)?")


def extract_numbers(text: str) -> set[str]:
    """Numbers as canonical strings: "1,200" -> "1200", "3.50" -> "3.5", "three" -> "3"."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    out: set[str] = set()
    for m in _NUM_RE.finditer(t):
        raw = m.group().rstrip(".,")
        raw = raw.replace(",", "")
        if not raw:
            continue
        if "." in raw:
            raw = raw.rstrip("0").rstrip(".")
        whole, _, frac = raw.partition(".")
        whole = whole.lstrip("0") or "0"
        out.add(f"{whole}.{frac}" if frac else whole)
    for w, d in _NUM_WORDS.items():
        if re.search(rf"\b{w}\b", t):
            out.add(d)
    return out


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", (text or "").strip())
    return [p.strip() for p in parts if p.strip()]


_PROPER_OK = {"I", "I'm", "I've", "I'd", "I'll", "CV", "Hi", "Dear", "Best", "Thanks", "Happy", "Hiring", "Team"}


def proper_nouns(text: str) -> set[str]:
    """Capitalised words / acronyms that are NOT the first word of a sentence (likely names, tools, companies)."""
    out: set[str] = set()
    for sent in re.split(r"(?<=[.!?:])\s+|\n+", text or ""):
        words = re.findall(r"[A-Za-z][A-Za-z0-9+#.'-]*", sent)
        for w in words[1:]:
            w = w.rstrip(".'-")
            if w and (w[0].isupper() or re.search(r"[A-Z].*[A-Z]|\d", w)) and w not in _PROPER_OK:
                out.add(w)
        if words and re.search(r"[A-Z].*[A-Z]|\d", words[0][1:]):
            out.add(words[0].rstrip(".'-"))  # e.g. "PyTorch models..." at sentence start
    return out
