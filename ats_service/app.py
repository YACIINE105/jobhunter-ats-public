"""Standalone stateless FastAPI ATS checker service.

ADR 0005 compliant: imports ONLY from ``jh_core`` and ``cv_tailor`` (zero
``job_hunter`` imports). 100% deterministic (``use_llm=False``), bounded for
1 GB RAM Lightsail deployments.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from cv_tailor import ats_score
from cv_tailor.ats.profiles import load_profiles
from cv_tailor.format_checks import HEADINGS, check_formatting
from cv_tailor.jd_fallback import fallback_extract_jd
from cv_tailor.models import CVData, JDData, Report
from cv_tailor.parse_cv import ParsedCV, ParsedLink, count_glyph_corruption
from cv_tailor.textnorm import find_term, load_synonyms, normalize
from cv_tailor.xyz import fallback_extract_cv
from ats_service.cv_ast import MAX_PAYLOAD_BYTES, BuildPdfRequest, extract_cv_ast
from ats_service.cv_preview import bind_preview_metric_prompts, build_cv_preview
from ats_service.freeai_client import (
    clean_target_role,
    extract_xyz_batch_with_freeai,
    format_xyz_with_freeai,
    is_freeai_enabled,
    is_rejected_role_line,
    place_skills_with_freeai,
    refine_target_role_with_freeai,
    rewrite_xyz_batch_with_freeai,
    strip_pii_and_control,
)
from ats_service.pdf_builder import PdfBuildError, build_and_verify_pdf_sandboxed
from jh_core.file_sandbox import MAX_UPLOAD_BYTES, SandboxRejectionError, parse_cv_sandboxed
from jh_core.jobreality import detect_legitimacy_red_flags
from jh_core.posting_guard import sanitize_posting_text

# ---------------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------------

SERVICE_DIR = Path(__file__).resolve().parent
REPO_ROOT = SERVICE_DIR.parent
ATS_STATIC_DIR = SERVICE_DIR / "static"
ATS_HTML_PATH = ATS_STATIC_DIR / "ats.html"
WEB_STATIC_DIR = REPO_ROOT / "job_hunter" / "web" / "static"

MAX_TEXT_CHARS = 200_000
MAX_RATE_LIMIT_IPS = 5_000

_CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'"
)

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_METRIC_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*%|[$€£]\s*\d|\b\d+(?:\.\d+)?[xXkKmMbB]\b|\b\d{2,}\+?\b|\b\d+\s*(?:ms|s|sec|min|hr|hrs|hours|days|weeks|months|years|users|clients|engineers|teams|services|endpoints|pipelines|models|repos)\b)",
    re.I,
)
_RAW_BULLET_RE = re.compile(r"^\s*(?:[-*•●▪◦‣–—]|\d+[.)])\s+(.+)$")
_HEADING_SPLIT_RE = re.compile(r"\s*(?:,|&|/|\||·|\band\b)\s*", re.IGNORECASE)


def _heading_present(lines: list[str], names: list[str]) -> bool:
    for line in lines:
        if _RAW_BULLET_RE.match(line):
            continue
        n = normalize(line)
        if n in names or any(n.startswith(x) and len(n) <= len(x) + 12 for x in names):
            return True
        parts = _HEADING_SPLIT_RE.split(line)
        if len(parts) > 1:
            for part in parts:
                pn = normalize(part)
                if not pn:
                    continue
                if pn in names or any(pn.startswith(x) and len(pn) <= len(x) + 12 for x in names):
                    return True
    return False

# ---------------------------------------------------------------------------
# Rate limiter & concurrency guard
# ---------------------------------------------------------------------------


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


class SlidingWindowRateLimiter:
    """Bounded in-memory per-IP sliding-window rate limiter."""

    def __init__(
        self,
        per_minute: int = 10,
        per_hour: int = 60,
        max_ips: int = MAX_RATE_LIMIT_IPS,
    ) -> None:
        self.per_minute = per_minute
        self.per_hour = per_hour
        self.max_ips = max_ips
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune_bucket(self, bucket: deque[float], now: float) -> None:
        cutoff = now - 3600.0
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def check(self, ip: str, now: float | None = None) -> tuple[bool, int]:
        """Return ``(allowed, retry_after_seconds)``."""
        ts = time.monotonic() if now is None else now
        bucket = self._hits.get(ip)
        if bucket is None:
            if len(self._hits) >= self.max_ips:
                # Evict oldest tracked IPs first
                while len(self._hits) >= self.max_ips:
                    self._hits.popitem(last=False)
            bucket = deque()
            self._hits[ip] = bucket
        else:
            self._hits.move_to_end(ip)
            self._prune_bucket(bucket, ts)

        hour_count = len(bucket)
        if hour_count >= self.per_hour:
            retry = max(1, int(3600.0 - (ts - bucket[0])) + 1)
            return False, retry

        min_cutoff = ts - 60.0
        min_hits = [t for t in bucket if t > min_cutoff]
        if len(min_hits) >= self.per_minute:
            retry = max(1, int(60.0 - (ts - min_hits[0])) + 1)
            return False, retry

        bucket.append(ts)
        return True, 0

    def reset(self) -> None:
        self._hits.clear()


_RATE_LIMITER = SlidingWindowRateLimiter(
    per_minute=_env_int("ATS_RATE_LIMIT_PER_MIN", 10),
    per_hour=_env_int("ATS_RATE_LIMIT_PER_HOUR", 60),
    max_ips=MAX_RATE_LIMIT_IPS,
)
_PDF_EXPORT_RATE_LIMITER = SlidingWindowRateLimiter(
    per_minute=_env_int("ATS_PDF_RATE_LIMIT_PER_MIN", 5),
    per_hour=_env_int("ATS_PDF_RATE_LIMIT_PER_HOUR", 25),
    max_ips=MAX_RATE_LIMIT_IPS,
)
_AI_RATE_LIMITER = SlidingWindowRateLimiter(
    per_minute=_env_int("ATS_AI_RATE_LIMIT_PER_MIN", 8),
    per_hour=_env_int("ATS_AI_RATE_LIMIT_PER_HOUR", 40),
    max_ips=MAX_RATE_LIMIT_IPS,
)
_WORKER_SEM = asyncio.Semaphore(2)
_PARSE_SEMAPHORE = _WORKER_SEM
_WORKER_ACQUIRE_TIMEOUT_SECONDS = 2.0


class _WorkerBusyError(Exception):
    """Raised when the shared sandbox worker semaphore times out."""

# ---------------------------------------------------------------------------
# FastAPI app & middleware
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Standalone ATS Checker",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

if WEB_STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_STATIC_DIR)), name="static")
if ATS_STATIC_DIR.is_dir():
    app.mount("/ats-static", StaticFiles(directory=str(ATS_STATIC_DIR)), name="ats-static")


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        hops = [part.strip() for part in xff.split(",") if part.strip()]
        if hops:
            return hops[-1]
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


@app.middleware("http")
async def security_and_rate_limit_middleware(request: Request, call_next: Any):
    path = request.url.path
    if path.startswith("/api/"):
        allowed, retry_after = _RATE_LIMITER.check(_client_ip(request))
        if not allowed:
            response = JSONResponse(
                status_code=429,
                content={
                    "error": True,
                    "code": "ERR_RATE_LIMITED",
                    "message": "Rate limit exceeded. Please try again shortly.",
                },
                headers={"Retry-After": str(retry_after)},
            )
        else:
            response = await call_next(request)
    else:
        response = await call_next(request)

    response.headers["Content-Security-Policy"] = _CSP_HEADER
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(SandboxRejectionError)
async def sandbox_rejection_handler(_request: Request, exc: SandboxRejectionError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.http_status,
        content={"error": True, "code": exc.code, "message": exc.message},
    )


_PDF_BUILD_ERROR_MESSAGES: dict[str, str] = {
    "ERR_BUILD_TIMEOUT": "ATS PDF generation timed out. Please try again.",
    "ERR_BUILD_MEMORY": "ATS PDF generation exceeded memory limits.",
    "ERR_INVALID_INPUT": "Invalid input provided for ATS PDF generation.",
    "ERR_VALIDATION": "Invalid input provided for ATS PDF generation.",
    "ERR_BUILD_FAILED": "Unable to build and verify ATS PDF.",
}


@app.exception_handler(PdfBuildError)
async def pdf_build_error_handler(_request: Request, exc: PdfBuildError) -> JSONResponse:
    message = _PDF_BUILD_ERROR_MESSAGES.get(
        exc.code,
        "Unable to build and verify ATS PDF.",
    )
    return JSONResponse(
        status_code=exc.http_status,
        content={"error": True, "code": exc.code, "message": message},
    )


@app.exception_handler(_WorkerBusyError)
async def worker_busy_handler(_request: Request, _exc: _WorkerBusyError) -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={
            "error": True,
            "code": "ERR_WORKER_BUSY",
            "message": "Worker capacity reached. Please retry shortly.",
        },
        headers={"Retry-After": "5"},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={"error": "ERR_INTERNAL", "message": "Internal server error."},
        headers={"Cache-Control": "no-store"},
    )

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_parsed_cv_from_sandbox(res: dict[str, Any], filename: str) -> ParsedCV:
    fmt = res.get("formatting") or {}
    links: list[ParsedLink] = []
    for item in fmt.get("links") or []:
        if not (isinstance(item, dict) and item.get("url")):
            continue
        pl = ParsedLink(
            url=str(item.get("url", "")),
            anchor=str(item.get("anchor", "")),
            visible_as_url=bool(item.get("visible_as_url", True)),
        )
        if item.get("line_text"):
            setattr(pl, "line_text", str(item.get("line_text", "")))
        links.append(pl)
    return ParsedCV(
        text=str(res.get("raw_text", "")),
        links=links,
        source=filename or "upload",
        pages=int(res.get("pages", 1) or 1),
        images=int(res.get("images", 0) or 0),
        tables=int(res.get("tables", 0) or 0),
        multi_column=bool(res.get("multi_column", False)),
        cid_issues=int(res.get("cid_issues", 0) or 0),
        extractor=str(fmt.get("extractor", res.get("file_type", "sandbox"))),
    )


async def _load_cv_input(
    cv_file: UploadFile | None,
    cv_text: str | None,
) -> tuple[ParsedCV, str, tuple[str, ...], list[dict[str, Any]]]:
    """Parse either an uploaded CV file (sandboxed) or pasted text."""
    if cv_file is not None and (cv_file.filename or "").strip():
        raw_bytes = await cv_file.read(MAX_UPLOAD_BYTES + 1)
        try:
            await asyncio.wait_for(
                _WORKER_SEM.acquire(), timeout=_WORKER_ACQUIRE_TIMEOUT_SECONDS
            )
        except TimeoutError as exc:
            raise _WorkerBusyError() from exc
        try:
            sandbox_res = await asyncio.to_thread(
                parse_cv_sandboxed, raw_bytes, cv_file.filename or ""
            )
        finally:
            _WORKER_SEM.release()
        parsed = _build_parsed_cv_from_sandbox(sandbox_res, cv_file.filename or "upload")
        cv_guard = sanitize_posting_text(parsed.text)
        parsed.text = cv_guard.text
        pages_layout = list(sandbox_res.get("pages_layout") or [])
        return parsed, cv_guard.text, cv_guard.flags, pages_layout

    if cv_text is not None and cv_text.strip():
        if len(cv_text) > MAX_TEXT_CHARS:
            raise HTTPException(
                status_code=422,
                detail=f"cv_text exceeds the {MAX_TEXT_CHARS:,}-character limit.",
            )
        cv_guard = sanitize_posting_text(cv_text)
        if not cv_guard.text.strip():
            raise HTTPException(status_code=422, detail="CV text is empty after sanitization.")
        parsed = ParsedCV(
            text=cv_guard.text,
            source="pasted",
            pages=1,
            images=0,
            tables=0,
            multi_column=False,
            cid_issues=count_glyph_corruption(cv_guard.text),
            extractor="text",
        )
        return parsed, cv_guard.text, cv_guard.flags, []

    raise HTTPException(status_code=422, detail="Provide either cv_file or cv_text.")


def _display_name_map(jd: JDData) -> dict[str, str]:
    names: dict[str, str] = {}
    for pool in (jd.must_have, jd.certifications, jd.languages, jd.nice_to_have, jd.soft_skills):
        for item in pool or []:
            clean = str(item).strip()
            key = normalize(clean)
            if key and key not in names:
                names[key] = clean
    return names


def _build_full_tiers(jd: JDData, cv: CVData, report: Report) -> dict[str, dict[str, list[str]]]:
    tier_map = ats_score.classify_jd_requirement_tiers(jd)
    names = _display_name_map(jd)
    kw_status: dict[str, str] = {}
    for kw in report.keywords:
        key = normalize(kw.keyword)
        if key:
            kw_status[key] = kw.status
            names.setdefault(key, kw.keyword)

    cv_norm = normalize(cv.all_text())
    syn = load_synonyms()

    out: dict[str, dict[str, list[str]]] = {
        "critical": {"matched": [], "missing": []},
        "important": {"matched": [], "missing": []},
        "nice_to_have": {"matched": [], "missing": []},
    }
    for norm_key, tier in tier_map.items():
        bucket = out.get(tier)
        if bucket is None:
            continue
        label = names.get(norm_key, norm_key)
        status = kw_status.get(norm_key)
        if status is not None:
            matched = status in ("found", "partial")
        else:
            matched = bool(cv_norm and find_term(label, cv_norm, syn))
        bucket["matched" if matched else "missing"].append(label)
    return out


def _build_jd_tiers(jd: JDData) -> dict[str, list[str]]:
    tier_map = ats_score.classify_jd_requirement_tiers(jd)
    names = _display_name_map(jd)
    out: dict[str, list[str]] = {"critical": [], "important": [], "nice_to_have": []}
    for norm_key, tier in tier_map.items():
        if tier in out:
            out[tier].append(names.get(norm_key, norm_key))
    return out


def _collect_bullets(cv: CVData, raw_text: str) -> list[str]:
    bullets: list[str] = []
    for exp in cv.experience:
        bullets.extend(b.strip() for b in exp.bullets if b.strip())
    for proj in cv.projects:
        bullets.extend(b.strip() for b in proj.bullets if b.strip())
    if not bullets:
        for line in raw_text.splitlines():
            m = _RAW_BULLET_RE.match(line)
            if m:
                bullets.append(m.group(1).strip())
    return bullets


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
async def serve_index():
    if ATS_HTML_PATH.is_file():
        return FileResponse(str(ATS_HTML_PATH), media_type="text/html")
    return JSONResponse(
        status_code=404,
        content={"error": True, "code": "ERR_UI_NOT_FOUND", "message": "ATS UI asset not found."},
    )


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "mode": "standalone-ats",
        "llm_enabled": False,
        "freeai_enabled": is_freeai_enabled(),
        "jd_title": "",
        "headline_alignment": None,
    }


@app.post("/api/v1/check/full")
async def check_full(
    jd_text: Annotated[str, Form()],
    cv_file: Annotated[UploadFile | None, File()] = None,
    cv_text: Annotated[str | None, Form()] = None,
    title: Annotated[str, Form()] = "",
    company: Annotated[str, Form()] = "",
    ats_profile: Annotated[str, Form()] = "generic",
) -> dict[str, Any]:
    if not jd_text or not jd_text.strip():
        raise HTTPException(status_code=422, detail="jd_text is required.")
    if len(jd_text) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=422,
            detail=f"jd_text exceeds the {MAX_TEXT_CHARS:,}-character limit.",
        )

    parsed, clean_cv_text, _cv_flags, pages_layout = await _load_cv_input(cv_file, cv_text)
    jd_guard = sanitize_posting_text(jd_text)
    if not jd_guard.text.strip():
        raise HTTPException(status_code=422, detail="Job description is empty after sanitization.")

    cv_data, _cv_warnings = fallback_extract_cv(clean_cv_text, links=parsed.links)
    jd_data = fallback_extract_jd(jd_guard.text, title=title, company=company)
    role_info = clean_target_role(jd_guard.text, cv_data.headline or "")
    clean_jd_title = role_info["role"] or jd_data.title or title
    if clean_jd_title and (not jd_data.title or is_rejected_role_line(jd_data.title)):
        jd_data.title = clean_jd_title

    profiles = load_profiles()
    profile_key = (ats_profile or "generic").strip().lower()
    ats_obj = profiles.get(profile_key) or profiles.get("generic")

    report = ats_score.score(
        cv_data,
        jd_data,
        parsed,
        use_llm=False,
        ats=ats_obj,
        jd_text=jd_guard.text,
    )
    red_flags = detect_legitimacy_red_flags(
        jd_data.title or title,
        jd_guard.text,
        company=jd_data.company or company,
    )
    tiers = _build_full_tiers(jd_data, cv_data, report)
    matched_skills = [
        *tiers["critical"]["matched"],
        *tiers["important"]["matched"],
        *tiers["nice_to_have"]["matched"],
    ]
    missing_skills = [
        *tiers["critical"]["missing"],
        *tiers["important"]["missing"],
        *tiers["nice_to_have"]["missing"],
    ]
    cv_ast_payload: dict[str, Any] | None = None
    try:
        cv_ast_payload = extract_cv_ast(
            clean_cv_text,
            layout={"pages": pages_layout} if pages_layout else None,
            jd_missing_skills=missing_skills,
            links=parsed.links,
        )
    except Exception:
        cv_ast_payload = None
    cv_headline = ""
    if isinstance(cv_ast_payload, dict):
        cv_headline = str(((cv_ast_payload.get("ast") or {}).get("header") or {}).get("headline") or "")
    if cv_headline and cv_headline != (cv_data.headline or ""):
        role_info = clean_target_role(jd_guard.text, cv_headline)
        clean_jd_title = role_info["role"] or jd_data.title or title
    headline_alignment = {
        "aligned": bool(role_info["aligned"]),
        "suggested_headline": role_info["suggested_headline"],
        "source": role_info["source"],
    }
    cv_preview = build_cv_preview(
        clean_cv_text,
        matched_skills=matched_skills,
        missing_skills=missing_skills,
        target_title=clean_jd_title,
        formatting_issues=list(report.formatting_issues),
        pages_layout=pages_layout,
    )
    bind_preview_metric_prompts(cv_preview, cv_ast_payload)

    return {
        "overall_score": report.score,
        "lenses": {
            "parse": float(report.lenses.get("parse", 0.0)),
            "keyword": float(report.lenses.get("keyword", 0.0)),
            "evidence": float(report.lenses.get("evidence", 0.0)),
            "title": float(report.lenses.get("title", 0.0)),
            "qualifications": float(report.lenses.get("qualifications", 0.0)),
        },
        "knockouts": list(report.knockouts),
        "legitimacy": {
            "red_flags": red_flags,
            "prompt_injection_detected": bool(jd_guard.flags),
            "injection_patterns": list(jd_guard.flags),
        },
        "tiers": tiers,
        "diagnostics": {
            "pages": parsed.pages,
            "images": parsed.images,
            "tables": parsed.tables,
            "multi_column": parsed.multi_column,
            "cid_issues": parsed.cid_issues,
            "formatting_issues": list(report.formatting_issues),
        },
        "action_plan": list(report.top_fixes),
        "cv_preview": cv_preview,
        "cv_ast": cv_ast_payload,
        "ats_profile": report.ats_id,
        "jd_title": clean_jd_title,
        "headline_alignment": headline_alignment,
        "freeai_enabled": is_freeai_enabled(),
        "mode": "full",
    }


@app.post("/api/v1/check/jd")
async def check_jd(request: Request) -> dict[str, Any]:
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=422, detail="Invalid JSON payload.") from exc
        if not isinstance(body, dict):
            raise HTTPException(status_code=422, detail="JSON body must be an object.")
        jd_text = str(body.get("jd_text") or "")
        title = str(body.get("title") or "")
        company = str(body.get("company") or "")
    else:
        form = await request.form()
        jd_text = str(form.get("jd_text") or "")
        title = str(form.get("title") or "")
        company = str(form.get("company") or "")

    if not jd_text.strip():
        raise HTTPException(status_code=422, detail="jd_text is required.")
    if len(jd_text) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=422,
            detail=f"jd_text exceeds the {MAX_TEXT_CHARS:,}-character limit.",
        )

    jd_guard = sanitize_posting_text(jd_text)
    jd_data = fallback_extract_jd(jd_guard.text, title=title, company=company)
    red_flags = detect_legitimacy_red_flags(
        jd_data.title or title,
        jd_guard.text,
        company=jd_data.company or company,
    )
    tiers = _build_jd_tiers(jd_data)

    knockouts = {
        "min_years": jd_data.min_years,
        "education": jd_data.education_requirements or None,
        "work_authorization": jd_data.work_authorization or None,
        "certifications": list(jd_data.certifications),
        "languages": list(jd_data.languages),
    }
    summary_stats = {
        "total_requirements": (
            len(tiers["critical"]) + len(tiers["important"]) + len(tiers["nice_to_have"])
        ),
        "critical_count": len(tiers["critical"]),
        "important_count": len(tiers["important"]),
        "nice_to_have_count": len(tiers["nice_to_have"]),
        "responsibilities_count": len(jd_data.responsibilities),
        "word_count": len(jd_guard.text.split()),
        "red_flag_count": len(red_flags),
    }

    return {
        "title": jd_data.title,
        "company": jd_data.company,
        "legitimacy": {
            "red_flags": red_flags,
            "prompt_injection_detected": bool(jd_guard.flags),
            "injection_patterns": list(jd_guard.flags),
        },
        "tiers": tiers,
        "knockouts": knockouts,
        "summary_stats": summary_stats,
        "mode": "jd",
    }


@app.post("/api/v1/check/cv")
async def check_cv(
    cv_file: Annotated[UploadFile | None, File()] = None,
    cv_text: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    parsed, clean_cv_text, _cv_flags, pages_layout = await _load_cv_input(cv_file, cv_text)
    cv_data, _cv_warnings = fallback_extract_cv(clean_cv_text, links=parsed.links)
    formatting_issues = check_formatting(cv_data, parsed, None)

    short_lines = [ln.strip() for ln in parsed.text.splitlines() if 0 < len(ln.strip()) < 64]
    sections_found: list[str] = []
    sections_missing: list[str] = []
    for heading, aliases in HEADINGS.items():
        if _heading_present(short_lines, aliases):
            sections_found.append(heading)
        else:
            sections_missing.append(heading)

    bullets = _collect_bullets(cv_data, parsed.text)
    total_bullets = len(bullets)
    quantified_bullets = sum(1 for b in bullets if _METRIC_RE.search(b))
    ratio = round(quantified_bullets / total_bullets, 2) if total_bullets else 0.0

    has_email = bool(cv_data.contact.email)
    has_phone = bool(cv_data.contact.phone)
    links_count = len(cv_data.contact.links)

    # Deterministic readiness score (0..100)
    score_val = 100
    if parsed.multi_column:
        score_val -= 15
    if parsed.tables:
        score_val -= min(15, parsed.tables * 5)
    if parsed.images:
        score_val -= min(10, parsed.images * 3)
    if parsed.cid_issues:
        score_val -= min(20, parsed.cid_issues * 5)
    if parsed.pages > 2:
        score_val -= 10
    core_missing = [s for s in ("Experience", "Education", "Skills") if s in sections_missing]
    score_val -= len(core_missing) * 8
    if not has_email:
        score_val -= 10
    if total_bullets == 0:
        score_val -= 12
    elif ratio < 0.3:
        score_val -= 8
    readiness_score = max(0, min(100, score_val))

    action_plan: list[str] = list(formatting_issues)
    if not has_email:
        action_plan.append("Add a visible email address in the top contact header.")
    if not has_phone:
        action_plan.append("Consider adding a phone number in the contact header.")
    if total_bullets == 0:
        action_plan.append("Use concise bullet points under Experience and Projects.")
    elif ratio < 0.3:
        action_plan.append(
            f"Quantify more achievements: only {quantified_bullets}/{total_bullets} bullets include metrics (%, $, counts, latency)."
        )

    cv_preview = build_cv_preview(
        clean_cv_text,
        formatting_issues=formatting_issues,
        sections_missing=sections_missing,
        pages_layout=pages_layout,
    )
    cv_ast_payload: dict[str, Any] | None = None
    try:
        cv_ast_payload = extract_cv_ast(
            clean_cv_text,
            layout={"pages": pages_layout} if pages_layout else None,
            jd_missing_skills=None,
            links=parsed.links,
        )
    except Exception:
        cv_ast_payload = None
    bind_preview_metric_prompts(cv_preview, cv_ast_payload)

    return {
        "parsable": True,
        "readiness_score": readiness_score,
        "diagnostics": {
            "pages": parsed.pages,
            "images": parsed.images,
            "tables": parsed.tables,
            "multi_column": parsed.multi_column,
            "cid_issues": parsed.cid_issues,
            "formatting_issues": formatting_issues,
            "contact_fields": {
                "email": has_email,
                "phone": has_phone,
                "links_count": links_count,
            },
        },
        "sections_found": sections_found,
        "sections_missing": sections_missing,
        "metric_density": {
            "total_bullets": total_bullets,
            "quantified_bullets": quantified_bullets,
            "ratio": ratio,
        },
        "action_plan": action_plan,
        "cv_preview": cv_preview,
        "cv_ast": cv_ast_payload,
        "jd_title": "",
        "headline_alignment": None,
        "freeai_enabled": is_freeai_enabled(),
        "mode": "cv",
    }


def _sanitize_validation_errors(exc: ValidationError) -> list[dict[str, str]]:
    """Return field locations and messages only; never echo raw CV values or PII."""
    sanitized: list[dict[str, str]] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        sanitized.append(
            {
                "loc": loc,
                "msg": str(err.get("msg", "Invalid value.")),
                "type": str(err.get("type", "value_error")),
            }
        )
    return sanitized


@app.post("/api/v1/pdf/build")
async def build_pdf(request: Request, response_format: str = "pdf") -> Response:
    # 1. Stream raw request body with strict 256 KB cap
    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total_bytes += len(chunk)
        if total_bytes > MAX_PAYLOAD_BYTES:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": "Payload too large (max 256 KB).",
                    "error": True,
                    "code": "ERR_PAYLOAD_TOO_LARGE",
                    "message": "Payload too large (max 256 KB).",
                },
            )
        chunks.append(chunk)
    raw_body = b"".join(chunks)

    # 2. Enforce stricter per-IP export rate limit (5/min, 25/hr)
    allowed, retry_after = _PDF_EXPORT_RATE_LIMITER.check(_client_ip(request))
    if not allowed:
        return JSONResponse(
            status_code=429,
            content={
                "error": True,
                "code": "ERR_RATE_LIMITED",
                "message": "PDF export rate limit exceeded. Please try again shortly.",
            },
            headers={"Retry-After": str(retry_after)},
        )

    # 3. Parse JSON and validate against BuildPdfRequest (never echo raw input/PII)
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JSONResponse(
            status_code=422,
            content={
                "error": True,
                "code": "ERR_VALIDATION",
                "message": "Invalid JSON payload.",
                "errors": [{"loc": "body", "msg": "Malformed JSON payload.", "type": "json_invalid"}],
            },
        )

    if not isinstance(payload, dict):
        return JSONResponse(
            status_code=422,
            content={
                "error": True,
                "code": "ERR_VALIDATION",
                "message": "Invalid request payload.",
                "errors": [{"loc": "body", "msg": "Expected a JSON object.", "type": "dict_type"}],
            },
        )

    req_data = dict(payload)
    jd_text_raw = req_data.pop("jd_text", None)
    ats_profile_raw = req_data.pop("ats_profile", "generic")
    source_text_raw = req_data.pop("source_text", None)
    before_scores_raw = req_data.pop("before_scores", None)

    extra_errors: list[dict[str, str]] = []
    if jd_text_raw is not None and not isinstance(jd_text_raw, str):
        extra_errors.append({"loc": "jd_text", "msg": "Must be a string.", "type": "string_type"})
    if ats_profile_raw is not None and not isinstance(ats_profile_raw, str):
        extra_errors.append({"loc": "ats_profile", "msg": "Must be a string.", "type": "string_type"})
    if source_text_raw is not None and not isinstance(source_text_raw, str):
        extra_errors.append({"loc": "source_text", "msg": "Must be a string.", "type": "string_type"})
    if before_scores_raw is not None and not isinstance(before_scores_raw, dict):
        extra_errors.append({"loc": "before_scores", "msg": "Must be an object.", "type": "dict_type"})
    if extra_errors:
        return JSONResponse(
            status_code=422,
            content={
                "error": True,
                "code": "ERR_VALIDATION",
                "message": "Validation failed.",
                "errors": extra_errors,
            },
        )

    try:
        validated = BuildPdfRequest.model_validate(req_data)
    except ValidationError as exc:
        return JSONResponse(
            status_code=422,
            content={
                "error": True,
                "code": "ERR_VALIDATION",
                "message": "Validation failed.",
                "errors": _sanitize_validation_errors(exc),
            },
        )

    # 4. Acquire shared worker semaphore and run sandboxed build + verify + rescore
    try:
        await asyncio.wait_for(
            _WORKER_SEM.acquire(), timeout=_WORKER_ACQUIRE_TIMEOUT_SECONDS
        )
    except TimeoutError as exc:
        raise _WorkerBusyError() from exc
    try:
        want_json = (response_format or "pdf").strip().lower() == "json"
        result = await asyncio.to_thread(
            build_and_verify_pdf_sandboxed,
            validated.ast.model_dump(mode="python"),
            validated.style.model_dump(mode="python"),
            jd_text_raw,
            (ats_profile_raw or "generic").strip() or "generic",
            source_text_raw,
            before_scores_raw,
            want_json,
        )
    finally:
        _WORKER_SEM.release()

    verification_meta = {
        "page_count": result.get("page_count"),
        "token_retention_pct": result.get("token_retention_pct"),
        "cid_clean": result.get("cid_clean"),
        "extracted_chars": result.get("extracted_chars"),
        "before_scores": result.get("before_scores"),
        "after_scores": result.get("after_scores"),
        "delta_overall": result.get("delta_overall"),
        "delta_lenses": result.get("delta_lenses"),
        "warnings": result.get("warnings", []),
    }
    if want_json:
        return JSONResponse(
            status_code=200,
            content={
                "verification": verification_meta,
                "pages_layout": result.get("pages_layout") or [],
                "pdf_base64": base64.b64encode(result["pdf_bytes"]).decode("ascii"),
                "filename": "ats-optimized-cv.pdf",
            },
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    verification_header = json.dumps(
        verification_meta, ensure_ascii=True, separators=(",", ":")
    )

    return Response(
        content=result["pdf_bytes"],
        media_type="application/pdf",
        headers={
            "Content-Disposition": 'attachment; filename="ats-optimized-cv.pdf"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-ATS-Verification": verification_header,
            "Access-Control-Expose-Headers": "X-ATS-Verification, Content-Disposition",
        },
    )


def _check_ai_rate_limit(request: Request) -> JSONResponse | None:
    allowed, retry_after = _AI_RATE_LIMITER.check(_client_ip(request))
    if not allowed:
        return JSONResponse(
            status_code=429,
            content={
                "error": True,
                "code": "ERR_RATE_LIMITED",
                "message": "AI studio rate limit exceeded. Please try again shortly.",
            },
            headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
        )
    return None


class StudioRoleRequest(BaseModel):
    jd_text: str = ""
    cv_headline: str = ""


class StudioSkillGroupInput(BaseModel):
    category: str = ""
    items: list[str] = Field(default_factory=list)


class StudioPlaceSkillsRequest(BaseModel):
    skills: list[str] = Field(default_factory=list)
    existing_groups: list[StudioSkillGroupInput] = Field(default_factory=list)


class StudioXyzRequest(BaseModel):
    source_bullet: str = ""
    x: str = ""
    y: str = ""
    z: str = ""


@app.post("/api/v1/studio/role")
async def studio_role(request: Request, payload: StudioRoleRequest) -> JSONResponse:
    limited = _check_ai_rate_limit(request)
    if limited is not None:
        return limited
    result = await refine_target_role_with_freeai(payload.jd_text, payload.cv_headline)
    return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})


@app.post("/api/v1/studio/skills/place")
async def studio_place_skills(request: Request, payload: StudioPlaceSkillsRequest) -> JSONResponse:
    limited = _check_ai_rate_limit(request)
    if limited is not None:
        return limited
    groups = [g.model_dump(mode="python") for g in payload.existing_groups]
    result = await place_skills_with_freeai(payload.skills, groups)
    return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})


@app.post("/api/v1/studio/xyz")
async def studio_xyz(request: Request, payload: StudioXyzRequest) -> JSONResponse:
    limited = _check_ai_rate_limit(request)
    if limited is not None:
        return limited
    try:
        result = await format_xyz_with_freeai(
            payload.source_bullet, payload.x, payload.y, payload.z
        )
    except ValueError as exc:
        return JSONResponse(
            status_code=422,
            content={
                "error": True,
                "code": "ERR_PLACEHOLDER_REJECTED",
                "message": str(exc),
            },
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        status_code=200,
        content={
            "bullet": result["bullet"],
            "source": result["source"],
            "verified": bool(result["verified"]),
        },
        headers={"Cache-Control": "no-store"},
    )


_MAX_XYZ_BATCH_BYTES = 64 * 1024  # 64 KiB
_MAX_XYZ_BATCH_ITEMS = 32


class StudioXyzExtractItem(BaseModel):
    id: str = ""
    bullet: str = ""


class StudioXyzExtractRequest(BaseModel):
    bullets: list[StudioXyzExtractItem] = Field(default_factory=list, max_length=_MAX_XYZ_BATCH_ITEMS)


class StudioXyzRewriteItem(BaseModel):
    id: str = ""
    source_bullet: str = ""
    x: str = ""
    y: str = ""
    z: str = ""


class StudioXyzRewriteRequest(BaseModel):
    items: list[StudioXyzRewriteItem] = Field(default_factory=list, max_length=_MAX_XYZ_BATCH_ITEMS)


async def _read_xyz_batch_json(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    raw = await request.body()
    if len(raw) > _MAX_XYZ_BATCH_BYTES:
        return None, JSONResponse(
            status_code=413,
            content={
                "error": True,
                "code": "ERR_PAYLOAD_TOO_LARGE",
                "message": "Request body exceeds 64 KiB limit.",
            },
            headers={"Cache-Control": "no-store"},
        )
    try:
        data = json.loads(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, JSONResponse(
            status_code=422,
            content={
                "error": True,
                "code": "ERR_INVALID_JSON",
                "message": "Invalid JSON payload.",
            },
            headers={"Cache-Control": "no-store"},
        )
    if not isinstance(data, dict):
        return None, JSONResponse(
            status_code=422,
            content={
                "error": True,
                "code": "ERR_INVALID_PAYLOAD",
                "message": "JSON body must be an object.",
            },
            headers={"Cache-Control": "no-store"},
        )
    return data, None


@app.post("/api/v1/studio/xyz/extract")
async def studio_xyz_extract(request: Request) -> JSONResponse:
    limited = _check_ai_rate_limit(request)
    if limited is not None:
        return limited
    data, err = await _read_xyz_batch_json(request)
    if err is not None:
        return err
    try:
        payload = StudioXyzExtractRequest.model_validate(data)
    except ValidationError as exc:
        msg = strip_pii_and_control(str(exc.errors()[0].get("msg", "Invalid bullets payload.")))[:160]
        return JSONResponse(
            status_code=422,
            content={"error": True, "code": "ERR_INVALID_PAYLOAD", "message": msg},
            headers={"Cache-Control": "no-store"},
        )
    bullets = [b.model_dump(mode="python") for b in payload.bullets]
    result = await extract_xyz_batch_with_freeai(bullets)
    return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})


@app.post("/api/v1/studio/xyz/rewrite")
async def studio_xyz_rewrite(request: Request) -> JSONResponse:
    limited = _check_ai_rate_limit(request)
    if limited is not None:
        return limited
    data, err = await _read_xyz_batch_json(request)
    if err is not None:
        return err
    try:
        payload = StudioXyzRewriteRequest.model_validate(data)
    except ValidationError as exc:
        msg = strip_pii_and_control(str(exc.errors()[0].get("msg", "Invalid rewrite items payload.")))[:160]
        return JSONResponse(
            status_code=422,
            content={"error": True, "code": "ERR_INVALID_PAYLOAD", "message": msg},
            headers={"Cache-Control": "no-store"},
        )
    items = [it.model_dump(mode="python") for it in payload.items]
    result = await rewrite_xyz_batch_with_freeai(items)
    return JSONResponse(status_code=200, content=result, headers={"Cache-Control": "no-store"})


class WaitlistRequest(BaseModel):
    email: str


@app.post("/api/v1/waitlist")
async def join_waitlist(payload: WaitlistRequest) -> dict[str, Any]:
    email = (payload.email or "").strip().lower()
    if not email or len(email) > 254 or not _EMAIL_RE.match(email):
        raise HTTPException(status_code=422, detail="Please enter a valid email address.")

    waitlist_file = os.environ.get("ATS_WAITLIST_FILE", "").strip()
    if waitlist_file:
        try:
            digest = hashlib.sha256(email.encode("utf-8")).hexdigest()[:16]
            ts = datetime.now(timezone.utc).isoformat()
            with open(waitlist_file, "a", encoding="utf-8") as fh:
                fh.write(f"{ts}\t{digest}\t{email}\n")
        except OSError:
            # Read-only container or unwritable path: never fail the request.
            pass

    return {"ok": True, "message": "You're on the early-access waitlist."}
