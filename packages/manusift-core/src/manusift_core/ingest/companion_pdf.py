"""Merge figures from companion supplementary PDFs into a ParsedDoc (lazy PyMuPDF)."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from manusift_primitives.path_utils import existing_dir_path, existing_file_path

from ..contracts import ExtractedImage, ParsedDoc

log = logging.getLogger(__name__)

_SI_PDF_RE = re.compile(r"(supplement|si[_-]|moesm|supporting.?info|appendix)", re.IGNORECASE)
_SI_PAGE_BASE = 10_000


def list_companion_pdfs(materials_dir: str | Path) -> list[Path]:
    mdir = existing_dir_path(materials_dir)
    if mdir is None:
        return []
    out: list[Path] = []
    for p in sorted(mdir.iterdir()):
        if not p.is_file():
            continue
        if p.suffix.lower() == ".pdf" and _SI_PDF_RE.search(p.name):
            out.append(p)
    return out


def extract_images_from_pdf(
    pdf_path: str | Path,
    *,
    images_dir: Path,
    page_base: int,
    source_tag: str,
) -> list[ExtractedImage]:
    """Best-effort raster extraction from a supplementary PDF."""
    resolved_pdf = existing_file_path(pdf_path)
    if resolved_pdf is None:
        return []
    try:
        import pymupdf
    except Exception:  # noqa: BLE001
        return []
    from .pdf import _compute_phash, _extract_exif

    images: list[ExtractedImage] = []
    images_dir.mkdir(parents=True, exist_ok=True)
    try:
        doc = pymupdf.open(resolved_pdf)
    except Exception as exc:  # noqa: BLE001
        log.info("companion pdf open failed", extra={"path": str(pdf_path), "err": str(exc)})
        return []
    try:
        for page_index in range(len(doc)):
            page = doc[page_index]
            for img_index, img_info in enumerate(page.get_images(full=True)):
                xref = int(img_info[0])
                try:
                    base = doc.extract_image(xref)
                except Exception as exc:  # noqa: BLE001
                    log.debug("extract_image failed for xref=%d: %s", xref, exc)
                    continue
                img_bytes = base["image"]
                width = int(base.get("width", 0) or 0)
                height = int(base.get("height", 0) or 0)
                if width < 64 or height < 64 or len(img_bytes) < 5 * 1024:
                    continue
                phash = _compute_phash(img_bytes, width=width, height=height)
                exif: dict[str, object] = dict(_extract_exif(img_bytes) or {})
                exif["source_pdf"] = source_tag
                exif["source_page"] = page_index
                ext = str(base.get("ext", "png") or "png")
                safe = re.sub(r"[^\w.\-]+", "_", source_tag)[:40]
                out = images_dir / f"si_{safe}_p{page_index:03d}_{img_index:03d}.{ext}"
                try:
                    out.write_bytes(img_bytes)
                    image_path: str | None = str(out)
                except OSError:
                    image_path = None
                images.append(
                    ExtractedImage(
                        page=page_base + page_index,
                        index=img_index,
                        xref=xref,
                        phash=phash,
                        width=width,
                        height=height,
                        bytes_size=len(img_bytes),
                        exif=exif,
                        image_path=image_path,
                    )
                )
    finally:
        doc.close()
    return images


def merge_companion_pdf_images(
    doc: ParsedDoc,
    materials_dir: str | Path,
    images_dir: Path,
) -> ParsedDoc:
    """Return a new :class:`ParsedDoc` with supplementary PDF figures appended."""
    pdfs = list_companion_pdfs(materials_dir)
    if not pdfs:
        return doc
    extra: list[ExtractedImage] = []
    for i, pdf in enumerate(pdfs):
        page_base = _SI_PAGE_BASE + i * 1000
        extra.extend(
            extract_images_from_pdf(
                pdf,
                images_dir=images_dir,
                page_base=page_base,
                source_tag=pdf.name,
            )
        )
    if not extra:
        return doc
    return ParsedDoc(
        trace_id=doc.trace_id,
        source_path=doc.source_path,
        text_blocks=doc.text_blocks,
        images=list(doc.images or []) + extra,
        metadata=dict(doc.metadata or {}),
        tables=list(doc.tables or []),
    )


__all__ = [
    "extract_images_from_pdf",
    "list_companion_pdfs",
    "merge_companion_pdf_images",
]
