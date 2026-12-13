"""Regression tests for Speed Pass optimizations & 0%-FPR calibration discipline."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pymupdf

from manusift_core.contracts import ExtractedTable, Finding, ParsedDoc, TextBlock
from manusift_core.engine import load_detector
from manusift_core.detectors.bio_reagents import NucleotideReagentDetector
from manusift_core.detectors.pdf_metadata import PdfMetadataDetector, _count_eof_bytes
from manusift_core.detectors.stat_clinical_integrity import ClinicalStatIntegrityDetector
from manusift_core.stats_algo import _reg_inc_beta, extract_statcheck_hits
from manusift_core.detectors.table_relationships import TableRelationshipDetector
from manusift_core.detectors.tortured_phrases import TorturedPhrasesDetector
from manusift_core.postprocess import calibrate_findings
from manusift_core.runtime_cache import (
    bind_runtime_cache,
    fast_d4_phashes_u64,
    fast_ncc_gray,
    fast_phash_hex,
    fast_ssim_gray,
    hamming_matrix_u64,
    is_synthetic_chart_fast,
    open_shared_pdf,
)


def _mk_doc(
    trace_id: str,
    *,
    source_path: str = "",
    text_blocks: list[TextBlock] | None = None,
    tables: list[ExtractedTable] | None = None,
) -> ParsedDoc:
    return ParsedDoc(
        trace_id=trace_id,
        source_path=source_path,
        text_blocks=text_blocks or [],
        images=[],
        metadata={},
        tables=tables or [],
    )


def test_incomplete_beta_large_f_statistic_and_omitted_chi2_df() -> None:
    """Fix Numerical Recipes incomplete-beta symmetry threshold bug (F(1,600)=584.5 -> p<1e-60, not 1.0)."""
    # F(1, 600) = 584.5 => x = df2 / (df2 + df1 * F) = 600 / 1184.5
    p_val = _reg_inc_beta(600.0 / (600.0 + 584.5), 300.0, 0.5)
    assert 0.0 <= p_val < 1e-60, f"Expected tiny p-value for F(1,600)=584.5, got {p_val}"
    hits = extract_statcheck_hits("ANOVA showed F(1, 600) = 584.5, p < 0.001.")
    assert hits and not hits[0].get("inconsistent")

    # Omitted df in chi2 must NOT fabricate df=1 and false-positive.
    doc = _mk_doc(
        "chi2_guard",
        text_blocks=[
            TextBlock(page=0, bbox=(0, 0, 100, 20), text="Goodness of fit showed χ2 = 12.4, p = 0.032 across 5 strata.")
        ],
    )
    res = load_detector("stat_pvalue").run(doc)
    assert res.ok
    assert res.findings == []


def test_carlisle_requires_rct_gate_without_scipy() -> None:
    """Observational Table 1 baseline imbalances must NOT fire Carlisle RCT fraud flags."""
    tbl = ExtractedTable(
        table_id="t1",
        source_kind="pdf_native",
        source_path="obs.pdf",
        sheet_name="page_1",
        source_index=0,
        headers=["Variable", "Cases (n=100)", "Controls (n=100)"],
        rows=[
            ["Age", "62.1 ± 8.0", "51.0 ± 7.5"],
            ["BMI", "29.4 ± 4.1", "23.2 ± 3.5"],
            ["SBP", "145.0 ± 15.0", "118.0 ± 11.0"],
            ["Glucose", "7.8 ± 1.5", "5.1 ± 0.6"],
            ["CRP", "14.2 ± 4.0", "2.1 ± 0.9"],
        ],
        fig_name="Table 1",
    )
    doc = _mk_doc(
        "obs_carlisle",
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(0, 0, 100, 40),
                text="This retrospective observational case-control cohort compared patients with healthy controls.",
            )
        ],
        tables=[tbl],
    )
    res = ClinicalStatIntegrityDetector().run(doc)
    assert res.ok
    assert not any(
        (f.raw or {}).get("check", "").startswith("carlisle") for f in res.findings
    )


def test_tortured_phrases_fast_index_and_benign_blocklist() -> None:
    """Standard textbook terms must produce 0 hits; >=3 real tortured phrases stay high."""
    benign = _mk_doc(
        "tp_benign",
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(0, 0, 100, 40),
                text=(
                    "We used channel attention and network architecture to prevent catastrophic forgetting "
                    "on bioactive compounds affecting insulin sensitivity and matrix-degrading enzymes "
                    "and zero-day attacks."
                ),
            )
        ],
    )
    res_b = TorturedPhrasesDetector().run(benign)
    assert res_b.ok and res_b.findings == []

    forged = _mk_doc(
        "tp_forged",
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(0, 0, 100, 40),
                text=(
                    "We trained an arbitrary timberland classifier using fluffy logic and "
                    "computational multifaceted nature over x-beam pictures."
                ),
            )
        ],
    )
    res_f = TorturedPhrasesDetector().run(forged)
    assert res_f.ok and len(res_f.findings) == 1
    assert res_f.findings[0].severity == "high"
    assert (res_f.findings[0].raw or {}).get("distinct_count", 0) >= 3


def test_table_relationships_handles_extreme_decimals_without_crash() -> None:
    """Extreme scientific/non-finite cells must never raise InvalidOperation or pstdev AttributeError."""
    tbl = ExtractedTable(
        table_id="t_extreme",
        source_kind="pdf_native",
        source_path="x.pdf",
        sheet_name="page_1",
        source_index=0,
        headers=["A", "B"],
        rows=[
            ["1e400", "2.0"],
            ["1e399", "3.0"],
            ["NaN", "4.0"],
            ["Infinity", "5.0"],
            ["1.0", "6.0"],
            ["2.0", "7.0"],
        ],
    )
    doc = _mk_doc("dec_safe", tables=[tbl])
    res = TableRelationshipDetector().run(doc)
    assert res.ok


def test_bio_reagents_ignores_english_stopword_targets() -> None:
    """Common prose tokens like WERE/WAS must never be misread as conflicting gene targets."""
    doc = _mk_doc(
        "bio_stop",
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(0, 0, 100, 40),
                text="FH primer 5'-GATCTACGATGAACTTTAA-3' were 5'-GATCTACGATGAACTTTAA-3' amplified.",
            )
        ],
    )
    res = NucleotideReagentDetector().run(doc)
    assert res.ok
    assert not any((f.raw or {}).get("check") == "cross_target_sequence_reuse" for f in res.findings)


def test_runtime_cache_primitives_and_pdf_eof_counter(tmp_path: Path) -> None:
    """Fast OpenCV pHash/D4/Hamming/SSIM/NCC, chart guard, shared PDF handle, and O(N) %%EOF counter."""
    rng = np.random.default_rng(123)
    photo = rng.integers(30, 220, size=(128, 128), dtype=np.uint8)
    assert not is_synthetic_chart_fast(photo)

    chart = np.full((128, 128), 255, dtype=np.uint8)
    chart[20:110, 20:22] = 0
    chart[108:110, 20:110] = 0
    chart[60:108, 40:55] = 120
    assert is_synthetic_chart_fast(chart)

    h1 = fast_phash_hex(photo)
    assert h1 is not None and len(h1) == 16
    d4 = fast_d4_phashes_u64(photo)
    assert set(d4.keys()) == {
        "identity",
        "hflip",
        "vflip",
        "rot90",
        "rot180",
        "rot270",
        "hflip_rot90",
        "hflip_rot180",
    }
    mat = hamming_matrix_u64(np.array([d4["identity"], d4["hflip"]], dtype=np.uint64))
    assert mat[0, 0] == 0 and mat[1, 1] == 0
    assert fast_ssim_gray(photo, photo) > 0.999
    assert fast_ncc_gray(photo, photo) > 0.999

    assert _count_eof_bytes(b"%PDF-1.4\n%%EOF\nbody\n  %%EOF\r\n%%EOF_FAKE\n") == 2

    pdf_path = tmp_path / "mini.pdf"
    p = pymupdf.open()
    p.new_page().insert_text((40, 40), "Hello PDF")
    p.save(pdf_path)
    p.close()

    doc = _mk_doc("rc0", source_path=str(pdf_path))
    with bind_runtime_cache(doc):
        with open_shared_pdf(doc) as h_a, open_shared_pdf(doc) as h_b:
            assert h_a is not None and h_a is h_b
        res = PdfMetadataDetector().run(doc)
        assert res.ok


def test_calibration_preserves_all_findings_and_separates_tiers() -> None:
    """Calibration never drops findings; reserves high for unambiguous evidence and caps noisy heuristics."""
    raw = [
        Finding.make("t", "image_sift_copymove", "high", "sift cm", "ev", "Page 1", raw={"kind": "sift_copy_move", "ransac_inliers": 30}),
        Finding.make("t", "pdf_occlusion_and_clipped_images", "high", "white box", "ev", "Page 1", raw={"check": "white_box_occlusion", "index": -1}),
        Finding.make("t", "table_relationships", "high", "pdf offset", "ev", "Table.1 in page_3, columns 1 and 2", raw={"check": "fixed_offset", "n": 10, "offset": 0}),
        Finding.make("t", "table_relationships", "high", "xlsx offset", "ev", "Fig.1 in Fig1, columns 2 and 3", raw={"check": "fixed_offset", "n": 10, "offset": 10.0, "source_kind": "xlsx"}),
        Finding.make("t", "text_tortured_phrases", "high", "3 tortured", "ev", "Page 1", raw={"distinct_count": 3}),
        Finding.make("t", "bio_misidentified_cell_lines", "high", "HeLa", "ev", "Page 2", raw={"kind": "text_span"}),
        Finding.make("t", "pdf_hidden_prompt_injection", "high", "directive", "ev", "Page 1", raw={"directives": ["ignore previous instructions"]}),
        Finding.make("t", "pdf_hidden_prompt_injection", "medium", "margin", "ev", "Page 1", raw={"directives": []}),
    ]
    cal = calibrate_findings(raw)
    assert len(cal) >= len(raw), "Calibration must never drop findings"
    by_title = {f.title: f for f in cal}
    assert by_title["sift cm"].severity == "medium"
    assert by_title["white box"].severity == "info"
    assert by_title["pdf offset"].severity == "medium"
    assert by_title["xlsx offset"].severity == "high"
    assert by_title["3 tortured"].severity == "high"
    assert by_title["HeLa"].severity == "medium"
    assert by_title["directive"].severity == "high"
    assert by_title["margin"].severity == "info"
