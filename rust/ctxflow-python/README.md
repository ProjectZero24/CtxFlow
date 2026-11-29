# Experimental Python binding

This package exposes the Rust graph core as an optional `ctxflow_rust.Graph`.
It does not replace `ctxflow.graph.ContextGraph` in the application.

## Build on Windows

From the repository root, in the VM with Rust installed:

```powershell
python -m pip install maturin
python -m pip install .\rust\ctxflow-python
```

The optional package uses a separate Maturin project so the ordinary CtxFlow
Python installation does not require Rust. The extension supports nodes, edges,
supersession-compatible relations, BFS and provenance traversal. It does not
store text, tags, summaries or embeddings; tag retrieval and full
`ContextGraph` parity are out of scope for this prototype.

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
