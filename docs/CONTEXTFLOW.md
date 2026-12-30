# CtxFlow — Complete Technical Reference

> **Scope.** This document describes every component of the CtxFlow repository as it exists in this checkout: the core Python graph framework (`ctxflow`), the durable memory subsystem (`ctxflow.memory`), the optional Rust topology core + PyO3 binding (`ctxflow-core`, `ctxflow-python`), the Laya context-selection integration, the Groq/LLM adapters, the PostgreSQL schema, the ResearchOS application layer, scripts, tests, benchmarks, and environment configuration.
>
> **Status:** working tree, 2026-12-22. The optional Rust extension `ctxflow_rust` is the default topology backend when it is built and installed; NetworkX is the automatic fallback. ResearchOS is the multi-agent application layer built on top of CtxFlow.
>
> **Related documents:** [README.md](../README.md), [Architecture: Context Management](architecture/CONTEXT_MANAGEMENT.md), [ADR-002 Rust Memory Core](adr/002-rust-memory-core.md), [Rust Binding Benchmark](benchmarks/RUST_BINDING_BENCHMARK.md), [Selector Benchmark](benchmarks/SELECTOR_BENCHMARK.md). A full docs map is in [§23](#23-documentation-map).

## Table of Contents

1. [Overview and design principles](#1-overview-and-design-principles)
2. [Repository layout](#2-repository-layout)
3. [Installation, extras, and entry points](#3-installation-extras-and-entry-points)
4. [Quickstart](#4-quickstart)
5. [Core data models](#5-core-data-models)
6. [Vocabulary and the four edge layers](#6-vocabulary-and-the-four-edge-layers)
7. [Graph layer (`ContextGraph`)](#7-graph-layer-contextgraph)
8. [Facade (`CtxFlow`)](#8-facade-ctxflow)
9. [Extraction](#9-extraction)
10. [Governance](#10-governance)
11. [Query engine and scoring](#11-query-engine-and-scoring)
12. [Contradiction and supersession detection](#12-contradiction-and-supersession-detection)
13. [Provenance and research trace](#13-provenance-and-research-trace)
14. [Pruning, compaction, and maintenance](#14-pruning-compaction-and-maintenance)
15. [Serialization](#15-serialization)
16. [Durable memory subsystem](#16-durable-memory-subsystem)
17. [Laya integration (System-1 context selection)](#17-laya-integration-system-1-context-selection)
18. [Rust core and PyO3 binding](#18-rust-core-and-pyo3-binding)
19. [Configuration reference](#19-configuration-reference)
20. [ResearchOS application layer](#20-researchos-application-layer)
21. [Testing and benchmarks](#21-testing-and-benchmarks)
22. [Known issues and limitations](#22-known-issues-and-limitations)
23. [Documentation map](#23-documentation-map)

---

## 1. Overview and design principles

CtxFlow is a **schema-agnostic, incrementally built context graph / memory framework for LLM agents**. It stores agent experience as a typed directed multigraph of context units (`Node`) connected by typed relations (`Edge`), and provides ingestion, extraction, retrieval, provenance tracing, contradiction handling, governance, pruning, and persistence. ResearchOS is the multi-agent research application that consumes CtxFlow.

Core principles, as implemented:

1. **Schema-agnostic model.** `Node.node_type` and `Edge.relation_type` are open-vocabulary strings. Built-in vocabularies exist (`vocabulary.py`), but unknown node types and relations are accepted; unknown relations default to the `entity` layer.
2. **Incremental ingestion with hybrid linking.** `CtxFlow.ingest(content, ...)` creates one node, optionally links it explicitly from `source_id` (default relation `follows`), and implicitly links it to the top-`max_link_k` similar nodes. In the default hybrid mode this uses the shared `RetrievalService` (dense cosine + token Jaccard + tag Jaccard fusion, with tag-index + dense candidate recall) and a pluggable edge proposer; in `retrieval_mode="lexical"` it is the original tag-index Jaccard prefilter and `related_to` edge creation.
3. **Composite hybrid retrieval scoring.** `QueryEngine` fuses tag Jaccard, BM25 lexical scores and dense cosine with reciprocal-rank fusion (RRF) into a normalized relevance feature, then scores every candidate node with
   `score(n) = α · relevance(n, query) + β · recency(n) + γ · proximity(n, anchor)`,
   with configurable weights (default `0.5 / 0.3 / 0.2`), optional degree normalization, and optional exclusion of superseded nodes. `retrieval_mode="lexical"`, `embedding_enabled=False`, or an explicit per-query `weights` tuple selects the original tag-Jaccard-only formula.
4. **Governance.** `GovernanceEngine` enforces an out-degree cap (`degree_cap`, default 50) during edge insertion and optionally normalizes query scores by `(degree + 1)`.
5. **Contradiction handling.** Optional LLM-assisted detection finds active candidates (hybrid similarity in hybrid mode, tag-Jaccard prefilter in lexical mode), asks whether they are `supersedes` / `contradicts` / `supports` / `unrelated`, and applies `supersedes` (old node → `superseded`) or `contradicts` (old node → `contested`) edges above a confidence threshold.
6. **Decoupled pruning/compaction.** `Pruner` computes a staleness score from age, access frequency, and last-access recency, then either drops nodes or summarizes clusters into replacement summary nodes. A lower-level `compact_graph` helper is also available for bulk deduplication/merging.
7. **Four explicit edge layers.** Every relation is routed to exactly one physical storage layer — `temporal`, `provenance`, `causal`, or `entity` — defined identically in Python (`vocabulary.py`) and Rust (`vocab.rs`). Layer assignment is immutable after first registration.
8. **Rust-accelerated topology with Python payloads.** `ContextGraph` keeps node payloads (text, tags, embeddings, metadata), edge metadata, full-precision floats, and the tag index in Python. Topology (nodes-keys, edges, degree, BFS, provenance walk, layer counts) can run in the Rust core (`ctxflow_rust.Graph`) via PyO3, with a NetworkX fallback implementing the same topology surface.
9. **Persistence.** The core graph exports/imports JSON and MessagePack. The durable memory subsystem persists memories, append-only versions, edges, provenance, ingestion idempotency claims, and hash-chained run events in PostgreSQL (`pgvector` for embeddings). ResearchOS can use a JSON project store or the PostgreSQL graph backend.
10. **Durable memory contract.** `ctxflow.memory` defines typed memories, tiers, validity states, relations, provenance, async store protocols, idempotent event ingestion, deduplication, importance scoring, extraction/edge enrichment, paging, and retention.

### Two layers of the codebase

| Layer | Package / path | Purpose |
|---|---|---|
| Core graph framework | `src/ctxflow/` | `CtxFlow` facade, `ContextGraph`, vocabulary, query, governance, extractors, contradiction, pruning, serialization |
| Durable memory contract | `src/ctxflow/memory/` | Async memory store interface, ingestion pipeline, dedup, importance, embeddings, Postgres + in-memory implementations, paging, retention, tokens |
| System-1 selector integration | `src/ctxflow/laya_*.py`, `src/ctxflow/memory/context.py` (see note in §22) | Learned context selection and tier proposals via Laya with heuristic fallback |
| Optional native core | `rust/ctxflow-core`, `rust/ctxflow-python` | Rust graph engine (CSR + delta adjacency, layers, WAL, actor engine) and PyO3 binding `ctxflow_rust` |
| Application layer | `src/researchos/` | Multi-agent ResearchOS: API server, orchestration, skills, paper ingestion, claims, datasets, memory context, model gateway, MCP, web UI |
| Supporting | `migrations/`, `scripts/`, `tests/`, `docs/` | SQL schema, operational scripts and benchmarks, test suite, documentation |

---

## 2. Repository layout

```
D:\DEEPLEARNIING\CtxFlow\
├── README.md                     # Project overview and usage guide
├── pyproject.toml                # Package metadata, extras, scripts, pytest config
├── .env.example                  # Documented environment variables
├── migrations/                   # PostgreSQL schema migrations (001..007+)
│   ├── 001_memory_schema.sql
│   ├── 004_bge_small_384_dimension.sql
│   ├── 005_memory_scope_and_run_events.sql
│   ├── 006_project_graph.sql
│   └── 007_claim_embeddings.sql
├── docs/                         # Architecture, ADRs, benchmarks, runbooks (see §23)
├── rust/
│   ├── Cargo.toml                # Workspace: ctxflow-core + ctxflow-python
│   ├── ctxflow-core/             # Pure-Rust graph memory core
│   │   ├── Cargo.toml
│   │   ├── README.md
│   │   └── src/{lib,model,graph,engine,adjacency,chunked,time_index,wal,vocab,error}.rs
│   └── ctxflow-python/           # PyO3 extension module `ctxflow_rust`
│       ├── Cargo.toml
│       ├── README.md
│       └── src/lib.rs
├── src/
│   ├── ctxflow/
│   │   ├── __init__.py           # CtxFlow facade + public exports
│   │   ├── models.py             # Node, Edge, CtxFlowConfig, results, trace types
│   │   ├── vocabulary.py         # Relations, categories, GraphLayer, node types
│   │   ├── graph.py              # ContextGraph + Python/Rust topology adapters
│   │   ├── query.py              # QueryEngine hybrid/lexical scoring
│   │   ├── retrieval.py          # Hybrid RetrievalService, embedder facade, edge proposals
│   │   ├── governance.py         # GovernanceEngine degree cap/normalization
│   │   ├── extractors.py         # Extractor ABC + DefaultExtractor
│   │   ├── llm_extractor.py      # LLMExtractor + AtomicMemory + claim extraction
│   │   ├── extraction_cache.py   # ExtractionCache protocol + in-memory cache + keys
│   │   ├── contradiction.py      # ContradictionDetector
│   │   ├── pruning.py            # Pruner (drop / summarize)
│   │   ├── maintenance.py        # compact_graph / CompactionResult
│   │   ├── serialization.py      # export_json/import_json, export_binary/import_binary
│   │   ├── graph_store.py        # PostgresGraphStore (paged graph persistence)
│   │   ├── providers/groq.py     # GroqLLM + extractor/edge-proposer factories
│   │   ├── laya_selector.py      # Laya decision protocol + heuristic fallback
│   │   ├── laya_provider.py      # LayaMemoryContextProvider (ContextProvider)
│   │   ├── laya_tiering.py       # LayaTierAdvisor tier proposals
│   │   └── memory/
│   │       ├── store.py          # Memory contracts, enums, dataclasses, storage_tier
│   │       ├── ingestion.py      # Event, IngestResult, EventIngestor
│   │       ├── inMemorystore.py  # InMemoryMemoryStore (deterministic test store)
│   │       ├── postgres_store.py # PostgresMemoryStore (asyncpg, pgvector)
│   │       ├── runtime.py        # DatabaseConfig, create_pool, PostgresMemoryRuntime
│   │       ├── embeddings.py     # Embedder, HashEmbedder, LocalBGEEmbedder
│   │       ├── deduplication.py  # similarity, find_duplicates, duplicate_edge
│   │       ├── importance.py     # ImportanceWeights, score_importance
│   │       ├── classification.py # MemoryClass, classify_memory, evaluate_classifier
│   │       ├── edge_proposer.py   # LLMEdgeProposer, EdgeMetrics/PR evaluation
│   │       ├── paging.py         # GraphPage, PagedMemoryGraph cache
│   │       ├── run_events.py     # RunEvent, event_hash, verify_event_chain
│   │       ├── retention.py      # RetentionPolicy
│   │       └── tokens.py         # TokenizerAdapter, SimpleTokenizer, count_tokens
│   └── researchos/               # ResearchOS application layer
│       ├── agents/, api/, eval/, gateway/, mcp/, memory/, orchestration/,
│       ├── runs/, skills/, tools/, web/
│       └── persistence.py, project_store.py, graph_backend.py, pipeline.py, ...
├── scripts/                      # Operational and benchmark scripts
│   ├── bench_graph.py, bench_graph_backends.py, bench_graph_memory.py,
│   │   bench_graph_parity.py     # Graph benchmarks
│   ├── backup_restore.py, rehearse_restore.py, compact_graph.py
│   ├── reembed_bge.py, claim_dedup.py, retention.py
│   └── experiment_to_latex.py
└── tests/                        # pytest suite (see §21)
```

---

## 3. Installation, extras, and entry points

### Base install

```powershell
python -m pip install -e .
```

Required dependencies (`pyproject.toml`): `networkx>=3.0`, `asyncpg>=0.29.0`, `python-dotenv>=1.0`, `pydantic>=2.0`. Python `>=3.9`. Package version `0.2.0`, MIT license. Source layout is `src/`; packages include `ctxflow*` and `researchos*`.

### Optional dependency extras

| Extra | Installs | Enables |
|---|---|---|
| `nlp` | `spacy>=3.0` | Optional spaCy-based extraction paths |
| `binary` | `msgpack>=1.0` | MessagePack export/import (`format="binary"`) |
| `llm` | `openai>=1.0` | OpenAI-compatible `LLMExtractor`, Groq provider, Gemini OpenAI-compatible gateway |
| `gemini` | `google-genai>=1.50` | Native Gemini SDK (`RESEARCHOS_MODEL_PROVIDER=gemini-native`) |
| `local-embeddings` | `sentence-transformers>=3.0` | `LocalBGEEmbedder` (BAAI/bge-small-en-v1.5, 384-dim) and local NLI models |
| `researchos` | `fastapi>=0.110`, `uvicorn[standard]>=0.29`, `httpx>=0.27`, `pymupdf>=1.24`, `sse-starlette>=2.0` | ResearchOS API server, PDF ingestion, streaming |
| `orchestration` | `langgraph>=1.0` | LangGraph multi-agent orchestration |
| `mcp` | `mcp>=1.0` | MCP server support |
| `web` | `ddgs>=9.0` | Opt-in web search |
| `documents` | `python-docx>=1.1` | Document export |
| `laya` | `laya>=0.5` (Python ≥ 3.10) | Learned System-1 context selection (pulls torch/transformers) |
| `dev` | `pytest>=7.0`, `pytest-cov>=4.0`, `pytest-asyncio>=0.23` | Test tooling |
| `all` | All of the above | Full installation |

> The Rust extension is **not** a Python extra. It is a separate Maturin project under `rust/ctxflow-python`; the base Python install never requires Rust.

### Rust extension build

```powershell
python -m pip install maturin        # once
python -m pip install .\rust\ctxflow-python
# rebuild after Rust changes:
python -m pip install --force-reinstall .\rust\ctxflow-python
cargo test --manifest-path .\rust\Cargo.toml
```

The installed package exposes module `ctxflow_rust` with class `Graph`. `ContextGraph` checks for `ctxflow_rust.Graph` and all methods in its required-method list; an older wheel missing methods silently falls back to Python unless `backend="rust"` was requested, in which case `ImportError` is raised with the install command.

### Console scripts

| Script | Entry point |
|---|---|
| `researchos-api` | `researchos.api.main:main` (runs uvicorn; reads `RESEARCHOS_HOST`, `RESEARCHOS_PORT`, `RESEARCHOS_RELOAD`) |
| `researchos-eval` | `researchos.eval.__main__:main` |

### Test configuration

`[tool.pytest.ini_options]` sets `pythonpath = ["src"]`, `testpaths = ["tests"]`, `addopts = "-v"`, and markers `postgres` (configured real PostgreSQL), `integration` (end-to-end memory pipeline), and `researchos` (agent/skill layer).

---

## 4. Quickstart

### 4.1 Core graph in Python

```python
from ctxflow import CtxFlow, CtxFlowConfig, Node, Edge, GraphLayer

flow = CtxFlow(CtxFlowConfig(graph_backend="auto"))  # Rust if built, else Python
print(flow.graph.backend_name)                       # "rust" or "python"

first = flow.ingest("The sky is blue.", node_type="fact", tags={"sky", "color"})
second = flow.ingest("The sky turns orange at dusk.", node_type="observation", tags={"sky", "dusk"})
linked = flow.ingest("Dusk colours are caused by Rayleigh scattering.",
                     node_type="fact", source_id=second, relation_type="caused_by",
                     tags={"dusk", "scattering"})

results = flow.query("why is the sky orange at dusk?", k=3, anchor=second)
for r in results:
    print(r.node.id, round(r.score, 4), r.score_breakdown)

print(flow.graph.describe())
print(flow.graph.layer_counts())      # {"temporal": 0, "provenance": 0, "causal": 0, "entity": ...}
print(flow.graph.layer_summary())
```

### 4.2 Choosing a topology backend

| Way | Values | Effect |
|---|---|---|
| `CtxFlowConfig(graph_backend=...)` | `"auto"`, `"rust"`, `"python"`, (`"networkx"` accepted as alias for python) | Passed to `ContextGraph(backend=...)` |
| `ContextGraph(backend=...)` | same | Explicit per-graph choice |
| Env `CTXFLOW_GRAPH_BACKEND` | `auto` \| `rust` \| `python` \| `networkx` | Used when `backend`/config is `auto` (explicit `None` also reads it). Invalid value raises `ValueError` |

Resolution rules (`resolve_graph_backend`): `networkx` is normalized to `python`; `"python"` always returns `"python"`; otherwise if `ctxflow_rust.Graph` is importable with the full method surface, returns `"rust"`; if `ctxflow_rust` is unavailable and `"rust"` was explicitly required, raises `ImportError`; `"auto"` falls back to `"python"`.

### 4.3 With an LLM extractor and contradictions

```python
from ctxflow import CtxFlow, CtxFlowConfig
from ctxflow.llm_extractor import LLMExtractor
from ctxflow.providers.groq import GroqLLM, create_groq_extractor

llm = GroqLLM(api_key="gsk_...")   # or any callable (prompt, system="") -> str
config = CtxFlowConfig(
    contradiction_detection=True,
    contradiction_similarity_threshold=0.3,
    contradiction_confidence_threshold=0.7,
)
flow = CtxFlow(config=config, extractor=create_groq_extractor(api_key="gsk_..."), llm=llm)
# Passing llm without extractor builds LLMExtractor(llm, fallback=DefaultExtractor()).
```

### 4.4 Durable memory ingestion (in-memory store)

```python
import asyncio
from datetime import datetime, timezone
from ctxflow.memory.ingestion import Event, EventIngestor
from ctxflow.memory.inMemorystore import InMemoryMemoryStore
from ctxflow.memory.embeddings import HashEmbedder

async def main():
    store = InMemoryMemoryStore()
    ingestor = EventIngestor(store, HashEmbedder())
    event = Event(
        event_id="evt-1", session_id="s1", ts=datetime.now(timezone.utc),
        role="user", content="Remember that the deploy window is Friday 22:00 UTC.",
    )
    result = await ingestor.ingest(event)
    print(result)                      # IngestResult(event_hash=..., memory_ids=[...], duplicate=False, ...)
    again = await ingestor.ingest(event)
    print(again.duplicate)             # True — idempotent by event hash

asyncio.run(main())
```

### 4.5 Postgres memory runtime

```python
import asyncio
from ctxflow.memory.runtime import PostgresMemoryRuntime

async def main():
    async with await PostgresMemoryRuntime.create(dotenv_path=".env") as runtime:
        result = await runtime.ingestor.ingest(event)
        hits = await runtime.store.search(query_emb=None, query_text="deploy window", k=5)

asyncio.run(main())
```

Requires `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, the `vector` PostgreSQL extension, and applied migrations. If `GROQ_API_KEY` is present and no extractor/edge proposer is supplied, `create()` wires `LLMExtractor` and `LLMEdgeProposer` backed by `GroqLLM`.

### 4.6 Run ResearchOS

```powershell
$env:RESEARCHOS_DATA_DIR = ".researchos_data"   # default JSON project store
researchos-api                                  # listens on 127.0.0.1:8000
```

See [§20](#20-researchos-application-layer) for backends, model gateway, memory flags, and API routes.

---

## 5. Core data models

All core models are dataclasses in `src/ctxflow/models.py`. IDs are 12-character lowercase hex strings (`uuid4().hex[:12]`); timestamps are float epoch seconds (`time.time()`).

### 5.1 `NodeStatus`

`str, Enum` values: `ACTIVE = "active"`, `SUPERSEDED = "superseded"`, `CONTESTED = "contested"`.

### 5.2 `Node`

| Field | Type | Default | Meaning |
|---|---|---|---|
| `content` | `str` | required | Raw content of the context unit |
| `id` | `str` | `_generate_id()` | Unique identifier |
| `summary` | `str` | `""` | Short summary (extractor-generated by default) |
| `embedding` | `Optional[List[float]]` | `None` | Dense vector; lazily computed/cached in hybrid mode and persisted |
| `tags` | `Set[str]` | `set()` | Free-form tags for Jaccard overlap and the tag index |
| `node_type` | `str` | `"generic"` | Open-vocabulary type label |
| `timestamp` | `float` | now | Creation time (epoch seconds) |
| `metadata` | `Dict[str, Any]` | `{}` | Consumer-specific key/values |
| `last_accessed` | `float` | `0.0` | Timestamp of latest query hit |
| `access_count` | `int` | `0` | Number of times returned by a query |
| `status` | `str` | `NodeStatus.ACTIVE` | `"active"`, `"superseded"`, `"contested"` |
| `superseded_by` | `Optional[str]` | `None` | ID of the superseding node |

Method: `Node.touch()` sets `last_accessed = _now()` and increments `access_count`.

### 5.3 `Edge`

| Field | Type | Default | Meaning |
|---|---|---|---|
| `source_id` | `str` | required | Source node id |
| `target_id` | `str` | required | Target node id |
| `relation_type` | `str` | `"related_to"` | Open-vocabulary relation (routes to a layer) |
| `weight` | `float` | `1.0` | Relationship strength (0–1; fused similarity for hybrid implicit links, Jaccard in lexical mode) |
| `timestamp` | `float` | now | Creation time |
| `metadata` | `Dict[str, Any]` | `{}` | Arbitrary metadata (e.g. contradiction `evidence`) |
| `confidence` | `float` | `1.0` | Confidence the relation holds (0–1) |
| `created_by` | `str` | `"rule"` | Origin: `"rule"`, `"llm"`, `"laya"`, `"user"` |

`(source_id, target_id, relation_type)` is the unique edge key: adding the same triple replaces the old edge; different relation types between the same pair coexist (multigraph).

### 5.4 `CtxFlowConfig`

| Field | Default | Validation | Purpose |
|---|---|---|---|
| `graph_backend` | `"auto"` | in `{auto, rust, python, networkx}` | Topology backend selection |
| `retrieval_mode` | `"hybrid"` | in `{hybrid, lexical}` | `hybrid`: RRF fusion of tag Jaccard + BM25 + dense cosine; `lexical`: original tag-Jaccard formula, no embeddings |
| `embedding_backend` | `"hash"` | in `{hash, bge, auto}` | Dense embedder: deterministic `HashEmbedder`, local BGE (requires `local-embeddings`), or `auto` (BGE when available, else hash) |
| `embedding_enabled` | `True` | — | When `False`, hybrid mode is disabled and the lexical fallback is used with no embeddings computed |
| `embedding_model` | `"BAAI/bge-small-en-v1.5"` | — | Local BGE model id for `bge`/`auto` backends |
| `rrf_k` | `60` | `>= 1` | Reciprocal-rank-fusion constant |
| `bm25_k1` | `1.2` | `> 0` | BM25 term-frequency saturation |
| `bm25_b` | `0.75` | `[0, 1]` | BM25 length normalization |
| `max_link_k` | `5` | `>= 0` | Top-k similar nodes auto-linked on ingest |
| `min_link_similarity` | `0.1` | — | Minimum fused similarity (hybrid) or tag Jaccard (lexical) for implicit links |
| `degree_cap_enabled` | `True` | — | Enforce max fan-out on edge insertion |
| `degree_cap` | `50` | `>= 1` | Max outgoing edges per node |
| `degree_normalization` | `False` | — | Divide query score by `(degree + 1)` |
| `alpha` | `0.5` | `[0,1]`, α+β+γ=1 (±1e-6) | Tag overlap weight |
| `beta` | `0.3` | `[0,1]` | Recency weight |
| `gamma` | `0.2` | `[0,1]` | Proximity weight |
| `bfs_max_depth` | `3` | `>= 1` | Max BFS hops for proximity |
| `contradiction_detection` | `False` | — | Run contradiction detection during ingest |
| `contradiction_similarity_threshold` | `0.3` | — | Min similarity for contradiction candidates (fused in hybrid mode, tag Jaccard in lexical mode) |
| `contradiction_confidence_threshold` | `0.7` | — | Min LLM confidence to apply an edge |
| `prune_min_access` | `0` | — | Nodes with `access_count <= value` are prunable candidates |
| `prune_age_weight` | `0.4` | — | Weight of age in staleness |
| `prune_access_weight` | `0.3` | — | Weight of access frequency in staleness |
| `prune_recency_weight` | `0.3` | — | Weight of last-access recency in staleness |

`validate()` raises `ValueError` for out-of-range weights, weights not summing to 1, `degree_cap < 1`, `max_link_k < 0`, `bfs_max_depth < 1`, unknown `graph_backend` (empty/None normalized to `"auto"`), unknown `retrieval_mode`/`embedding_backend`, `rrf_k < 1`, `bm25_k1 <= 0`, or `bm25_b` outside `[0, 1]`.

### 5.5 Result and trace types

- `QueryResult(node: Node, score: float = 0.0, score_breakdown: Dict[str, float] = {})`.
- `ContradictionResult(existing_node_id: str, relation: str, confidence: float = 0.0, evidence: str = "")` — `relation` is `"supersedes" | "contradicts" | "supports" | "unrelated"`.
- `ProvenanceStep(node: Node, edge: Optional[Edge] = None)` — `edge` is `None` for the root.
- `ProvenanceChain(root: Node, steps: List[ProvenanceStep] = [], contradictions: List[Tuple[Node, Edge]] = [])`.
- `ResearchTrace(answer_node_id: str, supporting_chain: ProvenanceChain, superseded_claims: List[Node] = [], contradicting_claims: List[Tuple[Node, Edge]] = [], source_papers: List[Node] = [])`.

### 5.6 Public exports (`ctxflow/__init__.py`)

The package exports the facade and core types (including `GraphLayer` and the retrieval types): `CtxFlow`, `CtxFlowConfig`, `Node`, `Edge`, `NodeStatus`, `QueryResult`, `ContradictionResult`, `ProvenanceStep`, `ProvenanceChain`, `ResearchTrace`, `ContextGraph`, `GraphLayer`, `RetrievalService`, `SimilarityMatch`, `EdgeProposal`, `SimilarityEdgeProposer`, extractors, `LLMExtractor`, `ExtractionCache`, `InMemoryExtractionCache`, `GovernanceEngine`, `QueryEngine`, `Pruner`, `ContradictionDetector`, and serialization helpers. Submodules (`ctxflow.memory`, `ctxflow.laya_*`, `ctxflow.providers.groq`, `ctxflow.graph_store`) are imported explicitly.

---

## 6. Vocabulary and the four edge layers

Defined in `src/ctxflow/vocabulary.py` (Python) and mirrored in `rust/ctxflow-core/src/vocab.rs` (Rust). The graph stays open-vocabulary; the registry classifies registered relations along two axes:

- **`GraphLayer`** — physical storage layer in the four-layer context graph: `temporal`, `provenance`, `causal`, `entity`.
- **`RelationCategory`** — semantic meaning used by traversal code: `provenance`, `contradiction`, `structural`, `research`.

Every relation belongs to exactly one layer. The layer is fixed on first registration because existing edges already live in that layer.

### 6.1 `GraphLayer`

`str, Enum` with values: `TEMPORAL = "temporal"` (ordering, supersession, validity), `PROVENANCE = "provenance"` (lineage/audit), `CAUSAL = "causal"` (confidence-weighted influence), `ENTITY = "entity"` (entity relations and unknown relations). `GraphLayer.parse(value)` lowercases/strips and returns `None` for unknown values.

### 6.2 `RelationCategory` and `RelationSpec`

`RelationCategory`: `PROVENANCE`, `CONTRADICTION`, `STRUCTURAL`, `RESEARCH`.

`RelationSpec(name, category: Optional[RelationCategory], description: str = "", layer: GraphLayer = GraphLayer.ENTITY)` is frozen.

### 6.3 Built-in relation routing table

| Relation | Layer | Category |
|---|---|---|
| `follows` | temporal | provenance |
| `supersedes` | temporal | contradiction |
| `precedes` | temporal | — |
| `derived_from` | provenance | provenance |
| `extracted_from` | provenance | provenance |
| `references` | provenance | provenance |
| `cites` | provenance | research |
| `summary_of` | provenance | structural |
| `summarizes` | provenance | structural |
| `duplicate_of` | provenance | structural |
| `possible_duplicate_of` | provenance | structural |
| `caused_by` | causal | structural |
| `causes` | causal | structural |
| `depends_on` | causal | structural |
| `based_on` | causal | structural |
| `supports` | causal | research |
| `extends` | causal | research |
| `qualifies` | causal | research |
| `contradicts` | causal | contradiction |
| `related_to` | entity | structural |
| `evaluated_on` | entity | research |
| `mentions` | entity | — |
| `is_a` | entity | — |
| `part_of` | entity | — |

Rust `DEFAULT_RELATIONS` contains the same names/layers/categories; the Rust `Layer`/`Category` enums encode them. Unknown relations default to the `entity` layer in both implementations.

### 6.4 Registration and lookup API

- `RELATIONS: Dict[str, RelationSpec]` — populated at import with the built-ins.
- `register_relation(name, category, description="", *, layer=None) -> RelationSpec`:
  - rejects empty/whitespace-only names;
  - accepts `layer` as `GraphLayer` or string (`"temporal"`, `"provenance"`, `"causal"`, `"entity"`); unknown string raises `ValueError`;
  - re-registering an existing relation with a different layer raises `ValueError` (`relation '<name>' is stored in the <old> layer and cannot move to the <new>`); omitting `layer` preserves the existing layer and updates category/description;
  - new relations without `layer` inherit the built-in layer if the name matches one of `_BUILTIN_RELATIONS`, otherwise default to `entity`.
- `layer_for_relation(name) -> GraphLayer` — registered spec's layer or `GraphLayer.ENTITY`.
- `relations_in_layer(layer) -> FrozenSet[str]` — registered relations routed to a layer (`ValueError` on unknown layer).
- `relation_category(name) -> Optional[RelationCategory]`; `is_known_relation(name) -> bool`.
- `relations_in(category) -> FrozenSet[str]` — used for provenance (`PROVENANCE`) and contradiction (`CONTRADICTION`) traversal sets.

### 6.5 Node type vocabulary

`NODE_TYPES` (informational, not enforced) contains: `conversation`, `fact`, `decision`, `observation`, `tool_result`, `document`, `task`, `correction`, `summary`, `user_preference`, `claim`, `paper`, `dataset`, `analysis`, `artifact`, `generic`, `result`, `method`, `finding`, `hypothesis`, `source`, `web_source`, `note`. `is_known_node_type(name)` checks membership. Any other string is still valid for `Node.node_type`.

### 6.6 Path from relation to physical storage

1. `ContextGraph.add_edge` derives the layer with `layer_for_relation(edge.relation_type)`.
2. In Rust mode the topology calls `ctxflow_rust.Graph.add_edge(source, target, relation, ...)`, which looks up the relation in the Rust registry (`relation_layer`) and appends the edge to that layer's adjacency index.
3. In Python mode `_PythonTopology` stores a NetworkX `MultiDiGraph` row tagged with the same layer string in the row tuple (`_EdgeRow` index 8).
4. `ContextGraph` keeps edge payload (`timestamp`, `metadata`, full-precision `weight`/`confidence`, insertion sequence) in `_edge_meta`, because the Rust core stores `f32` numerics and no arbitrary metadata.

---

## 7. Graph layer (`ContextGraph`)

`src/ctxflow/graph.py` defines the typed multigraph `ContextGraph`, which composes one of two topology adapters.

### 7.1 Backend adapters

**Common topology surface** (`_PythonTopology`, `_RustTopology`):

`add_node(node)`, `remove_node(node_id) -> bool`, `add_edge(edge) -> bool`, `remove_edge(source_id, target_id, relation_type=None)`, `has_edge(source_id, target_id, relation_type=None) -> bool`, `edges_from(node_id)`, `edges_to(node_id)`, `edges_between(source_id, target_id)`, `out_degree(node_id)`, `in_degree(node_id)`, `bfs_distances(start_id, max_depth) -> Dict[str, int]`, `smooth_layer_counts() -> Dict[str, int]`, `register_relation(name, layer, category, description)`, `relation_layer(name) -> Optional[str]`.

- **`_PythonTopology`** wraps `networkx.MultiDiGraph`. Node attributes are `node_type`, `importance`; an edge row is `_EdgeRow = (source, target, relation, weight, confidence, origin, valid_from_micros, valid_to_micros, layer)`. It also exposes `networkx_graph()` (live graph).
- **`_RustTopology`** wraps `ctxflow_rust.Graph(degree_cap=None, min_inferred_causal_confidence=0.0)` — governance and confidence rules are enforced in Python, so the Rust core runs uncapped/unfiltered for this integration. It exposes `layer_counts()`. Edge tuples returned from Rust are `(source, target, relation, weight, confidence, origin, valid_from_micros, valid_to_micros, layer)`. On construction it syncs every registered relation into the Rust registry via `_sync_relations()`.

**Rust `Graph` constructor contract:** `Graph(degree_cap=None, min_inferred_causal_confidence=None)`. The core defaults are `degree_cap = Some(50)` and `min_inferred_causal_confidence = 0.5`; the topology adapter overrides both to disable core-side enforcement. The core stores edge weighted/confidence values as `f32`; Python restores full float precision from `_edge_meta` in `_edge_from_row`.

### 7.2 `ContextGraph` state

```python
ContextGraph(backend: Optional[str] = None)
```

| Attribute | Purpose |
|---|---|
| `_backend` | `"rust"` or `"python"` (resolved via `resolve_graph_backend`) |
| `_topology` | `_RustTopology` or `_PythonTopology` |
| `_nodes: Dict[str, Node]` | Authoritative node payloads keyed by id |
| `_tag_index: Dict[str, Set[str]]` | tag → node ids, maintained on add/remove |
| `_edge_meta: Dict[(src, dst, relation), (timestamp, metadata, seq, weight, confidence, origin)]` | Python-side edge payload; preserves precision and metadata |
| `_next_seq` | Monotonic insertion sequence for deterministic ordering across layers |
| `_registered_relations` | Relation sync signature cache for the Rust registry |

Properties: `backend_name -> "rust" | "python"`, `uses_rust -> bool`, `node_count`, `edge_count`.

### 7.3 Layer-aware API

| Method | Returns |
|---|---|
| `layer_of(relation_type)` | `GraphLayer` that would store the relation (`layer_for_relation`) |
| `layer_counts()` | `{temporal, provenance, causal, entity}` edge counts including empty layers (core `layer_counts` on Rust; `smooth_layer_counts` on Python) |
| `layer_summary()` | Per-layer `{"edges": int, "relations": sorted([...])}` from counts + `all_edges()` |
| `edges_in_layer(layer)` | `List[Edge]` whose routed layer matches |
| `describe()` | Structured description: `backend`, `nodes`, `edges`, `layers`, `node_payload_fields`, `edge_hot_fields`, `edge_payload_fields` |

`describe()` reports:
- `node_payload_fields`: `id, content, summary, embedding, tags, node_type, timestamp, metadata, last_accessed, access_count, status, superseded_by`
- `edge_hot_fields` (also in Rust/core): `source_id, target_id, relation_type, weight, confidence, created_by, valid_from, valid_to`
- `edge_payload_fields` (Python only): `timestamp, metadata`

### 7.4 Node operations

| Method | Behaviour |
|---|---|
| `add_node(node)` | Stores payload; if the Rust backend is active, first `_sync_relation` for the node (not required for nodes) then topology `add_node` with key, created_at, valid_from, valid_to, node_type, importance. |
| `get_node(node_id)` | Returns `Node` or `None` |
| `has_node(node_id)` | Membership in `_nodes` |
| `remove_node(node_id)` | Removes node, deletes incident edges and their `_edge_meta`, returns removed `Node` or `None` |
| `all_nodes()` | `list(_nodes.values())` (insertion order) |
| `page_nodes(after=None, limit=500)` | Keyset page sorted by id: `(nodes, next_cursor)`; `limit < 1` raises `ValueError`; cursor is last id when more remain else `None` |
| `get_nodes_by_status(status)` | Filter by `status` string |

Tag index maintenance: adding a node registers each tag bucket; removing a node removes its id from every tag bucket.

### 7.5 Edge operations

| Method | Behaviour |
|---|---|
| `add_edge(edge) -> bool` | Returns `False` if source/target node missing; otherwise `_sync_relation(relation_type)` (Rust), adds topology edge (valid_from derived from `edge.timestamp`, `valid_to = OPEN_END`), replaces payload in `_edge_meta`, records insertion sequence. Duplicate `(src, dst, relation)` is removed from topology first, guaranteeing replacement and single row. |
| `has_edge(source_id, target_id, relation_type=None) -> bool` | Existence, optionally by relation |
| `get_edges_between(source_id, target_id)` | All relation types between the pair, payload reconstructed |
| `get_edges_from(node_id)` / `get_edges_to(node_id)` | Outgoing / incoming edges reconstructed with metadata/full floats |
| `get_edges_by_type(relation_type)` | All edges with that relation |
| `remove_edge(source_id, target_id, relation_type=None)` | Removes matching edge(s); returns count/bool as implemented by topology and clears `_edge_meta` |
| `edges_in_layer(layer)` | Filtered list by routed layer |
| `all_edges()` | All edges as Python `Edge` objects (order deterministic by insertion sequence across layers) |

Edge reconstruction precedence (`_edge_from_row`): if `_edge_meta` has the triple, its full-precision `weight`, `confidence`, `origin`, `timestamp`, and `metadata` override the f32 topology values; otherwise topology values are used. This is how Python keeps full float precision while the Rust core stores `f32`.

`valid_from`/`valid_to` are exposed at the topology/core level (microseconds since epoch, with `OPEN_END` for unbounded), but the Python `Edge` dataclass currently only carries `timestamp`, `metadata`, `confidence`, `created_by`, `weight`, `relation_type`, `source_id`, `target_id`.

### 7.6 Degree and traversal

- `out_degree(node_id)`, `in_degree(node_id)`, `total_degree(node_id) = out + in`.
- `bfs_distances(start_id, max_depth=3) -> Dict[str, int]`: bounded **undirected** BFS across all layers (both outgoing and incoming edges), returns hop distances excluding the start node. Rust performs BFS natively; Python uses NetworkX.
- `ContextGraph.jaccard(a, b) -> float`: Jaccard index, `0.0` if either set is empty.
- `candidates_for_tags(tags, exclude=None) -> Set[str]`: ids of nodes sharing at least one tag with `tags` (used for candidate recall in hybrid linking).
- `find_similar_by_tags(tags, k=5, min_similarity=0.0, exclude=None) -> List[Tuple[Node, float]]`: gathers candidate ids from the tag index buckets for the supplied tags, computes Jaccard, filters by `min_similarity`, sorts descending, returns top `k`. Returns `[]` for empty tags.

### 7.7 Provenance traversal

```python
trace_provenance(node_id: str, max_depth: int = 10) -> ProvenanceChain
```

Breadth-first backward walk:
1. Root `ProvenanceStep(node=root, edge=None)`; if node is missing returns `ProvenanceChain(root=Node(content="", id=node_id), steps=[], contradictions=[])`.
2. For each dequeued node (up to `max_depth` levels), incoming edges whose `relation_type` is in `relations_in(RelationCategory.PROVENANCE)` (`follows`, `derived_from`, `extracted_from`, `references`; note `cites` is RESEARCH category) add the source node as the next step with that edge and enqueue it. Visited set prevents cycles; a node appears once.
3. Contradiction relations (`relations_in(RelationCategory.CONTRADICTION)` = `supersedes`, `contradicts`): **incoming** contradiction edges add `(source_node, edge)` to `contradictions`; **outgoing** contradiction edges add `(target_node, edge)`.

Steps are ordered root first, sources later (BFS order).

### 7.8 Legacy NetworkX view

`ContextGraph._graph` returns:
- the live `nx.MultiDiGraph` on the Python backend;
- on the Rust backend, a read-only materialization built on demand for legacy callers — mutations to the copy do not affect the graph.

Serialization uses `all_nodes()` / `all_edges()` and `_edge_meta` rather than relying on the NetworkX view.

### 7.9 Rust registry synchronization

`_sync_relation(name)` builds `(layer, category, description)` from `RELATIONS` and calls `topology.register_relation(name, layer, category, description)` when the signature changed; `_sync_relations()` iterates `tuple(RELATIONS)` at context-graph construction. Because the vocabulary layer of a relation is immutable, re-registering with the same layer is idempotent; Rust returns `Error::LayerChange` if a different layer were attempted.

### 7.10 Postgres graph store (`ctxflow/graph_store.py`)

`PostgresGraphStore(pool, *, page_size=500)` persists the whole `ContextGraph` in PostgreSQL (migration `006_project_graph.sql`). It supports saving/loading graph snapshots for ResearchOS's `postgres` graph backend with keyset paging (`page_size`), storing node payloads and edges in project-scoped tables. ResearchOS wraps it in `researchos.graph_backend.PostgresGraphBackend` (see §20.4).

---

## 8. Facade (`CtxFlow`)

`src/ctxflow/__init__.py` exposes the high-level `CtxFlow` class.

### 8.1 Constructor

```python
CtxFlow(
    config: CtxFlowConfig | None = None,
    extractor: Extractor | None = None,
    llm: Optional[Callable] = None,
    embedder: Any = None,
    edge_proposer: Any = None,
)
```

- Validates the config (`CtxFlowConfig.validate()`).
- Extractor selection: explicit `extractor` wins; else if `llm` is provided, builds `LLMExtractor(llm=llm, fallback=DefaultExtractor())`; else `DefaultExtractor()`.
- Builds `ContextGraph(backend=config.graph_backend)`, `GovernanceEngine`, `RetrievalService(config, embedder=embedder)`, `QueryEngine(..., retrieval=self._retrieval)`, `Pruner`, and `ContradictionDetector(config, llm, retrieval=self._retrieval)`.
- `llm` is a callable `(prompt, system="") -> str` used for contradiction detection and for the default LLM extractor.
- `embedder` is optional; any object following the async memory embedder protocol (`model`, `dimension`, async `embed`/`embed_many`) or a `SyncEmbedder` is accepted. When omitted, the embedder selected by `config.embedding_backend` is used (hash by default, BGE opt-in, auto with hash fallback).
- `edge_proposer` is optional; an object with `propose(node, matches)` (or a callable) returning `EdgeProposal` items controls how hybrid similarity matches become typed edges. Defaults to `SimilarityEdgeProposer` (`related_to` edges with similarity breakdown metadata). Proposer failures log a warning and fall back to the default proposer.

Properties: `config`, `graph`, `extractor`, `contradiction_detector`, `retrieval`.

### 8.2 `ingest`

```python
ingest(
    content: str,
    node_type: str | None = None,
    source_id: str | None = None,
    tags: Set[str] | None = None,
    metadata: Dict[str, Any] | None = None,
    relation_type: str | None = None,
    check_contradictions: bool | None = None,
) -> str
```

Steps:
1. Extract tags with the extractor; caller-supplied `tags` are unioned in. Extract summary.
2. Create `Node(content, summary, tags, node_type=node_type or "generic", metadata=metadata or {})`. In hybrid mode with dense retrieval available, embed the node before insertion so the vector is stored on the node payload (`node.embedding`) and available for linking. Add to graph.
3. Explicit link: if `source_id` exists, add edge `source_id -> node.id` with `relation_type` (default `"follows"`), weight `1.0`, via `GovernanceEngine.add_edge` (degree cap enforced on `source_id`).
4. Implicit links: if `max_link_k > 0`:
   - **Hybrid mode** (`retrieval_mode="hybrid"` and `embedding_enabled=True`): `retrieval.find_similar(graph, node, k=max_link_k, min_similarity=min_link_similarity, exclude={node.id})`. Candidate recall is the union of tag-index buckets for the node's tags and the top dense neighbours (all nodes on small graphs); each candidate is scored by `0.5·dense_cosine + 0.3·token_Jaccard + 0.2·tag_Jaccard` when dense is active, or `0.6·token_Jaccard + 0.4·tag_Jaccard` when dense is unavailable. Matches are passed to the edge proposer; default proposals create `node.id -> target.id` as `related_to` with `weight=similarity`, `created_by="hybrid"`, and metadata `{similarity, tag_overlap, lexical, dense, embedding_model}`. Subject to governance.
   - **Lexical mode** (`retrieval_mode="lexical"` or `embedding_enabled=False`): the original `find_similar_by_tags(node.tags, k=max_link_k, min_similarity=min_link_similarity, exclude={node.id})`; each match becomes a `related_to` edge with `weight=Jaccard`, subject to governance. No embeddings are computed.
5. Contradiction detection if `check_contradictions` is not `None` (overrides config) else `config.contradiction_detection`; calls `ContradictionDetector.detect_and_apply(graph, node)`.
6. Returns the new node id.

### 8.3 `query`

```python
query(
    context: str,
    k: int = 5,
    weights: Tuple[float, float, float] | None = None,
    anchor: str | None = None,
    include_superseded: bool = False,
) -> List[QueryResult]
```

Delegates to `QueryEngine.query` (§11), including touch-update of returned nodes.

### 8.4 `research_trace`

```python
research_trace(node_id: str) -> ResearchTrace
```

1. `chain = graph.trace_provenance(node_id)`.
2. Classifies steps: `status == SUPERSEDED` → `superseded_claims` (deduped); `node_type in ("paper", "reference", "source")` → `source_papers`.
3. For the traced node and every step node, outgoing `supersedes` edges add their targets to `superseded_claims` (so an older claim superseded by a claim in the chain is surfaced even though the backward walk does not follow the `supersedes` edge direction from new to old).
4. Returns `ResearchTrace(answer_node_id, supporting_chain, superseded_claims, contradicting_claims=chain.contradictions, source_papers)`.

### 8.5 `prune`

```python
prune(threshold: float = 0.5, strategy: str = "drop") -> List[str]
```

Delegates to `Pruner.prune` (§14), returning removed/replaced node ids.

### 8.6 Persistence and loading

- `export(path, format="json")` — `"json"` → `export_json`; `"binary"` → `export_binary`; other raises `ValueError`.
- `import_(path, format="json")` — imports and calls `load_graph`, replacing the current graph.
- `load_graph(graph: ContextGraph)` — swaps `_graph`, rebuilds `_query_engine` (reusing the existing `_retrieval` service and its embedder state) and `_pruner` (governance, extractor, config preserved). Contradiction detector already holds config/llm/retrieval and operates on the passed graph, so no rebuild needed.
- `__repr__` → `CtxFlow(nodes=N, edges=M)`; `__len__` → node count.

---

## 9. Extraction

Extraction is pluggable through the `Extractor` abstract base class (`src/ctxflow/extractors.py`). The framework calls three methods: during ingestion (`extract_tags`, `summarize`), during querying (`extract_tags` on the query), and during prune-compaction (`summarize_nodes`).

### 9.1 `Extractor` interface

```python
extract_tags(text: str) -> Set[str]
summarize(text: str) -> str
summarize_nodes(nodes: List[Node]) -> str
```

Subclass it to plug in LLM extraction, spaCy NER, or custom pipelines.

### 9.2 `DefaultExtractor`

Zero-dependency rule-based extractor.

Constructor: `DefaultExtractor(max_tags=20, max_summary_sentences=3, stop_words=None)`.

- **Tags:** regex `\b[a-zA-Z]{3,}\b` over lowercased text, removed stop words (a fixed small English set in `_STOP_WORDS`), ranked by descending frequency, capped at `max_tags`, returned as a set.
- **Summary:** first `max_summary_sentences` sentences (sentence split on whitespace after `.!?`), joined with spaces; empty input → `""`.
- **`summarize_nodes`:** joins each node's `summary` (falling back to `summarize(content)`) with `" | "`.

### 9.3 `LLMExtractor`

`LLMExtractor` implements `Extractor` on top of an `LLMCallable` (`(prompt, system="") -> str`).

Constructor:

```python
LLMExtractor(
    llm,
    max_tags: int = 20,
    fallback: Extractor | None = None,
    cache: ExtractionCache | None = None,
    extraction_retries: int = 2,
    model_version: str = "default",
    prompt_version: str = "v1",
)
```

`extraction_retries < 0` raises `ValueError`. Behavior:

- **`extract_tags`** — prompts the LLM with `_TAG_SYSTEM` (JSON array of lowercase strings), parses via `_parse_tag_response`, truncates to `max_tags`; retries up to `extraction_retries`; falls back to `fallback` (or truncation heuristics) on failure/malformed output.
- **`summarize`** — `_SUMMARY_SYSTEM` (concise 1–3 sentence summary), falling back on errors.
- **`summarize_nodes`** — `_MULTI_SUMMARY_SYSTEM` synthesis across excerpts; falls back to `fallback.summarize_nodes(nodes)` or concatenation.
- **`extract_atomic_memories(text, ...)`** — `_ATOMIC_SYSTEM` prompts for a JSON list of `{text, type, entities, claims, refs}` objects; each is validated as `AtomicMemory` (Pydantic model, `extra="forbid"`, non-empty `text`/`type`). `_atomic_from_value` / `_parse_atomic_response` sanitize malformed entries. An empty message returns `[]`.
- **`extract_claims(text)`** — `_CLAIM_SYSTEM` prompts for structured `claim` / `method` / `result` / `finding` / `hypothesis` items with `text`, `confidence` (0–1), and `tags`; parsed by `_parse_claims_response`. Used by ResearchOS paper extraction.
- Response caching is keyed by `extraction_key(operation, text, model_version, prompt_version)` (SHA-256 of text) and `event_extraction_key(event_hash, ...)` for atomic extraction results.

### 9.4 `ExtractionCache` (`extraction_cache.py`)

- Protocol: `get(key) -> Any | None`, `set(key, value) -> None`.
- `InMemoryExtractionCache`: process-local dictionary with `__len__`.
- Keys: `f"{operation}:{model_version}:{prompt_version}:{sha256(text)}"`; atomic event key `f"atomic:{model_version}:{prompt_version}:{event_hash}"`.

### 9.5 Groq provider (`ctxflow/providers/groq.py`)

- `GroqEmptyContentError(RuntimeError)` — raised when the chat completion returns empty content (message includes model and `finish_reason`).
- `GroqLLM(api_key=None, timeout=30.0, model=GROQ_CHAT_MODEL, temperature=0.0, max_tokens=1024)` implements `__call__(prompt, system="") -> str`. API key resolution: explicit `api_key` or environment `GROQ_API_KEY`; missing key raises `ValueError`.
- Factories:
  - `create_groq_extractor(*, api_key=None, cache=None, extraction_retries=2, timeout=30.0, model=GROQ_CHAT_MODEL, temperature=0.0, max_tokens=1024) -> LLMExtractor`
  - `create_groq_edge_proposer(*, api_key=None, threshold=0.7, timeout=30.0, model=GROQ_CHAT_MODEL, temperature=0.0, max_tokens=1024) -> LLMEdgeProposer`

Any callable satisfying `(prompt, system="") -> str` works with `LLMExtractor`, `ContradictionDetector`, and `LLMEdgeProposer`, so alternate providers can be injected directly.

---

## 10. Governance

`GovernanceEngine` (`src/ctxflow/governance.py`) enforces structural limits and optional query normalization.

```python
GovernanceEngine(config: CtxFlowConfig)
```

| Method | Behaviour |
|---|---|
| `can_add_edge(graph, source_id) -> bool` | `True` if `degree_cap_enabled` is `False` OR `graph.out_degree(source_id) < degree_cap`; `False` otherwise |
| `add_edge(graph, edge) -> bool` | If `can_add_edge(graph, edge.source_id)`, calls `graph.add_edge(edge)` and returns its result; otherwise returns `False` (edge dropped) |
| `normalize_score(score, degree) -> float` | If `config.degree_normalization`: `score / (degree + 1)`; otherwise `score` |

The degree cap applies only to the **outgoing** degree of the edge's source, checked immediately before insertion. Removing an edge frees capacity. Query normalization uses `total_degree = out_degree + in_degree` of the scored node. Governance is Python-side; the Rust topology adapter explicitly constructs the Rust core with `degree_cap=None` to avoid double enforcement.

---

## 11. Query engine and scoring

`QueryEngine` (`src/ctxflow/query.py`) is stateless apart from config/extractor/governance/retrieval references:

```python
QueryEngine(config, extractor, governance, retrieval=None)
query(graph, context, k=5, weights=None, anchor=None, include_superseded=False) -> List[QueryResult]
```

### 11.1 Hybrid scoring (default)

With `retrieval_mode="hybrid"` and `embedding_enabled=True`, `QueryEngine` delegates relevance to `RetrievalService.query_signals(graph, context, query_tags)`:

1. **Tag overlap:** `Jaccard(query_tags, n.tags)`.
2. **BM25 lexical:** tokenized (`[a-z0-9]+`, lowercase) BM25 over `n.content + sorted(n.tags)` using `config.bm25_k1` / `config.bm25_b`, normalized by the maximum score in the candidate set.
3. **Dense:** cosine similarity between the query embedding and each node embedding, clamped to `[0, 1]`. Node embeddings are lazily computed/cached (by node id + text fingerprint) and written back to `node.embedding` when absent; a caller-supplied vector with the active dimension is trusted. Incompatible dimensions are recomputed.
4. **Fusion:** each signal's positive scores are ranked and fused with reciprocal-rank fusion `1 / (rrf_k + rank)` (`rank` starting at 1, `config.rrf_k` default 60). The summed RRF score is normalized by the maximum fused score to produce `relevance ∈ [0, 1]` (0 when no signal matches).

Then, for every node `n`:

```
recency_score   = 1 / (1 + max(now - n.timestamp, 0))
proximity_score = 1 / (1 + hop_distance)  if anchor given and n reachable in bfs_distances
                  1.0                     if anchor given and n.id == anchor
                  0.0                     otherwise (no anchor, or unreachable within depth)
score           = α * relevance + β * recency_score + γ * proximity_score
score           = governance.normalize_score(score, graph.total_degree(n.id))
```

`score_breakdown` keys in hybrid mode: `tag_overlap`, `lexical`, `dense`, `relevance`, `recency`, `proximity`, optionally `contested`.

If no embedder is available (explicit `bge` without `sentence-transformers`, or an embedder error), retrieval degrades automatically: `dense` is 0 and RRF fuses only tag overlap and BM25; a runtime dense failure flips `dense_available` off for subsequent calls without raising.

### 11.2 Lexical / explicit-weight scoring (fallback and compatibility)

The original formula is used exactly when `retrieval_mode="lexical"`, `embedding_enabled=False`, or any query passes an explicit `weights=(α, β, γ)` tuple. (An unavailable embedder under hybrid mode does not switch to this formula; hybrid scoring continues with tag + BM25 fusion and `dense = 0`.)

```
tag_score       = Jaccard(extractor.extract_tags(context), n.tags)
recency_score   = 1 / (1 + max(now - n.timestamp, 0))
proximity_score = as above
score           = α * tag_score + β * recency_score + γ * proximity_score
score           = governance.normalize_score(score, graph.total_degree(n.id))
```

`score_breakdown` keys in this path: `tag_overlap`, `recency`, `proximity`, optionally `contested`. Explicit per-query weights therefore remain an exact manual override (e.g. `weights=(1, 0, 0)` yields `score == score_breakdown["tag_overlap"]` before degree normalization).

- `(α, β, γ)` come from `weights` if provided, otherwise `config.alpha/beta/gamma` (default `0.5/0.3/0.2`). Per-query weights are **not** re-validated to sum to 1 (config validation only).
- `include_superseded=False` skip: nodes whose `status == NodeStatus.SUPERSEDED` are excluded from results. With `True` they are scored and returned (useful for auditing).
- `CONTESTED` nodes are included and flagged with `score_breakdown["contested"] = 1.0`.
- BFS distances from `anchor` use `graph.bfs_distances(anchor, max_depth=config.bfs_max_depth)` (undirected, all layers); if the anchor is missing, distances stay empty and proximity is 0 except that the missing anchor is not a node anyway.

### 11.3 Ranking and side effects

1. Sort all scored results by descending `score` (stable Python sort; ties keep node insertion order).
2. Take top `k`.
3. Call `result.node.touch()` on every returned node — mutating `last_accessed` and incrementing `access_count` on the **live Node objects** stored in the graph (these feed pruning staleness). Note: touching does not re-serialize through the topology; it's a payload-only change.

### 11.4 Embeddings and retrieval service

- `RetrievalService` (`src/ctxflow/retrieval.py`) owns the embedder, lazy node-vector cache, BM25 scorer, RRF fusion and hybrid neighbour search. It is independent of the graph backend: the Rust topology core remains vector-free while Python stores payloads and embeddings.
- Embedder selection (`create_sync_embedder`): `hash` (default; deterministic offline `HashEmbedder`, 384 dims), `bge` (`LocalBGEEmbedder` with `config.embedding_model`; raises and degrades to lexical if `sentence-transformers` is missing), `auto` (BGE when loadable, otherwise hash with a warning). A custom `embedder` passed to `CtxFlow` or `RetrievalService` overrides this.
- `SyncEmbedder` wraps the async memory embedder protocol for synchronous callers and works even when called from inside a running event loop (uses a worker thread).
- `RetrievalService.find_similar` powers hybrid ingest linking and contradiction candidate selection; it fuses dense cosine (0.5), token Jaccard (0.3) and tag Jaccard (0.2), or token (0.6) + tag (0.4) when dense is unavailable.

Embedding-based retrieval in the durable memory subsystem (`MemoryStore.search`) and Laya candidate retrieval are separate and unchanged.

---

## 12. Contradiction and supersession detection

`src/ctxflow/contradiction.py` implements `ContradictionDetector(config, llm=None)`.

- `enabled` property: `llm is not None and config.contradiction_detection`.
- If enabled without an LLM, all detection methods return empty/`None`.

### 12.1 Pipeline

1. **`find_candidates(graph, new_node, *, max_candidates=10) -> List[Node]`**
   - In hybrid mode (when a `RetrievalService` with `hybrid_enabled` is available), runs `retrieval.find_similar(graph, new_node, k=max_candidates, min_similarity=config.contradiction_similarity_threshold, exclude={new_node.id})` and keeps active matches sorted by descending fused similarity.
   - In lexical mode (or without a retrieval service): returns `[]` if the new node has no tags; otherwise runs `graph.find_similar_by_tags(new_node.tags, k=max_candidates, min_similarity=config.contradiction_similarity_threshold, exclude={new_node.id})`, keeping only `status == ACTIVE` nodes sorted by descending tag similarity.
2. **`check_contradictions(new_node, candidates) -> List[ContradictionResult]`**
   - Returns `[]` without an LLM or candidates.
   - For each candidate, `_check_pair` builds `_USER_PROMPT_TEMPLATE` (with node types and contents of existing node A and new node B) and calls the LLM with `_SYSTEM_PROMPT`.
   - `_parse_response` parses JSON (`relation`, `confidence`, `evidence`), tolerant of surrounding text/markdown fencing. Result relation is normalized; results with relation `"unrelated"` are dropped.
   - Allowed relations: `supersedes`, `contradicts`, `supports`, `unrelated`.
3. **`apply_supersession(graph, new_node_id, old_node_id, result) -> Optional[Edge]`**
   - Returns `None` if old node is missing.
   - Creates `Edge(new -> old, relation_type=result.relation, weight=confidence, confidence=confidence, metadata={"confidence": ..., "evidence": ...})` with `created_by` default `"rule"` (dataclass default).
   - Adds the edge through `GovernanceEngine.add_edge`; if rejected (degree cap) returns `None`.
   - On `supersedes`: old node `status = NodeStatus.SUPERSEDED`, `superseded_by = new_node_id`.
   - On `contradicts`: old node `status = NodeStatus.CONTESTED` (superseded_by untouched).
   - On other relations (e.g. `supports`): edge only, status unchanged.
   - Exception safety: if insertion/status update raises, the new edge is removed and the old node's `status`/`superseded_by` restored, then the exception re-raised.
4. **`detect_and_apply(graph, new_node, *, max_candidates=10) -> List[ContradictionResult]`**
   - No-op returning `[]` unless `enabled`.
   - Finds candidates, checks them, and applies only results whose `confidence >= config.contradiction_confidence_threshold` (default 0.7). Returns applied results.

### 12.2 Semantics in queries and traces

- Superseded nodes are hidden from default queries; contested nodes are returned with a `contested` breakdown flag.
- `research_trace` surfaces superseded targets of outgoing `supersedes` edges and all contradiction-adjacent nodes collected during provenance walk.

---

## 13. Provenance and research trace

`ContextGraph.trace_provenance` performs the backward BFS through relation-category `PROVENANCE` edges (`follows`, `derived_from`, `extracted_from`, `references`) and collects `ContradictionResult`-typed contradiction neighbors (`supersedes`, `contradicts`). See §7.7 for the exact algorithm.

`CtxFlow.research_trace(node_id)` wraps that chain into `ResearchTrace` (§8.4). Classification rules worth noting:
- `source_papers` collects chain nodes with `node_type` in `("paper", "reference", "source")` (the `NODE_TYPES` vocabulary contains `paper` and `source`; `"reference"` is an additional accepted label).
- `superseded_claims` includes chain nodes with status `superseded` **plus** targets of outgoing `supersedes` edges from any chain node or the traced node itself.
- `contradicting_claims` is `chain.contradictions` (pairs of node and connecting edge).

In the Rust binding, `Graph.trace_provenance(key, max_depth)` returns node keys of the backward provenance set (no edge objects; the Python `ContextGraph` uses its own reconstructed edges for the Python `ProvenanceChain`). The benchmark notes provenance traversal returns the same node set as Python but in a different step order.

---

## 14. Pruning, compaction, and maintenance

### 14.1 `Pruner` (`src/ctxflow/pruning.py`)

```python
Pruner(config: CtxFlowConfig, extractor: Extractor)
prune(graph, threshold=0.5, strategy="drop") -> List[str]
```

Unknown `strategy` raises `ValueError` (`"drop"` or `"summarize"`). Empty graph or no stale nodes returns `[]`.

**Staleness score** for node `n`, with `now = time.time()` and `max_age = max(now - min(node.timestamp), 1.0)` across all nodes:

```
age_score      = min((now - n.timestamp) / max_age, 1.0)       # max_age > 0 always (>=1)
access_score   = 1 / (1 + n.access_count)                       # fewer accesses => higher
recency_score  = min((now - n.last_accessed) / max_age, 1.0) if last_accessed > 0 else 1.0
staleness      = w_age * age_score + w_access * access_score + w_recency * recency_score
```

Weights default `0.4 / 0.3 / 0.3` (`prune_age_weight`, `prune_access_weight`, `prune_recency_weight`). Nodes with `staleness > threshold` are stale (`prune_min_access` is defined in config as a candidate filter but the current `_find_stale` loop does not apply it — candidates are threshold-only).

- **`drop`** (`_drop`): removes each stale node via `graph.remove_node` and returns ids actually removed.
- **`summarize`** (`_summarize`):
  1. `_find_clusters` computes connected components within the subgraph induced by stale nodes (considering edges in both directions across all layers; BFS/DFS over stale neighbors).
  2. For each cluster: collects external (non-stale) neighbors connected by outgoing or incoming edges; builds a summary node `Node(content=extractor.summarize_nodes(cluster_nodes), summary=same, tags=union of cluster tags, node_type="summary", metadata={"compacted_from": [ids]})`.
  3. Removes all stale nodes in the cluster (added to returned `removed` list).
  4. Adds the summary node and creates `summarizes` edges from the summary node to each still-existing external neighbor with weight 1.0 (directly via `graph.add_edge`, bypassing governance).
  - Returns the ids of removed stale nodes (summary ids are not included).

### 14.2 Offline compaction helper (`src/ctxflow/maintenance.py`)

```python
@dataclass(frozen=True)
class CompactionResult:
    removed_node_ids: tuple[str, ...]
    nodes_before: int
    nodes_after: int

compact_graph(graph, *, threshold=0.5, strategy="summarize",
              config=None, extractor=None) -> CompactionResult
```

Runs `Pruner(config or CtxFlowConfig(), extractor or DefaultExtractor()).prune(...)` explicitly as a maintenance operation; intentionally not called from ingestion or query paths. The script `scripts/compact_graph.py` exposes this operation for persisted data.

---

## 15. Serialization

`src/ctxflow/serialization.py` supports JSON (default, no extra dependency) and MessagePack (optional `binary` extra).

Payload format (version 1):

```json
{
  "version": 1,
  "nodes": [
    {"id": "...", "content": "...", "summary": "...", "embedding": null,
     "tags": ["sorted", "tags"], "node_type": "generic", "timestamp": 0.0,
     "metadata": {}, "last_accessed": 0.0, "access_count": 0,
     "status": "active", "superseded_by": null}
  ],
  "edges": [
    {"source_id": "...", "target_id": "...", "relation_type": "related_to",
     "weight": 1.0, "timestamp": 0.0, "metadata": {},
     "confidence": 1.0, "created_by": "rule"}
  ]
}
```

- Nodes are serialized with sorted tag lists for deterministic output.
- Edges are collected via `graph.get_edges_from(node.id)` for every node, reconstructing Python metadata/full precision.
- Import reconstructs `ContextGraph()` (default backend resolution: Rust when available), adds nodes then edges. Missing optional fields receive defaults (`node_type="generic"`, `timestamp=0.0`, `status="active"`, `relation_type="related_to"`, `weight=1.0`, `confidence=1.0`, `created_by="rule"`).
- API functions: `export_json(graph, path)`, `import_json(path) -> ContextGraph`, `export_binary(graph, path)`, `import_binary(path) -> ContextGraph`. Binary uses `msgpack.packb(payload, use_bin_type=True)` / `unpackb(raw=False)` and raises `ImportError` with the `pip install ctxflow[binary]` hint if missing.
- Edge layer routing is not stored explicitly; on import edges re-route through `layer_for_relation(relation_type)` in the target graph. Custom relation registrations in `RELATIONS` are process-global, so import in a fresh process relies on the built-in table or explicit `register_relation` calls.

---

## 16. Durable memory subsystem

`src/ctxflow/memory/` is the Week 1–2 durable memory contract and its implementations. It is separate from the lightweight core graph: memory rows are denormalized for reads, versions are append-only, and the graph edges/provenance are stored relationally. Async throughout; production storage is PostgreSQL + `pgvector`, with an in-memory store for tests and fixtures.

### 16.1 Enums and data types (`memory/store.py`)

**`MemoryType(str, Enum)`:** `conversation`, `fact`, `decision`, `observation`, `tool_result`, `document`, `task`, `correction`, `summary`, `user_preference`.

**`MemoryTier(str, Enum)`** (cognitive views over one table): `working`, `episodic`, `semantic`.

**`ValidityState(str, Enum)`:** `valid`, `stale`, `contradicted`, `requires_review`, `superseded`.

**`Relation(str, Enum)`:** `derived_from`, `depends_on`, `based_on`, `summary_of`, `caused_by`, `supersedes`, `contradicts`, `duplicate_of`, `follows`, `related_to`.

**`SourceType(str, Enum)`:** `user_message`, `assistant_message`, `tool_output`, `document`, `derived`, `external`.

**`Memory`** (mutable dataclass):

| Field | Type | Default |
|---|---|---|
| `text` | `str` | required |
| `id` | `str` | `uuid4().hex[:16]` |
| `memory_type` | `MemoryType` | `CONVERSATION` |
| `tier` | `MemoryTier` | `EPISODIC` |
| `created_at` | `datetime` (aware UTC) | now |
| `session_id` | `str \| None` | `None` |
| `project_id` | `str` | `"default"` |
| `source` | `str` | `""` |
| `importance` | `float` | `0.0` |
| `access_count` | `int` | `0` |
| `current_version` | `int` | `1` |
| `validity` | `ValidityState` | `VALID` |
| `archived` | `bool` | `False` |
| `entities` | `list[str]` | `[]` |
| `embedding_model` | `str` | `""` |
| `embedding` | `list[float]` | `[]` |
| `token_counts` | `dict[str, int]` | `{}` |

**`MemoryVersion`** (frozen, append-only): `memory_id`, `version`, `text`, `embedding`, `created_at`, `reason`, `supersedes_version: int | None`, `actor`.

**`Edge`** (frozen, memory graph): `src`, `dst`, `relation: Relation`, `weight=1.0`, `confidence=1.0`, `created_by="rule"`, `created_at=now`.

**`Provenance`** (frozen): `memory_id`, `source_type: SourceType`, `source_id=None`, `author=None`, `tool=None`, `extraction_confidence=1.0`, `parent_memories=[]`, `created_at=now`.

**`ScoredId`** (frozen): `memory_id`, `score`. **`Subgraph`** (frozen): `nodes: list[Memory]`, `edges: list[Edge]`.

**`StorageTier(str, Enum)`** (paging temperature, distinct from cognitive `MemoryTier`): `hot`, `warm`, `cold`. **`MemoryPage`** (frozen): `memories`, `next_cursor: str | None`.

### 16.2 Storage tier rules

Constants: `HOT_IMPORTANCE = 0.8`, `HOT_WINDOW = timedelta(days=1)`, `_COLD_VALIDITY = (SUPERSEDED, STALE)`.

`storage_tier(memory, *, now=None, hot_window=HOT_WINDOW, hot_importance=HOT_IMPORTANCE)`:

1. `cold` if `memory.archived` or `memory.validity in (superseded, stale)`.
2. `hot` if `memory.tier is WORKING` or `memory.importance >= 0.8` or `created_at >= now - 1 day`.
3. else `warm`.

PostgreSQL `list_page` mirrors this predicate in SQL (`CASE WHEN ...`).

### 16.3 Store protocols

**`MemoryStore`** (required async surface):

- `add(memory) -> str`
- `get(memory_id, version=None, as_of=None, *, project_id="default") -> Memory | None`
- `create_version(memory_id, new_text, reason, supersedes_version, actor, *, embedding=None, project_id="default") -> int`
- `search(query_emb, query_text, k, *, project_id="default", types=None, include_archived=False, include_history=False, as_of=None) -> list[ScoredId]`
- `neighbors(memory_id, *, project_id="default", depth, relations=None, direction="both", max_nodes=200, fanout_cap=20) -> Subgraph`
- `get_version_history(memory_id, *, project_id="default") -> list[MemoryVersion]`

**`PagedMemoryStore`** (optional capability protocol):

- `list_page(*, project_id="default", cursor=None, limit=100, tier=None, types=None, now=None) -> MemoryPage`
- `edges_for(memory_ids, *, project_id="default", direction="out") -> list[Edge]`

Implementations additionally provide `add_edge`, `add_provenance`, `get_provenance`, `record_access`, and run-event methods (optional via `getattr` in ingestion).

### 16.4 Event ingestion (`memory/ingestion.py`)

**`Event`** (frozen):

| Field | Type | Default |
|---|---|---|
| `event_id` | `str` | required |
| `session_id` | `str` | required |
| `ts` | `datetime` | required |
| `role` | `str` | required |
| `content` | `str` | required |
| `project_id` | `str` | `"default"` |
| `tool_name` | `str \| None` | `None` |
| `metadata` | `dict[str, Any]` | `{}` |

**`IngestResult`** (frozen): `event_hash: str`, `memory_ids: list[str]`, `duplicate: bool = False`, `edge_enrichment_failed: bool = False`. A failed optional edge enrichment is observable while the core event remains idempotently committed; a later worker can retry enrichment without replaying ingestion.

**`EventIngestor` constructor:**

```python
EventIngestor(
    store: MemoryStore,
    embedder: Embedder,
    extractor: Any | None = None,
    *,
    tokenizer: TokenizerAdapter | None = None,
    edge_proposer: LLMEdgeProposer | None = None,
    duplicate_threshold: float = DEFAULT_DUPLICATE_THRESHOLD,   # 0.95
    importance_weights: ImportanceWeights | None = None,
    provider_timeout: float = 30.0,
    provider_retries: int = 2,
)
```

Validation: `0 <= duplicate_threshold <= 1`; `provider_timeout > 0`; `provider_retries >= 0`. Default tokenizer `SimpleTokenizer()`.

State: `_seen: dict[event_hash, memory_ids]` (in-process idempotency cache), `_last_by_session`, `_events`, `_known_memories`, `_edge_enrichment_failures`.

**`ingest(event) -> IngestResult` steps:**

1. **Event hash:** `sha256(event.event_id)` for project `"default"`, else `sha256(f"{project_id}:{event_id}")`. If already in `_seen`, returns the prior `IngestResult` with `duplicate=True` (and stored enrichment failure flag).
2. **Extract atomic memories (`_extract`):**
   - No extractor: one raw memory built from the event via `_raw_memory` (`SimpleNamespace(text=event.content, type=classify_memory(...).value, entities=metadata.get("entities", []))`).
   - Extractor must provide `extract_atomic_memories` (else `TypeError`). It is called off-loop via `_provider_call(extract, event.content, event_hash=event_hash)` with `asyncio.wait_for` timeout and bounded retries. Exceptions are logged and yield `[]`.
   - Empty extraction falls back to one raw event memory. (So a message never disappears.)
3. **Embeddings:** `embed_texts(embedder, [item.text ...])` validates batch size, dimension, and finiteness.
4. **Memory construction:** deterministic id `sha256(f"{event_hash}:{index}:{event.role}:{item.text}")[:16]`, `MemoryType` from `_memory_type(item.type, event, text)` (tool events always `tool_result`; known `MemoryType` value preserved; otherwise `classify_memory(text)`), `tier=EPISODIC`, `created_at=event.ts`, `session_id`, `project_id`, `source=event.tool_name or event.role`, `embedding_model=embedder.model`, `embedding`, `entities`. Token counts are computed and cached via `count_tokens(memory, tokenizer)`.
5. **Temporal edges:** `follows` edges chain the first extracted memory from the previous memory of the same session (if any), then each subsequent memory from the previous one in this event.
6. **Dedup and edge enrichment candidates:** for each memory, retrieve up to `ANN_CANDIDATE_LIMIT` (5) same-type semantic candidates via `store.search(memory.embedding, memory.text, 5, types=[memory.memory_type])`, load each with `store.get`, and run `find_duplicates(..., threshold=duplicate_threshold, same_type=True)`. Canonical match (top similarity) adds a `duplicate_of` edge. If `edge_proposer` is configured, store `(memory, _retrieval_candidates(memory))` for post-commit enrichment.
7. **Importance:** `score_importance(memory, task_relevance=1.0 if event.tool_name else 0.5, dependent_count=outgoing edges from memory, max_dependent_count=max(1, len(edges)), novelty=1.0, weights=importance_weights)`.
8. **Provenance:** for each memory, `Provenance(memory_id, source_type=TOOL_OUTPUT if tool_name else USER_MESSAGE, source_id=event.event_id, tool=event.tool_name)`.
9. **Atomic persistence:**
   - if store has `persist_ingestions`: one transaction for all memories/edges/provenances keyed by event hash; `False` means another worker already claimed the event → return duplicate.
   - elif store has `persist_ingestion` and exactly one memory: single-memory atomic variant.
   - else: optional `claim_event(event_hash, event_id)`; then `store.add` per memory, `_add_edge` per edge, `_add_provenance` per provenance.
10. **In-process bookkeeping:** record `_seen[event_hash]`, `_events`, `_known_memories`, `_last_by_session[session_id]=memories[-1].id`.
11. **Access bump for duplicates:** if a canonical duplicate match was found and the store has `record_access`, `await record_access(match.memory_id)` (failure logged, not fatal).
12. **Optional LLM edge enrichment (post-commit):** for each `(memory, candidates)`, call `edge_proposer.propose` through `_provider_call`; each returned edge is inserted via `_add_edge`. Any exception sets `edge_enrichment_failed=True`, logs, and continues (does not fail ingestion). Migrations use `ON CONFLICT` on edges so retries are safe.
13. Return `IngestResult(event_hash, memory_ids, duplicate=False, edge_enrichment_failed=...)`.

### 16.5 Deduplication (`memory/deduplication.py`)

Constants: `DEFAULT_DUPLICATE_THRESHOLD = 0.95`, `ANN_CANDIDATE_LIMIT = 5`.

- `DuplicateMatch(memory_id, similarity)` frozen.
- `similarity(candidate, existing) -> float`: cosine similarity of embeddings; returns `0.0` if either empty, length mismatch, or zero norm.
- `find_duplicates(candidate, existing, *, threshold=0.95, same_type=True) -> list[DuplicateMatch]`: skips same id and (when `same_type`) differing `memory_type`; keeps `score >= threshold`; sorts by `(-similarity, memory_id)`. Validates threshold in `[0,1]`.
- `duplicate_edge(candidate_id, match) -> (candidate_id, match.memory_id, Relation.DUPLICATE_OF)`.

### 16.6 Importance scoring (`memory/importance.py`)

**`ImportanceWeights`** (frozen): `task_relevance=0.35`, `frequency=0.15`, `user_explicitness=0.20`, `dependent_count=0.15`, `novelty=0.15`; `validate()` requires each in `[0,1]` and sum ≈ 1.

`score_importance(memory, *, task_relevance=0.0, dependent_count=0, max_access_count=1, max_dependent_count=1, novelty=0.0, weights=None) -> float`:

```
explicit = 1.0 if memory.memory_type == USER_PREFERENCE else 0.0
score = w.task_relevance      * clamp01(task_relevance)
      + w.frequency           * normalize(memory.access_count, max_access_count)
      + w.user_explicitness   * explicit
      + w.dependent_count     * normalize(dependent_count, max_dependent_count)
      + w.novelty             * clamp01(novelty)
memory.importance = clamp01(score)
```

`normalize(value, maximum)` returns `0.0` when `maximum <= 0`, else `clamp01(value / maximum)`.

### 16.7 Classification (`memory/classification.py`)

- `MemoryClass(str, Enum)`: `conversation`, `fact`, `decision`, `observation`, `tool_result`, `user_preference`.
- `ClassificationExample(text, expected, tool_name=None)`, `ClassificationReport(total, correct, accuracy, confusion)`.
- `classify_memory(text, *, tool_name=None) -> MemoryClass`, prioritized rules:
  1. any `tool_name` → `tool_result`;
  2. whitespace-normalized lowercased text empty → `conversation`;
  3. ends with `?` → `conversation` (questions don't match factual prefixes);
  4. contains `"remember that"` or starts with a preference prefix (`i prefer`, `my preference`, `i want`, `i don't want`, `do not`, `don't`, `never`, `keep`, `prioritize`, `please ...`, `redact`, `the final demonstration must`, ...) → `user_preference`;
  5. starts with a decision prefix (`decided`, `decision:`, `we will`, `let's`, `i will`, `i'll`, `i have decided`, `we decided`, ...) → `decision`;
  6. starts with an observation prefix (`observed`, `noticed`, `measurement:`, `the result(s)`, `the evidence`, `the finding(s)`, `the data`, `the output`, `the analysis`, `this suggests/indicates/shows`, ...) → `observation`;
  7. starts with a fact prefix (`fact:`, `note:`, `the `, `a `, `an `, `this `, `these `, `those `, `it is`, `it was`, `there is/are`, `according to `, `based on `) → `fact`;
  8. default → `conversation`.
- `evaluate_classifier(examples) -> ClassificationReport` builds the full confusion matrix over all label values, accuracy, and counts.

### 16.8 Embeddings (`memory/embeddings.py`)

Constants: `BGE_MODEL_NAME = "BAAI/bge-small-en-v1.5"`, `BGE_EMBEDDING_DIMENSION = 384`.

- `Embedder` Protocol: attributes `model: str`, `dimension: int`, async `embed(text) -> list[float]`, `embed_many(texts) -> list[list[float]]`.
- `HashEmbedder(dimension=384, model="hash-v1")`: deterministic token-hash bag-of-words vector (`blake2b` 8-byte digest per `\w+` token: first 4 bytes → bucket index, bit 4 → ±sign), L2-normalized. Intended for development/CI, not semantic quality. `dimension < 2` raises `ValueError`.
- `LocalBGEEmbedder(*, model_name=BGE_MODEL_NAME, **model_kwargs)`: requires `sentence-transformers`; loads `SentenceTransformer`, checks dimension is 384 (uses `get_embedding_dimension` or `get_sentence_embedding_dimension`), serializes inference off-thread via `asyncio.to_thread` and a `threading.Lock`, encodes with `normalize_embeddings=True`; validates non-empty strings, batch size, dimension, finiteness. Constructor raises `RuntimeError` if package missing or model fails to load. `embed_query` delegates to `embed` (BGE query/passage distinction is not implemented as a prefix).
- Helpers: `embed_text(embedder, text)`, `embed_texts(embedder, texts)` (uses `embed_many` if present, validates count/dimension/finiteness), `embed_query(embedder, text)` (uses `embedder.embed_query` when available, else `embed`, validates dimension).

### 16.9 LLM edge proposer (`memory/edge_proposer.py`)

`LLMEdgeProposer(llm: Callable[..., str], *, threshold=0.7)`:

- `propose(memory, neighbors: Iterable[Memory]) -> list[Edge]`:
  - returns `[]` for no neighbors;
  - prompt lists `NEW MEMORY` (id, text) and `CANDIDATE [id] text` lines; system prompt `_EDGE_SYSTEM` asks for a JSON array with exactly `target_id`, `relation`, `confidence`, restricted to the memory `Relation` enum values;
  - calls `llm(prompt, system=_EDGE_SYSTEM)` if the callable accepts `system` (or `**kwargs`), else `llm(prompt)`;
  - strict validation: invalid JSON → `ValueError`; non-list → `ValueError`; each item must be an object with exactly those 3 keys; unknown target (must be among supplied neighbor ids) or unknown relation → `ValueError`; confidence must be numeric in `[0,1]`;
  - keeps proposals with `confidence >= threshold`, deduplicates by `(target_id, relation)`, returns `Edge(memory.id, target, Relation(relation), confidence=confidence, created_by="llm")`.
- `edge_precision_recall(predicted, gold) -> EdgePRReport` with `overall` and per-relation `EdgeMetrics(precision, recall, true_positives, predicted, gold)` based on `(src, dst, relation)` sets.

### 16.10 Tokens (`memory/tokens.py`)

- `TokenizerAdapter` Protocol: `tokenizer_id: str`, `count(text) -> int`.
- `SimpleTokenizer`: `tokenizer_id = "simple-v1"`; counts `\w+|[^\w\s]` regex matches.
- `count_tokens(memory, tokenizer) -> int`: computes once per tokenizer id into `memory.token_counts[tokenizer_id]` and returns it.

### 16.11 Run events and hash chains (`memory/run_events.py`)

- `RunEvent` (frozen): `run_id`, `project_id`, `sequence`, `event_type`, `event_data: dict`, `previous_hash: str | None`, `event_hash`, `created_at`.
- `event_hash(*, run_id, project_id, sequence, event_type, event_data, previous_hash) -> str`: SHA-256 of the canonical compact sorted JSON of those six fields.
- `verify_event_chain(events: list[RunEvent]) -> bool`: empty list valid; verifies same run/project, contiguous sequence starting at 0, previous-hash linkage (first is `None`), and each recomputed hash matches. Both stores expose `append_run_event(run_id, project_id, event_type, event_data) -> RunEvent` and `verify_run_event_chain(run_id) -> bool`. Postgres serializes appends per run with `pg_advisory_xact_lock(hashtext(run_id))` inside a transaction, reading the last sequence `FOR UPDATE`.

### 16.12 Paging (`memory/paging.py`)

`PagedMemoryGraph(store: PagedMemoryStore, project_id, *, page_size=100, max_pages=32, ttl_s=30.0)` is an LRU page cache:

- `GraphPage(memories, edges, next_cursor)`.
- `PageCacheStats(hits, misses, evictions)`.
- `page(cursor=None, *, tier=None, limit=None) -> GraphPage`: serves cached `(tier, cursor, size)` while within `ttl_s` (monotonic time); otherwise calls `store.list_page(...)` and `store.edges_for(ids, project_id=...)`, caches, evicts least-recently-used beyond `max_pages`.
- `iterate(*, tier=None) -> AsyncIterator[GraphPage]`: walks pages until `next_cursor is None`.
- `invalidate()` clears the cache; `warm(*, tier=HOT, max_pages=4) -> int` preloads pages; `cached_pages` property.
- Validation: `page_size` and `max_pages` must be positive; `limit` on page overrides size.

### 16.13 Retention (`memory/retention.py`)

- `RetentionPolicy(run_events_days: int = 90)` frozen; `run_events_days < 1` raises `ValueError`.
- `purge_run_events(pool, policy=None) -> int`: `DELETE FROM run_events WHERE created_at < NOW() - ($1 * INTERVAL '1 day')`, parses the deleted count from the asyncpg status string. Intentionally separate from request-time retrieval; run events are the only retention-managed records in the current schema. The script `scripts/retention.py` wraps it.

### 16.14 In-memory store (`memory/inMemorystore.py`)

`InMemoryMemoryStore` is a deterministic `MemoryStore` + `PagedMemoryStore` implementation used by fixtures and tests. Internal maps: `memories: dict[str, Memory]`, `versions: dict[str, list[MemoryVersion]]`, `edges: dict[(src, dst, Relation), Edge]`, `provenance: dict[str, Provenance]`, `run_events: dict[str, list[RunEvent]]`.

Semantics:
- **`add(memory)`**: idempotent — existing id returned unchanged; otherwise stores memory and initial version 1 (`reason="initial"`, `supersedes_version=None`, `actor="system"`), returns id.
- **`get(memory_id, version=None, as_of=None, *, project_id="default")`**: enforces project match; without version/as_of returns a copy with a copied embedding list; with `version` or `as_of` selects the matching version (highest version <= as_of for as_of) and returns a copy whose `text`, `embedding`, and `current_version` reflect that snapshot; `None` if absent.
- **`create_version(...)`**: requires current version match for `supersedes_version` (`ValueError` otherwise); appends version `current+1` with new text/embedding (defaults to existing embedding), updates the live memory `text`, `embedding`, `current_version`, returns the new version number.
- **`search(query_emb, query_text, k, ...)`**: scans memories filtered by project, archive flag, `validity != superseded` unless `include_history`, memory types, and optional `as_of` snapshot. Scores lexical keyword overlap (`_keyword_score`) and dense cosine (`_cosine`) separately, then **reciprocal-rank fusion**: `score = 1/(60 + keyword_rank) + 1/(60 + dense_rank)` with missing ranks at `len(candidates) + 60`; sorted by `(-score, memory_id)`; returns top `k`. `k <= 0` returns `[]`.
- **`neighbors(memory_id, *, project_id, depth, relations=None, direction="both", max_nodes=200, fanout_cap=20)`**: returns `Subgraph([], [])` if missing/wrong project; validates `depth >= 0`, limits `>= 1`, direction in `{both, in, out}`. BFS including the starting memory; incident edges sorted by `(-weight, src, dst)`, capped at `fanout_cap` per node visited, optional relation filter, up to `max_nodes` node ids; returns nodes and selected edges.
- **`get_version_history`**: versions in ascending order (empty if missing/wrong project).
- **`list_page(...)`**: filters project, `id > cursor`, types, and optional `tier` computed with `storage_tier(...)`; sorts by id, caps to `limit`, returns copies with copied embeddings and `next_cursor = last id` when more remain (`limit < 1` raises `ValueError`).
- **`edges_for(memory_ids, *, project_id, direction="out")`**: edges touching ids where both endpoints belong to the project, sorted by `(src, dst, relation.value)`; direction validates `{out, in, both}`.
- **`record_access(memory_id)`**: increments `access_count`, adds `0.05` to importance capped at `1.0`; unknown id raises `KeyError`.
- **`add_edge(edge)`**: requires both endpoints to exist (`KeyError`) and same project (`ValueError`); stores/replaces by `(src, dst, relation)`.
- **`add_provenance`** requires existing memory (`KeyError`); **`get_provenance`** checks project ownership.
- **`append_run_event`** appends to per-run list with sequence = list length, `previous_hash` = last hash, computes hash; **`verify_run_event_chain(run_id)`** uses `verify_event_chain`. An `_edge_enrichment_failed`-style map is not here; ingestion keeps its own failure map.

Note: `InMemoryMemoryStore` defines a static `_keyword_score(query_terms, text)`, `_cosine(left, right)`, and `_rank(scores)` helper used by `search`.

### 16.15 PostgreSQL schema (`migrations/`)

Migration `001_memory_schema.sql` establishes the base contract and enables `CREATE EXTENSION IF NOT EXISTS vector`:

**`ingestion_events`** — `event_hash TEXT PRIMARY KEY`, `event_id TEXT NOT NULL`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`. Records event claim before creating memories so retries remain idempotent across restarts.

**`memories`** — `id TEXT PRIMARY KEY`, `text TEXT NOT NULL`, `memory_type TEXT`, `tier TEXT`, `created_at TIMESTAMPTZ`, `session_id TEXT`, `source TEXT DEFAULT ''`, `importance DOUBLE PRECISION DEFAULT 0 CHECK (0..1)`, `access_count INTEGER DEFAULT 0 CHECK (>=0)`, `current_version INTEGER DEFAULT 1 CHECK (>=1)`, `validity TEXT DEFAULT 'valid'`, `archived BOOLEAN DEFAULT FALSE`, `entities TEXT[] DEFAULT '{}'`, `embedding VECTOR(384)`, `embedding_model TEXT DEFAULT ''`, `token_counts JSONB DEFAULT '{}'`.

**`memory_versions`** — `(memory_id REFERENCES memories ON DELETE default, version)` primary key, `text`, `embedding VECTOR(384)`, `created_at`, `reason`, `supersedes_version`, `actor`. Append-only history.

**`graph_edges`** — `(src, dst, relation)` primary key, `weight DOUBLE PRECISION DEFAULT 1`, `confidence DOUBLE PRECISION DEFAULT 1 CHECK (0..1)`, `created_by TEXT`, `created_at TIMESTAMPTZ`; endpoints reference `memories(id)`.

**`provenance`** — `memory_id TEXT PRIMARY KEY REFERENCES memories(id)`, `source_type`, `source_id`, `author`, `tool`, `extraction_confidence DOUBLE PRECISION CHECK (0..1)`, `parent_memories TEXT[] DEFAULT '{}'`, `created_at`.

Indexes: HNSW `memories_embedding_hnsw_idx USING hnsw (embedding vector_cosine_ops)`; `memories_type_validity_idx (memory_type, validity, archived)`.

Subsequent migrations:

- **`004_bge_small_384_dimension.sql`** — aligns/verifies the 384-dimension BGE column (BAAI/bge-small-en-v1.5) with the hash fallback.
- **`005_memory_scope_and_run_events.sql`** (additive, idempotent) — adds `memories.project_id TEXT NOT NULL DEFAULT 'default'`, index `memories_project_validity_idx (project_id, validity, archived)`, and table **`run_events`**:
  `run_id`, `project_id`, `sequence INTEGER CHECK (>=0)`, `event_type`, `event_data JSONB DEFAULT '{}'`, `previous_hash TEXT`, `event_hash TEXT`, `created_at TIMESTAMPTZ DEFAULT NOW()`, `PRIMARY KEY (run_id, sequence)`, `UNIQUE (run_id, event_hash)`, index `run_events_project_created_idx (project_id, created_at)`.
- **`006_project_graph.sql`** (additive, idempotent, independent of memory tables) — `project_graphs(project_id PRIMARY KEY, updated_at)`, `project_graph_nodes(project_id, node_id, data JSONB, PK (project_id, node_id))`, `project_graph_edges(project_id, src, dst, relation, data JSONB, PK (project_id, src, dst, relation))` with cascade foreign keys to nodes and index on `(project_id, dst)`. Used by `PostgresGraphStore` / ResearchOS `RESEARCHOS_GRAPH_BACKEND=postgres`.
- **`007_claim_embeddings.sql`** (additive, idempotent) — `project_claim_embeddings(project_id, claim_id, embedding_model, fingerprint, embedding VECTOR(384), updated_at, PK (project_id, claim_id, embedding_model))` with HNSW cosine index and scope index. The API also ensures this schema at startup (`researchos.claim_similarity.PgVectorClaimStore.ensure_schema`), so existing volumes needn't apply it by hand.

### 16.16 PostgreSQL store semantics (`memory/postgres_store.py`)

`PostgresMemoryStore(pool, *, embedding_dimension: int | None = None)` uses `asyncpg`; `_checked_vector` validates/model-casts embeddings (formatting pgvector strings) and raises on dimension mismatch.

| Method group | Behaviour |
|---|---|
| `add(memory)` | Inserts memory row + initial version 1 in a transaction; uses `_insert_memory` / `_insert_initial_version`; `ON CONFLICT` handling makes duplicates safe |
| `persist_ingestion(event_hash, event_id, memory, edge, provenance) -> bool` | Atomic single-memory event: transaction inserts `ingestion_events ... ON CONFLICT DO NOTHING RETURNING event_hash`; `None` → `False` (already owned); else inserts memory, initial version, optional edge, provenance |
| `persist_ingestions(event_hash, event_id, memories, edges, provenances) -> bool` | Atomic multi-memory variant; optional LLM edges are added after commit by `EventIngestor`, so provider failure cannot roll back the event |
| `get(memory_id, version=None, as_of=None, *, project_id)` | Current row or join to `memory_versions` selecting exact version / latest `created_at <= as_of`, project-scoped |
| `create_version(...)` | Transaction: `SELECT ... FOR UPDATE` current row, verify `supersedes_version` equals current, append version `current+1` (embedding defaults to stored current embedding), update `memories.text/embedding/current_version` |
| `search(query_emb, query_text, k, ...)` | `k<=0` → `[]`. Project-filtered; archived excluded unless `include_archived`; `validity <> 'superseded'` unless `include_history`; optional `types`. Without embedding: rows with score `0.0`, text `ILIKE '%query_text%'` if non-empty, ordered `created_at DESC`, `LIMIT k` (with `as_of`: joins lateral latest version `created_at <= as_of`). With embedding: pgvector cosine similarity `1 - (embedding <=> $1::vector)` ordered by distance ascending, `LIMIT k`; `as_of` analog using version embeddings. Returns `ScoredId(id, score)` |
| `neighbors(...)` | BFS per level/current node, queries `graph_edges` filtered by direction, allowed relations, project verification via `EXISTS` on both endpoints, ordered `weight DESC, src, dst LIMIT fanout_cap`; respects `depth`, `max_nodes`; returns `Subgraph` of loaded memories and selected edges |
| `list_page(...)` | Keyset by id (`id > cursor`), project filter, types, SQL `CASE` tier predicate mirroring `storage_tier` with `HOT_IMPORTANCE` and `HOT_WINDOW` params, `ORDER BY id LIMIT limit+1`; `next_cursor` when a further row exists |
| `edges_for(ids, *, project_id, direction)` | Edge query restricted to ids and project ownership of both endpoints, direction `out/in/both` |
| `get_version_history` | Joins `memories` for project check, ordered by version |
| `record_access(memory_id)` | `access_count += 1`, `importance = LEAST(1.0, importance + 0.05)`; raises `KeyError` on unknown id |
| `add_edge(edge)` / `_insert_edge` | `INSERT ... ON CONFLICT (src,dst,relation) DO UPDATE SET weight, confidence` |
| `add_provenance` / `get_provenance` | Upsert provenance `ON CONFLICT (memory_id) DO UPDATE`; read joins `memories` for project check |
| `claim_event(event_hash, event_id)` | `INSERT ... ON CONFLICT DO NOTHING`; returns status ends with `1` |
| `append_run_event(...)` | Transaction with advisory lock per run; reads previous sequence/hash `FOR UPDATE`; inserts next sequence with computed hash; returns `RunEvent` |
| `verify_run_event_chain(run_id)` | Loads all run events ordered by sequence and calls `verify_event_chain` |

Row decoding helpers `_memory_from_row`, `_edge_from_row`, `_version_from_row`, `_vector`, `_embedding_values`, `_json_object` bridge asyncpg records to dataclasses.

### 16.17 Runtime (`memory/runtime.py`)

- `DatabaseConfig(host, port, database, user, password)` frozen.
- `load_database_config(dotenv_path=None)`: requires `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`. With explicit `dotenv_path`, that file is authoritative (`dotenv_values`). Without it, process environment variables override local `.env` (container-friendly). Port parsed as int and must be 1–65535. Missing variables raise `ValueError` listing them.
- `create_pool(config=None, *, dotenv_path=None, **pool_options)` → `asyncpg.create_pool` with separate validated fields.
- `PostgresMemoryRuntime` dataclass: `pool`, `store: PostgresMemoryStore`, `ingestor: EventIngestor`; async context manager closing the pool.
  - `create(*, embedder=None, extractor=None, edge_proposer=None, dotenv_path=None, llm_timeout=30.0, extraction_retries=2, provider_timeout=30.0, provider_retries=2, **pool_options)`:
    1. Embedder: provided, else `LocalBGEEmbedder()`; if unavailable (`RuntimeError`), logs a warning and uses `HashEmbedder(dimension=384)`.
    2. Pool via `create_pool`.
    3. Groq key via `GROQ_API_KEY` env or dotenv file (`_groq_api_key`). If present and either extractor or edge proposer is missing, creates `GroqLLM(api_key, timeout=llm_timeout)`; missing extractor → `LLMExtractor(llm, extraction_retries=extraction_retries)`; missing proposer → `LLMEdgeProposer(llm)` (threshold 0.7).
    4. `PostgresMemoryStore(pool, embedding_dimension=active_embedder.dimension)`.
    5. `EventIngestor(store, embedder, extractor, edge_proposer=..., provider_timeout=..., provider_retries=...)`.

---

## 17. Laya integration (System-1 context selection)

Optional integration with the `laya` package (System-1 decision model: single forward pass, calibrated probabilities, no text generation). When `laya` is not installed, a deterministic heuristic router is used so the pipeline remains functional. Extras: `pip install -e ".[laya]"` (requires Python ≥ 3.10 for the real package).

### 17.1 Decision protocol (`laya_selector.py`)

- `MemoryRelevanceQuestion` (frozen): `memory_id`, `text`, `memory_type`, `recency_percentile` (0–1, 1 = most recent), `access_count`, `importance_score` (0–1), `validity` string.
- `LayaDecision` (frozen): `memory_id`, `keep: bool`, `relevance_score` (0–1 calibrated), `reason` — documented values include `task_match`, `dependency`, `continuity`, `edge_case`, `low_confidence`; the current selector also emits `low_relevance`, `stale_or_superseded`, `importance`, `decision_error`.
- `LayaRouter` Protocol: `predict(state: str, questions: dict, model="english", max_len=1024) -> dict`; each answer dict has `answer` and `confidence`.
- `_HARD_INVALID = {ValidityState.SUPERSEDED, ValidityState.CONTRADICTED}`: deterministic exclusion regardless of router decision.

`HeuristicLayaRouter` (`name="heuristic"`): parses the structured state string (`QUERY`, `TASK`, `SKILLS`, `VALIDITY`, `IN_PREVIOUS_CONTEXT`, `IMPORTANCE`, then `TEXT:` body):
- task terms = non-stopword lowercase terms (length > 2) from `QUERY`/`TASK`/`SKILLS`; overlap ratio with text: `>= 0.25` → `yes` (confidence `min(1, 0.5 + overlap/2)`), `> 0` → `maybe`, else `no`.
- validity: `valid` → `valid`, `stale`/`requires_review` → `uncertain`, else `invalid` (confidence 0.9).
- continuity: score `2` if `IN_PREVIOUS_CONTEXT == yes`, else `0` (confidence 0.9).
- importance: `2` if importance ≥ 0.7, `1` if ≥ 0.3, else `0` (confidence 0.7).

`default_router() -> (router, name)`: tries `from laya import Router`, returns `(Router(), "laya")`; on `ImportError` logs an info message and returns `(HeuristicLayaRouter(), "heuristic")`.

### 17.2 `LayaContextSelector`

```python
LayaContextSelector(
    store: MemoryStore,
    router: LayaRouter | None = None,
    tokenizer: Any | None = None,
    model_name: str = "english",
    max_input_tokens: int = 1024,
    candidate_limit: int = 200,
)
```

`candidate_limit < 1` raises `ValueError`. `router_name` comes from `getattr(router, "name", "laya")` when supplied.

`select_context(project_id, query, task_description, required_skills=None, previous_context_ids=None, token_budget=2048) -> list[dict]`:

1. **Candidate retrieval:** `store.search(None, query, candidate_limit, project_id=..., include_archived=False, include_history=False)` (text/lexical signal; embeddings are not passed).
2. **Load memories:** `store.get(scored.memory_id, project_id=...)` for each.
3. **Recency stats + question set:** compute timestamp range across candidates and build questions via `_build_laya_questions`:
   - `task_match` (choice: `yes` / `maybe` / `no`),
   - `validity_check` (choice: `valid` / `uncertain` / `invalid`),
   - `continuity` (score 0–2; whether memory was in previous context),
   - `importance` (score 0–2: low/background, supporting, critical).
   State built per memory: `QUERY`, `TASK`, `SKILLS` (comma-joined or `general`), `MEMORY TYPE`, `VALIDITY`, `IMPORTANCE` (2 decimals), `ACCESS COUNT`, `IN_PREVIOUS_CONTEXT` (yes/no), `TEXT:`.
4. **Decisions (`_call_laya`):** per memory, hard-invalid memories get `keep=False, relevance_score=0.0, reason="stale_or_superseded"` without calling the router. Otherwise `router.predict(state, questions, model=model_name, max_len=max_input_tokens)`:
   - `keep = task_match in {yes, maybe} and validity_check in {valid, uncertain}`;
   - weights: `task_match` yes=1.0/maybe=0.5/no=0.0 × 0.40; `validity` valid=1.0/uncertain=0.5/invalid=0.0 × 0.30; `continuity / 2` × 0.15; `importance / 2` × 0.15; clamped to `[0,1]`;
   - reason: `!keep` → `low_relevance` if task_match `no` else `stale_or_superseded`; else `task_match` if `yes`, else `continuity` if continuity ≥ 1, else `importance` if importance ≥ 1, else `edge_case`;
   - router exceptions logged, memory dropped with `reason="decision_error"`.
5. **Rank and pack:** sort by descending `relevance_score`; iterate kept decisions, count tokens via `count_tokens(memory, tokenizer)`; skip memories exceeding remaining `token_budget`; fetch provenance if store has `get_provenance` (`source_type`, `source_id`); append dict:
   `memory_id, text, tokens, memory_type, validity, importance, score, reason, source_type, source_id`.
6. Log selected/total and tokens used. Return list.

### 17.3 `LayaMemoryContextProvider` (`laya_provider.py`)

- Defines its own `ContextRecord` (mirrors ResearchOS context record: `memory_id, text, tokens, memory_type, validity, score, source_type=None, source_id=None, superseded_by=None, reason="greedy_rank"`) and `ContextProvider` protocol (`retrieve(project_id, query, token_budget, task_description="general_query", required_skills=None, previous_context_ids=None)`).
- `LayaMemoryContextProvider(store, selector=None, candidate_limit=200)`; `selector_name` → `f"laya:{router_name}"`; `retrieve(...)` validates non-empty `project_id` and `token_budget >= 0`, calls `selector.select_context(...)`, maps results to `ContextRecord`s.

### 17.4 `create_laya_context_provider` — known broken import

```python
def create_laya_context_provider(store, *, candidate_limit=200, enabled=None):
    from ctxflow.memory.context import memory_enabled
    if not memory_enabled(enabled):
        return None
    return LayaMemoryContextProvider(store, candidate_limit=candidate_limit)
```

There is **no** `src/ctxflow/memory/context.py` in this tree — the `memory_enabled` helper lives in `src/researchos/memory/context.py` (see §22). Calling `create_laya_context_provider` currently raises `ModuleNotFoundError`. The working path used by ResearchOS imports the provider class directly and builds it behind the `RESEARCHOS_MEMORY_ENABLED` / `LAYA_CONTEXT_SELECTION` flags.

### 17.5 `LayaTierAdvisor` (`laya_tiering.py`)

Advisory-only tier proposals; deterministic `storage_tier` rules and hard limits decide.

- `TierProposal(memory_id, rule_tier, proposed_tier, reason, router)` frozen.
- `LayaTierAdvisor(router=None, *, model_name="english", max_input_tokens=1024, min_confidence=0.6)`; `min_confidence` must be in `[0,1]`.
- `propose(memories, *, now=None) -> list[TierProposal]` evaluates each memory:
  1. `rule = storage_tier(memory, now=now)`.
  2. If `rule is COLD` → returns `COLD` with `reason="rule_cold"` immediately (cold is never overridden).
  3. Else builds state (`MEMORY TYPE`, `VALIDITY`, `IMPORTANCE`, `ACCESS COUNT`, `AGE_DAYS`, `TEXT`) and asks `_QUESTIONS`: `validity_check` (valid/uncertain/invalid) and `importance` (score 0–2).
  4. Confidence = min of the two answer confidences; if `< min_confidence` → rule tier, `reason="low_confidence"`. Router exception → rule tier, `reason="laya_error"`.
  5. `pinned = memory.tier is MemoryTier.WORKING` (working memories are never demoted below HOT):
     - `invalid` and not pinned → `COLD`, `"laya_invalid"`;
     - importance score `>= 2` → `HOT`, `"laya_important"`;
     - importance `< 1` and validity != `valid` and not pinned → `COLD`, `"laya_low_value"`;
     - else rule tier, `"agree"`.

The fields `rule_tier` and `proposed_tier` let ResearchOS surface proposals (e.g. `/api/memory/page?advise=true`, gated by `LAYA_TIERING`).

---

## 18. Rust core and PyO3 binding

### 18.1 Workspace

`rust/Cargo.toml` is a workspace with two crates:

- **`ctxflow-core`** — pure-Rust memory core (no Python dependency). Exposes `Graph`, `GraphConfig`, `MemoryEngine`, `EngineHandle`, `EngineConfig`, `Command`, `Reply`, WAL types, model types, vocabulary, errors.
- **`ctxflow-python`** — PyO3/Maturin extension module `ctxflow_rust` exposing `Graph`.

### 18.2 Model (`ctxflow-core/src/model.rs`)

- `Micros = i64` (microseconds since Unix epoch), `OPEN_END = i64::MAX`, `now_micros()`.
- `NodeId(pub u32)` — dense handle and node-table index; `RelId(pub u16)` — interned relation handle.
- `Layer` (`#[repr(u8)]`): `Temporal=0`, `Provenance=1`, `Causal=2`, `Entity=3`; `as_str()` → `"temporal"` etc., `parse(&str)`, `ALL`.
- `Category` (`#[repr(u8)]`): `Provenance`, `Contradiction`, `Structural`, `Research`; mirrors `RelationCategory`.
- `NodeStatus`: `Active`, `Superseded`, `Contested`, `Deleted`; `Deleted` is a tombstone — ids are never reused, removed nodes keep their slot. `NodeRecord::is_live()` is `status != Deleted`; `valid_at(t)` requires live and `valid_from <= t < valid_to`.
- `NodeRecord` (hot node state, `Copy`): `created_at`, `valid_from`, `valid_to`, `superseded_by: Option<NodeId>`, `importance: f32`, `node_type: u16` (interned), `status: NodeStatus`. Content, summaries, tags, embeddings live outside the core (Python/Postgres).
- `EdgeRec` (`#[repr(C)]`, compile-time asserted **32 bytes**): `other: u32`, `rel: RelId`, `origin: u16`, `weight: f32`, `confidence: f32`, `valid_from: Micros`, `valid_to: Micros`; `valid_at(t)` checks interval validity. A single record serves outgoing lists (`other` = target) and incoming lists (`other` = source).
- `EdgeView`: resolved edge with `src: NodeId`, `dst: NodeId`, `layer: Layer`, `relation: RelId`, `origin: u16`, `weight`, `confidence`, `valid_from`, `valid_to`.
- Inputs: `NodeInput` (builder: `new(key)`, `.with_type(...)`, validity, etc.), `EdgeInput` (`new(src, dst, relation)` plus weight/confidence/origin/validity), `Direction`, `CausalHop`, `ProvenanceChain`, `ProvenanceStep`.

### 18.3 Vocabulary (`ctxflow-core/src/vocab.rs`)

`Vocabulary` interns relation names, node types, origins and stores `RelationSpec { name, layer, category: Option<Category>, description }` shared via `Arc` by graph and snapshots. `DEFAULT_RELATIONS` lists the same built-in relations/layers/categories as Python (§6.3). Key rules: relation layer is fixed once registered; re-registering with a different layer yields `Error::LayerChange { relation, from, to }`; string interning overflow yields `Error::SymbolOverflow(&'static str)`; graph and its snapshots share the vocabulary (`Arc`).

### 18.4 `Graph` (`ctxflow-core/src/graph.rs`)

`Graph::new(GraphConfig)`; `GraphConfig { degree_cap: Option<u32>, min_inferred_causal_confidence: f32, compact_threshold: usize }` with defaults:

| Field | Default | Meaning |
|---|---|---|
| `degree_cap` | `Some(50)` | Max out-degree per node during `upsert_edge`; `None` disables |
| `min_inferred_causal_confidence` | `0.5` | Rejects inferred causal-layer edges below threshold (`Error::ConfidenceTooLow`) |
| `compact_threshold` | `64 * 1024` | Pending delta threshold; `upsert_edge` may trigger automatic compaction |

Core public API highlights (from `graph.rs`):

- Nodes: `upsert_node(&NodeInput) -> Result<NodeId>` (non-empty key; `valid_to >= valid_from`; updates preserve original creation time and supersession state), `remove_node(&str) -> bool`, `node(&str)`, `node_by_id`, `has_node`, `nodes_by_status`, `supersede(old_key, new_key, at)`, `node_count`.
- Relations: `register_relation(...)`, `relation_id`, `relation(id)`, `relation_name`, `relations_in(Category)`, `origin_name`, `node_type_name`, `id(key)`, `key(NodeId)`.
- Edges: `upsert_edge(&EdgeInput) -> Result<bool>` (returns true when an existing edge was replaced; enforces degree cap and inferred-causal confidence; dedups identical `(src, dst, rel)`), `remove_edge(src, dst, relation: Option<&str>) -> usize`, `has_edge`, `edges_between`, `out_edges(key, Option<Layer>)`, `in_edges`, `edges_as_of(key, Direction, Option<Layer>, t)`, `out_degree`, `in_degree`, `layer_edge_count(Layer)`, `edge_count`.
- Traversal/analytics: `bfs_distances(key, max_depth, layers: &[Layer]) -> HashMap<NodeId, u32>`, `trace_provenance(key, max_depth) -> Option<ProvenanceChain>`, `causal_walk(key, Direction, depth, min_confidence, rel filter)`, `nodes_created_between(from, to)`, `nodes_valid_at(t)`.
- Maintenance: `pending_delta()`, `compact()`, `heap_bytes()`.

Validation errors (`Error` enum, `error.rs`): `UnknownNode(String)`, `InvalidInput(String)`, `DegreeCapExceeded { node, cap }`, `ConfidenceTooLow { relation, confidence, required }`, `LayerChange { relation, from, to }`, `SymbolOverflow(&'static str)`, `Io(std::io::Error)`, `Corrupt(String)`, `Wal(String)`, `EngineStopped`. `type Result<T> = std::result::Result<T, Error>`.

### 18.5 Physical data structures

**Adjacency (`adjacency.rs`)** — per direction and per layer: `base: Arc<Csr>` (compressed sparse row of `EdgeRec`), `chunks: Vec<Arc<DeltaChunk>>` (copy-on-write delta rows), `dead: HashSet<(u32, u32, u16)>` tombstones hiding removed/replaced base entries. `DeltaChunk { rows: HashMap<u32, Vec<EdgeRec>>, dead: HashSet<EdgeKey> }` where `EdgeKey = (u32, u32, u16)`; `DELTA_BITS = 10` so `chunk index = owner >> 10`. Cloning an adjacency clones chunk pointers; mutations `Arc::make_mut` only the touched chunk.

**Chunked vector (`chunked.rs`)** — `ChunkedVec<T>`: vector of `Arc<Vec<T>>` chunks of `1 << 10 = 1024` elements. Cloning is `O(len / CHUNK)` (only chunk pointers copied); a write to a shared chunk clones just that chunk (`Arc::make_mut`). Provides `push`, `ensure_len`, `get`, `get_mut`, `iter`, `heap_bytes`. Used for node table, time-index delta, snapshots.

**Time index (`time_index.rs`)** — `TimeIndex`: `base: Arc<Vec<(Micros, u32)>>` sorted immutable base plus `ChunkedVec` append delta. `insert(at, id)` appends to delta; `range(from, to)` binary-searches base with `partition_point` and filters delta, returning ids in `[from, to)` (callers re-check node records because stale entries may exist for revived nodes); `pending()`, `compact()` merges/sorts/dedups into a new base; `heap_bytes()`.

### 18.6 WAL (`ctxflow-core/src/wal.rs`)

- File magic `CTXWAL01` (8 bytes) written at open (empty/short file is initialized; wrong magic → `Error::Corrupt`).
- Record framing: `[len: u32 LE][crc32: u32 LE][payload]`; CRC32 (table-driven, reference vector `b"123456789" -> 0xCBF4_3926`) validated on read. Payload encodes commands including node keys.
- `Wal::open(path, sync) -> Result<(Wal, Vec<Command>)>`: replays intact records in order; a torn trailing record is truncated/ignored (recovery stops at the last good record) and the file is repositioned for appends. `append(&Command)` writes a framed record to a `BufWriter<File>`; `sync=true` fsyncs on commit (`sync_on_commit`).
- Records covered: engine `Command`s (`UpsertNode`, `RemoveNode`, `UpsertEdge`, `RemoveEdge`, `Supersede`, `RegisterRelation`, `Compact`).

### 18.7 Actor engine (`ctxflow-core/src/engine.rs`)

`MemoryEngine::start(EngineConfig) -> Result<MemoryEngine>` spawns a single writer thread owning the `Graph`; `EngineHandle` is `Clone + Send` for callers.

`EngineConfig`:

| Field | Default | Meaning |
|---|---|---|
| `graph` | `GraphConfig::default()` | Core graph settings |
| `wal_path` | `None` | Durable log path; `None` = purely in memory |
| `sync_on_commit` | `true` | `fsync` every batch commit (else flush to OS) |
| `max_batch` | `1024` | Max commands applied per batch |
| `mailbox` | `4096` | Bounded command channel capacity |

`Command` enum: `UpsertNode(NodeInput)`, `RemoveNode(String)`, `UpsertEdge(EdgeInput)`, `RemoveEdge { src, dst, relation: Option<String> }`, `Supersede { old, new, at }`, `RegisterRelation { name, layer, category, description }`, `Compact`.

`Reply` enum: `Node(NodeId)`, `Edge(bool)` (`true` when an existing edge was replaced), `Removed(usize)`, `Relation(RelId)`, `Done`.

Handle methods: `snapshot() -> Arc<Graph>` (read-lock + `Arc` clone; immutable snapshot any number of readers can query concurrently), `execute(Command) -> Result<Reply>`, `execute_batch(Vec<Command>) -> Vec<Result<Reply>>` (results in order; commands sent together typically share one batch and one WAL commit — **group commit**), convenience `upsert_node`, `upsert_edge`, `remove_node`, `remove_edge`, `supersede`, `register_relation`, `compact`, `node_count`, `edge_count`, `layer_counts`, `heap_bytes`. Replies are acknowledged only after the batch commits; after each commit a new snapshot is published. `engine.shutdown() -> Result<()>` stops the writer thread.

### 18.8 PyO3 binding (`ctxflow-python/src/lib.rs`)

The extension module is `ctxflow_rust` and exposes `#[pyclass(name = "Graph")] struct PyGraph { graph: CoreGraph }`.

**Edge tuple format** returned by `edges_from`, `edges_to`, `edges_between`: 9-tuple
`(source: str, target: str, relation: str, weight: float, confidence: float, origin: str, valid_from: int, valid_to: int, layer: str)`.
Keys are mapped back from `NodeId` through the graph; unknown relation/origin fall back safely (`origin` default `"rule"`). Rust errors convert to Python `ValueError` with the error's display text.

**Methods (current binding surface):**

| Python method | Notes |
|---|---|
| `Graph(degree_cap=None, min_inferred_causal_confidence=None)` | `None` leaves core defaults (`Some(50)`, `0.5`) |
| `add_node(key, created_at=None, valid_from=None, valid_to=None, node_type="generic", importance=0.5)` | Returns node id or value per implementation |
| `add_edge(source, target, relation="related_to", weight=1.0, confidence=1.0, origin="rule", valid_from=None, valid_to=None)` | Upsert; layer chosen from relation registry |
| `remove_node(key) -> bool` | |
| `remove_edge(source, target, relation=None) -> int` | Number removed |
| `has_node(key) -> bool`, `has_edge(source, target, relation=None) -> bool` | |
| `out_degree(key) -> int`, `in_degree(key) -> int` | |
| `edges_from(key)`, `edges_to(key)`, `edges_between(source, target)` | Lists of 9-tuples |
| `register_relation(name, layer, category=None, description="")` | Layer must be `"temporal"`, `"provenance"`, `"causal"`, `"entity"`; immutable once registered |
| `relation_layer(name) -> Optional[str]` | |
| `layer_counts() -> dict[str, int]` | Per-layer edge counts |
| `bfs_distances(key, max_depth=3) -> dict[str, int]` | Undirected across all layers |
| `trace_provenance(key, max_depth) -> list[str]` | Backward provenance node keys |
| `compact()` | Compacts CSR/deltas |
| `node_count() -> int`, `edge_count() -> int`, `heap_bytes() -> int` | Observability / benchmark accounting |
| `bulk_load(...)` | Fast loading path used by benchmarks/parity tools |

The `ContextGraph._RustTopology` adapter uses this subset; `_REQUIRED_RUST_METHODS` in `graph.py` enumerates required names so an older/partial wheel is rejected and Python fallback is used.

### 18.9 Python ↔ Rust integration contract

- **What the Rust core stores:** node keys (interned), `created_at`/`valid_from`/`valid_to`, node_type string interned, importance as `f32`, status/superseded_by; edges with endpoints, relation, layer, origin, `weight`/`confidence` as `f32`, validity interval; vocabulary registry; layer-separated adjacency; time index.
- **What stays in Python:** full node payload (`content`, `summary`, `embedding`, `tags`, `metadata`, `last_accessed`, `access_count`, `status`, `superseded_by` payload state), edge payload (`timestamp`, `metadata`, full-precision `weight`/`confidence`, `created_by`), tag index, governance, scoring, serialization. `ContextGraph.describe()` emits both field lists.
- Because the Python `Edge.weight/confidence` are Python floats (double), `ContextGraph` restores them from `_edge_meta` after topology round-trips, keeping exact values despite the core's `f32` edge record.
- Rust `Graph` in `_RustTopology` is constructed with `degree_cap=None, min_inferred_causal_confidence=0.0` so Python `GovernanceEngine` is the single enforcement point; layer immutability and relation registration are still enforced in Rust.

### 18.10 Benchmark summary (`docs/benchmarks/RUST_BINDING_BENCHMARK.md`)

Report dated 2026-11-29 (commit `b4debc6…`), environment: AMD Ryzen 7 7435HS (8C/16T), ~23.7 GiB RAM, Windows 11, Python 3.13.7, Rust/Cargo 1.100.0, Maturin 1.16.0, binding at that time experimental.

- **Ingest:** Rust core **~12–16× faster** than the Python graph.
- **Memory:** **~4× less** traced/estimated heap in the Rust core.
- **BFS:** at parity (differences within run-to-run noise).
- **Functional parity:** node/edge counts, BFS, mutation operations match. Provenance traversal returns the same node set but a different step order.
- Scope caveat in the report: it covers the PyO3 binding only; the binding doesn't store text/tags/summaries/embeddings and tag retrieval is out of scope, so it is a topology backend rather than a full drop-in replacement for `ContextGraph`.

Scripts for reproducing/comparing: `scripts/bench_graph.py`, `bench_graph_backends.py`, `bench_graph_memory.py`, `bench_graph_parity.py`; Rust example `cargo run --release --example mem_bench -- 100000 8`. Build/test commands are in §3.

---

## 19. Configuration reference

### 19.1 Core `CtxFlowConfig`

See [§5.4](#54-ctxflowconfig) for every field, default, and validation rule.

### 19.2 Memory subsystem constants

| Constant | Value | Location |
|---|---|---|
| `DEFAULT_DUPLICATE_THRESHOLD` | `0.95` | `memory/deduplication.py` |
| `ANN_CANDIDATE_LIMIT` | `5` | `memory/deduplication.py` |
| `ImportanceWeights` defaults | `.35 / .15 / .20 / .15 / .15` | `memory/importance.py` |
| `HOT_IMPORTANCE` | `0.8` | `memory/store.py` |
| `HOT_WINDOW` | `1 day` | `memory/store.py` |
| `BGE_MODEL_NAME` / dimension | `BAAI/bge-small-en-v1.5` / `384` | `memory/embeddings.py` |
| `SimpleTokenizer.tokenizer_id` | `"simple-v1"` | `memory/tokens.py` |
| `RetentionPolicy.run_events_days` | `90` | `memory/retention.py` |
| Event ingestor `provider_timeout` / `provider_retries` | `30.0 s` / `2` | `memory/ingestion.py` |
| Laya selector `candidate_limit` / `token_budget` | `200` / `2048` | `laya_selector.py` |
| Laya tier advisor `min_confidence` | `0.6` | `laya_tiering.py` |
| Laya provider `candidate_limit` | `200` | `laya_provider.py` |
| Paged memory graph defaults | `page_size=100`, `max_pages=32`, `ttl_s=30.0` | `memory/paging.py` |

### 19.3 Rust defaults

| Setting | Value |
|---|---|
| `GraphConfig.degree_cap` | `Some(50)` (`_RustTopology` passes `None`) |
| `GraphConfig.min_inferred_causal_confidence` | `0.5` (`_RustTopology` passes `0.0`) |
| `GraphConfig.compact_threshold` | `64 * 1024` |
| `EngineConfig.wal_path` | `None` |
| `EngineConfig.sync_on_commit` | `true` |
| `EngineConfig.max_batch` | `1024` |
| `EngineConfig.mailbox` | `4096` |
| WAL magic | `CTXWAL01` |

### 19.4 Environment variables

**Process-level core**

| Variable | Values / default | Effect |
|---|---|---|
| `CTXFLOW_GRAPH_BACKEND` | `auto` (default) \| `rust` \| `python` \| `networkx` | Topology backend when config/constructor is `auto`. Invalid values raise `ValueError`; `rust` without wheel raises `ImportError`. |
| `GROQ_API_KEY` | unset | Used by `GroqLLM`, `create_groq_*` factories, `PostgresMemoryRuntime.create` (env overrides dotenv). |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | required for Postgres | Validated by `load_database_config` / `create_pool`. |
| `RESEARCHOS_MEMORY_ENABLED` | `false` (default) | Durable PostgreSQL memory off unless explicitly true-ish (`1/true/yes/on`). |
| `LAYA_CONTEXT_SELECTION` | `false` (default) | Swap greedy packing for `LayaMemoryContextProvider`. |
| `LAYA_TIERING` | `false` (default) | Allow Laya tier proposals on `/api/memory/page?advise=true`. |
| `LAYA_CANDIDATES` | — | Read by ResearchOS coordinator/context paths to bound Laya candidates (see `researchos/memory/context.py` / coordinator). |

Flag parsing (`researchos.memory.context._parse_flag`): empty/unset → `False`; `1/true/yes/on` → `True`; `0/false/no/off` → `False`; anything else raises `ValueError`.

**ResearchOS server** (from `.env.example` and `researchos/api/main.py`)

| Variable | Default in example | Purpose |
|---|---|---|
| `RESEARCHOS_HOST` | `127.0.0.1` | uvicorn bind host |
| `RESEARCHOS_PORT` | `8000` | uvicorn port |
| `RESEARCHOS_RELOAD` | `false` | uvicorn reload (`1/true/yes`) |
| `RESEARCHOS_DATA_DIR` | `.researchos_data` | Local JSON project store root |
| `RESEARCHOS_GRAPH_BACKEND` | `json` (outside compose) | `json` \| `postgres` (postgres needs migration 006) |
| `RESEARCHOS_MODEL_ENABLED` | off | Enable ResearchOS model gateway |
| `RESEARCHOS_MODEL_PROVIDER` | `gemini` | `gemini` \| `gemini-native` \| `groq` \| `ollama` \| `nvidia` \| `openrouter` \| `hf` |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | — | Gemini credentials |
| `RESEARCHOS_MODEL_ID` | `gemini-4-hydrogen` | Model id |
| `RESEARCHOS_MODEL_REASONING_EFFORT` | `low` (Gemini) | `none\|minimal\|low\|medium\|high\|xhigh\|default` |
| `RESEARCHOS_MODEL_TIMEOUT_S` | `20` | Per-call timeout |
| `RESEARCHOS_MAX_RETRIES` | `2` | Gateway retries |
| `RESEARCHOS_MODEL_TPM` | unset | Provider tokens-per-minute pacing; learned from rate-limit errors when unset |
| `RESEARCHOS_MODEL_FALLBACKS` | unset | Ordered failover list (`provider` or `provider:model`) |
| `RESEARCHOS_MODEL_BASE_URL` / `RESEARCHOS_MODEL_API_KEY` | unset | Optional proxy/self-hosted overrides |
| `RESEARCHOS_MODEL_CONTEXT_WINDOW`, `RESEARCHOS_MODEL_MAX_TOKENS` | — | Model limits (read by gateway) |
| `RESEARCHOS_WEB_SEARCH` | off | Opt-in web search (`on`), also disabled by `RESEARCHOS_EXTERNAL_SEARCH=off` |
| `RESEARCHOS_LLM_PLANNING` | off | LLM-assisted planning |
| `RESEARCHOS_MAX_WORKERS` | `2` | Parallel research workers |
| `RESEARCHOS_MAX_FETCHED_PAGES` | `4` | Fetched page cap |
| `RESEARCHOS_EXTERNAL_SEARCH` | `auto` | `auto` \| `force` \| `off` (arXiv MCP/HTTP choice) |
| `RESEARCHOS_MCP_ENABLED` | `1` (default in README) | arXiv MCP transport |
| `RESEARCHOS_MCP_TIMEOUT` | `60` | Per MCP tool call timeout |
| `RESEARCHOS_MCP_COMMAND`, `RESEARCHOS_MCP_ARGS`, `RESEARCHOS_MCP_STARTUP_TIMEOUT` | — | MCP server process overrides |
| `RESEARCHOS_ORCHESTRATOR` | `langgraph` if available | `langgraph` \| `sequential` |
| `RESEARCHOS_COORDINATOR_SELECTOR` | `laya` | `laya` \| `rules` |
| `RESEARCHOS_COORDINATOR_LAYA_MIN_CONFIDENCE` | `0.5` | Below this, coordinator falls back to rules |
| `RESEARCHOS_COORDINATOR_LAYA_TIMEOUT` | — | Laya coordinator timeout |
| `RESEARCHOS_CONTEXT_WINDOW`, `RESEARCHOS_CONTEXT_MAX_INPUT_TOKENS` | — | Context packing limits |
| `RESEARCHOS_TURN_ROUTER`, `RESEARCHOS_TURN_ROUTER_TIMEOUT` | — | Conversational turn routing |
| `RESEARCHOS_STREAM_ANSWERS` | — | Streaming answer flag |
| `RESEARCHOS_MAX_RESEARCH_S`, `RESEARCHOS_MAX_SUBTASKS` | — | Research budget bounds |
| `RESEARCHOS_FETCH_TIMEOUT_S`, `RESEARCHOS_MAX_PAGE_BYTES`, `RESEARCHOS_RESULTS_PER_PROVIDER` | — | Source-fetch limits |
| `RESEARCHOS_FULLTEXT` | — | Full-text fetching toggle |
| `RESEARCHOS_LLM_CLAIM_EXTRACTION` | — | LLM claim extraction flag |
| `RESEARCHOS_CLAIM_VECTOR_STORE` | `auto` | `auto` (pgvector with postgres backend) \| `pgvector` \| `memory` |
| `RESEARCHOS_CLAIM_EMBEDDER` | `auto` | `auto` (BGE if installed else hash) \| `bge` \| `hash` |
| `RESEARCHOS_CLAIM_VERIFIER` | `auto` | `auto` (NLI if installed else word rules) \| `nli` \| `rules` |
| `RESEARCHOS_CLAIM_SIMILARITY_THRESHOLD` | unset → `0.75` with NLI, `0.9` with rules | Candidate cosine threshold |
| `RESEARCHOS_CLAIM_ENTAILMENT_THRESHOLD` | `0.5` | Both-direction NLI entailment threshold |
| `RESEARCHOS_LATEX_ENGINE`, `RESEARCHOS_LATEX_TIMEOUT_S`, `RESEARCHOS_LEAN_BIN`, `RESEARCHOS_LEAN_PROJECTS_DIR`, `RESEARCHOS_LAKE_BIN`, `RESEARCHOS_NOUGAT_BIN`, `RESEARCHOS_TECTONIC_ONLY_CACHED` | — | Artifact/proof toolchain configuration |
| `API_PORT` | `8000` | Docker Compose published port |
| `INSTALL_LAYA`, `INSTALL_LOCAL_EMBEDDINGS` | — | Docker build args (`true` bundles Laya / BGE+NLI models) |

Docker Compose notes from `.env.example`: set `DB_PASSWORD` before `docker compose up --build`; `DB_HOST` is set to the `db` service; `RESEARCHOS_MEMORY_ENABLED=true` and `RESEARCHOS_GRAPH_BACKEND=postgres` in compose; local Ollama via `docker compose --profile ollama up`.

---

## 20. ResearchOS application layer

`src/researchos/` is the multi-agent research application built on CtxFlow: four agents (Retriever → Reader → Synthesizer → Critic), schema-registered skills, a FastAPI backend, a bundled Research Trace UI, a coordinator loop, an evaluation harness with flat-RAG baselines, MCP/web search integration, and a model gateway. This section summarizes it proportionately; details live in `docs/architecture/MVP_SYSTEM_DESIGN.md`, `docs/architecture/Executionplan.md`, and the README's ResearchOS section.

### 20.1 Package structure

| Path | Contents |
|---|---|
| `agents/` | `base.py`, `router.py`, `retriever.py`, `reader.py`, `synthesizer.py`, `critic.py`, `trace.py` — the four-agent pipeline and routing/tracing |
| `skills/` | `registry.py` + schema-registered skills: `graph_query.py`, `literature_search.py`, `paper_reader.py`, `review_writer.py`, `source_fetch.py`, `web_search.py` |
| `orchestration/` | `state.py`, `research_tasks.py`, `workflow.py`, `subagents.py`, `packing.py`, `conversation.py`, `turn_router.py` — LangGraph/sequential research loop, memory packing, chat turn handling |
| `memory/` | `context.py` — durable-memory adapter (`MemoryContextProvider`, `create_context_provider`, flag helpers) |
| `gateway/` | `model.py`, `gemini_native.py` — optional model gateway with provider presets, usage accounting, failover |
| `api/` | `main.py` (entry), `server.py` (app factory, health, memory page, skills, model usage, stream), `schemas.py`, `graph_revision.py`, `routes/` (chat, papers, notes, projects, runs, datasets, artifacts, claims, coordinator, collaboration) |
| `persistence.py`, `project_store.py`, `graph_backend.py`, `workspace_*`, `project_store` | Project workspace state, JSON store, Postgres graph backend |
| `ingest.py`, `pipeline.py`, `sources.py`, `source_text.py`, `ocr.py` | Paper/document ingestion and source text storage |
| `claim_identity.py`, `claim_similarity.py`, `claims.py` (API routes), `claims` logic | Claim identity resolution, near-duplicate detection, review priority/policy |
| `research_gaps.py`, `paper_view.py`, `proof.py`, `report_policy.py`, `guardrails.py` | Gaps, reader view, proof checking, report policy, guardrails |
| `coordinator.py`, `collaboration.py` | Bounded collaborative coordinator loop, hypotheses/guidance/checkpoints |
| `artifacts.py`, `datasets*`, `charts.py`, `analytics.py`, `activity.py` | Artifacts, datasets/analyses/charts, activity logs |
| `harness.py`, `tools/` | Tool harness for coordinator actions |
| `mcp/`, `web/` | MCP client integration and bundled frontend (built React files) |
| `eval/` | Evaluation harness and baselines (`researchos-eval`), claim-resolution metrics |

### 20.2 API entry and workspace UI

- `researchos-api` → `researchos.api.main:main` → uvicorn serves `researchos.api.main:app` created by `create_app()`. Reads `RESEARCHOS_HOST` (default `127.0.0.1`), `RESEARCHOS_PORT` (`8000`), `RESEARCHOS_RELOAD` (`false`). Missing `uvicorn` exits with an install hint for `ctxflow[researchos]`.
- `GET /` serves the bundled workspace UI (built from `frontend/` into `src/researchos/web`, shipped in the wheel; no npm required at runtime).
- `GET /health`, `GET /docs` (OpenAPI), `GET /api/skills` (skill discovery), `GET /api/model/usage` (token/latency usage), `GET /api/stream` (SSE), `GET /api/memory/page` (paged memory; `?advise=true` adds Laya tier proposals, requiring `LAYA_TIERING`, otherwise HTTP 400).
- Routes include `/api/chat`, `/api/query`, `/api/search`, `/api/stream`; paper ingest/upload/DOI/ingestors; graph data/stats/quality/page; trace; projects/milestones/decisions/activity/overview/lineage/sharing/cross-search/export/import; notes; runs; datasets/analyses/charts; artifacts/compose/build/staleness/files, documents/upload/ocr/extraction, proofs; claims list/detail/review/review-queue/review-batch, paper view, gaps; coordinator next/sessions/respond/input/stop; collaboration hypotheses/guidance/checkpoints.

### 20.3 Graph storage backends (`graph_backend.py`)

`RESEARCHOS_GRAPH_BACKEND` selects `"json"` (default) or `"postgres"` via `graph_backend_choice(value=None)`; any other value raises `ValueError`.

- **JSON** — project graphs and state stored under `RESEARCHOS_DATA_DIR` (`<data dir>/projects/<id>/...`); source texts live in `<data dir>/projects/<id>/source_texts/`, not in the graph.
- **Postgres** — `PostgresGraphBackend.start(dotenv_path=None, page_size=500)` starts a private asyncio event loop on a daemon thread, creates an asyncpg pool with `create_pool` (60 s call timeout), and wraps `ctxflow.graph_store.PostgresGraphStore(pool, page_size)`. Sync callers (`ResearchWorkspace` from route handlers on the API loop thread) use `load(project_id)`, `save(project_id, graph)`, `run(coro)`, `pool`, `close()`; the private loop prevents deadlocks from blocking `result()` on the API loop. Requires migration `006_project_graph.sql` (`project_graphs`, `project_graph_nodes`, `project_graph_edges`).

### 20.4 Durable memory context (`researchos/memory/context.py`)

- `ContextRecord` (frozen): `memory_id`, `text`, `tokens`, `memory_type`, `validity`, `score`, `source_type`, `source_id`, `superseded_by`, `reason="greedy_rank"`.
- `ContextProvider` Protocol: `retrieve(project_id, query, token_budget, task_description="general_query", required_skills=None, previous_context_ids=None)`.
- Flag helpers: `memory_enabled(value=None)` reads `RESEARCHOS_MEMORY_ENABLED`; `laya_enabled` reads `LAYA_CONTEXT_SELECTION`; `laya_tiering_enabled` reads `LAYA_TIERING`; `_parse_flag` accepts `1/true/yes/on` and `0/false/no/off`, rejects other non-empty values with `ValueError`.
- `MemoryContextProvider(store, *, candidate_limit=100)` (`selector_name = "greedy"`): greedy token-budget packing. Validates non-blank project and non-negative budget; searches `store.search(None, query, candidate_limit, project_id=..., include_history=False)`; loads each memory, counts tokens with `SimpleTokenizer`, fetches provenance if the store supports it, skips memories that would exceed the remaining budget (does not stop — later smaller memories can still fit), and records `source_type`/`source_id` from provenance.
- `create_context_provider(store, *, candidate_limit=100, enabled=None, laya=None) -> ContextProvider | None`: returns `None` unless durable memory is enabled; if Laya selection is enabled imports `ctxflow.laya_provider.LayaMemoryContextProvider` (candidate limit passed), otherwise returns `MemoryContextProvider`.

### 20.5 Claims, paper reader, and gaps (summary)

- **One claim per proposition**: `researchos.claim_identity.ingest_claim` normalizes text (case, spacing, quotes, list markers, trailing punctuation); identical normalized text resolves to the existing claim, appending extraction provenance and a new source's `extracted_from` edge (support counted by distinct sources). DOI/arXiv-id sources are matched by id; others by canonical URL or title+year so re-ingestion is a no-op.
- **Near-duplicate detection (two stages)**: retrieval by BGE embeddings (`BAAI/bge-small-en-v1.5`) in pgvector (`project_claim_embeddings`, migration 007) when graph backend is `postgres`, else in memory; candidates above cosine threshold (default 0.75 with NLI) verified by NLI cross-encoder (`cross-encoder/nli-deberta-v3-xsmall`) requiring both-direction entailment ≥ 0.5 and matching numbers. Verified matches become separate claims flagged `possible_duplicate` with a `possible_duplicate_of` edge (cosine, entailment, verifier) for review — never auto-merged. Without `local-embeddings`, lexical hash embedding + word rules (negations, numbers, modal/quantifier words). Config env: `RESEARCHOS_CLAIM_EMBEDDER`, `RESEARCHOS_CLAIM_VERIFIER`, `RESEARCHOS_CLAIM_VECTOR_STORE`, `RESEARCHOS_CLAIM_SIMILARITY_THRESHOLD`, `RESEARCHOS_CLAIM_ENTAILMENT_THRESHOLD`. Cleanup scripts: `scripts/claim_dedup.py` (dry-run/apply/flag-near), `python -m researchos.eval.claim_resolution`.
- **Review priority** (`high`/`medium`/`low`) from conflicts, merge disagreements, report use, missing provenance, duplicate candidates, objective relevance; framing sentences are low. `GET /api/graph/quality` reports integrity issues and metrics (provenance/location coverage, duplicate rate, multi-source claims, conflicts, review backlog).
- **Report policy** per project (`PATCH /api/projects/{id}` `report_policy`): `provisional` (default; accepted + unreviewed, blocked only with no relevant evidence), `verified_only` (accepted only; blocked when no relevant claim accepted while some await review), `review_complete` (accepted only; blocked on any relevant unreviewed claim). Rejected claims are never used.
- **Paper reader view** (`GET /api/papers/{source_id}/view`, `GET /api/claims/{id}` etc.): places claims in source text by character span → exact text → case/punctuation-insensitive → nearest sentence (Dice ≥ 0.6 approximate); colors by evidence state (contested, stated gap, corroborated, single source, rejected); stores source texts beside graph in `source_texts/`.
- **Research gaps** (`GET /api/gaps`): deterministic signals — `conflict` (high), `objective_coverage` (high/low), `author_stated` (medium), `uncorroborated` (medium/low), `untested_hypothesis` (medium), `shallow_evidence` (low); each gap lists claims/sources and a suggested next step.

### 20.6 Orchestration, coordinator, model gateway, other subsystems

- **Orchestration**: eight-stage loop `plan → retrieve → read → memory → pack → synthesize → verify → persist`; LangGraph `StateGraph` by default with plain sequential fallback (`RESEARCHOS_ORCHESTRATOR=langgraph|sequential`). LangGraph adds explicit topology, `MemorySaver` checkpointer keyed by `run_id`, and a bounded `verify → pack` repair edge that removes critic-flagged citations and re-packs once. Both engines return the same result dict and SSE events with `"engine": "langgraph" | "sequential"`.
- **arXiv MCP**: `uvx arxiv-mcp-server` over MCP when available (`RESEARCHOS_MCP_ENABLED=1` default, `RESEARCHOS_MCP_TIMEOUT=60`, `RESEARCHOS_EXTERNAL_SEARCH=auto|force|off`); missing `uvx`, protocol errors, or rate limits fall back to plain arXiv HTTP API, recording `transport: "http"` and `last_mcp_error`; run marked degraded not failed. `LiteratureSearchSkill.transport_stats` exposes `mcp_calls`/`http_fallbacks`/`last_mcp_error`.
- **Coordinator**: bounded collaborative loop snapshotting project state (including hypotheses/guidance), listing eligible actions by fixed rules, selecting with `RESEARCHOS_COORDINATOR_SELECTOR=laya|rules` (Laya default, rules fallback below `RESEARCHOS_COORDINATOR_LAYA_MIN_CONFIDENCE=0.5`), proposing actions to the researcher unless pre-approved, running via `ToolHarness`. Actions include research runs on objective, supporting/challenging searches per open hypothesis, Spearman correlation tests when a hypothesis names dataset columns, dataset analysis, chart creation, `hypothesis_assess`, cited report drafting, and stale report rebuilds. Collaborative sessions pause as `awaiting_researcher` with a `proposal` (action, rationale, editable arguments, alternatives, blocked actions); responses `approve`/`edit`/`reject`/`choose`/`continue`/`stop` are logged in `researcher_decisions` and activity. `blocked` actions carry reason codes (`review_policy`, `no_evidence`, `budget_max_research_runs`, `low_yield`); waiting time does not count against the minute budget; sessions survive restarts. `"autonomous": true` skips checkpoints and ends at `waiting_human` for human-only tasks. Researcher input channels: coordinator `/sessions/{sid}/input`, or chat prefixes `hypothesis:`, `my hypothesis is`, `focus on:`, `exclude:`, `instruction:`, `note:`, `prior result:`, `constraint:`, `fact:`. Default checkpoints: research runs/hypothesis tests/report drafting ask every time; stale report rebuild asks once per session; analyses/charts/evidence weighing run automatically. Only the researcher sets a hypothesis verdict.
- **Model gateway** (`gateway/model.py`, `gemini_native.py`): disabled by default (`RESEARCHOS_MODEL_ENABLED`); providers `gemini` (OpenAI-compatible endpoint, needs `llm` extra), `gemini-native` (google-genai), `groq`, `ollama`, `nvidia`, `openrouter`, `hf`; supports reasoning effort, timeout, retries, TPM pacing (learned or set), ordered failover (`RESEARCHOS_MODEL_FALLBACKS`), base URL/API key overrides, usage accounting exposed at `GET /api/model/usage`.
- **Claim vectors/pgvector** are created at API startup if missing (`PgVectorClaimStore.ensure_schema`), sharing the Postgres backend's pool when `RESEARCHOS_GRAPH_BACKEND=postgres`.
- **Artifacts/datasets/proofs**: artifact specs and builds (LaTeX/Lean/other engines per env), staleness checks, document upload+OCR, proof checking (`POST /api/proofs/check`), dataset upload/preview/transform, analyses, charts with image rendering, `/api/analytics/operations`.
- **Frontend**: React app built into `src/researchos/web` (Inspector for citations/claims/graph nodes showing provenance chain, superseded claims, contradictions, source papers; Evidence view with priority sorting/filtering/batch review; Coordinator tab with collaborative session controls).
- **Evaluation**: `researchos-eval` / `python -m researchos.eval` with flat-RAG baselines; researchos tests marked `researchos`.

---

## 21. Testing and benchmarks

### 21.1 Test suite

`tests/` holds the pytest suite (`pythonpath = ["src"]`, `testpaths = ["tests"]`, verbose default). Markers: `postgres` (requires configured real PostgreSQL), `integration` (end-to-end memory pipeline), `researchos` (agent/skill layer).

Representative test modules by area:

| Area | Test files |
|---|---|
| Core graph & layers | `test_graph.py`, `test_multigraph.py`, `test_context_layers.py`, `test_rust_bindings.py`, `test_governance.py`, `test_query.py`, `test_pruning.py`, `test_serialization.py`, `test_maintenance.py`, `test_extractors.py`, `test_models.py`, `test_ingest.py` |
| Durable memory | `test_memory_vertical_slice.py`, `test_memory_failure_modes.py`, `test_memory_paging.py`, `test_deduplication.py`, `test_importance.py`, `test_atomic_extraction.py`, `test_atomic_supersession.py`, `test_edge_proposer.py`, `test_edge_proposal_evaluation.py`, `test_classification_dataset.py`, `test_local_bge.py`, `test_postgres_integration.py`, `test_postgres_runtime.py`, `test_integration.py`, `test_s3_memory.py`, `test_s5_persistence.py`, `test_s7_rehearsal.py` |
| Laya | `test_laya_context.py`, `test_laya_tiering.py`, `test_selector_benchmark.py` |
| ResearchOS API / agents / skills | `test_api.py`, `test_agents.py`, `test_skills.py`, `test_tool_harness.py`, `test_context_budget.py`, `test_context_provider_wiring.py`, `test_graph_backend.py`, `test_graph_paging.py`, `test_server_wiring.py`, `test_research_stream_contract.py`, `test_research_tasks.py`, `test_parallel_research_workflow.py`, `test_langgraph_workflow.py`, `test_turn_coordination.py`, `test_coordinator.py`, `test_collaboration.py`, `test_claims.py`, `test_claim_pipeline.py`, `test_evidence_api.py`, `test_paper_view.py`, `test_runs.py`, `test_run_contract.py`, `test_workspace_api.py`, `test_workspace_e2e.py`, `test_workstation_api.py`, `test_workstation_engines.py`, `test_datasets`/`test_analytics.py`, `test_api.py`, `test_model_gateway.py`, `test_gemini_native.py`, `test_arxiv_mcp.py`, `test_literature_search_outcomes.py`, `test_web_sources.py`, `test_eval.py`, `test_eval_harness.py` |

Fixtures live in `tests/conftest.py` and `tests/graph_fixtures.py`.

Current verification state from the last full run (working tree with four-layer/Rust changes): **696 passed, 8 skipped, 6 xfailed, 1 pre-existing unrelated failure** — `tests/test_turn_coordination.py::test_conversation_keeps_recent_turns_verbatim_and_condenses_older` (do not treat as introduced by graph changes).

Rust tests: `cargo test --manifest-path rust\Cargo.toml` (graph parity, engine/WAL, adjacency/chunked/time-index units, CRC reference vector, WAL corruption tests).

### 21.2 Benchmarks and reports

- `docs/benchmarks/RUST_BINDING_BENCHMARK.md` — Rust binding vs Python graph (see §18.10).
- `docs/benchmarks/SELECTOR_BENCHMARK.md` — context-selection benchmark.
- Scripts: `scripts/bench_graph.py`, `scripts/bench_graph_backends.py`, `scripts/bench_graph_memory.py`, `scripts/bench_graph_parity.py`; Rust example `rust/ctxflow-core/examples/mem_bench.rs` (`cargo run --release --example mem_bench -- 100000 8`).
- Other scripts: `backup_restore.py`, `rehearse_restore.py`, `compact_graph.py`, `reembed_bge.py`, `claim_dedup.py`, `retention.py`, `experiment_to_latex.py` (see §2 and §16 for their roles).

---

## 22. Known issues and limitations

Items verified in this checkout:

1. **`ctxflow.laya_provider.create_laya_context_provider` has a broken import.** It does `from ctxflow.memory.context import memory_enabled`, but no `ctxflow/memory/context.py` exists; the helper lives in `researchos.memory.context`. Calling this factory raises `ModuleNotFoundError`. ResearchOS's own `create_context_provider` works because it checks flags from `researchos.memory.context` and imports `LayaMemoryContextProvider` directly. The same applies to `ctxflow.laya_provider`'s `ContextRecord`/`ContextProvider` duplication: ResearchOS defines its own equivalents.
2. **Default dense backend is deterministic hash embeddings, not semantic BGE.** `embedding_backend="hash"` is the default so tests/offline use need no model download; its vectors are lexical feature hashes and do not capture paraphrase the way BGE does. Install the `local-embeddings` extra and set `embedding_backend="bge"` or `"auto"` for semantic vectors. Explicit `bge` without `sentence-transformers` degrades to tag+BM25 hybrid scoring (dense disabled), not to an error. The durable memory store and Laya selector candidate retrieval remain separate (`MemoryStore.search`; Laya passes `None` for `query_emb`, i.e. text-only search).
3. **`prune_min_access` is unused in the current staleness candidate selection.** Config defines it as a candidate filter, but `Pruner._find_stale` selects purely by staleness threshold.
4. **Per-query weights are not validated.** `QueryEngine.query(weights=...)` overrides `(α, β, γ)` without checking range or sum; only `CtxFlowConfig.validate()` checks the defaults.
5. **Rust core stores `f32` edge numerics and no payload metadata.** Python restores full-precision weights/confidence and `timestamp`/`metadata` from `_edge_meta`, so this is transparent via `ContextGraph`; direct `ctxflow_rust.Graph` users get `f32` values and no text/tags/embeddings/arbitrary metadata.
6. **`_RustTopology` disables Rust-side governance/confidence filters** (`degree_cap=None`, `min_inferred_causal_confidence=0.0`) because Python `GovernanceEngine` enforces the cap and Python does not apply the inferred-causal confidence rule on `add_edge`. Adding an inferred causal edge below 0.5 is therefore allowed through `ContextGraph`; use the Rust core directly (or `ctxflow_rust.Graph()` defaults) to enforce it.
7. **Provenance traversal order differs between backends.** The Rust binding returns the same provenance node set but a different step order than the Python BFS walk (documented in the benchmark).
8. **Serialization does not persist relation layers explicitly.** Edges are re-routed on import using `layer_for_relation`; custom relation registrations are process-global (`RELATIONS`) and are not serialized. Importing a graph with custom relations in a fresh process requires re-registering them before/after import (layer is immutable once registered, so register first).
9. **`ContextGraph` on the Rust backend materializes NetworkX lazily for legacy `_graph` access;** mutations to that materialized copy do not affect the graph.
10. **`CtxFlowConfig.validate()` accepts `graph_backend="networkx"`** as an alias normalized to Python, while the error message mentions only `auto`/`rust`/`python`; environment-variable validation similarly accepts `networkx`.
11. **Postgres storage requires the pgvector extension and all migrations.** Migration numbering in this tree is `001`, `004`, `005`, `006`, `007` (no `002`/`003` files present); applying migrations out of order or skipping `001` leaves missing tables/extensions.
12. **ResearchOS fallbacks are behavioral, not silent fixes:** without `local-embeddings`, claim paraphrase detection falls back to hash embeddings and word rules and flags no paraphrases in the labeled set; without `uvx`/MCP it uses arXiv HTTP and marks the run degraded; without `trove`/`laya` it uses `HeuristicLayaRouter`.
13. **Pre-existing unrelated failing test** `tests/test_turn_coordination.py::test_conversation_keeps_recent_turns_verbatim_and_condenses_older` (not related to graph/layers/Rust work).

---

## 23. Documentation map

| Document | What it covers |
|---|---|
| `README.md` | Project overview, core principles, layer delivery status, Docker, installation/extras, quickstart, configuration, testing, memory vertical slice, full ResearchOS guide (claims, reader/gaps, orchestration/MCP, coordinator, model consumption, chat turn, literature search outcomes, evaluation, tests) |
| `docs/CONTEXTFLOW.md` | **This file** — complete technical reference for every component |
| `docs/README.md` | Docs index |
| `docs/adr/001-orchestration-runtime.md` | ADR for the orchestration runtime (LangGraph vs sequential) |
| `docs/adr/002-rust-memory-core.md` | Architecture, trade-offs, and decisions for the Rust four-layer memory core (CSR+delta adjacency, 32-byte `EdgeRec`, copy-on-write chunks, WAL, actor/snapshots, layer immutability, benchmark rationale) |
| `docs/architecture/CONTEXT_MANAGEMENT.md` | Four explicit edge layers, relation routing, what is stored where, graph management, layer APIs, backend behavior |
| `docs/architecture/MVP_SYSTEM_DESIGN.md` | End-to-end ResearchOS workspace design |
| `docs/architecture/Executionplan.md` | Implementation phases and verified status |
| `docs/architecture/Systemdesign.md` | Broader system design |
| `docs/benchmarks/RUST_BINDING_BENCHMARK.md` | Rust binding vs Python graph benchmark report |
| `docs/benchmarks/SELECTOR_BENCHMARK.md` | Context selector benchmark report |
| `docs/assessments/honest.md` | Honest assessment of the system/implementation |
| `docs/assessments/SRC_RESEARCHER_AUDIT_FINDINGS.md` | Audit findings for the researcher components |
| `docs/design-notes/ResearchOS_problem_diagnosis_and_solutions.md` | Problem diagnosis and proposed solutions for ResearchOS |
| `docs/guides/UNDER_THE_HOOD_WORKFLOW.md` | Workflow walkthrough under the hood |
| `docs/product/frontend.md`, `docs/product/read.md`, `docs/product/RESEARCHOS_WORKSTATION_INTENT.md` | Product/frontend/workstation design notes |
| `docs/runbooks/rollback.md` | Rollback runbook |
| `rust/ctxflow-core/README.md` | Rust core layout, build/test, usage example, design reference |
| `rust/ctxflow-python/README.md` | PyO3 binding surface, Windows build instructions, verification/benchmark commands, what stays in Python |
| `.env.example` | Annotated environment variable reference |
| `migrations/*.sql` | PostgreSQL + pgvector schema |

### Verification commands quick reference

```powershell
# Python tests
python -m pytest

# Rust tests / build binding
cargo test --manifest-path .\rust\Cargo.toml
python -m pip install --force-reinstall .\rust\ctxflow-python

# Force Python topology backend
$env:CTXFLOW_GRAPH_BACKEND = "python"; python -m pytest tests\test_context_layers.py

# Quick graph description
$env:PYTHONPATH = "src"; python -c "from ctxflow import CtxFlow; f=CtxFlow(); print(f.graph.backend_name); print(f.graph.describe())"
```

