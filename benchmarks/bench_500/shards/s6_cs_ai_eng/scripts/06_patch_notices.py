"""Targeted notice patches for s6_cs_ai_eng (see probe_notices2/3.py findings).

- 10.1155/2021/5546790: title-search had matched its bioRxiv preprint
  (has-preprint relation) as the 'notice'. Correct notice DOI is
  10.1155/2024/9879061 ('Retracted: A Novel Smart City-Based Framework ...',
  Crossref record with empty abstract; Hindawi/Wiley pages HTTP 403).
- 10.3390/diagnostics13142375: no notice DOI exists in Crossref (original
  record has no retraction relation) and the MDPI landing page (HTTP 200)
  carries no retraction/withdrawal text. Recorded as a documented short entry.
- Three Hindawi shorts keep their correct notice DOIs; Crossref abstracts are
  empty and Wiley/Hindawi landing pages return HTTP 403. Annotated accordingly.
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402

SDir = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s6_cs_ai_eng")
OUT = SDir / "shard_notices.json"
CACHE = SDir / "http_cache" / "notices_cache"


def clean(t: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t or ""))).strip()


def main() -> int:
    doc = json.loads(OUT.read_text(encoding="utf-8"))
    notices = {r["doi"]: r for r in doc.get("notices") or []}

    with sl.make_client(20.0) as client:
        # --- fix 10.1155/2021/5546790 ---
        rec = notices.get("10.1155/2021/5546790")
        if rec:
            ndoi = "10.1155/2024/9879061"
            data = sl.cached_get_json(client, f"https://api.crossref.org/works/{quote(ndoi, safe='')}", CACHE)
            m = (data or {}).get("message") or {}
            title = (m.get("title") or [""])[0]
            abstract = clean(m.get("abstract") or "")
            rec["notice_doi"] = ndoi
            rec["self_notice_doi"] = False
            rec["notice_title"] = title
            rec["notice_url"] = f"https://doi.org/{ndoi}"
            rec["notice_text"] = abstract or (
                f"Retraction notice: {title} DOI {ndoi}. Crossref notice record carries "
                "no abstract; Hindawi/Wiley landing pages returned HTTP 403, so no fuller "
                "public notice text was accessible via Crossref/EuropePMC/publisher pages."
            )
            srcs = rec.get("notice_sources") or []
            rec["notice_sources"] = [s for s in srcs if "title" not in s and "original" not in s] + ["crossref_title_search_corrected"]
            rec["notice_notes"] = "Corrected: earlier title search matched the article's bioRxiv preprint (has-preprint relation); true notice is the Hindawi 'Retracted:' DOI above."

        # --- documented short: MDPI diagnostics ---
        rec = notices.get("10.3390/diagnostics13142375")
        if rec:
            rec["notice_notes"] = (
                "No notice DOI found: Crossref record for the article has no retraction relation "
                "(title search returns only itself/preprints/duplicate Healthcare article), and the "
                "MDPI landing page https://www.mdpi.com/2075-4418/13/14/2375 (HTTP 200) contains no "
                "retraction/withdrawal text or notice DOI."
            )
            rec["notice_sources"] = (rec.get("notice_sources") or []) + ["crossref_search_no_notice", "mdpi_landing_probe"]

        # --- Hindawi shorts annotation ---
        for doi in ("10.1155/2022/9042553", "10.1155/2022/8409459", "10.1155/2022/9621342"):
            rec = notices.get(doi)
            if rec and not (rec.get("notice_text") or ""):
                rec["notice_notes"] = (
                    "Notice DOI confirmed via Crossref relations/title search; Crossref notice record "
                    "has empty abstract and Hindawi/Wiley landing pages returned HTTP 403, so no "
                    "public notice body text was accessible."
                )

    ordered = [notices[d] for d in (doc.get("notices") or []) if d in notices] if False else doc.get("notices") or []
    # Rebuild counts in original order
    by_doi = notices
    ordered = [by_doi[r["doi"]] for r in (doc.get("notices") or [])]
    doc["notices"] = ordered
    doc["count"] = len(ordered)
    doc["with_notice_doi"] = sum(1 for r in ordered if r.get("notice_doi"))
    doc["with_notice_text"] = sum(1 for r in ordered if r.get("notice_text"))
    doc["with_notice_text_ge600"] = sum(1 for r in ordered if len(r.get("notice_text") or "") >= 600)
    doc["with_pubpeer"] = sum(1 for r in ordered if r.get("pubpeer_urls"))
    doc["with_figure_mentions"] = sum(1 for r in ordered if r.get("figure_mentions"))
    doc["short_notice_text_lt600"] = [r["doi"] for r in ordered if len(r.get("notice_text") or "") < 600]
    OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: doc[k] for k in doc if k != "notices"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
