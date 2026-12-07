from __future__ import annotations

import hashlib
import json as _json_mod
import re
from dataclasses import dataclass, replace
from typing import Literal

from lxml import etree

FormulaFormat = Literal["latex", "mathml"]
NodeKind = Literal[
    "number",
    "symbol",
    "add",
    "multiply",
    "divide",
    "power",
    "negate",
    "call",
    "distribution",
    "subscript",
    "equals",
    "relation",
    "accent",
    "sum",
    "product",
    "integral",
    "sequence",
    "style",
    "piecewise",
    "case",
]

MAX_FORMULA_CHARACTERS = 20_000
MAX_AST_NODES = 2_048
MAX_PARSE_DEPTH = 64
SYNTAX_HASH_VERSION = "syntax-hash.v8"
CANONICALIZER_VERSION = "alpha-canonicalizer.v3"


class FormulaParseError(ValueError):
    def __init__(self, code: str, message: str, position: int | None = None):
        super().__init__(message)
        self.code = code
        self.position = position


@dataclass(frozen=True)
class AstNode:
    kind: NodeKind
    value: str | None = None
    children: tuple[AstNode, ...] = ()
    attributes: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {"kind": self.kind}
        if self.value is not None:
            result["value"] = self.value
        if self.children:
            result["children"] = [child.to_dict() for child in self.children]
        if self.attributes:
            result["attributes"] = dict(self.attributes)
        return result

    def attribute(self, name: str) -> str | None:
        return dict(self.attributes).get(name)


@dataclass(frozen=True)
class ParsedSymbol:
    name: str
    category: Literal[
        "scalar",
        "vector",
        "matrix",
        "tensor",
        "function",
        "distribution",
        "index",
        "unknown",
    ]
    indices: tuple[str, ...] = ()
    style: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "category": self.category,
            "indices": list(self.indices),
            "style": self.style,
        }


@dataclass(frozen=True)
class ParsedFormula:
    root: AstNode
    free_variables: tuple[str, ...]
    bound_variables: tuple[str, ...]
    symbols: tuple[ParsedSymbol, ...]
    source_format: FormulaFormat
    syntax_hash: str = ""
    syntax_hash_version: str = SYNTAX_HASH_VERSION
    canonicalizer_version: str = CANONICALIZER_VERSION
    # Compatibility alias for persisted Sprint 4 readers. New code must use
    # syntax_hash and its explicit version.
    canonical_hash: str = ""


@dataclass(frozen=True)
class _Token:
    kind: str
    value: str
    position: int


_SPACING_COMMANDS = {
    ",",
    ";",
    ":",
    "!",
    "quad",
    "qquad",
    "displaystyle",
    " ",
    # TeX layout/style switches carry no mathematical value.
    "textstyle",
    "scriptstyle",
    "scriptscriptstyle",
    "limits",
    "nolimits",
    "notag",
    "nonumber",
    "allowbreak",
    "shoveleft",
    "shoveright",
    "mathstrut",
    "strut",
    "enskip",
    "enspace",
    "thinspace",
    "medspace",
    "thickspace",
    "negthinspace",
    "hfill",
    "bf",
    "rm",
    "it",
    "sf",
    "tt",
    "cal",
    "sl",
    "sc",
    "em",
    "normalfont",
    "tiny",
    "scriptsize",
    "footnotesize",
    "small",
    "normalsize",
    "large",
    "Large",
    "LARGE",
    "huge",
    "Huge",
    # Math-class wrappers are transparent: the braced group that follows is parsed as-is.
    "mathop",
    "mathbin",
    "mathrel",
    "mathord",
    "mathrlap",
    "mathllap",
    "mathclap",
    "mathopen",
    "mathclose",
    "mathpunct",
    "mathinner",
}
_DELIMITER_SIZE_COMMANDS = frozenset(
    {
        "left",
        "right",
        "big",
        "Big",
        "bigg",
        "Bigg",
        "bigl",
        "bigr",
        "Bigl",
        "Bigr",
        "biggl",
        "biggr",
        "Biggl",
        "Biggr",
    }
)
_DIMENSION_MACROS = frozenset({"mkern", "mskip", "kern", "hskip", "vskip"})
_LAYOUT_ARG_MACROS = frozenset(
    {
        "hspace",
        "vspace",
        "phantom",
        "hphantom",
        "vphantom",
        "tag",
        "label",
        "ref",
        "eqref",
        "makebox",
        "framebox",
    }
)
_OPERATOR_COMMANDS = {"cdot": "*", "times": "times", "div": "/"}
# Every non-arithmetic relation/operator below becomes a ``relation`` node (never ``add`` or
# ``multiply``) so SymPy and E-Graph fail closed instead of collapsing \otimes, \circ, \pm ...
_RELATION_COMMANDS = {
    "coloneqq": "coloneqq",
    "coloneq": "coloneqq",
    "eqqcolon": "eqqcolon",
    "triangleq": "triangleq",
    "doteq": "doteq",
    "equiv": "equiv",
    "approx": "approx",
    "simeq": "simeq",
    "cong": "cong",
    "propto": "propto",
    "asymp": "asymp",
    "sim": "sim",
    "neq": "neq",
    "ne": "neq",
    "leq": "leq",
    "le": "leq",
    "leqslant": "leq",
    "geq": "geq",
    "ge": "geq",
    "geqslant": "geq",
    "ll": "ll",
    "gg": "gg",
    "prec": "prec",
    "succ": "succ",
    "preceq": "preceq",
    "preccurlyeq": "preceq",
    "succeq": "succeq",
    "succcurlyeq": "succeq",
    "lesssim": "lesssim",
    "gtrsim": "gtrsim",
    "in": "in",
    "notin": "notin",
    "ni": "ni",
    "owns": "ni",
    "subset": "subset",
    "subseteq": "subseteq",
    "supset": "supset",
    "supseteq": "supseteq",
    "nsubseteq": "nsubseteq",
    "cup": "cup",
    "cap": "cap",
    "setminus": "setminus",
    "pm": "pm",
    "mp": "mp",
    "oplus": "oplus",
    "ominus": "ominus",
    "otimes": "otimes",
    "odot": "odot",
    "oslash": "oslash",
    "circ": "circ",
    "star": "star",
    "ast": "ast",
    "bullet": "bullet",
    "diamond": "diamond",
    "wr": "wr",
    "to": "to",
    "rightarrow": "to",
    "longrightarrow": "to",
    "mapsto": "mapsto",
    "longmapsto": "mapsto",
    "leftarrow": "leftarrow",
    "longleftarrow": "leftarrow",
    "leftrightarrow": "leftrightarrow",
    "longleftrightarrow": "leftrightarrow",
    "Rightarrow": "implies",
    "Longrightarrow": "implies",
    "implies": "implies",
    "Leftarrow": "impliedby",
    "Leftrightarrow": "iff",
    "iff": "iff",
    "lor": "or",
    "land": "and",
    "vee": "vee",
    "wedge": "wedge",
}
_UNARY_COMMANDS = {"neg": "neg", "lnot": "neg"}
_UNARY_RELATION_OPS = frozenset({"pm", "mp", "neg"})
_INFIX_BINDING: dict[str, tuple[int, int]] = {
    "or": (0, 1),
    "and": (1, 2),
    "=": (3, 4),
    "<": (3, 4),
    ">": (3, 4),
    "|": (4, 5),
    "||": (4, 5),
    ":": (15, 16),
    "+": (10, 11),
    "-": (10, 11),
    "*": (20, 21),
    "times": (20, 21),
    "/": (20, 21),
}
for _op in ("vee", "to", "mapsto", "leftarrow", "leftrightarrow", "implies", "impliedby", "iff"):
    _INFIX_BINDING[_op] = (0, 1)
_INFIX_BINDING["wedge"] = (1, 2)
for _op in (
    "in",
    "notin",
    "ni",
    "sim",
    "subset",
    "subseteq",
    "supset",
    "supseteq",
    "nsubseteq",
):
    _INFIX_BINDING[_op] = (2, 3)
for _op in (
    "coloneqq",
    "eqqcolon",
    "triangleq",
    "doteq",
    "equiv",
    "approx",
    "simeq",
    "cong",
    "propto",
    "asymp",
    "neq",
    "leq",
    "geq",
    "ll",
    "gg",
    "prec",
    "succ",
    "preceq",
    "succeq",
    "lesssim",
    "gtrsim",
):
    _INFIX_BINDING[_op] = (3, 4)
for _op in ("cup", "cap", "setminus", "pm", "mp", "oplus", "ominus"):
    _INFIX_BINDING[_op] = (10, 11)
for _op in ("otimes", "odot", "oslash", "circ", "star", "ast", "bullet", "diamond", "wr"):
    _INFIX_BINDING[_op] = (20, 21)
_TOP_LEVEL_RELATION_VALUES = frozenset(
    k for k, (bp, _) in _INFIX_BINDING.items() if bp <= 3
)
_FUNCTION_COMMANDS = {
    "sin",
    "cos",
    "tan",
    "sinh",
    "cosh",
    "tanh",
    "exp",
    "log",
    "ln",
    "max",
    "min",
    "softmax",
    "det",
    "tr",
    "sup",
    "inf",
    "lim",
    "limsup",
    "liminf",
    "Pr",
    "Tr",
    "sec",
    "csc",
    "cot",
    "deg",
    "dim",
    "ker",
    "rank",
    "diag",
    "sgn",
    "argmin",
    "argmax",
}
_UNARY_ARG_FUNCTIONS = frozenset(
    {"sin", "cos", "tan", "sinh", "cosh", "tanh", "sec", "csc", "cot", "exp", "log", "ln"}
)
_BINDER_COMMANDS = frozenset({"sum", "prod", "int", "iint", "iiint", "oint"})
_ACCENT_COMMANDS = frozenset(
    {
        "hat",
        "widehat",
        "tilde",
        "widetilde",
        "bar",
        "overline",
        "underline",
        "dot",
        "ddot",
        "mathring",
        "underbrace",
        "overbrace",
    }
)
_STYLE_COMMANDS = {
    "mathbf": "bold",
    "boldsymbol": "bold",
    "bm": "bold",
    "vec": "vector",
    "mathcal": "calligraphy",
    "mathbb": "blackboard",
    "mathit": "italic",
    "mathsf": "sans",
    "msf": "sans",
    "mathtt": "mono",
    "mathfrak": "fraktur",
    "mathscr": "script",
    "textbf": "bold",
    "textit": "italic",
    "textrm": "roman",
    "texttt": "mono",
}
_STRUCTURAL_COMMANDS = {
    "frac",
    "sqrt",
    "operatorname",
    "mathrm",
    "text",
    "bra",
    "ket",
    "braket",
    "overset",
    "underset",
    "stackrel",
    *_BINDER_COMMANDS,
}
_COMMAND_TOKENS = _STRUCTURAL_COMMANDS | _ACCENT_COMMANDS | frozenset(_STYLE_COMMANDS)
_UNSUPPORTED_ACCENTS = {"check", "breve", "acute", "grave"}
_SCRIPT_MARKERS = frozenset(
    {
        "*",
        "+",
        "-",
        "dagger",
        "ddagger",
        "perp",
        "parallel",
        "star",
        "ast",
        "circ",
        "pm",
        "mp",
        "bullet",
        "prime",
        "top",
        "to",
        "leftarrow",
        "leftrightarrow",
        "mapsto",
    }
)
_EXPRESSION_END_KINDS = frozenset(
    {"eof", "row_sep", "end_cases", "end_align", "qualifier"}
)
_QUALIFIER_PHRASES = {
    "where": "where",
    "in": "in",
    "on": "on",
    "at": "at",
    "as": "as",
    "with": "with",
    "over": "over",
    "for all": "for_all",
    "for any": "for_all",
    "for every": "for_all",
    "for each": "for_all",
    "for some": "exists",
    "such that": "such_that",
    "subject to": "subject_to",
    "s.t.": "subject_to",
    "st": "subject_to",
    "a.e.": "a_e",
    "i.i.d.": "iid",
    "w.p.": "wp",
}
_TOP_LEVEL_CONNECTOR_PHRASES = {
    "and": "and",
    "or": "or",
    "if": "if",
    "when": "when",
    "for": "for",
}
_ALIGNMENT_ENVS = frozenset(
    {
        "aligned",
        "align",
        "align*",
        "split",
        "gathered",
        "gather",
        "gather*",
        "multline",
        "multline*",
        "eqnarray",
        "eqnarray*",
    }
)
_CASES_ENVS = frozenset({"cases", "dcases", "cases*"})
_TEXT_IDENTIFIER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}\Z")
_INLINE_CASE_CONDITION_RE = re.compile(r"^\s*(if|for|when)\s+\$([^$]+)\$\s*\Z")
_CASE_LEADING_KEYWORDS = frozenset({"if", "for", "when"})
_CASE_DEFAULT_KEYWORDS = frozenset({"else", "otherwise"})
_DOMAIN_SPACE_NAMES = frozenset({"R", "Z", "C", "N"})
_CONSTANTS = {"pi", "infty", "infinity", "ellipsis"}
_MAX_TOKENIZE_DEPTH = 16
_CLOSING_ENDINGS = ("}", ")", "]", r"\rfloor", r"\rceil", r"\|", r"\rangle", r"\rVert")
_TRAILING_SPACING_RE = re.compile(r"\\(?:[,;:!]|quad|qquad)\s*\Z")
_DIMENSION_RE = re.compile(r"\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*[A-Za-z]{1,4}")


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


def _skip_ws(text: str, pos: int) -> int:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return pos


def _skip_balanced(text: str, pos: int) -> int:
    """Return index just after the ``{...}`` group starting at ``pos`` (or -1)."""
    if pos >= len(text) or text[pos] != "{":
        return -1
    depth = 0
    index = pos
    while index < len(text):
        character = text[index]
        if character == "\\":
            index += 2
            continue
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return -1


def _skip_layout_macro(text: str, index: int, command: str, start: int) -> int:
    if command in _DIMENSION_MACROS:
        match = _DIMENSION_RE.match(text, index)
        if match is None:
            raise FormulaParseError(
                "MALFORMED_COMMAND",
                f"Layout command \\{command} requires a dimension.",
                start,
            )
        return match.end()
    pos = index
    if pos < len(text) and text[pos] == "*":
        pos += 1
    for _ in range(2):
        probe = _skip_ws(text, pos)
        if probe < len(text) and text[probe] == "[":
            close = text.find("]", probe)
            if close < 0:
                raise FormulaParseError(
                    "MALFORMED_COMMAND",
                    f"Layout command \\{command} has an unclosed option.",
                    start,
                )
            pos = close + 1
        else:
            break
    end = _skip_balanced(text, _skip_ws(text, pos))
    if end < 0:
        raise FormulaParseError(
            "MALFORMED_COMMAND",
            f"Layout command \\{command} requires a braced argument.",
            start,
        )
    return end


def _nesting_depth(tokens: list[_Token]) -> int:
    depth = 0
    for token in tokens:
        if token.kind != "delimiter":
            continue
        if token.value in {"{", "(", "[", "\\langle", "\\lfloor", "\\lceil"}:
            depth += 1
        elif token.value in {"}", ")", "]", "\\rangle", "\\rfloor", "\\rceil"}:
            depth -= 1
    return depth


def _try_consume_named_env(text: str, index: int, names: frozenset[str]) -> int | None:
    """Match ``{name}`` immediately following ``\\begin`` or ``\\end``."""
    pos = _skip_ws(text, index)
    if pos >= len(text) or text[pos] != "{":
        return None
    end = text.find("}", pos)
    if end < 0 or text[pos + 1 : end].strip() not in names:
        return None
    return end + 1


def _try_consume_qualifier_text(
    text: str,
    index: int,
    start: int,
    tokens: list[_Token],
    cases_depth: int,
) -> tuple[_Token | None, int] | None:
    """Closed allowlist of universal math connectors (never arbitrary prose)."""
    pos = _skip_ws(text, index)
    end = _skip_balanced(text, pos)
    if end < 0:
        return None
    content = text[pos + 1 : end - 1]
    if not content.strip():
        return (None, end)
    # Strip \ref/\eqref cross-refs inside qualifier wrappers such as s.t. (\ref{...}).
    cleaned = re.sub(r"\\(?:eq)?ref\{[^{}]*\}", "", content)
    cleaned = re.sub(r"\\(?: |,|;|!)", " ", cleaned)
    if "\\" in cleaned or "$" in cleaned or "{" in cleaned:
        return None
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    phrase = re.sub(r"\s+", " ", cleaned.strip()).lower()
    if not phrase:
        return (None, end)
    if phrase in {"const", "const."}:
        return (_Token("identifier", "const", start), end)
    kind = _QUALIFIER_PHRASES.get(phrase) or _QUALIFIER_PHRASES.get(phrase.rstrip("."))
    if kind is None and cases_depth == 0:
        kind = _TOP_LEVEL_CONNECTOR_PHRASES.get(phrase)
    # Keep subscript labels like x_{\text{in}} or leading \text{where} untouched.
    if kind is None or _nesting_depth(tokens) != 0 or not tokens:
        return None
    if tokens[-1].value in {"_", "^"}:
        return None
    return (_Token("qualifier", kind, start), end)


def _finalize_tokens(tokens: list[_Token], text: str) -> list[_Token]:
    kept: list[_Token] = []
    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        # Unwrap braced single relation operators like `{\,\succ\,}` or `{\,\succcurlyeq\,}`.
        if (
            token.kind == "delimiter"
            and token.value == "{"
            and idx + 2 < len(tokens)
            and tokens[idx + 1].kind == "operator"
            and tokens[idx + 1].value in _TOP_LEVEL_RELATION_VALUES
            and tokens[idx + 2].kind == "delimiter"
            and tokens[idx + 2].value == "}"
            and (not kept or kept[-1].value not in {"_", "^"})
        ):
            kept.append(tokens[idx + 1])
            idx += 3
            continue
        if token.kind == "punct":
            following = tokens[idx + 1] if idx + 1 < len(tokens) else None
            if following is None or following.kind in {
                "row_sep",
                "end_align",
                "end_cases",
                "qualifier",
            }:
                idx += 1
                continue
            raise FormulaParseError(
                "UNSUPPORTED_TOKEN",
                f"Unsupported formula token {token.value!r}.",
                token.position,
            )
        kept.append(token)
        idx += 1
    if kept and kept[-1].kind == "operator" and kept[-1].value in {",", ";"}:
        before = text[: kept[-1].position].rstrip()
        has_top_relation = False
        depth = 0
        for tok in kept[:-1]:
            if tok.kind == "delimiter":
                if tok.value in {"{", "(", "["}:
                    depth += 1
                elif tok.value in {"}", ")", "]"}:
                    depth -= 1
            elif depth == 0 and tok.kind == "operator" and tok.value in _TOP_LEVEL_RELATION_VALUES:
                has_top_relation = True
                break
        if (
            kept[-1].value == ";"
            or before.endswith(_CLOSING_ENDINGS)
            or _TRAILING_SPACING_RE.search(before)
            or has_top_relation
        ):
            kept.pop()
    return kept


def _tokenize_latex(source: str, _depth: int = 0) -> list[_Token]:
    if _depth > _MAX_TOKENIZE_DEPTH:
        raise FormulaParseError("AST_TOO_DEEP", "The formula nesting limit was exceeded.")
    text = source.strip()
    # ponytail: ignore one terminal period/comma after a closing delimiter,
    # ceiling: remaining terminal punctuation is normalized in _finalize_tokens,
    # upgrade: a supported paper corpus requires more terminal punctuation.
    if len(text) > 1 and text[-1] in ".,":
        prefix = text[:-1].rstrip()
        if prefix.endswith(_CLOSING_ENDINGS):
            text = prefix
    for left, right in (("\\[", "\\]"), ("$$", "$$"), ("$", "$")):
        if text.startswith(left) and text.endswith(right) and len(text) >= len(left) + len(right):
            text = text[len(left) : len(text) - len(right)].strip()
            break
    tokens: list[_Token] = []
    cases_depth = 0
    index = 0
    while index < len(text):
        character = text[index]
        if character.isspace() or character == "~":
            index += 1
            continue
        if character == "\\":
            start = index
            index += 1
            if index >= len(text):
                raise FormulaParseError("MALFORMED_COMMAND", "Trailing backslash.", start)
            if text[index].isalpha():
                end = index + 1
                while end < len(text) and text[end].isalpha():
                    end += 1
                command = text[index:end]
                index = end
            else:
                command = text[index]
                index += 1
            if command in _SPACING_COMMANDS:
                continue
            if command in _DELIMITER_SIZE_COMMANDS:
                # \left. / \right. / \big. ... are invisible TeX null delimiters.
                probe = _skip_ws(text, index)
                if probe < len(text) and text[probe] == ".":
                    index = probe + 1
                continue
            if command == "\\":
                # Skip optional line-spacing argument like \\[2.0pt] or \\[-3mm].
                probe = _skip_ws(text, index)
                if probe < len(text) and text[probe] == "[":
                    close = text.find("]", probe)
                    if close >= 0 and close - probe <= 24:
                        index = close + 1
                tokens.append(_Token("row_sep", "\\\\", start))
                continue
            if command in {"|", "lVert", "rVert", "Vert"}:
                tokens.append(_Token("delimiter", "\\|", start))
                continue
            if command == "{":
                tokens.append(_Token("delimiter", "{", start))
                continue
            if command == "}":
                tokens.append(_Token("delimiter", "}", start))
                continue
            if command in {"vert", "lvert", "rvert", "mid"}:
                tokens.append(_Token("operator", "|", start))
                continue
            if command in {"langle", "rangle"}:
                tokens.append(_Token("delimiter", f"\\{command}", start))
                continue
            if command in {"dots", "ldots", "cdots", "vdots", "ddots"}:
                tokens.append(_Token("identifier", "ellipsis", start))
                continue
            if command in {"lfloor", "rfloor", "lceil", "rceil"}:
                tokens.append(_Token("delimiter", f"\\{command}", start))
                continue
            if command in {"text", "mbox"}:
                inline = _try_consume_inline_case_text(text, index, start)
                if inline is not None:
                    inline_tokens, index = inline
                    tokens.extend(inline_tokens)
                    continue
                qualifier = _try_consume_qualifier_text(text, index, start, tokens, cases_depth)
                if qualifier is not None:
                    qualifier_token, index = qualifier
                    if qualifier_token is not None:
                        tokens.append(qualifier_token)
                    continue
                tokens.append(_Token("command", "text", start))
                continue
            if command in _LAYOUT_ARG_MACROS or command in _DIMENSION_MACROS:
                index = _skip_layout_macro(text, index, command, start)
                continue
            if command == "mathchoice":
                groups: list[str] = []
                pos = index
                for _ in range(4):
                    pos = _skip_ws(text, pos)
                    group_end = _skip_balanced(text, pos)
                    if group_end < 0:
                        raise FormulaParseError(
                            "MALFORMED_COMMAND",
                            "\\mathchoice requires four braced groups.",
                            start,
                        )
                    groups.append(text[pos + 1 : group_end - 1])
                    pos = group_end
                index = pos
                inner_tokens = _tokenize_latex(groups[0], _depth + 1)[:-1]
                if len(inner_tokens) > 1:
                    inner_tokens = [
                        _Token("delimiter", "{", start),
                        *inner_tokens,
                        _Token("delimiter", "}", start),
                    ]
                tokens.extend(inner_tokens)
                continue
            if command == "operatorname" and index < len(text) and text[index] == "*":
                index += 1
            if (
                command in {"forall", "exists"}
                and tokens
                and _nesting_depth(tokens) == 0
                and tokens[-1].value not in {"_", "^"}
            ):
                tokens.append(
                    _Token(
                        "qualifier",
                        "for_all" if command == "forall" else "exists",
                        start,
                    )
                )
                continue
            if command in _OPERATOR_COMMANDS:
                tokens.append(_Token("operator", _OPERATOR_COMMANDS[command], start))
            elif command in _RELATION_COMMANDS:
                tokens.append(_Token("operator", _RELATION_COMMANDS[command], start))
            elif command in _UNARY_COMMANDS:
                tokens.append(_Token("operator", _UNARY_COMMANDS[command], start))
            elif command in _FUNCTION_COMMANDS:
                tokens.append(_Token("function", command, start))
            elif command in _COMMAND_TOKENS:
                tokens.append(_Token("command", command, start))
            elif command in _UNSUPPORTED_ACCENTS:
                raise FormulaParseError(
                    "UNSUPPORTED_ACCENT",
                    f"Accented command \\{command} is outside the parser subset.",
                    start,
                )
            elif command == "verb":
                raise FormulaParseError(
                    "UNSUPPORTED_COMMAND",
                    "Verbatim text commands are outside the supported formula subset.",
                    start,
                )
            elif command in {"begin", "end"}:
                env = _try_consume_named_env(text, index, _CASES_ENVS)
                if env is not None:
                    if command == "begin":
                        cases_depth += 1
                    else:
                        cases_depth = max(0, cases_depth - 1)
                    tokens.append(
                        _Token(
                            "begin_cases" if command == "begin" else "end_cases",
                            "cases",
                            start,
                        )
                    )
                    index = env
                    continue
                align = _try_consume_named_env(text, index, _ALIGNMENT_ENVS)
                if align is not None:
                    tokens.append(
                        _Token(
                            "begin_align" if command == "begin" else "end_align",
                            "align",
                            start,
                        )
                    )
                    index = align
                    continue
                raise FormulaParseError(
                    "UNSUPPORTED_ENVIRONMENT",
                    "LaTeX environments are outside the supported formula subset.",
                    start,
                )
            else:
                tokens.append(_Token("identifier", command, start))
            continue
        if text.startswith("...", index):
            tokens.append(_Token("identifier", "ellipsis", index))
            index += 3
            continue
        if character.isdigit() or (
            character == "." and index + 1 < len(text) and text[index + 1].isdigit()
        ):
            end = index + 1
            decimal_seen = character == "."
            while end < len(text):
                if text[end].isdigit():
                    end += 1
                    continue
                if text[end] == "." and not decimal_seen:
                    decimal_seen = True
                    end += 1
                    continue
                break
            tokens.append(_Token("number", text[index:end], index))
            index = end
            continue
        if (
            character == "s"
            and text.startswith("s.t.", index)
            and (index == 0 or not text[index - 1].isalpha())
        ):
            tokens.append(_Token("qualifier", "subject_to", index))
            index += 4
            continue
        if character.isalpha() or ord(character) > 127:
            end = index + 1
            while end < len(text) and (text[end].isalnum() or ord(text[end]) > 127):
                end += 1
            identifier = text[index:end]
            if len(identifier) > 1 and identifier.isascii() and identifier.isupper():
                tokens.extend(
                    _Token("identifier", value, index + offset)
                    for offset, value in enumerate(identifier)
                )
            else:
                tokens.append(_Token("identifier", identifier, index))
            index = end
            continue
        if character == "&":
            tokens.append(_Token("col_sep", "&", index))
            index += 1
            continue
        if text.startswith(":=", index):
            tokens.append(_Token("operator", "coloneqq", index))
            index += 2
            continue
        if text.startswith("=:", index):
            tokens.append(_Token("operator", "eqqcolon", index))
            index += 2
            continue
        if text.startswith("||", index):
            tokens.append(_Token("operator", "||", index))
            index += 2
            continue
        if character == "'":
            tokens.append(_Token("prime", "'", index))
            index += 1
            continue
        if character == ".":
            tokens.append(_Token("punct", ".", index))
            index += 1
            continue
        if character in "{}()[]_^+-*/=,;:|<>":
            kind = "operator" if character in "^_+-*/=,;:|<>" else "delimiter"
            tokens.append(_Token(kind, character, index))
            index += 1
            continue
        raise FormulaParseError(
            "UNSUPPORTED_TOKEN",
            f"Unsupported formula token {character!r}.",
            index,
        )
    tokens = _finalize_tokens(tokens, text)
    tokens.append(_Token("eof", "", len(text)))
    return tokens


def _try_consume_inline_case_text(
    text: str,
    index: int,
    start: int,
) -> tuple[list[_Token], int] | None:
    """Allow ``\\text{if $<math>$}`` condition wrappers without allowing general prose."""
    pos = _skip_ws(text, index)
    if pos >= len(text) or text[pos] != "{":
        return None
    depth = 1
    scan = pos + 1
    while scan < len(text) and depth > 0:
        if text[scan] == "\\" and scan + 1 < len(text):
            scan += 2
            continue
        if text[scan] == "{":
            depth += 1
        elif text[scan] == "}":
            depth -= 1
        scan += 1
    if depth != 0:
        return None
    inner = text[pos + 1 : scan - 1]
    match = _INLINE_CASE_CONDITION_RE.fullmatch(inner)
    if match is None:
        return None
    keyword, math_body = match.group(1), match.group(2)
    inner_tokens = _tokenize_latex(math_body)[:-1]
    return ([_Token("condition_kw", keyword, start), *inner_tokens], scan)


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


def _bound_name(lower: AstNode | None) -> str | None:
    if lower is None:
        return None
    if lower.kind == "sequence" and lower.children:
        return _bound_name(lower.children[0])
    if lower.children and (
        lower.kind == "equals"
        or (lower.kind == "relation" and lower.value in {"in", "sim"})
    ):
        candidate = lower.children[0]
    else:
        candidate = lower
    while candidate.kind == "subscript" and candidate.children:
        candidate = candidate.children[0]
    return candidate.value if candidate.kind == "symbol" else None


def _is_binder_declaration(node: AstNode, binder: str) -> bool:
    candidate = node
    while candidate.kind == "subscript" and candidate.children:
        candidate = candidate.children[0]
    return candidate.kind == "symbol" and candidate.value == binder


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


def _mathml_to_latex(source: str) -> str:
    if "<!DOCTYPE" in source.upper() or "<!ENTITY" in source.upper():
        raise FormulaParseError("UNSAFE_MATHML", "DTD and entity declarations are not allowed.")
    try:
        parser = etree.XMLParser(
            resolve_entities=False,
            no_network=True,
            recover=False,
            huge_tree=False,
        )
        root = etree.fromstring(source.encode("utf-8"), parser=parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise FormulaParseError("MALFORMED_MATHML", "MathML could not be parsed.") from exc
    count = 0

    def _apply_to_latex(children: list[etree._Element], depth: int) -> str:
        if not children:
            raise FormulaParseError(
                "MALFORMED_MATHML",
                "Content MathML <apply> requires an operator.",
            )
        op_el = children[0]
        op_tag = etree.QName(op_el).localname
        args = children[1:]
        if op_tag == "ci":
            fn_name = "".join(op_el.itertext()).strip()
            if not fn_name:
                raise FormulaParseError(
                    "EMPTY_MATHML_TOKEN",
                    "Content MathML <ci> operator is empty.",
                )
            rendered_args = ", ".join(convert(arg, depth + 1) for arg in args)
            return f"\\operatorname{{{fn_name}}}({rendered_args})"
        if op_tag == "csymbol":
            csym = "".join(op_el.itertext()).strip() or op_el.get("cd") or "op"
            if csym == "transpose" and len(args) == 1:
                return f"({convert(args[0], depth + 1)})^{{T}}"
            rendered_args = ", ".join(convert(arg, depth + 1) for arg in args)
            return f"\\operatorname{{{csym}}}({rendered_args})"
        rel_ops = {
            "eq": "=",
            "neq": "\\neq",
            "lt": "<",
            "leq": "\\leq",
            "gt": ">",
            "geq": "\\geq",
            "in": "\\in",
        }
        if op_tag in rel_ops and len(args) == 2:
            lhs = convert(args[0], depth + 1)
            rhs = convert(args[1], depth + 1)
            return f"{lhs} {rel_ops[op_tag]} {rhs}"
        if op_tag == "plus":
            if len(args) < 2:
                return convert(args[0], depth + 1) if args else "0"
            return "(" + " + ".join(convert(arg, depth + 1) for arg in args) + ")"
        if op_tag == "minus":
            if len(args) == 1:
                return f"-({convert(args[0], depth + 1)})"
            if len(args) == 2:
                return f"({convert(args[0], depth + 1)} - ({convert(args[1], depth + 1)}))"
        if op_tag == "times" and len(args) >= 2:
            parts = []
            for arg in args:
                rendered = convert(arg, depth + 1)
                has_kids = any(isinstance(c.tag, str) for c in arg)
                if has_kids and etree.QName(arg).localname == "apply":
                    op_in = next(
                        (etree.QName(c).localname for c in arg if isinstance(c.tag, str)),
                        "",
                    )
                    if op_in in {"plus", "minus"}:
                        rendered = f"({rendered})"
                parts.append(rendered)
            return " * ".join(parts)
        if op_tag == "divide" and len(args) == 2:
            return f"\\frac{{{convert(args[0], depth + 1)}}}{{{convert(args[1], depth + 1)}}}"
        if op_tag == "power" and len(args) == 2:
            return f"{{{convert(args[0], depth + 1)}}}^{{{convert(args[1], depth + 1)}}}"
        if op_tag == "root":
            radicands = [arg for arg in args if etree.QName(arg).localname != "degree"]
            degrees = [arg for arg in args if etree.QName(arg).localname == "degree"]
            if len(radicands) == 1 and not degrees:
                return f"\\sqrt{{{convert(radicands[0], depth + 1)}}}"
            if len(radicands) == 1 and len(degrees) == 1:
                deg_kids = [c for c in degrees[0] if isinstance(c.tag, str)]
                deg_target = deg_kids[0] if deg_kids else degrees[0]
                deg_expr = convert(deg_target, depth + 1)
                if deg_expr == "2":
                    return f"\\sqrt{{{convert(radicands[0], depth + 1)}}}"
                return f"({convert(radicands[0], depth + 1)})^{{\\frac{{1}}{{{deg_expr}}}}}"
        if op_tag == "log":
            bases = [arg for arg in args if etree.QName(arg).localname == "logbase"]
            vals = [arg for arg in args if etree.QName(arg).localname != "logbase"]
            if len(vals) == 1 and not bases:
                return f"\\log({convert(vals[0], depth + 1)})"
            if len(vals) == 1 and len(bases) == 1:
                base_kids = [c for c in bases[0] if isinstance(c.tag, str)]
                base_target = base_kids[0] if base_kids else bases[0]
                base_expr = convert(base_target, depth + 1)
                return f"\\log_{{{base_expr}}}{{{convert(vals[0], depth + 1)}}}"
        if op_tag == "abs" and len(args) == 1:
            return f"|{convert(args[0], depth + 1)}|"
        if op_tag == "floor" and len(args) == 1:
            return f"\\lfloor {convert(args[0], depth + 1)} \\rfloor"
        if op_tag == "ceiling" and len(args) == 1:
            return f"\\lceil {convert(args[0], depth + 1)} \\rceil"
        unary_fns = {"exp", "ln", "sin", "cos", "tan", "sinh", "cosh", "tanh"}
        if op_tag in unary_fns and len(args) == 1:
            return f"\\{op_tag}({convert(args[0], depth + 1)})"
        raise FormulaParseError(
            "UNSUPPORTED_MATHML",
            f"Unsupported Content MathML operator <{op_tag}>.",
        )

    def convert(element: etree._Element, depth: int = 0) -> str:
        nonlocal count
        count += 1
        if count > MAX_AST_NODES or depth > MAX_PARSE_DEPTH:
            raise FormulaParseError("MATHML_TOO_COMPLEX", "MathML exceeds parser limits.")
        tag = etree.QName(element).localname
        children = [child for child in element if isinstance(child.tag, str)]
        if tag in {"math", "mrow"}:
            return " ".join(convert(child, depth + 1) for child in children)
        if tag == "semantics":
            if not children:
                return ""
            try:
                return convert(children[0], depth + 1)
            except FormulaParseError:
                content_ann = [
                    c
                    for c in children
                    if etree.QName(c).localname == "annotation-xml"
                    and (c.get("encoding") or "").lower() == "mathml-content"
                ]
                for ann in content_ann:
                    ann_kids = [k for k in ann if isinstance(k.tag, str)]
                    if ann_kids:
                        return " ".join(convert(k, depth + 1) for k in ann_kids)
                raise
        if tag == "annotation-xml":
            return " ".join(convert(child, depth + 1) for child in children)
        if tag == "apply":
            return _apply_to_latex(children, depth)
        if tag in {"ci", "cn"}:
            if children:
                return " ".join(convert(child, depth + 1) for child in children)
            value = "".join(element.itertext()).strip()
            if not value:
                raise FormulaParseError("EMPTY_MATHML_TOKEN", "Content MathML token is empty.")
            return value
        if tag == "pi":
            return "\\pi"
        if tag == "infinity":
            return "\\infty"
        if tag == "exponentiale":
            return "e"
        if tag == "piecewise":
            rows: list[str] = []
            for child in children:
                ctag = etree.QName(child).localname
                ckids = [k for k in child if isinstance(k.tag, str)]
                if ctag == "piece" and len(ckids) == 2:
                    v_txt = convert(ckids[0], depth + 1)
                    c_txt = convert(ckids[1], depth + 1)
                    rows.append(f"{v_txt} & \\text{{if ${c_txt}$}}")
                elif ctag == "otherwise" and len(ckids) == 1:
                    rows.append(f"{convert(ckids[0], depth + 1)} & \\text{{otherwise}}")
                else:
                    raise FormulaParseError(
                        "UNSUPPORTED_MATHML",
                        f"Unsupported <piecewise> child <{ctag}>.",
                    )
            return "\\begin{cases} " + " \\\\ ".join(rows) + " \\end{cases}"
        if tag in {"mi", "mn"}:
            value = "".join(element.itertext()).strip()
            if not value:
                raise FormulaParseError("EMPTY_MATHML_TOKEN", "MathML token is empty.")
            return value
        if tag == "mo":
            value = "".join(element.itertext()).strip()
            return {"×": "*", "·": "*", "−": "-", "⁢": "*"}.get(value, value)
        if tag == "mfrac" and len(children) == 2:
            numerator = convert(children[0], depth + 1)
            denominator = convert(children[1], depth + 1)
            return f"\\frac{{{numerator}}}{{{denominator}}}"
        if tag == "msqrt" and children:
            return f"\\sqrt{{{' '.join(convert(child, depth + 1) for child in children)}}}"
        if tag == "msub" and len(children) == 2:
            return f"{{{convert(children[0], depth + 1)}}}_{{{convert(children[1], depth + 1)}}}"
        if tag == "msup" and len(children) == 2:
            return f"{{{convert(children[0], depth + 1)}}}^{{{convert(children[1], depth + 1)}}}"
        if tag == "msubsup" and len(children) == 3:
            return (
                f"{{{convert(children[0], depth + 1)}}}_{{{convert(children[1], depth + 1)}}}"
                f"^{{{convert(children[2], depth + 1)}}}"
            )
        if tag == "mfenced":
            opening = element.get("open", "(")
            closing = element.get("close", ")")
            separator = element.get("separators", ",")[:1] or ","
            content = separator.join(convert(child, depth + 1) for child in children)
            return opening + content + closing
        if tag == "annotation":
            return ""
        raise FormulaParseError("UNSUPPORTED_MATHML", f"Unsupported MathML element <{tag}>.")

    latex = convert(root).strip()
    if not latex:
        raise FormulaParseError("EMPTY_FORMULA", "MathML does not contain a formula.")
    return latex


# ---------------------------------------------------------------------------
# FGL-402  Canonical identity
# ---------------------------------------------------------------------------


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


def _ast_to_json(node: AstNode) -> str:
    """Deterministic JSON representation used for sorting and hashing."""
    return _json_mod.dumps(
        node.to_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _is_provably_scalar(node: AstNode) -> bool:
    """Return only syntax-level scalar facts safe for CAS conversion.

    A printed lowercase name is not a proof of scalar type. Literal numbers and
    bound indices are the only scalar facts available without reviewed types.
    """
    if node.kind == "number":
        return True
    if node.kind == "symbol":
        return node.attribute("binding") == "bound_index"
    if node.kind in {"negate", "add", "multiply", "divide", "power"}:
        return bool(node.children) and all(_is_provably_scalar(child) for child in node.children)
    return False


def ast_node_count(root: AstNode) -> int:
    """Return the number of nodes without recursion-dependent global state."""
    return 1 + sum(ast_node_count(child) for child in root.children)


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


def compound_subscript_name(node: AstNode) -> str | None:
    """Return canonical joined identifier (e.g. ``d_k``, ``d_model``) for a simple subscript."""
    if node.kind != "subscript" or len(node.children) != 2:
        return None
    base = node.children[0]
    while base.kind == "style" and len(base.children) == 1:
        base = base.children[0]
    if base.kind != "symbol" or not base.value:
        return None
    idx_parts: list[str] = []
    _collect_index_names(node.children[1], idx_parts)
    if not idx_parts:
        return None
    return f"{base.value}_{'_'.join(idx_parts)}"


def _collect_index_names(node: AstNode, out: list[str]) -> None:
    """Gather index symbol names from a subscript index node."""
    if node.kind == "symbol" and node.value:
        out.append(node.value)
    elif node.kind == "sequence":
        for child in node.children:
            _collect_index_names(child, out)
    elif node.kind == "number" and node.value:
        out.append(node.value)
    else:
        for child in node.children:
            _collect_index_names(child, out)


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
