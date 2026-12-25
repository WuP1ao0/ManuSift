"""Unit tests for Layer 0 Excel A1 coordinate engine."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from manusift_primitives.table_coords import (
    MAX_ALIGNED_PAIRS,
    MAX_ANNOTATED_ROWS,
    MAX_CELL_HIGHLIGHTS,
    cell_a1_ref,
    cell_text,
    col_index_to_excel_letter,
    col_index_to_letters,
    col_letters_to_index,
    excel_row_for,
    make_aligned_pair,
    make_cell_highlight,
    parse_a1_cell_ref,
    parse_a1_ref,
    resolve_a1_to_table_coord,
)


@dataclass
class _StubTable:
    table_id: str
    source_path: str
    sheet_name: str
    headers: list[str]
    rows: list[list[str | None]]
    row_source_numbers: list[int] = field(default_factory=list)
    col_source_offset: int = 0


def test_column_letters_and_a1_roundtrip() -> None:
    assert MAX_ANNOTATED_ROWS == 50
    assert MAX_ALIGNED_PAIRS == 25
    assert MAX_CELL_HIGHLIGHTS == 30
    assert col_index_to_excel_letter is col_index_to_letters
    assert parse_a1_cell_ref is parse_a1_ref

    known = [
        (0, "A"),
        (2, "C"),
        (25, "Z"),
        (26, "AA"),
        (27, "AB"),
        (51, "AZ"),
        (52, "BA"),
        (701, "ZZ"),
        (702, "AAA"),
    ]
    for idx, letters in known:
        assert col_index_to_letters(idx) == letters
        assert col_letters_to_index(letters) == idx
        assert col_letters_to_index(f" ${letters.lower()} ") == idx

    # Exhaustive roundtrip 0..1000
    for idx in range(1000):
        assert col_letters_to_index(col_index_to_letters(idx)) == idx

    for bad_idx in (-1, True, False, "0"):
        with pytest.raises(ValueError):
            col_index_to_letters(bad_idx)  # type: ignore[arg-type]

    for bad_letters in ("", "123", "A1", "ABCDE", "$$A"):
        with pytest.raises(ValueError):
            col_letters_to_index(bad_letters)

    assert parse_a1_ref("C14") == (14, 2)
    assert parse_a1_ref("$C$14") == (14, 2)
    assert parse_a1_ref("  $aa$105 ") == (105, 26)
    assert parse_a1_ref("b2") == (2, 1)
    for bad_ref in ("", "A0", "14C", "C-1", "ABCDE1"):
        assert parse_a1_ref(bad_ref) is None


def test_resolve_a1_highlights_and_aligned_pairs() -> None:
    t_left = _StubTable(
        table_id="tbl_fig1a",
        source_path=r"D:\paper\Source_Data_Fig1.xlsx",
        sheet_name="Fig1",
        headers=["Control", "Treated"],
        rows=[["10.1", "12.1"], ["11.2", "13.2"]],
        row_source_numbers=[4, 7],
        col_source_offset=0,
    )
    t_right = _StubTable(
        table_id="tbl_fig1b",
        source_path=r"D:\paper\Source_Data_Fig1.xlsx",
        sheet_name="Fig1",
        headers=["A", "B", "Sum"],
        rows=[["5.0", "10.0", "15.0"], ["6.0", "12.0", "18.0"]],
        row_source_numbers=[5, 9],
        col_source_offset=4,
    )

    assert excel_row_for(t_left, 0) == 4
    assert excel_row_for(t_left, 1) == 7
    assert excel_row_for(t_left, 5) is None
    assert cell_a1_ref(t_left, 1, 1) == "B7"
    assert cell_a1_ref(t_right, 0, 0) == "E5"
    assert cell_a1_ref(t_right, 1, 2) == "G9"
    assert cell_text(t_right, 1, 2) == "18.0"
    assert cell_text(t_right, 99, 0) is None

    tables = [t_left, t_right]
    assert resolve_a1_to_table_coord(
        tables, file_name="Source_Data_Fig1.xlsx", sheet_name="fig1", cell_ref="$G$9"
    ) == ("tbl_fig1b", 1, 2)
    assert resolve_a1_to_table_coord(
        tables, file_name="Source_Data_Fig1", sheet_name="FIG1", cell_ref="B7"
    ) == ("tbl_fig1a", 1, 1)
    # Blank row 6 & gap col C -> None
    assert (
        resolve_a1_to_table_coord(
            tables, file_name="Source_Data_Fig1.xlsx", sheet_name="Fig1", cell_ref="A6"
        )
        is None
    )
    assert (
        resolve_a1_to_table_coord(
            tables, file_name="Source_Data_Fig1.xlsx", sheet_name="Fig1", cell_ref="C5"
        )
        is None
    )

    # Missing row_source_numbers must NOT guess
    t_missing = _StubTable(
        table_id="tbl_no_rows",
        source_path="x.xlsx",
        sheet_name="S1",
        headers=["A"],
        rows=[["1"]],
        row_source_numbers=[],
    )
    assert excel_row_for(t_missing, 0) is None
    assert cell_a1_ref(t_missing, 0, 0) is None

    hl = make_cell_highlight(table=t_right, row_idx=1, col_idx=2, role="sum", note="checked")
    assert hl == {
        "table_id": "tbl_fig1b",
        "row_idx": 1,
        "col_idx": 2,
        "role": "sum",
        "cell_ref": "G9",
        "excel_row": 9,
        "value": "18.0",
        "note": "checked",
    }

    pair = make_aligned_pair(
        left_table=t_right,
        left_row_idx=0,
        left_col_idx=0,
        right_col_idx=1,
        third_col_idx=2,
        relation_note="5.0 + 10.0 = 15.0",
    )
    assert pair["left_cell_ref"] == "E5"
    assert pair["left_value"] == "5.0"
    assert pair["right_cell_ref"] == "F5"
    assert pair["right_value"] == "10.0"
    assert pair["third_cell_ref"] == "G5"
    assert pair["third_value"] == "15.0"

    cross_pair = make_aligned_pair(
        left_table=t_left,
        right_table=t_right,
        left_row_idx=1,
        right_row_idx=0,
        left_col_idx=0,
        right_col_idx=2,
        relation_note="cross",
    )
    assert cross_pair["left_cell_ref"] == "A7"
    assert cross_pair["right_cell_ref"] == "G5"
