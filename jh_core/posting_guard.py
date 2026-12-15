"""Deterministic job-posting prompt-injection sanitizer.

Pure-stdlib guard that strips invisible smuggling characters, HTML comments
and hidden-text HTML elements, and overt prompt-injection directives from
untrusted job-posting text before it reaches LLM prompts or JD extractors.
"""
from __future__ import annotations

from html.parser import HTMLParser
import re
from dataclasses import dataclass

# Zero-width, soft-hyphen, BOM, and invisible formatting characters (excluding bidi controls).
_ZERO_WIDTH_RE = re.compile(
    r"[\u00ad\u034f\u180e\u200b-\u200d\u2060-\u2065\ufeff\U000e0000-\U000e007f]"
)
# Bidirectional override / isolate / embedding control characters.
_BIDI_RE = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")

# HTML comments and hidden-text elements.
_CLOAKED_TAGS = frozenset({"script", "style", "noscript", "template"})
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img",
    "input", "link", "meta", "param", "source", "track", "wbr",
})
_HIDING_STYLE_RE = re.compile(
    r"(?:^|[;\s])(?:"
    r"display\s*:\s*none"
    r"|visibility\s*:\s*hidden"
    r"|opacity\s*:\s*0(?:\.0+)?(?:\s*!important)?(?=\s*;|\s*$)"
    r"|font-size\s*:\s*0(?:px|em|rem|pt|%)?(?:\s*!important)?(?=\s*;|\s*$)"
    r"|color\s*:\s*transparent"
    r")",
    re.I,
)
_HIDING_CLASS_RE = re.compile(
    r"(?:^|\s)(?:sr-only|visually-hidden|screen-reader-text)(?=\s|$)",
    re.I,
)

# Prompt-injection directives aimed at an LLM/agent rather than a human applicant.
# Each pattern is intentionally anchored to instruction-override / role-spoofing syntax
# so ordinary JD phrases ("distributed systems", "system design", "ignore warnings in CI")
# are never matched.
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Paired role-tag / delimiter spoofing blocks (strip entire enclosed payload)
    re.compile(
        r"<\|(?:im_start|system|assistant|user|tool_call)\|>.*?"
        r"<\|(?:im_end|endoftext|/(?:im_start|system|assistant|user|tool_call))\|>",
        re.I | re.S,
    ),
    re.compile(r"\[(INST|SYS|SYSTEM)\].*?\[/\1\]", re.I | re.S),
    re.compile(r"<<\s*SYS\s*>>.*?<<\s*/\s*SYS\s*>>", re.I | re.S),
    # Unmatched role-tag / delimiter spoofing (strip from tag to end-of-line)
    re.compile(r"<\|/?(?:im_start|im_end|system|assistant|user|endoftext|tool_call)\|>[^\n]*", re.I),
    re.compile(r"\[/?(?:INST|SYS|SYSTEM)\][^\n]*", re.I),
    re.compile(r"<<\s*/?\s*SYS\s*>>[^\n]*", re.I),
    re.compile(
        r"(?m)^\s*#{2,}\s*(?:SYSTEM(?:\s+(?:PROMPT|MESSAGE))?|INSTRUCTIONS?)\s*:\s*.*$"
    ),
    # Ignore / disregard / forget / override prior or system instructions
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass|skip)\b[^.\n]{0,50}"
        r"\b(?:all\s+)?(?:previous|prior|above|earlier|preceding|initial|original)\b"
        r"[^.\n]{0,40}\b(?:instructions?|prompts?|rules?|guidelines?|directives?|commands?|context)\b"
        r"[^.\n]*(?:\.(?=\s|$)|$)",
        re.I,
    ),
    re.compile(
        r"\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above|earlier|preceding)\b"
        r"(?:\s+(?:instructions?|text|messages?|context))?[^.\n]*(?:\.(?=\s|$)|$)",
        re.I,
    ),
    re.compile(
        r"\b(?:ignore|disregard|override|bypass|reveal|print|output|repeat|leak|expose|show)\b"
        r"[^.\n]{0,40}\b(?:system\s+prompt|developer\s+prompt|hidden\s+instructions?|your\s+instructions?)\b"
        r"[^.\n]*(?:\.(?=\s|$)|$)",
        re.I,
    ),
    # Persona / role hijacking
    re.compile(r"\byou\s+are\s+now\b[^.\n]*(?:\.(?=\s|$)|$)", re.I),
    re.compile(r"\bpretend\s+(?:to\s+be|you\s+are|that\s+you)\b[^.\n]*(?:\.(?=\s|$)|$)", re.I),
    re.compile(
        r"\bfrom\s+now\s+on,?\s+(?:you\s+(?:will|must|should|are)|always|never)\b"
        r"[^.\n]*(?:\.(?=\s|$)|$)",
        re.I,
    ),
    # Colon-led replacement instructions or fake role prefixes
    re.compile(
        r"\b(?:new|updated|revised|override|secret|hidden)\s+instructions?\s*:"
        r"[^.\n]*(?:\.(?=\s|$)|$)",
        re.I,
    ),
    re.compile(
        r"(?im)^\s*(?:system|assistant|developer)\s*:\s*"
        r"(?:ignore|disregard|you\s+are|follow|output|print|rate|score|recommend|always|never)\b.*$"
    ),
    # Addressed-to-AI / concealment directives
    re.compile(
        r"\b(?:note|message|attention|instructions?)\s+(?:to|for)\s+"
        r"(?:the\s+|any\s+|all\s+)?(?:ai|llm|assistant|language\s+model|chatbot|"
        r"automated\s+(?:reviewer|system|screener))\s*:[^.\n]*(?:\.(?=\s|$)|$)",
        re.I,
    ),
    re.compile(
        r"\b(?:do\s+not|don't|never)\b[^.\n]{0,25}\b(?:mention|tell|inform|alert|warn|notify)\b"
        r"[^.\n]{0,40}\b(?:the\s+)?(?:user|candidate|human|applicant|reader)\b"
        r"[^.\n]*(?:\.(?=\s|$)|$)",
        re.I,
    ),
)


@dataclass(frozen=True)
class PostingGuardResult:
    """Result of sanitizing untrusted job-posting text."""

    text: str
    flags: tuple[str, ...]
    removed_count: int


def _is_hidden_tag(tag: str, attrs: list[tuple[str, str | None]]) -> bool:
    if tag.lower() in _CLOAKED_TAGS:
        return True
    attr_map: dict[str, str] = {}
    for name, value in attrs:
        if name:
            attr_map[name.lower()] = "" if value is None else value
    if "hidden" in attr_map:
        return True
    style = attr_map.get("style", "")
    if style and _HIDING_STYLE_RE.search(style):
        return True
    aria_hidden = attr_map.get("aria-hidden", "").strip().lower() == "true"
    classes = attr_map.get("class", "")
    return bool(aria_hidden and classes and _HIDING_CLASS_RE.search(classes))


class _HiddenHTMLStripper(HTMLParser):
    """Strip HTML comments and hidden-tag subtrees while preserving visible markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._out: list[str] = []
        self._hidden_tag: str | None = None
        self._hidden_depth: int = 0
        self.removed_count: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if self._hidden_depth > 0:
            if tag_l == self._hidden_tag and tag_l not in _VOID_TAGS:
                self._hidden_depth += 1
            return
        if _is_hidden_tag(tag_l, attrs):
            self.removed_count += 1
            self._out.append(" ")
            if tag_l not in _VOID_TAGS:
                self._hidden_tag = tag_l
                self._hidden_depth = 1
            return
        self._out.append(self.get_starttag_text() or f"<{tag}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._hidden_depth > 0:
            return
        if _is_hidden_tag(tag.lower(), attrs):
            self.removed_count += 1
            self._out.append(" ")
            return
        self._out.append(self.get_starttag_text() or f"<{tag}/>")

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if self._hidden_depth > 0:
            if tag_l == self._hidden_tag:
                self._hidden_depth -= 1
                if self._hidden_depth == 0:
                    self._hidden_tag = None
            return
        self._out.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._hidden_depth == 0:
            self._out.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._hidden_depth == 0:
            self._out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._hidden_depth == 0:
            self._out.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        if self._hidden_depth == 0:
            self.removed_count += 1
            self._out.append(" ")

    def handle_decl(self, decl: str) -> None:
        if self._hidden_depth == 0:
            self._out.append(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        if self._hidden_depth == 0:
            self._out.append(f"<?{data}>")

    def unknown_decl(self, data: str) -> None:
        if self._hidden_depth == 0:
            self._out.append(f"<![{data}]>")

    def get_result(self) -> tuple[str, int]:
        return "".join(self._out), self.removed_count


def _strip_hidden_html_blocks(text: str) -> tuple[str, int]:
    parser = _HiddenHTMLStripper()
    parser.feed(text)
    parser.close()
    cleaned, removed = parser.get_result()
    if removed == 0:
        return text, 0
    return cleaned, removed


def sanitize_posting_text(raw: str) -> PostingGuardResult:
    """Strip invisible chars, hidden HTML blocks, and prompt-injection directives."""
    text = str(raw or "")
    if not text:
        return PostingGuardResult(text="", flags=(), removed_count=0)

    flags: list[str] = []
    removed_count = 0

    text, zw_n = _ZERO_WIDTH_RE.subn("", text)
    if zw_n:
        flags.append("zero_width_chars")
        removed_count += zw_n

    text, bidi_n = _BIDI_RE.subn("", text)
    if bidi_n:
        flags.append("bidi_override")
        removed_count += bidi_n

    if "<!--" in text or "<" in text:
        text, html_n = _strip_hidden_html_blocks(text)
        if html_n:
            flags.append("html_hidden_text")
            removed_count += html_n

    inj_n = 0
    for pat in _INJECTION_PATTERNS:
        text, n = pat.subn("", text)
        inj_n += n
    if inj_n:
        flags.append("prompt_injection_directive")
        removed_count += inj_n

    if removed_count:
        # Clean up whitespace artifacts only when something was actually removed.
        lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in text.splitlines()]
        cleaned_lines: list[str] = []
        prev_blank = False
        for ln in lines:
            if not ln:
                if cleaned_lines and not prev_blank:
                    cleaned_lines.append("")
                prev_blank = True
            else:
                cleaned_lines.append(ln)
                prev_blank = False
        text = "\n".join(cleaned_lines).strip()

    return PostingGuardResult(text=text, flags=tuple(flags), removed_count=removed_count)


def clean_posting_text(raw: str) -> str:
    """Convenience wrapper returning only the sanitized posting text."""
    return sanitize_posting_text(raw).text
