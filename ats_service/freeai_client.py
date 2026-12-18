"""Isolated FreeAI client with 1-month expiry kill-switch and deterministic fallbacks.

ADR 0005 compliant: ZERO ``job_hunter`` imports and ZERO legacy repo env vars.
Reads ONLY ``ATS_FREEAI_*`` environment variables.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

__all__ = [
    "DEFAULT_FREEAI_BASE_URL",
    "DEFAULT_FREEAI_MODEL",
    "MAX_FREEAI_EXPIRES_AT",
    "SKILL_GROUP_HINTS",
    "clean_target_role",
    "format_xyz_deterministic",
    "format_xyz_with_freeai",
    "is_freeai_enabled",
    "place_skills_deterministic",
    "place_skills_with_freeai",
    "refine_target_role_with_freeai",
    "strip_pii_and_control",
    "verify_xyz_rewrite",
]

# ---------------------------------------------------------------------------
# Strict Config & 1-Month Expiry Kill-Switch
# ---------------------------------------------------------------------------

DEFAULT_FREEAI_BASE_URL = "https://www.freeai.com/api/v1"
DEFAULT_FREEAI_MODEL = "auto/coding:free"
MAX_FREEAI_EXPIRES_AT = datetime(2027, 1, 18, 0, 0, 0, tzinfo=timezone.utc)

_CONNECT_TIMEOUT_S = 1.0
_READ_TIMEOUT_S = 3.5
_WRITE_TIMEOUT_S = 2.0
_POOL_TIMEOUT_S = 1.0
_MAX_RESPONSE_BYTES = 32 * 1024  # 32 KiB
_SEM_ACQUIRE_TIMEOUT_S = 0.1  # 100ms

_FREEAI_SEM = asyncio.Semaphore(2)

_MAX_SKILLS_TO_PLACE = 8
_MAX_CATEGORY_LEN = 32
_MAX_XYZ_LEN = 280
_MAX_ROLE_LEN = 80

# ---------------------------------------------------------------------------
# PII & Control-Char Stripping
# ---------------------------------------------------------------------------

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]\d{3,4}[\s.-]\d{3,4}(?!\w)"
)
_WS_RE = re.compile(r"\s+")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


def strip_pii_and_control(text: str) -> str:
    """Strip emails, phone numbers, and ASCII control characters before outbound calls."""
    if not text:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub(" ", str(text))
    cleaned = _EMAIL_RE.sub("", cleaned)
    cleaned = _PHONE_RE.sub("", cleaned)
    return cleaned.strip()


def _parse_expires_at(raw: str | None) -> datetime | None:
    """Parse ATS_FREEAI_EXPIRES_AT, rejecting invalid or naive timestamps, clamped to ceiling."""
    if raw is None or not raw.strip():
        return MAX_FREEAI_EXPIRES_AT
    text = raw.strip()
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    # Reject naive timestamps (no timezone info / offset)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    parsed_utc = parsed.astimezone(timezone.utc)
    return min(parsed_utc, MAX_FREEAI_EXPIRES_AT)


def _get_freeai_config() -> dict[str, Any]:
    base_url = (os.environ.get("ATS_FREEAI_BASE_URL") or DEFAULT_FREEAI_BASE_URL).strip().rstrip("/")
    parsed_url = urlparse(base_url)
    if parsed_url.scheme not in ("https", "http") or not parsed_url.netloc:
        base_url = ""
    api_key = (os.environ.get("ATS_FREEAI_API_KEY") or "").strip()
    model = (os.environ.get("ATS_FREEAI_MODEL") or DEFAULT_FREEAI_MODEL).strip() or DEFAULT_FREEAI_MODEL
    expires_at = _parse_expires_at(os.environ.get("ATS_FREEAI_EXPIRES_AT"))
    return {
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "expires_at": expires_at,
    }


def is_freeai_enabled(now: datetime | None = None) -> bool:
    """Return True iff API key is set, base URL is valid, and UTC now < expires_at."""
    cfg = _get_freeai_config()
    if not cfg["api_key"] or not cfg["base_url"] or cfg["expires_at"] is None:
        return False
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        return False
    return current.astimezone(timezone.utc) < cfg["expires_at"]


async def _call_freeai_json(
    system_prompt: str,
    user_payload: dict[str, Any],
    *,
    max_tokens: int = 320,
) -> dict[str, Any] | None:
    """Call FreeAI chat completions with strict timeouts, 32 KiB cap, 0 retries, no tools."""
    if not is_freeai_enabled():
        return None
    cfg = _get_freeai_config()

    try:
        await asyncio.wait_for(_FREEAI_SEM.acquire(), timeout=_SEM_ACQUIRE_TIMEOUT_S)
    except (asyncio.TimeoutError, TimeoutError):
        return None

    try:
        url = f"{cfg['base_url']}/chat/completions"
        body = {
            "model": cfg["model"],
            "temperature": 0.0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
        }
        headers = {
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        timeout = httpx.Timeout(
            connect=_CONNECT_TIMEOUT_S,
            read=_READ_TIMEOUT_S,
            write=_WRITE_TIMEOUT_S,
            pool=_POOL_TIMEOUT_S,
        )
        transport = httpx.AsyncHTTPTransport(retries=0)
        async with httpx.AsyncClient(timeout=timeout, transport=transport, follow_redirects=False) as client:
            async with client.stream("POST", url, headers=headers, json=body) as resp:
                if resp.status_code != 200:
                    return None
                content_length = resp.headers.get("content-length")
                if content_length is not None:
                    try:
                        if int(content_length) > _MAX_RESPONSE_BYTES:
                            return None
                    except ValueError:
                        return None
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > _MAX_RESPONSE_BYTES:
                        return None
                    chunks.append(chunk)
        raw_bytes = b"".join(chunks)
        data = json.loads(raw_bytes.decode("utf-8", errors="strict"))
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or not content.strip():
            return None
        cleaned = _CODE_FENCE_RE.sub("", content.strip()).strip()
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None
    finally:
        _FREEAI_SEM.release()


# ---------------------------------------------------------------------------
# 2. Clean Target Role & Seniority-Agnostic Headline Alignment
# ---------------------------------------------------------------------------

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "]+"
)
_TITLE_LABEL_RE = re.compile(
    r"^(?:[#*>\-•·\s]*)(?:job\s+title|role\s+title|title|role|position)\s*[:\-–—]\s*(.+)$",
    re.I,
)
_HIRING_BANNER_RE = re.compile(
    r"^(?:we['’]?re\s+hiring|we\s+are\s+hiring|now\s+hiring|hiring\s+now|hiring|job\s+alert|open\s+role|vacancy)\b[\s:!\-–—|]*",
    re.I,
)
_JOIN_COMPANY_RE = re.compile(
    r"(?:\s*[–—\-|•·,]\s*|\s+)(?:join\s+(?:us\s+at\s+|the\s+team\s+at\s+)?|at\s+|@\s*)[A-Z0-9][^|\n]{1,60}!?$",
    re.I,
)
_TRAILING_META_RE = re.compile(
    r"\s*(?:\((?:remote|hybrid|on[\s-]?site|full[\s-]?time|part[\s-]?time|contract|f/m/d|m/f/d|m/w/d|all\s+genders|[^)]{1,35})\))\s*$",
    re.I,
)
_PURE_FLUFF_SEGMENT_RE = re.compile(
    r"^(?:we['’]?re\s+hiring|we\s+are\s+hiring|now\s+hiring|hiring|join\s+.+|remote|hybrid|on[\s-]?site|"
    r"full[\s-]?time|part[\s-]?time|contract|urgent|immediate\s+start|apply\s+now|job\s+description|"
    r"about\s+(?:us|the\s+role|the\s+company|the\s+team)|overview|company\s+overview|who\s+we\s+are)"
    r"[\s!?.:]*$",
    re.I,
)
_ROLE_KEYWORD_RE = re.compile(
    r"\b(?:engineer|developer|architect|scientist|analyst|manager|director|lead|principal|staff|"
    r"designer|researcher|specialist|consultant|administrator|coordinator|intern|trainee|"
    r"devops|sre|qa|tester|product|program|project|data|ml|ai|llm|nlp|backend|frontend|"
    r"fullstack|full-stack|software|systems|security|cloud|platform|mobile|ios|android|"
    r"automation|robotics|embedded|firmware|infrastructure|solutions|support|operations)"
    r"\b",
    re.I,
)
_SENIORITY_TOKEN_RE = re.compile(
    r"\b(?:junior|jr\.?|mid(?:\s*-\s*level)?|middle|senior|sr\.?|staff|principal|lead|"
    r"head\s+of|head|chief|associate|entry(?:\s*-\s*level)?|intern|trainee|graduate|"
    r"level\s*[1-9]|l[1-9]|i{1,3}|iv|v)\b",
    re.I,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9+#]+")


def _clean_role_candidate(raw: str) -> str:
    """Clean hiring banners, company suffixes, pipes, emojis, and noise from a role line."""
    if not raw:
        return ""
    text = _CONTROL_CHARS_RE.sub(" ", raw)
    text = _EMOJI_RE.sub(" ", text)
    text = re.sub(r"^[#*>\-•·\s]+", "", text).strip()
    if not text:
        return ""

    # Split pipe/bullet-delimited headers like "We're Hiring | AI Engineer – Join Engosoft!"
    segments = [seg.strip() for seg in re.split(r"\s*[|•·]\s*", text) if seg.strip()]
    cleaned_segments: list[str] = []
    for seg in segments:
        s = _HIRING_BANNER_RE.sub("", seg).strip(" -–—:!,")
        if not s or _PURE_FLUFF_SEGMENT_RE.match(s):
            continue
        s = _JOIN_COMPANY_RE.sub("", s).strip(" -–—:!,")
        s = _TRAILING_META_RE.sub("", s).strip(" -–—:!,")
        # Also strip trailing " - Remote" / " – Full-Time"
        s = re.sub(
            r"\s*[–—\-]\s*(?:remote|hybrid|on[\s-]?site|full[\s-]?time|part[\s-]?time|contract)\b.*$",
            "",
            s,
            flags=re.I,
        ).strip(" -–—:!,")
        s = _WS_RE.sub(" ", s).strip()
        if not s or _PURE_FLUFF_SEGMENT_RE.match(s):
            continue
        cleaned_segments.append(s)

    if not cleaned_segments:
        return ""

    # Prefer first segment containing a role keyword; else first clean segment
    chosen = next((s for s in cleaned_segments if _ROLE_KEYWORD_RE.search(s)), cleaned_segments[0])
    if len(chosen) > _MAX_ROLE_LEN:
        return ""
    return chosen


def _normalize_role_core(text: str) -> list[str]:
    """Return lowercase core role tokens with seniority modifiers removed."""
    cleaned = _EMOJI_RE.sub(" ", text or "").lower()
    cleaned = cleaned.replace("full-stack", "fullstack").replace("full stack", "fullstack")
    cleaned = cleaned.replace("back-end", "backend").replace("front-end", "frontend")
    cleaned = _SENIORITY_TOKEN_RE.sub(" ", cleaned)
    tokens = [t for t in _NON_ALNUM_RE.split(cleaned) if t]
    return tokens


def _check_headline_alignment(role: str, cv_headline: str) -> tuple[bool, str]:
    """Check seniority-agnostic alignment between target role and CV headline."""
    if not role:
        return False, ""
    role_tokens = _normalize_role_core(role)
    headline_tokens = _normalize_role_core(cv_headline)
    if not role_tokens:
        return False, ""
    if not headline_tokens:
        return False, role

    role_str = " ".join(role_tokens)
    headline_str = " ".join(headline_tokens)
    if role_str in headline_str or headline_str in role_str:
        return True, ""

    overlap = sum(1 for tok in role_tokens if tok in set(headline_tokens))
    if overlap / len(role_tokens) >= 0.8:
        return True, ""
    return False, role


def clean_target_role(jd_text: str, cv_headline: str = "") -> dict[str, Any]:
    """Deterministically extract a clean target role and check seniority-agnostic alignment."""
    lines = [ln.strip() for ln in (jd_text or "").splitlines() if ln.strip()]
    role = ""

    # Pass 1: scan past line 14 (up to line 80) for explicit Role:/Title:/Position: labels
    for line in lines[:80]:
        m = _TITLE_LABEL_RE.match(line)
        if m:
            cand = _clean_role_candidate(m.group(1))
            if cand:
                role = cand
                break

    # Pass 2: inspect top lines for a clean role title
    if not role:
        fallback_cand = ""
        for line in lines[:20]:
            if _PURE_FLUFF_SEGMENT_RE.match(line):
                continue
            cand = _clean_role_candidate(line)
            if not cand:
                continue
            if _ROLE_KEYWORD_RE.search(cand):
                role = cand
                break
            if not fallback_cand and len(cand.split()) <= 8:
                fallback_cand = cand
        if not role:
            role = fallback_cand

    aligned, suggested_headline = _check_headline_alignment(role, cv_headline)
    return {
        "role": role,
        "aligned": aligned,
        "suggested_headline": suggested_headline,
        "source": "deterministic",
    }


def _is_role_grounded_in_jd(role: str, jd_text: str) -> bool:
    """Verify that every meaningful token in the LLM-refined role appears in the JD."""
    if not role or len(role) > _MAX_ROLE_LEN:
        return False
    jd_low = _EMOJI_RE.sub(" ", jd_text or "").lower()
    jd_tokens = set(_NON_ALNUM_RE.split(jd_low))
    role_tokens = [t for t in _NON_ALNUM_RE.split(role.lower()) if t and t not in {"and", "of", "for", "in", "the"}]
    if not role_tokens:
        return False
    return all(tok in jd_tokens or tok in jd_low for tok in role_tokens)


async def refine_target_role_with_freeai(jd_text: str, cv_headline: str = "") -> dict[str, Any]:
    """Extract target role with FreeAI refinement (closed JSON schema + JD grounding) and instant fallback."""
    det = clean_target_role(jd_text, cv_headline)
    if not jd_text or not jd_text.strip() or not is_freeai_enabled():
        return det

    sanitized_jd = strip_pii_and_control(jd_text)[:2500]
    sanitized_headline = strip_pii_and_control(cv_headline)[:160]
    system_prompt = (
        "Extract the clean target job title from the job description. "
        "Strip emojis, hiring banners (e.g. We're Hiring), company names, and location tags. "
        "Return ONLY valid JSON matching schema: {\"role\": \"<exact clean job title from JD>\"}. "
        "Do not invent words not present in the JD."
    )
    resp = await _call_freeai_json(
        system_prompt,
        {
            "jd_excerpt": sanitized_jd,
            "cv_headline": sanitized_headline,
            "deterministic_candidate": det["role"],
        },
        max_tokens=120,
    )
    if not resp or not isinstance(resp.get("role"), str):
        return det

    refined = _clean_role_candidate(resp["role"])
    if not refined or not _is_role_grounded_in_jd(refined, jd_text):
        return det

    aligned, suggested_headline = _check_headline_alignment(refined, cv_headline)
    return {
        "role": refined,
        "aligned": aligned,
        "suggested_headline": suggested_headline,
        "source": "freeai",
    }


# ---------------------------------------------------------------------------
# 3. Categorized Skill Router
# ---------------------------------------------------------------------------

SKILL_GROUP_HINTS: dict[str, frozenset[str]] = {
    "Languages": frozenset({
        "python", "typescript", "javascript", "java", "go", "golang", "rust", "c", "c++", "c#",
        "sql", "kotlin", "swift", "ruby", "php", "scala", "r", "bash", "shell", "powershell",
        "dart", "elixir", "perl", "matlab", "julia",
    }),
    "AI & ML": frozenset({
        "pytorch", "tensorflow", "scikit-learn", "sklearn", "langchain", "langgraph", "llamaindex",
        "hugging face", "huggingface", "transformers", "openai", "anthropic", "llm", "llms",
        "rag", "fine-tuning", "finetuning", "vllm", "ollama", "embeddings", "nlp", "computer vision",
        "xgboost", "lightgbm", "keras", "mlops", "mlflow", "weights & biases", "wandb",
        "prompt engineering", "ai agents", "agents", "mcp", "vector search",
    }),
    "Workflow Automation": frozenset({
        "n8n", "make", "make.com", "zapier", "integromat", "power automate", "airflow",
        "apache airflow", "prefect", "dagster", "temporal", "celery", "activepieces",
        "pipedream", "ifttt", "rpa", "uipath", "workato",
    }),
    "Backend & APIs": frozenset({
        "fastapi", "django", "flask", "node.js", "nodejs", "express", "nestjs", "spring boot",
        "spring", "graphql", "rest", "rest api", "grpc", "microservices", "pydantic",
        "sqlalchemy", "prisma", "rails", "laravel", "asp.net", "websockets", "uvicorn", "gunicorn",
    }),
    "Frontend": frozenset({
        "react", "next.js", "nextjs", "vue", "vue.js", "angular", "svelte", "tailwind",
        "tailwindcss", "html", "html5", "css", "css3", "vite", "webpack", "redux", "zustand",
        "sass", "storybook",
    }),
    "Data & Databases": frozenset({
        "postgresql", "postgres", "mysql", "mariadb", "mongodb", "redis", "elasticsearch",
        "opensearch", "snowflake", "bigquery", "spark", "pyspark", "kafka", "dbt", "pgvector",
        "pinecone", "qdrant", "weaviate", "milvus", "chroma", "chromadb", "clickhouse",
        "sqlite", "dynamodb", "cassandra", "pandas", "numpy", "polars",
    }),
    "Cloud & DevOps": frozenset({
        "aws", "gcp", "google cloud", "azure", "docker", "kubernetes", "k8s", "terraform",
        "ci/cd", "github actions", "gitlab ci", "jenkins", "linux", "nginx", "helm",
        "ansible", "prometheus", "grafana", "datadog", "vercel", "cloudflare", "pulumi",
    }),
    "Testing & QA": frozenset({
        "pytest", "jest", "playwright", "cypress", "selenium", "junit", "vitest",
        "postman", "k6", "locust", "unittest", "tdd", "e2e testing",
    }),
    "Product & Tools": frozenset({
        "git", "github", "gitlab", "jira", "figma", "notion", "linear", "slack",
        "confluence", "tableau", "power bi", "looker", "excel", "amplitude", "mixpanel",
    }),
}

_CATEGORY_KEYWORDS: dict[str, frozenset[str]] = {
    "Languages": frozenset({"language", "languages", "programming", "coding"}),
    "AI & ML": frozenset({"ai", "ml", "machine", "learning", "genai", "llm", "nlp", "deep"}),
    "Workflow Automation": frozenset({"automation", "workflow", "workflows", "orchestration", "nocode", "lowcode"}),
    "Backend & APIs": frozenset({"backend", "back", "api", "apis", "server", "framework", "frameworks", "web"}),
    "Frontend": frozenset({"frontend", "front", "ui", "client", "web"}),
    "Data & Databases": frozenset({"data", "database", "databases", "storage", "vector", "analytics"}),
    "Cloud & DevOps": frozenset({"cloud", "devops", "infra", "infrastructure", "platform", "deployment", "sre"}),
    "Testing & QA": frozenset({"test", "testing", "qa", "quality"}),
    "Product & Tools": frozenset({"tool", "tools", "product", "bi", "collaboration"}),
}


def _normalize_skill_key(skill: str) -> str:
    return _WS_RE.sub(" ", (skill or "").strip().lower())


def _hint_bucket_for_skill(skill: str) -> str | None:
    low = _normalize_skill_key(skill)
    if not low:
        return None
    for bucket, hints in SKILL_GROUP_HINTS.items():
        if low in hints:
            return bucket
    # Sub-token match for compound names like "n8n workflows" or "AWS Lambda"
    tokens = [t for t in _NON_ALNUM_RE.split(low) if len(t) >= 2]
    for bucket, hints in SKILL_GROUP_HINTS.items():
        for tok in tokens:
            if tok in hints:
                return bucket
    return None


def _sanitize_category_name(name: str) -> str:
    cleaned = _WS_RE.sub(" ", _CONTROL_CHARS_RE.sub(" ", (name or ""))).strip(" -–—:|")
    if len(cleaned) > _MAX_CATEGORY_LEN:
        cleaned = cleaned[:_MAX_CATEGORY_LEN].rsplit(" ", 1)[0].strip() or cleaned[:_MAX_CATEGORY_LEN]
    return cleaned


def _normalize_existing_groups(existing_groups: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for grp in existing_groups or []:
        if not isinstance(grp, dict):
            continue
        cat = _sanitize_category_name(str(grp.get("category") or ""))
        if not cat:
            continue
        raw_items = grp.get("items") or []
        items = [str(it).strip() for it in raw_items if str(it).strip()]
        normalized.append({"category": cat, "items": items})
    return normalized


def place_skills_deterministic(
    skills: list[str],
    existing_groups: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Deterministically route up to 8 skills into best existing group or a clean new category."""
    deduped: list[str] = []
    seen: set[str] = set()
    for raw in skills or []:
        s = _WS_RE.sub(" ", _CONTROL_CHARS_RE.sub(" ", str(raw or ""))).strip()
        if not s:
            continue
        key = s.lower()
        if key not in seen:
            seen.add(key)
            deduped.append(s)
        if len(deduped) >= _MAX_SKILLS_TO_PLACE:
            break

    groups = _normalize_existing_groups(existing_groups)
    placements: list[dict[str, Any]] = []

    for skill in deduped:
        skill_low = skill.lower()
        # 1. Exact item match in an existing group
        exact_cat = None
        for grp in groups:
            if any(it.lower() == skill_low for it in grp["items"]):
                exact_cat = grp["category"]
                break
        if exact_cat:
            placements.append({"skill": skill, "category": exact_cat, "is_new_category": False})
            continue

        # 2. Match via SKILL_GROUP_HINTS + semantic overlap with existing_groups
        bucket = _hint_bucket_for_skill(skill)
        best_cat = ""
        best_score = 0.0
        if bucket and groups:
            bucket_kws = _CATEGORY_KEYWORDS.get(bucket, frozenset())
            bucket_hints = SKILL_GROUP_HINTS.get(bucket, frozenset())
            for grp in groups:
                cat_tokens = set(_NON_ALNUM_RE.split(grp["category"].lower()))
                score = 0.0
                if grp["category"].lower() == bucket.lower():
                    score += 5.0
                if cat_tokens & bucket_kws:
                    score += 2.5
                item_hits = sum(1 for it in grp["items"] if _normalize_skill_key(it) in bucket_hints or _hint_bucket_for_skill(it) == bucket)
                if item_hits > 0:
                    score += min(3.0, float(item_hits) * 1.5)
                if score > best_score:
                    best_score = score
                    best_cat = grp["category"]

        if best_cat and best_score >= 2.0:
            placements.append({"skill": skill, "category": best_cat, "is_new_category": False})
        else:
            new_cat = _sanitize_category_name(bucket or "Additional Skills")
            existing_match = next((g["category"] for g in groups if g["category"].lower() == new_cat.lower()), None)
            if existing_match:
                placements.append({"skill": skill, "category": existing_match, "is_new_category": False})
            else:
                placements.append({"skill": skill, "category": new_cat, "is_new_category": True})

    return {"placements": placements, "source": "deterministic"}


async def place_skills_with_freeai(
    skills: list[str],
    existing_groups: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Route up to 8 skills into existing or clean new categories via FreeAI with deterministic fallback."""
    det = place_skills_deterministic(skills, existing_groups)
    if not det["placements"] or not is_freeai_enabled():
        return det

    target_skills = [p["skill"] for p in det["placements"]]
    groups = _normalize_existing_groups(existing_groups)
    existing_by_low = {g["category"].lower(): g["category"] for g in groups}

    system_prompt = (
        "Route each skill into the best matching existing CV skill category, or create a concise new category "
        "(<= 32 chars, e.g. 'Workflow Automation' for n8n/Make) only when no existing category fits. "
        "Return ONLY valid JSON matching schema: "
        "{\"placements\": [{\"skill\": \"...\", \"category\": \"...\", \"is_new_category\": false}]}."
    )
    payload = {
        "skills": [strip_pii_and_control(s) for s in target_skills],
        "existing_groups": [
            {
                "category": strip_pii_and_control(g["category"]),
                "items": [strip_pii_and_control(it) for it in g["items"][:12]],
            }
            for g in groups[:12]
        ],
    }
    resp = await _call_freeai_json(system_prompt, payload, max_tokens=360)
    if not resp or not isinstance(resp.get("placements"), list):
        return det

    by_skill: dict[str, dict[str, Any]] = {}
    for entry in resp["placements"]:
        if not isinstance(entry, dict):
            return det
        sk = str(entry.get("skill") or "").strip()
        cat = _sanitize_category_name(str(entry.get("category") or ""))
        if not sk or not cat or len(cat) > _MAX_CATEGORY_LEN:
            return det
        by_skill[sk.lower()] = {"category": cat}

    validated: list[dict[str, Any]] = []
    for orig_skill in target_skills:
        match = by_skill.get(orig_skill.lower())
        if not match:
            return det
        cat = match["category"]
        canon = existing_by_low.get(cat.lower())
        if canon is not None:
            validated.append({"skill": orig_skill, "category": canon, "is_new_category": False})
        else:
            validated.append({"skill": orig_skill, "category": cat, "is_new_category": True})

    return {"placements": validated, "source": "freeai"}


# ---------------------------------------------------------------------------
# 4. LLM Google XYZ Formatter + Inline Verifier
# ---------------------------------------------------------------------------

_PLACEHOLDER_RE = re.compile(
    r"(?:"
    r"\[(?:xx%?|x%?|tbd|metric|number|n%?|insert[^\]]*|your[^\]]*|placeholder)\]"
    r"|\{\{[^}]+\}\}"
    r"|\bxx%\b"
    r"|\btbd\b"
    r")",
    re.I,
)
_METRIC_TOKEN_RE = re.compile(
    r"(?P<prefix>[$€£])?"
    r"(?P<num>\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<suffix>\s*(?:%|x\b|k\b|m\b|b\b|\+))?",
    re.I,
)
_INFLATION_TERMS: tuple[str, ...] = (
    "principal",
    "staff",
    "director",
    "vice president",
    "vp",
    "cto",
    "ceo",
    "cfo",
    "chief",
    "head of",
    "architect",
    "architected",
    "spearheaded",
    "company-wide",
    "enterprise-wide",
    "org-wide",
    "organization-wide",
    "global",
    "globally",
    "solely",
    "single-handedly",
    "founded",
    "pioneered",
    "executive",
)
_INFLATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (term, re.compile(rf"\b{re.escape(term)}\b", re.I)) for term in _INFLATION_TERMS
)


def _has_placeholder(text: str) -> bool:
    return bool(_PLACEHOLDER_RE.search(text or ""))


def _extract_metric_signatures(text: str) -> set[tuple[str, str, str]]:
    """Extract normalized (currency_prefix, number_no_commas, unit_suffix) tuples."""
    sigs: set[tuple[str, str, str]] = set()
    for m in _METRIC_TOKEN_RE.finditer(text or ""):
        prefix = (m.group("prefix") or "").strip()
        num = (m.group("num") or "").replace(",", "").strip()
        suffix = _WS_RE.sub("", (m.group("suffix") or "").lower())
        if not num:
            continue
        sigs.add((prefix, num, suffix))
        # If "40 percent" appears in text, also allow (prefix, "40", "%")
        tail = (text or "")[m.end() : m.end() + 12].lstrip().lower()
        if not suffix and tail.startswith("percent"):
            sigs.add((prefix, num, "%"))
    return sigs


def verify_xyz_rewrite(
    source_bullet: str,
    x: str,
    y: str,
    z: str,
    candidate: str,
) -> tuple[bool, str]:
    """Verify candidate XYZ bullet: <=280 chars, no placeholders, grounded metrics, no scope inflation."""
    cand = _WS_RE.sub(" ", _CONTROL_CHARS_RE.sub(" ", candidate or "")).strip()
    if not cand:
        return False, "empty_candidate"
    if len(cand) > _MAX_XYZ_LEN:
        return False, "exceeds_max_length"
    if _has_placeholder(cand):
        return False, "placeholder_detected"

    allowed_text = " ".join(part for part in (source_bullet, x, y, z) if part)
    allowed_sigs = _extract_metric_signatures(allowed_text)
    allowed_nums = {num for _, num, _ in allowed_sigs}

    cand_sigs = _extract_metric_signatures(cand)
    for prefix, num, suffix in cand_sigs:
        if (prefix, num, suffix) in allowed_sigs:
            continue
        # Allow bare number if the same number existed with a suffix/prefix in allowed text
        if not prefix and not suffix and num in allowed_nums:
            continue
        return False, f"ungrounded_metric:{prefix}{num}{suffix}"

    for term, pattern in _INFLATION_PATTERNS:
        if pattern.search(cand) and not pattern.search(allowed_text):
            return False, f"scope_inflation:{term}"

    return True, "ok"


def format_xyz_deterministic(source_bullet: str, x: str, y: str, z: str) -> str:
    """Deterministic Google XYZ formatter (<= 280 chars, preserves grounded metrics)."""
    clean_x = _WS_RE.sub(" ", (x or "").strip().lstrip("-•* ")).rstrip(".;")
    clean_y = _WS_RE.sub(" ", (y or "").strip().lstrip("-•* ")).rstrip(".;")
    clean_z = _WS_RE.sub(" ", (z or "").strip().lstrip("-•* ")).rstrip(".;")
    clean_src = _WS_RE.sub(" ", (source_bullet or "").strip().lstrip("-•* ")).rstrip(".;")

    if not clean_x:
        clean_x = clean_src
    if not clean_x:
        return ""

    parts = [clean_x]
    if clean_y:
        if re.match(r"^(?:measured\s+by|achieving|resulting\s+in|reducing|cutting|increasing|improving|saving|growing)\b", clean_y, re.I):
            parts.append(f", {clean_y}")
        else:
            parts.append(f", measured by {clean_y}")
    if clean_z:
        if re.match(r"^(?:by|using|via|through|with)\b", clean_z, re.I):
            parts.append(f", {clean_z}")
        else:
            parts.append(f", by {clean_z}")

    bullet = "".join(parts).strip()
    if bullet and bullet[0].islower():
        bullet = bullet[0].upper() + bullet[1:]
    if len(bullet) > _MAX_XYZ_LEN - 1:
        bullet = bullet[: _MAX_XYZ_LEN - 1].rsplit(" ", 1)[0].rstrip(",;:")
    if bullet and not bullet.endswith("."):
        bullet += "."
    return bullet


async def format_xyz_with_freeai(
    source_bullet: str,
    x: str,
    y: str,
    z: str,
) -> dict[str, Any]:
    """Format a Google XYZ CV bullet via FreeAI with strict inline verification and fallback."""
    for field_name, val in (("source_bullet", source_bullet), ("x", x), ("y", y), ("z", z)):
        if _has_placeholder(val):
            raise ValueError(f"Placeholder token rejected in {field_name}.")

    det_bullet = format_xyz_deterministic(source_bullet, x, y, z)
    det_ok, _ = verify_xyz_rewrite(source_bullet, x, y, z, det_bullet)
    det_result = {"bullet": det_bullet, "source": "deterministic", "verified": det_ok}

    if not is_freeai_enabled():
        return det_result

    # Send ONLY {source_bullet, x, y, z} — NO JD, NO PII
    payload = {
        "source_bullet": strip_pii_and_control(source_bullet)[:400],
        "x": strip_pii_and_control(x)[:200],
        "y": strip_pii_and_control(y)[:200],
        "z": strip_pii_and_control(z)[:200],
    }
    system_prompt = (
        "Rewrite the resume bullet in concise Google XYZ format (Accomplished X as measured by Y, by doing Z). "
        "Rules: <= 280 characters; single sentence; use ONLY numbers/metrics present in the input; "
        "do NOT add placeholders ([XX%], [TBD], [METRIC]); do NOT inflate seniority or scope. "
        "Return ONLY valid JSON matching schema: {\"bullet\": \"<rewritten bullet>\"}."
    )
    resp = await _call_freeai_json(system_prompt, payload, max_tokens=160)
    if not resp or not isinstance(resp.get("bullet"), str):
        return det_result

    candidate = _WS_RE.sub(" ", _CONTROL_CHARS_RE.sub(" ", resp["bullet"])).strip().lstrip("-•* ")
    ok, _reason = verify_xyz_rewrite(source_bullet, x, y, z, candidate)
    if not ok:
        return det_result

    return {"bullet": candidate, "source": "freeai", "verified": True}
