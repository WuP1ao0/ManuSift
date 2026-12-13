"""Harvest clean companion Source Data (.xlsx/.xls/.csv) for dev+calib hard negatives
via direct OA article links (Nature/Springer/BMC/eLife/PLOS/Frontiers/PeerJ) and run a
strict companion-Excel hard-negative stress test against manusift-core.

NEVER reads or touches `val` split entries. Writes strictly under
`benchmarks/bench_500/companion_neg_stress/`.
"""
from __future__ import annotations

import os

for _k in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "OPENCV_FOR_THREADS_NUM",
):
    os.environ[_k] = "1"
os.environ["MANUSIFT_CROSSREF_OFFLINE"] = "1"
os.environ["MANUSIFT_OPENALEX_ENABLED"] = "0"
os.environ["MANUSIFT_DAS_RESOLUTION_ENABLED"] = "0"

import argparse
import concurrent.futures
import hashlib
import json
import re
import shutil
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx

ROOT = Path(r"D:\ManuSift")
GOLD_PATH = ROOT / "benchmarks" / "bench_500" / "manifests" / "gold.v2.json"
OUT_ROOT = ROOT / "benchmarks" / "bench_500" / "companion_neg_stress"
COMP_DIR = OUT_ROOT / "companions"
MANIFEST_PATH = OUT_ROOT / "manifest.json"
EVAL_REPORT_PATH = OUT_ROOT / "stress_eval_report.json"

PRIORITY_PREFIXES = ("10.1038", "10.7554", "10.1186", "10.1371", "10.1007", "10.3389", "10.7717")

_ABS_TABULAR_RE = re.compile(
    r"https?://[^\s\"'<>()]+?\.(?:xlsx|xls|csv)(?:\?[^\s\"'<>()]*)?",
    re.IGNORECASE,
)
_HREF_TABULAR_RE = re.compile(
    r'href=["\']([^"\']+?\.(?:xlsx|xls|csv)(?:\?[^"\']*)?)["\']',
    re.IGNORECASE,
)
_PLOS_ASSET_RE = re.compile(
    r'href=["\']([^"\']*article/file\?id=10\.1371/journal\.[^"\']+&amp;type=supplementary)["\']',
    re.IGNORECASE,
)


def _short_hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]


def _make_client(timeout: float = 15.0) -> httpx.Client:
    return httpx.Client(
        headers={
            "User-Agent": "ManuSiftBenchmark/2.1 (mailto:benchmark@manusift.example)",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
        trust_env=False,
        follow_redirects=True,
        timeout=timeout,
    )


def _extract_tabular_urls(html: str, base_url: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for u in _ABS_TABULAR_RE.findall(html):
        u_clean = u.replace("&amp;", "&").rstrip(".,;)")
        if u_clean not in seen:
            seen.add(u_clean)
            urls.append(u_clean)
    for rel in _HREF_TABULAR_RE.findall(html):
        full = urljoin(base_url, rel.replace("&amp;", "&"))
        if full not in seen:
            seen.add(full)
            urls.append(full)
    # Prefer Source Data / MOESM / xlsx over csv
    urls.sort(
        key=lambda u: (
            0 if "source" in u.lower() else 1,
            0 if ".xlsx" in u.lower() else (1 if ".xls" in u.lower() else 2),
            u,
        )
    )
    return urls[:4]


def _article_url_for_doi(doi: str) -> str:
    if doi.startswith("10.1038/"):
        slug = doi.split("/", 1)[1]
        return f"https://www.nature.com/articles/{slug}"
    return f"https://doi.org/{doi}"


def _is_valid_spreadsheet(data: bytes, ext: str) -> bool:
    if len(data) < 256 or len(data) > 15_000_000:
        return False
    low = ext.lower()
    if low == ".xlsx":
        return data[:2] == b"PK"
    if low == ".xls":
        return data[:4] == b"\xd0\xcf\x11\xe0" or data[:2] == b"PK"
    if low == ".csv":
        head = data[:512].lstrip()
        return not head.startswith((b"<html", b"<!DOCTYPE", b"<!doctype", b"<?xml"))
    return True


def _harvest_one(rec: dict[str, Any]) -> dict[str, Any] | None:
    doi = rec["doi"]
    tag = _short_hash(doi)
    art_url = _article_url_for_doi(doi)
    saved: list[str] = []
    try:
        with _make_client(timeout=14.0) as client:
            r = client.get(art_url)
            if r.status_code != 200 or not r.text:
                return None
            # Quick check that the landing page is NOT a retraction notice
            head_low = r.text[:40000].lower()
            if "retracted article:" in head_low or "this article has been retracted" in head_low:
                return None
            tab_urls = _extract_tabular_urls(r.text, str(r.url))
            if not tab_urls:
                return None
            COMP_DIR.mkdir(parents=True, exist_ok=True)
            for idx, u in enumerate(tab_urls):
                try:
                    fr = client.get(u, timeout=18.0)
                    if fr.status_code != 200:
                        continue
                    raw_name = Path(u.split("?", 1)[0]).name or f"suppl_{idx}.xlsx"
                    ext = Path(raw_name).suffix.lower()
                    if ext not in (".xlsx", ".xls", ".csv"):
                        continue
                    if not _is_valid_spreadsheet(fr.content, ext):
                        continue
                    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name)[:80]
                    dest = COMP_DIR / f"{tag}__{safe_name}"
                    dest.write_bytes(fr.content)
                    saved.append(str(dest))
                    if len(saved) >= 3:
                        break
                except Exception:
                    continue
    except Exception:
        return None
    if not saved:
        return None
    return {
        "doi": doi,
        "split": rec["split"],
        "domain": rec.get("domain"),
        "journal": rec.get("journal"),
        "year": rec.get("year"),
        "pdf_path": rec["pdf_path"],
        "pdf_sha256": rec["pdf_sha256"],
        "companion_files": saved,
    }


def harvest(target: int, workers: int) -> list[dict[str, Any]]:
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    existing: dict[str, dict[str, Any]] = {}
    if MANIFEST_PATH.exists():
        old = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        for rec in old.get("records") or []:
            valid_files = [f for f in rec.get("companion_files") or [] if Path(f).exists()]
            if valid_files and Path(rec["pdf_path"]).exists():
                rec["companion_files"] = valid_files
                existing[rec["doi"]] = rec
    if len(existing) >= target:
        print(f"[harvest] already have {len(existing)} >= {target} companion hard negatives", flush=True)
        return list(existing.values())

    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    negs = [
        r
        for r in gold["records"]
        if r["split"] in ("dev", "calib")
        and r["label"] == "negative"
        and r["doi"] not in existing
        and r["doi"].split("/")[0] in PRIORITY_PREFIXES
        and Path(r["pdf_path"]).exists()
    ]
    negs.sort(key=lambda r: (PRIORITY_PREFIXES.index(r["doi"].split("/")[0]), r["doi"]))
    print(f"[harvest] scanning {len(negs)} OA dev+calib hard negatives (existing={len(existing)}, target={target})", flush=True)

    checked = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_harvest_one, r) for r in negs]
        for fut in concurrent.futures.as_completed(futs):
            checked += 1
            res = fut.result()
            if res is not None:
                existing[res["doi"]] = res
                if len(existing) % 5 == 0 or len(existing) >= target:
                    print(
                        f"[harvest] HIT {len(existing)}/{target} (checked={checked}/{len(negs)}): "
                        f"{res['doi']} ({len(res['companion_files'])} files)",
                        flush=True,
                    )
                    MANIFEST_PATH.write_text(
                        json.dumps({"n": len(existing), "records": sorted(existing.values(), key=lambda x: x["doi"])}, indent=2, ensure_ascii=False),
                        encoding="utf-8",
                    )
                if len(existing) >= target:
                    for f in futs:
                        f.cancel()
                    break
            elif checked % 25 == 0:
                print(f"[harvest] checked={checked}/{len(negs)} hits={len(existing)}", flush=True)

    recs = sorted(existing.values(), key=lambda x: x["doi"])
    MANIFEST_PATH.write_text(
        json.dumps({"n": len(recs), "records": recs}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"[harvest] DONE: {len(recs)} companion hard negatives saved to {MANIFEST_PATH}", flush=True)
    return recs


def _eval_one(rec: dict[str, Any]) -> dict[str, Any]:
    import cv2

    cv2.setNumThreads(1)
    from manusift_core import CoreConfig, ingest_document, run_screening

    t0 = time.perf_counter()
    tmp_dir = Path(tempfile.mkdtemp(prefix="ms_comp_neg_"))
    try:
        cfg = CoreConfig(
            cache_dir=tmp_dir / "_cache",
            fingerprint_index_path=tmp_dir / "fp.sqlite",
            crossref_enabled=False,
            openalex_enabled=False,
            das_resolution_enabled=False,
            finding_calibrate=True,
        )
        doc = ingest_document(
            Path(rec["pdf_path"]),
            trace_id=rec["pdf_sha256"][:12],
            work_dir=tmp_dir,
            companion_paths=[Path(p) for p in rec["companion_files"]],
            config=cfg,
        )
        out = run_screening(doc, tier="full", config=cfg)
        dur_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        highs = [
            {
                "detector": f.detector,
                "check": str((f.raw or {}).get("check") or (f.raw or {}).get("kind") or "(none)"),
                "title": f.title,
                "location": f.location,
                "evidence": str(f.evidence)[:240],
            }
            for f in out.findings
            if f.severity == "high"
        ]
        meds = Counter(f.detector for f in out.findings if f.severity == "medium")
        return {
            "doi": rec["doi"],
            "split": rec["split"],
            "domain": rec.get("domain"),
            "companion_files": [Path(p).name for p in rec["companion_files"]],
            "table_count": len(doc.tables or []),
            "verdict": out.verdict,
            "score": out.score,
            "duration_ms": dur_ms,
            "detector_errors": out.detector_errors,
            "high_findings": highs,
            "medium_counts": dict(meds),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run_stress_eval(recs: list[dict[str, Any]], workers: int = 2, tag: str = "before_cal") -> dict[str, Any]:
    t0 = time.perf_counter()
    results: list[dict[str, Any]] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(_eval_one, recs):
            results.append(res)
    wall_s = round(time.perf_counter() - t0, 1)
    n = len(results)
    hi_papers = [r for r in results if r["high_findings"]]
    det_hi = Counter()
    chk_hi = Counter()
    for r in hi_papers:
        for d in {f["detector"] for f in r["high_findings"]}:
            det_hi[d] += 1
        for pair in {(f["detector"], f["check"]) for f in r["high_findings"]}:
            chk_hi[pair] += 1
    verdicts = Counter(r["verdict"] for r in results)
    durs = sorted(r["duration_ms"] for r in results)
    errs = sum(len(r["detector_errors"] or {}) for r in results)
    summary = {
        "tag": tag,
        "n_papers": n,
        "wall_s": wall_s,
        "detector_errors": errs,
        "high_fp_papers": len(hi_papers),
        "high_fp_rate": round(len(hi_papers) / max(1, n), 4),
        "verdicts": dict(verdicts),
        "mean_ms": round(sum(durs) / max(1, n), 1),
        "median_ms": round(durs[n // 2], 1) if durs else 0.0,
        "high_fp_by_detector": dict(det_hi.most_common()),
        "high_fp_by_subcheck": {f"{k[0]}::{k[1]}": v for k, v in chk_hi.most_common()},
        "high_fp_details": hi_papers,
        "results": results,
    }
    out_p = OUT_ROOT / f"stress_eval_{tag}.json"
    out_p.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    EVAL_REPORT_PATH.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"[stress:{tag}] n={n} wall={wall_s}s errs={errs} mean={summary['mean_ms']}ms med={summary['median_ms']}ms\n"
        f"  HIGH_FP: {len(hi_papers)}/{n} ({summary['high_fp_rate']*100:.2f}%) verdicts={dict(verdicts)}\n"
        f"  BY_DETECTOR: {dict(det_hi.most_common())}\n"
        f"  BY_SUBCHECK: {summary['high_fp_by_subcheck']}",
        flush=True,
    )
    return summary


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--harvest", action="store_true")
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--target", type=int, default=50)
    ap.add_argument("--harvest-workers", type=int, default=10)
    ap.add_argument("--eval-workers", type=int, default=2)
    ap.add_argument("--tag", default="before_cal")
    args = ap.parse_args()

    if args.harvest:
        recs = harvest(args.target, args.harvest_workers)
    else:
        recs = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["records"]

    if args.eval and recs:
        run_stress_eval(recs, workers=args.eval_workers, tag=args.tag)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
