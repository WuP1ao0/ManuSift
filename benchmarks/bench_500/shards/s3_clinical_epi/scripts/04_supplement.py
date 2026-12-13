"""Supplement s3_clinical_epi to quota if 01_run_shard.py fell short.

Reuses the shared engine's acquire_one_positive / pair_one_negative
(read-only import), plus extra EuropePMC DOI->PMCID lookup and a broader
(year +-3, topic-only) negative-pairing tier for leftovers.
Writes only inside shards/s3_clinical_epi/.
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote

SHARD_DIR = Path(__file__).resolve().parents[1]
BENCH = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BENCH / "scripts"))
import shard_lib as sl  # noqa: E402

spec = importlib.util.spec_from_file_location("engine", BENCH / "scripts" / "01_run_shard.py")
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)

QUOTAS = {
    "image_reuse": 28, "image_tamper": 20, "table_source_data": 20,
    "stats_inconsistency": 20, "text_papermill": 15, "citation_metadata": 12,
}
TARGET = 115
POS_DIR, NEG_DIR = SHARD_DIR / "pos_pdfs", SHARD_DIR / "neg_pdfs"
COMP_DIR, CACHE_DIR = SHARD_DIR / "companions", SHARD_DIR / "http_cache"
for d in (POS_DIR, NEG_DIR, COMP_DIR, CACHE_DIR):
    d.mkdir(parents=True, exist_ok=True)


def epmc_pmcid_by_doi(client, doi: str) -> str | None:
    url = ("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query="
           + quote(f'DOI:"{doi}"') + "&format=json&pageSize=3&resultType=core")
    data = sl.cached_get_json(client, url, CACHE_DIR, retries=1) or {}
    for h in ((data.get("resultList") or {}).get("result") or []):
        if sl.norm_doi(h.get("doi")) == doi and h.get("pmcid"):
            return h["pmcid"]
    return None


def extra_epmc_urls(pmcid: str | None) -> list[tuple[str, str]]:
    if not pmcid:
        return []
    pid = pmcid.split("/")[-1]
    if not pid.upper().startswith("PMC"):
        pid = "PMC" + pid
    return [
        ("europepmc_fulltextpdf", f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/fullTextPDF"),
        ("europepmc_ptpmc", f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pid}&blobtype=pdf"),
    ]


def acquire_with_extra_eps(cand, oa_work):
    """engine.acquire_one_positive, but inject EuropePMC PMCID when OA lacks one."""
    doi = cand["doi"]
    if oa_work is not None and not ((oa_work.get("ids") or {}).get("pmcid")):
        with sl.make_client(15.0) as cl:
            pmcid = epmc_pmcid_by_doi(cl, doi)
        if pmcid:
            oa_work = dict(oa_work)
            oa_work["ids"] = {**(oa_work.get("ids") or {}), "pmcid": pmcid}
    return engine.acquire_one_positive(cand, oa_work, POS_DIR, COMP_DIR, CACHE_DIR, True)


def pair_extra_broad(pos: dict, used_dois: set, used_shas: set) -> dict | None:
    """Tier-3 pairing: topic match, year +-3, per-page 100."""
    year = int(pos.get("year") or 2021)
    tid = (pos.get("primary_topic_id") or "").split("/")[-1]
    if not tid:
        return None
    filt = (f"primary_topic.id:{tid},publication_year:{max(2010, year-3)}-{min(2026, year+3)},"
            f"is_retracted:false,open_access.is_oa:true,type:article")
    sel = "id,doi,title,publication_year,authorships,primary_topic,open_access,locations,ids,is_retracted,primary_location"
    import httpx
    url = str(httpx.URL("https://api.openalex.org/works", params={
        "filter": filt, "per-page": 100, "select": sel, "sort": "cited_by_count:desc",
        "mailto": sl.OPENALEX_MAILTO}))
    ptag = sl.short_hash(pos["doi"])
    tmp_pdf = NEG_DIR / f"_tmp_negextra_{ptag}.pdf"
    with sl.make_client(15.0) as client:
        works = (sl.cached_get_json(client, url, CACHE_DIR) or {}).get("results") or []
        for w in works:
            ndoi = sl.norm_doi(w.get("doi"))
            if not ndoi or ndoi == pos["doi"] or ndoi in used_dois or w.get("is_retracted"):
                continue
            urls = sl.ranked_pdf_urls(ndoi, w)
            if not urls:
                pmcid = epmc_pmcid_by_doi(client, ndoi)
                urls = extra_epmc_urls(pmcid)
            for src_tag, u in urls[:4]:
                ok, _ = sl.download_pdf_url(client, u, tmp_pdf)
                if not ok:
                    continue
                audit = sl.audit_pdf(tmp_pdf, check_visual_red=False)
                if not audit["clean"]:
                    tmp_pdf.unlink(missing_ok=True)
                    continue
                sha = audit["sha256"]
                if ndoi in used_dois or sha in used_shas:
                    tmp_pdf.unlink(missing_ok=True)
                    continue
                used_dois.add(ndoi); used_shas.add(sha)
                final_neg = NEG_DIR / f"NEG__{pos['domain']}__{sl.short_hash(ndoi)}.pdf"
                shutil.move(str(tmp_pdf), str(final_neg))
                authors, insts = engine.extract_authors(w)
                pl = w.get("primary_location") or {}
                src = pl.get("source") or {}
                return {
                    "pos_doi": pos["doi"], "doi": ndoi, "shard": pos["shard"],
                    "domain": pos["domain"], "modality": pos["modality"],
                    "match_tier": "tier3_broad", "title": w.get("title") or "",
                    "journal": src.get("display_name") or "", "journal_source_id": src.get("id") or "",
                    "publisher": src.get("host_organization_name") or "", "year": w.get("publication_year"),
                    "license": engine.extract_license(w), "authors": authors, "institutions": insts,
                    "pdf_path": str(final_neg), "pdf_sha256": sha,
                    "page_count": audit["page_count"], "embedded_images": audit["embedded_images"],
                    "bytes": audit["bytes"], "avg_chars_per_page": round(audit["avg_chars_per_page"], 1),
                    "metadata": audit["metadata"], "clean": True, "watermarked": False,
                    "acquisition_method": "open_api_supplement", "sub_source": src_tag, "source_url": u,
                }
    tmp_pdf.unlink(missing_ok=True)
    return None


def main() -> int:
    pool = json.loads((BENCH / "shard_pools" / "s3_clinical_epi_pool.json").read_text(encoding="utf-8"))
    pos_path, neg_path = SHARD_DIR / "shard_positives.json", SHARD_DIR / "shard_negatives.json"
    positives = {r["doi"]: r for r in json.loads(pos_path.read_text(encoding="utf-8")).get("positives", [])
                 if Path(r.get("pdf_path", "")).exists()}
    negatives = {r["pos_doi"]: r for r in json.loads(neg_path.read_text(encoding="utf-8")).get("negatives", [])
                 if Path(r.get("pdf_path", "")).exists()}
    used_shas = {r["pdf_sha256"] for r in positives.values() if r.get("pdf_sha256")}

    def mod_counts():
        return Counter(r["modality"] for r in positives.values())

    def save_pos():
        engine.write_json_atomic(pos_path, {
            "shard": "s3_clinical_epi", "domain": pool["domain"], "target_pos": TARGET,
            "modality_quotas": QUOTAS, "achieved_by_modality": dict(mod_counts()),
            "positives": list(positives.values())})

    def save_neg():
        engine.write_json_atomic(neg_path, {
            "shard": "s3_clinical_epi", "paired_count": len(negatives),
            "positive_count": len(positives), "negatives": list(negatives.values())})

    # Phase A: fill short modalities from pool candidates not yet acquired
    by_mod = defaultdict(list)
    for c in pool["candidates"]:
        if c["doi"] not in positives:
            by_mod[c["modality"]].append(c)
    for mod, quota in QUOTAS.items():
        queue = by_mod.get(mod, [])
        idx = 0
        while mod_counts()[mod] < quota and len(positives) < TARGET and idx < len(queue):
            batch = queue[idx:idx + 50]; idx += 50
            with sl.make_client(15.0) as cl:
                oa_map = sl.openalex_batch_by_dois(cl, [c["doi"] for c in batch], CACHE_DIR)
            work = [(c, oa_map.get(c["doi"])) for c in batch]
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(acquire_with_extra_eps, c, w) for c, w in work]
                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    if res.get("clean"):
                        if res["pdf_sha256"] in used_shas or mod_counts()[res["modality"]] >= QUOTAS.get(res["modality"], 999) or len(positives) >= TARGET:
                            Path(res["pdf_path"]).unlink(missing_ok=True)
                            continue
                        used_shas.add(res["pdf_sha256"])
                        positives[res["doi"]] = res
            save_pos()
            print(f"[supplement] mod={mod} {mod_counts()[mod]}/{quota} total={len(positives)}/{TARGET}", flush=True)

    # Phase B: top-up total from any remaining modality if still short
    if len(positives) < TARGET:
        leftover = [c for m in QUOTAS for c in by_mod.get(m, []) if c["doi"] not in positives]
        idx = 0
        while len(positives) < TARGET and idx < len(leftover):
            batch = leftover[idx:idx + 50]; idx += 50
            with sl.make_client(15.0) as cl:
                oa_map = sl.openalex_batch_by_dois(cl, [c["doi"] for c in batch], CACHE_DIR)
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(acquire_with_extra_eps, c, oa_map.get(c["doi"])) for c in batch]
                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    if res.get("clean") and res["pdf_sha256"] not in used_shas and len(positives) < TARGET:
                        used_shas.add(res["pdf_sha256"]); positives[res["doi"]] = res
                    elif res.get("clean"):
                        Path(res["pdf_path"]).unlink(missing_ok=True)
            save_pos()
            print(f"[supplement] topup total={len(positives)}/{TARGET}", flush=True)

    # Phase C: pair every unpaired positive (engine tiers, then broad tier3)
    used_dois = set(positives) | {r["doi"] for r in negatives.values()}
    used_shas_all = used_shas | {r["pdf_sha256"] for r in negatives.values() if r.get("pdf_sha256")}
    unpaired = [p for d, p in positives.items() if d not in negatives]
    print(f"[supplement] pairing {len(unpaired)} unpaired...", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(engine.pair_one_negative, p, NEG_DIR, CACHE_DIR, used_dois, used_shas_all): p["doi"] for p in unpaired}
        for fut in concurrent.futures.as_completed(futs):
            nrec = fut.result()
            if nrec:
                negatives[nrec["pos_doi"]] = nrec
    save_neg()
    still = [p for d, p in positives.items() if d not in negatives]
    if still:
        print(f"[supplement] tier3 for {len(still)}...", flush=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(pair_extra_broad, p, used_dois, used_shas_all): p["doi"] for p in still}
            for fut in concurrent.futures.as_completed(futs):
                nrec = fut.result()
                if nrec:
                    negatives[nrec["pos_doi"]] = nrec
        save_neg()

    engine.write_json_atomic(SHARD_DIR / "shard_funnel.json", {
        "shard": "s3_clinical_epi", "target_pos": TARGET,
        "achieved_pos": len(positives), "achieved_neg": len(negatives),
        "achieved_by_modality": dict(mod_counts()),
        "achieved_by_method": dict(Counter(r["acquisition_method"] for r in positives.values())),
        "watermark_stripped_count": sum(1 for r in positives.values() if r.get("watermark_stripped")),
        "with_companions_count": sum(1 for r in positives.values() if r.get("companion_files")),
        "top_journals": Counter(r.get("journal") or "(unknown)" for r in positives.values()).most_common(12),
        "funnel": {"note": "updated by 04_supplement.py; see verify_summary.json"},
        "unpaired_after_supplement": sorted(set(positives) - set(negatives)),
    })
    print(f"[supplement] DONE pos={len(positives)}/{TARGET} neg={len(negatives)} unpaired={len(set(positives)-set(negatives))}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
