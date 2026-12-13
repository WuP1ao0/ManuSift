"""Step 3: retraction-notice enrichment for all 70 shard positives.

Output: shard_notices.json (list, sibling-shard schema):
doi, modality, title, journal, pmcid, notice_doi, notice_title, notice_url,
notice_pmcid, notice_text, notice_source, figure_mentions, pubpeer_urls,
rw_notes, rw_primary_token, rw_reason_all, rw_urls, errors
plus: retraction_date, crossref_verified, evidence_links.

Sources (legal/public only, no paywall/CAPTCHA bypass):
- own pool (Retraction Watch fields: notice_doi, reasons, rw_urls, dates)
- Crossref (notice title/relation verification, title-query discovery fallback)
- OpenAlex (notice PMCID), EuropePMC fullTextXML, publisher notice page HTML
- PubPeer/Data Colada/Retraction Watch search & record links as evidence
"""
from __future__ import annotations

import html.parser
import importlib.util
import json
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

SHARD = "s5_psych_econ_social"
ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
SDir = BENCH / "shards" / SHARD
SCRIPTS = BENCH / "scripts"
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402

spec = importlib.util.spec_from_file_location("shard_engine", SCRIPTS / "01_run_shard.py")
eng = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eng)


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


class TextExtractor(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw: str) -> str:
    p = TextExtractor()
    try:
        p.feed(raw[:400_000])
    except Exception:
        pass
    return re.sub(r"\s+", " ", " ".join(p.parts)).strip()


def xml_to_text(raw: bytes) -> str:
    try:
        root = ET.fromstring(raw)
        return re.sub(r"\s+", " ", " ".join(root.itertext())).strip()
    except Exception:
        return re.sub(r"<[^>]+>", " ", raw.decode("utf-8", "ignore"))


def figure_mentions(text: str | None) -> list[dict]:
    if not text:
        return []
    out = []
    for m in re.finditer(r"(?i)\b(?:fig\.?|figure|table|image)\s*\d+[a-z]?\b", text):
        s, e = max(0, m.start() - 120), min(len(text), m.end() + 140)
        out.append({"label": m.group(0), "context": text[s:e]})
        if len(out) >= 12:
            break
    return out


def title_tokens(t: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (t or "").lower())) - {
        "retracted", "retraction", "article", "note", "the", "a", "an", "of", "in", "on", "for"}


def crossref_notice_title(client, notice_doi: str, cache_dir: Path) -> tuple[str | None, bool]:
    url = f"https://api.crossref.org/works/{urllib.parse.quote(notice_doi, safe='')}"
    data = sl.cached_get_json(client, url, cache_dir, retries=1)
    if not data:
        return None, False
    msg = data.get("message") or {}
    titles = msg.get("title") or []
    return (titles[0] if titles else None), True


def discover_notice(client, pos: dict, cache_dir: Path, errors: list[str]) -> str | None:
    """Fallback: Crossref title query for a Retraction Note of this article."""
    doi = pos["doi"]
    q = urllib.parse.quote((pos.get("title") or "")[:160])
    url = (f"https://api.crossref.org/works?query.title={q}&rows=8&select=DOI,title,type,relation"
           f"&mailto={sl.OPENALEX_MAILTO}")
    data = sl.cached_get_json(client, url, cache_dir, retries=1)
    if not data:
        return None
    base = title_tokens(pos.get("title") or "")
    for item in data.get("message", {}).get("items", []):
        ndoi = item.get("DOI")
        if not ndoi or sl.norm_doi(ndoi) == sl.norm_doi(doi):
            continue
        rel = ((item.get("relation") or {}).get("is-retraction-of") or [{}])[0].get("id", "")
        t = (item.get("title") or [""])[0]
        if sl.norm_doi(rel) == sl.norm_doi(doi) or (
                "retract" in t.lower() and base
                and len(base & title_tokens(t)) / max(1, len(base)) >= 0.8):
            errors.append("notice_doi_discovered_via_crossref_title_query")
            return ndoi
    return None


def fetch_notice_text(client, notice_doi: str, notice_pmcid: str | None, errors: list[str]):
    """Return (text|None, source|None). Public sources only; no bypass."""
    if notice_pmcid:
        pid = notice_pmcid.split("/")[-1]
        if not pid.upper().startswith("PMC"):
            pid = "PMC" + pid
        try:
            r = client.get(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pid}/fullTextXML",
                           timeout=25.0)
            if r.status_code == 200 and len(r.content) > 500:
                txt = xml_to_text(r.content)
                if len(txt) > 200:
                    return txt[:8000], "europepmc_fulltext"
            errors.append(f"europepmc_fetch_http_{r.status_code}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"europepmc_fetch_error:{type(e).__name__}")
    try:
        r = client.get(f"https://doi.org/{notice_doi}", timeout=25.0)
        if r.status_code == 200:
            raw = r.text or ""
            low = raw[:8000].lower()
            if any(k in low for k in ("captcha", "cloudflare", "just a moment", "verify you are human")):
                errors.append("publisher_page_bot_check (not bypassed)")
                return None, None
            txt = html_to_text(raw)
            if len(txt) > 300:
                return txt[:8000], "publisher_page"
            errors.append("publisher_page_too_short")
            return None, None
        errors.append(f"publisher_fetch_http_{r.status_code}")
    except Exception as e:  # noqa: BLE001
        errors.append(f"publisher_fetch_error:{type(e).__name__}")
    return None, None


def pubpeer_links(client, doi: str, errors: list[str]) -> list[str]:
    try:
        r = client.get(f"https://pubpeer.com/search?q={urllib.parse.quote(doi)}", timeout=15.0)
        if r.status_code != 200:
            return []
        found = re.findall(r'href="(/publications/[0-9A-Fa-f]+)"', r.text or "")
        out = []
        for f in found[:3]:
            u = "https://pubpeer.com" + f
            if u not in out:
                out.append(u)
        return out
    except Exception:  # noqa: BLE001
        return []


def main() -> int:
    pool = load_json(BENCH / "shard_pools" / f"{SHARD}_pool.json")
    pool_by_doi: dict[str, dict] = {}
    for c in pool.get("candidates", []) or []:
        pool_by_doi[sl.norm_doi(c["doi"])] = c
    for s in pool.get("pilot_seeds", []) or []:
        pool_by_doi.setdefault(sl.norm_doi(s["doi"]), s)  # seeds may carry RW fields too
    pos_obj = load_json(SDir / "shard_positives.json")
    positives = sorted(pos_obj["positives"], key=lambda r: r["doi"])
    cache_dir = SDir / "http_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    # resolve notice DOIs first (pool -> record -> crossref discovery needs client)
    resolved: list[tuple[dict, dict, str | None, list[str]]] = []
    with sl.make_client(20.0) as client:
        for pos in positives:
            errors: list[str] = []
            src = pool_by_doi.get(sl.norm_doi(pos["doi"]), {})
            notice_doi = pos.get("notice_doi") or src.get("notice_doi")
            if notice_doi and str(notice_doi).strip().lower() in ("unavailable", "none", "n/a", ""):
                errors.append("notice_doi_unavailable_in_pool")
                notice_doi = None
            if notice_doi and sl.norm_doi(str(notice_doi)) == sl.norm_doi(pos["doi"]):
                errors.append("notice_doi_equals_article_doi_in_pool")
                notice_doi = None
            if not notice_doi:
                notice_doi = discover_notice(client, pos, cache_dir, errors)
            if not notice_doi:
                errors.append("notice_doi_not_found")
            resolved.append((pos, src, notice_doi, errors))

    notice_dois = [nd for _, _, nd, _ in resolved if nd]
    oa_notice: dict[str, dict] = {}
    with sl.make_client(20.0) as client:
        if notice_dois:
            oa_notice = sl.openalex_batch_by_dois(client, notice_dois, cache_dir)

    out: list[dict] = []
    stats = {"total": len(positives), "with_notice_doi": 0, "crossref_verified": 0,
             "with_text": 0, "with_pmcid": 0, "pubpeer": 0}
    with sl.make_client(25.0) as client:
        for pos, src, notice_doi, errors in resolved:
            rw_urls_raw = src.get("rw_urls") or pos.get("rw_urls")
            rw_urls = [u.strip() for u in str(rw_urls_raw).split(";") if u.strip()] if rw_urls_raw else None
            notice_title = None
            crossref_ok = False
            notice_pmcid = None
            if notice_doi:
                stats["with_notice_doi"] += 1
                notice_title, crossref_ok = crossref_notice_title(client, notice_doi, cache_dir)
                if crossref_ok:
                    stats["crossref_verified"] += 1
                w = oa_notice.get(notice_doi) or oa_notice.get(sl.norm_doi(notice_doi))
                if w:
                    notice_pmcid = (w.get("ids") or {}).get("pmcid")
                    if not notice_title:
                        notice_title = w.get("title") or w.get("display_name")
                if notice_pmcid:
                    stats["with_pmcid"] += 1
            notice_text, notice_source = (None, None)
            if notice_doi:
                notice_text, notice_source = fetch_notice_text(client, notice_doi, notice_pmcid, errors)
            if notice_text:
                stats["with_text"] += 1
            pp = pubpeer_links(client, pos["doi"], errors)
            if pp:
                stats["pubpeer"] += 1
            title_q = urllib.parse.quote((pos.get("title") or "")[:80])
            evidence = []
            if notice_doi:
                evidence.append({"type": "retraction_notice_doi", "url": f"https://doi.org/{notice_doi}"})
            for u in (rw_urls or []):
                evidence.append({"type": "retraction_watch", "url": u})
            evidence.append({"type": "retraction_watch_search",
                             "url": f"https://retractionwatch.com/?s={title_q}"})
            evidence.append({"type": "datacolada_search",
                             "url": f"https://datacolada.org/?s={title_q}"})
            evidence.append({"type": "pubpeer_search",
                             "url": f"https://pubpeer.com/search?q={urllib.parse.quote(pos['doi'])}"})
            for u in pp:
                evidence.append({"type": "pubpeer_publication", "url": u})
            out.append({
                "doi": pos["doi"],
                "modality": pos.get("modality"),
                "title": pos.get("title"),
                "journal": pos.get("journal"),
                "pmcid": pos.get("pmcid"),
                "notice_doi": notice_doi,
                "notice_title": notice_title,
                "notice_url": f"https://doi.org/{notice_doi}" if notice_doi else None,
                "notice_pmcid": notice_pmcid,
                "notice_text": notice_text,
                "notice_source": notice_source,
                "figure_mentions": figure_mentions(notice_text),
                "pubpeer_urls": pp,
                "rw_notes": src.get("rw_notes") or pos.get("rw_notes") or None,
                "rw_primary_token": src.get("rw_primary_token") or pos.get("rw_primary_token") or None,
                "rw_reason_all": src.get("rw_reason_all") or pos.get("rw_reason_all") or None,
                "rw_urls": rw_urls,
                "retraction_date": src.get("rw_retraction_date") or pos.get("rw_retraction_date") or None,
                "crossref_verified": crossref_ok,
                "evidence_links": evidence,
                "errors": errors,
            })
            print(f"{pos['doi']}: notice={notice_doi} text={'Y' if notice_text else 'N'} "
                  f"src={notice_source} pp={len(pp)}", flush=True)

    eng.write_json_atomic(SDir / "shard_notices.json", out)
    print("STATS", stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
