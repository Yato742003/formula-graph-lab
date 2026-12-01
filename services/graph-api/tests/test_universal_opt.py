"""Property-based tests and sharp-edge regressions for Universal Era-Agnostic OPT & E-Graph."""
from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.context_disambiguator import synthesize_exploratory_reviews
from app.egraph_engine import egraph_check_equivalence
from app.formula_ast import (
    MAX_AST_NODES,
    SYNTAX_HASH_VERSION,
    FormulaParseError,
    ast_node_count,
    ast_to_sympy,
    parse_formula,
)

_IDENT = st.sampled_from(["a", "b", "c", "x", "y", "z", "u", "v", "alpha", "beta", "gamma", "tau"])
_ACCENTS = st.sampled_from(
    ["hat", "widehat", "tilde", "widetilde", "bar", "overline", "underline", "dot", "ddot",
     "mathring"]
)
_NON_ALG_INFIX = st.sampled_from(
    [
        ":=",
        r"\equiv",
        r"\approx",
        r"\otimes",
        r"\oplus",
        r"\odot",
        r"\pm",
        r"\circ",
        r"\overset{a}{=}",
        "||",
    ]
)


def _simple_expr_strategy() -> st.SearchStrategy[str]:
    atom = st.one_of(
        _IDENT,
        st.integers(min_value=1, max_value=9).map(str),
        _IDENT.map(lambda s: f"{s}_{{i}}"),
    )
    return st.one_of(
        st.tuples(atom, atom).map(lambda p: f"{p[0]} + {p[1]}"),
        st.tuples(atom, atom).map(lambda p: rf"\frac{{{p[0]}}}{{{p[1]}}}"),
        st.tuples(atom, atom, atom).map(lambda p: f"{p[0]} = {p[1]} + {p[2]}"),
        st.tuples(atom, atom).map(lambda p: f"({p[0]} - {p[1]})^{{2}}"),
    )


# ── Property 1: Layout-Chrome Hash Invariance ────────────────────────────────


@settings(max_examples=60, deadline=None)
@given(expr=_simple_expr_strategy())
def test_pbt_layout_chrome_invariance_preserves_syntax_hash_v8(expr: str) -> None:
    clean = parse_formula(expr)
    assert clean.syntax_hash_version == SYNTAX_HASH_VERSION

    decorated = rf"\displaystyle \left. {expr} \right.\,, "
    parsed_dec = parse_formula(decorated)
    assert parsed_dec.syntax_hash == clean.syntax_hash
    assert parsed_dec.syntax_hash_version == SYNTAX_HASH_VERSION

    with_period = rf"\textstyle {expr}\;."
    parsed_per = parse_formula(with_period)
    assert parsed_per.syntax_hash == clean.syntax_hash


# ── Property 2: Accent Distinctness & Fail-Closed Invariant ──────────────────


@settings(max_examples=50, deadline=None)
@given(cmd=_ACCENTS, sym=_IDENT)
def test_pbt_accents_preserve_distinct_identity_and_fail_closed(cmd: str, sym: str) -> None:
    latex_sym = rf"\{sym}" if len(sym) > 1 else sym
    accented = parse_formula(rf"\{cmd}{{{latex_sym}}}")
    plain = parse_formula(latex_sym)

    assert accented.root.kind == "accent"
    assert accented.root.value == cmd
    assert accented.free_variables == (f"{cmd}({sym})",)
    assert cmd not in accented.free_variables
    assert sym not in accented.free_variables
    assert accented.syntax_hash != plain.syntax_hash

    with pytest.raises(FormulaParseError) as sym_err:
        ast_to_sympy(accented.root)
    assert sym_err.value.code == "SYMPY_UNSUPPORTED"

    # E-Graph MUST NEVER collapse an accented symbol onto its unaccented base.
    assert (
        egraph_check_equivalence(
            accented.root,
            plain.root,
            symbol_assumptions={
                sym: {"category": "scalar", "domain": "real"},
                f"{cmd}({sym})": {"category": "scalar", "domain": "real"},
            },
        )
        is None
    )


def test_egraph_accented_algebraic_rewrite_works_without_accent_collapse() -> None:
    eq_a = parse_formula(r"\hat{v} = \mu + \Delta k")
    eq_b = parse_formula(r"\frac{\hat{v} - \mu}{\Delta} = k")
    assumptions = {
        "hat(v)": {"category": "scalar", "domain": "real"},
        "mu": {"category": "scalar", "domain": "real"},
        "Delta": {"category": "scalar", "domain": "positive"},
        "k": {"category": "scalar", "domain": "integer"},
    }
    res = egraph_check_equivalence(eq_a.root, eq_b.root, symbol_assumptions=assumptions)
    assert res is not None
    assert res["outcome"] == "supported"

    # Replacing \hat{v} with unaccented v MUST fail closed.
    eq_wrong = parse_formula(r"\frac{v - \mu}{\Delta} = k")
    assert (
        egraph_check_equivalence(
            eq_a.root,
            eq_wrong.root,
            symbol_assumptions={**assumptions, "v": {"category": "scalar", "domain": "real"}},
        )
        is None
    )


# ── Property 3: Non-Algebraic Operator Fail-Closed Invariant ─────────────────


@settings(max_examples=50, deadline=None)
@given(op=_NON_ALG_INFIX, a=_IDENT, b=_IDENT, c=_IDENT)
def test_pbt_non_algebraic_operators_parse_and_fail_closed_in_sympy(
    op: str, a: str, b: str, c: str
) -> None:
    la = rf"\{a}" if len(a) > 1 else a
    lb = rf"\{b}" if len(b) > 1 else b
    lc = rf"\{c}" if len(c) > 1 else c
    parsed = parse_formula(f"{la} {op} {lb}")
    assert parsed.root.kind == "relation"

    with pytest.raises(FormulaParseError) as err:
        ast_to_sympy(parsed.root)
    assert err.value.code == "SYMPY_UNSUPPORTED"

    other = parse_formula(f"{la} {op} ({lb} + {lc} + 1)")
    assert egraph_check_equivalence(parsed.root, other.root) is None


# ── Property 4: Zero-Crash & Budget-Bounded Fuzz Invariant ───────────────────


_FUZZ_TOKENS = st.sampled_from(
    [
        "x",
        "y",
        "1",
        "+",
        "-",
        "=",
        ":=",
        "||",
        "|",
        "\\|",
        "'",
        ",",
        ";",
        ".",
        "(",
        ")",
        "{",
        "}",
        "[",
        "]",
        r"\left.",
        r"\right.",
        r"\langle",
        r"\rangle",
        r"\hat",
        r"\overline",
        r"\otimes",
        r"\cdot",
        r"\text{in }",
        r"\text{for all }",
        r"\begin{aligned}",
        r"\end{aligned}",
        r"\\",
        "&",
        "^",
        "_",
        "*",
        r"\,",
        r"\mathchoice{}{}{}{}",
    ]
)


@settings(max_examples=120, deadline=None)
@given(parts=st.lists(_FUZZ_TOKENS, min_size=1, max_size=28))
def test_pbt_fuzz_universal_parser_never_crashes_and_respects_budget(parts: list[str]) -> None:
    formula = " ".join(parts)
    try:
        parsed = parse_formula(formula)
    except FormulaParseError:
        return
    assert ast_node_count(parsed.root) <= MAX_AST_NODES
    assert parsed.syntax_hash_version == SYNTAX_HASH_VERSION
    assert len(parsed.syntax_hash) == 64


# ── Property 5: E-Graph Flow Matching Index-Juxtaposition & Soundness ────────


@settings(max_examples=25, deadline=None)
@given(
    vec=st.sampled_from(["y", "z", "x"]),
    idx=st.sampled_from(["tau", "t", "s"]),
)
def test_pbt_egraph_index_juxtaposition_flow_matching_and_soundness(vec: str, idx: str) -> None:
    t_tex = rf"\{idx}" if len(idx) > 1 else idx
    v_clean = rf"\boldsymbol{{{vec}}}_{{\text{{clean}}}}"
    v_noisy = rf"\boldsymbol{{{vec}}}_{{\text{{noisy}}}}"
    v_t = rf"\boldsymbol{{{vec}}}_{{{t_tex}}}"
    f_a = f"{v_t}=(1-{t_tex}){v_clean}+{t_tex}{v_noisy}."
    f_b = f"{v_t}-{v_clean}={t_tex}({v_noisy}-{v_clean})"
    f_bad = f"{v_t}-{v_clean}={t_tex}({v_clean}-{v_noisy})"

    pa, pb, pbad = parse_formula(f_a), parse_formula(f_b), parse_formula(f_bad)
    reviews, _ = synthesize_exploratory_reviews([pa, pb], existing_accepted=(), scope="flow")
    assumptions = {
        r.symbol_name: {
            "category": r.reviewed_contract.category,
            "domain": r.reviewed_contract.domain,
        }
        for r in reviews
        if r.reviewed_contract is not None
    }
    assert assumptions[idx]["category"] == "index"
    ok = egraph_check_equivalence(pa.root, pb.root, symbol_assumptions=assumptions)
    assert ok is not None
    assert ok["outcome"] == "supported"
    assert ok["witness"]["method"] == "egraph_equality_saturation"  # type: ignore[index]

    assert egraph_check_equivalence(pa.root, pbad.root, symbol_assumptions=assumptions) is None


# ── Sharp-Edge Regressions & Cross-Era Real Paper Coverage (2017–2026) ───────


def test_sharp_edge_rejections_stay_fail_closed() -> None:
    with pytest.raises(FormulaParseError) as e_text:
        parse_formula(r"\text{hello world}")
    assert e_text.value.code == "UNSUPPORTED_TEXT"

    with pytest.raises(FormulaParseError) as e_env:
        parse_formula(r"\begin{matrix} 1 & 0 \\ 0 & 1 \end{matrix}")
    assert e_env.value.code == "UNSUPPORTED_ENVIRONMENT"

    with pytest.raises(FormulaParseError) as e_empty:
        parse_formula("()")
    assert e_empty.value.code == "EMPTY_GROUP"

    with pytest.raises(FormulaParseError) as e_comma:
        parse_formula("x,")
    assert e_comma.value.code == "TRAILING_INPUT"

    assert parse_formula("1.").root.value == "1."

    with pytest.raises(FormulaParseError) as e_bang:
        parse_formula("x!")
    assert e_bang.value.code == "UNSUPPORTED_TOKEN"

    with pytest.raises(FormulaParseError) as e_verb:
        parse_formula(r"\verb|x|")
    assert e_verb.value.code == "UNSUPPORTED_COMMAND"

    for bad_acc in (r"\check{x}", r"\breve{x}"):
        with pytest.raises(FormulaParseError) as e_acc:
            parse_formula(bad_acc)
        assert e_acc.value.code == "UNSUPPORTED_ACCENT"


@pytest.mark.parametrize(
    "latex",
    [
        # 2020 DDPM KL divergence with infix \|
        (
            r"L = \mathbb{E}_q\left[D_{\mathrm{KL}}\!\left("
            r"q(\mathbf{x}_T|\mathbf{x}_0)\,\|\,p(\mathbf{x}_T)\right)\right]"
        ),
        # 2023 Quantum Gravity: \overset, \text{EE}, \mathchoice, staggered tensor, bra-ket, split
        r"S_{\text{gen}}=\left\langle\frac{A}{4\hbar G_{N}}\right\rangle+S_{\text{EE}},",
        r"\nabla_{a}\xi_{b}\overset{\partial\Sigma}{=}\kappa n_{ab},",
        (
            r"S_{\text{rel}}(\Phi||\Psi)=\beta\langle H_{\xi}^{\Sigma}\rangle_{\Phi}"
            r"-S_{\Phi}^{\text{mat}}+\text{const.},"
        ),
        r"H_{\text{obs}}=-\int_{\Sigma}(T_{\text{obs}})^{a}{}_{b}\xi^{b}\epsilon_{a\ldots}",
        r"|\widehat{\Phi}\rangle=|\Phi,f\rangle\equiv|\Phi\rangle\otimes f(q)",
        (
            r"\displaystyle\begin{split}t&=R\frac{\sinh\left(\frac{\tau}{R}\right)}"
            r"{\cosh(u)+\cosh\left(\frac{\tau}{R}\right)}\\ r&=R\end{split}"
        ),
        (
            r"C_{\zeta}=\left(\frac{1}{8\pi G_{N}}G^{{{a}\mathchoice"
            r"{\makebox[3.5pt][c]{$\displaystyle$}}{\makebox[3.5pt][c]{$\textstyle$}}"
            r"{\makebox[2.4pt][c]{$\scriptstyle$}}{\makebox[1.7pt][c]{$\scriptscriptstyle$}}"
            r"}_{b}}\right)"
        ),
        # 2026 Flow Matching / Fluid Dynamics
        r"\nabla\cdot\boldsymbol{u}=0\quad\text{in }V,",
        r"u^{*}=\frac{u}{u_{\infty}},",
        # 2026 Kalman ID & Wireless Kalman
        r"\displaystyle P=(A-LC)P(A-LC)^{\!\top}\!+I,",
        (
            r"\displaystyle{\mathbb{E}}\left[e_{k}e_{k}^{\top}\right]"
            r"=S^{\star}{\,\succ\,}0,\quad\text{and}\quad\sup_{k\in\mathbb{N}}a_k<\infty"
        ),
        (
            r"\displaystyle\overline{P_{{\bf b}_{t}}}\leq"
            r"\mathbb{E}\left(\left.\mathbf{x}[k]\right|\mathbf{y}[k]\right)"
        ),
        # 2026 PDE Shape Optimization
        (
            r"\mathcal{J}(\Omega)=\int_{\Omega}j(\cdot,u,\nabla u)\,dx,"
            r"\quad\mbox{ for all }\eta\in H^{1}_{0}(\Omega)."
        ),
        # 2026 Quantum Riemannian Hamiltonian Descent
        (
            r"\displaystyle L(\bm{x},\dot{\bm{x}},t)=a(t)\biggl("
            r"\frac{m}{2}\dot{\bm{x}}^{2}-\eta(t)V(\bm{x})\biggr)\,,"
        ),
        (
            r"\displaystyle m\ddot{\bm{x}}+m\frac{\dot{a}}{a}\dot{\bm{x}}"
            r"+\eta\mathop{\mathrm{grad}}\nolimits V(\bm{x})=0\,,"
        ),
        # 2026 Convex Optimization via ODE
        (
            r"\mathcal{L}(\bm{x},\bm{\lambda}):=F(\bm{x})"
            r"+\langle\bm{\lambda},\ \bm{A}\bm{x}-\bm{b}\rangle,"
        ),
    ],
)
def test_cross_era_real_paper_equations_parse_cleanly(latex: str) -> None:
    parsed = parse_formula(latex)
    assert parsed.syntax_hash_version == SYNTAX_HASH_VERSION
    assert len(parsed.syntax_hash) == 64
    for forbidden in ("on", "in", "where", "for", "hat", "dot", "ddot", "overline", "langle"):
        assert forbidden not in parsed.free_variables
