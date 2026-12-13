"""Build gold.v2.json (Experiment 4 schema) from split + candidates + PDFs.

Locus pages/figures: extract Fig/Table mentions from the retraction-notice text,
then locate each mention in the clean PDF text ("Fig. 2", "Figure 2", "Table 1")
to assign target_pages. verifiable_from_artifacts is True only when the notice
names a concrete figure/table/data artefact AND that artefact is locatable in
the downloaded PDF/companions. expected_manusift_detectors is a derived
modality->detector map (for the OLD scoring baseline only).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).parent))
from common import MANIFESTS, read_json, write_json  # noqa: E402

FIG_RE = re.compile(r"\b(?:fig(?:ure)?s?\.?\s*|Fig\.?\s*)([0-9]+[a-zA-Z]?)\b", re.I)
TABLE_RE = re.compile(r"\b(?:table\s*)([0-9]+[a-zA-Z]?)\b", re.I)
PANEL_RE = re.compile(r"\b([0-9]+[a-zA-Z])\b")

DETECTOR_MAP = {
    "image_reuse": ["image_dup", "panel_dup", "panel_duplicate", "page_raster_dup", "imagehash_dup"],
    "image_tamper": ["image_forensics", "image_sift_copymove", "image_noise_inconsistency"],
    "table_source_data": ["table_relationships", "table_duplicate_row", "source_data_consistency", "table_near_duplicate_row"],
    "stats_inconsistency": ["stat_grim", "stat_pvalue", "stat_percent", "figure_grim", "figure_stat_text"],
    "text_papermill": ["text_tortured_phrases", "paper_mill_template", "paper_mill_authorship"],
    "citation_metadata": ["cited_retraction", "citation_network", "ref_duplicate", "pdf_metadata"],
}


def locate_mentions(pdf_path: Path, mentions: list[str]) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    if not pdf_path or not Path(pdf_path).exists():
        return found
    try:
        doc = pymupdf.open(pdf_path)
    except Exception:
        return found
    page_texts = [(p.get_text() or "") for p in doc]
    doc.close()
    for m in mentions:
        num = m.split()[-1]
        kind = m.split()[0].lower()
        pat = re.compile(rf"\b{kind}\.?\s*{re.escape(num)}\b", re.I) if kind.startswith("fig") \
            else re.compile(rf"\btable\.?\s*{re.escape(num)}\b", re.I)
        pages = [i + 1 for i, t in enumerate(page_texts) if pat.search(t)]
        if pages:
            found[m] = pages[:3]
    return found


def mentions_from_notice(text: str) -> tuple[list[str], list[str]]:
    figs = sorted(set(f"Figure {n}" for n in FIG_RE.findall(text or "")))
    tabs = sorted(set(f"Table {n}" for n in TABLE_RE.findall(text or "")))
    return figs, tabs


def main() -> int:
    cands = {c["doi"]: c for c in read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]}
    notices = read_json(MANIFESTS / "notices.json", {}) or {}
    split = read_json(MANIFESTS / "split.json", {"records": []})
    gold = []
    for r in split.get("records", []):
        c = cands.get(r["doi"], {})
        loci = []
        if r["label"] == "positive":
            extra = (notices.get(r["doi"]) or {}).get("notice_text") or ""
            figs, tabs = mentions_from_notice((c.get("notice_text") or "") + " " + extra)
            located = locate_mentions(Path(r["pdf_path"]) if r.get("pdf_path") else None, figs + tabs)
            targets = figs + tabs
            pages = sorted({p for ps in located.values() for p in ps})
            verifiable = bool(targets and located)
            loci.append({
                "fraud_method_id": c.get("provisional_fraud_method_id"),
                "modality": r.get("modality"),
                "verifiable_from_artifacts": verifiable,
                "target_pages": pages,
                "target_figures_or_tables": targets,
                "located_figures_or_tables": sorted(located.keys()),
                "description": (extra[:600] if len(extra) >= 80 else
                                (c.get("modality_evidence_snippet") or (c.get("notice_text") or "")[:300])).strip(),
                "source_evidence_url": (f"https://doi.org/{c['notice_doi']}" if c.get("notice_doi")
                                        else f"https://api.crossref.org/works/{r['doi']}"),
                "notice_doi": c.get("notice_doi") or (notices.get(r["doi"]) or {}).get("notice_doi"),
                "notice_source": (notices.get(r["doi"]) or {}).get("source") or c.get("notice_source"),
            })
        gold.append({
            "doi": r["doi"], "label": r["label"], "domain": r.get("domain"),
            "journal": r.get("journal"), "year": r.get("year"),
            "license": (c.get("license_urls") or [None])[0] if r["label"] == "positive" else None,
            "pdf_sha256": r.get("pdf_sha256"), "watermarked": bool(r.get("watermarked")),
            "companion_files": r.get("companion_files") or [],
            "split_group_id": r.get("split_group_id"), "split": r.get("split"),
            "pair_id": r.get("pair_id"),
            "title": c.get("title") or r.get("title") or "",
            "expected_manusift_detectors": DETECTOR_MAP.get(r.get("modality"), []) if r["label"] == "positive" else [],
            "loci": loci,
        })
    # extractor-only draft (for Experiment 5 comparison), then overlay W3 human-audited
    # loci where available (read-only import, attributed per-locus)
    import copy as _copy
    draft = _copy.deepcopy(gold)
    write_json(MANIFESTS / "gold_extractor_draft.json", {"schema": "gold.v2.draft-rw-only", "records": draft})
    ws3_path = MANIFESTS.parent / "workstreams" / "gold_audit" / "audited_gold_20.json"
    overlaid = 0
    if ws3_path.exists():
        ws3 = {r["doi"].lower(): r for r in (read_json(ws3_path, {"records": []}).get("records") or [])}
        for g in gold:
            w = ws3.get(g["doi"].lower())
            if w and w.get("loci") and g["label"] == "positive":
                new_loci = []
                for loc in w["loci"]:
                    nl = {k: loc.get(k) for k in ("fraud_method_id", "modality", "verifiable_from_artifacts",
                                                  "target_pages", "target_figures_or_tables", "description")}
                    nl["located_figures_or_tables"] = loc.get("located_figures_or_tables") or []
                    nl["source_evidence_url"] = loc.get("source_evidence_url") or (
                        f"https://doi.org/{g['loci'][0].get('notice_doi')}" if g["loci"] and g["loci"][0].get("notice_doi") else "")
                    nl["notice_doi"] = (g["loci"][0].get("notice_doi") if g["loci"] else None)
                    nl["notice_source"] = "ws3_gold_audit_full_notice_human_review"
                    nl["annotation_source"] = "ws3_gold_audit"
                    new_loci.append(nl)
                g["loci"] = new_loci
                # modality may be corrected by audit; keep detector map in sync
                if new_loci:
                    g["expected_manusift_detectors"] = DETECTOR_MAP.get(new_loci[0].get("modality"), g["expected_manusift_detectors"])
                overlaid += 1
    write_json(MANIFESTS / "gold.v2.json", {"schema": "gold.v2", "records": gold})
    pos = [g for g in gold if g["label"] == "positive"]
    ver = sum(1 for g in pos if g["loci"] and any(l.get("verifiable_from_artifacts") for l in g["loci"]))
    print(f"[gold] records={len(gold)} positives={len(pos)} negatives={len(gold)-len(pos)} verifiable={ver} ws3_overlaid={overlaid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
