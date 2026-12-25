"""Tests for P2-01: lossless JATS XML ingest, upgraded LaTeX macros/highlights, and sci_data readers."""

from __future__ import annotations

import gzip
import importlib.util
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from manusift_core import api
from manusift_core.ingest.jats import parse_jats_xml
from manusift_core.ingest.latex import expand_latex_macros, parse_latex
from manusift_core.ingest.sci_data import read_scientific_data
from scipy.io import savemat

SAMPLE_JATS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink"
         xmlns:mml="http://www.w3.org/1998/Math/MathML"
         article-type="research-article">
  <front>
    <journal-meta>
      <journal-title-group>
        <journal-title>eLife Open Science</journal-title>
      </journal-title-group>
    </journal-meta>
    <article-meta>
      <article-id pub-id-type="doi">10.7554/eLife.99999</article-id>
      <article-id pub-id-type="pmid">39123456</article-id>
      <article-id pub-id-type="pmc">11223344</article-id>
      <title-group>
        <article-title>Deterministic Benchmarking of <italic>In Silico</italic> Pathways</article-title>
      </title-group>
      <contrib-group>
        <contrib contrib-type="author">
          <name><surname>Lovelace</surname><given-names>Ada</given-names></name>
        </contrib>
        <contrib contrib-type="author">
          <name><surname>Turing</surname><given-names>Alan</given-names></name>
        </contrib>
      </contrib-group>
      <pub-date pub-type="epub">
        <day>7</day><month>3</month><year>2025</year>
      </pub-date>
      <permissions>
        <license license-type="open-access" xlink:href="https://creativecommons.org/licenses/by/4.0/">
          <license-p>This article is distributed under CC-BY 4.0.</license-p>
        </license>
      </permissions>
      <abstract>
        <p>We validate cell line RRID:CVCL_0030 and antibody RRID:AB_2215690 across cohorts.</p>
      </abstract>
      <funding-group>
        <award-group>
          <funding-source>NIH NIGMS</funding-source>
          <award-id>R01GM123456</award-id>
        </award-group>
      </funding-group>
    </article-meta>
  </front>
  <body>
    <sec id="s1" sec-type="methods">
      <title>Methods</title>
      <p>Code is hosted at <ext-link ext-link-type="uri" xlink:href="https://github.com/example/pathway-repro">GitHub</ext-link>
         and archived at <uri>https://zenodo.org/records/7654321</uri>.</p>
      <disp-formula id="equ1">
        <label>(1)</label>
        <tex-math><![CDATA[F = m \\cdot a]]></tex-math>
        <mml:math><mml:mi>F</mml:mi><mml:mo>=</mml:mo><mml:mi>m</mml:mi><mml:mi>a</mml:mi></mml:math>
      </disp-formula>
      <sec id="s1-1">
        <title>Cohort Table</title>
        <p>Results appear in Table 1.</p>
        <table-wrap id="table1">
          <label>Table 1</label>
          <caption><title>Multi-cohort accuracy with grouped spans</title></caption>
          <table>
            <thead>
              <tr>
                <th rowspan="2">Group</th>
                <th rowspan="2">Model</th>
                <th colspan="2">Metrics (%)</th>
              </tr>
              <tr>
                <th>Acc</th>
                <th>F1</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td rowspan="2">Vision</td>
                <td>Baseline</td>
                <td>81.2</td>
                <td>79.5</td>
              </tr>
              <tr>
                <td>Ours</td>
                <td><bold>92.4</bold></td>
                <td>91.0</td>
              </tr>
            </tbody>
          </table>
          <table-wrap-foot><p>Bold denotes best result.</p></table-wrap-foot>
        </table-wrap>
      </sec>
    </sec>
  </body>
  <back>
    <sec sec-type="data-availability" id="s-das">
      <title>Data availability</title>
      <p>All processed datasets are deposited at https://zenodo.org/records/7654321.</p>
      <supplementary-material id="supp1" xlink:href="elife-99999-supp1.xlsx" mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet">
        <label>Supplementary file 1</label>
        <caption><p>Source data for Table 1.</p></caption>
      </supplementary-material>
    </sec>
  </back>
</article>
"""


def test_parse_jats_xml_lossless_tables_equations_rrids_and_links(tmp_path: Path) -> None:
    xml_path = tmp_path / "article.nxml"
    xml_path.write_text(SAMPLE_JATS_XML, encoding="utf-8")

    doc = parse_jats_xml(xml_path, trace_id="bndl_jats_test")
    meta = doc.metadata
    assert meta["source_kind"] == "jats_xml"
    assert meta["parser_tier"] == "jats_xml_lossless"
    assert "Deterministic Benchmarking" in meta["title"]
    assert meta["doi"] == "10.7554/eLife.99999"
    assert meta["pmid"] == "39123456"
    assert meta["pmcid"] == "PMC11223344"
    assert meta["pub_date"] == "2025-03-07"
    assert meta["authors"] == ["Ada Lovelace", "Alan Turing"]
    assert meta["journal"] == "eLife Open Science"
    assert "CC-BY 4.0" in meta["license"]
    assert len(meta["funding"]) == 1
    assert "R01GM123456" in meta["funding"][0]["award_ids"]

    # Structured section hierarchy & data availability
    sec_titles = [s["title"] for s in meta["sections"]]
    assert "Methods" in sec_titles
    assert "Cohort Table" in sec_titles
    assert "zenodo.org/records/7654321" in meta["data_availability_text"]

    # Lossless HTML table respecting colspan + rowspan + bold highlights
    assert len(doc.tables) == 1
    tbl = doc.tables[0]
    assert tbl.source_kind == "jats_xml"
    assert tbl.headers == ["Group", "Model", "Metrics (%) / Acc", "Metrics (%) / F1"]
    assert tbl.rows == [
        ["Vision", "Baseline", "81.2", "79.5"],
        ["Vision", "Ours", "92.4", "91.0"],
    ]
    assert any(
        hc["row_idx"] == 1 and hc["col_idx"] == 2 and hc["style"] == "bold"
        for hc in tbl.highlighted_cells
    )
    assert meta["tables_meta"][0]["label"] == "Table 1"
    assert "Multi-cohort accuracy" in meta["tables_meta"][0]["caption"]

    # Equations (<disp-formula> with tex-math + MathML)
    assert len(meta["equations"]) == 1
    assert "F = m" in meta["equations"][0]["raw_latex"]
    assert "<mml:math" in meta["equations"][0]["mathml"]

    # Links, supplementary material, and RRIDs
    link_targets = {lk["target"] for lk in meta["jats_links"]}
    assert "https://github.com/example/pathway-repro" in link_targets
    assert "https://zenodo.org/records/7654321" in link_targets
    assert "elife-99999-supp1.xlsx" in link_targets
    assert set(meta["rrids"]) == {"RRID:CVCL_0030", "RRID:AB_2215690"}

    # Facade api.ingest_jats & auto-detection in api.ingest_bundle
    bundle_via_jats = api.ingest_jats(str(xml_path))
    assert bundle_via_jats["doc"]["metadata"]["source_kind"] == "jats_xml"
    assert bundle_via_jats["prompt_injection"]["skipped"] is True

    bundle_auto_nxml = api.ingest_bundle(pdf_path=str(xml_path))
    assert bundle_auto_nxml["doc"]["metadata"]["source_kind"] == "jats_xml"


def test_parse_jats_xml_blocks_xxe_entity_resolution(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET_VALUE", encoding="utf-8")
    xxe_xml = f"""<?xml version="1.0"?>
<!DOCTYPE article [
  <!ENTITY leak SYSTEM "{secret.as_uri()}">
]>
<article><front><article-meta><title-group><article-title>&leak;</article-title></title-group></article-meta></front></article>
"""
    xml_path = tmp_path / "xxe.xml"
    xml_path.write_text(xxe_xml, encoding="utf-8")

    # lxml with resolve_entities=False either leaves entity unexpanded or raises XMLSyntaxError
    try:
        doc = parse_jats_xml(xml_path)
    except Exception:  # noqa: BLE001
        return
    assert "TOP_SECRET_VALUE" not in doc.metadata["title"]
    assert all("TOP_SECRET_VALUE" not in b.text for b in doc.text_blocks)


def test_source_first_precedence_latex_over_jats_over_pdf(tmp_path: Path) -> None:
    tex = tmp_path / "paper.tex"
    tex.write_text(
        r"\documentclass{article}\title{LaTeX Wins}\begin{document}Hi.\end{document}",
        encoding="utf-8",
    )
    xml = tmp_path / "paper.nxml"
    xml.write_text(SAMPLE_JATS_XML, encoding="utf-8")

    bundle = api.ingest_bundle(
        latex_path=str(tex), jats_path=str(xml), check_prompt_injection=False
    )
    assert bundle["doc"]["metadata"]["source_kind"] == "latex"
    assert bundle["doc"]["metadata"]["title"] == "LaTeX Wins"


def test_latex_macro_expansion_bold_underline_highlights_and_latexml_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    tex_src = r"""
\documentclass{article}
\newcommand{\ours}{ManuNet}
\renewcommand{\ours}{ManuNet-v2}
\newcommand{\best}[1]{\textbf{#1}}
\newcommand{\second}[1]{\underline{#1}}
\newcommand{\loss}{\mathcal{L}_{\text{repro}}}
\title{Evaluating \ours{} on Benchmarks}
\begin{document}
\section{Method}\label{sec:method}
Our objective is:
\begin{align}\label{eq:obj}
\loss &= \frac{1}{N}\sum_{i=1}^N (y_i - \hat{y}_i)^2
\end{align}
\[
z = \alpha x + \beta \label{eq:disp}
\]
\begin{table}
\caption{Comparison with \ours{} bold and underline highlights.}
\label{tab:results}
\begin{tabular}{lccc}
\toprule
Model & Acc (\%) & F1 & Latency (ms) \\
\midrule
Baseline & \second{81.2} & 0.79 & {\bf 4.1} \\
\ours{} & \best{93.7} & \textbf{\underline{0.92}} & 4.5 \\
\bottomrule
\end{tabular}
\end{table}
\end{document}
"""
    expanded, report = expand_latex_macros(tex_src)
    assert "ManuNet-v2" in expanded
    assert r"\textbf{93.7}" in expanded
    assert report["replacements"] >= 5
    assert set(report["defined"]) >= {"ours", "best", "second", "loss"}

    tex_path = tmp_path / "macros.tex"
    tex_path.write_text(tex_src, encoding="utf-8")
    doc = parse_latex(tex_path, trace_id="trace_macro")

    assert doc.metadata["parser_tier"] == "latex_native"
    assert doc.metadata["latexml"]["available"] is False
    assert doc.metadata["title"] == "Evaluating ManuNet-v2 on Benchmarks"
    assert len(doc.metadata["equations"]) == 2
    assert doc.metadata["equations"][0]["label"] == "eq:obj"
    assert doc.metadata["equations"][0]["numbered"] is True
    assert r"\mathcal{L}" in doc.metadata["equations"][0]["clean_latex"]
    assert doc.metadata["equations"][1]["env"] == "display_bracket"
    assert doc.metadata["equations"][1]["numbered"] is False

    assert len(doc.tables) == 1
    tbl = doc.tables[0]
    assert tbl.rows[1][0] == "ManuNet-v2"
    assert tbl.rows[1][1] == "93.7"
    hl_map = {(h["row_idx"], h["col_idx"]): h["style"] for h in tbl.highlighted_cells}
    assert hl_map[(0, 1)] == "underline"
    assert hl_map[(0, 3)] == "bold"
    assert hl_map[(1, 1)] == "bold"
    assert hl_map[(1, 2)] == "bold_underline"
    assert doc.metadata["tables_meta"][0]["label"] == "tab:results"
    assert "ManuNet-v2" in doc.metadata["tables_meta"][0]["caption"]


def test_sci_data_csv_gz_jsonl_gz_truncation_and_bomb_guard(tmp_path: Path) -> None:
    csv_gz = tmp_path / "metrics.csv.gz"
    lines = ["id,c1,c2,c3,c4"] + [f"{i},{i * 1.5},{i * 2},val_{i},99" for i in range(25)]
    with gzip.open(csv_gz, "wb") as fh:
        fh.write(("\n".join(lines) + "\n").encode("utf-8"))

    res = api.read_scientific_data(str(csv_gz), max_rows=5, max_cols=3)
    assert res["status"] == "ok"
    assert res["format"] == "csv.gz"
    assert res["schema"]["columns"] == ["id", "c1", "c2"]
    assert len(res["preview_rows"]) == 5
    assert res["truncated"] is True
    assert set(res["truncation_reasons"]) == {"truncated_rows", "truncated_cols"}
    assert len(res["truncation_events"]) == 2
    assert res["summary_stats"]["c1"]["min"] == pytest.approx(0.0)
    assert res["summary_stats"]["c1"]["max"] == pytest.approx(6.0)

    # Bomb guard triggers deterministically when decompressed cap exceeded
    with pytest.raises(ValueError, match="bomb guard"):
        read_scientific_data(csv_gz, max_rows=100, max_decompressed_bytes=64)

    # .jsonl.gz bounded read
    jsonl_gz = tmp_path / "records.jsonl.gz"
    recs = [json.dumps({"step": i, "loss": round(1.0 / (i + 1), 4)}) for i in range(10)]
    with gzip.open(jsonl_gz, "wb") as fh:
        fh.write(("\n".join(recs) + "\n").encode("utf-8"))
    jres = read_scientific_data(jsonl_gz, max_rows=3, max_cols=10)
    assert jres["status"] == "ok"
    assert jres["format"] == "jsonl.gz"
    assert len(jres["preview_rows"]) == 3
    assert jres["truncated"] is True
    assert "truncated_rows" in jres["truncation_reasons"]


def test_sci_data_npz_allow_pickle_false_and_mat_and_optional_deps(tmp_path: Path) -> None:
    # Safe numeric .npz with NaNs and truncation honesty
    npz_path = tmp_path / "arrays.npz"
    a = np.arange(60, dtype=np.float64).reshape(10, 6)
    a[0, 0] = np.nan
    b = np.array([1, 2, 3], dtype=np.int32)
    np.savez(npz_path, alpha=a, beta=b)

    res = read_scientific_data(npz_path, max_rows=4, max_cols=3, key="alpha")
    assert res["status"] == "ok"
    assert res["format"] == "npz"
    assert res["allow_pickle"] is False
    assert res["selected_key"] == "alpha"
    assert res["schema"]["keys"] == ["alpha", "beta"]
    assert len(res["preview_rows"]) == 4
    assert len(res["preview_rows"][0]) == 3
    assert res["summary_stats"]["alpha"]["nan_count"] == 1
    assert res["truncated"] is True
    assert set(res["truncation_reasons"]) == {"truncated_rows", "truncated_cols"}

    # Object-dtype .npz MUST be rejected cleanly by allow_pickle=False (MS004)
    obj_npz = tmp_path / "unsafe_object.npz"
    np.savez(obj_npz, payload=np.array([{"x": 1}], dtype=object))
    obj_res = read_scientific_data(obj_npz)
    assert obj_res["status"] == "error"
    assert obj_res["error_code"] == "UNSAFE_PICKLE_REJECTED"
    assert obj_res["allow_pickle"] is False

    # .mat reader via scipy.io
    mat_path = tmp_path / "sim.mat"
    savemat(
        mat_path, {"signal": np.linspace(0.0, 10.0, 20).reshape(5, 4), "count": np.array([[7]])}
    )
    mres = read_scientific_data(mat_path, max_rows=2, max_cols=2, key="signal")
    assert mres["status"] == "ok"
    assert mres["format"] == "mat"
    assert sorted(mres["schema"]["variables"]) == ["count", "signal"]
    assert len(mres["preview_rows"]) == 2
    assert len(mres["preview_rows"][0]) == 2
    assert mres["truncated"] is True
    assert mres["summary_stats"]["signal"]["min"] == pytest.approx(0.0)
    assert mres["summary_stats"]["signal"]["max"] == pytest.approx(10.0)

    # .parquet / .h5 graceful missing_optional_dep when optional deps are not installed
    if importlib.util.find_spec("pyarrow") is None:
        pq_path = tmp_path / "dummy.parquet"
        pq_path.write_bytes(b"PAR1")
        pq_res = read_scientific_data(pq_path)
        assert pq_res["status"] == "missing_optional_dep"
        assert pq_res["install_hint"] == "manusift-core[sci]"

    if importlib.util.find_spec("h5py") is None:
        h5_path = tmp_path / "dummy.h5"
        h5_path.write_bytes(b"\x89HDF\r\n\x1a\n")
        h5_res = read_scientific_data(h5_path)
        assert h5_res["status"] == "missing_optional_dep"
        assert h5_res["install_hint"] == "manusift-core[sci]"
