"""Deterministic symbolic equivalence, gradient, and dimensional homogeneity verifier.

Implements Phase 2 verifier ``equation_symbolic_dim``:
1. **Symbolic Equivalence**: Lazy ``sympy`` simplification (``simplify(lhs - rhs) == 0``)
   with automatic fallback to deterministic seeded 32-point **Schwarz-Zippel**
   numerical evaluation (``random.Random(42)``, singularity-avoiding domain).
2. **Gradient Verification**: Analytical ``sympy.diff`` plus central finite-difference
   numerical check whenever ``derivative_wrt`` is supplied.
3. **Dimensional Homogeneity**: Lazy ``pint.UnitRegistry()`` AST walker verifying
   additive term homogeneity (``+``/``-``), ``LHS == RHS`` dimensions, dimensionless
   transcendental arguments (``exp``/``log``/``sin``/``cos``/``tan``), and dimensionless
   exponents, with a crisp pure-Python rational SI dimension fallback when ``pint``
   is not yet installed (and clean ``missing_optional_dep`` reporting for non-SI units).

STRICT LAZY-IMPORT INVARIANT (MS002): ``sympy`` and ``pint`` are imported ONLY
inside executing functions, never at module top level.
"""

from __future__ import annotations

import ast
import logging
import math
import random
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

log = logging.getLogger(__name__)

_KNOWN_FUNCS: frozenset[str] = frozenset(
    {
        "sin",
        "cos",
        "tan",
        "sinh",
        "cosh",
        "tanh",
        "asin",
        "acos",
        "atan",
        "exp",
        "log",
        "ln",
        "sqrt",
        "abs",
    }
)

_TRANSCENDENTAL_FUNCS: frozenset[str] = frozenset(
    {"exp", "log", "ln", "sin", "cos", "tan", "sinh", "cosh", "tanh", "asin", "acos", "atan"}
)

_GREEK_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (r"\alpha", "alpha"),
    (r"\beta", "beta"),
    (r"\gamma", "gamma"),
    (r"\delta", "delta"),
    (r"\epsilon", "epsilon"),
    (r"\varepsilon", "epsilon"),
    (r"\zeta", "zeta"),
    (r"\eta", "eta"),
    (r"\theta", "theta"),
    (r"\vartheta", "theta"),
    (r"\iota", "iota"),
    (r"\kappa", "kappa"),
    (r"\lambda", "lam"),
    (r"\mu", "mu"),
    (r"\nu", "nu"),
    (r"\xi", "xi"),
    (r"\pi", "pi"),
    (r"\rho", "rho"),
    (r"\sigma", "sigma"),
    (r"\tau", "tau"),
    (r"\phi", "phi"),
    (r"\varphi", "phi"),
    (r"\chi", "chi"),
    (r"\psi", "psi"),
    (r"\omega", "omega"),
    (r"\Delta", "Delta"),
    (r"\Gamma", "Gamma"),
    (r"\Lambda", "Lambda"),
    (r"\Omega", "Omega"),
    (r"\Phi", "Phi"),
    (r"\Psi", "Psi"),
    (r"\Sigma", "Sigma"),
    (r"\Theta", "Theta"),
)

_SCHWARZ_ZIPPEL_POINTS = 32
_SCHWARZ_ZIPPEL_SEED = 42


def _extract_brace_arg(text: str, open_idx: int) -> tuple[str, int] | None:
    if open_idx >= len(text) or text[open_idx] != "{":
        return None
    depth = 0
    i = open_idx
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], i + 1
        i += 1
    return None


def _replace_latex_fracs(expr: str) -> str:
    """Iteratively rewrite ``\\frac{num}{den}`` (incl. nested) to ``((num)/(den))``."""
    out = expr
    for _ in range(16):
        m = re.search(r"\\(?:d|t)?frac\s*\{", out)
        if m is None:
            break
        num_res = _extract_brace_arg(out, m.end() - 1)
        if num_res is None:
            break
        num, after_num = num_res
        cur = after_num
        while cur < len(out) and out[cur] in " \t":
            cur += 1
        den_res = _extract_brace_arg(out, cur)
        if den_res is None:
            break
        den, after_den = den_res
        out = f"{out[: m.start()]}(({num})/({den})){out[after_den:]}"
    return out


def _replace_latex_sqrts(expr: str) -> str:
    """Rewrite ``\\sqrt[n]{x}`` and ``\\sqrt{x}`` into Python/SymPy expressions."""
    out = expr
    for _ in range(16):
        m = re.search(r"\\sqrt\s*(?:\[([^\]]+)\])?\s*\{", out)
        if m is None:
            break
        arg_res = _extract_brace_arg(out, m.end() - 1)
        if arg_res is None:
            break
        arg, end_pos = arg_res
        root_n = (m.group(1) or "").strip()
        repl = f"(({arg})**(1/({root_n})))" if root_n else f"sqrt({arg})"
        out = f"{out[: m.start()]}{repl}{out[end_pos:]}"
    return out


def _replace_latex_powers(expr: str) -> str:
    """Rewrite ``^{...}`` to ``**(...)`` and ``^x`` to ``**x``."""
    out = expr
    for _ in range(32):
        idx = out.find("^{")
        if idx == -1:
            break
        arg_res = _extract_brace_arg(out, idx + 1)
        if arg_res is None:
            break
        arg, end_pos = arg_res
        out = f"{out[:idx]}**({arg}){out[end_pos:]}"
    out = re.sub(r"\^([A-Za-z0-9_]+)", r"**\1", out)
    out = out.replace("^", "**")
    return out


def _insert_implicit_mul(expr: str) -> str:
    """Insert ``*`` for standard math implicit multiplication without breaking scientific notation."""
    # Protect scientific notation like 1e-5 or 2.5E+3 temporarily
    sci_tokens: list[str] = []

    def _stash_sci(m: re.Match[str]) -> str:
        sci_tokens.append(m.group(0))
        return f"__SCI_{len(sci_tokens) - 1}__"

    s = re.sub(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?[eE][+-]?\d+", _stash_sci, expr)
    # 2x -> 2*x (but not __SCI_0__)
    s = re.sub(r"(\d)\s*([A-Za-z])", r"\1*\2", s)
    # 2(x) -> 2*(x), )( -> )*(, )x -> )*x
    s = re.sub(r"(\d)\s*\(", r"\1*(", s)
    s = re.sub(r"\)\s*\(", ")*(", s)
    s = re.sub(r"\)\s*([A-Za-z0-9])", r")*\1", s)
    for i, tok in enumerate(sci_tokens):
        s = s.replace(f"__SCI_{i}__", tok)
    return s


def normalize_math_expr(raw: str) -> str:
    """Normalize LaTeX or plain-text mathematical expression into Python/SymPy syntax."""
    s = str(raw or "").strip()
    s = re.sub(r"\\label\s*\{[^}]*\}", "", s)
    s = s.replace("$", "").replace("&", " ").replace(r"\\", " ")
    s = s.replace("−", "-").replace("–", "-").replace("×", "*").replace("·", "*")
    s = re.sub(r"\\(?:left|right|big|Big|bigg|Bigg)\b", "", s)
    s = re.sub(r"\\(?:quad|qquad|,|;|!)\b", " ", s)
    s = re.sub(r"\\(?:mathrm|mathbf|mathit|text|textbf|mathcal)\s*\{([^{}]*)\}", r"\1", s)

    s = _replace_latex_fracs(s)
    s = _replace_latex_sqrts(s)

    s = re.sub(r"\\(?:cdot|times)\b", "*", s)
    for fn in (
        "sin",
        "cos",
        "tan",
        "sinh",
        "cosh",
        "tanh",
        "arcsin",
        "arccos",
        "arctan",
        "exp",
        "ln",
        "log",
    ):
        target = {"arcsin": "asin", "arccos": "acos", "arctan": "atan"}.get(fn, fn)
        s = re.sub(rf"\\{fn}\b\s*\{{([^{{}}]*)\}}", rf"{target}(\1)", s)
        s = re.sub(rf"\\{fn}\b\s*\(", f"{target}(", s)
        s = re.sub(rf"\\{fn}\b\s+([A-Za-z0-9_]+)", rf"{target}(\1)", s)
        s = re.sub(rf"\\{fn}\b", target, s)

    for latex_tok, ident in _GREEK_REPLACEMENTS:
        s = re.sub(re.escape(latex_tok) + r"(?![A-Za-z])", f" {ident} ", s)

    # Convert simple subscripts like x_{1} or x_i -> x_1 / x_i
    s = re.sub(r"([A-Za-z])_\{([A-Za-z0-9]+)\}", r"\1_\2", s)
    s = _replace_latex_powers(s)
    s = s.replace("{", "(").replace("}", ")")
    s = re.sub(r"\s+", " ", s).strip()
    s = _insert_implicit_mul(s)
    return s


def _split_equation_sides(eq_str: str) -> tuple[str, str] | None:
    """Split an equation string ``lhs = rhs`` (or ``==``) at top-level parentheses."""
    s = eq_str.strip()
    depth = 0
    i = 0
    while i < len(s):
        ch = s[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        elif depth == 0 and ch == "=":
            prev_ch = s[i - 1] if i > 0 else ""
            next_ch = s[i + 1] if i + 1 < len(s) else ""
            if prev_ch in ("<", ">", "!", ":"):
                i += 1
                continue
            if next_ch == "=":
                return s[:i].strip(), s[i + 2 :].strip()
            return s[:i].strip(), s[i + 1 :].strip()
        i += 1
    return None


def _parse_safe_ast(expr: str) -> ast.Expression:
    tree = ast.parse(expr, mode="eval")
    allowed_nodes = (
        ast.Expression,
        ast.BinOp,
        ast.UnaryOp,
        ast.Call,
        ast.Name,
        ast.Constant,
        ast.Load,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.Pow,
        ast.UAdd,
        ast.USub,
    )
    for node in ast.walk(tree):
        if not isinstance(node, allowed_nodes):
            raise ValueError(f"Unsupported math AST construct: {type(node).__name__}")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _KNOWN_FUNCS:
                fn_name = node.func.id if isinstance(node.func, ast.Name) else "<expr>"
                raise ValueError(f"Unsupported math function call: {fn_name!r}")
            if node.keywords:
                raise ValueError("Keyword arguments are not allowed in math expressions")
        if isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)):
            raise ValueError(f"Non-numeric constant in math expression: {node.value!r}")
    return tree


def _collect_ast_symbols(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id not in _KNOWN_FUNCS:
            names.add(node.id)
    return names


def _eval_ast_node(node: ast.AST, env: dict[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast_node(node.body, env)
    if isinstance(node, ast.Constant):
        return float(node.value)  # type: ignore[arg-type]
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        if node.id == "pi":
            return math.pi
        if node.id == "e":
            return math.e
        raise KeyError(f"Unbound symbol: {node.id}")
    if isinstance(node, ast.UnaryOp):
        val = _eval_ast_node(node.operand, env)
        if isinstance(node.op, ast.UAdd):
            return +val
        if isinstance(node.op, ast.USub):
            return -val
        raise ValueError(f"Unsupported unary op: {type(node.op).__name__}")
    if isinstance(node, ast.BinOp):
        left = _eval_ast_node(node.left, env)
        right = _eval_ast_node(node.right, env)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Pow):
            return left**right
        raise ValueError(f"Unsupported binary op: {type(node.op).__name__}")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        args = [_eval_ast_node(a, env) for a in node.args]
        if len(args) != 1:
            raise ValueError(f"Function {node.func.id} expects 1 argument, got {len(args)}")
        x = args[0]
        fn = node.func.id
        func_map = {
            "sin": math.sin,
            "cos": math.cos,
            "tan": math.tan,
            "sinh": math.sinh,
            "cosh": math.cosh,
            "tanh": math.tanh,
            "asin": math.asin,
            "acos": math.acos,
            "atan": math.atan,
            "exp": math.exp,
            "log": math.log,
            "ln": math.log,
            "sqrt": math.sqrt,
            "abs": abs,
        }
        return float(func_map[fn](x))
    raise ValueError(f"Unsupported node in evaluator: {type(node).__name__}")


def _schwarz_zippel_ast(
    lhs_tree: ast.Expression,
    rhs_tree: ast.Expression,
    *,
    num_points: int = _SCHWARZ_ZIPPEL_POINTS,
    seed: int = _SCHWARZ_ZIPPEL_SEED,
    rtol: float = 1e-7,
    atol: float = 1e-9,
    reserved_constants: frozenset[str] = frozenset({"pi", "e"}),
) -> dict[str, Any]:
    """Seeded deterministic Schwarz-Zippel numerical equivalence check on safe ASTs."""
    symbols = sorted(
        (_collect_ast_symbols(lhs_tree) | _collect_ast_symbols(rhs_tree)) - reserved_constants
    )
    rng = random.Random(seed)  # noqa: S311 - deterministic Schwarz-Zippel sampling

    valid_points = 0
    max_abs_err = 0.0
    max_rel_err = 0.0
    witness: dict[str, Any] | None = None
    max_draws = num_points * 4

    for _ in range(max_draws):
        if valid_points >= num_points:
            break
        # Positive well-conditioned interval avoids 0 / negative log / sqrt singularities
        env = {sym: rng.uniform(0.35, 3.75) for sym in symbols}
        try:
            lv = _eval_ast_node(lhs_tree, env)
            rv = _eval_ast_node(rhs_tree, env)
        except (ZeroDivisionError, ValueError, OverflowError):
            continue
        if not (math.isfinite(lv) and math.isfinite(rv)):
            continue
        valid_points += 1
        abs_err = abs(lv - rv)
        rel_err = abs_err / max(1.0, abs(lv), abs(rv))
        if abs_err > max_abs_err:
            max_abs_err = abs_err
        if rel_err > max_rel_err:
            max_rel_err = rel_err
        if abs_err > atol and rel_err > rtol and witness is None:
            witness = {
                "point": {k: round(v, 6) for k, v in env.items()},
                "lhs_value": lv,
                "rhs_value": rv,
                "abs_err": abs_err,
                "rel_err": rel_err,
            }

    if valid_points == 0:
        return {
            "status": "unverifiable_domain",
            "method": "schwarz_zippel_32pt",
            "equivalent": None,
            "points_tested": 0,
            "seed": seed,
            "detail": "No valid finite sample points found in safe domain [0.35, 3.75].",
        }

    equivalent = witness is None and (max_abs_err <= atol or max_rel_err <= rtol)
    return {
        "status": "reproduced_within_tol" if equivalent else "discrepant",
        "method": "schwarz_zippel_32pt",
        "equivalent": equivalent,
        "points_tested": valid_points,
        "seed": seed,
        "max_abs_err": max_abs_err,
        "max_rel_err": max_rel_err,
        "witness": witness,
    }


def _central_finite_diff_check(
    expr_tree: ast.Expression,
    expected_tree: ast.Expression,
    var_name: str,
    *,
    num_points: int = 16,
    seed: int = _SCHWARZ_ZIPPEL_SEED,
    h: float = 1e-6,
    rtol: float = 1e-4,
    atol: float = 1e-5,
) -> dict[str, Any]:
    """Verify ``d(expr)/d(var_name) == expected`` via central finite differences."""
    reserved = frozenset({"pi", "e"}) - {var_name}
    symbols = sorted(
        (_collect_ast_symbols(expr_tree) | _collect_ast_symbols(expected_tree) | {var_name})
        - reserved
    )
    rng = random.Random(seed)  # noqa: S311 - deterministic Schwarz-Zippel sampling
    valid_points = 0
    max_abs_err = 0.0
    max_rel_err = 0.0
    witness: dict[str, Any] | None = None

    for _ in range(num_points * 4):
        if valid_points >= num_points:
            break
        env = {sym: rng.uniform(0.5, 3.5) for sym in symbols}
        env_plus = dict(env)
        env_minus = dict(env)
        env_plus[var_name] = env[var_name] + h
        env_minus[var_name] = env[var_name] - h
        try:
            f_plus = _eval_ast_node(expr_tree, env_plus)
            f_minus = _eval_ast_node(expr_tree, env_minus)
            fd_grad = (f_plus - f_minus) / (2.0 * h)
            exp_grad = _eval_ast_node(expected_tree, env)
        except (ZeroDivisionError, ValueError, OverflowError):
            continue
        if not (math.isfinite(fd_grad) and math.isfinite(exp_grad)):
            continue
        valid_points += 1
        abs_err = abs(fd_grad - exp_grad)
        rel_err = abs_err / max(1.0, abs(fd_grad), abs(exp_grad))
        max_abs_err = max(max_abs_err, abs_err)
        max_rel_err = max(max_rel_err, rel_err)
        if abs_err > atol and rel_err > rtol and witness is None:
            witness = {
                "point": {k: round(v, 6) for k, v in env.items()},
                "finite_diff": fd_grad,
                "expected": exp_grad,
                "abs_err": abs_err,
                "rel_err": rel_err,
            }

    if valid_points == 0:
        return {
            "status": "unverifiable_domain",
            "method": "central_finite_difference",
            "matched": None,
            "points_tested": 0,
        }
    matched = witness is None
    return {
        "status": "reproduced_within_tol" if matched else "discrepant",
        "method": "central_finite_difference",
        "matched": matched,
        "points_tested": valid_points,
        "step_h": h,
        "max_abs_err": max_abs_err,
        "max_rel_err": max_rel_err,
        "witness": witness,
    }


def _try_import_sympy() -> Any | None:
    try:
        import sympy

        return sympy
    except ImportError:
        return None


def _try_import_pint() -> Any | None:
    try:
        import pint

        return pint
    except ImportError:
        return None


def _parse_sympy_expr(sympy_mod: Any, norm_expr: str) -> Any:
    from sympy.parsing.sympy_parser import (
        convert_xor,
        implicit_multiplication_application,
        parse_expr,
        standard_transformations,
    )

    local_dict: dict[str, Any] = {
        "sin": sympy_mod.sin,
        "cos": sympy_mod.cos,
        "tan": sympy_mod.tan,
        "sinh": sympy_mod.sinh,
        "cosh": sympy_mod.cosh,
        "tanh": sympy_mod.tanh,
        "asin": sympy_mod.asin,
        "acos": sympy_mod.acos,
        "atan": sympy_mod.atan,
        "exp": sympy_mod.exp,
        "log": sympy_mod.log,
        "ln": sympy_mod.log,
        "sqrt": sympy_mod.sqrt,
        "abs": sympy_mod.Abs,
        "pi": sympy_mod.pi,
        "e": sympy_mod.E,
    }
    # Bind all free identifiers explicitly as SymPy Symbols so names like E, I, N, S,
    # Q, O, beta, gamma, or zeta are never shadowed by SymPy built-in singletons/functions.
    try:
        parsed_ast = ast.parse(norm_expr, mode="eval")
        for sym_name in sorted(_collect_ast_symbols(parsed_ast)):
            if sym_name not in local_dict:
                local_dict[sym_name] = sympy_mod.Symbol(sym_name)
    except SyntaxError:
        pass
    transforms = (*standard_transformations, implicit_multiplication_application, convert_xor)
    return parse_expr(norm_expr, local_dict=local_dict, transformations=transforms)


def _check_equivalence_sympy(
    sympy_mod: Any,
    lhs_norm: str,
    rhs_norm: str,
    *,
    rtol: float = 1e-7,
    atol: float = 1e-9,
) -> dict[str, Any]:
    lhs_sym = _parse_sympy_expr(sympy_mod, lhs_norm)
    rhs_sym = _parse_sympy_expr(sympy_mod, rhs_norm)
    diff_sym = sympy_mod.simplify(lhs_sym - rhs_sym)
    if diff_sym == 0:
        return {
            "status": "reproduced_exact",
            "backend": "sympy",
            "method": "sympy_simplify",
            "equivalent": True,
            "simplified_diff": "0",
        }
    expanded_diff = sympy_mod.simplify(sympy_mod.expand(diff_sym))
    if expanded_diff == 0:
        return {
            "status": "reproduced_exact",
            "backend": "sympy",
            "method": "sympy_expand_simplify",
            "equivalent": True,
            "simplified_diff": "0",
        }

    # Fallback to deterministic 32-point Schwarz-Zippel numerical evaluation
    free_syms = sorted(lhs_sym.free_symbols | rhs_sym.free_symbols, key=lambda s: s.name)
    rng = random.Random(_SCHWARZ_ZIPPEL_SEED)  # noqa: S311 - deterministic Schwarz-Zippel sampling
    valid_points = 0
    max_abs_err = 0.0
    max_rel_err = 0.0
    witness: dict[str, Any] | None = None

    for _ in range(_SCHWARZ_ZIPPEL_POINTS * 4):
        if valid_points >= _SCHWARZ_ZIPPEL_POINTS:
            break
        subs = {sym: rng.uniform(0.35, 3.75) for sym in free_syms}
        try:
            lv = complex(lhs_sym.evalf(subs=subs))
            rv = complex(rhs_sym.evalf(subs=subs))
        except Exception as exc:  # noqa: BLE001
            log.debug("Skipping SymPy evalf singularity at %s: %s", subs, exc)
            continue
        if abs(lv.imag) > 1e-9 or abs(rv.imag) > 1e-9:
            continue
        lf, rf = float(lv.real), float(rv.real)
        if not (math.isfinite(lf) and math.isfinite(rf)):
            continue
        valid_points += 1
        abs_err = abs(lf - rf)
        rel_err = abs_err / max(1.0, abs(lf), abs(rf))
        max_abs_err = max(max_abs_err, abs_err)
        max_rel_err = max(max_rel_err, rel_err)
        if abs_err > atol and rel_err > rtol and witness is None:
            witness = {
                "point": {s.name: round(v, 6) for s, v in subs.items()},
                "lhs_value": lf,
                "rhs_value": rf,
                "abs_err": abs_err,
                "rel_err": rel_err,
            }

    if valid_points > 0 and witness is None and (max_abs_err <= atol or max_rel_err <= rtol):
        return {
            "status": "reproduced_within_tol",
            "backend": "sympy",
            "method": "schwarz_zippel_32pt",
            "equivalent": True,
            "points_tested": valid_points,
            "seed": _SCHWARZ_ZIPPEL_SEED,
            "max_abs_err": max_abs_err,
            "max_rel_err": max_rel_err,
            "simplified_diff": str(expanded_diff)[:200],
        }

    return {
        "status": "discrepant",
        "backend": "sympy",
        "method": "sympy_plus_schwarz_zippel",
        "equivalent": False,
        "points_tested": valid_points,
        "seed": _SCHWARZ_ZIPPEL_SEED,
        "max_abs_err": max_abs_err,
        "max_rel_err": max_rel_err,
        "simplified_diff": str(expanded_diff)[:200],
        "witness": witness,
    }


def _check_gradient_sympy(
    sympy_mod: Any,
    expr_norm: str,
    var_name: str,
    expected_norm: str,
) -> dict[str, Any]:
    expr_sym = _parse_sympy_expr(sympy_mod, expr_norm)
    expected_sym = _parse_sympy_expr(sympy_mod, expected_norm)
    var_sym = sympy_mod.Symbol(var_name)
    computed = sympy_mod.diff(expr_sym, var_sym)
    diff_sym = sympy_mod.simplify(computed - expected_sym)
    analytical_match = bool(diff_sym == 0)

    fd_res = _central_finite_diff_check(
        _parse_safe_ast(expr_norm),
        _parse_safe_ast(expected_norm),
        var_name,
    )
    matched = analytical_match or bool(fd_res.get("matched"))
    return {
        "status": "reproduced_exact"
        if analytical_match
        else ("reproduced_within_tol" if matched else "discrepant"),
        "backend": "sympy",
        "derivative_wrt": var_name,
        "computed_derivative": str(computed),
        "analytical_match": analytical_match,
        "finite_diff": fd_res,
    }


# ---------------------------------------------------------------------------
# Pure-Python rational SI dimensional algebra fallback (when Pint not installed)
# ---------------------------------------------------------------------------
# Dimensions tuple: (L, M, T, I, Theta, N, J)
@dataclass(frozen=True)
class _SiDim:
    vec: tuple[Fraction, Fraction, Fraction, Fraction, Fraction, Fraction, Fraction]

    @classmethod
    def dimensionless(cls) -> _SiDim:
        z = Fraction(0)
        return cls((z, z, z, z, z, z, z))

    @property
    def is_dimensionless(self) -> bool:
        return all(v == 0 for v in self.vec)

    def __mul__(self, other: _SiDim) -> _SiDim:
        return _SiDim(tuple(a + b for a, b in zip(self.vec, other.vec, strict=True)))  # type: ignore[arg-type]

    def __truediv__(self, other: _SiDim) -> _SiDim:
        return _SiDim(tuple(a - b for a, b in zip(self.vec, other.vec, strict=True)))  # type: ignore[arg-type]

    def power(self, exp: Fraction) -> _SiDim:
        return _SiDim(tuple(a * exp for a in self.vec))  # type: ignore[arg-type]

    def format_dim(self) -> str:
        names = ("L", "M", "T", "I", "Theta", "N", "J")
        parts: list[str] = []
        for nm, exp in zip(names, self.vec, strict=True):
            if exp == 0:
                continue
            if exp == 1:
                parts.append(f"[{nm}]")
            else:
                parts.append(f"[{nm}]**{exp}")
        return " * ".join(parts) if parts else "dimensionless"


def _d(
    length: int = 0,
    mass: int = 0,
    time_dim: int = 0,
    current: int = 0,
    temp: int = 0,
    amount: int = 0,
    luminosity: int = 0,
) -> _SiDim:
    return _SiDim(
        (
            Fraction(length),
            Fraction(mass),
            Fraction(time_dim),
            Fraction(current),
            Fraction(temp),
            Fraction(amount),
            Fraction(luminosity),
        )
    )


_SI_UNIT_TABLE: dict[str, _SiDim] = {
    "1": _d(),
    "dimensionless": _d(),
    "rad": _d(),
    "radian": _d(),
    "sr": _d(),
    "deg": _d(),
    "degree": _d(),
    # Length
    "m": _d(length=1),
    "meter": _d(length=1),
    "meters": _d(length=1),
    "km": _d(length=1),
    "cm": _d(length=1),
    "mm": _d(length=1),
    "um": _d(length=1),
    "nm": _d(length=1),
    "pm": _d(length=1),
    "angstrom": _d(length=1),
    # Mass
    "kg": _d(mass=1),
    "kilogram": _d(mass=1),
    "g": _d(mass=1),
    "gram": _d(mass=1),
    "mg": _d(mass=1),
    "ug": _d(mass=1),
    # Time
    "s": _d(time_dim=1),
    "sec": _d(time_dim=1),
    "second": _d(time_dim=1),
    "seconds": _d(time_dim=1),
    "ms": _d(time_dim=1),
    "us": _d(time_dim=1),
    "ns": _d(time_dim=1),
    "min": _d(time_dim=1),
    "h": _d(time_dim=1),
    "hr": _d(time_dim=1),
    "hour": _d(time_dim=1),
    "day": _d(time_dim=1),
    # Electric current, Temperature, Substance, Luminosity
    "A": _d(current=1),
    "mA": _d(current=1),
    "ampere": _d(current=1),
    "K": _d(temp=1),
    "kelvin": _d(temp=1),
    "mol": _d(amount=1),
    "mmol": _d(amount=1),
    "cd": _d(luminosity=1),
    # Derived SI units
    "Hz": _d(time_dim=-1),
    "kHz": _d(time_dim=-1),
    "MHz": _d(time_dim=-1),
    "GHz": _d(time_dim=-1),
    "N": _d(length=1, mass=1, time_dim=-2),
    "kN": _d(length=1, mass=1, time_dim=-2),
    "newton": _d(length=1, mass=1, time_dim=-2),
    "Pa": _d(length=-1, mass=1, time_dim=-2),
    "kPa": _d(length=-1, mass=1, time_dim=-2),
    "MPa": _d(length=-1, mass=1, time_dim=-2),
    "GPa": _d(length=-1, mass=1, time_dim=-2),
    "bar": _d(length=-1, mass=1, time_dim=-2),
    "J": _d(length=2, mass=1, time_dim=-2),
    "kJ": _d(length=2, mass=1, time_dim=-2),
    "MJ": _d(length=2, mass=1, time_dim=-2),
    "joule": _d(length=2, mass=1, time_dim=-2),
    "eV": _d(length=2, mass=1, time_dim=-2),
    "W": _d(length=2, mass=1, time_dim=-3),
    "kW": _d(length=2, mass=1, time_dim=-3),
    "MW": _d(length=2, mass=1, time_dim=-3),
    "watt": _d(length=2, mass=1, time_dim=-3),
    "C": _d(time_dim=1, current=1),
    "V": _d(length=2, mass=1, time_dim=-3, current=-1),
    "mV": _d(length=2, mass=1, time_dim=-3, current=-1),
    "kV": _d(length=2, mass=1, time_dim=-3, current=-1),
    "volt": _d(length=2, mass=1, time_dim=-3, current=-1),
    "ohm": _d(length=2, mass=1, time_dim=-3, current=-2),
    "F": _d(length=-2, mass=-1, time_dim=4, current=2),
    "T": _d(mass=1, time_dim=-2, current=-1),
    "Wb": _d(length=2, mass=1, time_dim=-2, current=-1),
    "H": _d(length=2, mass=1, time_dim=-2, current=-2),
    "S": _d(length=-2, mass=-1, time_dim=3, current=2),
}


def _parse_si_unit_str(unit_str: str) -> _SiDim:
    cleaned = str(unit_str or "").strip().replace("^", "**")
    if not cleaned or cleaned in ("1", "dimensionless"):
        return _SiDim.dimensionless()
    tree = ast.parse(cleaned, mode="eval")

    def _walk(node: ast.AST) -> _SiDim:
        if isinstance(node, ast.Expression):
            return _walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return _SiDim.dimensionless()
        if isinstance(node, ast.Name):
            if node.id in _SI_UNIT_TABLE:
                return _SI_UNIT_TABLE[node.id]
            raise KeyError(f"Unknown SI unit in fallback registry: {node.id!r}")
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Mult):
                return _walk(node.left) * _walk(node.right)
            if isinstance(node.op, ast.Div):
                return _walk(node.left) / _walk(node.right)
            if isinstance(node.op, ast.Pow):
                base = _walk(node.left)
                exp = _extract_const_fraction(node.right)
                if exp is None:
                    raise ValueError("Unit exponent must be numeric constant")
                return base.power(exp)
        raise ValueError(f"Unsupported unit expression construct: {ast.unparse(node)}")

    return _walk(tree)


def _extract_const_fraction(node: ast.AST) -> Fraction | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return Fraction(str(node.value)).limit_denominator(1000)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _extract_const_fraction(node.operand)
        return -inner if inner is not None else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.UAdd):
        return _extract_const_fraction(node.operand)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        num = _extract_const_fraction(node.left)
        den = _extract_const_fraction(node.right)
        if num is not None and den is not None and den != 0:
            return num / den
    return None


def _check_dimensional_ast(
    lhs_tree: ast.Expression,
    rhs_tree: ast.Expression,
    symbol_units: dict[str, str],
    *,
    pint_mod: Any | None,
) -> dict[str, Any]:
    """Verify AST-level dimensional homogeneity via Pint or rational SI fallback."""
    all_syms = (_collect_ast_symbols(lhs_tree) | _collect_ast_symbols(rhs_tree)) - {"pi", "e"}
    missing_units = sorted(s for s in all_syms if s not in symbol_units)
    if missing_units:
        return {
            "status": "unverifiable_missing_units",
            "backend": "pint" if pint_mod is not None else "si_fallback",
            "homogeneous": None,
            "missing_symbol_units": missing_units,
            "mismatches": [],
        }

    mismatches: list[dict[str, Any]] = []

    if pint_mod is not None:
        ureg = pint_mod.UnitRegistry()
        dimless = ureg.Quantity(1.0, "dimensionless").dimensionality
        sym_dims: dict[str, Any] = {}
        for sym in sorted(all_syms):
            ustr = str(symbol_units[sym]).strip()
            if ustr in ("", "1", "dimensionless"):
                sym_dims[sym] = dimless
            else:
                sym_dims[sym] = ureg.Quantity(1.0, ustr).dimensionality

        def _walk_pint(node: ast.AST) -> Any:
            if isinstance(node, ast.Expression):
                return _walk_pint(node.body)
            if isinstance(node, ast.Constant):
                return dimless
            if isinstance(node, ast.Name):
                return sym_dims.get(node.id, dimless)
            if isinstance(node, ast.UnaryOp):
                return _walk_pint(node.operand)
            if isinstance(node, ast.BinOp):
                ld = _walk_pint(node.left)
                rd = _walk_pint(node.right)
                if isinstance(node.op, (ast.Add, ast.Sub)):
                    if ld != rd:
                        mismatches.append(
                            {
                                "kind": "additive_mismatch",
                                "op": "+" if isinstance(node.op, ast.Add) else "-",
                                "left_expr": ast.unparse(node.left),
                                "left_dim": str(ld),
                                "right_expr": ast.unparse(node.right),
                                "right_dim": str(rd),
                            }
                        )
                    return ld
                if isinstance(node.op, ast.Mult):
                    return ld * rd
                if isinstance(node.op, ast.Div):
                    return ld / rd
                if isinstance(node.op, ast.Pow):
                    if rd != dimless:
                        mismatches.append(
                            {
                                "kind": "exponent_not_dimensionless",
                                "expr": ast.unparse(node),
                                "exponent_dim": str(rd),
                            }
                        )
                        return ld
                    exp_frac = _extract_const_fraction(node.right)
                    if exp_frac is not None:
                        return ld ** float(exp_frac)
                    if ld != dimless:
                        mismatches.append(
                            {
                                "kind": "non_constant_exponent_on_dimensioned_base",
                                "expr": ast.unparse(node),
                                "base_dim": str(ld),
                            }
                        )
                    return dimless
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                fn = node.func.id
                ad = _walk_pint(node.args[0])
                if fn in _TRANSCENDENTAL_FUNCS:
                    if ad != dimless:
                        mismatches.append(
                            {
                                "kind": "transcendental_non_dimensionless",
                                "func": fn,
                                "arg_expr": ast.unparse(node.args[0]),
                                "arg_dim": str(ad),
                            }
                        )
                    return dimless
                if fn == "sqrt":
                    return ad**0.5
                if fn == "abs":
                    return ad
            return dimless

        lhs_dim = _walk_pint(lhs_tree)
        rhs_dim = _walk_pint(rhs_tree)
        if lhs_dim != rhs_dim:
            mismatches.append(
                {
                    "kind": "lhs_rhs_mismatch",
                    "lhs_dim": str(lhs_dim),
                    "rhs_dim": str(rhs_dim),
                }
            )
        homogeneous = len(mismatches) == 0
        return {
            "status": "reproduced_exact" if homogeneous else "discrepant",
            "backend": "pint",
            "homogeneous": homogeneous,
            "lhs_dim": str(lhs_dim),
            "rhs_dim": str(rhs_dim),
            "mismatches": mismatches,
        }

    # Pure-Python rational SI fallback when Pint is not installed yet
    si_dims: dict[str, _SiDim] = {}
    try:
        for sym in sorted(all_syms):
            si_dims[sym] = _parse_si_unit_str(symbol_units[sym])
    except (KeyError, ValueError, SyntaxError) as exc:
        return {
            "status": "unverifiable_missing_dep",
            "backend": "missing_optional_dep",
            "missing_dependency": "pint",
            "install_hint": "pint>=0.24",
            "homogeneous": None,
            "detail": str(exc),
            "mismatches": [],
        }

    dimless_si = _SiDim.dimensionless()

    def _walk_si(node: ast.AST) -> _SiDim:
        if isinstance(node, ast.Expression):
            return _walk_si(node.body)
        if isinstance(node, ast.Constant):
            return dimless_si
        if isinstance(node, ast.Name):
            return si_dims.get(node.id, dimless_si)
        if isinstance(node, ast.UnaryOp):
            return _walk_si(node.operand)
        if isinstance(node, ast.BinOp):
            ld = _walk_si(node.left)
            rd = _walk_si(node.right)
            if isinstance(node.op, (ast.Add, ast.Sub)):
                if ld != rd:
                    mismatches.append(
                        {
                            "kind": "additive_mismatch",
                            "op": "+" if isinstance(node.op, ast.Add) else "-",
                            "left_expr": ast.unparse(node.left),
                            "left_dim": ld.format_dim(),
                            "right_expr": ast.unparse(node.right),
                            "right_dim": rd.format_dim(),
                        }
                    )
                return ld
            if isinstance(node.op, ast.Mult):
                return ld * rd
            if isinstance(node.op, ast.Div):
                return ld / rd
            if isinstance(node.op, ast.Pow):
                if not rd.is_dimensionless:
                    mismatches.append(
                        {
                            "kind": "exponent_not_dimensionless",
                            "expr": ast.unparse(node),
                            "exponent_dim": rd.format_dim(),
                        }
                    )
                    return ld
                exp_frac = _extract_const_fraction(node.right)
                if exp_frac is not None:
                    return ld.power(exp_frac)
                if not ld.is_dimensionless:
                    mismatches.append(
                        {
                            "kind": "non_constant_exponent_on_dimensioned_base",
                            "expr": ast.unparse(node),
                            "base_dim": ld.format_dim(),
                        }
                    )
                return dimless_si
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            ad = _walk_si(node.args[0])
            if fn in _TRANSCENDENTAL_FUNCS:
                if not ad.is_dimensionless:
                    mismatches.append(
                        {
                            "kind": "transcendental_non_dimensionless",
                            "func": fn,
                            "arg_expr": ast.unparse(node.args[0]),
                            "arg_dim": ad.format_dim(),
                        }
                    )
                return dimless_si
            if fn == "sqrt":
                return ad.power(Fraction(1, 2))
            if fn == "abs":
                return ad
        return dimless_si

    lhs_si = _walk_si(lhs_tree)
    rhs_si = _walk_si(rhs_tree)
    if lhs_si != rhs_si:
        mismatches.append(
            {
                "kind": "lhs_rhs_mismatch",
                "lhs_dim": lhs_si.format_dim(),
                "rhs_dim": rhs_si.format_dim(),
            }
        )
    homogeneous = len(mismatches) == 0
    return {
        "status": "reproduced_exact" if homogeneous else "discrepant",
        "backend": "si_fallback",
        "homogeneous": homogeneous,
        "lhs_dim": lhs_si.format_dim(),
        "rhs_dim": rhs_si.format_dim(),
        "mismatches": mismatches,
    }


def _is_single_defining_symbol(lhs_tree: ast.Expression, rhs_tree: ast.Expression) -> bool:
    if isinstance(lhs_tree.body, ast.Name):
        lhs_name = lhs_tree.body.id
        return lhs_name not in _collect_ast_symbols(rhs_tree)
    return False


def _evaluate_single_item(
    item: dict[str, Any],
    idx: int,
    *,
    global_units: dict[str, str],
    sympy_mod: Any | None,
    pint_mod: Any | None,
) -> dict[str, Any]:
    eq_id = str(item.get("id") or item.get("eq_id") or item.get("label") or f"eq_{idx}")
    merged_units = {**global_units, **(item.get("symbol_units") or {})}
    check_kind = str(item.get("kind") or item.get("type") or "auto").lower()
    rtol = float(item.get("rtol", 1e-7))
    atol = float(item.get("atol", 1e-9))

    lhs_raw = item.get("lhs")
    rhs_raw = item.get("rhs")
    expr_raw = (
        item.get("expr") or item.get("clean_latex") or item.get("raw_latex") or item.get("equation")
    )

    if (lhs_raw is None or rhs_raw is None) and isinstance(expr_raw, str) and "=" in expr_raw:
        split = _split_equation_sides(expr_raw)
        if split is not None:
            lhs_raw, rhs_raw = split

    result: dict[str, Any] = {"eq_id": eq_id, "checks": {}}
    sub_statuses: list[str] = []

    # 1. Gradient check when derivative_wrt is provided
    deriv_wrt = item.get("derivative_wrt")
    expected_deriv = item.get("expected_derivative")
    if deriv_wrt and expected_deriv is not None:
        target_raw = str(expr_raw if expr_raw is not None else (rhs_raw or lhs_raw or ""))
        if "=" in target_raw and rhs_raw is not None:
            target_raw = str(rhs_raw)
        try:
            target_norm = normalize_math_expr(target_raw)
            exp_norm = normalize_math_expr(str(expected_deriv))
            if sympy_mod is not None:
                grad_res = _check_gradient_sympy(sympy_mod, target_norm, str(deriv_wrt), exp_norm)
            else:
                grad_res = _central_finite_diff_check(
                    _parse_safe_ast(target_norm),
                    _parse_safe_ast(exp_norm),
                    str(deriv_wrt),
                )
                grad_res["backend"] = "ast_fallback"
        except Exception as exc:  # noqa: BLE001
            grad_res = {
                "status": "unverifiable_parse_error"
                if sympy_mod is not None
                else "unverifiable_missing_dep",
                "backend": "sympy" if sympy_mod is not None else "missing_optional_dep",
                "error": f"{type(exc).__name__}: {exc}",
            }
        result["checks"]["gradient"] = grad_res
        sub_statuses.append(str(grad_res["status"]))

    # 2. Equivalence and/or Dimensional checks when LHS and RHS exist
    if lhs_raw is not None and rhs_raw is not None:
        lhs_norm = normalize_math_expr(str(lhs_raw))
        rhs_norm = normalize_math_expr(str(rhs_raw))
        result["normalized"] = {"lhs": lhs_norm, "rhs": rhs_norm}

        lhs_ast: ast.Expression | None = None
        rhs_ast: ast.Expression | None = None
        ast_err: str | None = None
        try:
            lhs_ast = _parse_safe_ast(lhs_norm)
            rhs_ast = _parse_safe_ast(rhs_norm)
        except Exception as exc:  # noqa: BLE001
            ast_err = f"{type(exc).__name__}: {exc}"

        run_dim = check_kind in ("dimensional", "all") or (
            check_kind == "auto" and bool(merged_units)
        )
        run_equiv = check_kind in ("symbolic_equiv", "numerical_equiv", "equivalence", "all") or (
            check_kind == "auto"
            and not (
                bool(merged_units)
                and lhs_ast is not None
                and rhs_ast is not None
                and _is_single_defining_symbol(lhs_ast, rhs_ast)
                and not item.get("check_equivalence")
            )
            and not (deriv_wrt and expected_deriv is not None and not item.get("check_equivalence"))
        )

        if run_equiv:
            if sympy_mod is not None and check_kind != "numerical_equiv":
                try:
                    equiv_res = _check_equivalence_sympy(
                        sympy_mod, lhs_norm, rhs_norm, rtol=rtol, atol=atol
                    )
                except Exception as exc:  # noqa: BLE001
                    equiv_res = {
                        "status": "unverifiable_parse_error",
                        "backend": "sympy",
                        "equivalent": None,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
            elif lhs_ast is not None and rhs_ast is not None:
                equiv_res = _schwarz_zippel_ast(lhs_ast, rhs_ast, rtol=rtol, atol=atol)
                equiv_res["backend"] = "ast_fallback"
            else:
                equiv_res = {
                    "status": "unverifiable_missing_dep"
                    if sympy_mod is None
                    else "unverifiable_parse_error",
                    "backend": "missing_optional_dep" if sympy_mod is None else "ast_fallback",
                    "equivalent": None,
                    "error": ast_err or "Unable to parse equation expression",
                }
            result["checks"]["equivalence"] = equiv_res
            sub_statuses.append(str(equiv_res["status"]))

        if run_dim:
            if lhs_ast is not None and rhs_ast is not None:
                dim_res = _check_dimensional_ast(lhs_ast, rhs_ast, merged_units, pint_mod=pint_mod)
            else:
                dim_res = {
                    "status": "unverifiable_parse_error",
                    "backend": "pint" if pint_mod is not None else "missing_optional_dep",
                    "homogeneous": None,
                    "error": ast_err or "Unable to parse equation AST for dimensional analysis",
                    "mismatches": [],
                }
            result["checks"]["dimensional"] = dim_res
            sub_statuses.append(str(dim_res["status"]))

    if not sub_statuses:
        result["status"] = "unverifiable_missing_equation"
    elif any(s == "discrepant" for s in sub_statuses):
        result["status"] = "discrepant"
    elif any(s.startswith("unverifiable") for s in sub_statuses):
        result["status"] = next(s for s in sub_statuses if s.startswith("unverifiable"))
    elif all(s == "reproduced_exact" for s in sub_statuses):
        result["status"] = "reproduced_exact"
    else:
        result["status"] = "reproduced_within_tol"

    return result


def verify_equations(
    equations: list[dict[str, Any]],
    *,
    checks: list[dict[str, Any]] | None = None,
    symbol_units: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify symbolic equivalence, derivatives, and dimensional homogeneity across equations."""
    sympy_mod = _try_import_sympy()
    pint_mod = _try_import_pint()
    global_units = dict(symbol_units or {})

    # Build indexed equation lookup for optional explicit `checks` referencing `equations`
    eq_by_id: dict[str, dict[str, Any]] = {}
    for i, eq in enumerate(equations):
        eid = str(eq.get("id") or eq.get("eq_id") or eq.get("label") or f"eq_{i}")
        eq_by_id[eid] = dict(eq)

    work_items: list[dict[str, Any]] = []
    if checks:
        for c_idx, chk in enumerate(checks):
            merged = dict(chk)
            ref_id = chk.get("eq_id") or chk.get("id")
            ref_idx = chk.get("equation_index")
            base: dict[str, Any] = {}
            if ref_id is not None and str(ref_id) in eq_by_id:
                base = eq_by_id[str(ref_id)]
            elif isinstance(ref_idx, int) and 0 <= ref_idx < len(equations):
                base = dict(equations[ref_idx])
            work_items.append({**base, **merged, "id": merged.get("id") or f"chk_{c_idx}"})
    else:
        work_items = [dict(eq) for eq in equations]

    results = [
        _evaluate_single_item(
            item,
            idx,
            global_units=global_units,
            sympy_mod=sympy_mod,
            pint_mod=pint_mod,
        )
        for idx, item in enumerate(work_items)
    ]

    statuses = [r["status"] for r in results]
    discrepant_count = sum(1 for s in statuses if s == "discrepant")
    passed_count = sum(1 for s in statuses if s in ("reproduced_exact", "reproduced_within_tol"))
    unverifiable_count = len(statuses) - discrepant_count - passed_count

    if not results:
        overall = "unverifiable_empty"
    elif discrepant_count > 0:
        overall = "discrepant"
    elif unverifiable_count > 0:
        overall = (
            "unverifiable_missing_dep"
            if any(s == "unverifiable_missing_dep" for s in statuses)
            else "partial_unverifiable"
        )
    elif all(s == "reproduced_exact" for s in statuses):
        overall = "reproduced_exact"
    else:
        overall = "reproduced_within_tol"

    sym_backend = "sympy" if sympy_mod is not None else "ast_fallback"
    dim_backend = "pint" if pint_mod is not None else "si_fallback"
    missing_deps = [dep for dep, mod in (("sympy", sympy_mod), ("pint", pint_mod)) if mod is None]

    return {
        "adapter": "equation_symbolic_dim",
        "status": overall,
        "backend": (
            "sympy+pint"
            if (sympy_mod is not None and pint_mod is not None)
            else (
                "missing_optional_dep"
                if overall == "unverifiable_missing_dep"
                else f"{sym_backend}+{dim_backend}"
            )
        ),
        "backends": {"symbolic": sym_backend, "dimensional": dim_backend},
        "optional_dependencies": {
            "sympy": sympy_mod is not None,
            "pint": pint_mod is not None,
            "missing": missing_deps,
        },
        "summary": {
            "total": len(results),
            "passed": passed_count,
            "discrepant": discrepant_count,
            "unverifiable": unverifiable_count,
        },
        "results": results,
    }


__all__ = [
    "normalize_math_expr",
    "verify_equations",
]
