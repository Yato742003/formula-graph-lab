"""Tests for controlled Neo4j .tex ingestion and local/hybrid semantic MCP bridge."""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.enrichment import EnrichmentNeedsReconciliation
from app.episodes import workspace_group_id
from app.evidence_store import ImportReceipt
from app.mcp_evidence_bridge import (
    MAX_TEX_BYTES,
    HybridSemanticSearchMux,
    LocalMathSemanticProvider,
    SemanticSearchUnavailableError,
    ingest_tex_for_mcp,
    resolve_neo4j_mcp_config,
)
from app.models import EvidenceSearchRequest
from app.search import (
    EvidenceCandidate,
    EvidenceSearchService,
    SearchCursorCodec,
)

SAMPLE_TEX = r"""
\title{Unitary Invariance & Attention Notes}
\newcommand{\inv}[1]{\frac{1}{#1}}
\section{Quantum Trace}
For any unitary operator $U$ and density matrix $\rho$, the trace is invariant:
\begin{equation}
\operatorname{Tr}(U \rho U^\dagger) = \operatorname{Tr}(\rho) + \inv{d_k}
\end{equation}
\section{Scaled Attention}
Scaled dot-product weights normalize by dimension $d_k$:
\[
\operatorname{softmax}\left(\frac{Q K^T}{\sqrt{d_k}}\right) V
\]
\section{Finite Series}
Odd integers sum to a square:
$$
\sum_{i=1}^{n} (2 i - 1) = n^2
$$
""".strip()


class _FakeEvidenceStore:
    def __init__(self) -> None:
        self.initialized = False
        self.closed = False
        self.ingested_graphs = []
        self._completed_imports: set[str] = set()
        self.fail_on_ingest: Exception | None = None

    async def initialize(self) -> None:
        self.initialized = True

    async def ingest(self, graph) -> ImportReceipt:
        if self.fail_on_ingest is not None:
            raise self.fail_on_ingest
        self.ingested_graphs.append(graph)
        replayed = graph.import_uuid in self._completed_imports
        self._completed_imports.add(graph.import_uuid)
        return ImportReceipt(
            import_uuid=graph.import_uuid,
            node_count=len(graph.nodes),
            edge_count=len(graph.edges),
            episode_count=len(graph.episodes),
            replayed=replayed,
        )

    async def close(self) -> None:
        self.closed = True


class _FakeGraphitiStore:
    def __init__(self, *, replayed: bool = False, fail_with: Exception | None = None) -> None:
        self.initialized = False
        self.closed = False
        self.calls: list[dict[str, object]] = []
        self.replayed = replayed
        self.fail_with = fail_with

    async def initialize(self) -> None:
        self.initialized = True

    async def ingest_paper_version(self, *, workspace_id, paper, receipts, reference_time=None):
        _ = reference_time
        self.calls.append(
            {"workspace_id": workspace_id, "paper_id": paper.paper_id, "receipts": receipts}
        )
        if self.fail_with is not None:
            raise self.fail_with
        if self.replayed:
            return [{"status": "replayed", "episode_uuid": "ep-1"}]
        return [{"episode": "enriched"}]

    async def close(self) -> None:
        self.closed = True


class _InMemoryNeo4jSearchDriver:
    """In-memory Neo4j AsyncDriver double enforcing strict workspace group_id filtering."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, dict[str, object]]] = []
        self.rows_by_group: dict[str, list[dict[str, object]]] = {}

    def add_episode(
        self,
        *,
        group_id: str,
        episode_uuid: str,
        episode_name: str,
        episode_content: str,
        evidence_items: list[dict[str, object]],
    ) -> None:
        self.rows_by_group.setdefault(group_id, []).append(
            {
                "episode_uuid": episode_uuid,
                "episode_name": episode_name,
                "episode_content": episode_content,
                "evidence_items": evidence_items,
            }
        )

    async def execute_query(self, query: str, **params: object):
        self.queries.append((query, dict(params)))
        group = str(params["group"])
        limit = int(params.get("limit", 100))
        rows = sorted(
            self.rows_by_group.get(group, []),
            key=lambda item: str(item["episode_uuid"]),
        )[:limit]
        return rows, None, ["episode_uuid", "episode_name", "episode_content", "evidence_items"]


def _set_neo4j_env(monkeypatch, *, workspace_id: str = "ws-alpha") -> None:
    monkeypatch.setenv("NEO4J_URI", "bolt://127.0.0.1:7687")
    monkeypatch.setenv("NEO4J_USER", "neo4j")
    monkeypatch.setenv("NEO4J_PASSWORD", "test-password")
    monkeypatch.setenv("FGL_MCP_WORKSPACE_ID", workspace_id)


def _clear_bridge_env(monkeypatch) -> None:
    for key in (
        "NEO4J_URI",
        "NEO4J_USER",
        "NEO4J_PASSWORD",
        "NEO4J_DATABASE",
        "FGL_MCP_WORKSPACE_ID",
        "FGL_MCP_ENABLE_EVIDENCE_WRITE",
        "FGL_MCP_ENABLE_SEMANTIC_SEARCH",
        "FGL_ENABLE_SEMANTIC_ENRICHMENT",
        "APP_ENV",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)


def test_resolve_neo4j_mcp_config_handles_missing_and_disabled_uris(monkeypatch):
    _clear_bridge_env(monkeypatch)
    cfg, missing = resolve_neo4j_mcp_config()
    assert cfg is None
    assert missing == ["NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD", "FGL_MCP_WORKSPACE_ID"]

    for disabled in ("none", "OFFLINE", " disabled ", "False"):
        _set_neo4j_env(monkeypatch)
        monkeypatch.setenv("NEO4J_URI", disabled)
        cfg, missing = resolve_neo4j_mcp_config()
        assert cfg is None
        assert missing == ["NEO4J_URI"]

    _set_neo4j_env(monkeypatch, workspace_id="lab-tenant")
    monkeypatch.setenv("NEO4J_DATABASE", "customdb")
    cfg, missing = resolve_neo4j_mcp_config()
    assert missing == []
    assert cfg == {
        "uri": "bolt://127.0.0.1:7687",
        "user": "neo4j",
        "password": "test-password",
        "workspace_id": "lab-tenant",
        "database": "customdb",
    }


@pytest.mark.asyncio
async def test_ingest_tex_for_mcp_fails_closed_when_write_disabled_or_unconfigured(monkeypatch):
    _clear_bridge_env(monkeypatch)
    _set_neo4j_env(monkeypatch)
    monkeypatch.setenv("APP_ENV", "development")

    connect_spy = AsyncMock()
    monkeypatch.setattr("app.mcp_evidence_bridge.Neo4jEvidenceStore.connect", connect_spy)

    # Default (unset FGL_MCP_ENABLE_EVIDENCE_WRITE) must fail closed even in development.
    res = await ingest_tex_for_mcp(SAMPLE_TEX)
    assert res["status"] == "error"
    assert res["error_code"] == "EVIDENCE_WRITE_DISABLED"
    connect_spy.assert_not_called()

    # Explicit false env must also fail closed.
    monkeypatch.setenv("FGL_MCP_ENABLE_EVIDENCE_WRITE", "false")
    res_false = await ingest_tex_for_mcp(SAMPLE_TEX)
    assert res_false["status"] == "error"
    assert res_false["error_code"] == "EVIDENCE_WRITE_DISABLED"
    connect_spy.assert_not_called()

    # Explicit allow_write=False must override env=true and fail closed.
    monkeypatch.setenv("FGL_MCP_ENABLE_EVIDENCE_WRITE", "true")
    res_override = await ingest_tex_for_mcp(SAMPLE_TEX, allow_write=False)
    assert res_override["status"] == "error"
    assert res_override["error_code"] == "EVIDENCE_WRITE_DISABLED"
    connect_spy.assert_not_called()

    # Missing Neo4j / workspace config must fail closed with EVIDENCE_STORE_NOT_CONFIGURED.
    monkeypatch.setenv("NEO4J_URI", "offline")
    monkeypatch.delenv("FGL_MCP_WORKSPACE_ID")
    res_unconfigured = await ingest_tex_for_mcp(SAMPLE_TEX)
    assert res_unconfigured["status"] == "error"
    assert res_unconfigured["error_code"] == "EVIDENCE_STORE_NOT_CONFIGURED"
    assert "NEO4J_URI" in str(res_unconfigured["message"])
    assert "FGL_MCP_WORKSPACE_ID" in str(res_unconfigured["message"])
    connect_spy.assert_not_called()


@pytest.mark.asyncio
async def test_ingest_tex_for_mcp_enforces_512kib_utf8_and_extraction_guards(monkeypatch):
    _clear_bridge_env(monkeypatch)
    _set_neo4j_env(monkeypatch)
    monkeypatch.setenv("FGL_MCP_ENABLE_EVIDENCE_WRITE", "true")

    connect_spy = AsyncMock()
    monkeypatch.setattr("app.mcp_evidence_bridge.Neo4jEvidenceStore.connect", connect_spy)

    # Multi-byte UTF-8 string under 524,288 characters but strictly > 524,288 bytes.
    oversized_utf8 = "é" * (256 * 1024 + 1)
    assert len(oversized_utf8) < MAX_TEX_BYTES
    assert len(oversized_utf8.encode("utf-8")) > MAX_TEX_BYTES

    res = await ingest_tex_for_mcp(oversized_utf8)
    assert res["status"] == "error"
    assert res["error_code"] == "TEX_TOO_LARGE"
    connect_spy.assert_not_called()

    # Document with no display equations fails cleanly before touching Neo4j.
    res_empty = await ingest_tex_for_mcp(r"\section{Prose Only} No math here.")
    assert res_empty["status"] == "error"
    assert res_empty["error_code"] == "TEX_EXTRACTION_FAILED"
    connect_spy.assert_not_called()


@pytest.mark.asyncio
async def test_ingest_tex_for_mcp_is_idempotent_preserves_provenance_and_closes_store(
    monkeypatch,
):
    _clear_bridge_env(monkeypatch)
    _set_neo4j_env(monkeypatch, workspace_id="tenant-one")
    monkeypatch.setenv("FGL_MCP_ENABLE_EVIDENCE_WRITE", "true")

    shared_store = _FakeEvidenceStore()
    stores_created: list[_FakeEvidenceStore] = []

    def fake_connect(uri, user, password, *, database="neo4j"):
        assert uri == "bolt://127.0.0.1:7687"
        assert user == "neo4j"
        assert password == "test-password"
        assert database == "neo4j"
        store = _FakeEvidenceStore()
        store._completed_imports = shared_store._completed_imports
        stores_created.append(store)
        return store

    monkeypatch.setattr(
        "app.mcp_evidence_bridge.Neo4jEvidenceStore.connect",
        classmethod(
            lambda cls, uri, user, password, *, database="neo4j": fake_connect(
                uri, user, password, database=database
            )
        ),
    )

    first = await ingest_tex_for_mcp(SAMPLE_TEX, title="Custom Title", filename="notes.tex")
    second = await ingest_tex_for_mcp(SAMPLE_TEX, title="Custom Title", filename="notes.tex")

    expected_sha = hashlib.sha256(SAMPLE_TEX.encode("utf-8")).hexdigest()
    assert first["status"] == "ok"
    assert first["replayed"] is False
    assert first["equation_count"] == 3
    assert first["section_count"] == 3
    assert first["semantic_enrichment"] == "skipped"
    assert first["semantic_enrichment_reason"] == "not_requested"
    assert first["source_sha256"] == expected_sha
    assert first["paper_id"] == f"tex_{expected_sha[:12]}"
    assert all(store.initialized and store.closed for store in stores_created)

    # Exact raw source_fragments and macro-expanded latex remain distinct & immutable.
    ingested_graph = stores_created[0].ingested_graphs[0]
    eq_payloads = [
        json.loads(node["payload"])
        for node in ingested_graph.nodes
        if node["kind"] == "Equation"
    ]
    assert r"\inv{d_k}" in eq_payloads[0]["source_fragments"][0]
    assert r"\frac{1}{d_k}" in eq_payloads[0]["latex"]

    # Exact replay yields identical deterministic identity and replayed=True.
    assert second["status"] == "ok"
    assert second["replayed"] is True
    assert second["import_uuid"] == first["import_uuid"]
    assert second["source_sha256"] == first["source_sha256"]
    assert second["node_count"] == first["node_count"]
    assert second["edge_count"] == first["edge_count"]

    # Explicit allow_write=True permits write even when env var is unset.
    monkeypatch.delenv("FGL_MCP_ENABLE_EVIDENCE_WRITE")
    third = await ingest_tex_for_mcp(SAMPLE_TEX, allow_write=True)
    assert third["status"] == "ok"
    assert third["replayed"] is True

    # Different workspace produces distinct tenant group_id and import_uuid for identical .tex.
    monkeypatch.setenv("FGL_MCP_WORKSPACE_ID", "tenant-two")
    other = await ingest_tex_for_mcp(SAMPLE_TEX, allow_write=True)
    assert other["status"] == "ok"
    assert other["replayed"] is False
    assert other["group_id"] != first["group_id"]
    assert other["import_uuid"] != first["import_uuid"]
    assert other["source_sha256"] == first["source_sha256"]

    # DB failure still closes store cleanly in finally:.
    failing_store = _FakeEvidenceStore()
    failing_store.fail_on_ingest = OSError("connection dropped")
    monkeypatch.setattr(
        "app.mcp_evidence_bridge.Neo4jEvidenceStore.connect",
        classmethod(lambda cls, uri, user, password, *, database="neo4j": failing_store),
    )
    err = await ingest_tex_for_mcp(SAMPLE_TEX, allow_write=True)
    assert err["status"] == "error"
    assert err["error_code"] == "EVIDENCE_STORE_UNAVAILABLE"
    assert failing_store.closed is True


@pytest.mark.asyncio
async def test_ingest_tex_semantic_enrichment_gates_llm_spend_strictly(monkeypatch):
    _clear_bridge_env(monkeypatch)
    _set_neo4j_env(monkeypatch, workspace_id="ws-enrich")
    monkeypatch.setenv("FGL_MCP_ENABLE_EVIDENCE_WRITE", "true")

    monkeypatch.setattr(
        "app.mcp_evidence_bridge.Neo4jEvidenceStore.connect",
        classmethod(lambda cls, uri, user, password, *, database="neo4j": _FakeEvidenceStore()),
    )
    graphiti_connect_spy = AsyncMock()
    monkeypatch.setattr(
        "app.mcp_evidence_bridge.GraphitiResearchStore.connect",
        graphiti_connect_spy,
    )

    # 1. Production + key + FGL_ENABLE_SEMANTIC_ENRICHMENT=true must still block LLM spend!
    monkeypatch.setenv("FGL_ENABLE_SEMANTIC_ENRICHMENT", "true")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-prod-must-not-spend")
    prod_res = await ingest_tex_for_mcp(SAMPLE_TEX, run_semantic_enrichment=True)
    assert prod_res["status"] == "ok"
    assert prod_res["semantic_enrichment"] == "skipped"
    assert "production_budget_gate_open" in str(prod_res["semantic_enrichment_reason"])
    graphiti_connect_spy.assert_not_called()

    # 2. Development without OPENAI_API_KEY must skip.
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("OPENAI_API_KEY", "   ")
    nokey_res = await ingest_tex_for_mcp(SAMPLE_TEX, run_semantic_enrichment=True)
    assert nokey_res["semantic_enrichment"] == "skipped"
    assert "OPENAI_API_KEY" in str(nokey_res["semantic_enrichment_reason"])
    graphiti_connect_spy.assert_not_called()

    # 3. All 3 gates enabled -> initializes GraphitiResearchStore, ingests, closes cleanly.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-dev-explicit")
    fake_graphiti = _FakeGraphitiStore(replayed=False)
    monkeypatch.setattr(
        "app.mcp_evidence_bridge.GraphitiResearchStore.connect",
        classmethod(lambda cls, uri, user, password: fake_graphiti),
    )
    ok_res = await ingest_tex_for_mcp(SAMPLE_TEX, run_semantic_enrichment=True)
    assert ok_res["status"] == "ok"
    assert ok_res["semantic_enrichment"] == "completed"
    assert fake_graphiti.initialized is True
    assert fake_graphiti.closed is True
    assert len(fake_graphiti.calls) == 1

    # 4. Replayed episodes report semantic_enrichment == "replayed".
    replayed_graphiti = _FakeGraphitiStore(replayed=True)
    monkeypatch.setattr(
        "app.mcp_evidence_bridge.GraphitiResearchStore.connect",
        classmethod(lambda cls, uri, user, password: replayed_graphiti),
    )
    rep_res = await ingest_tex_for_mcp(SAMPLE_TEX, run_semantic_enrichment=True)
    assert rep_res["status"] == "ok"
    assert rep_res["semantic_enrichment"] == "replayed"
    assert replayed_graphiti.closed is True

    # 5. EnrichmentNeedsReconciliation fails closed and closes semantic store.
    reconcile_graphiti = _FakeGraphitiStore(
        fail_with=EnrichmentNeedsReconciliation("uncertain episode")
    )
    monkeypatch.setattr(
        "app.mcp_evidence_bridge.GraphitiResearchStore.connect",
        classmethod(lambda cls, uri, user, password: reconcile_graphiti),
    )
    rec_res = await ingest_tex_for_mcp(SAMPLE_TEX, run_semantic_enrichment=True)
    assert rec_res["status"] == "error"
    assert rec_res["error_code"] == "SEMANTIC_ENRICHMENT_RECONCILIATION_REQUIRED"
    assert reconcile_graphiti.closed is True


@pytest.mark.asyncio
async def test_local_math_semantic_provider_scopes_workspace_and_ranks_math_signatures():
    driver = _InMemoryNeo4jSearchDriver()
    group_a = workspace_group_id("ws-math-a")
    group_b = workspace_group_id("ws-math-b")

    driver.add_episode(
        group_id=group_a,
        episode_uuid="ep-quantum",
        episode_name="quantum_trace",
        episode_content=json.dumps(
            {
                "kind": "section",
                "section": {"title": "Unitary Trace Invariance", "anchor": "S1"},
                "equations": [
                    {
                        "anchor": "S1.E1",
                        "latex": r"\operatorname{Tr}(U \rho U^\dagger) = \operatorname{Tr}(\rho)",
                        "preceding_text": "For unitary matrix U and density operator rho",
                    }
                ],
            }
        ),
        evidence_items=[
            {
                "kind": "Equation",
                "logical_id": "S1.E1",
                "payload": json.dumps(
                    {
                        "anchor": "S1.E1",
                        "latex": r"\operatorname{Tr}(U \rho U^\dagger) = \operatorname{Tr}(\rho)",
                    }
                ),
            }
        ],
    )
    driver.add_episode(
        group_id=group_a,
        episode_uuid="ep-attention",
        episode_name="scaled_attention",
        episode_content=json.dumps(
            {
                "kind": "section",
                "section": {"title": "Scaled Dot-Product Attention"},
                "equations": [
                    {
                        "anchor": "S2.E1",
                        "latex": r"\operatorname{softmax}\left(\frac{Q K^T}{\sqrt{d_k}}\right) V",
                        "preceding_text": "Normalization factor square root of key dimension",
                    }
                ],
            }
        ),
        evidence_items=[
            {
                "kind": "Equation",
                "logical_id": "S2.E1",
                "payload": json.dumps(
                    {
                        "anchor": "S2.E1",
                        "latex": r"\operatorname{softmax}\left(\frac{Q K^T}{\sqrt{d_k}}\right) V",
                    }
                ),
            }
        ],
    )
    driver.add_episode(
        group_id=group_a,
        episode_uuid="ep-series",
        episode_name="finite_series",
        episode_content=json.dumps(
            {
                "kind": "section",
                "section": {"title": "Convergence Series"},
                "equations": [
                    {
                        "anchor": "S3.E1",
                        "latex": r"\sum_{i=1}^{n} (2 i - 1) = n^2 + 2^{-3t}",
                    }
                ],
            }
        ),
        evidence_items=[],
    )
    # Cross-workspace isolation trap: same formula in workspace B must never leak to workspace A.
    driver.add_episode(
        group_id=group_b,
        episode_uuid="ep-secret-b",
        episode_name="tenant_b_only",
        episode_content=json.dumps({"latex": r"\operatorname{Tr}(U \rho U^\dagger)"}),
        evidence_items=[],
    )

    provider = LocalMathSemanticProvider(SimpleNamespace(driver=driver, database="custom"))

    # 1. Exact/variant LaTeX math signature query.
    hits_latex = await provider.search_episode_uuids(
        r"\mathrm{Tr}(U \rho U^\dagger)",
        group_a,
        10,
    )
    assert hits_latex[0] == "ep-quantum"
    assert "ep-secret-b" not in hits_latex

    # 2. Pure natural-language / Unicode paraphrase query.
    hits_nl = await provider.search_episode_uuids("unitary adjoint density trace", group_a, 10)
    assert hits_nl[0] == "ep-quantum"
    hits_unicode = await provider.search_episode_uuids("Tr(U ρ U†)", group_a, 10)
    assert hits_unicode[0] == "ep-quantum"

    # 3. Attention subscript/fraction query.
    hits_attn = await provider.search_episode_uuids(r"\frac{Q K^T}{\sqrt{d_k}}", group_a, 10)
    assert hits_attn[0] == "ep-attention"

    # 4. Sum, negative exponent, and partial char-ngram morphological query.
    hits_sum = await provider.search_episode_uuids(r"\sum_{i=1}^{n} 2^{-3t} converg", group_a, 10)
    assert hits_sum[0] == "ep-series"

    # 5. Unrelated query returns empty list; Cypher strictly enforces node.group_id = $group.
    assert await provider.search_episode_uuids("zzzzUnrelatedToken999", group_a, 10) == []
    assert all("WHERE node.group_id = $group" in cypher for cypher, _ in driver.queries)
    assert all(params["group"] == group_a for _, params in driver.queries)
    assert all(params["database_"] == "custom" for _, params in driver.queries)

    # 6. Blank group_id fails closed.
    with pytest.raises(ValueError, match="group_id"):
        await provider.search_episode_uuids("trace", "   ", 10)


class _ParallelRepo:
    def __init__(self, driver: _InMemoryNeo4jSearchDriver, lexical_hits: list[EvidenceCandidate]):
        self.driver = driver
        self.database = "neo4j"
        self.lexical_hits = lexical_hits
        self.candidates_by_episode: dict[str, list[EvidenceCandidate]] = {}

    async def lexical_search(self, query, filters, limit):
        _ = (query, filters)
        return self.lexical_hits[:limit]

    async def evidence_for_episodes(self, episode_uuids, filters, limit):
        _ = filters
        out: list[EvidenceCandidate] = []
        for ep in episode_uuids:
            out.extend(self.candidates_by_episode.get(ep, []))
        return out[:limit]

    async def graph_neighbors(self, center_node_uuid, filters, limit):
        _ = (center_node_uuid, filters, limit)
        return []


def _candidate(uuid: str, *, episode: str, latex: str) -> EvidenceCandidate:
    return EvidenceCandidate(
        uuid=uuid,
        kind="Equation",
        logical_id=f"eq-{uuid}",
        payload=json.dumps({"latex": latex}),
        paper_id="tex_000000000001",
        paper_version=1,
        valid_at=datetime(2026, 12, 1, tzinfo=UTC),
        verification_status="reported",
        episode_uuids=(episode,),
    )


@pytest.mark.asyncio
async def test_hybrid_semantic_search_mux_fails_closed_by_default_and_boosts_rrf_when_enabled(
    monkeypatch,
):
    _clear_bridge_env(monkeypatch)
    driver = _InMemoryNeo4jSearchDriver()
    group_id = workspace_group_id("ws-hybrid")

    driver.add_episode(
        group_id=group_id,
        episode_uuid="ep-1",
        episode_name="eq_1",
        episode_content=json.dumps({"latex": r"\operatorname{Tr}(U \rho U^\dagger)"}),
        evidence_items=[],
    )
    driver.add_episode(
        group_id=group_id,
        episode_uuid="ep-2",
        episode_name="eq_2",
        episode_content=json.dumps({"latex": r"\frac{Q K^T}{\sqrt{d_k}}"}),
        evidence_items=[],
    )

    c1 = _candidate(
        "11111111-1111-4111-8111-111111111111",
        episode="ep-1",
        latex=r"\operatorname{Tr}(U \rho U^\dagger)",
    )
    c2 = _candidate(
        "22222222-2222-4222-8222-222222222222",
        episode="ep-2",
        latex=r"\frac{Q K^T}{\sqrt{d_k}}",
    )
    # Lexical puts c2 first and ranks c1 second; local math semantic puts ep-1 first.
    repo = _ParallelRepo(driver, lexical_hits=[c2, c1])
    repo.candidates_by_episode = {"ep-1": [c1], "ep-2": [c2]}
    codec = SearchCursorCodec("k" * 32)
    req = EvidenceSearchRequest(
        query=r"unitary trace \operatorname{Tr}(\rho)",
        workspace_id="ws-hybrid",
    )

    # 1. Default flags (disabled): mux MUST fail closed so semantic_available is False!
    mux_disabled = HybridSemanticSearchMux(driver_or_store=repo)
    assert mux_disabled.semantic_available is False
    assert mux_disabled.as_provider() is None
    res_disabled = await EvidenceSearchService(repo, codec, mux_disabled).search(req)
    assert res_disabled.semantic_available is False
    assert [hit.uuid for hit in res_disabled.hits] == [c2.uuid, c1.uuid]

    # 2. FGL_MCP_ENABLE_SEMANTIC_SEARCH=true enables LocalMathSemanticProvider & parallel RRF!
    monkeypatch.setenv("FGL_MCP_ENABLE_SEMANTIC_SEARCH", "true")
    mux_enabled = HybridSemanticSearchMux(driver_or_store=repo)
    assert mux_enabled.semantic_available is True
    res_enabled = await EvidenceSearchService(repo, codec, mux_enabled).search(req)
    assert res_enabled.semantic_available is True
    assert res_enabled.hits[0].uuid == c1.uuid
    assert res_enabled.hits[0].match_sources == ["lexical", "semantic"]
    assert res_enabled.hits[0].score_components.semantic_rank == 1

    # 3. Hybrid RRF fusion between Graphiti + LocalMathSemanticProvider, plus graceful fallback.
    graphiti = SimpleNamespace(
        search_episode_uuids=AsyncMock(return_value=["ep-2", "ep-1"])
    )
    local = SimpleNamespace(
        search_episode_uuids=AsyncMock(return_value=["ep-1", "ep-3"])
    )
    mux_both = HybridSemanticSearchMux(graphiti_store=graphiti, local_provider=local)
    fused = await mux_both.search_episode_uuids("trace", group_id, 5)
    assert fused[0] == "ep-1"
    assert set(fused) == {"ep-1", "ep-2", "ep-3"}

    # Explicit enable_*=False overrides passed providers fail-closed.
    mux_forced_off = HybridSemanticSearchMux(
        graphiti_store=graphiti,
        local_provider=local,
        enable_graphiti=False,
        enable_local=False,
    )
    assert mux_forced_off.semantic_available is False

    # One provider failing still preserves results from the healthy provider.
    failing_graphiti = SimpleNamespace(
        search_episode_uuids=AsyncMock(side_effect=RuntimeError("OpenAI timeout"))
    )
    mux_fallback = HybridSemanticSearchMux(graphiti_store=failing_graphiti, local_provider=local)
    assert await mux_fallback.search_episode_uuids("trace", group_id, 5) == ["ep-1", "ep-3"]

    # Both failing raises SemanticSearchUnavailableError -> semantic_available=False.
    failing_local = SimpleNamespace(
        search_episode_uuids=AsyncMock(side_effect=OSError("Neo4j down"))
    )
    mux_all_fail = HybridSemanticSearchMux(
        graphiti_store=failing_graphiti,
        local_provider=failing_local,
    )
    with pytest.raises(SemanticSearchUnavailableError):
        await mux_all_fail.search_episode_uuids("trace", group_id, 5)
    res_all_fail = await EvidenceSearchService(repo, codec, mux_all_fail).search(req)
    assert res_all_fail.semantic_available is False


@pytest.mark.asyncio
async def test_bridge_imports_and_runs_local_search_without_graphiti_core(monkeypatch):
    blocked_roots = ("graphiti_core", "openai")
    for name in list(sys.modules):
        if name in blocked_roots or any(name.startswith(f"{root}.") for root in blocked_roots):
            monkeypatch.setitem(sys.modules, name, None)
    for root in blocked_roots:
        monkeypatch.setitem(sys.modules, root, None)

    monkeypatch.delitem(sys.modules, "app.mcp_evidence_bridge", raising=False)
    bridge = importlib.import_module("app.mcp_evidence_bridge")

    driver = _InMemoryNeo4jSearchDriver()
    group_id = workspace_group_id("ws-no-graphiti")
    driver.add_episode(
        group_id=group_id,
        episode_uuid="ep-local",
        episode_name="local_only",
        episode_content=json.dumps({"latex": r"\alpha + \beta = \gamma"}),
        evidence_items=[],
    )
    local = bridge.LocalMathSemanticProvider(driver)
    mux = bridge.HybridSemanticSearchMux(local_provider=local)
    assert mux.semantic_available is True
    assert await mux.search_episode_uuids(r"\alpha \beta", group_id, 5) == ["ep-local"]
