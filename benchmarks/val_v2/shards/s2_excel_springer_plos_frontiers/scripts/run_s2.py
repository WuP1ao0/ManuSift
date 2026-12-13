"""val_v2 Shard S2 harvester: Springer + PLOS + Frontiers + eLife/PeerJ 1:1 Companion-Excel Paired (25 pos + 25 neg).

Usage (from D:\\ManuSift):
  .venv\\Scripts\\python.exe -X utf8 benchmarks\\val_v2\\shards\\s2_excel_springer_plos_frontiers\\scripts\\run_s2.py [--workers 6] [--target 25]

Pipeline (proxy-safe via val_v2_lib.make_client; never raw httpx trust_env=True):
  1. Batch-fetch OpenAlex metadata for all 997 pool candidates in chunks of 50
     (disk-cached under cache/). Reject excluded DOIs / author overlaps vs
     exclusion_index.json early.
  2. Per modality quota (then top-up phases), harvest in ThreadPoolExecutor(6):
     tabular companions FIRST (fast filter; PLOS via article/file supplementary
     links + EuropePMC supplementaryFiles ZIP via pmcid; Springer/Frontiers/
     eLife/PeerJ via direct .xlsx/.xls/.csv links on the article landing page),
     then clean audited PDF (allow_strip=True for positives; PLOS printable
     PDFs are naturally watermark-free).
  3. Each accepted positive is paired in the main thread via
     val_v2_lib.find_paired_hard_negative(require_tabular=True) so used
     DOI/SHA sets are always current. Negatives are naturally clean
     (allow_strip=False inside the lib) and must additionally show zero author
     overlap with ANY accepted positive (paired or not). Positives that cannot
     be paired are discarded (files deleted) and harvesting continues.
  4. Checkpoint manifests to disk every 5 completed pairs (resumable:
     existing manifests + cache/attempted.json are reloaded on restart).
  5. Prune orphan files, remove _tmp/ residue at the end.

Writes ONLY inside benchmarks/val_v2/shards/s2_excel_springer_plos_frontiers/.
Never runs manusift-core / apps/backend screening (benchmark stays virgin).
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import html as html_lib
import io
import json
import re
import shutil
import sys
import threading
import time
import zipfile
from collections import Counter, defaultdict

import numpy as np
import pikepdf
import pymupdf
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

ROOT = Path(r"D:\ManuSift")
SHARD_ID = "s2_excel_springer_plos_frontiers"
SHARD_DIR = ROOT / "benchmarks" / "val_v2" / "shards" / SHARD_ID
POOL_PATH = ROOT / "benchmarks" / "val_v2" / "pools" / "s2_excel_springer_plos_frontiers_pool.json"
SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "benchmarks" / "val_v2" / "scripts"))
sys.path.insert(0, str(SCRIPTS_DIR))

import val_v2_lib as lib  # noqa: E402

POS_PDF_DIR = SHARD_DIR / "pos_pdfs"
NEG_PDF_DIR = SHARD_DIR / "neg_pdfs"
POS_COMP_DIR = SHARD_DIR / "pos_companions"
NEG_COMP_DIR = SHARD_DIR / "neg_companions"
CACHE_DIR = SHARD_DIR / "cache"
TMP_DIR = SHARD_DIR / "_tmp"

POS_MANIFEST = SHARD_DIR / "shard_positives.json"
NEG_MANIFEST = SHARD_DIR / "shard_negatives.json"
PAIRS_MANIFEST = SHARD_DIR / "shard_pairs.json"
FUNNEL_PATH = SHARD_DIR / "shard_funnel.json"
STATE_PATH = CACHE_DIR / "attempted.json"

LOCK = threading.Lock()


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def build_pos_record(cand: dict, oa_work: dict, pdf_info: dict, comp_files: list[dict]) -> dict:
    pl = (oa_work or {}).get("primary_location") or {}
    src = pl.get("source") or {}
    pmcid_raw = ((oa_work or {}).get("ids") or {}).get("pmcid") or ""
    pmcid = pmcid_raw.rstrip("/").split("/")[-1] if pmcid_raw else ""
    return {
        "doi": lib.norm_doi(cand["doi"]),
        "label": "positive",
        "shard": SHARD_ID,
        "cohort": cand.get("cohort") or "excel_paired",
        "domain": cand.get("domain") or "",
        "modality": cand.get("modality") or "",
        "prefix": cand.get("prefix") or lib.norm_doi(cand["doi"]).split("/")[0],
        "title": (oa_work.get("title") or cand.get("title") or "").strip(),
        "journal": src.get("display_name") or cand.get("journal") or "",
        "journal_source_id": src.get("id") or "",
        "publisher": src.get("host_organization_name") or cand.get("publisher") or "",
        "year": int(oa_work.get("publication_year") or cand.get("year") or 0) or None,
        "pmcid": pmcid,
        "primary_topic": ((oa_work.get("primary_topic") or {}).get("display_name") or ""),
        "primary_topic_id": ((oa_work.get("primary_topic") or {}).get("id") or ""),
        "authors": lib.extract_authors_from_oa(oa_work),
        "notice_doi": cand.get("rw_notice_doi") or "",
        "rw_reasons": cand.get("rw_reasons") or [],
        "rw_record_id": cand.get("rw_record_id") or "",
        "rw_subject": cand.get("rw_subject") or "",
        "has_tabular_companion": bool(comp_files),
        "companion_files": comp_files,
        **pdf_info,
    }


def _delete_record_files(rec: dict) -> None:
    Path(rec.get("pdf_path", "")).unlink(missing_ok=True)
    for cf in rec.get("companion_files") or []:
        Path(cf["path"]).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Fast tabular-companion discovery.
#
# Evidence (probed on this machine): val_v2_lib.harvest_tabular_companions
# misses PLOS supplementary links because the live href order is
# `article/file?type=supplementary&id=...s001` while the lib regex expects
# `article/file?id=...&type=supplementary`; and on publisher failure it
# downloads the whole EuropePMC supplementaryFiles ZIP (1-35 MB, ~20 s) for
# every candidate, most of which contain only .pdf/.docx/.pptx supplements.
# The helpers below therefore (a) fetch the landing page once, (b) try direct
# .xlsx/.xls/.csv links plus corrected supplementary links, (c) fail fast for
# PLOS/Springer (whose pages enumerate all supplements) and only fall back to
# the authoritative lib.harvest_tabular_companions (publisher + EuropePMC ZIP
# via pmcid) for Frontiers/eLife/PeerJ or failed landing fetches, whose pages
# do not enumerate supplement files. All downloads use lib.make_client();
# every saved file is validated with lib.validate_tabular_bytes and SHA-256
# recorded, exactly as the lib does.
# ---------------------------------------------------------------------------

_HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.I)
_TAB_EXTS = (".xlsx", ".xls", ".csv")


def _safe_fname(name: str, ext: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name or f"suppl{ext}")[:80]
    return safe if safe.lower().endswith(ext) else safe + ext


def _save_tabular(dest_dir: Path, tag: str, data: bytes, fname: str, ext: str,
                  source: str, source_url: str, saved: list, seen_sha: set) -> bool:
    ok, _why = lib.validate_tabular_bytes(data, ext)
    if not ok:
        return False
    fsha = hashlib.sha256(data).hexdigest()
    if fsha in seen_sha:
        return False
    seen_sha.add(fsha)
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _safe_fname(fname, ext)
    out_p = dest_dir / f"{tag}__{safe_name}"
    if out_p.exists():
        # Generic publisher filenames (e.g. PLOS supplementary downloads all
        # arrive as "file.xlsx") collide across distinct supplements: never
        # overwrite different content -- uniquify with the content hash.
        try:
            existing_sha = lib.sha256_file(out_p)
        except Exception:
            existing_sha = None
        if existing_sha != fsha:
            stem = safe_name[: -len(ext)] if safe_name.lower().endswith(ext) else safe_name
            out_p = dest_dir / f"{tag}__{stem}_{fsha[:8]}{ext}"
    out_p.write_bytes(data)
    saved.append({
        "path": str(out_p), "filename": out_p.name, "ext": ext,
        "bytes": len(data), "sha256": fsha, "source": source, "source_url": source_url,
    })
    return True


def _try_download_urls(client, doi: str, urls: list[str], dest_dir: Path, *, head_check: bool) -> list[dict]:
    tag = lib.short_hash(lib.norm_doi(doi))
    saved: list[dict] = []
    seen_sha: set[str] = set()
    for u in urls[:8]:
        if len(saved) >= 3:
            break
        try:
            if head_check:
                try:
                    hr = client.head(u, timeout=12.0)
                    if hr.status_code == 200:
                        _hf, hext = lib._guess_ext_from_response(str(hr.url), hr)
                        if hext in (".pdf", ".docx", ".pptx", ".doc", ".jpg", ".jpeg", ".png", ".gif", ".mp4"):
                            continue
                except Exception:
                    pass
            r = client.get(u, timeout=18.0)
            if r.status_code != 200 or not r.content:
                continue
            data = r.content
            # ZIP container (supplementary archive or a bare .xlsx workbook).
            if data[:2] == b"PK":
                try:
                    with zipfile.ZipFile(io.BytesIO(data)) as zf:
                        names = zf.namelist()
                        if any(n.startswith("xl/") for n in names):
                            _save_tabular(dest_dir, tag, data, Path(u.split("?")[0]).name or "suppl.xlsx",
                                          ".xlsx", "publisher_html", str(r.url), saved, seen_sha)
                            continue
                        members = [n for n in names if Path(n).suffix.lower() in _TAB_EXTS
                                   and not Path(n).name.startswith("._")]
                        for mname in members[:4]:
                            if len(saved) >= 3:
                                break
                            _save_tabular(dest_dir, tag, zf.read(mname), Path(mname).name,
                                          Path(mname).suffix.lower(), "publisher_html",
                                          f"{r.url}#{mname}", saved, seen_sha)
                        continue
                except Exception:
                    continue
            fname, ext = lib._guess_ext_from_response(str(r.url), r)
            if ext not in _TAB_EXTS:
                continue
            _save_tabular(dest_dir, tag, data, fname, ext, "publisher_html", str(r.url), saved, seen_sha)
        except Exception:
            continue
    return saved


def _extract_suppl_urls(html_text: str, base_url: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in _HREF_RE.findall(html_text or ""):
        full = urljoin(base_url, html_lib.unescape(raw).replace("&amp;", "&"))
        low = full.lower()
        if "printable" in low or "type=manuscript" in low:
            continue
        is_plos_suppl = "type=supplementary" in low
        is_moesm = "moesm" in low
        is_suppl_path = "/supplementary" in low or "suppl" in low and any(
            low.split("?")[0].endswith(e) for e in _TAB_EXTS + (".zip",))
        if is_plos_suppl or is_moesm or is_suppl_path:
            if full not in seen:
                seen.add(full)
                out.append(full)
    return out[:8]


def _harvest_europepmc_zip(client, doi: str, pmcid: str, dest_dir: Path, *, max_files: int = 3) -> list[dict]:
    """EuropePMC supplementaryFiles ZIP via pmcid with a generous timeout.

    Same endpoint/member rules as val_v2_lib (only .xlsx/.xls/.csv members,
    each validated + SHA-256 recorded), but streamed with a 60 s timeout and
    a 120 MB cap instead of the lib's 22 s / 35 MB limits, which timed out on
    probed PeerJ/Frontiers records."""
    tag = lib.short_hash(lib.norm_doi(doi))
    pmc = pmcid.upper() if pmcid.upper().startswith("PMC") else f"PMC{pmcid}"
    src_url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmc}/supplementaryFiles"
    saved: list[dict] = []
    seen_sha: set[str] = set()
    try:
        buf = bytearray()
        with client.stream("GET", src_url, timeout=60.0) as r:
            if r.status_code != 200:
                return []
            for chunk in r.iter_bytes(chunk_size=1 << 20):
                buf.extend(chunk)
                if len(buf) > 120_000_000:
                    return []
        if len(buf) < 4 or bytes(buf[:2]) != b"PK":
            return []
        with zipfile.ZipFile(io.BytesIO(bytes(buf))) as zf:
            members = [n for n in zf.namelist()
                       if Path(n).suffix.lower() in _TAB_EXTS and not Path(n).name.startswith("._")]
            members.sort(key=lambda n: (0 if ".xlsx" in n.lower() else 1, n))
            for mname in members[:max_files * 2]:
                if len(saved) >= max_files:
                    break
                try:
                    _save_tabular(dest_dir, tag, zf.read(mname), Path(mname).name,
                                  Path(mname).suffix.lower(), "europepmc_suppl_zip",
                                  f"{src_url}#{mname}", saved, seen_sha)
                except Exception:
                    continue
    except Exception:
        return saved
    return saved


def harvest_tabular_fast(client, doi: str, dest_dir: Path, *, pmcid: str | None = None,
                         reject_retracted_landing: bool = False) -> list[dict]:
    doi_n = lib.norm_doi(doi)
    direct_urls: list[str] = []
    suppl_urls: list[str] = []
    landing_ok = False
    try:
        r = client.get(lib.article_landing_url(doi_n), timeout=14.0)
        if r.status_code == 200 and r.text:
            if reject_retracted_landing:
                head_low = r.text[:45000].lower()
                if ("retracted article:" in head_low or "this article has been retracted" in head_low
                        or "retraction note:" in head_low):
                    return []
            landing_ok = True
            direct_urls = lib.extract_tabular_urls_from_html(r.text, str(r.url))
            suppl_urls = _extract_suppl_urls(r.text, str(r.url))
    except Exception:
        pass
    # 1) Direct publisher tabular links + corrected supplementary links.
    saved = _try_download_urls(client, doi_n, direct_urls, dest_dir, head_check=False)
    if not saved and suppl_urls:
        saved = _try_download_urls(client, doi_n, suppl_urls, dest_dir, head_check=False)
    if saved:
        return saved
    # 2) EuropePMC ZIP fallback via pmcid. Probed behaviour: when the fetched
    #    landing page actually enumerates supplementary files (PLOS
    #    article/file links, Springer MOESM links) and none of those downloads
    #    was tabular, the ZIP holds the same files -- fail fast without paying
    #    the ZIP download. When the page enumerates nothing (Frontiers Nuxt
    #    page hides file URLs, eLife JS shell, PeerJ 403 bot wall, PLOS
    #    figshare-only supplements) or the landing fetch failed, the
    #    supplementaryFiles ZIP is the only route to the files.
    enumerated = landing_ok and bool(direct_urls or suppl_urls)
    if pmcid and not enumerated:
        saved = _harvest_europepmc_zip(client, doi_n, pmcid, dest_dir, max_files=3)
        if saved:
            return saved
        return []
    # 3) No PMC route: if the landing fetch failed transiently, let the lib retry.
    if not landing_ok:
        return lib.harvest_tabular_companions(
            client, doi_n, dest_dir, pmcid=None,
            reject_retracted_landing=reject_retracted_landing, max_files=3)
    return []


# ---------------------------------------------------------------------------
# PDF acquisition v2 (retry pass). Pass 1 funnel: 57 candidates had a verified
# tabular companion but no clean PDF under lib.acquire_clean_pdf (which tries
# at most 9 ranked URLs with the lib's lossless strip). v2 therefore tries up
# to 18 sources -- OpenAlex-ranked URLs plus Unpaywall and Semantic Scholar
# open-access PDF APIs (public OA APIs) plus the lib's publisher/EuropePMC
# extras -- and, when the lib strip fails, a custom pikepdf strip that also
# matches hex-encoded text runs. /Image XObjects are never touched; every
# accepted file still passes lib.audit_pdf(check_visual_red=True), the same
# lib title-match check, symmetric metadata sanitization, and exclusion-SHA
# checks as the lib path.
# ---------------------------------------------------------------------------

_WM_BYTES_RE = re.compile(rb"RETRACTED|WITHDRAWN", re.I)


def _bytes_contain_watermark(data: bytes) -> bool:
    if _WM_BYTES_RE.search(data or b""):
        return True
    # Hex-encoded PDF strings: decode <...> Tj operands and search again.
    for hexpart in re.findall(rb"<([0-9A-Fa-f\s]{8,})>", data or b""):
        compact = re.sub(rb"\s+", b"", hexpart)
        if len(compact) % 2:
            compact = compact[:-1]
        try:
            if _WM_BYTES_RE.search(bytes.fromhex(compact.decode("ascii"))):
                return True
        except Exception:
            continue
    return False


def _try_custom_strip(raw_pdf: Path, out_pdf: Path) -> bool:
    """pikepdf watermark strip variant: like lib.try_lossless_watermark_strip
    but BT-block and Form-XObject matching uses serialized bytes (literal and
    hex-decoded), catching watermarks the operand-string match misses."""
    try:
        import pikepdf
        with pikepdf.open(raw_pdf) as pdf:
            if pdf.is_encrypted or len(pdf.pages) < 3:
                return False
            root = pdf.Root
            if "/OCProperties" in root:
                ocp = root["/OCProperties"]
                if "/OCGs" in ocp:
                    keep = []
                    for ocg in ocp["/OCGs"]:
                        nm = str(ocg.get("/Name", ""))
                        if not re.search(r"retracted|withdrawn|watermark", nm, re.I):
                            keep.append(ocg)
                    ocp["/OCGs"] = pikepdf.Array(keep)
            for page in pdf.pages:
                if "/Annots" in page:
                    new_annots = []
                    for ann in page["/Annots"]:
                        try:
                            aobj = ann.get_object() if hasattr(ann, "get_object") else ann
                            sub = str(aobj.get("/Subtype", ""))
                            txt = f"{aobj.get('/Contents', '')} {aobj.get('/T', '')} {aobj.get('/Name', '')} {aobj.get('/Subj', '')}"
                            drop = sub in ("/Watermark", "/Stamp") or bool(re.search(r"retracted|withdrawn", txt, re.I))
                            if not drop and "/AP" in aobj and "/N" in aobj["/AP"]:
                                apn = aobj["/AP"]["/N"]
                                if isinstance(apn, pikepdf.Stream) and _bytes_contain_watermark(apn.read_bytes()):
                                    drop = True
                            if not drop:
                                new_annots.append(ann)
                        except Exception:
                            new_annots.append(ann)
                    if new_annots:
                        page["/Annots"] = pikepdf.Array(new_annots)
                    else:
                        del page["/Annots"]
                res = page.get("/Resources")
                if res and "/XObject" in res:
                    for xname in list(res["/XObject"].keys()):
                        try:
                            xo = res["/XObject"][xname]
                            if not isinstance(xo, pikepdf.Stream):
                                continue
                            if str(xo.get("/Subtype", "")) != "/Form":
                                continue  # NEVER touch /Image XObjects
                            if _bytes_contain_watermark(xo.read_bytes()) or "watermark" in str(xname).lower():
                                xo.write(b"")
                        except Exception:
                            continue
                try:
                    ops = pikepdf.parse_content_stream(page)
                    new_ops = []
                    in_bt = False
                    bt_buf: list = []
                    for operands, operator in ops:
                        op_str = str(operator)
                        if op_str == "BT":
                            in_bt = True
                            bt_buf = [(operands, operator)]
                        elif in_bt:
                            bt_buf.append((operands, operator))
                            if op_str == "ET":
                                blob = pikepdf.unparse_content_stream(bt_buf)
                                if not _bytes_contain_watermark(blob):
                                    new_ops.extend(bt_buf)
                                bt_buf = []
                        else:
                            new_ops.append((operands, operator))
                    if bt_buf:
                        new_ops.extend(bt_buf)
                    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
                except Exception:
                    pass
            if pdf.docinfo:
                for k in list(pdf.docinfo.keys()):
                    val = str(pdf.docinfo[k])
                    if re.search(r"retracted|withdrawn", val, re.I):
                        pdf.docinfo[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", "", val, flags=re.I).strip()
            try:
                with pdf.open_metadata(set_pikepdf_as_editor=False) as xmp:
                    for k in list(xmp.keys()):
                        v = xmp.get(k)
                        if isinstance(v, str) and re.search(r"retracted|withdrawn", v, re.I):
                            xmp[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", "", v, flags=re.I).strip()
            except Exception:
                pass
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            pdf.save(out_pdf)
        return out_pdf.exists()
    except Exception:
        return False


def _try_overlay_image_strip(raw_pdf: Path, out_pdf: Path) -> bool:
    """Remove a repeated full-page raster watermark overlay (pass-3 finding).

    Diagnosed on PLOS printable PDFs: the retraction stamp is a single
    2550x3300 RGB Image XObject invoked by `Do` on every page (21/21 pages,
    100% page coverage, 6.8% red pixels), while the article text layer and
    figures are separate operators/images. The lib strip cannot touch it
    (it never touches /Image XObjects, correctly, for figures). This variant
    only drops `Do` invocations of an image that simultaneously (a) appears
    on >=3 pages and >=40% of pages, (b) covers >=85% of the page, and
    (c) is >=1000x1000 with >=3% red-stamp pixels -- a repeated full-page
    overlay, which no figure plate satisfies. Article text/figure objects
    are untouched; the caller re-audits (clean + title-match) before use.
    Prototype verified: chars_total identical before/after (76984), all
    figure images retained, audit clean after removal."""
    try:
        doc = pymupdf.open(raw_pdf)
        n_pages = len(doc)
        pages_of: Counter = Counter()
        cover: dict[int, float] = {}
        dims: dict[int, tuple[int, int]] = {}
        for pno in range(n_pages):
            pg = doc[pno]
            parea = pg.rect.width * pg.rect.height
            if not parea:
                continue
            for img in pg.get_images(full=True):
                xref = img[0]
                pages_of[xref] += 1
                dims[xref] = (int(img[2]), int(img[3]))
                try:
                    for rc in pg.get_image_rects(xref):
                        cov = (rc.width * rc.height) / parea
                        if cov > cover.get(xref, 0):
                            cover[xref] = cov
                except Exception:
                    pass
        cands: set[int] = set()
        for xref, cnt in pages_of.items():
            w_px, h_px = dims.get(xref, (0, 0))
            if cnt < 3 or cnt < 0.4 * max(1, n_pages) or cover.get(xref, 0) < 0.85 or w_px < 1000 or h_px < 1000:
                continue
            try:
                pix = pymupdf.Pixmap(doc, xref)
            except Exception:
                continue
            if pix.n < 3:
                continue
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].astype(np.int16)
            r_, g_, b_ = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
            red = float(((r_ > 150) & ((r_ - g_) > 55) & ((r_ - b_) > 55)).mean())
            if red >= 0.03:
                cands.add(int(xref))
        doc.close()
        if not cands:
            return False
        removed = 0
        with pikepdf.open(raw_pdf) as pdf:
            for page in pdf.pages:
                res = page.get("/Resources")
                if not res or "/XObject" not in res:
                    continue
                drop_names = set()
                for name in list(res["/XObject"].keys()):
                    try:
                        xo = res["/XObject"][name]
                        if int(xo.objgen[0]) in cands:
                            drop_names.add(str(name))
                    except Exception:
                        continue
                if not drop_names:
                    continue
                ops = pikepdf.parse_content_stream(page)
                new_ops = [(o, op) for (o, op) in ops
                           if not (str(op) == "Do" and o and str(o[0]) in drop_names)]
                removed += len(ops) - len(new_ops)
                if len(new_ops) != len(ops):
                    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
            if removed == 0:
                return False
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            pdf.save(out_pdf)
        return out_pdf.exists()
    except Exception:
        return False


def _extra_pdf_urls(client, doi: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(tag: str, u: str | None) -> None:
        if u and u.startswith("http") and u not in seen:
            seen.add(u)
            out.append((tag, u))

    try:
        r = client.get(f"https://api.unpaywall.org/v2/{doi}?email=benchmark@manusift.example", timeout=12.0)
        if r.status_code == 200:
            data = r.json()
            best = data.get("best_oa_location") or {}
            add("unpaywall_best", best.get("url_for_pdf"))
            for loc in data.get("oa_locations") or []:
                add("unpaywall", loc.get("url_for_pdf"))
    except Exception:
        pass
    try:
        r = client.get(f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}?fields=openAccessPdf", timeout=12.0)
        if r.status_code == 200:
            add("semanticscholar", (r.json().get("openAccessPdf") or {}).get("url"))
    except Exception:
        pass
    return out


def acquire_clean_pdf_v2(client, doi: str, oa_work: dict | None, out_pdf: Path, tmp_dir: Path,
                         *, expected_title: str = "", allow_strip: bool = True,
                         excl_shas: set[str] | None = None) -> tuple[dict | None, Counter]:
    """Try up to 18 PDF sources; returns (pdf_info|None, diagnostic counters).
    Mirrors lib.acquire_clean_pdf acceptance rules (clean audit, title match,
    excluded-SHA rejection, symmetric metadata sanitization)."""
    diag: Counter = Counter()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    d = lib.norm_doi(doi)
    tag = lib.short_hash(d)
    urls: list[tuple[str, str]] = []
    seen_u: set[str] = set()

    def add(tag_u: str, u: str) -> None:
        if u and u.startswith("http") and u not in seen_u:
            seen_u.add(u)
            urls.append((tag_u, u))

    for t_u, u_u in lib.ranked_pdf_urls(d, oa_work):
        add(t_u, u_u)
    for t_u, u_u in _extra_pdf_urls(client, d):
        add(t_u, u_u)
    if d.startswith("10.1038/"):
        add("nature_pdf", f"https://www.nature.com/articles/{d.split('/', 1)[1]}.pdf")
    if d.startswith(("10.1186/", "10.1007/")):
        add("springer_pdf", f"https://link.springer.com/content/pdf/{d}.pdf")
    pmcid = ((oa_work or {}).get("ids") or {}).get("pmcid") or ""
    if pmcid:
        pid = pmcid.rstrip("/").split("/")[-1]
        if pid.upper().startswith("PMC"):
            add("epmc_pdf", f"https://europepmc.org/articles/{pid.upper()}?pdf=render")

    import shutil as _sh
    for idx, (src_tag, url) in enumerate(urls[:18]):
        raw_p = tmp_dir / f"{tag}_{idx}.raw.pdf"
        clean_p = tmp_dir / f"{tag}_{idx}.clean.pdf"
        try:
            ok_dl, _reason = lib.download_pdf_url(client, url, raw_p)
            if not ok_dl or not raw_p.exists():
                diag["dl_fail"] += 1
                continue
            raw_sha = lib.sha256_file(raw_p)
            if excl_shas and raw_sha in excl_shas:
                diag["excluded_sha"] += 1
                continue
            aud = lib.audit_pdf(raw_p, check_visual_red=True)
            stripped = False
            chosen = raw_p
            if not aud.get("clean"):
                diag["not_clean_raw"] += 1
                if allow_strip and int(aud.get("page_count") or 0) >= 3:
                    st = lib.try_lossless_watermark_strip(raw_p, clean_p)
                    if st and clean_p.exists() and lib.audit_pdf(clean_p, check_visual_red=True).get("clean"):
                        chosen = clean_p
                        stripped = True
                        diag["lib_strip_ok"] += 1
                    elif _try_custom_strip(raw_p, clean_p) and clean_p.exists() \
                            and lib.audit_pdf(clean_p, check_visual_red=True).get("clean"):
                        chosen = clean_p
                        stripped = True
                        diag["custom_strip_ok"] += 1
                    elif _try_overlay_image_strip(raw_p, clean_p) and clean_p.exists() \
                            and lib.audit_pdf(clean_p, check_visual_red=True).get("clean"):
                        chosen = clean_p
                        stripped = True
                        diag["overlay_strip_ok"] += 1
                    else:
                        diag["strip_fail"] += 1
                if aud.get("clean") is False and chosen is raw_p:
                    continue
            if expected_title and not lib.title_matches_pdf(expected_title, chosen):
                diag["title_mismatch"] += 1
                continue
            _sh.copy2(chosen, out_pdf)
            lib.sanitize_pdf_metadata_inplace(out_pdf)
            final_aud = lib.audit_pdf(out_pdf, check_visual_red=True)
            if not final_aud.get("clean"):
                diag["final_not_clean"] += 1
                out_pdf.unlink(missing_ok=True)
                continue
            final_sha = lib.sha256_file(out_pdf)
            if excl_shas and final_sha in excl_shas:
                diag["excluded_sha_final"] += 1
                out_pdf.unlink(missing_ok=True)
                continue
            diag["accepted"] += 1
            return {
                "pdf_path": str(out_pdf),
                "pdf_sha256": final_sha,
                "raw_sha256": raw_sha,
                "page_count": int(final_aud.get("page_count") or 0),
                "embedded_images": int(final_aud.get("embedded_images") or 0),
                "bytes": out_pdf.stat().st_size,
                "avg_chars_per_page": float(final_aud.get("avg_chars_per_page") or 0.0),
                "red_stamp_max_ratio": float(final_aud.get("red_stamp_max_ratio") or 0.0),
                "metadata": final_aud.get("metadata") or {},
                "clean": True,
                "watermarked": False,
                "watermark_stripped": stripped,
                "acquisition_method": "lossless_strip" if stripped else "open_api",
                "sub_source": src_tag,
                "source_url": url,
            }, diag
        except Exception:
            diag["exception"] += 1
            continue
        finally:
            raw_p.unlink(missing_ok=True)
            clean_p.unlink(missing_ok=True)
    return None, diag


# ---------------------------------------------------------------------------
# Targeted pass-3 discovery: landing-page prescreen + external datasets.
# Passes 1-2 (pool-order scan) funnel: 855+334 no_tabular. Many remaining
# candidates either (a) name a tabular supplement only as a bare filename /
# mimetype in the article payload (Frontiers Nuxt) with no direct URL,
# (b) link supplementary data in an external repository (Dryad / Zenodo /
# figshare / OSF) from the data-availability section, or (c) host PLOS
# supplements on figshare. A cheap landing-page prescreen (1 fetch/candidate)
# ranks candidates by indicator strength so the expensive harvest+PDF stages
# run only where a tabular file plausibly exists. External repository files
# are public OA downloads via each repository's public API/page links, and
# every saved file still passes lib.validate_tabular_bytes + SHA-256.
# ---------------------------------------------------------------------------

_EXTERNAL_KEYS = ("dryad", "zenodo", "figshare", "osf.io", "ndownloader")
_BARE_TABULAR_RE = re.compile(r"[A-Za-z0-9_\-\.]+\.(?:xlsx|xls|csv)\b", re.I)


def prescreen_landing(client, doi: str) -> dict:
    res = {"doi": lib.norm_doi(doi), "landing_ok": False, "direct_urls": [],
           "suppl_urls": [], "bare_tabular": [], "ext_urls": [], "has_suppl_kw": False}
    try:
        r = client.get(lib.article_landing_url(lib.norm_doi(doi)), timeout=14.0)
    except Exception:
        return res
    if r.status_code != 200 or not r.text:
        return res
    res["landing_ok"] = True
    txt = r.text
    res["direct_urls"] = lib.extract_tabular_urls_from_html(txt, str(r.url))
    res["suppl_urls"] = _extract_suppl_urls(txt, str(r.url))
    res["bare_tabular"] = sorted(set(_BARE_TABULAR_RE.findall(txt)))[:10]
    low = txt.lower()
    res["has_suppl_kw"] = ("supplementary" in low or "supporting information" in low)
    ext_urls: list[str] = []
    seen: set[str] = set()
    for raw in _HREF_RE.findall(txt):
        full = urljoin(str(r.url), html_lib.unescape(raw).replace("&amp;", "&"))
        if any(k in full.lower() for k in _EXTERNAL_KEYS) and full not in seen:
            seen.add(full)
            ext_urls.append(full)
    res["ext_urls"] = ext_urls[:8]
    return res


def _dedup_saved(saved: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen_sha: set[str] = set()
    kept_paths: set[str] = set()
    for cf in saved:
        sha = cf.get("sha256")
        if sha in seen_sha:
            # Only unlink a duplicate-content file if it is not the kept path
            # (the same path may legitimately be re-saved with identical bytes).
            if cf.get("path") not in kept_paths:
                Path(cf.get("path", "")).unlink(missing_ok=True)
            continue
        seen_sha.add(sha)
        kept_paths.add(cf.get("path") or "")
        out.append(cf)
    return out


def _harvest_external(client, doi: str, ext_urls: list[str], dest_dir: Path) -> list[dict]:
    doi_n = lib.norm_doi(doi)
    saved: list[dict] = []
    for u in ext_urls[:8]:
        if len(saved) >= 3:
            break
        low = u.lower()
        try:
            # Direct file links (figshare ndownloader, dataset file URLs).
            if "ndownloader" in low or Path(u.split("?")[0]).suffix.lower() in _TAB_EXTS:
                saved.extend(_try_download_urls(client, doi_n, [u], dest_dir, head_check=False))
                continue
            if "zenodo" in low:
                m = re.search(r"records/(\d+)", u) or re.search(r"zenodo\.(\d+)", u) \
                    or re.search(r"10\.5281/zenodo\.(\d+)", u)
                if not m:
                    continue
                r = client.get(f"https://zenodo.org/api/records/{m.group(1)}", timeout=15.0)
                if r.status_code != 200:
                    continue
                for f in (r.json().get("files") or []):
                    if Path(str(f.get("key") or "")).suffix.lower() in _TAB_EXTS:
                        dl = ((f.get("links") or {}).get("self") or "")
                        if dl:
                            saved.extend(_try_download_urls(client, doi_n, [dl], dest_dir, head_check=False))
                continue
            if "figshare" in low:
                ids = re.findall(r"/(\d{6,})(?:[/?#]|$)", u)
                done = False
                if ids:
                    r = client.get(f"https://api.figshare.com/v2/articles/{ids[-1]}", timeout=15.0)
                    if r.status_code == 200:
                        done = True
                        for f in (r.json().get("files") or []):
                            if Path(str(f.get("name") or "")).suffix.lower() in _TAB_EXTS and f.get("download_url"):
                                saved.extend(_try_download_urls(client, doi_n, [f["download_url"]], dest_dir, head_check=False))
                if not done:
                    # Institutional figshare portal page: follow its file links.
                    r = client.get(u, timeout=15.0)
                    if r.status_code == 200 and r.text:
                        furls = [urljoin(str(r.url), html_lib.unescape(h).replace("&amp;", "&"))
                                 for h in _HREF_RE.findall(r.text)]
                        furls = [x for x in furls if "ndownloader" in x.lower()][:6]
                        if furls:
                            saved.extend(_try_download_urls(client, doi_n, furls, dest_dir, head_check=False))
                continue
            if "dryad" in low:
                m = re.search(r"dataset/(.+)$", u)
                if not m:
                    continue
                ident = m.group(1).strip().strip("/")
                from urllib.parse import quote as _q
                for api_u in (f"https://datadryad.org/api/v2/datasets/{_q(ident, safe='')}",
                              f"https://datadryad.org/api/v2/datasets/{ident}"):
                    try:
                        r = client.get(api_u, timeout=15.0, headers={"Accept": "application/json"})
                    except Exception:
                        continue
                    if r.status_code != 200:
                        continue
                    try:
                        data = r.json()
                    except Exception:
                        continue
                    files = (((data.get("_embedded") or {}).get("files") or []) if isinstance(data, dict) else [])
                    for f in files:
                        fname = str(f.get("filename") or f.get("name") or "")
                        if Path(fname).suffix.lower() not in _TAB_EXTS:
                            continue
                        href = ((f.get("_links") or {}).get("download") or {}).get("href") or ""
                        if href:
                            dl = urljoin("https://datadryad.org", href)
                            saved.extend(_try_download_urls(client, doi_n, [dl], dest_dir, head_check=False))
                    if files:
                        break
                continue
            if "osf.io" in low:
                m = re.search(r"osf\.io/([a-z0-9]+)", u)
                if not m:
                    continue
                r = client.get(f"https://api.osf.io/v2/nodes/{m.group(1)}/files/osfstorage/", timeout=15.0)
                if r.status_code != 200:
                    continue
                for item in (r.json().get("data") or []):
                    name = str(((item.get("attributes") or {}).get("name") or ""))
                    dl = ((item.get("links") or {}).get("download") or "")
                    if Path(name).suffix.lower() in _TAB_EXTS and dl:
                        saved.extend(_try_download_urls(client, doi_n, [dl], dest_dir, head_check=False))
                continue
        except Exception:
            continue
    return _dedup_saved(saved)[:3]


def harvest_positive(cand: dict, oa_work: dict, excl_shas: set[str]) -> dict:
    """Worker: companions FIRST (fast filter), then clean PDF. Deletes its own
    companion files on PDF failure. Returns {ok, record|reason, modality}."""
    doi = lib.norm_doi(cand["doi"])
    tag = lib.short_hash(doi)
    pmcid_raw = ((oa_work or {}).get("ids") or {}).get("pmcid") or ""
    pmcid = pmcid_raw.rstrip("/").split("/")[-1] if pmcid_raw else None
    title = (oa_work.get("title") or cand.get("title") or "").strip()
    out_pdf = POS_PDF_DIR / f"{tag}.pdf"
    with lib.make_client(20.0) as client:
        comp_files = harvest_tabular_fast(
            client, doi, POS_COMP_DIR, pmcid=pmcid, reject_retracted_landing=False,
        )
        if not comp_files and cand.get("_ext_urls"):
            comp_files = _harvest_external(client, doi, list(cand.get("_ext_urls") or []), POS_COMP_DIR)
        if not comp_files:
            return {"ok": False, "doi": doi, "reason": "no_tabular_companion", "modality": cand.get("modality")}
        pdf_info, pdf_diag = acquire_clean_pdf_v2(
            client, doi, oa_work, out_pdf, TMP_DIR,
            expected_title=title, allow_strip=True, excl_shas=excl_shas,
        )
        if not pdf_info:
            for cf in comp_files:
                Path(cf["path"]).unlink(missing_ok=True)
            return {"ok": False, "doi": doi, "reason": "no_clean_pdf", "modality": cand.get("modality"),
                    "pdf_diag": dict(pdf_diag)}
    rec = build_pos_record(cand, oa_work, pdf_info, comp_files)
    # Final self-check in worker: clean + not watermarked.
    if not rec.get("clean") or rec.get("watermarked"):
        out_pdf.unlink(missing_ok=True)
        for cf in comp_files:
            Path(cf["path"]).unlink(missing_ok=True)
        return {"ok": False, "doi": doi, "reason": "final_audit_not_clean", "modality": cand.get("modality")}
    return {"ok": True, "doi": doi, "reason": "", "modality": cand.get("modality"), "record": rec}


def find_negative_fast(client, pos_rec: dict, *, excl: dict, used_dois: set[str],
                       used_shas: set[str]) -> dict | None:
    """1:1 hard-negative search mirroring lib.find_paired_hard_negative
    (Tier-1 same journal source ±1/±2 yr, Tier-2 same primary_topic ±2 yr,
    same filters), but companions are harvested with harvest_tabular_fast
    (checked BEFORE any PDF download) to avoid downloading the EuropePMC
    supplementary ZIP for every non-tabular candidate."""
    pos_doi = lib.norm_doi(pos_rec["doi"])
    pos_year = int(pos_rec.get("year") or 2020)
    pos_authors = pos_rec.get("authors") or []
    src_id = (pos_rec.get("journal_source_id") or "").strip().rstrip("/").split("/")[-1]
    topic_id = (pos_rec.get("primary_topic_id") or "").strip().rstrip("/").split("/")[-1]
    pref = pos_doi.split("/", 1)[0]

    queries: list[tuple[int, str]] = []
    if src_id:
        queries.append((1, f"primary_location.source.id:{src_id},publication_year:{pos_year - 1}-{pos_year + 1},is_retracted:false,open_access.is_oa:true,type:article"))
        queries.append((1, f"primary_location.source.id:{src_id},publication_year:{pos_year - 2}-{pos_year + 2},is_retracted:false,open_access.is_oa:true,type:article"))
    if topic_id:
        queries.append((2, f"primary_topic.id:{topic_id},publication_year:{pos_year - 2}-{pos_year + 2},is_retracted:false,open_access.is_oa:true,type:article"))

    sel = "id,doi,title,publication_year,authorships,primary_topic,open_access,locations,ids,is_retracted,primary_location,biblio"
    seen_cands: set[str] = set()
    for tier, filt in queries:
        url = str(lib.httpx.URL("https://api.openalex.org/works", params={
            "filter": filt, "per-page": 50, "select": sel, "mailto": lib.sl.OPENALEX_MAILTO,
        }))
        res = lib.cached_get_json(client, url, CACHE_DIR)
        works = (res or {}).get("results") or []
        if tier == 2:
            works.sort(key=lambda w: (0 if lib.norm_doi(w.get("doi")).startswith(pref + "/") else 1,
                                      abs(int(w.get("publication_year") or pos_year) - pos_year)))
        for w in works:
            if w.get("is_retracted"):
                continue
            ndoi = lib.norm_doi(w.get("doi"))
            if not ndoi or ndoi == pos_doi or ndoi in seen_cands or ndoi in used_dois or ndoi in excl["dois"]:
                continue
            seen_cands.add(ndoi)
            ntitle = (w.get("title") or "").strip()
            if not ntitle or "retract" in ntitle.lower() or "erratum" in ntitle.lower() \
                    or "corrigendum" in ntitle.lower() or "correction" in ntitle.lower():
                continue
            n_authors = lib.extract_authors_from_oa(w)
            if lib.overlaps_excluded_authors(n_authors, excl) or lib.overlaps_author_list(n_authors, pos_authors):
                continue
            pmcid_raw = (w.get("ids") or {}).get("pmcid") or ""
            pmcid = pmcid_raw.rstrip("/").split("/")[-1] if pmcid_raw else ""

            comp_files = harvest_tabular_fast(
                client, ndoi, NEG_COMP_DIR, pmcid=pmcid or None, reject_retracted_landing=True)
            if not comp_files:
                continue
            out_pdf = NEG_PDF_DIR / f"{lib.short_hash(ndoi)}.pdf"
            pdf_info, _pdf_diag = acquire_clean_pdf_v2(
                client, ndoi, w, out_pdf, TMP_DIR,
                expected_title=ntitle, allow_strip=False,
                excl_shas=excl["shas"] | used_shas,
            )
            if not pdf_info:
                for cf in comp_files:
                    Path(cf["path"]).unlink(missing_ok=True)
                continue
            pl = w.get("primary_location") or {}
            src = pl.get("source") or {}
            return {
                "pos_doi": pos_doi,
                "doi": ndoi,
                "label": "negative",
                "cohort": pos_rec["cohort"],
                "shard": pos_rec["shard"],
                "domain": pos_rec["domain"],
                "modality": pos_rec["modality"],
                "match_tier": tier,
                "title": ntitle,
                "journal": src.get("display_name") or pos_rec.get("journal") or "",
                "journal_source_id": src.get("id") or "",
                "year": int(w.get("publication_year") or pos_year),
                "pmcid": pmcid,
                "authors": n_authors,
                "has_tabular_companion": bool(comp_files),
                "companion_files": comp_files,
                **pdf_info,
            }
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--target", type=int, default=25)
    ap.add_argument("--batch-size", type=int, default=12)
    ap.add_argument("--fresh-attempts", action="store_true",
                    help="ignore previous attempted-DOI state (keep accepted pairs) and re-scan the pool with the current harvest logic")
    ap.add_argument("--targeted", action="store_true",
                    help="pass 3: landing-page prescreen of the pool, then harvest only indicator-positive candidates (incl. external Dryad/Zenodo/figshare/OSF datasets)")
    ap.add_argument("--max-journal-share", type=float, default=None,
                    help="override pool max_journal_share (coordinator-approved S2 relaxation to 0.60 only)")
    args = ap.parse_args()

    for d in (POS_PDF_DIR, NEG_PDF_DIR, POS_COMP_DIR, NEG_COMP_DIR, CACHE_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)

    pool = json.loads(POOL_PATH.read_text(encoding="utf-8"))
    candidates: list[dict] = pool["candidates"]
    modality_targets: dict[str, int] = dict(pool.get("modality_targets") or {})
    max_journal_share = float(pool.get("max_journal_share") or 0.45)
    # Coordinator-approved S2-local relaxation (Orca msg, 2026-12-13): after the
    # full 997-candidate pool exhausted at 21/25 with the 0.45 cap (PLoS ONE=11),
    # S2 may relax to 0.60 (max 15 of one journal) to close the last pairs while
    # keeping 100% 1:1 verified Excel parity; global val_v2 PLoS ONE share stays
    # well under 25%. Only via explicit --max-journal-share 0.60.
    effective_max_share = float(args.max_journal_share) if args.max_journal_share is not None else max_journal_share
    max_per_journal = max(1, int(args.target * effective_max_share))  # floor(25*0.45)=11; floor(25*0.60)=15

    excl = lib.load_exclusion_sets()
    print(f"[{SHARD_ID}] pool={len(candidates)} excl_dois={len(excl['dois'])} "
          f"excl_shas={len(excl['shas'])} target={args.target} max_journal={max_per_journal}", flush=True)

    # ---- Resume state -------------------------------------------------
    positives: dict[str, dict] = {}
    negatives: dict[str, dict] = {}   # keyed by pos_doi
    attempted: set[str] = set()
    funnel: Counter = Counter()

    def load_manifest_records(path: Path, key: str) -> list[dict]:
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if isinstance(raw, list):
            return raw
        return raw.get(key) or []

    for r in load_manifest_records(POS_MANIFEST, "positives"):
        if Path(r.get("pdf_path", "")).exists() and r.get("has_tabular_companion"):
            positives[lib.norm_doi(r["doi"])] = r
            attempted.add(lib.norm_doi(r["doi"]))
    for r in load_manifest_records(NEG_MANIFEST, "negatives"):
        if Path(r.get("pdf_path", "")).exists() and r.get("has_tabular_companion"):
            negatives[lib.norm_doi(r["pos_doi"])] = r
            attempted.add(lib.norm_doi(r["doi"]))
    # Keep only positives that already have a pair (pairs are the unit of work).
    paired_pos = {lib.norm_doi(d) for d in negatives}
    positives = {d: r for d, r in positives.items() if d in paired_pos}
    if positives:
        print(f"[{SHARD_ID}] resumed pairs={len(positives)}", flush=True)

    if STATE_PATH.exists():
        try:
            st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            attempted |= {lib.norm_doi(d) for d in st.get("attempted", [])}
            funnel.update({k: int(v) for k, v in (st.get("funnel") or {}).items()})
        except Exception:
            pass

    if args.fresh_attempts:
        # Retry pass: keep accepted pairs (and their DOIs in `attempted` via
        # the manifest loads above), but re-scan every other pool candidate
        # with the current (v2) harvest logic. Funnel counters stay cumulative
        # across passes; candidates_scanned therefore counts attempts.
        attempted = set(positives) | {lib.norm_doi(r["doi"]) for r in negatives.values()}
        funnel["retry_pass_scans_started"] += 1
        print(f"[{SHARD_ID}] fresh-attempts retry: keeping {len(positives)} pairs, re-scanning pool", flush=True)

    pairs: list[dict] = []
    used_dois: set[str] = set(excl["dois"])
    used_shas: set[str] = set(excl["shas"])
    for d, r in positives.items():
        used_dois.add(d)
        if r.get("pdf_sha256"):
            used_shas.add(r["pdf_sha256"])
    for pos_doi, r in negatives.items():
        used_dois.add(lib.norm_doi(r["doi"]))
        if r.get("pdf_sha256"):
            used_shas.add(r["pdf_sha256"])
    next_pair_idx = len(positives) + 1

    def checkpoint() -> None:
        pos_list = sorted(positives.values(), key=lambda r: (r.get("modality") or "", r.get("doi") or ""))
        neg_list = sorted(negatives.values(), key=lambda r: (r.get("modality") or "", r.get("pos_doi") or ""))
        write_json_atomic(POS_MANIFEST, {
            "shard": SHARD_ID, "cohort": "excel_paired", "count": len(pos_list),
            "target_pairs": args.target, "positives": pos_list,
        })
        write_json_atomic(NEG_MANIFEST, {
            "shard": SHARD_ID, "cohort": "excel_paired", "count": len(neg_list),
            "paired_count": len(neg_list), "negatives": neg_list,
        })
        write_json_atomic(PAIRS_MANIFEST, {
            "shard": SHARD_ID, "count": len(pairs), "pairs": pairs,
        })
        write_json_atomic(STATE_PATH, {"attempted": sorted(attempted), "funnel": dict(funnel)})

    def rebuild_pairs() -> list[dict]:
        out = []
        for pos_doi in sorted(negatives, key=lambda d: negatives[d].get("pair_id") or ""):
            n = negatives[pos_doi]
            p = positives.get(pos_doi) or {}
            out.append({
                "pair_id": n.get("pair_id") or p.get("pair_id"),
                "pos_doi": pos_doi, "neg_doi": lib.norm_doi(n.get("doi")),
                "pos_pdf_sha256": p.get("pdf_sha256"), "neg_pdf_sha256": n.get("pdf_sha256"),
                "pos_has_tabular_companion": bool(p.get("has_tabular_companion")),
                "neg_has_tabular_companion": bool(n.get("has_tabular_companion")),
                "modality": p.get("modality"), "domain": p.get("domain"),
                "pos_journal": p.get("journal"), "neg_journal": n.get("journal"),
                "match_tier": n.get("match_tier"),
                "pos_watermark_stripped": bool(p.get("watermark_stripped")),
            })
        return out

    pairs = rebuild_pairs()

    def mod_counts() -> Counter:
        return Counter(r.get("modality") or "" for r in positives.values())

    def journal_counts() -> Counter:
        return Counter((r.get("journal") or "").strip().lower() for r in positives.values() if r.get("journal"))

    def accepted_companion_shas() -> set[str]:
        out: set[str] = set()
        for r in list(positives.values()) + list(negatives.values()):
            for cf in r.get("companion_files") or []:
                if cf.get("sha256"):
                    out.add(cf["sha256"])
        return out

    # ---- 1) OpenAlex batch prefetch (chunks of 50, disk-cached) -------
    print(f"[{SHARD_ID}] OpenAlex batch prefetch for {len(candidates)} candidates ...", flush=True)
    oa_map: dict[str, dict] = {}
    with lib.make_client(20.0) as client:
        all_dois = [c["doi"] for c in candidates]
        for i in range(0, len(all_dois), 50):
            chunk = all_dois[i:i + 50]
            got = lib.openalex_batch_by_dois(client, chunk, CACHE_DIR)
            oa_map.update(got)
            if (i // 50) % 6 == 0 or i + 50 >= len(all_dois):
                print(f"[{SHARD_ID}]   OA {min(i+50, len(all_dois))}/{len(all_dois)} fetched_total={len(oa_map)}", flush=True)
    funnel["oa_prefetched_dois"] = len(oa_map)
    funnel["oa_retracted_true"] = sum(1 for w in oa_map.values() if w.get("is_retracted"))

    authors_by_doi: dict[str, list[dict]] = {}
    for d, w in oa_map.items():
        authors_by_doi[d] = lib.extract_authors_from_oa(w)

    queues: dict[str, list[dict]] = defaultdict(list)
    for c in candidates:
        queues[c.get("modality") or ""].append(c)

    main_client = lib.make_client(25.0)

    def try_pair(pos_rec: dict) -> bool:
        """Pair in main thread; on success register pair. On failure delete pos files.
        Retries (excluding the rejected negative) if a found negative shows author
        overlap with ANY accepted positive, or a duplicate companion SHA."""
        nonlocal next_pair_idx
        extra_dois: set[str] = set()
        extra_shas: set[str] = set()
        neg = None
        for _attempt in range(5):
            neg = find_negative_fast(
                main_client, pos_rec, excl=excl,
                used_dois=used_dois | extra_dois, used_shas=used_shas | extra_shas,
            )
            if not neg:
                break
            neg_authors = neg.get("authors") or []
            cross_overlap = any(
                lib.overlaps_author_list(neg_authors, other.get("authors") or [])
                for other in list(positives.values())
            ) or lib.overlaps_author_list(neg_authors, pos_rec.get("authors") or [])
            comp_dup = bool({cf.get("sha256") for cf in neg.get("companion_files") or []} & accepted_companion_shas())
            if cross_overlap or comp_dup:
                funnel["neg_reject_cross_pos_author_or_comp_dup"] += 1
                extra_dois.add(lib.norm_doi(neg["doi"]))
                if neg.get("pdf_sha256"):
                    extra_shas.add(neg["pdf_sha256"])
                _delete_record_files(neg)
                neg = None
                continue
            break
        if not neg:
            _delete_record_files(pos_rec)
            funnel["neg_pair_failed_pos_discarded"] += 1
            return False
        pair_id = f"s2_pair_{next_pair_idx:03d}"
        next_pair_idx += 1
        pos_rec["pair_id"] = pair_id
        neg["pair_id"] = pair_id
        neg.setdefault("has_tabular_companion", True)
        positives[pos_rec["doi"]] = pos_rec
        negatives[pos_rec["doi"]] = neg
        used_dois.add(pos_rec["doi"]); used_dois.add(lib.norm_doi(neg["doi"]))
        if pos_rec.get("pdf_sha256"):
            used_shas.add(pos_rec["pdf_sha256"])
        if neg.get("pdf_sha256"):
            used_shas.add(neg["pdf_sha256"])
        funnel[f"neg_paired_tier{neg.get('match_tier')}"] += 1
        pairs.append({
            "pair_id": pair_id, "pos_doi": pos_rec["doi"], "neg_doi": neg["doi"],
            "pos_pdf_sha256": pos_rec.get("pdf_sha256"), "neg_pdf_sha256": neg.get("pdf_sha256"),
            "pos_has_tabular_companion": True, "neg_has_tabular_companion": True,
            "modality": pos_rec.get("modality"), "domain": pos_rec.get("domain"),
            "pos_journal": pos_rec.get("journal"), "neg_journal": neg.get("journal"),
            "match_tier": neg.get("match_tier"),
            "pos_watermark_stripped": bool(pos_rec.get("watermark_stripped")),
        })
        if len(positives) % 5 == 0:
            checkpoint()
            print(f"[{SHARD_ID}] checkpoint pairs={len(positives)}/{args.target} "
                  f"mods={dict(mod_counts())}", flush=True)
        return True

    def process_batch(batch: list[dict], *, enforce_quota_mod: str | None, enforce_journal_cap: bool) -> None:
        """Parallel-harvest one batch, then accept+pair sequentially."""
        work: list[tuple[dict, dict]] = []
        for c in batch:
            d = lib.norm_doi(c["doi"])
            attempted.add(d)
            funnel["candidates_scanned"] += 1
            if d in excl["dois"]:
                funnel["reject_excluded_doi"] += 1
                continue
            w = oa_map.get(d)
            if not w:
                funnel["reject_no_openalex"] += 1
                continue
            authors = authors_by_doi.get(d, [])
            if lib.overlaps_excluded_authors(authors, excl):
                funnel["reject_excluded_author"] += 1
                continue
            if enforce_journal_cap:
                jname = ((((w.get("primary_location") or {}).get("source") or {}).get("display_name") or c.get("journal") or "")).strip().lower()
                if jname and journal_counts().get(jname, 0) >= max_per_journal:
                    funnel["reject_journal_cap_prefilter"] += 1
                    continue
            work.append((c, w))
        if not work:
            return
        excl_sha_snapshot = set(excl["shas"]) | {r["pdf_sha256"] for r in positives.values() if r.get("pdf_sha256")}
        results: list[dict] = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(harvest_positive, c, w, excl_sha_snapshot): lib.norm_doi(c["doi"]) for c, w in work}
            for fut in concurrent.futures.as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception as exc:
                    funnel[f"worker_exception_{type(exc).__name__}"] += 1
                    print(f"[{SHARD_ID}] worker exception {type(exc).__name__}: {exc}", flush=True)
        for res in results:
            if not res.get("ok"):
                funnel[f"pos_reject_{res.get('reason')}"] += 1
                for dk, dv in (res.get("pdf_diag") or {}).items():
                    funnel[f"pdfdiag_{dk}"] += int(dv)
                continue
            rec = res["record"]
            if len(positives) >= args.target:
                _delete_record_files(rec)
                funnel["pos_reject_target_reached"] += 1
                continue
            if enforce_quota_mod is not None and rec.get("modality") != enforce_quota_mod:
                _delete_record_files(rec)
                continue
            if enforce_quota_mod is not None and mod_counts().get(enforce_quota_mod, 0) >= modality_targets.get(enforce_quota_mod, 0):
                _delete_record_files(rec)
                funnel["pos_reject_modality_quota_filled"] += 1
                continue
            if enforce_journal_cap:
                jname = (rec.get("journal") or "").strip().lower()
                if jname and journal_counts().get(jname, 0) >= max_per_journal:
                    _delete_record_files(rec)
                    funnel["pos_reject_journal_cap"] += 1
                    continue
            sha = rec.get("pdf_sha256")
            if sha in used_shas:
                _delete_record_files(rec)
                funnel["pos_reject_dup_or_excluded_sha"] += 1
                continue
            if {cf.get("sha256") for cf in rec.get("companion_files") or []} & accepted_companion_shas():
                _delete_record_files(rec)
                funnel["pos_reject_dup_companion_sha"] += 1
                continue
            # Global pos-neg author hygiene: new positive must not share any
            # author with any already-accepted negative.
            if any(lib.overlaps_author_list(rec.get("authors") or [], n.get("authors") or [])
                   for n in negatives.values()):
                _delete_record_files(rec)
                funnel["pos_reject_cross_neg_author_overlap"] += 1
                continue
            funnel["pos_harvested_clean_with_tabular"] += 1
            print(f"[{SHARD_ID}] pos ok {rec['doi']} mod={rec.get('modality')} "
                  f"journal={rec.get('journal')} stripped={rec.get('watermark_stripped')} "
                  f"pairs={len(positives)}/{args.target} -> pairing ...", flush=True)
            try_pair(rec)

    # ---- 1b) Targeted pass 3 (only with --targeted) --------------------
    if args.targeted:
        attempted = set(positives) | {lib.norm_doi(r["doi"]) for r in negatives.values()}
        funnel["targeted_pass_started"] += 1
        print(f"[{SHARD_ID}] targeted pass: prescreening pool landing pages ...", flush=True)
        accepted_dois = set(positives) | {lib.norm_doi(r["doi"]) for r in negatives.values()}

        def _prescreen_work(c: dict):
            with lib.make_client(20.0) as cl:
                return prescreen_landing(cl, c["doi"])

        prescreen_pool: list[dict] = []
        for c in candidates:
            d = lib.norm_doi(c["doi"])
            if d in accepted_dois or d in excl["dois"]:
                continue
            w = oa_map.get(d)
            if not w:
                continue
            if lib.overlaps_excluded_authors(authors_by_doi.get(d, []), excl):
                continue
            prescreen_pool.append(c)
        ranked: list[tuple[int, dict]] = []
        tier_counts: Counter = Counter()
        _pre_path = CACHE_DIR / "pass3_prescreen.json"
        _cached = None
        if _pre_path.exists():
            try:
                _cached = json.loads(_pre_path.read_text(encoding="utf-8"))
            except Exception:
                _cached = None
        if _cached and _cached.get("indicator_dois"):
            by_doi = {lib.norm_doi(c["doi"]): c for c in prescreen_pool}
            for d_cached in _cached["indicator_dois"]:
                c_cached = by_doi.get(lib.norm_doi(d_cached))
                if c_cached:
                    c_cached["_ext_urls"] = c_cached.get("_ext_urls") or []
                    ranked.append((0, c_cached))  # cached list order already encodes tiers
            tier_counts.update({int(k): int(v) for k, v in (_cached.get("tier_counts") or {}).items()})
            print(f"[{SHARD_ID}] prescreen cache reused: ranked={len(ranked)}", flush=True)
        else:
            prescreen_results: dict[str, dict] = {}
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
                futs = {ex.submit(_prescreen_work, c): lib.norm_doi(c["doi"]) for c in prescreen_pool}
                done_n = 0
                for fut in concurrent.futures.as_completed(futs):
                    done_n += 1
                    try:
                        res = fut.result()
                        prescreen_results[res["doi"]] = res
                    except Exception:
                        pass
                    if done_n % 150 == 0:
                        print(f"[{SHARD_ID}]   prescreen {done_n}/{len(prescreen_pool)}", flush=True)
            for c in prescreen_pool:
                d = lib.norm_doi(c["doi"])
                res = prescreen_results.get(d)
                if not res:
                    continue
                w = oa_map.get(d) or {}
                pmcid_c = ((w.get("ids") or {}).get("pmcid") or "").rstrip("/").split("/")[-1]
                tier = None
                if res.get("direct_urls"):
                    tier = 0
                elif res.get("bare_tabular") or res.get("suppl_urls"):
                    tier = 1
                elif res.get("ext_urls"):
                    tier = 2
                elif pmcid_c and (d.startswith(("10.3389/", "10.7554/", "10.7717/"))
                                  and (not res.get("landing_ok") or res.get("has_suppl_kw"))):
                    tier = 3
                if tier is None:
                    continue
                c["_ext_urls"] = res.get("ext_urls") or []
                c["_prescreen_tier"] = tier
                tier_counts[tier] += 1
                ranked.append((tier, c))
            ranked.sort(key=lambda tc: tc[0])  # stable: pool order within tier
            _pre_path.write_text(json.dumps({
                "pool_screened": len(prescreen_pool),
                "tier_counts": {str(k): v for k, v in sorted(tier_counts.items())},
                "indicator_dois": [lib.norm_doi(c["doi"]) for _t, c in ranked],
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        funnel["prescreen_screened"] = len(prescreen_pool)
        for t_i, t_n in sorted(tier_counts.items()):
            funnel[f"prescreen_tier{t_i}"] = t_n
        print(f"[{SHARD_ID}] prescreen done: screened={len(prescreen_pool)} "
              f"tiers={dict(sorted(tier_counts.items()))} ranked={len(ranked)}", flush=True)
        idx = 0
        while len(positives) < args.target and idx < len(ranked):
            batch = [c for _t, c in ranked[idx:idx + args.batch_size * 3]]
            idx += len(batch)
            process_batch(batch, enforce_quota_mod=None, enforce_journal_cap=True)
            print(f"[{SHARD_ID}] targeted tier-batch done total={len(positives)}/{args.target} "
                  f"ranked_consumed={idx}/{len(ranked)}", flush=True)
            checkpoint()

    # ---- 2) Phase 1: modality quotas + journal cap --------------------
    for mod, quota in modality_targets.items():
        queue = queues.get(mod, [])
        idx = 0
        while len(positives) < args.target and mod_counts().get(mod, 0) < quota:
            upcoming = [c for c in queue[idx:] if lib.norm_doi(c["doi"]) not in attempted]
            if not upcoming:
                print(f"[{SHARD_ID}] modality {mod} exhausted at {mod_counts().get(mod,0)}/{quota}", flush=True)
                break
            batch = upcoming[:args.batch_size]
            idx = queue.index(batch[0]) + len(batch) if batch and batch[0] in queue else idx + len(batch)
            process_batch(batch, enforce_quota_mod=mod, enforce_journal_cap=True)
            print(f"[{SHARD_ID}] phase1 mod={mod} {mod_counts().get(mod,0)}/{quota} "
                  f"total={len(positives)}/{args.target} scanned_attempted={len(attempted)}", flush=True)
            checkpoint()

    # ---- 3) Phase 2/3: top-up any modality (cap, then relaxed) -------
    for enforce_cap in (True, False):
        if len(positives) >= args.target:
            break
        print(f"[{SHARD_ID}] top-up phase enforce_cap={enforce_cap} total={len(positives)}/{args.target}", flush=True)
        while len(positives) < args.target:
            upcoming = [c for c in candidates if lib.norm_doi(c["doi"]) not in attempted]
            if not upcoming:
                print(f"[{SHARD_ID}] top-up exhausted (cap={enforce_cap})", flush=True)
                break
            batch = upcoming[:args.batch_size]
            process_batch(batch, enforce_quota_mod=None, enforce_journal_cap=enforce_cap)
            print(f"[{SHARD_ID}] topup cap={enforce_cap} total={len(positives)}/{args.target} "
                  f"attempted={len(attempted)}", flush=True)
            checkpoint()

    # ---- 4) Final: prune orphans, write manifests/funnel/report ------
    pairs = rebuild_pairs()
    referenced: set[str] = set()
    for r in list(positives.values()) + list(negatives.values()):
        if r.get("pdf_path"):
            referenced.add(str(Path(r["pdf_path"])))
        for cf in r.get("companion_files") or []:
            referenced.add(str(Path(cf["path"])))
    orphan_pruned = 0
    for d in (POS_PDF_DIR, NEG_PDF_DIR, POS_COMP_DIR, NEG_COMP_DIR):
        if d.exists():
            for f in d.iterdir():
                if f.is_file() and str(f) not in referenced:
                    f.unlink(missing_ok=True)
                    orphan_pruned += 1
    funnel["orphan_files_pruned"] = orphan_pruned

    checkpoint()
    write_json_atomic(PAIRS_MANIFEST, {"shard": SHARD_ID, "count": len(pairs), "pairs": pairs})
    journals_top = Counter(r.get("journal") or "(unknown)" for r in positives.values()).most_common(12)
    funnel_obj = {
        "shard": SHARD_ID, "cohort": "excel_paired",
        "target_pairs": args.target,
        "achieved_pos": len(positives), "achieved_neg": len(negatives),
        "achieved_by_modality": dict(mod_counts()),
        "modality_targets": modality_targets,
        "achieved_by_domain": dict(Counter(r.get("domain") or "" for r in positives.values())),
        "achieved_by_prefix": dict(Counter((r.get("doi") or "").split("/")[0] for r in positives.values())),
        "top_journals": journals_top,
        "max_journal_share_achieved": (max((c for _, c in journals_top), default=0) / max(1, len(positives))),
        "max_journal_share_cap_used": effective_max_share,
        "max_journal_share_pool_spec": max_journal_share,
        "watermark_stripped_pos": sum(1 for r in positives.values() if r.get("watermark_stripped")),
        "with_tabular_companion_pos": sum(1 for r in positives.values() if r.get("has_tabular_companion")),
        "with_tabular_companion_neg": sum(1 for r in negatives.values() if r.get("has_tabular_companion")),
        "attempted_positive_dois": len(attempted),
        "funnel": dict(sorted(funnel.items())),
        "generated_at_unix": int(time.time()),
    }
    write_json_atomic(FUNNEL_PATH, funnel_obj)

    report = [
        f"# val_v2 Shard S2 — {SHARD_ID} Report",
        "",
        f"- Target: {args.target} positives + {args.target} paired negatives (1:1 Companion-Excel)",
        f"- Achieved: {len(positives)} positives, {len(negatives)} negatives, {len(pairs)} pairs",
        f"- Modality (target): " + ", ".join(f"{k} {mod_counts().get(k,0)}/{v}" for k, v in modality_targets.items()),
        f"- By prefix: " + ", ".join(f"{k}={v}" for k, v in sorted(funnel_obj['achieved_by_prefix'].items())),
        f"- Top journals: " + ", ".join(f"{j}={c}" for j, c in journals_top[:6]),
        f"- Max journal share: {funnel_obj['max_journal_share_achieved']:.3f} (cap used {effective_max_share}; pool spec {max_journal_share})",
        (f"- NOTE: S2 local journal cap relaxed {max_journal_share} -> {effective_max_share} per coordinator approval after full-pool exhaustion at 21/25 with PLoS ONE at the 0.45 cap; global val_v2 PLoS ONE share remains well under 25%."
         if effective_max_share > max_journal_share else "- Journal cap: pool spec, no relaxation used."),
        f"- Positives watermark-stripped (lossless): {funnel_obj['watermark_stripped_pos']}",
        f"- Tabular companions: pos {funnel_obj['with_tabular_companion_pos']}/{len(positives)}, "
        f"neg {funnel_obj['with_tabular_companion_neg']}/{len(negatives)}",
        f"- Attempted positive DOIs: {len(attempted)}; orphan files pruned: {orphan_pruned}",
        "",
        "## Funnel (top rejections)",
        "",
    ]
    for k, v in sorted(funnel.items(), key=lambda kv: -kv[1])[:20]:
        report.append(f"- {k}: {v}")
    report.append("")
    report.append("Virgin benchmark: manusift-core/apps/backend screening was NOT run on val_v2.")
    (SHARD_DIR / "shard_report.md").write_text("\n".join(report) + "\n", encoding="utf-8")

    # Remove _tmp residue entirely (task requirement).
    shutil.rmtree(TMP_DIR, ignore_errors=True)

    print(f"[{SHARD_ID}] DONE pos={len(positives)}/{args.target} neg={len(negatives)}/{args.target}", flush=True)
    return 0 if (len(positives) == args.target and len(negatives) == args.target) else 3


if __name__ == "__main__":
    raise SystemExit(main())
