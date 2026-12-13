"""Shared read-only toolkit for bench_500 parallel shard acquisition workers.

Provides:
  - Fast, polite HTTP client with fail-fast timeouts and disk JSON caching
  - Strict pymupdf + pikepdf PDF hygiene auditor (matching Pilot-50 rules)
  - Audited lossless pikepdf watermark-layer stripper (Annotations / Form XObjects / OCG / Metadata;
    NEVER re-encodes embedded Image XObjects; re-runs strict hygiene + visual red-overlay check)
  - Batched OpenAlex DOI enrichment & journal-year negative candidate lookup
  - Multi-source clean PDF acquisition (preprint/repo -> PLOS printable -> Unpaywall/Crossref -> PMC -> lossless strip)
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pikepdf
import pymupdf

USER_AGENT = "ManuSiftBenchmark/2.0 (mailto:benchmark@manusift.example)"
OPENALEX_MAILTO = "benchmark@manusift.example"
UNPAYWALL_EMAIL = "benchmark@manusift.example"

RETRACT_TEXT_RE = re.compile(
    r"\b(retracted\s+article|this\s+article\s+has\s+been\s+retracted|retraction\s+notice|"
    r"withdrawn\s+article|article\s+withdrawn|retraction\s+note|retracted\s+paper)\b",
    re.I,
)
WATERMARK_WORD_RE = re.compile(r"\b(retracted|withdrawn)\b", re.I)
WM_STREAM_RE = re.compile(rb"(RETRACTED|WITHDRAWN|Retracted\s+Article|Watermark)", re.I)

PREPRINT_DOMAINS = (
    "arxiv.org", "biorxiv.org", "medrxiv.org", "osf.io", "psyarxiv.com",
    "socarxiv.org", "chemrxiv.org", "zenodo.org", "researchsquare.com",
    "hal.science", "hal.archives-ouvertes.fr", "figshare.com",
    "europepmc.org/article/ppr", "preprints.org", "authorea.com", "eprints.",
)

PLOS_JOURNAL_MAP = {
    "pone": "plosone",
    "pbio": "plosbiology",
    "pmed": "plosmedicine",
    "pgen": "plosgenetics",
    "ppat": "plospathogens",
    "pcbi": "ploscompbiol",
    "pntd": "plosntds",
    "pgph": "globalpublichealth",
    "pdig": "digitalhealth",
    "pclm": "climate",
    "pwat": "water",
    "pstr": "sustainabilitytransformation",
    "pmen": "mentalhealth",
}


def norm_doi(s: str | None) -> str:
    if not s:
        return ""
    s = s.strip().lower()
    for pfx in ("https://doi.org/", "http://doi.org/", "http://dx.doi.org/", "https://dx.doi.org/", "doi:"):
        if s.startswith(pfx):
            s = s[len(pfx):]
    return s.strip()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def short_hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]


def plos_printable_url(doi: str) -> str | None:
    m = re.match(r"^10\.1371/journal\.([a-z]{4})\.\d+$", doi.lower())
    if not m:
        return None
    slug = PLOS_JOURNAL_MAP.get(m.group(1), "plosone")
    return f"https://journals.plos.org/{slug}/article/file?id={doi}&type=printable"


def _resolve_http_proxy() -> str | None:
    """Use HTTP/HTTPS proxy if configured (ignoring SOCKS ALL_PROXY which requires socksio)."""
    import os
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        val = (os.environ.get(key) or "").strip()
        if val.lower().startswith(("http://", "https://")):
            return val
    return None


def make_client(timeout: float = 15.0) -> httpx.Client:
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout, connect=8.0),
        "follow_redirects": True,
        "trust_env": False,
        "headers": {"User-Agent": USER_AGENT, "Accept": "*/*"},
        "limits": httpx.Limits(max_connections=20, max_keepalive_connections=10),
    }
    proxy = _resolve_http_proxy()
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.Client(**kwargs)


def cached_get_json(client: httpx.Client, url: str, cache_dir: Path, retries: int = 2) -> dict | None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json"
    cpath = cache_dir / key
    if cpath.exists():
        try:
            return json.loads(cpath.read_text(encoding="utf-8"))
        except Exception:
            pass
    for attempt in range(retries + 1):
        try:
            r = client.get(url)
            if r.status_code == 200:
                data = r.json()
                cpath.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                return data
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            return None
        except Exception:
            time.sleep(0.8 * (attempt + 1))
    return None


def openalex_batch_by_dois(client: httpx.Client, dois: list[str], cache_dir: Path) -> dict[str, dict]:
    """Fetch OpenAlex works in batches of 50 DOIs per single HTTP call."""
    out: dict[str, dict] = {}
    sel = (
        "id,doi,title,publication_year,authorships,primary_topic,open_access,"
        "locations,ids,is_retracted,primary_location,biblio"
    )
    for i in range(0, len(dois), 50):
        chunk = [norm_doi(d) for d in dois[i:i + 50] if d]
        if not chunk:
            continue
        filt = "doi:" + "|".join(chunk)
        url = str(httpx.URL("https://api.openalex.org/works", params={
            "filter": filt, "per-page": 50, "select": sel, "mailto": OPENALEX_MAILTO,
        }))
        page = cached_get_json(client, url, cache_dir)
        if not page:
            continue
        for w in page.get("results") or []:
            d = norm_doi(w.get("doi"))
            if d:
                out[d] = w
    return out


def _red_stamp_ratio(page: pymupdf.Page) -> float:
    """Detect bright red diagonal/banner watermark pixels (72 DPI render)."""
    try:
        pix = page.get_pixmap(dpi=60, alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        r = arr[:, :, 0].astype(np.int16)
        g = arr[:, :, 1].astype(np.int16)
        b = arr[:, :, 2].astype(np.int16)
        # Red watermark/stamp pixels: strong R dominance over G and B, excluding dark text
        red_mask = (r > 150) & ((r - g) > 55) & ((r - b) > 55)
        return float(red_mask.mean())
    except Exception:
        return 0.0


def audit_pdf(path: Path, check_visual_red: bool = True) -> dict[str, Any]:
    """Strict hygiene audit matching Pilot-50 criteria + visual red-stamp check."""
    res: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "bytes": path.stat().st_size if path.exists() else 0,
        "page_count": 0,
        "embedded_images": 0,
        "chars_total": 0,
        "avg_chars_per_page": 0.0,
        "text_layer": False,
        "first_pages_retraction_keyword": False,
        "watermark_pages": [],
        "red_stamp_max_ratio": 0.0,
        "metadata": {},
        "title_has_retracted": False,
        "sha256": None,
        "pikepdf_ok": False,
        "encrypted": False,
        "contaminated": False,
        "clean": False,
        "reject_reasons": [],
    }
    if not path.exists() or res["bytes"] < 15_000:
        res["reject_reasons"].append("missing_or_too_small")
        return res
    try:
        with path.open("rb") as f:
            head = f.read(8)
        if not head.startswith(b"%PDF-"):
            res["reject_reasons"].append("not_pdf_magic")
            return res
    except Exception:
        res["reject_reasons"].append("read_error")
        return res

    res["sha256"] = sha256_file(path)

    # pikepdf integrity check
    try:
        with pikepdf.open(path) as pdf:
            res["encrypted"] = bool(pdf.is_encrypted)
            res["pikepdf_ok"] = len(pdf.pages) > 0
            if res["encrypted"]:
                res["reject_reasons"].append("encrypted")
    except Exception:
        res["reject_reasons"].append("pikepdf_open_failed")
        return res

    # pymupdf deep content & watermark check
    try:
        doc = pymupdf.open(path)
        n = len(doc)
        res["page_count"] = n
        meta = dict(doc.metadata or {})
        res["metadata"] = meta
        title_str = f"{meta.get('title', '')} {meta.get('subject', '')}"
        res["title_has_retracted"] = bool(WATERMARK_WORD_RE.search(title_str))

        if n < 3:
            res["reject_reasons"].append("too_few_pages_notice_or_stub")

        chars_total = 0
        img_total = 0
        wm_pages: list[int] = []
        first2_hits = 0
        max_red = 0.0

        for idx in range(n):
            pg = doc[idx]
            txt = pg.get_text("text") or ""
            chars_total += len(txt)
            try:
                img_total += len(pg.get_images(full=False))
            except Exception:
                pass

            if idx < 2 and (RETRACT_TEXT_RE.search(txt) or WATERMARK_WORD_RE.search(txt[:800])):
                first2_hits += 1

            # Check large/rotated/red watermark text spans
            page_wm = False
            try:
                td = pg.get_text("dict")
                for blk in td.get("blocks") or []:
                    for line in blk.get("lines") or []:
                        ltxt = "".join(sp.get("text", "") for sp in (line.get("spans") or []))
                        if not WATERMARK_WORD_RE.search(ltxt):
                            continue
                        dx, dy = line.get("dir", (1.0, 0.0))
                        rotated = abs(dy) > 0.25
                        for sp in line.get("spans") or []:
                            sz = float(sp.get("size", 0))
                            col = int(sp.get("color", 0))
                            r_c = (col >> 16) & 255
                            g_c = (col >> 8) & 255
                            b_c = col & 255
                            is_red = (r_c > 140 and (r_c - g_c) > 50 and (r_c - b_c) > 50)
                            if sz >= 18.0 or rotated or is_red:
                                page_wm = True
                                break
                        if page_wm:
                            break
            except Exception:
                pass

            if page_wm or (idx >= 2 and RETRACT_TEXT_RE.search(txt[:600])):
                wm_pages.append(idx + 1)

            if check_visual_red and idx in (0, 1, min(n - 1, 2)):
                rr = _red_stamp_ratio(pg)
                if rr > max_red:
                    max_red = rr

        doc.close()
        res["chars_total"] = chars_total
        res["embedded_images"] = img_total
        res["avg_chars_per_page"] = (chars_total / n) if n else 0.0
        res["text_layer"] = res["avg_chars_per_page"] >= 150.0
        res["first_pages_retraction_keyword"] = first2_hits > 0
        res["watermark_pages"] = wm_pages
        res["red_stamp_max_ratio"] = round(max_red, 5)

        if not res["text_layer"]:
            res["reject_reasons"].append("no_text_layer")
        if first2_hits > 0:
            res["reject_reasons"].append("retraction_keyword_first2_pages")
        if len(wm_pages) >= 1:
            res["reject_reasons"].append("watermark_text_detected")
        if check_visual_red and max_red >= 0.018:
            res["reject_reasons"].append(f"red_visual_stamp_ratio_{max_red:.3f}")

        res["contaminated"] = bool(
            first2_hits > 0 or len(wm_pages) >= 1 or (check_visual_red and max_red >= 0.018)
        )
        res["clean"] = len(res["reject_reasons"]) == 0
    except Exception as exc:
        res["reject_reasons"].append(f"pymupdf_error:{type(exc).__name__}")
    return res


def sanitize_pdf_metadata_inplace(path: Path) -> bool:
    """Losslessly clear '[RETRACTED]' tokens from PDF Info/XMP metadata without touching page content."""
    try:
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            changed = False
            if pdf.docinfo:
                for k in list(pdf.docinfo.keys()):
                    val = str(pdf.docinfo[k])
                    if WATERMARK_WORD_RE.search(val):
                        cleaned = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", "", val, flags=re.I).strip()
                        pdf.docinfo[k] = cleaned
                        changed = True
            with pdf.open_metadata(set_pikepdf_as_editor=False) as xmp:
                for k in list(xmp.keys()):
                    v = xmp.get(k)
                    if isinstance(v, str) and WATERMARK_WORD_RE.search(v):
                        xmp[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", "", v, flags=re.I).strip()
                        changed = True
            if changed:
                pdf.save(path)
            return changed
    except Exception:
        return False


def try_lossless_watermark_strip(raw_pdf: Path, out_pdf: Path) -> dict[str, Any] | None:
    """Losslessly strip removable PDF watermark layers (Annotations / Form XObjects / OCG / Metadata).

    NEVER re-encodes or touches /Subtype /Image XObjects.
    Re-runs full strict audit_pdf(out_pdf, check_visual_red=True); returns audit dict only if clean=True.
    """
    try:
        with pikepdf.open(raw_pdf) as pdf:
            if pdf.is_encrypted or len(pdf.pages) < 3:
                return None

            # Drop watermark OCGs if declared
            root = pdf.Root
            if "/OCProperties" in root:
                ocp = root["/OCProperties"]
                if "/OCGs" in ocp:
                    keep_ocgs = []
                    for ocg in ocp["/OCGs"]:
                        nm = str(ocg.get("/Name", ""))
                        if not WATERMARK_WORD_RE.search(nm) and "watermark" not in nm.lower():
                            keep_ocgs.append(ocg)
                    ocp["/OCGs"] = pikepdf.Array(keep_ocgs)

            for page in pdf.pages:
                # 1) Remove Stamp / Watermark / Retraction annotations
                if "/Annots" in page:
                    new_annots = []
                    for ann in page["/Annots"]:
                        try:
                            aobj = ann.get_object() if hasattr(ann, "get_object") else ann
                            sub = str(aobj.get("/Subtype", ""))
                            txt = f"{aobj.get('/Contents', '')} {aobj.get('/T', '')} {aobj.get('/Name', '')} {aobj.get('/Subj', '')}"
                            drop = False
                            if sub in ("/Watermark", "/Stamp") or WATERMARK_WORD_RE.search(txt):
                                drop = True
                            elif "/AP" in aobj and "/N" in aobj["/AP"]:
                                apn = aobj["/AP"]["/N"]
                                if isinstance(apn, pikepdf.Stream):
                                    raw_b = apn.read_bytes()
                                    if WM_STREAM_RE.search(raw_b):
                                        drop = True
                            if not drop:
                                new_annots.append(ann)
                        except Exception:
                            new_annots.append(ann)
                    if new_annots:
                        page["/Annots"] = pikepdf.Array(new_annots)
                    else:
                        del page["/Annots"]

                # 2) Blank out ONLY Form XObjects (NEVER /Image!) containing RETRACTED/WITHDRAWN watermark text
                res = page.get("/Resources")
                if res and "/XObject" in res:
                    xobjs = res["/XObject"]
                    for xname in list(xobjs.keys()):
                        try:
                            xo = xobjs[xname]
                            if not isinstance(xo, pikepdf.Stream):
                                continue
                            if str(xo.get("/Subtype", "")) != "/Form":
                                continue  # NEVER touch /Image XObjects!
                            data = xo.read_bytes()
                            if WM_STREAM_RE.search(data) or "watermark" in str(xname).lower():
                                xo.write(b"")
                        except Exception:
                            continue

                # 3) Remove inline BT...ET blocks containing RETRACTED/WITHDRAWN from page content streams
                try:
                    ops = pikepdf.parse_content_stream(page)
                    new_ops = []
                    in_bt = False
                    bt_buf = []
                    for operands, operator in ops:
                        op_str = str(operator)
                        if op_str == "BT":
                            in_bt = True
                            bt_buf = [(operands, operator)]
                        elif in_bt:
                            bt_buf.append((operands, operator))
                            if op_str == "ET":
                                in_bt = False
                                # Inspect concatenated text tokens inside this BT..ET block
                                joined = " ".join(
                                    str(o) for ops_i, op_i in bt_buf
                                    if str(op_i) in ("Tj", "TJ", "'", '"')
                                    for o in ops_i
                                )
                                if not RETRACT_TEXT_RE.search(joined) and not re.search(r"\bRETRACTED\b|\bWITHDRAWN\b", joined):
                                    new_ops.extend(bt_buf)
                                bt_buf = []
                        else:
                            new_ops.append((operands, operator))
                    if bt_buf:
                        new_ops.extend(bt_buf)
                    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
                except Exception:
                    pass

            # 4) Sanitize metadata
            if pdf.docinfo:
                for k in list(pdf.docinfo.keys()):
                    val = str(pdf.docinfo[k])
                    if WATERMARK_WORD_RE.search(val):
                        pdf.docinfo[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", "", val, flags=re.I).strip()
            with pdf.open_metadata(set_pikepdf_as_editor=False) as xmp:
                for k in list(xmp.keys()):
                    v = xmp.get(k)
                    if isinstance(v, str) and WATERMARK_WORD_RE.search(v):
                        xmp[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", "", v, flags=re.I).strip()

            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            pdf.save(out_pdf)
    except Exception:
        if out_pdf.exists():
            out_pdf.unlink(missing_ok=True)
        return None

    audit = audit_pdf(out_pdf, check_visual_red=True)
    if audit["clean"]:
        audit["watermark_stripped"] = True
        return audit
    out_pdf.unlink(missing_ok=True)
    return None


def download_pdf_url(client: httpx.Client, url: str, dest: Path) -> tuple[bool, str]:
    try:
        r = client.get(url)
        if r.status_code != 200:
            return False, f"http_{r.status_code}"
        ct = (r.headers.get("content-type") or "").lower()
        body = r.content
        if len(body) < 15_000 or not body[:8].startswith(b"%PDF-"):
            return False, f"not_pdf:{ct[:40]}:{len(body)}b"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
        return True, "ok"
    except Exception as exc:
        return False, f"err:{type(exc).__name__}"


def ranked_pdf_urls(doi: str, oa_work: dict | None) -> list[tuple[str, str]]:
    """Return ordered list of (source_tag, url) prioritized for watermark-free copies."""
    urls: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(tag: str, u: str | None) -> None:
        if u and u.startswith("http") and u not in seen:
            seen.add(u)
            urls.append((tag, u))

    # 1. PLOS printable (proven 100% watermark-free in Pilot W2!)
    pu = plos_printable_url(doi)
    if pu:
        add("plos_printable", pu)

    if oa_work:
        locs = oa_work.get("locations") or []
        # 2. Preprints & green repositories first
        for loc in locs:
            for k in ("pdf_url", "landing_page_url"):
                u = loc.get(k) or ""
                lu = u.lower()
                if any(dom in lu for dom in PREPRINT_DOMAINS):
                    if "arxiv.org/abs/" in lu:
                        u = u.replace("/abs/", "/pdf/") + ".pdf"
                    elif ("biorxiv.org/content/" in lu or "medrxiv.org/content/" in lu) and not lu.endswith(".pdf"):
                        u = u.rstrip("/") + ".full.pdf"
                    if u.lower().endswith(".pdf") or "/pdf" in u.lower() or "download" in u.lower():
                        add("preprint_repo", u)

        # 3. EuropePMC / PMC OA
        pmcid = (oa_work.get("ids") or {}).get("pmcid") or ""
        if pmcid:
            pid = pmcid.split("/")[-1]
            if not pid.upper().startswith("PMC"):
                pid = "PMC" + pid
            add("europepmc_pdf", f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pid}&blobtype=pdf")

        # 4. Any remaining OA pdf_url from OpenAlex locations (repository first, publisher second)
        repo_pdfs = []
        pub_pdfs = []
        for loc in locs:
            u = loc.get("pdf_url")
            if not u:
                continue
            src_type = ((loc.get("source") or {}).get("type") or "").lower()
            if src_type == "repository" or loc.get("version") in ("submittedVersion", "acceptedVersion"):
                repo_pdfs.append(u)
            else:
                pub_pdfs.append(u)
        for u in repo_pdfs:
            add("oa_repo_pdf", u)
        oa_url = (oa_work.get("open_access") or {}).get("oa_url")
        if oa_url and (oa_url.lower().endswith(".pdf") or "/pdf" in oa_url.lower()):
            add("openalex_oa_url", oa_url)
        for u in pub_pdfs:
            add("publisher_pdf", u)

    return urls
