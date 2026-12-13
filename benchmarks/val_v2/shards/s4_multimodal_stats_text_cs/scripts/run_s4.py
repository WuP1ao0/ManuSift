"""Build val_v2 Shard S4: multimodal stats/text & CS/social paired harvest (non-Excel).

18 retracted positives + 18 paired hard negatives, cohort=multimodal_non_excel.
NEITHER side attaches companion Excel files (has_tabular_companion=False on all 36).
Uses only val_v2_lib.make_client() (proxy-safe) and public OA APIs/pages.
Does NOT run manusift-core / backend screening (benchmark stays virgin).
"""
from __future__ import annotations

import collections
import json
import re
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

SHARD_DIR = Path(__file__).resolve().parents[1]
ROOT = Path(r"D:\ManuSift")
VAL_V2 = ROOT / "benchmarks" / "val_v2"
sys.path.insert(0, str(VAL_V2 / "scripts"))
import val_v2_lib as lib  # noqa: E402

POOL_PATH = VAL_V2 / "pools" / "s4_multimodal_stats_text_cs_pool.json"
POS_DIR = SHARD_DIR / "pos_pdfs"
NEG_DIR = SHARD_DIR / "neg_pdfs"
CACHE_DIR = SHARD_DIR / "cache"
TMP_DIR = SHARD_DIR / "_tmp"
SCRIPTS_DIR = SHARD_DIR / "scripts"

SHARD_ID = "s4_multimodal_stats_text_cs"
COHORT = "multimodal_non_excel"
TARGET_PAIRS = 18
MODALITY_TARGETS = {"stats_inconsistency": 8, "text_papermill": 6, "citation_metadata": 4}
DOMAIN_MIN = {"psych_econ_social": 5, "cs_ai_eng": 4}
MAX_JOURNAL = 6  # floor(0.35*18)=6

LOCK = threading.Lock()


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def clean_title(t: str | None) -> str:
    t = (t or "").strip()
    t = re.sub(r"^\s*\[?RETRACTED\]?\s*[:\-]\s*", "", t, flags=re.I)
    t = re.sub(r"^\s*WITHDRAWN\s*[:\-]\s*", "", t, flags=re.I)
    return t.strip()


def oa_journal_year(oa: dict) -> tuple[str, str, int]:
    pl = oa.get("primary_location") or {}
    src = pl.get("source") or {}
    return (src.get("display_name") or "", src.get("id") or "",
            int(oa.get("publication_year") or 0))


def has_oa_pdf(oa: dict) -> bool:
    if any(loc.get("pdf_url") for loc in (oa.get("locations") or [])):
        return True
    if ((oa.get("open_access") or {}).get("oa_url") or "").lower().endswith(".pdf"):
        return True
    return False


def build_candidates(pool: dict, oa_by_doi: dict, excl: dict, funnel: dict) -> list[dict]:
    cands: list[dict] = []
    for c in pool["candidates"]:
        doi = lib.norm_doi(c["doi"])
        if doi in excl["dois"]:
            funnel["excluded_doi"] = funnel.get("excluded_doi", 0) + 1
            continue
        oa = oa_by_doi.get(doi)
        if not oa:
            funnel["no_openalex"] = funnel.get("no_openalex", 0) + 1
            continue
        authors = lib.extract_authors_from_oa(oa)
        if lib.overlaps_excluded_authors(authors, excl):
            funnel["excluded_author_overlap"] = funnel.get("excluded_author_overlap", 0) + 1
            continue
        jname, jsrc, jyear = oa_journal_year(oa)
        topic = oa.get("primary_topic") or {}
        cands.append({
            **c,
            "doi": doi,
            "oa": oa,
            "authors": authors,
            "oa_is_retracted": bool(oa.get("is_retracted")),
            "journal_name": jname or c.get("journal") or "",
            "journal_source_id": jsrc,
            "year_oa": jyear or int(c.get("year") or 0),
            "primary_topic_id": topic.get("id") or "",
            "primary_topic": topic.get("display_name") or "",
            "pmcid": ((oa.get("ids") or {}).get("pmcid") or ""),
            "has_pdf_loc": has_oa_pdf(oa),
        })
    return cands


def score_candidate(cnd: dict, modality_counts: dict, domain_counts: dict,
                    journal_counts: dict) -> float:
    mod = cnd["modality"]
    if modality_counts[mod] >= MODALITY_TARGETS[mod]:
        return -1e9
    jkey = (cnd["journal_name"] or cnd["journal"]).strip().lower()
    jcount = journal_counts.get(jkey, 0)
    if jcount >= MAX_JOURNAL:
        return -1e9
    score = {"stats_inconsistency": 30.0, "text_papermill": 15.0,
             "citation_metadata": 5.0}[mod]
    dom = cnd["domain"]
    remaining_slots = TARGET_PAIRS - sum(modality_counts.values())
    psych_need = max(0, DOMAIN_MIN["psych_econ_social"] - domain_counts["psych_econ_social"])
    cs_need = max(0, DOMAIN_MIN["cs_ai_eng"] - domain_counts["cs_ai_eng"])
    if dom == "psych_econ_social" and psych_need:
        score += 28.0 + (10.0 if mod == "stats_inconsistency" else 0.0)
    elif dom == "cs_ai_eng" and cs_need:
        score += 22.0 + (6.0 if mod == "stats_inconsistency" else 0.0)
    elif dom in ("clinical_epi", "biomedical_life"):
        score += 4.0
    # Urgency: as slots run out, only deficit domains should win.
    if remaining_slots <= (psych_need + cs_need) + 2:
        if not ((dom == "psych_econ_social" and psych_need) or (dom == "cs_ai_eng" and cs_need)):
            score -= 35.0
    if dom == "chem_materials":
        score -= 35.0  # last-resort only; spec aims rest = clinical/biomedical
    if mod == "stats_inconsistency" and dom in ("psych_econ_social", "clinical_epi"):
        score += 10.0  # structured tables likely -> GRIM/GRIMMER testable
    score += {0: 10.0, 1: 6.0, 2: 2.0, 3: -4.0, 4: -10.0, 5: -20.0}.get(jcount, -20.0)
    prefix = cnd.get("prefix") or cnd["doi"].split("/")[0]
    score += {"10.1371": 12.0, "10.3389": 10.0, "10.3390": 10.0,
              "10.7759": 8.0, "10.1007": 2.0}.get(prefix, 4.0)
    if cnd["oa_is_retracted"]:
        score += 15.0
    if cnd["has_pdf_loc"]:
        score += 8.0
    if cnd["pmcid"]:
        score += 4.0
    yr = cnd["year_oa"]
    if 2020 <= yr <= 2024:
        score += 6.0
    elif yr in (2019, 2025):
        score += 3.0
    elif yr > 0:
        score -= 5.0
    return score


def attempt_pos(cnd: dict, excl_shas: set[str]) -> dict | None:
    """Acquire+clean pos PDF in its own thread-local client/tmp dir."""
    doi = cnd["doi"]
    tag = lib.short_hash(doi)
    out_pdf = POS_DIR / f"{tag}.pdf"
    tmp_dir = TMP_DIR / f"pos_{tag}"
    client = lib.make_client()
    try:
        title = clean_title(cnd["oa"].get("title") or cnd["title"])
        info = lib.acquire_clean_pdf(
            client, doi, cnd["oa"], out_pdf, tmp_dir,
            expected_title=title, allow_strip=True, excl_shas=excl_shas,
        )
        return info
    finally:
        client.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def pair_record(pair_id: str, pos: dict, neg: dict) -> dict:
    return {
        "pair_id": pair_id,
        "pos_doi": pos["doi"],
        "neg_doi": neg["doi"],
        "cohort": COHORT,
        "shard": SHARD_ID,
        "domain": pos["domain"],
        "modality": pos["modality"],
        "match_tier": neg.get("match_tier"),
        "pos_title": pos["title"],
        "neg_title": neg["title"],
        "pos_journal": pos["journal"],
        "neg_journal": neg["journal"],
        "pos_year": pos["year"],
        "neg_year": neg["year"],
        "year_diff": abs(int(pos["year"]) - int(neg["year"])),
        "has_tabular_companion": False,
        "companion_files": [],
        "pos_has_tabular_companion": False,
        "neg_has_tabular_companion": False,
    }


def write_outputs(positives: list, negatives: list, pairs: list) -> None:
    save_json(SHARD_DIR / "shard_positives.json", positives)
    save_json(SHARD_DIR / "shard_negatives.json", negatives)
    save_json(SHARD_DIR / "shard_pairs.json", pairs)


def write_checkpoint(positives: list, negatives: list, pairs: list, funnel: dict) -> None:
    save_json(CACHE_DIR / "checkpoint.json", {
        "positives": positives, "negatives": negatives, "pairs": pairs,
        "funnel": funnel, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    })
    write_outputs(positives, negatives, pairs)


def main() -> int:
    for d in (POS_DIR, NEG_DIR, CACHE_DIR, TMP_DIR, SCRIPTS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    pool = json.loads(POOL_PATH.read_text(encoding="utf-8"))
    excl = lib.load_exclusion_sets()
    funnel: dict = collections.Counter()
    funnel["pool_total"] = len(pool["candidates"])
    attempts: list[dict] = []

    positives: list[dict] = []
    negatives: list[dict] = []
    pairs: list[dict] = []
    ckpt = CACHE_DIR / "checkpoint.json"
    if ckpt.exists():
        try:
            data = json.loads(ckpt.read_text(encoding="utf-8"))
            positives, negatives, pairs = data["positives"], data["negatives"], data["pairs"]
            funnel.update({k: v for k, v in data.get("funnel_counts", {}).items()})
            attempts = data.get("attempts", [])
            print(f"[resume] loaded checkpoint: {len(pairs)} pairs", flush=True)
        except Exception as e:
            print(f"[resume] checkpoint unreadable ({e}); starting fresh", flush=True)
            positives, negatives, pairs, attempts = [], [], [], []

    used_dois: set[str] = set()
    used_shas: set[str] = set(excl["shas"])
    for r in positives + negatives:
        used_dois.add(lib.norm_doi(r["doi"]))
        if r.get("pdf_sha256"):
            used_shas.add(r["pdf_sha256"])
    attempted_dois: set[str] = {lib.norm_doi(a["doi"]) for a in attempts}

    # ---- Batch OpenAlex for all non-excluded pool DOIs (ThreadPoolExecutor x8) ----
    pool_dois = [lib.norm_doi(c["doi"]) for c in pool["candidates"]
                 if lib.norm_doi(c["doi"]) not in excl["dois"]]
    oa_by_doi: dict[str, dict] = {}
    chunks = [pool_dois[i:i + 50] for i in range(0, len(pool_dois), 50)]

    def fetch_chunk(chunk):
        cl = lib.make_client()
        try:
            return lib.openalex_batch_by_dois(cl, chunk, CACHE_DIR / "openalex")
        finally:
            cl.close()

    with ThreadPoolExecutor(max_workers=8) as ex:
        for fut in as_completed([ex.submit(fetch_chunk, ch) for ch in chunks]):
            try:
                oa_by_doi.update(fut.result())
            except Exception as e:
                print(f"[oa] chunk failed: {type(e).__name__}: {e}", flush=True)
    print(f"[oa] fetched {len(oa_by_doi)} works for {len(pool_dois)} DOIs", flush=True)

    fdict: dict = {}
    cands = build_candidates(pool, oa_by_doi, excl, fdict)  # type: ignore[arg-type]
    for _k, _v in fdict.items():
        funnel[_k] = funnel.get(_k, 0) + _v
    funnel["eligible_candidates"] = len(cands)
    funnel["eligible_oa_retracted"] = sum(1 for c in cands if c["oa_is_retracted"])
    print(f"[filter] eligible={len(cands)} oa_retracted={funnel['eligible_oa_retracted']}",
          flush=True)

    client = lib.make_client()
    try:
        while len(pairs) < TARGET_PAIRS:
            modality_counts = collections.Counter(p["modality"] for p in positives)
            domain_counts = collections.Counter(p["domain"] for p in positives)
            journal_counts = collections.Counter(
                (p["journal"] or "").strip().lower() for p in positives)

            # Prefer OA-retracted candidates; fall back to RW-pool-only if exhausted.
            pool_cands = [c for c in cands if c["doi"] not in attempted_dois
                          and c["doi"] not in used_dois]
            primary = [c for c in pool_cands if c["oa_is_retracted"]]
            use_pool = primary if primary else pool_cands
            scored = []
            for c in use_pool:
                s = score_candidate(c, modality_counts, domain_counts, journal_counts)
                if s > -1e8:
                    scored.append((s, -int(lib.short_hash(c["doi"])[:6], 16) % 100000, c))
            if not scored:
                print("[stop] no eligible candidates remain", flush=True)
                break
            scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
            wave = [c for _, _, c in scored[:8]]

            # ---- Parallel pos-PDF acquisition for the wave (max_workers=8) ----
            wave_results: dict[str, dict | None] = {}
            with ThreadPoolExecutor(max_workers=8) as ex:
                fut_map = {ex.submit(attempt_pos, c, set(used_shas)): c["doi"] for c in wave}
                for fut in as_completed(fut_map):
                    doi = fut_map[fut]
                    try:
                        wave_results[doi] = fut.result()
                    except Exception as e:
                        wave_results[doi] = None
                        print(f"[pos] {doi} error {type(e).__name__}", flush=True)

            # ---- Commit wave successes in priority order, pairing each ----
            for cnd in wave:
                if len(pairs) >= TARGET_PAIRS:
                    break
                doi = cnd["doi"]
                attempted_dois.add(doi)
                info = wave_results.get(doi)
                # Re-check quotas/caps (may have filled earlier in this wave)
                mc = collections.Counter(p["modality"] for p in positives)
                jc = collections.Counter((p["journal"] or "").strip().lower() for p in positives)
                jkey = cnd["journal_name"].strip().lower()
                if mc[cnd["modality"]] >= MODALITY_TARGETS[cnd["modality"]] or jc[jkey] >= MAX_JOURNAL:
                    if info:
                        Path(info["pdf_path"]).unlink(missing_ok=True)
                    attempts.append({"doi": doi, "stage": "quota_or_journal_cap", "committed": False})
                    funnel["quota_or_cap_skip"] += 1
                    continue
                if not info:
                    attempts.append({"doi": doi, "stage": "pos_pdf_fail", "committed": False,
                                     "modality": cnd["modality"], "domain": cnd["domain"]})
                    funnel["pos_pdf_fail"] += 1
                    print(f"[pos-fail] {doi} {cnd['modality']}/{cnd['domain']}", flush=True)
                    continue
                # Global pos-neg author disjointness (strict) + sha/doi dup checks
                sha = info["pdf_sha256"]
                if sha in used_shas or doi in used_dois:
                    Path(info["pdf_path"]).unlink(missing_ok=True)
                    attempts.append({"doi": doi, "stage": "dup_sha_or_doi", "committed": False})
                    funnel["dup_skip"] += 1
                    continue
                all_neg_authors = [a for n in negatives for a in (n.get("authors") or [])]
                if lib.overlaps_author_list(cnd["authors"], all_neg_authors):
                    Path(info["pdf_path"]).unlink(missing_ok=True)
                    attempts.append({"doi": doi, "stage": "author_overlap_neg", "committed": False})
                    funnel["pos_neg_author_overlap_skip"] += 1
                    continue

                pair_id = f"S4_P{len(pairs) + 1:03d}"
                pos_rec = {
                    "pair_id": pair_id,
                    "doi": doi,
                    "label": "positive",
                    "cohort": COHORT,
                    "shard": SHARD_ID,
                    "domain": cnd["domain"],
                    "modality": cnd["modality"],
                    "title": clean_title(cnd["oa"].get("title") or cnd["title"]),
                    "journal": cnd["journal_name"],
                    "journal_source_id": cnd["journal_source_id"],
                    "primary_topic_id": cnd["primary_topic_id"],
                    "primary_topic": cnd["primary_topic"],
                    "publisher": cnd.get("publisher") or "",
                    "year": cnd["year_oa"],
                    "pmcid": cnd["pmcid"] or None,
                    "authors": cnd["authors"],
                    "has_tabular_companion": False,
                    "companion_files": [],
                    "rw_reasons": cnd.get("rw_reasons") or [],
                    "rw_notice_doi": cnd.get("rw_notice_doi") or "",
                    "rw_record_id": cnd.get("rw_record_id") or "",
                    "oa_is_retracted": cnd["oa_is_retracted"],
                    **info,
                }
                pos_rec["pdf_path"] = str(Path(info["pdf_path"]))

                # ---- Paired hard negative: Tier1 same-journal +-1/+-2, Tier2 topic ----
                neg_rec = None
                tried_neg_dois: set[str] = set()
                for _retry in range(6):
                    neg_rec = lib.find_paired_hard_negative(
                        client, pos_rec, require_tabular=False, excl=excl,
                        used_dois=used_dois | tried_neg_dois | {doi},
                        used_shas=used_shas | {sha},
                        neg_pdf_dir=NEG_DIR,
                        neg_comp_dir=TMP_DIR / "neg_companions",
                        cache_dir=CACHE_DIR / "openalex",
                        tmp_dir=TMP_DIR / "neg_tmp",
                    )
                    if not neg_rec:
                        break
                    # Strict global pos-neg disjointness: vs ALL committed positives.
                    all_pos_authors = [a for p in positives for a in (p.get("authors") or [])] + cnd["authors"]
                    if lib.overlaps_author_list(neg_rec.get("authors") or [], all_pos_authors):
                        tried_neg_dois.add(neg_rec["doi"])
                        Path(neg_rec["pdf_path"]).unlink(missing_ok=True)
                        funnel["neg_author_overlap_reject"] += 1
                        neg_rec = None
                        continue
                    break
                if not neg_rec:
                    # Keep pos PDF out of pos_pdfs (no orphans): park in _tmp reserve.
                    reserve_dir = TMP_DIR / "reserve_pos"
                    reserve_dir.mkdir(parents=True, exist_ok=True)
                    reserve_path = reserve_dir / Path(info["pdf_path"]).name
                    shutil.copy2(info["pdf_path"], reserve_path)
                    Path(info["pdf_path"]).unlink(missing_ok=True)
                    attempts.append({"doi": doi, "stage": "neg_pair_fail", "committed": False,
                                     "modality": cnd["modality"], "domain": cnd["domain"]})
                    funnel["neg_pair_fail"] += 1
                    print(f"[neg-fail] pos={doi} reserved in _tmp", flush=True)
                    continue

                neg_rec["pair_id"] = pair_id
                neg_rec["label"] = "negative"
                neg_rec["has_tabular_companion"] = False
                neg_rec["companion_files"] = []
                positives.append(pos_rec)
                negatives.append(neg_rec)
                pairs.append(pair_record(pair_id, pos_rec, neg_rec))
                used_dois.add(doi); used_dois.add(neg_rec["doi"])
                used_shas.add(sha)
                if neg_rec.get("pdf_sha256"):
                    used_shas.add(neg_rec["pdf_sha256"])
                attempts.append({"doi": doi, "stage": "committed", "pair_id": pair_id,
                                 "neg_doi": neg_rec["doi"], "match_tier": neg_rec.get("match_tier"),
                                 "modality": cnd["modality"], "domain": cnd["domain"]})
                funnel["pairs_committed"] = len(pairs)
                print(f"[pair {len(pairs)}/18] {pair_id} pos={doi} ({cnd['modality']}/{cnd['domain']}) "
                      f"neg={neg_rec['doi']} tier={neg_rec.get('match_tier')}", flush=True)
                if len(pairs) % 5 == 0:
                    save_json(CACHE_DIR / "checkpoint.json", {
                        "positives": positives, "negatives": negatives, "pairs": pairs,
                        "funnel_counts": dict(funnel), "attempts": attempts,
                        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
                    write_outputs(positives, negatives, pairs)
                    print(f"[checkpoint] saved at {len(pairs)} pairs", flush=True)
    finally:
        client.close()

    # ---- Final outputs (only meaningful if target met; still write what we have) ----
    write_outputs(positives, negatives, pairs)
    modality_counts = dict(collections.Counter(p["modality"] for p in positives))
    domain_counts = dict(collections.Counter(p["domain"] for p in positives))
    journal_counts = dict(collections.Counter(p["journal"] for p in positives))
    funnel_obj = {
        "shard": SHARD_ID, "cohort": COHORT,
        "pool_total": int(funnel["pool_total"]),
        "counts": dict(funnel),
        "modality_targets": MODALITY_TARGETS,
        "modality_achieved": modality_counts,
        "domain_min_targets": DOMAIN_MIN,
        "domain_achieved": domain_counts,
        "journal_achieved": journal_counts,
        "pairs_committed": len(pairs),
        "attempts": attempts,
    }
    save_json(SHARD_DIR / "shard_funnel.json", funnel_obj)
    save_json(CACHE_DIR / "checkpoint.json", {
        "positives": positives, "negatives": negatives, "pairs": pairs,
        "funnel_counts": dict(funnel), "attempts": attempts,
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S")})

    tiers = dict(collections.Counter(str(n.get("match_tier")) for n in negatives))
    stripped = sum(1 for p in positives if p.get("watermark_stripped"))
    audit = {
        "shard": SHARD_ID, "cohort": COHORT, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "positives": len(positives), "negatives": len(negatives), "pairs": len(pairs),
        "modality_achieved": modality_counts, "domain_achieved": domain_counts,
        "journal_achieved": journal_counts, "match_tiers": tiers,
        "positives_watermark_stripped": stripped,
        "positives_natural_clean": len(positives) - stripped,
        "all_has_tabular_companion_false": all(
            r.get("has_tabular_companion") is False and r.get("companion_files") == []
            for r in positives + negatives),
        "note": "Run scripts/verify_s4.py for independent audit; this file is overwritten by it.",
    }
    save_json(SHARD_DIR / "shard_audit.json", audit)

    lines = [
        f"# Shard S4 Report — {SHARD_ID}", "",
        f"- Cohort: `{COHORT}` (non-Excel paired symmetry: no companion Excel on either side)",
        f"- Pairs: **{len(pairs)}/18** positives + negatives",
        f"- Modality targets {MODALITY_TARGETS} -> achieved {modality_counts}",
        f"- Domain achieved {domain_counts} (mins {DOMAIN_MIN})",
        f"- Journal counts {journal_counts} (cap <=6 = 35% of 18)",
        f"- Match tiers {tiers}; positives watermark-stripped {stripped}, natural {len(positives)-stripped}",
        f"- Funnel counters: {dict(funnel)}", "",
        "| pair_id | pos_doi | neg_doi | modality | domain | tier | pos_year | neg_year |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for p in pairs:
        lines.append(f"| {p['pair_id']} | {p['pos_doi']} | {p['neg_doi']} | {p['modality']} | {p['domain']} | {p.get('match_tier')} | {p['pos_year']} | {p['neg_year']} |")
    lines += ["", "Virgin benchmark: manusift-core/backend screening was NOT run on val_v2.", ""]
    (SHARD_DIR / "shard_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[done] pairs={len(pairs)} modality={modality_counts} domain={domain_counts}", flush=True)
    return 0 if len(pairs) == TARGET_PAIRS else 2


if __name__ == "__main__":
    raise SystemExit(main())
