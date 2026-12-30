"""Tests for pluggable hybrid retrieval (core ingest + query)."""

from __future__ import annotations

import math
import re

import pytest

from ctxflow import CtxFlow, CtxFlowConfig
from ctxflow.models import Edge, Node, NodeStatus
from ctxflow.retrieval import (
    EdgeProposal,
    RetrievalService,
    SimilarityMatch,
    create_sync_embedder,
    tokenize,
)


class ConceptEmbedder:
    """Small deterministic embedder with hand-assigned concept dimensions."""

    model = "concept-test"
    dimension = 6

    CONCEPTS = {
        "car": (0, 1.0),
        "automobile": (0, 1.0),
        "vehicle": (0, 1.0),
        "ocean": (1, 1.0),
        "sea": (1, 1.0),
        "red": (2, 1.0),
        "fast": (3, 1.0),
        "blue": (4, 1.0),
        "slow": (5, 1.0),
    }

    def __init__(self) -> None:
        self.calls = 0

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for token in re.findall(r"[a-z0-9]+", text.lower()):
            concept = self.CONCEPTS.get(token)
            if concept is not None:
                vector[concept[0]] += concept[1]
        norm = math.sqrt(sum(value * value for value in vector))
        if norm:
            vector = [value / norm for value in vector]
        return vector

    async def embed(self, text: str) -> list[float]:
        self.calls += 1
        return self._vector(text)

    async def embed_many(self, texts):
        self.calls += len(texts)
        return [self._vector(text) for text in texts]


class FailingEmbedder:
    model = "failing"
    dimension = 4

    async def embed(self, text: str) -> list[float]:
        raise RuntimeError("embedding backend offline")

    async def embed_many(self, texts):
        raise RuntimeError("embedding backend offline")


class TypedEdgeProposer:
    def __init__(self) -> None:
        self.seen: list[SimilarityMatch] = []

    def propose(self, node, matches):
        self.seen = list(matches)
        return [
            EdgeProposal(
                target_id=matches[0].node.id,
                relation_type="supports",
                confidence=0.8,
                weight=0.9,
                metadata={"evidence": "test"},
                created_by="llm",
            ),
            EdgeProposal(target_id="does-not-exist", relation_type="causes"),
        ]


class RaisingProposer:
    def propose(self, node, matches):
        raise RuntimeError("proposer failed")


# ---------------------------------------------------------------------------
# Config + embedder plumbing
# ---------------------------------------------------------------------------


class TestConfigAndEmbedders:
    def test_hybrid_defaults(self):
        config = CtxFlowConfig()
        assert config.retrieval_mode == "hybrid"
        assert config.embedding_backend == "hash"
        assert config.embedding_enabled is True
        assert config.rrf_k == 60
        config.validate()

    @pytest.mark.parametrize(
        "kwargs, match",
        [
            ({"retrieval_mode": "semantic"}, "retrieval_mode"),
            ({"embedding_backend": "openai"}, "embedding_backend"),
            ({"rrf_k": 0}, "rrf_k"),
            ({"bm25_k1": 0.0}, "bm25_k1"),
            ({"bm25_b": 1.5}, "bm25_b"),
        ],
    )
    def test_invalid_retrieval_config(self, kwargs, match):
        with pytest.raises(ValueError, match=match):
            CtxFlowConfig(**kwargs).validate()

    def test_hash_backend_is_default_embedder(self):
        ctx = CtxFlow()
        assert ctx.retrieval.dense_available
        assert ctx.retrieval.embedder_model == "hash-v1"
        node_id = ctx.ingest("alpha bravo charlie")
        node = ctx.graph.get_node(node_id)
        assert node is not None
        assert node.embedding is not None
        assert len(node.embedding) == 384
        assert all(math.isfinite(value) for value in node.embedding)

    def test_auto_backend_falls_back_to_hash(self, monkeypatch):
        import ctxflow.retrieval as retrieval_module
        from ctxflow.memory import embeddings as embeddings_module

        def unavailable(*args, **kwargs):
            raise RuntimeError("sentence-transformers missing")

        retrieval_module._EMBEDDER_CACHE.clear()
        monkeypatch.setattr(embeddings_module, "LocalBGEEmbedder", unavailable)
        try:
            embedder = create_sync_embedder("auto", "")
            assert embedder.model == "hash-v1"
        finally:
            retrieval_module._EMBEDDER_CACHE.clear()

    def test_explicit_bge_failure_degrades_to_lexical(self, monkeypatch):
        import ctxflow.retrieval as retrieval_module
        from ctxflow.memory import embeddings as embeddings_module

        def unavailable(*args, **kwargs):
            raise RuntimeError("sentence-transformers missing")

        retrieval_module._EMBEDDER_CACHE.clear()
        monkeypatch.setattr(embeddings_module, "LocalBGEEmbedder", unavailable)
        try:
            config = CtxFlowConfig(embedding_backend="bge")
            ctx = CtxFlow(config=config)
            assert not ctx.retrieval.dense_available
            node_id = ctx.ingest("alpha bravo", tags={"alpha", "bravo"})
            assert ctx.graph.get_node(node_id).embedding is None
            results = ctx.query("alpha", k=1)
            assert results[0].node.id == node_id
            assert results[0].score_breakdown["dense"] == 0.0
        finally:
            retrieval_module._EMBEDDER_CACHE.clear()

    @pytest.mark.asyncio
    async def test_sync_embedder_works_inside_running_loop(self):
        ctx = CtxFlow(embedder=ConceptEmbedder())
        car = ctx.ingest("The car is red.", tags={"car"})
        ctx.ingest("The ocean is blue.", tags={"ocean"})
        results = ctx.query("automobile", k=1)
        assert results[0].node.id == car


# ---------------------------------------------------------------------------
# Query behaviour
# ---------------------------------------------------------------------------


class TestHybridQuery:
    def test_dense_signal_recalls_paraphrase_without_tag_overlap(self):
        ctx = CtxFlow(embedder=ConceptEmbedder())
        car = ctx.ingest("The car is red.", tags={"car", "red"})
        ocean = ctx.ingest("The ocean is blue.", tags={"ocean", "blue"})

        results = ctx.query("automobile", k=2)
        assert results[0].node.id == car
        breakdown = results[0].score_breakdown
        assert breakdown["tag_overlap"] == 0.0
        assert breakdown["lexical"] == 0.0
        assert breakdown["dense"] > 0.5
        assert breakdown["relevance"] > 0.0

        ocean_breakdown = results[1].score_breakdown
        assert results[1].node.id == ocean
        assert ocean_breakdown["dense"] == 0.0

    def test_hybrid_breakdown_keys_and_superseded_filtering(self):
        ctx = CtxFlow(embedder=ConceptEmbedder())
        old = ctx.ingest("The car is red.", tags={"car"})
        new = ctx.ingest("The car is blue.", tags={"car"})
        ctx.graph.get_node(old).status = NodeStatus.SUPERSEDED

        results = ctx.query("car", k=5)
        assert [result.node.id for result in results] == [new]
        breakdown = results[0].score_breakdown
        for key in (
            "tag_overlap",
            "lexical",
            "dense",
            "relevance",
            "recency",
            "proximity",
        ):
            assert key in breakdown
        assert breakdown["tag_overlap"] == pytest.approx(0.5)
        assert breakdown["lexical"] > 0.0
        assert breakdown["dense"] > 0.0

        included = ctx.query("car", k=5, include_superseded=True)
        assert {result.node.id for result in included} == {old, new}

    def test_explicit_weights_keep_legacy_lexical_formula(self):
        ctx = CtxFlow(embedder=ConceptEmbedder())
        car = ctx.ingest("The car is red.", tags={"car"})
        ctx.ingest("The ocean is blue.", tags={"ocean"})

        results = ctx.query(
            "car", k=2, weights=(1.0, 0.0, 0.0)
        )
        assert results[0].node.id == car
        breakdown = results[0].score_breakdown
        assert set(breakdown) == {"tag_overlap", "recency", "proximity"}
        assert results[0].score == pytest.approx(breakdown["tag_overlap"])

    def test_lazy_node_embedding_for_direct_graph_inserts(self):
        ctx = CtxFlow(embedder=ConceptEmbedder())
        node = Node(content="The car is red.", tags={"car"}, id="direct")
        ctx.graph.add_node(node)
        assert node.embedding is None

        results = ctx.query("automobile", k=1)
        assert results[0].node.id == "direct"
        assert node.embedding is not None
        assert len(node.embedding) == 6

    def test_runtime_dense_failure_falls_back_without_raising(self):
        ctx = CtxFlow(embedder=FailingEmbedder())
        first = ctx.ingest("alpha bravo", tags={"alpha", "bravo"})
        second = ctx.ingest("bravo charlie", tags={"bravo", "charlie"})
        assert ctx.graph.get_node(first).embedding is None
        assert ctx.graph.get_node(second).embedding is None

        results = ctx.query("bravo", k=2)
        assert len(results) == 2
        assert all(result.score_breakdown["dense"] == 0.0 for result in results)
        assert any(
            edge.relation_type == "related_to"
            for edge in ctx.graph.get_edges_from(second)
        )

    def test_lexical_mode_keeps_original_jaccard_scoring_and_no_embeddings(self):
        config = CtxFlowConfig(retrieval_mode="lexical")
        ctx = CtxFlow(config=config)
        first = ctx.ingest("alpha bravo charlie", tags={"alpha", "bravo"})
        second = ctx.ingest("bravo charlie delta", tags={"bravo", "charlie"})
        assert ctx.graph.get_node(first).embedding is None
        assert ctx.graph.get_node(second).embedding is None

        edges = ctx.graph.get_edges_from(second)
        assert len(edges) == 1
        assert edges[0].relation_type == "related_to"
        # Extractor tags include all content words, so the tag sets are
        # {alpha, bravo, charlie} vs {bravo, charlie, delta}: Jaccard 2/4.
        assert edges[0].weight == pytest.approx(0.5)
        assert edges[0].created_by == "rule"

        results = ctx.query("alpha bravo", k=2)
        breakdown = results[0].score_breakdown
        assert set(breakdown) == {"tag_overlap", "recency", "proximity"}
        assert results[0].node.id == first

    def test_embedding_disabled_uses_lexical_fallback(self):
        config = CtxFlowConfig(embedding_enabled=False)
        ctx = CtxFlow(config=config, embedder=ConceptEmbedder())
        node_id = ctx.ingest("The car is red.", tags={"car"})
        assert ctx.graph.get_node(node_id).embedding is None
        results = ctx.query("car", k=1)
        assert "relevance" not in results[0].score_breakdown

    def test_embedding_preserved_through_serialization(self, tmp_path):
        ctx = CtxFlow(embedder=ConceptEmbedder())
        car = ctx.ingest("The car is red.", tags={"car"})
        original = list(ctx.graph.get_node(car).embedding)
        path = str(tmp_path / "hybrid.json")
        ctx.export(path)

        restored = CtxFlow(embedder=ConceptEmbedder())
        restored.import_(path)
        loaded = restored.graph.get_node(car)
        assert loaded.embedding == pytest.approx(original)
        assert restored.query("automobile", k=1)[0].node.id == car


# ---------------------------------------------------------------------------
# Hybrid ingest linking + edge proposals
# ---------------------------------------------------------------------------


class TestHybridLinking:
    def test_semantic_neighbour_is_linked_with_breakdown_metadata(self):
        ctx = CtxFlow(embedder=ConceptEmbedder())
        first = ctx.ingest("The car is red.", tags={"car", "red"})
        second = ctx.ingest("The automobile is fast.", tags={"automobile", "fast"})
        ctx.ingest("The ocean is blue.", tags={"ocean", "blue"})

        edges = [
            edge
            for edge in ctx.graph.get_edges_from(second)
            if edge.relation_type == "related_to"
        ]
        assert len(edges) == 1
        edge = edges[0]
        assert edge.target_id == first
        assert edge.weight > 0.0
        assert edge.created_by == "hybrid"
        assert edge.metadata["embedding_model"] == "concept-test"
        assert edge.metadata["dense"] > 0.0
        assert edge.metadata["similarity"] == pytest.approx(edge.weight)

    def test_custom_edge_proposer_controls_relation_and_filters_targets(self):
        proposer = TypedEdgeProposer()
        ctx = CtxFlow(embedder=ConceptEmbedder(), edge_proposer=proposer)
        first = ctx.ingest("The car is red.", tags={"car"})
        second = ctx.ingest("The automobile is fast.", tags={"automobile"})

        assert proposer.seen and proposer.seen[0].node.id == first
        edges = ctx.graph.get_edges_from(second)
        assert len(edges) == 1
        edge = edges[0]
        assert edge.relation_type == "supports"
        assert edge.weight == pytest.approx(0.9)
        assert edge.confidence == pytest.approx(0.8)
        assert edge.created_by == "llm"
        assert edge.metadata["evidence"] == "test"
        assert "similarity" in edge.metadata
        assert all(
            target != "does-not-exist"
            for target in [edge.target_id]
        )

    def test_edge_proposer_failure_falls_back_to_similarity_edges(self):
        ctx = CtxFlow(
            embedder=ConceptEmbedder(), edge_proposer=RaisingProposer()
        )
        first = ctx.ingest("The car is red.", tags={"car"})
        second = ctx.ingest("The automobile is fast.", tags={"automobile"})
        edges = ctx.graph.get_edges_from(second)
        assert len(edges) == 1
        assert edges[0].relation_type == "related_to"
        assert edges[0].target_id == first

    def test_min_similarity_filters_unrelated_nodes(self):
        ctx = CtxFlow(embedder=ConceptEmbedder())
        ctx.ingest("The car is red.", tags={"car"})
        unrelated = ctx.ingest("Zebras gallop quickly.", tags={"zebra"})
        assert ctx.graph.get_edges_from(unrelated) == []


# ---------------------------------------------------------------------------
# BM25 / contradiction candidate integration
# ---------------------------------------------------------------------------


class TestLexicalSignalsAndContradiction:
    def test_bm25_prefers_rare_term_and_document_coverage(self):
        service = RetrievalService(CtxFlowConfig(retrieval_mode="lexical"))
        nodes = [
            Node(id="a", content="graph memory", tags=set()),
            Node(id="b", content="graph graph graph", tags=set()),
            Node(id="c", content="memory retrieval", tags=set()),
        ]
        scores = service.lexical_scores(nodes, "retrieval")
        assert set(scores) == {"c"}
        scores = service.lexical_scores(nodes, "graph memory")
        assert scores["a"] > scores["b"]
        assert scores["a"] > scores["c"]

    def test_contradiction_candidates_use_hybrid_similarity(self):
        config = CtxFlowConfig(
            contradiction_detection=True,
            contradiction_similarity_threshold=0.3,
        )
        llm = lambda *_args, **_kwargs: (
            '{"relation": "unrelated", "confidence": 0.0, "evidence": ""}'
        )
        ctx = CtxFlow(config=config, embedder=ConceptEmbedder(), llm=llm)
        existing = ctx.ingest("The car is red.", tags={"car", "red"})
        candidate = Node(
            content="The automobile is fast.",
            tags={"automobile", "fast"},
        )
        found = ctx.contradiction_detector.find_candidates(
            ctx.graph, candidate
        )
        assert [node.id for node in found] == [existing]

    def test_tokenize_and_find_similar_deterministic_tie_break(self):
        assert tokenize("Hello, World! 42") == ["hello", "world", "42"]
        service = RetrievalService(CtxFlowConfig(retrieval_mode="lexical"))
        graph = CtxFlow(embedder=ConceptEmbedder()).graph
        graph.add_node(Node(content="alpha beta", id="b", tags=set()))
        graph.add_node(Node(content="alpha beta", id="a", tags=set()))
        matches = service.find_similar(
            graph,
            Node(content="alpha beta", id="query", tags=set()),
            k=2,
            min_similarity=0.0,
        )
        assert [match.node.id for match in matches] == ["a", "b"]
        # Token Jaccard is 1.0 and tag Jaccard is 0 (no tags): lexical fusion
        # weights token similarity at 0.6.
        assert matches[0].score == pytest.approx(0.6)
        assert matches[0].as_breakdown()["lexical"] == pytest.approx(1.0)
