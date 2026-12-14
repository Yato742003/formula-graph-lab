"""Deterministic LaTeX tokenizer and bounded macro/qualifier scanner."""
from __future__ import annotations

import re

from app.formula_ast.models import (
    _ALIGNMENT_ENVS,
    _CASES_ENVS,
    _CLOSING_ENDINGS,
    _COMMAND_TOKENS,
    _DELIMITER_SIZE_COMMANDS,
    _DIMENSION_MACROS,
    _DIMENSION_RE,
    _FUNCTION_COMMANDS,
    _INLINE_CASE_CONDITION_RE,
    _LAYOUT_ARG_MACROS,
    _MAX_TOKENIZE_DEPTH,
    _OPERATOR_COMMANDS,
    _QUALIFIER_PHRASES,
    _RELATION_COMMANDS,
    _SPACING_COMMANDS,
    _TOP_LEVEL_CONNECTOR_PHRASES,
    _TOP_LEVEL_RELATION_VALUES,
    _TRAILING_SPACING_RE,
    _UNARY_COMMANDS,
    _UNSUPPORTED_ACCENTS,
    FormulaParseError,
    _Token,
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
