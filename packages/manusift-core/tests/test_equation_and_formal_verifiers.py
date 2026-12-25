"""Tests for P2-05 verifiers: equation_symbolic_dim & formal_proof_check."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest
from manusift_core import api
from manusift_core.verify.equation_verifier import normalize_math_expr, verify_equations
from manusift_core.verify.formal_proof_verifier import verify_formal_proof

HAS_SYMPY = importlib.util.find_spec("sympy") is not None
HAS_PINT = importlib.util.find_spec("pint") is not None


def test_equation_symbolic_and_schwarz_zippel_equivalence() -> None:
    res = api.verify_equations(
        [
            {"id": "binom", "lhs": "(a + b)^2", "rhs": "a^2 + 2*a*b + b^2"},
            {"id": "latex_frac", "lhs": r"\frac{x^2 - 1}{x - 1}", "rhs": "x + 1"},
            {"id": "trig", "lhs": r"\sin(x)^2 + \cos(x)^2", "rhs": "1"},
            {"id": "log_prod", "lhs": r"\ln(a \cdot b)", "rhs": r"\ln(a) + \ln(b)"},
        ]
    )
    assert res["status"] in ("reproduced_exact", "reproduced_within_tol")
    assert res["summary"]["passed"] == 4
    assert res["summary"]["discrepant"] == 0
    for item in res["results"]:
        assert item["checks"]["equivalence"]["equivalent"] is True

    # Non-equivalent equation fails with deterministic witness point
    bad = verify_equations([{"id": "bad_alg", "lhs": "(a + b)^2", "rhs": "a^2 + b^2"}])
    assert bad["status"] == "discrepant"
    assert bad["summary"]["discrepant"] == 1
    equiv = bad["results"][0]["checks"]["equivalence"]
    assert equiv["equivalent"] is False
    assert equiv["witness"] is not None
    assert equiv["witness"]["abs_err"] > 0.1


def test_equation_gradient_finite_difference_and_latex_normalization() -> None:
    assert "((x**2 - 1)/(x - 1))" in normalize_math_expr(r"\frac{x^2 - 1}{x - 1}")

    good_grad = verify_equations(
        [
            {
                "id": "poly_grad",
                "expr": "x^3 + 2*x + sin(x)",
                "derivative_wrt": "x",
                "expected_derivative": "3*x^2 + 2 + cos(x)",
            }
        ]
    )
    assert good_grad["status"] in ("reproduced_exact", "reproduced_within_tol")

    bad_grad = verify_equations(
        [
            {
                "id": "wrong_grad",
                "expr": "x^3 + 2*x",
                "derivative_wrt": "x",
                "expected_derivative": "3*x^2 + 5",
            }
        ]
    )
    assert bad_grad["status"] == "discrepant"


def test_equation_dimensional_homogeneity_and_mismatches() -> None:
    # Homogeneous physical laws
    ok = api.verify_equations(
        [
            {"id": "newton", "lhs": "F", "rhs": "m * a"},
            {"id": "kinetic", "lhs": "E", "rhs": "0.5 * m * v**2 + F * d"},
            {"id": "decay", "lhs": "y", "rhs": "exp(-t / tau)"},
        ],
        symbol_units={
            "F": "N",
            "m": "kg",
            "a": "m/s**2",
            "E": "J",
            "v": "m/s",
            "d": "m",
            "y": "1",
            "t": "s",
            "tau": "s",
        },
    )
    assert ok["status"] == "reproduced_exact"
    assert ok["summary"]["passed"] == 3
    for item in ok["results"]:
        assert item["checks"]["dimensional"]["homogeneous"] is True

    # Additive dimensional mismatch (N + m/s)
    add_bad = verify_equations(
        [{"id": "add_err", "lhs": "F", "rhs": "m * a + v"}],
        symbol_units={"F": "N", "m": "kg", "a": "m/s**2", "v": "m/s"},
    )
    assert add_bad["status"] == "discrepant"
    kinds = {m["kind"] for m in add_bad["results"][0]["checks"]["dimensional"]["mismatches"]}
    assert "additive_mismatch" in kinds

    # LHS vs RHS dimensional mismatch (Force vs Momentum)
    side_bad = verify_equations(
        [{"id": "side_err", "lhs": "F", "rhs": "m * v"}],
        symbol_units={"F": "N", "m": "kg", "v": "m/s"},
    )
    assert side_bad["status"] == "discrepant"
    kinds = {m["kind"] for m in side_bad["results"][0]["checks"]["dimensional"]["mismatches"]}
    assert "lhs_rhs_mismatch" in kinds

    # Non-dimensionless argument to transcendental function exp(x) where x is in meters
    trans_bad = verify_equations(
        [{"id": "exp_err", "lhs": "y", "rhs": "exp(x)"}],
        symbol_units={"y": "1", "x": "m"},
    )
    assert trans_bad["status"] == "discrepant"
    kinds = {m["kind"] for m in trans_bad["results"][0]["checks"]["dimensional"]["mismatches"]}
    assert "transcendental_non_dimensionless" in kinds

    # Graceful non-crash handling when an exotic non-SI unit requires Pint and Pint is absent
    if not HAS_PINT:
        exotic = verify_equations(
            [{"id": "exotic_u", "lhs": "d", "rhs": "v * t"}],
            symbol_units={"d": "furlong", "v": "furlong/fortnight", "t": "fortnight"},
        )
        assert exotic["status"] == "unverifiable_missing_dep"
        assert exotic["backend"] == "missing_optional_dep"


@pytest.mark.skipif(not (HAS_SYMPY and HAS_PINT), reason="sympy and pint not yet installed")
def test_equation_full_sympy_and_pint_backends_when_installed() -> None:
    res = verify_equations(
        [{"id": "sym_id", "lhs": "(x + 1)**3", "rhs": "x**3 + 3*x**2 + 3*x + 1"}],
        symbol_units={"x": "1"},
    )
    assert res["backend"] == "sympy+pint"
    assert res["status"] == "reproduced_exact"
    assert res["results"][0]["checks"]["equivalence"]["backend"] == "sympy"
    assert res["results"][0]["checks"]["dimensional"]["backend"] == "pint"


def test_formal_proof_lean4_clean_vs_sorry_vs_custom_axiom_and_missing_toolchain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Clean Lean 4 project with sorry only inside line & nested block comments
    clean_dir = tmp_path / "lean_clean"
    clean_dir.mkdir()
    (clean_dir / "lakefile.toml").write_text('name = "demo"\n', encoding="utf-8")
    (clean_dir / "Main.lean").write_text(
        """
-- sorry in a line comment should never trigger
/- outer comment /- nested sorry and axiom fake -/ still comment -/
axiom propext : True
theorem add_zero_right (n : Nat) : n + 0 = n := by
  simp
""",
        encoding="utf-8",
    )
    res_clean = api.verify_formal_proof(
        str(clean_dir),
        prover="auto",
        target_theorems=["add_zero_right"],
        run_kernel=False,
    )
    assert res_clean["prover"] == "lean4"
    assert res_clean["status"] == "static_audit_clean"
    assert res_clean["error_code"] is None
    assert res_clean["incomplete_proofs"] == []
    assert res_clean["non_standard_axioms"] == []
    assert res_clean["matched_theorems"] == ["add_zero_right"]
    assert res_clean["missing_theorems"] == []

    # 2. Missing toolchain when run_kernel=True -> honest blocker, NEVER false pass!
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    res_no_tool = verify_formal_proof(clean_dir, run_kernel=True)
    assert res_no_tool["status"] == "unverifiable_missing_toolchain"
    assert len(res_no_tool["blockers"]) == 1
    assert res_no_tool["blockers"][0]["owner"] == "environment"

    # 3. Lean 4 project containing sorry and a non-standard axiom
    bad_dir = tmp_path / "lean_bad"
    bad_dir.mkdir()
    (bad_dir / "lakefile.lean").write_text("-- lakefile\n", encoding="utf-8")
    (bad_dir / "Proof.lean").write_text(
        """
axiom custom_oracle : False

theorem claimed_bound (n : Nat) : n = n := by
  sorry
""",
        encoding="utf-8",
    )
    res_bad = verify_formal_proof(bad_dir, target_theorems=["claimed_bound", "missing_thm"])
    assert res_bad["status"] == "discrepant"
    assert res_bad["error_code"] == "E_VERIFY_PROOF_SORRY_OR_AXIOM"
    assert len(res_bad["incomplete_proofs"]) == 1
    assert res_bad["incomplete_proofs"][0]["anchor"] == "Proof.lean:5"
    assert len(res_bad["non_standard_axioms"]) == 1
    assert res_bad["non_standard_axioms"][0]["axiom"] == "custom_oracle"
    assert res_bad["non_standard_axioms"][0]["anchor"] == "Proof.lean:2"
    assert res_bad["missing_theorems"] == ["missing_thm"]


def test_formal_proof_coq_admitted_and_isabelle_oops(tmp_path: Path) -> None:
    coq_dir = tmp_path / "coq_proj"
    coq_dir.mkdir()
    (coq_dir / "_CoqProject").write_text("-Q . Demo\nMain.v\n", encoding="utf-8")
    (coq_dir / "Main.v").write_text(
        """
(* Admitted inside comment must be ignored *)
Axiom magic_hyp : False.
Theorem main_res : True.
Proof.
  Admitted.
""",
        encoding="utf-8",
    )
    coq_res = verify_formal_proof(coq_dir, prover="auto", target_theorems=["main_res"])
    assert coq_res["prover"] == "coq"
    assert coq_res["status"] == "discrepant"
    assert coq_res["error_code"] == "E_VERIFY_PROOF_SORRY_OR_AXIOM"
    assert any((p["token"], p["line"]) == ("Admitted", 6) for p in coq_res["incomplete_proofs"])
    assert any(a["axiom"] == "magic_hyp" and a["line"] == 3 for a in coq_res["non_standard_axioms"])
    assert coq_res["matched_theorems"] == ["main_res"]

    isa_dir = tmp_path / "isabelle_proj"
    isa_dir.mkdir()
    (isa_dir / "ROOT").write_text("session Demo = HOL + theories Main\n", encoding="utf-8")
    (isa_dir / "Main.thy").write_text(
        """
theory Main imports Main begin
(* oops in a comment is ignored *)
axiomatization bad_ax where "False"
theorem my_thm: "True"
  oops
end
""",
        encoding="utf-8",
    )
    isa_res = verify_formal_proof(isa_dir, prover="auto", target_theorems=["my_thm"])
    assert isa_res["prover"] == "isabelle"
    assert isa_res["status"] == "discrepant"
    assert isa_res["error_code"] == "E_VERIFY_PROOF_SORRY_OR_AXIOM"
    assert any((p["token"], p["line"]) == ("oops", 6) for p in isa_res["incomplete_proofs"])
    assert any(a["axiom"] == "bad_ax" and a["line"] == 4 for a in isa_res["non_standard_axioms"])
    assert isa_res["matched_theorems"] == ["my_thm"]
