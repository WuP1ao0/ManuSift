"""Context-scoped configuration for ``manusift-core`` (zero global mutable singletons)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from manusift_primitives.path_utils import coerce_concrete_path

FigureMode = Literal["fast", "reproduction"]


@dataclass(frozen=True)
class CoreConfig:
    """Immutable configuration controlling deterministic ingestion and verification."""

    cache_dir: Path | None = None
    figure_mode: FigureMode = "reproduction"
    check_prompt_injection: bool = True
    max_table_rows: int = 2_000
    max_table_cols: int = 64
    max_scan_depth: int = 4
    max_scan_entries: int = 2_000

    @property
    def workspace_dir(self) -> Path:
        """Return configured cache/workspace root without ambient unsafe empty paths."""
        if self.cache_dir is not None:
            return self.cache_dir
        env_ws = os.environ.get("MANUSIFT_CACHE_DIR") or os.environ.get("MANUSIFT_WORKSPACE_DIR")
        coerced = coerce_concrete_path(env_ws)
        if coerced is not None:
            return coerced
        return Path.cwd() / ".manusift_cache"


_DEFAULT_CONFIG = CoreConfig()
_ACTIVE_CONFIG: ContextVar[CoreConfig | None] = ContextVar("manusift_core_config", default=None)


def get_settings() -> CoreConfig:
    """Return the active context-scoped :class:`CoreConfig`."""
    cfg = _ACTIVE_CONFIG.get()
    return _DEFAULT_CONFIG if cfg is None else cfg


@contextmanager
def use_config(config: CoreConfig) -> Iterator[CoreConfig]:
    """Scope a :class:`CoreConfig` for the duration of a call."""
    token = _ACTIVE_CONFIG.set(config)
    try:
        yield config
    finally:
        _ACTIVE_CONFIG.reset(token)


def resolve_cache_dir(config: CoreConfig | None = None) -> Path:
    """Return and ensure the active cache directory."""
    cfg = config or get_settings()
    base = cfg.cache_dir if cfg.cache_dir is not None else cfg.workspace_dir / "cache"
    base.mkdir(parents=True, exist_ok=True)
    return base


__all__ = [
    "CoreConfig",
    "FigureMode",
    "get_settings",
    "resolve_cache_dir",
    "use_config",
]
