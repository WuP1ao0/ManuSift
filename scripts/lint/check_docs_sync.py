"""Pure-stdlib documentation, ADR index, and workspace sync verifier for ManuSift v0.4."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

REQUIRED_DOCS: tuple[str, ...] = (
    "AGENTS.md",
    "CONTRIBUTING.md",
    "README.md",
    "docs/ARCHITECTURE.md",
    "docs/PROGRESS.md",
    "docs/ROADMAP.md",
    "docs/AGENT_GUIDELINES.md",
    "docs/MCP_CONTRACT.md",
    "docs/GUARDRAILS_AND_CI.md",
    "docs/adr/README.md",
)

ADR_REF_RE = re.compile(r"(?<![A-Za-z0-9_.-])(0[A-Za-z0-9_-]+\.md)\b")


@dataclass(frozen=True, order=True)
class SyncIssue:
    """Single deterministic docs-sync diagnostic."""

    check: str
    path: str
    message: str

    def format_line(self) -> str:
        return f"[{self.check}] {self.path}: {self.message}"

    def to_dict(self) -> dict[str, str]:
        return {
            "check": self.check,
            "path": self.path,
            "message": self.message,
        }


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _expand_workspace_members(root: Path, raw_members: list[object]) -> list[str]:
    resolved_members: list[str] = []
    seen: set[str] = set()
    for raw in sorted(str(m) for m in raw_members):
        if any(ch in raw for ch in ("*", "?", "[")):
            matches = sorted(p for p in root.glob(raw) if p.is_dir())
            if matches:
                for match in matches:
                    rel = match.relative_to(root).as_posix()
                    if rel not in seen:
                        seen.add(rel)
                        resolved_members.append(rel)
            elif raw not in seen:
                seen.add(raw)
                resolved_members.append(raw)
        elif raw not in seen:
            seen.add(raw)
            resolved_members.append(raw)
    return sorted(resolved_members)


def check_docs_sync(root: Path) -> list[SyncIssue]:
    """Verify required docs, ADR index bidirectional sync, and workspace member docs."""
    resolved_root = root.resolve()
    issues: list[SyncIssue] = []

    # 1. Required repository documentation files
    for rel_path in REQUIRED_DOCS:
        candidate = resolved_root / rel_path
        if not candidate.is_file():
            issues.append(
                SyncIssue(
                    check="required_doc",
                    path=rel_path,
                    message="required documentation file is missing",
                )
            )

    # 2. ADR directory <-> docs/adr/README.md bidirectional sync
    adr_dir = resolved_root / "docs" / "adr"
    adr_readme = adr_dir / "README.md"
    if adr_dir.is_dir() and adr_readme.is_file():
        readme_text = adr_readme.read_text(encoding="utf-8")
        disk_adrs = sorted(p.name for p in sorted(adr_dir.glob("0*.md")) if p.is_file())
        disk_adr_set = set(disk_adrs)

        for adr_name in disk_adrs:
            if adr_name not in readme_text:
                issues.append(
                    SyncIssue(
                        check="adr_unindexed",
                        path=f"docs/adr/{adr_name}",
                        message="ADR file exists on disk but is not referenced in docs/adr/README.md",
                    )
                )

        referenced_adrs = sorted(set(ADR_REF_RE.findall(readme_text)))
        for ref_name in referenced_adrs:
            if ref_name not in disk_adr_set:
                issues.append(
                    SyncIssue(
                        check="adr_broken_link",
                        path=f"docs/adr/{ref_name}",
                        message="ADR referenced in docs/adr/README.md does not exist on disk",
                    )
                )

    # 3. [tool.uv.workspace].members documented in docs/ARCHITECTURE.md
    pyproject_path = resolved_root / "pyproject.toml"
    arch_doc_path = resolved_root / "docs" / "ARCHITECTURE.md"
    if not pyproject_path.is_file():
        issues.append(
            SyncIssue(
                check="workspace_config",
                path="pyproject.toml",
                message="root pyproject.toml is missing",
            )
        )
    else:
        try:
            pyproject_data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            issues.append(
                SyncIssue(
                    check="workspace_config",
                    path="pyproject.toml",
                    message=f"failed to parse pyproject.toml: {exc}",
                )
            )
            pyproject_data = {}

        raw_members = (
            pyproject_data.get("tool", {}).get("uv", {}).get("workspace", {}).get("members", [])
        )
        if isinstance(raw_members, list) and arch_doc_path.is_file():
            arch_text = arch_doc_path.read_text(encoding="utf-8")
            for member in _expand_workspace_members(resolved_root, raw_members):
                if member not in arch_text:
                    issues.append(
                        SyncIssue(
                            check="workspace_undocumented",
                            path="docs/ARCHITECTURE.md",
                            message=(
                                f"workspace member `{member}` from pyproject.toml is not "
                                "documented in docs/ARCHITECTURE.md"
                            ),
                        )
                    )

    issues.sort()
    return issues


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify ManuSift v0.4 documentation files, ADR index, and workspace sync."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=_default_repo_root(),
        help="Repository root directory (defaults to repo root containing scripts/lint).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Emit structured JSON report to stdout.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    resolved_root = args.root.resolve()
    issues = check_docs_sync(resolved_root)

    if args.emit_json:
        payload = {
            "root": resolved_root.as_posix(),
            "ok": not issues,
            "issue_count": len(issues),
            "issues": [issue.to_dict() for issue in issues],
        }
        print(json.dumps(payload, indent=2))
    elif issues:
        for issue in issues:
            print(issue.format_line())
    else:
        print("OK: documentation, ADR index, and workspace sync verified (0 issues).")

    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
