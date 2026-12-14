"""Per-document ephemeral runtime cache and vectorized forensic primitives.

Scoped strictly to the lifetime of a single ``run_screening(doc)`` call via
``contextvars`` so ``ParsedDoc`` stays an immutable frozen dataclass and no
file handles or decoded arrays leak across runs.

Provides:
- Single shared open ``pymupdf.Document`` handle across all PDF-inspecting detectors.
- Single-decode OpenCV BGR / grayscale image cache + downscaled working copies.
- Cached chart/diagram classifier, SIFT/ORB keypoints & copy-move analyses.
- Cached per-page drawings, text dicts, and 96-DPI figure region crops.
- Fast OpenCV DCT pHash (64-bit uint64 / 16-char hex), vectorized popcount Hamming,
  and exact OpenCV Gaussian SSIM (zero ``skimage`` import overhead).
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator

import cv2
import numpy as np

from .contracts import ParsedDoc
from .path_utils import existing_file_path

_POPCOUNT_LUT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


class DocRuntimeCache:
    """Ephemeral per-document cache owned by one ``run_screening`` invocation."""

    def __init__(self, doc: ParsedDoc) -> None:
        self.doc_id: int = id(doc)
        self.source_path: str = str(getattr(doc, "source_path", "") or "")
        self._fitz_doc: Any | None = None
        self._fitz_failed: bool = False
        self.img_bgr: dict[str, np.ndarray | None] = {}
        self.img_gray: dict[str, np.ndarray | None] = {}
        self.img_scaled_bgr: dict[tuple[str, int], tuple[np.ndarray, float] | None] = {}
        self.img_scaled_gray: dict[tuple[str, int], tuple[np.ndarray, float] | None] = {}
        self.img_is_chart: dict[str, bool] = {}
        self.img_entropy: dict[str, float] = {}
        self.sift_features: dict[tuple[str, int, bool], Any] = {}
        self.sift_copymove: dict[str, Any] = {}
        self.page_drawings_ext: dict[int, list[dict[str, Any]]] = {}
        self.page_text_dict: dict[int, dict[str, Any]] = {}
        self.page_text_dict_unclipped: dict[int, dict[str, Any]] = {}
        self.page_image_info: dict[int, list[dict[str, Any]]] = {}
        self.page_figure_regions: dict[tuple[int, int], list[tuple[np.ndarray, tuple[int, int, int, int]]]] = {}
        self.page_gray_render: dict[tuple[int, int], np.ndarray | None] = {}
        self.page_texts_0based: dict[int, str] | None = None
        self.full_text: str | None = None
        self.pdf_raw_bytes: bytes | None = None

    def get_fitz_doc(self) -> Any | None:
        if self._fitz_doc is not None:
            return self._fitz_doc
        if self._fitz_failed:
            return None
        p = existing_file_path(self.source_path)
        if p is None:
            self._fitz_failed = True
            return None
        try:
            import pymupdf as fitz

            self._fitz_doc = fitz.open(str(p))
            return self._fitz_doc
        except Exception:  # noqa: BLE001
            self._fitz_failed = True
            return None

    def close(self) -> None:
        if self._fitz_doc is not None:
            try:
                self._fitz_doc.close()
            except Exception:  # noqa: BLE001
                pass
            self._fitz_doc = None
        self.img_bgr.clear()
        self.img_gray.clear()
        self.img_scaled_bgr.clear()
        self.img_scaled_gray.clear()
        self.sift_features.clear()
        self.sift_copymove.clear()
        self.page_drawings_ext.clear()
        self.page_text_dict.clear()
        self.page_text_dict_unclipped.clear()
        self.page_image_info.clear()
        self.page_figure_regions.clear()
        self.page_gray_render.clear()
        self.pdf_raw_bytes = None


_ACTIVE_CACHE: ContextVar[DocRuntimeCache | None] = ContextVar("manusift_doc_runtime_cache", default=None)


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
    """Yield a shared open ``pymupdf.Document`` if cached, else open/close locally."""
    cache = get_runtime_cache(doc)
    if cache is not None:
        yield cache.get_fitz_doc()
        return
    p = existing_file_path(getattr(doc, "source_path", None))
    if p is None:
        yield None
        return
    try:
        import pymupdf as fitz

        pdf = fitz.open(str(p))
    except Exception:  # noqa: BLE001
        yield None
        return
    try:
        yield pdf
    finally:
        try:
            pdf.close()
        except Exception:  # noqa: BLE001
            pass


def _page_has_giant_vector_stream(pdf: Any, page: Any, limit: int = 70_000) -> bool:
    """Fast (~0.1ms) check if a page or its Form XObjects contain a dense vector scatter bomb."""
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
        # Guard against dense vector scatter/CAD/physics pages (inline or Form XObject streams
        # >80KB -> 60,000+ drawings taking 3-13 seconds inside PyMuPDF get_drawings(extended=True)!).
        if len(pdf) > 2 and _page_has_giant_vector_stream(pdf, page, limit=80_000):
            drw = []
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
            # Avoid PyMuPDF decompressing embedded rasters inside get_image_info() (~150-1000ms!)
            # and avoid get_bboxlog() on dense Form-XObject vector pages (~1000ms!).
            if _page_has_giant_vector_stream(pdf, page, limit=80_000):
                fill_rects = []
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
    """Read raw source PDF bytes ONCE per document and share across metadata/AI detectors."""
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
    store = (cache.page_text_dict_unclipped if unclipped else cache.page_text_dict) if cache is not None else None
    if store is not None and page_idx in store:
        return store[page_idx]
    try:
        import pymupdf as fitz

        page = pdf[page_idx]
        if unclipped:
            # Skip ligature/dehyphenate/image post-processing in MuPDF C++ (~1.8x faster)
            flags = fitz.TEXT_PRESERVE_WHITESPACE
            d = page.get_text("dict", flags=flags, clip=fitz.INFINITE_RECT()) or {}
        else:
            d = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE) or {}
    except Exception:  # noqa: BLE001
        d = {}
    if store is not None:
        store[page_idx] = d
    return d


def read_image_bgr_cached(path: str | os.PathLike[str] | None, doc: ParsedDoc | None = None) -> np.ndarray | None:
    p = existing_file_path(path)
    if p is None:
        return None
    path_str = str(p)
    cache = get_runtime_cache(doc)
    if cache is not None and path_str in cache.img_bgr:
        return cache.img_bgr[path_str]
    arr: np.ndarray | None = None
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


def read_image_gray_cached(path: str | os.PathLike[str] | None, doc: ParsedDoc | None = None) -> np.ndarray | None:
    p = existing_file_path(path)
    if p is None:
        return None
    path_str = str(p)
    cache = get_runtime_cache(doc)
    if cache is not None and path_str in cache.img_gray:
        return cache.img_gray[path_str]
    if cache is not None and path_str in cache.img_bgr:
        bgr = cache.img_bgr[path_str]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr is not None else None
        cache.img_gray[path_str] = gray
        return gray
    gray: np.ndarray | None = None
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


def _fast_jpeg_reduced_read(path: str | os.PathLike[str] | None, max_side: int, *, color: bool) -> tuple[np.ndarray, float] | None:
    """Use libjpeg hardware 1/2 or 1/4 DCT decode for large JPEGs when only downscaled views are needed."""
    p = existing_file_path(path)
    if p is None:
        return None
    path_str = str(p)
    low = path_str.lower()
    if not (low.endswith(".jpg") or low.endswith(".jpeg") or low.endswith(".jpe")):
        return None
    if max_side <= 0 or max_side > 640:
        return None
    try:
        fsize = os.path.getsize(path_str)
    except OSError:
        return None
    if fsize < 65_000:
        return None
    if fsize >= 900_000 and max_side <= 512:
        flag = cv2.IMREAD_REDUCED_COLOR_8 if color else cv2.IMREAD_REDUCED_GRAYSCALE_8
        red_scale = 0.125
        min_dim = 24
    elif fsize >= 180_000 and max_side <= 448:
        flag = cv2.IMREAD_REDUCED_COLOR_4 if color else cv2.IMREAD_REDUCED_GRAYSCALE_4
        red_scale = 0.25
        min_dim = 24
    else:
        flag = cv2.IMREAD_REDUCED_COLOR_2 if color else cv2.IMREAD_REDUCED_GRAYSCALE_2
        red_scale = 0.5
        min_dim = 24
    try:
        arr = cv2.imread(path_str, flag)
    except Exception:  # noqa: BLE001
        return None
    if arr is None or arr.size == 0 or min(arr.shape[0], arr.shape[1]) < min_dim:
        return None
    return arr, red_scale


def read_scaled_gray_cached(
    path: str | os.PathLike[str] | None,
    max_side: int = 512,
    doc: ParsedDoc | None = None,
) -> tuple[np.ndarray, float] | None:
    """Return ``(gray_scaled, scale_factor)`` where ``orig_coord = scaled_coord / scale_factor``."""
    p = existing_file_path(path)
    if p is None:
        return None
    path_str = str(p)
    cache = get_runtime_cache(doc)
    key = (path_str, max_side)
    if cache is not None and key in cache.img_scaled_gray:
        return cache.img_scaled_gray[key]
    # Reuse a larger already-cached scaled gray instead of re-decoding full resolution!
    if cache is not None:
        for (cp, cm), val in list(cache.img_scaled_gray.items()):
            if cp == path_str and val is not None and cm >= max_side:
                src_g, src_s = val
                h, w = src_g.shape[:2]
                longest = max(h, w)
                if longest > max_side > 0:
                    sc = float(max_side) / float(longest)
                    scaled = cv2.resize(
                        src_g,
                        (max(1, int(round(w * sc))), max(1, int(round(h * sc)))),
                        interpolation=cv2.INTER_AREA,
                    )
                    out = (scaled, src_s * sc)
                else:
                    out = (src_g, src_s)
                cache.img_scaled_gray[key] = out
                return out
    base_scale = 1.0
    gray: np.ndarray | None = None
    if cache is not None and path_str in cache.img_gray:
        gray = cache.img_gray[path_str]
    else:
        red = _fast_jpeg_reduced_read(path_str, max_side, color=False)
        if red is not None:
            gray, base_scale = red
        else:
            gray = read_image_gray_cached(path_str, doc=doc)
    if gray is None or gray.size == 0:
        if cache is not None:
            cache.img_scaled_gray[key] = None
        return None
    h, w = gray.shape[:2]
    longest = max(h, w)
    if longest > max_side > 0:
        scale = float(max_side) / float(longest)
        nh = max(1, int(round(h * scale)))
        nw = max(1, int(round(w * scale)))
        scaled = cv2.resize(gray, (nw, nh), interpolation=cv2.INTER_AREA)
        out = (scaled, base_scale * scale)
    else:
        out = (gray, base_scale)
    if cache is not None:
        cache.img_scaled_gray[key] = out
    return out


def read_scaled_bgr_cached(
    path: str | os.PathLike[str] | None,
    max_side: int = 512,
    doc: ParsedDoc | None = None,
) -> tuple[np.ndarray, float] | None:
    p = existing_file_path(path)
    if p is None:
        return None
    path_str = str(p)
    cache = get_runtime_cache(doc)
    key = (path_str, max_side)
    if cache is not None and key in cache.img_scaled_bgr:
        return cache.img_scaled_bgr[key]
    base_scale = 1.0
    bgr: np.ndarray | None = None
    if cache is not None and path_str in cache.img_bgr:
        bgr = cache.img_bgr[path_str]
    else:
        red = _fast_jpeg_reduced_read(path_str, max_side, color=True)
        if red is not None:
            bgr, base_scale = red
        else:
            bgr = read_image_bgr_cached(path_str, doc=doc)
    if bgr is None or bgr.size == 0:
        if cache is not None:
            cache.img_scaled_bgr[key] = None
        return None
    h, w = bgr.shape[:2]
    longest = max(h, w)
    if longest > max_side > 0:
        scale = float(max_side) / float(longest)
        nh = max(1, int(round(h * scale)))
        nw = max(1, int(round(w * scale)))
        scaled = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_AREA)
        out = (scaled, base_scale * scale)
    else:
        out = (bgr, base_scale)
    if cache is not None:
        cache.img_scaled_bgr[key] = out
    return out


def fast_gray_entropy(gray: np.ndarray) -> float:
    if gray.size == 0:
        return 0.0
    # Subsample huge arrays cleanly for <0.05ms entropy estimation
    g = gray[::2, ::2] if gray.size > 65536 else gray
    hist = np.bincount(g.ravel().astype(np.uint8, copy=False), minlength=256)
    nz = hist[hist > 0].astype(np.float64)
    probs = nz / float(g.size)
    return float(-(probs * np.log2(probs)).sum())


def is_synthetic_chart_fast(gray: np.ndarray) -> bool:
    """Fast vectorized classifier for vector charts, bar/line plots, and schematics.

    Catches flat-background scientific plots, diagrams, equations, and white-canvas
    figures while returning False for natural photography, microscopy, histology,
    gels, and Western blots (including noisy synthetic test textures).
    """
    if gray.ndim != 2 or gray.shape[0] < 16 or gray.shape[1] < 16:
        return False
    # Work on max-256px thumbnail for O(1) <0.15ms classification
    h, w = gray.shape
    if max(h, w) > 256:
        scale = 256.0 / float(max(h, w))
        g8 = cv2.resize(
            gray,
            (max(16, int(w * scale)), max(16, int(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        g8 = gray
    g = g8.astype(np.int16, copy=False)
    dx = np.abs(np.diff(g, axis=1))
    dy = np.abs(np.diff(g, axis=0))
    flat_frac = float(((dx[:-1, :] <= 2) & (dy[:, :-1] <= 2)).mean())
    qhist = np.bincount((g8 >> 3).ravel(), minlength=32)
    top4_frac = float(np.sort(qhist)[-4:].sum() / float(g8.size))
    white_frac = float((g8 >= 245).mean())
    ent = fast_gray_entropy(g8)
    if ent < 2.8:
        return True
    if flat_frac >= 0.65 and (top4_frac >= 0.62 or ent < 4.0):
        return True
    # Crisp white-canvas plots (scatter/bar/box/line charts with >55% near-white bg & high flat area)
    if white_frac >= 0.55 and flat_frac >= 0.55 and ent < 4.5:
        return True
    return False


def is_synthetic_chart_cached(path: str | os.PathLike[str] | None, doc: ParsedDoc | None = None) -> bool:
    p = existing_file_path(path)
    if p is None:
        return False
    path_str = str(p)
    cache = get_runtime_cache(doc)
    if cache is not None and path_str in cache.img_is_chart:
        return cache.img_is_chart[path_str]
    scaled = read_scaled_gray_cached(path_str, max_side=512, doc=doc)
    res = is_synthetic_chart_fast(scaled[0]) if scaled is not None else False
    if cache is not None:
        cache.img_is_chart[path_str] = res
    return res


def fast_phash_u64(gray: np.ndarray, *, min_side: int = 16) -> int | None:
    """Exact 64-bit DCT perceptual hash matching imagehash.phash, via OpenCV C++ DCT."""
    if gray is None or gray.ndim != 2:
        return None
    h, w = gray.shape
    if h < min_side or w < min_side:
        return None
    if int(gray.min()) == int(gray.max()):
        return None
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    dct = cv2.dct(small)
    low = dct[:8, :8]
    # Median of the 64 DCT coefficients (same convention as imagehash.phash)
    med = float(np.median(low))
    bits = (low > med).ravel()
    packed = np.packbits(bits)
    return int.from_bytes(packed.tobytes(), "big")


def fast_phash_hex(gray: np.ndarray, *, min_side: int = 16) -> str | None:
    v = fast_phash_u64(gray, min_side=min_side)
    if v is None:
        return None
    return f"{v:016x}"


def fast_d4_phashes_u64(gray: np.ndarray, *, min_side: int = 16) -> dict[str, int]:
    """Compute all 8 D4 symmetry-group 64-bit DCT pHashes by resizing ONCE to 32x32."""
    if gray is None or gray.ndim != 2:
        return {}
    h, w = gray.shape
    if h < min_side or w < min_side:
        return {}
    if int(gray.min()) == int(gray.max()):
        return {}
    s32 = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)

    def _dct_u64(mat: np.ndarray) -> int:
        low = cv2.dct(np.ascontiguousarray(mat))[:8, :8]
        bits = (low > float(np.median(low))).ravel()
        return int.from_bytes(np.packbits(bits).tobytes(), "big")

    fl = np.fliplr(s32)
    return {
        "identity": _dct_u64(s32),
        "hflip": _dct_u64(fl),
        "vflip": _dct_u64(np.flipud(s32)),
        "rot90": _dct_u64(np.rot90(s32, 1)),
        "rot180": _dct_u64(np.rot90(s32, 2)),
        "rot270": _dct_u64(np.rot90(s32, 3)),
        "hflip_rot90": _dct_u64(np.rot90(fl, 1)),
        "hflip_rot180": _dct_u64(np.rot90(fl, 2)),
    }


def fast_d4_phashes_hex(gray: np.ndarray, *, min_side: int = 16) -> dict[str, str]:
    return {k: f"{v:016x}" for k, v in fast_d4_phashes_u64(gray, min_side=min_side).items()}


def fast_dhash_u64(gray: np.ndarray, *, min_side: int = 16) -> int | None:
    if gray is None or gray.ndim != 2:
        return None
    h, w = gray.shape
    if h < min_side or w < min_side:
        return None
    if int(gray.min()) == int(gray.max()):
        return None
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).ravel()
    packed = np.packbits(bits)
    return int.from_bytes(packed.tobytes(), "big")


def fast_dhash_hex(gray: np.ndarray, *, min_side: int = 16) -> str | None:
    v = fast_dhash_u64(gray, min_side=min_side)
    if v is None:
        return None
    return f"{v:016x}"


def hamming_u64(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def hamming_matrix_u64(hashes_a: np.ndarray, hashes_b: np.ndarray | None = None) -> np.ndarray:
    """Vectorized pairwise Hamming distance matrix for uint64 hash arrays."""
    ha = np.asarray(hashes_a, dtype=np.uint64)
    hb = ha if hashes_b is None else np.asarray(hashes_b, dtype=np.uint64)
    xor = np.bitwise_xor(ha[:, None], hb[None, :])
    bytes_view = xor.view(np.uint8).reshape(ha.shape[0], hb.shape[0], 8)
    return _POPCOUNT_LUT[bytes_view].sum(axis=2, dtype=np.int16)


def fast_ssim_gray(a: np.ndarray, b: np.ndarray, *, max_side: int = 192) -> float:
    """Fast exact Gaussian-windowed SSIM via OpenCV (zero skimage import)."""
    if a is None or b is None or a.size == 0 or b.size == 0:
        return 0.0
    if a.ndim == 3:
        a = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    if b.ndim == 3:
        b = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    ha, wa = a.shape[:2]
    hb, wb = b.shape[:2]
    th = min(max_side, max(16, min(ha, hb)))
    tw = min(max_side, max(16, min(wa, wb)))
    if (ha, wa) != (th, tw):
        a = cv2.resize(a, (tw, th), interpolation=cv2.INTER_AREA)
    if (hb, wb) != (th, tw):
        b = cv2.resize(b, (tw, th), interpolation=cv2.INTER_AREA)
    af = a.astype(np.float32)
    bf = b.astype(np.float32)
    ksize = (7, 7) if min(th, tw) >= 7 else (3, 3)
    mu1 = cv2.GaussianBlur(af, ksize, 1.5)
    mu2 = cv2.GaussianBlur(bf, ksize, 1.5)
    mu1_sq = mu1 * mu1
    mu2_sq = mu2 * mu2
    mu1_mu2 = mu1 * mu2
    sigma1_sq = cv2.GaussianBlur(af * af, ksize, 1.5) - mu1_sq
    sigma2_sq = cv2.GaussianBlur(bf * bf, ksize, 1.5) - mu2_sq
    sigma12 = cv2.GaussianBlur(af * bf, ksize, 1.5) - mu1_mu2
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    num = (2.0 * mu1_mu2 + c1) * (2.0 * sigma12 + c2)
    den = (mu1_sq + mu2_sq + c1) * (sigma1_sq + sigma2_sq + c2)
    ssim_map = num / np.maximum(den, 1e-12)
    val = float(np.mean(ssim_map))
    return max(-1.0, min(1.0, val))


def fast_ncc_gray(a: np.ndarray, b: np.ndarray) -> float:
    """Zero-mean normalized cross-correlation between two equal-shape grayscale patches."""
    if a is None or b is None or a.size < 16 or b.size < 16:
        return 0.0
    if a.shape != b.shape:
        b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
    af = a.astype(np.float32)
    bf = b.astype(np.float32)
    af -= float(af.mean())
    bf -= float(bf.mean())
    denom = float(np.sqrt(np.sum(af * af) * np.sum(bf * bf)))
    if denom < 1e-6:
        return 0.0
    return float(np.sum(af * bf) / denom)


def page_has_visual_content(doc: ParsedDoc, pdf: Any, page_idx: int) -> bool:
    """Fast pre-check (~0.06ms, zero pixel decompression) whether a page has photographic figures."""
    try:
        raw_imgs = pdf[page_idx].get_images(full=True)
    except Exception:  # noqa: BLE001
        raw_imgs = []
    min_side = 36 if len(pdf) <= 2 else 120
    has_big_raster = any(
        (int(im[2] or 0) if len(im) > 2 else 0) >= min_side
        and (int(im[3] or 0) if len(im) > 3 else 0) >= min_side
        for im in raw_imgs
    )
    if has_big_raster:
        # On multi-page papers, skip rendering pages whose extracted images are ALL known synthetic charts!
        if len(pdf) > 2 and doc.images:
            page_paths = [
                im.image_path
                for im in doc.images
                if im.page == page_idx
                and im.image_path
                and int(im.width or 0) >= min_side
                and int(im.height or 0) >= min_side
            ]
            if page_paths and all(is_synthetic_chart_cached(p, doc=doc) for p in page_paths):
                return False
        return True
    if len(pdf) <= 2:
        drw = get_page_drawings_ext(doc, pdf, page_idx)
        if len(drw) >= 24:
            return True
    return False


def get_page_figure_regions_fast(
    doc: ParsedDoc,
    pdf: Any,
    page_idx: int,
    *,
    dpi: int = 42,
    max_regions: int = 8,
) -> list[tuple[np.ndarray, tuple[int, int, int, int]]]:
    """Render a figure-bearing page ONCE at ``dpi`` grayscale and extract figure bboxes.

    Skips pure text / Reference pages without rendering any pixmap.
    Returns ``[(gray_crop, (x, y, w, h)), ...]`` at ``dpi`` pixel coordinates.
    """
    cache = get_runtime_cache(doc)
    ckey = (page_idx, dpi)
    if cache is not None and ckey in cache.page_figure_regions:
        return cache.page_figure_regions[ckey]

    if not page_has_visual_content(doc, pdf, page_idx):
        if cache is not None:
            cache.page_figure_regions[ckey] = []
        return []

    try:
        import pymupdf as fitz

        page = pdf[page_idx]
        pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
        gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()
    except Exception:  # noqa: BLE001
        if cache is not None:
            cache.page_figure_regions[ckey] = []
        return []

    if cache is not None:
        cache.page_gray_render[ckey] = gray

    scale = dpi / 200.0
    min_px = max(28, int(round(80 * scale)))
    min_area = max(3500, int(round(30_000 * scale * scale)))
    k = max(5, int(round(15 * scale)) | 1)

    mask = (gray < 245).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    dilated = cv2.dilate(mask, kernel, iterations=2)
    n_labels, _labels, stats, _ = cv2.connectedComponentsWithStats(dilated, connectivity=8)

    h_img, w_img = gray.shape
    cands: list[tuple[int, int, int, int, int]] = []
    for lbl in range(1, n_labels):
        x = int(stats[lbl, cv2.CC_STAT_LEFT])
        y = int(stats[lbl, cv2.CC_STAT_TOP])
        w = int(stats[lbl, cv2.CC_STAT_WIDTH])
        h = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        area = w * h
        if w < min_px or h < min_px or area < min_area:
            continue
        # Reject full-page text columns (tall narrow or near-100% page with low non-white density)
        if h > 0.92 * h_img and w > 0.85 * w_img:
            continue
        cands.append((area, x, y, w, h))

    cands.sort(key=lambda t: -t[0])
    out: list[tuple[np.ndarray, tuple[int, int, int, int]]] = []
    for _area, x, y, w, h in cands[:max_regions]:
        crop = gray[y : y + h, x : x + w]
        if crop.size == 0:
            continue
        out.append((crop, (x, y, w, h)))

    if cache is not None:
        cache.page_figure_regions[ckey] = out
    return out
