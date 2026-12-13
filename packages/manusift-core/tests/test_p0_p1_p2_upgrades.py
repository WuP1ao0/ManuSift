"""Comprehensive regression & unit tests for P0, P1, and P2 ManuSift v2 upgrades."""
from __future__ import annotations

import io
import math
import random
import time
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image

from manusift_core import CoreConfig, ingest_document, normalize_finding, run_screening
from manusift_core.contracts import ExtractedImage, ExtractedTable, Finding, ParsedDoc, TextBlock
from manusift_core.detectors.bio_reagents import NucleotideReagentDetector
from manusift_core.detectors.pdf_structural_forensics import (
    PdfOcclusionAndClipDetector,
    PdfVectorCurveDupDetector,
)
from manusift_core.detectors.stat_consistency import GrimTestDetector
from manusift_core.engine import compute_verdict
from manusift_core.postprocess import (
    aggregate_findings,
    anchor_tables_to_pdf,
    compute_evidence_coverage,
    enrich_findings_with_locations,
)
from manusift_core.runtime_cache import bind_runtime_cache


def test_p0_aggregate_findings_linear_speed_and_exact_phash_bridge() -> None:
    rng = random.Random(123)
    # 350 unique hashes, with hash[1] at Hamming distance 3 from hash[0]
    base_h = rng.getrandbits(64)
    near_h = base_h ^ 0b101100  # 3 bits flipped -> Hamming 3 <= 4
    hashes = [f"{base_h:016x}", f"{near_h:016x}"] + [f"{rng.getrandbits(64):016x}" for _ in range(348)]

    fs: list[Finding] = [
        Finding.make(
            "t",
            "image_dup",
            "medium",
            "anchor_a",
            "ev",
            "image 1 on page 0",
            raw={"image_a": {"page": 0, "index": 0, "phash": hashes[0]}},
        ),
        Finding.make(
            "t",
            "image_dup",
            "medium",
            "anchor_b",
            "ev",
            "image 2 on page 4",
            raw={"image_a": {"page": 4, "index": 1, "phash": hashes[1]}},
        ),
    ]
    for k in range(1500):
        a = 2 + (k % 348)
        b = 2 + ((k * 11 + 5) % 348)
        fs.append(
            Finding.make(
                "t",
                "image_forensics",
                "medium",
                f"pair {k}",
                "ev",
                f"image {a + 1} on page {a % 10}",
                raw={
                    "image_a": {"page": a % 10, "index": a, "phash": hashes[a]},
                    "image_b": {"page": b % 10, "index": b, "phash": hashes[b]},
                },
            )
        )

    t0 = time.perf_counter()
    issues = aggregate_findings(fs)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 250.0, f"aggregate_findings regressed to {elapsed_ms:.1f}ms"
    # Verify exact Hamming <= 4 bridge merged anchor_a and anchor_b into one issue
    id_a, id_b = fs[0].finding_id, fs[1].finding_id
    bridged = [iss for iss in issues if id_a in iss.finding_ids and id_b in iss.finding_ids]
    assert len(bridged) == 1
    assert sum(iss.member_count for iss in issues) == len(fs)


def test_p0_occlusion_dense_clips_fast(tmp_path: Path) -> None:
    pdf_path = tmp_path / "dense_clips.pdf"
    buf = io.BytesIO()
    rng = np.random.default_rng(11)
    Image.fromarray(rng.integers(20, 235, (240, 240, 3), dtype=np.uint8)).save(buf, format="PNG")
    img_bytes = buf.getvalue()
    with fitz.open() as pdf:
        for _ in range(3):
            pg = pdf.new_page(width=600, height=800)
            for k in range(4):
                pg.insert_image(
                    fitz.Rect(40 + (k % 2) * 260, 40 + (k // 2) * 320, 240 + (k % 2) * 260, 240 + (k // 2) * 320),
                    stream=img_bytes,
                )
            sh = pg.new_shape()
            for c in range(250):
                sh.draw_rect(fitz.Rect(50 + (c % 20) * 8, 50 + (c // 20) * 12, 95 + (c % 20) * 8, 80 + (c // 20) * 12))
                sh.finish(color=(0, 0, 0), width=0.5)
            sh.commit()
        pdf.save(pdf_path)

    doc = ParsedDoc(trace_id="occl", source_path=str(pdf_path), text_blocks=[], images=[], metadata={})
    with bind_runtime_cache(doc):
        t0 = time.perf_counter()
        res = PdfOcclusionAndClipDetector().run(doc)
        dt_ms = (time.perf_counter() - t0) * 1000.0
    assert res.ok
    assert dt_ms < 400.0, f"PdfOcclusionAndClipDetector slow: {dt_ms:.1f}ms"


def test_p0_bio_reagents_primer_column_bleed_and_actin_alias() -> None:
    tbl = ExtractedTable(
        table_id="pdf2-t0",
        source_kind="pdf_native",
        source_path="",
        sheet_name="",
        source_index=2,
        headers=["Gene", "Sequence"],
        rows=[
            ["Reverse: AACCTCCTGAAGTGCTGCTCC", "TGATGGCACCCGCTATGTC"],
            ["TGATGGCACCCGCTATGTC", "Reverse: AACCTCCTGAAGTGCTGCTCC"],
            ["β-actin", "Forward: ATAGCACAGCCTGGATAGCAACGTAC"],
            ["actin", "Forward: ATAGCACAGCCTGGATAGCAACGTAC"],
        ],
    )
    doc = ParsedDoc(
        trace_id="bio",
        source_path="",
        text_blocks=[TextBlock(page=2, bbox=(0.0, 0.0, 100.0, 20.0), text="PCR primers used in this study.")],
        images=[],
        metadata={},
        tables=[tbl],
    )
    res = NucleotideReagentDetector().run(doc)
    assert res.ok and len(res.findings) == 0


def test_p1_bbox_propagation_and_excel_to_pdf_page_anchoring(tmp_path: Path) -> None:
    pdf_path = tmp_path / "anchored.pdf"
    buf = io.BytesIO()
    rng = np.random.default_rng(5)
    Image.fromarray(rng.integers(0, 255, (160, 160, 3), dtype=np.uint8)).save(buf, format="PNG")
    with fitz.open() as pdf:
        p0 = pdf.new_page(width=600, height=800)
        p0.insert_text((72, 72), "Introduction and overview of experiments.", fontsize=11)
        p1 = pdf.new_page(width=600, height=800)
        p1.insert_text((72, 72), "Figure 2. Representative microscopy and source measurements.", fontsize=11)
        p1.insert_image(fitz.Rect(72, 120, 272, 320), stream=buf.getvalue())
        p2 = pdf.new_page(width=600, height=800)
        p2.insert_text((72, 72), "Supplementary Table S4. Quantified protein abundances.", fontsize=11)
        pdf.save(pdf_path)

    cfg = CoreConfig(cache_dir=tmp_path / "_c", crossref_enabled=False, openalex_enabled=False, das_resolution_enabled=False)
    doc = ingest_document(pdf_path, trace_id="anch", work_dir=tmp_path / "w", config=cfg)
    assert len(doc.images) == 1
    assert doc.images[0].bbox is not None
    x0, y0, x1, y1 = doc.images[0].bbox
    assert 60 <= x0 <= 85 and 110 <= y0 <= 135 and x1 > 250 and y1 > 300

    # Anchor companion Excel tables to PDF pages
    comp_tbls = [
        ExtractedTable(
            table_id="xl_fig2",
            source_kind="xlsx",
            source_path=str(tmp_path / "Source_Data_Fig2.xlsx"),
            sheet_name="Fig. 2A",
            source_index=0,
            headers=["A", "B"],
            rows=[["1", "2"]],
            fig_name="Fig. 2A",
        ),
        ExtractedTable(
            table_id="xl_ts4",
            source_kind="xlsx",
            source_path=str(tmp_path / "MOESM1.xlsx"),
            sheet_name="Supplementary Table S4",
            source_index=1,
            headers=["X", "Y"],
            rows=[["3", "4"]],
        ),
    ]
    anchored = anchor_tables_to_pdf(comp_tbls, doc.text_blocks)
    assert anchored[0].pdf_page == 1  # Page 2 (0-based 1)
    assert anchored[1].pdf_page == 2  # Page 3 (0-based 2)

    doc_with_tbls = ParsedDoc(
        trace_id=doc.trace_id,
        source_path=doc.source_path,
        text_blocks=doc.text_blocks,
        images=doc.images,
        metadata=doc.metadata,
        tables=anchored,
    )
    raw_fs = [
        Finding.make("anch", "image_dup", "medium", "dup", "ev", "p2", raw={"image_a": {"page": 1, "index": 0}, "image_b": {"page": 1, "index": 0}}),
        Finding.make("anch", "table_relationships", "high", "rel", "ev", "Table Fig. 2A #1, columns 1 and 2", raw={"check": "fixed_offset", "table_id": "xl_fig2"}),
    ]
    enriched = enrich_findings_with_locations(raw_fs, doc_with_tbls)
    nf_img = normalize_finding(enriched[0])
    nf_tbl = normalize_finding(enriched[1])
    assert nf_img["evidence"]["bbox_a"] is not None
    assert nf_img["evidence"]["bbox_a"]["coord_space"] == "pdf_pt"
    assert nf_tbl["evidence"]["page"] == 1
    assert nf_tbl["evidence"]["bbox"] is not None


def test_p1_calibrated_risk_scoring_suppresses_noisy_suspect() -> None:
    # 3 noisy / zero-lift medium findings that used to trigger suspect under naive m>=3
    noisy_fs = [
        Finding.make("t", "table_relationships", "medium", "t1", "ev", "loc"),
        Finding.make("t", "data_availability_concern", "medium", "d1", "ev", "loc"),
        Finding.make("t", "image_forensics", "medium", "v1", "ev", "loc", raw={"kind": "vertical_gel_seam"}),
    ]
    issues = aggregate_findings(noisy_fs)
    verdict, score = compute_verdict(issues, findings=noisy_fs)
    assert verdict == "clean", f"Expected clean for noisy low-lift trio, got {verdict} (score={score})"

    # Multi-channel strong medium signals should cross suspect threshold (>= 2.0)
    strong_fs = [
        Finding.make("t", "paper_mill_authorship", "medium", "pm", "ev", "loc"),
        Finding.make("t", "paper_mill_authorship", "medium", "pm2", "ev", "loc"),
        Finding.make("t", "image_forensics", "medium", "rot", "ev", "loc", raw={"kind": "rotated_texture_overlap"}),
        Finding.make("t", "image_forensics", "medium", "cs", "ev", "loc", raw={"kind": "cross_image_sift"}),
        Finding.make("t", "bio_misidentified_cell_lines", "medium", "cl", "ev", "loc"),
        Finding.make("t", "source_data_consistency", "medium", "sd", "ev", "loc"),
    ]
    issues_s = aggregate_findings(strong_fs)
    verdict_s, score_s = compute_verdict(issues_s, findings=strong_fs)
    assert verdict_s == "suspect"
    assert score_s > score


def test_p2_header_bound_grim_and_pdf_text_stat_suppression() -> None:
    # 1. Header-bound clinical table without standalone N column
    clin_tbl = ExtractedTable(
        table_id="pdf0-t0",
        source_kind="pdf_native",
        source_path="",
        sheet_name="page_1",
        source_index=0,
        pdf_page=0,
        headers=["Variable", "Intervention (n = 20)", "Control (n = 25)"],
        rows=[
            ["Male", "23 (50.0%)", "12 (48.0%)"],          # 23 > 20 impossible!
            ["Smoker", "5 (40.0%)", "5 (20.0%)"],          # 5/20 = 25.0% != 40.0%
            ["Diabetic", "7 (10.0%)", "10 (40.0%)"],       # 7/20 = 35.0% != 10.0%
        ],
    )
    # 2. Noisy prose-regex pdf_text_stat table must be suppressed to low (not high!)
    prose_tbl = ExtractedTable(
        table_id="text_stat_0",
        source_kind="pdf_text_stat",
        source_path="",
        sheet_name="",
        source_index=1,
        headers=["n", "pct"],
        rows=[["18", "34.2%"]],
    )
    doc = ParsedDoc(trace_id="stat", source_path="", text_blocks=[], images=[], metadata={}, tables=[clin_tbl, prose_tbl])
    res = GrimTestDetector().run(doc)
    assert res.ok
    checks = {f.raw.get("check") for f in res.findings}
    assert "header_bound_count_exceeds_n" in checks
    assert "header_bound_k_pct_mismatch" in checks
    prose_findings = [f for f in res.findings if f.raw.get("check") == "grim_sensitive"]
    assert all(f.severity == "low" for f in prose_findings)


def test_p2_spectra_shifted_vector_curve_duplication(tmp_path: Path) -> None:
    pdf_path = tmp_path / "spectra.pdf"
    rng = np.random.default_rng(42)
    n_pts = 80
    xs = np.linspace(0.0, 180.0, n_pts)
    # Synthetic XRD/FTIR noisy experimental spectrum with sharp peaks + micro-noise
    noise = rng.normal(0.0, 2.2, size=n_pts)
    peaks = (
        18.0 * np.exp(-((xs - 40.0) / 7.0) ** 2)
        + 26.0 * np.exp(-((xs - 95.0) / 5.5) ** 2)
        + 15.0 * np.exp(-((xs - 145.0) / 8.0) ** 2)
    )
    y_base = peaks + noise
    # Shifted by 3 samples + tilted baseline + vertical offset (would fail lag-0 strict RMS)
    y_shifted = np.roll(y_base, 3) + 0.18 * xs + 15.0
    # Independent random spectrum (negative control)
    y_other = 20.0 * np.exp(-((xs - 65.0) / 9.0) ** 2) + rng.normal(0.0, 2.5, size=n_pts)

    with fitz.open() as pdf:
        pg = pdf.new_page(width=600, height=800)
        for y_arr, x_off, y_off, col in (
            (y_base, 60.0, 180.0, (0.0, 0.0, 0.8)),
            (y_shifted, 60.0, 380.0, (0.8, 0.0, 0.0)),
            (y_other, 320.0, 180.0, (0.0, 0.6, 0.0)),
        ):
            sh = pg.new_shape()
            pts = [fitz.Point(x_off + float(x), y_off - float(y)) for x, y in zip(xs, y_arr)]
            sh.draw_polyline(pts)
            sh.finish(color=col, width=1.0, closePath=False)
            sh.commit()
        pdf.save(pdf_path)

    doc = ParsedDoc(trace_id="spec", source_path=str(pdf_path), text_blocks=[], images=[], metadata={})
    with bind_runtime_cache(doc):
        res = PdfVectorCurveDupDetector().run(doc)
    assert res.ok
    assert any(f.raw.get("check") == "spectra_shifted_curve_duplication" for f in res.findings)


def test_p2_evidence_coverage_abstention_state_machine() -> None:
    empty_doc = ParsedDoc(trace_id="e", source_path="", text_blocks=[], images=[], metadata={}, tables=[])
    cov_empty = compute_evidence_coverage(empty_doc, [], verdict="clean", offline_mode=True)
    assert cov_empty.sufficiency_status == "insufficient_evidence"
    assert cov_empty.abstention_recommended is True
    assert "low_or_missing_text_layer_possibly_scanned_pdf" in cov_empty.unverifiable_reasons

    rich_doc = ParsedDoc(
        trace_id="r",
        source_path="",
        text_blocks=[TextBlock(page=0, bbox=(0, 0, 500, 700), text="A" * 1200)],
        images=[ExtractedImage(page=0, index=0, xref=1, phash="0123456789abcdef", width=200, height=200, bytes_size=4096)],
        metadata={},
        tables=[ExtractedTable(table_id="x", source_kind="xlsx", source_path="s.xlsx", sheet_name="S1", source_index=0, headers=["a"], rows=[["1"]])],
    )
    cov_rich = compute_evidence_coverage(rich_doc, [], verdict="clean", offline_mode=True)
    assert cov_rich.sufficiency_status == "sufficient_for_screening"
    assert cov_rich.abstention_recommended is False
    assert "companion_source_data" in cov_rich.checked_modalities
