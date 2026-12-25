"""Tests for honest coverage, BlockerCertificate, 7-gate escalation, 4KB cap, and IR roundtrips."""

from __future__ import annotations

import json

import pytest

from manusift_primitives.coverage import (
    BlockerCertificate,
    CoverageLedger,
    ReproducibilityTier,
    TruncationEvent,
    evaluate_coverage,
)
from manusift_primitives.escalation import (
    DEFAULT_MAX_RESPONSE_BYTES,
    ESCALATION_GATE_MAP,
    EXECUTION_FAILURE_CODES,
    ErrorCode,
    EscalationCandidate,
    EscalationCode,
    EscalationEvidence,
    EscalationItem,
    McpResponseEnvelope,
    ResourceHandle,
    cap_response_json,
    cap_response_payload,
)
from manusift_primitives.schemas import (
    IR_SCHEMA_VERSION,
    ArtifactLink,
    FailureDiagnosis,
    LogCompactionResult,
    PaperBundle,
    RepoAuditReport,
    SourceAnchor,
    StatTestRecord,
    TableDiffCell,
    TableDiffResult,
    TargetTableCell,
    VerificationCheck,
    VerificationLedger,
)

# ---------------------------------------------------------------------------
# 1. Honest coverage & abstention state machine
# ---------------------------------------------------------------------------


def test_honest_coverage_truncation_and_blockers_withhold_clearance() -> None:
    trunc = TruncationEvent(
        source_kind="companion_data",
        scope="xlsx_scan",
        reason="sheets_truncated",
        observed_count=20,
        limit=12,
        detail="Workbook exceeded 12-sheet scan cap",
    )
    ledger = evaluate_coverage(
        checked_modalities=["pdf_text", "pdf_tables", "companion_data"],
        requested_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        truncation_events=[trunc],
        checks_executed=10,
    )
    assert ledger.sufficiency_status == "partial_coverage"
    assert ledger.clearance_withheld is True
    assert ledger.can_claim_verified_match is False
    assert "companion_data_truncated:xlsx_scan:sheets_truncated" in ledger.unverifiable_reasons

    # Blocker caps ceiling_tier and achieved_tier
    blocker = BlockerCertificate(
        blocker_code="PRIVATE_CLINICAL_DATASET",
        owner="author",
        ceiling_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        detail="IRB-restricted clinical EHR table is not publicly distributed",
        remediation="Request data access agreement from corresponding author",
        evidence_refs=("manusift://bundles/abc123/manifest.json",),
    )
    blocked_ledger = evaluate_coverage(
        checked_modalities=["pdf_text", "pdf_tables"],
        missing_modalities=["raw_dataset"],
        requested_tier=ReproducibilityTier.L4_FULL_REPRODUCED,
        achieved_tier=ReproducibilityTier.L4_FULL_REPRODUCED,
        blockers=[blocker],
        checks_executed=5,
    )
    assert blocked_ledger.ceiling_tier == ReproducibilityTier.L1_INTERNAL_CONSISTENCY
    assert blocked_ledger.achieved_tier == ReproducibilityTier.L1_INTERNAL_CONSISTENCY
    assert blocked_ledger.clearance_withheld is True

    # Attached companions with 0 extracted tables -> abstention recommended
    unextracted = evaluate_coverage(
        checked_modalities=["pdf_text"],
        companions_attached=True,
        companion_tables_extracted=0,
        checks_executed=2,
    )
    assert unextracted.abstention_recommended is True
    assert unextracted.clearance_withheld is True
    assert "companion_tables_unextracted" in unextracted.abstention_reasons

    # No checked modalities -> insufficient_evidence -> abstention
    empty = evaluate_coverage(checked_modalities=[], checks_executed=0)
    assert empty.sufficiency_status == "insufficient_evidence"
    assert empty.abstention_recommended is True
    assert empty.clearance_withheld is True

    # Full, untruncated, zero failures -> verified match permitted
    clean = evaluate_coverage(
        checked_modalities=["pdf_text", "pdf_tables", "repo_run"],
        requested_tier=ReproducibilityTier.L4_FULL_REPRODUCED,
        checks_executed=12,
    )
    assert clean.sufficiency_status == "sufficient"
    assert clean.abstention_recommended is False
    assert clean.clearance_withheld is False
    assert clean.can_claim_verified_match is True


def test_coverage_ledger_rejects_dishonest_construction() -> None:
    trunc = TruncationEvent(source_kind="pdf_text", scope="ingest", reason="budget_exceeded")

    # Cannot claim 'sufficient' while truncated
    with pytest.raises(ValueError, match="truncated"):
        CoverageLedger(
            sufficiency_status="sufficient",
            achieved_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
            ceiling_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
            abstention_recommended=False,
            clearance_withheld=True,
            truncation_events=(trunc,),
        )

    # Cannot leave abstention_recommended=False when insufficient_evidence
    with pytest.raises(ValueError, match="abstention_recommended"):
        CoverageLedger(
            sufficiency_status="insufficient_evidence",
            achieved_tier=ReproducibilityTier.L0_EPISTEMIC_AUDIT,
            ceiling_tier=ReproducibilityTier.L0_EPISTEMIC_AUDIT,
            abstention_recommended=False,
            clearance_withheld=True,
        )

    # Cannot set clearance_withheld=False on partial coverage
    with pytest.raises(ValueError, match="clearance_withheld"):
        CoverageLedger(
            sufficiency_status="partial_coverage",
            achieved_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
            ceiling_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
            abstention_recommended=False,
            clearance_withheld=False,
        )

    # achieved_tier cannot exceed ceiling_tier
    with pytest.raises(ValueError, match="achieved_tier"):
        CoverageLedger(
            sufficiency_status="sufficient",
            achieved_tier=ReproducibilityTier.L4_FULL_REPRODUCED,
            ceiling_tier=ReproducibilityTier.L2_HERMETIC_BUILD_DRYRUN,
            abstention_recommended=False,
            clearance_withheld=False,
        )


# ---------------------------------------------------------------------------
# 2. 7-Gate Escalation Contract, never_guessed=True, and <=4KB Cap
# ---------------------------------------------------------------------------


def test_escalation_codes_error_codes_and_envelope_invariants() -> None:
    assert len(EXECUTION_FAILURE_CODES) == 14
    assert len(EscalationCode) == 18
    assert set(ESCALATION_GATE_MAP.keys()) == set(EscalationCode)
    assert set(ESCALATION_GATE_MAP.values()) == {1, 2, 3, 4, 5, 6, 7}

    item = EscalationItem(
        code=EscalationCode.AMBIGUOUS_UNCERTAINTY_TYPE,
        question="Table 2 reports '82.4 ± 1.2' without stating SD vs SEM. Which is it?",
        candidates=(
            EscalationCandidate(candidate_id="sd", label="Standard Deviation (SD)", value="sd"),
            EscalationCandidate(candidate_id="sem", label="Standard Error (SEM)", value="sem"),
        ),
        evidence=(
            EscalationEvidence(
                source="pdf:p5:table2",
                excerpt="Table 2. Main accuracy (82.4 ± 1.2)",
                page=5,
                resource_uri="manusift://bundles/b001/tables/t2.json",
            ),
        ),
        remediation="Confirm uncertainty convention before tolerance matching.",
    )
    assert item.gate == 2

    # Wrong gate rejected
    with pytest.raises(ValueError, match="Gate 2"):
        EscalationItem(code=EscalationCode.AMBIGUOUS_UNCERTAINTY_TYPE, question="Q?", gate=5)

    # ResourceHandle enforces manusift:// scheme & blocks traversal
    handle = ResourceHandle(
        uri="manusift://bundles/b001/logs/compacted.txt",
        media_type="text/plain",
        title="Compacted Training Log",
        byte_size=1024,
    )
    assert handle.uri.startswith("manusift://")
    with pytest.raises(ValueError):
        ResourceHandle(uri="file:///etc/passwd")
    with pytest.raises(ValueError):
        ResourceHandle(uri="manusift://bundles/../secret")

    # McpResponseEnvelope enforces never_guessed=True & fail-closed status checks
    env = McpResponseEnvelope.clarification(
        "Table 2 uncertainty type is ambiguous; clarification required.",
        escalations=(item,),
        resources=(handle,),
        data={"table_id": "t2"},
    )
    assert env.never_guessed is True
    assert env.status == "needs_clarification"

    # Roundtrip via JSON
    roundtripped = McpResponseEnvelope.from_dict(json.loads(json.dumps(env.to_dict())))
    assert roundtripped == env

    # Hard invariant: never_guessed=False MUST raise
    with pytest.raises(ValueError, match="never_guessed"):
        McpResponseEnvelope(ok=True, status="ok", summary="bad", never_guessed=False)

    # Blocking escalation cannot return status="ok"
    with pytest.raises(ValueError, match="blocking escalations"):
        McpResponseEnvelope(ok=True, status="ok", summary="bad", escalations=(item,))

    # status="error" cannot return ok=True
    with pytest.raises(ValueError, match="status='error'"):
        McpResponseEnvelope(
            ok=True,
            status="error",
            summary="bad",
            error_code=ErrorCode.OOM_GPU,
        )


def test_cap_response_payload_enforces_4kb_utf8_budget() -> None:
    assert DEFAULT_MAX_RESPONSE_BYTES == 4096

    # Small payload passes through untouched
    small = {"ok": True, "status": "ok", "never_guessed": True, "summary": "done", "items": [1, 2]}
    capped_small = cap_response_payload(small)
    assert capped_small == small
    assert "truncated" not in capped_small

    # Giant payload with huge lists + multi-byte CJK/emoji strings MUST fit <= 4096 UTF-8 bytes
    giant = {
        "ok": True,
        "status": "ok",
        "never_guessed": True,
        "summary": "超长摘要测试 🚀 " * 300,
        "resources": [
            {"uri": "manusift://bundles/b001/full.json", "media_type": "application/json"}
        ],
        "data": {
            "cells": [{"row": i, "text": f"数值_{i}_" + ("αβγ" * 40)} for i in range(250)],
            "logs": [f"line {i}: " + ("X" * 120) for i in range(150)],
        },
    }
    capped = cap_response_payload(giant, max_bytes=4096)
    encoded = json.dumps(capped, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= 4096
    assert capped["truncated"] is True
    assert capped["never_guessed"] is True
    assert "_original_counts" in capped
    assert capped["_original_counts"]["data.cells"] == 250
    assert capped["_original_counts"]["data.logs"] == 150

    # Strict tight cap (e.g., 512 bytes) with pathological payload
    tight_json = cap_response_json(giant, max_bytes=512)
    assert len(tight_json.encode("utf-8")) <= 512
    parsed_tight = json.loads(tight_json)
    assert parsed_tight["truncated"] is True
    assert parsed_tight["never_guessed"] is True

    with pytest.raises(ValueError):
        cap_response_payload(small, max_bytes=64)


# ---------------------------------------------------------------------------
# 3. Lossless JSON roundtrip across ALL 12 Layer 0 IR schemas
# ---------------------------------------------------------------------------


def test_all_12_ir_schemas_lossless_json_roundtrip() -> None:
    assert IR_SCHEMA_VERSION == "1.0.0"

    anchor = SourceAnchor(
        source_kind="pdf",
        path="paper.pdf",
        page=4,
        bbox=(72.0, 120.5, 520.0, 340.25),
        line_start=12,
        line_end=15,
        sheet_name=None,
        cell_ref=None,
        excerpt="Table 1: Top-1 accuracy 84.2 ± 0.3",
    )
    link = ArtifactLink(
        kind="repo",
        url_or_path="https://github.com/example/repro",
        label="Official implementation",
        sha256="a" * 64,
        resolved=True,
        anchor=anchor,
    )
    cell = TargetTableCell(
        table_id="tbl_1",
        row_idx=2,
        col_idx=3,
        raw_text="84.2 ± 0.3",
        numeric_value=84.2,
        uncertainty_value=0.3,
        uncertainty_kind="sd",
        unit="percent",
        decimals=1,
        row_label="Ours",
        col_label="Top-1",
        cell_ref="D4",
        anchor=anchor,
    )
    stat = StatTestRecord(
        test_type="t",
        reported_span="t(20) = 2.09, p = 0.0496",
        stat_value=2.09,
        df=20.0,
        df2=None,
        n=22,
        reported_p=0.0496,
        p_op="=",
        recomputed_p=0.049588,
        p_interval=(0.04902, 0.05016),
        consistent=True,
        decision_error=False,
        anchor=anchor,
        details={"source": "results_sec"},
    )
    bundle = PaperBundle(
        bundle_id="deadbeef12345678",
        title="Reproducible Vision Benchmark",
        primary_path="paper.pdf",
        primary_sha256="b" * 64,
        companion_paths=("Source_Data.xlsx",),
        page_count=12,
        text_char_count=38500,
        target_cells=(cell,),
        stat_tests=(stat,),
        artifact_links=(link,),
        metadata={"venue": "NeurIPS"},
    )
    diff_cell = TableDiffCell(
        table_id="tbl_1",
        row_idx=2,
        col_idx=3,
        row_label="Ours",
        col_label="Top-1",
        reported_text="84.2",
        reproduced_text="84.1",
        reported_value=84.2,
        reproduced_value=84.1,
        abs_diff=0.1,
        rel_diff=0.001188,
        tolerance=0.3,
        status="within_tolerance",
        cell_ref="D4",
        note="Within 1 SD",
    )
    diff_result = TableDiffResult(
        table_id="tbl_1",
        total_cells=1,
        matched_cells=1,
        mismatched_cells=0,
        borderline_cells=0,
        unaligned_cells=0,
        max_abs_diff=0.1,
        max_rel_diff=0.001188,
        pass_rate=1.0,
        cells=(diff_cell,),
    )
    repo_audit = RepoAuditReport(
        repo_path="/workspace/repo",
        commit_sha="0123456789abcdef",
        languages=("python", "shell"),
        entrypoints=("train.py", "eval.py"),
        dependency_files=("pyproject.toml", "uv.lock"),
        has_lockfile=True,
        has_container_spec=False,
        hardcoded_paths=("/mnt/author_nas/data",),
        missing_data_refs=("imagenet_val.tar",),
        random_seed_controls=("torch.manual_seed",),
        gpu_required=True,
        risk_flags=("hardcoded_data_path",),
    )
    log_comp = LogCompactionResult(
        source_path="train.log",
        total_lines=5000,
        total_bytes=420000,
        kept_lines=32,
        omitted_lines=4968,
        compacted_text="Epoch 10 loss=0.214\nRuntimeError: CUDA out of memory",
        error_signatures=("RuntimeError: CUDA out of memory",),
        metrics_extracted={"epoch": 10, "loss": 0.214},
        truncated=True,
    )
    diag = FailureDiagnosis(
        error_code=ErrorCode.OOM_GPU,
        summary="GPU memory exhausted at batch_size=256",
        exit_code=1,
        root_cause_line="torch.cuda.OutOfMemoryError: CUDA out of memory.",
        evidence_lines=("Allocated 23.4 GiB",),
        remediation_steps=("Reduce batch_size with gradient accumulation",),
        retryable=True,
        escalate_code=EscalationCode.COMPUTE_BUDGET_EXCEEDED,
    )
    check = VerificationCheck(
        check_id="chk_table1_d4",
        category="table_diff",
        status="pass",
        tier=ReproducibilityTier.L3_PROXY_DOWNSCALED,
        summary="Cell D4 reproduced within 0.1pp",
        metric_value=84.1,
        expected_value=84.2,
        evidence_refs=("manusift://bundles/deadbeef12345678/diffs/tbl_1.json",),
        details={"seeds": [0, 1, 2]},
    )
    blocker = BlockerCertificate(
        blocker_code="GPU_VRAM_INSUFFICIENT",
        owner="compute",
        ceiling_tier=ReproducibilityTier.L3_PROXY_DOWNSCALED,
        detail="Full 8xA100 training exceeds local 24GB GPU",
        remediation="Run proxy downscaled schedule or hand off to cluster",
    )
    coverage = evaluate_coverage(
        checked_modalities=["pdf_text", "pdf_tables", "proxy_run"],
        missing_modalities=["full_scale_run"],
        requested_tier=ReproducibilityTier.L4_FULL_REPRODUCED,
        blockers=[blocker],
        checks_executed=1,
    )
    ledger = VerificationLedger(
        bundle_id="deadbeef12345678",
        achieved_tier=ReproducibilityTier.L3_PROXY_DOWNSCALED,
        ceiling_tier=ReproducibilityTier.L3_PROXY_DOWNSCALED,
        verdict="partially_reproduced",
        checks=(check,),
        coverage=coverage,
        blockers=(blocker,),
        table_diffs=(diff_result,),
        diagnoses=(diag,),
        metadata={"runner": "local-windows"},
    )

    schema_objects = [
        (SourceAnchor, anchor),
        (ArtifactLink, link),
        (TargetTableCell, cell),
        (StatTestRecord, stat),
        (PaperBundle, bundle),
        (TableDiffCell, diff_cell),
        (TableDiffResult, diff_result),
        (RepoAuditReport, repo_audit),
        (LogCompactionResult, log_comp),
        (FailureDiagnosis, diag),
        (VerificationCheck, check),
        (VerificationLedger, ledger),
        (CoverageLedger, coverage),
    ]
    for cls, obj in schema_objects:
        raw_json = json.dumps(obj.to_dict(), ensure_ascii=False)
        reconstructed = cls.from_dict(json.loads(raw_json))
        assert reconstructed == obj, f"Lossless roundtrip failed for {cls.__name__}"
        if hasattr(obj, "ir_schema_version"):
            assert obj.ir_schema_version == "1.0.0"
            assert reconstructed.ir_schema_version == "1.0.0"
