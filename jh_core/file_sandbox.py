"""Zero-Trust Adversarial File Sandbox for standalone CV/resume uploads.

Provides three defense-in-depth layers without ClamAV or ``job_hunter`` imports
(ADR 0005 compliant) and bounded for 1 GB Lightsail instances:

1. ``detect_and_validate_bytes``: size cap, extension allowlist, offset-0 magic
   byte verification, polyglot rejection, and strict UTF-8 validation for text.
2. ``preflight_docx`` / ``preflight_pdf``: pure-Python structural pre-flight
   checks for ZIP bombs, path traversal, active macros/OLE/external rels, XXE,
   and obfuscated/compressed active PDF keys or encryption.
3. ``parse_cv_sandboxed``: isolated ``multiprocessing`` (``spawn``) child
   process with ``RLIMIT_AS``, ``RLIMIT_CPU``, ``RLIMIT_NOFILE``,
   ``PR_SET_NO_NEW_PRIVS``, hard wall-clock kill timeout, and scanned-PDF gate.
"""
from __future__ import annotations

import ctypes
import io
import multiprocessing
import os
import re
import resource
import tempfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import Any

# ---------------------------------------------------------------------------
# Public limits & timeouts
# ---------------------------------------------------------------------------

MAX_UPLOAD_BYTES = 2 * 1024 * 1024          # 2 MiB
MAX_PDF_PAGES = 6
MAX_DOCX_ENTRIES = 200
MAX_DOCX_UNCOMPRESSED_BYTES = 10 * 1024 * 1024   # 10 MiB
MAX_DOCX_SINGLE_XML_BYTES = 2 * 1024 * 1024      # 2 MiB
MAX_DOCX_COMPRESSION_RATIO = 100.0

SUBPROCESS_RLIMIT_AS_BYTES = 512 * 1024 * 1024   # 512 MiB
SUBPROCESS_RLIMIT_CPU_SECONDS = 10
SUBPROCESS_WALL_TIMEOUT_SECONDS = 10.0
SUBPROCESS_RLIMIT_NOFILE = 32

# ---------------------------------------------------------------------------
# Error codes & exception
# ---------------------------------------------------------------------------

ERR_FILE_TOO_LARGE = "ERR_FILE_TOO_LARGE"
ERR_UNSUPPORTED_TYPE = "ERR_UNSUPPORTED_TYPE"
ERR_MAGIC_MISMATCH = "ERR_MAGIC_MISMATCH"
ERR_POLYGLOT_DETECTED = "ERR_POLYGLOT_DETECTED"
ERR_DOCX_ZIP_BOMB = "ERR_DOCX_ZIP_BOMB"
ERR_DOCX_ACTIVE_CONTENT = "ERR_DOCX_ACTIVE_CONTENT"
ERR_DOCX_XXE = "ERR_DOCX_XXE"
ERR_PDF_ACTIVE_CONTENT = "ERR_PDF_ACTIVE_CONTENT"
ERR_PDF_TOO_MANY_PAGES = "ERR_PDF_TOO_MANY_PAGES"
ERR_SCANNED_PDF_NO_OCR = "ERR_SCANNED_PDF_NO_OCR"
ERR_PARSE_TIMEOUT = "ERR_PARSE_TIMEOUT"
ERR_PARSE_FAILED = "ERR_PARSE_FAILED"


class SandboxRejectionError(Exception):
    """Structured rejection raised when a file fails sandbox validation or parsing."""

    def __init__(self, code: str, message: str, http_status: int = 422) -> None:
        self.code = code
        self.message = message
        self.http_status = http_status
        super().__init__(message)


# ---------------------------------------------------------------------------
# Internal constants & compiled patterns
# ---------------------------------------------------------------------------

_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"

_ALLOWED_EXTENSIONS = {"", ".pdf", ".docx", ".txt"}
_DISALLOWED_EXTENSIONS = {
    ".doc", ".docm", ".rtf", ".html", ".htm", ".svg",
    ".exe", ".sh", ".js", ".zip", ".png", ".jpg", ".jpeg", ".webp",
}

_PDF_HEX_ESCAPE_RE = re.compile(rb"#([0-9a-fA-F]{2})")
_PDF_DANGEROUS_KEY_RE = re.compile(
    rb"/(?:JavaScript|JS|Launch|OpenAction|AA|EmbeddedFile|XFA|RichMedia)(?![A-Za-z0-9_])"
)
_PDF_ENCRYPT_RE = re.compile(rb"/Encrypt(?![A-Za-z0-9_])")
_PDF_PAGES_COUNT_RE = re.compile(
    rb"/Type\s*/Pages(?![A-Za-z0-9_])[^>]*?/Count\s+(\d+)"
    rb"|/Count\s+(\d+)[^>]*?/Type\s*/Pages(?![A-Za-z0-9_])",
    re.DOTALL,
)
_PDF_STREAM_RE = re.compile(
    rb"stream(?:\r\n|\n|\r)(.*?)(?:\r\n|\n|\r)?endstream",
    re.DOTALL,
)
_PDF_MAX_STREAM_DECOMPRESS = 2 * 1024 * 1024
_PDF_MAX_TOTAL_DECOMPRESS = 8 * 1024 * 1024

_DOCX_EXTERNAL_TARGET_RE = re.compile(
    rb"""targetmode\s*=\s*["']external["']""",
    re.IGNORECASE,
)
_DOCX_XXE_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

_PR_SET_NO_NEW_PRIVS = 38


# ---------------------------------------------------------------------------
# Layer 1: Bytes & Magic Detection
# ---------------------------------------------------------------------------


def detect_and_validate_bytes(data: bytes, filename: str = "") -> str:
    """Validate upload size, extension, offset-0 magic bytes, and polyglot markers.

    Returns ``"pdf"``, ``"docx"``, or ``"txt"``.
    """
    if isinstance(data, bytearray):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise SandboxRejectionError(
            ERR_UNSUPPORTED_TYPE,
            "Uploaded payload must be raw bytes.",
            http_status=422,
        )

    if len(data) == 0:
        raise SandboxRejectionError(
            ERR_PARSE_FAILED,
            "Uploaded file is empty (0 bytes).",
            http_status=422,
        )

    if len(data) > MAX_UPLOAD_BYTES:
        raise SandboxRejectionError(
            ERR_FILE_TOO_LARGE,
            f"File size ({len(data):,} bytes) exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit.",
            http_status=413,
        )

    ext = Path(filename).suffix.lower() if filename else ""
    if ext in _DISALLOWED_EXTENSIONS or ext not in _ALLOWED_EXTENSIONS:
        raise SandboxRejectionError(
            ERR_UNSUPPORTED_TYPE,
            f"Unsupported file extension '{ext or '(none)'}'. Allowed formats: .pdf, .docx, .txt.",
            http_status=422,
        )

    # PDF magic at offset 0
    if data.startswith(_PDF_MAGIC):
        if ext not in ("", ".pdf"):
            raise SandboxRejectionError(
                ERR_MAGIC_MISMATCH,
                f"File extension '{ext}' does not match PDF file signature.",
                http_status=422,
            )
        if (
            _ZIP_MAGIC in data
            or b"[Content_Types].xml" in data
            or b"word/document.xml" in data
        ):
            raise SandboxRejectionError(
                ERR_POLYGLOT_DETECTED,
                "Rejected polyglot PDF containing ZIP/DOCX markers.",
                http_status=422,
            )
        return "pdf"

    # DOCX (ZIP) magic at offset 0
    if data.startswith(_ZIP_MAGIC):
        if ext not in ("", ".docx"):
            raise SandboxRejectionError(
                ERR_MAGIC_MISMATCH,
                f"File extension '{ext}' does not match DOCX/ZIP file signature.",
                http_status=422,
            )
        if _PDF_MAGIC in data:
            raise SandboxRejectionError(
                ERR_POLYGLOT_DETECTED,
                "Rejected polyglot DOCX containing embedded PDF header.",
                http_status=422,
            )
        try:
            with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                names = set(zf.namelist())
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as err:
            raise SandboxRejectionError(
                ERR_MAGIC_MISMATCH,
                f"Invalid DOCX archive structure: {err}",
                http_status=422,
            ) from err

        if "[Content_Types].xml" not in names or "word/document.xml" not in names:
            raise SandboxRejectionError(
                ERR_MAGIC_MISMATCH,
                "ZIP archive is missing required DOCX parts ([Content_Types].xml / word/document.xml).",
                http_status=422,
            )
        return "docx"

    # Plain text (.txt or extensionless)
    if ext in ("", ".txt"):
        if b"\x00" in data:
            raise SandboxRejectionError(
                ERR_MAGIC_MISMATCH,
                "Plain-text file contains NUL (\\x00) bytes.",
                http_status=422,
            )
        try:
            data.decode("utf-8", errors="strict")
        except UnicodeDecodeError as err:
            raise SandboxRejectionError(
                ERR_MAGIC_MISMATCH,
                f"Plain-text file is not valid UTF-8 (byte offset {err.start}).",
                http_status=422,
            ) from err
        return "txt"

    raise SandboxRejectionError(
        ERR_MAGIC_MISMATCH,
        f"File contents do not match expected signature for '{ext}'.",
        http_status=422,
    )


# ---------------------------------------------------------------------------
# Layer 2: Pure-Python Structural Pre-Flight
# ---------------------------------------------------------------------------


def _has_path_traversal(name: str) -> bool:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/"):
        return True
    parts = PurePosixPath(normalized).parts
    return ".." in parts


def _is_active_docx_entry(name: str) -> bool:
    norm = name.replace("\\", "/").lower()
    if norm.endswith("vbaproject.bin"):
        return True
    if norm.startswith("activex/") or "/activex/" in norm:
        return True
    if "oleobject" in norm:
        return True
    if norm.startswith("word/") and norm.endswith(".bin"):
        return True
    return False


def preflight_docx(data: bytes) -> None:
    """Pure-Python structural pre-flight for DOCX archives (no ClamAV)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as err:
        raise SandboxRejectionError(
            ERR_MAGIC_MISMATCH,
            f"Malformed DOCX archive: {err}",
            http_status=422,
        ) from err

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_DOCX_ENTRIES:
            raise SandboxRejectionError(
                ERR_DOCX_ZIP_BOMB,
                f"DOCX contains {len(infos)} entries, exceeding limit of {MAX_DOCX_ENTRIES}.",
                http_status=422,
            )

        declared_total = 0
        for info in infos:
            if _has_path_traversal(info.filename):
                raise SandboxRejectionError(
                    ERR_DOCX_ZIP_BOMB,
                    f"DOCX entry '{info.filename}' contains unsafe path traversal.",
                    http_status=422,
                )

            if info.file_size > MAX_DOCX_SINGLE_XML_BYTES:
                raise SandboxRejectionError(
                    ERR_DOCX_ZIP_BOMB,
                    f"DOCX entry '{info.filename}' ({info.file_size:,} bytes) exceeds per-entry limit.",
                    http_status=422,
                )

            declared_total += info.file_size
            if declared_total > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise SandboxRejectionError(
                    ERR_DOCX_ZIP_BOMB,
                    f"DOCX total uncompressed size exceeds {MAX_DOCX_UNCOMPRESSED_BYTES:,} bytes.",
                    http_status=422,
                )

            if info.compress_size == 0:
                if info.file_size > 0:
                    raise SandboxRejectionError(
                        ERR_DOCX_ZIP_BOMB,
                        f"DOCX entry '{info.filename}' has invalid zero compressed size.",
                        http_status=422,
                    )
            else:
                ratio = info.file_size / info.compress_size
                if ratio > MAX_DOCX_COMPRESSION_RATIO:
                    raise SandboxRejectionError(
                        ERR_DOCX_ZIP_BOMB,
                        f"DOCX entry '{info.filename}' compression ratio ({ratio:.1f}x) exceeds limit.",
                        http_status=422,
                    )

            if _is_active_docx_entry(info.filename):
                raise SandboxRejectionError(
                    ERR_DOCX_ACTIVE_CONTENT,
                    f"DOCX contains prohibited active/macro content: '{info.filename}'.",
                    http_status=422,
                )

        actual_total = 0
        for info in infos:
            lower_name = info.filename.lower()
            if not (lower_name.endswith(".xml") or lower_name.endswith(".rels")):
                continue

            try:
                with zf.open(info, "r") as member:
                    content = member.read(MAX_DOCX_SINGLE_XML_BYTES + 1)
            except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError) as err:
                raise SandboxRejectionError(
                    ERR_PARSE_FAILED,
                    f"Failed reading DOCX entry '{info.filename}': {err}",
                    http_status=422,
                ) from err

            if len(content) > MAX_DOCX_SINGLE_XML_BYTES:
                raise SandboxRejectionError(
                    ERR_DOCX_ZIP_BOMB,
                    f"DOCX entry '{info.filename}' decompressed past {MAX_DOCX_SINGLE_XML_BYTES:,} bytes.",
                    http_status=422,
                )

            actual_total += len(content)
            if actual_total > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise SandboxRejectionError(
                    ERR_DOCX_ZIP_BOMB,
                    f"DOCX decompressed XML total exceeds {MAX_DOCX_UNCOMPRESSED_BYTES:,} bytes.",
                    http_status=422,
                )

            if _DOCX_XXE_RE.search(content):
                raise SandboxRejectionError(
                    ERR_DOCX_XXE,
                    f"DOCX entry '{info.filename}' contains prohibited DOCTYPE/ENTITY declaration.",
                    http_status=422,
                )

            if _DOCX_EXTERNAL_TARGET_RE.search(content):
                raise SandboxRejectionError(
                    ERR_DOCX_ACTIVE_CONTENT,
                    f"DOCX entry '{info.filename}' contains prohibited external relationship target.",
                    http_status=422,
                )


def _decode_pdf_hex_names(raw: bytes) -> bytes:
    return _PDF_HEX_ESCAPE_RE.sub(lambda m: bytes([int(m.group(1), 16)]), raw)


def _scan_pdf_buffer(buf: bytes, *, context: str) -> None:
    normalized = _decode_pdf_hex_names(buf)

    match = _PDF_DANGEROUS_KEY_RE.search(normalized)
    if match:
        key = match.group(0).decode("ascii", errors="replace")
        raise SandboxRejectionError(
            ERR_PDF_ACTIVE_CONTENT,
            f"PDF contains prohibited active content key '{key}' ({context}).",
            http_status=422,
        )

    if _PDF_ENCRYPT_RE.search(normalized):
        raise SandboxRejectionError(
            ERR_PDF_ACTIVE_CONTENT,
            f"Encrypted PDFs are not permitted ({context}).",
            http_status=422,
        )

    for m in _PDF_PAGES_COUNT_RE.finditer(normalized):
        count_bytes = m.group(1) or m.group(2)
        if count_bytes is not None:
            page_count = int(count_bytes)
            if page_count > MAX_PDF_PAGES:
                raise SandboxRejectionError(
                    ERR_PDF_TOO_MANY_PAGES,
                    f"PDF has {page_count} pages, exceeding the {MAX_PDF_PAGES}-page limit.",
                    http_status=422,
                )


def preflight_pdf(data: bytes) -> None:
    """Pure-Python structural pre-flight for PDFs (hex-name decoding + FlateDecode/ObjStm)."""
    _scan_pdf_buffer(data, context="document body")

    total_decompressed = 0
    for m in _PDF_STREAM_RE.finditer(data):
        header_window = data[max(0, m.start() - 1024):m.start()]
        header_norm = _decode_pdf_hex_names(header_window)
        is_flate = b"/FlateDecode" in header_norm
        is_objstm = b"/ObjStm" in header_norm
        if not (is_flate or is_objstm):
            continue

        remaining_budget = _PDF_MAX_TOTAL_DECOMPRESS - total_decompressed
        if remaining_budget <= 0:
            break

        stream_cap = min(_PDF_MAX_STREAM_DECOMPRESS, remaining_budget)
        raw_stream = m.group(1)
        try:
            decomp = zlib.decompressobj()
            out = decomp.decompress(raw_stream, stream_cap)
        except zlib.error:
            try:
                decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                out = decomp.decompress(raw_stream, stream_cap)
            except zlib.error:
                continue

        total_decompressed += len(out)
        if out:
            _scan_pdf_buffer(out, context="compressed stream")


# ---------------------------------------------------------------------------
# Layer 3: Isolated Subprocess Parser
# ---------------------------------------------------------------------------


def _apply_child_limits() -> None:
    """Apply best-effort resource limits and NO_NEW_PRIVS inside the child process."""
    limits = (
        (resource.RLIMIT_AS, SUBPROCESS_RLIMIT_AS_BYTES),
        (resource.RLIMIT_CPU, SUBPROCESS_RLIMIT_CPU_SECONDS),
        (resource.RLIMIT_NOFILE, SUBPROCESS_RLIMIT_NOFILE),
    )
    for res_id, val in limits:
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


_CID_TOKEN_RE = re.compile(r"\(cid:\d+\)")
_CID_FULL_RE = re.compile(r"^\(cid:(\d+)\)$")
_BULLET_CID_NUMS = frozenset({"127", "183", "149", "8226", "117"})


def _extract_pdf_pages_layout(tmp_path: str) -> list[dict[str, Any]]:
    """Extract compact per-page word geometry and horizontal rules via pdfplumber."""
    import pdfplumber

    pages_layout: list[dict[str, Any]] = []
    with pdfplumber.open(tmp_path) as pdf:
        for page_no, page in enumerate(pdf.pages[:MAX_PDF_PAGES], start=1):
            width = round(float(page.width), 2)
            height = round(float(page.height), 2)

            words: list[dict[str, Any]] = []
            raw_words = page.extract_words(extra_attrs=["fontname", "size"]) or []
            for w in raw_words:
                if len(words) >= 1500:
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
                if len(rules) >= 40:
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
                }
            )
    return pages_layout


def _parse_cv_file_payload(tmp_path: str, file_type: str) -> dict[str, Any]:
    """Parse a validated temp CV file and enforce page/scanned-PDF gates."""
    try:
        from cv_tailor.parse_cv import (
            CVParseError,
            DocumentLimitError,
            EmptyDocumentError,
            parse_cv,
        )

        cv = parse_cv(tmp_path)

        if file_type == "pdf" and cv.pages > MAX_PDF_PAGES:
            return {
                "ok": False,
                "code": ERR_PDF_TOO_MANY_PAGES,
                "message": f"PDF has {cv.pages} pages, exceeding the {MAX_PDF_PAGES}-page limit.",
                "http_status": 422,
            }

        if file_type == "pdf" and cv.images > 0:
            alnum = sum(1 for ch in cv.text if ch.isalnum())
            if (alnum / max(cv.pages, 1)) < 150 or alnum < 250:
                return {
                    "ok": False,
                    "code": ERR_SCANNED_PDF_NO_OCR,
                    "message": "PDF appears to be a scanned image without sufficient OCR text.",
                    "http_status": 422,
                }

        pages_layout: list[dict[str, Any]] = []
        if file_type == "pdf":
            try:
                pages_layout = _extract_pdf_pages_layout(tmp_path)
            except Exception:
                pages_layout = []

        result = {
            "raw_text": cv.text,
            "pages": cv.pages,
            "images": cv.images,
            "tables": cv.tables,
            "multi_column": cv.multi_column,
            "cid_issues": cv.cid_issues,
            "formatting": {
                "pages": cv.pages,
                "images": cv.images,
                "tables": cv.tables,
                "multi_column": cv.multi_column,
                "cid_issues": cv.cid_issues,
                "extractor": cv.extractor,
                "links": [
                    {
                        "url": link.url,
                        "anchor": link.anchor,
                        "visible_as_url": link.visible_as_url,
                    }
                    for link in cv.links
                ],
            },
            "file_type": file_type,
            "pages_layout": pages_layout,
        }
        return {"ok": True, "result": result}
    except EmptyDocumentError as err:
        code = ERR_SCANNED_PDF_NO_OCR if file_type == "pdf" else ERR_PARSE_FAILED
        return {"ok": False, "code": code, "message": str(err), "http_status": 422}
    except DocumentLimitError as err:
        msg = str(err)
        code = ERR_PDF_TOO_MANY_PAGES if (file_type == "pdf" and "page" in msg.lower()) else ERR_PARSE_FAILED
        return {"ok": False, "code": code, "message": msg, "http_status": 422}
    except CVParseError as err:
        return {"ok": False, "code": ERR_PARSE_FAILED, "message": str(err), "http_status": 422}
    except Exception as err:
        return {"ok": False, "code": ERR_PARSE_FAILED, "message": f"Parsing failed: {err}", "http_status": 422}


def _child_parse_worker(tmp_path: str, file_type: str, conn: Any) -> None:
    """Isolated child entrypoint executed via multiprocessing 'spawn'."""
    try:
        _apply_child_limits()
        conn.send(_parse_cv_file_payload(tmp_path, file_type))
    except Exception as err:
        conn.send({"ok": False, "code": ERR_PARSE_FAILED, "message": f"Parsing failed: {err}", "http_status": 422})
    finally:
        try:
            conn.close()
        except Exception:
            pass


def parse_cv_sandboxed(data: bytes, filename: str = "") -> dict[str, Any]:
    """Validate, pre-flight, and parse CV bytes (isolated subprocess, or in-process on Vercel)."""
    file_type = detect_and_validate_bytes(data, filename=filename)
    if file_type == "docx":
        preflight_docx(data)
    elif file_type == "pdf":
        preflight_pdf(data)

    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            suffix=f".{file_type}",
            dir=tempfile.gettempdir(),
            delete=False,
        ) as tmp:
            tmp.write(data)
            tmp.flush()
            tmp_path = tmp.name
        os.chmod(tmp_path, 0o600)

        if os.environ.get("VERCEL") == "1":
            payload = _parse_cv_file_payload(tmp_path, file_type)
        else:
            ctx = multiprocessing.get_context("spawn")
            parent_conn, child_conn = ctx.Pipe(duplex=False)
            proc = ctx.Process(
                target=_child_parse_worker,
                args=(tmp_path, file_type, child_conn),
                daemon=True,
            )
            proc.start()
            child_conn.close()

            try:
                if not parent_conn.poll(SUBPROCESS_WALL_TIMEOUT_SECONDS):
                    proc.kill()
                    proc.join(timeout=2.0)
                    raise SandboxRejectionError(
                        ERR_PARSE_TIMEOUT,
                        f"CV parsing exceeded {SUBPROCESS_WALL_TIMEOUT_SECONDS:.0f}s timeout.",
                        http_status=408,
                    )

                payload = parent_conn.recv()
            except EOFError as err:
                proc.join(timeout=2.0)
                raise SandboxRejectionError(
                    ERR_PARSE_FAILED,
                    "Parser subprocess terminated unexpectedly without output.",
                    http_status=422,
                ) from err
            finally:
                parent_conn.close()
                if proc.is_alive():
                    proc.kill()
                proc.join(timeout=2.0)

        if not payload.get("ok"):
            raise SandboxRejectionError(
                payload.get("code", ERR_PARSE_FAILED),
                payload.get("message", "CV parsing failed."),
                http_status=int(payload.get("http_status", 422)),
            )

        return payload["result"]
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


__all__ = [
    "MAX_UPLOAD_BYTES",
    "MAX_PDF_PAGES",
    "MAX_DOCX_ENTRIES",
    "MAX_DOCX_UNCOMPRESSED_BYTES",
    "MAX_DOCX_SINGLE_XML_BYTES",
    "MAX_DOCX_COMPRESSION_RATIO",
    "SUBPROCESS_RLIMIT_AS_BYTES",
    "SUBPROCESS_RLIMIT_CPU_SECONDS",
    "SUBPROCESS_WALL_TIMEOUT_SECONDS",
    "SUBPROCESS_RLIMIT_NOFILE",
    "ERR_FILE_TOO_LARGE",
    "ERR_UNSUPPORTED_TYPE",
    "ERR_MAGIC_MISMATCH",
    "ERR_POLYGLOT_DETECTED",
    "ERR_DOCX_ZIP_BOMB",
    "ERR_DOCX_ACTIVE_CONTENT",
    "ERR_DOCX_XXE",
    "ERR_PDF_ACTIVE_CONTENT",
    "ERR_PDF_TOO_MANY_PAGES",
    "ERR_SCANNED_PDF_NO_OCR",
    "ERR_PARSE_TIMEOUT",
    "ERR_PARSE_FAILED",
    "SandboxRejectionError",
    "detect_and_validate_bytes",
    "preflight_docx",
    "preflight_pdf",
    "parse_cv_sandboxed",
]
