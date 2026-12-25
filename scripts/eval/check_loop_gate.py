"""Pure-stdlib crash-resilient gate & lock controller for the 24h ManuSift eval loop.

Designed to be used directly as an Orca Automation ``--precheck`` command:
- ``--check`` (default): exits 0 if the loop is allowed to run, exit 1 otherwise,
  emitting a concise JSON object on stdout with ``ready`` and ``reason``.
- ``--acquire-lock``: atomically writes ``experiments/.loop.lock`` (recovering stale
  locks older than ``--stale-after-s``, default 2400s).
- ``--release-lock``: removes ``experiments/.loop.lock``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_STALE_AFTER_S = 2400
IGNORED_DIRTY_PREFIXES: tuple[str, ...] = (
    "evals/cache/",
    "evals/.sealed_holdout/",
    "experiments/.loop.lock",
)
IGNORED_DIRTY_EXACT: frozenset[str] = frozenset(
    {
        "evals/cache",
        "evals/.sealed_holdout",
        "experiments/.loop.lock",
    }
)


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_json_file(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _is_ignored_status_path(rel_path: str) -> bool:
    norm = rel_path.strip().strip('"').replace("\\", "/")
    if norm in IGNORED_DIRTY_EXACT:
        return True
    return any(norm.startswith(prefix) for prefix in IGNORED_DIRTY_PREFIXES)


def check_git_clean(repo_root: Path) -> tuple[bool, list[str]]:
    """Return ``(is_clean, offending_paths)`` ignoring eval caches and loop lock."""
    git_exe = shutil.which("git")
    if git_exe is None:
        return False, ["git_not_found"]
    proc = subprocess.run(
        [git_exe, "status", "--porcelain", "--untracked-files=all"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        return False, [f"git_status_failed:{proc.returncode}"]
    offending: list[str] = []
    for raw_line in proc.stdout.splitlines():
        if len(raw_line) < 4:
            continue
        path_part = raw_line[3:].strip()
        if " -> " in path_part:
            _, path_part = path_part.split(" -> ", 1)
        if not _is_ignored_status_path(path_part):
            offending.append(path_part)
    return (len(offending) == 0), sorted(offending)


def inspect_lock(lock_path: Path, stale_after_s: int, now: float | None = None) -> dict[str, Any]:
    """Inspect lock file status without mutating disk."""
    if not lock_path.is_file():
        return {"present": False, "active": False, "stale": False, "age_s": None, "data": None}
    current = time.time() if now is None else now
    try:
        data = _read_json_file(lock_path)
    except (OSError, ValueError):
        return {
            "present": True,
            "active": False,
            "stale": True,
            "age_s": None,
            "data": None,
        }
    acquired_at = float(data.get("acquired_at_epoch", 0.0))
    age_s = max(0.0, current - acquired_at) if acquired_at > 0 else float(stale_after_s + 1)
    stale = age_s >= float(stale_after_s)
    return {
        "present": True,
        "active": not stale,
        "stale": stale,
        "age_s": round(age_s, 1),
        "data": data,
    }


def evaluate_gate(
    *,
    repo_root: Path,
    state_path: Path,
    lock_path: Path,
    stale_after_s: int = DEFAULT_STALE_AFTER_S,
    skip_git_check: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Evaluate all loop-gate preconditions deterministically."""
    if not state_path.is_file():
        return {"ready": False, "reason": "missing_loop_state", "state_path": str(state_path)}
    try:
        state = _read_json_file(state_path)
    except (OSError, ValueError) as exc:
        return {"ready": False, "reason": f"invalid_loop_state:{exc}"}

    if not bool(state.get("enabled", False)):
        return {"ready": False, "reason": "loop_disabled"}
    if bool(state.get("paused_for_human", False)):
        return {
            "ready": False,
            "reason": "paused_for_human",
            "pause_reason": state.get("pause_reason") or "unspecified",
        }

    cycle_count = int(state.get("cycle_count", 0))
    max_cycles = int(state.get("max_cycles", 0))
    if cycle_count >= max_cycles:
        return {
            "ready": False,
            "reason": "max_cycles_reached",
            "cycle_count": cycle_count,
            "max_cycles": max_cycles,
        }

    consecutive_no_gain = int(state.get("consecutive_no_gain", 0))
    plateau_limit = int(state.get("plateau_limit", 0))
    if plateau_limit > 0 and consecutive_no_gain >= plateau_limit:
        return {
            "ready": False,
            "reason": "plateau_limit_reached",
            "consecutive_no_gain": consecutive_no_gain,
            "plateau_limit": plateau_limit,
        }

    lock_info = inspect_lock(lock_path, stale_after_s=stale_after_s, now=now)
    if lock_info["active"]:
        return {
            "ready": False,
            "reason": "lock_active",
            "lock_age_s": lock_info["age_s"],
            "lock_owner": (lock_info["data"] or {}).get("owner"),
        }

    if not skip_git_check:
        clean, offending = check_git_clean(repo_root)
        if not clean:
            return {
                "ready": False,
                "reason": "dirty_git_tree",
                "offending_paths": offending[:10],
            }

    return {
        "ready": True,
        "reason": "ok",
        "cycle_count": cycle_count,
        "max_cycles": max_cycles,
        "consecutive_no_gain": consecutive_no_gain,
        "plateau_limit": plateau_limit,
        "stale_lock_detected": bool(lock_info["stale"]),
    }


def acquire_lock(
    lock_path: Path,
    *,
    owner: str,
    stale_after_s: int = DEFAULT_STALE_AFTER_S,
    now: float | None = None,
) -> dict[str, Any]:
    """Acquire ``.loop.lock`` atomically, reclaiming stale locks when expired."""
    current = time.time() if now is None else now
    lock_info = inspect_lock(lock_path, stale_after_s=stale_after_s, now=current)
    if lock_info["active"]:
        return {
            "acquired": False,
            "reason": "lock_active",
            "lock_age_s": lock_info["age_s"],
            "lock_owner": (lock_info["data"] or {}).get("owner"),
        }
    reclaimed = bool(lock_info["stale"])
    if reclaimed and lock_path.is_file():
        lock_path.unlink(missing_ok=True)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "owner": owner,
        "pid": os.getpid(),
        "acquired_at_epoch": current,
        "stale_after_s": stale_after_s,
        "reclaimed_stale": reclaimed,
    }
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return {"acquired": False, "reason": "lock_race_lost"}
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return {"acquired": True, "reclaimed_stale": reclaimed, "lock_path": str(lock_path)}


def release_lock(lock_path: Path) -> dict[str, Any]:
    """Remove ``.loop.lock`` idempotently."""
    existed = lock_path.is_file()
    lock_path.unlink(missing_ok=True)
    return {"released": True, "existed": existed, "lock_path": str(lock_path)}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Crash-resilient gate and lock controller for the 24h ManuSift eval loop."
    )
    parser.add_argument("--repo-root", type=Path, default=_default_repo_root())
    parser.add_argument("--state-path", type=Path, default=None)
    parser.add_argument("--lock-path", type=Path, default=None)
    parser.add_argument("--stale-after-s", type=int, default=DEFAULT_STALE_AFTER_S)
    parser.add_argument("--owner", type=str, default="orca-loop")
    parser.add_argument("--skip-git-check", action="store_true")
    parser.add_argument("--check", action="store_true", help="Evaluate gate conditions (default).")
    parser.add_argument("--acquire-lock", action="store_true", help="Acquire loop lock.")
    parser.add_argument("--release-lock", action="store_true", help="Release loop lock.")
    parser.add_argument("--json", action="store_true", dest="emit_json", help="Emit JSON output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    state_path = (args.state_path or (repo_root / "experiments" / "loop_state.json")).resolve()
    lock_path = (args.lock_path or (repo_root / "experiments" / ".loop.lock")).resolve()

    if args.acquire_lock:
        result = acquire_lock(lock_path, owner=args.owner, stale_after_s=args.stale_after_s)
        print(json.dumps(result, sort_keys=True))
        return 0 if result["acquired"] else 1

    if args.release_lock:
        result = release_lock(lock_path)
        print(json.dumps(result, sort_keys=True))
        return 0

    result = evaluate_gate(
        repo_root=repo_root,
        state_path=state_path,
        lock_path=lock_path,
        stale_after_s=args.stale_after_s,
        skip_git_check=args.skip_git_check,
    )
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
