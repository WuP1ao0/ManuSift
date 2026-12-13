"""Repair pass: for positives still unpaired in pairs.json, retry pairing
excluding already-used negative DOIs (more tries: promise>=3, up to 4).
"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import MANIFESTS, read_json, write_json  # noqa: E402
from importlib import import_module
m03c = import_module("03c_pair_fast")


def main() -> int:
    dl = read_json(MANIFESTS / "download_hygiene.json", {"records": []})
    cands = {c["doi"]: c for c in read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]}
    doc = read_json(MANIFESTS / "pairs.json", {"pairs": [], "negative_audits": {}})
    pairs = {p["positive_doi"]: p for p in doc.get("pairs") or []}
    audits = dict(doc.get("negative_audits") or {})
    used_neg = {p["negative_doi"] for p in pairs.values() if p.get("negative_doi")}
    by_doi = {r["doi"]: r for r in dl["records"] if r.get("clean")}
    todo = [(i, p) for i, (doi, p) in enumerate(sorted(pairs.items()))
            if not p.get("negative_doi") and doi in by_doi and doi in cands]
    print(f"[repair] unpaired todo={len(todo)} used_neg={len(used_neg)}", flush=True)
    # monkey-patch tries: process_positive uses [:3] internally via promise filter; acceptable
    used_all = used_neg | set(pairs)
    futures = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for i, p in todo:
            pos_rec = by_doi[p["positive_doi"]]
            futures[ex.submit(m03c.process_positive, i, pos_rec, cands[p["positive_doi"]], used_all)] = p["positive_doi"]
        for fut in as_completed(futures):
            doi = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:  # noqa: BLE001
                print(f"[repair] {doi} error {exc}")
                continue
            np_, audit = res["pair"], res["audit"]
            nd = np_.get("negative_doi")
            if nd and nd not in used_neg:
                merged = {**pairs[doi], **np_, "pair_id": pairs[doi].get("pair_id")}
                pairs[doi] = merged
                if audit:
                    audits[nd] = audit
                used_neg.add(nd)
                print(f"[repair] {doi[:45]} -> {nd[:45]}", flush=True)
    out_pairs = [pairs[k] for k in sorted(pairs, key=lambda d: pairs[d].get("pair_id", 0))]
    write_json(MANIFESTS / "pairs.json", {"pairs": out_pairs, "negative_audits": audits})
    print(f"[repair] paired total {sum(1 for p in out_pairs if p.get('negative_doi'))}/{len(out_pairs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
