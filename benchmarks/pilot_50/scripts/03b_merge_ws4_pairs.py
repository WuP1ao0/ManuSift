"""Merge W4 workstream pairs into mainline manifests/pairs.json (read-only on W4).

For selected positives still unpaired in mainline (or all, if mainline pairs
missing), adopt the W4 negative (any match tier), copy its PDF into mainline
data/clean_pdfs/, and add a compatible negative audit. Prefer tier1 > tier2 > tier3.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import DATA, MANIFESTS, ROOT, read_json, slug, write_json  # noqa: E402

WS4 = ROOT / "workstreams" / "negatives_eval"
TIER_RANK = {"tier1_same_journal": 1, "tier2_same_publisher_topic": 2, "tier3_same_topic": 3}
CLEAN = DATA / "clean_pdfs"


def find_pdf(obj, doi: str) -> Path | None:
    if isinstance(obj, dict):
        for k in ("clean_path", "pdf_path", "raw_path", "path"):
            v = obj.get(k)
            if v and str(v).lower().endswith(".pdf") and Path(str(v)).exists():
                return Path(str(v))
        for v in obj.values():
            got = find_pdf(v, doi)
            if got:
                return got
    if isinstance(obj, list):
        for v in obj:
            got = find_pdf(v, doi)
            if got:
                return got
    guess = WS4 / "neg_pdfs" / f"NEG__{slug(doi)}.pdf"
    return guess if guess.exists() else None


def main() -> int:
    ws4 = read_json(WS4 / "paired_negatives.json", {"pairs": []})
    main_pairs_doc = read_json(MANIFESTS / "pairs.json", {"pairs": [], "negative_audits": {}})
    pairs = {p["positive_doi"]: p for p in main_pairs_doc.get("pairs") or []}
    audits = dict(main_pairs_doc.get("negative_audits") or {})
    ws4_pairs = [p for p in (ws4.get("pairs") or []) if p.get("negative_doi")]
    ws4_pairs.sort(key=lambda p: TIER_RANK.get(p.get("match_tier"), 9))
    added = 0
    used_neg = {p.get("negative_doi") for p in pairs.values() if p.get("negative_doi")}
    for p in ws4_pairs:
        pos_doi, neg_doi = p["positive_doi"], p["negative_doi"]
        if neg_doi in used_neg:
            continue
        cur = pairs.get(pos_doi)
        if cur and cur.get("negative_doi"):
            continue
        neg_rec = p.get("negative") or {}
        audit_src = p.get("negative_hygiene_audit") or (ws4.get("negative_audits") or {}).get(neg_doi) or {}
        pdf = find_pdf(audit_src, neg_doi) or find_pdf(neg_rec, neg_doi)
        if pdf is None:
            print(f"[merge] no pdf for {neg_doi}")
            continue
        dest = CLEAN / f"NEG__{slug(neg_doi)}.pdf"
        if not dest.exists():
            dest.write_bytes(pdf.read_bytes())
        audit = {
            "doi": neg_doi, "clean": True, "clean_path": str(dest), "raw_path": str(pdf),
            "sha256": audit_src.get("sha256") or neg_rec.get("sha256"),
            "page_count": audit_src.get("page_count") or neg_rec.get("page_count"),
            "domain": p.get("domain") or neg_rec.get("domain"),
            "title": neg_rec.get("title") or audit_src.get("title") or "",
            "journal": neg_rec.get("journal") or audit_src.get("journal"),
            "year": neg_rec.get("publication_year") or neg_rec.get("year") or audit_src.get("year"),
            "authors": neg_rec.get("authors") or audit_src.get("authors") or [],
            "institutions": neg_rec.get("institutions") or audit_src.get("institutions") or [],
            "companion_files": [], "watermarked": False,
            "source": "ws4_merge", "match_tier": p.get("match_tier"),
        }
        audits[neg_doi] = audit
        used_neg.add(neg_doi)
        merged_pair = {
            "pair_id": (cur or {}).get("pair_id", len(pairs)),
            "positive_doi": pos_doi, "negative_doi": neg_doi,
            "journal": (cur or {}).get("journal") or neg_rec.get("journal"),
            "journal_source_id": (cur or {}).get("journal_source_id"),
            "positive_year": (cur or {}).get("positive_year"),
            "negative_year": audit["year"],
            "positive_pages": (cur or {}).get("positive_pages"),
            "negative_pages": audit["page_count"],
            "domain": p.get("domain") or (cur or {}).get("domain"),
            "modality": p.get("modality") or (cur or {}).get("modality"),
            "candidates_tried": p.get("candidates_tried"),
            "match_tier": p.get("match_tier"), "source": "ws4_merge",
        }
        pairs[pos_doi] = merged_pair
        added += 1
    out_pairs = [pairs[k] for k in sorted(pairs, key=lambda d: pairs[d].get("pair_id", 0))]
    write_json(MANIFESTS / "pairs.json", {"pairs": out_pairs, "negative_audits": audits})
    paired = sum(1 for p in out_pairs if p.get("negative_doi"))
    print(f"[merge] added={added} paired_total={paired}/{len(out_pairs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
