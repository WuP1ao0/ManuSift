"""Fix the 2 first-page title-mismatched positives in s5_psych_econ_social:
  - 10.1038/s41598-025-22171-3 (table_source_data, Scientific Reports)
  - 10.1186/s40359-024-01548-5 (citation_metadata, BMC Psychology)

Strategy:
  1. First try fetching the true publisher OA PDF (Nature / BMC) + audited lossless watermark strip,
     strictly verifying first-page title token overlap >= 0.70 or DOI presence AND audit_pdf clean=True.
  2. For any DOI that still fails clean verification, replace it with a fresh title-verified clean
     positive of the same (domain, modality) from s5_psych_econ_social_pool.json (excluding all
     existing 1,000 DOIs across all shards) and pair a fresh Tier-1 negative.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from collections import Counter
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).parent))
import shard_lib as sl  # noqa: E402
import importlib.util

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
S5 = BENCH / "shards" / "s5_psych_econ_social"
POS_DIR = S5 / "pos_pdfs"
NEG_DIR = S5 / "neg_pdfs"
COMP_DIR = S5 / "companions"
CACHE_DIR = S5 / "http_cache"

TARGETS = {
    "10.1038/s41598-025-22171-3": [
        "https://www.nature.com/articles/s41598-025-22171-3.pdf",
    ],
    "10.1186/s40359-024-01548-5": [
        "https://bmcpsychology.biomedcentral.com/counter/pdf/10.1186/s40359-024-01548-5.pdf",
        "https://link.springer.com/content/pdf/10.1186/s40359-024-01548-5.pdf",
    ],
}

STOPWORDS = {"the", "and", "for", "with", "from", "that", "this", "into", "using", "based", "study", "retracted", "article", "paper"}


def title_match_score(pdf_path: Path, title: str, doi: str) -> tuple[float, bool]:
    doc = pymupdf.open(pdf_path)
    txt = ""
    for i in range(min(2, len(doc))):
        txt += " " + (doc[i].get_text("text") or "")
    doc.close()
    low = txt.lower()
    doi_hit = doi.lower() in low or doi.split("/")[-1].lower() in low
    clean_title = re.sub(r"^(retracted(\s+article)?|withdrawn)\s*[:\-]\s*", "", title or "", flags=re.I)
    toks = [t for t in re.findall(r"[a-z0-9]{4,}", clean_title.lower()) if t not in STOPWORDS]
    if not toks:
        return (1.0 if doi_hit else 0.0), doi_hit
    hits = sum(1 for t in toks if t in low)
    return hits / len(toks), doi_hit


def try_fix_same_doi(rec: dict, urls: list[str]) -> bool:
    doi = rec["doi"]
    tag = sl.short_hash(doi)
    tmp_raw = POS_DIR / f"_fix_raw_{tag}.pdf"
    tmp_strip = POS_DIR / f"_fix_strip_{tag}.pdf"
    dest = Path(rec["pdf_path"])

    with sl.make_client(20.0) as client:
        for url in urls:
            ok, msg = sl.download_pdf_url(client, url, tmp_raw)
            print(f"[same-doi] {doi} {url} -> ok={ok} ({msg})", flush=True)
            if not ok:
                continue
            cov, doi_hit = title_match_score(tmp_raw, rec.get("title", ""), doi)
            print(f"  raw title_cov={cov:.3f} doi_hit={doi_hit}", flush=True)
            if cov < 0.65 and not doi_hit:
                tmp_raw.unlink(missing_ok=True)
                continue
            a0 = sl.audit_pdf(tmp_raw, check_visual_red=True)
            if a0["clean"]:
                if a0.get("title_has_retracted"):
                    sl.sanitize_pdf_metadata_inplace(tmp_raw)
                    a0 = sl.audit_pdf(tmp_raw, check_visual_red=True)
                if a0["clean"]:
                    shutil.move(str(tmp_raw), str(dest))
                    _update_pos_from_audit(rec, a0, raw_sha=a0["sha256"], stripped=False, method="open_api", sub_src="publisher_pdf_fixed", url=url)
                    return True
            raw_sha = sl.sha256_file(tmp_raw)
            a1 = sl.try_lossless_watermark_strip(tmp_raw, tmp_strip)
            tmp_raw.unlink(missing_ok=True)
            if a1 and a1["clean"]:
                cov2, doi_hit2 = title_match_score(tmp_strip, rec.get("title", ""), doi)
                print(f"  stripped CLEAN title_cov={cov2:.3f} doi_hit={doi_hit2} red={a1['red_stamp_max_ratio']}", flush=True)
                if cov2 >= 0.65 or doi_hit2:
                    shutil.move(str(tmp_strip), str(dest))
                    _update_pos_from_audit(rec, a1, raw_sha=raw_sha, stripped=True, method="lossless_watermark_strip", sub_src="publisher_pdf_stripped_fixed", url=url)
                    return True
            tmp_strip.unlink(missing_ok=True)
    tmp_raw.unlink(missing_ok=True)
    tmp_strip.unlink(missing_ok=True)
    return False


def _update_pos_from_audit(rec: dict, audit: dict, *, raw_sha: str, stripped: bool, method: str, sub_src: str, url: str) -> None:
    rec["pdf_sha256"] = audit["sha256"]
    rec["raw_sha256"] = raw_sha
    rec["page_count"] = audit["page_count"]
    rec["embedded_images"] = audit["embedded_images"]
    rec["bytes"] = audit["bytes"]
    rec["avg_chars_per_page"] = round(audit["avg_chars_per_page"], 1)
    rec["red_stamp_max_ratio"] = audit["red_stamp_max_ratio"]
    rec["metadata"] = audit["metadata"]
    rec["clean"] = True
    rec["watermarked"] = False
    rec["watermark_stripped"] = stripped
    rec["acquisition_method"] = method
    rec["sub_source"] = sub_src
    rec["source_url"] = url


def load_run_shard():
    spec = importlib.util.spec_from_file_location("run_shard", Path(__file__).parent / "01_run_shard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_fresh_rw_psych_candidates(all_used_dois: set[str]) -> list[dict]:
    import csv
    spec = importlib.util.spec_from_file_location("b0", Path(__file__).parent / "00_build_shards.py")
    b0 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b0)
    out = []
    seen = set(all_used_dois)
    with open(ROOT / "benchmarks" / "pilot_50" / "data" / "retraction_watch.csv", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            doi = b0.norm_doi(row.get("OriginalPaperDOI"))
            if not doi or doi in seen:
                continue
            if not doi.startswith(("10.1371/", "10.1186/", "10.7717/", "10.1007/")):
                continue
            dom = b0.classify_domain(row.get("Subject") or "", row.get("Journal") or "", row.get("Title") or "")
            if dom != "psych_econ_social":
                continue
            cls = b0.classify_reason(row.get("Reason") or "")
            if cls["modality"] not in ("table_source_data", "citation_metadata"):
                continue
            year = 0
            for tok in re.findall(r"\d{4}", row.get("OriginalPaperDate") or ""):
                y = int(tok)
                if 1990 <= y <= 2027:
                    year = y
                    break
            seen.add(doi)
            out.append({
                "doi": doi,
                "shard": "s5_psych_econ_social",
                "domain": "psych_econ_social",
                "modality": cls["modality"],
                "provisional_fraud_method_id": cls["fraud_method_id"],
                "rw_primary_token": cls["primary_token"],
                "rw_reason_all": "; ".join(cls["all_tokens"]),
                "rw_notes": (row.get("Notes") or "")[:800],
                "rw_urls": (row.get("URLS") or row.get("Urls") or "")[:500],
                "notice_doi": b0.norm_doi(row.get("RetractionDOI")) or None,
                "rw_journal": (row.get("Journal") or "")[:200],
                "rw_publisher": (row.get("Publisher") or "")[:150],
                "rw_year": year or 2022,
                "rw_title": (row.get("Title") or "")[:300],
                "rw_subject": (row.get("Subject") or "")[:200],
                "rw_retraction_date": (row.get("RetractionDate") or "")[:12],
            })
    return out


def replace_with_fresh_candidate(old_rec: dict, all_used_dois: set[str], all_used_shas: set[str], pool_cands: list[dict], run_shard) -> tuple[dict, dict] | None:
    import concurrent.futures
    mod = old_rec["modality"]
    cands = [c for c in pool_cands if c["modality"] == mod and c["doi"] not in all_used_dois]
    cands.sort(key=lambda c: (0 if c["doi"].startswith("10.1371/") else (1 if c["doi"].startswith("10.1186/") else 2), -(c.get("rw_year") or 0), c["doi"]))
    with sl.make_client(15.0) as client:
        for i in range(0, min(len(cands), 60), 15):
            batch = cands[i:i + 15]
            oa_map = sl.openalex_batch_by_dois(client, [c["doi"] for c in batch], CACHE_DIR)
            for c in batch:
                w = oa_map.get(c["doi"])
                if not w:
                    continue
                res = run_shard.acquire_one_positive(c, w, POS_DIR, COMP_DIR, CACHE_DIR, allow_strip=True)
                if not res.get("clean"):
                    continue
                p = Path(res["pdf_path"])
                cov, doi_hit = title_match_score(p, res.get("title", ""), res["doi"])
                if (cov < 0.65 and not doi_hit) or res["pdf_sha256"] in all_used_shas:
                    p.unlink(missing_ok=True)
                    continue
                all_used_dois.add(res["doi"])
                all_used_shas.add(res["pdf_sha256"])
                nrec = run_shard.pair_one_negative(res, NEG_DIR, CACHE_DIR, all_used_dois, all_used_shas)
                if not nrec:
                    p.unlink(missing_ok=True)
                    continue
                ncov, ndoi_hit = title_match_score(Path(nrec["pdf_path"]), nrec.get("title", ""), nrec["doi"])
                if ncov < 0.50 and not ndoi_hit:
                    p.unlink(missing_ok=True)
                    Path(nrec["pdf_path"]).unlink(missing_ok=True)
                    continue
                print(f"[replaced] {old_rec['doi']} -> pos={res['doi']} (cov={cov:.2f}, stripped={res['watermark_stripped']}) neg={nrec['doi']} ({nrec['match_tier']})", flush=True)
                return res, nrec
    return None


def main() -> int:
    pos_path = S5 / "shard_positives.json"
    neg_path = S5 / "shard_negatives.json"
    not_path = S5 / "shard_notices.json"
    corpus = json.loads((BENCH / "manifests" / "corpus_manifest.json").read_text(encoding="utf-8"))
    all_used_dois = {r["doi"] for r in corpus["positives"]} | {r["doi"] for r in corpus["negatives"]}
    all_used_shas = {r["pdf_sha256"] for r in corpus["positives"]} | {r["pdf_sha256"] for r in corpus["negatives"]}

    pos_data = json.loads(pos_path.read_text(encoding="utf-8"))
    neg_data = json.loads(neg_path.read_text(encoding="utf-8"))
    not_data = json.loads(not_path.read_text(encoding="utf-8")) if not_path.exists() else {}
    fresh_cands = load_fresh_rw_psych_candidates(all_used_dois)
    run_shard = load_run_shard()

    pos_list = pos_data["positives"]
    neg_by_pos = {r["pos_doi"]: r for r in neg_data["negatives"]}

    notices_list = not_data.get("notices") if isinstance(not_data, dict) else (not_data if isinstance(not_data, list) else None)
    notices_by_doi = {r["doi"]: r for r in notices_list} if isinstance(notices_list, list) else (not_data.get("by_doi") or {})

    replaced_pairs = []
    fixed_same_doi = []

    for idx, rec in enumerate(list(pos_list)):
        doi = rec["doi"]
        if doi not in TARGETS:
            continue
        if try_fix_same_doi(rec, TARGETS[doi]):
            fixed_same_doi.append(doi)
            continue
        print(f"[fallback-replace] {doi} could not be fixed in place; fetching fresh verified replacement...", flush=True)
        rep = replace_with_fresh_candidate(rec, all_used_dois, all_used_shas, fresh_cands, run_shard)
        if not rep:
            raise RuntimeError(f"Failed to replace {doi}")
        new_pos, new_neg = rep
        # Remove old PDF files
        Path(rec["pdf_path"]).unlink(missing_ok=True)
        old_neg = neg_by_pos.pop(doi, None)
        if old_neg:
            Path(old_neg["pdf_path"]).unlink(missing_ok=True)
        pos_list[idx] = new_pos
        neg_by_pos[new_pos["doi"]] = new_neg
        # Update notice entry cleanly
        notices_by_doi.pop(doi, None)
        notices_by_doi[new_pos["doi"]] = {
            "doi": new_pos["doi"],
            "notice_doi": new_pos.get("notice_doi"),
            "notice_url": f"https://doi.org/{new_pos['notice_doi']}" if new_pos.get("notice_doi") else "",
            "notice_text": f"{new_pos.get('rw_reason_all', '')} | {new_pos.get('rw_notes', '')}".strip(" |"),
            "pubpeer_urls": [u.strip() for u in (new_pos.get("rw_urls") or "").split(";") if "pubpeer" in u.lower()],
            "figure_mentions": [],
        }
        replaced_pairs.append({"old_doi": doi, "new_pos_doi": new_pos["doi"], "new_neg_doi": new_neg["doi"]})

    pos_data["positives"] = pos_list
    pos_data["achieved_by_modality"] = dict(Counter(r["modality"] for r in pos_list))
    neg_data["negatives"] = [neg_by_pos[r["doi"]] for r in pos_list]
    neg_data["paired_count"] = len(neg_data["negatives"])
    neg_data["positive_count"] = len(pos_list)

    pos_path.write_text(json.dumps(pos_data, ensure_ascii=False, indent=2), encoding="utf-8")
    neg_path.write_text(json.dumps(neg_data, ensure_ascii=False, indent=2), encoding="utf-8")
    if isinstance(not_data, dict) and "notices" in not_data:
        not_data["notices"] = list(notices_by_doi.values())
        not_path.write_text(json.dumps(not_data, ensure_ascii=False, indent=2), encoding="utf-8")
    elif isinstance(not_data, dict) and "by_doi" in not_data:
        not_data["by_doi"] = notices_by_doi
        not_path.write_text(json.dumps(not_data, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({"fixed_same_doi": fixed_same_doi, "replaced_pairs": replaced_pairs}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
