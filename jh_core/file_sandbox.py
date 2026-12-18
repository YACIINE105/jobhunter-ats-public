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
import ipaddress
import math
import multiprocessing
import os
import re
import resource
import tempfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

# ---------------------------------------------------------------------------
# Public limits & timeouts
# ---------------------------------------------------------------------------

MAX_UPLOAD_BYTES = 2 * 1024 * 1024          # 2 MiB
MAX_PDF_PAGES = 6
MAX_PDF_HYPERLINKS = 128
MAX_PDF_LINK_URL_CHARS = 2048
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
_WS_RE = re.compile(r"\s+")
_CONTROL_AND_BIDI_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_MAILBOX_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9.-]+$")
_ALLOWED_LINK_SCHEMES = frozenset({"http", "https", "mailto"})


def _pdf_name_str(value: Any) -> str:
    raw = getattr(value, "name", value)
    if isinstance(raw, bytes):
        return raw.decode("latin-1", errors="ignore").lstrip("/")
    if isinstance(raw, str):
        return raw.lstrip("/")
    return ""


def _clean_link_anchor_text(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = _CID_TOKEN_RE.sub("", raw)
    cleaned = _CONTROL_AND_BIDI_RE.sub(" ", cleaned)
    return _WS_RE.sub(" ", cleaned).strip()


def _is_valid_link_hostname(host: str) -> bool:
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


def _validate_external_uri(raw: Any) -> str:
    """Validate an external PDF URI action (http/https with host, or mailto: mailbox)."""
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return ""
    if not isinstance(raw, str):
        return ""
    if _CONTROL_AND_BIDI_RE.search(raw):
        return ""
    uri = raw.strip()
    if not uri or len(uri) > MAX_PDF_LINK_URL_CHARS or any(ch.isspace() for ch in uri):
        return ""
    try:
        parsed = urlsplit(uri)
    except ValueError:
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_LINK_SCHEMES:
        return ""
    if scheme in {"http", "https"}:
        if not parsed.netloc:
            return ""
        try:
            _ = parsed.port
        except ValueError:
            return ""
        if not _is_valid_link_hostname(parsed.hostname or ""):
            return ""
        return uri
    if parsed.netloc:
        return ""
    addr = (parsed.path or "").split("?", 1)[0]
    if not _MAILBOX_RE.fullmatch(addr):
        return ""
    return uri


def _canonical_uri_key(url: str) -> str:
    """Deduplicate key ignoring scheme/host case and trailing slash, preserving path case & query."""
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
    if not host:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if ":" in host:
        host_part = f"[{host}]"
    else:
        host_part = host
    netloc = f"{host_part}:{port}" if port is not None else host_part
    path = (parsed.path or "").rstrip("/")
    key = f"{scheme}://{netloc}{path}"
    if parsed.query:
        key = f"{key}?{parsed.query}"
    if parsed.fragment:
        key = f"{key}#{parsed.fragment}"
    return key


def _is_blank_or_uri_placeholder(anchor: str, uri: str) -> bool:
    clean_anchor = _clean_link_anchor_text(anchor)
    if not clean_anchor:
        return True
    lower_anchor = clean_anchor.lower()
    lower_uri = uri.strip().lower()
    if lower_anchor == lower_uri:
        return True
    if lower_anchor.startswith(("http://", "https://", "mailto:")):
        return True
    anchor_bare = re.sub(r"^(?:mailto:|https?://(?:www\.)?)", "", lower_anchor).rstrip("/")
    uri_bare = re.sub(r"^(?:mailto:|https?://(?:www\.)?)", "", lower_uri).rstrip("/")
    return bool(anchor_bare and anchor_bare == uri_bare)


def _is_external_uri_hyperlink(hl: dict[str, Any]) -> bool:
    """Require positive PDF /A << /S /URI >> action evidence."""
    data = hl.get("data")
    if not isinstance(data, dict):
        return False
    action = data.get("A")
    if not isinstance(action, dict):
        return False
    return _pdf_name_str(action.get("S")).upper() == "URI"


def _is_partial_word_fragment(fragment: str, full_label: str) -> bool:
    """Return True if fragment is a strict mid-word substring of full_label (e.g. 'loud' in 'Cloud')."""
    frag = _clean_link_anchor_text(fragment)
    full = _clean_link_anchor_text(full_label)
    if not frag or not full or frag == full:
        return False
    frag_low = frag.lower()
    full_low = full.lower()
    if frag_low not in full_low:
        return False
    whole_word_re = re.compile(r"(?<!\w)" + re.escape(frag_low) + r"(?!\w)")
    return whole_word_re.search(full_low) is None


def _rotate_pdf_point(
    x: float,
    y: float,
    rotation: int,
    width: float,
    height: float,
) -> tuple[float, float]:
    """Apply PDF page rotation (0/90/180/270 deg) matching pdfplumber geometry."""
    turns = (rotation % 360) // 90
    for i in range(turns):
        comp = width if i == turns % 2 else height
        x, y = y, (comp - x)
    return x, y


def _iter_raw_page_hyperlinks(page: Any, max_items: int) -> tuple[list[dict[str, Any]], int]:
    """Decode PDF /URI annotations individually so malformed entries do not drop the page.

    Returns ``(decoded_hyperlinks, consumed_budget)`` capped at ``max_items``.
    """
    if max_items <= 0:
        return [], 0
    page_obj = getattr(page, "page_obj", None)
    if page_obj is None:
        try:
            raw_hl = page.hyperlinks or []
        except Exception:
            return [], 0
        if not isinstance(raw_hl, (list, tuple)):
            return [], 0
        sliced = list(raw_hl[:max_items])
        return sliced, len(sliced)

    from pdfminer.pdftypes import resolve1

    raw_annots = getattr(page_obj, "annots", None)
    if raw_annots is None and isinstance(getattr(page_obj, "attrs", None), dict):
        raw_annots = page_obj.attrs.get("Annots")
    if raw_annots is None:
        return [], 0
    try:
        annot_list = resolve1(raw_annots)
    except Exception:
        return [], 0
    if not isinstance(annot_list, (list, tuple)):
        return [], 0

    rotation = int(getattr(page, "rotation", 0) or 0) % 360
    page_width = float(getattr(page, "width", 0.0) or 0.0)
    page_height = float(getattr(page, "height", 0.0) or 0.0)
    root_page = getattr(page, "root_page", page)
    root_height = float(getattr(root_page, "height", page_height) or page_height)

    out: list[dict[str, Any]] = []
    consumed = 0
    for raw_ref in annot_list:
        if consumed >= max_items:
            break
        consumed += 1
        try:
            annot = resolve1(raw_ref)
            if not isinstance(annot, dict):
                continue
            rect_raw = resolve1(annot.get("Rect"))
            if not isinstance(rect_raw, (list, tuple)) or len(rect_raw) != 4:
                continue
            a_val, b_val, c_val, d_val = (float(resolve1(v)) for v in rect_raw)
            if not all(math.isfinite(coord) for coord in (a_val, b_val, c_val, d_val)):
                continue
            pt0 = _rotate_pdf_point(a_val, b_val, rotation, page_width, page_height)
            pt1 = _rotate_pdf_point(c_val, d_val, rotation, page_width, page_height)
            x0, x1 = min(pt0[0], pt1[0]), max(pt0[0], pt1[0])
            y0, y1 = min(pt0[1], pt1[1]), max(pt0[1], pt1[1])
            top = root_height - y1
            bottom = root_height - y0

            action_raw = annot.get("A")
            action = resolve1(action_raw) if action_raw is not None else None
            if not isinstance(action, dict):
                continue
            action_s = resolve1(action.get("S"))
            if _pdf_name_str(action_s).upper() != "URI":
                continue
            uri_raw = resolve1(action.get("URI"))
            if isinstance(uri_raw, bytes):
                try:
                    uri_val: Any = uri_raw.decode("utf-8", errors="strict")
                except UnicodeDecodeError:
                    try:
                        uri_val = uri_raw.decode("utf-16", errors="strict")
                    except UnicodeDecodeError:
                        continue
            else:
                uri_val = uri_raw

            out.append(
                {
                    "uri": uri_val,
                    "x0": x0,
                    "x1": x1,
                    "top": top,
                    "bottom": bottom,
                    "data": {"A": {"S": action_s}},
                }
            )
        except Exception:
            continue
    return out, consumed


def _recover_anchor_from_word_geoms(
    hx0: float,
    htop: float,
    hx1: float,
    hbottom: float,
    word_geoms: list[tuple[str, float, float, float, float]],
) -> str:
    """Recover visible anchor text from same-page word centers inside (x0, top, x1, bottom)."""
    matched: list[tuple[int, float, str]] = []
    for text, wx0, wtop, wx1, wbottom in word_geoms:
        cx = (wx0 + wx1) / 2.0
        cy = (wtop + wbottom) / 2.0
        if hx0 <= cx <= hx1 and htop <= cy <= hbottom:
            matched.append((round(cy / 3.0), wx0, text))
    if not matched:
        return ""
    matched.sort(key=lambda item: (item[0], item[1]))
    return _WS_RE.sub(" ", " ".join(item[2] for item in matched)).strip()


def _recover_line_text_from_word_geoms(
    htop: float,
    hbottom: float,
    word_geoms: list[tuple[str, float, float, float, float]],
) -> str:
    """Recover same-baseline line text in reading order for a hyperlink rect, capped at 300 chars."""
    rect_mid_y = (htop + hbottom) / 2.0
    tol = max(4.0, (hbottom - htop) * 0.65)
    matched: list[tuple[float, str]] = []
    for text, wx0, wtop, _wx1, wbottom in word_geoms:
        word_mid_y = (wtop + wbottom) / 2.0
        if abs(word_mid_y - rect_mid_y) <= tol:
            matched.append((wx0, text))
    if not matched:
        return ""
    matched.sort(key=lambda item: item[0])
    return _clean_link_anchor_text(" ".join(item[1] for item in matched))[:300]


def _merge_layout_and_upstream_links(
    upstream_links: list[dict[str, Any]],
    layout_links: list[dict[str, Any]],
    *,
    authoritative_layout: bool = False,
) -> list[dict[str, Any]]:
    """Merge upstream cv.links with layout-recovered hyperlinks by URI, anchor, and line_text.

    When ``authoritative_layout=True`` (used after successful PDF layout recovery),
    layout-recovered links are returned verbatim (deduplicated by URI/anchor/line_text),
    including an empty list when all annotations were rejected or non-URI.

    In non-authoritative mode, replaces blank/URI-placeholder anchors and drops
    mid-word partial upstream fragments (e.g. ``loud`` vs recovered ``Cloud``)
    while retaining distinct labels and line contexts (e.g. ``PR #3145``, ``GitHub``,
    repeated ``GitHub`` across header and project lines).
    """
    if authoritative_layout:
        deduped: list[dict[str, Any]] = []
        seen_auth: set[tuple[str, str, str]] = set()
        for item in layout_links:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            anchor = _clean_link_anchor_text(item.get("anchor"))
            line_text = _clean_link_anchor_text(item.get("line_text"))[:300]
            uri_key = _canonical_uri_key(url)
            if not uri_key:
                continue
            triple = (uri_key, anchor, line_text)
            if triple in seen_auth:
                continue
            seen_auth.add(triple)
            deduped.append(
                {
                    "url": url,
                    "anchor": anchor,
                    "visible_as_url": bool(item.get("visible_as_url", False)),
                    "line_text": line_text,
                }
            )
        return deduped

    if not layout_links:
        return upstream_links

    layout_by_uri: dict[str, list[dict[str, Any]]] = {}
    seen_layout_triples: set[tuple[str, str, str]] = set()
    for item in layout_links:
        url = str(item.get("url") or "").strip()
        anchor = _clean_link_anchor_text(item.get("anchor"))
        line_text = _clean_link_anchor_text(item.get("line_text"))[:300]
        uri_key = _canonical_uri_key(url)
        if not uri_key:
            continue
        triple = (uri_key, anchor, line_text)
        if triple in seen_layout_triples:
            continue
        seen_layout_triples.add(triple)
        layout_by_uri.setdefault(uri_key, []).append(
            {
                "url": url,
                "anchor": anchor,
                "visible_as_url": bool(item.get("visible_as_url", False)),
                "line_text": line_text,
            }
        )

    merged: list[dict[str, Any]] = []
    seen_triples: set[tuple[str, str, str]] = set()
    uris_with_real_anchor: set[str] = set()

    def _emit(
        url: str,
        anchor: str,
        visible_as_url: bool,
        uri_key: str,
        line_text: str = "",
    ) -> None:
        clean_line_text = _clean_link_anchor_text(line_text)[:300]
        triple = (uri_key, anchor, clean_line_text)
        if triple in seen_triples:
            return
        seen_triples.add(triple)
        if anchor and not _is_blank_or_uri_placeholder(anchor, url):
            uris_with_real_anchor.add(uri_key)
        merged.append(
            {
                "url": url,
                "anchor": anchor,
                "visible_as_url": visible_as_url,
                "line_text": clean_line_text,
            }
        )

    for up in upstream_links:
        if not isinstance(up, dict):
            continue
        up_url = str(up.get("url") or "").strip()
        raw_anchor = up.get("anchor")
        up_anchor = _clean_link_anchor_text(raw_anchor) if isinstance(raw_anchor, str) else ""
        up_line_text = _clean_link_anchor_text(up.get("line_text"))[:300]
        up_visible = bool(up.get("visible_as_url", True))
        up_key = _canonical_uri_key(up_url)
        if not up_key:
            # Keep upstream record unchanged if not a canonical external URI
            raw_triple = (up_url, up_anchor, up_line_text)
            if up_url and raw_triple not in seen_triples:
                seen_triples.add(raw_triple)
                merged.append(
                    {
                        "url": up_url,
                        "anchor": up_anchor,
                        "visible_as_url": up_visible,
                        "line_text": up_line_text,
                    }
                )
            continue

        candidates = layout_by_uri.get(up_key, [])
        real_candidates = [
            c for c in candidates if not _is_blank_or_uri_placeholder(c["anchor"], c["url"])
        ]
        if _is_blank_or_uri_placeholder(up_anchor, up_url) and real_candidates:
            for cand in real_candidates:
                _emit(cand["url"], cand["anchor"], False, up_key, cand["line_text"])
            continue
        if up_anchor and real_candidates and any(
            _is_partial_word_fragment(up_anchor, cand["anchor"]) for cand in real_candidates
        ):
            for cand in real_candidates:
                _emit(cand["url"], cand["anchor"], False, up_key, cand["line_text"])
            continue

        matching_line_candidates = [
            c for c in candidates if c["anchor"] == up_anchor and c["line_text"]
        ]
        if not up_line_text and matching_line_candidates:
            for cand in matching_line_candidates:
                _emit(cand["url"], cand["anchor"], up_visible, up_key, cand["line_text"])
            continue

        _emit(up_url, up_anchor, up_visible, up_key, up_line_text)

    for item in layout_links:
        url = str(item.get("url") or "").strip()
        anchor = _clean_link_anchor_text(item.get("anchor"))
        line_text = _clean_link_anchor_text(item.get("line_text"))[:300]
        visible_as_url = bool(item.get("visible_as_url", False))
        uri_key = _canonical_uri_key(url)
        if not uri_key:
            continue
        if _is_blank_or_uri_placeholder(anchor, url) and uri_key in uris_with_real_anchor:
            continue
        _emit(url, anchor, visible_as_url, uri_key, line_text)

    return merged


def _extract_pdf_pages_layout(
    tmp_path: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract compact per-page word geometry, horizontal rules, and external links via pdfplumber."""
    import pdfplumber

    pages_layout: list[dict[str, Any]] = []
    layout_links: list[dict[str, Any]] = []
    inspected_hyperlinks = 0

    with pdfplumber.open(tmp_path) as pdf:
        for page_no, page in enumerate(pdf.pages[:MAX_PDF_PAGES], start=1):
            width = round(float(page.width), 2)
            height = round(float(page.height), 2)

            words: list[dict[str, Any]] = []
            word_geoms: list[tuple[str, float, float, float, float]] = []
            raw_words = page.extract_words(extra_attrs=["fontname", "size"]) or []
            for w in raw_words:
                if len(words) >= 1500 and len(word_geoms) >= 3000:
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

                if len(word_geoms) < 3000 and all(
                    math.isfinite(coord) for coord in (x0, top, x1, bottom)
                ):
                    word_geoms.append((text, x0, top, x1, bottom))

                if len(words) >= 1500:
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

            if inspected_hyperlinks < MAX_PDF_HYPERLINKS:
                raw_hyperlinks, consumed = _iter_raw_page_hyperlinks(
                    page, MAX_PDF_HYPERLINKS - inspected_hyperlinks
                )
                inspected_hyperlinks += consumed
                for hl in raw_hyperlinks:
                    try:
                        if not isinstance(hl, dict):
                            continue
                        if not _is_external_uri_hyperlink(hl):
                            continue
                        uri = _validate_external_uri(hl.get("uri"))
                        if not uri:
                            continue
                        x0 = float(hl["x0"])
                        x1 = float(hl["x1"])
                        top = float(hl["top"])
                        bottom = float(hl["bottom"])
                        if not all(math.isfinite(coord) for coord in (x0, top, x1, bottom)):
                            continue
                        hx0, hx1 = min(x0, x1), max(x0, x1)
                        htop, hbottom = min(top, bottom), max(top, bottom)
                        anchor = _recover_anchor_from_word_geoms(
                            hx0, htop, hx1, hbottom, word_geoms
                        )
                        line_text = _recover_line_text_from_word_geoms(
                            htop, hbottom, word_geoms
                        )
                        visible_as_url = (
                            _is_blank_or_uri_placeholder(anchor, uri) if anchor else False
                        )
                        layout_links.append(
                            {
                                "url": uri,
                                "anchor": anchor,
                                "visible_as_url": visible_as_url,
                                "line_text": line_text,
                            }
                        )
                    except Exception:
                        continue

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
    return pages_layout, layout_links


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

        upstream_links = [
            {
                "url": link.url,
                "anchor": link.anchor,
                "visible_as_url": bool(link.visible_as_url),
                **(
                    {"line_text": lt}
                    if (lt := _clean_link_anchor_text(getattr(link, "line_text", ""))[:300])
                    else {}
                ),
            }
            for link in cv.links
        ]
        pages_layout: list[dict[str, Any]] = []
        merged_links = upstream_links
        if file_type == "pdf":
            layout_ok = False
            layout_links: list[dict[str, Any]] = []
            try:
                pages_layout, layout_links = _extract_pdf_pages_layout(tmp_path)
                layout_ok = True
            except Exception:
                pages_layout = []
                layout_ok = False
            if layout_ok:
                merged_links = _merge_layout_and_upstream_links(
                    upstream_links,
                    layout_links,
                    authoritative_layout=True,
                )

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
                "links": merged_links,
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
    """Validate, pre-flight, and parse CV bytes inside an isolated subprocess."""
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
