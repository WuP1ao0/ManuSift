"""Phase-2 supplement for s4 image quotas: PMC S3 OA pdfs, Fatcat, OpenAIRE,
CORE, arXiv/S2 title search, MDPI landing scrape, Crossref posted-content
preprints, plus multi-copy watermark-strip attempts. Reuses phase-1 staging;
on quota completion delegates trim+pair to supplement_image.main().
"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import re
import shutil
import sys
import tarfile  # noqa: F401  (kept for future tgz routes)
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlparse

SHARD = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s4_chem_materials")
SCRIPTS = Path(r"D:\ManuSift\benchmarks\bench_500\scripts")
sys.path.insert(0, str(SCRIPTS))
import shard_lib as sl  # noqa: E402
import pikepdf  # noqa: E402


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_shard = _load(SCRIPTS / "01_run_shard.py", "run_shard2")
supp1 = _load(SHARD / "scripts" / "supplement_image.py", "supplement_image")

POS_DIR = SHARD / "pos_pdfs"
CACHE_DIR = SHARD / "http_cache"
STAGING = SHARD / "scripts" / "supplement_staging.json"
LOG_PATH = SHARD / "scripts" / "supplement2_log.json"
QUOTAS = supp1.QUOTAS
NEED_MODS = supp1.NEED_MODS
S3_BASE = "https://pmc-oa-opendata.s3.amazonaws.com"


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def write_json(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def norm_pmcid(v) -> str | None:
    if not v:
        return None
    tail = str(v).split("/")[-1]
    return tail if tail.upper().startswith("PMC") else "PMC" + tail


def s3_pmc_pdf_urls(client, pmcid: str | None) -> list[str]:
    if not pmcid:
        return []
    data = sl.cached_get_json(client, f"{S3_BASE}/?list-type=2&prefix={pmcid}", CACHE_DIR, retries=1)
    if not data:
        return []
    # cached_get_json parses JSON; S3 listing is XML -> fetch raw instead when needed
    return []


def s3_pmc_pdf_urls_raw(client, pmcid: str | None) -> list[str]:
    if not pmcid:
        return []
    try:
        r = client.get(f"{S3_BASE}/?list-type=2&prefix={pmcid}", timeout=15.0)
        if r.status_code != 200:
            return []
        keys = re.findall(r"<Key>([^<]+)</Key>", r.text)
        return [f"{S3_BASE}/{k}" for k in keys if k.lower().endswith(".pdf")]
    except Exception:
        return []


def recursive_urls(obj, out: list[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in ("url", "downloadurl", "fulltext", "full_text_url") and isinstance(v, str) and v.startswith("http"):
                out.append(v)
            elif k.lower() in ("fulltext", "full_text") and isinstance(v, list):
                for item in v:
                    if isinstance(item, str) and item.startswith("http"):
                        out.append(item)
                    else:
                        recursive_urls(item, out)
            else:
                recursive_urls(v, out)
    elif isinstance(obj, list):
        for item in obj:
            recursive_urls(item, out)


def gather_new_urls(cand: dict, oa_work: dict | None, client) -> list[tuple[str, str]]:
    doi = cand["doi"]
    title = cand.get("rw_title") or (oa_work or {}).get("title") or ""
    picked: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(tag, u):
        if u and u.startswith("http") and u not in seen:
                    # skip known Cloudflare-challenged hosts (do not attempt to bypass)
            host = urlparse(u).netloc
            if host in ("europepmc.org", "pubs.rsc.org"):
                return
            seen.add(u)
            picked.append((tag, u))

    # 1) PMC OA S3 pdf (new NCBI cloud service; listing is public XML)
    pmcid = norm_pmcid(((oa_work or {}).get("ids") or {}).get("pmcid"))
    for u in s3_pmc_pdf_urls_raw(client, pmcid):
        add("pmc_s3_pdf", u)
    # 2) Fatcat (Internet Archive Scholar index)
    fc = sl.cached_get_json(client, f"https://api.fatcat.wiki/v0/release/lookup?doi={quote(doi, safe='')}&expand=files,webcaptures&hide=abstracts,refs", CACHE_DIR, retries=1)
    if fc:
        urls: list[str] = []
        recursive_urls(fc, urls)
        for u in urls:
            if ".pdf" in u.lower() or "archive.org/download" in u or "web.archive.org" in u:
                add("fatcat", u)
    # 3) OpenAIRE fulltexts
    oa_data = sl.cached_get_json(client, f"https://api.openaire.eu/search/publications?doi={quote(doi, safe='')}&format=json", CACHE_DIR, retries=1)
    if oa_data:
        urls2: list[str] = []
        recursive_urls(oa_data, urls2)
        for u in urls2:
            if ".pdf" in u.lower():
                add("openaire", u)
    # 4) CORE works search
    core = sl.cached_get_json(client, f"https://api.core.ac.uk/v3/search/works?q={quote('doi:' + chr(34) + doi + chr(34), safe='')}&limit=2", CACHE_DIR, retries=1)
    if core:
        urls3: list[str] = []
        recursive_urls(core, urls3)
        for u in urls3:
            if ".pdf" in u.lower():
                add("core", u)
    # 5) arXiv by title
    au = supp1.arxiv_title_pdf(client, title)
    if au:
        add("arxiv_title", au)
    # 6) Semantic Scholar title search
    s2s = sl.cached_get_json(client, f"https://api.semanticscholar.org/graph/v1/paper/search?query={quote(title, safe='')}&limit=2&fields=title,openAccessPdf", CACHE_DIR, retries=1)
    if s2s:
        for item in s2s.get("data") or []:
            it = item.get("title") or ""
            if it and title and (title.lower()[:40] in it.lower() or it.lower()[:40] in title.lower()):
                add("s2_title", (item.get("openAccessPdf") or {}).get("url"))
    # 7) Crossref posted-content (preprints with their own DOI) by title
    crq = sl.cached_get_json(client, f"https://api.crossref.org/works?query.title={quote(title, safe='')}&rows=3&filter=type:posted-content&select=DOI,URL,title", CACHE_DIR, retries=1)
    if crq:
        for item in ((crq.get("message") or {}).get("items") or []):
            pdoi = (item.get("DOI") or "").lower()
            purl = item.get("URL") or ""
            if pdoi.startswith("10.1101/"):
                add("crossref_preprint", f"https://www.biorxiv.org/content/{pdoi.split('/',1)[1]}.full.pdf")
                add("crossref_preprint", f"https://www.medrxiv.org/content/{pdoi.split('/',1)[1]}.full.pdf")
            elif pdoi.startswith("10.21203/"):
                m = re.search(r"(rs-\d+)", purl)
                if m:
                    add("crossref_preprint", f"https://www.researchsquare.com/article/{m.group(1)}/latest.pdf")
            elif pdoi.startswith("10.26434/"):
                try:
                    r = client.get(purl, timeout=15.0)
                    if r.status_code == 200:
                        for pu in re.findall(r'https://chemrxiv\.org/[^\s"\']*\.pdf[^\s"\']*', r.text):
                            add("crossref_preprint", pu)
                except Exception:
                    pass
            elif pdoi.startswith("10.48550/") or "arxiv" in purl:
                m = re.search(r"(arXiv[:/\s]*)([\d.]+)", purl)
                if m:
                    add("crossref_preprint", f"https://arxiv.org/pdf/{m.group(2)}.pdf")
    # 8) MDPI landing scrape for mdpi-res pdf link
    if doi.startswith("10.3390/"):
        cr_data = sl.cached_get_json(client, f"https://api.crossref.org/works/{quote(doi, safe='')}", CACHE_DIR, retries=1)
        cr_url = ((cr_data or {}).get("message") or {}).get("URL") or ""
        if "mdpi.com" in cr_url:
            try:
                r = client.get(cr_url, timeout=15.0)
                if r.status_code == 200:
                    for pu in re.findall(r'https://mdpi-res\.com/[^\s"\']*', r.text):
                        add("mdpi_scrape", pu)
                    for pu in re.findall(r'href="([^"]*/pdf\?version=[^"]*)"', r.text):
                        add("mdpi_scrape", pu if pu.startswith("http") else "https://www.mdpi.com" + pu)
            except Exception:
                pass
    # 9) Phase-1 style urls minus Cloudflare hosts (retry reachable pdfs; multi-wm strip is the delta)
    for tag, u in supp1.gather_urls(cand, oa_work, client):
        add(f"p1:{tag}", u)
    return picked[:20]


WM_RE_B = re.compile(rb"(RETRACTED|WITHDRAWN|Retracted\s+Article|Watermark)", re.I)


def _wm_in_bytes(data: bytes) -> bool:
    if WM_RE_B.search(data):
        return True
    for enc in ("utf-16-be", "utf-16-le"):
        try:
            t = data.decode(enc, errors="ignore").lower()
            if "retracted" in t or "withdrawn" in t:
                return True
        except Exception:
            pass
    low = data.lower()
    return b"r\x00e\x00t\x00r\x00a\x00c\x00t\x00e\x00d\x00" in low or b"r\x00e\x00t\x00r\x00a\x00c\x00t\x00e\x00d" in low


def strip_v2(raw_pdf: Path, out_pdf: Path) -> dict | None:
    """UTF-16-aware variant of shard_lib lossless strip (own dir only)."""
    try:
        with pikepdf.open(raw_pdf) as pdf:
            if pdf.is_encrypted or len(pdf.pages) < 3:
                return None
            for page in pdf.pages:
                if "/Annots" in page:
                    keep = []
                    for ann in page["/Annots"]:
                        try:
                            aobj = ann.get_object() if hasattr(ann, "get_object") else ann
                            sub = str(aobj.get("/Subtype", ""))
                            txt = f"{aobj.get('/Contents','')} {aobj.get('/T','')} {aobj.get('/Name','')} {aobj.get('/Subj','')}"
                            drop = sub in ("/Watermark", "/Stamp") or sl.WATERMARK_WORD_RE.search(txt)
                            if not drop and "/AP" in aobj and "/N" in aobj["/AP"]:
                                apn = aobj["/AP"]["/N"]
                                if isinstance(apn, pikepdf.Stream) and _wm_in_bytes(apn.read_bytes()):
                                    drop = True
                            if not drop:
                                keep.append(ann)
                        except Exception:
                            keep.append(ann)
                    if keep:
                        page["/Annots"] = pikepdf.Array(keep)
                    else:
                        del page["/Annots"]
                res = page.get("/Resources")
                if res and "/XObject" in res:
                    for xname in list(res["/XObject"].keys()):
                        try:
                            xo = res["/XObject"][xname]
                            if not isinstance(xo, pikepdf.Stream):
                                continue
                            if str(xo.get("/Subtype", "")) != "/Form":
                                continue  # NEVER touch /Image XObjects
                            if _wm_in_bytes(xo.read_bytes()) or "watermark" in str(xname).lower():
                                xo.write(b"")
                        except Exception:
                            continue
                try:
                    ops = pikepdf.parse_content_stream(page)
                    new_ops = []
                    in_bt = False
                    bt_buf = []

                    def block_is_wm(buf) -> bool:
                        for operands, operator in buf:
                            if str(operator) in ("Tj", "TJ", "'", '"'):
                                for o in operands:
                                    ob = str(o).encode("utf-8", errors="ignore")
                                    if _wm_in_bytes(ob) or sl.WATERMARK_WORD_RE.search(str(o)):
                                        return True
                                    try:
                                        raw_b = bytes(o)
                                        if _wm_in_bytes(raw_b):
                                            return True
                                    except Exception:
                                        pass
                        return False

                    for operands, operator in ops:
                        op_str = str(operator)
                        if op_str == "BT":
                            in_bt = True
                            bt_buf = [(operands, operator)]
                        elif in_bt:
                            bt_buf.append((operands, operator))
                            if op_str == "ET":
                                in_bt = False
                                if not block_is_wm(bt_buf):
                                    new_ops.extend(bt_buf)
                                bt_buf = []
                        else:
                            new_ops.append((operands, operator))
                    if bt_buf:
                        new_ops.extend(bt_buf)
                    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
                except Exception:
                    pass
            if pdf.docinfo:
                for k in list(pdf.docinfo.keys()):
                    val = str(pdf.docinfo[k])
                    if sl.WATERMARK_WORD_RE.search(val):
                        pdf.docinfo[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", "", val, flags=re.I).strip()
            with pdf.open_metadata(set_pikepdf_as_editor=False) as xmp:
                for k in list(xmp.keys()):
                    v = xmp.get(k)
                    if isinstance(v, str) and sl.WATERMARK_WORD_RE.search(v):
                        xmp[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", "", v, flags=re.I).strip()
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            pdf.save(out_pdf)
    except Exception:
        out_pdf.unlink(missing_ok=True)
        return None
    audit = sl.audit_pdf(out_pdf, check_visual_red=True)
    if audit["clean"]:
        audit["watermark_stripped"] = True
        return audit
    out_pdf.unlink(missing_ok=True)
    return None


def acquire2(cand: dict, oa_work: dict | None) -> dict:
    doi, mod, dom = cand["doi"], cand["modality"], cand["domain"]
    tag = sl.short_hash(doi)
    tmp_raw = POS_DIR / f"_tmp_raw_{tag}.pdf"
    tmp_strip = POS_DIR / f"_tmp_strip_{tag}.pdf"
    final_pdf = POS_DIR / f"{dom}__{mod}__{tag}.pdf"
    attempts: list[dict] = []
    wm_files: list[tuple[Path, str, str]] = []
    with sl.make_client(15.0) as client:
        urls = gather_new_urls(cand, oa_work, client)
        for src_tag, url in urls:
            ok, msg = sl.download_pdf_url(client, url, tmp_raw)
            if not ok:
                attempts.append({"src": src_tag, "url": url[:160], "status": msg})
                continue
            audit = sl.audit_pdf(tmp_raw, check_visual_red=True)
            if audit["clean"]:
                if audit.get("title_has_retracted"):
                    sl.sanitize_pdf_metadata_inplace(tmp_raw)
                    audit = sl.audit_pdf(tmp_raw, check_visual_red=True)
                if audit["clean"]:
                    shutil.move(str(tmp_raw), str(final_pdf))
                    for wf, _, _ in wm_files:
                        wf.unlink(missing_ok=True)
                    return run_shard._build_pos_record(
                        cand, oa_work, final_pdf, audit, acq_method="open_api",
                        sub_source=f"supplement2:{src_tag}", source_url=url,
                        watermark_stripped=False, raw_sha256=audit["sha256"],
                        companions=[], attempts=attempts)
            attempts.append({"src": src_tag, "url": url[:160], "status": "hygiene_fail", "reasons": audit["reject_reasons"]})
            if len(wm_files) < 3 and audit["page_count"] >= 3 and audit["text_layer"] and audit["pikepdf_ok"] and not audit["encrypted"]:
                keep = POS_DIR / f"_tmp_wm{len(wm_files)}_{tag}.pdf"
                shutil.move(str(tmp_raw), str(keep))
                wm_files.append((keep, src_tag, url))
            else:
                tmp_raw.unlink(missing_ok=True)
        for wf, src_tag, url in wm_files:
            raw_sha = sl.sha256_file(wf)
            saudit = sl.try_lossless_watermark_strip(wf, tmp_strip)
            if not (saudit and saudit["clean"]):
                saudit = strip_v2(wf, tmp_strip)
            if saudit and saudit["clean"]:
                wf.unlink(missing_ok=True)
                shutil.move(str(tmp_strip), str(final_pdf))
                return run_shard._build_pos_record(
                    cand, oa_work, final_pdf, saudit, acq_method="lossless_watermark_strip",
                    sub_source=f"supplement2:{src_tag}_stripped", source_url=url,
                    watermark_stripped=True, raw_sha256=raw_sha, companions=[], attempts=attempts)
            attempts.append({"src": f"{src_tag}:strip", "url": url[:160], "status": "still_contaminated"})
            tmp_strip.unlink(missing_ok=True)
    for wf, _, _ in wm_files:
        wf.unlink(missing_ok=True)
    tmp_raw.unlink(missing_ok=True)
    return {"doi": doi, "modality": mod, "clean": False, "attempts": attempts}


def main() -> int:
    pool = load_json(SHARD.parent.parent / "shard_pools" / "s4_chem_materials_pool.json")
    posdoc = load_json(SHARD / "shard_positives.json")
    positives = {r["doi"]: r for r in posdoc["positives"]}
    counts = Counter(r["modality"] for r in positives.values())
    need = {m: max(0, QUOTAS[m] - counts[m]) for m in NEED_MODS}
    staging: dict[str, dict] = {}
    if STAGING.exists():
        for r in load_json(STAGING).get("records", []):
            if Path(r.get("pdf_path", "")).exists():
                staging[r["doi"]] = r
    used_shas = {r["pdf_sha256"] for r in positives.values()} | {r["pdf_sha256"] for r in staging.values()}
    have = Counter(r["modality"] for r in staging.values())

    def remaining(mod):
        return need[mod] - have[mod]

    print("counts:", dict(counts), "need:", need, "staging have:", dict(have), flush=True)
    log: list[dict] = []
    cand_by_mod: dict[str, list[dict]] = {}
    for mod in NEED_MODS:
        lst = [c for c in pool["candidates"] if c["modality"] == mod and c["doi"] not in positives and c["doi"] not in staging]
        lst.sort(key=supp1.priority)
        cand_by_mod[mod] = lst
    oa_map: dict[str, dict] = {}
    with sl.make_client(15.0) as client:
        for mod in NEED_MODS:
            oa_map.update(sl.openalex_batch_by_dois(client, [c["doi"] for c in cand_by_mod[mod]], CACHE_DIR))

    for mod in NEED_MODS:
        queue = cand_by_mod[mod]
        idx = 0
        while remaining(mod) > 0 and idx < len(queue):
            chunk = queue[idx:idx + 12]
            idx += 12
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
                futs = {ex.submit(acquire2, c, oa_map.get(c["doi"])): c for c in chunk}
                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    if res.get("clean"):
                        if res["pdf_sha256"] in used_shas or remaining(mod) <= 0:
                            Path(res["pdf_path"]).unlink(missing_ok=True)
                            log.append({"doi": res["doi"], "modality": mod, "status": "surplus_dup_dropped"})
                            continue
                        used_shas.add(res["pdf_sha256"])
                        staging[res["doi"]] = res
                        have[mod] += 1
                        log.append({"doi": res["doi"], "modality": mod, "status": "accepted", "src": res.get("sub_source"), "url": res.get("source_url", "")[:200]})
                        print(f"ACCEPT {mod} {have[mod]}/{need[mod]} {res['doi']} via {res.get('sub_source')}", flush=True)
                    else:
                        log.append({"doi": res["doi"], "modality": mod, "status": "fail", "attempts": res.get("attempts", [])[-12:]})
            write_json(STAGING, {"records": list(staging.values())})
            write_json(LOG_PATH, {"log": log})
            print(f"{mod} progress have={have[mod]}/{need[mod]} tried={idx}/{len(queue)}", flush=True)
        if remaining(mod) > 0:
            print(f"WARNING {mod} still short {remaining(mod)}", flush=True)

    if any(remaining(m) > 0 for m in NEED_MODS):
        print(" quotas not met after phase2; staging kept", flush=True)
        return 3
    print("phase2 quotas met in staging; delegating trim+pair to supplement_image.main()", flush=True)
    return supp1.main()


if __name__ == "__main__":
    raise SystemExit(main())
