"""Extract and cache PDF text by content fingerprint and extractor version.

Reader warnings are recorded per page. Earlier versions rejected the whole
paper when pypdf warned about anything; on the SWAG paper that meant losing
25 good pages because one figure-heavy page hit pypdf's limit on embedded
forms. Now the text is kept and the warning travels with it, so the analyst
is told which pages may be incomplete (see pipeline.extraction_limitations).
Failures that leave no usable text (encrypted file, no pages, unreadable
file) are still errors, and nothing partial is cached for them.
"""

import hashlib
import io
import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from vaurien_atlas.core.storage import _require_foreign_keys


class ExtractionError(Exception):
    """Extraction failed; no result was cached."""


@dataclass(frozen=True)
class ExtractionResult:
    """Page text and information needed to understand cache reuse."""
    pages: tuple[str, ...]
    extractor_version: str
    cached: bool
    warnings: dict[int, list[str]] | None = None  # page number -> reader warnings on that page

    @property
    def empty_pages(self) -> tuple[int, ...]:
        """Return one-based page numbers where no text was extracted."""
        return tuple(i for i, text in enumerate(self.pages, 1) if not text.strip())


def _clean_text(text: str) -> str:
    """Repair UTF-16 surrogate halves that pypdf can return for characters such as 𝑥.

    A valid pair is joined into its real character; a lone half becomes U+FFFD.
    Without this, such pages cannot be stored or sent (UnicodeEncodeError).
    Text that never had surrogates is returned unchanged, so earlier cached
    extractions stay valid without a new extractor version.
    """
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def extract_pdf(connection: sqlite3.Connection, path: str | Path, sha256: str) -> ExtractionResult:
    """Extract all pages or raise ExtractionError; never cache partial results."""
    _require_foreign_keys(connection)
    if connection.in_transaction:
        raise ValueError("extraction requires a connection without pending changes")
    # Delay the optional import so other workflows can run without the PDF reader.
    try:
        import pypdf
    except ImportError as exc:
        raise ExtractionError("pypdf is not installed; install project dependencies") from exc
    # Include both the library and our extraction rules in the cache version.
    version = f"pypdf:{pypdf.__version__}:v2"
    try:
        content = Path(path).read_bytes()
    except OSError as exc:
        raise ExtractionError(f"cannot read PDF: {exc}") from exc
    if hashlib.sha256(content).hexdigest() != sha256:
        raise ExtractionError("file content changed since registration; import again")
    # Verify the bytes before using the cache, so a changed file is not mislabeled.
    cached = connection.execute("""SELECT pages_json, warnings_json FROM extractions
        WHERE sha256=? AND extractor_version=?""", (sha256, version)).fetchone()
    if cached:
        stored = json.loads(cached[1]) if cached[1] else {}
        return ExtractionResult(tuple(json.loads(cached[0])), version, True,
                                {int(page): msgs for page, msgs in stored.items()} or None)
    # Collect reader warnings, then attribute them to the page being read.
    warnings = []
    class CaptureWarnings(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                warnings.append(record.getMessage())
    handler = CaptureWarnings()
    logger = logging.getLogger("pypdf")
    logger.addHandler(handler)
    try:
        reader = pypdf.PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise ExtractionError("encrypted PDF is not supported")
        texts, by_page = [], {}
        for number, page in enumerate(reader.pages, 1):
            before = len(warnings)
            texts.append(_clean_text(page.extract_text() or ""))
            if len(warnings) > before:
                by_page[number] = list(dict.fromkeys(message[:200] for message in warnings[before:]))
        pages = tuple(texts)
        if not pages:
            raise ExtractionError("PDF has no pages")
        if warnings and not by_page:
            # Warnings outside any page (e.g. a damaged document structure): content may be missing anywhere.
            raise ExtractionError("PDF reader reported limitations; result not cached: " + "; ".join(dict.fromkeys(warnings)))
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError(f"PDF extraction failed: {exc}") from exc
    finally:
        logger.removeHandler(handler)
    # Page-level warnings are stored with the text, so a cached result still reports them.
    with connection:
        connection.execute("""INSERT OR REPLACE INTO extractions (sha256, extractor_version, pages_json, warnings_json)
            VALUES (?, ?, ?, ?)""", (sha256, version, json.dumps(pages, ensure_ascii=False),
                                     json.dumps(by_page) if by_page else None))
    return ExtractionResult(pages, version, False, by_page or None)
