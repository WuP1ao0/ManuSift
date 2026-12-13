"""val_v2 Shard S1 harvester: Nature + BMC 1:1 Companion-Excel Paired (35 pos + 35 neg).

Usage (from D:\\ManuSift):
  .venv\\Scripts\\python.exe -X utf8 benchmarks\\val_v2\\shards\\s1_excel_nature_bmc\\scripts\\run_s1.py [--workers 6] [--target 35]

Pipeline (proxy-safe via val_v2_lib.make_client; never raw httpx trust_env=True):
  1. Batch-fetch OpenAlex metadata for all 1,200 pool candidates in chunks of 50
     (disk-cached under cache/). Reject excluded DOIs / author overlaps vs
     exclusion_index.json.
  2. Per modality quota (then top-up phases), harvest in ThreadPoolExecutor(6):
     tabular companions FIRST (fast filter), then clean audited PDF.
  3. Each accepted positive is paired in the main thread (Tier-1 same-journal
     ±1/±2yr, Tier-2 same-topic+prefix fallback, mirroring
     val_v2_lib.find_paired_hard_negative) with candidates probed in parallel
     sub-batches of 6, so used DOI/SHA sets are always current (no duplicate
     negatives). Positives that cannot be paired are discarded (files
     deleted) and harvesting continues. Companion harvest uses the lib's
     publisher-page path (pmcid=None): the EuropePMC supplementary-ZIP
     endpoint read-times-out (~22s/candidate, measured) on this host.
  4. Checkpoint manifests to disk every 5 completed pairs (resumable:
     existing manifests + cache/attempted.json are reloaded on restart).
  5. Prune orphan files, remove _tmp/ residue at the end.

Writes ONLY inside benchmarks/val_v2/shards/s1_excel_nature_bmc/.
Never runs manusift-core / apps/backend screening (benchmark stays virgin).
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
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\ManuSift")
SHARD_ID = "s1_excel_nature_bmc"
SHARD_DIR = ROOT / "benchmarks" / "val_v2" / "shards" / SHARD_ID
POOL_PATH = ROOT / "benchmarks" / "val_v2" / "pools" / "s1_excel_nature_bmc_pool.json"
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


def rel_or_abs(p: str) -> str:
    return str(Path(p))


def build_pos_record(cand: dict, oa_work: dict, pdf_info: dict, comp_files: list[dict]) -> dict:
    pl = (oa_work or {}).get("primary_location") or {}
    src = pl.get("source") or {}
    pmcid_raw = ((oa_work or {}).get("ids") or {}).get("pmcid") or ""
    return {
        "doi": lib.norm_doi(cand["doi"]),
        "label": "positive",
        "shard": SHARD_ID,
        "cohort": cand.get("cohort") or "excel_paired",
        "domain": cand.get("domain") or "",
        "modality": cand.get("modality") or "",
        "title": (oa_work.get("title") or cand.get("title") or "").strip(),
        "journal": src.get("display_name") or cand.get("journal") or "",
        "journal_source_id": src.get("id") or "",
        "publisher": src.get("host_organization_name") or cand.get("publisher") or "",
        "year": int(oa_work.get("publication_year") or cand.get("year") or 0) or None,
        "pmcid": pmcid_raw,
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


def harvest_positive(cand: dict, oa_work: dict, excl_shas: set[str]) -> dict:
    """Worker: companions FIRST (fast filter), then clean PDF. Deletes its own
    companion files on PDF failure. Returns {ok, record|reason, modality}."""
    doi = lib.norm_doi(cand["doi"])
    tag = lib.short_hash(doi)
    title = (oa_work.get("title") or cand.get("title") or "").strip()
    out_pdf = POS_PDF_DIR / f"{tag}.pdf"
    with lib.make_client(20.0) as client:
        # NOTE: pmcid=None -> publisher_html path only. Measured on this host:
        # the EuropePMC supplementaryFiles ZIP endpoint read-times-out (~22s)
        # per candidate via this proxy, while Springer/Nature publisher pages
        # expose static-content .xlsx links directly. Same lib harvest +
        # validate_tabular_bytes verification either way.
        comp_files = lib.harvest_tabular_companions(
            client, doi, POS_COMP_DIR, pmcid=None, reject_retracted_landing=False, max_files=3,
        )
        if not comp_files:
            return {"ok": False, "doi": doi, "reason": "no_tabular_companion", "modality": cand.get("modality")}
        pdf_info = lib.acquire_clean_pdf(
            client, doi, oa_work, out_pdf, TMP_DIR,
            expected_title=title, allow_strip=True, excl_shas=excl_shas,
        )
        if not pdf_info:
            for cf in comp_files:
                Path(cf["path"]).unlink(missing_ok=True)
            return {"ok": False, "doi": doi, "reason": "no_clean_pdf", "modality": cand.get("modality")}
    rec = build_pos_record(cand, oa_work, pdf_info, comp_files)
    # Final self-checks in worker: clean + sanitized metadata.
    if not rec.get("clean") or rec.get("watermarked"):
        out_pdf.unlink(missing_ok=True)
        for cf in comp_files:
            Path(cf["path"]).unlink(missing_ok=True)
        return {"ok": False, "doi": doi, "reason": "final_audit_not_clean", "modality": cand.get("modality")}
    return {"ok": True, "doi": doi, "reason": "", "modality": cand.get("modality"), "record": rec}


def bt_watermark_strip(raw_pdf: Path, out_pdf: Path) -> bool:
    """Phase-4 rescue stripper: drop whole page-content BT..ET text blocks that
    are watermark-shaped (oversized Tf >=28pt, or rotated Tm with Tf >=18pt,
    or literal RETRACTED/WITHDRAWN). This complements the lib's
    try_lossless_watermark_strip (which only matches literal watermark text):
    Nature's diagonal '[RETRACTED ARTICLE]' stamp is glyph-encoded (no literal
    bytes), rotated -45deg at 60pt, so the lib stripper misses it (measured).
    Only BT text blocks are dropped; images/form content untouched. Caller
    must still pass audit_pdf(clean) + title_matches_pdf before acceptance."""
    import pikepdf

    try:
        with pikepdf.open(raw_pdf) as pdf:
            if pdf.is_encrypted or len(pdf.pages) < 3:
                return False
            for page in pdf.pages:
                ops = pikepdf.parse_content_stream(page)
                new_ops: list = []
                buf: list = []
                in_bt = False
                max_tf = 0.0
                rotated = False
                for operands, operator in ops:
                    op_str = str(operator)
                    if op_str == "BT":
                        in_bt = True
                        buf = [(operands, operator)]
                        max_tf = 0.0
                        rotated = False
                        continue
                    if in_bt:
                        buf.append((operands, operator))
                        if op_str == "Tf" and len(operands) >= 2:
                            try:
                                max_tf = max(max_tf, float(operands[1]))
                            except Exception:
                                pass
                        elif op_str == "Tm" and len(operands) >= 6:
                            try:
                                if abs(float(operands[1])) > 0.01 or abs(float(operands[2])) > 0.01:
                                    rotated = True
                            except Exception:
                                pass
                        elif op_str == "ET":
                            in_bt = False
                            joined = " ".join(
                                str(o) for ops_i, op_i in buf
                                if str(op_i) in ("Tj", "TJ", "'", '"')
                                for o in ops_i
                            )
                            drop = (
                                max_tf >= 28.0
                                or (rotated and max_tf >= 18.0)
                                or bool(re.search(r"\bRETRACTED\b|\bWITHDRAWN\b", joined, re.I))
                            )
                            if not drop:
                                new_ops.extend(buf)
                            buf = []
                    else:
                        new_ops.append((operands, operator))
                if buf:
                    new_ops.extend(buf)
                page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            pdf.save(out_pdf)
        return out_pdf.exists()
    except Exception:
        try:
            out_pdf.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def harvest_positive_rescue(cand: dict, oa_work: dict, excl_shas: set[str]) -> dict:
    """Phase-4 worker: companions first (publisher), then PDF via ranked URLs
    with BT-watermark rescue strip. Only used after the main pool phases
    exhaust below target (46/70 companion hits failed the lib stripper)."""
    doi = lib.norm_doi(cand["doi"])
    tag = lib.short_hash(doi)
    title = (oa_work.get("title") or cand.get("title") or "").strip()
    out_pdf = POS_PDF_DIR / f"{tag}.pdf"
    with lib.make_client(20.0) as client:
        comp_files = lib.harvest_tabular_companions(
            client, doi, POS_COMP_DIR, pmcid=None, reject_retracted_landing=False, max_files=3,
        )
        if not comp_files:
            return {"ok": False, "doi": doi, "reason": "rescue_no_tabular_companion", "modality": cand.get("modality")}
        urls = lib.ranked_pdf_urls(doi, oa_work)
        d = doi
        extra_urls: list[tuple[str, str]] = []
        if d.startswith("10.1038/"):
            extra_urls.append(("nature_pdf", f"https://www.nature.com/articles/{d.split('/', 1)[1]}.pdf"))
        if d.startswith(("10.1186/", "10.1007/")):
            extra_urls.append(("springer_pdf", f"https://link.springer.com/content/pdf/{d}.pdf"))
        pmcid_raw = ((oa_work or {}).get("ids") or {}).get("pmcid") or ""
        if pmcid_raw:
            pmcid = pmcid_raw.rstrip("/").split("/")[-1]
            if pmcid.upper().startswith("PMC"):
                extra_urls.append(("epmc_pdf", f"https://europepmc.org/articles/{pmcid.upper()}?pdf=render"))
        for t_u, u_u in extra_urls:
            if all(u != u_u for _, u in urls):
                urls.append((t_u, u_u))
        for src_tag, url in urls[:9]:
            raw_p = TMP_DIR / f"{tag}_{src_tag}.raw.pdf"
            bt_p = TMP_DIR / f"{tag}_{src_tag}.bt.pdf"
            lib_p = TMP_DIR / f"{tag}_{src_tag}.libclean.pdf"
            chosen: Path | None = None
            method = "open_api"
            raw_sha = ""
            try:
                ok, _reason = lib.download_pdf_url(client, url, raw_p)
                if not ok or not raw_p.exists():
                    continue
                raw_sha = lib.sha256_file(raw_p)
                if raw_sha in excl_shas:
                    continue
                aud = lib.audit_pdf(raw_p, check_visual_red=True)
                if aud.get("clean"):
                    chosen = raw_p
                    method = "open_api"
                else:
                    # BT rescue strip, then (if still dirty) lib annot/form strip on BT output.
                    if bt_watermark_strip(raw_p, bt_p) and bt_p.exists():
                        aud2 = lib.audit_pdf(bt_p, check_visual_red=True)
                        if aud2.get("clean"):
                            chosen = bt_p
                            method = "lossless_strip_bt"
                        else:
                            st = lib.try_lossless_watermark_strip(bt_p, lib_p)
                            if st and lib_p.exists():
                                chosen = lib_p
                                method = "lossless_strip_bt+lib"
                    if chosen is None:
                        st = lib.try_lossless_watermark_strip(raw_p, lib_p)
                        if st and lib_p.exists():
                            chosen = lib_p
                            method = "lossless_strip"
                if chosen is None:
                    continue
                if title and not lib.title_matches_pdf(title, chosen):
                    continue
                shutil.copy2(chosen, out_pdf)
                lib.sanitize_pdf_metadata_inplace(out_pdf)
                final_aud = lib.audit_pdf(out_pdf, check_visual_red=True)
                if not final_aud.get("clean"):
                    out_pdf.unlink(missing_ok=True)
                    continue
                final_sha = lib.sha256_file(out_pdf)
                if final_sha in excl_shas:
                    out_pdf.unlink(missing_ok=True)
                    continue
                pdf_info = {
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
                    "watermark_stripped": method != "open_api",
                    "acquisition_method": method,
                    "sub_source": src_tag,
                    "source_url": url,
                }
                rec = build_pos_record(cand, oa_work, pdf_info, comp_files)
                return {"ok": True, "doi": doi, "reason": "", "modality": cand.get("modality"), "record": rec}
            except Exception:
                continue
            finally:
                raw_p.unlink(missing_ok=True)
                bt_p.unlink(missing_ok=True)
                lib_p.unlink(missing_ok=True)
        for cf in comp_files:
            Path(cf["path"]).unlink(missing_ok=True)
        return {"ok": False, "doi": doi, "reason": "rescue_no_clean_pdf_bt", "modality": cand.get("modality")}


def probe_negative(w: dict, pos_rec: dict, tier: int, excl_shas: set[str]) -> dict | None:
    """Parallel-probe one negative candidate: publisher tabular companions FIRST
    (pmcid=None; see harvest_positive note), then naturally-clean PDF
    (allow_strip=False). Deletes its own companions on PDF failure.
    Mirrors val_v2_lib.find_paired_hard_negative record shape."""
    ndoi = lib.norm_doi(w.get("doi"))
    ntitle = (w.get("title") or "").strip()
    n_authors = lib.extract_authors_from_oa(w)
    pmcid_raw = ((w.get("ids") or {}).get("pmcid") or "")
    pmcid = pmcid_raw.rstrip("/").split("/")[-1] if pmcid_raw else ""
    out_pdf = NEG_PDF_DIR / f"{lib.short_hash(ndoi)}.pdf"
    with lib.make_client(20.0) as client:
        comp_files = lib.harvest_tabular_companions(
            client, ndoi, NEG_COMP_DIR, pmcid=None, reject_retracted_landing=True, max_files=3,
        )
        if not comp_files:
            return None
        pdf_info = lib.acquire_clean_pdf(
            client, ndoi, w, out_pdf, TMP_DIR,
            expected_title=ntitle, allow_strip=False, excl_shas=excl_shas,
        )
        if not pdf_info:
            for cf in comp_files:
                Path(cf["path"]).unlink(missing_ok=True)
            return None
    pl = w.get("primary_location") or {}
    src = pl.get("source") or {}
    return {
        "pos_doi": pos_rec["doi"],
        "doi": ndoi,
        "label": "negative",
        "cohort": pos_rec.get("cohort") or "excel_paired",
        "shard": pos_rec.get("shard") or SHARD_ID,
        "domain": pos_rec.get("domain"),
        "modality": pos_rec.get("modality"),
        "match_tier": tier,
        "title": ntitle,
        "journal": src.get("display_name") or pos_rec.get("journal") or "",
        "journal_source_id": src.get("id") or "",
        "year": int(w.get("publication_year") or pos_rec.get("year") or 0) or None,
        "pmcid": pmcid,
        "authors": n_authors,
        "has_tabular_companion": bool(comp_files),
        "companion_files": comp_files,
        **pdf_info,
    }


def delete_record_files(rec: dict) -> None:
    if rec.get("pdf_path"):
        Path(rec["pdf_path"]).unlink(missing_ok=True)
    for cf in rec.get("companion_files") or []:
        Path(cf["path"]).unlink(missing_ok=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--target", type=int, default=35)
    ap.add_argument("--batch-size", type=int, default=12)
    args = ap.parse_args()

    for d in (POS_PDF_DIR, NEG_PDF_DIR, POS_COMP_DIR, NEG_COMP_DIR, CACHE_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)

    pool = json.loads(POOL_PATH.read_text(encoding="utf-8"))
    candidates: list[dict] = pool["candidates"]
    modality_targets: dict[str, int] = dict(pool.get("modality_targets") or {})
    max_journal_share = float(pool.get("max_journal_share") or 0.40)
    max_per_journal = max(1, int(round(args.target * max_journal_share)))  # 14 for 35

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
    # pair_id assignment needs positives sorted by acceptance order; resumed
    # records already carry pair_id from previous run.

    def mod_counts() -> Counter:
        return Counter(r.get("modality") or "" for r in positives.values())

    def journal_counts() -> Counter:
        return Counter((r.get("journal") or "").strip().lower() for r in positives.values() if r.get("journal"))

    # ---- 1) OpenAlex batch prefetch (chunks of 50, disk-cached) -------
    print(f"[{SHARD_ID}] OpenAlex batch prefetch for {len(candidates)} candidates ...", flush=True)
    oa_map: dict[str, dict] = {}
    cand_by_doi = {lib.norm_doi(c["doi"]): c for c in candidates}
    with lib.make_client(20.0) as client:
        all_dois = [c["doi"] for c in candidates]
        for i in range(0, len(all_dois), 50):
            chunk = all_dois[i:i + 50]
            got = lib.openalex_batch_by_dois(client, chunk, CACHE_DIR)
            oa_map.update(got)
            if (i // 50) % 6 == 0 or i + 50 >= len(all_dois):
                print(f"[{SHARD_ID}]   OA {min(i+50, len(all_dois))}/{len(all_dois)} fetched_total={len(oa_map)}", flush=True)
    funnel["oa_prefetched_dois"] = len(oa_map)

    # Author extraction cache + exclusion prefilter (computed once).
    authors_by_doi: dict[str, list[dict]] = {}
    for d, w in oa_map.items():
        authors_by_doi[d] = lib.extract_authors_from_oa(w)

    # Yield-ordered queues (measured on this host): Nature-family journals
    # with mandatory Source Data (NatComm/CommBiol/Nature Methods/...) have
    # far higher publisher .xlsx companion rates than the early Scientific
    # Reports slice (~0/13 probed). Probe high-yield journals first, newest
    # years first within a bucket; journal cap (<=40%) still enforces
    # diversity and modality quotas are unchanged.
    def journal_priority(c: dict) -> int:
        j = (c.get("journal") or "").strip().lower()
        if j == "nature communications" or j.startswith("communications"):
            return 0  # fully-OA Nature-family, mandatory Source Data .xlsx
        if (c.get("prefix") or "").strip() == "10.1186":
            return 1  # BMC fully-OA journals
        if j == "scientific reports":
            return 3  # OA but low measured .xlsx yield in early slice
        return 2  # other hybrid Nature-family journals (OA subset)

    ordered_candidates = sorted(
        candidates,
        key=lambda c: (journal_priority(c), -(int(c.get("year") or 0)), candidates.index(c)),
    )
    queues: dict[str, list[dict]] = defaultdict(list)
    for c in ordered_candidates:
        queues[c.get("modality") or ""].append(c)

    main_client = lib.make_client(25.0)

    def find_negative(pos_rec: dict) -> dict | None:
        """Tier-1 (same journal ±1/±2yr) then Tier-2 (same topic+prefix ±2yr)
        OpenAlex search identical to val_v2_lib.find_paired_hard_negative,
        but candidates are probed in parallel sub-batches of 6 (first success
        in OpenAlex order wins). Sequential lib probing measured 219s for a
        single pair on this host (EPMC ZIP read-timeouts); parallel publisher
        probing keeps every quality spec: is_retracted=false, OA article,
        no excluded/used DOI or author overlap (incl. vs positive), tabular
        companion required, naturally clean PDF (allow_strip=False)."""
        import httpx as _httpx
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
        mailto = getattr(lib, "OPENALEX_MAILTO", None) or getattr(getattr(lib, "sl", None), "OPENALEX_MAILTO", "benchmark@manusift.example")
        seen_cands: set[str] = set()
        for tier, filt in queries:
            url = str(_httpx.URL("https://api.openalex.org/works", params={
                "filter": filt, "per-page": 50, "select": sel, "mailto": mailto,
            }))
            res = lib.cached_get_json(main_client, url, CACHE_DIR)
            works = (res or {}).get("results") or []
            if tier == 2:
                works = sorted(works, key=lambda w: (0 if lib.norm_doi(w.get("doi")).startswith(pref + "/") else 1, abs(int(w.get("publication_year") or pos_year) - pos_year)))
            cands: list[dict] = []
            for w in works:
                if w.get("is_retracted"):
                    continue
                ndoi = lib.norm_doi(w.get("doi"))
                if not ndoi or ndoi == pos_doi or ndoi in seen_cands or ndoi in used_dois or ndoi in excl["dois"]:
                    continue
                seen_cands.add(ndoi)
                ntitle = (w.get("title") or "").strip()
                if not ntitle or "retract" in ntitle.lower() or "erratum" in ntitle.lower() or "corrigendum" in ntitle.lower() or "correction" in ntitle.lower():
                    continue
                n_authors = lib.extract_authors_from_oa(w)
                if lib.overlaps_excluded_authors(n_authors, excl) or lib.overlaps_author_list(n_authors, pos_authors):
                    continue
                cands.append(w)
            # Probe in sub-batches of 6; first success in candidate order wins.
            excl_sha_snapshot = set(excl["shas"]) | set(used_shas)
            for i in range(0, len(cands), 6):
                sub = cands[i:i + 6]
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                    results = list(ex.map(lambda w: probe_negative(w, pos_rec, tier, excl_sha_snapshot), sub))
                successes = [(sub[j], results[j]) for j in range(len(sub)) if results[j]]
                if successes:
                    picked = successes[0][1]
                    for _, other in successes[1:]:
                        delete_record_files(other)
                    return picked
        return None

    def try_pair(pos_rec: dict) -> bool:
        """Pair in main thread; on success register pair. On failure delete pos files."""
        nonlocal next_pair_idx
        neg = find_negative(pos_rec)
        if not neg:
            Path(pos_rec.get("pdf_path", "")).unlink(missing_ok=True)
            for cf in pos_rec.get("companion_files") or []:
                Path(cf["path"]).unlink(missing_ok=True)
            funnel["neg_pair_failed_pos_discarded"] += 1
            return False
        pair_id = f"s1_pair_{next_pair_idx:03d}"
        next_pair_idx += 1
        pos_rec["pair_id"] = pair_id
        neg["pair_id"] = pair_id
        # Normalize neg fields for symmetry with positives.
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

    def process_batch(batch: list[dict], *, enforce_quota_mod: str | None, enforce_journal_cap: bool, rescue: bool = False) -> None:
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
        harvest_fn = harvest_positive_rescue if rescue else harvest_positive
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(harvest_fn, c, w, excl_sha_snapshot): lib.norm_doi(c["doi"]) for c, w in work}
            for fut in concurrent.futures.as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception as exc:
                    funnel[f"worker_exception_{type(exc).__name__}"] += 1
        for res in results:
            if not res.get("ok"):
                funnel[f"pos_reject_{res.get('reason')}"] += 1
                continue
            if len(positives) >= args.target:
                rec = res["record"]
                Path(rec.get("pdf_path", "")).unlink(missing_ok=True)
                for cf in rec.get("companion_files") or []:
                    Path(cf["path"]).unlink(missing_ok=True)
                funnel["pos_reject_target_reached"] += 1
                continue
            rec = res["record"]
            if enforce_quota_mod is not None and rec.get("modality") != enforce_quota_mod:
                Path(rec.get("pdf_path", "")).unlink(missing_ok=True)
                for cf in rec.get("companion_files") or []:
                    Path(cf["path"]).unlink(missing_ok=True)
                continue
            if enforce_quota_mod is not None and mod_counts().get(enforce_quota_mod, 0) >= modality_targets.get(enforce_quota_mod, 0):
                Path(rec.get("pdf_path", "")).unlink(missing_ok=True)
                for cf in rec.get("companion_files") or []:
                    Path(cf["path"]).unlink(missing_ok=True)
                funnel["pos_reject_modality_quota_filled"] += 1
                continue
            if enforce_journal_cap:
                jname = (rec.get("journal") or "").strip().lower()
                if jname and journal_counts().get(jname, 0) >= max_per_journal:
                    Path(rec.get("pdf_path", "")).unlink(missing_ok=True)
                    for cf in rec.get("companion_files") or []:
                        Path(cf["path"]).unlink(missing_ok=True)
                    funnel["pos_reject_journal_cap"] += 1
                    continue
            sha = rec.get("pdf_sha256")
            if sha in used_shas:
                Path(rec.get("pdf_path", "")).unlink(missing_ok=True)
                for cf in rec.get("companion_files") or []:
                    Path(cf["path"]).unlink(missing_ok=True)
                funnel["pos_reject_dup_or_excluded_sha"] += 1
                continue
            funnel["pos_harvested_clean_with_tabular"] += 1
            print(f"[{SHARD_ID}] pos ok {rec['doi']} mod={rec.get('modality')} "
                  f"journal={rec.get('journal')} stripped={rec.get('watermark_stripped')} "
                  f"pairs={len(positives)}/{args.target} -> pairing ...", flush=True)
            try_pair(rec)

    # ---- 2) Phase 1: modality quotas + journal cap --------------------
    for mod, quota in modality_targets.items():
        queue = queues.get(mod, [])
        idx = 0
        # Skip already-attempted at head of queue.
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
            upcoming = [c for c in ordered_candidates if lib.norm_doi(c["doi"]) not in attempted]
            if not upcoming:
                print(f"[{SHARD_ID}] top-up exhausted (cap={enforce_cap})", flush=True)
                break
            batch = upcoming[:args.batch_size]
            process_batch(batch, enforce_quota_mod=None, enforce_journal_cap=enforce_cap)
            print(f"[{SHARD_ID}] topup cap={enforce_cap} total={len(positives)}/{args.target} "
                  f"attempted={len(attempted)}", flush=True)
            checkpoint()

    # ---- 3b) Phase 4: PDF-rescue re-probe (only if pool phases fell short) --
    # Main phases measured: 70 companion hits, only 24 clean PDFs (46 failed
    # because Nature's glyph-encoded rotated watermark evades the lib's
    # literal-text stripper). Re-probe non-accepted candidates in priority
    # order with the BT-block rescue stripper; same companion-first filter,
    # same author/journal/SHA gates, same pairing. No-op if target met.
    if len(positives) < args.target:
        print(f"[{SHARD_ID}] phase4 PDF-rescue start total={len(positives)}/{args.target}", flush=True)
        rescue_pool = [c for c in ordered_candidates if lib.norm_doi(c["doi"]) not in positives]
        rescue_done: set[str] = set()
        while len(positives) < args.target:
            upcoming = [c for c in rescue_pool
                        if lib.norm_doi(c["doi"]) not in rescue_done
                        and lib.norm_doi(c["doi"]) not in positives]
            if not upcoming:
                print(f"[{SHARD_ID}] phase4 rescue pool exhausted at {len(positives)}/{args.target}", flush=True)
                break
            batch = upcoming[:args.batch_size]
            for c in batch:
                rescue_done.add(lib.norm_doi(c["doi"]))
            process_batch(batch, enforce_quota_mod=None, enforce_journal_cap=True, rescue=True)
            print(f"[{SHARD_ID}] phase4 rescue total={len(positives)}/{args.target} "
                  f"rescue_probed={len(rescue_done)}", flush=True)
            checkpoint()
        funnel["phase4_rescue_probed"] = len(rescue_done)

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
        for f in d.iterdir():
            if f.is_file() and str(f) not in referenced:
                f.unlink(missing_ok=True)
                orphan_pruned += 1
    funnel["orphan_files_pruned"] = orphan_pruned

    checkpoint()
    # Pairs file must reflect final rebuild (checkpoint already wrote `pairs`).
    write_json_atomic(PAIRS_MANIFEST, {"shard": SHARD_ID, "count": len(pairs), "pairs": pairs})
    journals_top = Counter(r.get("journal") or "(unknown)" for r in positives.values()).most_common(12)
    funnel_obj = {
        "shard": SHARD_ID, "cohort": "excel_paired",
        "target_pairs": args.target,
        "achieved_pos": len(positives), "achieved_neg": len(negatives),
        "achieved_by_modality": dict(mod_counts()),
        "modality_targets": modality_targets,
        "achieved_by_domain": dict(Counter(r.get("domain") or "" for r in positives.values())),
        "top_journals": journals_top,
        "max_journal_share_achieved": (max((c for _, c in journals_top), default=0) / max(1, len(positives))),
        "watermark_stripped_pos": sum(1 for r in positives.values() if r.get("watermark_stripped")),
        "with_tabular_companion_pos": sum(1 for r in positives.values() if r.get("has_tabular_companion")),
        "with_tabular_companion_neg": sum(1 for r in negatives.values() if r.get("has_tabular_companion")),
        "attempted_positive_dois": len(attempted),
        "funnel": dict(sorted(funnel.items())),
        "generated_at_unix": int(time.time()),
    }
    write_json_atomic(FUNNEL_PATH, funnel_obj)

    report = [
        f"# val_v2 Shard S1 — {SHARD_ID} Report",
        "",
        f"- Target: {args.target} positives + {args.target} paired negatives (1:1 Companion-Excel)",
        f"- Achieved: {len(positives)} positives, {len(negatives)} negatives, {len(pairs)} pairs",
        f"- Modality (target): " + ", ".join(f"{k} {mod_counts().get(k,0)}/{v}" for k, v in modality_targets.items()),
        f"- Top journals: " + ", ".join(f"{j}={c}" for j, c in journals_top[:6]),
        f"- Max journal share: {funnel_obj['max_journal_share_achieved']:.3f} (cap {max_journal_share})",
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

    # Remove _tmp residue entirely (task requirement); cache/ state remains.
    shutil.rmtree(TMP_DIR, ignore_errors=True)

    print(f"[{SHARD_ID}] DONE pos={len(positives)}/{args.target} neg={len(negatives)}/{args.target}", flush=True)
    return 0 if (len(positives) == args.target and len(negatives) == args.target) else 3


if __name__ == "__main__":
    raise SystemExit(main())
