"""Experiment 1 (candidate stage) v2 — Retraction Watch (Crossref-hosted) universe.

Primary source: Crossref's public Retraction Watch dataset CSV
(https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv),
which lists OriginalPaperDOI + structured Reason tokens + RetractionDOI.
Modality is assigned by deterministic rules over the RW controlled Reason
vocabulary (see TOKEN_RULES). Candidates are then enriched via batched
OpenAlex DOI lookups (OA status, PDF promise, journal, authors, domain).

No paper is chosen from memory; every DOI traces to RW + OpenAlex records.

Outputs: manifests/candidates.json, manifests/funnel_candidates.json
"""
from __future__ import annotations

import csv
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import DATA, MANIFESTS, doi_of, get_json, load_cache_json, write_json  # noqa: E402
import httpx  # noqa: E402

RW_CSV = DATA / "retraction_watch.csv"
csv.field_size_limit(20_000_000)

# token -> (modality, representative PubPeer fraud id). Priority = list order.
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

SUBJECT_HINT = {
    "(BLS)": "biomedical_life", "(HSC)": "clinical_epi", "(PHY)": "chem_materials",
    "(SOC)": "psych_econ_social", "(B/T)": "cs_ai_eng", "(ENV)": "chem_materials",
    "(HUM)": "psych_econ_social",
}
CS_TOPIC_RE = re.compile(r"computer|artificial intelligence|machine learning|software|signal processing|robotics|cyber|data mining|human.?computer", re.I)
PDF_PROMISE = [("europepmc.org", 5), ("pmc.ncbi.nlm.nih.gov", 5), ("arxiv.org", 5),
               ("biorxiv.org", 4), ("medrxiv.org", 4), ("mdpi.com", 4), ("plos.org", 4),
               ("frontiersin.org", 4), ("nature.com", 3), ("osf.io", 4), ("zenodo.org", 4),
               ("researchsquare.com", 3), (".pdf", 2)]


def classify_reason_tokens(reason: str) -> dict:
    toks = [t.strip() for t in (reason or "").split(";") if t.strip()]
    hits = [(TOKEN_MAP[t][0], TOKEN_MAP[t][1], t) for t in toks if t in TOKEN_MAP]
    if not hits:
        return {"modality": "unclassified", "fraud_method_id": None, "primary_token": "", "all_tokens": toks}
    mod, fid, tok = hits[0]
    return {"modality": mod, "fraud_method_id": fid, "primary_token": tok, "all_tokens": toks,
            "all_hits": [{"modality": h[0], "fraud_method_id": h[1], "token": h[2]} for h in hits]}


def subject_hint(subject: str) -> str:
    for key, dom in SUBJECT_HINT.items():
        if key in (subject or ""):
            return dom
    return "biomedical_life"


def oa_domain(work: dict) -> str:
    dom = (((work.get("primary_topic") or {}).get("domain") or {}).get("display_name") or "")
    topic = ((work.get("primary_topic") or {}).get("display_name") or "")
    field = (((work.get("primary_topic") or {}).get("field") or {}).get("display_name") or "")
    if dom == "Life Sciences":
        return "biomedical_life"
    if dom == "Health Sciences":
        return "clinical_epi"
    if dom == "Social Sciences":
        return "psych_econ_social"
    if dom == "Physical Sciences":
        return "cs_ai_eng" if (CS_TOPIC_RE.search(topic) or field.lower() == "computer science") else "chem_materials"
    return ""


def pdf_promise(work: dict) -> tuple[int, list[str]]:
    urls = []
    for loc in work.get("locations") or []:
        for k in ("pdf_url", "landing_page_url"):
            if loc.get(k):
                urls.append(loc[k])
    if (work.get("open_access") or {}).get("oa_url"):
        urls.append(work["open_access"]["oa_url"])
    score = 0
    for u in urls:
        lu = u.lower()
        score = max(score, max((s for pat, s in PDF_PROMISE if pat in lu), default=0))
        if lu.endswith(".pdf"):
            score = max(score, 3)
    if (work.get("ids") or {}).get("pmcid"):
        score = max(score, 5)
        urls.insert(0, f"europepmc:{work['ids']['pmcid']}")
    return score, urls[:8]


def openalex_by_dois(dois: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    sel = ("id,doi,title,publication_year,authorships,primary_topic,open_access,"
           "locations,ids,is_retracted,primary_location")
    for i in range(0, len(dois), 50):
        chunk = dois[i:i + 50]
        filt = "doi:" + "|".join(chunk)
        params = {"filter": filt, "per-page": 50, "select": sel, "mailto": "benchmark@manusift.example"}
        url = str(httpx.URL("https://api.openalex.org/works", params=params))
        page = load_cache_json(url)
        if page is None:
            try:
                page = get_json(url)
            except Exception as exc:
                print(f"[oa-batch] failed chunk@{i}: {exc}", flush=True)
                continue
        for w in page.get("results") or []:
            d = doi_of(w)
            if d:
                out[d] = w
        print(f"[oa-batch] {min(i+50,len(dois))}/{len(dois)} matched={len(out)}", flush=True)
    return out


def main() -> int:
    t0 = time.time()
    funnel: Counter = Counter()
    if not RW_CSV.exists():
        print("Retraction Watch CSV missing at", RW_CSV, file=sys.stderr)
        return 2
    strata: dict[tuple[str, str], list[dict]] = defaultdict(list)
    with RW_CSV.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            funnel["rw_total"] += 1
            doi = (row.get("OriginalPaperDOI") or "").strip().lower().removeprefix("https://doi.org/")
            if not doi:
                funnel["rw_no_doi"] += 1
                continue
            # RW dates are M/D/YYYY (sometimes YYYY-MM-DD); year is the last 4-digit token
            year = 0
            for tok in re.findall(r"\d{4}", row.get("OriginalPaperDate") or ""):
                year = int(tok)
                break
            if not year:
                m = re.search(r"/(\d{4})", row.get("OriginalPaperDate") or "")
                if m:
                    year = int(m.group(1))
            if year < 2015:
                funnel["rw_pre2015"] += 1
                continue
            cls = classify_reason_tokens(row.get("Reason") or "")
            hint = subject_hint(row.get("Subject") or "")
            rec = {"doi": doi, "rw_hint_domain": hint, "provisional_modality": cls["modality"],
                   "provisional_fraud_method_id": cls["fraud_method_id"],
                   "rw_primary_token": cls.get("primary_token", ""),
                   "rw_reason_all": "; ".join(cls.get("all_tokens") or []),
                   "rw_notes": (row.get("Notes") or "")[:600],
                   "notice_doi": (row.get("RetractionDOI") or "").strip().lower() or None,
                   "notice_source": "retraction_watch_csv",
                   "notice_text": ((row.get("Reason") or "") + " | " + (row.get("Notes") or ""))[:2000],
                   "modality_evidence_snippet": (cls.get("primary_token") or ""),
                   "rw_journal": row.get("Journal") or "", "rw_year": year or None,
                   "rw_subject": (row.get("Subject") or "")[:200],
                   "rw_retraction_date": (row.get("RetractionDate") or "")[:10]}
            strata[(hint, cls["modality"])].append(rec)
            funnel[f"rw_classified_{cls['modality']}"] += 1
    per_stratum_cap = int(sys.argv[1]) if len(sys.argv) > 1 else 45
    selected: list[dict] = []
    for (hint, mod), lst in sorted(strata.items()):
        if mod == "unclassified":
            continue
        lst.sort(key=lambda r: (-(r["rw_year"] or 0), r["doi"]))
        take = lst[:per_stratum_cap]
        selected.extend(take)
        funnel[f"strata_{hint}_{mod}_selected"] = len(take)
        funnel[f"strata_{hint}_{mod}_pool"] = len(lst)
    # dedupe by doi (a paper can appear once in RW; strata keyed unique anyway)
    by_doi: dict[str, dict] = {}
    for r in selected:
        by_doi.setdefault(r["doi"], r)
    selected = list(by_doi.values())
    funnel["strata_unique_selected"] = len(selected)
    oa = openalex_by_dois(sorted(by_doi))
    funnel["openalex_matched"] = len(oa)
    out_records = []
    for rec in selected:
        w = oa.get(rec["doi"])
        if w:
            score, urls = pdf_promise(w)
            journal = ((w.get("primary_location") or {}).get("source") or {})
            rec.update({
                "openalex_id": w.get("id"), "title": w.get("title") or "",
                "publication_year": w.get("publication_year") or rec["rw_year"],
                "pilot_domain": oa_domain(w) or rec["rw_hint_domain"],
                "domain_source": "openalex" if oa_domain(w) else "rw_subject_hint",
                "primary_topic": ((w.get("primary_topic") or {}).get("display_name") or ""),
                "journal": journal.get("display_name") or rec["rw_journal"],
                "journal_source_id": journal.get("id") or "",
                "is_retracted_openalex": bool(w.get("is_retracted")),
                "is_oa_openalex": bool((w.get("open_access") or {}).get("is_oa")),
                "pmcid": (w.get("ids") or {}).get("pmcid"),
                "pdf_promise": score, "oa_urls": urls,
                "authors": [{"id": (a.get("author") or {}).get("id"),
                             "orcid": (a.get("author") or {}).get("orcid"),
                             "name": (a.get("author") or {}).get("display_name")} for a in (w.get("authorships") or [])][:25],
                "institutions": sorted({(inst or {}).get("id") for a in (w.get("authorships") or [])
                                        for inst in (a.get("institutions") or []) if inst.get("id")}),
                "license_urls": [],
            })
            if rec["is_oa_openalex"]:
                funnel["openalex_oa"] += 1
            if score >= 4:
                funnel["pdf_promise_ge4"] += 1
            elif score >= 2:
                funnel["pdf_promise_2to3"] += 1
            else:
                funnel["pdf_promise_le1"] += 1
        else:
            rec.update({"title": "", "publication_year": rec["rw_year"],
                        "pilot_domain": rec["rw_hint_domain"], "domain_source": "rw_subject_hint",
                        "journal": rec["rw_journal"], "journal_source_id": "",
                        "is_retracted_openalex": None, "is_oa_openalex": None,
                        "pmcid": None, "pdf_promise": 0, "oa_urls": [], "authors": [],
                        "institutions": [], "license_urls": []})
            funnel["openalex_unmatched"] += 1
        out_records.append(rec)
    out_records.sort(key=lambda r: (-r["pdf_promise"], r["pilot_domain"], r["provisional_modality"], r["doi"]))
    write_json(MANIFESTS / "candidates.json", {"generated_at_unix": t0, "source": "retraction_watch_csv+openalex", "candidates": out_records})
    write_json(MANIFESTS / "funnel_candidates.json", dict(funnel))
    dom_mod = Counter((r["pilot_domain"], r["provisional_modality"]) for r in out_records)
    for (d, m), n in sorted(dom_mod.items()):
        print(f"[stratum-final] {d} x {m}: {n}")
    print({k: funnel[k] for k in ("rw_total", "rw_pre2015", "strata_unique_selected", "openalex_matched", "openalex_oa", "pdf_promise_ge4", "pdf_promise_2to3", "pdf_promise_le1") if k in funnel})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
