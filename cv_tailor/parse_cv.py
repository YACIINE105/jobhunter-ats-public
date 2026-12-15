"""CV file -> raw text + links + layout facts (for the formatting checks).

Encoding policy (plain-text CVs: .txt, .md, .markdown):
- Text files are decoded strictly (never with ``errors="replace"``) so silent
  character corruption (U+FFFD) cannot enter extracted text or downstream grounding.
- When ``encoding=None`` (the default), UTF-8 is required; an optional UTF-8 BOM
  is accepted and stripped via ``utf-8-sig``.
- Callers reading legacy encodings (for example ``cp1252`` or ``utf-16``) must pass
  ``encoding=...`` explicitly. Undecodable bytes, embedded NUL bytes, or unknown
  encoding names raise ``DocumentEncodingError``.

Document and processing bounds (excess is rejected, never silently truncated):
- ``MAX_FILE_BYTES`` (10 MiB): bounds file I/O and memory before opening documents.
- ``MAX_PAGES`` (10): bounds PDF page traversal (typical CVs are 1-2 pages).
- ``MAX_TEXT_CHARS`` (100,000): bounds extracted text sent to LLM extraction and
  rapidfuzz grounding.
- ``MAX_LINKS`` (100): bounds PDF annotation bbox scans, DOCX hyperlink rels, and
  deduplicated URLs returned in ``ParsedCV.links``.
- ``MAX_DOCX_ENTRIES`` (500), ``MAX_DOCX_UNCOMPRESSED_BYTES`` (50 MiB),
  ``MAX_DOCX_XML_BYTES`` (10 MiB): ZIP-bomb guards checked before XML loading.
- ``MAX_DOCX_PARAGRAPHS`` (2,000), ``MAX_DOCX_TABLES`` (50),
  ``MAX_DOCX_TABLE_CELLS`` (1,000): bounds DOCX structural and merged-cell loops.
- ``MAX_PAGE_EDGES`` (20,000): bounds quadratic table-edge intersection per PDF page.
- ``MAX_PARSE_SECONDS`` (15.0): monotonic wall-clock budget per parse call.

Empty-text policy:
- Any supported document whose extracted text contains no non-whitespace content
  raises ``EmptyDocumentError`` with actionable guidance. No arbitrary minimum
  character count is imposed so valid short documents succeed.
"""
from __future__ import annotations

import codecs
import itertools
import re
import shutil
import struct
import subprocess
import time
import traceback
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\")\]]+|(?<![@\w])(?:github\.com|linkedin\.com|gitlab\.com|kaggle\.com|huggingface\.co)/[^\s<>\")\]]+", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
CID_PATTERN = re.compile(r"\(cid:\d+\)")


def count_glyph_corruption(text: str) -> int:
    """Count PDF CID fallback tokens ``(cid:NNN)`` and U+FFFD replacement characters."""
    if not text:
        return 0
    return len(CID_PATTERN.findall(text)) + text.count("\ufffd")


def has_cid_corruption(text: str) -> bool:
    """Return True if extracted text contains ``(cid:NNN)`` tokens or U+FFFD replacement chars."""
    return bool(text) and (bool(CID_PATTERN.search(text)) or "\ufffd" in text)


@dataclass
class ParsedLink:
    url: str
    anchor: str = ""          # visible text the link sits on (PDF/DOCX)
    visible_as_url: bool = True


@dataclass
class ParsedCV:
    text: str
    links: list[ParsedLink] = field(default_factory=list)
    source: str = ""
    pages: int = 1
    images: int = 0
    tables: int = 0
    multi_column: bool = False
    cid_issues: int = 0
    extractor: str = "pdfplumber"

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PAGES = 10
MAX_TEXT_CHARS = 100_000
MAX_LINKS = 100
MAX_DOCX_ENTRIES = 500
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_DOCX_XML_BYTES = 10 * 1024 * 1024
MAX_DOCX_PARAGRAPHS = 2_000
MAX_DOCX_TABLES = 50
MAX_DOCX_TABLE_CELLS = 1_000
MAX_PAGE_EDGES = 20_000
MAX_PARSE_SECONDS = 15.0

_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ENCRYPTED_PACKAGE_UTF16 = b"E\x00n\x00c\x00r\x00y\x00p\x00t\x00e\x00d\x00P\x00a\x00c\x00k\x00a\x00g\x00e"
_PROGRAMMING_ERRORS = (
    AttributeError,
    NameError,
    TypeError,
    ImportError,
    AssertionError,
    NotImplementedError,
    MemoryError,
    RecursionError,
)


class CVParseError(ValueError):
    """Base error for actionable CV parsing and validation failures."""


class UnsupportedFormatError(CVParseError):
    """Raised when a file extension or document container format is unsupported."""


class EmptyDocumentError(CVParseError):
    """Raised when a document yields no extractable text."""


class EncryptedDocumentError(CVParseError):
    """Raised when a PDF or DOCX is encrypted, password-protected, or blocks extraction."""


class CorruptDocumentError(CVParseError):
    """Raised when a PDF or DOCX is empty, truncated, or structurally malformed."""


class DocumentEncodingError(CVParseError):
    """Raised when a plain-text CV cannot be decoded cleanly with the active encoding."""


class DocumentLimitError(CVParseError):
    """Raised when a document exceeds file, page, text, or processing limits."""


def _check_deadline(deadline: float, path: Path) -> None:
    if time.monotonic() > deadline:
        raise DocumentLimitError(
            f"Parsing '{path.name}' exceeded the {MAX_PARSE_SECONDS:.0f}s processing budget."
        )


def _check_file_size(path: Path, *, allow_zero: bool = True) -> int:
    size = path.stat().st_size
    if not allow_zero and size == 0:
        raise CorruptDocumentError(f"Could not parse '{path.name}': file is empty (0 bytes).")
    if size > MAX_FILE_BYTES:
        raise DocumentLimitError(
            f"File '{path.name}' is {size:,} bytes, exceeding the {MAX_FILE_BYTES:,}-byte "
            f"({MAX_FILE_BYTES // (1024 * 1024)} MiB) limit."
        )
    return size


def _validate_encoding(encoding: str | None, path: Path) -> None:
    if encoding is None:
        return
    if not isinstance(encoding, str) or not encoding.strip():
        raise DocumentEncodingError(f"Invalid empty encoding specified for '{path.name}'.")
    try:
        codecs.lookup(encoding)
    except LookupError as err:
        raise DocumentEncodingError(
            f"Unknown text encoding {encoding!r} for '{path.name}'. Use a valid codec such as 'utf-8' or 'cp1252'."
        ) from err


def _has_nonempty_text(text: str) -> bool:
    return bool(text.replace("\x00", "").strip())

def _clean_url(u: str) -> str:
    u = u.strip().rstrip(".,;")
    return u


def _url_key(u: str) -> str:
    return re.sub(r"^(https?://)?(www\.)?", "", u.lower()).rstrip("/")


def _is_multi_column(page) -> bool:
    """Heuristic: many text lines with a wide horizontal gap in the middle of the page."""
    words = page.extract_words(keep_blank_chars=False, use_text_flow=False)
    if len(words) < 40:
        return False
    lines: dict[int, list] = {}
    for w in words:
        lines.setdefault(round(w["top"] / 3), []).append(w)
    width = float(page.width)
    if width <= 0:
        return False
    gapped = 0
    for ws in lines.values():
        ws.sort(key=lambda w: w["x0"])
        for a, b in zip(ws, ws[1:]):
            gap = b["x0"] - a["x1"]
            if gap > width * 0.12 and width * 0.25 < b["x0"] < width * 0.75:
                gapped += 1
                break
    return gapped >= max(6, len(lines) * 0.3)


def _translate_pdf_error(err: BaseException, path: Path) -> CVParseError:
    from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect, PDFTextExtractionNotAllowed
    from pdfplumber.utils.exceptions import PdfminerException

    cause: BaseException = err
    if isinstance(err, PdfminerException):
        if err.args and isinstance(err.args[0], BaseException):
            cause = err.args[0]
        elif err.__cause__ is not None:
            cause = err.__cause__
        elif err.__context__ is not None:
            cause = err.__context__
    if isinstance(cause, _PROGRAMMING_ERRORS):
        raise cause from err
    if isinstance(cause, PDFTextExtractionNotAllowed):
        return EncryptedDocumentError(
            f"Cannot read PDF '{path.name}': document restricts text extraction. "
            f"Provide an unrestricted PDF, DOCX, TXT, or MD file."
        )
    if isinstance(cause, (PDFPasswordIncorrect, PDFEncryptionError)):
        return EncryptedDocumentError(
            f"Cannot read PDF '{path.name}': PDF is encrypted or password-protected. "
            f"Remove the password or provide an unencrypted PDF, DOCX, TXT, or MD file."
        )
    return CorruptDocumentError(
        f"Could not parse PDF '{path.name}': file is corrupted, truncated, or malformed ({cause})."
    )


def _is_pdfplumber_frame(err: BaseException) -> bool:
    frames = traceback.extract_tb(err.__traceback__)
    if not frames:
        return False
    deepest = frames[-1].filename.replace("\\", "/")
    return "/pdfplumber/" in deepest or "/pdfminer/" in deepest


def _pdftotext_fallback(
    path: Path,
    *,
    timeout: float = 15.0,
    max_bytes: int = 2 * 1024 * 1024,
) -> str | None:
    """Bounded Poppler ``pdftotext`` fallback for PDFs with CID/Identity-H glyph corruption."""
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "-q", "-nopgbrk", str(path), "-"],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if getattr(proc, "returncode", 0) != 0 or not proc.stdout:
        return None
    if len(proc.stdout) > max_bytes:
        return None
    decoded = proc.stdout.decode("utf-8", errors="replace")
    if not _has_nonempty_text(decoded) or has_cid_corruption(decoded):
        return None
    return decoded


def _parse_pdf(path: Path) -> ParsedCV:
    import pdfplumber
    from pdfminer.pdfpage import PDFPage
    from pdfminer.psexceptions import PSException
    from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

    _check_file_size(path, allow_zero=False)
    deadline = time.monotonic() + MAX_PARSE_SECONDS
    pdf_errors = (PdfminerException, MalformedPDFException, PSException, zlib.error, struct.error, EOFError, UnicodeDecodeError)

    texts: list[str] = []
    links: list[ParsedLink] = []
    images = tables = 0
    total_chars = 0
    multi = False
    n_pages = 0

    try:
        with pdfplumber.open(path) as pdf:
            doc = getattr(pdf, "doc", None)
            if doc is not None:
                if getattr(doc, "encryption", None) is not None and not getattr(doc, "is_extractable", True):
                    raise EncryptedDocumentError(
                        f"Cannot read PDF '{path.name}': document encryption restricts text extraction. "
                        f"Provide an unrestricted PDF, DOCX, TXT, or MD file."
                    )
                if len(list(itertools.islice(PDFPage.create_pages(doc), MAX_PAGES + 1))) > MAX_PAGES:
                    raise DocumentLimitError(
                        f"PDF '{path.name}' exceeds the {MAX_PAGES}-page limit "
                        f"(export or split the CV pages instead of silently truncating)."
                    )
            pages = pdf.pages
            n_pages = len(pages)
            if n_pages > MAX_PAGES:
                raise DocumentLimitError(
                    f"PDF '{path.name}' has {n_pages} pages, exceeding the {MAX_PAGES}-page limit "
                    f"(export or split the CV pages instead of silently truncating)."
                )
            for idx, page in enumerate(pages):
                _check_deadline(deadline, path)
                page_text = page.extract_text() or ""
                total_chars += len(page_text) + (1 if texts else 0)
                if total_chars > MAX_TEXT_CHARS:
                    raise DocumentLimitError(
                        f"PDF '{path.name}' extracted text exceeds the {MAX_TEXT_CHARS:,}-character limit."
                    )
                texts.append(page_text)
                images += len(page.images)

                page_lines = getattr(page, "lines", None)
                page_rects = getattr(page, "rects", None)
                page_curves = getattr(page, "curves", None)
                if isinstance(page_lines, list) and isinstance(page_rects, list) and isinstance(page_curves, list):
                    edge_count = len(page_lines) + len(page_rects) + len(page_curves)
                    if edge_count > MAX_PAGE_EDGES:
                        raise DocumentLimitError(
                            f"PDF '{path.name}' page {idx + 1} has {edge_count:,} vector edges, "
                            f"exceeding the {MAX_PAGE_EDGES:,}-edge table-parsing limit."
                        )
                try:
                    tables += len(page.find_tables())
                except (ValueError, ZeroDivisionError, PdfminerException, MalformedPDFException, PSException):
                    pass
                multi = multi or _is_multi_column(page)
                _check_deadline(deadline, path)

                try:
                    raw_links = page.hyperlinks
                except pdf_errors as err:
                    raise _translate_pdf_error(err, path) from err
                except (TypeError, KeyError) as err:
                    if _is_pdfplumber_frame(err):
                        raise CorruptDocumentError(
                            f"Could not parse PDF '{path.name}': malformed annotation metadata ({err})."
                        ) from err
                    raise

                valid_links = [h for h in raw_links if str(h.get("uri") or "").strip()]
                if len(links) + len(valid_links) > MAX_LINKS:
                    raise DocumentLimitError(
                        f"PDF '{path.name}' exceeds the {MAX_LINKS}-hyperlink limit."
                    )
                page_w = float(page.width)
                page_h = float(page.height)
                for h in valid_links:
                    _check_deadline(deadline, path)
                    uri = str(h["uri"])
                    bbox = (
                        max(0.0, float(h.get("x0") or 0.0)),
                        max(0.0, float(h.get("top") or 0.0)),
                        min(page_w, float(h.get("x1") or 0.0)),
                        min(page_h, float(h.get("bottom") or 0.0)),
                    )
                    if bbox[0] < bbox[2] and bbox[1] < bbox[3]:
                        try:
                            anchor = (page.within_bbox(bbox).extract_text() or "").strip()
                        except (ValueError, PdfminerException, MalformedPDFException, PSException):
                            anchor = ""
                    else:
                        anchor = ""
                    links.append(ParsedLink(url=_clean_url(uri), anchor=anchor))
    except pdf_errors as err:
        raise _translate_pdf_error(err, path) from err

    text = "\n".join(texts)
    extractor = "pdfplumber"
    if has_cid_corruption(text) or (not _has_nonempty_text(text) and n_pages > 0):
        fb = _pdftotext_fallback(path)
        if (
            fb is not None
            and _has_nonempty_text(fb)
            and len(fb) <= MAX_TEXT_CHARS
            and (not _has_nonempty_text(text) or count_glyph_corruption(fb) < count_glyph_corruption(text))
        ):
            text = fb
            extractor = "pdftotext"
    cid_issues = count_glyph_corruption(text)

    if not _has_nonempty_text(text):
        if images > 0:
            raise EmptyDocumentError(
                f"No extractable text found in '{path.name}' ({images} embedded image(s) detected). "
                f"If this is a scanned or image-only PDF, run OCR first or provide a text-based PDF, DOCX, TXT, or MD file."
            )
        raise EmptyDocumentError(
            f"No extractable text found in '{path.name}'. "
            f"If this is a scanned or image-only PDF, run OCR first or provide a text-based PDF, DOCX, TXT, or MD file."
        )
    return _finish(ParsedCV(text=text, links=links, source=str(path), pages=n_pages,
                            images=images, tables=tables, multi_column=multi,
                            cid_issues=cid_issues, extractor=extractor))


def _preflight_docx_container(path: Path, deadline: float) -> None:
    with path.open("rb") as fh:
        head = fh.read(len(_OLE2_MAGIC))
    if head == _OLE2_MAGIC:
        raw = path.read_bytes()
        if _ENCRYPTED_PACKAGE_UTF16 in raw:
            raise EncryptedDocumentError(
                f"Cannot read DOCX '{path.name}': document is encrypted or password-protected. "
                f"Remove protection or provide an unencrypted DOCX, PDF, TXT, or MD file."
            )
        raise UnsupportedFormatError(
            f"Cannot read '{path.name}': file is a legacy binary Word (.doc) or OLE2 document, not a .docx archive. "
            f"Re-save as .docx, .pdf, .txt, or .md."
        )
    if not zipfile.is_zipfile(path):
        return
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ENTRIES:
                raise DocumentLimitError(
                    f"DOCX '{path.name}' contains {len(infos)} archive entries, exceeding the {MAX_DOCX_ENTRIES}-entry limit."
                )
            total_declared = 0
            total_read = 0
            for info in infos:
                _check_deadline(deadline, path)
                if info.flag_bits & 0x1:
                    raise EncryptedDocumentError(
                        f"Cannot read DOCX '{path.name}': archive is encrypted or password-protected. "
                        f"Remove protection or provide an unencrypted DOCX, PDF, TXT, or MD file."
                    )
                total_declared += info.file_size
                if total_declared > MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise DocumentLimitError(
                        f"DOCX '{path.name}' uncompressed content exceeds the "
                        f"{MAX_DOCX_UNCOMPRESSED_BYTES:,}-byte limit."
                    )
                if info.filename.lower().endswith((".xml", ".rels")):
                    if info.file_size > MAX_DOCX_XML_BYTES:
                        raise DocumentLimitError(
                            f"DOCX '{path.name}' XML entry '{info.filename}' exceeds the "
                            f"{MAX_DOCX_XML_BYTES:,}-byte limit."
                        )
                    with zf.open(info, "r") as zmember:
                        chunk = zmember.read(MAX_DOCX_XML_BYTES + 1)
                    if len(chunk) > MAX_DOCX_XML_BYTES:
                        raise DocumentLimitError(
                            f"DOCX '{path.name}' XML entry '{info.filename}' exceeds the "
                            f"{MAX_DOCX_XML_BYTES:,}-byte limit."
                        )
                    total_read += len(chunk)
                    if total_read > MAX_DOCX_UNCOMPRESSED_BYTES:
                        raise DocumentLimitError(
                            f"DOCX '{path.name}' uncompressed XML exceeds the "
                            f"{MAX_DOCX_UNCOMPRESSED_BYTES:,}-byte limit."
                        )
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError) as err:
        raise CorruptDocumentError(
            f"Could not parse DOCX '{path.name}': archive is corrupted or malformed ({err})."
        ) from err
    except RuntimeError as err:
        if "encrypted" in str(err).lower() or "password" in str(err).lower():
            raise EncryptedDocumentError(
                f"Cannot read DOCX '{path.name}': archive is encrypted or password-protected."
            ) from err
        raise
    except NotImplementedError as err:
        if "compression method" in str(err).lower():
            raise UnsupportedFormatError(
                f"Cannot read DOCX '{path.name}': ZIP compression method is unsupported ({err})."
            ) from err
        raise


def _parse_docx(path: Path) -> ParsedCV:
    import docx
    import lxml.etree as etree
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.opc.exceptions import OpcError

    _check_file_size(path, allow_zero=False)
    deadline = time.monotonic() + MAX_PARSE_SECONDS
    _preflight_docx_container(path, deadline)

    docx_open_errors = (
        OpcError,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        zlib.error,
        EOFError,
        etree.XMLSyntaxError,
        KeyError,
        ValueError,
    )
    try:
        d = docx.Document(str(path))
    except docx_open_errors as err:
        raise CorruptDocumentError(
            f"Could not parse DOCX '{path.name}': file is corrupted or not a valid Word (.docx) document ({err})."
        ) from err

    try:
        paragraphs = d.paragraphs
        if len(paragraphs) > MAX_DOCX_PARAGRAPHS:
            raise DocumentLimitError(
                f"DOCX '{path.name}' has {len(paragraphs):,} paragraphs, exceeding the {MAX_DOCX_PARAGRAPHS:,}-paragraph limit."
            )
        parts: list[str] = []
        total_chars = 0
        for p in paragraphs:
            _check_deadline(deadline, path)
            pt = p.text
            total_chars += len(pt) + (1 if parts else 0)
            if total_chars > MAX_TEXT_CHARS:
                raise DocumentLimitError(
                    f"DOCX '{path.name}' extracted text exceeds the {MAX_TEXT_CHARS:,}-character limit."
                )
            parts.append(pt)

        tables = d.tables
        if len(tables) > MAX_DOCX_TABLES:
            raise DocumentLimitError(
                f"DOCX '{path.name}' has {len(tables)} tables, exceeding the {MAX_DOCX_TABLES}-table limit."
            )
        total_cells = 0
        for t in tables:
            for row in t.rows:
                _check_deadline(deadline, path)
                cells = row.cells
                total_cells += len(cells)
                if total_cells > MAX_DOCX_TABLE_CELLS:
                    raise DocumentLimitError(
                        f"DOCX '{path.name}' exceeds the {MAX_DOCX_TABLE_CELLS:,}-table-cell limit."
                    )
                row_text = " | ".join(c.text for c in cells)
                total_chars += len(row_text) + (1 if parts else 0)
                if total_chars > MAX_TEXT_CHARS:
                    raise DocumentLimitError(
                        f"DOCX '{path.name}' extracted text exceeds the {MAX_TEXT_CHARS:,}-character limit."
                    )
                parts.append(row_text)

        body = d.element.body
        if body is None:
            raise CorruptDocumentError(f"Could not parse DOCX '{path.name}': document body is missing.")

        ns = {
            "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        }
        rid_to_anchor: dict[str, str] = {}
        for idx, h in enumerate(body.iter("{%s}hyperlink" % ns["w"])):
            if idx % 50 == 0:
                _check_deadline(deadline, path)
            rid = h.get("{%s}id" % ns["r"])
            if rid:
                rid_to_anchor[rid] = "".join(t.text or "" for t in h.iter("{%s}t" % ns["w"]))

        links: list[ParsedLink] = []
        for rid, rel in d.part.rels.items():
            if rel.reltype == RT.HYPERLINK and rel.is_external:
                target = (rel.target_ref or "").strip()
                if not target:
                    continue
                links.append(ParsedLink(url=_clean_url(target), anchor=rid_to_anchor.get(rid, "")))
                if len(links) > MAX_LINKS:
                    raise DocumentLimitError(
                        f"DOCX '{path.name}' exceeds the {MAX_LINKS}-hyperlink limit."
                    )

        inline_count = len(d.inline_shapes)
        multi_column = any(
            s._sectPr is not None and bool(s._sectPr.xpath("./w:cols[@w:num>1 or count(./w:col)>1]"))
            for s in d.sections
        )
    except (OpcError, zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, etree.XMLSyntaxError) as err:
        raise CorruptDocumentError(
            f"Could not parse DOCX '{path.name}': file is corrupted or malformed ({err})."
        ) from err

    text = "\n".join(parts)
    if not _has_nonempty_text(text):
        if inline_count > 0:
            raise EmptyDocumentError(
                f"No extractable text found in '{path.name}' ({inline_count} embedded image(s) detected). "
                f"Provide a text-based DOCX, PDF, TXT, or MD file."
            )
        raise EmptyDocumentError(
            f"No extractable text found in '{path.name}'. Provide a non-empty DOCX, PDF, TXT, or MD file."
        )
    return _finish(ParsedCV(text=text, links=links, source=str(path), pages=0,
                            images=inline_count, tables=len(tables),
                            multi_column=multi_column))


def _parse_text(path: Path, encoding: str | None = None) -> ParsedCV:
    _check_file_size(path, allow_zero=True)
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise DocumentLimitError(
            f"File '{path.name}' is {len(raw):,} bytes, exceeding the {MAX_FILE_BYTES:,}-byte "
            f"({MAX_FILE_BYTES // (1024 * 1024)} MiB) limit."
        )
    codec = "utf-8-sig" if encoding is None else encoding
    display_codec = "utf-8" if encoding is None else encoding
    try:
        text = raw.decode(codec, errors="strict")
    except UnicodeDecodeError as err:
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            hint = " (looks like UTF-16; re-save as UTF-8 or pass encoding='utf-16' explicitly)"
        else:
            hint = " Re-save the file as UTF-8 or pass an explicit encoding (for example encoding='cp1252')."
        raise DocumentEncodingError(
            f"Could not decode '{path.name}' as {display_codec} (byte offset {err.start}: {err.reason}).{hint}"
        ) from err
    if "\x00" in text:
        raise DocumentEncodingError(
            f"Text file '{path.name}' contains NUL (\\x00) bytes when decoded as {display_codec}; "
            f"it may be UTF-16 without a BOM or a binary file. Re-save as UTF-8 or pass an explicit encoding (such as 'utf-16-le')."
        )
    if len(text) > MAX_TEXT_CHARS:
        raise DocumentLimitError(
            f"Text file '{path.name}' has {len(text):,} characters, exceeding the {MAX_TEXT_CHARS:,}-character limit."
        )
    if not _has_nonempty_text(text):
        raise EmptyDocumentError(
            f"No text found in '{path.name}'. Provide a non-empty CV file."
        )
    return _finish(ParsedCV(text=text, source=str(path)))


def _finish(cv: ParsedCV) -> ParsedCV:
    if len(cv.text) > MAX_TEXT_CHARS:
        name = Path(cv.source).name if cv.source else "document"
        raise DocumentLimitError(
            f"Document '{name}' has {len(cv.text):,} extracted characters, exceeding the {MAX_TEXT_CHARS:,}-character limit."
        )
    if not _has_nonempty_text(cv.text):
        name = Path(cv.source).name if cv.source else "document"
        raise EmptyDocumentError(f"No extractable text found in '{name}'. Provide a non-empty CV file.")
    visible = {_url_key(m.group()) for m in URL_RE.finditer(cv.text.replace("\n", " "))}
    seen = set()
    out = []
    for l in cv.links:
        if l.url.lower().startswith("mailto:"):
            l.visible_as_url = True
        else:
            l.visible_as_url = _url_key(l.url) in visible or any(_url_key(l.url) in v or v in _url_key(l.url) for v in visible if len(v) > 8)
        k = _url_key(l.url)
        if k not in seen:
            seen.add(k)
            out.append(l)
    # URLs typed as plain text but not hyperlinked
    for m in URL_RE.finditer(cv.text.replace("\n", " ")):
        k = _url_key(m.group())
        if k not in seen:
            seen.add(k)
            out.append(ParsedLink(url=_clean_url(m.group()), anchor=m.group(), visible_as_url=True))
            if len(out) > MAX_LINKS:
                name = Path(cv.source).name if cv.source else "document"
                raise DocumentLimitError(f"Document '{name}' contains more than {MAX_LINKS} unique links.")
    if len(out) > MAX_LINKS:
        name = Path(cv.source).name if cv.source else "document"
        raise DocumentLimitError(f"Document '{name}' contains more than {MAX_LINKS} unique links.")
    cv.links = out
    return cv


def parse_cv(path: str | Path, encoding: str | None = None) -> ParsedCV:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(p)
    if p.is_dir():
        raise IsADirectoryError(p)
    _validate_encoding(encoding, p)
    suf = p.suffix.lower()
    if suf == ".pdf":
        return _parse_pdf(p)
    if suf == ".docx":
        return _parse_docx(p)
    if suf in (".txt", ".md", ".markdown"):
        return _parse_text(p, encoding=encoding)
    raise UnsupportedFormatError(f"Unsupported CV format: {suf or '(none)'} (use .pdf, .docx, .txt or .md)")


ERR_SCANNED_PDF_NO_OCR = "ERR_SCANNED_PDF_NO_OCR"


def check_scanned_pdf_density(
    parsed: ParsedCV,
    *,
    min_alnum_per_page: int = 150,
    min_total_alnum: int = 250,
) -> tuple[bool, str]:
    """Detect image-based or partially scanned PDFs via alphanumeric text density.

    Returns ``(is_scanned_like, reason)`` without modifying ``parse_cv()`` behavior.
    """
    images = int(getattr(parsed, "images", 0) or 0)
    if images <= 0:
        return False, ""
    pages = max(int(getattr(parsed, "pages", 1) or 1), 1)
    text = str(getattr(parsed, "text", "") or "")
    alnum_chars = sum(1 for ch in text if ch.isalnum())
    if (alnum_chars / pages) < min_alnum_per_page or alnum_chars < min_total_alnum:
        return (
            True,
            "PDF appears to be image-based or partially scanned; parseable text PDFs only (no OCR).",
        )
    return False, ""


def links_block(cv: ParsedCV) -> str:
    """Text appended to the CV text for the extractor so no link is lost."""
    if not cv.links:
        return ""
    lines = ["", "LINKS FOUND IN THE FILE (url  <-  visible anchor text):"]
    for l in cv.links:
        lines.append(f"- {l.url}  <-  {l.anchor or '(none)'}")
    return "\n".join(lines)
