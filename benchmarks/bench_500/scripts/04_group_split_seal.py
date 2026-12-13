"""Stage-2 M1 step 3: leakage-proof group split (60/20/20) + val hash seal.

Reads benchmarks/bench_500/manifests/corpus_manifest.json.
Writes:
  benchmarks/bench_500/manifests/split_manifest.json
  benchmarks/bench_500/manifests/val_sealed.lock.json

Grouping (Union-Find over the 1,000 papers):
  * positive<->negative pair cohesion (forced same group/split)
  * shared author ORCID or OpenAlex author ID
  * shared notice_doi (positives only; placeholders like "unavailable" ignored)
  * cross-paper embedded-image pHash similarity, strict anti-chaining rules:
      Hamming distance <= 4 (64-bit pHash, imagehash.phash)
      image min edge >= 96 px, aspect ratio <= 4:1,
      near-solid/low-variance images rejected (32x32 grayscale std < 8)
      plus two template guards (the spec filters alone still pass publisher
      logos/MDPI header graphics, whose near-duplicate variants chain into a
      giant component; verified empirically: top logo hash in 93 papers):
        - exact hashes occurring in >10 distinct papers are dropped;
        - hash-level Hamming<=4 clusters spanning >20 distinct papers are
          dropped as publisher templates.
      Genuine figure reuse (small clusters) is preserved; both guards and
      their dropped counts are recorded in split_manifest.json.

Splitting: connected components assigned greedily (largest first) to
dev/calib/val (targets 600/200/200) minimizing squared deviation from the
ideal per-(domain x modality) cell counts of each split.

Seal: val entries sorted by (doi, label); root SHA-256 over canonical lines
"{doi}|{label}|{pdf_sha256}|{split_group_id}" joined by "\\n" (utf-8, no
trailing newline). verify_seal.py recomputes exactly this.
"""
from __future__ import annotations

import io
import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import imagehash
import numpy as np
import pymupdf
from PIL import Image

ROOT = Path(r"D:\ManuSift")
BENCH = ROOT / "benchmarks" / "bench_500"
CORPUS = BENCH / "manifests" / "corpus_manifest.json"
SPLIT_OUT = BENCH / "manifests" / "split_manifest.json"
SEAL_OUT = BENCH / "manifests" / "val_sealed.lock.json"

SEED = 20261212
SPLIT_FRACTIONS = {"dev": 0.60, "calib": 0.20, "val": 0.20}
PHASH_MAX_HAMMING = 4
PHASH_MIN_EDGE = 96
PHASH_MAX_ASPECT = 4.0
PHASH_MIN_STD = 8.0
PLACEHOLDER_NOTICES = {"", "unavailable", "none", "null", "n/a", "na"}


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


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


def author_keys(rec: dict) -> list[tuple[str, str]]:
    keys = []
    for a in rec.get("authors") or []:
        orcid = (a.get("orcid") or "").strip().lower()
        orcid = re.sub(r"^https?://orcid\.org/", "", orcid)
        if orcid:
            keys.append(("orcid", orcid))
        aid = (a.get("id") or "").strip()
        if aid:
            keys.append(("openalex_author", aid.rstrip("/").split("/")[-1].lower()))
    return keys


def compute_phashes(papers: list[dict]) -> tuple[list[tuple[int, int]], dict[str, int]]:
    """Return ([(paper_idx, hash64)...] deduped per paper, filter stats)."""
    out: list[tuple[int, int]] = []
    stats = Counter()
    popcount = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)
    for pi, rec in enumerate(papers):
        path = Path(rec["pdf_path"])
        try:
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
        if pi and pi % 200 == 0:
            print(f"  phash progress {pi}/1000 hashed={stats['hashed']}", flush=True)
    return out, dict(stats)


PHASH_EXACT_TEMPLATE_MAX_PAPERS = 10
PHASH_CLUSTER_TEMPLATE_MAX_PAPERS = 20


def phash_paper_pairs(pairs: list[tuple[int, int]]) -> tuple[list[tuple[int, int]], dict[str, Any]]:
    """Distinct cross-paper pairs with any image pair Hamming <= 4.

    Template guards (see module docstring): exact hashes in >10 papers and
    hash-level Hamming<=4 clusters spanning >20 papers are excluded before
    paper pairs are emitted. Returns (paper_pairs, guard_stats).
    """
    if not pairs:
        return [], {}
    hash_to_papers: dict[int, set[int]] = defaultdict(set)
    for pi, hv in pairs:
        hash_to_papers[hv].add(pi)
    exact_bad = {h for h, ps in hash_to_papers.items()
                 if len(ps) > PHASH_EXACT_TEMPLATE_MAX_PAPERS}
    kept_hashes = sorted(h for h in hash_to_papers if h not in exact_bad)
    hashes = np.array(kept_hashes, dtype=np.uint64)
    n = len(kept_hashes)
    popcount = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)
    hash_edges: list[tuple[int, int]] = []
    chunk = 512
    for start in range(0, n, chunk):
        end = min(n, start + chunk)
        xor = hashes[start:end][:, None] ^ hashes[None, :]
        dist = popcount[xor.view(np.uint8).reshape(end - start, n, 8)].sum(axis=2)
        ii, jj = np.where(dist <= PHASH_MAX_HAMMING)
        for a, b in zip(ii.tolist(), jj.tolist()):
            ga, gb = start + a, b
            if ga < gb:
                hash_edges.append((ga, gb))
        if start % (chunk * 4) == 0:
            print(f"  phash hash-pairwise progress {end}/{n} edges={len(hash_edges)}", flush=True)
    # hash-level clusters -> template clusters spanning >20 papers are dropped
    huf = UnionFind(n)
    for a, b in hash_edges:
        huf.union(a, b)
    clusters: dict[int, list[int]] = defaultdict(list)
    for hi in range(n):
        clusters[huf.find(hi)].append(hi)
    bad_hash_idx: set[int] = set()
    cluster_stats = []
    for root, members in clusters.items():
        spanned: set[int] = set()
        for hi in members:
            spanned |= hash_to_papers[kept_hashes[hi]]
        if len(spanned) > PHASH_CLUSTER_TEMPLATE_MAX_PAPERS:
            bad_hash_idx.update(members)
            cluster_stats.append({"n_hashes": len(members),
                                  "n_papers_spanned": len(spanned)})
    found: set[tuple[int, int]] = set()
    for a, b in hash_edges:
        if a in bad_hash_idx or b in bad_hash_idx:
            continue
        for pa in hash_to_papers[kept_hashes[a]]:
            for pb in hash_to_papers[kept_hashes[b]]:
                if pa != pb:
                    found.add((min(pa, pb), max(pa, pb)))
    stats = {
        "distinct_hashes": len(hash_to_papers),
        "exact_template_hashes_dropped_gt10papers": len(exact_bad),
        "exact_template_papers_covered": len(set().union(
            *[hash_to_papers[h] for h in exact_bad])) if exact_bad else 0,
        "hash_hamming_edges_kept_hashes": len(hash_edges),
        "template_clusters_dropped": len(cluster_stats),
        "template_cluster_hashes_dropped": len(bad_hash_idx),
        "template_clusters": sorted(cluster_stats,
                                     key=lambda d: -d["n_papers_spanned"])[:10],
        "guards": {"exact_max_papers": PHASH_EXACT_TEMPLATE_MAX_PAPERS,
                   "cluster_max_papers": PHASH_CLUSTER_TEMPLATE_MAX_PAPERS},
    }
    return sorted(found), stats


def tv_distance(paper_cells: list[tuple[str, str]], idxs: list[int],
                overall: Counter) -> float:
    if not idxs:
        return 0.0
    total = len(idxs)
    overall_total = sum(overall.values())
    cnt = Counter(paper_cells[i] for i in idxs)
    return 0.5 * sum(
        abs(cnt.get(c, 0) / total - overall.get(c, 0) / overall_total)
        for c in set(overall) | set(cnt))


def split_metrics(assign: list[str], papers: list[dict],
                  author_map: dict[tuple[str, str], list[int]],
                  ph_pairs: list[tuple[int, int]],
                  paper_cells: list[tuple[str, str]]) -> dict[str, Any]:
    overall = Counter(paper_cells)
    by_split = {s: [i for i, a in enumerate(assign) if a == s]
                for s in SPLIT_FRACTIONS}
    # author cross-split pairs (distinct paper pairs)
    author_cross = 0
    author_cross_pairs: set[tuple[int, int]] = set()
    for plist in author_map.values():
        if len(plist) < 2:
            continue
        for x_i in range(len(plist)):
            for y_i in range(x_i + 1, len(plist)):
                a, b = plist[x_i], plist[y_i]
                if assign[a] != assign[b]:
                    author_cross_pairs.add((min(a, b), max(a, b)))
    author_cross = len(author_cross_pairs)
    # calib+val papers sharing an author with a different split
    flagged: set[int] = set()
    for a, b in author_cross_pairs:
        flagged.add(a); flagged.add(b)
    cv_papers = by_split["calib"] + by_split["val"]
    overlap_rate = (sum(1 for i in cv_papers if i in flagged) / len(cv_papers)
                    if cv_papers else 0.0)
    ph_cross = sum(1 for a, b in ph_pairs if assign[a] != assign[b])
    tvs = {s: round(tv_distance(paper_cells, idxs, overall), 4)
           for s, idxs in by_split.items()}
    weighted_tv = round(sum(tvs[s] * len(by_split[s]) for s in by_split) / max(1, len(assign)), 4)
    return {
        "counts": {s: len(v) for s, v in by_split.items()},
        "author_cross_split_paper_pairs": author_cross,
        "author_overlap_rate_calib_val": round(overlap_rate, 4),
        "phash_cross_split_paper_pairs": ph_cross,
        "phash_total_paper_pairs": len(ph_pairs),
        "phash_leak_rate": round(ph_cross / len(ph_pairs), 4) if ph_pairs else 0.0,
        "domain_modality_tv_per_split": tvs,
        "domain_modality_tv_weighted_mean": weighted_tv,
    }


def main() -> int:
    t0 = time.time()
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    positives = corpus["positives"]
    negatives = corpus["negatives"]
    papers = positives + negatives
    n = len(papers)
    assert n == 1000, n
    idx_by_key = {(p["label"], p["doi"].lower()): i for i, p in enumerate(papers)}
    pair_map: dict[int, tuple[str, str]] = {}
    for p in positives:
        pair_map[p["pair_id"]] = (p["domain"], p["modality"])
    paper_cells: list[tuple[str, str]] = []
    for rec in papers:
        cell = pair_map[rec["pair_id"]]
        paper_cells.append(cell)

    uf = UnionFind(n)
    edge_stats: Counter = Counter()

    # pair cohesion
    neg_by_pos = {q["pos_doi"].lower(): q for q in negatives}
    for p in positives:
        pi = idx_by_key[(1, p["doi"].lower())]
        neg = neg_by_pos[p["doi"].lower()]
        ni = idx_by_key[(0, neg["doi"].lower())]
        if uf.union(pi, ni):
            edge_stats["pair_unions"] += 1

    # authors
    author_map: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, rec in enumerate(papers):
        for k in set(author_keys(rec)):
            author_map[k].append(i)
    for plist in author_map.values():
        for other in plist[1:]:
            if uf.union(plist[0], other):
                edge_stats["author_unions"] += 1

    # notice_doi (batch retraction edges, positives)
    notice_map: dict[str, list[int]] = defaultdict(list)
    for i, rec in enumerate(papers):
        if rec["label"] != 1:
            continue
        nd = (rec.get("notice_doi") or "").strip().lower()
        nd = re.sub(r"^https?://(dx\.)?doi\.org/", "", nd)
        if nd in PLACEHOLDER_NOTICES:
            continue
        notice_map[nd].append(i)
    for plist in notice_map.values():
        for other in plist[1:]:
            if uf.union(plist[0], other):
                edge_stats["notice_unions"] += 1

    # pHash
    print("computing pHashes...", flush=True)
    ph_entries, ph_stats = compute_phashes(papers)
    print(f"phash entries(paper,hash)={len(ph_entries)} stats={ph_stats}", flush=True)
    ph_pairs, ph_guard_stats = phash_paper_pairs(ph_entries)
    print(f"phash guard stats={ph_guard_stats}", flush=True)
    print(f"phash cross-paper pairs (Hamming<={PHASH_MAX_HAMMING}, after template guards)={len(ph_pairs)}", flush=True)
    for a, b in ph_pairs:
        if uf.union(a, b):
            edge_stats["phash_unions"] += 1
    edge_stats["phash_paper_pairs_total"] = len(ph_pairs)
    edge_stats["phash_entries"] = len(ph_entries)

    # components
    comps: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        comps[uf.find(i)].append(i)
    comp_list = sorted(comps.values(), key=lambda idxs: (-len(idxs), min(idxs)))
    group_of = [None] * n
    for gi, idxs in enumerate(comp_list, 1):
        gid = f"G{gi:04d}"
        for i in idxs:
            group_of[i] = gid
    comp_sizes = sorted((len(c) for c in comp_list), reverse=True)
    print(f"components={len(comp_list)} max={comp_sizes[0]} sizes_top10={comp_sizes[:10]}", flush=True)

    # greedy balanced assignment
    total_cells = Counter(paper_cells)
    targets = {s: int(round(frac * n)) for s, frac in SPLIT_FRACTIONS.items()}
    # exact 600/200/200
    targets = {"dev": 600, "calib": 200, "val": 200}
    ideals = {s: {c: total_cells[c] * SPLIT_FRACTIONS[s] for c in total_cells}
              for s in SPLIT_FRACTIONS}
    counts_cell = {s: Counter() for s in SPLIT_FRACTIONS}
    counts_tot = {s: 0 for s in SPLIT_FRACTIONS}
    assign = [None] * n
    for idxs in comp_list:
        c_cells = Counter(paper_cells[i] for i in idxs)
        size = len(idxs)
        best_split, best_cost = None, None
        for s in SPLIT_FRACTIONS:
            if counts_tot[s] + size > targets[s]:
                continue
            cost = 0.0
            for c, cc in c_cells.items():
                ideal = ideals[s][c]
                before = counts_cell[s][c] - ideal
                after = before + cc
                cost += (after * after - before * before) / max(ideal, 1.0)
            # tie-break: prefer split with more remaining capacity
            cost_adj = cost - 1e-9 * (targets[s] - counts_tot[s])
            if best_cost is None or cost_adj < best_cost:
                best_cost, best_split = cost_adj, s
        if best_split is None:  # all capped (should not happen); overflow to dev
            best_split = "dev"
            edge_stats["greedy_overflow_components"] += 1
        for i in idxs:
            assign[i] = best_split
        counts_tot[best_split] += size
        counts_cell[best_split].update(c_cells)

    # random baseline (paper-level shuffle, seed fixed)
    rng = np.random.default_rng(SEED)
    perm = rng.permutation(n)
    rand_assign = [None] * n
    for posn, pix in enumerate(perm):
        rand_assign[int(pix)] = "dev" if posn < 600 else ("calib" if posn < 800 else "val")

    grouped_metrics = split_metrics(assign, papers, dict(author_map), ph_pairs, paper_cells)
    random_metrics = split_metrics(rand_assign, papers, dict(author_map), ph_pairs, paper_cells)

    def split_tables(a: list[str]) -> dict[str, Any]:
        out = {}
        for s in SPLIT_FRACTIONS:
            idxs = [i for i, x in enumerate(a) if x == s]
            out[s] = {
                "total": len(idxs),
                "positives": sum(1 for i in idxs if papers[i]["label"] == 1),
                "negatives": sum(1 for i in idxs if papers[i]["label"] == 0),
                "pairs_intact": None,
                "by_domain": dict(sorted(Counter(papers[i]["domain"] for i in idxs).items())),
                "by_modality": dict(sorted(Counter(papers[i]["modality"] for i in idxs).items())),
                "by_domain_modality": {f"{d}|{m}": c for (d, m), c in sorted(
                    Counter(paper_cells[i] for i in idxs).items())},
            }
        # intact pairs per split
        for s in SPLIT_FRACTIONS:
            intact = 0
            split_pairs = set()
            for i, x in enumerate(a):
                if x == s:
                    split_pairs.add(papers[i]["pair_id"])
            for pid in split_pairs:
                members = [i for i, x in enumerate(a) if papers[i]["pair_id"] == pid]
                if len(members) == 2 and all(a[m] == s for m in members):
                    intact += 1
            out[s]["pairs_intact"] = intact
        return out

    paper_entries = []
    for i, rec in enumerate(papers):
        entry = {
            "doi": rec["doi"], "label": rec["label"],
            "pdf_sha256": rec["pdf_sha256"], "pair_id": rec["pair_id"],
            "domain": rec["domain"], "modality": rec["modality"],
            "split": assign[i], "split_group_id": group_of[i],
        }
        if rec["label"] == 0:
            entry["pos_doi"] = next(p["doi"] for p in positives
                                    if p["pair_id"] == rec["pair_id"])
        paper_entries.append(entry)

    split_manifest = {
        "generated_by": "04_group_split_seal.py (ManuSift v2 bench_500 Stage-2 M1)",
        "generated_at_unix": int(time.time()),
        "method": {
            "union_find_edges": [
                "pos<->neg pair cohesion",
                "shared author ORCID / OpenAlex author ID",
                "shared notice_doi (placeholders ignored)",
                f"cross-paper image pHash Hamming<={PHASH_MAX_HAMMING}, min_edge>={PHASH_MIN_EDGE}px, aspect<=4:1, grayscale_std>={PHASH_MIN_STD}, plus template guards (exact hash >10 papers dropped; hash clusters >20 papers dropped)",
            ],
            "phash_filter_stats": ph_stats,
            "phash_template_guards": ph_guard_stats,
            "edge_union_counts": dict(edge_stats),
            "author_keys_total": len(author_map),
            "notice_doi_groups": sum(1 for v in notice_map.values() if len(v) > 1),
            "greedy_targets": targets,
            "seed": SEED,
            "random_baseline": "paper-level permutation (seed 20261212), first 600 dev / next 200 calib / rest val",
        },
        "components": {
            "n_components": len(comp_list),
            "max_size": comp_sizes[0],
            "size_distribution_top20": comp_sizes[:20],
            "size_histogram": dict(sorted(Counter(comp_sizes).items())),
            "n_single_pair_components(size2)": sum(1 for s in comp_sizes if s == 2),
        },
        "grouped_split": split_tables(assign),
        "random_split": split_tables(rand_assign),
        "comparison_random_vs_grouped": {
            "random": random_metrics,
            "grouped": grouped_metrics,
            "metric_definitions": {
                "author_cross_split_paper_pairs": "distinct paper pairs sharing an author key but assigned to different splits",
                "author_overlap_rate_calib_val": "fraction of calib+val papers sharing an author with a paper in a different split",
                "phash_leak_rate": "cross-split phash paper pairs / all phash paper pairs (Hamming<=4)",
                "domain_modality_tv": "0.5*sum|p_split(cell)-p_overall(cell)| over 30 domain x modality cells (papers)",
            },
        },
        "papers": paper_entries,
        "elapsed_seconds": round(time.time() - t0, 1),
    }
    write_json_atomic(SPLIT_OUT, split_manifest)

    # ---- val seal ----
    val_entries = [
        {"doi": e["doi"], "label": e["label"], "pdf_sha256": e["pdf_sha256"],
         "split_group_id": e["split_group_id"]}
        for e in paper_entries if e["split"] == "val"
    ]
    val_entries.sort(key=lambda e: (e["doi"].lower(), e["label"]))
    canonical = "\n".join(
        f"{e['doi']}|{e['label']}|{e['pdf_sha256']}|{e['split_group_id']}"
        for e in val_entries)
    import hashlib
    root_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    seal = {
        "generated_by": "04_group_split_seal.py (ManuSift v2 bench_500 Stage-2 M1)",
        "split": "val",
        "n_val": len(val_entries),
        "n_pos": sum(1 for e in val_entries if e["label"] == 1),
        "n_neg": sum(1 for e in val_entries if e["label"] == 0),
        "canonicalization": "entries sorted by (doi,label); lines '{doi}|{label}|{pdf_sha256}|{split_group_id}' joined by '\\n' (utf-8, no trailing newline); root_sha256 = SHA-256 of that string",
        "root_sha256": root_hash,
        "entries": val_entries,
    }
    write_json_atomic(SEAL_OUT, seal)
    print(f"split counts={counts_tot} components={len(comp_list)} max_comp={comp_sizes[0]}", flush=True)
    print(f"grouped: author_cross={grouped_metrics['author_cross_split_paper_pairs']} "
          f"phash_leak={grouped_metrics['phash_leak_rate']} tv={grouped_metrics['domain_modality_tv_per_split']}", flush=True)
    print(f"random: author_cross={random_metrics['author_cross_split_paper_pairs']} "
          f"author_overlap_cv={random_metrics['author_overlap_rate_calib_val']} "
          f"phash_leak={random_metrics['phash_leak_rate']} tv={random_metrics['domain_modality_tv_per_split']}", flush=True)
    print(f"val seal n={len(val_entries)} root={root_hash}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
