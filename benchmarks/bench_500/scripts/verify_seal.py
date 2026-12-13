"""Verify manifests/val_sealed.lock.json root hash seal (stdlib only).

Usage:
  python verify_seal.py [path_to_val_sealed.lock.json]

Checks (exit 0 only if all pass):
  * n_val matches number of entries; entries sorted by (doi, label), unique
  * every entry has doi, label in {0,1}, 64-hex pdf_sha256, split_group_id
  * root_sha256 recomputed from canonical lines
    "{doi}|{label}|{pdf_sha256}|{split_group_id}" joined by "\\n" (utf-8,
    no trailing newline) matches the lock file
  * if ../manifests/split_manifest.json exists: every sealed entry matches a
    split_manifest paper with split == "val", and no val paper is missing
    from the seal
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def canonical_root(entries: list[dict]) -> str:
    lines = "\n".join(
        f"{e['doi']}|{e['label']}|{e['pdf_sha256']}|{e['split_group_id']}"
        for e in entries)
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def main() -> int:
    scripts_dir = Path(__file__).resolve().parent
    manifests = scripts_dir.parent / "manifests"
    seal_path = Path(sys.argv[1]) if len(sys.argv) > 1 else manifests / "val_sealed.lock.json"
    errors: list[str] = []
    if not seal_path.exists():
        print(f"FAIL: seal file not found: {seal_path}")
        return 1
    seal = json.loads(seal_path.read_text(encoding="utf-8"))
    entries = seal.get("entries") or []
    if seal.get("n_val") != len(entries):
        errors.append(f"n_val={seal.get('n_val')} != len(entries)={len(entries)}")
    keys = [(e.get("doi", "").lower(), e.get("label")) for e in entries]
    if keys != sorted(keys):
        errors.append("entries are not sorted by (doi, label)")
    if len(set(keys)) != len(keys):
        errors.append("duplicate (doi,label) entries")
    for e in entries:
        if not e.get("doi"):
            errors.append(f"entry missing doi: {e}")
        if e.get("label") not in (0, 1):
            errors.append(f"entry label not 0/1: {e}")
        if not SHA_RE.match(e.get("pdf_sha256") or ""):
            errors.append(f"entry pdf_sha256 not 64-hex: {e}")
        if not e.get("split_group_id"):
            errors.append(f"entry missing split_group_id: {e}")
    recomputed = canonical_root(entries)
    if recomputed != seal.get("root_sha256"):
        errors.append(f"root_sha256 mismatch: lock={seal.get('root_sha256')} recomputed={recomputed}")

    split_path = manifests / "split_manifest.json"
    if split_path.exists():
        split_manifest = json.loads(split_path.read_text(encoding="utf-8"))
        paper_map = {(p["doi"].lower(), p["label"]): p
                     for p in split_manifest.get("papers") or []}
        sealed_keys = set()
        for e in entries:
            k = (e["doi"].lower(), e["label"])
            sealed_keys.add(k)
            p = paper_map.get(k)
            if p is None:
                errors.append(f"sealed entry not in split_manifest: {e['doi']}")
                continue
            if p.get("split") != "val":
                errors.append(f"sealed entry split != val in split_manifest: {e['doi']}")
            if p.get("pdf_sha256") != e["pdf_sha256"]:
                errors.append(f"sha mismatch vs split_manifest: {e['doi']}")
            if p.get("split_group_id") != e["split_group_id"]:
                errors.append(f"split_group_id mismatch vs split_manifest: {e['doi']}")
        for (doi_l, label), p in paper_map.items():
            if p.get("split") == "val" and (doi_l, label) not in sealed_keys:
                errors.append(f"val paper missing from seal: {p['doi']} label={label}")

    if errors:
        print(f"SEAL VERIFICATION FAILED ({len(errors)} errors):")
        for err in errors[:20]:
            print(f"  - {err}")
        return 1
    print(f"SEAL OK: {len(entries)} val entries "
          f"(pos={seal.get('n_pos')}, neg={seal.get('n_neg')}), "
          f"root_sha256={recomputed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
