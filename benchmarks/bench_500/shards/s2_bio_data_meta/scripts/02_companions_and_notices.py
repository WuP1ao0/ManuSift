"""Shard 2 step 2+3: companion (Source Data) enhancement + retraction-notice enrichment.

Writes only inside shards/s2_bio_data_meta/:
  - companions/ (EuropePMC supplementaryFiles zips, filtered xlsx/xls/csv/tsv/pdf/docx)
  - shard_positives.json (companion_files updated)
  - shard_notices.json
  - shard_funnel.json (with_companions_count updated)
Sources: EuropePMC supplementaryFiles + EuropePMC search/fullTextXML, Crossref works,
publisher landing page (doi.org redirect). No paywall/CAPTCHA bypass: public APIs only.
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

SHARD_DIR = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s2_bio_data_meta")
POOL_PATH = Path(r"D:\ManuSift\benchmarks\bench_500\shard_pools\s2_bio_data_meta_pool.json")
COMP_DIR = SHARD_DIR / "companions"
COMP_DIR.mkdir(parents=True, exist_ok=True)

TAG_RE = re.compile(r"<[^>]+>")
PUBPEER_RE = re.compile(r"https?://(?:www\.)?pubpeer\.com/[^\s\"'\<\])]+")
FIG_RE = re.compile(
    r"\b(?:Fig\.?|Figure|Table|Panel|Figs\.?|Figures|Tables)\s*"
    r"(?:[0-9]+[A-Za-z]?(?:\s*(?:-|–|,|and|&)\s*[0-9]+[A-Za-z]?)*)",
    re.I,
)


def strip_html(s: str) -> str:
    s = re.sub(r"</(p|div|li|h\d|tr)>", "\n", s, flags=re.I)
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", s, flags=re.I | re.S)
    s = TAG_RE.sub(" ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def pmcid_short(pmcid: str | None) -> str | None:
    if not pmcid:
        return None
    pid = str(pmcid).split("/")[-1].strip()
    if not pid:
        return None
    if not pid.upper().startswith("PMC"):
        pid = "PMC" + pid
    return pid


def epmc_search(client, query: str, page_size: int = 5) -> list[dict]:
    try:
        r = client.get(
            "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            params={"query": query, "format": "json", "resultType": "core", "pageSize": page_size},
        )
        if r.status_code == 200:
            return ((r.json().get("resultList") or {}).get("result") or [])
    except Exception:
        pass
    return []


def fetch_companions_for(pos: dict) -> tuple[str, list[str], str | None, str]:
    """Return (doi, saved_files, pmcid_used, note)."""
    doi = pos["doi"]
    tag = sl.short_hash(doi)
    pmcid = pmcid_short(pos.get("pmcid"))
    with sl.make_client(90.0) as client:
        if not pmcid:
            res = epmc_search(client, f'DOI:"{doi}"', 3)
            for x in res:
                if pmcid_short(x.get("pmcid")):
                    pmcid = pmcid_short(x.get("pmcid"))
                    break
        if not pmcid:
            return doi, [], None, "no_pmcid_found"
        try:
            r = client.get(
                f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/supplementaryFiles"
            )
        except Exception as exc:
            return doi, [], pmcid, f"suppl_fetch_err:{type(exc).__name__}"
        if r.status_code != 200 or len(r.content) < 200:
            return doi, [], pmcid, f"suppl_http_{r.status_code}_{len(r.content)}b"
        saved: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                for info in zf.infolist()[:40]:
                    nm = Path(info.filename).name
                    if not nm or info.is_dir():
                        continue
                    low = nm.lower()
                    if not low.endswith((".xlsx", ".xls", ".csv", ".tsv", ".pdf", ".docx")):
                        continue
                    if info.file_size > 25_000_000 or info.file_size == 0:
                        continue
                    dest = COMP_DIR / f"{tag}__{re.sub(r'[^A-Za-z0-9._-]+', '_', nm)[:100]}"
                    if not dest.exists():
                        dest.write_bytes(zf.read(info.filename))
                    saved.append(str(dest))
        except Exception as exc:
            return doi, saved, pmcid, f"zip_err:{type(exc).__name__}"
        return doi, saved, pmcid, f"ok_zip_{len(r.content)}b"


def crossref_work(client, doi: str) -> dict | None:
    try:
        r = client.get(f"https://api.crossref.org/works/{doi}", headers={"Accept": "application/json"})
        if r.status_code == 200:
            return r.json().get("message") or {}
    except Exception:
        pass
    return None


def find_notice_doi_fallback(client, pos: dict) -> str | None:
    """For pilot seeds lacking notice_doi: Crossref relation / OpenAlex cites search."""
    doi = pos["doi"]
    title = pos.get("title") or ""
    # 1) Crossref relation on the retracted work itself
    m = crossref_work(client, doi)
    if m:
        rel = m.get("relation") or {}
        for key in ("is-retraction-of", "has-retraction", "is-update-of"):
            for item in rel.get(key, []) or []:
                nd = sl.norm_doi(item.get("id") or item.get("resource") or "")
                if nd and nd != doi:
                    return nd
        # Crossref 'update-to' style fields sometimes present
        for upd in m.get("updated-by") or []:
            nd = sl.norm_doi(upd.get("DOI") or upd.get("doi") or "")
            if nd:
                return nd
    # 2) OpenAlex: works citing the original OA work whose title says retract*
    try:
        r = client.get(
            "https://api.openalex.org/works",
            params={
                "filter": f"doi:{doi}",
                "select": "id,doi,title",
                "mailto": sl.OPENALEX_MAILTO,
            },
        )
        if r.status_code == 200:
            results = (r.json().get("results") or [])
            oid = (results[0].get("id") or "").split("/")[-1] if results else ""
            if oid:
                r2 = client.get(
                    "https://api.openalex.org/works",
                    params={
                        "filter": f"cites:{oid}",
                        "select": "id,doi,title",
                        "per-page": 25,
                        "mailto": sl.OPENALEX_MAILTO,
                    },
                )
                if r2.status_code == 200:
                    for w in (r2.json().get("results") or []):
                        t = (w.get("title") or "").lower()
                        nd = sl.norm_doi(w.get("doi"))
                        if nd and ("retract" in t or "withdraw" in t or "expression of concern" in t):
                            return nd
    except Exception:
        pass
    # 3) Crossref bibliographic query on title + retraction
    if title:
        try:
            r = client.get(
                "https://api.crossref.org/works",
                params={
                    "query.bibliographic": f"{title} retraction",
                    "rows": 5,
                    "select": "DOI,title,relation",
                },
            )
            if r.status_code == 200:
                for item in (r.json().get("message", {}).get("items") or []):
                    t = " ".join(item.get("title") or []).lower()
                    nd = sl.norm_doi(item.get("DOI"))
                    rels = json.dumps(item.get("relation") or {}).lower()
                    if nd and ("retract" in t or "withdraw" in t) and (doi in rels or "retract" in t):
                        return nd
        except Exception:
            pass
    return None


def fetch_notice(pos: dict, cand_notice: str | None, rw_blob: str) -> dict:
    doi = pos["doi"]
    mod = pos.get("modality")
    notice_doi = cand_notice or pos.get("notice_doi")
    texts: list[tuple[str, str]] = []  # (source, text)
    notice_url = f"https://doi.org/{notice_doi}" if notice_doi else ""
    epmc_pmcid = None
    epmc_title = ""
    with sl.make_client(30.0) as client:
        if not notice_doi:
            notice_doi = find_notice_doi_fallback(client, pos)
            if notice_doi:
                notice_url = f"https://doi.org/{notice_doi}"
        if notice_doi:
            m = crossref_work(client, notice_doi)
            if m:
                url = m.get("URL") or ""
                if url:
                    notice_url = url
                titles = " ".join(m.get("title") or [])
                abstract = strip_html(m.get("abstract") or "")
                body = (titles + "\n" + abstract).strip() if abstract else titles
                if body:
                    texts.append(("crossref", body[:8000]))
            res = epmc_search(client, f'DOI:"{notice_doi}"', 3)
            for x in res:
                if sl.norm_doi(x.get("doi")) == sl.norm_doi(notice_doi):
                    epmc_pmcid = pmcid_short(x.get("pmcid"))
                    epmc_title = x.get("title") or ""
                    abst = strip_html(x.get("abstractText") or "")
                    if abst:
                        texts.append(("europepmc_abstract", abst[:8000]))
                    for u in ((x.get("fullTextUrlList") or {}).get("fullTextUrl") or []):
                        if u.get("url"):
                            notice_url = notice_url or u["url"]
                    break
            if epmc_pmcid:
                try:
                    r = client.get(
                        f"https://www.ebi.ac.uk/europepmc/webservices/rest/{epmc_pmcid}/fullTextXML"
                    )
                    if r.status_code == 200 and len(r.content) > 500:
                        txt = strip_html(r.text)
                        # keep the part around "retract" if very long
                        idx = txt.lower().find("retract")
                        if idx > 2000:
                            txt = txt[max(0, idx - 500): idx + 7500]
                        texts.append(("europepmc_fulltextxml", txt[:8000]))
                except Exception:
                    pass
            if not any("retract" in t.lower() or "withdraw" in t.lower() for _, t in texts):
                # Publisher landing page (public html only; no auth/paywall bypass)
                try:
                    r = client.get(f"https://doi.org/{notice_doi}")
                    if r.status_code == 200 and "html" in (r.headers.get("content-type") or ""):
                        txt = strip_html(r.text)
                        if "retract" in txt.lower() or "withdraw" in txt.lower():
                            texts.append(("publisher_landing", txt[:8000]))
                            if not notice_url:
                                notice_url = str(r.url)
                except Exception:
                    pass
        else:
            # No notice DOI found: fall back to EuropePMC record for the original work
            res = epmc_search(client, f'DOI:"{doi}"', 3)
            for x in res:
                abst = strip_html(x.get("abstractText") or "")
                if abst:
                    texts.append(("europepmc_original_abstract", abst[:8000]))
                break
    # choose longest meaningful text (prefer ones mentioning retraction)
    def score(t: tuple[str, str]) -> tuple[int, int]:
        return (1 if ("retract" in t[1].lower() or "withdraw" in t[1].lower()) else 0, len(t[1]))

    texts_sorted = sorted(texts, key=score, reverse=True)
    notice_text = texts_sorted[0][1] if texts_sorted else ""
    sources = [s for s, _ in texts_sorted]
    blob_all = rw_blob + "\n" + notice_text + "\n" + "\n".join(t for _, t in texts)
    pubpeer = sorted(set(PUBPEER_RE.findall(blob_all)))
    fig_mentions: list[str] = []
    seen = set()
    for mobj in FIG_RE.finditer(blob_all):
        v = re.sub(r"\s+", " ", mobj.group(0)).strip()
        if v.lower() not in seen:
            seen.add(v.lower())
            fig_mentions.append(v)
        if len(fig_mentions) >= 20:
            break
    # sentences mentioning figure/table in notice text (extra evidence)
    return {
        "doi": doi,
        "modality": mod,
        "notice_doi": notice_doi,
        "notice_url": notice_url,
        "notice_text": notice_text,
        "notice_sources": sources,
        "epmc_notice_pmcid": epmc_pmcid,
        "epmc_notice_title": epmc_title,
        "pubpeer_urls": pubpeer,
        "figure_mentions": fig_mentions,
    }


def write_atomic(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def main() -> int:
    pool = json.loads(POOL_PATH.read_text(encoding="utf-8"))
    cand_by_doi = {c["doi"]: c for c in pool.get("candidates", [])}
    manifest = json.loads((SHARD_DIR / "shard_positives.json").read_text(encoding="utf-8"))
    positives: list[dict] = manifest["positives"]
    print(f"loaded {len(positives)} positives", flush=True)

    # ---- Step 2: companions for ALL positives (table_source_data is the priority subset) ----
    # Process table_source_data first, then the rest; all go through the same EuropePMC path.
    ordered = sorted(positives, key=lambda p: (0 if p.get("modality") == "table_source_data" else 1))
    comp_results: dict[str, tuple[list[str], str | None, str]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_companions_for, p): p["doi"] for p in ordered}
        done = 0
        for fut in concurrent.futures.as_completed(futs):
            doi, saved, pmcid_used, note = fut.result()
            comp_results[doi] = (saved, pmcid_used, note)
            done += 1
            print(f"companions {done}/{len(ordered)} {doi} -> {len(saved)} files ({note})", flush=True)

    for p in positives:
        saved, pmcid_used, _note = comp_results.get(p["doi"], ([], None, ""))
        existing = list(p.get("companion_files") or [])
        merged = sorted(set(existing) | set(saved))
        p["companion_files"] = merged
        if pmcid_used and not p.get("pmcid"):
            p["pmcid"] = f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid_used.replace('PMC', '')}"
        p["companion_pmcid_used"] = pmcid_used
        p["companion_fetch_note"] = _note

    write_atomic(SHARD_DIR / "shard_positives.json", manifest)
    table_pos = [p for p in positives if p.get("modality") == "table_source_data"]
    print(
        f"companions done: with_companions={sum(1 for p in positives if p.get('companion_files'))}/67 "
        f"table_with={sum(1 for p in table_pos if p.get('companion_files'))}/25 "
        f"total_files={len(list(COMP_DIR.iterdir()))}",
        flush=True,
    )

    # ---- Step 3: notices for all 67 ----
    def rw_blob(p: dict) -> str:
        cand = cand_by_doi.get(p["doi"], {})
        parts = [
            str(p.get("rw_notes") or cand.get("rw_notes") or ""),
            str(p.get("rw_urls") or cand.get("rw_urls") or ""),
            str(p.get("rw_reason_all") or cand.get("rw_reason_all") or ""),
            str(p.get("rw_primary_token") or cand.get("rw_primary_token") or ""),
        ]
        return "\n".join(parts)

    notices: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {}
        for p in positives:
            cand = cand_by_doi.get(p["doi"], {})
            nd = p.get("notice_doi") or cand.get("notice_doi")
            futs[ex.submit(fetch_notice, p, nd, rw_blob(p))] = p["doi"]
        done = 0
        for fut in concurrent.futures.as_completed(futs):
            rec = fut.result()
            notices.append(rec)
            done += 1
            print(
                f"notices {done}/67 {rec['doi']} notice_doi={rec['notice_doi']} "
                f"text_len={len(rec['notice_text'])} pubpeer={len(rec['pubpeer_urls'])} figs={len(rec['figure_mentions'])}",
                flush=True,
            )
    notices.sort(key=lambda r: (r.get("modality") or "", r["doi"]))
    write_atomic(
        SHARD_DIR / "shard_notices.json",
        {
            "shard": "s2_bio_data_meta",
            "domain": "biomedical_life",
            "count": len(notices),
            "with_notice_doi": sum(1 for n in notices if n.get("notice_doi")),
            "with_notice_text": sum(1 for n in notices if n.get("notice_text")),
            "with_pubpeer": sum(1 for n in notices if n.get("pubpeer_urls")),
            "with_figure_mentions": sum(1 for n in notices if n.get("figure_mentions")),
            "notices": notices,
        },
    )

    # ---- update funnel companion counts ----
    funnel_path = SHARD_DIR / "shard_funnel.json"
    funnel = json.loads(funnel_path.read_text(encoding="utf-8"))
    funnel["with_companions_count"] = sum(1 for p in positives if p.get("companion_files"))
    funnel["companions_by_modality"] = dict(
        Counter(p.get("modality") for p in positives if p.get("companion_files"))
    )
    funnel["companion_files_total"] = sum(len(p.get("companion_files") or []) for p in positives)
    funnel["companion_files_table_source_data"] = sum(
        len(p.get("companion_files") or []) for p in table_pos
    )
    funnel["notices_with_doi"] = sum(1 for n in notices if n.get("notice_doi"))
    funnel["notices_with_text"] = sum(1 for n in notices if n.get("notice_text"))
    funnel["notices_with_pubpeer"] = sum(1 for n in notices if n.get("pubpeer_urls"))
    write_atomic(funnel_path, funnel)
    print("DONE companions+notices", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
