"""Self-verification for val_v2 Shard S3 (s3_multimodal_visual_chem).

Recomputes every hard requirement from the files on disk and rewrites
shard_audit.json.  Exits 0 only if all hard checks pass.

Hard checks:
  - 22 positives + 22 negatives + 22 pairs, exact 1:1 pair_id / pos_doi match
  - 44/44 PDFs exist, SHA-256 matches record, audit_pdf(check_visual_red=True)
    clean == True, PDF metadata free of RETRACTED/WITHDRAWN tokens
  - 44/44 records: has_tabular_companion == False and companion_files == []
  - 0 DOI / SHA-256 duplicates (within and across pos/neg)
  - 0 overlap with exclusion_index.json (DOIs, SHAs, ORCIDs, OpenAlex author IDs)
  - 0 pos-neg author overlap (any positive vs any negative)
  - cohort == multimodal_non_excel on all 44 records
  - >=5 chem_materials pairs; max single-journal share of positives <= 35%
  - no orphan PDFs in pos_pdfs/neg_pdfs; no _tmp directory remains
Informational (warn-only): modality counts vs targets, embedded_images >= 2 counts.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(r"D:\ManuSift")
SHARD_ID = "s3_multimodal_visual_chem"
SHARD_DIR = ROOT / "benchmarks" / "val_v2" / "shards" / SHARD_ID
sys.path.insert(0, str(ROOT / "benchmarks" / "val_v2" / "scripts"))
import val_v2_lib as v2  # noqa: E402

WM_RE = re.compile(r"\b(retracted|withdrawn)\b", re.I)
TARGET_PAIRS = 22
MODALITY_TARGETS = {"image_reuse": 11, "image_tamper": 9, "table_source_data": 2}


def load_records(name: str) -> list[dict]:
    data = json.loads((SHARD_DIR / name).read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    for key in ("positives", "negatives", "pairs"):
        if isinstance(data.get(key), list):
            return data[key]
    return []


def resolve_pdf(rec: dict) -> Path:
    p = Path(rec.get("pdf_path") or "")
    return p if p.is_absolute() else SHARD_DIR / p


def main() -> int:
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "pass": bool(ok), "detail": detail})
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""), flush=True)

    pos = load_records("shard_positives.json")
    neg = load_records("shard_negatives.json")
    pairs = load_records("shard_pairs.json")
    excl = v2.load_exclusion_sets()

    check("counts_22_22_22", len(pos) == 22 and len(neg) == 22 and len(pairs) == 22,
          f"pos={len(pos)} neg={len(neg)} pairs={len(pairs)}")

    pos_ids = [r.get("pair_id") for r in pos]
    neg_ids = [r.get("pair_id") for r in neg]
    pair_ids = [r.get("pair_id") for r in pairs]
    check("pair_id_1to1", sorted(pos_ids) == sorted(neg_ids) == sorted(pair_ids)
          and len(set(pair_ids)) == len(pair_ids) and all(pair_ids),
          f"pos_ids={len(set(pos_ids))} neg_ids={len(set(neg_ids))} pair_ids={len(set(pair_ids))}")

    neg_by_pair = {r.get("pair_id"): r for r in neg}
    pos_by_doi = {v2.norm_doi(r.get("doi")): r for r in pos}
    mapping_ok = True
    for pr in pairs:
        n = neg_by_pair.get(pr.get("pair_id"))
        p = pos_by_doi.get(v2.norm_doi(pr.get("pos_doi")))
        if n is None or p is None:
            mapping_ok = False
            break
        if v2.norm_doi(n.get("pos_doi")) != v2.norm_doi(pr.get("pos_doi")) \
                or v2.norm_doi(n.get("doi")) != v2.norm_doi(pr.get("neg_doi")) \
                or v2.norm_doi(p.get("doi")) != v2.norm_doi(pr.get("pos_doi")):
            mapping_ok = False
            break
    check("pair_pos_neg_doi_match", mapping_ok, "pairs<->pos/neg pos_doi/neg_doi consistent")

    check("cohort_multimodal_non_excel",
          all(r.get("cohort") == "multimodal_non_excel" for r in pos + neg),
          f"pos_cohorts={Counter(r.get('cohort') for r in pos)}")

    check("non_excel_symmetry_44",
          all(r.get("has_tabular_companion") is False and r.get("companion_files") == [] for r in pos + neg),
          "all records has_tabular_companion==False and companion_files==[]")

    all_dois = [v2.norm_doi(r.get("doi")) for r in pos + neg]
    all_shas = [r.get("pdf_sha256") for r in pos + neg]
    check("doi_unique", len(all_dois) == len(set(all_dois)) == 44, f"unique={len(set(all_dois))}")
    check("sha_unique", len(all_shas) == len(set(all_shas)) == 44, f"unique={len(set(all_shas))}")

    check("exclusion_dois_zero", not (set(all_dois) & excl["dois"]),
          f"overlap={sorted(set(all_dois) & excl['dois'])[:5]}")
    check("exclusion_shas_zero", not (set(all_shas) & excl["shas"]),
          f"overlap={sorted(set(all_shas) & excl['shas'])[:5]}")

    orcid_hit, oa_hit = [], []
    for r in pos + neg:
        authors = r.get("authors") or []
        # records store bare orcids / short OpenAlex ids; tolerate URL forms too
        norm_authors = []
        for a in authors:
            aid = (a.get("id") or "").strip().rstrip("/").split("/")[-1].lower()
            oc = re.sub(r"^https?://orcid\.org/", "", (a.get("orcid") or "").strip().lower()).strip()
            norm_authors.append({"id": aid, "orcid": oc, "display_name": a.get("display_name") or a.get("name") or ""})
        if ( {a["orcid"] for a in norm_authors if a["orcid"]} & excl["orcids"]):
            orcid_hit.append(r.get("doi"))
        if ({a["id"] for a in norm_authors if a["id"]} & excl["oa_authors"]):
            oa_hit.append(r.get("doi"))
    check("exclusion_orcids_zero", not orcid_hit, f"hits={orcid_hit[:5]}")
    check("exclusion_oa_authors_zero", not oa_hit, f"hits={oa_hit[:5]}")

    def author_sets(records):
        out = []
        for r in records:
            o, i = set(), set()
            for a in r.get("authors") or []:
                if a.get("orcid"):
                    o.add(re.sub(r"^https?://orcid\.org/", "", a["orcid"].strip().lower()).strip())
                if a.get("id"):
                    i.add(a["id"].strip().rstrip("/").split("/")[-1].lower())
            out.append((o, i))
        return out

    pos_auth = author_sets(pos)
    neg_auth = author_sets(neg)
    cross_overlap = []
    for p, (po, pi) in zip(pos, pos_auth):
        for n, (no, ni) in zip(neg, neg_auth):
            if (po & no) or (pi & ni):
                cross_overlap.append((p.get("doi"), n.get("doi")))
    check("pos_neg_author_overlap_zero", not cross_overlap, f"overlaps={cross_overlap[:5]}")

    # PDFs on disk
    pdf_failures = []
    meta_failures = []
    referenced = set()
    for label, records in (("pos", pos), ("neg", neg)):
        for r in records:
            path = resolve_pdf(r)
            referenced.add(str(path))
            if not path.exists():
                pdf_failures.append(f"{label}:{r.get('doi')}:missing:{path}")
                continue
            if v2.sha256_file(path) != r.get("pdf_sha256"):
                pdf_failures.append(f"{label}:{r.get('doi')}:sha_mismatch")
            aud = v2.audit_pdf(path, check_visual_red=True)
            if not aud.get("clean"):
                pdf_failures.append(f"{label}:{r.get('doi')}:not_clean:{aud.get('reject_reasons')}")
            meta_txt = " ".join(str(v) for v in (aud.get("metadata") or {}).values())
            if WM_RE.search(meta_txt) or aud.get("title_has_retracted"):
                meta_failures.append(f"{label}:{r.get('doi')}")
    check("pdfs_exist_sha_clean_44", not pdf_failures, "; ".join(pdf_failures[:6]) or "44/44 ok")
    check("metadata_sanitized_44", not meta_failures, "; ".join(meta_failures[:6]) or "44/44 ok")

    orphans = []
    for dname in ("pos_pdfs", "neg_pdfs"):
        d = SHARD_DIR / dname
        if d.exists():
            for p in sorted(d.glob("*.pdf")):
                if str(p) not in referenced:
                    orphans.append(str(p))
    check("no_orphan_pdfs", not orphans, "; ".join(orphans[:6]) or "none")
    check("no_tmp_dir", not (SHARD_DIR / "_tmp").exists(), "_tmp absent" if not (SHARD_DIR / "_tmp").exists() else "_tmp still present")

    by_mod = Counter(r.get("modality") for r in pos)
    chem = sum(1 for r in pos if r.get("domain") == "chem_materials")
    check("chem_materials_pairs_ge5", chem >= 5, f"chem={chem}")
    journals = Counter((r.get("journal") or "").strip().lower() for r in pos)
    max_share = (max(journals.values()) / len(pos)) if pos else 1.0
    check("journal_share_le_35pc", max_share <= 0.35, f"max={max_share:.1%} top={journals.most_common(3)}")

    tier_counts = Counter(str(r.get("match_tier")) for r in neg)
    pos_img_ge2 = sum(1 for r in pos if (r.get("embedded_images") or 0) >= 2)
    neg_img_ge2 = sum(1 for r in neg if (r.get("embedded_images") or 0) >= 2)
    audit = {
        "shard": SHARD_ID,
        "cohort": "multimodal_non_excel",
        "overall_pass": all(c["pass"] for c in checks),
        "checks": checks,
        "counts": {"positives": len(pos), "negatives": len(neg), "pairs": len(pairs)},
        "achieved_by_modality": dict(by_mod),
        "modality_targets": MODALITY_TARGETS,
        "chem_materials_pairs": chem,
        "distinct_journals_pos": len(journals),
        "max_journal_share_pos": round(max_share, 4),
        "neg_match_tiers": dict(tier_counts),
        "pos_embedded_ge2": pos_img_ge2,
        "neg_embedded_ge2": neg_img_ge2,
        "informational": {
            "modality_vs_target": {m: {"target": MODALITY_TARGETS.get(m), "achieved": by_mod.get(m, 0)}
                                   for m in MODALITY_TARGETS},
            "embedded_ge2": {"pos": f"{pos_img_ge2}/{len(pos)}", "neg": f"{neg_img_ge2}/{len(neg)}"},
            "note": "modality quotas are '~/target' values and embedded>=2 is a prioritisation target; "
                    "both are reported here, hard gates are the checks above.",
        },
    }
    (SHARD_DIR / "shard_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[audit] overall_pass={audit['overall_pass']} modality={dict(by_mod)} chem={chem} "
          f"max_journal_share={max_share:.1%} pos_img>=2={pos_img_ge2} neg_img>=2={neg_img_ge2}", flush=True)
    print(f"[audit] modality targets={MODALITY_TARGETS} tiers={dict(tier_counts)}", flush=True)
    return 0 if audit["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
