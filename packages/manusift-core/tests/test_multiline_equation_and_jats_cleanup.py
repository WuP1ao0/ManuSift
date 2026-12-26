"""Regression tests for multi-line LaTeX/JATS ingest and SymPy equation normalization."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from manusift_core.ingest.jats import parse_jats_xml
from manusift_core.ingest.latex import extract_latex_structure
from manusift_core.verify.equation_verifier import normalize_math_expr, verify_equations

_SAMPLE_JATS = """<?xml version="1.0" encoding="UTF-8"?>
<article xmlns:xlink="http://www.w3.org/1999/xlink">
  <front><article-meta>
    <article-id pub-id-type="doi">10.1000/demo</article-id>
    <title-group><article-title>Demo</article-title></title-group>
  </article-meta></front>
  <body><sec id="s1"><title>Methods</title>
    <disp-formula id="eq1">
      <tex-math><![CDATA[\\documentclass[12pt]{minimal} \\usepackage{amsmath}
        \\begin{document}\\[F = m \\cdot a\\]\\end{document}]]></tex-math>
    </disp-formula>
    <disp-formula id="eq2">
      <tex-math><![CDATA[\\documentclass[12pt]{minimal}
        \\begin{document}\\(E = m c^2\\)\\end{document}]]></tex-math>
    </disp-formula>
    <disp-formula id="eq3">
      <tex-math><![CDATA[\\documentclass[12pt]{minimal} \\usepackage{amsmath}
        \\begin{document}$$\\phi_{m+1}=F\\left(D(m)\\right),$$\\end{document}]]></tex-math>
    </disp-formula>
    <table-wrap id="t1"><label>Table 1</label>
      <table><thead><tr><th>Metric</th><th>Mixed</th></tr></thead>
      <tbody><tr>
        <td>U-PBD \\documentclass[12pt]{minimal} \\usepackage{amsmath} 87.1</td>
        <td>Score \\documentclass[12pt]{minimal} \\usepackage{amsmath} \\setlength{\\oddsidemargin}{-69pt} \\begin{document}$87.1$\\end{document} (%) vs \\documentclass[12pt]{minimal} \\begin{document}$85.0$\\end{document}</td>
      </tr></tbody>
      </table>
    </table-wrap>
  </sec></body>
</article>
"""


def test_latex_multi_line_align_and_display_math_splitting() -> None:
    tex = r"""
    \begin{align*}
      \mathrm{MultiHead}(Q, K, V) &= \mathrm{Concat}(\mathrm{head_1}, \mathrm{head_2})W^O\\
      \text{where}~\mathrm{head_i} &= \mathrm{Attention}(QW^Q_i, KW^K_i, VW^V_i)\\
    \end{align*}
    \[
      PE_{(pos,2i)} = \sin(pos / 10000^{2i/d_{\text{model}}}) \\
      PE_{(pos,2i+1)} = \cos(pos / 10000^{2i/d_{\text{model}}})
    \]
    $$\mathrm{FFN}(x)=\max(0, xW_1 + b_1) W_2 + b_2$$
    We define $y_{\text{inline}} = a x + b$ in prose.
    \begin{figure}[t]
      \caption{Curve with inline math $z_{\text{fig}} = a_{\text{fig}} + b_{\text{fig}}$ ignored.}
    \end{figure}
    \begin{table}[t]
      \begin{tabularx}{\linewidth}{|l|c|c|}
        Model & Score & Delta \\ \hline
        \multirow{2}{*}{\vspace{-1mm}Base} & \textbf{88.55} & 87.1\pm.0 \\
      \end{tabularx}
    \end{table}
    """
    struct = extract_latex_structure(tex, source_path="demo.tex")
    eqs = struct["equations"]
    assert len(eqs) == 6
    assert sum(1 for e in eqs if "FFN" in e["clean_latex"]) == 1
    assert any(e["env"] == "inline_math" and "y_{\\text{inline}}" in e["clean_latex"] for e in eqs)
    for eq in eqs:
        assert eq["latex"] == eq["clean_latex"]
        assert eq["clean_latex"]
        assert "z_{\\text{fig}}" not in eq["clean_latex"]
    assert any("MultiHead" in e["clean_latex"] and "where" not in e["clean_latex"] for e in eqs)
    assert any(e["clean_latex"].startswith(r"\mathrm{head_i}") for e in eqs)
    assert len(struct["tables"]) == 1
    assert struct["tables"][0].rows == [["Base", "88.55", "87.1±0.0"]]


def test_jats_math_unwrapping_and_table_cell_cleanup(tmp_path: Path) -> None:
    xml_path = tmp_path / "demo.nxml"
    xml_path.write_text(_SAMPLE_JATS, encoding="utf-8")
    doc = parse_jats_xml(xml_path)
    eq1, eq2, eq3 = doc.metadata["equations"]
    assert eq1["clean_latex"] == r"F = m \cdot a"
    assert eq1["latex"] == eq1["clean_latex"]
    assert r"\documentclass" in eq1["raw_latex"]
    assert eq2["clean_latex"] == r"E = m c^2"
    assert eq3["clean_latex"] == r"\phi_{m+1}=F\left(D(m)\right),"
    assert "documentclass" not in eq3["clean_latex"]
    assert "$$" not in eq3["clean_latex"]
    assert doc.tables[0].rows[0][0] == "U-PBD 87.1"
    assert doc.tables[0].rows[0][1] == "Score 87.1 (%) vs 85.0"


def test_normalizer_nested_macros_scripts_and_side_conditions() -> None:
    assert normalize_math_expr(r"\mathbf{\hat{x}} + \mathcal{L} + \mathbb{R}") == "x + L + R"
    assert normalize_math_expr(r"\tilde{y} + \bar{z} + \operatorname{softmax}(x)") == (
        "y + z + softmax(x)"
    )
    assert normalize_math_expr(r"d_{\text{model}}") == "d_model"
    assert normalize_math_expr(r"W_i^Q") == "W_i**Q"
    assert normalize_math_expr(r"PE_{(pos,2i)}") == "PE_pos_2i"
    assert normalize_math_expr(r"y = F(x) + x, && \mathbf{E} \in \mathbb{R}^{n}") == (
        "y = F(x) + x"
    )
    assert "Eq(n_i, j" in normalize_math_expr(r"{\text{Pr}}\left({n}_{i}=j\right)")
    assert "Eq(z_m_1, s)" in normalize_math_expr(r"\chi(z_{m+1}=s)")
    assert "where" not in normalize_math_expr(
        r"\mathrm{MultiHead}(Q) &= \mathrm{Concat}(a) \\ \text{where}~\mathrm{head_i} &= b"
    )
    wrapped = (
        r"\documentclass[12pt]{minimal} \usepackage{amsmath} "
        r"\begin{document}$$y = \mathbf{x}.$$\end{document}"
    )
    assert normalize_math_expr(wrapped) == "y = x"


def test_verify_equations_schema_keys_nested_eq_and_standalone_parse() -> None:
    attention = r"\mathrm{Attention}(Q, K, V) = \mathrm{softmax}(\frac{QK^T}{\sqrt{d_k}})V"
    for key in ("clean_latex", "raw_latex", "latex", "raw_text", "expr"):
        res = verify_equations([{key: attention}])
        assert not res["results"][0]["status"].startswith("unverifiable"), key

    res = verify_equations(
        [
            {
                "id": "indicator",
                "clean_latex": (
                    r"\phi_{m+1}=\sum\nolimits_{s=1}^SF(D^{(s)}\left(m\right))"
                    r"\cdot\chi(z_{m+1}=s)"
                ),
            },
            {
                "id": "binomial_cond",
                "clean_latex": (
                    r"{\text{Pr}}\left({n}_{i}=j\right)="
                    r"\left(\begin{array}{c}n\\ j\end{array}\right)E\left[{p}_{i}^{j}\right],"
                    r" j=\mathrm{0,1},\dots ,n,"
                ),
            },
            {
                "id": "max_obj",
                "clean_latex": (
                    r"\max_{\Phi} \sum_{t=1}^{|y|} \text{log}"
                    r"\left( P_{\Phi}(y_{t} | x, y_{<t}) \right)"
                ),
            },
        ]
    )
    assert all(not r["status"].startswith("unverifiable") for r in res["results"])
    assert res["results"][2]["status"] == "parsed_unverified"
    assert res["results"][2]["checks"]["parse"]["equivalent"] is None


def test_l1_lazy_import_purity() -> None:
    code = (
        "import sys, manusift_core, manusift_core.api; "
        "bad={'sympy','pint','lxml','cv2','numpy','scipy','pymupdf','fitz',"
        "'openpyxl','pdfplumber','pikepdf','PIL'}; "
        "found=sorted(bad & set(sys.modules)); "
        "assert not found, f'Eager heavy imports detected: {found}'"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr or proc.stdout
