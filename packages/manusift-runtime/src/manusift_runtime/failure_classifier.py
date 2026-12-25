"""Tier-0 #2 ROI Module (M05): 14-Class Deterministic Failure Classifier & Circuit Breaker.

Deterministically classifies build/execution/verification failures into the 14
canonical failure classes (bridging to Layer 0 :class:`manusift_primitives.escalation.ErrorCode`),
extracts the innermost user-code traceback frame with bounded ±10 source context
lines, diffs consecutive runs, and trips a fail-closed ``REPEATED_FAILURE_LOOP``
circuit breaker when ``repeat_count >= 2`` without a causative config change.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from manusift_primitives.escalation import (
    ErrorCode,
    EscalationCandidate,
    EscalationCode,
    EscalationEvidence,
    EscalationItem,
    McpResponseEnvelope,
)
from manusift_primitives.path_utils import existing_dir_path, existing_file_path
from manusift_primitives.schemas import IR_SCHEMA_VERSION
from manusift_primitives.schemas import FailureDiagnosis as PrimitiveFailureDiagnosis
from pydantic import BaseModel, Field

from .state_db import StateDB


class FailureClass(str, Enum):
    """14 canonical deterministic failure classes from MCP_CONTRACT.md §5."""

    ENV_MISSING_DEP = "ENV_MISSING_DEP"
    ENV_VERSION_CONFLICT = "ENV_VERSION_CONFLICT"
    ENV_CUDA_ABI = "ENV_CUDA_ABI"
    ENV_SYS_LIB = "ENV_SYS_LIB"
    PATH_NOT_FOUND = "PATH_NOT_FOUND"
    DATA_SCHEMA_ERROR = "DATA_SCHEMA_ERROR"
    DATA_EMPTY_OR_NAN = "DATA_EMPTY_OR_NAN"
    RESOURCE_OOM_VRAM = "RESOURCE_OOM_VRAM"
    RESOURCE_OOM_RAM = "RESOURCE_OOM_RAM"
    EXEC_TIMEOUT = "EXEC_TIMEOUT"
    SYNTAX_OR_API_ERROR = "SYNTAX_OR_API_ERROR"
    NUMERICAL_DIVERGENCE = "NUMERICAL_DIVERGENCE"
    OUTPUT_MISSING = "OUTPUT_MISSING"
    METRIC_MISMATCH = "METRIC_MISMATCH"


FAILURE_CLASS_TO_ERROR_CODE: dict[FailureClass, ErrorCode] = {
    FailureClass.ENV_MISSING_DEP: ErrorCode.MISSING_DEPENDENCY,
    FailureClass.ENV_VERSION_CONFLICT: ErrorCode.VERSION_CONFLICT,
    FailureClass.ENV_CUDA_ABI: ErrorCode.CUDA_ABI_MISMATCH,
    FailureClass.ENV_SYS_LIB: ErrorCode.MISSING_DEPENDENCY,
    FailureClass.PATH_NOT_FOUND: ErrorCode.MISSING_FILE_OR_DATA,
    FailureClass.DATA_SCHEMA_ERROR: ErrorCode.SCHEMA_OR_SHAPE_MISMATCH,
    FailureClass.DATA_EMPTY_OR_NAN: ErrorCode.SCHEMA_OR_SHAPE_MISMATCH,
    FailureClass.RESOURCE_OOM_VRAM: ErrorCode.OOM_GPU,
    FailureClass.RESOURCE_OOM_RAM: ErrorCode.OOM_HOST,
    FailureClass.EXEC_TIMEOUT: ErrorCode.TIMEOUT_EXCEEDED,
    FailureClass.SYNTAX_OR_API_ERROR: ErrorCode.SYNTAX_OR_IMPORT_ERROR,
    FailureClass.NUMERICAL_DIVERGENCE: ErrorCode.NUMERICAL_INSTABILITY,
    FailureClass.OUTPUT_MISSING: ErrorCode.MISSING_FILE_OR_DATA,
    FailureClass.METRIC_MISMATCH: ErrorCode.NONZERO_EXIT_UNKNOWN,
}

_CLASS_ESCALATION_HINT: dict[FailureClass, EscalationCode | None] = {
    FailureClass.ENV_VERSION_CONFLICT: EscalationCode.UNSATISFIABLE_CONSTRAINTS,
    FailureClass.ENV_CUDA_ABI: EscalationCode.HARDWARE_OR_ABI_INCOMPATIBLE,
    FailureClass.PATH_NOT_FOUND: EscalationCode.UNRESOLVED_DATA_PATH,
    FailureClass.DATA_SCHEMA_ERROR: EscalationCode.SCHEMA_DRIFT,
    FailureClass.RESOURCE_OOM_VRAM: EscalationCode.COMPUTE_BUDGET_EXCEEDED,
    FailureClass.RESOURCE_OOM_RAM: EscalationCode.COMPUTE_BUDGET_EXCEEDED,
    FailureClass.EXEC_TIMEOUT: EscalationCode.COMPUTE_BUDGET_EXCEEDED,
    FailureClass.METRIC_MISMATCH: EscalationCode.BORDERLINE_VARIANCE_DRIFT,
}

_CLASS_REMEDIATION: dict[FailureClass, tuple[str, ...]] = {
    FailureClass.ENV_MISSING_DEP: (
        "Add the missing package or CLI binary to the environment specification.",
        "Re-run static repo_audit to capture undeclared imports.",
    ),
    FailureClass.ENV_VERSION_CONFLICT: (
        "Inspect solver conflict edges and pin compatible publication-date versions.",
        "Escalate constraint override if upstream dependency drifted post-publication.",
    ),
    FailureClass.ENV_CUDA_ABI: (
        "Align PyTorch/CUDA wheel build with host NVIDIA driver capability or fall back to CPU.",
        "Verify CUDA toolkit, cuDNN, and wheel ABI compatibility.",
    ),
    FailureClass.ENV_SYS_LIB: (
        "Install the missing OS shared library or native C/Fortran toolchain in the build image.",
    ),
    FailureClass.PATH_NOT_FOUND: (
        "Replace hardcoded author paths or setwd() with mounted CAS/dataset paths.",
        "Verify expected dataset files are staged before execution.",
    ),
    FailureClass.DATA_SCHEMA_ERROR: (
        "Inspect dataset headers, delimiter, tensor shapes, and dtypes against code expectations.",
    ),
    FailureClass.DATA_EMPTY_OR_NAN: (
        "Verify input split is non-empty and clean/impute missing NaN records before training.",
    ),
    FailureClass.RESOURCE_OOM_VRAM: (
        "Reduce batch size, enable gradient accumulation/checkpointing, or request larger VRAM.",
    ),
    FailureClass.RESOURCE_OOM_RAM: (
        "Reduce data-loader worker count or memory-map large arrays to stay under host RAM cap.",
    ),
    FailureClass.EXEC_TIMEOUT: (
        "Check for deadlocks/stalls in log tail or downscale iterations to a smoke profile.",
    ),
    FailureClass.SYNTAX_OR_API_ERROR: (
        "Patch deprecated library API usage or match the target Python/R language version.",
    ),
    FailureClass.NUMERICAL_DIVERGENCE: (
        "Inspect learning rate, precision (fp16/bf16 vs fp32), gradient clipping, and conditioning.",
    ),
    FailureClass.OUTPUT_MISSING: (
        "Verify entrypoint output directory flags and ensure evaluation/export step ran.",
    ),
    FailureClass.METRIC_MISMATCH: (
        "Audit seeds, data splits, preprocessing, and tolerance bounds against paper table targets.",
    ),
}

_CLASS_RETRYABLE: dict[FailureClass, bool] = {
    FailureClass.ENV_MISSING_DEP: True,
    FailureClass.ENV_VERSION_CONFLICT: True,
    FailureClass.ENV_CUDA_ABI: False,
    FailureClass.ENV_SYS_LIB: True,
    FailureClass.PATH_NOT_FOUND: True,
    FailureClass.DATA_SCHEMA_ERROR: True,
    FailureClass.DATA_EMPTY_OR_NAN: True,
    FailureClass.RESOURCE_OOM_VRAM: True,
    FailureClass.RESOURCE_OOM_RAM: True,
    FailureClass.EXEC_TIMEOUT: True,
    FailureClass.SYNTAX_OR_API_ERROR: True,
    FailureClass.NUMERICAL_DIVERGENCE: True,
    FailureClass.OUTPUT_MISSING: True,
    FailureClass.METRIC_MISMATCH: False,
}

# Precedence-ordered deterministic rules across all 14 canonical classes.
_CLASSIFICATION_RULES: tuple[tuple[FailureClass, tuple[re.Pattern[str], ...]], ...] = (
    (
        FailureClass.EXEC_TIMEOUT,
        (
            re.compile(r"\bEXEC_TIMEOUT\b", re.IGNORECASE),
            re.compile(r"\bTimeoutExpired\b|\bTimeoutError\b", re.IGNORECASE),
            re.compile(
                r"\b(?:wall[- ]clock\s+timeout|idle[- ]output\s+timeout|stall\s+watchdog|"
                r"command\s+timed\s+out|execution\s+timed\s+out|timed\s+out\s+after)\b",
                re.IGNORECASE,
            ),
        ),
    ),
    (
        FailureClass.RESOURCE_OOM_VRAM,
        (
            re.compile(
                r"\btorch\.cuda\.OutOfMemoryError\b|\bOutOfMemoryError\b.*\bCUDA\b", re.IGNORECASE
            ),
            re.compile(r"\bCUDA\s+out\s+of\s+memory\b", re.IGNORECASE),
            re.compile(r"\b(?:CUDNN|CUBLAS)_STATUS_ALLOC_FAILED\b", re.IGNORECASE),
            re.compile(
                r"\b(?:GPU|CUDA|XLA|HIP)\b.*\b(?:RESOURCE_EXHAUSTED|out of memory)\b", re.IGNORECASE
            ),
            re.compile(r"\bRESOURCE_EXHAUSTED\b.*\b(?:GPU|VRAM|allocator)\b", re.IGNORECASE),
        ),
    ),
    (
        FailureClass.RESOURCE_OOM_RAM,
        (
            re.compile(r"\b(?:MemoryError|ArrayMemoryError|std::bad_alloc)\b"),
            re.compile(
                r"\b(?:Cannot allocate memory|OOMKilled|oom_kill|out of host memory)\b",
                re.IGNORECASE,
            ),
            re.compile(r"\bcgroup\b.*\boom\b", re.IGNORECASE),
        ),
    ),
    (
        FailureClass.ENV_CUDA_ABI,
        (
            re.compile(r"\bCUDA driver version is insufficient\b", re.IGNORECASE),
            re.compile(r"\bundefined symbol:\s*_ZN", re.IGNORECASE),
            re.compile(
                r"\bno kernel image is available for execution on the device\b", re.IGNORECASE
            ),
            re.compile(r"\bCUDA capability sm_\d+\b", re.IGNORECASE),
            re.compile(
                r"\b(?:cuDNN|nvcc|CUDA|libcudart)\b.*\b(?:ABI|version|mismatch|incompatible)\b",
                re.IGNORECASE,
            ),
            re.compile(r"\blibcudart\.so[\d.]*\b.*cannot open shared object", re.IGNORECASE),
        ),
    ),
    (
        FailureClass.ENV_SYS_LIB,
        (
            re.compile(r"cannot open shared object file", re.IGNORECASE),
            re.compile(r"\bDLL load failed\b", re.IGNORECASE),
            re.compile(
                r"\berror:\s*command\s+['\"](?:gcc|g\+\+|clang|gfortran|cl\.exe)['\"]\s+failed",
                re.IGNORECASE,
            ),
            re.compile(r"\bfatal error:\s*[^\n]+\.h:\s*No such file or directory\b", re.IGNORECASE),
            re.compile(
                r"\b(?:libxml2|libffi|libhdf5|libgomp|libGL|libstdc\+\+)\b.*\b(?:not found|missing)\b",
                re.IGNORECASE,
            ),
        ),
    ),
    (
        FailureClass.ENV_VERSION_CONFLICT,
        (
            re.compile(
                r"\b(?:ResolutionImpossible|UnsatisfiableError|ContextualVersionConflict|DependencyConflict)\b"
            ),
            re.compile(r"\bNo matching distribution found for\b", re.IGNORECASE),
            re.compile(r"\bpip's dependency resolver\b|\bversion conflict\b", re.IGNORECASE),
            re.compile(
                r"\b(?:unsatisfiable|conflicting)\s+(?:requirements|dependencies|constraints)\b",
                re.IGNORECASE,
            ),
            re.compile(r"\brequires\s+[A-Za-z0-9_.-]+[<>=!~]+.*,\s*but you have\b", re.IGNORECASE),
        ),
    ),
    (
        FailureClass.ENV_MISSING_DEP,
        (
            re.compile(r"\bModuleNotFoundError\b"),
            re.compile(r"\bImportError:\s*No module named\b", re.IGNORECASE),
            re.compile(r"\bthere is no package called\b", re.IGNORECASE),
            re.compile(r"\bPackage\s+[A-Za-z0-9_.-]+\s+not found in current path\b", re.IGNORECASE),
            re.compile(r":\s*command not found\b", re.IGNORECASE),
            re.compile(r"is not recognized as an internal or external command", re.IGNORECASE),
        ),
    ),
    (
        FailureClass.METRIC_MISMATCH,
        (
            re.compile(r"\bMETRIC_MISMATCH\b", re.IGNORECASE),
            re.compile(
                r"\b(?:metric\s+mismatch|discrepant\s+beyond|tolerance\s+exceeded|exceeds\s+tolerance)\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"\breproduced\s+(?:value|metric)\b.*\bdiffers?\s+from\s+(?:paper|reported|expected)\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"\bAssertionError:.*\b(?:accuracy|acc|f1|rmse|loss|auc|metric|ranking)\b.*\b(?:expected|target|reported)\b",
                re.IGNORECASE,
            ),
        ),
    ),
    (
        FailureClass.OUTPUT_MISSING,
        (
            re.compile(r"\bOUTPUT_MISSING\b", re.IGNORECASE),
            re.compile(
                r"\b(?:expected\s+output\s+(?:artifact|file)|output\s+(?:file|artifact)s?\s+(?:missing|not\s+written|not\s+produced)|"
                r"missing\s+expected\s+output)\b",
                re.IGNORECASE,
            ),
        ),
    ),
    (
        FailureClass.NUMERICAL_DIVERGENCE,
        (
            re.compile(
                r"\b(?:train_loss|val_loss|loss|grad|gradient)\s*[:=]\s*[-+]?(?:nan|inf|infinity)\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"\bLinAlgError:\s*(?:Singular matrix|Matrix is singular|Eigenvalues did not converge)\b",
                re.IGNORECASE,
            ),
            re.compile(r"\bFloatingPointError\b|\bNumerical\s+divergence\b", re.IGNORECASE),
            re.compile(
                r"\b(?:failed to converge|did not converge|non-convergence|diverged to nan|exploded to nan)\b",
                re.IGNORECASE,
            ),
        ),
    ),
    (
        FailureClass.DATA_EMPTY_OR_NAN,
        (
            re.compile(r"\bEmptyDataError\b"),
            re.compile(r"\bzero-size array\b|\b0 samples\b|\bn_samples\s*=\s*0\b", re.IGNORECASE),
            re.compile(
                r"\b(?:empty dataset|empty split|empty batch|zero-row input)\b", re.IGNORECASE
            ),
            re.compile(
                r"\b(?:Input contains NaN|all-NaN|contains only NaN|NaN in input)\b", re.IGNORECASE
            ),
            re.compile(r"\bZeroDivisionError\b", re.IGNORECASE),
        ),
    ),
    (
        FailureClass.DATA_SCHEMA_ERROR,
        (
            re.compile(
                r"\b(?:ParserError|ArrowInvalid|ParquetException|SchemaError|JSONDecodeError)\b"
            ),
            re.compile(r"\bKeyError:\s*['\"][^'\"]+['\"]"),
            re.compile(
                r"\b(?:shape mismatch|dtype mismatch|size mismatch|shapes cannot be multiplied)\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"\bcould not convert string to float\b|\bExpected \d+ fields in line\b",
                re.IGNORECASE,
            ),
            re.compile(
                r"\bValueError:.*\b(?:shape|dtype|columns|dimension|broadcast)\b", re.IGNORECASE
            ),
        ),
    ),
    (
        FailureClass.PATH_NOT_FOUND,
        (
            re.compile(r"\bFileNotFoundError\b|\bIsADirectoryError\b|\bNotADirectoryError\b"),
            re.compile(r"\bENOENT\b|\bNo such file or directory\b", re.IGNORECASE),
            re.compile(r"\bcannot change working directory\b|\bsetwd\(", re.IGNORECASE),
            re.compile(r"The system cannot find the (?:file|path) specified", re.IGNORECASE),
        ),
    ),
    (
        FailureClass.SYNTAX_OR_API_ERROR,
        (
            re.compile(
                r"\b(?:SyntaxError|IndentationError|TabError|AttributeError|TypeError|NameError)\b"
            ),
            re.compile(r"\bImportError:\s*cannot import name\b", re.IGNORECASE),
            re.compile(
                r"\bhas no attribute\b|\bunexpected keyword argument\b|\bweights_only\b",
                re.IGNORECASE,
            ),
        ),
    ),
)

_PY_FRAME_RE = re.compile(
    r'^\s*File "(?P<path>[^"]+)", line (?P<line>\d+)(?:, in (?P<func>[^\r\n]+))?\s*$'
)
_GENERIC_FRAME_RE = re.compile(
    r"^\s*(?P<path>(?:[A-Za-z]:[\\/]|/)?[^:\s]+\.(?:py|r|R|jl|sh|c|cpp|cc|h)):(?P<line>\d+)(?::\d+)?:"
)
_EXC_LINE_RE = re.compile(
    r"^\s*(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning)\b.*|"
    r"(?:ERROR|FATAL|CRITICAL)\s*:.*|Killed\s*)$"
)
_NOISE_PATH_MARKERS: tuple[str, ...] = (
    "/site-packages/",
    "/dist-packages/",
    "/.venv/",
    "/venv/",
    "/lib/python",
    "/lib64/python",
    "/conda/",
    "/miniconda",
    "/anaconda",
    "/python3",
    "/importlib/",
)
_HEX_RE = re.compile(r"0x[0-9a-fA-F]+")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_TS_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b")
_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")


class TracebackFrame(BaseModel):
    """Parsed stack frame with optional ±10 source context lines."""

    file_path: str
    line_number: int
    function: str = ""
    code_line: str = ""
    is_user_code: bool = True
    context_lines: list[dict[str, Any]] = Field(default_factory=list)


class FailureDiagnosis(BaseModel):
    """Deterministic structured diagnosis of a failed execution or verification."""

    failure_class: FailureClass
    error_code: ErrorCode
    error_signature: str
    summary: str
    exit_code: int = 1
    root_cause_line: str = ""
    top_user_frame: TracebackFrame | None = None
    all_frames: list[TracebackFrame] = Field(default_factory=list)
    evidence_lines: list[str] = Field(default_factory=list)
    remediation_steps: list[str] = Field(default_factory=list)
    retryable: bool = True
    escalate_code: EscalationCode | None = None
    ir_schema_version: str = IR_SCHEMA_VERSION

    def to_primitive(self) -> PrimitiveFailureDiagnosis:
        """Convert to Layer 0 ``manusift_primitives.schemas.FailureDiagnosis``."""
        return PrimitiveFailureDiagnosis(
            error_code=self.error_code,
            summary=self.summary,
            exit_code=self.exit_code,
            root_cause_line=self.root_cause_line,
            evidence_lines=tuple(self.evidence_lines),
            remediation_steps=tuple(self.remediation_steps),
            retryable=self.retryable,
            escalate_code=self.escalate_code,
            ir_schema_version=self.ir_schema_version,
        )


class CircuitBreakerDecision(BaseModel):
    """Fail-closed circuit-breaker evaluation result (``never_guessed=True``)."""

    tripped: bool
    bundle_id: str
    error_signature: str
    failure_class: FailureClass
    repeat_count: int
    causative_change_detected: bool = False
    never_guessed: Literal[True] = True
    escalation_dict: dict[str, Any] | None = None
    diff_from_previous: dict[str, Any] = Field(default_factory=dict)
    next_override_param: dict[str, Any] | None = None

    def escalation_item(self) -> EscalationItem | None:
        if self.escalation_dict is None:
            return None
        return EscalationItem.from_dict(self.escalation_dict)

    def to_envelope(self) -> McpResponseEnvelope:
        item = self.escalation_item()
        if self.tripped and item is not None:
            return McpResponseEnvelope.blocked(
                summary=(
                    f"Retry circuit breaker tripped after {self.repeat_count} identical "
                    f"{self.failure_class.value} failures; pivot required."
                ),
                error_code=FAILURE_CLASS_TO_ERROR_CODE[self.failure_class],
                escalations=(item,),
                data={
                    "bundle_id": self.bundle_id,
                    "error_signature": self.error_signature,
                    "failure_class": self.failure_class.value,
                    "repeat_count": self.repeat_count,
                    "diff_from_previous": self.diff_from_previous,
                    "next_override_param": self.next_override_param,
                },
            )
        return McpResponseEnvelope.success(
            summary=f"Circuit breaker clear (repeat_count={self.repeat_count}).",
            data={
                "bundle_id": self.bundle_id,
                "error_signature": self.error_signature,
                "repeat_count": self.repeat_count,
            },
        )


def _is_user_code_path(raw_path: str, repo_root: Path | None) -> bool:
    stripped = raw_path.strip()
    if not stripped or stripped.startswith("<"):
        return False
    norm = stripped.replace("\\", "/").lower()
    if repo_root is not None:
        resolved_file = _resolve_frame_file(stripped, repo_root)
        if resolved_file is not None:
            try:
                resolved_file.resolve().relative_to(repo_root.resolve())
                return not any(marker in norm for marker in _NOISE_PATH_MARKERS)
            except ValueError:
                pass
    if any(marker in norm for marker in _NOISE_PATH_MARKERS):
        return False
    return not ("/lib/" in norm and norm.endswith(".py") and ("python" in norm or "stdlib" in norm))


def _resolve_frame_file(raw_path: str, repo_root: Path | None) -> Path | None:
    direct = existing_file_path(raw_path)
    if direct is not None:
        return direct
    if repo_root is not None:
        cleaned = raw_path.strip().lstrip("/\\")
        if cleaned:
            joined = existing_file_path(repo_root / cleaned)
            if joined is not None:
                return joined
    return None


def _read_context_lines(
    file_path: Path,
    target_line: int,
    *,
    radius: int = 10,
) -> list[dict[str, Any]]:
    try:
        content = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    lines = content.splitlines()
    if not lines or target_line < 1:
        return []
    start = max(1, target_line - radius)
    end = min(len(lines), target_line + radius)
    return [
        {
            "line": lineno,
            "text": lines[lineno - 1],
            "is_target": lineno == target_line,
        }
        for lineno in range(start, end + 1)
    ]


def extract_traceback_frames(
    combined_text: str,
    *,
    repo_root: str | os.PathLike[str] | None = None,
    context_radius: int = 10,
) -> tuple[list[TracebackFrame], TracebackFrame | None]:
    """Parse traceback frames and identify the innermost user-code frame."""
    resolved_root = existing_dir_path(repo_root) if repo_root is not None else None
    lines = combined_text.replace("\r\n", "\n").split("\n")
    frames: list[TracebackFrame] = []

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        m_py = _PY_FRAME_RE.match(line)
        if m_py is not None:
            fpath = m_py.group("path").strip()
            lineno = int(m_py.group("line"))
            func = (m_py.group("func") or "").strip()
            code_line = ""
            if idx + 1 < len(lines):
                nxt = lines[idx + 1]
                if nxt.startswith("    ") and not _PY_FRAME_RE.match(nxt):
                    code_line = nxt.strip()
            is_user = _is_user_code_path(fpath, resolved_root)
            frames.append(
                TracebackFrame(
                    file_path=fpath,
                    line_number=lineno,
                    function=func,
                    code_line=code_line,
                    is_user_code=is_user,
                )
            )
            idx += 1
            continue

        m_gen = _GENERIC_FRAME_RE.match(line)
        if m_gen is not None:
            fpath = m_gen.group("path").strip()
            lineno = int(m_gen.group("line"))
            is_user = _is_user_code_path(fpath, resolved_root)
            frames.append(
                TracebackFrame(
                    file_path=fpath,
                    line_number=lineno,
                    function="",
                    code_line=line.strip(),
                    is_user_code=is_user,
                )
            )
        idx += 1

    user_frames = [f for f in frames if f.is_user_code]
    top_user: TracebackFrame | None = user_frames[-1] if user_frames else None

    if top_user is not None:
        real_file = _resolve_frame_file(top_user.file_path, resolved_root)
        if real_file is not None:
            ctx = _read_context_lines(real_file, top_user.line_number, radius=context_radius)
            top_user = top_user.model_copy(update={"context_lines": ctx})

    return frames, top_user


def _find_root_cause_line(lines: Sequence[str], failure_class: FailureClass) -> str:
    for line in reversed(lines):
        stripped = line.strip()
        if stripped and _EXC_LINE_RE.match(stripped):
            return stripped
    for fclass, patterns in _CLASSIFICATION_RULES:
        if fclass == failure_class:
            for line in reversed(lines):
                stripped = line.strip()
                if stripped and any(p.search(stripped) for p in patterns):
                    return stripped
            break
    for line in reversed(lines):
        stripped = line.strip()
        if stripped:
            return stripped
    return f"{failure_class.value} (empty output)"


def _normalize_signature_message(text: str) -> str:
    cleaned = _TS_RE.sub("<TS>", text.strip())
    cleaned = _UUID_RE.sub("<UUID>", cleaned)
    cleaned = _HEX_RE.sub("<HEX>", cleaned)
    cleaned = _NUM_RE.sub("<N>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).lower()
    return cleaned[:240]


def compute_error_signature(
    failure_class: FailureClass,
    top_user_frame: TracebackFrame | None,
    root_cause_line: str,
    *,
    repo_root: Path | None = None,
) -> str:
    """Compute deterministic 64-hex SHA-256 signature for deduplicating identical failures."""
    if top_user_frame is not None:
        raw_p = top_user_frame.file_path.replace("\\", "/")
        if repo_root is not None:
            real_f = _resolve_frame_file(top_user_frame.file_path, repo_root)
            if real_f is not None:
                try:
                    raw_p = real_f.resolve().relative_to(repo_root.resolve()).as_posix()
                except ValueError:
                    raw_p = real_f.name
        else:
            raw_p = raw_p.rsplit("/", 1)[-1]
        frame_key = f"{raw_p}:{top_user_frame.line_number}:{top_user_frame.function}"
    else:
        frame_key = "no_user_frame"

    norm_msg = _normalize_signature_message(root_cause_line)
    material = f"{failure_class.value}|{frame_key}|{norm_msg}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _detect_failure_class(combined: str, exit_code: int) -> FailureClass:
    for fclass, patterns in _CLASSIFICATION_RULES:
        if any(p.search(combined) for p in patterns):
            return fclass

    if exit_code == 124:
        return FailureClass.EXEC_TIMEOUT
    if exit_code == 127:
        return FailureClass.ENV_MISSING_DEP
    if exit_code == 137 or (exit_code == -9 and "killed" in combined.lower()):
        return FailureClass.RESOURCE_OOM_RAM
    if exit_code == 0:
        return FailureClass.OUTPUT_MISSING
    return FailureClass.SYNTAX_OR_API_ERROR


def classify_failure(
    stderr_text: str,
    stdout_text: str = "",
    exit_code: int = 1,
    repo_root: str | os.PathLike[str] | None = None,
) -> FailureDiagnosis:
    """Deterministically classify execution/verification failure into 1 of 14 canonical classes."""
    combined_parts = [p for p in (stderr_text.strip(), stdout_text.strip()) if p]
    combined = "\n".join(combined_parts)
    lines = combined.replace("\r\n", "\n").split("\n") if combined else []

    fclass = _detect_failure_class(combined, int(exit_code))
    error_code = FAILURE_CLASS_TO_ERROR_CODE[fclass]
    resolved_root = existing_dir_path(repo_root) if repo_root is not None else None

    frames, top_user = extract_traceback_frames(combined, repo_root=resolved_root)
    root_line = _find_root_cause_line(lines, fclass)
    sig = compute_error_signature(fclass, top_user, root_line, repo_root=resolved_root)

    evidence: list[str] = []
    if top_user is not None:
        loc = f"{top_user.file_path}:{top_user.line_number}"
        if top_user.function:
            loc += f" in {top_user.function}"
        evidence.append(loc)
    if root_line and root_line not in evidence:
        evidence.append(root_line[:300])
    for ln in reversed(lines):
        s = ln.strip()
        if s and s not in evidence and len(evidence) < 5:
            evidence.append(s[:300])

    frame_note = f" at {top_user.file_path}:{top_user.line_number}" if top_user is not None else ""
    summary = f"[{fclass.value}] exit={exit_code}{frame_note}: {root_line[:180]}"

    return FailureDiagnosis(
        failure_class=fclass,
        error_code=error_code,
        error_signature=sig,
        summary=summary,
        exit_code=int(exit_code),
        root_cause_line=root_line,
        top_user_frame=top_user,
        all_frames=frames,
        evidence_lines=evidence,
        remediation_steps=list(_CLASS_REMEDIATION[fclass]),
        retryable=_CLASS_RETRYABLE[fclass],
        escalate_code=_CLASS_ESCALATION_HINT.get(fclass),
    )


def diff_runs(run_a: Mapping[str, Any], run_b: Mapping[str, Any]) -> dict[str, Any]:
    """Deterministic diff across command, env/lockfile, code_hash, exit_code, error, and metrics."""
    changed_fields: list[str] = []

    def _compare(key: str, val_a: Any, val_b: Any) -> dict[str, Any]:
        changed = val_a != val_b
        if changed:
            changed_fields.append(key)
        return {"before": val_a, "after": val_b, "changed": changed}

    cmd_a = run_a.get("command")
    cmd_b = run_b.get("command")
    env_a = run_a.get("env_digest") or run_a.get("lockfile") or run_a.get("env")
    env_b = run_b.get("env_digest") or run_b.get("lockfile") or run_b.get("env")
    code_a = run_a.get("code_hash")
    code_b = run_b.get("code_hash")
    params_a = run_a.get("param_overrides") or {}
    params_b = run_b.get("param_overrides") or {}
    exit_a = run_a.get("exit_code")
    exit_b = run_b.get("exit_code")
    err_a = run_a.get("error_class") or run_a.get("failure_class")
    err_b = run_b.get("error_class") or run_b.get("failure_class")
    sig_a = run_a.get("error_signature")
    sig_b = run_b.get("error_signature")

    command_diff = _compare("command", cmd_a, cmd_b)
    env_diff = _compare("env", env_a, env_b)
    code_diff = _compare("code_hash", code_a, code_b)
    params_diff = _compare("param_overrides", params_a, params_b)
    exit_diff = _compare("exit_code", exit_a, exit_b)
    error_class_diff = _compare("error_class", err_a, err_b)
    error_sig_diff = _compare("error_signature", sig_a, sig_b)

    metrics_a = dict(run_a.get("metrics") or {})
    metrics_b = dict(run_b.get("metrics") or {})
    metric_keys = sorted(set(metrics_a) | set(metrics_b))
    metrics_diff: dict[str, Any] = {}
    for mk in metric_keys:
        va = metrics_a.get(mk)
        vb = metrics_b.get(mk)
        delta: float | None = None
        if (
            isinstance(va, (int, float))
            and isinstance(vb, (int, float))
            and not isinstance(va, bool)
            and not isinstance(vb, bool)
        ):
            delta = round(float(vb) - float(va), 8)
        m_changed = va != vb
        if m_changed:
            changed_fields.append(f"metrics.{mk}")
        metrics_diff[mk] = {
            "before": va,
            "after": vb,
            "delta": delta,
            "changed": m_changed,
        }

    causative_change = any(d["changed"] for d in (command_diff, env_diff, code_diff, params_diff))

    return {
        "causative_change_detected": causative_change,
        "changed_fields": changed_fields,
        "command": command_diff,
        "env": env_diff,
        "code_hash": code_diff,
        "param_overrides": params_diff,
        "exit_code": exit_diff,
        "error_class": error_class_diff,
        "error_signature": error_sig_diff,
        "metrics": metrics_diff,
    }


def _config_fingerprint(
    command: Any,
    env_digest: str | None,
    code_hash: str | None,
    param_overrides: Mapping[str, Any] | None,
) -> str:
    canonical = json.dumps(
        {
            "command": command,
            "env_digest": env_digest,
            "code_hash": code_hash,
            "param_overrides": dict(param_overrides or {}),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class RetryCircuitBreaker:
    """Trips ``REPEATED_FAILURE_LOOP`` when identical failures repeat ``>= 2`` without change."""

    def __init__(
        self,
        *,
        state_db: StateDB | None = None,
        repeat_threshold: int = 2,
    ) -> None:
        if repeat_threshold < 2:
            raise ValueError(f"repeat_threshold must be >= 2, got {repeat_threshold}")
        self.state_db = state_db
        self.repeat_threshold = repeat_threshold
        self._history: dict[tuple[str, str], list[dict[str, Any]]] = {}

    def _prior_entries(self, bundle_id: str, error_signature: str) -> list[dict[str, Any]]:
        if self.state_db is not None:
            runs = self.state_db.list_runs(
                bundle_id=bundle_id,
                error_signature=error_signature,
                limit=50,
            )
            # list_runs returns newest-first; reverse to chronological order
            entries: list[dict[str, Any]] = []
            for r in reversed(runs):
                tel = r.get("telemetry") or {}
                entries.append(
                    {
                        "run_id": r["run_id"],
                        "command": r["command"],
                        "env_digest": tel.get("env_digest"),
                        "code_hash": tel.get("code_hash"),
                        "param_overrides": tel.get("param_overrides") or {},
                        "config_fingerprint": tel.get("config_fingerprint"),
                        "exit_code": r["exit_code"],
                        "error_class": r["error_class"],
                        "error_signature": r["error_signature"],
                        "metrics": tel.get("metrics") or {},
                    }
                )
            return entries
        return list(self._history.get((bundle_id, error_signature), ()))

    def record_and_check(
        self,
        bundle_id: str,
        diagnosis: FailureDiagnosis,
        *,
        command: Any = None,
        env_digest: str | None = None,
        code_hash: str | None = None,
        param_overrides: Mapping[str, Any] | None = None,
        metrics: Mapping[str, Any] | None = None,
        run_id: str | None = None,
        log_handle: str | None = None,
    ) -> CircuitBreakerDecision:
        """Record a failure attempt and evaluate whether the loop breaker must trip."""
        sig = diagnosis.error_signature
        prior = self._prior_entries(bundle_id, sig)
        cfg_fp = _config_fingerprint(command, env_digest, code_hash, param_overrides)
        eff_run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"

        current_entry: dict[str, Any] = {
            "run_id": eff_run_id,
            "command": command,
            "env_digest": env_digest,
            "code_hash": code_hash,
            "param_overrides": dict(param_overrides or {}),
            "config_fingerprint": cfg_fp,
            "exit_code": diagnosis.exit_code,
            "error_class": diagnosis.failure_class.value,
            "error_signature": sig,
            "metrics": dict(metrics or {}),
        }

        diff: dict[str, Any] = {}
        causative_change = False
        unchanged_streak = 1

        if prior:
            prev = prior[-1]
            diff = diff_runs(prev, current_entry)
            causative_change = bool(diff["causative_change_detected"])
            if not causative_change:
                # Count trailing streak with identical config fingerprint
                for entry in reversed(prior):
                    if entry.get("config_fingerprint") == cfg_fp:
                        unchanged_streak += 1
                    else:
                        break

        if self.state_db is not None:
            self.state_db.record_run(
                run_id=eff_run_id,
                bundle_id=bundle_id,
                command=command if command is not None else [],
                exit_code=diagnosis.exit_code,
                error_class=diagnosis.failure_class.value,
                error_signature=sig,
                telemetry={
                    "env_digest": env_digest,
                    "code_hash": code_hash,
                    "param_overrides": dict(param_overrides or {}),
                    "config_fingerprint": cfg_fp,
                    "metrics": dict(metrics or {}),
                },
                log_handle=log_handle,
            )
        else:
            self._history.setdefault((bundle_id, sig), []).append(current_entry)

        tripped = (not causative_change) and (unchanged_streak >= self.repeat_threshold)
        escalation_dict: dict[str, Any] | None = None
        next_override: dict[str, Any] | None = None

        if tripped:
            evidence_items: list[EscalationEvidence] = [
                EscalationEvidence(
                    source=f"run:{eff_run_id}",
                    excerpt=diagnosis.root_cause_line[:240] or diagnosis.summary[:240],
                    line=(
                        diagnosis.top_user_frame.line_number
                        if diagnosis.top_user_frame is not None
                        else None
                    ),
                    resource_uri=(
                        log_handle
                        if isinstance(log_handle, str) and log_handle.startswith("manusift://")
                        else None
                    ),
                )
            ]
            item = EscalationItem(
                code=EscalationCode.REPEATED_FAILURE_LOOP,
                gate=7,
                blocking=True,
                question=(
                    f"Failure {diagnosis.failure_class.value} (sig {sig[:12]}) repeated "
                    f"{unchanged_streak} times for bundle {bundle_id} without any causative "
                    "change in command, environment, code, or parameters. How should we pivot?"
                ),
                candidates=(
                    EscalationCandidate(
                        candidate_id="pivot_fix_root_cause",
                        label="Apply targeted fix before re-running",
                        description="; ".join(diagnosis.remediation_steps) or "Modify code/env.",
                        value={"action": "patch_and_retry"},
                    ),
                    EscalationCandidate(
                        candidate_id="downgrade_smoke_or_blocker",
                        label="Record BlockerCertificate / downgrade scope",
                        description="Halt retries and record deterministic blocker in ledger.",
                        value={"action": "record_blocker"},
                    ),
                ),
                evidence=tuple(evidence_items),
                remediation=(
                    "Do not retry the identical command/environment. Apply a causative change "
                    "(command, env_digest, code_hash, or param_overrides) or emit a blocker."
                ),
            )
            escalation_dict = item.to_dict()
            next_override = {
                "tool": "run_execute",
                "arg_patch": {
                    "param_overrides": {"<change_required>": "<new_value>"},
                    "decision_log_id": f"esc_loop_{sig[:10]}",
                },
            }

        return CircuitBreakerDecision(
            tripped=tripped,
            bundle_id=bundle_id,
            error_signature=sig,
            failure_class=diagnosis.failure_class,
            repeat_count=unchanged_streak,
            causative_change_detected=causative_change,
            never_guessed=True,
            escalation_dict=escalation_dict,
            diff_from_previous=diff,
            next_override_param=next_override,
        )

    def check(
        self,
        bundle_id: str,
        diagnosis: FailureDiagnosis,
        *,
        command: Any = None,
        env_digest: str | None = None,
        code_hash: str | None = None,
        param_overrides: Mapping[str, Any] | None = None,
        run_id: str | None = None,
        log_handle: str | None = None,
    ) -> EscalationItem | None:
        """Convenience wrapper returning the blocking ``EscalationItem`` if tripped else ``None``."""
        decision = self.record_and_check(
            bundle_id,
            diagnosis,
            command=command,
            env_digest=env_digest,
            code_hash=code_hash,
            param_overrides=param_overrides,
            run_id=run_id,
            log_handle=log_handle,
        )
        return decision.escalation_item()


class FailureClassifier:
    """Object-oriented facade over deterministic failure classification and run diffing."""

    def __init__(self, *, repo_root: str | os.PathLike[str] | None = None) -> None:
        self.repo_root = repo_root

    def classify(
        self,
        stderr_text: str,
        stdout_text: str = "",
        *,
        exit_code: int = 1,
        repo_root: str | os.PathLike[str] | None = None,
    ) -> FailureDiagnosis:
        return classify_failure(
            stderr_text,
            stdout_text=stdout_text,
            exit_code=exit_code,
            repo_root=repo_root if repo_root is not None else self.repo_root,
        )

    @staticmethod
    def diff(run_a: Mapping[str, Any], run_b: Mapping[str, Any]) -> dict[str, Any]:
        return diff_runs(run_a, run_b)


__all__ = [
    "FAILURE_CLASS_TO_ERROR_CODE",
    "CircuitBreakerDecision",
    "FailureClass",
    "FailureClassifier",
    "FailureDiagnosis",
    "RetryCircuitBreaker",
    "TracebackFrame",
    "classify_failure",
    "compute_error_signature",
    "diff_runs",
    "extract_traceback_frames",
]
