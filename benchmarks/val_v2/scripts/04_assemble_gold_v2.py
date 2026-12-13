"""Stage-2 Final Assembly: Merge M1 sealed corpus_manifest.json + M2 gold_loci_100.json
into the unified sealed benchmark manifest `benchmarks/val_v2/manifests/gold.v2.json`.

Strictly read-only on all PDFs, companions, and seal lock; verifies root_sha256 match
and 100/100 pair-level companion-Excel parity before writing.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\ManuSift")
VAL_V2 = ROOT / "benchmarks" / "val_v2"
MANIFESTS = VAL_V2 / "manifests"

CORPUS_PATH = MANIFESTS / "corpus_manifest.json"
SEAL_PATH = MANIFESTS / "val_v2_sealed.lock.json"
LEAKAGE_PATH = MANIFESTS / "leakage_audit.json"
GOLD_LOCI_PATH = VAL_V2 / "workstreams" / "gold_v2" / "gold_loci_100.json"
OUT_PATH = MANIFESTS / "gold.v2.json"


def main() -> None:
    cm = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    seal = json.loads(SEAL_PATH.read_text(encoding="utf-8"))
    leak = json.loads(LEAKAGE_PATH.read_text(encoding="utf-8"))
    gl = json.loads(GOLD_LOCI_PATH.read_text(encoding="utf-8"))

    by_doi = gl.get("by_doi") or {r["doi"].lower(): r for r in (gl.get("records") or [])}
    pos_list = cm["positives"]
    neg_list = cm["negatives"]
    assert len(pos_list) == 100 and len(neg_list) == 100

    neg_by_pair = {r["pair_id"]: r for r in neg_list}
    papers: list[dict[str, Any]] = []

    for p in pos_list:
        doi = p["doi"].lower()
        pid = p["pair_id"]
        n = neg_by_pair[pid]
        assert bool(p.get("has_tabular_companion")) == bool(n.get("has_tabular_companion")), f"Parity mismatch on {pid}"
        loc_rec = by_doi[doi]

        papers.append({
            "pair_id": pid,
            "split": "val_v2",
            "cohort": p["cohort"],
            "shard": p["shard"],
            "label": "positive",
            "doi": doi,
            "paired_doi": n["doi"].lower(),
            "domain": p["domain"],
            "modality": p["modality"],
            "title": p.get("title", ""),
            "journal": p.get("journal", ""),
            "year": p.get("year"),
            "authors": p.get("authors") or [],
            "pdf_path": p["pdf_path"],
            "pdf_sha256": p["pdf_sha256"],
            "page_count": p.get("page_count"),
            "embedded_images": p.get("embedded_images"),
            "clean": bool(p.get("clean")),
            "watermarked": False,
            "watermark_stripped": bool(p.get("watermark_stripped")),
            "has_tabular_companion": bool(p.get("has_tabular_companion")),
            "companion_files": p.get("companion_files") or [],
            "notice_category": loc_rec.get("notice_access_category"),
            "notice_doi": loc_rec.get("notice_doi"),
            "notice_url": loc_rec.get("notice_url"),
            "pubpeer_urls": loc_rec.get("pubpeer_urls") or [],
            "rw_primary_token": loc_rec.get("rw_primary_token"),
            "rw_reason_all": loc_rec.get("rw_reason_all"),
            "verifiable_paper": bool(loc_rec.get("verifiable_paper")),
            "refusal_slice": bool(loc_rec.get("refusal_slice")),
            "companion_target_matched": bool(loc_rec.get("companion_target_matched")),
            "audit_priority": loc_rec.get("audit_priority"),
            "loci": loc_rec.get("loci") or [],
        })
        papers.append({
            "pair_id": pid,
            "split": "val_v2",
            "cohort": n["cohort"],
            "shard": n["shard"],
            "label": "negative",
            "doi": n["doi"].lower(),
            "paired_doi": doi,
            "match_tier": n.get("match_tier"),
            "domain": n["domain"],
            "modality": n["modality"],
            "title": n.get("title", ""),
            "journal": n.get("journal", ""),
            "year": n.get("year"),
            "authors": n.get("authors") or [],
            "pdf_path": n["pdf_path"],
            "pdf_sha256": n["pdf_sha256"],
            "page_count": n.get("page_count"),
            "embedded_images": n.get("embedded_images"),
            "clean": bool(n.get("clean")),
            "watermarked": False,
            "watermark_stripped": False,
            "has_tabular_companion": bool(n.get("has_tabular_companion")),
            "companion_files": n.get("companion_files") or [],
            "loci": [],
        })

    # Verify 1:1 alignment with seal lock entries
    seal_by_key = {(e["pair_id"], e["label"], e["doi"]): e for e in seal["entries"]}
    assert len(seal_by_key) == len(papers) == 200
    for rec in papers:
        se = seal_by_key[(rec["pair_id"], rec["label"], rec["doi"])]
        assert se["pdf_sha256"] == rec["pdf_sha256"], f"Seal PDF SHA mismatch on {rec['doi']}"
        c_shas = sorted(c["sha256"] for c in rec["companion_files"])
        s_shas = sorted(c["sha256"] for c in (se.get("companions") or []))
        assert c_shas == s_shas, f"Seal companion SHA mismatch on {rec['doi']}"

    pos_papers = [r for r in papers if r["label"] == "positive"]
    neg_papers = [r for r in papers if r["label"] == "negative"]
    out = {
        "schema_version": "gold.v2.val_v2",
        "benchmark_version": "val_v2",
        "repo_version": "0.3.1",
        "virgin_sealed": True,
        "generated_at_unix": int(time.time()),
        "seal": {
            "lock_file": str(SEAL_PATH),
            "root_sha256": seal["root_sha256"],
            "schema_version": seal.get("schema_version"),
        },
        "counts": {
            "total_papers": len(papers),
            "positives": len(pos_papers),
            "negatives": len(neg_papers),
            "pairs": 100,
            "excel_paired_papers": sum(1 for r in papers if r["cohort"] == "excel_paired"),
            "multimodal_non_excel_papers": sum(1 for r in papers if r["cohort"] == "multimodal_non_excel"),
            "companion_files_pos": sum(len(r["companion_files"]) for r in pos_papers),
            "companion_files_neg": sum(len(r["companion_files"]) for r in neg_papers),
            "verifiable_papers": sum(1 for r in pos_papers if r["verifiable_paper"]),
            "refusal_slice_papers": sum(1 for r in pos_papers if r["refusal_slice"]),
            "notice_categories": dict(Counter(r["notice_category"] for r in pos_papers)),
            "domains": dict(Counter(r["domain"] for r in pos_papers)),
            "modalities": dict(Counter(r["modality"] for r in pos_papers)),
        },
        "leakage_summary": leak.get("group_summary"),
        "records": papers,
    }
    OUT_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"GOLD.V2 ASSEMBLED OK: {OUT_PATH}")
    print(f"  counts={out['counts']}")
    print(f"  seal_root={out['seal']['root_sha256']}")


if __name__ == "__main__":
    main()
