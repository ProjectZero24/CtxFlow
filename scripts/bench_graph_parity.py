"""Extended parity sweep: Python ContextGraph vs the optional Rust binding.

Unlike ``tests/test_rust_bindings.py`` (a small fixed fixture), this script
compares a larger randomized workload across counts, BFS, provenance, and
mutation operations. It exits non-zero on the first mismatch.

Provenance is compared as a set because the two backends do not guarantee the
same step order; the number of order-only mismatches is reported, not failed.

Usage:
    $env:PYTHONPATH = "src"
    python scripts\\bench_graph_parity.py --nodes 400 --edges 1600
"""

from __future__ import annotations

import argparse
import random
import sys

from ctxflow.graph import ContextGraph
from ctxflow.models import Edge, Node

try:
    import ctxflow_rust
except ImportError as exc:  # pragma: no cover - depends on optional native build
    raise SystemExit(
        "Rust graph binding is not built. See rust/ctxflow-python/README.md."
    ) from exc

_RELATIONS = (
    "follows",
    "derived_from",
    "causes",
    "mentions",
    "supersedes",
    "contradicts",
)


def run(nodes: int, edges: int, seed: int) -> None:
    if nodes < 1 or edges < 0:
        raise ValueError("nodes must be positive; edges must be non-negative")

    rng = random.Random(seed)
    node_ids = [f"n{i:04d}" for i in range(nodes)]

    py = ContextGraph(backend="python")
    rs = ctxflow_rust.Graph(degree_cap=None)
    for i, key in enumerate(node_ids):
        py.add_node(Node(content=f"c{i}", id=key, timestamp=float(i)))
        rs.add_node(key, created_at=i)

    for _ in range(edges):
        source, target = rng.choice(node_ids), rng.choice(node_ids)
        relation = rng.choice(_RELATIONS)
        py_ok = py.add_edge(Edge(source, target, relation_type=relation))
        rs_ok = rs.add_edge(source, target, relation)
        assert py_ok == rs_ok, (source, target, relation, py_ok, rs_ok)

    assert py.node_count == rs.node_count, (py.node_count, rs.node_count)
    assert py.edge_count == rs.edge_count, (py.edge_count, rs.edge_count)
    print(f"counts ok: nodes={py.node_count} edges={py.edge_count}")

    bfs_checks = 0
    for key in node_ids:
        for depth in (0, 1, 2, 3):
            assert py.bfs_distances(key, depth) == rs.bfs_distances(key, depth), (
                key,
                depth,
            )
            bfs_checks += 1
    print(f"bfs ok: {bfs_checks} comparisons")

    assert py.bfs_distances("missing", 2) == rs.bfs_distances("missing", 2) == {}
    py_missing = py.add_edge(Edge("n0000", "missing"))
    rs_missing = rs.add_edge("n0000", "missing")
    assert py_missing is False and rs_missing is False, (py_missing, rs_missing)
    print("missing-node behavior ok")

    prov_checks = 0
    order_mismatches = 0
    for key in node_ids[: min(120, nodes)]:
        chain = py.trace_provenance(key, max_depth=10)
        py_keys = [step.node.id for step in chain.steps]
        rs_keys = rs.trace_provenance(key, 10)
        assert set(py_keys) == set(rs_keys), (
            key,
            sorted(set(py_keys) ^ set(rs_keys)),
        )
        if py_keys != rs_keys:
            order_mismatches += 1
        prov_checks += 1
    print(
        f"provenance set parity ok: {prov_checks} comparisons "
        f"({order_mismatches} differ only in step order)"
    )

    removed = 0
    for _ in range(min(200, edges)):
        source, target = rng.choice(node_ids), rng.choice(node_ids)
        relation = rng.choice(_RELATIONS)
        py_removed = py.remove_edge(source, target, relation)
        rs_removed = rs.remove_edge(source, target, relation)
        assert (py_removed is None) == (rs_removed == 0), (
            source,
            target,
            relation,
            py_removed,
            rs_removed,
        )
        removed += rs_removed
    assert py.edge_count == rs.edge_count, (py.edge_count, rs.edge_count)
    print(f"remove_edge ok: removed={removed} edges={py.edge_count}")

    for key in node_ids[: min(50, nodes)]:
        assert py.remove_node(key) is not None
        assert rs.remove_node(key) is True
    assert py.node_count == rs.node_count, (py.node_count, rs.node_count)
    for key in node_ids[min(50, nodes): min(250, nodes)]:
        assert py.bfs_distances(key, 3) == rs.bfs_distances(key, 3), key
    print(f"remove_node ok: nodes={py.node_count} edges={py.edge_count}")
    print("ALL EXTRA PARITY CHECKS PASSED")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", type=int, default=400)
    parser.add_argument("--edges", type=int, default=1600)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    try:
        run(args.nodes, args.edges, args.seed)
    except AssertionError as exc:
        print(f"PARITY FAILURE: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
