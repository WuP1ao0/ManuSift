"""Patch the PeerJ self-notice entry: replace original-article full text with the
actual retraction statement window from the publisher landing page (or Crossref relation
if a distinct notice DOI exists). Also re-checks the OUP retracted-and-replaced entries
via Crossref relation (excluding self). Writes only shard_notices.json.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, r"D:\ManuSift\benchmarks\bench_500\scripts")
import shard_lib as sl  # noqa: E402
import importlib.util

spec = importlib.util.spec_from_file_location(
    "fixmod", r"D:\ManuSift\benchmarks\bench_500\shards\s2_bio_data_meta\scripts\03_fix_notices_and_companions.py"
)
fixmod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixmod)

SHARD_DIR = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s2_bio_data_meta")
ndoc = json.loads((SHARD_DIR / "shard_notices.json").read_text(encoding="utf-8"))
by_doi = {n["doi"]: n for n in ndoc["notices"]}

# --- PeerJ 4622 ---
rec = by_doi.get("10.7717/peerj.4622")
if rec:
    wins = []
    with sl.make_client(45.0) as client:
        for url in ("https://peerj.com/articles/4622/", "https://doi.org/10.7717/peerj.4622"):
            try:
                r = client.get(url)
                print(url, r.status_code, r.headers.get("content-type"), len(r.content))
                if r.status_code == 200:
                    txt = fixmod.strip_html(r.text)
                    if "retract" in txt.lower():
                        w = fixmod.retract_window(txt)
                        # avoid windows that are just article metadata ("is-retracted no")
                        if "has been retracted" in w.lower() or "retraction" in w.lower():
                            wins.append(w)
            except Exception as exc:
                print(url, "ERR", type(exc).__name__)
        m = None
        try:
            r = client.get("https://api.crossref.org/works/10.7717/peerj.4622")
            m = r.json().get("message") or {}
            print("crossref relation:", m.get("relation"))
        except Exception as exc:
            print("crossref err", type(exc).__name__)
    if wins:
        wins.sort(key=len, reverse=True)
        rec["notice_text"] = wins[0][:8000]
        srcs = list(rec.get("notice_sources") or [])
        if "publisher_landing_window" not in srcs:
            srcs.append("publisher_landing_window")
        rec["notice_sources"] = srcs
        print("peerj patched from landing, len", len(rec["notice_text"]))
    else:
        # No public notice text retrievable: do not present the article body as the notice.
        rec["notice_text"] = (
            "Self-notice DOI: Retraction Watch records this DOI as its own retraction notice "
            "(publisher page for 10.7717/peerj.4622 carries the retraction); the EuropePMC "
            "full text indexed under this DOI is the original article body, not the notice, "
            "and the publisher landing page did not return retraction-statement text."
        )
        print("peerj patched to explicit self-notice statement")

# --- OUP retracted-and-replaced: try Crossref updated-by / relation excluding self ---
for doi in ("10.1093/evolut/qpad023", "10.1093/jeb/voae027", "10.1093/mtomcs/mfae004"):
    rec = by_doi.get(doi)
    if not rec:
        continue
    with sl.make_client(30.0) as client:
        try:
            r = client.get(f"https://api.crossref.org/works/{doi}")
            m = r.json().get("message") or {}
            print(doi, "relation:", m.get("relation"), "updated-by:", m.get("updated-by"))
        except Exception as exc:
            print(doi, "err", type(exc).__name__)

ndoc["with_notice_text"] = sum(1 for n in ndoc["notices"] if n.get("notice_text"))
ndoc["short_notice_text_lt600"] = sum(1 for n in ndoc["notices"] if len(n.get("notice_text") or "") < 600)
tmp = (SHARD_DIR / "shard_notices.json").with_suffix(".json.tmp")
tmp.write_text(json.dumps(ndoc, ensure_ascii=False, indent=2), encoding="utf-8")
tmp.replace(SHARD_DIR / "shard_notices.json")
print("DONE self-notice patch; short<600 =", ndoc["short_notice_text_lt600"])
