"""ManuSift v0.4 Layer 1 deterministic extraction, auditing, and verification kernel.

STRICT LAZY-IMPORT INVARIANT (MS002):
This module MUST NOT eagerly import heavy scientific, PDF, CV, or spreadsheet
libraries at module import time. Heavy libraries are loaded lazily inside
``manusift_core.api`` and worker call sites.
"""

from __future__ import annotations

import importlib
from typing import Any

from .config import CoreConfig, get_settings, resolve_cache_dir, use_config
from .contracts import ExtractedImage, ExtractedTable, ParsedDoc, TextBlock

__version__ = "0.4.0"


def __getattr__(name: str) -> Any:
    if name == "api":
        mod = importlib.import_module("manusift_core.api")
        globals()["api"] = mod
        return mod
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "CoreConfig",
    "ExtractedImage",
    "ExtractedTable",
    "ParsedDoc",
    "TextBlock",
    "__version__",
    "api",
    "get_settings",
    "resolve_cache_dir",
    "use_config",
]
