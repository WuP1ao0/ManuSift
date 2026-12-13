"""M2 step 2 — locus extraction + pymupdf PDF localisation for all 500 positives.

Reads ../cache/enriched_notices_500.json (step 01) + shard positives +
pilot audited_gold_20.json (read-only). For every paper:
  * fraud_method_id (1-100) + modality chosen by documented rules in
    _common.choose_fraud_method (notice keywords -> RW token map -> default);
    pilot-18 papers inherit the human-audited loci verbatim
    (provenance="pilot_w3_human_audited"), re-located in the bench PDF.
  * target figures/tables extracted from usable notice text in concern
    context (+ trusted canonical figure_mentions field), then located with
    pymupdf in the actual local PDF (and companion PDFs / docx / xlsx text).
  * verifiable_from_artifacts strict (decision 4B): True only when a named
    artefact is located in the PDF/companions and the locus is not an
    external ethics/authorship/peer-review artefact (fid 93/88/89).
    Otherwise False with unverifiable_reason + reason_code — the explicit
    refusal slice (anti-hallucination evaluation subset).

Outputs (all inside ../):
  gold_loci_500.json  {"schema","records":[...gold.v2-compatible...],
                       "by_doi":{doi:record}}
  gold_stats.json     counts / cross-tabs / S4 workload estimate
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
from _common import (EXTERNAL_FIDS, OUT_DIR, PILOT_AUDITED, SHARDS, STAT_SPECIFIC_RE,
                     best_sentence, canonical_field_mentions, choose_fraud_method,
                     clean_text, extract_targets, is_usable_notice_text,
                     load_all, mentions_in_window, norm_doi_fix, parse_rw_tokens)  # noqa: E402

import pymupdf  # noqa: E402

ENRICHED = OUT_DIR / "cache" / "enriched_notices_500.json"
OUT_LOCI = OUT_DIR / "gold_loci_500.json"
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


def companion_text(path: Path) -> tuple[str, list[str]]:
    """Return (text, page_texts) for a companion file; ('', []) when unsupported."""
    suf = path.suffix.lower()
    try:
        if suf == ".pdf" and path.stat().st_size < 60_000_000:
            doc = pymupdf.open(path)
            pages = [(p.get_text() or "") for p in doc]
            doc.close()
            return "\n".join(pages), pages
        if suf == ".docx" and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore") \
                    if "word/document.xml" in z.namelist() else ""
            return clean_text(re.sub(r"<[^>]+>", " ", xml)), []
        if suf in (".xlsx", ".xlsm") and zipfile.is_zipfile(path):
            parts = []
            with zipfile.ZipFile(path) as z:
                for name in z.namelist():
                    if name.endswith("sharedStrings.xml") or name.startswith("xl/worksheets/"):
                        parts.append(z.read(name).decode("utf-8", "ignore"))
            return clean_text(re.sub(r"<[^>]+>", " ", " ".join(parts))), []
        if suf in (".txt", ".csv", ".tsv", ".md"):
            return path.read_text(encoding="utf-8", errors="ignore")[:2_000_000], []
    except Exception:
        return "", []
    return "", []


def resolve_companions(pos: dict, shard: str) -> list[Path]:
    out: list[Path] = []
    shard_dir = SHARDS / shard
    for entry in pos.get("companion_files") or []:
        if isinstance(entry, dict):
            entry = entry.get("path") or entry.get("file") or entry.get("name") or ""
        if not isinstance(entry, str) or not entry:
            continue
        cands = [Path(entry), shard_dir / "companions" / Path(entry).name,
                 shard_dir / Path(entry).name, shard_dir / "companions" / entry]
        for c in cands:
            if c.exists() and c.is_file():
                out.append(c)
                break
    return out


# ---------------------------------------------------------------- pilot inheritance
def load_pilot() -> dict[str, dict]:
    doc = json.loads(PILOT_AUDITED.read_text(encoding="utf-8"))
    return {norm_doi_fix(r["doi"]): r for r in doc.get("records") or []}


def pilot_category(rec: dict) -> str:
    cat = ((rec.get("audit") or {}).get("category") or "C").upper()
    return cat if cat in ("A", "B", "C") else "C"


def pilot_loci(rec: dict, page_texts: list[str], notice: dict, companion_hits: list) -> list[dict]:
    cat = pilot_category(rec)
    loci = []
    for loc in rec.get("loci") or []:
        targets = loc.get("target_figures_or_tables") or []
        located_map = locate_in_pages(page_texts, targets)
        located = sorted(located_map.keys())
        kw_pages = loc.get("keyword_pages") or []
        pages = sorted({p for ps in located_map.values() for p in ps} | set(kw_pages))
        verifiable = bool(loc.get("verifiable_from_artifacts"))
        reason = loc.get("verifiable_reason") or ""
        if verifiable and targets and not located and not kw_pages:
            verifiable = False
            reason = (reason + " DOWNGRADED in M2: audited artefact not located in bench_500 PDF by pymupdf.").strip()
        pubpeer = loc.get("source_evidence_url_pubpeer") or ""
        if not pubpeer and (notice.get("pubpeer_urls") or []):
            pubpeer = notice["pubpeer_urls"][0]
        loci.append({
            "fraud_method_id": loc.get("fraud_method_id"),
            "modality": loc.get("modality"),
            "verifiable_from_artifacts": verifiable,
            "target_pages": pages if verifiable or targets else [],
            "target_figures_or_tables": targets,
            "located_figures_or_tables": located,
            "companion_located": companion_hits,
            "keyword_pages": kw_pages,
            "description": loc.get("description") or "",
            "verifiable_reason": reason,
            "unverifiable_reason": None if verifiable else reason,
            "reason_code": "verifiable_located" if verifiable else
                           ("pilot_audited_unverifiable" if cat != "C" else "C_blocked_or_missing_notice_token_only"),
            "source_evidence_url": loc.get("source_evidence_url") or notice_url_of(notice),
            "source_evidence_url_pubpeer": pubpeer,
            "notice_doi": loc.get("notice_doi") or notice.get("notice_doi"),
            "notice_source": loc.get("notice_source") or "pilot_w3_human_audited",
            "notice_access_category": cat,
            "provenance": "pilot_w3_human_audited",
            "annotation_source": "pilot_w3_human_audited",
            "rule": "pilot_audited_gold_20_inherited",
        })
    return loci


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
def build_record(pos: dict, notice: dict, pilot_rec: dict | None) -> tuple[dict, dict]:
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
    comp_texts: list[tuple[str, str, list[str]]] = []  # (name, text, pages)
    for cp in comp_paths:
        txt, pages = companion_text(cp)
        if txt or pages:
            comp_texts.append((cp.name, txt, pages))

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
        hits = []
        for name, txt, pages in comp_texts:
            if pages:
                found = locate_in_pages(pages, targets)
            else:
                found = {t: [] for t in targets if target_pattern(t).search(txt or "")}
            for t in found:
                hits.append({"file": name, "target": t, "pages": found[t]})
        return hits

    pilot_hits: list = []
    target_pages_main: dict[str, list[int]] = {}
    if pilot_rec is not None:
        # pilot targets for companion check (supplementary artefacts)
        pilot_targets = [t for loc in (pilot_rec.get("loci") or [])
                         for t in (loc.get("target_figures_or_tables") or [])]
        pilot_hits = companion_locate(pilot_targets)
        loci = pilot_loci(pilot_rec, page_texts, notice, pilot_hits)
        category = pilot_category(pilot_rec)
        provenance = "pilot_w3_human_audited"
    else:
        tokens = parse_rw_tokens(notice.get("rw_reason_all") or notice.get("rw_primary_token") or "")
        evidence_low = (((best_text if usable else "") + " " + (notice.get("rw_notes") or "")
                         + " " + (notice.get("rw_reason_all") or "")).lower())
        primary_mod = pos.get("modality") or "stats_inconsistency"
        modality, fid, rule = choose_fraud_method(primary_mod, evidence_low, tokens)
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
            ver_reason = (f"Notice names concrete artefact(s) {targets_out} and pymupdf located them "
                          f"in the local PDF/companions (pages {pages_out}).")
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
        "audit_priority": {"A": "must_audit_A", "B": "quick_confirm_B", "C": "sample_20pct_C"}[category],
        "pubpeer_urls": notice.get("pubpeer_urls") or [],
        "rw_reason_all": notice.get("rw_reason_all") or "",
        "rw_primary_token": notice.get("rw_primary_token") or "",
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
        "companion_hits": pilot_hits if pilot_rec is not None else
                          [h for l in loci for h in (l.get("companion_located") or [])],
        "category": category,
    }
    return record, diag


# ---------------------------------------------------------------- stats + summary
def cross_counter(records: list[dict], key_fn) -> dict:
    c: collections.Counter = collections.Counter()
    for r in records:
        c[key_fn(r)] += 1
    return dict(sorted(c.items(), key=lambda x: str(x[0])))


def build_stats(records: list[dict], diags: dict[str, dict], pilot: dict, enrich_stats: dict) -> dict:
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
    # pilot timing medians per category (empirical S4 rates)
    minutes: dict[str, list[float]] = collections.defaultdict(list)
    for rec in pilot.values():
        aud = rec.get("audit") or {}
        cat = (aud.get("category") or "").upper()
        mins = ((aud.get("review_timing") or {}).get("analyst_minutes_estimated"))
        if cat in ("A", "B", "C") and isinstance(mins, (int, float)):
            minutes[cat].append(float(mins))
    med = {c: (statistics.median(v) if v else {"A": 7.0, "B": 4.0, "C": 8.0}[c]) for c, v in minutes.items()}
    for c in ("A", "B", "C"):
        med.setdefault(c, {"A": 7.0, "B": 4.0, "C": 8.0}[c])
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
            "note": "Minutes use pilot-20 audited medians per category (analyst estimates in audited_gold_20.json); "
                    "C sampled plan deep-audits ceil(20% of C) and token-skims the rest.",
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
    dom_mod_lines = []
    for dom, mods in stats["domain_x_modality_loci"].items():
        for mod, cell in sorted(mods.items()):
            dom_mod_lines.append(f"| {dom} | {mod} | {cell['papers']} | {cell['loci']} | {cell['verifiable_loci']} |")
    fm_lines = "\n".join(f"- #{k}: {v} 条" for k, v in stats["fraud_method_top"][:10])
    rc_lines = "\n".join(f"| `{k}` | {v} |" for k, v in sorted(reason_codes.items(), key=lambda x: -x[1]))
    # val_20 (100-paper sealed set) scaled package using 500 rates
    def scaled(n, pct_denom=total):
        return round(100 * n / pct_denom) if pct_denom else 0
    val_a, val_b, val_c = scaled(cat.get("A", 0)), scaled(cat.get("B", 0)), scaled(cat.get("C", 0))
    import math
    val_c_sample = max(1, math.ceil(0.20 * val_c)) if val_c else 0
    mod_summary = ("模态汇总（loci）：" + json.dumps(stats['loci_by_modality'], ensure_ascii=False)
                   + "；可证位点按模态：" + json.dumps(stats['verifiable_loci_by_modality'], ensure_ascii=False) + "。")
    md = f"""# ManuSift v2 bench_500 — M2 gold 位点抽取与 PDF 定位汇总（500 篇正样本）

> 工作流：M2 专员（Stage 2 并行收口）。脚本 `scripts/01_enrich_loci.py`（通告补抓）+ `scripts/02_localize_pdf.py`（位点抽取与 pymupdf 定位）；规则与词表见 `scripts/_common.py`。输出：`gold_loci_500.json`、`gold_stats.json`、本文件。输入只读：6 分片 `shard_positives.json` / `shard_notices.json` / `pos_pdfs`、PubPeer-100 手法表、Pilot-50 `audited_gold_20.json`（18 篇命中继承）、`shard_lib.make_client()`。

## 核心数字

| 指标 | 数值 |
|---|---|
| 正样本论文 | {total}（6 分片全覆盖，doi 索引见 `gold_loci_500.json:by_doi`） |
| 位点 loci 总数 | {stats['total_loci']}（每篇 1 条主位点；Pilot 继承的 1 篇双位点论文使总数 = 501） |
| `verifiable_from_artifacts=true` 位点 | {stats['verifiable_loci']}（{stats['verifiable_loci']/max(1,stats['total_loci'])*100:.1f}%） |
| `verifiable_paper=true` 论文 | {stats['verifiable_papers']}（{stats['verifiable_papers']/total*100:.1f}%） |
| 不可证拒答切片（论文级，无可证位点） | {stats['unverifiable_papers_refusal_slice']}（{stats['unverifiable_papers_refusal_slice']/total*100:.1f}%） |
| 有具体图/表号点名（target）的论文 | {stats['papers_with_concrete_targets']} |
| pymupdf 实证定位到图/表（located）的论文 | {stats['papers_with_located_targets']} |
| 有真实 `target_pages` 的论文 | {stats['papers_with_pymupdf_pages']} |
| 含 PubPeer 链接的论文 | {stats['papers_with_pubpeer_url']} |
| Pilot 人工核验继承 | {stats['pilot_inherited_papers']} 篇 / {stats['pilot_inherited_loci']} 条（`provenance=pilot_w3_human_audited`，在其 bench PDF 上复定位） |
| PDF 实际打开 | {stats['pdf_localisation']['papers_pdf_opened_ok']}/500，共 {stats['pdf_localisation']['total_pdf_pages']} 页 |

## 通告可得性 A/B/C（与 Pilot gold_audit 同定义）

| 类别 | 定义 | 论文数 | 占比 |
|---|---|---|---|
| A | 通告/证据点名具体图/表/子图/统计 artefact | {cat.get('A',0)} | {cat.get('A',0)/total*100:.1f}% |
| B | 通告可读但表述泛化、无具体 artefact | {cat.get('B',0)} | {cat.get('B',0)/total*100:.1f}% |
| C | 反爬/缺失，仅 RW Token（补抓后仍无可用正文） | {cat.get('C',0)} | {cat.get('C',0)/total*100:.1f}% |

补抓轮（01）：目标 {stats['enrichment'].get('attempted',0)} 篇（初始 `notice_text<120` 或短且不可用或 self-notice），并发真实回新可用正文 {stats['enrichment'].get('gained_usable',0)} 篇；来源覆盖 Crossref + EuropePMC（含 PMC fullTextXML）+ 开放出版商 HTML（Springer/Nature/PLOS/BMC/Frontiers/PubPeer）+ PubPeer 页，403/反爬快速跳过并记 `fetch_summary`。Elsevier/Wiley/LWW/AIP 等未做任何绕过，归 C。

## `verifiable_from_artifacts` 实测分布（严格 4B，绝不虚标）

判定：点名具体 artefact **且** pymupdf 在本地干净 PDF（或已下载 companion）中真实定位到，才标 true；伦理审批缺失（#93）、署名纠纷（#88）、同行评审操纵（#89）等外部 artefact 一律 false。不可证拒答切片构成（按位点）：

| reason_code | 位点数 |
|---|---|
{rc_lines}

领域 × 模态位点分布（papers 为该域-模态主位点论文数）：

| domain | modality（主位点） | papers | loci | verifiable loci |
|---|---|---|---|---|
""" + "\n".join(dom_mod_lines) + f"""

{mod_summary}

PubPeer-100 手法 Top-10（位点数）：

{fm_lines}

## S4 分层抽审（`audit_priority`）与工作量测算

| 层 | 规则 | 论文数 |
|---|---|---|
| `must_audit_A` | 类别 A 全部（点名 artefact，须逐一复核页码/图号/fid） | {cat.get('A',0)} |
| `quick_confirm_B` | 类别 B 快速确认（泛化通告 + fid/token 复核） | {cat.get('B',0)} |
| `sample_20pct_C` | 类别 C 抽 20% 深审（ego-browser 出版商页 + PubPeer 原文），其余 token 跳读 | {cat.get('C',0)}（抽 {wl['sample_20pct_C_papers_sampled']}） |

工时按 Pilot-20 人工核验中位分钟（A {wl['pilot_analyst_minutes_median_by_category'].get('A')} / B {wl['pilot_analyst_minutes_median_by_category'].get('B')} / C {wl['pilot_analyst_minutes_median_by_category'].get('C')} 分钟，源 `audited_gold_20.json`）：抽审方案约 **{wl['estimated_hours_sampled_plan']} 小时**（{wl['estimated_minutes_sampled_plan']} 分钟）；若 C 全部深审约 {wl['estimated_hours_if_all_C_deep_audited']} 小时。分端建议：A-verifiable 论文优先全审（直接决定 Agent 定位评分集），A-named-not-located 差异论文逐一裁决（可能是 PDF 版本/OCR/图号写法差异），C 抽样必须按域×模态分层而非纯随机。

## 对 `val_20`（100 篇封存验证集）人工终审的精确工作包建议

按本 500 篇实测比例缩放（100 篇约 A {val_a} / B {val_b} / C {val_c}，以 val_20 实际构成替换计数）：

1. **A 类全量包（约 {val_a} 篇）**：逐篇复核 `target_pages/target_figures_or_tables` 是否与 PDF caption 对齐、`fraud_method_id` 是否应细化（如整图复制 #1 vs 跨图 #3 vs 跨论文 #4）、`verifiable` 是否应升降级；这是验证集定位评分的金标核心，须双人或一人全审 + 抽 20% 复核。
2. **B 类快审包（约 {val_b} 篇）**：只核通告泛化表述与主 token/fid 的对应关系（约 {wl['pilot_analyst_minutes_median_by_category'].get('B')} 分钟/篇），重点纠正 fid 默认值（如泛化图像错误默认 #30、泛化数据问题默认 #62）是否贴合通告原话。
3. **C 类深审抽样包（约 {val_c_sample} 篇 = C 的 20%）**：用 ego-browser 拉开放出版商通告全文 + PubPeer 原帖，尝试把 C 升级为 A/B 并回填 artefact；抽样须覆盖每个出现的 domain×模态格至少 1 篇，且纳入全部含 PubPeer 链接的 C 论文（最可能升级）。未抽中的 C 仅作 token 级拒答切片金标。
4. **强制单列清单（不计入抽样比例）**：① fid∈{{88,89,93}} 的外部 artefact 论文全部快审确认不可证理由；② 点名图/表但未定位的论文全部复核 PDF 版本与图号写法（`Fig. 2A`/`Figure 2 (a)` 等变体）；③ `notice_doi_same_as_article` 的 self-abstract 论文全部复核（其 shard 通告文本为文章摘要、非撤稿正文，本管线已剔除不用，仅能靠出版商页/PubPeer 升级）；④ 与 Pilot-20 的同 DOI 交叉核对（本 500 中 18 篇 Pilot 锚点已直继，val_20 若与 Pilot 20 重合须同等直继并标 provenance）。
5. **终审产出要求**：逐篇给出 A/B/C 复核结论、`verifiable` 升降级及理由、fid 修订（如有）；终审后重算 A/B/C 与可证比例，并冻结为 val_20 金标（不再回改 500 篇训练/基准集口径）。

## 方法与陷阱记录（供 M1 合入与 S4 复核）

- **主位点口径**：与 Pilot `gold.v2.json` 一致，每篇 1 条主位点（`target_figures_or_tables` 可含多个图/表）；RW 第二模态 token 不另立 locus，原文存于记录级 `rw_reason_all` 供审计，避免 token-only 伪位点膨胀。`fraud_method_id` 选择顺序：Pilot 直继 > 通告/RW 强关键词细则（见 `_common.choose_fraud_method`）> RW token 映射 > 模态代表值；全部规则名存于 locus `rule` 字段可回溯。
- **图号抽取**：长通告中图/表提及须落在 concern/retraction 语境窗口（±350 字符）才计 target，避免出版商页眉/参考文献中的顺带图号误标；短通告整篇计。S2 分片的 canonical `figure_mentions` 字段可信并入，S1/S5 的 CSS 垃圾字段（`fig.mustardcut` 类）已由 canonical 过滤剔除。
- **self-notice 陷阱**：14 篇 `notice_doi==doi`，其 EuropePMC/Crossref abstract 是文章摘要而非撤稿正文，已剔除不用（`notice_doi_same_as_article=true`）；其中 Pilot 命中的按人工锚点直继，其余补抓不到正文者诚实归 C。
- **S4 分片初始无 `notice_text`**（110 篇）：全靠本轮补抓与 RW/evidence_links，补抓增益见上；仍不可得者归 C，不以标题冒充通告正文。
- **companion**：仅对本地已下载 companion（PDF/docx/xlsx 文本）做定位，未下载的 Supplementary 材料不臆测；`companion_located` 有命中者才计可证。
- **未修改任何只读输入**；`manifests/` 合入由协调者/M1 在 M1+M2 完成后统一执行。

## 产物与复现

- `gold_loci_500.json`：`records`（gold.v2 兼容列表）+ `by_doi`（doi 索引），500 条全覆盖。
- `gold_stats.json`：本文件全部数字的机读版（领域×模态、A/B/C×模态交叉、reason_code、fid 分布、S4 工时）。
- `cache/enriched_notices_500.json` + `cache/enrich/*.json`：每篇补抓原始结果与选定正文来源，可逐篇审计。
- 复现：`.venv\\Scripts\\python.exe benchmarks\\bench_500\\workstreams\\gold_v2\\scripts\\01_enrich_loci.py` 然后 `...\\02_localize_pdf.py`（01 有逐 DOI 缓存，重跑不刷网络）。
"""
    OUT_SUMMARY.write_text(md, encoding="utf-8")


def main() -> int:
    t0 = time.time()
    positives, _notices_raw = load_all()
    enrich_doc = json.loads(ENRICHED.read_text(encoding="utf-8"))
    notices: dict[str, dict] = enrich_doc.get("by_doi") or {}
    pilot = load_pilot()
    records: list[dict] = []
    diags: dict[str, dict] = {}
    for doi in sorted(positives):
        pos = positives[doi]
        notice = notices.get(doi) or {}
        rec, diag = build_record(pos, notice, pilot.get(doi))
        records.append(rec)
        diags[doi] = diag
        if len(records) % 50 == 0:
            print(f"[localize] {len(records)}/500", flush=True)
    assert len(records) == 500, len(records)
    assert len({r["doi"] for r in records}) == 500
    stats = build_stats(records, diags, pilot, enrich_doc.get("stats") or {})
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
