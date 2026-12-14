"""Export FastAPI OpenAPI 3.1 schema and generate TypeScript definitions."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
GRAPH_API_ROOT = REPO_ROOT / "services" / "graph-api"
OPENAPI_OUTPUT_PATH = GRAPH_API_ROOT / "openapi.json"
TS_OUTPUT_PATH = REPO_ROOT / "lib" / "generated" / "graph-api-types.ts"

_TS_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_SCHEMA_REF_PREFIX = "#/components/schemas/"


def load_openapi_spec() -> dict[str, Any]:
    """Import FastAPI `app.main:app` and return its OpenAPI 3.1 specification."""
    graph_api_str = str(GRAPH_API_ROOT)
    if graph_api_str not in sys.path:
        sys.path.insert(0, graph_api_str)
    from app.main import app

    return app.openapi()


def render_openapi_json(spec: dict[str, Any] | None = None) -> str:
    """Serialize the FastAPI OpenAPI spec deterministically with trailing newline."""
    resolved = load_openapi_spec() if spec is None else spec
    return json.dumps(resolved, indent=2, sort_keys=True) + "\n"


def _ts_string_literal(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f"'{escaped}'"


def _ts_literal(value: Any) -> str:
    if isinstance(value, str):
        return _ts_string_literal(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if value is None:
        return "null"
    return _ts_string_literal(json.dumps(value, sort_keys=True))


def _ts_prop_name(name: str) -> str:
    return name if _TS_IDENTIFIER_RE.match(name) else _ts_string_literal(name)


def _join_unique(parts: list[str], sep: str) -> str:
    seen: list[str] = []
    for part in parts:
        if part not in seen:
            seen.append(part)
    return sep.join(seen) if seen else "unknown"


def _schema_to_ts(schema: dict[str, Any], indent: int) -> str:
    if "$ref" in schema:
        ref = str(schema["$ref"])
        if ref.startswith(_SCHEMA_REF_PREFIX):
            target = ref.removeprefix(_SCHEMA_REF_PREFIX)
            return f"components['schemas'][{_ts_string_literal(target)}]"
        return "unknown"

    if "const" in schema:
        return _ts_literal(schema["const"])

    if "enum" in schema and isinstance(schema["enum"], list):
        return _join_unique([_ts_literal(item) for item in schema["enum"]], " | ")

    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        return _join_unique(
            [_schema_to_ts(item, indent) for item in schema["anyOf"] if isinstance(item, dict)],
            " | ",
        )

    if "oneOf" in schema and isinstance(schema["oneOf"], list):
        return _join_unique(
            [_schema_to_ts(item, indent) for item in schema["oneOf"] if isinstance(item, dict)],
            " | ",
        )

    if "allOf" in schema and isinstance(schema["allOf"], list):
        return _join_unique(
            [_schema_to_ts(item, indent) for item in schema["allOf"] if isinstance(item, dict)],
            " & ",
        )

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        return _join_unique(
            [_schema_to_ts({**schema, "type": item}, indent) for item in schema_type],
            " | ",
        )

    if schema_type == "string":
        return "string"
    if schema_type in {"integer", "number"}:
        return "number"
    if schema_type == "boolean":
        return "boolean"
    if schema_type == "null":
        return "null"

    if schema_type == "array":
        prefix_items = schema.get("prefixItems")
        if isinstance(prefix_items, list):
            rendered = ", ".join(
                _schema_to_ts(item, indent) if isinstance(item, dict) else "unknown"
                for item in prefix_items
            )
            return f"[{rendered}]"
        items = schema.get("items")
        if isinstance(items, dict):
            elem_ts = _schema_to_ts(items, indent)
            if any(tok in elem_ts for tok in (" | ", " & ", "\n")) or elem_ts.startswith("{"):
                return f"Array<{elem_ts}>"
            return f"{elem_ts}[]"
        return "unknown[]"

    if schema_type == "object" or "properties" in schema or "additionalProperties" in schema:
        properties = schema.get("properties")
        additional = schema.get("additionalProperties")
        if isinstance(properties, dict) and properties:
            required = set(schema.get("required", ()))
            pad = " " * indent
            child_pad = " " * (indent + 2)
            lines = ["{"]
            for prop_name, prop_schema in properties.items():
                opt = "" if prop_name in required else "?"
                prop_ts = (
                    _schema_to_ts(prop_schema, indent + 2)
                    if isinstance(prop_schema, dict)
                    else "unknown"
                )
                lines.append(f"{child_pad}{_ts_prop_name(prop_name)}{opt}: {prop_ts};")
            lines.append(f"{pad}}}")
            return "\n".join(lines)
        if additional is False:
            return "Record<string, never>"
        if isinstance(additional, dict):
            return f"Record<string, {_schema_to_ts(additional, indent)}>"
        return "Record<string, unknown>"

    return "unknown"


def _as_str_enum(value: Any) -> list[str] | None:
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        return list(value)
    return None


def _extract_string_enum(prop_schema: dict[str, Any]) -> list[str] | None:
    if (direct := _as_str_enum(prop_schema.get("enum"))) is not None:
        return direct

    items = prop_schema.get("items")
    if isinstance(items, dict) and (item_enum := _as_str_enum(items.get("enum"))) is not None:
        return item_enum

    for union_key in ("anyOf", "oneOf"):
        variants = prop_schema.get(union_key)
        if not isinstance(variants, list):
            continue
        non_null = [v for v in variants if isinstance(v, dict) and v.get("type") != "null"]
        if len(non_null) == 1:
            candidate = non_null[0]
            if (sub_enum := _as_str_enum(candidate.get("enum"))) is not None:
                return sub_enum
            const_val = candidate.get("const")
            if candidate.get("type") == "string" and isinstance(const_val, str):
                return [const_val]

    return None


def _collect_schema_enums(schemas: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    collected: dict[str, dict[str, list[str]]] = {}
    for schema_name in sorted(schemas):
        schema = schemas[schema_name]
        if not isinstance(schema, dict):
            continue
        props = schema.get("properties")
        if not isinstance(props, dict):
            continue
        schema_enums: dict[str, list[str]] = {}
        for prop_name, prop_schema in props.items():
            if not isinstance(prop_schema, dict):
                continue
            values = _extract_string_enum(prop_schema)
            if values is not None:
                schema_enums[prop_name] = values
        if schema_enums:
            collected[schema_name] = schema_enums
    return collected


def render_typescript_types(spec: dict[str, Any] | None = None) -> str:
    """Render TypeScript interfaces and enum constants from an OpenAPI 3.1 schema."""
    resolved = load_openapi_spec() if spec is None else spec
    schemas = resolved.get("components", {}).get("schemas", {})
    if not isinstance(schemas, dict):
        raise TypeError("OpenAPI specification missing components.schemas object.")

    lines = [
        "// AUTO-GENERATED by scripts/sync_openapi_types.py from services/graph-api/app/main.py.",
        (
            "// Do not edit manually. Run `python scripts/sync_openapi_types.py` "
            "after Pydantic schema changes."
        ),
        "",
        "export interface components {",
        "  schemas: {",
    ]
    for schema_name in sorted(schemas):
        schema_def = schemas[schema_name]
        rendered = _schema_to_ts(schema_def, 4) if isinstance(schema_def, dict) else "unknown"
        lines.append(f"    {_ts_prop_name(schema_name)}: {rendered};")
    lines.extend([
        "  };",
        "}",
        "",
        "export type GraphApiSchemas = components['schemas'];",
        "export type GraphApiSchema<K extends keyof GraphApiSchemas> = GraphApiSchemas[K];",
        "",
        "export const GRAPH_API_ENUMS = {",
    ])

    enums = _collect_schema_enums(schemas)
    for schema_name, prop_enums in enums.items():
        lines.append(f"  {_ts_prop_name(schema_name)}: {{")
        for prop_name, values in prop_enums.items():
            rendered_values = ", ".join(_ts_string_literal(v) for v in values)
            lines.append(f"    {_ts_prop_name(prop_name)}: [{rendered_values}],")
        lines.append("  },")
    lines.extend([
        "} as const;",
        "",
    ])
    return "\n".join(lines)


def sync_files(check_only: bool = False) -> int:
    """Write or verify `openapi.json` and `lib/generated/graph-api-types.ts`."""
    spec = load_openapi_spec()
    expected: dict[Path, str] = {
        OPENAPI_OUTPUT_PATH: render_openapi_json(spec),
        TS_OUTPUT_PATH: render_typescript_types(spec),
    }

    if check_only:
        stale: list[str] = []
        for path, content in expected.items():
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                stale.append(path.relative_to(REPO_ROOT).as_posix())
        if stale:
            print(
                "Out-of-sync generated OpenAPI artifacts: "
                + ", ".join(stale)
                + ". Run `python scripts/sync_openapi_types.py`.",
                file=sys.stderr,
            )
            return 1
        print("OpenAPI JSON and generated TypeScript types are up to date.")
        return 0

    for path, content in expected.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"Wrote {path.relative_to(REPO_ROOT).as_posix()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync FastAPI OpenAPI schema and TS types.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify committed openapi.json and graph-api-types.ts match app.main:app.",
    )
    args = parser.parse_args(argv)
    return sync_files(check_only=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
