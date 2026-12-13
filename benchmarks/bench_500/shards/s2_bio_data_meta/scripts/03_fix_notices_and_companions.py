"""Shard 2 fix pass:
- retry failed/zero companion fetches (EuropePMC 500 / BadZip / infolist cap) with wider scan
- improve short/self-referential notices via publisher landing-page retract window + Crossref TDM links
Writes only inside shards/s2_bio_data_meta/.
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import re
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

SHARD_DIR = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s2_bio_data_meta")
COMP_DIR = SHARD_DIR / "companions"
TAG_RE = re.compile(r"<[^>]+>")
PUBPEER_RE = re.compile(r"https?://(?:www\.)?pubpeer\.com/[^\s\"'\<\])]+")
FIG_RE = re.compile(
    r"\b(?:Fig\.?|Figure|Table|Panel|Figs\.?|Figures|Tables)\s*"
    r"(?:[0-9]+[A-Za-z]?(?:\s*(?:-|–|,|and|&)\s*[0-9]+[A-Za-z]?)*)",
    re.I,
)
COMP_EXTS = (".xlsx", ".xls", ".csv", ".tsv", ".pdf", ".docx", ".doc")


def strip_html(s: str) -> str:
    s = re.sub(r"</(p|div|li|h\d|tr|section)>", "\n", s, flags=re.I)
    s = re.sub(r"<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", s, flags=re.I | re.S)
    s = TAG_RE.sub(" ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n", s)
    return s.strip()


def retract_window(txt: str, width: int = 4500) -> str:
    low = txt.lower()
    best = -1
    for kw in ("retracted", "retraction", "withdrawn", "withdrawal"):
        i = low.find(kw)
        if i >= 0 and (best < 0 or i < best):
            best = i
    if best < 0:
        return txt[:width]
    start = max(0, best - 600)
    return txt[start:start + width].strip()


def pmcid_short(pmcid):
    if not pmcid:
        return None
    pid = str(pmcid).split("/")[-1].strip()
    if not pid:
        return None
    return pid if pid.upper().startswith("PMC") else "PMC" + pid


def retry_companions(pos: dict) -> tuple[str, list[str], str]:
    doi = pos["doi"]
    tag = sl.short_hash(doi)
    pmcid = pmcid_short(pos.get("pmcid") or pos.get("companion_pmcid_used"))
    if not pmcid:
        return doi, [], "retry_no_pmcid"
    with sl.make_client(120.0) as client:
        for attempt in range(2):
            try:
                r = client.get(
                    f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/supplementaryFiles"
                )
            except Exception as exc:
                if attempt == 0:
                    time.sleep(2)
                    continue
                return doi, [], f"retry_err:{type(exc).__name__}"
            if r.status_code == 200 and len(r.content) > 200:
                saved = []
                try:
                    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                        for info in zf.infolist():  # full scan, no cap
                            nm = Path(info.filename).name
                            if not nm or info.is_dir():
                                continue
                            if not nm.lower().endswith(COMP_EXTS):
                                continue
                            if info.file_size > 25_000_000 or info.file_size == 0:
                                continue
                            dest = COMP_DIR / f"{tag}__{re.sub(r'[^A-Za-z0-9._-]+', '_', nm)[:100]}"
                            if not dest.exists():
                                dest.write_bytes(zf.read(info.filename))
                            saved.append(str(dest))
                except Exception as exc:
                    return doi, [], f"retry_zip_err:{type(exc).__name__}"
                return doi, saved, f"retry_ok_zip_{len(r.content)}b_entries_scanned"
            time.sleep(2)
        return doi, [], "retry_http_fail_after_2"


def publisher_window(client, notice_doi: str) -> tuple[str, str]:
    """Return (window_text, final_url)."""
    try:
        r = client.get(f"https://doi.org/{notice_doi}")
    except Exception:
        return "", ""
    if r.status_code != 200:
        return "", str(r.url) if hasattr(r, "url") else ""
    ct = (r.headers.get("content-type") or "").lower()
    final_url = str(r.url)
    if "pdf" in ct and r.content[:5] == b"%PDF-":
        try:
            import pymupdf

            doc = pymupdf.open(stream=r.content, filetype="pdf")
            txt = "\n".join(p.get_text("text") or "" for p in doc[:6])
            return retract_window(txt), final_url
        except Exception:
            return "", final_url
    txt = strip_html(r.text)
    if "retract" in txt.lower() or "withdraw" in txt.lower():
        return retract_window(txt), final_url
    return "", final_url


def crossref_tdm_window(client, notice_doi: str) -> str:
    try:
        r = client.get(f"https://api.crossref.org/works/{notice_doi}", headers={"Accept": "application/json"})
        if r.status_code != 200:
            return ""
        msg = r.json().get("message") or {}
    except Exception:
        return ""
    for link in (msg.get("link") or [])[:4]:
        url = link.get("URL") or ""
        if not url:
            continue
        try:
            rr = client.get(url)
        except Exception:
            continue
        if rr.status_code != 200:
            continue
        ct = (rr.headers.get("content-type") or "").lower()
        if "pdf" in ct or rr.content[:5] == b"%PDF-":
            try:
                import pymupdf

                doc = pymupdf.open(stream=rr.content, filetype="pdf")
                txt = "\n".join(p.get_text("text") or "" for p in doc[:6])
                w = retract_window(txt)
                if "retract" in w.lower() or "withdraw" in w.lower():
                    return w[:4500]
            except Exception:
                continue
        elif "xml" in ct or "html" in ct:
            txt = strip_html(rr.text)
            if "retract" in txt.lower() or "withdraw" in txt.lower():
                return retract_window(txt)[:4500]
    return ""


def fix_one_notice(rec: dict, pos_by_doi: dict) -> dict:
    doi = rec["doi"]
    nd = rec.get("notice_doi")
    self_notice = bool(nd) and sl.norm_doi(nd) == sl.norm_doi(doi)
    cur = rec.get("notice_text") or ""
    need = len(cur) < 600 or self_notice
    if not need:
        return rec
    candidates: list[tuple[str, str]] = []
    with sl.make_client(45.0) as client:
        if nd:
            w, final_url = publisher_window(client, nd)
            if w and len(w) > len(cur):
                candidates.append(("publisher_landing_window", w[:8000]))
                if final_url and not rec.get("notice_url"):
                    rec["notice_url"] = final_url
            if len(w) < 400:
                w2 = crossref_tdm_window(client, nd)
                if w2 and len(w2) > 200:
                    candidates.append(("crossref_tdm", w2[:8000]))
        # EuropePMC fullTextXML window if we have a notice PMCID and still short
        pmc = pmcid_short(rec.get("epmc_notice_pmcid"))
        if pmc and len(cur) < 600:
            try:
                r = client.get(
                    f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmc}/fullTextXML"
                )
                if r.status_code == 200:
                    w = retract_window(strip_html(r.text))
                    if len(w) > 300:
                        candidates.append(("europepmc_fulltextxml_window", w[:8000]))
            except Exception:
                pass
    if candidates:
        candidates.sort(key=lambda t: len(t[1]), reverse=True)
        # For self-notices, prefer the retract window over the whole-article text
        chosen_src, chosen_txt = candidates[0]
        if self_notice or len(chosen_txt) > len(cur):
            rec["notice_text"] = chosen_txt
            srcs = list(rec.get("notice_sources") or [])
            for s, _ in candidates:
                if s not in srcs:
                    srcs.append(s)
            rec["notice_sources"] = srcs
    rec["self_notice_doi"] = self_notice
    # refresh pubpeer / figure mentions merged with new text
    blob = rec.get("notice_text") or ""
    pubpeer = sorted(set((rec.get("pubpeer_urls") or []) + PUBPEER_RE.findall(blob)))
    rec["pubpeer_urls"] = pubpeer
    figs = list(rec.get("figure_mentions") or [])
    seen = {f.lower() for f in figs}
    for mobj in FIG_RE.finditer(blob):
        v = re.sub(r"\s+", " ", mobj.group(0)).strip()
        if v.lower() not in seen:
            seen.add(v.lower())
            figs.append(v)
    rec["figure_mentions"] = figs[:20]
    return rec


def write_atomic(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def main() -> int:
    manifest = json.loads((SHARD_DIR / "shard_positives.json").read_text(encoding="utf-8"))
    positives = manifest["positives"]
    pos_by_doi = {p["doi"]: p for p in positives}

    # companions retry: zero-file positives that had a PMCID (failed fetch or capped scan)
    retry_targets = [
        p for p in positives
        if not p.get("companion_files") and (p.get("pmcid") or p.get("companion_pmcid_used"))
    ]
    print(f"companion retry targets: {len(retry_targets)}", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        futs = {ex.submit(retry_companions, p): p["doi"] for p in retry_targets}
        done = 0
        for fut in concurrent.futures.as_completed(futs):
            doi, saved, note = fut.result()
            done += 1
            print(f"retry {done}/{len(retry_targets)} {doi} -> {len(saved)} ({note})", flush=True)
            if saved:
                p = pos_by_doi[doi]
                p["companion_files"] = sorted(set((p.get("companion_files") or []) + saved))
                p["companion_fetch_note"] = note
    write_atomic(SHARD_DIR / "shard_positives.json", manifest)
    table_pos = [p for p in positives if p.get("modality") == "table_source_data"]
    print(
        f"after retry: with_companions={sum(1 for p in positives if p.get('companion_files'))}/67 "
        f"table_with={sum(1 for p in table_pos if p.get('companion_files'))}/25",
        flush=True,
    )

    # notices fix
    ndoc = json.loads((SHARD_DIR / "shard_notices.json").read_text(encoding="utf-8"))
    notices = ndoc["notices"]
    targets = [n for n in notices if len(n.get("notice_text") or "") < 600 or (n.get("notice_doi") and sl.norm_doi(n["notice_doi"]) == sl.norm_doi(n["doi"]))]
    print(f"notice fix targets: {len(targets)}", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(fix_one_notice, n, pos_by_doi): n["doi"] for n in targets}
        done = 0
        for fut in concurrent.futures.as_completed(futs):
            rec = fut.result()
            done += 1
            print(
                f"noticefix {done}/{len(targets)} {rec['doi']} len={len(rec.get('notice_text') or '')} "
                f"self={rec.get('self_notice_doi')} src={rec.get('notice_sources')}",
                flush=True,
            )
    ndoc["with_notice_doi"] = sum(1 for n in notices if n.get("notice_doi"))
    ndoc["with_notice_text"] = sum(1 for n in notices if n.get("notice_text"))
    ndoc["with_pubpeer"] = sum(1 for n in notices if n.get("pubpeer_urls"))
    ndoc["with_figure_mentions"] = sum(1 for n in notices if n.get("figure_mentions"))
    ndoc["short_notice_text_lt600"] = sum(1 for n in notices if len(n.get("notice_text") or "") < 600)
    write_atomic(SHARD_DIR / "shard_notices.json", ndoc)

    funnel_path = SHARD_DIR / "shard_funnel.json"
    funnel = json.loads(funnel_path.read_text(encoding="utf-8"))
    from collections import Counter

    funnel["with_companions_count"] = sum(1 for p in positives if p.get("companion_files"))
    funnel["companions_by_modality"] = dict(Counter(p.get("modality") for p in positives if p.get("companion_files")))
    funnel["companion_files_total"] = sum(len(p.get("companion_files") or []) for p in positives)
    funnel["companion_files_table_source_data"] = sum(len(p.get("companion_files") or []) for p in table_pos)
    funnel["notices_with_doi"] = ndoc["with_notice_doi"]
    funnel["notices_with_text"] = ndoc["with_notice_text"]
    funnel["notices_with_pubpeer"] = ndoc["with_pubpeer"]
    funnel["notices_short_lt600"] = ndoc["short_notice_text_lt600"]
    write_atomic(funnel_path, funnel)
    print("DONE fix pass", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
