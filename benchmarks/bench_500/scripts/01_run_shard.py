"""Concurrent, checkpoint-resumable shard acquisition engine for bench_500.

Usage:
  python -X utf8 01_run_shard.py --shard s1_bio_visual_text [--workers 8] [--allow-strip 1] [--max-journal-share 0.35]

Reads:
  - benchmarks/bench_500/shard_pools/<shard>_pool.json (strictly disjoint DOIs + pilot seeds)

Writes strictly to:
  - benchmarks/bench_500/shards/<shard>/
      pos_pdfs/, neg_pdfs/, companions/, http_cache/
      shard_positives.json, shard_negatives.json, shard_funnel.json
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import shutil
import sys
import threading
import time
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).parent))
import shard_lib as sl  # noqa: E402

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
POOLS = BENCH / "shard_pools"
SHARDS = BENCH / "shards"

LOCK = threading.Lock()


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def extract_authors(oa_work: dict | None) -> tuple[list[dict], list[str]]:
    if not oa_work:
        return [], []
    authors = []
    insts = set()
    for a in (oa_work.get("authorships") or [])[:25]:
        au = a.get("author") or {}
        authors.append({
            "id": au.get("id"),
            "orcid": au.get("orcid"),
            "name": au.get("display_name"),
        })
        for inst in a.get("institutions") or []:
            if inst.get("id"):
                insts.add(inst["id"])
    return authors, sorted(insts)


def extract_license(oa_work: dict | None) -> str:
    if not oa_work:
        return ""
    pl = oa_work.get("primary_location") or {}
    if pl.get("license"):
        return str(pl["license"])
    for loc in oa_work.get("locations") or []:
        if loc.get("license"):
            return str(loc["license"])
    return ""


def fetch_epmc_companions(client: httpx.Client, pmcid: str | None, out_dir: Path, doi_tag: str) -> list[str]:
    if not pmcid:
        return []
    pid = pmcid.split("/")[-1]
    if not pid.upper().startswith("PMC"):
        pid = "PMC" + pid
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/supplementaryFiles"
    saved: list[str] = []
    try:
        r = client.get(url, timeout=15.0)
        if r.status_code != 200 or len(r.content) < 200:
            return []
        zpath = out_dir / f"{doi_tag}_suppl.zip"
        out_dir.mkdir(parents=True, exist_ok=True)
        zpath.write_bytes(r.content)
        try:
            with zipfile.ZipFile(zpath) as zf:
                for info in zf.infolist()[:12]:
                    nm = Path(info.filename).name
                    if not nm or info.is_dir():
                        continue
                    low = nm.lower()
                    if low.endswith((".xlsx", ".xls", ".csv", ".tsv", ".pdf", ".docx")):
                        if info.file_size > 25_000_000:
                            continue
                        dest = out_dir / f"{doi_tag}__{re.sub(r'[^A-Za-z0-9._-]+', '_', nm)[:80]}"
                        dest.write_bytes(zf.read(info.filename))
                        saved.append(str(dest))
        finally:
            zpath.unlink(missing_ok=True)
    except Exception:
        pass
    return saved


def acquire_one_positive(
    cand: dict,
    oa_work: dict | None,
    pos_dir: Path,
    comp_dir: Path,
    cache_dir: Path,
    allow_strip: bool,
) -> dict:
    doi = cand["doi"]
    tag = sl.short_hash(doi)
    mod = cand["modality"]
    dom = cand["domain"]
    tmp_raw = pos_dir / f"_tmp_raw_{tag}.pdf"
    tmp_strip = pos_dir / f"_tmp_strip_{tag}.pdf"
    final_pdf = pos_dir / f"{dom}__{mod}__{tag}.pdf"

    urls = sl.ranked_pdf_urls(doi, oa_work)
    # Also try Unpaywall if OpenAlex gave few/no PDF URLs
    if len(urls) < 2:
        with sl.make_client(12.0) as cl:
            upw = sl.cached_get_json(
                cl,
                f"https://api.unpaywall.org/v2/{doi}?email={sl.UNPAYWALL_EMAIL}",
                cache_dir,
                retries=1,
            )
        if upw:
            seen = {u for _, u in urls}
            for loc in upw.get("oa_locations") or []:
                u = loc.get("url_for_pdf")
                if u and u not in seen:
                    seen.add(u)
                    tag_src = "unpaywall_repo" if loc.get("host_type") == "repository" else "unpaywall_pub"
                    urls.append((tag_src, u))

    attempts: list[dict] = []
    watermarked_raw_src: tuple[str, str] | None = None
    kept_watermarked_raw = pos_dir / f"_tmp_wm_{tag}.pdf"

    with sl.make_client(15.0) as client:
        for src_tag, url in urls[:7]:
            ok, msg = sl.download_pdf_url(client, url, tmp_raw)
            if not ok:
                attempts.append({"src": src_tag, "url": url[:160], "status": msg})
                continue
            audit = sl.audit_pdf(tmp_raw, check_visual_red=True)
            if audit["clean"]:
                if audit.get("title_has_retracted"):
                    sl.sanitize_pdf_metadata_inplace(tmp_raw)
                    audit = sl.audit_pdf(tmp_raw, check_visual_red=True)
                if audit["clean"]:
                    shutil.move(str(tmp_raw), str(final_pdf))
                    kept_watermarked_raw.unlink(missing_ok=True)
                    pmcid = (oa_work.get("ids") or {}).get("pmcid") if oa_work else None
                    comps = fetch_epmc_companions(client, pmcid, comp_dir, tag)
                    return _build_pos_record(
                        cand, oa_work, final_pdf, audit,
                        acq_method="open_api", sub_source=src_tag, source_url=url,
                        watermark_stripped=False, raw_sha256=audit["sha256"],
                        companions=comps, attempts=attempts,
                    )
            attempts.append({"src": src_tag, "url": url[:160], "status": "hygiene_fail", "reasons": audit["reject_reasons"]})
            # Save the first multi-page watermarked candidate for lossless strip fallback
            if (
                allow_strip
                and watermarked_raw_src is None
                and audit["page_count"] >= 3
                and audit["text_layer"]
                and audit["pikepdf_ok"]
                and not audit["encrypted"]
            ):
                shutil.move(str(tmp_raw), str(kept_watermarked_raw))
                watermarked_raw_src = (src_tag, url)
            else:
                tmp_raw.unlink(missing_ok=True)

        # Fallback: audited lossless watermark-layer stripping (only if NO naturally clean copy existed)
        if allow_strip and watermarked_raw_src and kept_watermarked_raw.exists():
            raw_sha = sl.sha256_file(kept_watermarked_raw)
            saudit = sl.try_lossless_watermark_strip(kept_watermarked_raw, tmp_strip)
            kept_watermarked_raw.unlink(missing_ok=True)
            if saudit and saudit["clean"]:
                shutil.move(str(tmp_strip), str(final_pdf))
                pmcid = (oa_work.get("ids") or {}).get("pmcid") if oa_work else None
                comps = fetch_epmc_companions(client, pmcid, comp_dir, tag)
                return _build_pos_record(
                    cand, oa_work, final_pdf, saudit,
                    acq_method="lossless_watermark_strip",
                    sub_source=f"{watermarked_raw_src[0]}_stripped",
                    source_url=watermarked_raw_src[1],
                    watermark_stripped=True, raw_sha256=raw_sha,
                    companions=comps, attempts=attempts,
                )
            else:
                attempts.append({"src": "lossless_strip", "status": "still_contaminated"})
                tmp_strip.unlink(missing_ok=True)
        else:
            kept_watermarked_raw.unlink(missing_ok=True)

    tmp_raw.unlink(missing_ok=True)
    tmp_strip.unlink(missing_ok=True)
    return {"doi": doi, "domain": dom, "modality": mod, "clean": False, "attempts": attempts}


def _build_pos_record(
    cand: dict,
    oa_work: dict | None,
    pdf_path: Path,
    audit: dict,
    *,
    acq_method: str,
    sub_source: str,
    source_url: str,
    watermark_stripped: bool,
    raw_sha256: str,
    companions: list[str],
    attempts: list[dict],
) -> dict:
    pl = (oa_work or {}).get("primary_location") or {}
    src = pl.get("source") or {}
    authors, insts = extract_authors(oa_work)
    return {
        "doi": cand["doi"],
        "shard": cand["shard"],
        "domain": cand["domain"],
        "modality": cand["modality"],
        "provisional_fraud_method_id": cand.get("provisional_fraud_method_id"),
        "title": (oa_work or {}).get("title") or cand.get("rw_title") or "",
        "journal": src.get("display_name") or cand.get("rw_journal") or "",
        "journal_source_id": src.get("id") or "",
        "publisher": src.get("host_organization_name") or cand.get("rw_publisher") or "",
        "year": (oa_work or {}).get("publication_year") or cand.get("rw_year"),
        "license": extract_license(oa_work),
        "pmcid": ((oa_work or {}).get("ids") or {}).get("pmcid"),
        "primary_topic": ((oa_work or {}).get("primary_topic") or {}).get("display_name") or "",
        "primary_topic_id": ((oa_work or {}).get("primary_topic") or {}).get("id") or "",
        "authors": authors,
        "institutions": insts,
        "pdf_path": str(pdf_path),
        "pdf_sha256": audit["sha256"],
        "raw_sha256": raw_sha256,
        "page_count": audit["page_count"],
        "embedded_images": audit["embedded_images"],
        "bytes": audit["bytes"],
        "avg_chars_per_page": round(audit["avg_chars_per_page"], 1),
        "red_stamp_max_ratio": audit["red_stamp_max_ratio"],
        "metadata": audit["metadata"],
        "clean": True,
        "watermarked": False,
        "watermark_stripped": watermark_stripped,
        "acquisition_method": acq_method,
        "sub_source": sub_source,
        "source_url": source_url,
        "companion_files": companions,
        "notice_doi": cand.get("notice_doi"),
        "rw_primary_token": cand.get("rw_primary_token"),
        "rw_reason_all": cand.get("rw_reason_all"),
        "rw_notes": cand.get("rw_notes"),
        "rw_urls": cand.get("rw_urls"),
        "rw_retraction_date": cand.get("rw_retraction_date"),
        "attempts_before_success": len(attempts),
    }


def query_negative_pool(
    client: httpx.Client,
    pos: dict,
    tier: int,
    cache_dir: Path,
) -> list[dict]:
    year = int(pos.get("year") or 2021)
    yr_lo, yr_hi = max(2010, year - 1), min(2026, year + 1)
    sel = "id,doi,title,publication_year,authorships,primary_topic,open_access,locations,ids,is_retracted,primary_location"
    if tier == 1:
        jid = pos.get("journal_source_id") or ""
        if not jid:
            return []
        jshort = jid.split("/")[-1]
        filt = f"primary_location.source.id:{jshort},publication_year:{yr_lo}-{yr_hi},is_retracted:false,open_access.is_oa:true,type:article"
    else:
        tid = pos.get("primary_topic_id") or ""
        if tid:
            tshort = tid.split("/")[-1]
            filt = f"primary_topic.id:{tshort},publication_year:{yr_lo}-{yr_hi},is_retracted:false,open_access.is_oa:true,type:article"
        else:
            filt = f"publication_year:{yr_lo}-{yr_hi},is_retracted:false,open_access.is_oa:true,type:article"
    url = str(httpx.URL("https://api.openalex.org/works", params={
        "filter": filt, "per-page": 40, "select": sel, "sort": "cited_by_count:desc",
        "mailto": sl.OPENALEX_MAILTO,
    }))
    data = sl.cached_get_json(client, url, cache_dir)
    return (data or {}).get("results") or []


def pair_one_negative(
    pos: dict,
    neg_dir: Path,
    cache_dir: Path,
    used_dois: set[str],
    used_shas: set[str],
) -> dict | None:
    pdoi = pos["doi"]
    p_pages = int(pos.get("page_count") or 12)
    p_imgs = int(pos.get("embedded_images") or 0)
    ptag = sl.short_hash(pdoi)
    tmp_pdf = neg_dir / f"_tmp_neg_{ptag}.pdf"

    with sl.make_client(15.0) as client:
        for tier in (1, 2):
            works = query_negative_pool(client, pos, tier, cache_dir)
            # Filter out used/retracted/no-doi
            cands = []
            for w in works:
                ndoi = sl.norm_doi(w.get("doi"))
                if not ndoi or ndoi == pdoi:
                    continue
                with LOCK:
                    if ndoi in used_dois:
                        continue
                if w.get("is_retracted"):
                    continue
                urls = sl.ranked_pdf_urls(ndoi, w)
                if urls:
                    cands.append((ndoi, w, urls))
            # Try up to 12 candidates per tier; pick the first clean PDF (or best morphology of first 2)
            for ndoi, w, urls in cands[:12]:
                with LOCK:
                    if ndoi in used_dois:
                        continue
                for src_tag, url in urls[:4]:
                    ok, _ = sl.download_pdf_url(client, url, tmp_pdf)
                    if not ok:
                        continue
                    audit = sl.audit_pdf(tmp_pdf, check_visual_red=False)
                    if not audit["clean"]:
                        tmp_pdf.unlink(missing_ok=True)
                        continue
                    sha = audit["sha256"]
                    with LOCK:
                        if ndoi in used_dois or sha in used_shas:
                            tmp_pdf.unlink(missing_ok=True)
                            continue
                        used_dois.add(ndoi)
                        used_shas.add(sha)
                    ntag = sl.short_hash(ndoi)
                    final_neg = neg_dir / f"NEG__{pos['domain']}__{ntag}.pdf"
                    shutil.move(str(tmp_pdf), str(final_neg))
                    pl = w.get("primary_location") or {}
                    src = pl.get("source") or {}
                    authors, insts = extract_authors(w)
                    return {
                        "pos_doi": pdoi,
                        "doi": ndoi,
                        "shard": pos["shard"],
                        "domain": pos["domain"],
                        "modality": pos["modality"],
                        "match_tier": f"tier{tier}",
                        "title": w.get("title") or "",
                        "journal": src.get("display_name") or "",
                        "journal_source_id": src.get("id") or "",
                        "publisher": src.get("host_organization_name") or "",
                        "year": w.get("publication_year"),
                        "license": extract_license(w),
                        "authors": authors,
                        "institutions": insts,
                        "pdf_path": str(final_neg),
                        "pdf_sha256": sha,
                        "page_count": audit["page_count"],
                        "embedded_images": audit["embedded_images"],
                        "bytes": audit["bytes"],
                        "avg_chars_per_page": round(audit["avg_chars_per_page"], 1),
                        "metadata": audit["metadata"],
                        "page_ratio_vs_pos": round(audit["page_count"] / max(1, p_pages), 3),
                        "image_diff_vs_pos": audit["embedded_images"] - p_imgs,
                        "clean": True,
                        "watermarked": False,
                        "acquisition_method": "open_api",
                        "sub_source": src_tag,
                        "source_url": url,
                    }
    tmp_pdf.unlink(missing_ok=True)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--allow-strip", type=int, default=1)
    ap.add_argument("--max-journal-share", type=float, default=0.38)
    ap.add_argument("--batch-size", type=int, default=60)
    args = ap.parse_args()

    pool_path = POOLS / f"{args.shard}_pool.json"
    if not pool_path.exists():
        print(f"Missing shard pool: {pool_path}", file=sys.stderr)
        return 2
    pool = json.loads(pool_path.read_text(encoding="utf-8"))

    sdir = SHARDS / args.shard
    pos_dir = sdir / "pos_pdfs"
    neg_dir = sdir / "neg_pdfs"
    comp_dir = sdir / "companions"
    cache_dir = sdir / "http_cache"
    for d in (pos_dir, neg_dir, comp_dir, cache_dir):
        d.mkdir(parents=True, exist_ok=True)

    pos_manifest_path = sdir / "shard_positives.json"
    neg_manifest_path = sdir / "shard_negatives.json"
    funnel_path = sdir / "shard_funnel.json"

    target_pos: int = pool["target_pos"]
    mod_quotas: dict[str, int] = dict(pool["modality_quotas"])
    max_per_journal = max(6, int(round(target_pos * args.max_journal_share)))

    # Resume existing progress if present
    positives: dict[str, dict] = {}
    negatives: dict[str, dict] = {}  # keyed by pos_doi
    attempted: set[str] = set()
    funnel: Counter = Counter()

    if pos_manifest_path.exists():
        old = json.loads(pos_manifest_path.read_text(encoding="utf-8"))
        for r in old.get("positives", []):
            if Path(r.get("pdf_path", "")).exists():
                positives[r["doi"]] = r
                attempted.add(r["doi"])
    if neg_manifest_path.exists():
        old = json.loads(neg_manifest_path.read_text(encoding="utf-8"))
        for r in old.get("negatives", []):
            if Path(r.get("pdf_path", "")).exists():
                negatives[r["pos_doi"]] = r

    # 1) Seed from Pilot-50 clean positives & paired negatives (copy into shard dirs cleanly)
    pilot_seeds = pool.get("pilot_seeds") or []
    seed_dois_needing_oa = [s["doi"] for s in pilot_seeds if s["doi"] not in positives]
    oa_seed_map: dict[str, dict] = {}
    if seed_dois_needing_oa:
        with sl.make_client(15.0) as client:
            oa_seed_map = sl.openalex_batch_by_dois(client, seed_dois_needing_oa, cache_dir)

    for s in pilot_seeds:
        doi = s["doi"]
        if doi in positives:
            continue
        src_p = Path(s["pdf_path"])
        if not src_p.exists():
            continue
        tag = sl.short_hash(doi)
        dst_p = pos_dir / f"{s['domain']}__{s['modality']}__{tag}.pdf"
        if not dst_p.exists():
            shutil.copy2(src_p, dst_p)
        audit = sl.audit_pdf(dst_p, check_visual_red=True)
        if not audit["clean"]:
            dst_p.unlink(missing_ok=True)
            continue
        oa_w = oa_seed_map.get(doi)
        pl = (oa_w or {}).get("primary_location") or {}
        src_j = pl.get("source") or {}
        authors, insts = extract_authors(oa_w)
        positives[doi] = {
            "doi": doi,
            "shard": args.shard,
            "domain": s["domain"],
            "modality": s["modality"],
            "title": (oa_w or {}).get("title") or "",
            "journal": src_j.get("display_name") or "",
            "journal_source_id": src_j.get("id") or "",
            "publisher": src_j.get("host_organization_name") or "",
            "year": (oa_w or {}).get("publication_year"),
            "license": extract_license(oa_w),
            "pmcid": ((oa_w or {}).get("ids") or {}).get("pmcid"),
            "primary_topic": ((oa_w or {}).get("primary_topic") or {}).get("display_name") or "",
            "primary_topic_id": ((oa_w or {}).get("primary_topic") or {}).get("id") or "",
            "authors": authors,
            "institutions": insts,
            "pdf_path": str(dst_p),
            "pdf_sha256": audit["sha256"],
            "raw_sha256": audit["sha256"],
            "page_count": audit["page_count"],
            "embedded_images": audit["embedded_images"],
            "bytes": audit["bytes"],
            "avg_chars_per_page": round(audit["avg_chars_per_page"], 1),
            "red_stamp_max_ratio": audit["red_stamp_max_ratio"],
            "metadata": audit["metadata"],
            "clean": True,
            "watermarked": False,
            "watermark_stripped": False,
            "acquisition_method": "pilot_50_seed",
            "sub_source": s.get("seed_origin", "pilot_50"),
            "source_url": s.get("source_url") or "",
            "companion_files": [],
        }
        attempted.add(doi)
        funnel["seeded_pos"] += 1

        # Also copy seeded paired negative if present
        nseed = s.get("paired_negative_seed")
        if nseed and doi not in negatives:
            nsrc = Path(nseed["pdf_path"])
            if nsrc.exists():
                ndst = neg_dir / f"NEG__{s['domain']}__{sl.short_hash(nseed['neg_doi'])}.pdf"
                if not ndst.exists():
                    shutil.copy2(nsrc, ndst)
                naudit = sl.audit_pdf(ndst, check_visual_red=False)
                if naudit["clean"]:
                    negatives[doi] = {
                        "pos_doi": doi,
                        "doi": nseed["neg_doi"],
                        "shard": args.shard,
                        "domain": s["domain"],
                        "modality": s["modality"],
                        "match_tier": nseed.get("match_tier", "tier1"),
                        "journal": nseed.get("journal") or "",
                        "year": nseed.get("year"),
                        "authors": nseed.get("authors") or [],
                        "pdf_path": str(ndst),
                        "pdf_sha256": naudit["sha256"],
                        "page_count": naudit["page_count"],
                        "embedded_images": naudit["embedded_images"],
                        "bytes": naudit["bytes"],
                        "avg_chars_per_page": round(naudit["avg_chars_per_page"], 1),
                        "metadata": naudit["metadata"],
                        "clean": True,
                        "watermarked": False,
                        "acquisition_method": "pilot_50_seed",
                        "sub_source": "pilot_50_w4",
                    }
                    funnel["seeded_neg"] += 1

    print(f"[{args.shard}] After Pilot-50 seed: pos={len(positives)}/{target_pos}, neg={len(negatives)}", flush=True)

    # 2) Stage A: Concurrent Positive Harvesting by modality quota
    by_mod_cands: dict[str, list[dict]] = defaultdict(list)
    for c in pool["candidates"]:
        if c["doi"] not in attempted:
            by_mod_cands[c["modality"]].append(c)

    def current_mod_counts() -> Counter:
        return Counter(r["modality"] for r in positives.values())

    def current_journal_counts() -> Counter:
        return Counter((r.get("journal") or "").strip().lower() for r in positives.values() if r.get("journal"))

    used_pos_shas = {r["pdf_sha256"] for r in positives.values() if r.get("pdf_sha256")}

    # Two passes: Pass 1 enforces modality quotas + journal cap; Pass 2 relaxes journal cap & fills residual quota
    for pass_idx, strict_journal_cap in ((1, True), (2, False)):
        if len(positives) >= target_pos:
            break
        print(f"[{args.shard}] Positive pass {pass_idx} (strict_journal_cap={strict_journal_cap}) pos={len(positives)}/{target_pos}", flush=True)
        for mod, q in mod_quotas.items():
            mc = current_mod_counts()
            need = q - mc[mod] if pass_idx == 1 else max(0, q - mc[mod])
            if need <= 0:
                continue
            queue = [c for c in by_mod_cands[mod] if c["doi"] not in attempted]
            idx = 0
            while idx < len(queue) and current_mod_counts()[mod] < q and len(positives) < target_pos:
                batch = queue[idx:idx + args.batch_size]
                idx += args.batch_size
                # OpenAlex batch lookup (50 DOIs per single request!)
                with sl.make_client(15.0) as client:
                    oa_map = sl.openalex_batch_by_dois(client, [c["doi"] for c in batch], cache_dir)
                # Filter to OA-viable or PLOS candidates first
                work_items = []
                jc = current_journal_counts()
                for c in batch:
                    attempted.add(c["doi"])
                    funnel["pos_candidates_scanned"] += 1
                    w = oa_map.get(c["doi"])
                    jname = ((((w or {}).get("primary_location") or {}).get("source") or {}).get("display_name") or c.get("rw_journal") or "").strip().lower()
                    if strict_journal_cap and jname and jc[jname] >= max_per_journal:
                        funnel["skipped_journal_cap"] += 1
                        continue
                    urls = sl.ranked_pdf_urls(c["doi"], w)
                    is_oa = bool((w or {}).get("open_access", {}).get("is_oa")) or bool(urls)
                    if not is_oa:
                        funnel["not_oa"] += 1
                        continue
                    work_items.append((c, w))

                if not work_items:
                    continue

                with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
                    futs = [
                        ex.submit(acquire_one_positive, c, w, pos_dir, comp_dir, cache_dir, bool(args.allow_strip))
                        for c, w in work_items
                    ]
                    for fut in concurrent.futures.as_completed(futs):
                        res = fut.result()
                        funnel["pos_download_attempted"] += 1
                        if res.get("clean"):
                            sha = res["pdf_sha256"]
                            jname = (res.get("journal") or "").strip().lower()
                            if sha in used_pos_shas:
                                Path(res["pdf_path"]).unlink(missing_ok=True)
                                funnel["dup_sha_rejected"] += 1
                                continue
                            if current_mod_counts()[mod] >= q or len(positives) >= target_pos:
                                Path(res["pdf_path"]).unlink(missing_ok=True)
                                continue
                            if strict_journal_cap and jname and current_journal_counts()[jname] >= max_per_journal:
                                Path(res["pdf_path"]).unlink(missing_ok=True)
                                funnel["skipped_journal_cap_post"] += 1
                                continue
                            used_pos_shas.add(sha)
                            positives[res["doi"]] = res
                            funnel[f"pos_clean_{res['acquisition_method']}"] += 1
                        else:
                            funnel["pos_failed"] += 1

                write_json_atomic(pos_manifest_path, {
                    "shard": args.shard, "domain": pool["domain"],
                    "target_pos": target_pos, "modality_quotas": mod_quotas,
                    "achieved_by_modality": dict(current_mod_counts()),
                    "positives": list(positives.values()),
                })
                print(
                    f"[{args.shard}] pass={pass_idx} mod={mod} {current_mod_counts()[mod]}/{q} "
                    f"total_pos={len(positives)}/{target_pos} scanned={funnel['pos_candidates_scanned']}",
                    flush=True,
                )

    # Pass 3: If any scarce modality exhausted its pool and total_pos < target_pos, top up from remaining modalities in same shard
    if len(positives) < target_pos:
        print(f"[{args.shard}] Pass 3 top-up for domain total ({len(positives)}/{target_pos})", flush=True)
        leftover = [c for c in pool["candidates"] if c["doi"] not in attempted]
        for i in range(0, len(leftover), args.batch_size):
            if len(positives) >= target_pos:
                break
            batch = leftover[i:i + args.batch_size]
            with sl.make_client(15.0) as client:
                oa_map = sl.openalex_batch_by_dois(client, [c["doi"] for c in batch], cache_dir)
            work_items = []
            for c in batch:
                attempted.add(c["doi"])
                w = oa_map.get(c["doi"])
                if bool((w or {}).get("open_access", {}).get("is_oa")) or bool(sl.ranked_pdf_urls(c["doi"], w)):
                    work_items.append((c, w))
            if not work_items:
                continue
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
                futs = [
                    ex.submit(acquire_one_positive, c, w, pos_dir, comp_dir, cache_dir, bool(args.allow_strip))
                    for c, w in work_items
                ]
                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    if res.get("clean") and res["pdf_sha256"] not in used_pos_shas and len(positives) < target_pos:
                        used_pos_shas.add(res["pdf_sha256"])
                        positives[res["doi"]] = res
                        funnel[f"pos_clean_topup_{res['acquisition_method']}"] += 1
                    elif res.get("clean"):
                        Path(res["pdf_path"]).unlink(missing_ok=True)
            write_json_atomic(pos_manifest_path, {
                "shard": args.shard, "domain": pool["domain"],
                "target_pos": target_pos, "modality_quotas": mod_quotas,
                "achieved_by_modality": dict(current_mod_counts()),
                "positives": list(positives.values()),
            })
            print(f"[{args.shard}] pass=3 total_pos={len(positives)}/{target_pos}", flush=True)

    # 3) Stage B: Concurrent 1:1 Paired Hard-Negative Matching for ALL clean positives
    used_dois = set(positives.keys()) | {r["doi"] for r in negatives.values()}
    used_shas = set(used_pos_shas) | {r["pdf_sha256"] for r in negatives.values() if r.get("pdf_sha256")}
    to_pair = [p for d, p in positives.items() if d not in negatives]
    print(f"[{args.shard}] Pairing {len(to_pair)} unpaired positives (already paired={len(negatives)})", flush=True)

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(args.workers, 6)) as ex:
        futs = {
            ex.submit(pair_one_negative, p, neg_dir, cache_dir, used_dois, used_shas): p["doi"]
            for p in to_pair
        }
        done_n = 0
        for fut in concurrent.futures.as_completed(futs):
            done_n += 1
            nrec = fut.result()
            if nrec:
                negatives[nrec["pos_doi"]] = nrec
                funnel[f"neg_paired_{nrec['match_tier']}"] += 1
            else:
                funnel["neg_unpaired"] += 1
            if done_n % 10 == 0 or done_n == len(to_pair):
                write_json_atomic(neg_manifest_path, {
                    "shard": args.shard,
                    "paired_count": len(negatives),
                    "positive_count": len(positives),
                    "negatives": list(negatives.values()),
                })
                print(f"[{args.shard}] pairing progress {done_n}/{len(to_pair)} total_neg={len(negatives)}/{len(positives)}", flush=True)

    write_json_atomic(pos_manifest_path, {
        "shard": args.shard, "domain": pool["domain"],
        "target_pos": target_pos, "modality_quotas": mod_quotas,
        "achieved_by_modality": dict(current_mod_counts()),
        "positives": list(positives.values()),
    })
    write_json_atomic(neg_manifest_path, {
        "shard": args.shard,
        "paired_count": len(negatives),
        "positive_count": len(positives),
        "negatives": list(negatives.values()),
    })
    write_json_atomic(funnel_path, {
        "shard": args.shard,
        "target_pos": target_pos,
        "achieved_pos": len(positives),
        "achieved_neg": len(negatives),
        "achieved_by_modality": dict(current_mod_counts()),
        "achieved_by_method": dict(Counter(r["acquisition_method"] for r in positives.values())),
        "watermark_stripped_count": sum(1 for r in positives.values() if r.get("watermark_stripped")),
        "with_companions_count": sum(1 for r in positives.values() if r.get("companion_files")),
        "top_journals": Counter(r.get("journal") or "(unknown)" for r in positives.values()).most_common(12),
        "funnel": dict(funnel),
    })
    print(f"[{args.shard}] DONE: pos={len(positives)}/{target_pos} neg={len(negatives)}/{len(positives)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
