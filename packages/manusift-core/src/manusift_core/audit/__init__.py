"""Layer 1 static workspace scanning and repository auditing subpackage (pure stdlib)."""

from __future__ import annotations

from .repo_auditor import audit_repository
from .workspace_scanner import WorkspaceScanResult, scan_workspace

__all__ = [
    "WorkspaceScanResult",
    "audit_repository",
    "scan_workspace",
]
