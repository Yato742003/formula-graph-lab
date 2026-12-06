import importlib
import inspect
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from graphiti_core import Graphiti
from graphiti_core.errors import NodeNotFoundError
from graphiti_core.helpers import validate_group_id
from graphiti_core.nodes import EpisodeType, EpisodicNode
from graphiti_core.utils.ontology_utils.entity_types_utils import validate_entity_types

from app.enrichment import EnrichmentAttempt, EnrichmentNeedsReconciliation
from app.episodes import build_paper_episodes, workspace_group_id
from app.extractor import extract_paper
from app.graph_store import GraphitiResearchStore
from app.graphiti_client import NativeGraphitiClient

FIXTURE = Path(__file__).parent / "fixtures" / "arxiv_sample.html"


def sample():
    return extract_paper(FIXTURE.read_text(encoding="utf-8"), "https://arxiv.org/html/1706.03762v7")


class ContractGraphiti:
    def __init__(self):
        self.calls = []
        self.prepared = {}
        self.initialized = self.closed = False

    async def prepare_episode(self, episode):
        self.prepared[episode.uuid] = episode

    async def add_episode(self, **kwargs):
        # Validate against the installed SDK, not a permissive **kwargs-only mock.
        inspect.signature(Graphiti.add_episode).bind(self, **kwargs)
        validate_group_id(kwargs["group_id"])
        validate_entity_types(kwargs["entity_types"])
        assert kwargs["uuid"] in self.prepared
        self.calls.append(kwargs)
        return {"uuid": kwargs["uuid"]}

    async def build_indices_and_constraints(self):
        self.initialized = True

    async def search_episode_uuids(self, query, group_id, limit):
        return ["episode-search-result"]

    async def close(self):
        self.closed = True


class MemoryReceipts:
    def __init__(self):
        self.states = {}
        self.uncertain = []

    async def begin_enrichment(
        self, *, group_id, import_uuid, episode_uuid, attempt_uuid,
    ):
        state = self.states.get(episode_uuid)
        if state == "completed":
            return EnrichmentAttempt("completed", episode_uuid, attempt_uuid, state)
        if state == "needs_reconciliation":
            return EnrichmentAttempt(
                "needs_reconciliation", episode_uuid, attempt_uuid, state,
            )
        self.states[episode_uuid] = "running"
        return EnrichmentAttempt("run", episode_uuid, attempt_uuid, "running")

    async def complete_enrichment(self, *, receipt_uuid, attempt_uuid):
        self.states[receipt_uuid] = "completed"

    async def mark_enrichment_uncertain(
        self, *, receipt_uuid, attempt_uuid, error_type,
    ):
        self.states[receipt_uuid] = "needs_reconciliation"
        self.uncertain.append((receipt_uuid, error_type))


@pytest.mark.asyncio
async def test_ingests_ordered_source_episodes_with_sdk_compatible_contract():
    client = ContractGraphiti()
    receipts = MemoryReceipts()
    store = GraphitiResearchStore(client)
    await store.initialize()
    results = await store.ingest_paper_version(
        workspace_id="lab-1", paper=sample(), receipts=receipts,
    )
    await store.close()

    assert len(results) == len(client.calls) == 2
    assert client.initialized and client.closed
    metadata, section = client.calls
    assert metadata["source"] is EpisodeType.json
    assert metadata["group_id"] == workspace_group_id("lab-1")
    assert metadata["reference_time"] == datetime(2023, 8, 2, tzinfo=UTC)
    assert metadata["previous_episode_uuids"] == []
    assert section["previous_episode_uuids"] == [metadata["uuid"]]
    assert section["saga_previous_episode_uuid"] == metadata["uuid"]
    assert metadata["saga"] == section["saga"]
    assert metadata["excluded_entity_types"] == ["Hypothesis"]
    assert json.loads(section["episode_body"])["equations"][0]["anchor"] == "S3.E1"


@pytest.mark.asyncio
async def test_stable_identity_does_not_collide_between_workspaces():
    client = ContractGraphiti()
    receipts = MemoryReceipts()
    store = GraphitiResearchStore(client)
    await store.ingest_paper_version(workspace_id="a", paper=sample(), receipts=receipts)
    receipts = MemoryReceipts()
    await store.ingest_paper_version(workspace_id="b", paper=sample(), receipts=receipts)
    assert {c["uuid"] for c in client.calls[:2]}.isdisjoint(
        {c["uuid"] for c in client.calls[2:]}
    )


@pytest.mark.asyncio
async def test_completed_enrichment_replays_without_calling_model():
    client = ContractGraphiti()
    receipts = MemoryReceipts()
    store = GraphitiResearchStore(client)
    first = await store.ingest_paper_version(
        workspace_id="a", paper=sample(), receipts=receipts,
    )
    second = await store.ingest_paper_version(
        workspace_id="a", paper=sample(), receipts=receipts,
    )
    assert len(first) == 2
    assert [item["status"] for item in second] == ["replayed", "replayed"]
    assert len(client.calls) == 2


@pytest.mark.asyncio
async def test_failed_semantic_write_requires_reconciliation_before_retry():
    class FailingGraphiti(ContractGraphiti):
        async def add_episode(self, **kwargs):
            raise RuntimeError("model output may have partially committed")

    client = FailingGraphiti()
    receipts = MemoryReceipts()
    store = GraphitiResearchStore(client)
    with pytest.raises(RuntimeError):
        await store.ingest_paper_version(
            workspace_id="a", paper=sample(), receipts=receipts,
        )
    assert receipts.uncertain[0][1] == "RuntimeError"
    with pytest.raises(EnrichmentNeedsReconciliation):
        await store.ingest_paper_version(
            workspace_id="a", paper=sample(), receipts=receipts,
        )


@pytest.mark.asyncio
async def test_native_adapter_seeds_missing_uuid_before_sdk_ingestion(monkeypatch):
    driver = object()
    sdk = SimpleNamespace(driver=driver, add_episode=AsyncMock(return_value="ok"))
    adapter = NativeGraphitiClient(sdk)
    episode = build_paper_episodes(sample(), workspace_id="a")[0]
    monkeypatch.setattr(
        EpisodicNode,
        "get_by_uuid",
        AsyncMock(side_effect=NodeNotFoundError(episode.uuid)),
    )
    saved = []

    async def save(node, target_driver):
        assert target_driver is driver
        saved.append(node)

    monkeypatch.setattr(EpisodicNode, "save", save)
    await adapter.prepare_episode(episode)
    assert saved[0].uuid == episode.uuid
    assert saved[0].content == episode.body
    assert saved[0].group_id == episode.group_id
    assert saved[0].valid_at == episode.reference_time


@pytest.mark.asyncio
async def test_native_adapter_rejects_existing_cross_workspace_episode(monkeypatch):
    episode = build_paper_episodes(sample(), workspace_id="a")[0]
    sdk = SimpleNamespace(driver=object())
    monkeypatch.setattr(EpisodicNode, "get_by_uuid", AsyncMock(return_value=SimpleNamespace(
        group_id="another_workspace", content=episode.body,
    )))
    with pytest.raises(ValueError, match="conflicts"):
        await NativeGraphitiClient(sdk).prepare_episode(episode)


@pytest.mark.asyncio
async def test_native_adapter_searches_semantic_edges_and_bm25_episodes():
    search_result = SimpleNamespace(
        edges=[SimpleNamespace(episodes=["ep-edge", "ep-shared"])],
        episodes=[SimpleNamespace(uuid="ep-shared"), SimpleNamespace(uuid="ep-bm25")],
    )
    sdk = SimpleNamespace(search_=AsyncMock(return_value=search_result))
    adapter = NativeGraphitiClient(sdk)

    result = await adapter.search_episode_uuids("scaled similarity", "workspace_hash", 10)

    assert result == ["ep-edge", "ep-shared", "ep-bm25"]
    _, config = sdk.search_.await_args.args[:2]
    assert {method.value for method in config.edge_config.search_methods} == {
        "bm25",
        "cosine_similarity",
    }
    assert [method.value for method in config.episode_config.search_methods] == ["bm25"]
    assert sdk.search_.await_args.kwargs["group_ids"] == ["workspace_hash"]


@pytest.mark.asyncio
async def test_graph_store_and_main_import_without_graphiti_core(monkeypatch):
    import app as app_pkg

    blocked_roots = ("graphiti_core", "numpy", "openai", "posthog")
    for name in list(sys.modules):
        if name in blocked_roots or any(name.startswith(f"{root}.") for root in blocked_roots):
            monkeypatch.setitem(sys.modules, name, None)
    for root in blocked_roots:
        monkeypatch.setitem(sys.modules, root, None)
    monkeypatch.setitem(sys.modules, "graphiti_core.nodes", None)

    for target in ("app.graphiti_client", "app.graph_store", "app.main"):
        original = sys.modules.get(target)
        monkeypatch.delitem(sys.modules, target, raising=False)
        attr = target.split(".", 1)[1]
        if original is not None:
            monkeypatch.setattr(app_pkg, attr, original, raising=False)

    graph_store_mod = importlib.import_module("app.graph_store")
    main_mod = importlib.import_module("app.main")

    assert main_mod.GraphitiResearchStore is graph_store_mod.GraphitiResearchStore
    with pytest.raises(RuntimeError, match="Optional dependency 'semantic'"):
        graph_store_mod.GraphitiResearchStore.connect("bolt://localhost:7687", "neo4j", "secret")

    class FakeEpisodeClient:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        async def prepare_episode(self, episode) -> None:
            return None

        async def add_episode(self, **kwargs: object) -> object:
            self.calls.append(dict(kwargs))
            return {"uuid": kwargs["uuid"]}

        async def build_indices_and_constraints(self) -> object:
            return None

        async def search_episode_uuids(self, query: str, group_id: str, limit: int) -> list[str]:
            return []

        async def close(self) -> object:
            return None

    fake_client = FakeEpisodeClient()
    store = graph_store_mod.GraphitiResearchStore(fake_client)
    results = await store.ingest_paper_version(
        workspace_id="slim-lab", paper=sample(), receipts=MemoryReceipts(),
    )
    assert len(results) == 2
    assert all(call["source"] == "json" for call in fake_client.calls)
