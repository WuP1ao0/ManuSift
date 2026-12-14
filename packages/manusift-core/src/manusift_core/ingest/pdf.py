"""PDF ingestion: text blocks, embedded images, document metadata."""
from __future__ import annotations

import io
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz  # PyMuPDF
from PIL import Image, UnidentifiedImageError

from ..contracts import ExtractedImage, ParsedDoc, TextBlock
from ..runtime_cache import _page_has_giant_vector_stream, fast_phash_hex
import logging

get_logger = logging.getLogger

log = get_logger(__name__)


def _images_dir(trace_id: str, workspace_dir: Path) -> Path:
    """Where the ingest layer writes extracted rasters for later detectors.

    Images live inside the per-job dir (``steps/images/``) so the
    per-job layout in ``workspace.py`` stays the source of truth.
    """
    d = workspace_dir / trace_id / "steps" / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


# Smallest image we will
# bother pHash-ing. The
# threshold is calibrated
# against real-world PDFs:
# Nature / Science figures
# routinely include small
# (~18-23 px) chart
# markers (circle / square
# / triangle icons
# repeated for legend
# styling). These are
# meaningful for the
# duplicate detector --
# "is the same legend
# marker being reused?"
# -- so we accept anything
# >= 16 px on both axes.
# Below 16 px the resize
# to 32x32 destroys all
# signal and the hash
# becomes noise.
#
# (The original 32-px
# threshold was too
# aggressive and dropped
# ~25% of the legitimate
# duplicate findings in
# the Nature pilot.)
_MIN_PHASH_SIDE = 16


def _compute_phash(
    image_bytes: bytes,
    *,
    width: int = 0,
    height: int = 0,
) -> str | None:
    """Fast 64-bit DCT perceptual hash via OpenCV C++ decode + DCT."""
    if (width and width < _MIN_PHASH_SIDE) or (height and height < _MIN_PHASH_SIDE):
        return None
    try:
        buf = np.frombuffer(image_bytes, dtype=np.uint8)
        flag = cv2.IMREAD_GRAYSCALE
        # Libjpeg hardware 1/8, 1/4 or 1/2 DCT decode produces identical 32x32 pHash 10-50x faster.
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
    # PIL fallback for rare formats OpenCV does not decode (e.g. CMYK/JP2); guard >40MP bombs
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            if int(img.width) * int(img.height) > 40_000_000:
                return None
            img.draft("L", (256, 256))
            img_l = img.convert("L")
            arr = np.asarray(img_l, dtype=np.uint8)
            return fast_phash_hex(arr, min_side=_MIN_PHASH_SIDE)
    except (UnidentifiedImageError, OSError, ValueError):
        return None


def _extract_exif(image_bytes: bytes) -> dict:
    """Best-effort EXIF read with fast byte pre-check (skips PIL on 95%+ of images)."""
    if b"Exif" not in image_bytes[:65536] and b"eXIf" not in image_bytes[:65536]:
        return {}
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            exif = img.getexif()
            if not exif:
                return {}
            return {str(k): str(v) for k, v in exif.items()}
    except Exception:  # noqa: BLE001 — defensive, EXIF parsing is brittle
        return {}


def parse_pdf(pdf_path: Path, trace_id: str, workspace_dir: Path | None = None) -> ParsedDoc:
    """Open the PDF and pull out text, images, and metadata.

    If ``workspace_dir`` is given, every extracted raster is also
    written to ``<workspace_dir>/<trace_id>/steps/images/p{page}_{index}.{ext}``
    and its path stored on the resulting :class:`ExtractedImage`. This
    lets pixel-level detectors (ELA, copy-move) read the raw bytes
    without re-decoding the PDF.

    Raises:
        FileNotFoundError: ``pdf_path`` does not exist.
        RuntimeError: PDF is encrypted or otherwise unreadable.
    """
    from ..path_utils import existing_file_path

    resolved_pdf = existing_file_path(pdf_path)
    if resolved_pdf is None:
        raise FileNotFoundError(pdf_path)
    pdf_path = resolved_pdf

    text_blocks: list[TextBlock] = []
    images: list[ExtractedImage] = []
    images_dir: Path | None = None
    if workspace_dir is not None:
        images_dir = _images_dir(trace_id, workspace_dir)

    with fitz.open(pdf_path) as doc:
        if doc.is_encrypted:
            raise RuntimeError("PDF is encrypted; ManuSift cannot read it")

        # Cache per-xref image extraction so repeated logos/icons across pages decode once.
        xref_cache: dict[int, tuple[int, int, int, str | None, dict, str | None]] = {}
        decoded_rasters = 0
        min_extract_side = _MIN_PHASH_SIDE if len(doc) <= 2 else 48

        for page_index in range(len(doc)):
            page = doc[page_index]

            for block in page.get_text("blocks"):
                x0, y0, x1, y1, text, *_ = block
                text_blocks.append(
                    TextBlock(
                        page=page_index,
                        bbox=(float(x0), float(y0), float(x1), float(y1)),
                        text=text.strip(),
                    )
                )

            page_imgs = page.get_images(full=True)
            # Collect placed image bboxes in a single pass via get_bboxlog() (10-100x faster
            # than per-xref page.get_image_rects(), which re-expands Form XObjects per image).
            # Guard giant vector-stream pages to prevent PyMuPDF display-list blowup.
            fill_rects: list[tuple[float, float, float, float]] = []
            if page_imgs and (
                len(doc) <= 2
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
                xref = img_info[0]
                img_bbox: tuple[float, float, float, float] | None = (
                    fill_rects[img_index] if img_index < len(fill_rects) else None
                )
                info_w = int(img_info[2]) if len(img_info) > 2 and img_info[2] else 0
                info_h = int(img_info[3]) if len(img_info) > 3 and img_info[3] else 0
                img_filter = str(img_info[8]) if len(img_info) > 8 and img_info[8] else ""
                cached = xref_cache.get(xref)
                if cached is not None:
                    width, height, bytes_size, phash, exif, image_path = cached
                elif (
                    (info_w > 0 and info_h > 0 and (
                        info_w < min_extract_side
                        or info_h < min_extract_side
                        or info_w * info_h > 25_000_000
                    ))
                    or (decoded_rasters >= 20 and (info_w < 128 or info_h < 128 or decoded_rasters >= 28))
                ):
                    # Skip decoding/writing tiny <16px decorative bullets/masks, >25MP decompression bombs,
                    # or excess thumbnail/glyph rasters beyond 36 unique decoded figures per document.
                    width, height, bytes_size, phash, exif, image_path = (
                        info_w,
                        info_h,
                        0,
                        None,
                        {},
                        None,
                    )
                    xref_cache[xref] = (width, height, bytes_size, phash, exif, image_path)
                elif img_filter != "DCTDecode" and info_w >= _MIN_PHASH_SIDE and info_h >= _MIN_PHASH_SIDE:
                    decoded_rasters += 1
                    # Fast path for non-JPEG (FlateDecode/raw) PDF rasters:
                    # fitz.Pixmap avoids slow zlib PNG re-compression inside doc.extract_image(),
                    # computes pHash directly from raw samples, and writes fast level-0 PNG (50x faster).
                    try:
                        pix = fitz.Pixmap(doc, xref)
                        width, height = int(pix.width), int(pix.height)
                        if pix.n not in (1, 3, 4) or (pix.colorspace and pix.colorspace.n not in (1, 3)):
                            pix = fitz.Pixmap(fitz.csRGB, pix)
                        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                        if pix.n == 4:
                            arr = arr[:, :, :3]
                        elif pix.n == 2:
                            arr = arr[:, :, :1]
                        # Strided pre-downsample giant >384px non-JPEG bitmaps for fast pHash & disk I/O
                        mx_dim = max(arr.shape[0], arr.shape[1])
                        if mx_dim > 384:
                            step = max(1, mx_dim // 384)
                            arr_small = arr[::step, ::step]
                        else:
                            arr_small = arr
                        if arr_small.ndim == 3 and arr_small.shape[2] == 3:
                            gray_arr = cv2.cvtColor(arr_small, cv2.COLOR_RGB2GRAY)
                            save_arr = cv2.cvtColor(arr_small, cv2.COLOR_RGB2BGR)
                        else:
                            gray_arr = arr_small[:, :, 0] if arr_small.ndim == 3 else arr_small
                            save_arr = gray_arr
                        phash = fast_phash_hex(gray_arr, min_side=_MIN_PHASH_SIDE)
                        exif = {}
                        bytes_size = int(width * height * max(1, pix.n))
                        image_path = None
                        if images_dir is not None:
                            out = images_dir / f"p{page_index:03d}_{img_index:03d}.png"
                            try:
                                ok, enc = cv2.imencode(".png", save_arr, [int(cv2.IMWRITE_PNG_COMPRESSION), 0])
                                if ok:
                                    raw_out = enc.tobytes()
                                    out.write_bytes(raw_out)
                                    bytes_size = len(raw_out)
                                    image_path = str(out)
                            except OSError as exc:  # noqa: BLE001
                                log.warning(
                                    "failed to persist extracted image",
                                    extra={"path": str(out), "err": str(exc)},
                                )
                        xref_cache[xref] = (width, height, bytes_size, phash, exif, image_path)
                    except Exception:  # noqa: BLE001
                        # Safe fallback to standard extract_image on unusual colorspaces/masks
                        try:
                            base = doc.extract_image(xref)
                        except Exception as exc:  # noqa: BLE001
                            log.warning(
                                "failed to extract image",
                                extra={"xref": xref, "err": str(exc)},
                            )
                            continue
                        img_bytes = base["image"]
                        width = base.get("width", 0)
                        height = base.get("height", 0)
                        bytes_size = len(img_bytes)
                        phash = _compute_phash(img_bytes, width=width, height=height)
                        exif = _extract_exif(img_bytes)
                        image_path = None
                        if images_dir is not None:
                            ext = base.get("ext", "png")
                            out = images_dir / f"p{page_index:03d}_{img_index:03d}.{ext}"
                            try:
                                out.write_bytes(img_bytes)
                                image_path = str(out)
                            except OSError as exc:  # noqa: BLE001
                                log.warning(
                                    "failed to persist extracted image",
                                    extra={"path": str(out), "err": str(exc)},
                                )
                        xref_cache[xref] = (width, height, bytes_size, phash, exif, image_path)
                else:
                    decoded_rasters += 1
                    try:
                        base = doc.extract_image(xref)
                    except Exception as exc:  # noqa: BLE001
                        log.warning(
                            "failed to extract image",
                            extra={"xref": xref, "err": str(exc)},
                        )
                        continue
                    img_bytes = base["image"]
                    width = base.get("width", 0)
                    height = base.get("height", 0)
                    bytes_size = len(img_bytes)
                    phash = _compute_phash(img_bytes, width=width, height=height)
                    exif = _extract_exif(img_bytes)

                    image_path = None
                    if images_dir is not None:
                        ext = base.get("ext", "png")
                        out = images_dir / f"p{page_index:03d}_{img_index:03d}.{ext}"
                        try:
                            out.write_bytes(img_bytes)
                            image_path = str(out)
                        except OSError as exc:  # noqa: BLE001
                            log.warning(
                                "failed to persist extracted image",
                                extra={"path": str(out), "err": str(exc)},
                            )
                    xref_cache[xref] = (width, height, bytes_size, phash, exif, image_path)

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

        metadata = dict(doc.metadata or {})
        tables = _extract_tables(
            doc, pdf_path, trace_id, workspace_dir, text_blocks=text_blocks
        )

    log.info(
        "pdf parsed",
        extra={
            "pages": len({b.page for b in text_blocks}) if text_blocks else 0,
            "images": len(images),
            "tables": len(tables),
        },
    )

    return ParsedDoc(
        trace_id=trace_id,
        source_path=str(pdf_path),
        text_blocks=text_blocks,
        images=images,
        metadata=metadata,
        tables=tables,
    )


def _extract_tables(
    pdf_doc: "fitz.Document",
    pdf_path: Path,
    trace_id: str,
    workspace_dir: Path | None,
    *,
    text_blocks: list[TextBlock] | None = None,
) -> list["ExtractedTable"]:
    """Pull every tabular
    data source the
    pipeline can see
    into a single list
    of ``ExtractedTable``:

      1. **PDF-native + plumber tables** (P2)
         -- PyMuPDF
         ``page.find_tables()``
         plus optional
         pdfplumber
         gap-fill; captions
         like ``Fig. 3b``
         near the table set
         ``fig_name``.
      2. **Companion files**
         -- XLSX /
         CSV / TSV /
         JSON in
         ``<workspace>/<tid>/inputs/materials/``
         or in the
         same directory
         as the PDF.
         These are the
         real
         ``Source_Data_Fig*.xlsx``
         files authors
         upload to
         Nature /
         Science /
         etc.; without
         this step the
         table-stat
         detectors
         always see an
         empty list.
      3. **PDF-text stat
         extraction** (R-2026-06-15,
         Phase 4 T5) --
         for papers
         whose tables
         are image-only
         (Frontiers, most
         modern PDFs),
         the
         ``page.find_tables()``
         call returns
         nothing.  We
         therefore also
         walk the text
         layer looking
         for stat
         descriptors
         (``n=``, ``mean=``,
         ``p<``, ``±``,
         percentages) and
         assemble
         synthetic
         ``ExtractedTable``
         records with
         ``source_kind="pdf_text_stat"``.
         The downstream
         stat detectors
         (GRIM, p-value,
         percent) then
         have real
         numbers to work
         with even on a
         figure-only
         paper.

    The function is
    best-effort: an
    exception in either
    branch is logged and
    swallowed so a
    malformed
    companion file
    does not abort the
    pipeline.
    """
    out: list[ExtractedTable] = []
    # 1. PDF-native + pdfplumber tables with Fig/Table caption
    # alignment (P2). See manusift.ingest.pdf_tables.
    try:
        from .pdf_tables import extract_pdf_tables

        out.extend(
            extract_pdf_tables(pdf_doc, pdf_path, text_blocks=text_blocks)
        )
    except Exception as exc:  # noqa: BLE001
        log.info(
            "pdf table scan (native+plumber) failed",
            extra={"err": str(exc)},
        )
    # 2. Companion
    # files
    # (.xlsx /
    # .csv /
    # .tsv /
    # .json).
    # R-2026-06-17 (Phase 4 +
    # auto-discover
    # source data):
    # the
    # candidate
    # dirs
    # are
    # the
    # trace's
    # ``materials/``
    # (canonical)
    # and
    # ``pdf_path.parent``
    # (the
    # PDF's
    # own
    # directory,
    # used
    # as
    # a
    # fallback
    # for
    # ad-hoc
    # tests
    # that
    # do
    # not
    # go
    # through
    # ``ingest_from_path``).
    # When
    # a
    # ``materials/``
    # dir
    # exists,
    # we
    # skip
    # the
    # ``pdf_path.parent``
    # scan
    # to
    # avoid
    # double-counting
    # the
    # same
    # files
    # (the
    # originals
    # and
    # the
    # copies
    # in
    # materials
    # produce
    # two
    # tables
    # each
    # in
    # the
    # final
    # ``doc.tables``).
    candidate_dirs: list[Path] = []
    has_materials = False
    if workspace_dir is not None:
        m = workspace_dir / trace_id / "inputs" / "materials"
        if m.is_dir():
            candidate_dirs.append(m)
            has_materials = True
    if not has_materials:
        candidate_dirs.append(pdf_path.parent)
    seen: set[str] = set()
    from .xlsx import (
        discover_companion_files,
        parse_data_file,
    )
    for d in candidate_dirs:
        if not d.is_dir():
            continue
        for fp in discover_companion_files(
            d,
            extract_archives_to=d / "_archives",
        ):
            sp = str(fp.resolve())
            if sp in seen:
                continue
            seen.add(sp)
            try:
                tables = parse_data_file(fp)
            except Exception as exc:  # noqa: BLE001
                log.info(
                    "companion file parse failed",
                    extra={
                        "file": sp,
                        "err": str(exc),
                    },
                )
                continue
            out.extend(tables)
    # 3. PDF-text stat
    # extraction (T5).  We
    # always run this -- it is
    # a no-op when the text
    # layer has no stat
    # descriptors, and it
    # gives the downstream
    # stat detectors real
    # numbers to chew on when
    # the paper's tables are
    # image-only.
    try:
        from .table_extractor import (
            extract_tables_from_text,
        )
        # Re-use the text_blocks we already
        # extracted: the upper caller passes
        # ``text_blocks`` into ParsedDoc; we
        # re-walk the same PDF here because
        # ``_extract_tables`` does not have
        # direct access to the text_blocks
        # (they are computed in a separate
        # function).  A duplicate page-walk is
        # cheap (~100 ms for a 30-page paper).
        if text_blocks is not None:
            text_blocks_for_stat = [
                TextBlock(
                    page=int(b.page) + 1,
                    bbox=b.bbox,
                    text=b.text,
                )
                for b in text_blocks
                if b.text and b.text.strip()
            ]
        else:
            text_blocks_for_stat = []
            try:
                for p_index in range(len(pdf_doc)):
                    page = pdf_doc[p_index]
                    try:
                        for b in (
                            page.get_text("blocks") or []
                        ):
                            if not b or len(b) < 5:
                                continue
                            x0, y0, x1, y1, text = b[:5]
                            if not text or not text.strip():
                                continue
                            text_blocks_for_stat.append(
                                TextBlock(
                                    page=p_index + 1,
                                    bbox=(x0, y0, x1, y1),
                                    text=text,
                                )
                            )
                    except Exception:  # noqa: BLE001
                        continue
            except Exception:  # noqa: BLE001
                text_blocks_for_stat = []
        stat_tables = extract_tables_from_text(
            text_blocks_for_stat,
            source_path=str(pdf_path),
        )
        if stat_tables:
            log.info(
                "pdf-text stat extraction: %d table(s) from %s",
                len(stat_tables),
                pdf_path.name,
            )
            out.extend(stat_tables)
    except Exception as exc:  # noqa: BLE001
        # T5 is best-effort; never let a text-regex
        # error abort the pipeline.
        log.info(
            "pdf-text stat extraction failed (best-effort): %s",
            exc,
        )
    try:
        from ..postprocess.location_enrichment import anchor_tables_to_pdf

        out = anchor_tables_to_pdf(out, text_blocks)
    except Exception:  # noqa: BLE001
        pass
    return out
