"""Step 3: retraction-notice enrichment for the 83 clean positives in this shard.

Sources (public APIs / open publisher pages only, no paywall/CAPTCHA bypass):
  - shard pool cand row: notice_doi, RW reason/notes/pubpeer links
  - Crossref work for notice_doi (title/abstract/URL)
  - EuropePMC search by notice DOI -> PMCID -> fullTextXML text
  - publisher landing page (doi.org redirect) text fallback
  - Crossref title query fallback for Pilot-50 seeds lacking notice_doi in pool
Output: ../shard_notices.json  (one record per positive, pool order preserved)
"""
import sys, json, re, time, html as htmlmod
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import xml.etree.ElementTree as ET

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl

BASE = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s1_bio_visual_text")
POOL = Path(r"D:\ManuSift\benchmarks\bench_500\shard_pools\s1_bio_visual_text_pool.json")
OUT = BASE / "shard_notices.json"

def sget(cl, url, **kw):
    for a in range(4):
        try:
            r = cl.get(url, timeout=30.0, **kw)
            if r.status_code < 500:
                return r
        except Exception:
            time.sleep(1.2 * (a + 1))
    return None

def clean_jats(s):
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = htmlmod.unescape(s)
    return re.sub(r"\s+", " ", s).strip()

def strip_html(h):
    if not h:
        return ""
    h = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = htmlmod.unescape(h)
    return re.sub(r"\s+", " ", h).strip()

def norm_title(t):
    t = re.sub(r"^\s*(retracted article|retraction note|retraction|correction to|withdrawn article)\s*:\s*", "", t or "", flags=re.I)
    t = re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()
    return t

def xml_notice_text(xml_text):
    """Extract title + abstract + body paragraphs from EuropePMC fullTextXML."""
    try:
        root = ET.fromstring(xml_text.encode("utf-8"))
    except Exception:
        return strip_html(xml_text)[:12000]
    parts = []
    for tag in ("article-title",):
        for el in root.iter():
            if el.tag.split("}")[-1] == tag:
                txt = re.sub(r"\s+", " ", "".join(el.itertext())).strip()
                if txt:
                    parts.append(txt)
                break
    # abstract paragraphs
    for el in root.iter():
        if el.tag.split("}")[-1] == "abstract":
            for p in el.iter():
                if p.tag.split("}")[-1] == "p":
                    txt = re.sub(r"\s+", " ", "".join(p.itertext())).strip()
                    if txt:
                        parts.append(txt)
            break
    # body paragraphs
    body_paras = []
    for el in root.iter():
        if el.tag.split("}")[-1] == "body":
            for p in el.iter():
                if p.tag.split("}")[-1] == "p":
                    txt = re.sub(r"\s+", " ", "".join(p.itertext())).strip()
                    if len(txt) > 25:
                        body_paras.append(txt)
            break
    parts.extend(body_paras)
    out = "\n".join(parts).strip()
    return out[:16000] if out else strip_html(xml_text)[:12000]

FIG_RE = re.compile(r"\b(Fig\.|Figure|Table|Extended Data Fig\.?)\s*(\d+[a-zA-Z]?|\d+\s*[A-Za-z])", re.I)

def figure_mentions(text):
    out, seen = [], set()
    if not text:
        return out
    for m in FIG_RE.finditer(text):
        label = re.sub(r"\s+", " ", m.group(0)).strip()
        key = label.lower()
        if key in seen:
            continue
        seen.add(key)
        ctx = re.sub(r"\s+", " ", text[max(0, m.start()-170): m.end()+170]).strip()
        out.append({"label": label, "context": ctx})
        if len(out) >= 20:
            break
    return out

def pubpeer_urls(*texts):
    found = []
    for t in texts:
        if not t:
            continue
        for u in re.findall(r"https?://(?:www\.)?pubpeer\.com/[^\s\"'<>\)\]]+", t):
            u = u.rstrip(".,;")
            if u not in found:
                found.append(u)
    return found

def epmc_by_doi(cl, doi):
    r = sget(cl, "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
             params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "core", "pageSize": 5})
    if not r or r.status_code != 200:
        return None
    try:
        results = r.json().get("resultList", {}).get("result", []) or []
    except Exception:
        return None
    for h in results:
        if (h.get("doi") or "").lower() == doi.lower():
            return h
    return results[0] if results else None

def crossref_work(cl, doi):
    r = sget(cl, f"https://api.crossref.org/works/{doi}", params={"mailto": sl.OPENALEX_MAILTO})
    if not r or r.status_code != 200:
        return None
    try:
        return r.json().get("message") or {}
    except Exception:
        return None

def discover_notice_doi(cl, pos):
    """Crossref title query fallback (Pilot seeds)."""
    title = re.sub(r"^\s*RETRACTED ARTICLE:\s*", "", pos.get("title") or "", flags=re.I).strip()
    if not title:
        return None
    r = sget(cl, "https://api.crossref.org/works",
             params={"query.title": title, "rows": 10, "select": "DOI,title", "mailto": sl.OPENALEX_MAILTO})
    if not r or r.status_code != 200:
        return None
    try:
        items = r.json()["message"]["items"]
    except Exception:
        return None
    want = norm_title(title)
    best = None
    for it in items:
        t = (it.get("title") or [""])[0]
        doi = it.get("DOI") or ""
        if doi.lower() == (pos.get("doi") or "").lower():
            continue
        if re.match(r"\s*(retraction note|retraction)\s*:", t, re.I) and norm_title(t) == want:
            return sl.norm_doi(doi)
        if re.match(r"\s*(retraction note|retraction)\s*:", t, re.I) and best is None and want[:60] in norm_title(t):
            best = sl.norm_doi(doi)
    return best

def enrich_one(pos, cand):
    rec = {
        "doi": pos["doi"],
        "modality": pos.get("modality"),
        "title": pos.get("title"),
        "journal": pos.get("journal"),
        "pmcid": pos.get("pmcid"),
        "notice_doi": None,
        "notice_title": None,
        "notice_url": None,
        "notice_pmcid": None,
        "notice_text": "",
        "notice_source": "none",
        "pubpeer_urls": [],
        "figure_mentions": [],
        "rw_primary_token": (cand or {}).get("rw_primary_token"),
        "rw_reason_all": (cand or {}).get("rw_reason_all"),
        "rw_notes": (cand or {}).get("rw_notes"),
        "rw_urls": (cand or {}).get("rw_urls"),
        "errors": [],
    }
    with sl.make_client(30.0) as cl:
        notice_doi = sl.norm_doi((cand or {}).get("notice_doi") or "") or None
        if not notice_doi:
            try:
                notice_doi = discover_notice_doi(cl, pos)
                if notice_doi:
                    rec["errors"].append("notice_doi_discovered_via_crossref_title_query")
            except Exception as e:
                rec["errors"].append(f"discover_failed:{type(e).__name__}")
        rec["notice_doi"] = notice_doi
        pp = pubpeer_urls(rec["rw_notes"], cand.get("rw_urls") if cand else None)
        notice_text, source = "", "none"
        if notice_doi:
            rec["notice_url"] = f"https://doi.org/{notice_doi}"
            # Crossref
            try:
                m = crossref_work(cl, notice_doi)
                if m:
                    rec["notice_title"] = (m.get("title") or [None])[0]
                    abs_t = clean_jats(m.get("abstract") or "")
                    if abs_t and len(abs_t) > len(notice_text):
                        notice_text, source = abs_t, "crossref_abstract"
            except Exception as e:
                rec["errors"].append(f"crossref_failed:{type(e).__name__}")
            # EuropePMC -> PMCID -> fullTextXML
            try:
                hit = epmc_by_doi(cl, notice_doi)
                if hit:
                    if hit.get("pmcid"):
                        pid = hit["pmcid"].split("/")[-1]
                        if not pid.upper().startswith("PMC"):
                            pid = "PMC" + pid
                        rec["notice_pmcid"] = pid
                    if not rec["notice_title"]:
                        rec["notice_title"] = hit.get("title")
                    if rec["notice_pmcid"]:
                        r = sget(cl, f"https://www.ebi.ac.uk/europepmc/webservices/rest/{rec['notice_pmcid']}/fullTextXML")
                        if r and r.status_code == 200 and r.text:
                            ft = xml_notice_text(r.text)
                            if len(ft) > len(notice_text):
                                notice_text, source = ft, "europepmc_fulltext"
                    if not notice_text and hit.get("abstractText"):
                        at = clean_jats(hit["abstractText"])
                        if len(at) > 30:
                            notice_text, source = at, "europepmc_abstract"
            except Exception as e:
                rec["errors"].append(f"epmc_failed:{type(e).__name__}")
            # Publisher landing fallback
            if len(notice_text) < 200:
                try:
                    r = sget(cl, f"https://doi.org/{notice_doi}")
                    if r and r.status_code == 200 and r.text:
                        pp.extend(pubpeer_urls(r.text))
                        txt = strip_html(r.text)
                        idx = txt.lower().find("retraction")
                        snippet = txt[idx: idx+8000] if idx >= 0 else txt[:8000]
                        if len(snippet) > len(notice_text):
                            notice_text, source = snippet, "publisher_page"
                except Exception as e:
                    rec["errors"].append(f"publisher_failed:{type(e).__name__}")
        else:
            # No notice DOI at all: try EuropePMC title search for a retraction hit
            try:
                hit = epmc_by_doi(cl, pos["doi"])
                if hit and hit.get("abstractText"):
                    notice_text, source = clean_jats(hit["abstractText"]), "europepmc_abstract_of_original"
            except Exception as e:
                rec["errors"].append(f"epmc_original_failed:{type(e).__name__}")
        # de-dup pubpeer preserving order
        seen = set(); dedup = []
        for u in pp:
            if u not in seen:
                seen.add(u); dedup.append(u)
        rec["pubpeer_urls"] = dedup
        rec["notice_text"] = notice_text[:16000]
        rec["notice_source"] = source
        rec["figure_mentions"] = figure_mentions(rec["notice_text"])
    return rec

def main():
    pos_data = json.loads((BASE / "shard_positives.json").read_text(encoding="utf-8"))
    positives = pos_data["positives"]
    pool = json.loads(POOL.read_text(encoding="utf-8"))
    cand = {c["doi"].lower(): c for c in pool["candidates"]}
    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(enrich_one, p, cand.get(p["doi"].lower())): p["doi"] for p in positives}
        done = 0
        for fut in as_completed(futs):
            doi = futs[fut]
            try:
                rec = fut.result()
            except Exception as e:
                rec = {"doi": doi, "notice_doi": None, "notice_title": None, "notice_url": None,
                       "notice_pmcid": None, "notice_text": "", "notice_source": "none",
                       "pubpeer_urls": [], "figure_mentions": [], "errors": [f"fatal:{type(e).__name__}:{e}"]}
            results[doi] = rec
            done += 1
            print(f"[{done}/83] {doi} notice={rec.get('notice_doi')} source={rec.get('notice_source')} text_len={len(rec.get('notice_text') or '')} figs={len(rec.get('figure_mentions') or [])} pp={len(rec.get('pubpeer_urls') or [])}", flush=True)
    ordered = [results[p["doi"]] for p in positives]
    OUT.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
    from collections import Counter
    print("WROTE", OUT)
    print("by_source", Counter(r["notice_source"] for r in ordered))
    print("with_notice_doi", sum(1 for r in ordered if r["notice_doi"]))
    print("with_notice_text>=200", sum(1 for r in ordered if len(r.get("notice_text") or "") >= 200))
    print("with_pubpeer", sum(1 for r in ordered if r.get("pubpeer_urls")))
    print("with_fig_mentions", sum(1 for r in ordered if r.get("figure_mentions")))

if __name__ == "__main__":
    main()
