"""Generalized honest reproduction coverage & abstention state machine.

Layer 0 pure-stdlib evolution of ``evidence_coverage.py`` guaranteeing that
partial, truncated, blocked, or under-evidenced runs NEVER falsely claim a
verified match (``abstention_recommended`` and ``clearance_withheld`` are
enforced as fail-closed invariants).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

CoverageStatus = Literal["sufficient", "partial_coverage", "insufficient_evidence"]

KNOWN_TRUNCATION_FLAGS: frozenset[str] = frozenset(
    {
        "truncated_rows",
        "truncated_cols",
        "truncated_sheets",
        "deadline_hit",
        "streamed_no_highlights",
        "highlights_unavailable",
        "fig_split_skipped",
        "cells_truncated",
        "sheets_truncated",
        "sheets_truncated_workbooks",
        "sheets_skipped",
        "cells_skipped",
        "rows_capped",
        "budget_exceeded",
        "budget_exceeded_workbooks",
        "budget_capped",
        "src_capped",
        "pdf_capped",
        "truncated",
        "log_truncated",
        "repo_scan_capped",
    }
)


class ReproducibilityTier(str, Enum):
    """Graduated 6-level reproduction certification ladder (L0..L5)."""

    L0_EPISTEMIC_AUDIT = "L0_EPISTEMIC_AUDIT"
    L1_INTERNAL_CONSISTENCY = "L1_INTERNAL_CONSISTENCY"
    L2_HERMETIC_BUILD_DRYRUN = "L2_HERMETIC_BUILD_DRYRUN"
    L3_PROXY_DOWNSCALED = "L3_PROXY_DOWNSCALED"
    L4_FULL_REPRODUCED = "L4_FULL_REPRODUCED"
    L5_EXTERNAL_HANDOFF = "L5_EXTERNAL_HANDOFF"

    @property
    def rank(self) -> int:
        return _TIER_ORDER[self]


_TIER_ORDER: dict[ReproducibilityTier, int] = {
    ReproducibilityTier.L0_EPISTEMIC_AUDIT: 0,
    ReproducibilityTier.L1_INTERNAL_CONSISTENCY: 1,
    ReproducibilityTier.L2_HERMETIC_BUILD_DRYRUN: 2,
    ReproducibilityTier.L3_PROXY_DOWNSCALED: 3,
    ReproducibilityTier.L4_FULL_REPRODUCED: 4,
    ReproducibilityTier.L5_EXTERNAL_HANDOFF: 5,
}


def min_tier(a: ReproducibilityTier, b: ReproducibilityTier) -> ReproducibilityTier:
    """Return the lower tier according to ladder rank."""
    return a if a.rank <= b.rank else b


@dataclass(frozen=True)
class TruncationEvent:
    """Structured record of any budget cap, truncation, or skipped scope."""

    source_kind: str
    scope: str
    reason: str
    observed_count: int | None = None
    limit: int | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_kind": self.source_kind,
            "scope": self.scope,
            "reason": self.reason,
            "observed_count": self.observed_count,
            "limit": self.limit,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TruncationEvent:
        return cls(
            source_kind=str(data["source_kind"]),
            scope=str(data["scope"]),
            reason=str(data["reason"]),
            observed_count=(
                int(data["observed_count"]) if data.get("observed_count") is not None else None
            ),
            limit=int(data["limit"]) if data.get("limit") is not None else None,
            detail=str(data.get("detail", "")),
        )


@dataclass(frozen=True)
class BlockerCertificate:
    """Explicit, auditable explanation of why reproduction cannot exceed ``ceiling_tier``."""

    blocker_code: str
    owner: str
    ceiling_tier: ReproducibilityTier
    detail: str
    remediation: str
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.blocker_code.strip():
            raise ValueError("BlockerCertificate.blocker_code cannot be empty")
        if not self.owner.strip():
            raise ValueError("BlockerCertificate.owner cannot be empty")
        if not isinstance(self.ceiling_tier, ReproducibilityTier):
            raise TypeError(f"ceiling_tier must be ReproducibilityTier, got {self.ceiling_tier!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "blocker_code": self.blocker_code,
            "owner": self.owner,
            "ceiling_tier": self.ceiling_tier.value,
            "detail": self.detail,
            "remediation": self.remediation,
            "evidence_refs": list(self.evidence_refs),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BlockerCertificate:
        raw_tier = data["ceiling_tier"]
        tier = (
            raw_tier
            if isinstance(raw_tier, ReproducibilityTier)
            else ReproducibilityTier(str(raw_tier))
        )
        return cls(
            blocker_code=str(data["blocker_code"]),
            owner=str(data["owner"]),
            ceiling_tier=tier,
            detail=str(data.get("detail", "")),
            remediation=str(data.get("remediation", "")),
            evidence_refs=tuple(str(r) for r in (data.get("evidence_refs") or ())),
        )


@dataclass(frozen=True)
class CoverageLedger:
    """Fail-closed coverage & abstention ledger for an audit or reproduction run."""

    sufficiency_status: CoverageStatus
    achieved_tier: ReproducibilityTier
    ceiling_tier: ReproducibilityTier
    abstention_recommended: bool
    clearance_withheld: bool
    checked_modalities: tuple[str, ...] = ()
    missing_modalities: tuple[str, ...] = ()
    truncation_events: tuple[TruncationEvent, ...] = ()
    blockers: tuple[BlockerCertificate, ...] = ()
    abstention_reasons: tuple[str, ...] = ()
    unverifiable_reasons: tuple[str, ...] = ()
    checks_executed: int = 0
    checks_skipped: int = 0
    checks_failed: int = 0

    def __post_init__(self) -> None:
        if self.sufficiency_status not in (
            "sufficient",
            "partial_coverage",
            "insufficient_evidence",
        ):
            raise ValueError(f"Invalid sufficiency_status: {self.sufficiency_status!r}")
        if not isinstance(self.achieved_tier, ReproducibilityTier):
            raise TypeError("achieved_tier must be ReproducibilityTier")
        if not isinstance(self.ceiling_tier, ReproducibilityTier):
            raise TypeError("ceiling_tier must be ReproducibilityTier")
        if self.achieved_tier.rank > self.ceiling_tier.rank:
            raise ValueError(
                f"achieved_tier ({self.achieved_tier.value}) cannot exceed "
                f"ceiling_tier ({self.ceiling_tier.value})"
            )
        for blocker in self.blockers:
            if self.ceiling_tier.rank > blocker.ceiling_tier.rank:
                raise ValueError(
                    f"ceiling_tier ({self.ceiling_tier.value}) exceeds blocker "
                    f"{blocker.blocker_code} ceiling ({blocker.ceiling_tier.value})"
                )
        if self.truncation_events and self.sufficiency_status == "sufficient":
            raise ValueError(
                "Honest coverage violation: truncated scans cannot claim sufficiency_status='sufficient'"
            )
        if self.sufficiency_status == "insufficient_evidence" and not self.abstention_recommended:
            raise ValueError(
                "Honest abstention violation: insufficient_evidence MUST set abstention_recommended=True"
            )
        if (
            self.sufficiency_status != "sufficient"
            or self.abstention_recommended
            or bool(self.truncation_events)
            or self.checks_failed > 0
        ) and not self.clearance_withheld:
            raise ValueError(
                "Honest clearance violation: clearance_withheld MUST be True when partial, "
                "truncated, abstained, or checks failed"
            )

    @property
    def can_claim_verified_match(self) -> bool:
        """True ONLY when coverage is complete, untruncated, unblocked, and zero checks failed."""
        return (
            self.sufficiency_status == "sufficient"
            and not self.abstention_recommended
            and not self.clearance_withheld
            and not self.truncation_events
            and self.checks_failed == 0
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sufficiency_status": self.sufficiency_status,
            "achieved_tier": self.achieved_tier.value,
            "ceiling_tier": self.ceiling_tier.value,
            "abstention_recommended": self.abstention_recommended,
            "clearance_withheld": self.clearance_withheld,
            "can_claim_verified_match": self.can_claim_verified_match,
            "checked_modalities": list(self.checked_modalities),
            "missing_modalities": list(self.missing_modalities),
            "truncation_events": [e.to_dict() for e in self.truncation_events],
            "blockers": [b.to_dict() for b in self.blockers],
            "abstention_reasons": list(self.abstention_reasons),
            "unverifiable_reasons": list(self.unverifiable_reasons),
            "checks_executed": self.checks_executed,
            "checks_skipped": self.checks_skipped,
            "checks_failed": self.checks_failed,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CoverageLedger:
        raw_achieved = data["achieved_tier"]
        raw_ceiling = data["ceiling_tier"]
        return cls(
            sufficiency_status=data["sufficiency_status"],
            achieved_tier=(
                raw_achieved
                if isinstance(raw_achieved, ReproducibilityTier)
                else ReproducibilityTier(str(raw_achieved))
            ),
            ceiling_tier=(
                raw_ceiling
                if isinstance(raw_ceiling, ReproducibilityTier)
                else ReproducibilityTier(str(raw_ceiling))
            ),
            abstention_recommended=bool(data["abstention_recommended"]),
            clearance_withheld=bool(data["clearance_withheld"]),
            checked_modalities=tuple(str(m) for m in (data.get("checked_modalities") or ())),
            missing_modalities=tuple(str(m) for m in (data.get("missing_modalities") or ())),
            truncation_events=tuple(
                TruncationEvent.from_dict(e) for e in (data.get("truncation_events") or ())
            ),
            blockers=tuple(BlockerCertificate.from_dict(b) for b in (data.get("blockers") or ())),
            abstention_reasons=tuple(str(r) for r in (data.get("abstention_reasons") or ())),
            unverifiable_reasons=tuple(str(r) for r in (data.get("unverifiable_reasons") or ())),
            checks_executed=int(data.get("checks_executed", 0)),
            checks_skipped=int(data.get("checks_skipped", 0)),
            checks_failed=int(data.get("checks_failed", 0)),
        )


def evaluate_coverage(
    *,
    checked_modalities: Sequence[str],
    missing_modalities: Sequence[str] = (),
    requested_tier: ReproducibilityTier = ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
    achieved_tier: ReproducibilityTier | None = None,
    truncation_events: Sequence[TruncationEvent] = (),
    blockers: Sequence[BlockerCertificate] = (),
    checks_executed: int = 0,
    checks_skipped: int = 0,
    checks_failed: int = 0,
    companions_attached: bool = False,
    companion_tables_extracted: int = 0,
    sole_modality_failed: str | None = None,
    unverifiable_reasons: Sequence[str] = (),
) -> CoverageLedger:
    """Compute a fail-closed :class:`CoverageLedger` from observed coverage signals."""
    checked = tuple(dict.fromkeys(str(m) for m in checked_modalities if str(m).strip()))
    missing = tuple(dict.fromkeys(str(m) for m in missing_modalities if str(m).strip()))
    truncs = tuple(truncation_events)
    blocker_tuple = tuple(blockers)

    ceiling = requested_tier
    for blocker in blocker_tuple:
        ceiling = min_tier(ceiling, blocker.ceiling_tier)

    effective_achieved = requested_tier if achieved_tier is None else achieved_tier
    effective_achieved = min_tier(effective_achieved, ceiling)

    reasons: list[str] = list(dict.fromkeys(str(r) for r in unverifiable_reasons if str(r).strip()))
    for ev in truncs:
        tag = f"{ev.source_kind}_truncated:{ev.scope}:{ev.reason}"
        if tag not in reasons:
            reasons.append(tag)
    if (
        companions_attached
        and companion_tables_extracted == 0
        and "companion_tables_unextracted" not in reasons
    ):
        reasons.append("companion_tables_unextracted")
    if checks_failed > 0:
        fail_tag = f"checks_failed:{checks_failed}"
        if fail_tag not in reasons:
            reasons.append(fail_tag)

    companions_unextracted = companions_attached and companion_tables_extracted == 0
    no_evidence = not checked or (checks_executed == 0 and checks_failed > 0)

    status: CoverageStatus
    if no_evidence:
        status = "insufficient_evidence"
    elif missing or truncs or blocker_tuple or checks_failed > 0 or companions_unextracted:
        status = "partial_coverage"
    else:
        status = "sufficient"

    abstention_reasons: list[str] = []
    if status == "insufficient_evidence":
        abstention_reasons.append("insufficient_evidence_for_reliable_verification")
    if companions_unextracted:
        abstention_reasons.append("companion_tables_unextracted")
    if sole_modality_failed is not None:
        abstention_reasons.append(f"sole_modality_check_failure:{sole_modality_failed}")
    if checks_executed == 0 and checks_failed > 0:
        abstention_reasons.append("all_checks_failed")

    abstention_recommended = bool(abstention_reasons)
    clearance_withheld = (
        status != "sufficient" or abstention_recommended or bool(truncs) or checks_failed > 0
    )

    return CoverageLedger(
        sufficiency_status=status,
        achieved_tier=effective_achieved,
        ceiling_tier=ceiling,
        abstention_recommended=abstention_recommended,
        clearance_withheld=clearance_withheld,
        checked_modalities=checked,
        missing_modalities=missing,
        truncation_events=truncs,
        blockers=blocker_tuple,
        abstention_reasons=tuple(dict.fromkeys(abstention_reasons)),
        unverifiable_reasons=tuple(reasons),
        checks_executed=checks_executed,
        checks_skipped=checks_skipped,
        checks_failed=checks_failed,
    )


__all__ = [
    "KNOWN_TRUNCATION_FLAGS",
    "BlockerCertificate",
    "CoverageLedger",
    "CoverageStatus",
    "ReproducibilityTier",
    "TruncationEvent",
    "evaluate_coverage",
    "min_tier",
]
