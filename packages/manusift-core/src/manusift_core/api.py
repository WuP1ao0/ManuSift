"""Shared Layer 1 lazy-import facade invoked by ``manusift_runtime.worker_entry``.

STRICT LAZY-IMPORT INVARIANT (MS002):
Importing ``manusift_core.api`` MUST NOT import any heavy scientific, PDF, CV,
XML, symbolic, or spreadsheet library (``cv2``, ``scipy``, ``skimage``, ``pymupdf``,
``fitz``, ``openpyxl``, ``pdfplumber``, ``pikepdf``, ``torch``, ``easyocr``,
``numpy``, ``PIL``, ``imagehash``, ``sympy``, ``pint``, ``lxml``). All heavy
modules are imported lazily inside each function body.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from manusift_primitives.coverage import (
    KNOWN_TRUNCATION_FLAGS,
    BlockerCertificate,
    ReproducibilityTier,
    TruncationEvent,
    evaluate_coverage,
)
from manusift_primitives.path_utils import existing_file_path
from manusift_primitives.schemas import SourceAnchor, TargetTableCell
from manusift_primitives.stats_math import extract_statcheck_hits
from manusift_primitives.table_coords import cell_a1_ref

from .config import FigureMode
from .contracts import ParsedDoc


def _make_trace_id(primary_path: str, companion_paths: list[str] | None) -> str:
    h = hashlib.sha256()
    h.update(primary_path.encode("utf-8"))
    for cp in sorted(companion_paths or ()):
        h.update(b"\x00" + cp.encode("utf-8"))
    return f"bndl_{h.hexdigest()[:16]}"


def _attach_companion_tables(doc: ParsedDoc, companion_paths: list[str] | None) -> ParsedDoc:
    if not companion_paths:
        return doc
    from .ingest.xlsx import parse_data_file

    extra_tables = list(doc.tables)
    for cp_raw in sorted(companion_paths):
        cp = existing_file_path(cp_raw)
        if cp is not None:
            extra_tables.extend(parse_data_file(cp))
    return ParsedDoc(
        trace_id=doc.trace_id,
        source_path=doc.source_path,
        text_blocks=doc.text_blocks,
        images=doc.images,
        metadata=dict(doc.metadata),
        tables=extra_tables,
    )


def ingest_bundle(
    pdf_path: str | None = None,
    companion_paths: list[str] | None = None,
    latex_path: str | None = None,
    figure_mode: str = "reproduction",
    check_prompt_injection: bool = True,
    jats_path: str | None = None,
) -> dict[str, Any]:
    """Ingest a manuscript bundle (source-first: LaTeX > JATS XML > PDF) into Canonical IR."""
    eff_pdf_path = pdf_path
    eff_jats_path = jats_path

    # Cleanly auto-detect JATS .xml / .nxml when supplied via pdf_path
    if (
        eff_jats_path is None
        and eff_pdf_path is not None
        and Path(eff_pdf_path).suffix.lower() in (".xml", ".nxml")
    ):
        eff_jats_path = eff_pdf_path
        eff_pdf_path = None

    if not eff_pdf_path and not latex_path and not eff_jats_path:
        raise ValueError(
            "ingest_bundle requires at least one of latex_path, jats_path, or pdf_path"
        )

    mode: FigureMode = "fast" if figure_mode == "fast" else "reproduction"
    primary_str = str(latex_path or eff_jats_path or eff_pdf_path)
    trace_id = _make_trace_id(primary_str, companion_paths)

    doc: ParsedDoc
    if latex_path is not None:
        from .ingest.latex import parse_latex

        doc = _attach_companion_tables(parse_latex(latex_path, trace_id=trace_id), companion_paths)
    elif eff_jats_path is not None:
        from .ingest.jats import parse_jats_xml

        doc = _attach_companion_tables(
            parse_jats_xml(eff_jats_path, trace_id=trace_id), companion_paths
        )
    else:
        assert eff_pdf_path is not None
        from .ingest.pdf import parse_pdf

        doc = parse_pdf(
            eff_pdf_path,
            trace_id=trace_id,
            figure_mode=mode,
            companion_paths=companion_paths,
        )

    from .extract.artifact_links import extract_artifact_links

    links_report = extract_artifact_links(doc)
    artifact_links: list[dict[str, Any]] = links_report["links"]

    prompt_injection: dict[str, Any]
    if eff_pdf_path is not None and check_prompt_injection:
        from .verify.pdf_security import scan_pdf_prompt_injection

        prompt_injection = scan_pdf_prompt_injection(eff_pdf_path)
    else:
        prompt_injection = {
            "pdf_path": str(eff_pdf_path or ""),
            "flagged": False,
            "risk_level": "none",
            "pages_scanned": 0,
            "stealth_spans_found": 0,
            "topic_guard_applied": False,
            "skipped": True,
            "alerts": [],
        }

    # Build honest coverage ledger reflecting any truncation or access blockers.
    trunc_events: list[TruncationEvent] = []
    for tbl in doc.tables:
        for k, v in sorted((tbl.truncation_info or {}).items()):
            if k in KNOWN_TRUNCATION_FLAGS and bool(v):
                trunc_events.append(
                    TruncationEvent(source_kind=tbl.source_kind, scope=tbl.table_id, reason=k)
                )
    if (doc.metadata or {}).get("rasters_capped_count"):
        trunc_events.append(
            TruncationEvent(
                source_kind="pdf_images",
                scope=doc.source_path,
                reason="budget_capped",
                observed_count=int(doc.metadata["rasters_capped_count"]),
            )
        )
    meta_trunc = (doc.metadata or {}).get("truncation_info") or {}
    for k, v in sorted(meta_trunc.items()):
        if k in KNOWN_TRUNCATION_FLAGS and bool(v):
            trunc_events.append(
                TruncationEvent(source_kind="latex", scope=doc.source_path, reason=k)
            )

    blockers: list[BlockerCertificate] = []
    availability = links_report.get("availability") or {}
    if availability.get("fast_fail_data_blocked"):
        blockers.append(
            BlockerCertificate(
                blocker_code="EXTERNAL_DATA_BLOCKED",
                owner="author_artifact",
                ceiling_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
                detail="Data availability statement indicates restricted, unavailable, or request-only data with no public repository link.",
                remediation="Request author provisioning or supply local dataset path via companion_paths.",
            )
        )

    checked_modalities: list[str] = []
    if doc.text_blocks:
        checked_modalities.append("text")
    if doc.tables:
        checked_modalities.append("tables")
    if doc.images:
        checked_modalities.append("images")
    if eff_pdf_path is not None and check_prompt_injection:
        checked_modalities.append("pdf_security_preflight")

    companion_tabular_attached = any(
        existing_file_path(cp) is not None
        and Path(cp).suffix.lower() in (".xlsx", ".xlsm", ".csv", ".tsv", ".json", ".zip")
        for cp in (companion_paths or ())
    )
    companion_tables_extracted = sum(
        1 for t in doc.tables if t.source_kind in ("xlsx", "csv", "json")
    )

    coverage = evaluate_coverage(
        checked_modalities=checked_modalities,
        requested_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        achieved_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        truncation_events=trunc_events,
        blockers=blockers,
        checks_executed=len(checked_modalities),
        companions_attached=companion_tabular_attached,
        companion_tables_extracted=companion_tables_extracted,
    )

    doc_dict = doc.to_dict()
    doc_dict["metadata"] = {
        **dict(doc_dict.get("metadata") or {}),
        "data_availability": availability,
        "embedded_attachments": links_report.get("embedded_attachments") or [],
        "trial_id_issues": links_report.get("trial_id_issues") or [],
    }

    return {
        "doc": doc_dict,
        "artifact_links": artifact_links,
        "prompt_injection": prompt_injection,
        "coverage": coverage.to_dict(),
    }


def scan_workspace(
    folder_path: str,
    max_depth: int = 4,
    max_entries: int = 2000,
) -> dict[str, Any]:
    """Scan a paper/code workspace folder using pure stdlib bounded BFS."""
    from .audit.workspace_scanner import scan_workspace as _scan_workspace

    return _scan_workspace(folder_path, max_depth=max_depth, max_entries=max_entries)


def audit_repository(
    repo_path: str,
    paper_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Statically audit a repository for undeclared deps, portability, notebooks, and param conflicts."""
    from .audit.repo_auditor import audit_repository as _audit_repository

    return _audit_repository(repo_path, paper_params=paper_params)


def extract_targets(doc_dict: dict[str, Any]) -> dict[str, Any]:
    """Extract structured reproduction targets (table cells, charts, equations, stats, links)."""
    doc = ParsedDoc.from_dict(doc_dict)
    from .extract.artifact_links import extract_artifact_links
    from .verify.table_diff import _PCT_UNIT_RE, _parse_cell_number

    target_cells: list[dict[str, Any]] = []
    table_inventory: list[dict[str, Any]] = []
    for tbl in doc.tables:
        table_inventory.append(
            {
                "table_id": tbl.table_id,
                "source_kind": tbl.source_kind,
                "sheet_name": tbl.sheet_name,
                "fig_name": tbl.fig_name,
                "pdf_page": tbl.pdf_page,
                "row_count": len(tbl.rows),
                "col_count": len(tbl.headers),
                "headers": list(tbl.headers),
            }
        )
        for r_idx, row in enumerate(tbl.rows):
            row_label = str(row[0]).strip() if row else ""
            for c_idx, cell_raw in enumerate(row):
                col_label = tbl.headers[c_idx] if c_idx < len(tbl.headers) else f"col_{c_idx}"
                hdr_pct = bool(_PCT_UNIT_RE.search(col_label))
                parsed_num = _parse_cell_number(str(cell_raw or ""), header_has_pct=hdr_pct)
                if parsed_num is None:
                    continue
                ref = cell_a1_ref(tbl, r_idx, c_idx)
                anchor = SourceAnchor(
                    source_kind=tbl.source_kind,
                    path=tbl.source_path,
                    page=tbl.pdf_page,
                    sheet_name=tbl.sheet_name or None,
                    cell_ref=ref,
                    excerpt=f"{row_label} | {col_label} = {cell_raw}"[:200],
                )
                target_cells.append(
                    TargetTableCell(
                        table_id=tbl.table_id,
                        row_idx=r_idx,
                        col_idx=c_idx,
                        raw_text=str(cell_raw),
                        numeric_value=parsed_num.value,
                        uncertainty_value=parsed_num.uncertainty,
                        uncertainty_kind="plus_minus"
                        if parsed_num.uncertainty is not None
                        else None,
                        unit="%" if parsed_num.has_explicit_pct else None,
                        decimals=parsed_num.decimals,
                        row_label=row_label,
                        col_label=col_label,
                        cell_ref=ref,
                        anchor=anchor,
                    ).to_dict()
                )

    chart_targets: dict[str, Any] = {"bar_charts": [], "forest_plots": []}
    if doc.images or any("forest" in (b.text or "").lower() for b in doc.text_blocks):
        from .extract.chart_targets import extract_document_chart_targets

        chart_targets = extract_document_chart_targets(doc)

    stat_claims: list[dict[str, Any]] = []
    for blk in doc.text_blocks:
        for hit in extract_statcheck_hits(blk.text):
            stat_claims.append({"page": int(blk.page), **hit})

    equations = list((doc.metadata or {}).get("equations") or ())
    links_report = extract_artifact_links(doc)

    return {
        "trace_id": doc.trace_id,
        "source_path": doc.source_path,
        "summary": {
            "table_count": len(table_inventory),
            "target_cell_count": len(target_cells),
            "bar_chart_count": len(chart_targets.get("bar_charts") or ()),
            "forest_plot_count": len(chart_targets.get("forest_plots") or ()),
            "equation_count": len(equations),
            "stat_claim_count": len(stat_claims),
            "artifact_link_count": len(links_report["links"]),
        },
        "table_inventory": table_inventory,
        "target_cells": target_cells,
        "chart_targets": chart_targets,
        "equations": equations,
        "stat_claims": stat_claims,
        "artifact_links": links_report["links"],
    }


def diff_paper_vs_reproduced_table(
    paper_table: dict[str, Any],
    reproduced_source: str | dict[str, Any],
    key_cols: list[str] | None = None,
    rtol: float = 1e-3,
    atol: float = 1e-6,
    allow_transpose: bool = True,
    allow_pct_scale: bool = True,
) -> dict[str, Any]:
    """Key-aligned cell-by-cell numerical diff between a paper table and reproduced output."""
    from .verify.table_diff import diff_paper_vs_reproduced_table as _diff_table

    return _diff_table(
        paper_table,
        reproduced_source,
        key_cols=key_cols,
        rtol=rtol,
        atol=atol,
        allow_transpose=allow_transpose,
        allow_pct_scale=allow_pct_scale,
    )


def verify_spreadsheet(
    xlsx_path: str,
    paper_text_blocks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify OOXML spreadsheet formulas against cached values and optional paper text summaries."""
    from .verify.xlsx_eval import verify_spreadsheet as _verify_spreadsheet

    return _verify_spreadsheet(xlsx_path, paper_text_blocks=paper_text_blocks)


def verify_document_statistics(doc_dict: dict[str, Any]) -> dict[str, Any]:
    """Run Layer 0-backed statistical consistency checks across text and tables."""
    from .verify.stat_verifier import verify_document_statistics as _verify_stats

    return _verify_stats(doc_dict)


def render_page_png(
    pdf_path: str,
    page_0idx: int,
    dpi: int = 150,
    bbox: list[float] | None = None,
) -> bytes:
    """Render one PDF page (or clipped bbox in PDF points) to lossless PNG bytes."""
    from .extract.figure_panels import render_pdf_page_png

    return render_pdf_page_png(pdf_path, page_0idx, dpi=dpi, bbox=bbox)


def segment_page_panels(
    pdf_path: str,
    page_0idx: int,
    dpi: int = 150,
) -> list[dict[str, Any]]:
    """Render one PDF page and segment multi-panel figures into cropped base64 PNG panels."""
    from .extract.figure_panels import segment_pdf_page_panels

    return segment_pdf_page_panels(pdf_path, page_0idx, dpi=dpi, include_png_b64=True)


def extract_vector_curves(
    pdf_path: str,
    page_0idx: int | None = None,
) -> dict[str, Any]:
    """Extract structured vector polylines and plot-axis candidates from a PDF."""
    from .extract.vector_curves import extract_vector_polylines

    return extract_vector_polylines(pdf_path, page_0idx=page_0idx)


def check_bio_reagents(doc_dict: dict[str, Any]) -> dict[str, Any]:
    """Screen a parsed manuscript for ICLAC misidentified cell lines and primer/oligo anomalies."""
    from .packs.bio.bio_reagents import screen_bio_reagents

    return screen_bio_reagents(doc_dict)


def scan_pdf_security(pdf_path: str) -> dict[str, Any]:
    """Scan a PDF for stealth text and hidden AI-reviewer prompt-injection directives."""
    from .verify.pdf_security import scan_pdf_prompt_injection

    return scan_pdf_prompt_injection(pdf_path)


def ingest_jats(
    jats_path: str,
    companion_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Ingest a PMC / bioRxiv / eLife JATS XML manuscript bundle into Canonical IR."""
    return ingest_bundle(
        jats_path=jats_path,
        companion_paths=companion_paths,
        check_prompt_injection=False,
    )


def read_scientific_data(
    file_path: str,
    max_rows: int = 200,
    max_cols: int = 64,
    key: str | None = None,
) -> dict[str, Any]:
    """Inspect scientific data files (.csv.gz, .tsv.gz, .jsonl.gz, .npy, .npz, .mat, .parquet, .h5)."""
    from .ingest.sci_data import read_scientific_data as _read_scientific_data

    return _read_scientific_data(file_path, max_rows=max_rows, max_cols=max_cols, key=key)


def verify_equations(
    equations: list[dict[str, Any]],
    checks: list[dict[str, Any]] | None = None,
    symbol_units: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify symbolic equivalence, gradients, and dimensional homogeneity of equations."""
    from .verify.equation_verifier import verify_equations as _verify_equations

    return _verify_equations(equations, checks=checks, symbol_units=symbol_units)


def verify_formal_proof(
    project_path: str,
    prover: str = "auto",
    target_theorems: list[str] | None = None,
    run_kernel: bool = False,
    timeout_s: int = 120,
) -> dict[str, Any]:
    """Statically audit and optionally kernel-verify Lean 4, Coq, or Isabelle proofs."""
    from .verify.formal_proof_verifier import verify_formal_proof as _verify_formal_proof

    return _verify_formal_proof(
        project_path,
        prover=prover,
        target_theorems=target_theorems,
        run_kernel=run_kernel,
        timeout_s=timeout_s,
    )


def diff_curves_or_figures(
    mode: str = "series",
    target_points: list[list[float]] | None = None,
    reproduced_points: list[list[float]] | None = None,
    target_img_path: str | None = None,
    reproduced_img_path: str | None = None,
    pdf_path: str | None = None,
    page_0idx: int = 0,
    rmse_max: float = 0.05,
    dtw_max: float = 0.1,
    r2_min: float = 0.95,
    ssim_min: float = 0.85,
) -> dict[str, Any]:
    """Compare curve series, figure images (SSIM/pHash/heatmap), or calibrated PDF vector curves."""
    from .verify.curve_diff import diff_curves_or_figures as _diff_curves_or_figures

    return _diff_curves_or_figures(
        mode=mode,
        target_points=target_points,
        reproduced_points=reproduced_points,
        target_img_path=target_img_path,
        reproduced_img_path=reproduced_img_path,
        pdf_path=pdf_path,
        page_0idx=page_0idx,
        rmse_max=rmse_max,
        dtw_max=dtw_max,
        r2_min=r2_min,
        ssim_min=ssim_min,
    )


def lint_wetlab_protocol(
    protocol_source: str | dict[str, Any],
    *,
    protocol_format: str = "auto",
    dilutions: list[dict[str, Any]] | None = None,
    molarity_recipes: list[dict[str, Any]] | None = None,
    allow_network: bool = False,
) -> dict[str, Any]:
    """Deterministically lint a wet-lab protocol (``wetlab_static_lint_only``)."""
    from .verify.wetlab_lint import lint_wetlab_protocol as _lint_wetlab_protocol

    return _lint_wetlab_protocol(
        protocol_source,
        protocol_format=protocol_format,
        dilutions=dilutions,
        molarity_recipes=molarity_recipes,
        allow_network=allow_network,
    )


__all__ = [
    "audit_repository",
    "check_bio_reagents",
    "diff_curves_or_figures",
    "diff_paper_vs_reproduced_table",
    "extract_targets",
    "extract_vector_curves",
    "ingest_bundle",
    "ingest_jats",
    "lint_wetlab_protocol",
    "read_scientific_data",
    "render_page_png",
    "scan_pdf_security",
    "scan_workspace",
    "segment_page_panels",
    "verify_document_statistics",
    "verify_equations",
    "verify_formal_proof",
    "verify_spreadsheet",
]
