"""Delete timeout placeholder results so 07_eval_core.py retries them at a
longer timeout. Prints the timeout DOIs."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import RESULTS, read_json, slug  # noqa: E402


def main() -> int:
    s = read_json(RESULTS / "eval_core_summary.json", {"records": []})
    tos = [r for r in s.get("records") or [] if r.get("status") == "timeout"]
    for r in tos:
        p = RESULTS / "eval" / f"{slug(r['doi'])}.json"
        if p.exists():
            p.unlink()
            print("removed", r["doi"])
    print(f"timeouts={len(tos)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
