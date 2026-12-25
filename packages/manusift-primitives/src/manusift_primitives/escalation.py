"""7-Gate Fail-Closed Escalation Contract, Error Codes, and Token-Budgeted Envelopes.

Layer 0 pure-stdlib contract enforcing:
- 14 deterministic execution failure classes plus policy/ingest error codes;
- 18 fail-closed escalation codes mapped across Gates 1..7;
- ``McpResponseEnvelope`` with hard invariant ``never_guessed: bool = True``;
- ``cap_response_payload`` enforcing strict ``<= 4096`` UTF-8 byte response budgets
  with ``truncated`` and ``_original_counts`` metadata.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

DEFAULT_MAX_RESPONSE_BYTES = 4096
ResponseStatus = Literal["ok", "needs_clarification", "blocked", "error"]


class ErrorCode(str, Enum):
    """14 deterministic reproduction failure classes plus policy/ingest error codes."""

    # 14 deterministic execution / reproduction failure classes
    OOM_GPU = "OOM_GPU"
    OOM_HOST = "OOM_HOST"
    CUDA_ABI_MISMATCH = "CUDA_ABI_MISMATCH"
    MISSING_DEPENDENCY = "MISSING_DEPENDENCY"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    SYNTAX_OR_IMPORT_ERROR = "SYNTAX_OR_IMPORT_ERROR"
    MISSING_FILE_OR_DATA = "MISSING_FILE_OR_DATA"
    SCHEMA_OR_SHAPE_MISMATCH = "SCHEMA_OR_SHAPE_MISMATCH"
    NUMERICAL_INSTABILITY = "NUMERICAL_INSTABILITY"
    TIMEOUT_EXCEEDED = "TIMEOUT_EXCEEDED"
    DISK_OR_QUOTA_EXCEEDED = "DISK_OR_QUOTA_EXCEEDED"
    PERMISSION_OR_SANDBOX_DENIED = "PERMISSION_OR_SANDBOX_DENIED"
    NETWORK_EGRESS_BLOCKED = "NETWORK_EGRESS_BLOCKED"
    NONZERO_EXIT_UNKNOWN = "NONZERO_EXIT_UNKNOWN"

    # Policy, path safety, ingest, and runtime control-plane error codes
    INVALID_PATH = "INVALID_PATH"
    PATH_TRAVERSAL_BLOCKED = "PATH_TRAVERSAL_BLOCKED"
    UNSAFE_ARCHIVE_MEMBER = "UNSAFE_ARCHIVE_MEMBER"
    INGEST_PARSE_FAILED = "INGEST_PARSE_FAILED"
    CORRUPT_ARTIFACT = "CORRUPT_ARTIFACT"
    WORKER_CRASHED = "WORKER_CRASHED"
    WORKER_TIMEOUT = "WORKER_TIMEOUT"
    POLICY_VIOLATION = "POLICY_VIOLATION"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    UNSUPPORTED_INPUT = "UNSUPPORTED_INPUT"


EXECUTION_FAILURE_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.OOM_GPU,
        ErrorCode.OOM_HOST,
        ErrorCode.CUDA_ABI_MISMATCH,
        ErrorCode.MISSING_DEPENDENCY,
        ErrorCode.VERSION_CONFLICT,
        ErrorCode.SYNTAX_OR_IMPORT_ERROR,
        ErrorCode.MISSING_FILE_OR_DATA,
        ErrorCode.SCHEMA_OR_SHAPE_MISMATCH,
        ErrorCode.NUMERICAL_INSTABILITY,
        ErrorCode.TIMEOUT_EXCEEDED,
        ErrorCode.DISK_OR_QUOTA_EXCEEDED,
        ErrorCode.PERMISSION_OR_SANDBOX_DENIED,
        ErrorCode.NETWORK_EGRESS_BLOCKED,
        ErrorCode.NONZERO_EXIT_UNKNOWN,
    }
)


class EscalationCode(str, Enum):
    """Fail-closed escalation codes across the 7 verification gates."""

    # Gate 1: Artifact & source acquisition
    AMBIGUOUS_ARTIFACT_SOURCE = "AMBIGUOUS_ARTIFACT_SOURCE"
    MULTIPLE_ARTIFACT_REVISIONS = "MULTIPLE_ARTIFACT_REVISIONS"
    EXTERNAL_DATA_BLOCKED = "EXTERNAL_DATA_BLOCKED"

    # Gate 2: Manuscript table, unit, and OCR extraction
    AMBIGUOUS_TABLE_UNIT = "AMBIGUOUS_TABLE_UNIT"
    AMBIGUOUS_UNCERTAINTY_TYPE = "AMBIGUOUS_UNCERTAINTY_TYPE"
    LOW_CONFIDENCE_OCR = "LOW_CONFIDENCE_OCR"

    # Gate 3: Method & hyperparameter specification
    CONFLICTING_HYPERPARAM_SPEC = "CONFLICTING_HYPERPARAM_SPEC"
    UNDERSPECIFIED_PARAM = "UNDERSPECIFIED_PARAM"

    # Gate 4: Repository entrypoint & environment resolution
    MULTIPLE_ENTRYPOINTS = "MULTIPLE_ENTRYPOINTS"
    UNSATISFIABLE_CONSTRAINTS = "UNSATISFIABLE_CONSTRAINTS"
    HARDWARE_OR_ABI_INCOMPATIBLE = "HARDWARE_OR_ABI_INCOMPATIBLE"

    # Gate 5: Data path, cardinality & schema verification
    UNRESOLVED_DATA_PATH = "UNRESOLVED_DATA_PATH"
    DATA_COUNT_MISMATCH = "DATA_COUNT_MISMATCH"
    SCHEMA_DRIFT = "SCHEMA_DRIFT"

    # Gate 6: Compute budget governance
    COMPUTE_BUDGET_EXCEEDED = "COMPUTE_BUDGET_EXCEEDED"

    # Gate 7: Result alignment, drift & failure loops
    AMBIGUOUS_METRIC_ALIGNMENT = "AMBIGUOUS_METRIC_ALIGNMENT"
    BORDERLINE_VARIANCE_DRIFT = "BORDERLINE_VARIANCE_DRIFT"
    REPEATED_FAILURE_LOOP = "REPEATED_FAILURE_LOOP"


ESCALATION_GATE_MAP: dict[EscalationCode, int] = {
    EscalationCode.AMBIGUOUS_ARTIFACT_SOURCE: 1,
    EscalationCode.MULTIPLE_ARTIFACT_REVISIONS: 1,
    EscalationCode.EXTERNAL_DATA_BLOCKED: 1,
    EscalationCode.AMBIGUOUS_TABLE_UNIT: 2,
    EscalationCode.AMBIGUOUS_UNCERTAINTY_TYPE: 2,
    EscalationCode.LOW_CONFIDENCE_OCR: 2,
    EscalationCode.CONFLICTING_HYPERPARAM_SPEC: 3,
    EscalationCode.UNDERSPECIFIED_PARAM: 3,
    EscalationCode.MULTIPLE_ENTRYPOINTS: 4,
    EscalationCode.UNSATISFIABLE_CONSTRAINTS: 4,
    EscalationCode.HARDWARE_OR_ABI_INCOMPATIBLE: 4,
    EscalationCode.UNRESOLVED_DATA_PATH: 5,
    EscalationCode.DATA_COUNT_MISMATCH: 5,
    EscalationCode.SCHEMA_DRIFT: 5,
    EscalationCode.COMPUTE_BUDGET_EXCEEDED: 6,
    EscalationCode.AMBIGUOUS_METRIC_ALIGNMENT: 7,
    EscalationCode.BORDERLINE_VARIANCE_DRIFT: 7,
    EscalationCode.REPEATED_FAILURE_LOOP: 7,
}


@dataclass(frozen=True)
class EscalationCandidate:
    """One explicit candidate option presented to a user without silent guessing."""

    candidate_id: str
    label: str
    description: str = ""
    value: Any = None
    confidence: float | None = None
    source_ref: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "label": self.label,
            "description": self.description,
            "value": self.value,
            "confidence": self.confidence,
            "source_ref": self.source_ref,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EscalationCandidate:
        conf = data.get("confidence")
        return cls(
            candidate_id=str(data["candidate_id"]),
            label=str(data["label"]),
            description=str(data.get("description", "")),
            value=data.get("value"),
            confidence=float(conf) if conf is not None else None,
            source_ref=str(data["source_ref"]) if data.get("source_ref") is not None else None,
        )


@dataclass(frozen=True)
class EscalationEvidence:
    """Grounded citation supporting why an escalation gate triggered."""

    source: str
    excerpt: str
    page: int | None = None
    line: int | None = None
    resource_uri: str | None = None

    def __post_init__(self) -> None:
        if self.resource_uri is not None and not self.resource_uri.startswith("manusift://"):
            raise ValueError(
                f"EscalationEvidence.resource_uri must start with 'manusift://', "
                f"got {self.resource_uri!r}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "excerpt": self.excerpt,
            "page": self.page,
            "line": self.line,
            "resource_uri": self.resource_uri,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EscalationEvidence:
        return cls(
            source=str(data["source"]),
            excerpt=str(data.get("excerpt", "")),
            page=int(data["page"]) if data.get("page") is not None else None,
            line=int(data["line"]) if data.get("line") is not None else None,
            resource_uri=(
                str(data["resource_uri"]) if data.get("resource_uri") is not None else None
            ),
        )


@dataclass(frozen=True)
class EscalationItem:
    """Single structured escalation question emitted by one of the 7 gates."""

    code: EscalationCode
    question: str
    gate: int | None = None
    blocking: bool = True
    candidates: tuple[EscalationCandidate, ...] = ()
    evidence: tuple[EscalationEvidence, ...] = ()
    recommended_default: str | None = None
    remediation: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.code, EscalationCode):
            raise TypeError(f"code must be EscalationCode, got {self.code!r}")
        if not self.question.strip():
            raise ValueError("EscalationItem.question cannot be empty")
        expected_gate = ESCALATION_GATE_MAP[self.code]
        if self.gate is None:
            object.__setattr__(self, "gate", expected_gate)
        elif self.gate != expected_gate:
            raise ValueError(
                f"EscalationCode {self.code.value} belongs to Gate {expected_gate}, "
                f"got gate={self.gate}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "gate": self.gate,
            "question": self.question,
            "blocking": self.blocking,
            "candidates": [c.to_dict() for c in self.candidates],
            "evidence": [e.to_dict() for e in self.evidence],
            "recommended_default": self.recommended_default,
            "remediation": self.remediation,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EscalationItem:
        raw_code = data["code"]
        code = raw_code if isinstance(raw_code, EscalationCode) else EscalationCode(str(raw_code))
        return cls(
            code=code,
            question=str(data["question"]),
            gate=int(data["gate"]) if data.get("gate") is not None else None,
            blocking=bool(data.get("blocking", True)),
            candidates=tuple(
                EscalationCandidate.from_dict(c) for c in (data.get("candidates") or ())
            ),
            evidence=tuple(EscalationEvidence.from_dict(e) for e in (data.get("evidence") or ())),
            recommended_default=(
                str(data["recommended_default"])
                if data.get("recommended_default") is not None
                else None
            ),
            remediation=str(data.get("remediation", "")),
        )


@dataclass(frozen=True)
class ResourceHandle:
    """Pointer to a large offloaded artifact retrievable via ``manusift://`` MCP resource."""

    uri: str
    media_type: str = "application/json"
    title: str = ""
    byte_size: int | None = None
    sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.uri, str) or not self.uri.startswith("manusift://"):
            raise ValueError(f"ResourceHandle.uri must start with 'manusift://', got {self.uri!r}")
        if "\x00" in self.uri or ".." in self.uri.split("/"):
            raise ValueError(f"Unsafe ResourceHandle.uri rejected: {self.uri!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "media_type": self.media_type,
            "title": self.title,
            "byte_size": self.byte_size,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ResourceHandle:
        return cls(
            uri=str(data["uri"]),
            media_type=str(data.get("media_type", "application/json")),
            title=str(data.get("title", "")),
            byte_size=int(data["byte_size"]) if data.get("byte_size") is not None else None,
            sha256=str(data["sha256"]) if data.get("sha256") is not None else None,
        )


@dataclass(frozen=True)
class McpResponseEnvelope:
    """Canonical token-budgeted MCP tool response envelope with ``never_guessed=True``."""

    ok: bool
    status: ResponseStatus
    summary: str
    data: dict[str, Any] = field(default_factory=dict)
    escalations: tuple[EscalationItem, ...] = ()
    error_code: ErrorCode | None = None
    resources: tuple[ResourceHandle, ...] = ()
    truncated: bool = False
    never_guessed: bool = True

    def __post_init__(self) -> None:
        if self.never_guessed is not True:
            raise ValueError(
                "McpResponseEnvelope invariant violation: never_guessed must always be True"
            )
        if self.status not in ("ok", "needs_clarification", "blocked", "error"):
            raise ValueError(f"Invalid envelope status: {self.status!r}")
        if any(item.blocking for item in self.escalations) and self.status == "ok":
            raise ValueError(
                "McpResponseEnvelope cannot report status='ok' with blocking escalations"
            )
        if self.status == "error" and self.ok:
            raise ValueError("McpResponseEnvelope cannot report ok=True when status='error'")
        if self.error_code is not None and not isinstance(self.error_code, ErrorCode):
            raise ValueError(f"error_code must be ErrorCode or None, got {self.error_code!r}")

    @classmethod
    def success(
        cls,
        summary: str,
        *,
        data: Mapping[str, Any] | None = None,
        resources: tuple[ResourceHandle, ...] = (),
        escalations: tuple[EscalationItem, ...] = (),
    ) -> McpResponseEnvelope:
        return cls(
            ok=True,
            status="ok",
            summary=summary,
            data=dict(data or {}),
            escalations=escalations,
            resources=resources,
            never_guessed=True,
        )

    @classmethod
    def clarification(
        cls,
        summary: str,
        *,
        escalations: tuple[EscalationItem, ...],
        data: Mapping[str, Any] | None = None,
        resources: tuple[ResourceHandle, ...] = (),
    ) -> McpResponseEnvelope:
        return cls(
            ok=True,
            status="needs_clarification",
            summary=summary,
            data=dict(data or {}),
            escalations=escalations,
            resources=resources,
            never_guessed=True,
        )

    @classmethod
    def blocked(
        cls,
        summary: str,
        *,
        error_code: ErrorCode | None = None,
        escalations: tuple[EscalationItem, ...] = (),
        data: Mapping[str, Any] | None = None,
        resources: tuple[ResourceHandle, ...] = (),
    ) -> McpResponseEnvelope:
        return cls(
            ok=False,
            status="blocked",
            summary=summary,
            data=dict(data or {}),
            escalations=escalations,
            error_code=error_code,
            resources=resources,
            never_guessed=True,
        )

    @classmethod
    def failure(
        cls,
        summary: str,
        *,
        error_code: ErrorCode,
        data: Mapping[str, Any] | None = None,
        resources: tuple[ResourceHandle, ...] = (),
    ) -> McpResponseEnvelope:
        return cls(
            ok=False,
            status="error",
            summary=summary,
            data=dict(data or {}),
            error_code=error_code,
            resources=resources,
            never_guessed=True,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "summary": self.summary,
            "data": dict(self.data),
            "escalations": [item.to_dict() for item in self.escalations],
            "error_code": self.error_code.value if self.error_code is not None else None,
            "resources": [r.to_dict() for r in self.resources],
            "truncated": self.truncated,
            "never_guessed": self.never_guessed,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> McpResponseEnvelope:
        raw_err = data.get("error_code")
        err_code = (
            None
            if raw_err is None
            else (raw_err if isinstance(raw_err, ErrorCode) else ErrorCode(str(raw_err)))
        )
        return cls(
            ok=bool(data["ok"]),
            status=data["status"],
            summary=str(data.get("summary", "")),
            data=dict(data.get("data") or {}),
            escalations=tuple(
                EscalationItem.from_dict(item) for item in (data.get("escalations") or ())
            ),
            error_code=err_code,
            resources=tuple(ResourceHandle.from_dict(r) for r in (data.get("resources") or ())),
            truncated=bool(data.get("truncated", False)),
            never_guessed=bool(data.get("never_guessed", True)),
        )

    def to_capped_dict(self, max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> dict[str, Any]:
        """Serialize to a dict guaranteed to encode within ``max_bytes`` UTF-8 bytes."""
        return cap_response_payload(self.to_dict(), max_bytes=max_bytes)

    def to_capped_json(self, max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> str:
        """Serialize to a UTF-8 JSON string guaranteed ``<= max_bytes`` bytes."""
        return cap_response_json(self.to_dict(), max_bytes=max_bytes)


# ---------------------------------------------------------------------------
# Strict <=4KB UTF-8 byte response capping
# ---------------------------------------------------------------------------

_PRESERVED_ENVELOPE_KEYS: tuple[str, ...] = (
    "ok",
    "status",
    "never_guessed",
    "error_code",
    "truncated",
)


def _json_dumps_utf8(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _json_byte_len(obj: Any) -> int:
    return len(_json_dumps_utf8(obj).encode("utf-8"))


def _truncate_utf8_str(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    if max_bytes <= 3:
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    ellipsis = "..."
    budget = max_bytes - len(ellipsis)
    clipped = encoded[:budget].decode("utf-8", errors="ignore")
    return clipped + ellipsis


def _collect_list_counts(
    mapping: Mapping[str, Any],
    prefix: str = "",
    out: dict[str, int] | None = None,
) -> dict[str, int]:
    counts = {} if out is None else out
    for key, val in mapping.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(val, list):
            counts[path] = len(val)
        elif isinstance(val, dict):
            _collect_list_counts(val, prefix=path, out=counts)
    return counts


def _cap_lists_recursive(obj: Any, cap: int) -> Any:
    if isinstance(obj, list):
        return [_cap_lists_recursive(item, cap) for item in obj[:cap]]
    if isinstance(obj, dict):
        return {k: _cap_lists_recursive(v, cap) for k, v in obj.items()}
    return obj


def _shrink_strings_recursive(obj: Any, max_str_bytes: int, max_dict_items: int) -> Any:
    if isinstance(obj, str):
        return _truncate_utf8_str(obj, max_str_bytes)
    if isinstance(obj, list):
        return [_shrink_strings_recursive(item, max_str_bytes, max_dict_items) for item in obj]
    if isinstance(obj, dict):
        items = list(obj.items())[:max_dict_items]
        return {k: _shrink_strings_recursive(v, max_str_bytes, max_dict_items) for k, v in items}
    return obj


def cap_response_payload(
    payload: Mapping[str, Any],
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """Return a JSON-serializable dict strictly within ``max_bytes`` UTF-8 bytes.

    When shrinking is required, sets ``truncated = True`` and records pre-cap
    collection lengths in ``_original_counts`` while preserving core envelope
    invariants (``ok``, ``status``, ``never_guessed``, ``error_code``).
    """
    if max_bytes < 128:
        raise ValueError(f"max_bytes must be >= 128, got {max_bytes}")

    base = dict(payload)
    if _json_byte_len(base) <= max_bytes:
        return base

    orig_counts = _collect_list_counts(base)

    # Pass 1: progressively cap list lengths across payload & nested dicts.
    for list_cap in (20, 10, 5, 3, 2, 1, 0):
        cand: dict[str, Any] = _cap_lists_recursive(base, list_cap)
        cand["truncated"] = True
        if orig_counts:
            cand["_original_counts"] = dict(orig_counts)
        if _json_byte_len(cand) <= max_bytes:
            return cand

    # Pass 2: progressively shrink string fields and dict fan-out while preserving envelope keys.
    for str_cap, dict_cap, list_cap in (
        (400, 16, 2),
        (200, 12, 1),
        (100, 8, 1),
        (48, 6, 0),
    ):
        cand = {}
        for k, v in base.items():
            if k in _PRESERVED_ENVELOPE_KEYS:
                cand[k] = v
            elif k == "resources" and isinstance(v, list):
                cand[k] = v[:4]
            else:
                shrunk_lists = _cap_lists_recursive(v, list_cap)
                cand[k] = _shrink_strings_recursive(shrunk_lists, str_cap, dict_cap)
        cand["truncated"] = True
        if orig_counts:
            cand["_original_counts"] = dict(orig_counts)
        if _json_byte_len(cand) <= max_bytes:
            return cand

    # Pass 3: guaranteed minimal envelope with essential metadata + byte-capped summary.
    minimal: dict[str, Any] = {}
    for key in ("ok", "status", "never_guessed", "error_code"):
        if key in base:
            minimal[key] = base[key]
    minimal["truncated"] = True

    if orig_counts:
        kept_counts: dict[str, int] = {}
        for k, count_val in orig_counts.items():
            trial = {**minimal, "_original_counts": {**kept_counts, k: count_val}}
            if _json_byte_len(trial) <= max_bytes - 48:
                kept_counts[k] = count_val
            else:
                break
        if kept_counts:
            minimal["_original_counts"] = kept_counts

    if "resources" in base and isinstance(base["resources"], list) and base["resources"]:
        first_res = base["resources"][:1]
        if _json_byte_len({**minimal, "resources": first_res}) <= max_bytes - 32:
            minimal["resources"] = first_res

    raw_summary = str(base.get("summary") or "")
    if raw_summary:
        overhead = _json_byte_len({**minimal, "summary": ""})
        rem = max_bytes - overhead
        if rem > 8:
            minimal["summary"] = _truncate_utf8_str(raw_summary, rem)

    # Final hard safety trim in case summary had escaped characters expanding JSON length.
    while _json_byte_len(minimal) > max_bytes and "summary" in minimal:
        s = str(minimal["summary"])
        if len(s) <= 4:
            minimal.pop("summary", None)
            break
        minimal["summary"] = s[: max(1, len(s) // 2)] + "..."

    if _json_byte_len(minimal) > max_bytes:
        minimal.pop("_original_counts", None)
        minimal.pop("resources", None)

    return minimal


def cap_response_json(
    payload: Mapping[str, Any],
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> str:
    """Serialize ``payload`` to compact UTF-8 JSON guaranteed ``<= max_bytes`` bytes."""
    capped = cap_response_payload(payload, max_bytes=max_bytes)
    return _json_dumps_utf8(capped)


__all__ = [
    "DEFAULT_MAX_RESPONSE_BYTES",
    "ESCALATION_GATE_MAP",
    "EXECUTION_FAILURE_CODES",
    "ErrorCode",
    "EscalationCandidate",
    "EscalationCode",
    "EscalationEvidence",
    "EscalationItem",
    "McpResponseEnvelope",
    "ResourceHandle",
    "ResponseStatus",
    "cap_response_json",
    "cap_response_payload",
]
