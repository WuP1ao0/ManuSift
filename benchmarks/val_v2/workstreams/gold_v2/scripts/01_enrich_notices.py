"""M2 step 1 — enrich retraction-notice texts for the 100 val_v2 positives.

val_v2 shards carry no notice_text at all, so every positive is targeted.
One quick concurrent round per paper, in order, skipping fast on 403/anti-bot:
  1. Crossref work record for the article DOI -> relation "is-retracted-by"
     notice DOI(s), plus Crossref title/abstract for the shard/RW notice DOI
     and for a distinct relation DOI when they differ
  2. EuropePMC search by notice DOI / relation DOI (+ article DOI for a
     distinct retraction record), and EuropePMC fullTextXML when a PMCID is
     available for the notice record
  3. Open-publisher HTML (Springer/Nature/PLOS/BMC/Frontiers/MDPI/Cureus/
     eLife/PubPeer only; anti-bot publishers are NOT fetched — fail fast
     to C). No paywall/CAPTCHA bypass anywhere.
  4. PubPeer page(s) explicitly linked from RW Notes/URLs (open, best-effort)

Uses val_v2_lib.make_client() (proxy-safe, trust_env=False + proxy auto-detect).
Per-DOI results are cached under ../cache/enrich/<hash>.json so re-runs do not
refetch. Output: ../cache/enriched_notices.json (mirrored to
../enriched_notices.json) with the best usable text chosen and preliminary
A/B/C categorisation; step 02 recomputes the final category after localisation.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from _common import (CACHE_DIR, OUT_DIR, clean_text, extract_targets, is_usable_notice_text,
                     load_all, norm_doi_fix)  # noqa: E402
try:
    from val_v2_lib import make_client  # proxy safety: trust_env=False + proxy auto-detect
except Exception:  # pragma: no cover
    try:
        from shard_lib import make_client
    except Exception:  # pragma: no cover
        import httpx as _httpx
        def make_client(timeout: float = 15.0):  # type: ignore
            return _httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False,
                                 headers={"User-Agent": "ManuSiftBenchmark/2.0 (mailto:benchmark@manusift.example)"})

ENRICH_DIR = CACHE_DIR / "enrich"
OUT = CACHE_DIR / "enriched_notices.json"
OUT_ROOT = OUT_DIR / "enriched_notices.json"
OPEN_PUBLISHER_HOSTS = ("link.springer.com", "www.nature.com", "nature.com",
                        "journals.plos.org", "www.biomedcentral.com", "biomedcentral.com",
                        "www.frontiersin.org", "frontiersin.org", "pubpeer.com",
                        "europepmc.org", "www.mdpi.com", "mdpi.com",
                        "cureus.com", "www.cureus.com",
                        "elifesciences.org", "www.elifesciences.org")
OPEN_DOI_PREFIXES = ("10.1007", "10.1371", "10.1038", "10.1186", "10.3389",
                     "10.3390", "10.7759", "10.7554")
SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style|noscript).*?>.*?</\1>")
TAG_RE = re.compile(r"<[^>]+>")


def html_to_text(html: str) -> str:
    html = SCRIPT_STYLE_RE.sub(" ", html or "")
    html = re.sub(r"(?is)<(nav|footer|header).*?>.*?</\1>", " ", html)
    text = TAG_RE.sub(" ", html)
    return clean_text(text)


def _get(client, url: str, params=None, accept: str | None = None):
    try:
        headers = {"Accept": accept} if accept else None
        r = client.get(url, params=params, headers=headers) if params else (
            client.get(url, headers=headers) if headers else client.get(url))
        return r.status_code, r
    except Exception as exc:  # noqa: BLE001
        return None, exc


def fetch_crossref(client, notice_doi: str | None) -> dict:
    out = {"source": "crossref", "status": None, "title": "", "abstract": "", "usable": False}
    if not notice_doi:
        out["status"] = "no_notice_doi"
        return out
    code, r = _get(client, f"https://api.crossref.org/works/{notice_doi}",
                   accept="application/json")
    out["status"] = code
    if code == 200:
        try:
            m = r.json().get("message") or {}
            out["title"] = (m.get("title") or [""])[0]
            out["abstract"] = clean_text(m.get("abstract") or "")
            out["usable"] = is_usable_notice_text(out["abstract"])
        except Exception as exc:  # noqa: BLE001
            out["status"] = f"parse:{type(exc).__name__}"
    return out


def fetch_crossref_relation(client, article_doi: str) -> dict:
    """Crossref relation lookup on the ARTICLE record: is-retracted-by DOI(s)."""
    out = {"source": "crossref_relation", "status": None, "retracted_by": [], "usable": False}
    code, r = _get(client, f"https://api.crossref.org/works/{article_doi}",
                   accept="application/json")
    out["status"] = code
    if code == 200:
        try:
            m = r.json().get("message") or {}
            relation = m.get("relation") or {}
            found: list[str] = []
            for key, vals in relation.items():
                if "retract" not in str(key).lower():
                    continue
                for v in vals or []:
                    rid = ""
                    if isinstance(v, dict):
                        rid = norm_doi_fix(v.get("id") or "")
                    elif isinstance(v, str):
                        rid = norm_doi_fix(v)
                    if rid and rid not in found:
                        found.append(rid)
            out["retracted_by"] = found
            out["usable"] = bool(found)
            titles = m.get("title") or [""]
            out["title"] = titles[0] if titles else ""
        except Exception as exc:  # noqa: BLE001
            out["status"] = f"parse:{type(exc).__name__}"
    return out


def fetch_europepmc(client, notice_doi: str | None, article_doi: str, notice_pmcid: str = "",
                    extra_dois: list[str] | None = None) -> dict:
    out = {"source": "europepmc", "status": None, "title": "", "abstract": "",
           "fulltext": "", "pmcid": "", "usable_abstract": False, "usable_fulltext": False}
    queries: list[tuple[str, bool]] = []
    if notice_doi:
        queries.append((f"DOI:{notice_doi}", True))
    for ed in extra_dois or []:
        if ed and ed != notice_doi:
            queries.append((f"DOI:{ed}", True))
    queries.append((f"DOI:{article_doi}", False))
    pmcid = (notice_pmcid or "").split("/")[-1].strip()
    if pmcid and not pmcid.upper().startswith("PMC"):
        pmcid = "PMC" + pmcid
    for q, is_notice_q in queries:
        code, r = _get(client, "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                       params={"query": q, "format": "json", "resultType": "core", "pageSize": 3})
        out["status"] = code
        if code != 200:
            continue
        try:
            results = (r.json().get("resultList") or {}).get("result") or []
        except Exception:
            continue
        for res in results:
            rdoi = norm_doi_fix(res.get("doi") or "")
            rtitle = res.get("title") or ""
            is_retraction_record = ("retract" in rtitle.lower())
            # when querying by article DOI, only accept a DISTINCT retraction record
            if not is_notice_q and not (is_retraction_record and rdoi and rdoi != article_doi.lower()):
                continue
            if not out["abstract"] and res.get("abstractText"):
                out["abstract"] = clean_text(res["abstractText"])
                out["title"] = rtitle
            if res.get("pmcid"):
                out["pmcid"] = res["pmcid"]
            if out["abstract"] and out["pmcid"]:
                break
        if out["abstract"] or out["pmcid"]:
            break
    pmcid = out["pmcid"] or pmcid
    if pmcid:
        code, r = _get(client, f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML")
        out["fulltext_status"] = code
        if code == 200:
            txt = clean_text(TAG_RE.sub(" ", r.text or ""))
            # fullTextXML of a NOTICE pmcid contains the notice; of the article it
            # contains the article — only trust it when it mentions retraction early
            if "retract" in txt[:4000].lower():
                out["fulltext"] = txt
    out["usable_abstract"] = is_usable_notice_text(out["abstract"])
    out["usable_fulltext"] = is_usable_notice_text(out["fulltext"])
    return out


def fetch_publisher(client, notice_url: str) -> dict:
    out = {"source": "publisher_html", "status": None, "final_url": "", "text": "", "usable": False}
    if not notice_url or not notice_url.startswith("http"):
        out["status"] = "no_url"
        return out
    host_ok = any(h in notice_url for h in OPEN_PUBLISHER_HOSTS)
    if not host_ok:
        # doi.org resolver redirects to the publisher; only follow when the
        # DOI prefix is a known open publisher (Springer/Nature 10.1007/10.1038,
        # PLOS 10.1371, BMC 10.1186, Frontiers 10.3389, MDPI 10.3390,
        # Cureus 10.7759, eLife 10.7554)
        doi_m = re.search(r"doi\.org/(10\.\d+)", notice_url)
        if not (doi_m and doi_m.group(1) in OPEN_DOI_PREFIXES):
            out["status"] = "skipped_antibot_publisher"
            return out
    code, r = _get(client, notice_url, accept="text/html")
    out["status"] = code
    if code == 200:
        out["final_url"] = str(r.url)
        txt = html_to_text(r.text or "")
        out["text"] = txt
        out["usable"] = is_usable_notice_text(txt)
    elif code in (401, 403, 429):
        out["status"] = f"http_{code}_skipped"
    return out


def fetch_pubpeer(client, urls: list[str]) -> dict:
    out = {"source": "pubpeer", "status": None, "url": "", "text": "", "usable": False}
    for u in (urls or [])[:1]:
        if "pubpeer.com" not in u:
            continue
        code, r = _get(client, u, accept="text/html")
        out["status"] = code
        out["url"] = u
        if code == 200:
            txt = html_to_text(r.text or "")
            out["text"] = txt
            out["usable"] = is_usable_notice_text(txt) or len(txt) >= 600
    return out


def enrich_one(doi: str, notice: dict) -> dict:
    cache_path = ENRICH_DIR / f"{hashlib.sha1(doi.encode()).hexdigest()[:16]}.json"
    if cache_path.exists():
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    notice_doi = notice.get("notice_doi")
    self_notice = bool(notice.get("notice_doi_same_as_article"))
    results: dict[str, dict] = {}
    with make_client(timeout=12.0) as client:
        # 0. Crossref is-retracted-by relation on the article record (task req.)
        results["crossref_relation"] = fetch_crossref_relation(client, doi)
        relation_dois = results["crossref_relation"].get("retracted_by") or []
        # Crossref abstract of a self-DOI is the article abstract: fetch title only
        results["crossref"] = fetch_crossref(client, notice_doi)
        if self_notice and results["crossref"].get("abstract"):
            results["crossref"]["abstract"] = ""
            results["crossref"]["usable"] = False
            results["crossref"]["note"] = "self_notice_doi_abstract_is_article_abstract_dropped"
        # distinct relation DOI (Crossref disagrees with RW/shard notice DOI):
        # fetch its abstract + publisher page as extra candidates
        distinct_rel = next((d for d in relation_dois if d != notice_doi and d != doi.lower()), None)
        if distinct_rel:
            results["crossref_related"] = fetch_crossref(client, distinct_rel)
            results["publisher_related"] = fetch_publisher(client, f"https://doi.org/{distinct_rel}")
        results["europepmc"] = fetch_europepmc(client, notice_doi, doi,
                                               notice.get("notice_pmcid") or "",
                                               extra_dois=relation_dois)
        results["publisher"] = fetch_publisher(client, notice.get("notice_url") or "")
        results["pubpeer"] = fetch_pubpeer(client, notice.get("pubpeer_urls") or [])
    rec = {"doi": doi, "notice_doi": notice_doi, "fetched_at": datetime.now(timezone.utc).isoformat(),
           "results": results}
    ENRICH_DIR.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    return rec


def choose_best_text(notice: dict, enrich: dict | None) -> tuple[str, str]:
    """Return (best_text, best_source). Original usable text wins ties by order below."""
    cands: list[tuple[str, str]] = []
    init = notice.get("notice_text_init") or ""
    if init and not notice.get("notice_doi_same_as_article"):
        cands.append((init, f"shard_init:{notice.get('notice_text_source_init') or 'unknown'}"))
    elif init and notice.get("notice_doi_same_as_article"):
        cands.append(("", "self_abstract_dropped"))  # article abstract, never evidence
    for src, txt in notice.get("extra_texts_init") or []:
        cands.append((txt, f"shard_init:{src}"))
    if enrich:
        res = enrich.get("results") or {}
        pub = res.get("publisher") or {}
        if pub.get("text"):
            cands.append((pub["text"], "enrich:publisher_html"))
        pubr = res.get("publisher_related") or {}
        if pubr.get("text"):
            cands.append((pubr["text"], "enrich:publisher_html_related"))
        epmc = res.get("europepmc") or {}
        if epmc.get("fulltext"):
            cands.append((epmc["fulltext"], "enrich:europepmc_fulltextxml"))
        if epmc.get("abstract"):
            cands.append((epmc["abstract"], "enrich:europepmc_abstract"))
        cr = res.get("crossref") or {}
        if cr.get("abstract"):
            cands.append((cr["abstract"], "enrich:crossref_abstract"))
        crr = res.get("crossref_related") or {}
        if crr.get("abstract"):
            cands.append((crr["abstract"], "enrich:crossref_abstract_related"))
        pp = res.get("pubpeer") or {}
        if pp.get("text"):
            cands.append((pp["text"], "enrich:pubpeer"))
    usable = [(t, s) for t, s in cands if t and is_usable_notice_text(t)]
    priority = {"enrich:publisher_html": 0, "shard_init:europepmc_fulltext": 1}
    if usable:
        # prefer usable publisher/PMC full text, else the longest usable text
        usable.sort(key=lambda x: (0 if x[1].startswith("enrich:publisher") or "fulltext" in x[1] else 1,
                                   -len(x[0])))
        return usable[0]
    if cands:
        txt, src = max(((t, s) for t, s in cands if t), key=lambda x: len(x[0]), default=("", "none"))
        return txt, src + ":unusable" if txt else "none"
    return "", "none"


def preliminary_category(best_text: str, best_source: str, notice: dict) -> str:
    if not is_usable_notice_text(best_text):
        # canonical field mentions alone do not make A without readable text,
        # except trusted s2 field mentions paired with any PMC notice text
        return "C"
    targets = extract_targets(best_text, notice.get("figure_mentions_field") or [])
    if targets:
        return "A"
    return "B"


def main() -> int:
    t0 = time.time()
    positives, notices = load_all()
    targets: list[str] = []
    for doi in sorted(positives):
        n = notices.get(doi) or {}
        init = n.get("notice_text_init") or ""
        if len(init) < 120 or (len(init) < 600 and not is_usable_notice_text(init)) \
                or n.get("notice_doi_same_as_article"):
            targets.append(doi)
    print(f"[enrich] targets={len(targets)}/{len(positives)} (notice_text<120 or short-unusable or self-notice)", flush=True)
    enriched_fetches: dict[str, dict] = {}
    done = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(enrich_one, doi, notices.get(doi) or {}): doi for doi in targets}
        for fut in as_completed(futs):
            doi = futs[fut]
            try:
                enriched_fetches[doi] = fut.result()
            except Exception as exc:  # noqa: BLE001
                enriched_fetches[doi] = {"doi": doi, "error": f"{type(exc).__name__}: {exc}"[:200], "results": {}}
            done += 1
            if done % 25 == 0 or done == len(targets):
                print(f"[enrich] {done}/{len(targets)} fetch round done", flush=True)
    records: dict[str, dict] = {}
    stats = {"attempted": len(targets), "gained_usable": 0, "cat": {"A": 0, "B": 0, "C": 0},
             "best_source": {}}
    for doi in sorted(positives):
        n = notices.get(doi) or {}
        enr = enriched_fetches.get(doi)
        best_text, best_source = choose_best_text(n, enr)
        init_usable = bool(n.get("notice_text_init")) and is_usable_notice_text(n.get("notice_text_init") or "") \
            and not n.get("notice_doi_same_as_article")
        gained = bool(best_text) and is_usable_notice_text(best_text) and not init_usable
        if gained:
            stats["gained_usable"] += 1
        cat = preliminary_category(best_text, best_source, n)
        stats["cat"][cat] += 1
        stats["best_source"][best_source] = stats["best_source"].get(best_source, 0) + 1
        fetch_summary = {}
        rel_dois: list[str] = []
        if enr:
            for name, res in (enr.get("results") or {}).items():
                entry = {"status": res.get("status"),
                         "usable": bool(res.get("usable") or res.get("usable_abstract") or res.get("usable_fulltext")),
                         "text_len": len(res.get("text") or res.get("abstract") or res.get("fulltext") or "")}
                if res.get("retracted_by") is not None:
                    entry["retracted_by"] = res.get("retracted_by") or []
                    rel_dois = entry["retracted_by"]
                fetch_summary[name] = entry
        records[doi] = {
            **n,
            "notice_doi_candidates": rel_dois,
            "notice_text_enriched": best_text,
            "notice_text_len_enriched": len(best_text),
            "notice_text_best_source": best_source,
            "enrichment_attempted": doi in enriched_fetches,
            "enrichment_gained_usable": gained,
            "fetch_summary": fetch_summary,
            "preliminary_category": cat,
        }
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    doc = {"schema": "m2.enriched_notices.v1", "generated_at": datetime.now(timezone.utc).isoformat(),
           "generated_by": "gold_v2/scripts/01_enrich_notices.py",
           "runtime_seconds": round(time.time() - t0, 1),
           "stats": stats, "by_doi": records}
    payload = json.dumps(doc, ensure_ascii=False, indent=1)
    OUT.write_text(payload, encoding="utf-8")
    OUT_ROOT.write_text(payload, encoding="utf-8")
    print(f"[enrich] wrote {OUT} attempted={stats['attempted']} gained_usable={stats['gained_usable']} "
          f"prelim_cat={stats['cat']} runtime={doc['runtime_seconds']}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
