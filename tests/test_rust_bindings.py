"""Parity checks for the optional Rust graph binding."""

from __future__ import annotations

import pytest

rust_ctxflow = pytest.importorskip("ctxflow_rust")

from ctxflow.graph import ContextGraph
from ctxflow.models import Edge, Node


def test_rust_binding_matches_python_graph_subset():
    python_graph = ContextGraph(backend="python")
    rust_graph = rust_ctxflow.Graph(degree_cap=None)
    node_rows = [(f"n{i}", i) for i in range(5)]
    edge_rows = [
        ("n0", "n1", "derived_from"),
        ("n1", "n2", "derived_from"),
        ("n2", "n3", "related_to"),
        ("n4", "n0", "follows"),
    ]

    for key, timestamp in node_rows:
        python_graph.add_node(
            Node(content="", id=key, timestamp=float(timestamp))
        )
    for source, target, relation in edge_rows:
        python_graph.add_edge(Edge(source, target, relation_type=relation))

    rust_graph.bulk_load(node_rows, edge_rows)

    assert rust_graph.node_count == python_graph.node_count
    assert rust_graph.edge_count == python_graph.edge_count
    per_record = rust_ctxflow.Graph(degree_cap=None)
    for key, timestamp in node_rows:
        per_record.add_node(key, created_at=timestamp)
    for source, target, relation in edge_rows:
        assert per_record.add_edge(source, target, relation) is True
    assert per_record.node_count == python_graph.node_count
    assert per_record.edge_count == python_graph.edge_count
    for key, _ in node_rows:
        assert rust_graph.bfs_distances(key, 3) == python_graph.bfs_distances(
            key, 3
        )
        assert per_record.bfs_distances(key, 3) == python_graph.bfs_distances(
            key, 3
        )
    assert rust_graph.add_edge("n0", "n1", "derived_from") is True
    assert rust_graph.edge_count == python_graph.edge_count
    assert rust_graph.add_edge("n0", "missing", "related_to") is False
    assert rust_graph.remove_edge("n0", "n1", "derived_from") == 1
    assert rust_graph.remove_node("n3") is True
    assert rust_graph.node_count == python_graph.node_count - 1


def test_rust_binding_exposes_layers_and_edge_queries():
    rust_ctxflow = pytest.importorskip("ctxflow_rust")
    graph = rust_ctxflow.Graph(degree_cap=None)
    graph.add_node("a", created_at=1)
    graph.add_node("b", created_at=2)
    graph.add_edge("a", "b", "derived_from", weight=0.5, confidence=0.9)
    graph.add_edge("a", "b", "supports")

    assert graph.has_node("a") and not graph.has_node("missing")
    assert graph.has_edge("a", "b", "derived_from")
    assert graph.out_degree("a") == 2 and graph.in_degree("b") == 2
    assert graph.layer_counts() == {
        "temporal": 0,
        "provenance": 1,
        "causal": 1,
        "entity": 0,
    }
    assert graph.relation_layer("derived_from") == "provenance"
    [row] = graph.edges_between("a", "b")[:1]
    assert row[0] == "a" and row[1] == "b"
    assert len(graph.edges_from("a")) == 2
    assert len(graph.edges_to("b")) == 2

    graph.register_relation("replicates", "causal", "research", "Replicates")
    assert graph.relation_layer("replicates") == "causal"
    graph.add_node("c", created_at=3)
    graph.add_edge("a", "c", "replicates")
    assert graph.layer_counts()["causal"] == 2
