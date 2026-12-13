"""Verify val_20 seal: recompute sha256 over sorted val DOI|pdf_sha256 lines
from gold.v2.json and compare with manifests/val_sealed.lock.json.
Exit 0 = intact, 1 = mismatch. Usage: python scripts/verify_seal.py
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import MANIFESTS, read_json  # noqa: E402


def main() -> int:
    gold = read_json(MANIFESTS / "gold.v2.json", {"records": []})
    seal = read_json(MANIFESTS / "val_sealed.lock.json", {})
    rows = sorted(r["doi"] + "|" + (r.get("pdf_sha256") or "")
                  for r in gold.get("records", []) if r.get("split") == "val")
    digest = hashlib.sha256(("\n".join(rows) + "\n").encode()).hexdigest()
    ok = digest == seal.get("sha256") and len(rows) == seal.get("n_val")
    print(f"val n={len(rows)} recomputed={digest[:16]}... sealed={str(seal.get('sha256'))[:16]}... -> {'OK' if ok else 'MISMATCH'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
