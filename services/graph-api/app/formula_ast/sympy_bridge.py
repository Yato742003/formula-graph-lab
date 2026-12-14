"""Conversion from typed FormulaGraph AST to SymPy expressions."""
from __future__ import annotations

from app.formula_ast.models import (
    _CONSTANTS,
    AstNode,
    FormulaParseError,
    _collect_index_names,
    _is_provably_scalar,
    ast_node_count,
    compound_subscript_name,
)


def _sympy_symbol_for(
    name: str,
    *,
    default_commutative: bool,
    symbol_assumptions: dict[str, dict[str, object]] | None,
):  # noqa: ANN201 — returns sympy.Symbol
    """Construct a SymPy Symbol using only allowlisted human-reviewed contracts.

    Per SymPy domain safety rules: an unconstrained symbol defaults to complex
    and preserves its caller-provided commutativity. Assumptions are attached
    only when explicitly present in ``symbol_assumptions``.
    """
    import sympy

    if not symbol_assumptions or name not in symbol_assumptions:
        return sympy.Symbol(name, commutative=default_commutative)
    spec = symbol_assumptions[name]
    category = spec.get("category")
    domain = spec.get("domain")
    nonzero = bool(spec.get("nonzero", False))
    negative = bool(spec.get("negative", False))
    positive = bool(spec.get("positive", False))
    nonnegative = bool(spec.get("nonnegative", False))
    if category in {"vector", "matrix", "tensor"}:
        return sympy.Symbol(name, commutative=False)
    if category not in {"scalar", "index"}:
        return sympy.Symbol(name, commutative=default_commutative)
    kwargs: dict[str, bool] = {"commutative": True}
    if domain == "positive":
        kwargs["real"] = True
        kwargs["positive"] = True
    elif domain == "non_negative":
        kwargs["real"] = True
        kwargs["nonnegative"] = True
        if nonzero:
            kwargs["positive"] = True
    elif domain == "integer":
        kwargs["integer"] = True
        kwargs["real"] = True
        if positive:
            kwargs["positive"] = True
        elif nonnegative:
            kwargs["nonnegative"] = True
            if nonzero:
                kwargs["positive"] = True
        elif negative:
            kwargs["negative"] = True
        elif nonzero:
            kwargs["nonzero"] = True
    elif domain == "real":
        kwargs["real"] = True
        if negative:
            kwargs["negative"] = True
        elif nonzero:
            kwargs["nonzero"] = True
    elif domain == "complex":
        kwargs["complex"] = True
        if nonzero:
            kwargs["nonzero"] = True
    return sympy.Symbol(name, **kwargs)

_NC_FUNCTION_CACHE: dict[str, type] = {}

def _noncommutative_function(name: str):  # noqa: ANN202
    """Return a cached SymPy Function subclass that preserves non-commutativity."""
    import sympy

    cached = _NC_FUNCTION_CACHE.get(name)
    if cached is not None:
        return cached
    cls = type(f"fgl_nc_{name}", (sympy.Function,), {"is_commutative": False})
    _NC_FUNCTION_CACHE[name] = cls
    return cls

def _is_matrix_like_contract(
    name: str | None,
    symbol_assumptions: dict[str, dict[str, object]] | None,
) -> bool:
    if not name or not symbol_assumptions or name not in symbol_assumptions:
        return False
    return symbol_assumptions[name].get("category") in {"matrix", "vector", "tensor"}

def _tree_has_matrix_contract(
    node: AstNode,
    symbol_assumptions: dict[str, dict[str, object]] | None,
) -> bool:
    if not symbol_assumptions:
        return False
    if node.kind == "symbol" and _is_matrix_like_contract(node.value, symbol_assumptions):
        return True
    if node.kind == "subscript" and len(node.children) >= 1:
        sub_name = compound_subscript_name(node)
        if _is_matrix_like_contract(sub_name, symbol_assumptions):
            return True
    return any(_tree_has_matrix_contract(child, symbol_assumptions) for child in node.children)

def _base_symbol_for_matrix_op(node: AstNode) -> str | None:
    if node.kind == "symbol":
        return node.value
    if node.kind == "style" and len(node.children) == 1:
        return _base_symbol_for_matrix_op(node.children[0])
    if node.kind in {"subscript", "power", "negate"} and node.children:
        return _base_symbol_for_matrix_op(node.children[0])
    if node.kind in {"multiply", "add", "divide"}:
        for child in node.children:
            found = _base_symbol_for_matrix_op(child)
            if found is not None:
                return found
    return None

def _matrix_superscript_tag(
    base: AstNode,
    exp: AstNode,
    symbol_assumptions: dict[str, dict[str, object]] | None,
) -> str | None:
    """Return a matrix superscript tag (e.g. ``W^Q``) when contracts rule out scalar power."""
    if not symbol_assumptions:
        return None
    base_name = _base_symbol_for_matrix_op(base)
    if not _is_matrix_like_contract(base_name, symbol_assumptions):
        return None
    if exp.kind != "symbol" or not exp.value or exp.value in {"T", "top"}:
        return None
    exp_spec = symbol_assumptions.get(exp.value)
    if exp_spec is not None and exp_spec.get("category") in {"scalar", "index"}:
        return None
    if exp_spec is not None and exp_spec.get("category") in {"matrix", "vector", "tensor"}:
        return exp.value
    if len(exp.value) == 1 and exp.value.isupper():
        return exp.value
    return None

def ast_to_sympy(
    node: AstNode,
    *,
    symbol_assumptions: dict[str, dict[str, object]] | None = None,
):  # noqa: ANN201 — returns sympy.Expr
    """Convert an ``AstNode`` tree to a SymPy expression.

    Raises ``FormulaParseError`` with code ``SYMPY_UNSUPPORTED`` for node kinds
    that cannot be represented in SymPy.
    """
    import sympy

    def conv(child: AstNode):  # noqa: ANN202
        return ast_to_sympy(child, symbol_assumptions=symbol_assumptions)

    def cond_to_sympy(cond: AstNode):  # noqa: ANN202
        if cond.kind == "symbol" and cond.attribute("role") == "condition":
            return sympy.S.true
        if cond.kind == "equals" and len(cond.children) == 2:
            return sympy.Eq(conv(cond.children[0]), conv(cond.children[1]))
        if cond.kind == "relation" and len(cond.children) == 2:
            left_c, right_c = cond.children
            if cond.value == "and":
                return sympy.And(cond_to_sympy(left_c), cond_to_sympy(right_c))
            if cond.value == "or":
                return sympy.Or(cond_to_sympy(left_c), cond_to_sympy(right_c))
            rel_map = {
                "neq": sympy.Ne,
                "lt": sympy.Lt,
                "leq": sympy.Le,
                "gt": sympy.Gt,
                "geq": sympy.Ge,
            }
            rel_cls = rel_map.get(cond.value or "")
            if rel_cls is not None:
                return rel_cls(conv(left_c), conv(right_c))
        raise FormulaParseError(
            "SYMPY_UNSUPPORTED",
            f"Unsupported piecewise condition kind {cond.kind!r} ({cond.value!r}).",
        )

    if node.kind == "number":
        return sympy.Number(node.value)

    if node.kind == "symbol":
        if node.value in _CONSTANTS:
            mapping = {"pi": sympy.pi, "infty": sympy.oo, "infinity": sympy.oo}
            return mapping.get(node.value, sympy.Symbol(node.value))
        return _sympy_symbol_for(
            node.value or "x",
            default_commutative=_is_provably_scalar(node),
            symbol_assumptions=symbol_assumptions,
        )

    if node.kind == "add":
        return sympy.Add(*(conv(c) for c in node.children))

    if node.kind == "multiply":
        return sympy.Mul(*(conv(c) for c in node.children))

    if node.kind == "divide":
        if len(node.children) != 2:
            raise FormulaParseError("SYMPY_UNSUPPORTED", "Division requires two operands.")
        return conv(node.children[0]) / conv(node.children[1])

    if node.kind == "power":
        if len(node.children) != 2:
            raise FormulaParseError("SYMPY_UNSUPPORTED", "Power requires two operands.")
        base_node, exp_node = node.children
        if node.attribute("operation") == "transpose":
            base_name = _base_symbol_for_matrix_op(base_node)
            if _is_matrix_like_contract(base_name, symbol_assumptions):
                return _noncommutative_function("transpose")(conv(base_node))
            t_spec = symbol_assumptions.get(exp_node.value or "") if symbol_assumptions else None
            if (
                exp_node.kind == "symbol"
                and exp_node.value == "T"
                and t_spec is not None
                and t_spec.get("category") in {"scalar", "index"}
                and not _tree_has_matrix_contract(base_node, symbol_assumptions)
            ):
                return sympy.Pow(conv(base_node), conv(exp_node))
            raise FormulaParseError(
                "SYMPY_UNSUPPORTED",
                "Symbolic transpose requires confirmed matrix contracts.",
            )
        if node.attribute("operation") == "adjoint":
            base_name = _base_symbol_for_matrix_op(base_node)
            if _is_matrix_like_contract(base_name, symbol_assumptions):
                return _noncommutative_function("adjoint")(conv(base_node))
            raise FormulaParseError(
                "SYMPY_UNSUPPORTED",
                "Symbolic adjoint requires confirmed matrix contracts.",
            )
        tag = _matrix_superscript_tag(base_node, exp_node, symbol_assumptions)
        if tag is not None:
            inner = base_node
            while inner.kind == "style" and len(inner.children) == 1:
                inner = inner.children[0]
            if inner.kind == "subscript" and len(inner.children) == 2:
                sub_base = inner.children[0]
                while sub_base.kind == "style" and len(sub_base.children) == 1:
                    sub_base = sub_base.children[0]
                bname = sub_base.value or "M"
                idx_parts: list[str] = []
                _collect_index_names(inner.children[1], idx_parts)
                suffix = f"__sub_{'_'.join(idx_parts)}" if idx_parts else ""
                return sympy.Symbol(f"{bname}__sup_{tag}{suffix}", commutative=False)
            bname = inner.value or _base_symbol_for_matrix_op(inner) or "M"
            return sympy.Symbol(f"{bname}__sup_{tag}", commutative=False)
        return sympy.Pow(conv(base_node), conv(exp_node))

    if node.kind == "negate":
        return -conv(node.children[0])

    if node.kind == "equals":
        if len(node.children) != 2:
            raise FormulaParseError("SYMPY_UNSUPPORTED", "Equality requires two sides.")
        lhs = conv(node.children[0])
        rhs = conv(node.children[1])
        return sympy.Eq(lhs, rhs)

    if node.kind == "call":
        if not node.children:
            raise FormulaParseError("SYMPY_UNSUPPORTED", "Function call with no children.")
        func_node = node.children[0]
        unwrapped_fn = func_node
        while unwrapped_fn.kind == "style" and len(unwrapped_fn.children) == 1:
            unwrapped_fn = unwrapped_fn.children[0]
        args = [conv(c) for c in node.children[1:]]
        builtin = {
            "sin": sympy.sin,
            "cos": sympy.cos,
            "tan": sympy.tan,
            "sec": sympy.sec,
            "csc": sympy.csc,
            "cot": sympy.cot,
            "sinh": sympy.sinh,
            "cosh": sympy.cosh,
            "tanh": sympy.tanh,
            "exp": sympy.exp,
            "log": sympy.log,
            "ln": sympy.ln,
            "sqrt": sympy.sqrt,
            "abs": sympy.Abs,
            "floor": sympy.floor,
            "ceil": sympy.ceiling,
            "round": sympy.Function("round"),
            "det": sympy.Function("det"),
            "tr": sympy.Function("tr"),
            "Tr": sympy.Function("Tr"),
        }
        call_name: str | None = None
        fallback_base: str | None = None
        if unwrapped_fn.kind == "symbol" and unwrapped_fn.value:
            call_name = unwrapped_fn.value
        elif unwrapped_fn.kind == "subscript":
            call_name = compound_subscript_name(unwrapped_fn)
            fallback_base = _base_symbol_for_matrix_op(unwrapped_fn)
        name = call_name or func_node.value or "f"
        fn = builtin.get(name)
        if fn is not None:
            if callable(fn) and not isinstance(fn, sympy.Function):
                return fn(*args)
            return fn(*args)
        # Contract-aware implicit multiplication: ONLY when an explicit contract proves
        # the callable symbol is a scalar/index/matrix/vector/tensor (never function/distribution)
        # and there is a single parenthesized argument, e.g. a(a - 1), A(B + C), T_d(x - y).
        if symbol_assumptions and len(args) == 1 and call_name:
            fn_spec = symbol_assumptions.get(call_name)
            if fn_spec is None and fallback_base:
                fn_spec = symbol_assumptions.get(fallback_base)
            if fn_spec is not None and fn_spec.get("category") in {
                "scalar",
                "index",
                "vector",
                "matrix",
                "tensor",
            }:
                return conv(func_node) * args[0]
        if any(getattr(arg, "is_commutative", True) is False for arg in args):
            return _noncommutative_function(name)(*args)
        return sympy.Function(name)(*args)

    if node.kind in {"sum", "product"}:
        binder = node.attribute("binder")
        if binder and len(node.children) >= 3:
            var = sympy.Symbol(binder, integer=True, real=True)
            lower = conv(node.children[0])
            upper = conv(node.children[1])
            inner_assumptions = {
                **(symbol_assumptions or {}),
                binder: {"category": "index", "domain": "integer"},
            }
            body = ast_to_sympy(node.children[2], symbol_assumptions=inner_assumptions)
            # Extract the starting value from an equality like `i=1`.
            if isinstance(lower, sympy.Eq):
                lower = lower.rhs
            cls = sympy.Sum if node.kind == "sum" else sympy.Product
            return cls(body, (var, lower, upper))
        kind_label = "Sum" if node.kind == "sum" else "Product"
        raise FormulaParseError(
            "SYMPY_UNSUPPORTED", f"{kind_label} binder requires lower, upper, and body.",
        )

    if node.kind == "subscript":
        # Represent subscripted symbols as indexed SymPy Symbols.
        base = node.children[0] if node.children else node
        while base.kind == "style" and len(base.children) == 1:
            base = base.children[0]
        idx_parts: list[str] = []
        if len(node.children) >= 2:
            _collect_index_names(node.children[1], idx_parts)
        if base.kind == "power" and len(base.children) == 2:
            tag = _matrix_superscript_tag(base.children[0], base.children[1], symbol_assumptions)
            if tag is not None:
                bname = _base_symbol_for_matrix_op(base.children[0]) or "M"
                suffix = f"__sub_{'_'.join(idx_parts)}" if idx_parts else ""
                return sympy.Symbol(f"{bname}__sup_{tag}{suffix}", commutative=False)
            raise FormulaParseError(
                "SYMPY_UNSUPPORTED",
                "Subscripted power requires a confirmed matrix superscript tag.",
            )
        if base.kind != "symbol" or not base.value:
            raise FormulaParseError(
                "SYMPY_UNSUPPORTED",
                "Complex subscript base cannot be converted to SymPy.",
            )
        name = base.value
        indexed_name = f"{name}_{'_'.join(idx_parts)}" if idx_parts else name
        if symbol_assumptions:
            if indexed_name in symbol_assumptions:
                return _sympy_symbol_for(
                    indexed_name,
                    default_commutative=True,
                    symbol_assumptions=symbol_assumptions,
                )
            if name in symbol_assumptions:
                category = symbol_assumptions[name].get("category")
                if category in {"vector", "matrix", "tensor"}:
                    return sympy.Symbol(indexed_name, commutative=False)
                if category in {"scalar", "index"}:
                    return _sympy_symbol_for(
                        indexed_name,
                        default_commutative=True,
                        symbol_assumptions={indexed_name: symbol_assumptions[name]},
                    )
        return sympy.Symbol(indexed_name)

    if node.kind == "piecewise":
        if not node.children:
            raise FormulaParseError("SYMPY_UNSUPPORTED", "Empty piecewise expression.")
        branches = []
        for branch in node.children:
            if branch.kind != "case" or len(branch.children) != 2:
                raise FormulaParseError("SYMPY_UNSUPPORTED", "Malformed piecewise branch.")
            branches.append((conv(branch.children[0]), cond_to_sympy(branch.children[1])))
        return sympy.Piecewise(*branches)

    if node.kind == "sequence":
        # Return a tuple of converted children.
        return sympy.Tuple(*(conv(c) for c in node.children))

    if node.kind == "style":
        if node.children:
            return conv(node.children[0])
        raise FormulaParseError("SYMPY_UNSUPPORTED", "Empty style node.")

    if node.kind == "distribution":
        # Treat distributions as named functions, or scalar/index implicit multiplication.
        if node.children:
            name = node.children[0].value or "D"
            args = [conv(c) for c in node.children[1:]]
            if symbol_assumptions and len(args) == 1:
                fn_spec = symbol_assumptions.get(name)
                if fn_spec is not None and fn_spec.get("category") in {"scalar", "index"}:
                    return conv(node.children[0]) * args[0]
            return sympy.Function(name)(*args)
        raise FormulaParseError("SYMPY_UNSUPPORTED", "Empty distribution node.")

    if node.kind == "integral":
        binder = node.attribute("binder")
        if binder and len(node.children) >= 3:
            var = sympy.Symbol(binder, real=True)
            lower = conv(node.children[0])
            upper = conv(node.children[1])
            body = conv(node.children[2])
            return sympy.Integral(body, (var, lower, upper))
        raise FormulaParseError(
            "SYMPY_UNSUPPORTED", "Integral binder requires lower, upper, and body.",
        )

    raise FormulaParseError(
        "SYMPY_UNSUPPORTED", f"Cannot convert {node.kind!r} to SymPy.",
    )

def sympy_equivalent(a: AstNode, b: AstNode) -> bool | None:
    """Legacy helper: Check algebraic equivalence of two ASTs using SymPy.

    DEPRECATED / NON-AUTHORITATIVE:
    This function is a legacy structural heuristic and MUST NOT be used as
    an authority for scientific equivalence or refutation. Failure to simplify
    to zero does not imply refutation.
    Authoritative verification must use ``app.verification.run_symbolic_check``.
    """
    import sympy

    # Symbolic simplification can grow rapidly. Structural hashing remains
    # available for larger inputs, while the optional CAS check stays bounded.
    if ast_node_count(a) > 256 or ast_node_count(b) > 256:
        return None

    try:
        expr_a = ast_to_sympy(a)
        expr_b = ast_to_sympy(b)
    except FormulaParseError:
        return None

    # Handle Eq objects.
    if isinstance(expr_a, sympy.Eq) and isinstance(expr_b, sympy.Eq):
        return bool(
            sympy.simplify(expr_a.lhs - expr_b.lhs) == 0
            and sympy.simplify(expr_a.rhs - expr_b.rhs) == 0
        )

    if isinstance(expr_a, sympy.Eq) or isinstance(expr_b, sympy.Eq):
        return False

    try:
        return bool(sympy.simplify(expr_a - expr_b) == 0)
    except (TypeError, AttributeError):
        return None
