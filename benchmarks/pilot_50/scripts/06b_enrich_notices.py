"""Fetch retraction-notice texts for selected positives (Crossref abstract by
notice DOI, fallback Europe PMC abstract). Writes manifests/notices.json.
"""
from __future__ import annotations

import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).parent))
from common import MANIFESTS, get_json, http_get, load_cache_json, read_json, write_json  # noqa: E402


def clean_jats(s: str) -> str:
    return re.sub(r"<[^>]+>", " ", s or "").replace("\n", " ").strip()


def fetch_one(doi: str, notice_doi: str | None) -> dict:
    text, source = "", ""
    if notice_doi:
        url = f"https://api.crossref.org/works/{notice_doi}"
        cached = load_cache_json(url)
        if cached is None:
            try:
                r = http_get(url, cache_json=True)
                cached = r.json() if r.status_code == 200 else None
            except Exception:
                cached = None
        if cached:
            msg = cached.get("message") or {}
            text = clean_jats(msg.get("abstract") or "")
            if text:
                source = "crossref_notice_abstract"
            elif msg.get("title"):
                text = " ".join(msg.get("title") or [])
                source = "crossref_notice_title"
    if len(text) < 250:
        # Europe PMC abstract for the notice DOI (or the paper DOI)
        for qdoi in (notice_doi, doi):
            if not qdoi:
                continue
            try:
                url = (f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI:%22{quote(qdoi)}%22"
                       f"&format=json&resultType=core&pageSize=2")
                data = load_cache_json(url) or get_json(url)
                for res in (data.get("resultList") or {}).get("result") or []:
                    ab = clean_jats(res.get("abstractText") or "")
                    if ab and ("retract" in ab.lower() or qdoi == notice_doi):
                        if len(ab) > len(text):
                            text, source = ab, "europepmc_abstract"
                        break
            except Exception:
                continue
            if len(text) >= 250:
                break
    return {"doi": doi, "notice_doi": notice_doi, "notice_text": text[:4000], "source": source}


def main() -> int:
    sel = read_json(MANIFESTS / "selected_positives.json", {"dois": []})["dois"]
    cands = {c["doi"]: c for c in read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]}
    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fetch_one, d, (cands.get(d) or {}).get("notice_doi")): d for d in sel}
        for fut in as_completed(futs):
            r = fut.result()
            out[r["doi"]] = r
    write_json(MANIFESTS / "notices.json", out)
    n = sum(1 for v in out.values() if len(v.get("notice_text") or "") >= 80)
    fig = sum(1 for v in out.values() if re.search(r"fig", v.get("notice_text") or "", re.I))
    print(f"[notices] fetched={len(out)} substantial={n} mentioning-fig={fig}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
