"""val_v2 Stage-2 M1 step 1: global merge, cross-shard dedupe/repair,
uniform PDF metadata hygiene, full re-verification, and the cross-corpus
isolation audit against exclusion_index.json + bench_500.

Reads (read-only):
  benchmarks/val_v2/shards/{s1..s4}/shard_positives.json + shard_negatives.json
    (S1/S2 store {"positives": [...]}/{"negatives": [...]} dicts;
     S3/S4 store bare JSON lists -- both shapes are handled.)
  benchmarks/val_v2/manifests/exclusion_index.json
  benchmarks/bench_500/manifests/corpus_manifest.json
  benchmarks/val_v2/scripts/val_v2_lib.py (audit / sha / companion helpers)

Writes (only):
  benchmarks/val_v2/manifests/corpus_manifest.json
  benchmarks/val_v2/manifests/dedupe_and_cross_corpus_report.json
  benchmarks/val_v2/data/repaired_neg_pdfs/        (re-paired negatives, if any)
  benchmarks/val_v2/data/repaired_neg_companions/  (their companions, if any)
  benchmarks/val_v2/data/sanitized_pdfs/           (uniform-metadata copies)
  benchmarks/val_v2/data/repair_oacache/, repair_tmp/  (OpenAlex cache / scratch)

Rules:
  * Canonical pair_id val_v2_001..val_v2_100 in shard order s1,s2,s3,s4
    (file order within each shard's positives list); cohort excel_paired
    for s1+s2, multimodal_non_excel for s3+s4.
  * Kept negatives: first occurrence in global order (s1..s4, file order)
    whose DOI and PDF SHA-256 are unused by positives and earlier kept
    negatives. Later collisions are re-paired with
    val_v2_lib.find_paired_hard_negative(require_tabular=pos.has_tabular).
  * Uniform metadata hygiene: a PDF needs a sanitized copy when its
    (pymupdf) producer or creator metadata is non-empty, or pikepdf finds a
    non-empty Producer/Creator in DocInfo/XMP. The copy (shard files are
    never mutated) has retracted tokens stripped, then /Producer + /Creator
    deleted from DocInfo and pdf:Producer + xap:CreatorTool deleted from
    XMP (surgical: title/author/subject/content are untouched). The copy is
    re-audited (clean, producer == creator == "") before the manifest
    points at it. PDFs already uniform keep their original path/SHA-256.
  * Cross-corpus isolation: 0 DOI / PDF SHA-256 / author ORCID / OpenAlex
    author ID overlap vs exclusion_index.json and vs bench_500.
  * Non-template pHash overlap vs bench_500 (rules of bench_500
    04_group_split_seal.py as enumerated for val_v2: min_edge>=96,
    aspect<=4.0, 32x32 gray std>=8.0, drop exact hashes in >10 papers
    across the combined corpus; Hamming<=4). A secondary count applying
    bench_500's >20-paper hash-cluster template guard is also reported.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import imagehash
import numpy as np
import pikepdf
from PIL import Image

ROOT = Path(r"D:\ManuSift")
VAL = ROOT / "benchmarks" / "val_v2"
sys.path.insert(0, str(VAL / "scripts"))
import val_v2_lib as vlib  # noqa: E402

SHARDS_DIR = VAL / "shards"
MANIFESTS = VAL / "manifests"
DATA = VAL / "data"
REPAIRED_PDF_DIR = DATA / "repaired_neg_pdfs"
REPAIRED_COMP_DIR = DATA / "repaired_neg_companions"
SANITIZED_DIR = DATA / "sanitized_pdfs"
REPAIR_CACHE = DATA / "repair_oacache"
REPAIR_TMP = DATA / "repair_tmp"
BENCH_CORPUS = ROOT / "benchmarks" / "bench_500" / "manifests" / "corpus_manifest.json"
EXCL_RAW = json.loads((MANIFESTS / "exclusion_index.json").read_text(encoding="utf-8"))

SHARD_ORDER = [
    ("s1_excel_nature_bmc", "excel_paired"),
    ("s2_excel_springer_plos_frontiers", "excel_paired"),
    ("s3_multimodal_visual_chem", "multimodal_non_excel"),
    ("s4_multimodal_stats_text_cs", "multimodal_non_excel"),
]

PHASH_MAX_HAMMING = 4
PHASH_MIN_EDGE = 96
PHASH_MAX_ASPECT = 4.0
PHASH_MIN_STD = 8.0
PHASH_EXACT_TEMPLATE_MAX_PAPERS = 10
PHASH_CLUSTER_TEMPLATE_MAX_PAPERS = 20

ORCID_URL_RE = re.compile(r"^https?://orcid\.org/")


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_shard_list(path: Path, key: str) -> list[dict]:
    """Handle both {"positives": [...]} dicts (S1/S2) and bare lists (S3/S4)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        out = data.get(key)
        if not isinstance(out, list):
            raise ValueError(f"{path}: dict without list key {key!r}")
        return out
    if isinstance(data, list):
        return data
    raise ValueError(f"{path}: unexpected JSON type {type(data).__name__}")


def norm_orcid(s: Any) -> str:
    return ORCID_URL_RE.sub("", str(s or "").strip().lower()).strip()


def norm_oa_author(s: Any) -> str:
    return str(s or "").strip().rstrip("/").split("/")[-1].lower()


def author_sets(rec: dict) -> tuple[set[str], set[str]]:
    orcids: set[str] = set()
    oa_ids: set[str] = set()
    for a in rec.get("authors") or []:
        if not isinstance(a, dict):
            continue
        oc = norm_orcid(a.get("orcid"))
        if oc:
            orcids.add(oc)
        aid = norm_oa_author(a.get("id"))
        if aid:
            oa_ids.add(aid)
    return orcids, oa_ids


def label_int(label: Any, fallback: int) -> int:
    if isinstance(label, int):
        return int(label)
    return 1 if str(label).lower() == "positive" else (0 if str(label).lower() == "negative" else fallback)


# --------------------------------------------------------------------------
# uniform metadata hygiene
# --------------------------------------------------------------------------

def pikepdf_producer_creator(path: Path) -> dict[str, str]:
    """Non-empty Producer/Creator strings found in DocInfo/XMP, if any."""
    found: dict[str, str] = {}
    try:
        with pikepdf.open(path) as pdf:
            if pdf.docinfo:
                for key, field in (("/Producer", "docinfo_producer"), ("/Creator", "docinfo_creator")):
                    if key in pdf.docinfo:
                        val = str(pdf.docinfo[key]).strip()
                        if val:
                            found[field] = val
            try:
                with pdf.open_metadata(set_pikepdf_as_editor=False) as xmp:
                    for k in xmp.keys():
                        local = k.rsplit("}", 1)[-1].lower()
                        if local in ("producer", "creatortool"):
                            val = xmp.get(k)
                            if isinstance(val, str) and val.strip():
                                found[f"xmp_{local}"] = val.strip()
            except Exception:
                pass
    except Exception:
        found["pikepdf_open_failed"] = "1"
    return found


def sanitize_uniform_copy(src: Path, dst: Path) -> None:
    """Copy src -> dst, strip retracted tokens, delete Producer/Creator
    (DocInfo /Producer,/Creator; XMP pdf:Producer, xap:CreatorTool).
    Title/author/subject and all page content are left untouched."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    vlib.sanitize_pdf_metadata_inplace(dst)
    with pikepdf.open(dst, allow_overwriting_input=True) as pdf:
        if pdf.docinfo:
            for key in ("/Producer", "/Creator"):
                if key in pdf.docinfo:
                    del pdf.docinfo[key]
        try:
            with pdf.open_metadata(set_pikepdf_as_editor=False) as xmp:
                for k in list(xmp.keys()):
                    local = k.rsplit("}", 1)[-1].lower()
                    if local in ("producer", "creatortool"):
                        del xmp[k]
        except Exception:
            pass
        pdf.save(dst)


# --------------------------------------------------------------------------
# pHash (rules mirror bench_500/scripts/04_group_split_seal.py)
# --------------------------------------------------------------------------

def compute_phashes(papers: list[dict]) -> tuple[list[tuple[int, int]], dict[str, int]]:
    """[(paper_idx, hash64)] deduped per paper + filter stats."""
    out: list[tuple[int, int]] = []
    stats: Counter = Counter()
    for pi, rec in enumerate(papers):
        path = Path(rec["pdf_path"])
        if not path.exists():
            stats["pdf_missing"] += 1
            continue
        try:
            import pymupdf
            doc = pymupdf.open(path)
        except Exception:
            stats["pdf_open_failed"] += 1
            continue
        seen_xrefs: set[int] = set()
        seen_hashes: set[int] = set()
        try:
            for page in doc:
                for img in page.get_images(full=False):
                    xref = img[0]
                    if xref in seen_xrefs:
                        continue
                    seen_xrefs.add(xref)
                    w, h = int(img[2]), int(img[3])
                    if min(w, h) < PHASH_MIN_EDGE:
                        stats["rejected_min_edge"] += 1
                        continue
                    if max(w, h) / max(1, min(w, h)) > PHASH_MAX_ASPECT:
                        stats["rejected_aspect"] += 1
                        continue
                    try:
                        extracted = doc.extract_image(xref)
                        pil = Image.open(io.BytesIO(extracted["image"]))
                        gray = pil.convert("L").resize((32, 32))
                        arr = np.asarray(gray, dtype=float)
                        if float(arr.std()) < PHASH_MIN_STD:
                            stats["rejected_low_variance"] += 1
                            continue
                        ph = imagehash.phash(pil.convert("RGB"))
                        hv = int(str(ph), 16)
                    except Exception:
                        stats["extract_or_hash_failed"] += 1
                        continue
                    stats["hashed"] += 1
                    if hv not in seen_hashes:
                        seen_hashes.add(hv)
                        out.append((pi, hv))
        finally:
            doc.close()
        if pi and pi % 100 == 0:
            print(f"  phash progress {pi}/{len(papers)} hashed={stats['hashed']}", flush=True)
    return out, dict(stats)


class UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        parent = self.parent
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(self, a: int, b: int) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        self.parent[ra] = rb
        return True


def phash_cross_analysis(bench_records: list[dict], val_records: list[dict]) -> dict[str, Any]:
    """Cross-corpus (bench_500 x val_v2) non-template pHash overlap.

    Primary metric (task-enumerated rules): exact hashes occurring in
    >10 distinct papers across the combined corpus are dropped, then any
    val/bench paper pair sharing an image-hash pair with Hamming<=4
    (identical kept hash counts as distance 0) counts once.
    Secondary metric: additionally drop hash-level Hamming<=4 clusters
    spanning >20 distinct combined papers (bench_500 template guard).
    """
    t0 = time.time()
    print("computing bench_500 pHashes...", flush=True)
    bench_entries, bench_stats = compute_phashes(bench_records)
    print(f"bench phash entries={len(bench_entries)} stats={bench_stats}", flush=True)
    print("computing val_v2 pHashes...", flush=True)
    val_entries, val_stats = compute_phashes(val_records)
    print(f"val phash entries={len(val_entries)} stats={val_stats}", flush=True)

    n_bench = len(bench_records)
    # combined paper ids: bench 0..n_bench-1, val n_bench..
    hash_to_combined: dict[int, set[int]] = defaultdict(set)
    hash_to_bench: dict[int, set[int]] = defaultdict(set)
    hash_to_val: dict[int, set[int]] = defaultdict(set)
    for pi, hv in bench_entries:
        hash_to_combined[hv].add(pi)
        hash_to_bench[hv].add(pi)
    for pi, hv in val_entries:
        hash_to_combined[hv].add(n_bench + pi)
        hash_to_val[hv].add(pi)

    exact_bad = {h for h, ps in hash_to_combined.items()
                 if len(ps) > PHASH_EXACT_TEMPLATE_MAX_PAPERS}
    kept_hashes = sorted(h for h in hash_to_combined if h not in exact_bad)
    hashes = np.array(kept_hashes, dtype=np.uint64)
    n = len(kept_hashes)
    print(f"phash distinct combined={len(hash_to_combined)} kept={n} "
          f"exact-template dropped={len(exact_bad)}", flush=True)

    # hash-level Hamming<=4 edges over kept hashes (chunked popcount).
    popcount = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)
    hash_edges: list[tuple[int, int, int]] = []
    chunk = 256
    for start in range(0, n, chunk):
        end = min(n, start + chunk)
        xor = hashes[start:end][:, None] ^ hashes[None, :]
        dist = popcount[xor.view(np.uint8).reshape(end - start, n, 8)].sum(axis=2)
        ii, jj = np.where(dist <= PHASH_MAX_HAMMING)
        for a, b in zip(ii.tolist(), jj.tolist()):
            ga, gb = start + a, b
            if ga < gb:
                hash_edges.append((ga, gb, int(dist[a, b])))
        if start and start % (chunk * 8) == 0:
            print(f"  phash pairwise progress {end}/{n} edges={len(hash_edges)}", flush=True)
    print(f"phash kept-hash edges={len(hash_edges)}", flush=True)

    def aggregate(exclude_hash_idx: set[int]) -> dict[tuple[int, int], dict[str, Any]]:
        """(val_idx, bench_idx) -> {min_hamming, n_hash_pairs, example hashes}."""
        pairs: dict[tuple[int, int], dict[str, Any]] = {}

        def note(vi: int, bi: int, d: int, vh: int, bh: int) -> None:
            key = (vi, bi)
            cur = pairs.get(key)
            if cur is None:
                pairs[key] = {"min_hamming": d, "n_hash_pairs": 1,
                              "val_hash": f"{vh:016x}", "bench_hash": f"{bh:016x}"}
            else:
                cur["n_hash_pairs"] += 1
                if d < cur["min_hamming"]:
                    cur["min_hamming"] = d
                    cur["val_hash"] = f"{vh:016x}"
                    cur["bench_hash"] = f"{bh:016x}"

        # identical kept hash in both corpora (distance 0)
        for hi, hv in enumerate(kept_hashes):
            if hi in exclude_hash_idx:
                continue
            for vi in hash_to_val.get(hv, ()):
                for bi in hash_to_bench.get(hv, ()):
                    note(vi, bi, 0, hv, hv)
        for a, b, d in hash_edges:
            if a in exclude_hash_idx or b in exclude_hash_idx:
                continue
            ha, hb = kept_hashes[a], kept_hashes[b]
            for vi in hash_to_val.get(ha, ()):
                for bi in hash_to_bench.get(hb, ()):
                    note(vi, bi, d, ha, hb)
            for vi in hash_to_val.get(hb, ()):
                for bi in hash_to_bench.get(ha, ()):
                    note(vi, bi, d, hb, ha)
        return pairs

    primary = aggregate(set())

    # secondary: bench_500 cluster template guard (>20 combined papers)
    uf = UnionFind(n)
    for a, b, _d in hash_edges:
        uf.union(a, b)
    clusters: dict[int, list[int]] = defaultdict(list)
    for hi in range(n):
        clusters[uf.find(hi)].append(hi)
    bad_idx: set[int] = set()
    cluster_stats = []
    for members in clusters.values():
        spanned: set[int] = set()
        for hi in members:
            spanned |= hash_to_combined[kept_hashes[hi]]
        if len(spanned) > PHASH_CLUSTER_TEMPLATE_MAX_PAPERS:
            bad_idx.update(members)
            cluster_stats.append({"n_hashes": len(members), "n_papers_spanned": len(spanned)})
    secondary = aggregate(bad_idx) if bad_idx else primary

    def describe(pairs: dict[tuple[int, int], dict[str, Any]]) -> dict[str, Any]:
        details = []
        for (vi, bi), info in sorted(pairs.items()):
            v, b = val_records[vi], bench_records[bi]
            details.append({
                "val_pair_id": v.get("pair_id"), "val_doi": v.get("doi"),
                "val_label": v.get("label"),
                "bench_doi": b.get("doi"), "bench_label": b.get("label"),
                "min_hamming": info["min_hamming"],
                "n_hash_pairs_le4": info["n_hash_pairs"],
                "val_hash": info["val_hash"], "bench_hash": info["bench_hash"],
            })
        return {
            "cross_paper_pair_count": len(pairs),
            "distinct_val_papers_involved": len({vi for vi, _ in pairs}),
            "distinct_bench_papers_involved": len({bi for _, bi in pairs}),
            "details_truncated": len(details) > 1000,
            "details_included": min(len(details), 1000),
            "details": details[:1000],
        }

    return {
        "rules": {
            "min_edge": PHASH_MIN_EDGE, "max_aspect": PHASH_MAX_ASPECT,
            "min_gray32_std": PHASH_MIN_STD, "max_hamming": PHASH_MAX_HAMMING,
            "exact_template_drop": "exact hash in >10 distinct papers across combined corpus dropped",
            "primary_matches_task_enumerated_rules": True,
        },
        "bench_500": {"papers": n_bench, "phash_entries": len(bench_entries),
                     "filter_stats": bench_stats},
        "val_v2": {"papers": len(val_records), "phash_entries": len(val_entries),
                   "filter_stats": val_stats},
        "distinct_hashes_combined": len(hash_to_combined),
        "exact_template_hashes_dropped_gt10papers": len(exact_bad),
        "kept_hashes": n,
        "kept_hash_hamming_edges": len(hash_edges),
        "primary_task_rules": describe(primary),
        "secondary_with_cluster_guard_gt20papers": {
            "template_clusters_dropped": len(cluster_stats),
            "template_cluster_hashes_dropped": len(bad_idx),
            "template_clusters_top": sorted(cluster_stats, key=lambda d: -d["n_papers_spanned"])[:10],
            **describe(secondary),
        },
        "elapsed_seconds": round(time.time() - t0, 1),
    }


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main() -> int:
    t_start = time.time()
    SANITIZED_DIR.mkdir(parents=True, exist_ok=True)
    REPAIRED_PDF_DIR.mkdir(parents=True, exist_ok=True)
    REPAIRED_COMP_DIR.mkdir(parents=True, exist_ok=True)
    REPAIR_CACHE.mkdir(parents=True, exist_ok=True)
    REPAIR_TMP.mkdir(parents=True, exist_ok=True)

    # ---- load shards (S1/S2 dicts, S3/S4 lists) ----
    shard_pos: dict[str, list[dict]] = {}
    shard_neg: dict[str, list[dict]] = {}
    input_counts: dict[str, Any] = {}
    for shard, _cohort in SHARD_ORDER:
        sdir = SHARDS_DIR / shard
        shard_pos[shard] = load_shard_list(sdir / "shard_positives.json", "positives")
        shard_neg[shard] = load_shard_list(sdir / "shard_negatives.json", "negatives")
        input_counts[shard] = {"positives": len(shard_pos[shard]),
                               "negatives": len(shard_neg[shard])}
    print(f"input counts: {input_counts}", flush=True)

    # ---- canonical pair ids (shard order, file order) ----
    positives: list[dict] = []
    for shard, cohort in SHARD_ORDER:
        for rec in shard_pos[shard]:
            r = copy.deepcopy(rec)
            r["_orig_pair_id"] = r.get("pair_id")
            r["pair_id"] = f"val_v2_{len(positives) + 1:03d}"
            r["cohort"] = cohort
            r["doi"] = vlib.norm_doi(r.get("doi"))
            r["label"] = "positive"
            r["label_int"] = 1
            positives.append(r)
    assert len(positives) == 100, len(positives)
    pos_by_doi = {p["doi"]: p for p in positives}
    assert len(pos_by_doi) == 100, "positive DOIs are not unique"

    negatives_all: list[dict] = []
    for shard, cohort in SHARD_ORDER:
        for rec in shard_neg[shard]:
            r = copy.deepcopy(rec)
            r["_orig_pair_id"] = r.get("pair_id")
            r["cohort"] = cohort
            r["doi"] = vlib.norm_doi(r.get("doi"))
            r["pos_doi"] = vlib.norm_doi(r.get("pos_doi"))
            r["label"] = "negative"
            r["label_int"] = 0
            negatives_all.append(r)
    assert len(negatives_all) == 100, len(negatives_all)

    # original pair-id consistency (neg.orig_pair_id vs its positive's)
    orig_pair_mismatches = []
    for n in negatives_all:
        p = pos_by_doi.get(n.get("pos_doi", ""))
        if p is None:
            orig_pair_mismatches.append({"neg_doi": n.get("doi"), "reason": "pos_doi_not_found"})
        elif n.get("_orig_pair_id") != p.get("_orig_pair_id"):
            orig_pair_mismatches.append({
                "pos_doi": n.get("pos_doi"), "neg_orig_pair_id": n.get("_orig_pair_id"),
                "pos_orig_pair_id": p.get("_orig_pair_id")})

    # ---- duplicate inventory ----
    def dup_groups(items: list[dict], keyfn, fields: list[str]) -> list[dict]:
        groups: dict[str, list[dict]] = defaultdict(list)
        for it in items:
            groups[keyfn(it)].append(it)
        out = []
        for k, occ in sorted(groups.items()):
            if k and len(occ) > 1:
                out.append({"key": k, "count": len(occ), "occurrences": [
                    {f: o.get(f) for f in fields} for o in occ]})
        return out

    dup_neg_doi = dup_groups(negatives_all, lambda r: r.get("doi", ""),
                             ["doi", "pdf_sha256", "shard", "cohort", "pos_doi", "pdf_path"])
    dup_neg_sha = dup_groups(negatives_all, lambda r: (r.get("pdf_sha256") or "").lower(),
                             ["doi", "pdf_sha256", "shard", "pos_doi", "pdf_path"])
    dup_pos_doi = dup_groups(positives, lambda r: r.get("doi", ""),
                             ["doi", "pdf_sha256", "shard", "pdf_path"])
    pos_dois = {p["doi"] for p in positives}
    pos_shas = {(p.get("pdf_sha256") or "").lower() for p in positives}
    neg_dois_all = {n["doi"] for n in negatives_all}
    neg_shas_all = {(n.get("pdf_sha256") or "").lower() for n in negatives_all}
    print(f"dup neg doi groups={len(dup_neg_doi)} sha groups={len(dup_neg_sha)}", flush=True)

    # ---- kept-negative selection (first occurrence wins) ----
    used_dois: set[str] = set(pos_dois)
    used_shas: set[str] = set(pos_shas)
    kept_negs: dict[str, dict] = {}   # pos_doi -> record
    repair_queue: list[tuple[dict, list[str]]] = []
    for n in negatives_all:
        reasons: list[str] = []
        if n["doi"] in pos_dois:
            reasons.append("doi_collision_with_positive")
        elif n["doi"] in used_dois:
            reasons.append("duplicate_negative_doi")
        sha = (n.get("pdf_sha256") or "").lower()
        if sha and sha in pos_shas:
            reasons.append("sha256_collision_with_positive")
        elif sha and sha in used_shas:
            reasons.append("duplicate_negative_sha256")
        if reasons:
            repair_queue.append((n, reasons))
        else:
            kept_negs[n["pos_doi"]] = n
            used_dois.add(n["doi"])
            if sha:
                used_shas.add(sha)
    print(f"kept negatives={len(kept_negs)} repair_queue={len(repair_queue)}", flush=True)

    # ---- exclusion sets augmented with bench_500 (for repairs + audit) ----
    excl = vlib.load_exclusion_sets()
    bench = json.loads(BENCH_CORPUS.read_text(encoding="utf-8"))
    bench_records = list(bench.get("positives") or []) + list(bench.get("negatives") or [])
    bench_excl = {"dois": set(), "shas": set(), "orcids": set(), "oa_authors": set()}
    for r in bench_records:
        d = vlib.norm_doi(r.get("doi"))
        if d:
            bench_excl["dois"].add(d)
        for sk in ("pdf_sha256", "raw_sha256"):
            sv = (r.get(sk) or "").strip().lower() if isinstance(r.get(sk), str) else ""
            if sv:
                bench_excl["shas"].add(sv)
        o, a = author_sets(r)
        bench_excl["orcids"] |= o
        bench_excl["oa_authors"] |= a
    aug_excl = {k: set(excl[k]) | set(bench_excl[k]) for k in excl}

    # ---- repairs ----
    repairs_report: list[dict[str, Any]] = []
    final_neg_by_posdoi: dict[str, dict] = dict(kept_negs)
    if repair_queue:
        with vlib.make_client() as client:
            for old_neg, reasons in repair_queue:
                pos = pos_by_doi[old_neg["pos_doi"]]
                t0 = time.time()
                print(f"repairing pair {pos['pair_id']} pos={pos['doi']} "
                      f"require_tabular={bool(pos.get('has_tabular_companion'))} "
                      f"reasons={reasons}", flush=True)
                new_neg = vlib.find_paired_hard_negative(
                    client, pos,
                    require_tabular=bool(pos.get("has_tabular_companion")),
                    excl=aug_excl, used_dois=used_dois, used_shas=used_shas,
                    neg_pdf_dir=REPAIRED_PDF_DIR, neg_comp_dir=REPAIRED_COMP_DIR,
                    cache_dir=REPAIR_CACHE, tmp_dir=REPAIR_TMP)
                if new_neg is None:
                    repairs_report.append({
                        "pair_id": pos["pair_id"], "pos_doi": pos["doi"],
                        "cohort": pos["cohort"], "shard": old_neg.get("shard"),
                        "status": "FAILED", "reasons": reasons,
                        "require_tabular": bool(pos.get("has_tabular_companion")),
                        "replaced": {"doi": old_neg.get("doi"),
                                     "pdf_sha256": old_neg.get("pdf_sha256"),
                                     "pdf_path": old_neg.get("pdf_path")}})
                    print(f"  FAILED repair for {pos['doi']}", flush=True)
                    continue
                nn = dict(new_neg)
                nn["doi"] = vlib.norm_doi(nn.get("doi"))
                nn["pos_doi"] = vlib.norm_doi(nn.get("pos_doi"))
                nn["label"] = "negative"
                nn["label_int"] = 0
                nn["_orig_pair_id"] = old_neg.get("_orig_pair_id")
                nn["repaired"] = True
                nn["repair_reasons"] = reasons
                nn["replaced_doi"] = old_neg.get("doi")
                nn["replaced_pdf_sha256"] = old_neg.get("pdf_sha256")
                nn["replaced_pdf_path"] = old_neg.get("pdf_path")
                used_dois.add(nn["doi"])
                if nn.get("pdf_sha256"):
                    used_shas.add(nn["pdf_sha256"].lower())
                final_neg_by_posdoi[nn["pos_doi"]] = nn
                repairs_report.append({
                    "pair_id": pos["pair_id"], "pos_doi": pos["doi"],
                    "cohort": pos["cohort"], "shard": old_neg.get("shard"),
                    "status": "repaired", "reasons": reasons,
                    "require_tabular": bool(pos.get("has_tabular_companion")),
                    "replaced": {"doi": old_neg.get("doi"),
                                 "pdf_sha256": old_neg.get("pdf_sha256"),
                                 "pdf_path": old_neg.get("pdf_path"),
                                 "shard": old_neg.get("shard")},
                    "new": {"doi": nn.get("doi"), "pdf_sha256": nn.get("pdf_sha256"),
                            "pdf_path": nn.get("pdf_path"),
                            "journal": nn.get("journal"), "year": nn.get("year"),
                            "match_tier": nn.get("match_tier"),
                            "source_url": nn.get("source_url"),
                            "has_tabular_companion": nn.get("has_tabular_companion"),
                            "companion_files": nn.get("companion_files")},
                    "elapsed_seconds": round(time.time() - t0, 1)})
                print(f"  repaired -> {nn['doi']} tier={nn.get('match_tier')}", flush=True)

    n_repair_failed = sum(1 for r in repairs_report if r["status"] == "FAILED")
    incomplete = n_repair_failed > 0 or len(final_neg_by_posdoi) != 100
    final_records: list[dict] = []
    for p in positives:
        final_records.append(p)
        n = final_neg_by_posdoi.get(p["doi"])
        if n is not None:
            # negatives carry the canonical pair_id of their positive
            n["pair_id"] = p["pair_id"]
            final_records.append(n)

    # ---- verify every PDF + companions; uniform metadata hygiene ----
    pdf_failures: list[dict[str, Any]] = []
    comp_failures: list[dict[str, Any]] = []
    hygiene_records: list[dict[str, Any]] = []
    n_pdf_checked = 0
    n_comp_checked = 0
    for rec in final_records:
        src_path = Path(rec["pdf_path"])
        src_sha_recorded = (rec.get("pdf_sha256") or "").lower()
        entry: dict[str, Any] = {
            "pair_id": rec.get("pair_id"), "label": rec.get("label"),
            "doi": rec.get("doi"), "source_pdf_path": str(src_path),
            "source_pdf_sha256": src_sha_recorded}
        if not src_path.exists():
            pdf_failures.append({**entry, "reason": "pdf_missing"})
            continue
        disk_sha = vlib.sha256_file(src_path)
        if disk_sha != src_sha_recorded:
            pdf_failures.append({**entry, "reason": "source_sha256_mismatch",
                                 "disk_sha256": disk_sha})
            continue
        aud = vlib.audit_pdf(src_path, check_visual_red=True)
        n_pdf_checked += 1
        if not aud.get("clean"):
            pdf_failures.append({**entry, "reason": "source_audit_not_clean",
                                 "reject_reasons": aud.get("reject_reasons")})
            continue
        meta = aud.get("metadata") or {}
        before_producer = str(meta.get("producer") or "")
        before_creator = str(meta.get("creator") or "")
        pikefound = pikepdf_producer_creator(src_path)
        needs = bool(before_producer.strip() or before_creator.strip() or pikefound)
        rec["source_pdf_path"] = str(src_path)
        rec["source_pdf_sha256"] = src_sha_recorded
        if needs:
            dst = SANITIZED_DIR / f"{rec['pair_id']}_{rec['label']}_{vlib.short_hash(rec['doi'])}.pdf"
            try:
                sanitize_uniform_copy(src_path, dst)
            except Exception as exc:  # noqa: BLE001
                pdf_failures.append({**entry, "reason": f"sanitize_failed:{type(exc).__name__}"})
                continue
            aud2 = vlib.audit_pdf(dst, check_visual_red=True)
            meta2 = aud2.get("metadata") or {}
            pikefound2 = pikepdf_producer_creator(dst)
            if (not aud2.get("clean") or str(meta2.get("producer") or "").strip()
                    or str(meta2.get("creator") or "").strip() or pikefound2):
                pdf_failures.append({**entry, "reason": "sanitized_copy_not_uniform_or_not_clean",
                                     "reject_reasons": aud2.get("reject_reasons"),
                                     "sanitized_path": str(dst),
                                     "after_producer": str(meta2.get("producer") or ""),
                                     "after_creator": str(meta2.get("creator") or ""),
                                     "after_pikepdf_found": pikefound2})
                continue
            rec["pdf_path"] = str(dst)
            rec["pdf_sha256"] = aud2["sha256"]
            rec["metadata_sanitized_uniform"] = True
            aud = aud2
            hygiene_records.append({
                "pair_id": rec.get("pair_id"), "label": rec.get("label"), "doi": rec.get("doi"),
                "original_pdf_path": str(src_path), "original_pdf_sha256": src_sha_recorded,
                "sanitized_pdf_path": str(dst), "sanitized_pdf_sha256": aud2["sha256"],
                "before_producer": before_producer, "before_creator": before_creator,
                "before_pikepdf_found": pikefound,
                "after_producer": str(meta2.get("producer") or ""),
                "after_creator": str(meta2.get("creator") or "")})
        else:
            rec["metadata_sanitized_uniform"] = False
            rec["pdf_path"] = str(src_path)
            rec["pdf_sha256"] = disk_sha
        # refresh audit-derived fields from the FINAL pdf audit
        rec["bytes"] = int(aud.get("bytes") or Path(rec["pdf_path"]).stat().st_size)
        rec["page_count"] = int(aud.get("page_count") or 0)
        rec["embedded_images"] = int(aud.get("embedded_images") or 0)
        rec["avg_chars_per_page"] = float(aud.get("avg_chars_per_page") or 0.0)
        rec["red_stamp_max_ratio"] = float(aud.get("red_stamp_max_ratio") or 0.0)
        rec["metadata"] = aud.get("metadata") or {}
        rec["first_pages_retraction_keyword"] = bool(aud.get("first_pages_retraction_keyword"))
        rec["title_has_retracted"] = bool(aud.get("title_has_retracted"))
        rec["audit_clean"] = bool(aud.get("clean"))
        rec["clean"] = True

        # companions: exists + sha + bytes + parse validation
        comps = rec.get("companion_files") or []
        rec["has_tabular_companion"] = bool(comps) if comps else bool(rec.get("has_tabular_companion"))
        # has_tabular must reflect the file list exactly (shards are consistent);
        # flag any disagreement as a companion failure below via verification.
        if bool(rec.get("has_tabular_companion")) != bool(comps):
            comp_failures.append({**entry, "reason": "has_tabular_companion_flag_disagrees_with_file_list",
                                  "flag": rec.get("has_tabular_companion"), "n_files": len(comps)})
        for cf in comps:
            n_comp_checked += 1
            cpath = Path(cf.get("path") or "")
            if not cpath.exists():
                comp_failures.append({**entry, "reason": "companion_missing", "path": str(cpath)})
                continue
            data = cpath.read_bytes()
            csha = hashlib.sha256(data).hexdigest()
            if csha != (cf.get("sha256") or "").lower():
                comp_failures.append({**entry, "reason": "companion_sha256_mismatch",
                                      "path": str(cpath), "recorded": cf.get("sha256"), "disk": csha})
            if cf.get("bytes") is not None and len(data) != int(cf["bytes"]):
                comp_failures.append({**entry, "reason": "companion_bytes_mismatch",
                                      "path": str(cpath), "recorded": cf.get("bytes"), "disk": len(data)})
            ext = (cf.get("ext") or cpath.suffix or "").lower()
            ok, why = vlib.validate_tabular_bytes(data, ext)
            if not ok:
                comp_failures.append({**entry, "reason": f"companion_validate_failed:{why}",
                                      "path": str(cpath), "ext": ext})
            # normalise companion entry fields
            cf["path"] = str(cpath)
            cf["filename"] = cf.get("filename") or cpath.name
            cf["ext"] = ext
            cf["bytes"] = len(data)
            cf["sha256"] = csha

    print(f"pdf checked={n_pdf_checked} failures={len(pdf_failures)} "
          f"companions checked={n_comp_checked} failures={len(comp_failures)} "
          f"sanitized copies={len(hygiene_records)}", flush=True)

    # ---- final uniqueness ----
    final_pos = [p for p in positives]
    final_neg = [final_neg_by_posdoi[p["doi"]] for p in positives if p["doi"] in final_neg_by_posdoi]
    f_pos_dois = [p["doi"] for p in final_pos]
    f_neg_dois = [n["doi"] for n in final_neg]
    f_pos_shas = [(p.get("pdf_sha256") or "").lower() for p in final_pos]
    f_neg_shas = [(n.get("pdf_sha256") or "").lower() for n in final_neg]
    uniqueness = {
        "pos_doi_unique": len(set(f_pos_dois)) == len(f_pos_dois),
        "pos_sha_unique": len(set(f_pos_shas)) == len(f_pos_shas),
        "neg_doi_unique": len(set(f_neg_dois)) == len(f_neg_dois),
        "neg_sha_unique": len(set(f_neg_shas)) == len(f_neg_shas),
        "pos_neg_doi_disjoint": not (set(f_pos_dois) & set(f_neg_dois)),
        "pos_neg_sha_disjoint": not (set(f_pos_shas) & set(f_neg_shas)),
    }

    pairs_out = []
    for p in final_pos:
        n = final_neg_by_posdoi.get(p["doi"])
        if n is None:
            continue
        pairs_out.append({
            "pair_id": p["pair_id"], "cohort": p["cohort"],
            "pos_doi": p["doi"], "neg_doi": n.get("doi"),
            "pos_pdf_sha256": p.get("pdf_sha256"), "neg_pdf_sha256": n.get("pdf_sha256"),
            "pos_has_tabular_companion": bool(p.get("has_tabular_companion")),
            "neg_has_tabular_companion": bool(n.get("has_tabular_companion")),
            "has_tabular_companion": bool(p.get("has_tabular_companion")),
            "domain": p.get("domain"), "modality": p.get("modality"),
            "shard": p.get("shard"),
            "watermark_stripped": bool(p.get("watermark_stripped")),
            "neg_repaired": bool(n.get("repaired")),
        })

    # ---- cross-corpus isolation ----
    def overlap_details(records: list[dict], doi_set: set[str], sha_set: set[str],
                        orcid_set: set[str], oa_set: set[str]) -> dict[str, Any]:
        doi_hits, sha_hits = [], []
        orcid_hits, oa_hits = [], []
        for r in records:
            if r.get("doi") in doi_set:
                doi_hits.append(r.get("doi"))
            if (r.get("pdf_sha256") or "").lower() in sha_set:
                sha_hits.append({"doi": r.get("doi"), "pdf_sha256": r.get("pdf_sha256")})
            o, a = author_sets(r)
            if o & orcid_set:
                orcid_hits.append({"doi": r.get("doi"), "overlap_orcids": sorted(o & orcid_set)})
            if a & oa_set:
                oa_hits.append({"doi": r.get("doi"), "overlap_openalex_authors": sorted(a & oa_set)})
        return {
            "doi_overlap_count": len(doi_hits), "doi_overlaps": sorted(set(doi_hits)),
            "pdf_sha256_overlap_count": len(sha_hits), "pdf_sha256_overlaps": sha_hits,
            "orcid_overlap_papers": len(orcid_hits),
            "distinct_orcid_overlap_count": len({x for h in orcid_hits for x in h["overlap_orcids"]}),
            "orcid_overlap_details": orcid_hits,
            "openalex_author_overlap_papers": len(oa_hits),
            "distinct_openalex_author_overlap_count": len({x for h in oa_hits for x in h["overlap_openalex_authors"]}),
            "openalex_author_overlap_details": oa_hits,
        }

    all_final = final_pos + final_neg
    excl_sets = {
        "dois": set(EXCL_RAW.get("excluded_dois") or []),
        "shas": {str(s).lower() for s in (EXCL_RAW.get("excluded_pdf_sha256s") or [])},
        "orcids": set(EXCL_RAW.get("excluded_orcids") or []),
        "oa_authors": set(EXCL_RAW.get("excluded_openalex_authors") or []),
    }
    excl_overlap = overlap_details(all_final, excl_sets["dois"], excl_sets["shas"],
                                   excl_sets["orcids"], excl_sets["oa_authors"])
    bench_overlap = overlap_details(all_final, bench_excl["dois"],
                                    {(r.get("pdf_sha256") or "").lower() for r in bench_records},
                                    bench_excl["orcids"], bench_excl["oa_authors"])
    bench_raw_overlap = {
        "raw_sha256_overlap_count": len([r for r in all_final
                                         if (r.get("pdf_sha256") or "").lower() in bench_excl["shas"]
                                         and (r.get("pdf_sha256") or "").lower()
                                         not in {(b.get("pdf_sha256") or "").lower() for b in bench_records}]),
        "note": "final val pdf_sha256 values found in bench_500 raw_sha256 set but not in its pdf_sha256 set",
    }

    # ---- pHash cross-corpus ----
    phash_report = phash_cross_analysis(bench_records, all_final)

    zero_isolation = bool(
        excl_overlap["doi_overlap_count"] == 0 and excl_overlap["pdf_sha256_overlap_count"] == 0
        and excl_overlap["orcid_overlap_papers"] == 0 and excl_overlap["openalex_author_overlap_papers"] == 0
        and bench_overlap["doi_overlap_count"] == 0 and bench_overlap["pdf_sha256_overlap_count"] == 0
        and bench_overlap["orcid_overlap_papers"] == 0 and bench_overlap["openalex_author_overlap_papers"] == 0)

    # ---- corpus manifest ----
    # strip private helpers from records
    def clean_rec(r: dict) -> dict:
        out = {k: v for k, v in copy.deepcopy(r).items() if not k.startswith("_")}
        out["orig_pair_id"] = r.get("_orig_pair_id")
        return out

    corpus = {
        "schema_version": "val_v2_corpus.v1",
        "generated_by": "01_merge_and_dedupe.py (ManuSift v0.3.1 val_v2 Stage-2 M1)",
        "generated_at_unix": int(time.time()),
        "counts": {
            "positives": len(final_pos), "negatives": len(final_neg),
            "pairs": len(pairs_out), "papers": len(final_pos) + len(final_neg),
            "excel_paired_pairs": sum(1 for p in pairs_out if p["cohort"] == "excel_paired"),
            "multimodal_non_excel_pairs": sum(1 for p in pairs_out if p["cohort"] == "multimodal_non_excel"),
            "companion_files": n_comp_checked,
            "metadata_sanitized_copies": len(hygiene_records),
            "repaired_negatives": sum(1 for r in repairs_report if r["status"] == "repaired"),
            "complete": bool(len(pairs_out) == 100 and not pdf_failures and not comp_failures
                             and all(uniqueness.values()) and zero_isolation),
        },
        "positives": [clean_rec(p) for p in final_pos],
        "negatives": [clean_rec(n) for n in final_neg],
        "pairs": pairs_out,
    }
    write_json_atomic(MANIFESTS / "corpus_manifest.json", corpus)

    # ---- dedupe + cross-corpus report ----
    final_producer_nonempty = [r.get("doi") for r in all_final
                               if str(((r.get("metadata") or {}).get("producer") or "")).strip()]
    final_creator_nonempty = [r.get("doi") for r in all_final
                              if str(((r.get("metadata") or {}).get("creator") or "")).strip()]
    report = {
        "schema_version": "val_v2_dedupe_and_cross_corpus.v1",
        "generated_by": "01_merge_and_dedupe.py (ManuSift v0.3.1 val_v2 Stage-2 M1)",
        "generated_at_unix": int(time.time()),
        "input_counts": {
            **input_counts,
            "positives_total": sum(v["positives"] for v in input_counts.values()),
            "negatives_total": sum(v["negatives"] for v in input_counts.values()),
            "unique_pos_doi": len(pos_dois), "unique_neg_doi_orig": len(neg_dois_all),
        },
        "canonical_pair_assignment": "val_v2_001..100 in shard order s1,s2,s3,s4, file order within positives",
        "orig_pair_id_mismatches": orig_pair_mismatches,
        "duplicate_groups": {
            "pos_doi": dup_pos_doi,
            "neg_doi": dup_neg_doi,
            "neg_pdf_sha256": dup_neg_sha,
            "pos_negative_doi_overlap_orig": sorted(pos_dois & neg_dois_all),
            "pos_negative_sha_overlap_orig": sorted(pos_shas & neg_shas_all),
        },
        "kept_negatives_first_occurrence": len(kept_negs),
        "repair_queue_size": len(repair_queue),
        "repairs_attempted": len(repairs_report),
        "repairs_succeeded": sum(1 for r in repairs_report if r["status"] == "repaired"),
        "repairs_failed": n_repair_failed,
        "incomplete": incomplete,
        "repairs": repairs_report,
        "verification": {
            "pdfs_checked_source_audit": n_pdf_checked,
            "pdf_failures": pdf_failures,
            "pdf_failure_count": len(pdf_failures),
            "companions_checked": n_comp_checked,
            "companion_failures": comp_failures,
            "companion_failure_count": len(comp_failures),
            "final_audit_clean_count": sum(1 for r in all_final if r.get("audit_clean")),
            "method": "exists + disk SHA-256 == recorded; audit_pdf(check_visual_red=True).clean on final PDF; "
                      "companions exists + SHA-256 + bytes + validate_tabular_bytes == ok",
        },
        "metadata_hygiene": {
            "definition": "producer and creator must be empty in final PDF metadata "
                          "(DocInfo /Producer,/Creator and XMP pdf:Producer,xap:CreatorTool deleted "
                          "on a copy under data/sanitized_pdfs/; shard files never mutated)",
            "sanitized_copies_created": len(hygiene_records),
            "already_uniform_kept_original": len(all_final) - len(hygiene_records),
            "final_producer_nonempty_dois": final_producer_nonempty,
            "final_creator_nonempty_dois": final_creator_nonempty,
            "sanitized": hygiene_records,
        },
        "cross_corpus_isolation": {
            "exclusion_index": excl_overlap,
            "bench_500": {**bench_overlap, **bench_raw_overlap,
                          "bench_records": len(bench_records)},
            "all_zero_doi_sha_author_overlap": zero_isolation,
            "normalisation": "doi lowercased/no url prefix; orcid url prefix stripped lowercased; "
                             "openalex author id last path segment lowercased",
        },
        "phash_cross_corpus": phash_report,
        "final_counts": {"positives": len(final_pos), "negatives": len(final_neg),
                         "pairs": len(pairs_out)},
        "final_uniqueness": uniqueness,
        "complete_100x100_unique_isolated": bool(
            len(final_pos) == 100 and len(final_neg) == 100 and len(pairs_out) == 100
            and all(uniqueness.values()) and not incomplete and not pdf_failures
            and not comp_failures and zero_isolation
            and not final_producer_nonempty and not final_creator_nonempty),
        "elapsed_seconds": round(time.time() - t_start, 1),
    }
    write_json_atomic(MANIFESTS / "dedupe_and_cross_corpus_report.json", report)

    print(f"FINAL pos={len(final_pos)} neg={len(final_neg)} pairs={len(pairs_out)} "
          f"repairs_ok={report['repairs_succeeded']} failed={n_repair_failed} "
          f"sanitized={len(hygiene_records)} pdf_fail={len(pdf_failures)} "
          f"comp_fail={len(comp_failures)} isolated={zero_isolation}", flush=True)
    print(f"phash primary cross pairs={phash_report['primary_task_rules']['cross_paper_pair_count']} "
          f"secondary(cluster guard)={phash_report['secondary_with_cluster_guard_gt20papers']['cross_paper_pair_count']}",
          flush=True)
    print(f"complete={report['complete_100x100_unique_isolated']}", flush=True)
    return 0 if report["complete_100x100_unique_isolated"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
