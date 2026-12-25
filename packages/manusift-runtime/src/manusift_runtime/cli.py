"""Pure-stdlib CLI output helper for non-MCP ManuSift subcommands.

Strictly reserved for explicit CLI entrypoints (such as
``manusift-mcp replay --offline``) that are NOT running an MCP ``stdio``
JSON-RPC session. Never imported eagerly by :mod:`manusift_runtime`.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from manusift_primitives.cas import atomic_write_json
from manusift_primitives.path_utils import coerce_concrete_path


def emit_cli_json(
    payload: Mapping[str, Any],
    *,
    output_path: str | Path | None = None,
) -> None:
    """Write deterministic indented UTF-8 JSON to ``output_path`` or ``sys.stdout``."""
    data = dict(payload)
    if output_path is not None:
        resolved = coerce_concrete_path(output_path)
        if resolved is None:
            raise ValueError(f"Invalid CLI JSON output path: {output_path!r}")
        atomic_write_json(resolved, data, indent=2, sort_keys=True)
        return

    rendered = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    sys.stdout.write(rendered)  # manusift: allow-stdout
    sys.stdout.flush()


__all__ = ["emit_cli_json"]
