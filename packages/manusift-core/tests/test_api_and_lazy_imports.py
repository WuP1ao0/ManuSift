"""Tests for Layer 1 lazy-import isolation, required api.py facade signatures, and contracts."""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest
from manusift_core import (
    CoreConfig,
    ExtractedImage,
    ExtractedTable,
    ParsedDoc,
    TextBlock,
    __version__,
    api,
    get_settings,
    use_config,
)
from manusift_core.remote_retry import (
    AuthError,
    BadRequest,
    RateLimited,
    ServerError_,
    classify_status,
    remote_call,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
HEAVY_LIBS = {
    "cv2",
    "scipy",
    "skimage",
    "pymupdf",
    "fitz",
    "openpyxl",
    "pdfplumber",
    "pikepdf",
    "torch",
    "easyocr",
    "numpy",
    "PIL",
    "imagehash",
    "sympy",
    "pint",
    "lxml",
}


def test_fresh_subprocess_zero_heavy_imports() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(REPO_ROOT / "packages" / "manusift-primitives" / "src"),
            str(REPO_ROOT / "packages" / "manusift-core" / "src"),
        ]
    )
    code = (
        "import sys, manusift_core, manusift_core.api; "
        f"bad = {sorted(HEAVY_LIBS)!r}; "
        "loaded = sorted(set(bad) & set(sys.modules)); "
        "assert not loaded, f'Heavy modules eagerly loaded: {loaded}'; "
        "print('OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "OK" in proc.stdout


def test_required_api_facade_exact_signatures() -> None:
    expected: dict[str, list[str]] = {
        "ingest_bundle": [
            "pdf_path",
            "companion_paths",
            "latex_path",
            "figure_mode",
            "check_prompt_injection",
            "jats_path",
        ],
        "ingest_jats": ["jats_path", "companion_paths"],
        "read_scientific_data": ["file_path", "max_rows", "max_cols", "key"],
        "scan_workspace": ["folder_path", "max_depth", "max_entries"],
        "audit_repository": ["repo_path", "paper_params"],
        "extract_targets": ["doc_dict"],
        "diff_paper_vs_reproduced_table": [
            "paper_table",
            "reproduced_source",
            "key_cols",
            "rtol",
            "atol",
            "allow_transpose",
            "allow_pct_scale",
        ],
        "verify_spreadsheet": ["xlsx_path", "paper_text_blocks"],
        "verify_document_statistics": ["doc_dict"],
        "verify_equations": ["equations", "checks", "symbol_units"],
        "verify_formal_proof": [
            "project_path",
            "prover",
            "target_theorems",
            "run_kernel",
            "timeout_s",
        ],
        "diff_curves_or_figures": [
            "mode",
            "target_points",
            "reproduced_points",
            "target_img_path",
            "reproduced_img_path",
            "pdf_path",
            "page_0idx",
            "rmse_max",
            "dtw_max",
            "r2_min",
            "ssim_min",
        ],
        "render_page_png": ["pdf_path", "page_0idx", "dpi", "bbox"],
        "segment_page_panels": ["pdf_path", "page_0idx", "dpi"],
        "extract_vector_curves": ["pdf_path", "page_0idx"],
        "check_bio_reagents": ["doc_dict"],
        "scan_pdf_security": ["pdf_path"],
    }
    assert __version__ == "0.4.0"
    for fn_name, expected_params in expected.items():
        fn = getattr(api, fn_name, None)
        assert callable(fn), f"Missing facade function manusift_core.api.{fn_name}"
        actual_params = list(inspect.signature(fn).parameters.keys())
        assert actual_params == expected_params, (
            f"Signature mismatch for api.{fn_name}: {actual_params} != {expected_params}"
        )


def test_contracts_json_roundtrip_and_config_scoping(tmp_path: Path) -> None:
    doc = ParsedDoc(
        trace_id="bndl_1234567890abcdef",
        source_path=str(tmp_path / "paper.pdf"),
        text_blocks=[TextBlock(page=0, bbox=(1.0, 2.0, 3.0, 4.0), text="Table 1 results.")],
        images=[
            ExtractedImage(
                page=0,
                index=0,
                xref=12,
                phash="0123456789abcdef",
                width=200,
                height=150,
                bytes_size=4096,
                bbox=(10.0, 20.0, 210.0, 170.0),
            )
        ],
        metadata={"title": "Test Paper"},
        tables=[
            ExtractedTable(
                table_id="t1",
                source_kind="csv",
                source_path=str(tmp_path / "t1.csv"),
                sheet_name="",
                source_index=0,
                headers=["Model", "Accuracy (%)"],
                rows=[["Ours", "91.2 ± 0.3"]],
                pdf_page=0,
                row_source_numbers=[2],
            )
        ],
    )
    payload = doc.to_dict()
    restored = ParsedDoc.from_dict(payload)
    assert restored == doc
    assert restored.page_count == 1

    assert get_settings().figure_mode == "reproduction"
    with use_config(CoreConfig(figure_mode="fast", cache_dir=tmp_path)):
        assert get_settings().figure_mode == "fast"
        assert get_settings().workspace_dir == tmp_path
    assert get_settings().figure_mode == "reproduction"


def test_remote_retry_backoff_and_classification() -> None:
    assert classify_status(503) is ServerError_
    assert classify_status(429) is RateLimited
    assert classify_status(401) is AuthError
    assert classify_status(400) is BadRequest

    calls = 0

    @remote_call("unit_test", max_attempts=3, multiplier=0.001, max_wait=0.01)
    def flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 2:
            raise RateLimited("429")
        return "ok"

    assert flaky() == "ok"
    assert calls == 2


def test_ingest_bundle_and_extract_targets_end_to_end(tmp_path: Path) -> None:
    tex = tmp_path / "paper.tex"
    tex.write_text(
        r"""
\documentclass{article}
\title{Reproducible Benchmark Study}
\begin{document}
\section{Results}
Code is available at https://github.com/example/repro-study and Zenodo 10.5281/zenodo.1234567.
We observed a significant effect, t(28) = 2.45, p = 0.021.
\begin{table}
\caption{Main accuracy comparison}
\label{tab:main}
\begin{tabular}{lcc}
\toprule
Method & Accuracy (\%) & F1 \\
\midrule
Baseline & 81.4 & 0.79 \\
Ours & \textbf{88.5} $\pm$ 0.4 & 0.86 \\
\bottomrule
\end{tabular}
\end{table}
\end{document}
""",
        encoding="utf-8",
    )
    csv_path = tmp_path / "extra.csv"
    csv_path.write_text("Metric,Score\nAUC,0.94\n", encoding="utf-8")

    bundle = api.ingest_bundle(latex_path=str(tex), companion_paths=[str(csv_path)])
    assert set(bundle.keys()) == {"doc", "artifact_links", "prompt_injection", "coverage"}
    assert len(bundle["doc"]["tables"]) == 2
    assert any(
        "github.com/example/repro-study" in lk["url_or_path"] for lk in bundle["artifact_links"]
    )
    assert bundle["prompt_injection"]["flagged"] is False

    targets = api.extract_targets(bundle["doc"])
    assert targets["summary"]["table_count"] == 2
    assert targets["summary"]["target_cell_count"] >= 4
    assert targets["summary"]["stat_claim_count"] >= 1
    assert any(
        c["numeric_value"] == pytest.approx(88.5) and c["uncertainty_value"] == pytest.approx(0.4)
        for c in targets["target_cells"]
    )
