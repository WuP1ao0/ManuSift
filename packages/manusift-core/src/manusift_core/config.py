"""Explicit, scoped configuration for manusift-core (zero pydantic-settings or global singletons)."""
from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


@dataclass(frozen=True)
class CoreConfig:
    """Immutable configuration controlling deterministic forensic detectors."""

    # Paths (explicitly scoped; never ambient ./data/jobs unless passed by caller)
    cache_dir: Path | None = None
    fingerprint_index_path: Path | None = None

    # Image forensics thresholds
    image_duplicate_hamming_threshold: int = 8
    ela_quality: int = 90
    ela_std_threshold: float = 3.0
    copy_move_grid: int = 8
    copy_move_hamming_threshold: int = 6

    # Text pattern thresholds
    text_check_placeholders: bool = True
    text_check_chatbot_disclaimer: bool = True
    text_check_citation_anomaly: bool = True
    text_check_duplicate_passage: bool = True
    text_check_template_phrase: bool = True
    text_duplicate_min_tokens: int = 30
    text_duplicate_min_repeats: int = 2
    text_max_findings_per_check: int = 5

    # External network checks (strictly opt-in; offline by default in v2)
    crossref_enabled: bool = False
    crossref_email: str = ""
    openalex_enabled: bool = False
    das_resolution_enabled: bool = False

    # Calibration toggle
    finding_calibrate: bool = True

    @property
    def workspace_dir(self) -> Path:
        """Backward-compatible helper for network cache paths."""
        if self.cache_dir is not None:
            return self.cache_dir
        env_ws = os.environ.get("MANUSIFT_CACHE_DIR") or os.environ.get("MANUSIFT_WORKSPACE_DIR")
        return Path(env_ws) if env_ws else Path.cwd() / ".manusift_cache"


# Backward-compatible type alias inside core detectors
Settings = CoreConfig

_ACTIVE_CONFIG: ContextVar[CoreConfig] = ContextVar("manusift_core_config", default=CoreConfig())


def get_settings() -> CoreConfig:
    """Return the active context-scoped CoreConfig."""
    return _ACTIVE_CONFIG.get()


@contextmanager
def use_config(config: CoreConfig) -> Iterator[CoreConfig]:
    """Scope a CoreConfig for the duration of a screening or detector call."""
    token = _ACTIVE_CONFIG.set(config)
    try:
        yield config
    finally:
        _ACTIVE_CONFIG.reset(token)


def resolve_cache_dir(config: CoreConfig | None = None) -> Path:
    cfg = config or get_settings()
    base = cfg.cache_dir if cfg.cache_dir is not None else cfg.workspace_dir / "cache"
    base.mkdir(parents=True, exist_ok=True)
    return base
