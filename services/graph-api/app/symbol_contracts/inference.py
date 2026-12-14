"""Static contract inference, shape compatibility checking, and review application."""
from __future__ import annotations

from fractions import Fraction

from app.formula_ast import AstNode, ParsedFormula, ParsedSymbol, compound_subscript_name
from app.scalar_constraints import build_symbol_assumptions as build_symbol_assumptions
from app.scalar_constraints import latest_contract_reviews as latest_contract_reviews
from app.symbol_contracts.models import (
    CONFIDENCE_THRESHOLD,
    ContractReview,
    InferredCategory,
    ShadowWarning,
    ShapeError,
    SymbolContract,
    SymbolDomain,
)


def apply_contract_reviews(
    inferred: list[SymbolContract],
    reviews: list[ContractReview],
    *,
    scope: str,
) -> list[SymbolContract]:
    """Resolve accepted human reviews for trusted internal computation.

    The review records remain the authority and must be persisted separately.
    This helper never accepts review-shaped client data and is not exposed by
    the formula parse endpoint.
    """
    inferred_names = {contract.name for contract in inferred}
    reviewed_names = [review.symbol_name for review in reviews]
    if len(reviewed_names) != len(set(reviewed_names)):
        raise ValueError("Contract reviews must have unique symbol names.")
    unknown = sorted(set(reviewed_names) - inferred_names)
    if unknown:
        raise ValueError(f"Contract review references unknown symbol: {unknown[0]}")
    if any(review.scope != scope for review in reviews):
        raise ValueError("Contract review scope does not match the formula scope.")
    rejected = next((review for review in reviews if review.decision == "rejected"), None)
    if rejected is not None:
        raise ValueError(f"Contract review rejected symbol: {rejected.symbol_name}")
    by_name = {review.symbol_name: review for review in reviews}
    resolved: list[SymbolContract] = []
    for contract in inferred:
        review = by_name.get(contract.name)
        reviewed = review.reviewed_contract if review else None
        if reviewed is None:
            resolved.append(contract)
            continue
        resolved.append(
            contract.model_copy(
                update={
                    "category": reviewed.category,
                    "shape": reviewed.shape,
                    "domain": reviewed.domain,
                    "constraints": reviewed.constraints,
                    "scope": reviewed.scope or contract.scope,
                    "review_required": False,
                }
            )
        )
    return resolved

def collect_compound_subscript_coverage(
    root: AstNode,
) -> tuple[dict[str, set[str]], set[str]]:
    """Collect compound subscript names per base symbol and bare occurrences outside subscripts.

    Returns ``(subscripts_by_base, bare_bases)`` where:
    - ``subscripts_by_base["d"] == {"d_k", "d_v"}`` for a formula using ``d_k`` and ``d_v``.
    - ``bare_bases`` holds symbols that also appear standalone outside a compound subscript
      (so partial coverage like ``d + 1/sqrt(d_k)`` always stays fail-closed on bare ``d``).
    """
    subscripts_by_base: dict[str, set[str]] = {}
    bare_bases: set[str] = set()

    def walk(node: AstNode, *, in_subscript_index: bool = False) -> None:
        if node.kind == "subscript" and len(node.children) == 2:
            joined = compound_subscript_name(node)
            if joined is not None:
                base = node.children[0]
                while base.kind == "style" and len(base.children) == 1:
                    base = base.children[0]
                if base.kind == "symbol" and base.value:
                    subscripts_by_base.setdefault(base.value, set()).add(joined)
                    walk(node.children[1], in_subscript_index=True)
                    return
        if node.kind == "symbol" and node.value and not in_subscript_index:
            bare_bases.add(node.value)
            return
        if node.kind == "call" and node.children:
            fn = node.children[0]
            if fn.kind == "subscript" and compound_subscript_name(fn) is not None:
                walk(fn, in_subscript_index=False)
            elif fn.kind == "symbol" and fn.value:
                bare_bases.add(fn.value)
            else:
                walk(fn, in_subscript_index=False)
            for arg in node.children[1:]:
                walk(arg, in_subscript_index=False)
            return
        for child in node.children:
            walk(child, in_subscript_index=in_subscript_index)

    walk(root)
    return subscripts_by_base, bare_bases

def resolve_contracts_with_reviews(
    parsed: ParsedFormula,
    reviews: list[ContractReview],
    *,
    scope: str | None = None,
    section_id: str | None = None,
    extraction_confidence: float = 1.0,
) -> list[SymbolContract]:
    """Infer contracts and apply reviews for both base symbols and compound subscripts (``d_k``).

    Fail-closed guarantees:
    - Rejected or out-of-scope reviews still raise ``ValueError`` (matching
      ``apply_contract_reviews``).
    - Base symbol placeholders (e.g. ``d: vector('?')``) are elided ONLY when 100% of occurrences
      of ``d`` in the formula are inside reviewed compound subscripts (e.g. ``d_k``, ``d_v``).
    - If ``d`` ALSO appears bare (``d + 1/sqrt(d_k)``), bare ``d`` is reset to ``unknown`` so it
      cannot bypass review or spuriously trigger vector-broadcast errors.
    """
    inferred = infer_contracts(
        parsed,
        section_id=section_id,
        extraction_confidence=extraction_confidence,
    )
    if not reviews:
        return inferred

    inferred_names = {c.name for c in inferred}
    subscripts_by_base, bare_bases = collect_compound_subscript_coverage(parsed.root)
    all_compound_names = {name for names in subscripts_by_base.values() for name in names}

    direct_applicable = [r for r in reviews if r.symbol_name in inferred_names]
    compound_applicable = [
        r
        for r in reviews
        if r.symbol_name in all_compound_names and r.symbol_name not in inferred_names
    ]

    effective_scope = scope or ""
    if compound_applicable:
        if any(r.scope != effective_scope for r in compound_applicable):
            raise ValueError("Contract review scope does not match the formula scope.")
        rejected_compound = next(
            (r for r in compound_applicable if r.decision == "rejected"), None,
        )
        if rejected_compound is not None:
            raise ValueError(f"Contract review rejected symbol: {rejected_compound.symbol_name}")

    resolved = (
        apply_contract_reviews(inferred, direct_applicable, scope=effective_scope)
        if direct_applicable
        else list(inferred)
    )
    if not compound_applicable:
        return resolved

    accepted_compound: dict[str, ContractReview] = {}
    for review in latest_contract_reviews(compound_applicable):
        if review.decision == "accepted" and review.reviewed_contract is not None:
            accepted_compound[review.symbol_name] = review

    directly_reviewed_names = {r.symbol_name for r in direct_applicable}
    filtered: list[SymbolContract] = []
    for contract in resolved:
        base_subs = subscripts_by_base.get(contract.name)
        if (
            base_subs
            and contract.name not in directly_reviewed_names
            and base_subs.issubset(accepted_compound)
        ):
            if contract.name in bare_bases:
                # Bare symbol still unreviewed: do not inherit vector type from reviewed d_k.
                filtered.append(
                    contract.model_copy(
                        update={"category": "unknown", "shape": None, "review_required": True}
                    )
                )
            # Otherwise every occurrence of base is covered by reviewed compound subscripts.
            continue
        filtered.append(contract)

    for cname in sorted(accepted_compound):
        rev = accepted_compound[cname]
        rc = rev.reviewed_contract
        assert rc is not None
        filtered.append(
            SymbolContract(
                name=cname,
                category=rc.category,
                shape=rc.shape,
                domain=rc.domain,
                constraints=rc.constraints,
                scope=rc.scope or section_id,
                inference_confidence=1.0,
                review_required=False,
            )
        )
    return filtered

def infer_contracts(
    formula: ParsedFormula,
    *,
    section_id: str | None = None,
    extraction_confidence: float = 1.0,
) -> list[SymbolContract]:
    """Convert a formula's ``ParsedSymbol`` list into typed contracts.

    Symbols classified as ``function`` or ``distribution`` are assigned
    ``shape=None`` (not applicable).  Scalars get shape ``()``, vectors get a
    single unknown dimension, matrices two, and tensors three. Explicit
    ``x \\in \\mathbb{R}^{...}`` clauses refine inferred domain and shape hints
    without impersonating a human ``ContractReview``.
    """
    domain_hints = _extract_domain_clause_hints(formula.root)
    contracts: list[SymbolContract] = []
    for sym in formula.symbols:
        hint = domain_hints.get(sym.name)
        category: InferredCategory = hint[0] if hint is not None else sym.category
        shape = hint[1] if hint is not None else _infer_shape(sym)
        domain = hint[2] if hint is not None else _infer_domain(sym)
        confidence = _compute_confidence(sym, extraction_confidence)
        contracts.append(
            SymbolContract(
                name=sym.name,
                category=category,
                shape=shape,
                domain=domain,
                constraints=[],
                scope=section_id,
                inference_confidence=confidence,
                review_required=confidence < CONFIDENCE_THRESHOLD,
            )
        )
    return contracts

_DOMAIN_SPACE_MAP: dict[str, SymbolDomain] = {
    "R": "real",
    "Z": "integer",
    "C": "complex",
    "N": "positive",
}

def _render_dim_expr(node: AstNode) -> int | str:
    if node.kind == "number" and node.value and node.value.isdigit():
        return int(node.value)
    if node.kind == "symbol" and node.value:
        return node.value
    if node.kind == "style" and len(node.children) == 1:
        return _render_dim_expr(node.children[0])
    if node.kind == "subscript" and len(node.children) == 2:
        return f"{_render_dim_expr(node.children[0])}_{_render_dim_expr(node.children[1])}"
    if node.kind == "power" and len(node.children) == 2:
        return f"{_render_dim_expr(node.children[0])}^{_render_dim_expr(node.children[1])}"
    if node.kind == "add" and node.children:
        return "+".join(str(_render_dim_expr(c)) for c in node.children)
    if node.kind == "multiply" and node.children:
        return "*".join(str(_render_dim_expr(c)) for c in node.children)
    return "?"

def _domain_space_hint(
    rhs: AstNode,
) -> tuple[InferredCategory, tuple[int | str, ...], SymbolDomain] | None:
    if (
        rhs.kind == "symbol"
        and rhs.attribute("style") == "blackboard"
        and rhs.value in _DOMAIN_SPACE_MAP
    ):
        return ("scalar", (), _DOMAIN_SPACE_MAP[rhs.value])
    if rhs.kind == "power" and len(rhs.children) == 2:
        base_hint = _domain_space_hint(rhs.children[0])
        if base_hint is None:
            return None
        exp = rhs.children[1]
        dims = (
            tuple(_render_dim_expr(c) for c in exp.children)
            if exp.kind == "multiply" and exp.value == "times" and exp.children
            else (_render_dim_expr(exp),)
        )
        category: InferredCategory = (
            "vector" if len(dims) == 1 else "matrix" if len(dims) == 2 else "tensor"
        )
        return (category, dims, base_hint[2])
    if rhs.kind == "subscript" and len(rhs.children) == 2:
        base_hint = _domain_space_hint(rhs.children[0])
        if base_hint is not None:
            return (base_hint[0], base_hint[1], "positive")
    return None

def _domain_target_name(lhs: AstNode) -> str | None:
    if lhs.kind == "equals" and lhs.children:
        return _domain_target_name(lhs.children[0])
    if lhs.kind == "symbol":
        return lhs.value
    if lhs.kind == "style" and len(lhs.children) == 1:
        return _domain_target_name(lhs.children[0])
    if lhs.kind == "subscript" and lhs.children:
        return _domain_target_name(lhs.children[0])
    if lhs.kind == "accent" and lhs.value and len(lhs.children) == 1:
        inner = _domain_target_name(lhs.children[0])
        return f"{lhs.value}({inner})" if inner else None
    return None

def _extract_domain_clause_hints(
    root: AstNode,
) -> dict[str, tuple[InferredCategory, tuple[int | str, ...], SymbolDomain]]:
    hints: dict[str, tuple[InferredCategory, tuple[int | str, ...], SymbolDomain]] = {}

    def walk(node: AstNode) -> None:
        if node.kind == "relation" and node.value == "in" and len(node.children) == 2:
            target = _domain_target_name(node.children[0])
            parsed = _domain_space_hint(node.children[1])
            if target and parsed is not None and target not in hints:
                hints[target] = parsed
            return
        if node.kind == "sequence":
            for child in node.children:
                walk(child)

    walk(root)
    return hints

def _infer_shape(sym: ParsedSymbol) -> tuple[int | str, ...] | None:
    if sym.category in {"function", "distribution", "unknown"}:
        return None
    if sym.category in {"scalar", "index"}:
        return ()
    index_count = len(sym.indices)
    inferred_rank = {
        "vector": 1,
        "matrix": 2,
        "tensor": max(3, index_count),
    }[sym.category]
    return tuple("?" for _ in range(max(inferred_rank, index_count)))

def _infer_domain(sym: ParsedSymbol) -> SymbolDomain:
    if sym.category in {"function", "distribution"}:
        return "real"
    return "real"

def _compute_confidence(sym: ParsedSymbol, extraction_confidence: float) -> float:
    base = extraction_confidence
    # Unknown category has no structural evidence — always low confidence.
    if sym.category == "unknown":
        return min(base, CONFIDENCE_THRESHOLD - 0.1)
    # Style annotations increase confidence.
    if sym.style is not None:
        base = min(base + 0.1, 1.0)
    # Index-only symbols are high confidence since they are structurally determined.
    if sym.category == "index":
        return min(base + 0.1, 1.0)
    # Functions detected via \operatorname or known commands are high confidence.
    if sym.category in {"function", "distribution"}:
        return min(base + 0.05, 1.0)
    return base

def check_shape_compatibility(
    contracts: list[SymbolContract],
    formula: ParsedFormula,
) -> list[ShapeError]:
    """Return shape errors without permitting implicit broadcasting."""
    _, errors = infer_expression_shape(contracts, formula)
    return errors

def infer_expression_shape(
    contracts: list[SymbolContract],
    formula: ParsedFormula,
) -> tuple[tuple[int | str, ...] | None, list[ShapeError]]:
    """Infer the root shape using ordered tensor contraction for multiplication."""
    contract_map = {c.name: c for c in contracts}
    errors: list[ShapeError] = []
    shape = _infer_node_shape(formula.root, contract_map, errors, path="root")
    return (None if errors else shape), errors

_SHAPE_PRESERVING_FUNCTIONS = frozenset(
    {
        "sqrt",
        "exp",
        "log",
        "ln",
        "sin",
        "cos",
        "tan",
        "sinh",
        "cosh",
        "tanh",
        "abs",
        "floor",
        "ceil",
        "round",
        "softmax",
    }
)

def _is_zero_literal(node: AstNode) -> bool:
    if node.kind == "style" and len(node.children) == 1:
        return _is_zero_literal(node.children[0])
    if node.kind == "negate" and len(node.children) == 1:
        return _is_zero_literal(node.children[0])
    if node.kind == "number" and node.value is not None:
        try:
            return Fraction(node.value) == 0
        except (ValueError, ZeroDivisionError):
            return False
    return False

def _root_symbol_name(node: AstNode) -> str | None:
    if node.kind == "symbol":
        return node.value
    if node.kind == "style" and len(node.children) == 1:
        return _root_symbol_name(node.children[0])
    if node.kind in {"power", "subscript"} and node.children:
        return _root_symbol_name(node.children[0])
    return None

def _infer_node_shape(
    node: AstNode,
    contracts: dict[str, SymbolContract],
    errors: list[ShapeError],
    path: str,
) -> tuple[int | str, ...] | None:
    if node.kind == "symbol" and node.value:
        c = contracts.get(node.value)
        return c.shape if c else None
    if node.kind == "number":
        return ()
    if node.kind == "subscript" and node.children:
        joined = compound_subscript_name(node)
        if joined and joined in contracts:
            return contracts[joined].shape
        base = node.children[0]
        while base.kind == "style" and len(base.children) == 1:
            base = base.children[0]
        if base.kind == "power":
            base_shape = _infer_node_shape(base, contracts, errors, f"{path}.base")
            base_name = _root_symbol_name(base)
            c = contracts.get(base_name) if base_name else None
        else:
            c = contracts.get(base.value) if base.kind == "symbol" and base.value else None
            base_shape = c.shape if c else None
        if base_shape is None:
            return None
        index_count = _index_count(node.children[1]) if len(node.children) > 1 else 0
        # ponytail: 1-indexed matrix preserves (rows, cols) family/head shape (e.g. Q_j, W_j^Q),
        # ceiling: row-slice notation A_i on 2D matrices needs explicit rank-1 annotation,
        # upgrade: explicit slice-mode annotation in ContractReview.
        if c is not None and c.category == "matrix" and index_count == 1:
            return base_shape
        return (
            base_shape[:-index_count]
            if index_count and len(base_shape) >= index_count
            else base_shape
        )
    if node.kind == "style" and node.children:
        return _infer_node_shape(node.children[0], contracts, errors, f"{path}.style")
    if node.kind == "negate" and node.children:
        return _infer_node_shape(node.children[0], contracts, errors, f"{path}.negate")
    if node.kind == "call" and node.children:
        fn = node.children[0]
        unwrapped_fn = fn
        while unwrapped_fn.kind == "style" and len(unwrapped_fn.children) == 1:
            unwrapped_fn = unwrapped_fn.children[0]
        arg_shapes = [
            _infer_node_shape(arg, contracts, errors, f"{path}.call[{index}]")
            for index, arg in enumerate(node.children[1:], start=1)
        ]
        if (
            unwrapped_fn.kind == "symbol"
            and unwrapped_fn.value in {"Tr", "tr"}
            and len(arg_shapes) == 1
        ):
            fn_contract = contracts.get(unwrapped_fn.value)
            if (
                unwrapped_fn.attribute("role") == "function"
                or fn_contract is None
                or fn_contract.category not in {"scalar", "index", "vector", "matrix", "tensor"}
            ):
                arg_shape = arg_shapes[0]
                if arg_shape is not None:
                    if len(arg_shape) != 2:
                        errors.append(
                            ShapeError(
                                message=(
                                    f"Trace argument must be a 2D square matrix, got {arg_shape}."
                                ),
                                node_path=f"{path}.call[1]",
                                symbols=_child_symbol_names(node.children[1]),
                            )
                        )
                        return None
                    if not _dimensions_compatible(arg_shape[0], arg_shape[1]):
                        errors.append(
                            ShapeError(
                                message=(
                                    "Trace requires a square matrix, "
                                    f"got non-square shape {arg_shape}."
                                ),
                                node_path=f"{path}.call[1]",
                                symbols=_child_symbol_names(node.children[1]),
                            )
                        )
                        return None
                return ()
        if (
            unwrapped_fn.kind == "symbol"
            and unwrapped_fn.value in _SHAPE_PRESERVING_FUNCTIONS
            and arg_shapes
        ):
            return arg_shapes[0]
        # Contract-aware implicit multiplication shape inference: a(a - 1), A(B + C), T_d(x - y).
        if len(arg_shapes) == 1:
            fn_name: str | None = None
            if unwrapped_fn.kind == "symbol" and unwrapped_fn.value:
                fn_name = unwrapped_fn.value
            elif unwrapped_fn.kind == "subscript":
                fn_name = compound_subscript_name(unwrapped_fn)
            fn_contract = contracts.get(fn_name) if fn_name else None
            if fn_contract is None and unwrapped_fn.kind == "subscript":
                base_name = _root_symbol_name(unwrapped_fn)
                fn_contract = contracts.get(base_name) if base_name else None
            if fn_contract is not None and fn_contract.category in {"scalar", "index"}:
                return arg_shapes[0]
            if (
                fn_contract is not None
                and fn_contract.category in {"vector", "matrix", "tensor"}
                and fn_contract.shape is not None
            ):
                return _contract_shapes(
                    fn_contract.shape,
                    arg_shapes[0],
                    fn,
                    node.children[1],
                    errors,
                    f"{path}.call_mul",
                )
        return None
    if node.kind == "multiply":
        if node.children:
            first_fn = node.children[0]
            while first_fn.kind == "style" and len(first_fn.children) == 1:
                first_fn = first_fn.children[0]
            if (
                first_fn.kind == "symbol"
                and first_fn.value in {"Tr", "tr"}
                and first_fn.attribute("role") == "function"
                and len(node.children) >= 2
            ):
                inner_node = (
                    node.children[1]
                    if len(node.children) == 2
                    else AstNode("multiply", children=node.children[1:])
                )
                arg_shape = _infer_node_shape(inner_node, contracts, errors, f"{path}.trace_arg")
                if arg_shape is not None:
                    if len(arg_shape) != 2:
                        errors.append(
                            ShapeError(
                                message=(
                                    f"Trace argument must be a 2D square matrix, got {arg_shape}."
                                ),
                                node_path=f"{path}.trace_arg",
                                symbols=_child_symbol_names(inner_node),
                            )
                        )
                        return None
                    if not _dimensions_compatible(arg_shape[0], arg_shape[1]):
                        errors.append(
                            ShapeError(
                                message=(
                                    "Trace requires a square matrix, "
                                    f"got non-square shape {arg_shape}."
                                ),
                                node_path=f"{path}.trace_arg",
                                symbols=_child_symbol_names(inner_node),
                            )
                        )
                        return None
                return ()
        child_shapes = [
            _infer_node_shape(child, contracts, errors, f"{path}.multiply[{index}]")
            for index, child in enumerate(node.children)
        ]
        if not child_shapes:
            return None
        result = child_shapes[0]
        for index, next_shape in enumerate(child_shapes[1:], start=1):
            result = _contract_shapes(
                result,
                next_shape,
                node.children[index - 1],
                node.children[index],
                errors,
                f"{path}.multiply[{index - 1}:{index}]",
            )
        return result

    if node.kind == "add":
        shapes = [
            _infer_node_shape(child, contracts, errors, f"{path}.add[{index}]")
            for index, child in enumerate(node.children)
        ]
        known = [(i, s) for i, s in enumerate(shapes) if s is not None]
        if known:
            base_index, base_shape = known[0]
            for other_index, other_shape in known[1:]:
                if _shapes_compatible(base_shape, other_shape):
                    continue
                names = _child_symbol_names(node.children[base_index], node.children[other_index])
                errors.append(
                    ShapeError(
                        message=f"No implicit broadcasting: {base_shape} + {other_shape}",
                        node_path=f"{path}.add[{base_index}:{other_index}]",
                        symbols=names,
                    )
                )
            return base_shape
        return None

    if node.kind == "divide" and len(node.children) == 2:
        numerator = _infer_node_shape(node.children[0], contracts, errors, f"{path}.numerator")
        denominator = _infer_node_shape(node.children[1], contracts, errors, f"{path}.denominator")
        if denominator is not None and not _is_scalar(denominator):
            errors.append(
                ShapeError(
                    message="Division denominator must be scalar.",
                    node_path=f"{path}.denominator",
                    symbols=_child_symbol_names(node.children[1]),
                )
            )
        return numerator

    if node.kind == "power" and len(node.children) == 2:
        base = _infer_node_shape(node.children[0], contracts, errors, f"{path}.base")
        if (
            node.attribute("operation") in {"transpose", "adjoint"}
            and base is not None
            and len(base) >= 2
        ):
            return (*base[:-2], base[-1], base[-2])
        return base

    if node.kind == "equals" and len(node.children) == 2:
        left = _infer_node_shape(node.children[0], contracts, errors, f"{path}.left")
        right = _infer_node_shape(node.children[1], contracts, errors, f"{path}.right")
        if left is not None and right is not None and not _shapes_compatible(left, right):
            if _is_zero_literal(node.children[1]):
                return left
            if _is_zero_literal(node.children[0]):
                return right
            errors.append(
                ShapeError(
                    message=f"Equality shape mismatch: {left} vs {right}",
                    node_path=path,
                    symbols=_child_symbol_names(*node.children),
                )
            )
        return left

    if node.kind == "piecewise":
        branch_shapes: list[tuple[int, tuple[int | str, ...]]] = []
        for index, branch in enumerate(node.children):
            if branch.kind != "case" or len(branch.children) != 2:
                continue
            val_shape = _infer_node_shape(
                branch.children[0], contracts, errors, f"{path}.case[{index}].value",
            )
            _infer_node_shape(
                branch.children[1], contracts, errors, f"{path}.case[{index}].condition",
            )
            if val_shape is not None:
                branch_shapes.append((index, val_shape))
        if branch_shapes:
            base_index, base_shape = branch_shapes[0]
            for other_index, other_shape in branch_shapes[1:]:
                if _shapes_compatible(base_shape, other_shape):
                    continue
                errors.append(
                    ShapeError(
                        message=(
                            f"Piecewise branch shape mismatch: {base_shape} vs {other_shape}"
                        ),
                        node_path=f"{path}.case[{base_index}:{other_index}]",
                        symbols=_child_symbol_names(
                            node.children[base_index].children[0],
                            node.children[other_index].children[0],
                        ),
                    )
                )
            return base_shape
        return None

    for index, child in enumerate(node.children):
        _infer_node_shape(child, contracts, errors, f"{path}[{index}]")
    return None

def _contract_shapes(
    left: tuple[int | str, ...] | None,
    right: tuple[int | str, ...] | None,
    left_node: AstNode,
    right_node: AstNode,
    errors: list[ShapeError],
    path: str,
) -> tuple[int | str, ...] | None:
    if left is None or right is None:
        return None
    if _is_scalar(left):
        return right
    if _is_scalar(right):
        return left
    inner_left, inner_right = left[-1], right[0]
    if not _dimensions_compatible(inner_left, inner_right):
        errors.append(
            ShapeError(
                message=f"Inner dimension mismatch: {inner_left} vs {inner_right}",
                node_path=path,
                symbols=_child_symbol_names(left_node, right_node),
            )
        )
        # Propagate outer contracted shape so outer operations (e.g. `A B + c`) still report
        # incompatible broadcasting/addition errors instead of stopping at the first inner error.
        return (*left[:-1], *right[1:])
    return (*left[:-1], *right[1:])

def _dimensions_compatible(left: int | str, right: int | str) -> bool:
    return left == "?" or right == "?" or left == right

def _shapes_compatible(left: tuple[int | str, ...], right: tuple[int | str, ...]) -> bool:
    return len(left) == len(right) and all(
        _dimensions_compatible(left_dim, right_dim)
        for left_dim, right_dim in zip(left, right, strict=True)
    )

def _index_count(node: AstNode) -> int:
    return len(node.children) if node.kind == "sequence" else 1

def _is_scalar(shape: tuple[int | str, ...]) -> bool:
    return len(shape) == 0

def _child_symbol_names(*nodes: AstNode) -> tuple[str, ...]:
    names: list[str] = []
    for n in nodes:
        if n.kind == "symbol" and n.value:
            names.append(n.value)
        elif n.kind == "subscript" and n.children and n.children[0].kind == "symbol":
            names.append(n.children[0].value or "?")
        elif n.kind == "style" and n.children:
            names.extend(_child_symbol_names(n.children[0]))
    return tuple(names)

def detect_symbol_shadowing(
    contract_groups: dict[str | None, list[SymbolContract]],
) -> list[ShadowWarning]:
    """Compare contracts across sections and flag the same name with different types.

    ``contract_groups`` maps ``section_id`` (or ``None`` for the global scope)
    to the list of contracts inferred from that section.
    """
    by_name: dict[str, list[tuple[str | None, SymbolContract]]] = {}
    for section_id, contracts in contract_groups.items():
        for c in contracts:
            by_name.setdefault(c.name, []).append((section_id, c))

    warnings: list[ShadowWarning] = []
    for name, entries in sorted(by_name.items()):
        if len(entries) < 2:
            continue
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                sec_a, c_a = entries[i]
                sec_b, c_b = entries[j]
                reasons: list[str] = []
                if c_a.category != c_b.category:
                    reasons.append(f"category: {c_a.category} vs {c_b.category}")
                if c_a.shape != c_b.shape:
                    reasons.append(f"shape: {c_a.shape} vs {c_b.shape}")
                if c_a.domain != c_b.domain:
                    reasons.append(f"domain: {c_a.domain} vs {c_b.domain}")
                if reasons:
                    warnings.append(
                        ShadowWarning(
                            symbol=name,
                            section_a=sec_a,
                            section_b=sec_b,
                            contract_a=c_a,
                            contract_b=c_b,
                            reason="; ".join(reasons),
                        )
                    )
    return warnings

def format_reviewed_assumptions(
    reviews: list[ContractReview],
    *,
    scope: str | None = None,
) -> list[str]:
    """Format accepted human contract assumptions for CheckResult audit trails."""
    formatted: list[str] = []
    for name, spec in sorted(build_symbol_assumptions(reviews, scope=scope).items()):
        parts = [f"{name}:{spec['category']}:{spec['domain']}"]
        if spec.get("positive"):
            parts.append("positive")
        if spec.get("nonnegative"):
            parts.append("non_negative")
        if spec.get("nonzero"):
            parts.append("nonzero")
        if spec.get("negative"):
            parts.append("negative")
        m_props = spec.get("matrix_properties")
        if isinstance(m_props, list) and m_props:
            parts.extend(str(p) for p in m_props)
        formatted.append(":".join(parts))
    return formatted
