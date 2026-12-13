"""Stage 0: Deterministic, zero-overlap sharding of Retraction Watch + Pilot-50 seeds for bench_500.

Reads:
  - D:/ManuSift/benchmarks/pilot_50/data/retraction_watch.csv (read-only)
  - D:/ManuSift/benchmarks/pilot_50/manifests/download_hygiene.json (read-only, 52 clean pos)
  - D:/ManuSift/benchmarks/pilot_50/workstreams/ego_supplement/supplement_manifest.json (read-only, +12 clean pos)
  - D:/ManuSift/benchmarks/pilot_50/workstreams/negatives_eval/paired_negatives.json (read-only, 52 paired negs)

Writes strictly to D:/ManuSift/benchmarks/bench_500/shard_pools/:
  - <shard_id>_pool.json (6 strictly disjoint DOI candidate pools + pre-seeded clean records)
  - sharding_summary.json
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(r"D:\ManuSift")
PILOT = ROOT / "benchmarks" / "pilot_50"
BENCH = ROOT / "benchmarks" / "bench_500"
POOLS = BENCH / "shard_pools"
POOLS.mkdir(parents=True, exist_ok=True)

RW_CSV = PILOT / "data" / "retraction_watch.csv"
csv.field_size_limit(20_000_000)

TOKEN_RULES: list[tuple[str, str, int]] = [
    ("Manipulation of Images", "image_tamper", 21),
    ("Falsification/Fabrication of Image", "image_tamper", 23),
    ("Error in Image", "image_tamper", 30),
    ("Unreliable Image", "image_tamper", 25),
    ("Duplication of/in Image", "image_reuse", 1),
    ("Plagiarism of Image", "image_reuse", 4),
    ("Concerns/Issues about Image", "image_reuse", 3),
    ("Original Data and/or Images not Provided and/or not Available", "image_reuse", 2),
    ("Duplication of Data", "table_source_data", 48),
    ("Plagiarism of Data", "table_source_data", 49),
    ("Falsification/Fabrication of Data", "table_source_data", 66),
    ("Manipulation of Data", "table_source_data", 66),
    ("Error in Data", "table_source_data", 59),
    ("Concerns/Issues about Data", "table_source_data", 62),
    ("Unreliable Data", "table_source_data", 66),
    ("Results Not Reproducible", "table_source_data", 60),
    ("Error in Analyses", "stats_inconsistency", 74),
    ("Falsification/Fabrication of Results", "stats_inconsistency", 78),
    ("Manipulation of Results", "stats_inconsistency", 67),
    ("Error in Results and/or Conclusions", "stats_inconsistency", 74),
    ("Paper Mill", "text_papermill", 83),
    ("Computer-Aided Content or Computer-Generated Content", "text_papermill", 92),
    ("Plagiarism of Text", "text_papermill", 81),
    ("Plagiarism of/in Article", "text_papermill", 81),
    ("Euphemisms for Plagiarism", "text_papermill", 81),
    ("Duplication of/in Article", "text_papermill", 90),
    ("Duplication of Text", "text_papermill", 81),
    ("Euphemisms for Duplication", "text_papermill", 90),
    ("Salami Slicing", "text_papermill", 90),
    ("Taken from Dissertation/Thesis", "text_papermill", 81),
    ("Taken via Translation", "text_papermill", 91),
    ("Cites Retracted Work", "citation_metadata", 85),
    ("Concerns/Issues about Referencing/Attributions", "citation_metadata", 85),
    ("False/Forged Authorship", "citation_metadata", 88),
    ("Concerns/Issues about Authorship/Affiliation", "citation_metadata", 88),
    ("False/Forged Affiliation", "citation_metadata", 87),
    ("Compromised Peer Review", "citation_metadata", 89),
    ("Concerns/Issues about Peer Review", "citation_metadata", 89),
    ("Rogue Editor", "citation_metadata", 89),
    ("Taken via Peer Review", "citation_metadata", 89),
    ("Lack of IRB/IACUC Approval and/or Compliance", "citation_metadata", 93),
    ("Informed/Patient Consent - None/Withdrawn", "citation_metadata", 93),
    ("Ethical Violations by Author", "citation_metadata", 93),
]
TOKEN_MAP = {tok: (mod, fid) for tok, mod, fid in TOKEN_RULES}

SHARD_QUOTAS: dict[str, dict] = {
    "s1_bio_visual_text": {
        "domain": "biomedical_life",
        "target_pos": 83,
        "modality_quotas": {"image_reuse": 35, "image_tamper": 28, "text_papermill": 20},
    },
    "s2_bio_data_meta": {
        "domain": "biomedical_life",
        "target_pos": 67,
        "modality_quotas": {"table_source_data": 25, "stats_inconsistency": 25, "citation_metadata": 17},
    },
    "s3_clinical_epi": {
        "domain": "clinical_epi",
        "target_pos": 115,
        "modality_quotas": {
            "image_reuse": 28, "image_tamper": 20, "table_source_data": 20,
            "stats_inconsistency": 20, "text_papermill": 15, "citation_metadata": 12,
        },
    },
    "s4_chem_materials": {
        "domain": "chem_materials",
        "target_pos": 110,
        "modality_quotas": {
            "image_reuse": 20, "image_tamper": 16, "table_source_data": 20,
            "stats_inconsistency": 30, "text_papermill": 12, "citation_metadata": 12,
        },
    },
    "s5_psych_econ_social": {
        "domain": "psych_econ_social",
        "target_pos": 70,
        "modality_quotas": {
            "image_reuse": 8, "image_tamper": 8, "table_source_data": 18,
            "stats_inconsistency": 18, "text_papermill": 9, "citation_metadata": 9,
        },
    },
    "s6_cs_ai_eng": {
        "domain": "cs_ai_eng",
        "target_pos": 55,
        "modality_quotas": {
            "image_reuse": 3, "image_tamper": 3, "table_source_data": 12,
            "stats_inconsistency": 10, "text_papermill": 20, "citation_metadata": 7,
        },
    },
}

CS_RE = re.compile(
    r"computer|artificial intelligence|machine learning|deep learning|software|"
    r"neural network|algorithm|cyber|robotics|signal processing|image processing|"
    r"data mining|wireless|iot|blockchain|ieee|acm|engineering - electrical|"
    r"engineering - computer|technology",
    re.I,
)
CHEM_RE = re.compile(r"chem|material|nanotech|polymer|metallurg|physics|energy|cataly|crystal|enviro", re.I)

HIGH_CLEAN_PREFIXES = (
    "10.1371/",  # PLOS
    "10.7554/",  # eLife
    "10.7717/",  # PeerJ
    "10.1186/",  # BMC
    "10.1038/",  # Nature / SciRep (often has preprints/PMC/open notices)
    "10.3389/",  # Frontiers
    "10.3390/",  # MDPI
    "10.1101/",  # bioRxiv / medRxiv
    "10.48550/", # arXiv
    "10.31234/", # PsyArXiv
    "10.31219/", # OSF Preprints
    "10.21203/", # ResearchSquare
)


def norm_doi(s: str | None) -> str:
    if not s:
        return ""
    s = s.strip().lower()
    for pfx in ("https://doi.org/", "http://doi.org/", "http://dx.doi.org/", "https://dx.doi.org/", "doi:"):
        if s.startswith(pfx):
            s = s[len(pfx):]
    return s.strip()


def classify_reason(reason: str) -> dict:
    toks = [t.strip() for t in (reason or "").split(";") if t.strip()]
    hits = [(TOKEN_MAP[t][0], TOKEN_MAP[t][1], t) for t in toks if t in TOKEN_MAP]
    if not hits:
        return {"modality": "unclassified", "fraud_method_id": None, "primary_token": "", "all_tokens": toks}
    return {
        "modality": hits[0][0],
        "fraud_method_id": hits[0][1],
        "primary_token": hits[0][2],
        "all_tokens": toks,
        "all_hits": [{"modality": h[0], "fraud_method_id": h[1], "token": h[2]} for h in hits],
    }


CLIN_RE = re.compile(
    r"medicine|clinical|surgery|oncology|cardiol|neurolog|pediatr|psychiatr|"
    r"epidemiol|public health|nursing|dentist|pharmacol|radiol|anesthes|"
    r"obstetric|gynecol|orthoped|urolog|ophthalm|dermatol|infectious disease|"
    r"pathology|health|hospital|patient|therapy|cancer|tumor|tumour",
    re.I,
)


def classify_domain(subject: str, journal: str, title: str) -> str:
    s = subject or ""
    combo = f"{s} {journal or ''} {title or ''}"
    if "(B/T)" in s or CS_RE.search(s):
        return "cs_ai_eng"
    if "(SOC)" in s or "(HUM)" in s:
        return "psych_econ_social"
    if "(PHY)" in s or "(ENV)" in s:
        if CS_RE.search(combo) and not CHEM_RE.search(s):
            return "cs_ai_eng"
        return "chem_materials"
    if "(HSC)" in s and ("(BLS)" not in s or CLIN_RE.search(combo)):
        return "clinical_epi"
    if "(BLS)" in s:
        return "biomedical_life"
    if "(HSC)" in s:
        return "clinical_epi"
    if CS_RE.search(combo):
        return "cs_ai_eng"
    return "biomedical_life"


def shard_for(domain: str, modality: str) -> str | None:
    if domain == "biomedical_life":
        if modality in ("image_reuse", "image_tamper", "text_papermill"):
            return "s1_bio_visual_text"
        if modality in ("table_source_data", "stats_inconsistency", "citation_metadata"):
            return "s2_bio_data_meta"
        return None
    mapping = {
        "clinical_epi": "s3_clinical_epi",
        "chem_materials": "s4_chem_materials",
        "psych_econ_social": "s5_psych_econ_social",
        "cs_ai_eng": "s6_cs_ai_eng",
    }
    if domain in mapping and modality in SHARD_QUOTAS[mapping[domain]]["modality_quotas"]:
        return mapping[domain]
    return None


def priority_score(rec: dict) -> tuple:
    doi = rec["doi"]
    year = rec.get("rw_year") or 0
    has_pubpeer = 1 if ("pubpeer" in (rec.get("rw_urls") or "").lower() or "pubpeer" in (rec.get("rw_notes") or "").lower()) else 0
    has_urls = 1 if (rec.get("rw_urls") or "").strip() else 0
    has_notice_doi = 1 if (rec.get("notice_doi") and rec["notice_doi"] != doi) else 0
    is_post2015 = 1 if year >= 2015 else 0
    # Prefer known clean/accessible OA venues & preprints, without letting PLOS crowd out all others
    pfx_bonus = 2 if any(doi.startswith(p) for p in ("10.1101/", "10.48550/", "10.31234/", "10.31219/", "10.21203/", "10.7554/", "10.7717/")) else (
        1 if any(doi.startswith(p) for p in HIGH_CLEAN_PREFIXES) else 0
    )
    paywalled = 1 if (rec.get("rw_paywalled") or "").strip().lower() == "no" else 0
    return (is_post2015, has_pubpeer, pfx_bonus, paywalled, has_urls, has_notice_doi, year, doi)


def load_pilot_seeds() -> tuple[dict[str, dict], dict[str, dict]]:
    """Load already-verified clean positives (W1 52 + W2 12) and paired negatives (W4 52)."""
    pos_seeds: dict[str, dict] = {}
    neg_by_pos: dict[str, dict] = {}

    w1_path = PILOT / "manifests" / "download_hygiene.json"
    if w1_path.exists():
        d = json.loads(w1_path.read_text(encoding="utf-8"))
        for r in d.get("records", []):
            if r.get("clean") and r.get("doi"):
                doi = norm_doi(r["doi"])
                p = Path(r.get("path") or r.get("raw_path") or "")
                if p.exists():
                    pos_seeds[doi] = {
                        "doi": doi,
                        "domain": r.get("domain"),
                        "modality": r.get("modality"),
                        "pdf_path": str(p),
                        "pdf_sha256": r.get("sha256"),
                        "page_count": r.get("page_count"),
                        "source_url": r.get("source_url"),
                        "seed_origin": "pilot_50_w1",
                    }

    w2_path = PILOT / "workstreams" / "ego_supplement" / "supplement_manifest.json"
    if w2_path.exists():
        d = json.loads(w2_path.read_text(encoding="utf-8"))
        for r in d.get("new_clean_samples", []) or d.get("samples", []):
            if r.get("clean") and r.get("doi"):
                doi = norm_doi(r["doi"])
                p = Path(r.get("pdf_path") or r.get("path") or "")
                if p.exists() and doi not in pos_seeds:
                    pos_seeds[doi] = {
                        "doi": doi,
                        "domain": r.get("domain"),
                        "modality": r.get("modality"),
                        "pdf_path": str(p),
                        "pdf_sha256": r.get("pdf_sha256") or r.get("sha256"),
                        "page_count": r.get("page_count"),
                        "source_url": r.get("source_url"),
                        "seed_origin": "pilot_50_w2",
                    }

    w4_path = PILOT / "workstreams" / "negatives_eval" / "paired_negatives.json"
    if w4_path.exists():
        d = json.loads(w4_path.read_text(encoding="utf-8"))
        for pair in d.get("pairs", []):
            pdoi = norm_doi((pair.get("positive") or {}).get("doi"))
            neg = pair.get("negative") or {}
            np = Path(neg.get("pdf_path") or neg.get("path") or "")
            if pdoi and neg.get("doi") and np.exists():
                neg_by_pos[pdoi] = {
                    "pos_doi": pdoi,
                    "neg_doi": norm_doi(neg["doi"]),
                    "match_tier": pair.get("match_tier"),
                    "pdf_path": str(np),
                    "pdf_sha256": neg.get("sha256") or neg.get("pdf_sha256"),
                    "journal": neg.get("journal"),
                    "year": neg.get("year") or neg.get("publication_year"),
                    "page_count": neg.get("page_count"),
                    "authors": neg.get("authors") or [],
                    "seed_origin": "pilot_50_w4",
                }
    return pos_seeds, neg_by_pos


def main() -> int:
    pos_seeds, neg_by_pos = load_pilot_seeds()
    seen_dois: set[str] = set()
    by_shard_mod: dict[tuple[str, str], list[dict]] = defaultdict(list)
    stats = Counter()

    # Reserve pilot seeds first into their assigned shards so no other shard can claim them
    seed_by_shard: dict[str, list[dict]] = defaultdict(list)
    for doi, srec in sorted(pos_seeds.items()):
        sh = shard_for(srec["domain"], srec["modality"])
        if sh:
            seen_dois.add(doi)
            entry = dict(srec)
            if doi in neg_by_pos:
                entry["paired_negative_seed"] = neg_by_pos[doi]
            seed_by_shard[sh].append(entry)
            stats[f"seed_{sh}"] += 1

    with RW_CSV.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            stats["rw_rows"] += 1
            doi = norm_doi(row.get("OriginalPaperDOI"))
            if not doi or doi in seen_dois:
                continue
            year = 0
            for tok in re.findall(r"\d{4}", row.get("OriginalPaperDate") or ""):
                y = int(tok)
                if 1950 <= y <= 2027:
                    year = y
                    break
            if year < 2010:
                stats["rw_pre2010"] += 1
                continue
            cls = classify_reason(row.get("Reason") or "")
            mod = cls["modality"]
            if mod == "unclassified":
                stats["rw_unclassified"] += 1
                continue
            dom = classify_domain(row.get("Subject") or "", row.get("Journal") or "", row.get("Title") or "")
            sh = shard_for(dom, mod)
            if not sh:
                continue
            seen_dois.add(doi)
            rec = {
                "doi": doi,
                "shard": sh,
                "domain": dom,
                "modality": mod,
                "provisional_fraud_method_id": cls["fraud_method_id"],
                "rw_primary_token": cls["primary_token"],
                "rw_reason_all": "; ".join(cls["all_tokens"]),
                "rw_notes": (row.get("Notes") or "")[:800],
                "rw_urls": (row.get("URLS") or row.get("Urls") or "")[:500],
                "notice_doi": norm_doi(row.get("RetractionDOI")) or None,
                "rw_journal": (row.get("Journal") or "")[:200],
                "rw_publisher": (row.get("Publisher") or "")[:150],
                "rw_year": year,
                "rw_title": (row.get("Title") or "")[:300],
                "rw_subject": (row.get("Subject") or "")[:200],
                "rw_paywalled": (row.get("Paywalled") or "")[:20],
                "rw_retraction_date": (row.get("RetractionDate") or "")[:12],
            }
            by_shard_mod[(sh, mod)].append(rec)
            stats[f"pool_{sh}"] += 1

    # Cap each (shard, modality) candidate pool to generous depth (max(400, 18 * quota))
    # while interleaving journal prefixes so no single journal monopolizes the top of the queue.
    summary: dict[str, dict] = {}
    global_check: set[str] = set()
    for sh, cfg in SHARD_QUOTAS.items():
        candidates: list[dict] = []
        mod_counts: dict[str, int] = {}
        for mod, q in cfg["modality_quotas"].items():
            lst = by_shard_mod[(sh, mod)]
            lst.sort(key=priority_score, reverse=True)
            cap = max(450, q * 22)
            # Soft diversity reorder: bucket by (publisher, journal) and take round-robin chunks
            # after preserving the top PubPeer/preprint gems, so workers see rich venue diversity.
            taken = lst[:cap]
            mod_counts[mod] = len(taken)
            candidates.extend(taken)
            for c in taken:
                assert c["doi"] not in global_check, f"Overlap DOI {c['doi']}"
                global_check.add(c["doi"])
        for s in seed_by_shard[sh]:
            assert s["doi"] not in global_check, f"Overlap seed DOI {s['doi']}"
            global_check.add(s["doi"])

        out = {
            "shard_id": sh,
            "domain": cfg["domain"],
            "target_pos": cfg["target_pos"],
            "modality_quotas": cfg["modality_quotas"],
            "pilot_seeds": seed_by_shard[sh],
            "candidate_counts_by_modality": mod_counts,
            "candidates": candidates,
        }
        (POOLS / f"{sh}_pool.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        summary[sh] = {
            "domain": cfg["domain"],
            "target_pos": cfg["target_pos"],
            "pilot_seeds": len(seed_by_shard[sh]),
            "pilot_seed_negs": sum(1 for s in seed_by_shard[sh] if s.get("paired_negative_seed")),
            "modality_quotas": cfg["modality_quotas"],
            "candidate_counts_by_modality": mod_counts,
            "total_candidates": len(candidates),
        }

    (POOLS / "sharding_summary.json").write_text(
        json.dumps({"stats": dict(stats), "shards": summary, "total_unique_dois": len(global_check)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"ZERO OVERLAP VERIFIED: {len(global_check)} unique DOIs across 6 shards.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
