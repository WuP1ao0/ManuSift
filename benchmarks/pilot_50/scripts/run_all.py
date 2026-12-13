"""Run the full pilot pipeline in order (each stage is resume-safe)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
STAGES = [
    ("01_collect_candidates.py", ["45"]),
    ("02_download_hygiene.py", ["400"]),
    ("02b_finalize_downloads.py", []),
    ("03c_pair_fast.py", []),
    ("03b_merge_ws4_pairs.py", []),
    ("03d_repair_pairs.py", []),
    ("05_split_groups.py", []),
    ("06b_enrich_notices.py", []),
    ("06_build_gold.py", []),
    ("07_eval_core.py", ["full", "300"]),
    ("08_score_compare.py", []),
    ("04_shortcut_leakage.py", []),
    ("09_annotation_quality.py", []),
    ("10_make_report.py", []),
]


def main() -> int:
    for script, args in STAGES:
        print(f"\n===== {script} {' '.join(args)} =====", flush=True)
        proc = subprocess.run([sys.executable, "-X", "utf8", str(HERE / script), *args])
        if proc.returncode != 0:
            print(f"[run_all] FAILED at {script} rc={proc.returncode}; stopping.")
            return proc.returncode
    print("\n[run_all] pipeline complete. Manual review (Exp 5) is a separate human step:")
    print("  python scripts/09b_make_review_packet.py  -> author manifests/manual_review.json")
    print("  python scripts/09_annotation_quality.py")
    print("  python scripts/verify_seal.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
