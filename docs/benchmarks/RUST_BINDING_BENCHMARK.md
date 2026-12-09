# Rust Python Binding vs Python Graph — Benchmark Report

**Date:** 2026-11-29
**Commit:** `b4debc6fe0b23506710a9cd6a41d1919f5891ae0`
**Verdict:** The Rust core is **~12–16× faster at ingest** and uses **~4× less
traced/estimated heap**, while **BFS is at parity** (differences fall inside
run-to-run noise). Functional parity holds for node/edge counts, BFS, and
mutation operations. Provenance traversal returns the same node set but a
different step order.

This report only covers the experimental `ctxflow_rust` PyO3 binding. It does
not claim the Rust core is a drop-in replacement for `ContextGraph`: the
binding does not store text, tags, summaries, or embeddings, and tag retrieval
is out of scope.

---

## 1. Environment

| Item | Value |
|---|---|
| CPU | AMD Ryzen 7 7435HS, 8 cores / 16 threads, 3.1 GHz base |
| RAM | 25,439,199,232 bytes (~23.7 GiB) |
| OS | Windows 11 Home Single Language, build 10.0.26200 |
| Python | 3.13.7 (Anaconda build, MSC v.1929 64-bit) |
| Rust | 1.100.0 |
| Cargo | 1.100.0 |
| Maturin | 1.16.0 |
| Binding | `ctxflow-rust` 0.1.0 (`cp313-cp313-win_amd64`) |

The binding was built with:

```powershell
python -m pip install maturin
python -m pip install .\rust\ctxflow-python --no-build-isolation
```

---

## 2. Method

### Workload

`scripts/bench_graph_backends.py` generates a deterministic workload from a
64-bit LCG seeded with `42`:

- Node keys: `node-00000000` … `node-{n-1}`
- Each node has `degree=8` outgoing edges to random targets
- Relation types cycle through `follows`, `derived_from`, `causes`, `mentions`
- Duplicate `(source, target, relation)` triples collapse on both backends

### What is timed

| Phase | Python | Rust |
|---|---|---|
| Ingest | `add_node` + `add_edge` per record | per-record `add_node`/`add_edge` (one FFI call each) **and** `bulk_load` (one FFI call, native loop) |
| BFS | `bfs_distances(key, 2)` for 100 random keys | same |
| Memory | `tracemalloc` delta around the build | `graph.heap_bytes()` internal core estimate |

Before reporting, the script asserts that node counts, edge counts, and BFS
results for the first 20 keys match across Python, per-record Rust, and bulk
Rust. A mismatch aborts the run instead of producing a number.

Each configuration was run **3 times**; tables report the **median**. Raw
per-run JSON is in `out/rust_bench_*.json`.

### Reproduce

```powershell
$env:PYTHONPATH = "src"
python scripts\bench_graph_backends.py --nodes 10000 --degree 8 --queries 100
python scripts\bench_graph_backends.py --nodes 25000 --degree 8 --queries 100
python scripts\bench_graph_backends.py --nodes 50000 --degree 8 --queries 100
```

---

## 3. Results

### 3.1 Ingest

| Scale | Edges (unique) | Python NetworkX | Rust per-record | Rust bulk | Speedup (per-record) | Speedup (bulk) |
|---:|---:|---:|---:|---:|---:|---:|
| 10,000 | 79,998 | 2.458 s | 0.189 s | 0.154 s | **13.0×** | **15.9×** |
| 25,000 | 199,994 | 6.082 s | 0.515 s | 0.417 s | **11.8×** | **14.6×** |
| 50,000 | 399,995 | 13.217 s | 1.082 s | 0.883 s | **12.2×** | **15.0×** |

Throughput over nodes + unique edges:

| Scale | Ops | Python | Rust per-record | Rust bulk |
|---:|---:|---:|---:|---:|
| 10,000 | 89,998 | 36.6k ops/s | 477.4k ops/s | 583.3k ops/s |
| 25,000 | 224,994 | 37.0k ops/s | 437.3k ops/s | 539.0k ops/s |
| 50,000 | 449,995 | 34.0k ops/s | 416.0k ops/s | 509.9k ops/s |

Python ingest scales linearly with workload size. Rust per-record throughput
drops slightly at larger sizes (likely cache pressure); bulk load degrades less.
The per-record Rust figure includes Python→Rust conversion and one FFI call per
record, so the bulk number is the closer measure of native core throughput.

### 3.2 BFS (depth 2, 100 random start nodes)

| Scale | Python p50 | Rust p50 | Python p95 | Rust p95 |
|---:|---:|---:|---:|---:|
| 10,000 | 0.2155 ms | 0.1907 ms | 0.3641 ms | 0.3913 ms |
| 25,000 | 0.2310 ms | 0.2114 ms | 0.4256 ms | 0.3077 ms |
| 50,000 | 0.2401 ms | 0.2415 ms | 0.3547 ms | 0.3547 ms |

Per-run spread:

| Scale | Python p50 range | Rust p50 range | Python p95 range | Rust p95 range |
|---:|---|---|---|---|
| 10,000 | 0.2155–0.2422 | 0.1841–0.2618 | 0.3353–0.3737 | 0.2837–0.4127 |
| 25,000 | 0.2306–0.2753 | 0.2107–0.2501 | 0.3558–0.4405 | 0.3076–0.4642 |
| 50,000 | 0.2314–0.2443 | 0.2363–0.2471 | 0.3492–0.3762 | 0.3414–0.3669 |

**Interpretation:** BFS is effectively at parity. The median deltas (Rust 0–12%
faster at p50, mixed at p95) are smaller than the per-run spread. There is no
consistent BFS win to claim here.

### 3.3 Memory

| Scale | Python (`tracemalloc`) | Rust (`heap_bytes` estimate) | Ratio |
|---:|---:|---:|---:|
| 10,000 | 56,408,533 B (53.8 MiB) | 14,280,832 B (13.6 MiB) | 3.95× |
| 25,000 | 142,341,101 B (135.7 MiB) | 35,380,944 B (33.7 MiB) | 4.02× |
| 50,000 | 284,701,757 B (271.5 MiB) | 70,752,176 B (67.5 MiB) | 4.02× |

**Caveat:** these are different accounting methods. Python is measured with
`tracemalloc`; Rust is the core's internal estimate. The consistent ~4× ratio
is suggestive, not a process-RSS comparison. The Rust core also stores less
data per node (no content, tags, or embeddings), so part of the gap is scope,
not implementation efficiency.

---

## 4. Correctness Evidence

### 4.1 Repository parity test

```
tests/test_rust_bindings.py .                                            [100%]
============================== 1 passed in 2.95s ==============================
```

Raw output: `out/rust_parity_pytest.txt`

This test covers bulk and per-record ingest, node/edge counts, BFS, `add_edge`
with a missing endpoint, `remove_edge`, and `remove_node`.

### 4.2 Extended parity sweep

Script: `scripts/bench_graph_parity.py`
Raw output: `out/rust_parity_sweep.txt`

Workload: 400 nodes, 1,600 random edges, 6 relation types, seed 7.

```powershell
$env:PYTHONPATH = "src"
python scripts\bench_graph_parity.py --nodes 400 --edges 1600
```

| Check | Result |
|---|---|
| Node/edge counts | match (`400` nodes, `1,600` edges) |
| BFS depths 0–3, all 400 nodes | 1,600/1,600 comparisons match |
| Missing-node BFS | both return `{}` |
| `add_edge` to missing node | both return `False` |
| `trace_provenance` node set | 120/120 match |
| `trace_provenance` step order | **67/120 differ** |
| `remove_edge` / `remove_node` counts | match |
| BFS after removals | match (200 nodes re-checked) |

### 4.3 Known divergence: provenance step order

`trace_provenance` returns the same nodes in a different order. Python follows
NetworkX adjacency insertion order; Rust follows its own edge iteration order.
For example, for `n0002` the two backends returned the same 37 nodes but with
siblings in different positions.

This is an ordering difference, not a missing-node difference. Callers should
treat provenance step order as unspecified or sort/normalize it. If exact order
is required, it should be specified and tested rather than inherited from
container iteration order.

---

## 5. Scope and Limitations

What this benchmark does **not** establish:

1. **Drop-in replacement.** The Rust binding stores only graph topology plus
   `type`, `importance`, and validity timestamps. It does not store Python
   `Node.content`, tags, summaries, or embeddings.
2. **Tag retrieval.** `find_similar_by_tags`, `get_nodes_by_status`, paging, and
   serialization have no Rust binding equivalent in this version.
3. **True memory comparison.** `tracemalloc` vs core estimate; no RSS sampling.
4. **Concurrency.** All measurements are single-threaded; the GIL and PyO3 call
   overhead are included only in the per-record Rust path.
5. **Warm/cold effects.** Each run is a fresh process; the first run at each
   scale can be slower due to allocator/page-cache state. Medians of three runs
   are reported to reduce this.
6. **BFS depth.** Only depth 2 was benchmarked for latency. Correctness was
   checked at depths 0–3 on the smaller sweep.

---

## 6. Raw Artifacts

All paths are relative to the repository root.

| File | Contents |
|---|---|
| `out/rust_bench_10k_run{1,2,3}.json` | Full JSON output, 10k nodes |
| `out/rust_bench_25k.json` | First 25k run |
| `out/rust_bench_25k_run{2,3}.json` | Additional 25k runs |
| `out/rust_bench_50k_run{1,2,3}.json` | Full JSON output, 50k nodes |
| `out/rust_parity_pytest.txt` | `pytest tests/test_rust_bindings.py` output |
| `out/rust_parity_sweep.txt` | Extended parity sweep output |

Sample SHA-256 checksums:

```
AEDC2676386BDD678E68BCD419AAD324BAE21536CBA661EDF5A83B2B9CE48294  out/rust_bench_10k_run1.json
E3D1603C21ED54622880C438CA6478948F6E9D4079C8A3A6E50BBBAAB47F6476  out/rust_bench_25k_run2.json
40DAA3D770B6E8175A27086457F3BA6E07CEB57C7954B11D1C28B2FC476FE184  out/rust_bench_50k_run1.json
```

---

## 7. Bottom Line

- **Ingest:** Rust is 11.8–15.9× faster depending on scale and whether bulk
  loading is used. This is the clear, reproducible win.
- **BFS:** parity. Do not cite a BFS speedup from this data.
- **Memory:** ~4× lower by the available measures, but the comparison mixes
  accounting methods and the Rust core stores less per node.
- **Correctness:** parity on counts, BFS, and mutations; provenance step order
  is the only observed behavioral divergence.
