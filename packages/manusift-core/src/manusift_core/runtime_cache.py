"""Lazy per-document ephemeral runtime cache for PDF and raster operations.

STRICT LAZY-IMPORT INVARIANT (MS002):
Heavy libraries (``pymupdf``, ``cv2``, ``numpy``, ``PIL``) are imported strictly
inside method/function bodies so importing this module incurs zero startup cost.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any

from manusift_primitives.path_utils import existing_file_path

from .contracts import ParsedDoc


class DocRuntimeCache:
    """Ephemeral per-document cache scoped via :class:`contextvars.ContextVar`."""

    def __init__(self, doc: ParsedDoc) -> None:
        self.doc_id: int = id(doc)
        self.source_path: str = str(getattr(doc, "source_path", "") or "")
        self._pdf_doc: Any | None = None
        self._pdf_failed: bool = False
        self.img_bgr: dict[str, Any] = {}
        self.img_gray: dict[str, Any] = {}
        self.img_scaled_bgr: dict[tuple[str, int], tuple[Any, float] | None] = {}
        self.img_scaled_gray: dict[tuple[str, int], tuple[Any, float] | None] = {}
        self.page_drawings_ext: dict[int, list[dict[str, Any]]] = {}
        self.page_text_dict: dict[int, dict[str, Any]] = {}
        self.page_text_dict_unclipped: dict[int, dict[str, Any]] = {}
        self.page_image_info: dict[int, list[dict[str, Any]]] = {}
        self.pdf_raw_bytes: bytes | None = None

    def get_pdf_doc(self) -> Any | None:
        if self._pdf_doc is not None:
            return self._pdf_doc
        if self._pdf_failed:
            return None
        p = existing_file_path(self.source_path)
        if p is None:
            self._pdf_failed = True
            return None
        try:
            import pymupdf

            self._pdf_doc = pymupdf.open(str(p))
            return self._pdf_doc
        except Exception:  # noqa: BLE001
            self._pdf_failed = True
            return None

    def close(self) -> None:
        if self._pdf_doc is not None:
            with suppress(Exception):
                self._pdf_doc.close()
            self._pdf_doc = None
        self.img_bgr.clear()
        self.img_gray.clear()
        self.img_scaled_bgr.clear()
        self.img_scaled_gray.clear()
        self.page_drawings_ext.clear()
        self.page_text_dict.clear()
        self.page_text_dict_unclipped.clear()
        self.page_image_info.clear()
        self.pdf_raw_bytes = None


_ACTIVE_CACHE: ContextVar[DocRuntimeCache | None] = ContextVar(
    "manusift_doc_runtime_cache", default=None
)


def get_runtime_cache(doc: ParsedDoc | None = None) -> DocRuntimeCache | None:
    cache = _ACTIVE_CACHE.get()
    if cache is None:
        return None
    if doc is not None and cache.doc_id != id(doc):
        return None
    return cache


@contextmanager
def bind_runtime_cache(doc: ParsedDoc) -> Iterator[DocRuntimeCache]:
    existing = get_runtime_cache(doc)
    if existing is not None:
        yield existing
        return
    cache = DocRuntimeCache(doc)
    token = _ACTIVE_CACHE.set(cache)
    try:
        yield cache
    finally:
        _ACTIVE_CACHE.reset(token)
        cache.close()


@contextmanager
def open_shared_pdf(doc: ParsedDoc) -> Iterator[Any | None]:
    """Yield a shared open ``pymupdf.Document`` if cached, else open and close locally."""
    cache = get_runtime_cache(doc)
    if cache is not None:
        yield cache.get_pdf_doc()
        return
    p = existing_file_path(getattr(doc, "source_path", None))
    if p is None:
        yield None
        return
    try:
        import pymupdf

        pdf = pymupdf.open(str(p))
    except Exception:  # noqa: BLE001
        yield None
        return
    try:
        yield pdf
    finally:
        with suppress(Exception):
            pdf.close()


def _page_has_giant_vector_stream(pdf: Any, page: Any, limit: int = 70_000) -> bool:
    """Fast (~0.1ms) guard against dense vector scatter/CAD Form XObject bombs."""
    try:
        if len(page.read_contents() or b"") > limit:
            return True
        xobjs = page.get_xobjects() or []
        if len(xobjs) > 24:
            return True
        for xo in xobjs:
            xref = int(xo[0])
            if xref > 0 and len(pdf.xref_stream_raw(xref) or b"") > limit:
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def get_page_drawings_ext(doc: ParsedDoc, pdf: Any, page_idx: int) -> list[dict[str, Any]]:
    cache = get_runtime_cache(doc)
    if cache is not None and page_idx in cache.page_drawings_ext:
        return cache.page_drawings_ext[page_idx]
    try:
        page = pdf[page_idx]
        if len(pdf) > 2 and _page_has_giant_vector_stream(pdf, page, limit=80_000):
            drw: list[dict[str, Any]] = []
            if cache is not None:
                cache.page_drawings_ext[page_idx] = drw
            return drw
        drw = page.get_drawings(extended=True) or []
    except Exception:  # noqa: BLE001
        drw = []
    if cache is not None:
        cache.page_drawings_ext[page_idx] = drw
    return drw


def get_page_image_info(doc: ParsedDoc, pdf: Any, page_idx: int) -> list[dict[str, Any]]:
    cache = get_runtime_cache(doc)
    if cache is not None and page_idx in cache.page_image_info:
        return cache.page_image_info[page_idx]
    info: list[dict[str, Any]] = []
    try:
        page = pdf[page_idx]
        raw_imgs = page.get_images(full=True)
        if not raw_imgs:
            info = []
        elif len(pdf) > 2:
            if _page_has_giant_vector_stream(pdf, page, limit=80_000):
                fill_rects: list[Any] = []
            else:
                fill_rects = [bb for op, bb in page.get_bboxlog() if op == "fill-image"]
            for idx_i, im in enumerate(raw_imgs):
                bb = fill_rects[idx_i] if idx_i < len(fill_rects) else tuple(page.rect)
                info.append(
                    {
                        "xref": int(im[0]),
                        "width": int(im[2] or 0),
                        "height": int(im[3] or 0),
                        "bbox": bb,
                        "transform": None,
                    }
                )
        else:
            info = page.get_image_info(xrefs=True) or []
    except Exception:  # noqa: BLE001
        info = []
    if cache is not None:
        cache.page_image_info[page_idx] = info
    return info


def get_pdf_raw_bytes(doc: ParsedDoc) -> bytes:
    cache = get_runtime_cache(doc)
    if cache is not None and cache.pdf_raw_bytes is not None:
        return cache.pdf_raw_bytes
    p = existing_file_path(getattr(doc, "source_path", None))
    if p is None:
        if cache is not None:
            cache.pdf_raw_bytes = b""
        return b""
    try:
        data = p.read_bytes()
    except OSError:
        data = b""
    if cache is not None:
        cache.pdf_raw_bytes = data
    return data


def get_page_text_dict(
    doc: ParsedDoc,
    pdf: Any,
    page_idx: int,
    *,
    unclipped: bool = False,
) -> dict[str, Any]:
    cache = get_runtime_cache(doc)
    store = (
        (cache.page_text_dict_unclipped if unclipped else cache.page_text_dict)
        if cache is not None
        else None
    )
    if store is not None and page_idx in store:
        return store[page_idx]
    try:
        import pymupdf

        page = pdf[page_idx]
        if unclipped:
            flags = pymupdf.TEXT_PRESERVE_WHITESPACE
            d = page.get_text("dict", flags=flags, clip=pymupdf.INFINITE_RECT()) or {}
        else:
            d = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE) or {}
    except Exception:  # noqa: BLE001
        d = {}
    if store is not None:
        store[page_idx] = d
    return d


def read_image_bgr_cached(
    path: str | os.PathLike[str] | None,
    doc: ParsedDoc | None = None,
) -> Any | None:
    p = existing_file_path(path)
    if p is None:
        return None
    import cv2
    import numpy as np

    path_str = str(p)
    cache = get_runtime_cache(doc)
    if cache is not None and path_str in cache.img_bgr:
        return cache.img_bgr[path_str]
    arr: Any | None = None
    try:
        arr = cv2.imread(path_str, cv2.IMREAD_COLOR)
    except Exception:  # noqa: BLE001
        arr = None
    if arr is None:
        try:
            raw = p.read_bytes()
            buf = np.frombuffer(raw, dtype=np.uint8)
            arr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        except Exception:  # noqa: BLE001
            arr = None
    if arr is None:
        try:
            from PIL import Image

            with Image.open(p) as im:
                if int(im.width) * int(im.height) > 40_000_000:
                    arr = None
                else:
                    im.draft("RGB", (512, 512))
                    rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
                    arr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        except Exception:  # noqa: BLE001
            arr = None
    if cache is not None:
        cache.img_bgr[path_str] = arr
    return arr


def read_image_gray_cached(
    path: str | os.PathLike[str] | None,
    doc: ParsedDoc | None = None,
) -> Any | None:
    p = existing_file_path(path)
    if p is None:
        return None
    import cv2

    path_str = str(p)
    cache = get_runtime_cache(doc)
    if cache is not None and path_str in cache.img_gray:
        return cache.img_gray[path_str]
    if cache is not None and path_str in cache.img_bgr:
        bgr = cache.img_bgr[path_str]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr is not None else None
        cache.img_gray[path_str] = gray
        return gray
    gray: Any | None = None
    try:
        gray = cv2.imread(path_str, cv2.IMREAD_GRAYSCALE)
    except Exception:  # noqa: BLE001
        gray = None
    if gray is None:
        bgr = read_image_bgr_cached(path_str, doc=doc)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr is not None else None
    if cache is not None:
        cache.img_gray[path_str] = gray
    return gray


def read_scaled_gray_cached(
    path: str | os.PathLike[str] | None,
    max_side: int = 512,
    doc: ParsedDoc | None = None,
) -> tuple[Any, float] | None:
    """Return ``(gray_scaled, scale_factor)`` where ``orig_coord = scaled_coord / scale_factor``."""
    p = existing_file_path(path)
    if p is None:
        return None
    import cv2

    path_str = str(p)
    cache = get_runtime_cache(doc)
    key = (path_str, max_side)
    if cache is not None and key in cache.img_scaled_gray:
        return cache.img_scaled_gray[key]
    gray = read_image_gray_cached(path_str, doc=doc)
    if gray is None or gray.size == 0:
        if cache is not None:
            cache.img_scaled_gray[key] = None
        return None
    h, w = gray.shape[:2]
    longest = max(h, w)
    if longest > max_side > 0:
        scale = float(max_side) / float(longest)
        nh = max(1, round(h * scale))
        nw = max(1, round(w * scale))
        scaled = cv2.resize(gray, (nw, nh), interpolation=cv2.INTER_AREA)
        out: tuple[Any, float] = (scaled, scale)
    else:
        out = (gray, 1.0)
    if cache is not None:
        cache.img_scaled_gray[key] = out
    return out


def fast_phash_u64(gray: Any, *, min_side: int = 16) -> int | None:
    """64-bit DCT perceptual hash via OpenCV C++ DCT."""
    if gray is None or gray.ndim != 2:
        return None
    h, w = gray.shape
    if h < min_side or w < min_side:
        return None
    if int(gray.min()) == int(gray.max()):
        return None
    import cv2
    import numpy as np

    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(small)
    low = dct[:8, :8]
    med = float(np.median(low))
    bits = (low > med).ravel()
    packed = np.packbits(bits)
    return int.from_bytes(packed.tobytes(), "big")


def fast_phash_hex(gray: Any, *, min_side: int = 16) -> str | None:
    v = fast_phash_u64(gray, min_side=min_side)
    if v is None:
        return None
    return f"{v:016x}"


__all__ = [
    "DocRuntimeCache",
    "_page_has_giant_vector_stream",
    "bind_runtime_cache",
    "fast_phash_hex",
    "fast_phash_u64",
    "get_page_drawings_ext",
    "get_page_image_info",
    "get_page_text_dict",
    "get_pdf_raw_bytes",
    "get_runtime_cache",
    "open_shared_pdf",
    "read_image_bgr_cached",
    "read_image_gray_cached",
    "read_scaled_gray_cached",
]
