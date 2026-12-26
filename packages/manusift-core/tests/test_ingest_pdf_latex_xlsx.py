"""Tests for PDF (fast vs reproduction mode), LaTeX/tar.gz bomb guards, and XLSX/CSV/JSON ingest."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from pathlib import Path

import openpyxl
import pymupdf
import pytest
from manusift_core.ingest.latex import parse_latex
from manusift_core.ingest.pdf import parse_pdf
from manusift_core.ingest.xlsx import parse_data_file
from PIL import Image


def _make_png_bytes(width: int, height: int, seed: int) -> bytes:
    img = Image.new("RGB", (width, height), color=(seed % 200 + 20, (seed * 37) % 200 + 20, 120))
    px = img.load()
    for x in range(0, width, 4):
        for y in range(0, height, 4):
            px[x, y] = ((x * 7 + seed) % 255, (y * 11 + seed) % 255, (x + y) % 255)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_parse_pdf_reproduction_mode_skips_28_raster_cap_and_384px_downsample(
    tmp_path: Path,
) -> None:
    pdf_path = tmp_path / "many_figs.pdf"
    doc = pymupdf.open()
    # Add 32 distinct rasters across 4 pages plus one 520x520 raster
    big_png = _make_png_bytes(520, 520, seed=99)
    for p_idx in range(4):
        page = doc.new_page(width=600, height=800)
        page.insert_text((40, 40), f"Figure {p_idx + 1}. Sample results on page {p_idx + 1}.")
        if p_idx == 0:
            page.insert_image(pymupdf.Rect(40, 60, 260, 280), stream=big_png)
        for j in range(8):
            png = _make_png_bytes(96, 96, seed=p_idx * 10 + j + 1)
            col = j % 4
            row = j // 4
            rect = pymupdf.Rect(40 + col * 120, 320 + row * 120, 130 + col * 120, 410 + row * 120)
            page.insert_image(rect, stream=png)
    doc.save(pdf_path)
    doc.close()

    ws_repro = tmp_path / "ws_repro"
    parsed_repro = parse_pdf(
        pdf_path, "trace_repro", workspace_dir=ws_repro, figure_mode="reproduction"
    )
    assert parsed_repro.metadata["figure_mode"] == "reproduction"
    assert "rasters_capped_count" not in parsed_repro.metadata
    extracted_paths = [im.image_path for im in parsed_repro.images if im.image_path]
    assert len(extracted_paths) >= 32
    # Verify the 520x520 raster was saved at full resolution (not downsampled to <=384px)
    first_img = parsed_repro.images[0]
    assert first_img.image_path is not None
    with Image.open(first_img.image_path) as saved:
        assert max(saved.size) == 520

    ws_fast = tmp_path / "ws_fast"
    parsed_fast = parse_pdf(pdf_path, "trace_fast", workspace_dir=ws_fast, figure_mode="fast")
    assert parsed_fast.metadata["figure_mode"] == "fast"
    assert parsed_fast.metadata.get("rasters_capped_count", 0) > 0

    with pytest.raises(FileNotFoundError):
        parse_pdf("", "trace_empty")


def test_parse_latex_expands_inputs_and_extracts_tables_equations_figures(tmp_path: Path) -> None:
    sec_dir = tmp_path / "sections"
    sec_dir.mkdir()
    (sec_dir / "results.tex").write_text(
        r"""
\section{Experimental Results}\label{sec:res}
% Commented out \input{does_not_exist}
\begin{equation}\label{eq:loss}
\mathcal{L} = \frac{1}{N} \sum_{i=1}^{N} (y_i - \hat{y}_i)^2
\end{equation}
\begin{figure}
\includegraphics[width=0.8\linewidth]{figs/curve.pdf}
\caption{Training convergence curve.}
\label{fig:conv}
\end{figure}
\begin{table}
\caption{Benchmark table}
\label{tab:bench}
\begin{tabular}{lcc}
\toprule
Model & \multicolumn{1}{c}{Score} & Time (s) \\
\midrule
Base & 74.1 & 12.0 \\
Ours & \textbf{82.3} $\pm$ 0.5 & 11.4 \\
\bottomrule
\end{tabular}
\end{table}
""",
        encoding="utf-8",
    )
    main_tex = tmp_path / "main.tex"
    main_tex.write_text(
        r"""
\documentclass{article}
\title{Deterministic LaTeX Ingest}
\begin{document}
\begin{abstract}
We share code at \url{https://github.com/org/repo} and data at 10.5281/zenodo.999999.
\end{abstract}
\input{sections/results}
\end{document}
""",
        encoding="utf-8",
    )

    doc = parse_latex(main_tex, trace_id="trace_tex")
    assert doc.metadata["source_kind"] == "latex"
    assert doc.metadata["title"] == "Deterministic LaTeX Ingest"
    assert "sections/results.tex" in doc.metadata["expanded_files"]
    assert len(doc.metadata["sections"]) == 1
    assert doc.metadata["sections"][0]["label"] == "sec:res"
    assert len(doc.metadata["equations"]) == 1
    assert doc.metadata["equations"][0]["label"] == "eq:loss"
    assert len(doc.metadata["figures"]) == 1
    assert doc.metadata["figures"][0]["path"] == "figs/curve.pdf"
    assert "https://github.com/org/repo" in doc.metadata["urls"]
    assert "10.5281/zenodo.999999" in doc.metadata["dois"]
    assert len(doc.tables) == 1
    tbl = doc.tables[0]
    assert tbl.source_kind == "latex"
    assert tbl.headers == ["Model", "Score", "Time (s)"]
    assert tbl.rows[1][0] == "Ours"
    assert "82.3" in tbl.rows[1][1] and "±" in tbl.rows[1][1]


def test_parse_latex_tar_gz_valid_and_blocks_zip_slip_and_symlinks(tmp_path: Path) -> None:
    good_tar = tmp_path / "arxiv_paper.tar.gz"
    tex_bytes = (
        b"\\documentclass{article}\n\\title{Tarball Paper}\n\\begin{document}\n"
        b"\\section{Intro}\nHello world.\n\\end{document}\n"
    )
    with tarfile.open(good_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="main.tex")
        info.size = len(tex_bytes)
        tf.addfile(info, io.BytesIO(tex_bytes))

    doc = parse_latex(good_tar, trace_id="trace_tar")
    assert doc.metadata["title"] == "Tarball Paper"

    evil_tar = tmp_path / "evil_traversal.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="../escape.tex")
        info.size = len(tex_bytes)
        tf.addfile(info, io.BytesIO(tex_bytes))
    with pytest.raises(ValueError, match="Path traversal"):
        parse_latex(evil_tar, trace_id="trace_evil")

    sym_tar = tmp_path / "evil_symlink.tar.gz"
    with tarfile.open(sym_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="link.tex")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(ValueError, match="Unsafe tar member"):
        parse_latex(sym_tar, trace_id="trace_sym")


def test_parse_data_files_xlsx_csv_json_and_zip_slip_guard(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "Source_Data_Fig2.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "PanelA"
    ws.append(["Condition", "Mean", "SD"])
    ws.append(["Ctrl", 10.2, 1.1])
    ws.append(["Drug", 15.6, 1.4])
    ws["B2"].number_format = "0.00"
    wb.save(xlsx_path)

    xlsx_tables = parse_data_file(xlsx_path)
    assert len(xlsx_tables) == 1
    assert xlsx_tables[0].fig_name == "Fig.2"
    assert xlsx_tables[0].rows[0][1] == "10.20"
    assert xlsx_tables[0].row_source_numbers == [2, 3]

    csv_path = tmp_path / "metrics.csv"
    csv_path.write_text("Model,Acc\nA,90.1\nB,92.5\n", encoding="utf-8")
    csv_tables = parse_data_file(csv_path)
    assert len(csv_tables) == 1
    assert csv_tables[0].headers == ["Model", "Acc"]

    json_path = tmp_path / "records.json"
    json_path.write_text(json.dumps([{"Model": "A", "Acc": 90.1}]), encoding="utf-8")
    json_tables = parse_data_file(json_path)
    assert len(json_tables) == 1
    assert json_tables[0].rows == [["A", "90.1"]]

    # Zip-slip member inside companion zip is silently skipped without writing outside root
    from manusift_core.ingest.xlsx import discover_companion_files

    zip_path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("../escaped.csv", "a,b\n1,2\n")
        zf.writestr("safe.csv", "x,y\n3,4\n")
    extracted = discover_companion_files(tmp_path, extract_archives_to=tmp_path / "_unpack")
    names = {p.name for p in extracted}
    assert "safe.csv" in names
    assert "escaped.csv" not in names


def test_parse_pdf_uri_links_anchor_text_and_json_roundtrip(tmp_path: Path) -> None:
    from manusift_core.contracts import ParsedDoc
    from manusift_core.extract.artifact_links import extract_artifact_links

    pdf_path = tmp_path / "uri_links.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((72, 100), "See our code for reproduction.")
    link_rect = pymupdf.Rect(108, 86, 138, 106)
    page.insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": link_rect,
            "uri": "https://github.com/org/repo",
        }
    )
    # Duplicate annotation on the same page with empty anchor region should not duplicate entry
    page.insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(400, 700, 420, 710),
            "uri": "https://github.com/org/repo",
        }
    )
    doc.save(pdf_path)
    doc.close()

    parsed = parse_pdf(pdf_path, "trace_uri", workspace_dir=tmp_path / "ws")
    uri_links = parsed.metadata["pdf_uri_links"]
    assert len(uri_links) == 1
    assert uri_links[0]["uri"] == "https://github.com/org/repo"
    assert uri_links[0]["page"] == 0
    assert isinstance(uri_links[0]["bbox"], list) and len(uri_links[0]["bbox"]) == 4
    assert "code" in uri_links[0]["anchor_text"].lower()

    roundtripped = ParsedDoc.from_dict(json.loads(json.dumps(parsed.to_dict())))
    assert roundtripped.metadata["pdf_uri_links"] == uri_links

    res = extract_artifact_links(roundtripped)
    gh_links = [lk for lk in res["links"] if lk["url_or_path"] == "https://github.com/org/repo"]
    assert len(gh_links) == 1
    assert gh_links[0]["anchor"]["page"] == 0
    assert gh_links[0]["anchor"]["bbox"] == uri_links[0]["bbox"]
    assert "code" in gh_links[0]["anchor"]["excerpt"].lower()


def test_extract_artifact_links_rejoins_wrapped_urls_and_dois_without_gluing_prose() -> None:
    from manusift_core.contracts import ParsedDoc, TextBlock
    from manusift_core.extract.artifact_links import extract_artifact_links

    doc = ParsedDoc(
        trace_id="trace_wrap",
        source_path="paper.pdf",
        images=[],
        metadata={"source_kind": "pdf"},
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(10.0, 10.0, 300.0, 40.0),
                text="Code at https://example.org/data/\narchive-v2/results. Next sentence starts.",
            ),
            TextBlock(
                page=0,
                bbox=(10.0, 50.0, 300.0, 80.0),
                text="Dataset DOI 10.5281/\nzenodo.987654 is available.",
            ),
            TextBlock(
                page=0,
                bbox=(10.0, 90.0, 300.0, 110.0),
                text="Implementation hosted at https://github.com/",
            ),
            TextBlock(
                page=0,
                bbox=(10.0, 112.0, 300.0, 130.0),
                text="tensorflow/tensor2tensor. We train for 100k steps.",
            ),
            TextBlock(
                page=0,
                bbox=(10.0, 140.0, 300.0, 160.0),
                text="Complete URL https://huggingface.co/org/model\nAnd then ordinary prose continues.",
            ),
        ],
    )

    res = extract_artifact_links(doc)
    urls = [lk["url_or_path"] for lk in res["links"]]
    assert "https://example.org/data/archive-v2/results" in urls
    assert "https://doi.org/10.5281/zenodo.987654" in urls
    assert "https://github.com/tensorflow/tensor2tensor" in urls
    assert "https://huggingface.co/org/model" in urls
    assert "https://github.com" not in urls
    assert "https://github.com/" not in urls


def test_extract_artifact_links_canonical_dedup_and_prefix_stub_suppression() -> None:
    from manusift_core.contracts import ParsedDoc, TextBlock
    from manusift_core.extract.artifact_links import extract_artifact_links

    doc = ParsedDoc(
        trace_id="trace_dedup",
        source_path="paper.pdf",
        images=[],
        metadata={
            "source_kind": "pdf",
            "pdf_uri_links": [
                {
                    "uri": "http://arxiv.org/abs/1607.06450",
                    "page": 0,
                    "bbox": [10.0, 10.0, 80.0, 20.0],
                    "anchor_text": "LayerNorm",
                },
                {
                    "uri": "https://doi.org/10.5281/zenodo.12345",
                    "page": 0,
                    "bbox": [10.0, 30.0, 90.0, 40.0],
                    "anchor_text": "Zenodo archive",
                },
            ],
        },
        text_blocks=[
            TextBlock(
                page=0,
                bbox=(10.0, 50.0, 300.0, 80.0),
                text="Refs: arXiv:1607.06450 and 10.5281/zenodo.12345.",
            ),
            TextBlock(
                page=0,
                bbox=(10.0, 90.0, 300.0, 110.0),
                text="See https://github.com/ and also https://github.com/org/repo.",
            ),
        ],
    )

    res = extract_artifact_links(doc)
    urls = [lk["url_or_path"] for lk in res["links"]]
    assert urls == [
        "http://arxiv.org/abs/1607.06450",
        "https://doi.org/10.5281/zenodo.12345",
        "https://github.com/org/repo",
    ]
    assert res["links"][0]["anchor"]["excerpt"] == "LayerNorm"
    assert res["links"][1]["anchor"]["excerpt"] == "Zenodo archive"
