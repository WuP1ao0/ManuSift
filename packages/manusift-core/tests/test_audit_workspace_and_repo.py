"""Tests for workspace scanner and static repository auditor (Tier-0 ROI M04)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pymupdf
from manusift_core import api
from manusift_primitives.escalation import EscalationCode
from manusift_primitives.schemas import RepoAuditReport


def test_scan_workspace_classifies_all_reproduction_asset_types(tmp_path: Path) -> None:
    # Create valid primary PDF, supplementary PDF, and invalid PDF
    for fname in ("manuscript_main.pdf", "Supplementary_Info_S1.pdf"):
        doc = pymupdf.open()
        doc.new_page()
        doc.save(tmp_path / fname)
        doc.close()
    (tmp_path / "corrupt.pdf").write_text("NOT A PDF", encoding="utf-8")

    (tmp_path / "paper.tex").write_text(r"\documentclass{article}", encoding="utf-8")
    (tmp_path / "table1.csv").write_text("k,v\na,1\n", encoding="utf-8")
    (tmp_path / "embeddings.parquet").write_bytes(b"PAR1dummy")
    (tmp_path / "train.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "analysis.R").write_text("x <- 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (tmp_path / "Dockerfile").write_text("FROM python:3.12\n", encoding="utf-8")

    with zipfile.ZipFile(tmp_path / "supp_data.zip", "w") as zf:
        zf.writestr("nested/results.csv", "m,v\n1,2\n")

    # Junk directory should be ignored
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    res = api.scan_workspace(str(tmp_path))
    assert res["primary_pdf"]["name"] == "manuscript_main.pdf"
    assert len(res["supplementary_pdfs"]) == 1
    assert any(item["name"] == "paper.tex" for item in res["latex_sources"])
    assert len(res["companion_tables"]) == 2  # table1.csv + supp_data.zip
    assert any(item["name"] == "embeddings.parquet" for item in res["scientific_data"])
    assert {item["name"] for item in res["code_files"]} == {"train.py", "analysis.R"}
    assert {item["name"] for item in res["env_manifests"]} == {"pyproject.toml", "Dockerfile"}
    assert "invalid_pdf_skipped" in res["warnings"]


def test_audit_repository_imports_hazards_notebook_and_param_conflicts(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\ndependencies = ["numpy>=1.26", "opencv-python-headless>=4.8"]\n',
        encoding="utf-8",
    )
    (tmp_path / "DESCRIPTION").write_text("Package: demo\nImports: dplyr\n", encoding="utf-8")

    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "base.yaml").write_text(
        "optimizer:\n  lr: 0.0005\n  batch_size: 32\n",
        encoding="utf-8",
    )

    (tmp_path / "train.py").write_text(
        """
import argparse
import cv2
import numpy as np
import einops
import scipy

DATA_PATH = "/home/author/datasets/cifar100"
DEVICE = "cuda:2"

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--epochs", type=int, default=50)
    args = parser.parse_args()
    vals = np.random.randn(10)
    return vals, args

if __name__ == "__main__":
    main()
""",
        encoding="utf-8",
    )

    (tmp_path / "stats.R").write_text(
        """
library(dplyr)
library(ggplot2)
setwd("/Users/author/project")
""",
        encoding="utf-8",
    )

    notebook = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {"cell_type": "code", "execution_count": 3, "source": ["y = x + 1\n"], "outputs": []},
            {"cell_type": "code", "execution_count": 1, "source": ["x = 10\n"], "outputs": []},
            {"cell_type": "code", "execution_count": None, "source": ["print(y)\n"], "outputs": []},
        ],
    }
    (tmp_path / "explore.ipynb").write_text(json.dumps(notebook), encoding="utf-8")

    res = api.audit_repository(
        str(tmp_path),
        paper_params={"optimizer.lr": 0.0001, "epochs": 50, "dropout": 0.2},
    )

    # Strict schema compatibility with Layer 0 RepoAuditReport
    parsed_report = RepoAuditReport.from_dict(res)
    assert parsed_report.gpu_required is True
    assert "train.py" in parsed_report.entrypoints
    assert "python" in parsed_report.languages and "r" in parsed_report.languages

    # cv2 (aliased to opencv-python-headless), numpy, and dplyr are declared; einops, scipy, ggplot2 are undeclared
    assert "cv2" not in res["undeclared_imports"]
    assert "numpy" not in res["undeclared_imports"]
    assert "dplyr" not in res["undeclared_imports"]
    assert "einops" in res["undeclared_imports"]
    assert "scipy" in res["undeclared_imports"]
    assert "ggplot2" in res["undeclared_imports"]

    # Portability hazards with file:line
    hazard_kinds = {h["kind"] for h in res["portability_hazards"]}
    assert {"hardcoded_path", "hardcoded_cuda_device", "r_setwd", "unseeded_rng"} <= hazard_kinds
    assert any(h["file"] == "train.py" and h["line"] > 0 for h in res["hardcoded_path_details"])

    # Notebook out-of-order execution, unexecuted cell, and NameError hint for x defined in later cell
    assert len(res["notebook_audit"]) == 1
    nb_res = res["notebook_audit"][0]
    assert nb_res["has_hazards"] is True
    assert len(nb_res["out_of_order_cells"]) == 1
    assert nb_res["unexecuted_cells"] == [2]
    assert any(
        h["name"] == "x" and h["defined_in_later_cells"] == [1]
        for h in nb_res["undefined_variable_hints"]
    )

    # Hyperparam diff & Fail-Closed escalation
    assert res["never_guessed"] is True
    assert len(res["spec_vs_code_diff"]["matched_params"]) == 1
    assert len(res["spec_vs_code_diff"]["conflicting_params"]) == 1
    assert res["spec_vs_code_diff"]["unspecified_in_code"] == ["dropout"]
    assert len(res["escalations"]) == 1
    assert res["escalations"][0]["code"] == EscalationCode.CONFLICTING_HYPERPARAM_SPEC.value
    assert res["escalations"][0]["blocking"] is True
