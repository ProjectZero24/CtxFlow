# Python binding

This package exposes the Rust graph core as `ctxflow_rust.Graph`.
`ctxflow.graph.ContextGraph` uses it by default for topology and traversal when
available (`CTXFLOW_GRAPH_BACKEND=auto`), falling back to NetworkX otherwise.
It exposes the layer-aware surface: edge queries, degree, layer registration
and counts, BFS and provenance traversal. Node text, tags, embeddings and edge
payload metadata stay in Python.

## Build on Windows

From the repository root, in the VM with Rust installed:

```powershell
python -m pip install maturin
python -m pip install .\rust\ctxflow-python
```

The optional package uses a separate Maturin project so the ordinary CtxFlow
Python installation does not require Rust. The extension supports nodes,
edges, layer routing, degree/edge queries, BFS and provenance traversal. It
does not store text, tags, summaries, embeddings or arbitrary edge metadata;
those remain in Python.

## Verify and compare

```powershell
cargo test --manifest-path .\rust\Cargo.toml
$env:PYTHONPATH = "src"
python scripts\bench_graph_backends.py --nodes 10000 --degree 8 --queries 100
```

The benchmark checks node/edge counts and sampled BFS results before reporting
ingest and query latency. Rust heap use is the core's internal estimate; Python
heap use is measured by `tracemalloc`, so memory numbers use different
accounting methods. The standalone Rust `mem_bench` example uses a counting
allocator for a separate, exact Rust-side measurement.
