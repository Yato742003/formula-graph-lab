"""Recursive-descent LaTeX/MathML formula AST parser and symbol analyzer."""
from __future__ import annotations

from dataclasses import replace
from typing import Literal

from app.formula_ast.canonical import compute_canonical_hash
from app.formula_ast.lexer import _tokenize_latex
from app.formula_ast.mathml import _mathml_to_latex
from app.formula_ast.models import (
    _ACCENT_COMMANDS,
    _BINDER_COMMANDS,
    _CASE_DEFAULT_KEYWORDS,
    _CASE_LEADING_KEYWORDS,
    _CONSTANTS,
    _DOMAIN_SPACE_NAMES,
    _EXPRESSION_END_KINDS,
    _FUNCTION_COMMANDS,
    _INFIX_BINDING,
    _SCRIPT_MARKERS,
    _STYLE_COMMANDS,
    _TEXT_IDENTIFIER_RE,
    _TOP_LEVEL_RELATION_VALUES,
    _UNARY_ARG_FUNCTIONS,
    _UNARY_RELATION_OPS,
    MAX_AST_NODES,
    MAX_FORMULA_CHARACTERS,
    MAX_PARSE_DEPTH,
    AstNode,
    FormulaFormat,
    FormulaParseError,
    NodeKind,
    ParsedFormula,
    ParsedSymbol,
    _bound_name,
    _is_binder_declaration,
    _Token,
)


def parse_formula(source: str, source_format: FormulaFormat = "latex") -> ParsedFormula:
    if not isinstance(source, str) or not source.strip():
        raise FormulaParseError("EMPTY_FORMULA", "A non-empty formula is required.")
    if source_format not in {"latex", "mathml"}:
        raise FormulaParseError("UNSUPPORTED_FORMAT", "Formula format must be latex or mathml.")
    if len(source) > MAX_FORMULA_CHARACTERS:
        raise FormulaParseError("FORMULA_TOO_LARGE", "The formula exceeds the parser limit.")
    latex = _mathml_to_latex(source) if source_format == "mathml" else source
    tokens = _tokenize_latex(latex)
    root = _FormulaParser(tokens).parse()
    free, bound, symbols = _analyze_symbols(root)
    syntax_hash = compute_canonical_hash(root)
    return ParsedFormula(
        root=root,
        free_variables=tuple(sorted(free)),
        bound_variables=tuple(sorted(bound)),
        symbols=tuple(symbols),
        source_format=source_format,
        syntax_hash=syntax_hash,
        canonical_hash=syntax_hash,
    )

class _FormulaParser:
    def __init__(self, tokens: list[_Token]):
        self.tokens = tokens
        self.index = 0
        self.node_count = 0
        self.depth = 0
        self._in_case_condition = False
        self._in_align = False

    @property
    def current(self) -> _Token:
        return self.tokens[self.index]

    def parse(self) -> AstNode:
        if (
            self._peek_text_word() == "where"
            and self.index + 4 < len(self.tokens)
            and self.tokens[self.index + 4].kind != "eof"
        ):
            self.index += 4
        expressions = [self._parse_top_level_item()]
        while self.current.value in {",", ";"} or self.current.kind in {"row_sep", "qualifier"}:
            if self.current.kind == "qualifier":
                expressions[-1] = self._attach_qualifiers(expressions[-1], frozenset())
                continue
            if self.current.kind == "row_sep":
                self._advance()
                if self.current.kind == "eof":
                    break
                if self.current.kind == "qualifier":
                    expressions[-1] = self._attach_qualifiers(expressions[-1], frozenset())
                    continue
                if (
                    self.current.kind == "operator"
                    and self.current.value in _INFIX_BINDING
                    and self.current.value not in {"|", "||"}
                ):
                    op = self._advance().value
                    rhs = self._parse_qualified_expression(frozenset())
                    expressions[-1] = self._infix(op, expressions[-1], rhs)
                else:
                    expressions.append(self._parse_top_level_item())
                continue
            # Comma or semicolon separator
            if self.index + 1 >= len(self.tokens) or self.tokens[self.index + 1].kind == "eof":
                break
            self._advance()
            if self.current.kind == "row_sep":
                self._advance()
                if self.current.kind == "eof":
                    break
            if self.current.kind == "qualifier":
                expressions[-1] = self._attach_qualifiers(expressions[-1], frozenset())
                continue
            expressions.append(self._parse_top_level_item())
        if self.current.kind != "eof":
            raise FormulaParseError(
                "TRAILING_INPUT",
                "Unexpected input after the formula.",
                self.current.position,
            )
        return expressions[0] if len(expressions) == 1 else self._node(
            "sequence", children=tuple(expressions),
        )

    def _parse_top_level_item(self) -> AstNode:
        # Handle continuation lines extracted from multi-line align environments (e.g. `= ...`).
        if (
            self.current.kind == "operator"
            and (
                self.current.value in _TOP_LEVEL_RELATION_VALUES
                or self.current.value in {"times", "*"}
            )
        ):
            op = self._advance().value
            if self.current.kind == "row_sep":
                self._advance()
            rhs = self._expression(0, frozenset())
            node = self._node("relation", value=f"continuation_{op}", children=(rhs,))
            return self._attach_qualifiers(node, frozenset())
        return self._parse_qualified_expression(frozenset())

    def _attach_qualifiers(self, node: AstNode, stops: frozenset[str]) -> AstNode:
        while self.current.kind == "qualifier":
            q_kind = self._advance().value
            if (
                self.current.kind in {"eof", "row_sep", "end_align", "end_cases", "qualifier"}
                or self.current.value in {",", ";"}
                or self.current.value in stops
            ):
                node = self._node("relation", value=q_kind, children=(node,))
            else:
                q_body = self._expression(0, stops)
                node = self._node("relation", value=q_kind, children=(node, q_body))
        return node

    def _parse_qualified_expression(self, stops: frozenset[str]) -> AstNode:
        return self._attach_qualifiers(self._expression(0, stops), stops)

    def _node(
        self,
        kind: NodeKind,
        value: str | None = None,
        children: tuple[AstNode, ...] = (),
        attributes: tuple[tuple[str, str], ...] = (),
    ) -> AstNode:
        self.node_count += 1
        if self.node_count > MAX_AST_NODES:
            raise FormulaParseError("AST_TOO_LARGE", "The formula AST exceeds its node limit.")
        return AstNode(kind, value, children, attributes)

    def _apply_prime(self, left: AstNode) -> AstNode:
        if left.kind == "symbol" and left.value:
            return replace(left, value=f"{left.value}'")
        if (
            left.kind == "subscript"
            and left.children
            and left.children[0].kind == "symbol"
            and left.children[0].value
        ):
            base = replace(left.children[0], value=f"{left.children[0].value}'")
            return replace(left, children=(base, *left.children[1:]))
        if left.kind == "style" and len(left.children) == 1:
            return replace(left, children=(self._apply_prime(left.children[0]),))
        if left.kind == "accent" and len(left.children) == 1:
            return replace(left, children=(self._apply_prime(left.children[0]),))
        return self._node(
            "power",
            children=(left, self._node("symbol", "prime", attributes=(("role", "marker"),))),
        )

    def _peek_infix_overset(self) -> bool:
        if self.current.kind != "command" or self.current.value not in {"overset", "stackrel"}:
            return False
        pos = self.index + 1
        # Skip first braced group {top}
        if pos >= len(self.tokens) or self.tokens[pos].value != "{":
            return False
        depth = 0
        while pos < len(self.tokens):
            if self.tokens[pos].value == "{":
                depth += 1
            elif self.tokens[pos].value == "}":
                depth -= 1
                if depth == 0:
                    pos += 1
                    break
            pos += 1
        else:
            return False
        if pos >= len(self.tokens):
            return False
        if self.tokens[pos].value == "{":
            if pos + 2 < len(self.tokens) and self.tokens[pos + 2].value == "}":
                rel_tok = self.tokens[pos + 1]
                return rel_tok.kind == "operator" and rel_tok.value in _TOP_LEVEL_RELATION_VALUES
            return False
        rel_tok = self.tokens[pos]
        return rel_tok.kind == "operator" and rel_tok.value in _TOP_LEVEL_RELATION_VALUES

    def _has_matching_rangle_ahead(self) -> bool:
        """Return True if an unmatched ``\\rangle`` closes the current ``\\langle`` at depth 0."""
        depth = 0
        pos = self.index
        while pos < len(self.tokens):
            tok = self.tokens[pos]
            if tok.kind in {"eof", "row_sep", "end_align", "end_cases"}:
                return False
            if tok.value in {"(", "{", "[", "\\langle"}:
                depth += 1
            elif tok.value in {")", "}", "]"}:
                if depth == 0:
                    return False
                depth -= 1
            elif tok.value == "\\rangle":
                if depth == 0:
                    return True
                depth -= 1
            pos += 1
        return False

    def _is_infix_norm_divergence(self, stops: frozenset[str]) -> bool:
        """True only when ``\\|`` is a KL-divergence bar inside ``(...)``, never a norm pair."""
        if self.current.value != "\\|" or ")" not in stops:
            return False
        depth = 0
        pos = self.index + 1
        while pos < len(self.tokens):
            tok = self.tokens[pos]
            if tok.kind == "eof":
                return False
            if tok.value in {"(", "{", "["}:
                depth += 1
            elif tok.value in {")", "}", "]"}:
                if depth == 0:
                    return tok.value == ")"
                depth -= 1
            elif depth == 0 and tok.value == "\\|":
                # A second \| at the same depth means this \| opens a norm \|x\|, not D(p \| q).
                return False
            pos += 1
        return False

    def _is_ket_ahead(self) -> bool:
        """Return True if a leading ``|`` at ``self.index`` closes with ``\\rangle`` (Dirac ket)."""
        if self.current.value != "|":
            return False
        depth = 0
        pos = self.index + 1
        while pos < len(self.tokens):
            tok = self.tokens[pos]
            if tok.kind in {"eof", "row_sep", "end_align", "end_cases"}:
                return False
            if tok.value in {"(", "{", "[", "\\langle"}:
                depth += 1
            elif tok.value in {")", "}", "]"}:
                if depth == 0:
                    return False
                depth -= 1
            elif tok.value == "\\rangle":
                if depth == 0:
                    return True
                depth -= 1
            elif depth == 0 and tok.value == "|":
                return False
            pos += 1
        return False

    def _expression(self, minimum_binding: int, stops: frozenset[str]) -> AstNode:
        self.depth += 1
        if self.depth > MAX_PARSE_DEPTH:
            raise FormulaParseError("AST_TOO_DEEP", "The formula nesting limit was exceeded.")
        try:
            while self._in_align and self.current.kind == "col_sep":
                self._advance()
            left = self._prefix()
            while (
                self.current.value not in stops
                and self.current.kind not in _EXPRESSION_END_KINDS
                and (self._in_align or self.current.kind != "col_sep")
            ):
                if self._in_align and self.current.kind == "col_sep":
                    self._advance()
                    continue
                if self.current.kind == "prime":
                    self._advance()
                    left = self._apply_prime(left)
                    continue
                # Staggered tensor indices: T^{a}{}_{b} -> attach script to left.
                if (
                    self.current.value == "{"
                    and self.index + 2 < len(self.tokens)
                    and self.tokens[self.index + 1].value == "}"
                    and self.tokens[self.index + 2].value in {"_", "^"}
                ):
                    self.index += 2
                    continue
                if self.current.value in {"_", "^"}:
                    operator = self._advance().value
                    right = self._script_argument()
                    if operator == "_" and left.kind == "symbol" and left.value == "log":
                        argument = self._script_argument()
                        left = self._node("call", children=(left, argument, right))
                        continue
                    if operator == "^" and right.kind == "symbol" and right.value == "prime":
                        left = self._apply_prime(left)
                        continue
                    attributes: tuple[tuple[str, str], ...] = ()
                    if operator == "^" and right.kind == "symbol":
                        if right.value in {"T", "top"}:
                            attributes = (("operation", "transpose"),)
                        elif right.value in {"dagger", "*", "star", "ast"}:
                            attributes = (("operation", "adjoint"),)
                    left = self._node(
                        "subscript" if operator == "_" else "power",
                        children=(left, right),
                        attributes=attributes,
                    )
                    continue
                if self.current.value == "(" and left.kind in {
                    "symbol",
                    "style",
                    "accent",
                    "subscript",
                }:
                    left = self._call(left)
                    continue
                if (
                    left.kind == "symbol"
                    and left.attribute("role") == "function"
                    and left.value in _UNARY_ARG_FUNCTIONS
                    and self.current.kind == "command"
                    and self.current.value in {"frac", "sqrt"}
                ):
                    arg = self._prefix()
                    left = self._node("call", children=(left, arg))
                    continue
                if (
                    left.kind == "power"
                    and len(left.children) == 2
                    and left.attribute("operation") is None
                    and left.children[0].kind == "symbol"
                    and left.children[0].attribute("role") == "function"
                    and left.children[0].value in _UNARY_ARG_FUNCTIONS
                    and not (
                        left.children[1].kind == "negate"
                        and len(left.children[1].children) == 1
                        and left.children[1].children[0].kind == "number"
                        and left.children[1].children[0].value == "1"
                    )
                    and (
                        self.current.value == "("
                        or (
                            self.current.kind == "command"
                            and self.current.value in {"frac", "sqrt"}
                        )
                    )
                ):
                    base_fn, exponent = left.children
                    call_node = (
                        self._call(base_fn)
                        if self.current.value == "("
                        else self._node("call", children=(base_fn, self._prefix()))
                    )
                    left = self._node("power", children=(call_node, exponent))
                    continue
                if self._peek_infix_overset():
                    if minimum_binding > 3:
                        break
                    self._advance()
                    top = self._required_group()
                    if self.current.value == "{":
                        self._advance()
                        rel_val = self._advance().value
                        self._expect("}")
                    else:
                        rel_val = self._advance().value
                    right = self._expression(4, stops)
                    left = self._node(
                        "relation", value=f"overset_{rel_val}", children=(left, right, top)
                    )
                    continue
                if self._in_case_condition:
                    logic_op = self._peek_text_logic_op()
                    if logic_op is not None:
                        left_binding, right_binding = (0, 1) if logic_op == "or" else (1, 2)
                        if left_binding < minimum_binding:
                            break
                        self._consume_text_logic_op()
                        right = self._expression(right_binding, stops)
                        left = self._infix(logic_op, left, right)
                        continue
                # Evaluation bar: f(x)|_{x=0}
                if (
                    self.current.value == "|"
                    and "|" not in stops
                    and self.index + 1 < len(self.tokens)
                    and self.tokens[self.index + 1].value in {"_", "^"}
                ):
                    self._advance()
                    self._advance()
                    bound = self._script_argument()
                    if self.current.value in {"_", "^"}:
                        self._advance()
                        upper = self._script_argument()
                        bound = self._node("sequence", children=(bound, upper))
                    left = self._node("relation", value="eval_at", children=(left, bound))
                    continue
                # Adjacent Dirac ket multiplication: a |\Psi\rangle
                if (
                    self.current.value == "|"
                    and "|" not in stops
                    and self._is_ket_ahead()
                ):
                    if minimum_binding > 20:
                        break
                    right = self._expression(21, stops)
                    left = self._associative("multiply", left, right)
                    continue
                # Infix \| as KL divergence separator ONLY inside D_KL(q \| p), never norm \|x\|.
                if self.current.value == "\\|" and self._is_infix_norm_divergence(stops):
                    if minimum_binding > 4:
                        break
                    self._advance()
                    right = self._expression(5, stops)
                    left = self._node("relation", value="divergence", children=(left, right))
                    continue
                explicit = self.current.value
                if self.current.kind == "operator" and explicit in _INFIX_BINDING:
                    left_binding, right_binding = _INFIX_BINDING[explicit]
                    if left_binding < minimum_binding:
                        break
                    self._advance()
                    if self.current.kind == "row_sep" and not self._in_case_condition:
                        self._advance()
                    right = self._expression(right_binding, stops)
                    left = self._infix(explicit, left, right)
                    continue
                if self._starts_atom(self.current):
                    if minimum_binding > 20:
                        break
                    right = self._expression(21, stops)
                    left = self._associative("multiply", left, right)
                    continue
                break
            return left
        finally:
            self.depth -= 1

    def _prefix(self) -> AstNode:
        token = self._advance()
        if token.kind == "number":
            return self._node("number", token.value)
        if token.kind in {"identifier", "function"}:
            return self._node("symbol", token.value, attributes=(("role", token.kind),))
        if token.value == "-":
            return self._node("negate", children=(self._expression(25, frozenset()),))
        if token.value == "+":
            return self._expression(25, frozenset())
        # Standalone argument placeholder: j(\cdot, u), \|\cdot\|, t_{\ast, QHD}
        if (
            token.kind == "operator"
            and token.value in {"*", "ast", "star", "bullet"}
            and self.current.value in {",", ";", ")", "}", "]", "\\|", "||", "\\rangle", "|"}
        ):
            return self._node("symbol", "placeholder", attributes=(("role", "marker"),))
        if token.kind == "operator" and token.value in _UNARY_RELATION_OPS:
            return self._node(
                "relation",
                value=f"unary_{token.value}",
                children=(self._expression(25, frozenset()),),
            )
        if token.value == "<":
            return self._node(
                "relation", value="lt", children=(self._expression(25, frozenset()),),
            )
        if token.value in {"(", "{", "["}:
            return self._group(token.value)
        if token.value == "\\|":
            inner = self._expression(0, frozenset({"\\|"}))
            self._expect("\\|")
            fn = self._node("symbol", "norm", attributes=(("role", "function"),))
            return self._node("call", children=(fn, inner))
        if token.value == "||":
            inner = self._expression(0, frozenset({"||"}))
            self._expect("||")
            fn = self._node("symbol", "norm", attributes=(("role", "function"),))
            return self._node("call", children=(fn, inner))
        if token.value == "\\langle":
            parts = [self._expression(0, frozenset({"\\rangle", ",", "|"}))]
            while self.current.value in {",", "|"}:
                sep = self._advance().value
                if self.current.value == "\\rangle":
                    break
                # Dirac bra closed by `|` when followed by another bra, subscript, operator, or end.
                if sep == "|" and (
                    self.current.value in {"\\langle", "_", "^", ")", "}", "]", ",", ";"}
                    or self.current.kind in _EXPRESSION_END_KINDS
                    or (
                        self.current.kind == "operator"
                        and self.current.value in _TOP_LEVEL_RELATION_VALUES
                    )
                    or not self._has_matching_rangle_ahead()
                ):
                    fn = self._node("symbol", "bra", attributes=(("role", "function"),))
                    return self._node("call", children=(fn, *parts))
                parts.append(self._expression(0, frozenset({"\\rangle", ",", "|"})))
            self._expect("\\rangle")
            fn = self._node("symbol", "angle_bracket", attributes=(("role", "function"),))
            return self._node("call", children=(fn, *parts))
        if token.value == "|":
            parts = [self._expression(0, frozenset({"|", "\\rangle", ","}))]
            while self.current.value == ",":
                self._advance()
                parts.append(self._expression(0, frozenset({"|", "\\rangle", ","})))
            if self.current.value == "\\rangle":
                self._advance()
                fn = self._node("symbol", "ket", attributes=(("role", "function"),))
                return self._node("call", children=(fn, *parts))
            self._expect("|")
            inner = (
                parts[0]
                if len(parts) == 1
                else self._node("sequence", children=tuple(parts))
            )
            fn = self._node("symbol", "abs", attributes=(("role", "function"),))
            return self._node("call", children=(fn, inner))
        if token.value == "\\lfloor":
            inner = self._expression(0, frozenset({"\\rfloor", "\\rceil"}))
            if self.current.value == "\\rfloor":
                self._advance()
                fn_name = "floor"
            elif self.current.value == "\\rceil":
                self._advance()
                fn_name = "round"
            else:
                raise FormulaParseError(
                    "UNCLOSED_GROUP",
                    "Expected '\\rfloor' or '\\rceil'.",
                    self.current.position,
                )
            fn = self._node("symbol", fn_name, attributes=(("role", "function"),))
            return self._node("call", children=(fn, inner))
        if token.value == "\\lceil":
            inner = self._expression(0, frozenset({"\\rceil"}))
            self._expect("\\rceil")
            fn = self._node("symbol", "ceil", attributes=(("role", "function"),))
            return self._node("call", children=(fn, inner))
        if token.kind == "begin_cases":
            return self._parse_cases(token.position)
        if token.kind == "begin_align":
            return self._parse_align(token.position)
        if token.kind == "command":
            return self._command(token)
        raise FormulaParseError(
            "EXPECTED_EXPRESSION", "Expected a formula expression.", token.position
        )

    def _parse_align(self, position: int) -> AstNode:
        prev_align = self._in_align
        self._in_align = True
        rows: list[AstNode] = []
        try:
            while self.current.kind != "end_align":
                if self.current.kind == "eof":
                    raise FormulaParseError(
                        "UNCLOSED_ENVIRONMENT",
                        "Expected \\end{...} to close alignment environment.",
                        position,
                    )
                while self.current.kind == "col_sep":
                    self._advance()
                if self.current.kind == "row_sep":
                    self._advance()
                    continue
                if self.current.kind == "end_align":
                    break
                # Continuation lines like `&= ...` or `&+ ...` fold onto the previous row.
                if (
                    rows
                    and self.current.kind == "operator"
                    and self.current.value in _INFIX_BINDING
                    and self.current.value not in {"|", "||"}
                ):
                    op = self._advance().value
                    rhs = self._parse_qualified_expression(frozenset())
                    rows[-1] = self._infix(op, rows[-1], rhs)
                else:
                    row_expr = self._parse_top_level_item()
                    while self.current.value in {",", ";"}:
                        if self.tokens[self.index + 1].kind in {"row_sep", "end_align", "eof"}:
                            self._advance()
                            break
                        self._advance()
                        extra = self._parse_top_level_item()
                        row_expr = (
                            self._node("sequence", children=(*row_expr.children, extra))
                            if row_expr.kind == "sequence"
                            else self._node("sequence", children=(row_expr, extra))
                        )
                    rows.append(row_expr)
                if self.current.value in {",", ";"}:
                    self._advance()
                if self.current.kind == "row_sep":
                    self._advance()
                    continue
                if self.current.kind != "end_align":
                    raise FormulaParseError(
                        "EXPECTED_EXPRESSION",
                        "Expected row separator or \\end{...} inside alignment environment.",
                        self.current.position,
                    )
            if not rows:
                raise FormulaParseError(
                    "EMPTY_GROUP",
                    "Empty alignment environments are not supported.",
                    position,
                )
            self._advance()  # consume end_align
            return rows[0] if len(rows) == 1 else self._node("sequence", children=tuple(rows))
        finally:
            self._in_align = prev_align

    def _peek_text_word(self) -> str | None:
        if (
            self.index + 3 < len(self.tokens)
            and self.tokens[self.index].kind == "command"
            and self.tokens[self.index].value == "text"
            and self.tokens[self.index + 1].value == "{"
            and self.tokens[self.index + 2].kind in {"identifier", "function"}
            and self.tokens[self.index + 3].value == "}"
        ):
            return self.tokens[self.index + 2].value.lower()
        return None

    def _peek_text_logic_op(self) -> str | None:
        word = self._peek_text_word()
        return word if word in {"or", "and"} else None

    def _consume_text_logic_op(self) -> None:
        self.index += 4

    def _parse_cases(self, position: int) -> AstNode:
        branches: list[AstNode] = []
        while self.current.kind != "end_cases":
            if self.current.kind == "eof":
                raise FormulaParseError(
                    "UNCLOSED_ENVIRONMENT",
                    "Expected \\end{cases} to close \\begin{cases}.",
                    position,
                )
            value = self._expression(0, frozenset())
            condition: AstNode
            if self.current.kind == "col_sep":
                self._advance()
                condition = self._parse_case_condition()
            else:
                condition = self._node(
                    "symbol", "otherwise", attributes=(("role", "condition"),),
                )
            branches.append(self._node("case", children=(value, condition)))
            if self.current.value in {",", ";"}:
                self._advance()
            if self.current.kind == "row_sep":
                self._advance()
                if self.current.kind == "end_cases":
                    break
                continue
            if self.current.kind != "end_cases":
                raise FormulaParseError(
                    "EXPECTED_EXPRESSION",
                    "Expected row separator or \\end{cases} inside cases environment.",
                    self.current.position,
                )
        if not branches:
            raise FormulaParseError(
                "EMPTY_GROUP",
                "Empty cases environments are not supported.",
                position,
            )
        self._advance()  # consume end_cases
        return self._node("piecewise", children=tuple(branches))

    def _parse_case_condition(self) -> AstNode:
        if self.current.kind == "condition_kw":
            self._advance()
        else:
            word = self._peek_text_word()
            if word in _CASE_DEFAULT_KEYWORDS:
                self.index += 4
                return self._node(
                    "symbol", "otherwise", attributes=(("role", "condition"),),
                )
            if word in _CASE_LEADING_KEYWORDS:
                self.index += 4
        if (
            self.current.kind == "identifier"
            and self.current.value.lower() in _CASE_DEFAULT_KEYWORDS
        ):
            self._advance()
            return self._node(
                "symbol", "otherwise", attributes=(("role", "condition"),),
            )
        prev_flag = self._in_case_condition
        self._in_case_condition = True
        try:
            return self._expression(0, frozenset())
        finally:
            self._in_case_condition = prev_flag

    def _command(self, token: _Token) -> AstNode:
        command = token.value
        if command == "frac":
            numerator = (
                self._script_argument()
                if self.current.value == "{" or self.current.kind in {"number", "identifier"}
                else self._required_group()
            )
            denominator = (
                self._script_argument()
                if self.current.value == "{" or self.current.kind in {"number", "identifier"}
                else self._required_group()
            )
            return self._node("divide", children=(numerator, denominator))
        if command == "sqrt":
            if self.current.value == "[":
                self._advance()
                degree = self._expression(0, frozenset({"]"}))
                self._expect("]")
                argument = self._required_group()
                one = self._node("number", "1")
                return self._node(
                    "power", children=(argument, self._node("divide", children=(one, degree))),
                )
            argument = self._script_argument()
            function = self._node("symbol", "sqrt", attributes=(("role", "function"),))
            return self._node("call", children=(function, argument))
        if command in _BINDER_COMMANDS:
            return self._binder(command)
        if command in {"operatorname", "mathrm"}:
            name = self._required_group_text()
            role = (
                "function"
                if command == "operatorname" or name in _FUNCTION_COMMANDS
                else "identifier"
            )
            return self._node("symbol", name, attributes=(("role", role),))
        if command == "text":
            name = self._required_group_identifier(token.position)
            role = "function" if name in _FUNCTION_COMMANDS else "identifier"
            return self._node("symbol", name, attributes=(("role", role),))
        if command in _ACCENT_COMMANDS:
            child = self._script_argument()
            return self._node("accent", value=command, children=(child,))
        if command in {"bra", "ket"}:
            arg = self._required_group()
            fn = self._node("symbol", command, attributes=(("role", "function"),))
            return self._node("call", children=(fn, arg))
        if command == "braket":
            first = self._required_group()
            args: list[AstNode] = [first]
            if self.current.value == "{":
                args.append(self._required_group())
            fn = self._node("symbol", "braket", attributes=(("role", "function"),))
            return self._node("call", children=(fn, *args))
        if command in {"overset", "stackrel"}:
            top = self._required_group()
            base = self._script_argument()
            return self._node("power", children=(base, top))
        if command == "underset":
            sub = self._required_group()
            base = self._script_argument()
            return self._node("subscript", children=(base, sub))
        if command in _STYLE_COMMANDS:
            child = self._script_argument()
            style = _STYLE_COMMANDS[command]
            if child.kind == "symbol":
                return replace(child, attributes=((*child.attributes, ("style", style))))
            return self._node("style", children=(child,), attributes=(("style", style),))
        raise FormulaParseError(
            "UNSUPPORTED_COMMAND", f"Unsupported command \\{command}.", token.position
        )

    def _binder(self, command: str) -> AstNode:
        lower: AstNode | None = None
        upper: AstNode | None = None
        while self.current.value in {"_", "^"}:
            operator = self._advance().value
            argument = self._script_argument()
            if operator == "_":
                if lower is not None:
                    raise FormulaParseError("DUPLICATE_BOUND", "Duplicate lower bound.")
                lower = argument
            else:
                if upper is not None:
                    raise FormulaParseError("DUPLICATE_BOUND", "Duplicate upper bound.")
                upper = argument
        binder = _bound_name(lower)
        if self.current.kind == "eof" or self.current.value in {"}", ")", "]", ","}:
            raise FormulaParseError("MISSING_BINDER_BODY", "A binder requires a body.")
        body = self._expression(11, frozenset({",", ")", "}", "]"}))
        children = tuple(child for child in (lower, upper, body) if child is not None)
        attributes = (("binder", binder),) if binder else ()
        kind: NodeKind = (
            "sum" if command == "sum" else "product" if command == "prod" else "integral"
        )
        return self._node(kind, children=children, attributes=attributes)

    def _call(self, function: AstNode) -> AstNode:
        self._expect("(")
        arguments: list[AstNode] = []
        if self.current.value != ")":
            while True:
                arguments.append(self._expression(0, frozenset({",", ";", ")"})))
                if self.current.value not in {",", ";"}:
                    break
                self._advance()
        self._expect(")")
        name = function.value if function.kind == "symbol" else None
        if name == "log" and len(arguments) not in {1, 2}:
            raise FormulaParseError(
                "UNSUPPORTED_FUNCTION_ARITY",
                "Logarithm requires one argument and an optional base.",
            )
        if name == "sqrt" and len(arguments) != 1:
            raise FormulaParseError(
                "UNSUPPORTED_FUNCTION_ARITY", "Square root requires exactly one argument."
            )
        kind: NodeKind = (
            "distribution" if name and name.lower() in {"n", "normal", "bernoulli"} else "call"
        )
        return self._node(kind, children=(function, *arguments))

    def _group(self, opening: str) -> AstNode:
        closing = {"(": ")", "{": "}", "[": "]"}[opening]
        if self.current.value == closing:
            raise FormulaParseError("EMPTY_GROUP", "Empty formula groups are not supported.")
        values = [self._expression(0, frozenset({",", ";", closing}))]
        while self.current.value in {",", ";"}:
            self._advance()
            values.append(self._expression(0, frozenset({",", ";", closing})))
        self._expect(closing)
        return values[0] if len(values) == 1 else self._node("sequence", children=tuple(values))

    def _required_group(self) -> AstNode:
        if self.current.value != "{":
            raise FormulaParseError(
                "EXPECTED_GROUP",
                "This LaTeX command requires a braced group.",
                self.current.position,
            )
        self._advance()
        return self._group("{")

    def _required_group_text(self) -> str:
        if self.current.value != "{":
            raise FormulaParseError(
                "EXPECTED_GROUP",
                "This LaTeX command requires a braced name.",
                self.current.position,
            )
        self._advance()
        parts: list[str] = []
        depth = 1
        while depth:
            token = self._advance()
            if token.kind == "eof":
                raise FormulaParseError("UNCLOSED_GROUP", "A formula group was not closed.")
            if token.value == "{":
                depth += 1
            elif token.value == "}":
                depth -= 1
            elif depth >= 1:
                parts.append(token.value)
        name = "".join(parts).strip()
        if not name:
            raise FormulaParseError("EMPTY_NAME", "A non-empty operator name is required.")
        return name

    def _required_group_identifier(self, position: int) -> str:
        if self.current.value != "{":
            raise FormulaParseError(
                "EXPECTED_GROUP",
                "This LaTeX command requires a braced name.",
                self.current.position,
            )
        self._advance()
        parts: list[_Token] = []
        depth = 1
        while depth:
            tok = self._advance()
            if tok.kind == "eof":
                raise FormulaParseError("UNCLOSED_GROUP", "A formula group was not closed.")
            if tok.value == "{":
                depth += 1
            elif tok.value == "}":
                depth -= 1
            else:
                parts.append(tok)
        # Rejoin uppercase abbreviations split by tokenizer (e.g. \text{EE}, \text{ADM}, \text{KL})
        # ONLY when the tokens are strictly contiguous (no whitespace between them).
        joined: str | None = None
        if parts and all(tok.kind in {"identifier", "function"} for tok in parts):
            contiguous = all(
                parts[i].position == parts[i - 1].position + len(parts[i - 1].value)
                for i in range(1, len(parts))
            )
            if contiguous:
                joined = "".join(tok.value for tok in parts)
        if joined is None or not _TEXT_IDENTIFIER_RE.fullmatch(joined):
            raise FormulaParseError(
                "UNSUPPORTED_TEXT",
                "Multi-word or formatted text inside \\text{...} is outside the parser subset.",
                position,
            )
        return joined

    def _script_argument(self) -> AstNode:
        if self.current.value == "{":
            # Allow standalone marker scripts like ^{*}, ^{+}, ^{-}, ^{\dagger}, ^{\star}.
            if (
                self.index + 2 < len(self.tokens)
                and self.tokens[self.index + 2].value == "}"
                and self.tokens[self.index + 1].value in _SCRIPT_MARKERS
            ):
                marker = self.tokens[self.index + 1].value
                self.index += 3
                return self._node("symbol", marker, attributes=(("role", "marker"),))
            if (
                self.index + 2 < len(self.tokens)
                and self.tokens[self.index + 2].value == "}"
                and self.tokens[self.index + 1].kind == "prime"
            ):
                self.index += 3
                return self._node("symbol", "prime", attributes=(("role", "marker"),))
            self._advance()
            return self._group("{")
        if self.current.value in _SCRIPT_MARKERS:
            marker = self._advance().value
            return self._node("symbol", marker, attributes=(("role", "marker"),))
        if self.current.kind == "prime":
            self._advance()
            return self._node("symbol", "prime", attributes=(("role", "marker"),))
        return self._prefix()

    def _infix(self, operator: str, left: AstNode, right: AstNode) -> AstNode:
        if operator == "+":
            return self._associative("add", left, right)
        if operator == "-":
            return self._associative("add", left, self._node("negate", children=(right,)))
        if operator == "*":
            return self._associative("multiply", left, right)
        if operator == "times":
            children: list[AstNode] = []
            children.extend(
                left.children if left.kind == "multiply" and left.value == "times" else (left,)
            )
            children.extend(
                right.children if right.kind == "multiply" and right.value == "times" else (right,)
            )
            return self._node("multiply", value="times", children=tuple(children))
        if operator == "/":
            return self._node("divide", children=(left, right))
        if operator == "=":
            return self._node("equals", children=(left, right))
        if operator == "<":
            return self._node("relation", value="lt", children=(left, right))
        if operator == ">":
            return self._node("relation", value="gt", children=(left, right))
        if operator == "|":
            return self._node("relation", value="conditional", children=(left, right))
        if operator == "||":
            return self._node("relation", value="divergence", children=(left, right))
        if operator == ":":
            return self._node("relation", value="slice", children=(left, right))
        return self._node("relation", value=operator, children=(left, right))

    def _associative(
        self,
        kind: Literal["add", "multiply"],
        left: AstNode,
        right: AstNode,
    ) -> AstNode:
        children: list[AstNode] = []
        children.extend(left.children if left.kind == kind else (left,))
        children.extend(right.children if right.kind == kind else (right,))
        return self._node(kind, children=tuple(children))

    def _advance(self) -> _Token:
        token = self.current
        if token.kind != "eof":
            self.index += 1
        return token

    def _expect(self, value: str) -> None:
        if self.current.value != value:
            raise FormulaParseError(
                "UNCLOSED_GROUP", f"Expected {value!r}.", self.current.position
            )
        self._advance()

    @staticmethod
    def _starts_atom(token: _Token) -> bool:
        return token.kind in {
            "number",
            "identifier",
            "function",
            "command",
            "begin_cases",
            "begin_align",
        } or token.value in {
            "(",
            "{",
            "[",
            "\\|",
            "\\langle",
            "\\lfloor",
            "\\lceil",
        }

def _analyze_symbols(
    root: AstNode,
) -> tuple[set[str], set[str], list[ParsedSymbol]]:
    free: set[str] = set()
    bound: set[str] = set()
    collected: dict[str, ParsedSymbol] = {}
    category_rank = {
        "unknown": -1,
        "scalar": 0,
        "index": 1,
        "vector": 2,
        "matrix": 3,
        "tensor": 4,
        "function": 5,
        "distribution": 6,
    }

    def collect(symbol: ParsedSymbol) -> None:
        existing = collected.get(symbol.name)
        if existing is None or category_rank[symbol.category] > category_rank[existing.category]:
            collected[symbol.name] = symbol

    def visit(node: AstNode, scope: frozenset[str], context: str = "value") -> None:
        if node.kind in {"sum", "product", "integral"}:
            binder = node.attribute("binder")
            body = node.children[-1] if node.children else None
            local_scope = scope | ({binder} if binder else set())
            if binder:
                bound.add(binder)
                collect(ParsedSymbol(binder, "index"))
            for index, child in enumerate(node.children[:-1]):
                if index == 0 and binder:
                    if (
                        (
                            child.kind == "equals"
                            or (child.kind == "relation" and child.value in {"in", "sim"})
                        )
                        and len(child.children) == 2
                    ):
                        visit(child.children[0], local_scope, "bound")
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
                            visit(first.children[0], local_scope, "bound")
                            visit(first.children[1], scope)
                        elif _is_binder_declaration(first, binder):
                            visit(first, local_scope, "bound")
                        else:
                            visit(first, scope)
                        for extra in child.children[1:]:
                            visit(extra, local_scope)
                    elif _is_binder_declaration(child, binder):
                        visit(child, local_scope, "bound")
                    else:
                        visit(child, scope)
                else:
                    visit(child, scope)
            if body is not None:
                visit(body, local_scope)
            return
        if node.kind == "accent" and node.value and len(node.children) == 1:
            inner = node.children[0]
            inner_name = _accented_base_name(inner)
            if inner_name:
                accented = f"{node.value}({inner_name})"
                if context == "function":
                    collect(ParsedSymbol(accented, "function", style=inner.attribute("style")))
                    return
                category = "index" if context in {"index", "bound"} else _accented_category(inner)
                collect(ParsedSymbol(accented, category, style=inner.attribute("style")))
                if accented not in scope:
                    free.add(accented)
                return
            visit(inner, scope, context)
            return
        if node.kind == "relation" and node.value == "in" and len(node.children) == 2:
            lhs, rhs = node.children
            visit(lhs, scope, context)
            if _is_domain_space_expr(rhs):
                if rhs.kind in {"power", "subscript"} and len(rhs.children) == 2:
                    visit(rhs.children[1], scope, "index")
                return
            visit(rhs, scope, context)
            return
        if node.kind in {"call", "distribution"} and node.children:
            function = node.children[0]
            if function.kind == "symbol" and function.value:
                category = "distribution" if node.kind == "distribution" else "function"
                collect(
                    ParsedSymbol(
                        function.value,
                        category,
                        style=function.attribute("style"),
                    )
                )
            elif function.kind == "subscript" and len(function.children) == 2:
                base, idx = function.children
                base_name = _symbol_name(base)
                if base_name:
                    category = "distribution" if node.kind == "distribution" else "function"
                    collect(ParsedSymbol(base_name, category, style=base.attribute("style")))
                else:
                    visit(base, scope, "function")
                visit(idx, scope, "index")
            else:
                visit(function, scope, "function")
            for argument in node.children[1:]:
                visit(argument, scope)
            return
        if node.kind == "subscript" and len(node.children) == 2:
            base, index = node.children
            base_name = _symbol_name(base)
            indices = tuple(sorted(_symbol_names(index)))
            if base_name:
                category = _indexed_category(base, len(indices))
                collect(
                    ParsedSymbol(
                        base_name,
                        category,
                        indices=indices,
                        style=base.attribute("style"),
                    )
                )
                if base_name not in scope and base_name not in _CONSTANTS:
                    free.add(base_name)
            else:
                visit(base, scope)
            visit(index, scope, "index")
            return
        if node.kind == "power" and node.attribute("operation") in {"transpose", "adjoint"}:
            if node.children:
                visit(node.children[0], scope, context)
            return
        if node.kind == "symbol" and node.value:
            if node.value in _CONSTANTS or node.attribute("role") in {"condition", "marker"}:
                return
            if context == "function":
                collect(ParsedSymbol(node.value, "function", style=node.attribute("style")))
                return
            category = "index" if context in {"index", "bound"} else _plain_category(node)
            collect(ParsedSymbol(node.value, category, style=node.attribute("style")))
            if node.value not in scope:
                free.add(node.value)
            return
        for child in node.children:
            visit(child, scope, context)

    visit(root, frozenset())
    ordered = [collected[name] for name in sorted(collected)]
    return free, bound, ordered

def _symbol_name(node: AstNode) -> str | None:
    if node.kind == "symbol":
        return node.value
    if node.kind == "style" and len(node.children) == 1:
        return _symbol_name(node.children[0])
    if node.kind == "accent" and node.value and len(node.children) == 1:
        inner = _accented_base_name(node.children[0])
        return f"{node.value}({inner})" if inner else None
    return None

def _accented_base_name(node: AstNode) -> str | None:
    if node.kind == "symbol":
        return node.value
    if node.kind == "style" and len(node.children) == 1:
        return _accented_base_name(node.children[0])
    if node.kind == "subscript" and node.children:
        return _accented_base_name(node.children[0])
    return None

def _accented_category(
    node: AstNode,
) -> Literal["scalar", "vector", "matrix", "tensor", "unknown"]:
    if node.kind == "symbol":
        return _plain_category(node)
    if node.kind == "style" and len(node.children) == 1:
        return _accented_category(node.children[0])
    if node.kind == "subscript" and len(node.children) == 2:
        base, idx = node.children
        return _indexed_category(base, len(_symbol_names(idx)))
    return "unknown"

def _is_domain_space_symbol(node: AstNode) -> bool:
    return (
        node.kind == "symbol"
        and node.attribute("style") == "blackboard"
        and node.value in _DOMAIN_SPACE_NAMES
    )

def _is_domain_space_expr(node: AstNode) -> bool:
    if _is_domain_space_symbol(node):
        return True
    if node.kind in {"power", "subscript"} and len(node.children) == 2:
        return _is_domain_space_expr(node.children[0])
    return False

def _symbol_names(node: AstNode) -> set[str]:
    names: set[str] = set()
    if node.kind == "symbol" and node.value:
        names.add(node.value)
    for child in node.children:
        names.update(_symbol_names(child))
    return names

def _plain_category(
    node: AstNode,
) -> Literal["scalar", "vector", "matrix", "tensor", "unknown"]:
    style = node.attribute("style")
    if style == "calligraphy":
        return "tensor"
    if style == "vector":
        return "vector"
    if style == "bold":
        return "matrix" if node.value and node.value[:1].isupper() else "vector"
    # A printed lowercase name is not a proof of scalar type.
    # Only literal numbers, bound indices, and reviewed contracts are proofs.
    if node.value and node.value[:1].isupper():
        return "matrix"
    return "unknown"

def _indexed_category(
    base: AstNode, index_count: int,
) -> Literal["scalar", "vector", "matrix", "tensor", "unknown"]:
    style = base.attribute("style")
    if style == "calligraphy" or index_count >= 3:
        return "tensor"
    if index_count >= 2:
        return "matrix"
    if index_count == 1:
        return "vector"
    if style == "bold" and base.value and base.value[:1].isupper():
        return "matrix"
    if style in {"bold", "vector"}:
        return "vector"
    return "unknown"
