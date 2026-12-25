"""JSON-serializable core document contracts for Layer 1 (zero pickle, zero legacy fields)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


def _to_bbox4(val: Any) -> tuple[float, float, float, float]:
    seq = list(val)
    if len(seq) != 4:
        raise ValueError(f"Expected 4-element bbox, got {val!r}")
    return (float(seq[0]), float(seq[1]), float(seq[2]), float(seq[3]))


def _opt_bbox4(val: Any) -> tuple[float, float, float, float] | None:
    if val is None:
        return None
    return _to_bbox4(val)


@dataclass(frozen=True)
class TextBlock:
    """Positioned text block extracted from a manuscript page or source section."""

    page: int
    bbox: tuple[float, float, float, float]
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": int(self.page),
            "bbox": [float(v) for v in self.bbox],
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TextBlock:
        raw_bbox = data.get("bbox")
        bbox = _to_bbox4(raw_bbox) if raw_bbox is not None else (0.0, 0.0, 0.0, 0.0)
        return cls(
            page=int(data.get("page", 0)),
            bbox=bbox,
            text=str(data.get("text", "")),
        )


@dataclass(frozen=True)
class ExtractedImage:
    """Embedded raster image extracted from a PDF or companion document."""

    page: int
    index: int
    xref: int
    phash: str | None
    width: int
    height: int
    bytes_size: int
    exif: dict[str, Any] = field(default_factory=dict)
    image_path: str | None = None
    bbox: tuple[float, float, float, float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": int(self.page),
            "index": int(self.index),
            "xref": int(self.xref),
            "phash": self.phash,
            "width": int(self.width),
            "height": int(self.height),
            "bytes_size": int(self.bytes_size),
            "exif": dict(self.exif),
            "image_path": self.image_path,
            "bbox": [float(v) for v in self.bbox] if self.bbox is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExtractedImage:
        raw_path = data.get("image_path")
        raw_phash = data.get("phash")
        return cls(
            page=int(data.get("page", 0)),
            index=int(data.get("index", 0)),
            xref=int(data.get("xref", 0)),
            phash=str(raw_phash) if raw_phash is not None else None,
            width=int(data.get("width", 0)),
            height=int(data.get("height", 0)),
            bytes_size=int(data.get("bytes_size", 0)),
            exif=dict(data.get("exif") or {}),
            image_path=str(raw_path) if raw_path is not None else None,
            bbox=_opt_bbox4(data.get("bbox")),
        )


@dataclass(frozen=True)
class ExtractedTable:
    """Structured table extracted from PDF, LaTeX, spreadsheet, CSV/TSV, or JSON."""

    table_id: str
    source_kind: str
    source_path: str
    sheet_name: str
    source_index: int
    headers: list[str]
    rows: list[list[str]]
    fig_name: str = ""
    bbox: dict[str, int] | None = None
    highlighted_cells: list[dict[str, Any]] = field(default_factory=list)
    pdf_page: int | None = None
    truncation_info: dict[str, Any] = field(default_factory=dict)
    row_source_numbers: list[int] = field(default_factory=list)
    col_source_offset: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "source_kind": self.source_kind,
            "source_path": self.source_path,
            "sheet_name": self.sheet_name,
            "source_index": int(self.source_index),
            "headers": [str(h) for h in self.headers],
            "rows": [[str(c) for c in row] for row in self.rows],
            "fig_name": self.fig_name,
            "bbox": {str(k): int(v) for k, v in self.bbox.items()}
            if self.bbox is not None
            else None,
            "highlighted_cells": [dict(hc) for hc in self.highlighted_cells],
            "pdf_page": int(self.pdf_page) if self.pdf_page is not None else None,
            "truncation_info": dict(self.truncation_info),
            "row_source_numbers": [int(n) for n in self.row_source_numbers],
            "col_source_offset": int(self.col_source_offset),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExtractedTable:
        raw_bbox = data.get("bbox")
        bbox = (
            {str(k): int(v) for k, v in raw_bbox.items()} if isinstance(raw_bbox, Mapping) else None
        )
        raw_pdf_page = data.get("pdf_page")
        return cls(
            table_id=str(data.get("table_id", "")),
            source_kind=str(data.get("source_kind", "")),
            source_path=str(data.get("source_path", "")),
            sheet_name=str(data.get("sheet_name", "")),
            source_index=int(data.get("source_index", 0)),
            headers=[str(h) for h in (data.get("headers") or ())],
            rows=[[str(c) for c in row] for row in (data.get("rows") or ())],
            fig_name=str(data.get("fig_name", "")),
            bbox=bbox,
            highlighted_cells=[dict(hc) for hc in (data.get("highlighted_cells") or ())],
            pdf_page=int(raw_pdf_page) if raw_pdf_page is not None else None,
            truncation_info=dict(data.get("truncation_info") or {}),
            row_source_numbers=[int(n) for n in (data.get("row_source_numbers") or ())],
            col_source_offset=int(data.get("col_source_offset", 0)),
        )


@dataclass(frozen=True)
class ParsedDoc:
    """Normalized manuscript representation passed between ingestion, extraction, and verifiers."""

    trace_id: str
    source_path: str
    text_blocks: list[TextBlock]
    images: list[ExtractedImage]
    metadata: dict[str, Any]
    tables: list[ExtractedTable] = field(default_factory=list)

    @property
    def page_count(self) -> int:
        if not self.text_blocks:
            return 0
        return max(b.page for b in self.text_blocks) + 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "source_path": self.source_path,
            "page_count": self.page_count,
            "text_blocks": [b.to_dict() for b in self.text_blocks],
            "images": [im.to_dict() for im in self.images],
            "metadata": dict(self.metadata),
            "tables": [t.to_dict() for t in self.tables],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ParsedDoc:
        return cls(
            trace_id=str(data.get("trace_id", "")),
            source_path=str(data.get("source_path", "")),
            text_blocks=[TextBlock.from_dict(b) for b in (data.get("text_blocks") or ())],
            images=[ExtractedImage.from_dict(im) for im in (data.get("images") or ())],
            metadata=dict(data.get("metadata") or {}),
            tables=[ExtractedTable.from_dict(t) for t in (data.get("tables") or ())],
        )


__all__ = [
    "ExtractedImage",
    "ExtractedTable",
    "ParsedDoc",
    "TextBlock",
]
