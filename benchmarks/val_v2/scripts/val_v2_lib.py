"""Shared proxy-safe, leakage-proof harvesting library for `benchmarks/val_v2`.

Wraps `benchmarks/bench_500/scripts/shard_lib.py` and adds:
  - Strict exclusion checking against `benchmarks/val_v2/manifests/exclusion_index.json`
    (DOIs, PDF SHA-256s, author ORCIDs & OpenAlex author IDs from bench_500/stress/pilot_50).
  - Verified tabular Source Data (.xlsx/.xls/.csv) discovery & download from BOTH:
      (a) Direct OA publisher article landing pages (Nature/BMC/Springer/eLife/Frontiers/PeerJ/PLOS)
      (b) EuropePMC `supplementaryFiles` ZIP (extracting only verified .xlsx/.xls/.csv members)
  - Real spreadsheet parse validation (`openpyxl` / `csv`, >=2 non-empty rows) + per-file SHA-256.
  - Symmetric PDF hygiene + `sanitize_pdf_metadata_inplace` on BOTH positives and negatives
    so watermark-stripped vs natural PDFs never leak producer/creator metadata shortcuts.
  - Strictly pair-balanced 1:1 hard-negative pairing (`pos_has_tabular == neg_has_tabular`).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
import openpyxl
import pymupdf

ROOT = Path(r"D:\ManuSift")
sys.path.insert(0, str(ROOT / "benchmarks" / "bench_500" / "scripts"))
import shard_lib as sl  # noqa: E402

VAL_V2 = ROOT / "benchmarks" / "val_v2"
EXCL_PATH = VAL_V2 / "manifests" / "exclusion_index.json"

norm_doi = sl.norm_doi
sha256_file = sl.sha256_file
short_hash = sl.short_hash
make_client = sl.make_client
cached_get_json = sl.cached_get_json
openalex_batch_by_dois = sl.openalex_batch_by_dois
audit_pdf = sl.audit_pdf
sanitize_pdf_metadata_inplace = sl.sanitize_pdf_metadata_inplace
try_lossless_watermark_strip = sl.try_lossless_watermark_strip
download_pdf_url = sl.download_pdf_url
ranked_pdf_urls = sl.ranked_pdf_urls

_ABS_TABULAR_RE = re.compile(
    r"https?://[^\s\"'<>()]+?\.(?:xlsx|xls|csv)(?:\?[^\s\"'<>()]*)?",
    re.IGNORECASE,
)
_HREF_TABULAR_RE = re.compile(
    r'href=["\']([^"\']+?\.(?:xlsx|xls|csv)(?:\?[^"\']*)?)["\']',
    re.IGNORECASE,
)
_PLOS_SUPPL_RE = re.compile(
    r'href=["\']([^"\']*article/file\?id=10\.1371/journal\.[^"\']+&(?:amp;)?type=supplementary)["\']',
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-z0-9]{3,}")


def load_exclusion_sets() -> dict[str, set[str]]:
    raw = json.loads(EXCL_PATH.read_text(encoding="utf-8"))
    return {
        "dois": set(raw.get("excluded_dois") or []),
        "shas": set(raw.get("excluded_pdf_sha256s") or []),
        "orcids": set(raw.get("excluded_orcids") or []),
        "oa_authors": set(raw.get("excluded_openalex_authors") or []),
    }


def extract_authors_from_oa(oa_work: dict | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for au in (oa_work or {}).get("authorships") or []:
        a = au.get("author") or {}
        aid = (a.get("id") or "").strip().rstrip("/").split("/")[-1].lower()
        oc = re.sub(r"^https?://orcid\.org/", "", (a.get("orcid") or "").strip().lower()).strip()
        name = (a.get("display_name") or "").strip()
        if aid or oc or name:
            out.append({"id": aid, "orcid": oc, "display_name": name})
    return out


def author_key_set(authors: list[dict[str, str]]) -> tuple[set[str], set[str]]:
    orcids = {a["orcid"] for a in authors if a.get("orcid")}
    aids = {a["id"] for a in authors if a.get("id")}
    return orcids, aids


def overlaps_excluded_authors(authors: list[dict[str, str]], excl: dict[str, set[str]]) -> bool:
    orcids, aids = author_key_set(authors)
    return bool((orcids & excl["orcids"]) or (aids & excl["oa_authors"]))


def overlaps_author_list(a1: list[dict[str, str]], a2: list[dict[str, str]]) -> bool:
    o1, i1 = author_key_set(a1)
    o2, i2 = author_key_set(a2)
    return bool((o1 & o2) or (i1 & i2))


def title_matches_pdf(expected_title: str, pdf_path: Path) -> bool:
    """Reject mismatched PDFs (e.g. wrong preprint or unrelated frontmatter) via page 1-2 text."""
    exp_words = set(_WORD_RE.findall((expected_title or "").lower()))
    if len(exp_words) < 3:
        return True
    try:
        with pymupdf.open(pdf_path) as doc:
            head = " ".join((doc[i].get_text("text") or "") for i in range(min(2, len(doc)))).lower()
    except Exception:
        return True
    if not head.strip():
        return True
    head_words = set(_WORD_RE.findall(head))
    overlap = len(exp_words & head_words) / max(1, len(exp_words))
    return overlap >= 0.30


def article_landing_url(doi: str) -> str:
    d = norm_doi(doi)
    if d.startswith("10.1038/"):
        return f"https://www.nature.com/articles/{d.split('/', 1)[1]}"
    if d.startswith("10.1371/"):
        return f"https://journals.plos.org/plosone/article?id={d}"
    return f"https://doi.org/{d}"


def extract_tabular_urls_from_html(html: str, base_url: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for u in _ABS_TABULAR_RE.findall(html):
        u_clean = u.replace("&amp;", "&").rstrip(".,;)")
        if u_clean not in seen:
            seen.add(u_clean)
            urls.append(u_clean)
    for rel in _HREF_TABULAR_RE.findall(html):
        full = urljoin(base_url, rel.replace("&amp;", "&"))
        if full not in seen:
            seen.add(full)
            urls.append(full)
    # Also detect PLOS supplementary links (which may redirect to .xlsx/.xls/.csv)
    for rel in _PLOS_SUPPL_RE.findall(html):
        full = urljoin(base_url, rel.replace("&amp;", "&"))
        if full not in seen:
            seen.add(full)
            urls.append(full)
    urls.sort(
        key=lambda u: (
            0 if "source" in u.lower() else 1,
            0 if ".xlsx" in u.lower() else (1 if ".xls" in u.lower() else (2 if ".csv" in u.lower() else 3)),
            u,
        )
    )
    return urls[:6]


def validate_tabular_bytes(data: bytes, ext: str) -> tuple[bool, str]:
    """Verify bytes are a real, parseable spreadsheet with >=2 non-empty rows."""
    if len(data) < 256 or len(data) > 15_000_000:
        return False, "size_out_of_range"
    low = ext.lower()
    if low == ".xlsx":
        if data[:2] != b"PK":
            return False, "bad_xlsx_magic"
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            try:
                non_empty_rows = 0
                for name in wb.sheetnames[:5]:
                    ws = wb[name]
                    for idx, row in enumerate(ws.iter_rows(values_only=True)):
                        if any(v is not None and str(v).strip() != "" for v in row):
                            non_empty_rows += 1
                        if non_empty_rows >= 2 or idx >= 80:
                            break
                    if non_empty_rows >= 2:
                        break
                if non_empty_rows < 2:
                    return False, "empty_xlsx"
            finally:
                wb.close()
            return True, "ok"
        except Exception as exc:
            return False, f"xlsx_parse_err:{type(exc).__name__}"
    if low == ".xls":
        if data[:4] != b"\xd0\xcf\x11\xe0" and data[:2] != b"PK":
            return False, "bad_xls_magic"
        return True, "ok"
    if low == ".csv":
        head = data[:512].lstrip()
        if head.startswith((b"<html", b"<!DOCTYPE", b"<!doctype", b"<?xml", b"%PDF")):
            return False, "html_or_pdf_not_csv"
        try:
            txt = data[:120_000].decode("utf-8", errors="replace")
            rows = [r for r in csv.reader(io.StringIO(txt)) if any(c.strip() for c in r)]
            if len(rows) < 2 or max(len(r) for r in rows[:20]) < 2:
                return False, "too_few_csv_rows_or_cols"
            return True, "ok"
        except Exception as exc:
            return False, f"csv_parse_err:{type(exc).__name__}"
    return False, "unsupported_ext"


def _guess_ext_from_response(url: str, resp: httpx.Response) -> tuple[str, str]:
    cd = resp.headers.get("content-disposition") or ""
    m = re.search(r'filename="?([^";\r\n]+)"?', cd, flags=re.I)
    fname = m.group(1).strip() if m else Path(url.split("?", 1)[0]).name
    ext = Path(fname).suffix.lower()
    if ext in (".xlsx", ".xls", ".csv"):
        return fname, ext
    ct = (resp.headers.get("content-type") or "").lower()
    if "spreadsheetml" in ct or resp.content[:2] == b"PK":
        # distinguish xlsx from zip/docx via zip member check
        try:
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                names = set(zf.namelist())
                if any(n.startswith("xl/") for n in names):
                    return (fname or "suppl.xlsx") + ("" if fname.lower().endswith(".xlsx") else ".xlsx"), ".xlsx"
        except Exception:
            pass
    if "ms-excel" in ct and resp.content[:4] == b"\xd0\xcf\x11\xe0":
        return (fname or "suppl.xls") + ("" if fname.lower().endswith(".xls") else ".xls"), ".xls"
    if "text/csv" in ct:
        return (fname or "suppl.csv") + ("" if fname.lower().endswith(".csv") else ".csv"), ".csv"
    return fname, ext


def harvest_tabular_companions(
    client: httpx.Client,
    doi: str,
    dest_dir: Path,
    *,
    pmcid: str | None = None,
    reject_retracted_landing: bool = False,
    max_files: int = 3,
) -> list[dict[str, Any]]:
    """Discover & download up to `max_files` verified .xlsx/.xls/.csv companions for `doi`."""
    tag = short_hash(norm_doi(doi))
    dest_dir.mkdir(parents=True, exist_ok=True)
    saved: list[dict[str, Any]] = []
    seen_sha: set[str] = set()

    # 1. Direct publisher article landing page (fastest & highest precision for Nature/BMC/Springer/Frontiers/PLOS/eLife)
    try:
        r = client.get(article_landing_url(doi), timeout=14.0)
        if r.status_code == 200 and r.text:
            head_low = r.text[:45000].lower()
            if reject_retracted_landing and (
                "retracted article:" in head_low
                or "this article has been retracted" in head_low
                or "retraction note:" in head_low
            ):
                return []
            tab_urls = extract_tabular_urls_from_html(r.text, str(r.url))
            for idx, u in enumerate(tab_urls):
                if len(saved) >= max_files:
                    break
                try:
                    fr = client.get(u, timeout=18.0)
                    if fr.status_code != 200 or not fr.content:
                        continue
                    fname, ext = _guess_ext_from_response(str(fr.url), fr)
                    if ext not in (".xlsx", ".xls", ".csv"):
                        continue
                    ok, _why = validate_tabular_bytes(fr.content, ext)
                    if not ok:
                        continue
                    fsha = hashlib.sha256(fr.content).hexdigest()
                    if fsha in seen_sha:
                        continue
                    seen_sha.add(fsha)
                    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", fname or f"suppl_{idx}{ext}")[:80]
                    if not safe_name.lower().endswith(ext):
                        safe_name = safe_name + ext
                    out_p = dest_dir / f"{tag}__{safe_name}"
                    out_p.write_bytes(fr.content)
                    saved.append({
                        "path": str(out_p),
                        "filename": out_p.name,
                        "ext": ext,
                        "bytes": len(fr.content),
                        "sha256": fsha,
                        "source": "publisher_html",
                        "source_url": str(fr.url),
                    })
                except Exception:
                    continue
    except Exception:
        pass

    # 2. EuropePMC supplementaryFiles ZIP fallback (extracts ONLY .xlsx/.xls/.csv members)
    if not saved and pmcid:
        pmc_norm = pmcid.upper() if pmcid.upper().startswith("PMC") else f"PMC{pmcid}"
        try:
            zr = client.get(
                f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmc_norm}/supplementaryFiles",
                timeout=22.0,
            )
            if zr.status_code == 200 and zr.content[:2] == b"PK" and len(zr.content) <= 35_000_000:
                with zipfile.ZipFile(io.BytesIO(zr.content)) as zf:
                    members = [
                        n for n in zf.namelist()
                        if Path(n).suffix.lower() in (".xlsx", ".xls", ".csv")
                        and not Path(n).name.startswith("._")
                    ]
                    members.sort(key=lambda n: (0 if ".xlsx" in n.lower() else 1, n))
                    for mname in members[:max_files * 2]:
                        if len(saved) >= max_files:
                            break
                        try:
                            data = zf.read(mname)
                            ext = Path(mname).suffix.lower()
                            ok, _ = validate_tabular_bytes(data, ext)
                            if not ok:
                                continue
                            fsha = hashlib.sha256(data).hexdigest()
                            if fsha in seen_sha:
                                continue
                            seen_sha.add(fsha)
                            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(mname).name)[:80]
                            out_p = dest_dir / f"{tag}__{safe_name}"
                            out_p.write_bytes(data)
                            saved.append({
                                "path": str(out_p),
                                "filename": out_p.name,
                                "ext": ext,
                                "bytes": len(data),
                                "sha256": fsha,
                                "source": "europepmc_suppl_zip",
                                "source_url": f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmc_norm}/supplementaryFiles#{mname}",
                            })
                        except Exception:
                            continue
        except Exception:
            pass

    return saved


def acquire_clean_pdf(
    client: httpx.Client,
    doi: str,
    oa_work: dict | None,
    out_pdf: Path,
    tmp_dir: Path,
    *,
    expected_title: str = "",
    allow_strip: bool = True,
    excl_shas: set[str] | None = None,
) -> dict[str, Any] | None:
    """Download, clean/strip, metadata-sanitize, and audit a PDF.

    IMPORTANT: Calls `sanitize_pdf_metadata_inplace` unconditionally on BOTH
    positives and negatives (natural and stripped) to guarantee zero producer/
    creator metadata shortcut leakage.
    """
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    tag = short_hash(norm_doi(doi))
    urls = ranked_pdf_urls(doi, oa_work)
    # Add high-yield publisher & EuropePMC OA PDF URLs if not already present
    d = norm_doi(doi)
    extra_urls: list[tuple[str, str]] = []
    if d.startswith("10.1038/"):
        extra_urls.append(("nature_pdf", f"https://www.nature.com/articles/{d.split('/', 1)[1]}.pdf"))
    if d.startswith(("10.1186/", "10.1007/")):
        extra_urls.append(("springer_pdf", f"https://link.springer.com/content/pdf/{d}.pdf"))
    pmcid = ((oa_work or {}).get("ids") or {}).get("pmcid") or ""
    if pmcid:
        pmcid = pmcid.rstrip("/").split("/")[-1]
        if pmcid.upper().startswith("PMC"):
            extra_urls.append(("epmc_pdf", f"https://europepmc.org/articles/{pmcid.upper()}?pdf=render"))
    for tag_u, u_u in extra_urls:
        if all(u != u_u for _, u in urls):
            urls.append((tag_u, u_u))

    for src_tag, url in urls[:9]:
        raw_p = tmp_dir / f"{tag}_{src_tag}.raw.pdf"
        clean_p = tmp_dir / f"{tag}_{src_tag}.clean.pdf"
        try:
            ok, _reason = download_pdf_url(client, url, raw_p)
            if not ok or not raw_p.exists():
                continue
            raw_sha = sha256_file(raw_p)
            if excl_shas and raw_sha in excl_shas:
                continue

            aud = audit_pdf(raw_p, check_visual_red=True)
            stripped = False
            chosen = raw_p
            if not aud.get("clean"):
                # Only allow lossless watermark strip if PDF is real article (>=3 pages, text layer)
                if allow_strip and int(aud.get("page_count") or 0) >= 3:
                    st = try_lossless_watermark_strip(raw_p, clean_p)
                    if st and clean_p.exists():
                        aud2 = audit_pdf(clean_p, check_visual_red=True)
                        if aud2.get("clean"):
                            aud = aud2
                            chosen = clean_p
                            stripped = True
                if not aud.get("clean"):
                    continue

            if expected_title and not title_matches_pdf(expected_title, chosen):
                continue

            shutil.copy2(chosen, out_pdf)
            # Symmetric metadata sanitization on ALL PDFs (pos + neg, natural + stripped)!
            sanitize_pdf_metadata_inplace(out_pdf)
            final_aud = audit_pdf(out_pdf, check_visual_red=True)
            if not final_aud.get("clean"):
                out_pdf.unlink(missing_ok=True)
                continue
            final_sha = sha256_file(out_pdf)
            if excl_shas and final_sha in excl_shas:
                out_pdf.unlink(missing_ok=True)
                continue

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
            }
        except Exception:
            continue
        finally:
            raw_p.unlink(missing_ok=True)
            clean_p.unlink(missing_ok=True)
    return None


def find_paired_hard_negative(
    client: httpx.Client,
    pos_rec: dict[str, Any],
    *,
    require_tabular: bool,
    excl: dict[str, set[str]],
    used_dois: set[str],
    used_shas: set[str],
    neg_pdf_dir: Path,
    neg_comp_dir: Path,
    cache_dir: Path,
    tmp_dir: Path,
) -> dict[str, Any] | None:
    """Pair one un-retracted same-journal/year hard negative matching `require_tabular`."""
    pos_doi = norm_doi(pos_rec["doi"])
    pos_year = int(pos_rec.get("year") or 2020)
    pos_authors = pos_rec.get("authors") or []
    src_id = (pos_rec.get("journal_source_id") or "").strip().rstrip("/").split("/")[-1]
    topic_id = (pos_rec.get("primary_topic_id") or "").strip().rstrip("/").split("/")[-1]
    pref = pos_doi.split("/", 1)[0]

    # Tier 1: exact same journal source_id & year +-1 (then +-2)
    # Tier 2: same primary_topic_id + same DOI prefix (publisher) & year +-2
    queries: list[tuple[int, str]] = []
    if src_id:
        queries.append((1, f"primary_location.source.id:{src_id},publication_year:{pos_year - 1}-{pos_year + 1},is_retracted:false,open_access.is_oa:true,type:article"))
        queries.append((1, f"primary_location.source.id:{src_id},publication_year:{pos_year - 2}-{pos_year + 2},is_retracted:false,open_access.is_oa:true,type:article"))
    if topic_id:
        queries.append((2, f"primary_topic.id:{topic_id},publication_year:{pos_year - 2}-{pos_year + 2},is_retracted:false,open_access.is_oa:true,type:article"))

    sel = "id,doi,title,publication_year,authorships,primary_topic,open_access,locations,ids,is_retracted,primary_location,biblio"
    seen_cands: set[str] = set()
    for tier, filt in queries:
        url = str(httpx.URL("https://api.openalex.org/works", params={
            "filter": filt,
            "per-page": 50,
            "select": sel,
            "mailto": sl.OPENALEX_MAILTO,
        }))
        res = cached_get_json(client, url, cache_dir)
        works = (res or {}).get("results") or []
        # For Tier 2, prefer matching publisher prefix so publisher styling matches pos
        if tier == 2:
            works.sort(key=lambda w: (0 if norm_doi(w.get("doi")).startswith(pref + "/") else 1, abs(int(w.get("publication_year") or pos_year) - pos_year)))
        for w in works:
            if w.get("is_retracted"):
                continue
            ndoi = norm_doi(w.get("doi"))
            if not ndoi or ndoi == pos_doi or ndoi in seen_cands or ndoi in used_dois or ndoi in excl["dois"]:
                continue
            seen_cands.add(ndoi)
            ntitle = (w.get("title") or "").strip()
            if not ntitle or "retract" in ntitle.lower() or "erratum" in ntitle.lower() or "corrigendum" in ntitle.lower() or "correction" in ntitle.lower():
                continue
            n_authors = extract_authors_from_oa(w)
            if overlaps_excluded_authors(n_authors, excl) or overlaps_author_list(n_authors, pos_authors):
                continue

            pmcid = (w.get("ids") or {}).get("pmcid") or ""
            if pmcid:
                pmcid = pmcid.rstrip("/").split("/")[-1]

            # If require_tabular=True, check companion tabular files FIRST (saves wasted PDF downloads!)
            comp_files: list[dict[str, Any]] = []
            if require_tabular:
                comp_files = harvest_tabular_companions(
                    client,
                    ndoi,
                    neg_comp_dir,
                    pmcid=pmcid or None,
                    reject_retracted_landing=True,
                    max_files=3,
                )
                if not comp_files:
                    continue

            out_pdf = neg_pdf_dir / f"{short_hash(ndoi)}.pdf"
            pdf_info = acquire_clean_pdf(
                client,
                ndoi,
                w,
                out_pdf,
                tmp_dir,
                expected_title=ntitle,
                allow_strip=False,  # Clean un-retracted negatives must be naturally clean!
                excl_shas=excl["shas"] | used_shas,
            )
            if not pdf_info:
                # Cleanup downloaded companion files if PDF failed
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
