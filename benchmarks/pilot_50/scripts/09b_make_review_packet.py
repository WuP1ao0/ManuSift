"""Dump a human-review packet for Experiment 5: one section per reviewed paper
(retraction-notice text + extractor draft). The reviewer reads this packet and
authors manifests/manual_review.json. Default: first 18 clean positives,
stratified round-robin by modality.
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import MANIFESTS, RESULTS, read_json  # noqa: E402


def main() -> int:
    gold = read_json(MANIFESTS / "gold.v2.json", {"records": []})["records"]
    cands = {c["doi"]: c for c in read_json(MANIFESTS / "candidates.json", {"candidates": []})["candidates"]}
    pos = [g for g in gold if g["label"] == "positive" and g.get("loci")]
    by_mod: dict[str, list] = defaultdict(list)
    for g in pos:
        by_mod[g["loci"][0]["modality"]].append(g)
    chosen, seen = [], set()
    mods = sorted(by_mod)
    i = 0
    while len(chosen) < 18 and mods:
        progressed = False
        for m in mods:
            lst = by_mod[m]
            if lst:
                progressed = True
                g = lst.pop(0)
                if g["doi"] not in seen:
                    chosen.append(g)
                    seen.add(g["doi"])
                    if len(chosen) >= 18:
                        break
        if not progressed:
            break
        i += 1
    lines = ["# Manual review packet (Experiment 5)\n",
             "Reviewer: read each notice, correct modality / fraud_method_id / figures / verifiable, record minutes.\n"]
    for g in chosen:
        c = cands.get(g["doi"], {})
        loc = g["loci"][0]
        lines += [f"## {g['doi']}", f"- domain: {g.get('domain')} journal: {g.get('journal')} year: {g.get('year')}",
                  f"- title: {g.get('title')}",
                  f"- EXTRACTOR modality={loc.get('modality')} fraud={loc.get('fraud_method_id')} "
                  f"figures={loc.get('target_figures_or_tables')} verifiable={loc.get('verifiable_from_artifacts')}",
                  f"- EXTRACTOR snippet: {loc.get('description')}",
                  f"- NOTICE DOI: {c.get('notice_doi')} source: {c.get('notice_source')}",
                  f"- NOTICE TEXT: {(c.get('notice_text') or '')[:1500]}", ""]
    (RESULTS / "manual_review_packet.md").write_text("\n".join(lines), encoding="utf-8")
    (RESULTS / "manual_review_dois.json").write_text(
        __import__("json").dumps([g["doi"] for g in chosen], indent=1), encoding="utf-8")
    print(f"[packet] {len(chosen)} papers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
