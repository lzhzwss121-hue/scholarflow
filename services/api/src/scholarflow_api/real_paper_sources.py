"""Read a pinned PDF from the explicit offline manifest; no library lookup or URL fetch."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from scholarflow_api.full_text import PDF_MAX_BYTES, extract_pdf_pages, parse_pdf_bytes
from scholarflow_api.rag_index import PaperChunkRecord, build_paper_chunks, parse_located_text_blocks
from scholarflow_api.real_paper_prediction_runner import (
    CaseBlockedError, RealPaperResource, RealPaperResourceManifest,
    _pdf_page_count, _resolve_resource_path, load_resource_manifest, validate_resource_identity,
)


@dataclass(frozen=True)
class FixedSource:
    text: str
    chunks: list[PaperChunkRecord]
    all_pages: list[str]


class SourceError(ValueError):
    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(message)


def read_manifest(path: Path) -> RealPaperResourceManifest:
    try:
        return load_resource_manifest(path)
    except (OSError, ValueError) as error:
        # Pydantic inputs and OS errors can contain private paths from the manifest.
        raise ValueError("invalid or unreadable real-paper resource manifest") from error


def fixed_source(resource: RealPaperResource, manifest_path: Path, cache_root: str) -> FixedSource:
    try:
        validate_resource_identity(resource)
        path = _resolve_resource_path(resource, manifest_path, cache_root)
    except (OSError, RuntimeError, ValueError) as error:
        raise SourceError("identity_mismatch", "invalid fixed resource identity or path") from error
    try:
        if not path.is_file():
            raise FileNotFoundError()
        with path.open("rb") as stream:
            payload = stream.read(PDF_MAX_BYTES + 1)
    except OSError as error:
        raise SourceError("missing_resource", "fixed local PDF file is missing or unreadable") from error
    if len(payload) > PDF_MAX_BYTES:
        raise SourceError("unverified_text", "fixed local PDF exceeds parser size limit")
    if hashlib.sha256(payload).hexdigest() != resource.sha256.lower():
        raise SourceError("hash_mismatch", "SHA-256 does not match fixed local PDF")
    try:
        physical_pages = _pdf_page_count(payload)
    except CaseBlockedError as error:
        raise SourceError("unverified_text", "cannot inspect physical PDF pages") from error
    if physical_pages != resource.page_count:
        raise SourceError("page_count_mismatch", "source_page_count does not match fixed local PDF")
    extracted = parse_pdf_bytes(payload, pdf_url=resource.source_url, source="user_uploaded_pdf")
    if not extracted.is_extracted:
        raise SourceError("unverified_text", "fixed local PDF is not verified full_text")
    if extracted.page_count != resource.page_count:
        raise SourceError("page_count_mismatch", "source_page_count does not match fixed local PDF")
    pages = extract_pdf_pages(payload)
    if len(pages) != resource.page_count or not all(page.strip() for page in pages):
        raise SourceError("unlocatable_text", "not all physical pages have a text layer")
    blocks = parse_located_text_blocks(extracted.text)
    if any(not b.page or b.page > len(pages) for b in blocks):
        raise SourceError("unlocatable_text", "indexed page outside physical page count")
    chunks = build_paper_chunks(
        project_id="offline-source-check", paper_id=resource.paper_id, text=extracted.text,
        source="pdf.full_text", source_origin="user_uploaded_pdf",
        evidence_level="full_text", evidence_verified=True, title=resource.title,
        parser_version="pypdf.v1", doi=resource.doi, arxiv_id=resource.arxiv_id,
        openalex_id=resource.openalex_id, canonical_work_id="", now="",
    )
    if not chunks or any(c.page_start is None or c.section in {"", "unknown"} for c in chunks):
        raise SourceError("unlocatable_text", "fixed local PDF has missing or unlocatable full_text blocks")
    return FixedSource(extracted.text, chunks, pages)
