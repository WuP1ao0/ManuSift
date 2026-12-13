"""Scarce-modality supplement for s6_cs_ai_eng (run AFTER shared engine finishes).

Strategy, in order, per deficit modality:
  Phase A - pool retry with enhancements: candidates from this shard's pool that
            the engine did not land, retried via acquire_one_positive with
            OpenAlex locations + forced Unpaywall locations + arXiv
            title-matched preprint PDF (export.arxiv.org, title-token overlap).
  Phase B - new-DOI discovery: OpenAlex is_retracted:true OA works matching
            modality search terms + a CS-keyword relevance filter. Every new
            DOI is checked against ALL six shard pools and ALL shard manifests
            (positives+negatives) before acquisition.
Acquired positives are accepted only together with a successfully paired
hard negative (pair_one_negative). If every deficit is filled, excess
positives over quota in other modalities (engine pass-3 top-ups, latest
manifest entries first) are trimmed (record+PDF+paired negative removed)
so the shard lands on the exact 55 + 55 quota composition; trimmed DOIs are
logged. If a deficit cannot be filled, nothing is trimmed.

Writes strictly inside shards/s6_cs_ai_eng/.  --discover-only prints the
Phase A/B candidate lists without acquiring or modifying manifests.
"""
from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
SHARD = "s6_cs_ai_eng"
SDir = BENCH / "shards" / SHARD
CACHE = SDir / "http_cache" / "supplement_cache"
QUOTAS = {
    "image_reuse": 3,
    "image_tamper": 3,
    "table_source_data": 12,
    "stats_inconsistency": 10,
    "text_papermill": 20,
    "citation_metadata": 7,
}
SEARCH_TERMS = {
    "image_tamper": ["image manipulation", "manipulated image", "image tampering", "falsified image", "image falsification"],
    "image_reuse": ["image duplication", "duplicated image", "duplicated figure"],
    "table_source_data": ["raw data unavailable", "source data", "unreliable data", "data integrity"],
    "stats_inconsistency": ["statistical inconsistency", "data inconsistency", "inconsistent data"],
    "text_papermill": ["paper mill", "tortured phrases", "fabricated paper"],
    "citation_metadata": ["peer review manipulation", "citation manipulation", "compromised peer review"],
}
CS_KEYWORDS = [
    "algorithm", "machine learning", "deep learning", "neural", "image", "signal",
    "network", "classification", "encryption", "blockchain", "software", "control system",
    "sensor", "robot", "database", "computing", "artificial intelligence", "data mining",
    "optimization model", "predictive model", "fraud detection",
]
ARXIV_NS = {"a": "http://www.w3.org/2005/Atom"}


def load_engine():
    spec = importlib.util.spec_from_file_location(
        "run_shard_engine", BENCH / "scripts" / "01_run_shard.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def excluded_dois() -> set[str]:
    out: set[str] = set()
    for pool_path in sorted((BENCH / "shard_pools").glob("*_pool.json")):
        pool = json.loads(pool_path.read_text(encoding="utf-8"))
        for c in pool.get("candidates") or []:
            out.add(sl.norm_doi(c["doi"]))
        for s in pool.get("pilot_seeds") or []:
            out.add(sl.norm_doi(s["doi"]))
    for shard_dir in sorted((BENCH / "shards").glob("*")):
        for fname in ("shard_positives.json", "shard_negatives.json"):
            f = shard_dir / fname
            if not f.exists():
                continue
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            for r in (doc.get("positives") or doc.get("negatives") or []):
                if r.get("doi"):
                    out.add(sl.norm_doi(r["doi"]))
                if r.get("pos_doi"):
                    out.add(sl.norm_doi(r["pos_doi"]))
    return out


def title_tokens(t: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (t or "").lower()))


def arxiv_pdf_by_title(client, title: str) -> str | None:
    if not title:
        return None
    url = (
        "https://export.arxiv.org/api/query?max_results=4&sortBy=relevance"
        f"&search_query=ti:%22{quote(title[:180])}%22"
    )
    try:
        r = client.get(url, timeout=20.0)
        if r.status_code != 200:
            return None
        root = ET.fromstring(r.content)
    except Exception:
        return None
    tt = title_tokens(title)
    for entry in root.findall("a:entry", ARXIV_NS):
        et = (entry.findtext("a:title", "", ARXIV_NS) or "").strip()
        etoks = title_tokens(et)
        if not tt or not etoks:
            continue
        overlap = len(tt & etoks) / max(1, min(len(tt), len(etoks)))
        eid = (entry.findtext("a:id", "", ARXIV_NS) or "").strip()
        m = re.search(r"arxiv\.org/abs/([^\s]+)", eid)
        if overlap >= 0.75 and m:
            aid = re.sub(r"v\d+$", "", m.group(1))
            return f"https://arxiv.org/pdf/{aid}.pdf"
    return None


def inject_extra_locations(client, cand: dict, oa_work: dict | None) -> dict | None:
    """Add Unpaywall OA locations + arXiv title match into oa_work locations."""
    if oa_work is None:
        return oa_work
    oa_work = dict(oa_work)
    locs = list(oa_work.get("locations") or [])
    doi = cand["doi"]
    upw = sl.cached_get_json(
        client, f"https://api.unpaywall.org/v2/{doi}?email={sl.UNPAYWALL_EMAIL}", CACHE, retries=1
    )
    seen = {l.get("pdf_url") for l in locs}
    for loc in (upw or {}).get("oa_locations") or []:
        u = loc.get("url_for_pdf")
        if u and u not in seen:
            seen.add(u)
            locs.append({
                "pdf_url": u,
                "landing_page_url": loc.get("url"),
                "version": "acceptedVersion" if loc.get("host_type") == "repository" else "publishedVersion",
                "source": {"type": "repository" if loc.get("host_type") == "repository" else "journal"},
            })
    title = cand.get("rw_title") or (oa_work.get("title") or "")
    apdf = arxiv_pdf_by_title(client, title)
    if apdf and apdf not in seen:
        locs.insert(0, {
            "pdf_url": apdf,
            "landing_page_url": apdf.replace("/pdf/", "/abs/").removesuffix(".pdf"),
            "version": "submittedVersion",
            "source": {"type": "repository"},
        })
    oa_work["locations"] = locs
    return oa_work


def openalex_discover(client, modality: str, excluded: set[str], limit: int = 60) -> list[dict]:
    found: dict[str, dict] = {}
    sel = ("id,doi,title,publication_year,authorships,primary_topic,open_access,"
           "locations,ids,is_retracted,primary_location")
    for term in SEARCH_TERMS.get(modality, []):
        url = str(sl.httpx.URL("https://api.openalex.org/works", params={
            "filter": "is_retracted:true,type:article,open_access.is_oa:true,publication_year:2016-2026",
            "search": term, "per-page": 25, "sort": "cited_by_count:desc",
            "select": sel, "mailto": sl.OPENALEX_MAILTO,
        }))
        data = sl.cached_get_json(client, url, CACHE)
        for w in (data or {}).get("results") or []:
            doi = sl.norm_doi(w.get("doi"))
            if not doi or doi in excluded or doi in found:
                continue
            blob = f"{w.get('title') or ''}".lower()
            topics = ((w.get("primary_topic") or {}).get("display_name") or "").lower()
            if not any(k in blob or k in topics for k in CS_KEYWORDS):
                continue
            if not sl.ranked_pdf_urls(doi, w):
                continue
            found[doi] = {
                "doi": doi,
                "shard": SHARD,
                "domain": "cs_ai_eng",
                "modality": modality,
                "provisional_fraud_method_id": None,
                "rw_primary_token": None,
                "rw_reason_all": None,
                "rw_notes": f"supplement_phaseB_openalex_search:{term}",
                "rw_urls": None,
                "rw_retraction_date": None,
                "rw_title": w.get("title") or "",
                "_oa_work": w,
                "_basis": f"openalex_retracted_search:{term}",
            }
            if len(found) >= limit:
                return list(found.values())
        time.sleep(0.3)
    return list(found.values())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--discover-only", action="store_true")
    ap.add_argument("--max-pool-tries", type=int, default=80)
    ap.add_argument("--max-new-tries", type=int, default=40)
    ap.add_argument("--skip-pool-retry", action="store_true", help="Skip Phase A (proven all-fail in first run); go straight to Phase B")
    args = ap.parse_args()

    if not (SDir / "shard_funnel.json").exists() and not args.discover_only:
        print("REFUSE: shard_funnel.json missing -> engine may still be running. Use --discover-only meanwhile.", file=sys.stderr)
        return 2

    pos_path = SDir / "shard_positives.json"
    neg_path = SDir / "shard_negatives.json"
    pos_doc = json.loads(pos_path.read_text(encoding="utf-8"))
    neg_doc = json.loads(neg_path.read_text(encoding="utf-8")) if neg_path.exists() else {"negatives": []}
    positives: dict[str, dict] = {p["doi"]: p for p in pos_doc.get("positives") or []}
    negatives: dict[str, dict] = {n["pos_doi"]: n for n in neg_doc.get("negatives") or []}
    counts = collections.Counter(p["modality"] for p in positives.values())
    deficits = {m: QUOTAS[m] - counts.get(m, 0) for m in QUOTAS}
    deficits = {m: d for m, d in deficits.items() if d > 0}
    print(f"counts={dict(counts)} deficits={deficits} pos={len(positives)} neg={len(negatives)}", flush=True)
    if not deficits:
        print("No deficits; nothing to supplement.")
        return 0

    excluded = excluded_dois()
    # This shard's own pool DOIs are retry-eligible (Phase A), so keep them out of the *new-DOI* exclusion only.
    pool = json.loads((BENCH / "shard_pools" / f"{SHARD}_pool.json").read_text(encoding="utf-8"))
    own_pool = {sl.norm_doi(c["doi"]) for c in pool.get("candidates") or []}
    new_excluded = excluded - own_pool

    engine = load_engine() if not args.discover_only else None

    with sl.make_client(20.0) as client:
        # ---- Discovery lists (Phase A pool / Phase B new) ----
        phase_a: dict[str, list[dict]] = {}
        for mod in deficits:
            phase_a[mod] = [
                c for c in pool.get("candidates") or []
                if c["modality"] == mod and sl.norm_doi(c["doi"]) not in {sl.norm_doi(d) for d in positives}
            ]
        phase_b: dict[str, list[dict]] = {}
        for mod in deficits:
            phase_b[mod] = openalex_discover(client, mod, new_excluded | {sl.norm_doi(d) for d in positives})
            # OpenAlex batch works are needed for Phase A acquisition; fetch lazily below.
            print(f"discover mod={mod} phaseA_pool={len(phase_a[mod])} phaseB_new={len(phase_b[mod])}", flush=True)
            for c in phase_b[mod][:10]:
                print(f"  B {c['doi']} {c['_basis']} {c['rw_title'][:90]}", flush=True)

    if args.discover_only:
        print("DISCOVER-ONLY done; no acquisition, no manifest changes.")
        return 0

    pos_dir, neg_dir, comp_dir = SDir / "pos_pdfs", SDir / "neg_pdfs", SDir / "companions"
    used_dois = {sl.norm_doi(d) for d in positives} | {sl.norm_doi(n["doi"]) for n in negatives.values()}
    used_shas = {p["pdf_sha256"] for p in positives.values() if p.get("pdf_sha256")} | {
        n["pdf_sha256"] for n in negatives.values() if n.get("pdf_sha256")
    }
    added: list[dict] = []
    failed_log: list[dict] = []

    def try_acquire(cand: dict, oa_work, phase: str) -> bool:
        mod = cand["modality"]
        oa_work = inject_extra_locations(_client[0], cand, oa_work)
        res = engine.acquire_one_positive(cand, oa_work, pos_dir, comp_dir, CACHE.parent, True)
        if not res.get("clean"):
            failed_log.append({"doi": cand["doi"], "modality": mod, "phase": phase, "reason": "acquire_failed",
                               "attempts": res.get("attempts")})
            print(f"FAIL acquire {cand['doi']} ({phase})", flush=True)
            return False
        if res["pdf_sha256"] in used_shas or sl.norm_doi(res["doi"]) in used_dois:
            Path(res["pdf_path"]).unlink(missing_ok=True)
            failed_log.append({"doi": cand["doi"], "modality": mod, "phase": phase, "reason": "dup_doi_or_sha"})
            return False
        nrec = engine.pair_one_negative(res, neg_dir, CACHE.parent, used_dois, used_shas)
        if not nrec:
            Path(res["pdf_path"]).unlink(missing_ok=True)
            failed_log.append({"doi": cand["doi"], "modality": mod, "phase": phase, "reason": "negative_pairing_failed"})
            print(f"FAIL pairing {cand['doi']} ({phase}); positive discarded", flush=True)
            return False
        res["supplement_phase"] = phase
        res["supplement_basis"] = cand.get("_basis") or cand.get("rw_primary_token")
        positives[res["doi"]] = res
        negatives[res["doi"]] = nrec
        used_dois.add(sl.norm_doi(res["doi"])); used_dois.add(sl.norm_doi(nrec["doi"]))
        used_shas.add(res["pdf_sha256"]); used_shas.add(nrec["pdf_sha256"])
        added.append({"doi": res["doi"], "modality": mod, "phase": phase,
                      "source_url": res.get("source_url"), "neg_doi": nrec["doi"]})
        print(f"ADDED {res['doi']} mod={mod} phase={phase} neg={nrec['doi']}", flush=True)
        return True

    _client = [None]
    with sl.make_client(20.0) as client:
        _client[0] = client
        for mod, need in list(deficits.items()):
            got = 0
            # Phase A: pool retry (batched OpenAlex lookup, then enhanced acquire)
            tries = 0
            queue = list(phase_a[mod])
            while got < need and tries < args.max_pool_tries and not args.skip_pool_retry and queue:
                batch = queue[:50]; queue = queue[50:]
                oa_map = sl.openalex_batch_by_dois(client, [c["doi"] for c in batch], CACHE.parent)
                for c in batch:
                    if got >= need or tries >= args.max_pool_tries:
                        break
                    tries += 1
                    cand = dict(c); cand["_basis"] = "pool_retry_arxiv_unpaywall_enhanced"
                    if try_acquire(cand, oa_map.get(c["doi"]), "A_pool_retry"):
                        got += 1
            # Phase B: new DOIs
            tries_b = 0
            for c in phase_b[mod]:
                if got >= need or tries_b >= args.max_new_tries:
                    break
                if sl.norm_doi(c["doi"]) in used_dois:
                    continue
                tries_b += 1
                cand = dict(c)
                if try_acquire(cand, cand.get("_oa_work"), "B_openalex_new"):
                    got += 1
            deficits[mod] = need - got
            print(f"mod={mod} filled {got}/{need}", flush=True)

    remaining_deficits = {m: d for m, d in deficits.items() if d > 0}
    trimmed: list[dict] = []
    if not remaining_deficits:
        # Trim excess over quota (latest manifest entries first) to restore exact composition.
        order = list(positives.keys())
        for mod, q in QUOTAS.items():
            excess = sum(1 for p in positives.values() if p["modality"] == mod) - q
            if excess <= 0:
                continue
            victims = [d for d in reversed(order) if positives[d]["modality"] == mod
                       and positives[d].get("acquisition_method") != "pilot_50_seed"][:excess]
            for d in victims:
                rec = positives.pop(d)
                Path(rec["pdf_path"]).unlink(missing_ok=True)
                nrec = negatives.pop(d, None)
                if nrec:
                    Path(nrec["pdf_path"]).unlink(missing_ok=True)
                trimmed.append({"doi": d, "modality": mod, "reason": "excess_over_quota_after_supplement",
                                "neg_doi": (nrec or {}).get("doi")})
                print(f"TRIMMED excess {d} mod={mod}", flush=True)
    else:
        print(f"WARNING deficits remain {remaining_deficits}; no trimming performed.", flush=True)

    # Persist manifests + funnel supplement section
    counts_after = collections.Counter(p["modality"] for p in positives.values())
    pos_doc["positives"] = list(positives.values())
    pos_doc["achieved_by_modality"] = dict(counts_after)
    neg_doc["negatives"] = list(negatives.values())
    neg_doc["paired_count"] = len(negatives)
    neg_doc["positive_count"] = len(positives)
    for path, doc in ((pos_path, pos_doc), (neg_path, neg_doc)):
        tmp = path.with_suffix(path.suffix + ".tmp05")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    funnel_path = SDir / "shard_funnel.json"
    funnel = json.loads(funnel_path.read_text(encoding="utf-8")) if funnel_path.exists() else {}
    funnel["achieved_pos"] = len(positives)
    funnel["achieved_neg"] = len(negatives)
    funnel["achieved_by_modality"] = dict(counts_after)
    funnel["supplement"] = {
        "added": added,
        "trimmed": trimmed,
        "remaining_deficits": remaining_deficits,
        "failed": failed_log[:200],
        "failed_count": len(failed_log),
    }
    funnel["watermark_stripped_count"] = sum(1 for p in positives.values() if p.get("watermark_stripped"))
    funnel["with_companions_count"] = sum(1 for p in positives.values() if p.get("companion_files"))
    funnel["achieved_by_method"] = dict(collections.Counter(p.get("acquisition_method") for p in positives.values()))
    tmp = funnel_path.with_suffix(".json.tmp05")
    tmp.write_text(json.dumps(funnel, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(funnel_path)
    log_path = SDir / "scripts" / "supplement_log.json"
    log_path.write_text(json.dumps(funnel["supplement"], ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"DONE pos={len(positives)} neg={len(negatives)} by_mod={dict(counts_after)} added={len(added)} trimmed={len(trimmed)} remaining={remaining_deficits}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
