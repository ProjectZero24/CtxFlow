"""Document ingestion: one parser interface for PDF, Markdown, HTML, text and DOCX.

Every parser returns an ``IngestResult`` with sections (and 1-based pages where
the format has them), detected references, the parser name/version and any
warnings. Optional parsers report ``unavailable`` instead of failing silently.
Tabular files are refused here; they belong to the dataset pipeline.
"""

from __future__ import annotations

import concurrent.futures
import importlib.util
import io
import os
import re
import tempfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

MAX_INGEST_BYTES = 50 * 1024 * 1024
MAX_SECTIONS = 500
MAX_SECTION_CHARS = 200_000
MAX_REFERENCES = 1000
PARSE_TIMEOUT_S = 60.0
TABULAR_EXTENSIONS = frozenset({".csv", ".tsv", ".xlsx", ".xls", ".parquet", ".json", ".jsonl"})

_REFERENCE_TITLE = re.compile(r"^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(references|bibliography|works cited)\s*$", re.I)
_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="ingest")


class IngestError(ValueError):
    """The upload cannot be parsed; ``code`` says why."""

    def __init__(self, message: str, *, code: str, parser: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.parser = parser


@dataclass
class IngestSection:
    title: str
    text: str
    page: Optional[int] = None


@dataclass
class IngestResult:
    status: str  # ok | partial | error | unavailable
    parser: str
    parser_version: str
    media_type: str
    title: str = ""
    sections: List[IngestSection] = field(default_factory=list)
    references: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    page_count: Optional[int] = None

    @property
    def full_text(self) -> str:
        return "\n\n".join(f"{s.title}\n{s.text}".strip() for s in self.sections)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "parser": self.parser,
            "parser_version": self.parser_version,
            "media_type": self.media_type,
            "title": self.title,
            "section_count": len(self.sections),
            "sections": [{"title": s.title, "page": s.page, "chars": len(s.text)} for s in self.sections],
            "reference_count": len(self.references),
            "warnings": list(self.warnings),
            "page_count": self.page_count,
        }


class Ingestor(Protocol):
    name: str
    version: str
    media_type: str
    extensions: Tuple[str, ...]

    def available(self) -> bool: ...

    def parse(self, payload: bytes, filename: str) -> IngestResult: ...


def _decode(payload: bytes, warnings: List[str]) -> str:
    try:
        return payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        warnings.append("File is not valid UTF-8; decoded as Latin-1.")
        return payload.decode("latin-1")


def _first_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line[:200]
    return ""


def _result(parser: Any, sections: List[IngestSection], *, title: str = "", warnings: Optional[List[str]] = None,
            page_count: Optional[int] = None) -> IngestResult:
    """Split out references, apply limits and pick the status."""
    warnings = list(warnings or [])
    kept: List[IngestSection] = []
    references: List[str] = []
    for section in sections:
        if not section.text.strip():
            continue
        if _REFERENCE_TITLE.match(section.title or ""):
            references.extend(line.strip() for line in section.text.splitlines() if line.strip())
            continue
        if len(section.text) > MAX_SECTION_CHARS:
            section = IngestSection(section.title, section.text[:MAX_SECTION_CHARS], section.page)
            warnings.append(f"Section {section.title!r} truncated to {MAX_SECTION_CHARS} characters.")
        kept.append(section)
    if len(kept) > MAX_SECTIONS:
        warnings.append(f"Only the first {MAX_SECTIONS} of {len(kept)} sections were kept.")
        kept = kept[:MAX_SECTIONS]
    if len(references) > MAX_REFERENCES:
        references = references[:MAX_REFERENCES]
    if not kept:
        warnings.append("No extractable text was found.")
    status = "ok" if kept and not warnings else ("partial" if kept else "error")
    return IngestResult(
        status=status,
        parser=parser.name,
        parser_version=parser.version,
        media_type=parser.media_type,
        title=title or (kept[0].title if kept and kept[0].title not in ("", "Full Document", "Preamble") else ""),
        sections=kept,
        references=references,
        warnings=warnings,
        page_count=page_count,
    )


class PdfIngestor:
    name = "pymupdf"
    version = "1"
    media_type = "application/pdf"
    extensions = (".pdf",)

    def available(self) -> bool:
        return importlib.util.find_spec("fitz") is not None

    def parse(self, payload: bytes, filename: str) -> IngestResult:
        import fitz

        from researchos.skills.paper_reader import extract_sections_from_pdf

        handle = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
        try:
            handle.write(payload)
            handle.close()
            with fitz.open(handle.name) as document:
                page_count = document.page_count
                metadata_title = str((document.metadata or {}).get("title") or "").strip()
            parsed = extract_sections_from_pdf(handle.name)
        finally:
            try:
                os.unlink(handle.name)
            except OSError:
                pass
        sections = [
            IngestSection(s.title, s.text, (s.page_numbers[0] + 1) if s.page_numbers else None)
            for s in parsed
        ]
        title = metadata_title
        if not title and sections and sections[0].title not in ("Preamble", "Full Document"):
            title = sections[0].title
        if not title and sections:
            title = _first_line(sections[0].text)
        return _result(self, sections, title=title, page_count=page_count)


class MarkdownIngestor:
    name = "markdown"
    version = "1"
    media_type = "text/markdown"
    extensions = (".md", ".markdown")

    _HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
    _LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")

    def available(self) -> bool:
        return True

    def parse(self, payload: bytes, filename: str) -> IngestResult:
        warnings: List[str] = []
        text = _decode(payload, warnings)
        sections: List[IngestSection] = []
        title, current, lines, in_fence = "", "Preamble", [], False
        for raw in text.splitlines():
            if raw.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            match = self._HEADING.match(raw)
            if match:
                sections.append(IngestSection(current, "\n".join(lines).strip()))
                current, lines = match.group(2), []
                if not title and len(match.group(1)) == 1:
                    title = current
                continue
            cleaned = self._LINK.sub(r"\1", raw)
            cleaned = re.sub(r"[*_`]+", "", cleaned).strip()
            if cleaned.startswith(">"):
                cleaned = cleaned.lstrip("> ")
            lines.append(cleaned)
        sections.append(IngestSection(current, "\n".join(lines).strip()))
        return _result(self, sections, title=title, warnings=warnings)


class _HtmlText(HTMLParser):
    _SKIP = {"script", "style", "noscript", "nav", "footer", "header", "svg", "template"}
    _HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
    _BLOCKS = {"p", "div", "li", "br", "tr", "section", "article", "blockquote", "pre", "dd", "dt"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.h1 = ""
        self.sections: List[IngestSection] = []
        self._current = "Preamble"
        self._buffer: List[str] = []
        self._heading: Optional[List[str]] = None
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self._SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self._HEADINGS and not self._skip:
            self._flush()
            self._heading = []
        elif tag in self._BLOCKS:
            self._buffer.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self._HEADINGS and self._heading is not None:
            text = " ".join("".join(self._heading).split())
            self._current = text or self._current
            if tag == "h1" and not self.h1:
                self.h1 = text
            self._heading = None
        elif tag in self._BLOCKS:
            self._buffer.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif self._skip:
            return
        elif self._heading is not None:
            self._heading.append(data)
        else:
            self._buffer.append(data)

    def _flush(self) -> None:
        raw = "".join(self._buffer)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        self.sections.append(IngestSection(self._current, "\n".join(line for line in lines if line)))
        self._buffer = []

    def close(self) -> None:
        super().close()
        self._flush()


class HtmlIngestor:
    name = "html"
    version = "1"
    media_type = "text/html"
    extensions = (".html", ".htm")

    def available(self) -> bool:
        return True

    def parse(self, payload: bytes, filename: str) -> IngestResult:
        warnings: List[str] = []
        parser = _HtmlText()
        parser.feed(_decode(payload, warnings))
        parser.close()
        title = " ".join(parser.title.split()) or parser.h1
        return _result(self, parser.sections, title=title, warnings=warnings)


class TextIngestor:
    name = "text"
    version = "1"
    media_type = "text/plain"
    extensions = (".txt", ".text")

    def available(self) -> bool:
        return True

    def parse(self, payload: bytes, filename: str) -> IngestResult:
        warnings: List[str] = []
        text = _decode(payload, warnings)
        title = _first_line(text)
        return _result(self, [IngestSection("Full Document", text.strip())], title=title, warnings=warnings)


class DocxIngestor:
    name = "python-docx"
    version = "1"
    media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    extensions = (".docx",)

    def available(self) -> bool:
        return importlib.util.find_spec("docx") is not None

    def parse(self, payload: bytes, filename: str) -> IngestResult:
        import docx

        document = docx.Document(io.BytesIO(payload))
        title = str(getattr(document.core_properties, "title", "") or "").strip()
        sections: List[IngestSection] = []
        current, lines = "Preamble", []
        for paragraph in document.paragraphs:
            text = paragraph.text.strip()
            if not text:
                continue
            style = str(getattr(paragraph.style, "name", "") or "")
            if style == "Title" or style.startswith("Heading"):
                sections.append(IngestSection(current, "\n".join(lines)))
                current, lines = text, []
                if not title and style in ("Title", "Heading 1"):
                    title = text
                continue
            lines.append(text)
        sections.append(IngestSection(current, "\n".join(lines)))
        return _result(self, sections, title=title)


INGESTORS: Tuple[Any, ...] = (PdfIngestor(), MarkdownIngestor(), HtmlIngestor(), TextIngestor(), DocxIngestor())


def capabilities() -> List[Dict[str, Any]]:
    return [
        {"parser": i.name, "version": i.version, "media_type": i.media_type,
         "extensions": list(i.extensions), "available": i.available()}
        for i in INGESTORS
    ]


def select_ingestor(filename: str, payload: bytes) -> Any:
    suffix = Path(filename or "").suffix.lower()
    if suffix in TABULAR_EXTENSIONS:
        raise IngestError(
            f"{suffix} files are datasets; upload them to /api/datasets/upload instead.",
            code="tabular",
        )
    if payload.startswith(b"%PDF-"):
        return INGESTORS[0]
    for ingestor in INGESTORS:
        if suffix in ingestor.extensions:
            return ingestor
    raise IngestError(
        f"Unsupported document type {suffix or '(none)'}; supported: "
        + ", ".join(ext for i in INGESTORS for ext in i.extensions),
        code="unsupported",
    )


def ingest_document(payload: bytes, filename: str, *, timeout_s: float = PARSE_TIMEOUT_S) -> IngestResult:
    """Parse an upload with the matching ingestor under size and time limits."""
    if not payload:
        raise IngestError("Uploaded file is empty.", code="empty")
    if len(payload) > MAX_INGEST_BYTES:
        raise IngestError(f"Upload exceeds {MAX_INGEST_BYTES // (1024 * 1024)} MB.", code="too_large")
    ingestor = select_ingestor(filename, payload)
    if not ingestor.available():
        raise IngestError(
            f"The {ingestor.name} parser is not installed.", code="unavailable", parser=ingestor.name
        )
    future = _EXECUTOR.submit(ingestor.parse, payload, filename)
    try:
        return future.result(timeout=timeout_s)
    except concurrent.futures.TimeoutError:
        future.cancel()
        return IngestResult(
            status="error", parser=ingestor.name, parser_version=ingestor.version,
            media_type=ingestor.media_type, warnings=[f"Parsing exceeded {timeout_s:.0f}s."],
        )
    except Exception as exc:  # noqa: BLE001 — a malformed file is a structured error
        return IngestResult(
            status="error", parser=ingestor.name, parser_version=ingestor.version,
            media_type=ingestor.media_type, warnings=[f"{type(exc).__name__}: {exc}"[:500]],
        )
