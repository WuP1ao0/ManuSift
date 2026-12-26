"""Polite, deterministic public OA corpus fetcher & SHA-256 verifier for ManuSift evals.

Downloads artifacts listed in ``evals/dev_manifest.json`` into ``evals/cache/``
and ``evals/holdout_manifest.json`` into ``evals/.sealed_holdout/``, enforcing:
- arXiv rate limit (>= 3.2s between requests, concurrency=1, polite User-Agent)
- NCBI PMC E-utilities rate limit (<= 3 RPS)
- Compact per-artifact size cap (default 12 MiB)
- Exact SHA-256 verification against pinned manifests
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

USER_AGENT = "ManuSift-Eval-Harness/0.4.0 (deterministic paper-reproduction benchmark; polite-pool)"
DEFAULT_MAX_BYTES = 12 * 1024 * 1024
ARXIV_MIN_INTERVAL_S = 3.2
PMC_MIN_INTERVAL_S = 0.45
GITHUB_MIN_INTERVAL_S = 0.25


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _manifest_and_cache(repo_root: Path, split: str) -> tuple[Path, Path]:
    if split == "dev":
        return repo_root / "evals" / "dev_manifest.json", repo_root / "evals" / "cache"
    if split == "holdout":
        return (
            repo_root / "evals" / "holdout_manifest.json",
            repo_root / "evals" / ".sealed_holdout",
        )
    raise ValueError(f"Unsupported split: {split!r}")


def _rate_limit_sleep(last_req_by_host: dict[str, float], kind: str) -> None:
    if kind in ("arxiv_latex", "arxiv_pdf"):
        key, min_interval = "arxiv", ARXIV_MIN_INTERVAL_S
    elif kind == "pmc_jats":
        key, min_interval = "pmc", PMC_MIN_INTERVAL_S
    else:
        key, min_interval = "github", GITHUB_MIN_INTERVAL_S

    now = time.monotonic()
    prev = last_req_by_host.get(key)
    if prev is not None:
        elapsed = now - prev
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
    last_req_by_host[key] = time.monotonic()


def _download_with_cap(url: str, dest: Path, max_bytes: int, timeout_s: float = 60.0) -> int:
    if not url.startswith("https://"):
        raise ValueError(f"Only https:// URLs are permitted: {url}")
    req = urllib.request.Request(  # noqa: S310
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp, tmp.open("wb") as out:  # noqa: S310
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Artifact exceeds max_bytes ({total} > {max_bytes}): {url}")
                out.write(chunk)
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return total


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("artifacts"), list):
        raise ValueError(f"Invalid manifest schema: {manifest_path}")
    return data


def fetch_or_verify_split(
    repo_root: Path,
    split: str,
    *,
    verify_only: bool = False,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> dict[str, Any]:
    manifest_path, cache_dir = _manifest_and_cache(repo_root, split)
    manifest = load_manifest(manifest_path)
    last_req_by_host: dict[str, float] = {}
    results: list[dict[str, Any]] = []
    ok = True

    for art in manifest["artifacts"]:
        art_id = str(art["id"])
        kind = str(art["kind"])
        url = str(art["url"])
        filename = str(art["filename"])
        expected_sha = str(art.get("sha256") or "").strip().lower()
        target = cache_dir / filename
        status = "ok"
        error: str | None = None
        actual_sha = ""
        size_bytes = 0

        if target.is_file():
            actual_sha = _sha256_file(target)
            size_bytes = target.stat().st_size
            if expected_sha and actual_sha != expected_sha:
                if verify_only:
                    status = "sha256_mismatch"
                    error = f"expected {expected_sha}, got {actual_sha}"
                    ok = False
                else:
                    target.unlink(missing_ok=True)
                    actual_sha = ""

        if not target.is_file():
            if verify_only:
                status = "missing"
                error = f"cached file missing: {filename}"
                ok = False
            else:
                try:
                    _rate_limit_sleep(last_req_by_host, kind)
                    art_cap = int(art.get("max_bytes", max_bytes))
                    size_bytes = _download_with_cap(url, target, max_bytes=art_cap)
                    actual_sha = _sha256_file(target)
                    if expected_sha and actual_sha != expected_sha:
                        status = "sha256_mismatch"
                        error = f"expected {expected_sha}, got {actual_sha}"
                        ok = False
                    else:
                        status = "downloaded"
                except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
                    status = "download_error"
                    error = str(exc)
                    ok = False

        results.append(
            {
                "id": art_id,
                "kind": kind,
                "filename": filename,
                "status": status,
                "size_bytes": size_bytes,
                "sha256": actual_sha,
                "error": error,
            }
        )

    return {
        "split": split,
        "manifest": str(manifest_path),
        "cache_dir": str(cache_dir),
        "ok": ok,
        "artifact_count": len(results),
        "artifacts": results,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch and SHA-256-verify public OA eval corpus for ManuSift."
    )
    parser.add_argument("--repo-root", type=Path, default=_default_repo_root())
    parser.add_argument("--split", choices=("all", "dev", "holdout"), default="all")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--json", action="store_true", dest="emit_json")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    splits = ["dev", "holdout"] if args.split == "all" else [args.split]
    reports = [
        fetch_or_verify_split(
            repo_root,
            split,
            verify_only=args.verify_only,
            max_bytes=args.max_bytes,
        )
        for split in splits
    ]
    all_ok = all(r["ok"] for r in reports)
    if args.emit_json:
        print(json.dumps({"ok": all_ok, "splits": reports}, indent=2))
    else:
        for report in reports:
            tag = "OK" if report["ok"] else "FAIL"
            print(f"[{tag}] split={report['split']} artifacts={report['artifact_count']}")
            for item in report["artifacts"]:
                if item["status"] not in ("ok", "downloaded"):
                    print(f"  - {item['id']}: {item['status']} ({item['error']})")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
