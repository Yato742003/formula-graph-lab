"""Core AST node types, LaTeX/MathML token tables, and pure AST inspection helpers."""
from __future__ import annotations

import json as _json_mod
import re
from dataclasses import dataclass
from typing import Literal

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
