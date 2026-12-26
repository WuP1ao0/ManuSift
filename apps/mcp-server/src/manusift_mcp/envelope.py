"""Dual-channel MCP response envelope & fail-closed escalation normalizer.

Conforms to ``docs/MCP_CONTRACT.md`` §§1 and 4:
- Canonical ``ManuSiftMcpResponse`` (``schema_version="1.0"``, ``never_guessed=True``)
- Hard ``payload <= 4096`` UTF-8 bytes enforcement via ``cap_response_payload``,
  automatically spilling oversized payloads to immutable CAS ``manusift://`` handles
- Concise human/LLM ``content`` channel capped strictly at ``<= 400`` tokens
- Structured MCP ``ResourceLink`` emission alongside ``structuredContent``
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from manusift_primitives.cas import CasStore
from manusift_primitives.escalation import DEFAULT_MAX_RESPONSE_BYTES, cap_response_payload
from manusift_primitives.schemas import IR_SCHEMA_VERSION
from pydantic import BaseModel, Field

McpStatus = Literal[
    "ok",
    "partial_with_escalations",
    "escalate",
    "blocked_external",
    "failed_deterministic",
]

HandleKind = Literal[
    "pdf_section",
    "table_slice",
    "image_crop",
    "log_full",
    "data_profile",
    "lockfile",
    "receipt",
]

EscalationSeverity = Literal["blocking", "warning", "advisory"]

MAX_SUMMARY_CHARS = 1400
MAX_SUMMARY_WORDS = 320


class HandleRecord(BaseModel):
    """Typed pointer to a bulk artifact retrievable via ``manusift://`` resource."""

    uri: str
    kind: HandleKind = "receipt"
    sha256: str = ""
    bytes: int = Field(default=0, ge=0)
    summary: str = ""
    media_type: str = Field(default="application/json", exclude=True)


class ProvenanceRecord(BaseModel):
    """Schema, bundle, adapter, and decision-override provenance metadata."""

    bundle_id: str | None = None
    ir_schema_version: str = IR_SCHEMA_VERSION
    adapter_versions: dict[str, str] = Field(default_factory=dict)
    decision_log_ids: list[str] = Field(default_factory=list)


class EscalationCandidateWire(BaseModel):
    """Explicit candidate value returned by a fail-closed escalation."""

    candidate_id: str
    value: Any = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rationale: str = ""
    provenance_refs: list[str] = Field(default_factory=list)


class EscalationEvidenceWire(BaseModel):
    """Grounded citation supporting why an escalation triggered."""

    ref: str
    excerpt: str = ""
    handle_uri: str | None = None


class NextOverrideParam(BaseModel):
    """Exact tool and argument patch the harness passes to resolve an escalation."""

    tool: str
    arg_patch: dict[str, Any] = Field(default_factory=dict)


class EscalationWire(BaseModel):
    """Canonical ``docs/MCP_CONTRACT.md`` §4.1 fail-closed escalation entry."""

    escalation_id: str
    code: str
    severity: EscalationSeverity = "blocking"
    blocking: bool = True
    question: str
    candidates: list[EscalationCandidateWire] = Field(default_factory=list)
    evidence: list[EscalationEvidenceWire] = Field(default_factory=list)
    impact_scope: str = "reproduction_pipeline"
    next_override_param: NextOverrideParam


class BudgetTelemetry(BaseModel):
    """Latency, caching, and suppressed-byte budget telemetry."""

    wall_ms: int = Field(default=0, ge=0)
    cache_hit: bool = False
    raw_bytes_suppressed: int = Field(default=0, ge=0)
    parse_calls: int = Field(default=0, ge=0)


class ManuSiftMcpResponse(BaseModel):
    """Canonical structuredContent envelope for every ManuSift v0.4 MCP tool."""

    schema_version: Literal["1.0"] = "1.0"
    tool: str
    status: McpStatus
    run_id: str
    never_guessed: Literal[True] = True
    provenance: ProvenanceRecord
    payload: dict[str, Any] = Field(default_factory=dict)
    handles: list[HandleRecord] = Field(default_factory=list)
    escalations: list[EscalationWire] = Field(default_factory=list)
    budget_telemetry: BudgetTelemetry


def _utf8_json_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        default=str,
    ).encode("utf-8")


def cap_summary_text(text: str) -> str:
    """Cap human/LLM summary text strictly within ``<= 400`` tokens."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return "ok"
    words = cleaned.split(" ")
    if len(words) > MAX_SUMMARY_WORDS:
        cleaned = " ".join(words[:MAX_SUMMARY_WORDS]) + " ..."
    if len(cleaned) > MAX_SUMMARY_CHARS:
        cleaned = cleaned[: MAX_SUMMARY_CHARS - 4].rstrip() + " ..."
    return cleaned


def normalize_escalation(
    raw: EscalationWire | Mapping[str, Any],
    *,
    default_tool: str = "run_execute",
    default_impact_scope: str = "reproduction_pipeline",
) -> EscalationWire:
    """Normalize Layer 0 ``EscalationItem`` dicts into canonical wire ``EscalationWire``."""
    if isinstance(raw, EscalationWire):
        return raw

    code = str(raw.get("code") or "UNDERSPECIFIED_PARAM")
    question = str(raw.get("question") or f"Clarification required for {code}.")
    blocking = bool(raw.get("blocking", True))
    raw_sev = str(raw.get("severity") or ("blocking" if blocking else "warning"))
    severity: EscalationSeverity = (
        raw_sev if raw_sev in ("blocking", "warning", "advisory") else "blocking"
    )

    esc_id = str(raw.get("escalation_id") or "")
    if not esc_id:
        digest = hashlib.sha256(f"{code}|{question}".encode()).hexdigest()[:8]
        esc_id = f"esc_{digest}"

    candidates: list[EscalationCandidateWire] = []
    for idx, c in enumerate(raw.get("candidates") or ()):
        if isinstance(c, EscalationCandidateWire):
            candidates.append(c)
            continue
        if not isinstance(c, Mapping):
            continue
        cid = str(c.get("candidate_id") or f"cand_{idx}")
        rationale = str(c.get("rationale") or c.get("description") or c.get("label") or cid)
        raw_refs = c.get("provenance_refs")
        if isinstance(raw_refs, list):
            refs = [str(r) for r in raw_refs]
        elif c.get("source_ref"):
            refs = [str(c["source_ref"])]
        else:
            refs = []
        conf_val = c.get("confidence")
        conf = float(conf_val) if isinstance(conf_val, (int, float)) else None
        candidates.append(
            EscalationCandidateWire(
                candidate_id=cid,
                value=c.get("value"),
                confidence=conf,
                rationale=rationale[:240],
                provenance_refs=refs[:8],
            )
        )

    evidence: list[EscalationEvidenceWire] = []
    for e in raw.get("evidence") or ():
        if isinstance(e, EscalationEvidenceWire):
            evidence.append(e)
            continue
        if not isinstance(e, Mapping):
            continue
        ref = str(e.get("ref") or e.get("source") or "evidence")
        line = e.get("line")
        page = e.get("page")
        if line is not None and f":{line}" not in ref:
            ref = f"{ref}:L{line}"
        elif page is not None and f":p{page}" not in ref:
            ref = f"{ref}:p{page}"
        uri = e.get("handle_uri") or e.get("resource_uri")
        handle_uri = str(uri) if isinstance(uri, str) and uri.startswith("manusift://") else None
        evidence.append(
            EscalationEvidenceWire(
                ref=ref[:160],
                excerpt=str(e.get("excerpt") or "")[:240],
                handle_uri=handle_uri,
            )
        )

    raw_next = raw.get("next_override_param")
    if isinstance(raw_next, NextOverrideParam):
        next_override = raw_next
    elif isinstance(raw_next, Mapping) and raw_next.get("tool"):
        next_override = NextOverrideParam(
            tool=str(raw_next["tool"]),
            arg_patch=dict(raw_next.get("arg_patch") or {}),
        )
    else:
        next_override = NextOverrideParam(
            tool=default_tool,
            arg_patch={
                "decision_log_id": esc_id,
                "param_overrides": {"<selected_candidate>": "<value>"},
            },
        )

    impact_scope = str(raw.get("impact_scope") or default_impact_scope)
    return EscalationWire(
        escalation_id=esc_id,
        code=code,
        severity=severity,
        blocking=blocking,
        question=question[:400],
        candidates=candidates[:8],
        evidence=evidence[:8],
        impact_scope=impact_scope[:200],
        next_override_param=next_override,
    )


def normalize_handle(raw: HandleRecord | Mapping[str, Any]) -> HandleRecord | None:
    """Normalize a resource handle dict into a validated ``HandleRecord``."""
    if isinstance(raw, HandleRecord):
        return raw
    uri = str(raw.get("uri") or "")
    if not uri.startswith("manusift://"):
        return None
    raw_kind = str(raw.get("kind") or "receipt")
    kind: HandleKind = (
        raw_kind
        if raw_kind
        in (
            "pdf_section",
            "table_slice",
            "image_crop",
            "log_full",
            "data_profile",
            "lockfile",
            "receipt",
        )
        else "receipt"
    )
    size = raw.get("bytes")
    if size is None:
        size = raw.get("byte_size")
    summary = str(raw.get("summary") or raw.get("title") or kind)
    media_type = str(raw.get("media_type") or raw.get("mimeType") or "application/json")
    return HandleRecord(
        uri=uri,
        kind=kind,
        sha256=str(raw.get("sha256") or ""),
        bytes=max(0, int(size or 0)),
        summary=summary[:80],
        media_type=media_type,
    )


def build_dual_channel_result(
    *,
    tool: str,
    status: McpStatus,
    summary_text: str,
    payload: Mapping[str, Any],
    cas: CasStore | None = None,
    bundle_id: str | None = None,
    adapter_versions: Mapping[str, str] | None = None,
    decision_log_ids: Sequence[str] = (),
    handles: Sequence[HandleRecord | Mapping[str, Any]] = (),
    escalations: Sequence[EscalationWire | Mapping[str, Any]] = (),
    wall_ms: int = 0,
    cache_hit: bool = False,
    raw_bytes_suppressed: int = 0,
    parse_calls: int = 0,
    run_id: str | None = None,
    default_override_tool: str = "run_execute",
    default_impact_scope: str = "reproduction_pipeline",
    max_payload_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> tuple[str, ManuSiftMcpResponse]:
    """Build a strictly <=4KB payload + <=400-token summary dual-channel MCP response."""
    norm_escalations = [
        normalize_escalation(
            esc,
            default_tool=default_override_tool,
            default_impact_scope=default_impact_scope,
        )
        for esc in escalations
    ]

    effective_status: McpStatus = status
    if any(esc.blocking for esc in norm_escalations) and effective_status == "ok":
        effective_status = "partial_with_escalations"

    norm_handles: list[HandleRecord] = []
    seen_uris: set[str] = set()
    for raw_h in handles:
        h = normalize_handle(raw_h)
        if h is not None and h.uri not in seen_uris:
            seen_uris.add(h.uri)
            norm_handles.append(h)

    raw_payload = dict(payload)
    raw_payload_bytes = _utf8_json_bytes(raw_payload)
    suppressed = max(0, int(raw_bytes_suppressed))

    if len(raw_payload_bytes) > max_payload_bytes:
        if cas is not None:
            spill_sha, _ = cas.put_bytes(raw_payload_bytes)
            spill_uri = f"manusift://cas/{spill_sha}"
            if spill_uri not in seen_uris:
                seen_uris.add(spill_uri)
                norm_handles.append(
                    HandleRecord(
                        uri=spill_uri,
                        kind="receipt",
                        sha256=spill_sha,
                        bytes=len(raw_payload_bytes),
                        summary=f"spill {tool}",
                        media_type="application/json",
                    )
                )
        capped_payload = cap_response_payload(raw_payload, max_bytes=max_payload_bytes)
        capped_len = len(_utf8_json_bytes(capped_payload))
        suppressed += max(0, len(raw_payload_bytes) - capped_len)
    else:
        capped_payload = raw_payload

    eff_run_id = run_id or f"run_{uuid.uuid4().hex[:8]}"
    clean_decisions = sorted({str(d) for d in decision_log_ids if d})

    response = ManuSiftMcpResponse(
        schema_version="1.0",
        tool=tool,
        status=effective_status,
        run_id=eff_run_id,
        never_guessed=True,
        provenance=ProvenanceRecord(
            bundle_id=bundle_id,
            ir_schema_version=IR_SCHEMA_VERSION,
            adapter_versions=dict(adapter_versions or {}),
            decision_log_ids=clean_decisions,
        ),
        payload=capped_payload,
        handles=norm_handles,
        escalations=norm_escalations,
        budget_telemetry=BudgetTelemetry(
            wall_ms=max(0, int(wall_ms)),
            cache_hit=bool(cache_hit),
            raw_bytes_suppressed=suppressed,
            parse_calls=max(0, int(parse_calls)),
        ),
    )

    capped_summary = cap_summary_text(summary_text)
    return capped_summary, response


def to_mcp_call_tool_result(summary_text: str, response: ManuSiftMcpResponse) -> Any:
    """Wrap dual-channel response into ``mcp.types.CallToolResult`` lazily."""
    from mcp.types import CallToolResult, ResourceLink, TextContent

    content_blocks: list[Any] = [TextContent(type="text", text=cap_summary_text(summary_text))]
    for handle in response.handles[:12]:
        content_blocks.append(
            ResourceLink(
                name=handle.kind,
                uri=handle.uri,
                mimeType=handle.media_type,
                size=handle.bytes if handle.bytes > 0 else None,
            )
        )

    structured = response.model_dump(mode="json", exclude_none=True)
    if not structured.get("handles"):
        structured.pop("handles", None)
    prov = structured.get("provenance")
    if isinstance(prov, dict):
        if not prov.get("decision_log_ids"):
            prov.pop("decision_log_ids", None)
        payload_dict = structured.get("payload")
        prov_bundle_id = prov.get("bundle_id")
        if (
            prov_bundle_id is not None
            and isinstance(payload_dict, dict)
            and payload_dict.get("bundle_id") == prov_bundle_id
        ):
            prov.pop("bundle_id", None)
    return CallToolResult(
        content=content_blocks,
        structuredContent=structured,
        isError=(response.status == "failed_deterministic"),
    )


__all__ = [
    "BudgetTelemetry",
    "EscalationCandidateWire",
    "EscalationEvidenceWire",
    "EscalationWire",
    "HandleKind",
    "HandleRecord",
    "ManuSiftMcpResponse",
    "McpStatus",
    "NextOverrideParam",
    "ProvenanceRecord",
    "build_dual_channel_result",
    "cap_summary_text",
    "normalize_escalation",
    "normalize_handle",
    "to_mcp_call_tool_result",
]
