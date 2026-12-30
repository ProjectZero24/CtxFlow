"""Four-layer context graph routing and Rust/Python backend parity."""

from __future__ import annotations

import pytest

from ctxflow.graph import ContextGraph, resolve_graph_backend
from ctxflow.models import CtxFlowConfig, Edge, Node
from ctxflow.vocabulary import (
    GraphLayer,
    RelationCategory,
    layer_for_relation,
    register_relation,
    relations_in_layer,
)


def _build(backend: str) -> ContextGraph:
    graph = ContextGraph(backend=backend)
    for node_id, content in (
        ("paper", "A paper"),
        ("claim", "A claim"),
        ("evidence", "Some evidence"),
        ("other", "Another note"),
    ):
        graph.add_node(Node(id=node_id, content=content, tags={node_id}))
    graph.add_edge(Edge("claim", "paper", relation_type="derived_from"))
    graph.add_edge(Edge("claim", "evidence", relation_type="supports", confidence=0.8))
    graph.add_edge(Edge("other", "claim", relation_type="supersedes"))
    graph.add_edge(Edge("claim", "other", relation_type="related_to"))
    return graph


def test_builtin_relations_are_routed_to_explicit_layers():
    assert layer_for_relation("supersedes") is GraphLayer.TEMPORAL
    assert layer_for_relation("follows") is GraphLayer.TEMPORAL
    assert layer_for_relation("derived_from") is GraphLayer.PROVENANCE
    assert layer_for_relation("cites") is GraphLayer.PROVENANCE
    assert layer_for_relation("supports") is GraphLayer.CAUSAL
    assert layer_for_relation("contradicts") is GraphLayer.CAUSAL
    assert layer_for_relation("related_to") is GraphLayer.ENTITY
    assert layer_for_relation("unregistered_relation") is GraphLayer.ENTITY
    assert "derived_from" in relations_in_layer(GraphLayer.PROVENANCE)
    assert "supports" in relations_in_layer("causal")


def test_graph_routes_edges_into_layers_and_reports_them():
    graph = _build("python")

    assert graph.layer_of("derived_from") is GraphLayer.PROVENANCE
    assert graph.layer_counts() == {
        "temporal": 1,
        "provenance": 1,
        "causal": 1,
        "entity": 1,
    }
    assert [e.relation_type for e in graph.edges_in_layer("temporal")] == [
        "supersedes"
    ]
    summary = graph.layer_summary()
    assert summary["provenance"]["relations"] == ["derived_from"]
    assert summary["causal"]["edges"] == 1
    report = graph.describe()
    assert report["backend"] == "python"
    assert report["layers"]["entity"]["relations"] == ["related_to"]


def test_custom_relation_layer_is_fixed_after_registration():
    register_relation(
        "replicates_routing_test",
        RelationCategory.RESEARCH,
        "Replicates a result",
        layer=GraphLayer.CAUSAL,
    )
    assert layer_for_relation("replicates_routing_test") is GraphLayer.CAUSAL
    with pytest.raises(ValueError, match="cannot move"):
        register_relation("replicates_routing_test", RelationCategory.RESEARCH, layer="entity")

    graph = ContextGraph(backend="python")
    graph.add_node(Node(id="a", content="a"))
    graph.add_node(Node(id="b", content="b"))
    graph.add_edge(Edge("a", "b", relation_type="replicates_routing_test"))
    assert graph.layer_counts()["causal"] == 1


def test_default_backend_prefers_rust_and_validates_choice():
    resolved = resolve_graph_backend()
    assert resolved in {"rust", "python"}
    with pytest.raises(ValueError):
        resolve_graph_backend("sqlite")
    with pytest.raises(ValueError):
        CtxFlowConfig(graph_backend="sqlite").validate()


def test_env_override_applies_when_auto_is_selected(monkeypatch):
    monkeypatch.setenv("CTXFLOW_GRAPH_BACKEND", "python")
    assert resolve_graph_backend() == "python"
    assert resolve_graph_backend("auto") == "python"
    graph = ContextGraph(backend="auto")
    assert graph.backend_name == "python"
    assert graph.uses_rust is False
    monkeypatch.setenv("CTXFLOW_GRAPH_BACKEND", "invalid")
    with pytest.raises(ValueError):
        resolve_graph_backend("auto")


def test_rust_and_python_backends_have_matching_graph_semantics():
    if resolve_graph_backend() != "rust":
        pytest.skip("ctxflow_rust extension is not built")
    rust = _build("rust")
    python = _build("python")

    assert rust.backend_name == "rust" and rust.uses_rust
    assert rust.node_count == python.node_count == 4
    assert rust.edge_count == python.edge_count == 4
    assert rust.layer_counts() == python.layer_counts()
    assert {e.relation_type for e in rust.get_edges_from("claim")} == {
        e.relation_type for e in python.get_edges_from("claim")
    }
    assert {e.relation_type for e in rust.get_edges_to("claim")} == {
        e.relation_type for e in python.get_edges_to("claim")
    }
    assert rust.out_degree("claim") == python.out_degree("claim")
    assert rust.in_degree("claim") == python.in_degree("claim")
    assert rust.bfs_distances("claim", 2) == python.bfs_distances("claim", 2)

    rust_chain = rust.trace_provenance("claim")
    python_chain = python.trace_provenance("claim")
    assert [step.node.id for step in rust_chain.steps] == [
        step.node.id for step in python_chain.steps
    ]
    assert [node.id for node, _ in rust_chain.contradictions] == [
        node.id for node, _ in python_chain.contradictions
    ]
    rust_edge = rust.get_edges_between("claim", "evidence")[0]
    python_edge = python.get_edges_between("claim", "evidence")[0]
    assert (rust_edge.confidence, rust_edge.created_by) == (
        python_edge.confidence,
        python_edge.created_by,
    )

    # Removal and mutation parity.
    assert rust.remove_edge("claim", "paper", "derived_from") is not None
    assert python.remove_edge("claim", "paper", "derived_from") is not None
    assert rust.edge_count == python.edge_count == 3
    assert rust.remove_node("other") is not None
    assert python.remove_node("other") is not None
    assert rust.node_count == python.node_count == 3
    assert rust.edge_count == python.edge_count == 1
    assert rust.trace_provenance("missing").steps == []


def test_removing_all_parallel_edges_matches_across_backends():
    if resolve_graph_backend() != "rust":
        pytest.skip("ctxflow_rust extension is not built")
    for backend in ("rust", "python"):
        graph = ContextGraph(backend=backend)
        graph.add_node(Node(id="a", content="a"))
        graph.add_node(Node(id="b", content="b"))
        graph.add_edge(Edge("a", "b", relation_type="cites"))
        graph.add_edge(Edge("a", "b", relation_type="supports"))
        assert graph.edge_count == 2
        assert graph.remove_edge("a", "b") is not None
        assert graph.edge_count == 0
        assert graph.get_edges_between("a", "b") == []


def test_unregistered_relation_routes_to_entity_on_both_backends():
    if resolve_graph_backend() != "rust":
        pytest.skip("ctxflow_rust extension is not built")
    for backend in ("rust", "python"):
        graph = ContextGraph(backend=backend)
        graph.add_node(Node(id="a", content="a"))
        graph.add_node(Node(id="b", content="b"))
        graph.add_edge(
            Edge("a", "b", relation_type="invented_unregistered_relation")
        )
        assert graph.layer_counts()["entity"] == 1
