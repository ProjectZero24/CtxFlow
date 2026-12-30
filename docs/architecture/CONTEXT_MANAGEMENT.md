# Context management: what is stored where

CtxFlow separates **context payload** from **graph topology**.

## Nodes vs. four edge layers

There is one node table per project graph. A node owns the durable context
payload:

`id`, `content`, `summary`, `embedding`, `tags`, `node_type`, `timestamp`,
`metadata`, `last_accessed`, `access_count`, `status`, `superseded_by`.

Edges are routed by `relation_type` into exactly one of four layers. The layer
is a storage decision; the semantic category (`provenance`, `contradiction`,
`structural`, `research`) is kept separately for traversals.

| Layer | Built-in relations | What goes in it | Primary use |
|---|---|---|---|
| `temporal` | `follows`, `supersedes`, `precedes` | ordering, supersession, validity | history and "what replaced what" |
| `provenance` | `derived_from`, `extracted_from`, `references`, `cites`, `summary_of`, `summarizes`, `duplicate_of`, `possible_duplicate_of` | lineage and audit | tracing claims back to sources |
| `causal` | `caused_by`, `causes`, `depends_on`, `based_on`, `supports`, `extends`, `qualifies`, `contradicts` | confidence-weighted influence | evidence/support/conflict walks |
| `entity` | `related_to`, `evaluated_on`, `mentions`, `is_a`, `part_of`, and any unregistered relation | entity associations | similarity links and open vocabulary |

Rules:

- A relation is registered with a layer once. `register_relation(...)` rejects
  attempts to move an existing relation to another layer.
- Unknown relations default to the `entity` layer.
- `Node` tags, text, summaries, embeddings and metadata stay in Python
  (and Postgres for durable memory); the Rust core stores the compact node
  record and per-layer adjacency records.
- `CtxFlow.ingest()` writes one node, temporal `follows` edges for explicit
  `source_id`, and `entity.related_to` edges for tag-similar links. Claim,
  memory and research producers add `derived_from`, `supports`,
  `contradicts`, `supersedes`, `duplicate_of`, etc., which route automatically.

## Backend wiring

`ContextGraph` owns the node payloads and delegates topology to a backend:

- `rust` — the PyO3 binding over `rust/ctxflow-core`.
- `python` — the NetworkX `MultiDiGraph` fallback.

Selection order with the default `auto`:

1. Use `ctxflow_rust` when the extension exposes the full topology surface.
2. Otherwise fall back to the Python backend.

Override with `CtxFlowConfig(graph_backend="python"|"rust"|"auto")` or the
`CTXFLOW_GRAPH_BACKEND` environment variable. `CtxFlow.graph.backend_name`
exposes the active backend, and `CtxFlow.graph.describe()` returns node/edge
counts plus per-layer edge columns and payload fields.

The Rust backend is used for adjacency, degree, layer routing and BFS; Python
keeps edge timestamps, arbitrary metadata and full-precision float attributes
so the public `Edge` model round-trips exactly. Existing postgres/JSON stores
continue to persist the full graph (including payloads), and load it through
whichever backend is active.

## Managing what goes where

- To add a new relation type, call
  `register_relation(name, category, description, layer=GraphLayer.X)`.
- Use `graph.layer_of(relation)` before writing if you need to inspect routing.
- Use `graph.layer_counts()`, `graph.layer_summary()`, `graph.edges_in_layer()`
  or `graph.describe()` to audit what is in each layer.
- `GET /api/graph/stats` returns `layer_counts` and `graph_backend` alongside
  node/edge counts.
