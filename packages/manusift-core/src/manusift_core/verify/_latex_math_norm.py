"""LaTeX-to-SymPy expression normalization helper for ``equation_verifier``.

Extracted from ``equation_verifier.py`` (MS010 module-size gate) and extended
for real arXiv / PMC corpus equations: document-preamble unwrapping in JATS
``tex-math``, side-condition stripping (``&& ...``, alignment ``&``,
``\\quad \\text{...}``, ``\\in [...]`` suffixes, trailing ``,`` / ``.`` / ``;``),
iterative balanced unwrapping of nested formatting/accent macros, script
(subscript/superscript) normalization, norm bars, vector brackets, and
implicit multiplication.  Pure stdlib; ``sympy`` stays lazily imported by the
caller (MS002).
"""

from __future__ import annotations

import re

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
    (r"\ell", "ell"),
)

_FORMAT_MACROS: frozenset[str] = frozenset(
    {
        "mathrm",
        "mathbf",
        "mathit",
        "mathcal",
        "mathbb",
        "mathfrak",
        "mathscr",
        "text",
        "textbf",
        "textit",
        "textsl",
        "texttt",
        "textsc",
        "emph",
        "mbox",
        "operatorname",
        "bm",
        "boldsymbol",
        "varvec",
        "vec",
        "hat",
        "bar",
        "tilde",
        "dot",
        "ddot",
        "overline",
        "underline",
        "widehat",
        "widetilde",
        "check",
        "acute",
        "grave",
        "breve",
        "mathring",
        "boxed",
        "bf",
        "it",
        "rm",
        "sf",
        "tt",
        "cal",
    }
)

_OPERATOR_BASES: frozenset[str] = frozenset(
    {"sum", "prod", "max", "min", "sup", "inf", "lim", "int", "bigcup", "bigcap"}
)

_UNICODE_GREEK: dict[str, str] = {
    "α": "alpha",
    "β": "beta",
    "γ": "gamma",
    "δ": "delta",
    "ε": "epsilon",
    "θ": "theta",
    "λ": "lam",
    "μ": "mu",
    "π": "pi",
    "ρ": "rho",
    "σ": "sigma",
    "τ": "tau",
    "φ": "phi",
    "χ": "chi",
    "ψ": "psi",
    "ω": "omega",
    "Δ": "Delta",
    "Γ": "Gamma",
    "Λ": "Lambda",
    "Φ": "Phi",
    "Σ": "Sigma",
    "Ω": "Omega",
    "ℓ": "ell",
    "∞": "oo",
}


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


def unwrap_latex_display(s: str) -> str:
    """Unwrap a full-document preamble and ``$$`` / ``\\[\\]`` / ``$`` wrappers."""
    out = s.strip()
    m = re.search(r"\\begin\{document\}", out)
    if m is not None:
        out = out[m.end() :]
        end_m = re.search(r"\\end\{document\}", out)
        if end_m is not None:
            out = out[: end_m.start()]
        out = out.strip()
    for _ in range(4):
        t = out.strip()
        if (t.startswith("$$") and t.endswith("$$") and len(t) >= 4) or (
            t.startswith(r"\[") and t.endswith(r"\]")
        ):
            out = t[2:-2].strip()
        elif t.startswith("$") and t.endswith("$") and len(t) >= 3 and t.count("$") == 2:
            out = t[1:-1].strip()
        else:
            break
    return out


def _depth0_positions(s: str, *, targets: str) -> list[int]:
    """Indices of ``targets`` chars at bracket depth 0 (tracking {}, (), [])."""
    hits: list[int] = []
    depth = 0
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            i += 2
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        elif depth == 0 and ch in targets:
            hits.append(i)
        i += 1
    return hits


def _find_top_level_token(s: str, token: str, start: int = 0) -> int:
    depth = 0
    i = start
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            if depth == 0 and s[i : i + len(token)] == token:
                return i
            i += 2
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        elif depth == 0 and s[i : i + len(token)] == token:
            return i
        i += 1
    return -1


def _strip_side_conditions(s: str) -> str:
    """Cut align side-conditions: ``&&...``, ``&`` columns, ``\\in[...]``, ``;...``."""
    out = s
    # ``&&`` side conditions (ViT-style) always terminate the main equation.
    idx = out.find("&&")
    if idx != -1:
        out = out[:idx]
    # Alignment markers immediately before ``=`` (``&=`` in align environments).
    out = re.sub(r"(?<!&)&(?!&)\s*=", "=", out)
    # ``\quad \text{...}`` / ``\qquad \text{...}`` annotations and trailing
    # ``\text{where}`` clauses (a leading ``where`` is stripped by the caller).
    m = re.search(
        r"\\q(?:uad|qquad)\b\s*(?:\\(?:text|mathrm|textbf|textit)\s*\{)?",
        out,
    )
    if m is not None:
        out = out[: m.start()]
    where_m = re.search(r"\\text\s*\{\s*where\s*\}", out, flags=re.IGNORECASE)
    if where_m is not None and where_m.start() > 0:
        out = out[: where_m.start()]
    # Trailing parameter condition after the main equality (``..., j = 0,1,...,n``).
    eq_positions = _depth0_positions(out, targets="=")
    if eq_positions:
        main_eq = eq_positions[0]
        for comma in _depth0_positions(out, targets=","):
            if comma > main_eq and re.match(r"\s*,\s*[A-Za-z][A-Za-z0-9_]*\s*=(?!=)", out[comma:]):
                out = out[:comma]
                break
    # Top-level ``;`` separates a trailing condition / second statement.
    semi = _depth0_positions(out, targets=";")
    if semi:
        out = out[: semi[0]]
    # ``\in`` / ``\subset`` membership suffix (interval or ambient space).
    eq_pos = _depth0_positions(out, targets="=")
    eq_at = eq_pos[0] if eq_pos else -1
    for tok in (r"\in", r"\notin", r"\subset", r"\subseteq"):
        pos = _find_top_level_token(out, tok)
        if pos > 0 and (eq_at == -1 or pos > eq_at):
            # A no-equals fragment on the RHS also ends at ``\in [...]``; a
            # set-builder LHS keeps its ``\in`` only inside brackets (depth>0,
            # already excluded by the top-level search).
            out = out[:pos]
            break
    # Alignment ``&``: after the first ``=`` it starts a side column; without
    # a ``=`` in this fragment (one side of a split equation) the first ``&``
    # likewise terminates the side being normalized.
    amps = _depth0_positions(out, targets="&")
    if amps:
        eq_at = _depth0_positions(out, targets="=")
        first_eq = eq_at[0] if eq_at else -1
        cut = next((a for a in amps if first_eq == -1 or a > first_eq), -1)
        if cut != -1:
            out = out[:cut]
    return out.strip()


def _parse_macro_arg(text: str, idx: int) -> tuple[str, int] | None:
    """Parse one LaTeX argument at ``idx``: balanced ``{...}`` or a single token."""
    n = len(text)
    while idx < n and text[idx] in " \t":
        idx += 1
    if idx >= n:
        return None
    if text[idx] == "{":
        return _extract_brace_arg(text, idx)
    if text[idx] == "\\" and idx + 1 < n and text[idx + 1].isalpha():
        j = idx + 1
        while j < n and text[j].isalpha():
            j += 1
        return text[idx + 1 : j], j
    if text[idx].isdigit():
        j = idx
        while j < n and text[j].isdigit():
            j += 1
        return text[idx:j], j
    return text[idx], idx + 1


def _replace_latex_fracs(expr: str) -> str:
    """Iteratively rewrite ``\\frac{num}{den}`` (incl. nested) to ``((num)/(den))``."""
    out = expr
    for _ in range(24):
        m = re.search(r"\\(?:d|t)?(?:frac|binom)\b", out)
        if m is None:
            break
        num_res = _parse_macro_arg(out, m.end())
        if num_res is None:
            break
        num, after_num = num_res
        den_res = _parse_macro_arg(out, after_num)
        if den_res is None:
            break
        den, after_den = den_res
        out = f"{out[: m.start()]}(({num})/({den})){out[after_den:]}"
    return out


def _replace_latex_sqrts(expr: str) -> str:
    """Rewrite ``\\sqrt[n]{x}``, ``\\sqrt{x}`` and ``\\sqrt x`` into SymPy forms."""
    out = expr
    for _ in range(24):
        m = re.search(r"\\sqrt\b", out)
        if m is None:
            break
        cur = m.end()
        while cur < len(out) and out[cur] in " \t":
            cur += 1
        root_n = ""
        if cur < len(out) and out[cur] == "[":
            end_br = out.find("]", cur)
            if end_br == -1:
                break
            root_n = out[cur + 1 : end_br].strip()
            cur = end_br + 1
        arg_res = _parse_macro_arg(out, cur)
        if arg_res is None:
            break
        arg, end_pos = arg_res
        repl = f"(({arg})**(1/({root_n})))" if root_n else f"sqrt({arg})"
        out = f"{out[: m.start()]}{repl}{out[end_pos:]}"
    return out


def _unwrap_formatting_macros(s: str) -> str:
    """Iteratively unwrap formatting/accent macros with balanced-brace args."""
    out = s
    for _ in range(24):
        changed = False
        for m in re.finditer(r"\\([A-Za-z]+)\*?\s*\{", out):
            name = m.group(1)
            if name == "color":
                res = _extract_brace_arg(out, m.end() - 1)
                if res is not None:
                    out = f"{out[: m.start()]} {out[res[1] :]}"
                    changed = True
                break
            if name not in _FORMAT_MACROS:
                continue
            res = _extract_brace_arg(out, m.end() - 1)
            if res is None:
                continue
            content, end_pos = res
            out = f"{out[: m.start()]}{content}{out[end_pos:]}"
            changed = True
            break
        if not changed:
            break
    return out


def _sanitize_script_content(content: str) -> str:
    """Flatten script content to identifier tokens joined by ``_``."""
    t = content.replace(r"\_", "_")
    t = re.sub(r"\\([A-Za-z]+)", r" \1 ", t)
    t = t.replace("*", " star ").replace("'", " prime ")
    tokens = re.findall(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]*)*", t)
    tokens = [tok.strip("_") for tok in tokens]
    tokens = [tok for tok in tokens if tok]
    if not tokens:
        return "sub"
    joined = "_".join(tokens)
    return re.sub(r"__+", "_", joined).strip("_") or "sub"


_IDENT_TAIL_RE = re.compile(r"([A-Za-z][A-Za-z0-9_]*)$")
_DIGIT_EXP_TAIL_RE = re.compile(r"([A-Za-z][A-Za-z0-9_]*)\*\*(\d+(?:\.\d+)?)$")


def _flatten_trailing_group(out: str) -> tuple[int, str] | None:
    """If ``out`` ends with a ``{...}`` group, return (start, flattened identifier)."""
    stripped = out.rstrip()
    if not stripped.endswith("}"):
        return None
    depth = 0
    for i in range(len(stripped) - 1, -1, -1):
        if stripped[i] == "}":
            depth += 1
        elif stripped[i] == "{":
            depth -= 1
            if depth == 0:
                inner = stripped[i + 1 : -1]
                return i, _sanitize_script_content(inner)
    return None


def _parse_script_arg(s: str, idx: int) -> tuple[str, int, bool] | None:
    """Parse a subscript/superscript argument; returns (content, end, braced)."""
    n = len(s)
    while idx < n and s[idx] in " \t":
        idx += 1
    if idx >= n:
        return None
    if s[idx] == "{":
        res = _extract_brace_arg(s, idx)
        if res is None:
            return None
        return res[0], res[1], True
    if s[idx] in "+-" and idx + 1 < n and (s[idx + 1].isalnum() or s[idx + 1] == "\\"):
        sign = s[idx]
        tok = _parse_script_arg(s, idx + 1)
        if tok is None:
            return None
        return f"{sign}{tok[0]}", tok[1], False
    if s[idx] == "\\" and idx + 1 < n and s[idx + 1].isalpha():
        j = idx + 1
        while j < n and s[j].isalpha():
            j += 1
        return s[idx + 1 : j], j, False
    if s[idx] == "\\" and idx + 1 < n:
        return s[idx + 1], idx + 2, False
    if s[idx].isdigit():
        j = idx
        while j < n and s[j].isdigit():
            j += 1
        return s[idx:j], j, False
    return s[idx], idx + 1, False


def _join_flattened_group(prefix: str, ident: str) -> str:
    """Join a flattened trailing group to its prefix as a separate factor."""
    if prefix and (prefix[-1].isalnum() or prefix[-1] == "_"):
        return prefix + "*" + ident
    return prefix + ident


def _normalize_subsuperscripts(s: str) -> str:
    """Normalize ``_``/``^`` scripts: merge into identifiers or ``**`` powers."""
    out = ""
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n and s[i + 1].isalpha():
            j = i + 1
            while j < n and s[j].isalpha():
                j += 1
            out += s[i:j]
            i = j
            continue
        if ch == "\\" and i + 1 < n:
            out += s[i : i + 2]
            i += 2
            continue
        if ch == "'":
            base = out.rstrip()
            grp = _flatten_trailing_group(base)
            if grp is not None:
                out = _join_flattened_group(base[: grp[0]], grp[1]) + "_prime"
            elif _IDENT_TAIL_RE.search(base):
                out = base + "_prime"
            elif base.endswith(")"):
                out = base + "*prime"
            else:
                out = base + "prime"
            i += 1
            continue
        if ch not in "_^":
            out += ch
            i += 1
            continue
        parsed = _parse_script_arg(s, i + 1)
        if parsed is None:
            i += 1
            continue
        content, end, braced = parsed
        base = out.rstrip()
        if ch == "_":
            san = _sanitize_script_content(content)
            digit_exp = _DIGIT_EXP_TAIL_RE.search(base)
            grp = _flatten_trailing_group(base)
            ident = _IDENT_TAIL_RE.search(base)
            if digit_exp is not None:
                out = base[: digit_exp.start()] + f"{digit_exp.group(1)}_{digit_exp.group(2)}_{san}"
            elif grp is not None:
                out = _join_flattened_group(base[: grp[0]], grp[1]) + f"_{san}"
            elif base.endswith(")"):
                # Subscript on a parenthesized group (e.g. norm suffix ``_F``):
                # drop it; a following exponent still applies to the group.
                out = base
            elif ident is not None:
                out = base + f"_{san}"
            elif san[0].isdigit():
                out = base + f"n_{san}"
            else:
                out = base + san
            i = end
            continue
        # Superscript.
        k = end
        while k < n and s[k] in " \t":
            k += 1
        has_following_sub = k < n and s[k] == "_"
        ident = _IDENT_TAIL_RE.search(base)
        base_word = ""
        if ident is not None:
            base_word = ident.group(1).lstrip("\\").split("_")[0]
        san = _sanitize_script_content(content)
        if base_word in _OPERATOR_BASES:
            out = base + f"_{san}" if ident is not None else base + san
            i = end
            continue
        if has_following_sub:
            grp = _flatten_trailing_group(base)
            if grp is not None:
                out = _join_flattened_group(base[: grp[0]], grp[1]) + f"_{san}"
            elif ident is not None or (san and san[0].isdigit()):
                out = base + f"_{san}"
            else:
                out = base + san
            i = end
            continue
        if braced:
            proc = _normalize_subsuperscripts(content)
            exponent = f"({proc})"
        else:
            exponent = content
        if not base or base[-1] in "(+-*/=, ":
            out = base + san
        elif base.endswith("}"):
            # Convert the trailing braced group to a parenthesized base.
            depth = 0
            start = -1
            for gi in range(len(base) - 1, -1, -1):
                if base[gi] == "}":
                    depth += 1
                elif base[gi] == "{":
                    depth -= 1
                    if depth == 0:
                        start = gi
                        break
            if start != -1:
                converted = base[:start] + "(" + base[start + 1 : -1] + ")"
                out = converted + f"**{exponent}"
            else:
                out = base + f"**{exponent}"
        else:
            out = base + f"**{exponent}"
        i = end
    return out


def _replace_pipes(s: str) -> str:
    """Rewrite ``||...||`` norms and ``|...|`` absolutes; conditionals become ``,``."""
    # Double-bar norms first (paired runs of exactly ``||``).
    out = ""
    i = 0
    in_norm = False
    while i < len(s):
        if s[i : i + 2] == "||":
            out += ")" if in_norm else "abs("
            in_norm = not in_norm
            i += 2
        else:
            out += s[i]
            i += 1
    s = out
    # Single bars: pair an opening bar with the next bar when the enclosed
    # text contains no top-level separator; otherwise treat as conditional.
    res: list[str] = []
    abs_depth = 0
    i = 0
    while i < len(s):
        if s[i] != "|":
            res.append(s[i])
            i += 1
            continue
        prev = "".join(res).rstrip()
        prev_ch = prev[-1] if prev else ""
        if abs_depth > 0 and prev_ch not in "(+-*/=^,{":
            res.append(")")
            abs_depth -= 1
            i += 1
            continue
        if prev_ch in ("", "(", "+", "-", "*", "/", "=", "^", ",", "{"):
            nxt = s.find("|", i + 1)
            inner = s[i + 1 : nxt] if nxt != -1 else ""
            if nxt != -1 and not re.search(r"[,;=]", inner):
                res.append("abs(")
                abs_depth += 1
            else:
                res.append(",")
            i += 1
            continue
        res.append(",")
        i += 1
    return "".join(res)


def _normalize_brackets(s: str) -> str:
    """Vector ``[...]`` -> parenthesized sums; depth-0 ``,``/``;`` -> ``+``."""
    out: list[str] = []
    stack: list[str] = []
    for ch in s:
        if ch == "[":
            stack.append("[")
            out.append("(")
        elif ch == "]":
            if stack and stack[-1] == "[":
                stack.pop()
            out.append(")")
        elif ch == "(":
            stack.append("(")
            out.append(ch)
        elif ch == ")":
            if stack:
                stack.pop()
            out.append(ch)
        elif ch in ",;":
            if not stack or stack[-1] == "[":
                out.append("+")
            else:
                out.append(ch)
        else:
            out.append(ch)
    return "".join(out)


def _balance_parens(s: str) -> str:
    out: list[str] = []
    depth = 0
    for ch in s:
        if ch == "(":
            depth += 1
            out.append(ch)
        elif ch == ")":
            if depth > 0:
                depth -= 1
                out.append(ch)
        else:
            out.append(ch)
    return "".join(out) + ")" * depth


def _insert_implicit_mul(expr: str) -> str:
    """Insert ``*`` for standard math implicit multiplication."""
    sci_tokens: list[str] = []

    def _stash_sci(m: re.Match[str]) -> str:
        sci_tokens.append(m.group(0))
        return f"__SCI_{len(sci_tokens) - 1}__"

    s = re.sub(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?[eE][+-]?\d+", _stash_sci, expr)
    s = re.sub(r"(?<![A-Za-z0-9_])(\d)\s*([A-Za-z])", r"\1*\2", s)
    s = re.sub(r"(\d)\s*\(", r"\1*(", s)
    s = re.sub(r"\)\s*\(", ")*(", s)
    s = re.sub(r"\)\s*([A-Za-z0-9])", r")*\1", s)
    # Juxtaposed identifiers separated by whitespace: ``Delta W x`` -> ``Delta*W*x``.
    s = re.sub(r"(?<=[A-Za-z0-9_)])\s+(?=[A-Za-z])", "*", s)
    for idx, tok in enumerate(sci_tokens):
        s = s.replace(f"__SCI_{idx}__", tok)
    return s


def _wrap_nested_equalities(s: str) -> str:
    """Rewrite ``f(a=b)`` into ``f(Eq(a, b))`` so SymPy parses conditions.

    SymPy's ``parse_expr`` treats an ``=`` inside a call's parentheses as an
    unexpected Python keyword argument (``ValueError: Unknown options``).
    Wrapping the condition in ``Eq(...)`` preserves its meaning as a symbolic
    equality (indicators such as ``\\chi(z=s)`` or ``\\Pr(n_i=j)``).
    """
    for _ in range(16):
        depth = 0
        stack: list[tuple[str, int]] = []
        hit: tuple[int, int] | None = None
        for i, ch in enumerate(s):
            if ch == "\\" and i + 1 < len(s):
                continue
            if ch in "([{":
                depth += 1
                if ch in "([":
                    stack.append((ch, i))
            elif ch in ")]}" and depth > 0:
                if stack and stack[-1][0] == ("(" if ch == ")" else "[" if ch == "]" else ""):
                    stack.pop()
                depth -= 1
            elif (
                ch == "="
                and depth > 0
                and stack
                and s[i - 1 : i] not in ("<", ">", "!", "=")
                and s[i + 1 : i + 2] != "="
            ):
                hit = (stack[-1][1], i)
                break
        if hit is None:
            return s
        open_idx, eq_idx = hit
        open_ch = s[open_idx]
        close_ch = ")" if open_ch == "(" else "]"
        close_idx = -1
        d = 0
        for j in range(open_idx, len(s)):
            ch = s[j]
            if ch == "\\" and j + 1 < len(s):
                continue
            if ch == open_ch:
                d += 1
            elif ch == close_ch:
                d -= 1
                if d == 0:
                    close_idx = j
                    break
        if close_idx == -1:
            return s
        inner = s[open_idx + 1 : close_idx]
        seg_start = 0
        seg_d = 0
        segs: list[tuple[int, int]] = []
        for k, ch in enumerate(inner):
            if ch == "\\" and k + 1 < len(inner):
                continue
            if ch in "([{":
                seg_d += 1
            elif ch in ")]}" and seg_d > 0:
                seg_d -= 1
            elif ch == "," and seg_d == 0:
                segs.append((seg_start, k))
                seg_start = k + 1
        segs.append((seg_start, len(inner)))
        rel_eq = eq_idx - open_idx - 1
        target_seg = next(
            ((a, b) for a, b in segs if a <= rel_eq < b),
            (0, len(inner)),
        )
        left, right = inner[target_seg[0] : rel_eq], inner[rel_eq + 1 : target_seg[1]]
        new_inner = f"{inner[: target_seg[0]]}Eq({left}, {right}){inner[target_seg[1] :]}"
        s = f"{s[: open_idx + 1]}{new_inner}{s[close_idx:]}"
    return s


def normalize_math_expr(raw: str) -> str:
    """Normalize a LaTeX or plain-text math expression into SymPy syntax."""
    s = str(raw or "").strip()
    s = unwrap_latex_display(s)
    s = re.sub(r"\\label\s*\{[^}]*\}", "", s)
    s = s.replace("&gt;", ">").replace("&lt;", "<").replace("&quot;", '"').replace("&amp;", "&")
    s = s.replace(r"\_", "_")
    s = _strip_side_conditions(s)
    # Leading prose tags left over from align lines (``\text{where} head_i``).
    for _ in range(3):
        t = re.sub(
            r"^\\(?:text|mathrm|textbf|textit)\s*\{\s*(?:where|for|such\s+that)\s*\}\s*[~ ]*",
            "",
            s.strip(),
            flags=re.IGNORECASE,
        )
        if t == s.strip():
            break
        s = t
    s = s.rstrip()
    while s and s[-1] in ".,;":
        # Preserve a trailing ellipsis token by converting it first.
        if s.endswith("..."):
            break
        s = s[:-1].rstrip()
    s = s.replace("...", " dots ")
    s = s.replace("$", "").replace(r"\$", " ")
    s = s.replace("−", "-").replace("–", "-").replace("×", "*").replace("·", "*")
    s = s.replace("≤", "<=").replace("≥", ">=").replace("≠", "!=")
    for uni, name in _UNICODE_GREEK.items():
        s = s.replace(uni, f" {name} ")
    s = re.sub(r"\\(?:left|right|big|Big|bigg|Bigg|displaystyle|limits|nolimits)\b", " ", s)
    s = re.sub(r"\\(?:quad|qquad|,|;|!|:)\b", " ", s)
    s = re.sub(r"\\[,;:! ]", " ", s)
    s = _unwrap_formatting_macros(s)
    s = _replace_latex_fracs(s)
    s = _replace_latex_sqrts(s)
    # Display environments (array / matrices / cases) inside an equation.
    s = re.sub(
        r"\\begin\{(?:array|pmatrix|bmatrix|vmatrix|matrix)\}(?:\s*\{[^{}]*\})?",
        " ( ",
        s,
    )
    s = re.sub(r"\\end\{(?:array|pmatrix|bmatrix|vmatrix|matrix)\}", " ) ", s)
    s = re.sub(r"\\(?:begin|end)\{[A-Za-z]+\*?\}", " ", s)
    s = s.replace(r"\\", " ")
    s = re.sub(r"\\(?:cdot|times|ast)\b", "*", s)
    s = re.sub(r"\\(?:approx|simeq|sim|equiv|propto)\b", " ", s)
    s = re.sub(r"\\(?:le|leq)\b", "<=", s)
    s = re.sub(r"\\(?:ge|geq)\b", ">=", s)
    s = re.sub(r"\\(?:ne|neq)\b", "!=", s)
    s = re.sub(r"\\infty\b", " oo ", s)
    s = re.sub(r"\\(?:ldots|cdots|dots)\b", " dots ", s)
    s = re.sub(r"\\top\b", " top ", s)
    s = re.sub(r"\\prime\b", " prime ", s)
    s = re.sub(r"\\(?:in|notin|subset|subseteq)\b", " inset ", s)
    s = s.replace(r"\%", " ").replace(r"\{", "(").replace(r"\}", ")")
    # Trig / log functions written with braces or bare arguments.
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
    s = _replace_pipes(s)
    s = _normalize_subsuperscripts(s)
    for latex_tok, ident in _GREEK_REPLACEMENTS:
        s = re.sub(
            re.escape(latex_tok) + r"((?:_[A-Za-z0-9]+)*)(?![A-Za-z0-9_])",
            rf" {ident}\1 ",
            s,
        )
    s = re.sub(r"\\([A-Za-z]+)((?:_[A-Za-z0-9]+)+)", r" \1\2 ", s)
    s = re.sub(r"\\([A-Za-z]+)", r" \1 ", s)
    s = re.sub(r"\b(sin|cos|tan|sinh|cosh|tanh|exp|ln|log)\s+([A-Za-z][A-Za-z0-9_]*)", r"\1(\2)", s)
    # A braced function name before ``(`` is a call, not a parenthesized group.
    s = re.sub(r"\{\s*([A-Za-z][A-Za-z0-9_]*)\s*\}\s*\(", r"\1(", s)
    s = s.replace("{", "(").replace("}", ")")
    s = s.replace(":", " ")
    # Thousands separators between digit groups (``10,000`` -> ``10000``).
    s = re.sub(r"(\d),(\d{3})(?!\d)", r"\1\2", s)
    s = _normalize_brackets(s)
    s = _balance_parens(s)
    s = re.sub(r"([A-Za-z][A-Za-z0-9_]*|\d+)\s*!", r"factorial(\1)", s)
    s = s.replace(")!(", ")*(").replace(")!", ")")
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\\(?=\s|$)", "", s)
    s = s.rstrip(".,;*+").strip()
    s = _wrap_nested_equalities(s)
    s = s.replace("~", " ")
    s = re.sub(r"\s+", " ", s).strip()
    s = _insert_implicit_mul(s)
    return s


__all__ = ["normalize_math_expr", "unwrap_latex_display"]
