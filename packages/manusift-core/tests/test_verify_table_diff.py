"""Tests for key-aligned table diff engine (Tier-0 ROI M03) and Fail-Closed unit escalation."""

from __future__ import annotations

from pathlib import Path

from manusift_core import api
from manusift_primitives.escalation import EscalationCode
from manusift_primitives.schemas import TableDiffResult


def test_table_diff_key_alignment_ulp_tolerance_and_csv_source(tmp_path: Path) -> None:
    paper_table = {
        "table_id": "tab_main",
        "headers": ["Model", "Acc (%)", "F1"],
        "rows": [
            ["ResNet", "84.2", "0.812 ± 0.010"],
            ["ViT", "89.5", "0.870"],
        ],
        "row_source_numbers": [2, 3],
    }
    # Reordered rows and columns in CSV output; 84.23 is within half-ULP (0.05) of 84.2,
    # 0.819 is within reported ± 0.010 uncertainty band (borderline), 0.700 mismatches 0.870.
    csv_file = tmp_path / "repro.csv"
    csv_file.write_text(
        "F1,Model,Acc (%)\n0.700,ViT,89.52%\n0.819,ResNet,84.23%\n",
        encoding="utf-8",
    )

    res = api.diff_paper_vs_reproduced_table(paper_table, str(csv_file), key_cols=["Model"])
    parsed = TableDiffResult.from_dict(res)
    assert parsed.total_cells == 4
    assert parsed.matched_cells == 2  # 84.2 vs 84.23, 89.5 vs 89.52
    assert parsed.borderline_cells == 1  # 0.812 ± 0.010 vs 0.819
    assert parsed.mismatched_cells == 1  # 0.870 vs 0.700
    assert res["escalations"] == []
    assert (
        res["coverage"]["clearance_withheld"] is True
    )  # 1 mismatch -> cannot claim verified match
    # Verify Excel A1 coordinates attached
    refs = {(c["row_label"], c["col_label"]): c["cell_ref"] for c in res["cells"]}
    assert refs[("ResNet", "Acc (%)")] == "B2"
    assert refs[("ViT", "F1")] == "C3"


def test_table_diff_automatic_transpose_detection() -> None:
    paper_table = {
        "table_id": "tab_t",
        "headers": ["Model", "CIFAR10", "CIFAR100"],
        "rows": [
            ["Ours", "95.1", "78.4"],
            ["Base", "92.0", "74.2"],
        ],
    }
    transposed_repro = {
        "headers": ["Model", "Ours", "Base"],
        "rows": [
            ["CIFAR10", "95.10", "92.00"],
            ["CIFAR100", "78.40", "74.20"],
        ],
    }

    res = api.diff_paper_vs_reproduced_table(paper_table, transposed_repro, allow_transpose=True)
    assert res["transposed"] is True
    assert res["matched_cells"] == 4
    assert res["mismatched_cells"] == 0
    assert res["coverage"]["can_claim_verified_match"] is True


def test_table_diff_fail_closed_ambiguous_100x_unit_scale_escalation() -> None:
    # Paper reports 84.2 / 89.5 without '%' and reproduced reports 0.842 / 0.895 without '%'
    paper_table = {
        "table_id": "tab_unit",
        "headers": ["Model", "Accuracy"],
        "rows": [
            ["ResNet", "84.2"],
            ["ViT", "89.5"],
        ],
    }
    repro_table = {
        "headers": ["Model", "Accuracy"],
        "rows": [
            ["ResNet", "0.842"],
            ["ViT", "0.895"],
        ],
    }

    res = api.diff_paper_vs_reproduced_table(paper_table, repro_table, allow_pct_scale=True)
    assert res["never_guessed"] is True
    assert res["matched_cells"] == 0
    assert len(res["escalations"]) == 1
    esc = res["escalations"][0]
    assert esc["code"] == EscalationCode.AMBIGUOUS_TABLE_UNIT.value
    assert esc["blocking"] is True
    assert res["coverage"]["clearance_withheld"] is True
    assert all(c["status"] == "ambiguous_unit" for c in res["cells"])

    # When allow_pct_scale=False, same difference is treated as a plain mismatch with no escalation
    raw_res = api.diff_paper_vs_reproduced_table(paper_table, repro_table, allow_pct_scale=False)
    assert raw_res["escalations"] == []
    assert raw_res["mismatched_cells"] == 2


def test_table_diff_honest_truncation_withholds_clearance() -> None:
    paper_table = {
        "table_id": "tab_trunc",
        "headers": ["Model", "Acc"],
        "rows": [["Ours", "90.0"]],
        "truncation_info": {"truncated_rows": True},
    }
    repro_table = {"headers": ["Model", "Acc"], "rows": [["Ours", "90.0"]]}
    res = api.diff_paper_vs_reproduced_table(paper_table, repro_table)
    assert res["matched_cells"] == 1
    assert res["coverage"]["sufficiency_status"] == "partial_coverage"
    assert res["coverage"]["clearance_withheld"] is True
    assert res["coverage"]["can_claim_verified_match"] is False
