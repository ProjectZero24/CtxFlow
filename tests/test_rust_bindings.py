"""Parity checks for the optional Rust graph binding."""

from __future__ import annotations

import pytest

rust_ctxflow = pytest.importorskip("ctxflow_rust")

from ctxflow.graph import ContextGraph
from ctxflow.models import Edge, Node


def test_rust_binding_matches_python_graph_subset():
    python_graph = ContextGraph()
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
