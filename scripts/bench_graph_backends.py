"""Compare the NetworkX graph with the experimental Rust graph binding.

The benchmark uses the same deterministic node/edge workload for both backends.
Rust heap bytes are the core's estimate; Python heap bytes come from tracemalloc,
so those memory measurements have different accounting methods and must not be
presented as an exact apples-to-apples process-RSS comparison.

Build the optional binding from rust/ctxflow-python before running this script.
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import platform
import random
import time
from datetime import datetime, timezone
import tracemalloc
from typing import Any

from ctxflow.graph import ContextGraph
from ctxflow.models import Edge, Node

try:
    import ctxflow_rust

    RustGraph = ctxflow_rust.Graph
except ImportError as exc:  # pragma: no cover - depends on optional native build
    raise SystemExit(
        "Rust graph binding is not built. See rust/ctxflow-python/README.md."
    ) from exc


_RELATIONS = ("follows", "derived_from", "causes", "mentions")
_MASK64 = (1 << 64) - 1


class _Lcg:
    def __init__(self, seed: int) -> None:
        self.state = seed

    def next(self) -> int:
        self.state = (
            self.state * 6364136223846793005 + 1442695040888963407
        ) & _MASK64
        return self.state >> 33


def _workload(nodes: int, degree: int) -> tuple[list[tuple[str, int]], list[tuple[str, str, str]]]:
    key = "node-{:08d}".format
    node_rows = [(key(i), i) for i in range(nodes)]
    rng = _Lcg(42)
    edge_rows = [
        (key(i), key(rng.next() % nodes), _RELATIONS[j % len(_RELATIONS)])
        for i in range(nodes)
        for j in range(degree)
    ]
    return node_rows, edge_rows


def _percentile(samples: list[float], percentile: float) -> float:
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    index = max(
        0,
        min(len(ordered) - 1, math.ceil(len(ordered) * percentile / 100) - 1),
    )
    return ordered[index]


def _python_build(
    nodes: list[tuple[str, int]], edges: list[tuple[str, str, str]]
) -> tuple[ContextGraph, float, int]:
    gc.collect()
    tracemalloc.start()
    baseline = tracemalloc.get_traced_memory()[0]
    started = time.perf_counter()
    graph = ContextGraph(backend="python")
    for key, timestamp in nodes:
        graph.add_node(Node(content="", id=key, timestamp=float(timestamp)))
    for source, target, relation in edges:
        graph.add_edge(Edge(source, target, relation_type=relation))
    elapsed = time.perf_counter() - started
    gc.collect()
    heap_bytes = tracemalloc.get_traced_memory()[0] - baseline
    tracemalloc.stop()
    return graph, elapsed, heap_bytes


def _rust_build_bulk(
    nodes: list[tuple[str, int]], edges: list[tuple[str, str, str]]
) -> tuple[Any, float]:
    graph = RustGraph(degree_cap=None)
    started = time.perf_counter()
    graph.bulk_load(nodes, edges)
    elapsed = time.perf_counter() - started
    return graph, elapsed


def _rust_build_per_record(
    nodes: list[tuple[str, int]], edges: list[tuple[str, str, str]]
) -> tuple[Any, float]:
    graph = RustGraph(degree_cap=None)
    started = time.perf_counter()
    for key, timestamp in nodes:
        graph.add_node(key, created_at=timestamp)
    for source, target, relation in edges:
        graph.add_edge(source, target, relation)
    elapsed = time.perf_counter() - started
    return graph, elapsed


def _measure_bfs(graph: Any, keys: list[str], queries: int) -> dict[str, float]:
    rng = random.Random(42)
    samples = []
    for _ in range(queries):
        key = keys[rng.randrange(len(keys))]
        started = time.perf_counter()
        graph.bfs_distances(key, 2)
        samples.append((time.perf_counter() - started) * 1000)
    return {
        "p50_ms": round(_percentile(samples, 50), 4),
        "p95_ms": round(_percentile(samples, 95), 4),
    }


def run(nodes: int, degree: int, queries: int) -> dict[str, Any]:
    if nodes < 1 or degree < 0 or queries < 1:
        raise ValueError("nodes and queries must be positive; degree must be non-negative")
    node_rows, edge_rows = _workload(nodes, degree)
    python_graph, python_ingest_s, python_heap = _python_build(node_rows, edge_rows)
    rust_bulk_graph, rust_bulk_ingest_s = _rust_build_bulk(node_rows, edge_rows)
    rust_graph, rust_ingest_s = _rust_build_per_record(node_rows, edge_rows)

    expected_counts = (python_graph.node_count, python_graph.edge_count)
    rust_counts = (rust_graph.node_count, rust_graph.edge_count)
    bulk_counts = (rust_bulk_graph.node_count, rust_bulk_graph.edge_count)
    if expected_counts != rust_counts or expected_counts != bulk_counts:
        raise RuntimeError(
            "Backend graph counts differ: "
            f"Python={expected_counts}, Rust per-record={rust_counts}, "
            f"Rust bulk={bulk_counts}"
        )

    keys = [key for key, _ in node_rows]
    for key in keys[: min(20, len(keys))]:
        expected = python_graph.bfs_distances(key, 2)
        if expected != rust_graph.bfs_distances(key, 2):
            raise RuntimeError(f"Per-record Rust BFS differs from Python at {key}")
        if expected != rust_bulk_graph.bfs_distances(key, 2):
            raise RuntimeError(f"Bulk Rust BFS differs from Python at {key}")

    return {
        "environment": {
            "run_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "ctxflow_rust_binding": ctxflow_rust.__version__,
        },
        "workload": {
            "nodes_requested": nodes,
            "degree": degree,
            "generated_edges": len(edge_rows),
            "nodes": python_graph.node_count,
            "edges": python_graph.edge_count,
            "bfs_queries": queries,
            "seed": 42,
        },
        "python_networkx": {
            "ingest_s": round(python_ingest_s, 4),
            "heap_bytes_tracemalloc": python_heap,
            "bfs": _measure_bfs(python_graph, keys, queries),
        },
        "rust_core_via_pyo3": {
            "per_record_ingest_s_including_ffi_calls": round(rust_ingest_s, 4),
            "bulk_ingest_s_including_binding_conversion": round(
                rust_bulk_ingest_s, 4
            ),
            "heap_bytes_core_estimate": rust_graph.heap_bytes(),
            "bfs": _measure_bfs(rust_graph, keys, queries),
        },
        "parity": {
            "node_and_edge_counts": True,
            "bfs_sample": True,
            "note": (
                "Per-record Rust includes one FFI call per node/edge; bulk Rust "
                "measures native batch ingestion. Rust does not store Python "
                "content/tags/embeddings. Rust heap_bytes is an internal estimate; "
                "Python uses tracemalloc."
            ),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", type=int, default=10_000)
    parser.add_argument("--degree", type=int, default=8)
    parser.add_argument("--queries", type=int, default=100)
    args = parser.parse_args()
    print(json.dumps(run(args.nodes, args.degree, args.queries), indent=2))


if __name__ == "__main__":
    main()
