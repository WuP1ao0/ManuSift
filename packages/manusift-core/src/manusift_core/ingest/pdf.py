"""PDF ingestion: text blocks, embedded images (fast or lossless reproduction mode), and tables."""

from __future__ import annotations

import io
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_dir_path, existing_file_path

from ..config import FigureMode, get_settings
from ..contracts import ExtractedImage, ExtractedTable, ParsedDoc, TextBlock
from ..runtime_cache import _page_has_giant_vector_stream, fast_phash_hex

log = logging.getLogger(__name__)

_MIN_PHASH_SIDE = 16
_MAX_DECOMPRESS_PIXELS = 25_000_000


def _images_dir(trace_id: str, workspace_dir: Path) -> Path:
    d = workspace_dir / trace_id / "steps" / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _compute_phash(
    image_bytes: bytes,
    *,
    width: int = 0,
    height: int = 0,
) -> str | None:
    """Fast 64-bit DCT perceptual hash via lazy OpenCV C++ decode + DCT."""
    if (width and width < _MIN_PHASH_SIDE) or (height and height < _MIN_PHASH_SIDE):
        return None
    import cv2
    import numpy as np

    try:
        buf = np.frombuffer(image_bytes, dtype=np.uint8)
        flag = cv2.IMREAD_GRAYSCALE
        if len(image_bytes) >= 2 and image_bytes[0] == 0xFF and image_bytes[1] == 0xD8:
            max_dim = max(width, height)
            if max_dim >= 2560 or (max_dim == 0 and len(image_bytes) >= 900_000):
                flag = cv2.IMREAD_REDUCED_GRAYSCALE_8
            elif max_dim >= 1024 or (max_dim == 0 and len(image_bytes) >= 200_000):
                flag = cv2.IMREAD_REDUCED_GRAYSCALE_4
            elif max_dim >= 512 or (max_dim == 0 and len(image_bytes) >= 65_000):
                flag = cv2.IMREAD_REDUCED_GRAYSCALE_2
        gray = cv2.imdecode(buf, flag)
    except Exception:  # noqa: BLE001
        gray = None
    if gray is not None and gray.size > 0:
        return fast_phash_hex(gray, min_side=_MIN_PHASH_SIDE)

    try:
        from PIL import Image, UnidentifiedImageError

        with Image.open(io.BytesIO(image_bytes)) as img:
            if int(img.width) * int(img.height) > 40_000_000:
                return None
            img.draft("L", (256, 256))
            arr = np.asarray(img.convert("L"), dtype=np.uint8)
            return fast_phash_hex(arr, min_side=_MIN_PHASH_SIDE)
    except (ImportError, UnidentifiedImageError, OSError, ValueError):
        return None


def _extract_exif(image_bytes: bytes) -> dict[str, str]:
    """Best-effort EXIF read with fast byte pre-check."""
    if b"Exif" not in image_bytes[:65536] and b"eXIf" not in image_bytes[:65536]:
        return {}
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            exif = img.getexif()
            if not exif:
                return {}
            return {str(k): str(v) for k, v in exif.items()}
    except Exception:  # noqa: BLE001
        return {}


def _extract_page_uri_links(page: Any, page_index: int) -> list[dict[str, Any]]:
    """Extract HTTP(S) PDF ``/URI`` annotations with rounded bbox and visible anchor text."""
    try:
        raw_links = page.get_links() or ()
    except Exception:  # noqa: BLE001
        return []

    collected: list[dict[str, Any]] = []
    for link in raw_links:
        if not isinstance(link, dict):
            continue
        uri = str(link.get("uri") or "").strip()
        if not uri.lower().startswith(("http://", "https://")):
            continue

        bbox: list[float] | None = None
        anchor_text = ""
        rect = link.get("from")
        if rect is not None:
            try:
                coords = tuple(rect)
                if len(coords) == 4:
                    bbox = [round(float(c), 2) for c in coords]
                    try:
                        raw_tb = page.get_textbox(rect)
                        if raw_tb:
                            anchor_text = " ".join(str(raw_tb).split())[:120]
                    except Exception:  # noqa: BLE001
                        anchor_text = ""
            except Exception:  # noqa: BLE001
                bbox = None

        collected.append(
            {
                "uri": uri,
                "page": page_index,
                "bbox": bbox,
                "anchor_text": anchor_text,
            }
        )
    return collected


def parse_pdf(
    pdf_path: str | Path,
    trace_id: str,
    workspace_dir: Path | None = None,
    *,
    figure_mode: FigureMode | None = None,
    companion_paths: Sequence[str | Path] | None = None,
) -> ParsedDoc:
    """Open a PDF and extract text blocks, images, metadata, and tables.

    In ``figure_mode="reproduction"`` (the v0.4 default), skips the legacy
    28-raster decode cap and 384px strided downsampling so embedded figures are
    preserved losslessly for panel cropping and curve digitization.
    """
    resolved_pdf = existing_file_path(pdf_path)
    if resolved_pdf is None:
        raise FileNotFoundError(str(pdf_path))
    pdf_file = resolved_pdf

    import cv2
    import numpy as np
    import pymupdf

    effective_mode: FigureMode = figure_mode or get_settings().figure_mode
    repro_mode = effective_mode == "reproduction"

    text_blocks: list[TextBlock] = []
    raw_uri_links: list[dict[str, Any]] = []
    images: list[ExtractedImage] = []
    images_dir: Path | None = (
        _images_dir(trace_id, workspace_dir) if workspace_dir is not None else None
    )
    skipped_rasters_capped = 0

    with pymupdf.open(pdf_file) as doc:
        if doc.is_encrypted:
            raise RuntimeError("PDF is encrypted; ManuSift cannot read it")

        xref_cache: dict[int, tuple[int, int, int, str | None, dict[str, Any], str | None]] = {}
        decoded_rasters = 0
        min_extract_side = _MIN_PHASH_SIDE if (repro_mode or len(doc) <= 2) else 48

        for page_index in range(len(doc)):
            page = doc[page_index]

            for block in page.get_text("blocks"):
                x0, y0, x1, y1, text, *_ = block
                text_blocks.append(
                    TextBlock(
                        page=page_index,
                        bbox=(float(x0), float(y0), float(x1), float(y1)),
                        text=str(text).strip(),
                    )
                )

            raw_uri_links.extend(_extract_page_uri_links(page, page_index))

            page_imgs = page.get_images(full=True)
            fill_rects: list[tuple[float, float, float, float]] = []
            if page_imgs and (
                repro_mode
                or len(doc) <= 2
                or (
                    len(page_imgs) <= 24
                    and not _page_has_giant_vector_stream(doc, page, limit=80_000)
                )
            ):
                try:
                    fill_rects = [
                        (
                            round(float(bb[0]), 2),
                            round(float(bb[1]), 2),
                            round(float(bb[2]), 2),
                            round(float(bb[3]), 2),
                        )
                        for op, bb in page.get_bboxlog()
                        if op == "fill-image" and (bb[2] - bb[0]) > 0 and (bb[3] - bb[1]) > 0
                    ]
                except Exception:  # noqa: BLE001
                    fill_rects = []

            for img_index, img_info in enumerate(page_imgs):
                xref = int(img_info[0])
                img_bbox: tuple[float, float, float, float] | None = (
                    fill_rects[img_index] if img_index < len(fill_rects) else None
                )
                info_w = int(img_info[2]) if len(img_info) > 2 and img_info[2] else 0
                info_h = int(img_info[3]) if len(img_info) > 3 and img_info[3] else 0
                img_filter = str(img_info[8]) if len(img_info) > 8 and img_info[8] else ""

                cached = xref_cache.get(xref)
                too_small_or_bomb = (
                    info_w > 0
                    and info_h > 0
                    and (
                        info_w < min_extract_side
                        or info_h < min_extract_side
                        or info_w * info_h > _MAX_DECOMPRESS_PIXELS
                    )
                )
                fast_cap_hit = (not repro_mode) and (
                    decoded_rasters >= 20
                    and (info_w < 128 or info_h < 128 or decoded_rasters >= 28)
                )

                if cached is not None:
                    width, height, bytes_size, phash, exif, image_path = cached
                elif too_small_or_bomb or fast_cap_hit:
                    if fast_cap_hit:
                        skipped_rasters_capped += 1
                    width, height, bytes_size, phash, exif, image_path = (
                        info_w,
                        info_h,
                        0,
                        None,
                        {},
                        None,
                    )
                    xref_cache[xref] = (width, height, bytes_size, phash, exif, image_path)
                elif (
                    img_filter != "DCTDecode"
                    and info_w >= _MIN_PHASH_SIDE
                    and info_h >= _MIN_PHASH_SIDE
                ):
                    decoded_rasters += 1
                    try:
                        pix = pymupdf.Pixmap(doc, xref)
                        width, height = int(pix.width), int(pix.height)
                        if pix.n not in (1, 3, 4) or (
                            pix.colorspace and pix.colorspace.n not in (1, 3)
                        ):
                            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                            pix.height, pix.width, pix.n
                        )
                        if pix.n == 4:
                            arr = arr[:, :, :3]
                        elif pix.n == 2:
                            arr = arr[:, :, :1]
                        if repro_mode:
                            arr_work = arr
                        else:
                            mx_dim = max(arr.shape[0], arr.shape[1])
                            if mx_dim > 384:
                                step = max(1, mx_dim // 384)
                                arr_work = arr[::step, ::step]
                            else:
                                arr_work = arr
                        if arr_work.ndim == 3 and arr_work.shape[2] == 3:
                            gray_arr = cv2.cvtColor(arr_work, cv2.COLOR_RGB2GRAY)
                            save_arr = cv2.cvtColor(arr_work, cv2.COLOR_RGB2BGR)
                        else:
                            gray_arr = arr_work[:, :, 0] if arr_work.ndim == 3 else arr_work
                            save_arr = gray_arr
                        phash = fast_phash_hex(gray_arr, min_side=_MIN_PHASH_SIDE)
                        exif = {}
                        bytes_size = int(width * height * max(1, pix.n))
                        image_path = None
                        if images_dir is not None:
                            out_path = images_dir / f"p{page_index:03d}_{img_index:03d}.png"
                            try:
                                png_level = 1 if repro_mode else 0
                                ok, enc = cv2.imencode(
                                    ".png",
                                    save_arr,
                                    [int(cv2.IMWRITE_PNG_COMPRESSION), png_level],
                                )
                                if ok:
                                    raw_out = enc.tobytes()
                                    out_path.write_bytes(raw_out)
                                    bytes_size = len(raw_out)
                                    image_path = str(out_path)
                            except OSError as exc:
                                log.warning(
                                    "failed to persist extracted image",
                                    extra={"path": str(out_path), "err": str(exc)},
                                )
                        xref_cache[xref] = (width, height, bytes_size, phash, exif, image_path)
                    except Exception:  # noqa: BLE001
                        extracted = _extract_raw_xref_image(
                            doc, xref, page_index, img_index, images_dir
                        )
                        if extracted is None:
                            continue
                        width, height, bytes_size, phash, exif, image_path = extracted
                        xref_cache[xref] = extracted
                else:
                    decoded_rasters += 1
                    extracted = _extract_raw_xref_image(
                        doc, xref, page_index, img_index, images_dir
                    )
                    if extracted is None:
                        continue
                    width, height, bytes_size, phash, exif, image_path = extracted
                    xref_cache[xref] = extracted

                images.append(
                    ExtractedImage(
                        page=page_index,
                        index=img_index,
                        xref=xref,
                        phash=phash,
                        width=width,
                        height=height,
                        bytes_size=bytes_size,
                        exif=exif,
                        image_path=image_path,
                        bbox=img_bbox,
                    )
                )

        raw_uri_links.sort(
            key=lambda e: (
                int(e["page"]),
                float(e["bbox"][1]) if e["bbox"] else 0.0,
                float(e["bbox"][0]) if e["bbox"] else 0.0,
                str(e["uri"]),
            )
        )
        pdf_uri_links: list[dict[str, Any]] = []
        seen_page_uris: dict[tuple[int, str], dict[str, Any]] = {}
        for entry in raw_uri_links:
            dedup_key = (int(entry["page"]), str(entry["uri"]).lower())
            existing = seen_page_uris.get(dedup_key)
            if existing is None:
                seen_page_uris[dedup_key] = entry
                pdf_uri_links.append(entry)
            elif not existing["anchor_text"] and entry["anchor_text"]:
                existing["anchor_text"] = entry["anchor_text"]

        metadata: dict[str, Any] = dict(doc.metadata or {})
        metadata["figure_mode"] = effective_mode
        metadata["source_kind"] = "pdf"
        if pdf_uri_links:
            metadata["pdf_uri_links"] = pdf_uri_links
        if skipped_rasters_capped > 0:
            metadata["rasters_capped_count"] = skipped_rasters_capped

        tables = _extract_tables(
            doc,
            pdf_file,
            trace_id,
            workspace_dir,
            text_blocks=text_blocks,
            companion_paths=companion_paths,
        )

    if companion_paths and images_dir is not None:
        from .companion_pdf import extract_images_from_pdf

        si_base = 10_000
        for cp_raw in companion_paths:
            cp = existing_file_path(cp_raw)
            if (
                cp is not None
                and cp.suffix.lower() == ".pdf"
                and cp.resolve() != pdf_file.resolve()
            ):
                images.extend(
                    extract_images_from_pdf(
                        cp,
                        images_dir=images_dir,
                        page_base=si_base,
                        source_tag=cp.name,
                    )
                )
                si_base += 1000

    log.info(
        "pdf parsed",
        extra={
            "pages": len({b.page for b in text_blocks}) if text_blocks else 0,
            "images": len(images),
            "tables": len(tables),
            "figure_mode": effective_mode,
        },
    )

    return ParsedDoc(
        trace_id=trace_id,
        source_path=str(pdf_file),
        text_blocks=text_blocks,
        images=images,
        metadata=metadata,
        tables=tables,
    )


def _extract_raw_xref_image(
    doc: Any,
    xref: int,
    page_index: int,
    img_index: int,
    images_dir: Path | None,
) -> tuple[int, int, int, str | None, dict[str, Any], str | None] | None:
    try:
        base = doc.extract_image(xref)
    except Exception as exc:  # noqa: BLE001
        log.warning("failed to extract image", extra={"xref": xref, "err": str(exc)})
        return None
    img_bytes = base["image"]
    width = int(base.get("width", 0) or 0)
    height = int(base.get("height", 0) or 0)
    bytes_size = len(img_bytes)
    phash = _compute_phash(img_bytes, width=width, height=height)
    exif: dict[str, Any] = _extract_exif(img_bytes)
    image_path: str | None = None
    if images_dir is not None:
        ext = str(base.get("ext", "png") or "png")
        out_path = images_dir / f"p{page_index:03d}_{img_index:03d}.{ext}"
        try:
            out_path.write_bytes(img_bytes)
            image_path = str(out_path)
        except OSError as exc:
            log.warning(
                "failed to persist extracted image",
                extra={"path": str(out_path), "err": str(exc)},
            )
    return width, height, bytes_size, phash, exif, image_path


def _extract_tables(
    pdf_doc: Any,
    pdf_path: Path,
    trace_id: str,
    workspace_dir: Path | None,
    *,
    text_blocks: list[TextBlock] | None = None,
    companion_paths: Sequence[str | Path] | None = None,
) -> list[ExtractedTable]:
    """Pull PDF-native, companion tabular, and text-stat tables into one anchored list."""
    out: list[ExtractedTable] = []

    try:
        from .pdf_tables import extract_pdf_tables

        out.extend(extract_pdf_tables(pdf_doc, pdf_path, text_blocks=text_blocks))
    except Exception as exc:  # noqa: BLE001
        log.info("pdf table scan failed", extra={"err": str(exc)})

    from .xlsx import discover_companion_files, parse_data_file

    seen: set[str] = set()
    if companion_paths is not None:
        explicit_files: list[Path] = []
        for raw_cp in companion_paths:
            cp = existing_file_path(raw_cp)
            if cp is not None:
                explicit_files.append(cp)
        for fp in sorted(explicit_files, key=lambda p: str(p.resolve())):
            sp = str(fp.resolve())
            if sp in seen or fp.suffix.lower() == ".pdf":
                continue
            seen.add(sp)
            try:
                out.extend(parse_data_file(fp))
            except Exception as exc:  # noqa: BLE001
                log.info("companion file parse failed", extra={"file": sp, "err": str(exc)})
    else:
        candidate_dirs: list[Path] = []
        has_materials = False
        if workspace_dir is not None:
            m = existing_dir_path(workspace_dir / trace_id / "inputs" / "materials")
            if m is not None:
                candidate_dirs.append(m)
                has_materials = True
        if not has_materials:
            parent_dir = existing_dir_path(pdf_path.parent)
            if parent_dir is not None:
                candidate_dirs.append(parent_dir)
        for d in candidate_dirs:
            for fp in discover_companion_files(d, extract_archives_to=d / "_archives"):
                sp = str(fp.resolve())
                if sp in seen:
                    continue
                seen.add(sp)
                try:
                    out.extend(parse_data_file(fp))
                except Exception as exc:  # noqa: BLE001
                    log.info("companion file parse failed", extra={"file": sp, "err": str(exc)})

    try:
        from .table_extractor import extract_tables_from_text

        if text_blocks is not None:
            text_blocks_for_stat = [
                TextBlock(page=int(b.page) + 1, bbox=b.bbox, text=b.text)
                for b in text_blocks
                if b.text and b.text.strip()
            ]
        else:
            text_blocks_for_stat = []
            for p_index in range(len(pdf_doc)):
                page = pdf_doc[p_index]
                try:
                    for blk in page.get_text("blocks") or []:
                        if not blk or len(blk) < 5:
                            continue
                        x0, y0, x1, y1, txt = blk[:5]
                        if txt and str(txt).strip():
                            text_blocks_for_stat.append(
                                TextBlock(page=p_index + 1, bbox=(x0, y0, x1, y1), text=str(txt))
                            )
                except Exception as exc:  # noqa: BLE001
                    log.debug("page get_text blocks failed on page %d: %s", p_index, exc)
                    continue
        stat_tables = extract_tables_from_text(text_blocks_for_stat, source_path=str(pdf_path))
        out.extend(stat_tables)
    except Exception as exc:  # noqa: BLE001
        log.info("pdf-text stat extraction failed: %s", exc)

    try:
        from ..extract.anchors import anchor_tables_to_pdf

        out = anchor_tables_to_pdf(out, text_blocks)
    except Exception as exc:  # noqa: BLE001
        log.debug("anchor_tables_to_pdf failed: %s", exc)

    return out


__all__ = ["parse_pdf"]
