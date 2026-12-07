"""Controlled Neo4j .tex ingestion and local/hybrid semantic search bridge for MCP.

Enforces fail-closed feature flags, strict workspace tenant isolation via
``workspace_group_id(workspace_id)``, immutable exact-evidence provenance, and
zero-LLM-spend local mathematical TF-IDF / structural-signature search.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import os
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from neo4j import AsyncGraphDatabase

from app.context_disambiguator import _UNICODE_GREEK
from app.enrichment import EnrichmentNeedsReconciliation
from app.episodes import workspace_group_id
from app.evidence import build_evidence_graph
from app.evidence_store import Neo4jEvidenceStore
from app.graph_store import GraphitiResearchStore
from app.models import ExtractedPaper
from app.search import SemanticSearchProvider
from app.tex_extractor import extract_tex

logger = logging.getLogger(__name__)

MAX_TEX_BYTES = 512 * 1024
MAX_EPISODE_TEXT_CHARS = 65_536
MAX_CHAR_NGRAMS_PER_DOC = 2_000
_RRF_K = 60
_DISABLED_NEO4J_URIS = frozenset({"", "none", "offline", "disabled", "false"})

_GREEK_NAMES = frozenset(name.lower() for name in _UNICODE_GREEK.values()) | frozenset(
    {"varepsilon", "vartheta", "varpi", "varrho", "varsigma", "varphi"}
)
_IGNORED_COMMAND_TOKENS = frozenset(
    {
        "left",
        "right",
        "big",
        "Big",
        "bigg",
        "Bigg",
        "bigl",
        "bigr",
        "quad",
        "qquad",
        "limits",
        "nolimits",
        "displaystyle",
        "textstyle",
        "operatorname",
        "mathrm",
        "text",
    }
)
_ENGLISH_FILLER_TOKENS = frozenset(
    {"the", "and", "that", "this", "from", "with", "into", "onto", "are", "was", "were"}
)
_IGNORED_PAYLOAD_KEYS = frozenset(
    {
        "uuid",
        "episode_uuid",
        "episode_uuids",
        "source_sha256",
        "source_url",
        "extraction_method",
        "anchor_is_source",
        "schema_version",
        "created_at",
        "valid_at",
        "version_published_at",
        "paper_version",
        "order",
        "parent_section_id",
        "equation_ids",
        "presentation_mathml",
        "content_mathml",
        "confidence",
    }
)

_UNICODE_MATH_REPLACEMENTS = {
    "†": r"^\dagger ",
    "∑": r"\sum ",
    "∏": r"\prod ",
    "∫": r"\int ",
    "√": r"\sqrt ",
    "≤": r"\leq ",
    "≥": r"\geq ",
    "≠": r"\neq ",
    "≈": r"\approx ",
    "∈": r"\in ",
    "∂": r"\partial ",
    "∇": r"\nabla ",
    "∞": r"\infty ",
}

_OP_CMD_RE = re.compile(r"\\(?:operatorname\*?|mathrm)\s*\{([A-Za-z0-9_\\,\s]+)\}")
_CMD_RE = re.compile(r"\\([A-Za-z]+)")
_SUBSCRIPT_RE = re.compile(
    r"(\\[A-Za-z]+|[A-Za-z0-9][A-Za-z0-9]*)\s*_\s*(?:\{([^{}]{1,32})\}|(\\[A-Za-z]+|[A-Za-z0-9]))"
)
_SUPERSCRIPT_RE = re.compile(
    r"(\\[A-Za-z]+|[A-Za-z0-9][A-Za-z0-9]*)"
    r"(?:\s*_\s*(?:\{[^{}]{1,32}\}|\\[A-Za-z]+|[A-Za-z0-9]))?\s*\^\s*"
    r"(?:\{([^{}]{1,32})\}|(\\[A-Za-z]+|[A-Za-z0-9]))"
)
_DAGGER_RE = re.compile(r"\^\s*(?:\{\s*\\dagger\s*\}|\\dagger)|\\dagger\b")
_TRANSPOSE_RE = re.compile(r"\^\s*(?:\{\s*(?:T|\\top)\s*\}|T(?![A-Za-z0-9])|\\top\b)")
_INVERSE_RE = re.compile(r"\^\s*(?:\{\s*-1\s*\}|-1\b)")
_TR_CALL_RE = re.compile(r"\b[Tt]r\s*\(")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_NUMBER_RE = re.compile(r"(?<![A-Za-z])\d+(?:\.\d+)?")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_EPISODE_EVIDENCE_QUERY = """
MATCH (node:Evidence)-[:EXTRACTED_IN]->(episode:Episodic)
WHERE node.group_id = $group
  AND episode.group_id = $group
RETURN episode.uuid AS episode_uuid,
       episode.name AS episode_name,
       episode.content AS episode_content,
       collect({
           uuid: node.uuid,
           kind: node.kind,
           logical_id: node.logical_id,
           payload: node.payload
       }) AS evidence_items
ORDER BY episode_uuid ASC
LIMIT $limit
"""


class SemanticSearchUnavailableError(RuntimeError):
    """Raised when no semantic search provider is enabled or available."""


def _env_flag(name: str) -> bool:
    return os.getenv(name, "false").strip().lower() == "true"


def _error_dict(
    code: str,
    message: str,
    *,
    hint: str | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "status": "error",
        "error_code": code,
        "message": message,
    }
    if hint:
        payload["hint"] = hint
    return payload


def _resolve_neo4j_connection() -> tuple[dict[str, str] | None, list[str]]:
    uri = os.getenv("NEO4J_URI", "").strip()
    if uri.lower() in _DISABLED_NEO4J_URIS:
        uri = ""
    user = os.getenv("NEO4J_USER", "").strip()
    password = os.getenv("NEO4J_PASSWORD", "").strip()
    database = os.getenv("NEO4J_DATABASE", "").strip() or "neo4j"
    pairs = (
        ("NEO4J_URI", uri),
        ("NEO4J_USER", user),
        ("NEO4J_PASSWORD", password),
    )
    missing = [key for key, value in pairs if not value]
    if missing:
        return None, missing
    return {"uri": uri, "user": user, "password": password, "database": database}, []


def resolve_neo4j_mcp_config() -> tuple[dict[str, str] | None, list[str]]:
    """Resolve required Neo4j + workspace MCP configuration fail-closed."""
    conn, missing = _resolve_neo4j_connection()
    workspace_id = os.getenv("FGL_MCP_WORKSPACE_ID", "").strip()
    if not workspace_id:
        missing.append("FGL_MCP_WORKSPACE_ID")
    if conn is None or not workspace_id:
        return None, missing
    return {**conn, "workspace_id": workspace_id}, []


def _semantic_enrichment_gate() -> tuple[bool, str | None]:
    if not _env_flag("FGL_ENABLE_SEMANTIC_ENRICHMENT"):
        return False, "FGL_ENABLE_SEMANTIC_ENRICHMENT is not 'true'"
    if os.getenv("APP_ENV", "production").strip() != "development":
        return False, "APP_ENV is not 'development' (production_budget_gate_open)"
    if not os.getenv("OPENAI_API_KEY", "").strip():
        return False, "OPENAI_API_KEY is missing"
    return True, None


async def _maybe_run_semantic_enrichment(
    *,
    run_semantic_enrichment: bool,
    config: dict[str, str],
    paper: ExtractedPaper,
    import_uuid: str,
    receipt_store: Any,
) -> tuple[str, str | None, dict[str, object] | None]:
    if not run_semantic_enrichment:
        return "skipped", "not_requested", None
    allowed, reason = _semantic_enrichment_gate()
    if not allowed:
        return "skipped", reason, None

    semantic_store: GraphitiResearchStore | None = None
    try:
        semantic_store = GraphitiResearchStore.connect(
            config["uri"],
            config["user"],
            config["password"],
        )
        await semantic_store.initialize()
        results = await semantic_store.ingest_paper_version(
            workspace_id=config["workspace_id"],
            paper=paper,
            receipts=receipt_store,
        )
    except EnrichmentNeedsReconciliation as exc:
        err = {
            **_error_dict(
                "SEMANTIC_ENRICHMENT_RECONCILIATION_REQUIRED",
                f"Semantic enrichment requires operator reconciliation: {exc}",
            ),
            "paper_id": paper.paper_id,
            "source_sha256": paper.source_sha256,
            "import_uuid": import_uuid,
            "semantic_enrichment": "failed",
        }
        return "failed", "needs_reconciliation", err
    except Exception as exc:
        err = {
            **_error_dict(
                "SEMANTIC_ENRICHMENT_FAILED",
                f"Semantic enrichment failed ({type(exc).__name__}): {exc}",
            ),
            "paper_id": paper.paper_id,
            "source_sha256": paper.source_sha256,
            "import_uuid": import_uuid,
            "semantic_enrichment": "failed",
        }
        return "failed", type(exc).__name__, err
    finally:
        if semantic_store is not None:
            await semantic_store.close()

    replayed = bool(results) and all(
        isinstance(item, dict) and item.get("status") == "replayed" for item in results
    )
    return ("replayed" if replayed else "completed"), None, None


async def ingest_tex_for_mcp(
    tex_source: str,
    *,
    title: str | None = None,
    filename: str | None = None,
    allow_write: bool | None = None,
    run_semantic_enrichment: bool = False,
) -> dict[str, object]:
    """Fail-closed controlled .tex exact-evidence ingestion into Neo4j for MCP."""
    write_enabled = (
        allow_write if allow_write is not None else _env_flag("FGL_MCP_ENABLE_EVIDENCE_WRITE")
    )
    if not write_enabled:
        return _error_dict(
            "EVIDENCE_WRITE_DISABLED",
            "MCP Neo4j evidence ingestion is disabled; write permission is required.",
            hint=(
                "Set FGL_MCP_ENABLE_EVIDENCE_WRITE=true together with NEO4J_URI, "
                "NEO4J_USER, NEO4J_PASSWORD, and FGL_MCP_WORKSPACE_ID."
            ),
        )

    config, missing = resolve_neo4j_mcp_config()
    if config is None:
        return _error_dict(
            "EVIDENCE_STORE_NOT_CONFIGURED",
            f"Neo4j evidence store is unavailable; missing env: {', '.join(missing)}.",
            hint=(
                "Set NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, and FGL_MCP_WORKSPACE_ID "
                "(workspace tenant boundary) to enable workspace evidence ingestion."
            ),
        )

    workspace_id = config["workspace_id"]
    try:
        workspace_group_id(workspace_id)
    except ValueError as exc:
        return _error_dict("INVALID_WORKSPACE_ID", str(exc))

    if not isinstance(tex_source, str):
        return _error_dict("INVALID_TEX_SOURCE", "tex_source must be a string.")
    try:
        raw_bytes = tex_source.encode("utf-8")
    except UnicodeEncodeError as exc:
        return _error_dict("INVALID_TEX_SOURCE", f"tex_source is not valid UTF-8: {exc}")
    if len(raw_bytes) > MAX_TEX_BYTES:
        return _error_dict(
            "TEX_TOO_LARGE",
            f"LaTeX source exceeds maximum size of {MAX_TEX_BYTES} UTF-8 bytes (512 KiB).",
            hint="Split the LaTeX document or remove unused comments/preamble.",
        )

    try:
        paper = extract_tex(tex_source, title=title, filename=filename)
        graph = build_evidence_graph(paper, workspace_id=workspace_id)
    except ValueError as exc:
        return _error_dict("TEX_EXTRACTION_FAILED", str(exc))

    store: Neo4jEvidenceStore | None = None
    try:
        store = Neo4jEvidenceStore.connect(
            config["uri"],
            config["user"],
            config["password"],
            database=config["database"],
        )
        init_fn = getattr(store, "initialize", None)
        if callable(init_fn):
            maybe_coro = init_fn()
            if inspect.isawaitable(maybe_coro):
                await maybe_coro
        receipt = await store.ingest(graph)
        semantic_status, semantic_reason, semantic_error = await _maybe_run_semantic_enrichment(
            run_semantic_enrichment=run_semantic_enrichment,
            config=config,
            paper=paper,
            import_uuid=receipt.import_uuid,
            receipt_store=store,
        )
    except ValueError as exc:
        return _error_dict("EVIDENCE_INGEST_CONFLICT", str(exc))
    except Exception as exc:
        return _error_dict(
            "EVIDENCE_STORE_UNAVAILABLE",
            f"Neo4j evidence ingestion failed ({type(exc).__name__}): {exc}",
            hint="Verify Neo4j is reachable and FGL_MCP_WORKSPACE_ID is valid.",
        )
    finally:
        if store is not None:
            await store.close()

    if semantic_error is not None:
        return semantic_error

    return {
        "status": "ok",
        "workspace_id": workspace_id,
        "group_id": graph.group_id,
        "paper_id": paper.paper_id,
        "version": paper.version,
        "title": paper.title,
        "source_sha256": paper.source_sha256,
        "source_url": paper.source_url,
        "equation_count": len(paper.equations),
        "section_count": len(paper.sections),
        "import_uuid": receipt.import_uuid,
        "node_count": receipt.node_count,
        "edge_count": receipt.edge_count,
        "episode_count": receipt.episode_count,
        "replayed": receipt.replayed,
        "metadata_warnings": list(paper.metadata_warnings),
        "anchors": [eq.anchor for eq in paper.equations],
        "semantic_enrichment": semantic_status,
        "semantic_enrichment_reason": semantic_reason,
    }


def _clean_math_fragment(value: str) -> str:
    return re.sub(r"[\s{}\\]+", "", value).lower()


def _normalize_text_for_math(text: str) -> tuple[str, list[str]]:
    extra_greek: list[str] = []
    out: list[str] = []
    for ch in text:
        if ch in _UNICODE_GREEK:
            greek = _UNICODE_GREEK[ch].lower()
            extra_greek.append(greek)
            out.append(f" \\{greek} ")
        elif ch in _UNICODE_MATH_REPLACEMENTS:
            out.append(f" {_UNICODE_MATH_REPLACEMENTS[ch]} ")
        else:
            out.append(ch)
    return "".join(out), extra_greek


def _add_feature(
    counts: Counter[str],
    weights: dict[str, float],
    feature: str,
    weight: float,
) -> None:
    counts[feature] += 1
    existing = weights.get(feature)
    if existing is None or weight > existing:
        weights[feature] = weight


def _extract_math_features(text: str) -> tuple[Counter[str], dict[str, float]]:
    """Extract deterministic NL tokens, LaTeX math signatures, and bounded char n-grams."""
    normalized, unicode_greeks = _normalize_text_for_math(text)
    counts: Counter[str] = Counter()
    weights: dict[str, float] = {}
    ngram_sources: list[str] = []

    for greek in unicode_greeks:
        _add_feature(counts, weights, f"greek:{greek}", 1.4)
        _add_feature(counts, weights, greek, 1.2)

    for match in _OP_CMD_RE.finditer(normalized):
        op = re.sub(r"[^A-Za-z0-9_]", "", match.group(1)).lower()
        if not op:
            continue
        _add_feature(counts, weights, f"op:{op}", 1.4)
        _add_feature(counts, weights, op, 1.2)
        ngram_sources.append(op)
        if op == "tr":
            _add_feature(counts, weights, "trace", 1.2)
            _add_feature(counts, weights, "sig:trace", 1.4)

    if _DAGGER_RE.search(normalized):
        for feat in ("sig:dagger", "sig:adjoint", "dagger", "adjoint"):
            _add_feature(counts, weights, feat, 1.4)
    if _TRANSPOSE_RE.search(normalized):
        _add_feature(counts, weights, "sig:transpose", 1.3)
        _add_feature(counts, weights, "transpose", 1.2)
    if _INVERSE_RE.search(normalized):
        _add_feature(counts, weights, "sig:inverse", 1.2)
    if _TR_CALL_RE.search(normalized):
        _add_feature(counts, weights, "op:tr", 1.4)
        _add_feature(counts, weights, "sig:trace", 1.4)
        _add_feature(counts, weights, "trace", 1.2)

    for match in _CMD_RE.finditer(normalized):
        cmd = match.group(1)
        if cmd in _IGNORED_COMMAND_TOKENS:
            continue
        cmd_lower = cmd.lower()
        ngram_sources.append(cmd_lower)
        if cmd_lower in _GREEK_NAMES:
            _add_feature(counts, weights, f"greek:{cmd_lower}", 1.4)
            _add_feature(counts, weights, cmd_lower, 1.2)
        elif cmd_lower in {"frac", "dfrac", "tfrac", "cfrac"}:
            _add_feature(counts, weights, "sig:frac", 1.4)
            _add_feature(counts, weights, "sig:ratio", 1.1)
            _add_feature(counts, weights, "frac", 1.1)
        elif cmd_lower in {"sum", "prod", "sqrt", "int", "iint", "iiint", "oint"}:
            sig = "int" if cmd_lower in {"int", "iint", "iiint", "oint"} else cmd_lower
            _add_feature(counts, weights, f"sig:{sig}", 1.4)
            _add_feature(counts, weights, sig, 1.1)
        elif cmd_lower == "tr":
            _add_feature(counts, weights, "op:tr", 1.4)
            _add_feature(counts, weights, "sig:trace", 1.4)
            _add_feature(counts, weights, "trace", 1.2)
        else:
            _add_feature(counts, weights, f"tex:{cmd_lower}", 1.2)
            _add_feature(counts, weights, cmd_lower, 1.0)

    if "/" in normalized:
        _add_feature(counts, weights, "sig:ratio", 1.1)

    for match in _SUBSCRIPT_RE.finditer(normalized):
        base = _clean_math_fragment(match.group(1))
        sub = _clean_math_fragment(match.group(2) or match.group(3) or "")
        if base and sub:
            _add_feature(counts, weights, f"sub:{base}_{sub}", 1.4)
            _add_feature(counts, weights, f"sub:_{sub}", 1.1)
            ngram_sources.append(f"{base}_{sub}")

    for match in _SUPERSCRIPT_RE.finditer(normalized):
        base = _clean_math_fragment(match.group(1))
        sup = _clean_math_fragment(match.group(2) or match.group(3) or "")
        if base and sup:
            _add_feature(counts, weights, f"sup:{base}^{sup}", 1.4)
            ngram_sources.append(f"{base}^{sup}")

    for match in _NUMBER_RE.finditer(normalized):
        num = match.group(0)
        _add_feature(counts, weights, f"num:{num}", 1.2)
        _add_feature(counts, weights, num, 1.0)

    for match in _WORD_RE.finditer(normalized):
        raw = match.group(0)
        low = raw.lower()
        if low in _ENGLISH_FILLER_TOKENS:
            continue
        _add_feature(counts, weights, low, 1.0)
        ngram_sources.append(low)
        if low == "trace":
            _add_feature(counts, weights, "sig:trace", 1.3)
            _add_feature(counts, weights, "op:tr", 1.1)
        elif low == "adjoint":
            _add_feature(counts, weights, "sig:adjoint", 1.3)
        elif low in _GREEK_NAMES:
            _add_feature(counts, weights, f"greek:{low}", 1.3)

        split_parts = [
            part.lower()
            for segment in raw.split("_")
            for part in _CAMEL_BOUNDARY_RE.split(segment)
            if part
        ]
        if len(split_parts) > 1:
            for part in split_parts:
                if part not in _ENGLISH_FILLER_TOKENS:
                    _add_feature(counts, weights, part, 0.9)
                    if len(part) >= 3:
                        ngram_sources.append(part)

    ngrams_emitted = 0
    for token in ngram_sources:
        if len(token) < 3:
            continue
        for size in (3, 4):
            if len(token) < size:
                continue
            for idx in range(len(token) - size + 1):
                if ngrams_emitted >= MAX_CHAR_NGRAMS_PER_DOC:
                    return counts, weights
                _add_feature(counts, weights, f"ng:{token[idx : idx + size]}", 0.35)
                ngrams_emitted += 1

    return counts, weights


def _flatten_payload_text(value: Any, chunks: list[str], budget: list[int]) -> None:
    if budget[0] <= 0 or value is None:
        return
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return
        if stripped[0] in "{[":
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, (dict, list)):
                _flatten_payload_text(parsed, chunks, budget)
                return
        piece = stripped[: budget[0]]
        chunks.append(piece)
        budget[0] -= len(piece) + 1
        return
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        piece = str(value)
        chunks.append(piece)
        budget[0] -= len(piece) + 1
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key) in _IGNORED_PAYLOAD_KEYS:
                continue
            _flatten_payload_text(item, chunks, budget)
            if budget[0] <= 0:
                return
        return
    if isinstance(value, (bytes, bytearray)):
        return
    if isinstance(value, Sequence):
        for item in value:
            _flatten_payload_text(item, chunks, budget)
            if budget[0] <= 0:
                return


def _extract_episode_texts(records: Sequence[Any]) -> dict[str, str]:
    buckets: dict[str, list[str]] = {}
    budgets: dict[str, list[int]] = {}
    for row in records:
        data = dict(row) if not isinstance(row, Mapping) else row
        episode_uuid = data.get("episode_uuid") or data.get("uuid")
        if not isinstance(episode_uuid, str) or not episode_uuid.strip():
            continue
        chunks = buckets.setdefault(episode_uuid, [])
        budget = budgets.setdefault(episode_uuid, [MAX_EPISODE_TEXT_CHARS])
        for field in ("episode_name", "episode_content", "content", "payload", "latex", "text"):
            if field in data:
                _flatten_payload_text(data[field], chunks, budget)
        evidence_items = data.get("evidence_items")
        if isinstance(evidence_items, Sequence) and not isinstance(
            evidence_items, (str, bytes)
        ):
            for item in evidence_items:
                if isinstance(item, Mapping):
                    for sub_field in ("logical_id", "payload", "latex", "text"):
                        if sub_field in item:
                            _flatten_payload_text(item[sub_field], chunks, budget)
    return {uuid: " ".join(parts) for uuid, parts in buckets.items() if parts}


def _cosine_tfidf_rank(query: str, episode_texts: Mapping[str, str], limit: int) -> list[str]:
    if limit <= 0 or not episode_texts:
        return []
    q_counts, q_weights = _extract_math_features(query)
    if not q_counts:
        return []

    doc_features: dict[str, tuple[Counter[str], dict[str, float]]] = {}
    df: Counter[str] = Counter()
    for episode_uuid, doc_text in episode_texts.items():
        d_counts, d_weights = _extract_math_features(doc_text)
        if not d_counts:
            continue
        doc_features[episode_uuid] = (d_counts, d_weights)
        for feat in d_counts:
            df[feat] += 1

    n_docs = len(doc_features)
    if n_docs == 0:
        return []

    def idf(feat: str) -> float:
        return math.log((n_docs + 1.0) / (df.get(feat, 0) + 1.0)) + 1.0

    q_vec = {
        feat: (1.0 + math.log(count)) * q_weights[feat] * idf(feat)
        for feat, count in q_counts.items()
    }
    q_norm = math.sqrt(sum(val * val for val in q_vec.values()))
    if q_norm <= 0.0:
        return []

    scored: list[tuple[float, str]] = []
    for episode_uuid, (d_counts, d_weights) in doc_features.items():
        dot = 0.0
        for feat, q_val in q_vec.items():
            d_count = d_counts.get(feat)
            if d_count:
                d_val = (1.0 + math.log(d_count)) * d_weights[feat] * idf(feat)
                dot += q_val * d_val
        if dot <= 0.0:
            continue
        d_norm_sq = sum(
            ((1.0 + math.log(count)) * d_weights[feat] * idf(feat)) ** 2
            for feat, count in d_counts.items()
        )
        if d_norm_sq <= 0.0:
            continue
        scored.append((dot / (q_norm * math.sqrt(d_norm_sq)), episode_uuid))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [episode_uuid for _, episode_uuid in scored[:limit]]


class LocalMathSemanticProvider:
    """Zero-LLM workspace-scoped math/NL semantic episode ranker over Neo4j Evidence."""

    def __init__(
        self,
        driver_or_store: Any,
        *,
        database: str = "neo4j",
        max_candidates: int = 2_000,
    ) -> None:
        if hasattr(driver_or_store, "driver"):
            self._driver = driver_or_store.driver
            self._database = getattr(driver_or_store, "database", database)
        else:
            self._driver = driver_or_store
            self._database = database
        self._owns_driver = False
        self._max_candidates = max(1, min(int(max_candidates), 5_000))

    @classmethod
    def connect(
        cls,
        uri: str,
        user: str,
        password: str,
        *,
        database: str = "neo4j",
    ) -> LocalMathSemanticProvider:
        provider = cls(
            AsyncGraphDatabase.driver(uri, auth=(user, password)),
            database=database,
        )
        provider._owns_driver = True
        return provider

    async def close(self) -> None:
        if self._owns_driver and self._driver is not None:
            await self._driver.close()

    async def search_episode_uuids(
        self,
        query: str,
        group_id: str,
        limit: int,
    ) -> list[str]:
        if not isinstance(group_id, str) or not group_id.strip():
            raise ValueError("A nonempty workspace group_id is required.")
        if limit <= 0 or not query or not query.strip():
            return []

        query_limit = max(self._max_candidates, limit)
        raw_result = await self._driver.execute_query(
            _EPISODE_EVIDENCE_QUERY,
            group=group_id,
            limit=query_limit,
            database_=self._database,
        )
        if (
            isinstance(raw_result, tuple)
            and len(raw_result) == 3
            and isinstance(raw_result[0], (list, tuple))
        ):
            records = raw_result[0]
        else:
            records = raw_result

        episode_texts = _extract_episode_texts(records)
        return _cosine_tfidf_rank(query, episode_texts, limit)


class HybridSemanticSearchMux:
    """Combine Graphiti semantic search and LocalMathSemanticProvider fail-closed."""

    def __init__(
        self,
        *,
        graphiti_store: SemanticSearchProvider | None = None,
        local_provider: SemanticSearchProvider | None = None,
        driver_or_store: Any = None,
        enable_graphiti: bool | None = None,
        enable_local: bool | None = None,
        database: str = "neo4j",
    ) -> None:
        self._owned_closables: list[Any] = []
        self._graphiti_store = self._resolve_graphiti(graphiti_store, enable_graphiti)
        self._local_provider = self._resolve_local(
            local_provider,
            driver_or_store,
            enable_local,
            database=database,
        )

    def _resolve_graphiti(
        self,
        graphiti_store: SemanticSearchProvider | None,
        enable_graphiti: bool | None,
    ) -> SemanticSearchProvider | None:
        if enable_graphiti is False:
            return None
        if graphiti_store is not None:
            return graphiti_store
        allowed, _ = _semantic_enrichment_gate()
        if not allowed:
            return None
        conn, _ = _resolve_neo4j_connection()
        if conn is None:
            return None
        try:
            store = GraphitiResearchStore.connect(
                conn["uri"],
                conn["user"],
                conn["password"],
            )
        except Exception as exc:
            logger.warning("Graphiti semantic search unavailable (%s).", type(exc).__name__)
            return None
        self._owned_closables.append(store)
        return store

    def _resolve_local(
        self,
        local_provider: SemanticSearchProvider | None,
        driver_or_store: Any,
        enable_local: bool | None,
        *,
        database: str,
    ) -> SemanticSearchProvider | None:
        if enable_local is False:
            return None
        if local_provider is not None:
            return local_provider
        local_flag = enable_local if enable_local is not None else _env_flag(
            "FGL_MCP_ENABLE_SEMANTIC_SEARCH"
        )
        if not local_flag:
            return None
        if driver_or_store is not None:
            return LocalMathSemanticProvider(driver_or_store, database=database)
        conn, _ = _resolve_neo4j_connection()
        if conn is None:
            return None
        provider = LocalMathSemanticProvider.connect(
            conn["uri"],
            conn["user"],
            conn["password"],
            database=conn["database"],
        )
        self._owned_closables.append(provider)
        return provider

    @property
    def semantic_available(self) -> bool:
        return self._graphiti_store is not None or self._local_provider is not None

    @property
    def enabled(self) -> bool:
        return self.semantic_available

    def as_provider(self) -> SemanticSearchProvider | None:
        """Return ``self`` when at least one backend is enabled, else ``None``."""
        return self if self.semantic_available else None

    async def close(self) -> None:
        for closable in self._owned_closables:
            await closable.close()

    async def search_episode_uuids(
        self,
        query: str,
        group_id: str,
        limit: int,
    ) -> list[str]:
        if not isinstance(group_id, str) or not group_id.strip():
            raise ValueError("A nonempty workspace group_id is required.")
        providers: list[SemanticSearchProvider] = [
            provider
            for provider in (self._graphiti_store, self._local_provider)
            if provider is not None
        ]
        if not providers:
            raise SemanticSearchUnavailableError("No semantic search provider is enabled.")
        if limit <= 0 or not query or not query.strip():
            return []

        outcomes = await asyncio.gather(
            *(provider.search_episode_uuids(query, group_id, limit) for provider in providers),
            return_exceptions=True,
        )

        ranked_lists: list[list[str]] = []
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                if not isinstance(outcome, Exception):
                    raise outcome
                logger.warning("Semantic sub-provider failed (%s).", type(outcome).__name__)
                continue
            ranked_lists.append(list(dict.fromkeys(outcome)))

        if not ranked_lists:
            raise SemanticSearchUnavailableError("All enabled semantic search providers failed.")
        if len(ranked_lists) == 1:
            return ranked_lists[0][:limit]

        scores: dict[str, float] = {}
        min_rank: dict[str, int] = {}
        first_seen: dict[str, int] = {}
        order_counter = 0
        for uuids in ranked_lists:
            for rank, uuid in enumerate(uuids, 1):
                scores[uuid] = scores.get(uuid, 0.0) + (1.0 / (_RRF_K + rank))
                if uuid not in min_rank or rank < min_rank[uuid]:
                    min_rank[uuid] = rank
                if uuid not in first_seen:
                    first_seen[uuid] = order_counter
                    order_counter += 1

        ordered = sorted(
            scores,
            key=lambda uuid: (-scores[uuid], min_rank[uuid], first_seen[uuid]),
        )
        return ordered[:limit]
