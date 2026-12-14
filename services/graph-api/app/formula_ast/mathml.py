"""Safe MathML XML-to-LaTeX normalizer with DTD/entity rejection."""
from __future__ import annotations

from lxml import etree

from app.formula_ast.models import MAX_AST_NODES, MAX_PARSE_DEPTH, FormulaParseError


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
