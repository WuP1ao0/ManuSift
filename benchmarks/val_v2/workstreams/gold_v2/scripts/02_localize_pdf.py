"""M2 step 2 — locus extraction + pymupdf PDF localisation for all 100 val positives.

Reads ../cache/enriched_notices.json (step 01) + val shard positives
(read-only). No pilot inheritance: val_v2 exclusion guarantees disjointness
from pilot_50/bench_500. For every paper:
  * fraud_method_id (1-100, PubPeer taxonomy) + modality chosen by the exact
    bench_500 rules in _common.choose_fraud_method (notice keywords ->
    pool rw_fid_hint -> RW token map -> modality default).
  * target figures/tables (incl. Supplementary Figure/Table and Source Data
    mentions) extracted from usable notice text in concern context, then
    located with pymupdf in the actual local PDF (1-based target_pages,
    bench_500 schema) and checked against attached companions by sheet name,
    filename and cell text (companion_target_matched).
  * verifiable_from_artifacts strict (decision 4B): True only when the cited
    locus is verifiable from the PDF and/or attached companions AND localized
    there; external ethics/authorship/peer-review loci (fid 93/88/89) are
    never verifiable. Otherwise False with unverifiable_reason + reason_code
    and refusal_slice=True (agent-abstention evaluation subset).

Outputs (all inside ../):
  gold_loci_100.json  {"schema","records":[...gold.v2-compatible...],
                       "by_doi":{doi:record}}
  gold_stats.json     counts / cohort x modality cross-tabs / S4 estimate
  m2_summary.md       delivery summary with the measured numbers
"""
from __future__ import annotations

import collections
import json
import re
import statistics
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from _common import (CACHE_DIR, EXTERNAL_FIDS, OUT_DIR, SHARDS, STAT_SPECIFIC_RE,
                     best_sentence, canonical_field_mentions, choose_fraud_method,
                     clean_text, extract_targets, is_usable_notice_text,
                     load_all, mentions_in_window, norm_doi_fix, parse_rw_tokens)  # noqa: E402

import pymupdf  # noqa: E402

ENRICHED = CACHE_DIR / "enriched_notices.json"
ENRICHED_ROOT = OUT_DIR / "enriched_notices.json"
OUT_LOCI = OUT_DIR / "gold_loci_100.json"
OUT_STATS = OUT_DIR / "gold_stats.json"
OUT_SUMMARY = OUT_DIR / "m2_summary.md"


# ---------------------------------------------------------------- localisation
def target_pattern(target: str) -> re.Pattern:
    t = target.strip()
    if t.lower().startswith("supplementary figure"):
        token = t.split()[-1]  # e.g. S3 or 3
        num = token.lstrip("Ss")
        return re.compile(rf"(?i)(supplementary\s+fig(?:ure)?\.?\s*{re.escape(num)}\b|"
                          rf"fig(?:ure)?\.?\s*S{re.escape(num)}\b|figure\s*S{re.escape(num)}\b)")
    if t.lower().startswith("supplementary table"):
        token = t.split()[-1]
        num = token.lstrip("Ss")
        return re.compile(rf"(?i)(supplementary\s+table\s*{re.escape(num)}\b|table\s*S{re.escape(num)}\b)")
    if t.lower().startswith("figure"):
        token = t.split()[-1]  # 2 or 2A
        m = re.match(r"([0-9]+)([A-Za-z])?$", token)
        if not m:
            return re.compile(rf"(?i){re.escape(t)}")
        num, panel = m.group(1), m.group(2)
        if panel:
            return re.compile(rf"(?i)\bfig(?:ure)?\.?\s*{num}\s*[-.]?\s*{panel}\b|"
                              rf"\bfig(?:ure)?\.?\s*{num}\s*\(\s*{panel}\s*\)")
        return re.compile(rf"(?i)\bfig(?:ure)?\.?\s*{num}[a-zA-Z]?\b")
    if t.lower().startswith("table"):
        token = t.split()[-1]
        m = re.match(r"([0-9]+)([A-Za-z])?$", token)
        num, panel = (m.group(1), m.group(2)) if m else (token, None)
        if panel:
            return re.compile(rf"(?i)\btable\s*{num}\s*[-.]?\s*{panel}\b")
        return re.compile(rf"(?i)\btable\s*{num}[a-zA-Z]?\b")
    return re.compile(rf"(?i){re.escape(t)}")


def locate_in_pages(page_texts: list[str], targets: list[str]) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    pats = {t: target_pattern(t) for t in targets}
    for t, pat in pats.items():
        pages = [i + 1 for i, txt in enumerate(page_texts) if pat.search(txt or "")]
        if pages:
            found[t] = pages[:3]
    return found


def _xlsx_sheet_names(z: zipfile.ZipFile) -> list[str]:
    """Worksheet names from xl/workbook.xml (e.g. 'Supplementary Table S1')."""
    import html as _html
    if "xl/workbook.xml" not in z.namelist():
        return []
    xml = z.read("xl/workbook.xml").decode("utf-8", "ignore")
    return [_html.unescape(m) for m in re.findall(r'<sheet[^>]*\bname="([^"]+)"', xml)]


def companion_text(path: Path) -> tuple[str, list[str], list[str]]:
    """Return (text, page_texts, sheet_names) for a companion file.

    xlsx: sheet names (workbook.xml) kept separate from cell/shared-string
    text so a cited 'Supplementary Table S1' can match a sheet name even when
    cells are purely numeric. Legacy .xls (OLE): decoded-string fallback.
    """
    suf = path.suffix.lower()
    try:
        if suf == ".pdf" and path.stat().st_size < 60_000_000:
            doc = pymupdf.open(path)
            pages = [(p.get_text() or "") for p in doc]
            doc.close()
            return "\n".join(pages), pages, []
        if suf == ".docx" and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore") \
                    if "word/document.xml" in z.namelist() else ""
            return clean_text(re.sub(r"<[^>]+>", " ", xml)), [], []
        if suf in (".xlsx", ".xlsm") and zipfile.is_zipfile(path):
            parts = []
            with zipfile.ZipFile(path) as z:
                sheets = _xlsx_sheet_names(z)
                for name in z.namelist():
                    if name.endswith("sharedStrings.xml") or name.startswith("xl/worksheets/"):
                        parts.append(z.read(name).decode("utf-8", "ignore"))
            return clean_text(re.sub(r"<[^>]+>", " ", " ".join(parts))), [], sheets
        if suf == ".xls":
            data = path.read_bytes()[:8_000_000]
            txt16 = data.decode("utf-16le", errors="ignore")
            txt8 = data.decode("latin-1", errors="ignore")
            return clean_text(txt16 + " " + txt8)[:2_000_000], [], []
        if suf in (".txt", ".csv", ".tsv", ".md"):
            return path.read_text(encoding="utf-8", errors="ignore")[:2_000_000], [], []
    except Exception:
        return "", [], []
    return "", [], []


def resolve_companions(pos: dict, shard: str) -> list[Path]:
    out: list[Path] = []
    shard_dir = SHARDS / shard
    for entry in pos.get("companion_files") or []:
        if isinstance(entry, dict):
            entry = entry.get("path") or entry.get("file") or entry.get("name") or entry.get("filename") or ""
        if not isinstance(entry, str) or not entry:
            continue
        cands = [Path(entry), shard_dir / "pos_companions" / Path(entry).name,
                 shard_dir / "companions" / Path(entry).name,
                 shard_dir / Path(entry).name, shard_dir / "pos_companions" / entry,
                 shard_dir / "companions" / entry]
        for c in cands:
            if c.exists() and c.is_file():
                out.append(c)
                break
    return out


# val_v2 has no pilot inheritance: the exclusion index guarantees val DOIs are
# disjoint from pilot_50/bench_500, so every locus is built by the rules below.
def notice_url_of(notice: dict) -> str:
    if notice.get("notice_url"):
        return notice["notice_url"]
    if notice.get("notice_doi"):
        return f"https://doi.org/{notice['notice_doi']}"
    if notice.get("pubpeer_urls"):
        return notice["pubpeer_urls"][0]
    if notice.get("rw_urls"):
        return notice["rw_urls"][0]
    return ""


# ---------------------------------------------------------------- main per-paper build
def build_record(pos: dict, notice: dict) -> tuple[dict, dict]:
    doi = norm_doi_fix(pos["doi"])
    shard = pos.get("shard") or notice.get("shard") or ""
    pdf_path = Path(pos.get("pdf_path") or "")
    page_texts: list[str] = []
    pdf_error = None
    if pdf_path.exists():
        try:
            doc = pymupdf.open(pdf_path)
            page_texts = [(p.get_text() or "") for p in doc]
            doc.close()
        except Exception as exc:  # noqa: BLE001
            pdf_error = f"{type(exc).__name__}: {exc}"[:200]
    else:
        pdf_error = "pdf_missing"

    # companions
    comp_paths = resolve_companions(pos, shard)
    comp_texts: list[tuple[str, str, list[str], list[str]]] = []  # (name, text, pages, sheet_names)
    for cp in comp_paths:
        txt, pages, sheets = companion_text(cp)
        if txt or pages or sheets:
            comp_texts.append((cp.name, txt, pages, sheets))

    best_text = notice.get("notice_text_enriched") or ""
    self_abstract = bool(notice.get("notice_doi_same_as_article"))
    usable = bool(best_text) and is_usable_notice_text(best_text) and not (
        self_abstract and (notice.get("notice_text_best_source") or "").startswith("shard_init"))
    field_mentions = canonical_field_mentions(notice.get("figure_mentions_field"))
    # figure_mentions_field in enriched cache is already canonical-filtered;
    # re-filtering is idempotent and also covers any raw leakage.
    targets_all = extract_targets(best_text if usable else "", field_mentions)
    concrete_stat = bool(STAT_SPECIFIC_RE.search(best_text if usable else "")
                         or STAT_SPECIFIC_RE.search(notice.get("rw_notes") or ""))
    if usable and (targets_all or concrete_stat):
        category = "A"
    elif usable:
        category = "B"
    else:
        category = "C"

    def companion_locate(targets: list[str]) -> list[dict]:
        """Match cited targets against companions: PDF pages > sheet names >
        filename tokens > cell text. Each hit records its match_via."""
        hits = []
        for name, txt, pages, sheets in comp_texts:
            sheets_joined = " ".join(sheets or [])
            filename_flat = re.sub(r"[_.\-]+", " ", name)
            for t in targets:
                pat = target_pattern(t)
                if pages:
                    pg = locate_in_pages(pages, [t]).get(t) or []
                    if pg:
                        hits.append({"file": name, "target": t, "pages": pg,
                                     "match_via": "companion_pdf_pages"})
                elif sheets_joined and pat.search(sheets_joined):
                    hits.append({"file": name, "target": t, "pages": [],
                                 "match_via": "sheet_name"})
                elif pat.search(filename_flat):
                    hits.append({"file": name, "target": t, "pages": [],
                                 "match_via": "filename"})
                elif txt and pat.search(txt):
                    hits.append({"file": name, "target": t, "pages": [],
                                 "match_via": "cell_text"})
        return hits

    target_pages_main: dict[str, list[int]] = {}
    if True:  # val_v2: rules-only build (no pilot inheritance, see above)
        tokens = parse_rw_tokens(notice.get("rw_reason_all") or notice.get("rw_primary_token") or "")
        evidence_low = (((best_text if usable else "") + " " + (notice.get("rw_notes") or "")
                         + " " + (notice.get("rw_reason_all") or "")).lower())
        primary_mod = pos.get("modality") or "stats_inconsistency"
        modality, fid, rule = choose_fraud_method(primary_mod, evidence_low, tokens,
                                                  fid_hint=notice.get("rw_fid_hint"))
        targets = targets_all if category != "C" else []
        located_map = locate_in_pages(page_texts, targets) if targets else {}
        comp_hits = companion_locate(targets) if targets else []
        located = sorted(located_map.keys())
        comp_located_targets = sorted({h["target"] for h in comp_hits})
        external = fid in EXTERNAL_FIDS
        verifiable = bool((located or comp_located_targets) and not external and category != "C")
        pages = sorted({p for ps in located_map.values() for p in ps})
        if external:
            pages_out: list[int] = []
            located_out: list[str] = []
            targets_out: list[str] = []
        else:
            pages_out = pages
            located_out = sorted(set(located) | set(comp_located_targets))
            targets_out = targets
        # description
        if usable:
            desc = best_sentence(best_text, targets)
            if not desc:
                desc = (notice.get("rw_notes") or notice.get("rw_reason_all") or "").strip()[:320]
        else:
            tok_txt = notice.get("rw_reason_all") or notice.get("rw_primary_token") or "no RW reason tokens in shard record"
            desc = (f"Notice full text not accessible/usable after enrichment (category C); "
                    f"token-level evidence only — RW: {tok_txt}."
                    + (f" RW notes: {notice['rw_notes'][:160]}" if notice.get("rw_notes") else ""))
        # reason / codes
        if verifiable:
            reason_code = "verifiable_located"
            via_note = (f" Companion match(es): {comp_hits}." if comp_hits else "")
            ver_reason = (f"Notice names concrete artefact(s) {targets_out} and pymupdf located them "
                          f"in the local PDF/companions (pages {pages_out}).{via_note}")
            unver_reason = None
        elif external:
            reason_code = "external_editorial_artefact"
            ver_reason = (f"Fraud method #{fid} (ethics/authorship/peer-review) artefact is an external "
                          f"editorial record, not a locatable figure/table in the PDF.")
            unver_reason = ver_reason
        elif category == "C":
            reason_code = "C_blocked_or_missing_notice_token_only"
            ver_reason = ("No usable notice full text (blocked/missing/self-abstract) after the 01 enrichment "
                          "round; only RW tokens/title evidence remain, with no concrete artefact to locate.")
            unver_reason = ver_reason
        elif targets and not located and not comp_located_targets:
            reason_code = "target_named_not_in_pdf"
            ver_reason = (f"Notice names {targets} but pymupdf did not locate them in the local PDF "
                          f"or downloaded companions (named-not-present).")
            unver_reason = ver_reason
        elif category == "B":
            reason_code = "B_generic_no_concrete_artefact"
            ver_reason = ("Notice is readable but generic: no concrete figure/table/statistic artefact "
                          "is named, so there is nothing specific to locate in the PDF.")
            unver_reason = ver_reason
        else:
            reason_code = "no_located_artefact"
            ver_reason = "No concrete artefact could be located in the PDF/companions."
            unver_reason = ver_reason
        pubpeer_url = (notice.get("pubpeer_urls") or [""])[0]
        loci = [{
            "fraud_method_id": fid,
            "modality": modality,
            "verifiable_from_artifacts": verifiable,
            "target_pages": pages_out,
            "target_figures_or_tables": targets_out,
            "located_figures_or_tables": located_out,
            "companion_located": comp_hits,
            "companion_target_matched": bool(comp_hits),
            "refusal_slice": not verifiable,
            "keyword_pages": [],
            "description": desc[:340],
            "verifiable_reason": ver_reason,
            "unverifiable_reason": unver_reason,
            "reason_code": reason_code,
            "source_evidence_url": notice_url_of(notice),
            "source_evidence_url_pubpeer": pubpeer_url,
            "notice_doi": notice.get("notice_doi"),
            "notice_source": notice.get("notice_text_best_source") or notice.get("notice_text_source_init") or "",
            "notice_access_category": category,
            "provenance": "m2_auto_notice_rw_pymupdf_v1",
            "annotation_source": "m2_auto_notice_rw_pymupdf_v1",
            "rule": rule,
            **({"notice_named_targets": targets} if external and targets else {}),
        }]
        provenance = "m2_auto_notice_rw_pymupdf_v1"
        target_pages_main = located_map

    record = {
        "doi": doi,
        "label": "positive",
        "domain": pos.get("domain"),
        "shard": shard,
        "cohort": pos.get("cohort") or notice.get("cohort") or "",
        "modality": pos.get("modality"),
        "title": pos.get("title") or "",
        "journal": pos.get("journal") or "",
        "year": pos.get("year"),
        "license": pos.get("license"),
        "pdf_path": str(pdf_path),
        "pdf_sha256": pos.get("pdf_sha256"),
        "page_count_actual": len(page_texts),
        "page_count_hygiene": pos.get("page_count"),
        "pdf_error": pdf_error,
        "companion_files": [c.name for c in comp_paths],
        "notice_doi": notice.get("notice_doi"),
        "notice_doi_same_as_article": self_abstract,
        "notice_url": notice.get("notice_url") or "",
        "notice_access_category": category,
        "verifiable_paper": any(l.get("verifiable_from_artifacts") for l in loci),
        "refusal_slice": not any(l.get("verifiable_from_artifacts") for l in loci),
        "companion_target_matched": any(l.get("companion_target_matched") for l in loci),
        "audit_priority": {"A": "must_audit_A", "B": "quick_confirm_B", "C": "sample_20pct_C"}[category],
        "pubpeer_urls": notice.get("pubpeer_urls") or [],
        "rw_reason_all": notice.get("rw_reason_all") or "",
        "rw_primary_token": notice.get("rw_primary_token") or "",
        "rw_fid_hint": notice.get("rw_fid_hint"),
        "notice_doi_candidates": notice.get("notice_doi_candidates") or [],
        "rw_notes": notice.get("rw_notes") or "",
        "figure_mentions_field": field_mentions,
        "notice_text_len_init": notice.get("notice_text_init_len") or 0,
        "notice_text_len_enriched": len(best_text),
        "notice_text_best_source": notice.get("notice_text_best_source") or "",
        "enrichment_attempted": bool(notice.get("enrichment_attempted")),
        "enrichment_gained_usable": bool(notice.get("enrichment_gained_usable")),
        "fetch_summary": notice.get("fetch_summary") or {},
        "provenance": provenance,
        "loci": loci,
    }
    diag = {
        "pdf_pages": len(page_texts),
        "pdf_figs_in_text": len({m for pg in page_texts for m in mentions_in_window(pg)
                                if m.startswith("Figure")}),
        "pdf_tables_in_text": len({m for pg in page_texts for m in mentions_in_window(pg)
                                   if m.startswith("Table")}),
        "targets_named": sorted({t for l in loci for t in (l.get("target_figures_or_tables") or [])}),
        "located": sorted({t for l in loci for t in (l.get("located_figures_or_tables") or [])}),
        "companion_hits": [h for l in loci for h in (l.get("companion_located") or [])],
        "category": category,
    }
    return record, diag


# ---------------------------------------------------------------- stats + summary
def cross_counter(records: list[dict], key_fn) -> dict:
    c: collections.Counter = collections.Counter()
    for r in records:
        c[key_fn(r)] += 1
    return dict(sorted(c.items(), key=lambda x: str(x[0])))


def build_stats(records: list[dict], diags: dict[str, dict], enrich_stats: dict) -> dict:
    loci_all = [l for r in records for l in r["loci"]]
    ver_loci = [l for l in loci_all if l.get("verifiable_from_artifacts")]
    papers_ver = [r for r in records if r.get("verifiable_paper")]
    by_dom_mod: dict[str, dict[str, dict[str, int]]] = {}
    for r in records:
        dom = r.get("domain") or "?"
        by_dom_mod.setdefault(dom, {})
        for l in r["loci"]:
            m = l.get("modality") or "?"
            cell = by_dom_mod[dom].setdefault(m, {"loci": 0, "verifiable_loci": 0, "papers": 0})
            cell["loci"] += 1
            cell["verifiable_loci"] += int(bool(l.get("verifiable_from_artifacts")))
        # papers per primary modality cell counted once per paper under its first locus modality
        m0 = (r["loci"][0].get("modality") if r["loci"] else r.get("modality")) or "?"
        by_dom_mod[dom].setdefault(m0, {"loci": 0, "verifiable_loci": 0, "papers": 0})["papers"] += 1
    # cohort x modality (excel_paired vs multimodal_non_excel) breakdowns
    by_cohort_mod: dict[str, dict[str, dict[str, int]]] = {}
    for r in records:
        coh = r.get("cohort") or "?"
        by_cohort_mod.setdefault(coh, {})
        for l in r["loci"]:
            m = l.get("modality") or "?"
            cell = by_cohort_mod[coh].setdefault(m, {"loci": 0, "verifiable_loci": 0, "papers": 0})
            cell["loci"] += 1
            cell["verifiable_loci"] += int(bool(l.get("verifiable_from_artifacts")))
        m0 = (r["loci"][0].get("modality") if r["loci"] else r.get("modality")) or "?"
        by_cohort_mod[coh].setdefault(m0, {"loci": 0, "verifiable_loci": 0, "papers": 0})["papers"] += 1
    # S4 timing medians per category: pilot-20 audited medians as measured in
    # bench_500 M2 (audited_gold_20.json analyst estimates: A 7 / B 4 / C 8 min).
    med = {"A": 7.0, "B": 4.0, "C": 8.0}
    cat_counts = collections.Counter(r["notice_access_category"] for r in records)
    import math
    sampled_c = math.ceil(0.20 * cat_counts.get("C", 0))
    est_minutes = (cat_counts.get("A", 0) * med["A"] + cat_counts.get("B", 0) * med["B"]
                   + sampled_c * med["C"])
    est_minutes_all_c = est_minutes + (cat_counts.get("C", 0) - sampled_c) * med["C"]
    stats = {
        "schema": "m2.gold_stats.v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_papers": len(records),
        "total_loci": len(loci_all),
        "verifiable_loci": len(ver_loci),
        "unverifiable_loci": len(loci_all) - len(ver_loci),
        "verifiable_papers": len(papers_ver),
        "unverifiable_papers_refusal_slice": len(records) - len(papers_ver),
        "papers_by_domain": cross_counter(records, lambda r: r.get("domain")),
        "papers_by_cohort": cross_counter(records, lambda r: r.get("cohort")),
        "verifiable_papers_by_cohort": cross_counter(papers_ver, lambda r: r.get("cohort")),
        "refusal_slice_papers_by_cohort": cross_counter(
            [r for r in records if r.get("refusal_slice")], lambda r: r.get("cohort")),
        "loci_by_cohort": cross_counter(loci_all, lambda l: next(
            (r.get("cohort") for r in records if l in r.get("loci", [])), "?")),
        "verifiable_loci_by_cohort": cross_counter(ver_loci, lambda l: next(
            (r.get("cohort") for r in records if l in r.get("loci", [])), "?")),
        "cohort_x_modality_loci": by_cohort_mod,
        "papers_by_shard_modality": cross_counter(records, lambda r: r.get("modality")),
        "loci_by_modality": cross_counter(loci_all, lambda l: l.get("modality")),
        "verifiable_loci_by_modality": cross_counter(ver_loci, lambda l: l.get("modality")),
        "papers_by_category_ABC": dict(sorted(cat_counts.items())),
        "loci_by_category_ABC": cross_counter(loci_all, lambda l: l.get("notice_access_category")),
        "verifiable_loci_by_category": cross_counter(ver_loci, lambda l: l.get("notice_access_category")),
        "domain_x_modality_loci": by_dom_mod,
        "category_x_modality_papers": {
            cat: cross_counter([r for r in records if r["notice_access_category"] == cat],
                               lambda r: (r["loci"][0].get("modality") if r["loci"] else r.get("modality")))
            for cat in ("A", "B", "C")},
        "unverifiable_reason_codes_loci": cross_counter(
            [l for l in loci_all if not l.get("verifiable_from_artifacts")], lambda l: l.get("reason_code")),
        "fraud_method_top": [
            [int(k), v] for k, v in collections.Counter(l.get("fraud_method_id") for l in loci_all)
            .most_common(20)],
        "fraud_method_distribution_loci": cross_counter(loci_all, lambda l: l.get("fraud_method_id")),
        "papers_with_concrete_targets": sum(1 for r in records
                                            if r["loci"] and any(l.get("target_figures_or_tables") for l in r["loci"])),
        "papers_with_located_targets": sum(1 for r in records
                                           if r["loci"] and any(l.get("located_figures_or_tables") for l in r["loci"])),
        "papers_with_pymupdf_pages": sum(1 for r in records
                                         if r["loci"] and any(l.get("target_pages") for l in r["loci"])),
        "papers_with_pubpeer_url": sum(1 for r in records if r.get("pubpeer_urls")),
        "papers_with_companion_files": sum(1 for r in records if r.get("companion_files")),
        "papers_with_companion_located_hits": sum(1 for d in diags.values() if d.get("companion_hits")),
        "papers_with_companion_target_matched": sum(1 for r in records if r.get("companion_target_matched")),
        "loci_with_companion_target_matched": sum(1 for l in loci_all if l.get("companion_target_matched")),
        "companion_match_via_counts": dict(sorted(collections.Counter(
            h.get("match_via") or "cell_text"
            for r in records for l in r["loci"] for h in (l.get("companion_located") or [])).items())),
        "pilot_inherited_papers": sum(1 for r in records if r.get("provenance") == "pilot_w3_human_audited"),
        "pilot_inherited_loci": sum(1 for l in loci_all if l.get("provenance") == "pilot_w3_human_audited"),
        "enrichment": enrich_stats,
        "audit_priority_counts": cross_counter(records, lambda r: r.get("audit_priority")),
        "s4_workload_estimate": {
            "pilot_analyst_minutes_median_by_category": med,
            "must_audit_A_papers": cat_counts.get("A", 0),
            "quick_confirm_B_papers": cat_counts.get("B", 0),
            "sample_20pct_C_papers_sampled": sampled_c,
            "sample_20pct_C_papers_total": cat_counts.get("C", 0),
            "estimated_minutes_sampled_plan": round(est_minutes, 1),
            "estimated_hours_sampled_plan": round(est_minutes / 60.0, 2),
            "estimated_minutes_if_all_C_deep_audited": round(est_minutes_all_c, 1),
            "estimated_hours_if_all_C_deep_audited": round(est_minutes_all_c / 60.0, 2),
            "note": "Minutes use pilot-20 audited medians per category measured in bench_500 M2 "
                    "(A 7 / B 4 / C 8 minutes); C sampled plan deep-audits ceil(20% of C) and token-skims the rest.",
        },
        "pdf_localisation": {
            "papers_pdf_opened_ok": sum(1 for r in records if not r.get("pdf_error")),
            "papers_pdf_error": sum(1 for r in records if r.get("pdf_error")),
            "total_pdf_pages": sum(r.get("page_count_actual") or 0 for r in records),
        },
    }
    return stats


def write_summary(stats: dict, records: list[dict]) -> None:
    total = stats["total_papers"]
    cat = stats["papers_by_category_ABC"]
    reason_codes = stats["unverifiable_reason_codes_loci"]
    wl = stats["s4_workload_estimate"]
    cohort_ver = stats.get("verifiable_papers_by_cohort") or {}
    cohort_ref = stats.get("refusal_slice_papers_by_cohort") or {}
    cohort_tot = stats.get("papers_by_cohort") or {}
    self_notice_n = sum(1 for r in records if r.get("notice_doi_same_as_article"))
    cohort_lines = []
    for coh in sorted(cohort_tot):
        cohort_lines.append(
            f"| {coh} | {cohort_tot.get(coh, 0)} | {cohort_ver.get(coh, 0)} | {cohort_ref.get(coh, 0)} |")
    cohort_mod_lines = []
    for coh, mods in sorted((stats.get("cohort_x_modality_loci") or {}).items()):
        for mod, cell in sorted(mods.items()):
            cohort_mod_lines.append(
                f"| {coh} | {mod} | {cell['papers']} | {cell['loci']} | {cell['verifiable_loci']} |")
    fm_lines = "\n".join(f"- #{k}: {v} 条" for k, v in stats["fraud_method_top"][:10])
    rc_lines = "\n".join(f"| `{k}` | {v} |" for k, v in sorted(reason_codes.items(), key=lambda x: -x[1]))
    via = stats.get("companion_match_via_counts") or {}
    via_lines = "\n".join(f"| `{k}` | {v} |" for k, v in sorted(via.items())) or "| （无 companion 命中） | 0 |"
    med = wl["pilot_analyst_minutes_median_by_category"]
    md = f"""# ManuSift val_v2 — M2 gold 位点抽取与 PDF 定位汇总（100 篇正样本）

> 工作流：M2 专员（Stage-2）。脚本 `scripts/01_enrich_notices.py`（通告补抓：Crossref `is-retracted-by` 关系 + notice DOI 记录、EuropePMC、开放出版商页、显式 PubPeer 链接）+ `scripts/02_localize_pdf.py`（位点抽取与 pymupdf 定位）；规则与词表与 bench_500 M2 完全一致（`scripts/_common.py`，含 pool `rw_fid_hint` tie-break）。输出：`gold_loci_100.json`、`gold_stats.json`、`enriched_notices.json`、本文件。输入只读：4 分片 `shard_positives.json`（S1/S2 为 dict 的 `positives` 键、S3/S4 为裸 list，本管线统一处理）、`pools/*_pool.json`、Pilot-50 `retraction_watch.csv`、`pos_pdfs`/`pos_companions`；网络客户端统一走 `val_v2_lib.make_client()`。未运行任何 manusift screening（val_v2 保持 virgin），未修改只读输入，`manifests/` 合入留待协调者与 M1 统一执行。

## 核心数字

| 指标 | 数值 |
|---|---|
| 正样本论文 | {total}（S1 35 + S2 25 + S3 22 + S4 18 全覆盖，doi 索引见 `gold_loci_100.json:by_doi`） |
| 位点 loci 总数 | {stats['total_loci']}（每篇 1 条主位点） |
| `verifiable_from_artifacts=true` 位点 | {stats['verifiable_loci']}（{stats['verifiable_loci']/max(1,stats['total_loci'])*100:.1f}%） |
| `verifiable_paper=true` 论文 | {stats['verifiable_papers']}（{stats['verifiable_papers']/total*100:.1f}%） |
| 拒答切片（论文级 `refusal_slice=true`，无可证位点） | {stats['unverifiable_papers_refusal_slice']}（{stats['unverifiable_papers_refusal_slice']/total*100:.1f}%） |
| 有具体图/表号点名（target）的论文 | {stats['papers_with_concrete_targets']} |
| pymupdf 实证定位到图/表（located）的论文 | {stats['papers_with_located_targets']} |
| 有真实 `target_pages`（1-based，bench_500 schema）的论文 | {stats['papers_with_pymupdf_pages']} |
| `companion_target_matched=true` 论文 / 位点 | {stats.get('papers_with_companion_target_matched', 0)} / {stats.get('loci_with_companion_target_matched', 0)} |
| 含显式 PubPeer 链接的论文 | {stats['papers_with_pubpeer_url']} |
| PDF 实际打开 | {stats['pdf_localisation']['papers_pdf_opened_ok']}/{total}，共 {stats['pdf_localisation']['total_pdf_pages']} 页 |

按 cohort（`excel_paired` 60 = S1+S2；`multimodal_non_excel` 40 = S3+S4）：

| cohort | 论文 | 可证论文 | 拒答切片论文 |
|---|---|---|---|
{chr(10).join(cohort_lines)}

## 通告可得性 A/B/C（与 bench_500 / Pilot gold_audit 同定义）

| 类别 | 定义 | 论文数 | 占比 |
|---|---|---|---|
| A | 通告/证据点名具体图/表/子图/统计 artefact（含 Supplementary 与 Source Data 提及） | {cat.get('A',0)} | {cat.get('A',0)/total*100:.1f}% |
| B | 通告可读但表述泛化、无具体 artefact | {cat.get('B',0)} | {cat.get('B',0)/total*100:.1f}% |
| C | 反爬/缺失，仅 RW Token（补抓后仍无可用正文） | {cat.get('C',0)} | {cat.get('C',0)/total*100:.1f}% |

补抓轮（01）：目标 {stats['enrichment'].get('attempted',0)} 篇（val 分片无初始 `notice_text`，全量补抓），并发真实回新可用正文 {stats['enrichment'].get('gained_usable',0)} 篇；来源覆盖 Crossref（article 的 `is-retracted-by` 关系 + notice DOI 摘要）+ EuropePMC（含 PMC fullTextXML）+ 开放出版商 HTML（Springer/Nature/PLOS/BMC/Frontiers/MDPI/Cureus/eLife/PubPeer）+ 显式 PubPeer 页，403/反爬快速跳过并记 `fetch_summary`，无任何 CAPTCHA/paywall 绕过。

## `verifiable_from_artifacts` 实测分布（严格口径，绝不虚标）

判定：通告点名具体 artefact **且** 该 locus 可从本地 PDF 与/或已附 companion 文件核验并被定位（PDF 页码、companion sheet 名/文件名/单元格文本命中），才标 true；伦理（#93）、署名（#88）、同行评审（#89）等外部 artefact 一律 false 并归入拒答切片。不可证构成（按位点）：

| reason_code | 位点数 |
|---|---|
{rc_lines}

companion 命中方式（命中条数，按位点内 hits 计）：

| match_via | 命中数 |
|---|---|
{via_lines}

cohort × modality 位点分布（papers 为该格主位点论文数）：

| cohort | modality（主位点） | papers | loci | verifiable loci |
|---|---|---|---|---|
{chr(10).join(cohort_mod_lines)}

模态汇总（loci）：{json.dumps(stats['loci_by_modality'], ensure_ascii=False)}；可证位点按模态：{json.dumps(stats['verifiable_loci_by_modality'], ensure_ascii=False)}。

PubPeer-100 手法 Top-10（位点数）：

{fm_lines}

## S4 审核队列估算（`audit_priority`）

| 层 | 规则 | 论文数 |
|---|---|---|
| `must_audit_A` | 类别 A 全部（点名 artefact，须逐一复核页码/图号/fid 与 companion 命中） | {cat.get('A',0)} |
| `quick_confirm_B` | 类别 B 快速确认（泛化通告 + fid/token 复核） | {cat.get('B',0)} |
| `sample_20pct_C` | 类别 C 抽 20% 深审（开放出版商页 + PubPeer 原文），其余 token 跳读 | {cat.get('C',0)}（抽 {wl['sample_20pct_C_papers_sampled']}） |

工时按 Pilot-20 人工核验中位分钟（A {med.get('A')} / B {med.get('B')} / C {med.get('C')} 分钟，bench_500 M2 实测口径）：抽审方案约 **{wl['estimated_hours_sampled_plan']} 小时**（{wl['estimated_minutes_sampled_plan']} 分钟）；若 C 全部深审约 {wl['estimated_hours_if_all_C_deep_audited']} 小时。队列优先级建议：① A 类中 `verifiable=true` 论文全审（直接决定定位评分集，含 companion-only 可证者须核 sheet/文件名命中）；② A 类点名未定位者逐一裁决（PDF 版本/OCR/图号写法差异）；③ fid 88/89/93 外部 artefact 论文快审确认不可证理由（记录级 `refusal_slice=true`）；④ C 类抽样按 cohort×modality 分层且纳入全部含 PubPeer 链接的 C 论文。

## 方法与陷阱记录（供 M1 合入与 S4 复核）

- **主位点口径**：每篇 1 条主位点（`target_figures_or_tables` 可含多个图/表，含 Figure/Table/Supplementary Figure/Table/Source Data 提及）；RW 第二模态 token 不另立 locus，原文存于记录级 `rw_reason_all`。`fraud_method_id` 选择顺序与 bench_500 一致：通告/RW 强关键词细则（`_common.choose_fraud_method`）> pool `rw_fid_hint`（与 present token fid 一致时）> RW token 映射 > 模态代表值；规则名存于 locus `rule`。
- **schema 兼容**：`gold_loci_100.json` 顶层 `schema/records/by_doi` 与 bench_500 `gold.v2` 一致（字段为其超集，新增 `cohort`、`refusal_slice`、`companion_target_matched`、`rw_fid_hint`、`notice_doi_candidates` 及 companion hit 的 `match_via`）；`target_pages` 为 1-based（与 bench_500 相同）。companion-only 可证时 `target_pages` 可为空，此时以 `companion_target_matched=true` 与 `companion_located` 命中为准（见 03_verify_gold.py）。
- **companion 匹配**：xlsx 按 workbook.xml sheet 名（如 `Supplementary Table S1`）优先、文件名 token 次之、单元格文本兜底；legacy `.xls` 用字符串解码兜底。仅对本地已附 companion 判定，未附材料不臆测；MOESM 编号不映射表号（避免伪命中）。
- **self-notice**：`notice_doi==doi` 共 {self_notice_n} 篇，其 article abstract 已剔除不用（`notice_doi_same_as_article=true`），补抓不到正文者诚实归 C 并进拒答切片。
- **PubPeer 覆盖口径**：仅计 RW Notes/URLS、分片 `rw_urls` 与 pool 中显式出现的 pubpeer.com 链接，不以搜索页 URL 充数；显式链接页才尝试抓取。
- **无 pilot 继承**：val_v2 排除索引保证与 pilot_50/bench_500 不交叠，全部位点由本管线规则生成（`provenance=m2_auto_notice_rw_pymupdf_v1`）；S4 队列工时沿用 pilot 中位分钟仅作估算，不引入 pilot 内容。

## 产物与复现

- `gold_loci_100.json`：`records`（gold.v2 兼容列表）+ `by_doi`（doi 索引），100 条全覆盖。
- `gold_stats.json`：本文件全部数字的机读版（cohort×modality、A/B/C、可证/拒答切片、reason_code、fid 分布、companion 命中、S4 工时）。
- `enriched_notices.json`（根目录与 `cache/` 镜像）+ `cache/enrich/*.json`：每篇补抓原始结果与选定正文来源，可逐篇审计。
- 复现：`.venv\\Scripts\\python.exe benchmarks\\val_v2\\workstreams\\gold_v2\\scripts\\01_enrich_notices.py` 然后 `...\\02_localize_pdf.py` 再 `...\\03_verify_gold.py`（01 有逐 DOI 缓存，重跑不刷网络）。
"""
    OUT_SUMMARY.write_text(md, encoding="utf-8")


def main() -> int:
    t0 = time.time()
    positives, _notices_raw = load_all()
    enriched_path = ENRICHED if ENRICHED.exists() else ENRICHED_ROOT
    enrich_doc = json.loads(enriched_path.read_text(encoding="utf-8"))
    notices: dict[str, dict] = enrich_doc.get("by_doi") or {}
    records: list[dict] = []
    diags: dict[str, dict] = {}
    for doi in sorted(positives):
        pos = positives[doi]
        notice = notices.get(doi) or {}
        rec, diag = build_record(pos, notice)
        records.append(rec)
        diags[doi] = diag
        if len(records) % 25 == 0:
            print(f"[localize] {len(records)}/{len(positives)}", flush=True)
    assert len(records) == len(positives), (len(records), len(positives))
    assert len({r["doi"] for r in records}) == len(positives)
    stats = build_stats(records, diags, enrich_doc.get("stats") or {})
    out_doc = {
        "schema": "gold.v2",
        "generated_by": "gold_v2/scripts/02_localize_pdf.py (M2)",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "n_records": len(records),
        "records": records,
        "by_doi": {r["doi"]: r for r in records},
    }
    OUT_LOCI.write_text(json.dumps(out_doc, ensure_ascii=False, indent=1), encoding="utf-8")
    OUT_STATS.write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    write_summary(stats, records)
    print(f"[localize] wrote {OUT_LOCI} records={len(records)} loci={stats['total_loci']} "
          f"verifiable_loci={stats['verifiable_loci']} verifiable_papers={stats['verifiable_papers']} "
          f"ABC={stats['papers_by_category_ABC']} runtime={round(time.time()-t0,1)}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


