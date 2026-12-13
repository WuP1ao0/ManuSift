"""Verify benchmarks/val_v2/manifests/val_v2_sealed.lock.json (stdlib only).

Usage:
  python verify_val_v2_seal.py [path_to_val_v2_sealed.lock.json]

Checks (exit 0 only if all pass):
  * schema_version == "val_v2_seal.v1"; counts match entries
  * entries sorted by (pair_id, label, doi), unique (pair_id, label)
  * exactly one positive and one negative per pair_id (100 pairs)
  * every PDF exists on disk and its SHA-256 matches the seal entry
  * every companion exists on disk, SHA-256 and byte size match the entry
  * 100% pair-level companion parity: has_tabular_companion equal for the
    positive and negative of every pair (and consistent with file lists)
  * 0 DOI / PDF SHA-256 overlap with manifests/exclusion_index.json
  * root_sha256 recomputed from canonical lines
    "{pair_id}|{cohort}|{doi}|{label}|{pdf_sha256}|{int(bool(has_tabular_companion))}|{','.join(sorted(companion sha256s))}"
    joined by "\\n" (utf-8, no trailing newline) matches the lock file
Prints "SEAL OK: ..." and exits 0 on success; prints failures and exits 1 otherwise.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_line(e: dict) -> str:
    comp_shas = ",".join(sorted(c["sha256"] for c in e.get("companions") or []))
    return (f"{e['pair_id']}|{e['cohort']}|{e['doi']}|{e['label']}|{e['pdf_sha256']}"
            f"|{int(bool(e['has_tabular_companion']))}|{comp_shas}")


def canonical_root(entries: list[dict]) -> str:
    return hashlib.sha256("\n".join(canonical_line(e) for e in entries).encode("utf-8")).hexdigest()


def main() -> int:
    scripts_dir = Path(__file__).resolve().parent
    val_dir = scripts_dir.parent
    manifests = val_dir / "manifests"
    seal_path = Path(sys.argv[1]) if len(sys.argv) > 1 else manifests / "val_v2_sealed.lock.json"
    errors: list[str] = []
    if not seal_path.exists():
        print(f"FAIL: seal file not found: {seal_path}")
        return 1
    seal = json.loads(seal_path.read_text(encoding="utf-8"))
    entries = seal.get("entries") or []
    counts = seal.get("counts") or {}

    if seal.get("schema_version") != "val_v2_seal.v1":
        errors.append(f"schema_version={seal.get('schema_version')!r} != 'val_v2_seal.v1'")
    if counts.get("total_papers") != len(entries):
        errors.append(f"counts.total_papers={counts.get('total_papers')} != len(entries)={len(entries)}")
    n_pos = sum(1 for e in entries if e.get("label") == "positive")
    n_neg = sum(1 for e in entries if e.get("label") == "negative")
    if counts.get("positives") != n_pos or counts.get("negatives") != n_neg:
        errors.append(f"counts pos/neg {counts.get('positives')}/{counts.get('negatives')} != actual {n_pos}/{n_neg}")
    if counts.get("companion_files") != sum(len(e.get("companions") or []) for e in entries):
        errors.append("counts.companion_files != sum of entry companions")

    keys = [(e.get("pair_id"), str(e.get("label")), e.get("doi")) for e in entries]
    if keys != sorted(keys):
        errors.append("entries are not sorted by (pair_id, label, doi)")
    pair_labels = [(e.get("pair_id"), e.get("label")) for e in entries]
    if len(set(pair_labels)) != len(pair_labels):
        errors.append("duplicate (pair_id, label) entries")

    # pair structure + parity
    by_pair: dict[str, dict[str, dict]] = {}
    for e in entries:
        by_pair.setdefault(str(e.get("pair_id")), {})[str(e.get("label"))] = e
    for pid, labs in sorted(by_pair.items()):
        if set(labs) != {"positive", "negative"}:
            errors.append(f"pair {pid}: labels {sorted(labs)} != [negative, positive]")
            continue
        pos, neg = labs["positive"], labs["negative"]
        if bool(pos.get("has_tabular_companion")) != bool(neg.get("has_tabular_companion")):
            errors.append(f"pair {pid}: companion parity failed "
                          f"pos={pos.get('has_tabular_companion')} neg={neg.get('has_tabular_companion')}")
        for side, e in (("positive", pos), ("negative", neg)):
            if bool(e.get("has_tabular_companion")) != bool(e.get("companions")):
                errors.append(f"pair {pid} {side}: has_tabular_companion disagrees with companion list")

    # on-disk hashes
    for e in entries:
        tag = f"{e.get('pair_id')}/{e.get('label')}/{e.get('doi')}"
        if not SHA_RE.match(e.get("pdf_sha256") or ""):
            errors.append(f"{tag}: pdf_sha256 not 64-hex")
            continue
        pdf_path = Path(e.get("pdf_path") or "")
        if not pdf_path.exists():
            errors.append(f"{tag}: pdf missing: {pdf_path}")
        elif sha256_file(pdf_path) != e["pdf_sha256"]:
            errors.append(f"{tag}: pdf sha256 mismatch on disk: {pdf_path}")
        for c in e.get("companions") or []:
            cpath = Path(c.get("path") or "")
            ctag = f"{tag} companion {c.get('filename')}"
            if not SHA_RE.match(c.get("sha256") or ""):
                errors.append(f"{ctag}: sha256 not 64-hex")
                continue
            if not cpath.exists():
                errors.append(f"{ctag}: missing: {cpath}")
                continue
            data_sha = sha256_file(cpath)
            if data_sha != c["sha256"]:
                errors.append(f"{ctag}: sha256 mismatch on disk: {cpath}")
            if c.get("bytes") is not None and cpath.stat().st_size != int(c["bytes"]):
                errors.append(f"{ctag}: bytes mismatch on disk: {cpath}")

    # exclusion overlap (DOI + PDF SHA-256)
    excl_path = manifests / "exclusion_index.json"
    if excl_path.exists():
        excl = json.loads(excl_path.read_text(encoding="utf-8"))
        excl_dois = {str(d).lower() for d in (excl.get("excluded_dois") or [])}
        excl_shas = {str(s).lower() for s in (excl.get("excluded_pdf_sha256s") or [])}
        for e in entries:
            if str(e.get("doi") or "").lower() in excl_dois:
                errors.append(f"exclusion DOI overlap: {e.get('doi')}")
            if str(e.get("pdf_sha256") or "").lower() in excl_shas:
                errors.append(f"exclusion PDF SHA-256 overlap: {e.get('doi')} {e.get('pdf_sha256')}")
    else:
        errors.append(f"exclusion index not found: {excl_path}")

    recomputed = canonical_root(entries) if entries else ""
    if recomputed != seal.get("root_sha256"):
        errors.append(f"root_sha256 mismatch: lock={seal.get('root_sha256')} recomputed={recomputed}")

    if errors:
        print(f"SEAL VERIFICATION FAILED ({len(errors)} errors):")
        for err in errors[:30]:
            print(f"  - {err}")
        return 1
    n_comp = sum(len(e.get("companions") or []) for e in entries)
    print(f"SEAL OK: {len(entries)} entries (pos={n_pos}, neg={n_neg}, pairs={len(by_pair)}, "
          f"companions={n_comp}), root_sha256={recomputed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
