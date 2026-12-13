"""Update companion_fetch_note for zero-file retry targets to the retry outcome
(recorded in fix_log.txt), so the report does not show stale first-pass HTTP 500 notes
for papers whose retry actually downloaded the package (but found no tabular SI files).
"""
import json
from pathlib import Path

SHARD_DIR = Path(r"D:\ManuSift\benchmarks\bench_500\shards\s2_bio_data_meta")
RETRY_NOTES = {
    "10.3389/fphar.2019.01700": "retry_ok_zip_1381979b_entries_scanned_no_tabular_file",
    "10.1186/s13287-019-1149-5": "retry_ok_zip_1345262b_entries_scanned_no_tabular_file",
    "10.1038/s41379-018-0123-6": "retry_http_fail_after_2",
    "10.3892/ol.2015.3242": "retry_zip_err:BadZipFile_nonzip_response",
}
p = SHARD_DIR / "shard_positives.json"
doc = json.loads(p.read_text(encoding="utf-8"))
for rec in doc["positives"]:
    if rec["doi"] in RETRY_NOTES and not rec.get("companion_files"):
        rec["companion_fetch_note"] = RETRY_NOTES[rec["doi"]]
        print("patched", rec["doi"], "->", RETRY_NOTES[rec["doi"]])
tmp = p.with_suffix(".json.tmp")
tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
tmp.replace(p)
print("DONE companion notes patch")
