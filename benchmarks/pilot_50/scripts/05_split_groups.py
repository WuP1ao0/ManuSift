"""Experiment 3: leakage-safe grouped stratified split (60/20/20) + val seal.

Union-Find graph edges between papers sharing:
  * author OpenAlex id or ORCID
  * institution id AND same journal AND same publication year (paper-mill batch proxy)
  * same retraction-notice DOI (batch retraction) for positives
  * cross-paper image pHash hamming <= 6 (embedded images via pymupdf + imagehash)
Connected components -> split_group_id. Whole groups assigned to dev/calib/val
greedily balancing (label x domain) counts. Compared against a seeded random split:
cross-split author-overlap rate, cross-split pHash-edge rate, domain distribution TV distance.
Seal: manifests/val_sealed.lock.json (sha256 over sorted val DOI+pdf_sha256 lines).
"""
from __future__ import annotations

import hashlib
import itertools
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import DATA, MANIFESTS, RESULTS, read_json, sha256_file, write_json  # noqa: E402

P_HASH_MAX = 60


class UF:
    def __init__(self, xs):
        self.p = {x: x for x in xs}

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def paper_phashes(pdf_path: Path, cap: int = P_HASH_MAX) -> list[str]:
    import imagehash
    from PIL import Image
    import io
    import pymupdf
    out = []
    try:
        doc = pymupdf.open(pdf_path)
    except Exception:
        return out
    for page in doc:
        for img in page.get_images(full=True):
            if len(out) >= cap:
                break
            xref = img[0]
            try:
                pix = pymupdf.Pixmap(doc, xref)
                if pix.n > 4:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                # exclude tiny/decorative images (logos, icons, spacers): they are
                # shared across unrelated papers and chain giant pHash components
                if pix.width < 64 or pix.height < 64:
                    continue
                im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                if max(im.size) > 4000:
                    im.thumbnail((512, 512))
                h = str(imagehash.phash(im))
                if len(set(h)) <= 2:  # degenerate/near-solid image
                    continue
                out.append(h)
            except Exception:
                continue
        if len(out) >= cap:
            break
    doc.close()
    return out


def hamming(a: str, b: str) -> int:
    return sum(1 for x, y in zip(a, b) if x != y)


def build_records() -> list[dict]:
    dl = read_json(MANIFESTS / "download_hygiene.json", {"records": []})
    cands = {c["doi"]: c for c in read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]}
    pairs_m = read_json(MANIFESTS / "pairs.json", {"pairs": [], "negative_audits": {}})
    sel = read_json(MANIFESTS / "selected_positives.json", None)
    sel_dois = set(sel["dois"]) if sel and sel.get("dois") else None
    recs: dict[str, dict] = {}
    for r in dl["records"]:
        if not r.get("clean"):
            continue
        if sel_dois is not None and r["doi"] not in sel_dois:
            continue
        c = cands.get(r["doi"], {})
        recs[r["doi"]] = {"doi": r["doi"], "label": "positive", "domain": r.get("domain") or c.get("pilot_domain"),
                          "modality": r.get("modality"), "journal": c.get("journal"),
                          "year": c.get("publication_year"), "pdf_path": r.get("clean_path") or r.get("raw_path"),
                          "pdf_sha256": r.get("sha256"), "watermarked": False,
                          "companion_files": r.get("companion_files") or [],
                          "notice_doi": c.get("notice_doi"), "authors": c.get("authors") or [],
                          "title": c.get("title") or "",
                          "institutions": c.get("institutions") or [], "pair_id": None}
    pos_by_pair = {p["positive_doi"]: p["pair_id"] for p in pairs_m.get("pairs", [])}
    neg_pair = {p["negative_doi"]: p for p in pairs_m.get("pairs", []) if p.get("negative_doi")}
    for doi, a in (pairs_m.get("negative_audits") or {}).items():
        recs[doi] = {"doi": doi, "label": "negative", "domain": neg_pair.get(doi, {}).get("domain"),
                     "modality": None, "journal": a.get("journal") or neg_pair.get(doi, {}).get("journal"),
                     "year": a.get("year") or neg_pair.get(doi, {}).get("negative_year"),
                     "pdf_path": a.get("clean_path") or a.get("raw_path"),
                     "pdf_sha256": a.get("sha256"), "watermarked": False,
                     "companion_files": a.get("companion_files") or [],
                     "notice_doi": None, "authors": a.get("authors") or [],
                     "title": a.get("title") or "",
                     "institutions": a.get("institutions") or [],
                     "pair_id": neg_pair.get(doi, {}).get("pair_id")}
    for doi, rec in recs.items():
        if rec["label"] == "positive" and doi in pos_by_pair:
            rec["pair_id"] = pos_by_pair[doi]
    return list(recs.values())


def build_edges(recs: list[dict]) -> tuple[list[tuple[str, str]], dict[str, list[str]], list[tuple[str, str]]]:
    uf = UF([r["doi"] for r in recs])
    author_edges, phash_edges = [], []
    # shared author/orcid
    by_author: dict[str, list[str]] = defaultdict(list)
    for r in recs:
        for a in r.get("authors") or []:
            for key in (a.get("id"), a.get("orcid")):
                if key:
                    by_author[key].append(r["doi"])
    for key, dois in by_author.items():
        for a, b in itertools.combinations(sorted(set(dois)), 2):
            uf.union(a, b)
            author_edges.append((a, b))
    # institution + journal + year (batch proxy)
    by_batch: dict[tuple, list[str]] = defaultdict(list)
    for r in recs:
        for inst in r.get("institutions") or []:
            by_batch[(inst, r.get("journal"), r.get("year"))].append(r["doi"])
    for dois in by_batch.values():
        for a, b in itertools.combinations(sorted(set(dois)), 2):
            uf.union(a, b)
    # shared retraction notice
    by_notice: dict[str, list[str]] = defaultdict(list)
    for r in recs:
        if r.get("notice_doi"):
            by_notice[r["notice_doi"]].append(r["doi"])
    for dois in by_notice.values():
        for a, b in itertools.combinations(sorted(set(dois)), 2):
            uf.union(a, b)
    # NOTE: paired positive+negative must NOT be forced into one group by batch edges
    # based on journal alone (we never edge on journal alone).
    # cross-paper pHash
    hashes: dict[str, list[str]] = {}
    for r in recs:
        if r.get("pdf_path") and Path(r["pdf_path"]).exists():
            hashes[r["doi"]] = paper_phashes(Path(r["pdf_path"]))
    dois = list(hashes)
    for i, a in enumerate(dois):
        for b in dois[i + 1:]:
            hit = False
            for ha in hashes[a]:
                for hb in hashes[b]:
                    if hamming(ha, hb) <= 6:
                        phash_edges.append((a, b))
                        uf.union(a, b)
                        hit = True
                        break
                if hit:
                    break
    return uf, {"author_edges": author_edges, "phash_edges": phash_edges}, phash_edges


def grouped_split(recs: list[dict], uf: UF) -> dict[str, str]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in recs:
        groups[uf.find(r["doi"])].append(r)
    targets = {"dev": 0.60, "calib": 0.20, "val": 0.20}
    n = len(recs)
    overall_domain = Counter(r.get("domain") for r in recs)
    # greedy: largest groups first; score = size deficit + domain deficit (weighted)
    assignment: dict[str, str] = {}
    order = sorted(groups.values(), key=lambda g: -len(g))
    tot_by_split = Counter()
    dom_by_split: dict[str, Counter] = {sp: Counter() for sp in targets}
    for g in order:
        g_dom = Counter(r.get("domain") for r in g)
        best, best_score = None, None
        for sp, frac in targets.items():
            deficit = frac * n - tot_by_split[sp]
            dom_deficit = sum(frac * overall_domain[d] - dom_by_split[sp][d] for d in g_dom)
            score = deficit + 0.7 * dom_deficit
            if best_score is None or score > best_score:
                best, best_score = sp, score
        for r in g:
            assignment[r["doi"]] = best
        tot_by_split[best] += len(g)
        dom_by_split[best].update(g_dom)
    return assignment


def random_split(recs: list[dict], seed: int = 7) -> dict[str, str]:
    import random
    rng = random.Random(seed)
    dois = [r["doi"] for r in recs]
    rng.shuffle(dois)
    n = len(dois)
    out = {}
    for i, d in enumerate(dois):
        out[d] = "dev" if i < 0.60 * n else ("calib" if i < 0.80 * n else "val")
    return out


def compare(recs: list[dict], edges_author, edges_phash, assign_a: dict, assign_b: dict) -> dict:
    def stats(assign, name):
        def cross(edges):
            if not edges:
                return 0.0, 0
            c = sum(1 for a, b in edges if assign.get(a) != assign.get(b))
            return c / len(edges), c
        ar, ac = cross(edges_author)
        pr, pc = cross(edges_phash)
        # paired positive/negative torn across splits (bad if pair members in different splits intentionally? pairing is eval-matching, splits should keep pair together ideally)
        by_split_domain: dict[str, Counter] = defaultdict(Counter)
        for r in recs:
            by_split_domain[assign[r["doi"]]][r["domain"]] += 1
        doms = sorted({r["domain"] for r in recs if r["domain"]})
        tv = {}
        for sp in ("dev", "calib", "val"):
            tot = sum(by_split_domain[sp].values()) or 1
            overall = Counter(r["domain"] for r in recs)
            tv[sp] = 0.5 * sum(abs(by_split_domain[sp][d] / tot - overall[d] / len(recs)) for d in doms)
        # val papers sharing author with dev/calib
        val_dois = {d for d, s in assign.items() if s == "val"}
        others = {d for d, s in assign.items() if s != "val"}
        leak = sum(1 for a, b in edges_author if (a in val_dois and b in others) or (b in val_dois and a in others))
        return {"name": name, "author_edge_cross_split_rate": round(ar, 4), "author_edges_cross": ac,
                "phash_edge_cross_split_rate": round(pr, 4), "phash_edges_cross": pc,
                "val_author_leak_edges": leak,
                "domain_tv_distance_from_overall": {k: round(v, 4) for k, v in tv.items()},
                "counts": dict(Counter(assign.values()))}
    return {"random": stats(assign_a, "random"), "grouped": stats(assign_b, "grouped")}


def main() -> int:
    t0 = time.time()
    recs = build_records()
    uf, edge_info, phash_edges = build_edges(recs)
    groups: dict[str, list[str]] = defaultdict(list)
    for r in recs:
        groups[uf.find(r["doi"])].append(r["doi"])
    # pair cohesion: union pair members too? Pairs are matched eval units; keeping them in same split
    # prevents negative/positive leakage across splits via journal morphology. Add post-hoc:
    # reassign: if pair split across, group-move negative to positive's split is handled by union BEFORE grouping.
    # (Implemented by unioning here then recomputing groups for assignment.)
    uf2 = uf
    by_doi = {r["doi"]: r for r in recs}
    pairs_seen = set()
    for r in recs:
        if r.get("pair_id") is not None:
            pairs_seen.add(r["pair_id"])
    pair_members: dict[int, list[str]] = defaultdict(list)
    for r in recs:
        if r.get("pair_id") is not None:
            pair_members[r["pair_id"]].append(r["doi"])
    for pid, dois in pair_members.items():
        for a, b in itertools.combinations(dois, 2):
            uf2.union(a, b)
    groups = defaultdict(list)
    for r in recs:
        groups[uf2.find(r["doi"])].append(r["doi"])
    group_id_of = {}
    for root, dois in groups.items():
        gid = "g_" + hashlib.sha1(sorted(dois)[0].encode()).hexdigest()[:10]
        for d in dois:
            group_id_of[d] = gid
    grouped = grouped_split(recs, uf2)
    random_a = random_split(recs)
    comp = compare(recs, edge_info["author_edges"], phash_edges, random_a, grouped)
    for r in recs:
        r["split_group_id"] = group_id_of[r["doi"]]
        r["split"] = grouped[r["doi"]]
        r["random_split_seed7"] = random_a[r["doi"]]
    write_json(MANIFESTS / "split.json", {
        "records": recs, "n_groups": len(groups),
        "group_sizes": sorted([len(v) for v in groups.values()], reverse=True),
        "n_author_edges": len(edge_info["author_edges"]), "n_phash_edges": len(phash_edges),
        "comparison": comp, "elapsed_s": round(time.time() - t0, 1)})
    # seal val
    val_rows = sorted((r["doi"] + "|" + (r.get("pdf_sha256") or "")) for r in recs if r["split"] == "val")
    seal_payload = "\n".join(val_rows) + "\n"
    seal = {"algorithm": "sha256(sorted(doi|pdf_sha256 lines))",
            "sealed_at_unix": int(time.time()), "n_val": len(val_rows),
            "sha256": hashlib.sha256(seal_payload.encode()).hexdigest(),
            "val_dois": [r["doi"] for r in recs if r["split"] == "val"]}
    write_json(MANIFESTS / "val_sealed.lock.json", seal)
    print(json.dumps(comp, indent=1)[:2500])
    print(f"[split] n={len(recs)} groups={len(groups)} val={len(val_rows)} seal={seal['sha256'][:16]}...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
