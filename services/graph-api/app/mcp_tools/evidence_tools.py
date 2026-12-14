"""MCP resources and workspace evidence ingestion/search tool registrations."""
from __future__ import annotations

import hashlib
import json
import os
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from app.mcp_evidence_bridge import (
    HybridSemanticSearchMux,
    ingest_tex_for_mcp,
    resolve_neo4j_mcp_config,
)
from app.mcp_tools.config import (
    _READ_ONLY_DB,
    ResponseFormat,
    _contract_presets_catalog,
    _epistemic_boundaries_policy,
    _error_payload,
    _format_output,
)
from app.models import EvidenceSearchRequest
from app.search import EvidenceSearchService, SearchCursorCodec


def register_evidence_tools(
    server: FastMCP,
    *,
    allow_evidence_write: bool,
    enable_local_semantic_search: bool,
) -> None:
    """Register read-only MCP policy/schema resources and Neo4j evidence tools."""
    @server.resource(
        "fgl://policy/epistemic-boundaries",
        name="epistemic_boundaries",
        title="FormulaGraph Lab Epistemic Boundaries Policy",
        description=(
            "Immutable evidence rules, fail-closed execution policy, and Lean 4 five-bin "
            "audit guarantees enforced by fgl-mcp."
        ),
        mime_type="application/json",
    )
    def read_epistemic_policy() -> str:
        return json.dumps(_epistemic_boundaries_policy(), indent=2, ensure_ascii=False)

    @server.resource(
        "fgl://schema/contract-presets",
        name="contract_presets",
        title="Symbol Contract Schema & Presets",
        description=(
            "Supported categories, domains, constraint syntax, and ready-to-use contract "
            "presets for fgl_check_compatibility, fgl_verify_derivation, and Lean 4 tools."
        ),
        mime_type="application/json",
    )
    def read_contract_presets() -> str:
        return json.dumps(_contract_presets_catalog(), indent=2, ensure_ascii=False)


    @server.tool(
        name="fgl_ingest_tex",
        title="Controlled Workspace-Scoped .tex Ingestion into Neo4j",
        description=(
            "Ingest extracted sections and equations from a LaTeX source into Neo4j scoped "
            "strictly to FGL_MCP_WORKSPACE_ID, preserving immutable source_sha256 provenance. "
            "Fail-closed unless FGL_MCP_ENABLE_EVIDENCE_WRITE=true (or --allow-evidence-write) "
            "and Neo4j connection environment variables are configured."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        ),
    )
    async def fgl_ingest_tex(
        tex_source: Annotated[
            str,
            Field(min_length=1, max_length=524_288, description="Raw LaTeX source (max 512 KiB)."),
        ],
        title: Annotated[
            str | None,
            Field(default=None, max_length=300, description="Optional paper title override."),
        ] = None,
        filename: Annotated[
            str | None,
            Field(default=None, max_length=200, description="Optional source .tex filename."),
        ] = None,
        run_semantic_enrichment: Annotated[
            bool,
            Field(
                default=False,
                description=(
                    "When True and FGL_ENABLE_SEMANTIC_ENRICHMENT=true + development + "
                    "OPENAI_API_KEY, also populate Graphiti semantic episodes."
                ),
            ),
        ] = False,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        result = await ingest_tex_for_mcp(
            tex_source,
            title=title,
            filename=filename,
            allow_write=(True if allow_evidence_write else None),
            run_semantic_enrichment=run_semantic_enrichment,
        )
        return _format_output({"tool": "fgl_ingest_tex", **result}, response_format)

    @server.tool(
        name="fgl_search_evidence",
        title="Read-Only Workspace-Scoped Neo4j Exact & Semantic Evidence Search",
        description=(
            "Search persisted exact evidence (equations, sections, papers) in Neo4j scoped "
            "strictly to the configured workspace (FGL_MCP_WORKSPACE_ID), with optional parallel "
            "local/Graphiti semantic ranking when enabled. Fails closed when Neo4j environment "
            "variables are not set."
        ),
        annotations=_READ_ONLY_DB,
    )
    async def fgl_search_evidence(
        query: Annotated[
            str,
            Field(min_length=1, max_length=500, description="Lexical/equation search query."),
        ],
        paper_id: Annotated[
            str | None,
            Field(default=None, max_length=64, description="Optional paper_id filter."),
        ] = None,
        limit: Annotated[
            int,
            Field(default=10, ge=1, le=50, description="Maximum hits to return (1..50)."),
        ] = 10,
        response_format: Annotated[
            ResponseFormat,
            Field(default="json", description="Output format: 'json' or 'markdown'."),
        ] = "json",
    ) -> str:
        config, missing = resolve_neo4j_mcp_config()
        if config is None:
            missing_list = ", ".join(missing)
            return _error_payload(
                "fgl_search_evidence",
                "EVIDENCE_STORE_NOT_CONFIGURED",
                f"Read-only Neo4j search is unavailable; missing env: {missing_list}.",
                hint=(
                    "Set NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD, and FGL_MCP_WORKSPACE_ID "
                    "(workspace tenant boundary) to enable read-only workspace evidence search."
                ),
                response_format=response_format,
            )

        workspace_id = config["workspace_id"]
        raw_secret = os.getenv("SEARCH_CURSOR_SECRET", "").strip()
        cursor_secret = (
            raw_secret
            if len(raw_secret.encode("utf-8")) >= 32
            else hashlib.sha256(f"fgl-mcp-cursor:{workspace_id}".encode()).hexdigest()
        )
        import app.mcp_server as _mcp_server

        store = _mcp_server.Neo4jEvidenceStore.connect(
            config["uri"],
            config["user"],
            config["password"],
            database=config["database"],
        )
        mux = HybridSemanticSearchMux(
            driver_or_store=store,
            enable_local=(True if enable_local_semantic_search else None),
            database=config["database"],
        )
        try:
            service = EvidenceSearchService(
                repository=store,
                cursor_codec=SearchCursorCodec(cursor_secret),
                semantic_provider=mux.as_provider(),
            )
            req = EvidenceSearchRequest(
                workspace_id=workspace_id,
                query=query,
                paper_id=paper_id,
                limit=limit,
            )
            res = await service.search(req)
        except Exception as exc:
            return _error_payload(
                "fgl_search_evidence",
                "EVIDENCE_SEARCH_FAILED",
                f"Neo4j search failed ({type(exc).__name__}): {exc}",
                hint="Verify Neo4j is reachable and FGL_MCP_WORKSPACE_ID is valid.",
                response_format=response_format,
            )
        finally:
            await mux.close()
            await store.close()

        payload: dict[str, object] = {
            "tool": "fgl_search_evidence",
            "status": "ok",
            "workspace_id": workspace_id,
            "query": query,
            "hit_count": len(res.hits),
            "semantic_available": res.semantic_available,
            "next_cursor": res.next_cursor,
            "hits": [hit.model_dump(mode="json") for hit in res.hits],
        }
        return _format_output(payload, response_format)
