"""Google XYZ Resume Analysis & Synthesis Engine.

Accomplished [X] as measured by [Y], by doing [Z].
Evaluates, refines, and synthesizes resume bullet points using quantitative
metric detection, action verbs, and technology/methodology extraction.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from pydantic import BaseModel, Field

from .models import CVData, Education, Experience, Link, Project
from .textnorm import load_synonyms, normalize

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------- models
class BulletXYZ(BaseModel):
    raw: str = ""
    x_accomplishment: str = ""
    y_metric: str = ""
    z_method: str = ""
    score: int = 0
    missing_parts: list[str] = Field(default_factory=list)
    suggestion: str = ""


class XYZAnalysis(BaseModel):
    bullets: list[BulletXYZ] = Field(default_factory=list)
    overall_score: int = 0
    metrics_ratio: float = 0.0
    missing_sections: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- regexes & heuristics
ACTION_VERBS = [
    "accelerated", "accomplished", "achieved", "administered", "advanced", "advised",
    "amplified", "analyzed", "architected", "authored", "automated", "boosted",
    "budgeted", "built", "centralized", "championed", "coached", "collaborated",
    "compiled", "composed", "configured", "consolidated", "constructed", "coordinated",
    "created", "cultivated", "cut", "decreased", "delivered", "deployed", "designed",
    "developed", "devised", "diagnosed", "directed", "discovered", "doubled",
    "drafted", "drove", "eliminated", "enabled", "enforced", "engineered", "enhanced",
    "established", "evaluated", "exceeded", "executed", "expanded", "expedited",
    "fabricated", "facilitated", "forecasted", "formulated", "fostered", "founded",
    "generated", "guided", "halved", "headed", "identified", "implemented", "improved",
    "increased", "initiated", "innovated", "installed", "instituted", "integrated",
    "introduced", "invented", "investigated", "launched", "lead", "led",
    "maximized", "mentored", "migrated", "minimized", "modernized", "negotiated",
    "optimized", "orchestrated", "organized", "overhauled", "oversaw", "pioneered",
    "planned", "produced", "programmed", "published", "rebuilt", "recruited",
    "redesigned", "reduced", "refactored", "refined", "remodeled", "reorganized",
    "replaced", "restructured", "revamped", "saved", "scaled", "secured", "simplified",
    "slashed", "spearheaded", "standardized", "streamlined", "strengthened", "structured",
    "surpassed", "trained", "transformed", "tripled", "unified", "upgraded", "validated",
]

_ACTION_VERB_RE = re.compile(
    r"\b(" + "|".join(ACTION_VERBS) + r")\b",
    re.IGNORECASE,
)

FLAT_DUTY_RE = re.compile(
    r"^(?:responsible\s+for|tasked\s+with|duties\s+included|duties\s+were|helped\s+(?:with|to)|assisted\s+(?:in|with)|worked\s+on|involved\s+in|participated\s+in|handled)\b",
    re.IGNORECASE,
)

METRIC_PATTERNS = [
    # Percentages: 45%, 12.5%
    re.compile(r"\b\d+(?:\.\d+)?%"),
    # Currency: $50k, €1.2M, £10,000
    re.compile(r"[\$€£]\s*\d+(?:[,\.]\d+)?\s*(?:[kKmMbB]|million|billion|thousand)?\b"),
    # Multipliers: 2x, 10x, 3.5x
    re.compile(r"\b\d+(?:\.\d+)?x\b", re.IGNORECASE),
    # Time savings / durations: 4 hours, 30 minutes, 200 ms, 3 days to 2 hours
    re.compile(
        r"\b\d+(?:\.\d+)?\s*(?:hours?|hrs?|days?|minutes?|mins?|seconds?|secs?|ms|milliseconds?|weeks?|months?)\b",
        re.IGNORECASE,
    ),
    # Scale & counts: 10k users, 500+ requests, 15 microservices, 40 nodes, 1000 queries/sec
    re.compile(
        r"\b\d+(?:[,\.]\d+)?\s*(?:[kKmMbB]|\+)?\s*(?:users?|clients?|customers?|microservices?|services?|endpoints?|events?|requests?|nodes?|queries?|transactions?|tickets?|records?|qps|rps|tps|github\s+stars?|team\s+members?|engineers?|developers?|students?|patients?|downloads?|visitors?|articles?)\b",
        re.IGNORECASE,
    ),
    # Range / reduction metrics: "from 3 days to 2 hours", "by 40%"
    re.compile(
        r"\b(?:from\s+[0-9]+[a-zA-Z%]*\s+to\s+[0-9]+[a-zA-Z%]*|by\s+[0-9]+(?:\.[0-9]+)?%?)\b",
        re.IGNORECASE,
    ),
    # Ranking / percentile: top 5%, #1 ranked
    re.compile(r"\b(?:top|ranked|grade of)\s+(?:\#?\d+|\d+%)", re.IGNORECASE),
]

METHOD_PREPOSITIONS_RE = re.compile(
    r"\b(?:by\s+[a-z]+ing|using|via|through|with|utilizing|deploying|implementing|applying)\b",
    re.IGNORECASE,
)

COMMON_TECH_TERMS = {
    "python", "javascript", "typescript", "java", "c++", "c#", "golang", "go", "rust",
    "ruby", "php", "scala", "swift", "kotlin", "sql", "nosql", "postgresql", "postgres",
    "mysql", "sqlite", "mongodb", "redis", "elasticsearch", "cassandra", "dynamodb",
    "docker", "kubernetes", "k8s", "terraform", "ansible", "helm", "aws", "gcp",
    "azure", "linux", "git", "github", "gitlab", "ci/cd", "cicd", "jenkins", "github actions",
    "fastapi", "flask", "django", "react", "next.js", "vue", "angular", "node.js",
    "express", "spring boot", "graphql", "rest api", "restful", "grpc", "protobuf",
    "pytorch", "torch", "tensorflow", "keras", "scikit-learn", "sklearn", "huggingface",
    "transformers", "pandas", "numpy", "scipy", "spark", "kafka", "airflow", "celery",
    "rabbitmq", "rag", "llm", "llms", "nlp", "computer vision", "opencv", "langchain",
    "llamaindex", "vllm", "litellm", "playwright", "selenium", "pytest", "tailwind",
    "html", "css", "agile", "scrum", "microservices", "connection pooling", "caching",
    "websockets", "oauth", "jwt", "zero-downtime", "event-driven",
}


def extract_action_verb(text: str) -> str | None:
    """Find the first strong action verb in text, or None."""
    m = _ACTION_VERB_RE.search(text)
    return m.group(1).lower() if m else None


def extract_metric(text: str) -> str | None:
    """Find the most prominent quantitative metric in text (%, $, scale, time, multiplier)."""
    for pat in METRIC_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(0).strip()
    return None


def extract_tools_and_methods(text: str) -> list[str]:
    """Scan tokens for technical tools, methodologies, and frameworks."""
    found: list[str] = []
    norm = normalize(text)

    # Match against common tech dictionary
    for term in COMMON_TECH_TERMS:
        if term in norm:
            found.append(term)

    # Match against synonyms groups
    try:
        syn = load_synonyms()
        for head, forms in syn.groups.items():
            for f in forms:
                if f and f in norm:
                    found.append(head)
                    break
    except Exception:
        pass

    # Deduplicate while preserving order
    seen: set[str] = set()
    deduped: list[str] = []
    for item in found:
        k = item.lower()
        if k not in seen:
            seen.add(k)
            deduped.append(item)
    return deduped


def evaluate_bullet(bullet: str) -> BulletXYZ:
    """Evaluate a bullet against the Google XYZ formula:
    Accomplished [X] as measured by [Y], by doing [Z].
    Returns BulletXYZ with score and constructive feedback.
    """
    raw = (bullet or "").strip()
    # Strip leading bullet dashes/symbols if present
    cleaned = re.sub(r"^[-*•+–—]\s*", "", raw).strip()
    if not cleaned:
        return BulletXYZ(
            raw=raw,
            score=0,
            missing_parts=["accomplishment", "metric", "method"],
            suggestion="Enter an accomplishment bullet following the XYZ formula.",
        )

    is_flat_duty = bool(FLAT_DUTY_RE.search(cleaned))
    verb = extract_action_verb(cleaned)
    has_accomplishment = (verb is not None) and (not is_flat_duty)

    metric = extract_metric(cleaned)
    has_metric = metric is not None

    tools = extract_tools_and_methods(cleaned)
    has_method_preposition = bool(METHOD_PREPOSITIONS_RE.search(cleaned))
    has_method = (len(tools) > 0) or has_method_preposition

    missing: list[str] = []
    if not has_accomplishment:
        missing.append("accomplishment")
    if not has_metric:
        missing.append("metric")
    if not has_method:
        missing.append("method")

    # Determine score
    if is_flat_duty:
        score = 40
    elif len(missing) == 0:
        score = 100
    elif missing == ["metric"]:
        score = 65
    elif missing == ["method"]:
        score = 70
    elif missing == ["accomplishment"]:
        score = 60
    elif set(missing) == {"metric", "method"}:
        score = 45
    else:
        score = 35

    # Extract X, Y, Z segments
    y_metric = metric or ""
    z_method = ", ".join(tools) if tools else ""

    # Synthesize accomplishment clause
    if has_accomplishment and verb:
        x_accomplishment = cleaned
        # If we have a metric or method preposition, isolate the accomplishment part
        split_points = []
        if metric and metric in cleaned:
            split_points.append(cleaned.find(metric))
        prep_m = METHOD_PREPOSITIONS_RE.search(cleaned)
        if prep_m:
            split_points.append(prep_m.start())
        if split_points:
            first_split = min(split_points)
            x_candidate = cleaned[:first_split].strip(" ,;.-")
            if len(x_candidate) > 10:
                x_accomplishment = x_candidate
    else:
        x_accomplishment = cleaned

    # Feedback suggestion
    if is_flat_duty or "accomplishment" in missing:
        suggestion = (
            "Replace passive duty phrasing with an action verb (e.g. 'Engineered', 'Built', 'Automated') "
            "and quantify the outcome."
        )
    elif "metric" in missing and "method" in missing:
        suggestion = (
            "Frame as: Accomplished [X] as measured by [Y], by doing [Z]. "
            "Add quantitative metrics (%, $, time saved) and specify tools or methods used."
        )
    elif "metric" in missing:
        suggestion = (
            "Add a measurable outcome: How much did this improve or what scale was achieved? "
            "(e.g., by 30%, saving 5 hours/week, handling 10k requests/sec)"
        )
    elif "method" in missing:
        suggestion = (
            "Specify the method or technologies: What tools, frameworks, or architecture did you use? "
            "(e.g., using Python, Docker, and Redis caching)"
        )
    else:
        suggestion = "Strong Google XYZ bullet with quantified impact and explicit methodology."

    return BulletXYZ(
        raw=raw,
        x_accomplishment=x_accomplishment,
        y_metric=y_metric,
        z_method=z_method,
        score=score,
        missing_parts=missing,
        suggestion=suggestion,
    )


def _strip_bullet_prefix(text: str) -> str:
    return " ".join(re.sub(r"^[-*•+–—]\s*", "", (text or "").strip()).split())


def check_xyz_regression(tailored_bullet: str, source_bullets: list[str]) -> list[str]:
    """Detect XYZ quality regressions relative to source bullets (dropped metric/tools or flat duty)."""
    cleaned_tailored = _strip_bullet_prefix(tailored_bullet)
    if not cleaned_tailored:
        return []

    non_empty_sources = [_strip_bullet_prefix(s) for s in (source_bullets or ()) if (s or "").strip()]
    if not non_empty_sources or cleaned_tailored in non_empty_sources:
        return []

    new_xyz = evaluate_bullet(cleaned_tailored)
    src_xyzs = [evaluate_bullet(s) for s in non_empty_sources]

    reasons: list[str] = []
    src_metrics = [s.y_metric for s in src_xyzs if s.y_metric]
    if src_metrics and not new_xyz.y_metric:
        reasons.append(f"dropped metric '{src_metrics[0]}' present in source")

    if FLAT_DUTY_RE.search(cleaned_tailored) and any(
        not FLAT_DUTY_RE.search(s) for s in non_empty_sources
    ):
        reasons.append("regressed into flat duty phrasing")

    src_tools = [t for s in non_empty_sources for t in extract_tools_and_methods(s)]
    new_tools = extract_tools_and_methods(cleaned_tailored)
    if src_tools and not new_tools:
        reasons.append("dropped all technical methods/tools from source")

    return reasons


def synthesize_bullet(x: str, y: str, z: str) -> str:
    """Format parts into a complete Google XYZ bullet:
    'Accomplished [X] as measured by [Y], by doing [Z]' or '[X] by [Y] through [Z]'.
    """
    x_clean = (x or "").strip().rstrip(". ,;")
    y_clean = (y or "").strip().rstrip(". ,;")
    z_clean = (z or "").strip().rstrip(". ,;")

    if not x_clean:
        return ""

    # Ensure capitalization
    x_fmt = x_clean[0].upper() + x_clean[1:] if len(x_clean) > 1 else x_clean.upper()

    # If Y and Z are empty
    if not y_clean and not z_clean:
        return f"{x_fmt}."
    if not z_clean:
        if re.search(r"^(?:by|resulting in|reducing|increasing|saving|yielding)\b", y_clean, re.I):
            return f"{x_fmt}, {y_clean}."
        return f"{x_fmt} by {y_clean}."
    if not y_clean:
        if re.search(r"^(?:using|via|through|with|by)\b", z_clean, re.I):
            return f"{x_fmt} {z_clean}."
        return f"{x_fmt} using {z_clean}."

    # Both Y and Z exist
    # Check if Y already has a connective participle (e.g. "reducing ...", "by ...")
    y_has_connective = bool(re.search(r"^(?:by|resulting in|reducing|increasing|saving|yielding|as measured by)\b", y_clean, re.I))
    z_has_connective = bool(re.search(r"^(?:using|via|through|with|by|deploying|implementing)\b", z_clean, re.I))

    if y_has_connective and z_has_connective:
        return f"{x_fmt}, {y_clean}, {z_clean}."
    elif y_has_connective:
        return f"{x_fmt}, {y_clean}, using {z_clean}."
    elif z_has_connective:
        return f"{x_fmt} by {y_clean} {z_clean}."
    else:
        # Check if X already starts with an action verb
        if extract_action_verb(x_clean):
            return f"{x_fmt} by {y_clean} through {z_clean}."
        return f"Accomplished {x_clean} as measured by {y_clean}, by doing {z_clean}."


def analyze_cv_bullets(cv: CVData) -> XYZAnalysis:
    """Iterate over all cv.experience and cv.projects bullets, producing an XYZAnalysis report."""
    analyzed_bullets: list[BulletXYZ] = []

    for exp in cv.experience:
        for b in exp.bullets:
            if b.strip():
                analyzed_bullets.append(evaluate_bullet(b))

    for proj in cv.projects:
        for b in proj.bullets:
            if b.strip():
                analyzed_bullets.append(evaluate_bullet(b))

    if not analyzed_bullets:
        overall_score = 0
        metrics_ratio = 0.0
    else:
        overall_score = round(sum(b.score for b in analyzed_bullets) / len(analyzed_bullets))
        bullets_with_metrics = sum(1 for b in analyzed_bullets if "metric" not in b.missing_parts)
        metrics_ratio = round(bullets_with_metrics / len(analyzed_bullets), 2)

    missing_sections: list[str] = []
    if not cv.experience:
        missing_sections.append("experience")
    if not cv.education:
        missing_sections.append("education")
    if not cv.skills or not any(cv.skills.values()):
        missing_sections.append("skills")
    if not cv.projects:
        missing_sections.append("projects")

    return XYZAnalysis(
        bullets=analyzed_bullets,
        overall_score=overall_score,
        metrics_ratio=metrics_ratio,
        missing_sections=missing_sections,
    )


def _looks_like_bullet_sentence(line: str) -> bool:
    """Heuristic for un-prefixed accomplishment bullets (common in PDF/DOCX text extraction)."""
    s = line.strip()
    if not s or "|" in s or "—" in s or "–" in s:
        return False
    if re.search(r"\b(?:19|20)\d{2}\s*[-–—]\s*(?:(?:19|20)\d{2}|present|current)\b", s, re.I):
        return False
    return bool(
        FLAT_DUTY_RE.search(s)
        or _ACTION_VERB_RE.match(s)
        or s.endswith(".")
        or extract_metric(s) is not None
    )


def _split_role_header(line: str) -> tuple[str, str, str]:
    """Split a role header without breaking date ranges like '2022 - Present'."""
    parts = [p.strip() for p in re.split(r"\s*[|·•–—]\s*|\s+-\s+(?!\d|present\b|current\b)", line, flags=re.I) if p.strip()]
    title = parts[0] if parts else line
    org = parts[1] if len(parts) > 1 else ""
    dates = parts[2] if len(parts) > 2 else ""
    return title, org, dates


def fallback_extract_cv(text: str, links: list[Any] | None = None) -> tuple[CVData, list[str]]:
    """Deterministic regex-based fallback CV parser for when LLM extraction is unavailable."""
    warnings: list[str] = []
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    if not lines:
        return CVData(), ["Empty CV input"]

    cv = CVData()

    # 1. Contact detection
    email_re = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
    phone_re = re.compile(r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{1,4}\)?[\s.-]?){2,4}\d{2,4}(?!\d)")
    url_re = re.compile(r"(?:https?://|www\.)[^\s<>\")\]]+|(?<![@\w])(?:github\.com|linkedin\.com)/[^\s<>\")\]]+", re.I)

    # First line usually candidate name
    cv.name = lines[0]
    idx = 1
    if len(lines) > 1 and not email_re.search(lines[1]) and not url_re.search(lines[1]) and len(lines[1]) < 60:
        cv.headline = lines[1]
        idx = 2

    # 2. Section splitting
    section_patterns = {
        "experience": re.compile(r"^(?:work\s+)?experience|employment|work\s+history", re.I),
        "education": re.compile(r"^education|academic|qualifications", re.I),
        "projects": re.compile(r"^projects|technical\s+projects|portfolio", re.I),
        "skills": re.compile(r"^skills|technical\s+skills|core\s+competencies", re.I),
        "summary": re.compile(r"^summary|professional\s+summary|profile|about\s+me", re.I),
    }

    # Scan for contacts in top lines before the first section header
    parsed_links: list[Link] = []
    seen_urls: set[str] = set()
    link_anchors = {"github", "linkedin", "portfolio", "website", "gitlab", "kaggle", "huggingface"}
    for l in lines[idx:min(len(lines), 10)]:
        clean_hdr = re.sub(r"^[#=-]+\s*", "", l).strip(": ").lower()
        if any(pat.match(clean_hdr) and len(clean_hdr) < 30 for pat in section_patterns.values()):
            break
        em = email_re.search(l)
        if em and not cv.contact.email:
            cv.contact.email = em.group(0)
        ph = phone_re.search(l)
        if ph and not cv.contact.phone and len(re.sub(r"\D", "", ph.group(0))) >= 7:
            cv.contact.phone = ph.group(0).strip()
        for u in url_re.finditer(l):
            url_str = u.group(0)
            key = re.sub(r"^(https?://)?(www\.)?", "", url_str.lower()).rstrip("/")
            if key not in seen_urls:
                seen_urls.add(key)
                label = "LinkedIn" if "linkedin" in url_str.lower() else ("GitHub" if "github" in url_str.lower() else "Link")
                parsed_links.append(Link(label=label, url=url_str))
        if not cv.contact.location and (em or ph or "|" in l or "·" in l):
            for seg in re.split(r"\s*[|·•]\s*", l):
                seg_clean = seg.strip()
                if (
                    seg_clean
                    and not email_re.search(seg_clean)
                    and not (phone_re.fullmatch(seg_clean) and len(re.sub(r"\D", "", seg_clean)) >= 7)
                    and not re.fullmatch(r"[+\d()\s.-]+", seg_clean)
                    and not url_re.search(seg_clean)
                    and seg_clean.lower() not in link_anchors
                    and 2 <= len(seg_clean) <= 50
                ):
                    cv.contact.location = seg_clean
                    break
    for raw_link in links or []:
        url_str = str(getattr(raw_link, "url", "") or "").strip()
        if not url_str or url_str.lower().startswith("mailto:"):
            continue
        key = re.sub(r"^(https?://)?(www\.)?", "", url_str.lower()).rstrip("/")
        if key not in seen_urls:
            seen_urls.add(key)
            anchor = str(getattr(raw_link, "anchor", "") or "").strip()
            label = "LinkedIn" if "linkedin" in url_str.lower() else ("GitHub" if "github" in url_str.lower() else (anchor or "Link"))
            parsed_links.append(Link(label=label, url=url_str))
    cv.contact.links = parsed_links

    current_section = "intro"
    sections: dict[str, list[str]] = {k: [] for k in section_patterns}
    sections["intro"] = []

    for line in lines[idx:]:
        clean_hdr = re.sub(r"^[#=-]+\s*", "", line).strip(": ").lower()
        matched_section = None
        for sec, pat in section_patterns.items():
            if pat.match(clean_hdr) and len(clean_hdr) < 30:
                matched_section = sec
                break
        if matched_section:
            current_section = matched_section
        else:
            sections.setdefault(current_section, []).append(line)

    # Summary
    if sections.get("summary"):
        cv.summary = " ".join(sections["summary"])

    # Experience
    exp_lines = sections.get("experience", [])
    current_exp: Experience | None = None
    bullet_re = re.compile(r"^[-*•+–—]\s*(.+)$")

    for l in exp_lines:
        bm = bullet_re.match(l)
        if bm:
            if current_exp is None:
                current_exp = Experience(title="Experience", org="Company")
                cv.experience.append(current_exp)
            current_exp.bullets.append(bm.group(1).strip())
        elif current_exp is not None and _looks_like_bullet_sentence(l):
            current_exp.bullets.append(l)
        else:
            title, org, dates = _split_role_header(l)
            current_exp = Experience(title=title, org=org, dates=dates)
            cv.experience.append(current_exp)

    # Projects
    proj_lines = sections.get("projects", [])
    current_proj: Project | None = None
    for l in proj_lines:
        bm = bullet_re.match(l)
        if bm:
            if current_proj is None:
                current_proj = Project(name="Project")
                cv.projects.append(current_proj)
            current_proj.bullets.append(bm.group(1).strip())
        elif current_proj is not None and _looks_like_bullet_sentence(l):
            current_proj.bullets.append(l)
        else:
            current_proj = Project(name=l)
            cv.projects.append(current_proj)

    # Education
    edu_lines = sections.get("education", [])
    current_edu: Education | None = None
    for l in edu_lines:
        bm = bullet_re.match(l)
        if bm and current_edu:
            current_edu.details.append(bm.group(1).strip())
        else:
            current_edu = Education(degree=l)
            cv.education.append(current_edu)

    # Skills
    skills_lines = sections.get("skills", [])
    grouped_skills: dict[str, list[str]] = {}
    for l in skills_lines:
        cat = "Technical Skills"
        body = l
        if ":" in l:
            maybe_cat, rest = l.split(":", 1)
            if 1 <= len(maybe_cat.strip()) <= 30 and rest.strip():
                cat = maybe_cat.strip()
                body = rest
        items = [s.strip() for s in re.split(r"[,;|•·]\s*", body) if s.strip()]
        if items:
            grouped_skills.setdefault(cat, []).extend(items)
    if grouped_skills:
        cv.skills = grouped_skills

    warnings.append("Parsed using deterministic fallback parser.")
    return cv, warnings


_LAZY_EXPORTS = {"compile_main_cv": "cv_tailor.main_cv_pub"}


def __getattr__(name: str) -> Any:
    """Keep the historical ``cv_tailor.xyz.compile_main_cv`` import path working.

    Publication was extracted to :mod:`cv_tailor.main_cv_pub`; resolving it lazily keeps
    importing ``cv_tailor.xyz`` free of the docx/jinja2 renderer dependencies.
    """
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
