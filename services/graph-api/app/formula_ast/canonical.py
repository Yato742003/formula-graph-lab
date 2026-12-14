"""Capture-avoiding alpha-canonicalization and versioned syntax hashing."""
from __future__ import annotations

import hashlib
import json as _json_mod
from dataclasses import replace

from app.formula_ast.models import (
    CANONICALIZER_VERSION,
    SYNTAX_HASH_VERSION,
    AstNode,
    _is_binder_declaration,
)


def canonicalize(root: AstNode) -> AstNode:
    """Return a syntax-only, capture-avoiding alpha-normal form.

    Syntax canonicalization deliberately preserves operand order. Whether a
    mathematical operator is commutative depends on reviewed types and operator
    semantics and therefore belongs in semantic canonicalization, not parsing.
    """
    used_names = _free_symbol_names(root)
    return _canonicalize_node(root, {}, 0, used_names)

def _canonicalize_node(
    node: AstNode,
    renames: dict[str, str],
    binder_depth: int,
    used_names: set[str],
) -> AstNode:
    if node.kind in {"sum", "product", "integral"}:
        binder = node.attribute("binder")
        local_renames = dict(renames)
        new_binder: str | None = None
        if binder:
            new_binder = _canonical_bound_name(binder_depth, used_names)
            local_renames[binder] = new_binder

        new_children: list[AstNode] = []
        for index, child in enumerate(node.children):
            if index == len(node.children) - 1:
                normalized = _canonicalize_node(
                    child, local_renames, binder_depth + 1, used_names,
                )
            elif index == 0 and binder:
                if (
                    (
                        child.kind == "equals"
                        or (child.kind == "relation" and child.value in {"in", "sim"})
                    )
                    and len(child.children) == 2
                ):
                    declaration = _canonicalize_node(
                        child.children[0], local_renames, binder_depth + 1, used_names,
                    )
                    lower_value = _canonicalize_node(
                        child.children[1], renames, binder_depth, used_names,
                    )
                    normalized = replace(child, children=(declaration, lower_value))
                elif child.kind == "sequence" and child.children:
                    first = child.children[0]
                    if (
                        (
                            first.kind == "equals"
                            or (first.kind == "relation" and first.value in {"in", "sim"})
                        )
                        and len(first.children) == 2
                    ):
                        first_norm = replace(
                            first,
                            children=(
                                _canonicalize_node(
                                    first.children[0], local_renames, binder_depth + 1, used_names,
                                ),
                                _canonicalize_node(
                                    first.children[1], renames, binder_depth, used_names,
                                ),
                            ),
                        )
                    elif _is_binder_declaration(first, binder):
                        first_norm = _canonicalize_node(
                            first, local_renames, binder_depth + 1, used_names,
                        )
                    else:
                        first_norm = _canonicalize_node(
                            first, renames, binder_depth, used_names,
                        )
                    rest_norm = tuple(
                        _canonicalize_node(extra, local_renames, binder_depth + 1, used_names)
                        for extra in child.children[1:]
                    )
                    normalized = replace(child, children=(first_norm, *rest_norm))
                elif _is_binder_declaration(child, binder):
                    normalized = _canonicalize_node(
                        child, local_renames, binder_depth + 1, used_names,
                    )
                else:
                    normalized = _canonicalize_node(
                        child, renames, binder_depth, used_names,
                    )
            else:
                normalized = _canonicalize_node(child, renames, binder_depth, used_names)
            new_children.append(normalized)

        new_attrs = tuple(
            ("binder", new_binder) if k == "binder" and new_binder else (k, v)
            for k, v in node.attributes
        )
        return AstNode(node.kind, node.value, tuple(new_children), new_attrs)

    if node.kind == "symbol" and node.value:
        renamed = renames.get(node.value, node.value)
        attributes = tuple((k, v) for k, v in node.attributes if k != "binding")
        if node.value in renames:
            attributes += (("binding", "bound_index"),)
        return AstNode(node.kind, renamed, node.children, attributes)

    new_children = [
        _canonicalize_node(c, renames, binder_depth, used_names) for c in node.children
    ]

    return AstNode(node.kind, node.value, tuple(new_children), node.attributes)

def _canonical_bound_name(depth: int, used_names: set[str]) -> str:
    """Choose one stable placeholder per lexical depth without name capture."""
    candidate = f"__fgl_bound_{depth}"
    suffix = 0
    while candidate in used_names:
        suffix += 1
        candidate = f"__fgl_bound_{depth}_{suffix}"
    return candidate

def _free_symbol_names(root: AstNode) -> set[str]:
    """Include every free spelling, including operator names, to avoid capture."""
    names: set[str] = set()

    def visit(node: AstNode, scope: frozenset[str]) -> None:
        if node.kind == "symbol" and node.value and node.value not in scope:
            names.add(node.value)
        binder = node.attribute("binder") if node.kind in {"sum", "product", "integral"} else None
        if binder and node.children:
            local = scope | {binder}
            for index, child in enumerate(node.children):
                if index == len(node.children) - 1:
                    visit(child, local)
                elif index == 0:
                    if (
                        (
                            child.kind == "equals"
                            or (child.kind == "relation" and child.value in {"in", "sim"})
                        )
                        and len(child.children) == 2
                    ):
                        visit(child.children[0], local)
                        visit(child.children[1], scope)
                    elif child.kind == "sequence" and child.children:
                        first = child.children[0]
                        if (
                            (
                                first.kind == "equals"
                                or (first.kind == "relation" and first.value in {"in", "sim"})
                            )
                            and len(first.children) == 2
                        ):
                            visit(first.children[0], local)
                            visit(first.children[1], scope)
                        elif _is_binder_declaration(first, binder):
                            visit(first, local)
                        else:
                            visit(first, scope)
                        for extra in child.children[1:]:
                            visit(extra, local)
                    elif _is_binder_declaration(child, binder):
                        visit(child, local)
                    else:
                        visit(child, scope)
                else:
                    visit(child, scope)
            return
        for child in node.children:
            visit(child, scope)

    visit(root, frozenset())
    return names

def compute_canonical_hash(root: AstNode) -> str:
    """Versioned syntax hash of the capture-avoiding alpha-normal tree."""
    canonical = canonicalize(root)
    payload = {
        "syntax_hash_version": SYNTAX_HASH_VERSION,
        "canonicalizer_version": CANONICALIZER_VERSION,
        "ast": canonical.to_dict(),
    }
    json_bytes = _json_mod.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(json_bytes).hexdigest()
