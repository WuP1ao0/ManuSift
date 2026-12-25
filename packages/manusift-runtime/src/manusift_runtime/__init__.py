"""ManuSift Layer 2 control plane, zero-pickle IR store, worker pool & telemetry.

Control-plane purity guarantee: importing ``manusift_runtime`` NEVER imports
``worker_entry``, ``manusift_core``, ``pickle``, or any heavy scientific/PDF/CV
library.
"""

from __future__ import annotations

from .failure_classifier import (
    FAILURE_CLASS_TO_ERROR_CODE,
    CircuitBreakerDecision,
    FailureClass,
    FailureClassifier,
    FailureDiagnosis,
    RetryCircuitBreaker,
    TracebackFrame,
    classify_failure,
    compute_error_signature,
    diff_runs,
    extract_traceback_frames,
)
from .ir_store import IrStore
from .log_compactor import (
    LogCompactionResult,
    LogCompactor,
    compact_log,
    read_log_slice,
)
from .provenance_graph import (
    PROVENANCE_NODE_KINDS,
    PROVENANCE_RELATIONS,
    ProvenanceGraph,
)
from .state_db import StateDB, escape_fts5_query
from .worker_manager import WorkerEvent, WorkerManager, WorkerResult

__version__ = "0.4.0"

__all__ = [
    "FAILURE_CLASS_TO_ERROR_CODE",
    "PROVENANCE_NODE_KINDS",
    "PROVENANCE_RELATIONS",
    "CircuitBreakerDecision",
    "FailureClass",
    "FailureClassifier",
    "FailureDiagnosis",
    "IrStore",
    "LogCompactionResult",
    "LogCompactor",
    "ProvenanceGraph",
    "RetryCircuitBreaker",
    "StateDB",
    "TracebackFrame",
    "WorkerEvent",
    "WorkerManager",
    "WorkerResult",
    "__version__",
    "classify_failure",
    "compact_log",
    "compute_error_signature",
    "diff_runs",
    "escape_fts5_query",
    "extract_traceback_frames",
    "read_log_slice",
]
