"""Stage-2 M1 step 1: global merge, cross-shard dedupe/repair, title/DOI体检.

Reads (read-only):
  benchmarks/bench_500/shards/*/shard_positives.json
  benchmarks/bench_500/shards/*/shard_negatives.json
  benchmarks/bench_500/shards/*/shard_funnel.json
  benchmarks/bench_500/scripts/shard_lib.py (reused helpers)

Writes (only):
  benchmarks/bench_500/manifests/corpus_manifest.json
  benchmarks/bench_500/manifests/global_dedupe_report.json
  benchmarks/bench_500/data/repaired_neg_pdfs/   (repaired negatives only)

Rules:
  * Kept negatives: first occurrence in global order (s1..s6, file order) whose
    DOI and pdf_sha256 are unused by positives and by earlier kept negatives,
    whose PDF exists with matching SHA-256, and which is not a severe
    title/DOI mismatch suspect. Everything else is re-paired.
  * Re-pairing mirrors shard_lib/01_run_shard conventions: Tier-1 = same
    journal (journal_source_id) +/-1y (widened to +/-3y, then 2010-2026),
    Tier-2 = same OpenAlex primary_topic +/-1y (widened likewise), then any
    OA article in the year window. Candidates must be non-retracted,
    DOI/SHA unused, downloadable, and pass shard_lib.audit_pdf (screening
    with check_visual_red=False as in 01_run_shard.pair_one_negative, final
    accept re-audited with check_visual_red=True), plus a first-2-pages
    title/DOI sanity check.
  * Title check: tokens of (title field, else PDF metadata title, else
    OpenAlex-by-DOI title) vs first-2-pages text tokens; coverage =
    |title_tokens ∩ page_tokens| / |title_tokens|. DOI hit = full DOI,
    DOI suffix, or compact (alnum-only) DOI found in first-2-pages text.
    Severe suspect = >=3 title tokens, coverage < 0.30, no DOI hit.
    Moderate suspect = coverage < 0.50, no DOI hit (severe excluded).
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import httpx
import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shard_lib as sl  # noqa: E402

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
SHARDS_DIR = BENCH / "shards"
MANIFESTS = BENCH / "manifests"
REPAIRED_DIR = BENCH / "data" / "repaired_neg_pdfs"
OA_CACHE = Path(tempfile.gettempdir()) / "bench500_m1_oa_cache"

SHARD_ORDER = [
    "s1_bio_visual_text", "s2_bio_data_meta", "s3_clinical_epi",
    "s4_chem_materials", "s5_psych_econ_social", "s6_cs_ai_eng",
]

STOPWORDS = {
    "the", "of", "and", "a", "an", "in", "on", "for", "with", "to", "by",
    "from", "at", "is", "are", "was", "were", "be", "been", "this", "that",
    "these", "those", "it", "its", "as", "or", "not", "no", "we", "our",
    "their", "they", "he", "she", "his", "her", "retracted", "article",
    "withdrawn",
}

TOKEN_RE = re.compile(r"[a-z0-9]+")


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    return {w for w in TOKEN_RE.findall(text.lower()) if len(w) > 2 and w not in STOPWORDS}


def doi_hit_in_text(doi: str, text_lower: str) -> bool:
    doi = (doi or "").lower()
    if not doi:
        return False
    if doi in text_lower:
        return True
    suffix = doi.split("/", 1)[-1]
    if len(suffix) > 4 and suffix in text_lower:
        return True
    compact_text = re.sub(r"[^a-z0-9]", "", text_lower)
    compact_doi = re.sub(r"[^a-z0-9]", "", doi)
    return bool(compact_doi) and compact_doi in compact_text


def first2_pages_text(pdf_path: Path) -> tuple[str, int]:
    """Return (first-2-pages text, first2_retract_hits per audit_pdf logic)."""
    doc = pymupdf.open(pdf_path)
    try:
        parts = []
        hits = 0
        for idx in range(min(2, len(doc))):
            txt = doc[idx].get_text("text") or ""
            parts.append(txt)
            if sl.RETRACT_TEXT_RE.search(txt) or sl.WATERMARK_WORD_RE.search(txt[:800]):
                hits += 1
        return "\n".join(parts), hits
    finally:
        doc.close()


def title_check(doi: str, title_text: str | None, title_source: str,
                first2_text: str) -> dict[str, Any]:
    tt = tokens(title_text)
    lt = first2_text.lower()
    hit = doi_hit_in_text(doi, lt)
    page_tokens = tokens(first2_text[:12000])
    coverage = (len(tt & page_tokens) / len(tt)) if tt else None
    severe = bool(tt and len(tt) >= 3 and coverage is not None
                  and coverage < 0.30 and not hit)
    moderate = bool(tt and len(tt) >= 3 and coverage is not None
                    and coverage < 0.50 and not hit and not severe)
    return {
        "title_source": title_source,
        "title_tokens": len(tt),
        "title_coverage": round(coverage, 4) if coverage is not None else None,
        "doi_in_first2": hit,
        "severe_suspect": severe,
        "moderate_suspect": moderate,
    }


def extract_authors(oa_work: dict | None) -> tuple[list[dict], list[str]]:
    """Mirror 01_run_shard.extract_authors."""
    if not oa_work:
        return [], []
    authors, insts = [], set()
    for a in (oa_work.get("authorships") or [])[:25]:
        au = a.get("author") or {}
        authors.append({"id": au.get("id"), "orcid": au.get("orcid"),
                        "name": au.get("display_name")})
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


def meta_title_has_retracted(metadata: dict | None) -> bool:
    meta = metadata or {}
    title_str = f"{meta.get('title', '')} {meta.get('subject', '')}"
    return bool(sl.WATERMARK_WORD_RE.search(title_str))


def query_pool(client: httpx.Client, filt: str, per_page: int = 50) -> list[dict]:
    sel = ("id,doi,title,publication_year,authorships,primary_topic,"
           "open_access,locations,ids,is_retracted,primary_location")
    url = str(httpx.URL("https://api.openalex.org/works", params={
        "filter": filt, "per-page": per_page, "select": sel,
        "sort": "cited_by_count:desc", "mailto": sl.OPENALEX_MAILTO,
    }))
    data = sl.cached_get_json(client, url, OA_CACHE)
    return (data or {}).get("results") or []


def year_windows(year: int | None) -> list[tuple[int, int]]:
    y = int(year or 2021)
    return [(max(2010, y - 1), min(2026, y + 1)),
            (max(2010, y - 3), min(2026, y + 3)),
            (2010, 2026)]


def candidate_pools(client: httpx.Client, pos: dict) -> list[tuple[int, list[dict]]]:
    """Yield (tier, works) in widening order: tier1 windows, then tier2."""
    year = int(pos.get("year") or 2021)
    pools: list[tuple[int, list[dict]]] = []
    jid = (pos.get("journal_source_id") or "").split("/")[-1]
    if jid:
        for lo, hi in year_windows(year):
            works = query_pool(
                client,
                f"primary_location.source.id:{jid},publication_year:{lo}-{hi},"
                f"is_retracted:false,open_access.is_oa:true,type:article")
            if works:
                pools.append((1, works))
                break  # first non-empty tier-1 window; widen only if downloads fail
    tid = (pos.get("primary_topic_id") or "").split("/")[-1]
    for lo, hi in year_windows(year):
        if tid:
            filt = (f"primary_topic.id:{tid},publication_year:{lo}-{hi},"
                    f"is_retracted:false,open_access.is_oa:true,type:article")
        else:
            filt = (f"publication_year:{lo}-{hi},"
                    f"is_retracted:false,open_access.is_oa:true,type:article")
        works = query_pool(client, filt)
        if works:
            pools.append((2, works))
            break
    return pools


def try_repair(client: httpx.Client, pos: dict, used_dois: set[str],
               used_shas: set[str], old_neg: dict,
               reasons: list[str]) -> dict | None:
    """Attempt one re-pairing for pos. Returns (record, repair_meta) merged or None."""
    pdoi = pos["doi"]
    p_pages = int(pos.get("page_count") or 12)
    p_imgs = int(pos.get("embedded_images") or 0)
    tmp_pdf = REPAIRED_DIR / f"_tmp_neg_{sl.short_hash(pdoi)}.pdf"
    tried_dois: set[str] = set()
    for tier, works in candidate_pools(client, pos):
        tried = 0
        for w in works:
            if tried >= 30:
                break
            ndoi = sl.norm_doi(w.get("doi"))
            if not ndoi or ndoi == pdoi or ndoi in used_dois or ndoi in tried_dois:
                continue
            if w.get("is_retracted"):
                continue
            urls = sl.ranked_pdf_urls(ndoi, w)
            if not urls:
                continue
            tried_dois.add(ndoi)
            tried += 1
            ntag = sl.short_hash(ndoi)
            final_neg = REPAIRED_DIR / f"NEG__{pos['domain']}__{ntag}.pdf"
            audit = None
            src_tag = url_used = None
            if final_neg.exists():
                # Reuse from an earlier (partial) run of this script.
                cand_audit = sl.audit_pdf(final_neg, check_visual_red=True)
                if cand_audit["clean"] and cand_audit["sha256"] not in used_shas:
                    audit = cand_audit
                    src_tag, url_used = "reused_repaired_file", str(final_neg)
                else:
                    final_neg.unlink(missing_ok=True)
            if audit is None:
                for src_tag_i, url_i in urls[:4]:
                    ok, _msg = sl.download_pdf_url(client, url_i, tmp_pdf)
                    if not ok:
                        continue
                    screen = sl.audit_pdf(tmp_pdf, check_visual_red=False)
                    if not screen["clean"]:
                        tmp_pdf.unlink(missing_ok=True)
                        continue
                    if screen["sha256"] in used_shas:
                        tmp_pdf.unlink(missing_ok=True)
                        continue
                    # First-2-pages title/DOI sanity on the candidate itself.
                    try:
                        txt, _hits = first2_pages_text(tmp_pdf)
                    except Exception:
                        tmp_pdf.unlink(missing_ok=True)
                        continue
                    chk = title_check(ndoi, w.get("title") or "", "openalex_candidate", txt)
                    if chk["severe_suspect"]:
                        tmp_pdf.unlink(missing_ok=True)
                        continue
                    final_audit = sl.audit_pdf(tmp_pdf, check_visual_red=True)
                    if not final_audit["clean"]:
                        tmp_pdf.unlink(missing_ok=True)
                        continue
                    REPAIRED_DIR.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(tmp_pdf), str(final_neg))
                    audit = final_audit
                    src_tag, url_used = src_tag_i, url_i
                    break
            if audit is None:
                continue
            sha = audit["sha256"]
            if ndoi in used_dois or sha in used_shas:
                continue
            used_dois.add(ndoi)
            used_shas.add(sha)
            pl = w.get("primary_location") or {}
            src = pl.get("source") or {}
            authors, insts = extract_authors(w)
            rec = {
                "pos_doi": pdoi,
                "doi": ndoi,
                "shard": old_neg.get("shard") or pos.get("shard"),
                "original_shard": old_neg.get("shard"),
                "domain": pos["domain"],
                "modality": pos["modality"],
                "match_tier": f"tier{tier}_repaired",
                "repair_tier": tier,
                "repaired": True,
                "repair_reasons": reasons,
                "replaced_doi": old_neg.get("doi"),
                "replaced_pdf_sha256": old_neg.get("pdf_sha256"),
                "replaced_pdf_path": old_neg.get("pdf_path"),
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
                "acquisition_method": "m1_global_repair_openalex",
                "sub_source": src_tag,
                "source_url": url_used,
            }
            return rec
        # tier exhausted -> next tier pool
    tmp_pdf.unlink(missing_ok=True)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repair-limit", type=int, default=None,
                    help="debug: repair at most N queued negatives")
    args = ap.parse_args()
    t_start = time.time()
    REPAIRED_DIR.mkdir(parents=True, exist_ok=True)
    OA_CACHE.mkdir(parents=True, exist_ok=True)

    # ---------- load shards ----------
    positives: list[dict] = []
    negatives: list[dict] = []
    funnel: dict[str, Any] = {}
    for shard in SHARD_ORDER:
        sdir = SHARDS_DIR / shard
        pdata = json.loads((sdir / "shard_positives.json").read_text(encoding="utf-8"))
        ndata = json.loads((sdir / "shard_negatives.json").read_text(encoding="utf-8"))
        funnel[shard] = json.loads((sdir / "shard_funnel.json").read_text(encoding="utf-8"))
        positives.extend(pdata["positives"])
        negatives.extend(ndata["negatives"])
    print(f"loaded positives={len(positives)} negatives={len(negatives)}", flush=True)
    pos_by_doi = {sl.norm_doi(p["doi"]): p for p in positives}

    # ---------- OpenAlex titles for records lacking title+metadata.title ----------
    need_title: list[str] = []
    for rec in positives + negatives:
        meta_t = ((rec.get("metadata") or {}).get("title") or "").strip()
        if not (rec.get("title") or "").strip() and not meta_t:
            if rec.get("doi"):
                need_title.append(rec["doi"])
    oa_titles: dict[str, str] = {}
    if need_title:
        with sl.make_client(20.0) as client:
            got = sl.openalex_batch_by_dois(client, need_title, OA_CACHE)
        oa_titles = {d: (w.get("title") or "") for d, w in got.items()}
        print(f"openalex titles for missing-title records: {len(oa_titles)}/{len(need_title)}",
              flush=True)

    def resolve_title(rec: dict) -> tuple[str, str]:
        if (rec.get("title") or "").strip():
            return rec["title"], "record_title"
        meta_t = ((rec.get("metadata") or {}).get("title") or "").strip()
        if meta_t:
            return meta_t, "pdf_metadata_title"
        ot = oa_titles.get(sl.norm_doi(rec.get("doi")), "")
        if ot:
            return ot, "openalex_by_doi"
        return "", "unavailable"

    # ---------- per-PDF existence / SHA / first-2-pages checks ----------
    def examine(rec: dict, label: str) -> dict[str, Any]:
        path = Path(rec["pdf_path"])
        out: dict[str, Any] = {"exists": path.exists(), "sha_match": False,
                               "open_ok": False, "first2_retract_hits": 0}
        title_text, src = resolve_title(rec)
        if path.exists():
            out["sha_match"] = sl.sha256_file(path) == rec.get("pdf_sha256")
        try:
            txt, hits = first2_pages_text(path)
            out["open_ok"] = True
            out["first2_retract_hits"] = hits
            out["title_check"] = title_check(rec.get("doi", ""), title_text, src, txt)
        except Exception as exc:  # noqa: BLE001
            out["title_check"] = {"title_source": src, "title_tokens": 0,
                                  "title_coverage": None, "doi_in_first2": False,
                                  "severe_suspect": False, "moderate_suspect": False,
                                  "error": type(exc).__name__}
        out["label"] = label
        return out

    pos_exam = {}
    for p in positives:
        pos_exam[sl.norm_doi(p["doi"])] = examine(p, "positive")
    neg_exam: list[dict[str, Any]] = []
    for n in negatives:
        neg_exam.append(examine(n, "negative"))
    print("examination done", flush=True)

    pos_sha_bad = [d for d, e in pos_exam.items() if not e["exists"] or not e["sha_match"]]
    neg_sha_bad_idx = [i for i, e in enumerate(neg_exam)
                       if not e["exists"] or not e["sha_match"]]

    # ---------- duplicate inventories ----------
    pos_doi_counts = Counter(sl.norm_doi(p["doi"]) for p in positives)
    pos_sha_counts = Counter(p["pdf_sha256"] for p in positives)
    neg_doi_counts = Counter(sl.norm_doi(n["doi"]) for n in negatives)
    neg_sha_counts = Counter(n["pdf_sha256"] for n in negatives)
    pos_dois = set(pos_doi_counts)
    pos_shas = set(pos_sha_counts)

    # ---------- kept-negative selection ----------
    used_dois: set[str] = set(pos_dois)
    used_shas: set[str] = set(pos_shas)
    kept_negs: list[tuple[dict, dict]] = []          # (record, exam)
    repair_queue: list[tuple[dict, dict, list[str]]] = []  # (old_neg, exam, reasons)
    for n, e in zip(negatives, neg_exam):
        doi = sl.norm_doi(n["doi"])
        sha = n.get("pdf_sha256") or ""
        reasons: list[str] = []
        if doi in used_dois and doi in pos_dois:
            reasons.append("doi_collision_with_positive")
        elif doi in used_dois:
            reasons.append("duplicate_negative_doi")
        if sha and sha in used_shas and sha in pos_shas:
            reasons.append("sha_collision_with_positive")
        elif sha and sha in used_shas:
            reasons.append("duplicate_negative_sha256")
        if not e["exists"]:
            reasons.append("pdf_missing")
        elif not e["sha_match"]:
            reasons.append("pdf_sha256_mismatch")
        if not e["open_ok"]:
            reasons.append("pdf_unopenable")
        if e["title_check"].get("severe_suspect"):
            reasons.append("severe_title_doi_mismatch_first2")
        if reasons:
            repair_queue.append((n, e, reasons))
        else:
            kept_negs.append((n, e))
            used_dois.add(doi)
            if sha:
                used_shas.add(sha)
    print(f"kept negatives={len(kept_negs)} repair_queue={len(repair_queue)}", flush=True)
    if args.repair_limit is not None:
        print(f"--repair-limit {args.repair_limit}: only first repairs will run; "
              "manifests will be INCOMPLETE", flush=True)

    # ---------- repairs ----------
    repairs_report: list[dict[str, Any]] = []
    paired_neg: dict[str, dict] = {}   # norm pos_doi -> final negative record
    final_neg_exam: dict[str, dict] = {}
    for n, e in kept_negs:
        paired_neg[sl.norm_doi(n["pos_doi"])] = n
        final_neg_exam[sl.norm_doi(n["pos_doi"])] = e

    n_to_repair = repair_queue if args.repair_limit is None else repair_queue[:args.repair_limit]
    with sl.make_client(20.0) as client:
        for qi, (old_neg, old_exam, reasons) in enumerate(n_to_repair, 1):
            pdoi_norm = sl.norm_doi(old_neg["pos_doi"])
            pos = pos_by_doi[pdoi_norm]
            t0 = time.time()
            rec = try_repair(client, pos, used_dois, used_shas, old_neg, reasons)
            if rec is None:
                repairs_report.append({
                    "pos_doi": old_neg["pos_doi"], "status": "FAILED",
                    "reasons": reasons,
                    "replaced": {"doi": old_neg.get("doi"),
                                 "pdf_sha256": old_neg.get("pdf_sha256"),
                                 "pdf_path": old_neg.get("pdf_path"),
                                 "shard": old_neg.get("shard")},
                })
                print(f"[{qi}/{len(n_to_repair)}] FAILED repair pos={old_neg['pos_doi']} "
                      f"reasons={reasons}", flush=True)
                continue
            # examine repaired record like the originals
            e2 = examine(rec, "negative")
            paired_neg[pdoi_norm] = rec
            final_neg_exam[pdoi_norm] = e2
            repairs_report.append({
                "pos_doi": old_neg["pos_doi"], "status": "repaired",
                "reasons": reasons,
                "replaced": {"doi": old_neg.get("doi"),
                             "pdf_sha256": old_neg.get("pdf_sha256"),
                             "pdf_path": old_neg.get("pdf_path"),
                             "shard": old_neg.get("shard"),
                             "old_title_check": old_exam.get("title_check")},
                "new": {"doi": rec["doi"], "pdf_sha256": rec["pdf_sha256"],
                        "pdf_path": rec["pdf_path"], "journal": rec["journal"],
                        "year": rec["year"], "match_tier": rec["match_tier"],
                        "source_url": rec.get("source_url"),
                        "title_check": e2["title_check"]},
            })
            print(f"[{qi}/{len(n_to_repair)}] repaired pos={old_neg['pos_doi']} "
                  f"old={old_neg.get('doi')} -> new={rec['doi']} "
                  f"tier={rec['match_tier']} ({time.time()-t0:.1f}s)", flush=True)

    n_failed = sum(1 for r in repairs_report if r["status"] == "FAILED")
    incomplete = n_failed > 0 or len(paired_neg) != len(positives)

    # ---------- build corpus manifest ----------
    def finalize_record(rec: dict, exam: dict, label: int, pair_id: int) -> dict:
        out = copy.deepcopy(rec)
        path = Path(out["pdf_path"])
        if not (out.get("title") or "").strip():
            t, _s = resolve_title(out)
            out["title"] = t or ""
        out["label"] = label
        out["pair_id"] = pair_id
        out["bytes"] = out.get("bytes") or (path.stat().st_size if path.exists() else 0)
        out["page_count"] = out.get("page_count") or exam.get("page_count") or 0
        out["first2_retract_hits"] = exam.get("first2_retract_hits", 0)
        out["title_has_retracted"] = meta_title_has_retracted(out.get("metadata"))
        out["title_check"] = exam.get("title_check")
        out["exists_verified"] = bool(exam.get("exists"))
        out["sha256_verified"] = bool(exam.get("sha_match"))
        return out

    final_pos: list[dict] = []
    final_neg: list[dict] = []
    pairs: list[dict] = []
    for pid, p in enumerate(positives):
        pnorm = sl.norm_doi(p["doi"])
        pe = pos_exam[pnorm]
        fp = finalize_record(p, pe, 1, pid)
        final_pos.append(fp)
        nrec = paired_neg.get(pnorm)
        if nrec is not None:
            ne = final_neg_exam[pnorm]
            fn = finalize_record(nrec, ne, 0, pid)
            final_neg.append(fn)
            pairs.append({
                "pair_id": pid, "pos_doi": p["doi"], "neg_doi": nrec.get("doi"),
                "pos_pdf_sha256": p.get("pdf_sha256"),
                "neg_pdf_sha256": nrec.get("pdf_sha256"),
                "domain": p.get("domain"), "modality": p.get("modality"),
                "watermark_stripped": bool(p.get("watermark_stripped")),
                "neg_repaired": bool(nrec.get("repaired")),
            })

    final_neg_dois = [sl.norm_doi(n["doi"]) for n in final_neg]
    final_neg_shas = [n["pdf_sha256"] for n in final_neg]
    final_pos_dois = [sl.norm_doi(p["doi"]) for p in final_pos]
    final_pos_shas = [p["pdf_sha256"] for p in final_pos]
    uniqueness = {
        "pos_doi_unique": len(set(final_pos_dois)) == len(final_pos_dois),
        "pos_sha_unique": len(set(final_pos_shas)) == len(final_pos_shas),
        "neg_doi_unique": len(set(final_neg_dois)) == len(final_neg_dois),
        "neg_sha_unique": len(set(final_neg_shas)) == len(final_neg_shas),
        "pos_neg_doi_disjoint": not (set(final_pos_dois) & set(final_neg_dois)),
        "pos_neg_sha_disjoint": not (set(final_pos_shas) & set(final_neg_shas)),
    }

    corpus = {
        "generated_by": "02_merge_dedupe.py (ManuSift v2 bench_500 Stage-2 M1)",
        "generated_at_unix": int(time.time()),
        "counts": {"positives": len(final_pos), "negatives": len(final_neg),
                   "pairs": len(pairs), "complete": not incomplete},
        "positives": final_pos,
        "negatives": final_neg,
        "pairs": pairs,
    }
    write_json_atomic(MANIFESTS / "corpus_manifest.json", corpus)

    # ---------- global dedupe report ----------
    def dup_groups(items: list[dict], keyfn, extra_fields) -> list[dict]:
        groups: dict[str, list[dict]] = defaultdict(list)
        for it in items:
            groups[keyfn(it)].append(it)
        out = []
        for k, occ in sorted(groups.items()):
            if len(occ) > 1 and k:
                out.append({"key": k, "count": len(occ), "occurrences": [
                    {f: o.get(f) for f in extra_fields} for o in occ]})
        return out

    def suspects(records, exams_by_key, keyfn):
        severe, moderate = [], []
        for r in records:
            e = exams_by_key[keyfn(r)]
            tc = e.get("title_check") or {}
            if tc.get("severe_suspect"):
                severe.append({"doi": r.get("doi"), "shard": r.get("shard"),
                               "journal": r.get("journal"), "title": r.get("title"),
                               "title_check": tc})
            elif tc.get("moderate_suspect"):
                moderate.append({"doi": r.get("doi"), "shard": r.get("shard"),
                                 "journal": r.get("journal"), "title": r.get("title"),
                                 "title_check": tc})
        return severe, moderate

    pos_severe, pos_moderate = suspects(
        positives, pos_exam, lambda r: sl.norm_doi(r["doi"]))
    neg_exam_by_idx = {i: e for i, e in enumerate(neg_exam)}
    neg_severe_all, neg_moderate_all = [], []
    for i, (n, e) in enumerate(zip(negatives, neg_exam)):
        tc = e.get("title_check") or {}
        entry = {"doi": n.get("doi"), "pos_doi": n.get("pos_doi"),
                 "shard": n.get("shard"), "journal": n.get("journal"),
                 "title": n.get("title"), "title_check": tc}
        if tc.get("severe_suspect"):
            neg_severe_all.append(entry)
        elif tc.get("moderate_suspect"):
            neg_moderate_all.append(entry)

    report = {
        "generated_by": "02_merge_dedupe.py (ManuSift v2 bench_500 Stage-2 M1)",
        "generated_at_unix": int(time.time()),
        "input_counts": {
            "positives": len(positives), "negatives": len(negatives),
            "unique_pos_doi": len(pos_dois), "unique_pos_sha": len(pos_shas),
            "unique_neg_doi": len(neg_doi_counts), "unique_neg_sha": len(neg_sha_counts),
            "pos_by_shard": dict(Counter(p.get("shard") for p in positives)),
            "neg_by_shard": dict(Counter(n.get("shard") for n in negatives)),
        },
        "sha_existence_failures": {
            "positives": pos_sha_bad,
            "negatives_indexed": [{"index": i, "doi": negatives[i].get("doi"),
                                   "pos_doi": negatives[i].get("pos_doi")}
                                  for i in neg_sha_bad_idx],
        },
        "duplicate_groups": {
            "pos_doi": dup_groups(positives, lambda r: sl.norm_doi(r.get("doi")),
                                  ["doi", "pdf_sha256", "shard", "pdf_path"]),
            "pos_sha256": dup_groups(positives, lambda r: r.get("pdf_sha256"),
                                     ["doi", "pdf_sha256", "shard", "pdf_path"]),
            "neg_doi": dup_groups(negatives, lambda r: sl.norm_doi(r.get("doi")),
                                  ["doi", "pdf_sha256", "shard", "pos_doi", "pdf_path"]),
            "neg_sha256": dup_groups(negatives, lambda r: r.get("pdf_sha256"),
                                     ["doi", "pdf_sha256", "shard", "pos_doi", "pdf_path"]),
            "pos_neg_doi_overlap": sorted(pos_dois & set(neg_doi_counts)),
            "pos_neg_sha_overlap": sorted(pos_shas & set(neg_sha_counts)),
        },
        "kept_negatives": len(kept_negs),
        "repair_queue_size": len(repair_queue),
        "repairs_attempted": len(repairs_report),
        "repairs_succeeded": sum(1 for r in repairs_report if r["status"] == "repaired"),
        "repairs_failed": n_failed,
        "repairs": repairs_report,
        "title_doi_suspects": {
            "positives_severe": pos_severe,
            "positives_moderate": pos_moderate,
            "negatives_severe_all_original": neg_severe_all,
            "negatives_moderate_all_original": neg_moderate_all,
            "negatives_severe_repaired": [e for e in neg_severe_all
                                          if any(r["pos_doi"] == e["pos_doi"]
                                                 and r["status"] == "repaired"
                                                 for r in repairs_report)],
        },
        "funnel_by_shard": funnel,
        "final_counts": {"positives": len(final_pos), "negatives": len(final_neg),
                         "pairs": len(pairs)},
        "final_uniqueness": uniqueness,
        "complete_500x500_unique": bool(
            len(final_pos) == 500 and len(final_neg) == 500
            and all(uniqueness.values()) and not incomplete),
        "elapsed_seconds": round(time.time() - t_start, 1),
    }
    write_json_atomic(MANIFESTS / "global_dedupe_report.json", report)

    print(f"FINAL pos={len(final_pos)} neg={len(final_neg)} pairs={len(pairs)} "
          f"repairs_ok={report['repairs_succeeded']} failed={n_failed} "
          f"unique={uniqueness} complete={report['complete_500x500_unique']}", flush=True)
    print(f"pos severe={len(pos_severe)} moderate={len(pos_moderate)} "
          f"neg severe(original)={len(neg_severe_all)} moderate={len(neg_moderate_all)}",
          flush=True)
    return 0 if report["complete_500x500_unique"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
