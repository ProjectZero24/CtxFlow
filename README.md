# CtxFlow

A schema-agnostic, incrementally-built graph memory framework for LLM agents.

## Core Principles

1. **Schema-Agnostic Model**: Generic `Node` and `Edge` schemas with free-form `node_type` and `relation_type` strings. Fits any agent domain without hardcoding node types.
2. **Incremental Ingestion**: Single entry point `ingest(content)` operating in $O(1)$ time relative to graph size. Supports explicit linking (`source_id`) and implicit top-$k$ linking — hybrid dense+lexical similarity by default, tag-Jaccard in `retrieval_mode="lexical"`.
3. **Hybrid Query Engine**: Fuses tag overlap (Jaccard), BM25 lexical scores, and dense cosine embeddings (RRF) into a normalized relevance signal, then scores with recency decay and BFS shortest-path proximity from an anchor node:
   $$\text{score}(n) = \alpha \cdot \text{relevance}(n, q) + \beta \cdot \text{recency}(n) + \gamma \cdot \text{proximity}(n, \text{anchor})$$
   The original tag-Jaccard-only formula remains available via `retrieval_mode="lexical"`, `embedding_enabled=False`, or explicit per-query weights. Embedders are pluggable (`HashEmbedder` offline default; local BGE opt-in).
4. **Graph Governance**: Degree cap enforcement during ingestion to prevent hubs from dominating retrieval, plus optional query-time degree normalization.
5. **Decoupled Pruning**: Separate maintenance pass supporting `drop` and `summarize` (cluster compaction) strategies based on staleness signals.
6. **Persistence**: Export and import graphs via JSON or MessagePack binary formats.

---

## Run the full application (end to end)

The complete program is the **ResearchOS** workspace: a FastAPI backend serving a React UI, optional PostgreSQL + pgvector storage, optional durable memory, and an optional LLM gateway. The `ctxflow` core library can also be used directly without the server (see [Quickstart](#quickstart)).

There are two supported ways to run the full application:

- **Option A — Docker**: one command starts PostgreSQL (with pgvector and migrations), the API, and the bundled UI.
- **Option B — Local Python**: run the API from your virtualenv; use JSON storage immediately, or connect PostgreSQL/pgvector for full persistence.

### Prerequisites

- **Python 3.10+** (3.11/3.12 recommended; the Docker image uses 3.12). Laya requires 3.10+.
- **Docker Desktop** for Option A, or for the optional local `db` container in Option B.
- Optional, only when needed:
  - **Node.js 22 + npm** to rebuild or develop the UI (`frontend/`). The prebuilt UI is already in `src/researchos/web`, so normal runs do not need Node.
  - **Rust toolchain** (`cargo`/`rustc`) to build the optional native graph backend (`ctxflow_rust`); without it the Python/NetworkX backend is used automatically.
  - **LLM API key** (Gemini, Groq, OpenRouter, NVIDIA, Hugging Face, or a local Ollama server) to enable generative answers and LLM claim extraction. Without one, the app runs with deterministic fallbacks.
  - **`uvx`** (install `uv`) for the optional arXiv MCP server; the app falls back to the plain arXiv HTTP API if absent.

### Option A — Docker (fastest full stack)

1. Create the environment file and set a database password:

   **PowerShell**
   ```powershell
   Copy-Item .env.example .env
   notepad .env   # set DB_PASSWORD=change-me (required by compose)
   ```

   **macOS/Linux**
   ```bash
   cp .env.example .env
   $EDITOR .env   # set DB_PASSWORD=change-me (required by compose)
   ```

   At minimum `.env` must contain:
   ```dotenv
   DB_PASSWORD=change-me
   ```

2. Build and start the stack:

   ```bash
   docker compose up --build
   ```

   This starts:
   - `db` — `pgvector/pgvector:pg16`, applying `migrations/` on first creation of the `pgdata` volume.
   - `api` — the FastAPI backend (`researchos-api`) with the prebuilt UI, on `http://127.0.0.1:8000`. Compose enables PostgreSQL graph storage (`RESEARCHOS_GRAPH_BACKEND=postgres`) and durable memory (`RESEARCHOS_MEMORY_ENABLED=true`) by default.
   - The API image includes Laya and local embeddings by default; build with `INSTALL_LAYA=false INSTALL_LOCAL_EMBEDDINGS=false` in `.env` for a smaller image (heuristic selector + lexical claim rules).

3. Open the workspace:

   - UI: <http://127.0.0.1:8000>
   - API docs: <http://127.0.0.1:8000/docs>
   - Health check: <http://127.0.0.1:8000/health>

4. (Optional) Enable an LLM provider. Add to `.env` and apply with `docker compose up -d`:

   ```dotenv
   RESEARCHOS_MODEL_ENABLED=1
   RESEARCHOS_MODEL_PROVIDER=gemini
   GEMINI_API_KEY=your_gemini_api_key
   RESEARCHOS_MODEL_ID=gemini-4-hydrogen
   ```

   For local Ollama instead:

   ```bash
   docker compose --profile ollama up -d ollama
   docker compose exec ollama ollama pull qwen3:8b
   ```

   ```dotenv
   RESEARCHOS_MODEL_ENABLED=1
   RESEARCHOS_MODEL_PROVIDER=ollama
   RESEARCHOS_MODEL_BASE_URL=http://ollama:11434/v1
   ```

5. (Optional) Run the Vite dev server with hot reload on <http://localhost:5173>:

   ```bash
   docker compose --profile dev up
   ```

6. Stop or reset:

   ```bash
   # stop (keep data)
   docker compose down

   # stop and delete PostgreSQL + ResearchOS data volumes
   docker compose down -v
   ```

### Option B — Local Python setup

#### 1. Create and activate a virtual environment

**Windows PowerShell**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

**macOS/Linux**
```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

#### 2. Install the application

Minimal API/UI + orchestration + document/web/MCP support + test tools:

```bash
pip install -e ".[researchos,orchestration,mcp,web,documents,dev]"
```

Optional extras, installed only if you need them:

```bash
pip install -e ".[llm,gemini]"        # model gateway (Gemini, Groq, OpenAI-compatible providers)
pip install -e ".[local-embeddings]"  # BGE embeddings + NLI verifier for semantic claim dedup
pip install -e ".[laya]"              # Laya selector/tiering (Python 3.10+, pulls torch)
pip install -e ".[binary,nlp]"        # MessagePack serialization + spaCy
# Or install everything at once (large, includes torch):
# pip install -e ".[all]"
```

Optional native Rust graph backend (requires the Rust toolchain; skip to use the Python/NetworkX fallback):

```powershell
python -m pip install .\rust\ctxflow-python
```

```bash
# macOS/Linux
python -m pip install ./rust/ctxflow-python
```

#### 3. Create and configure `.env`

```powershell
Copy-Item .env.example .env
```

```bash
# macOS/Linux
cp .env.example .env
```

The defaults are enough for a first local run:

```dotenv
RESEARCHOS_HOST=127.0.0.1
RESEARCHOS_PORT=8000
RESEARCHOS_DATA_DIR=.researchos_data
# Graph storage defaults to JSON files; durable memory is off by default.
```

Choose your storage mode:

- **JSON storage (default)**: do nothing. Project graphs are stored under `.researchos_data`; no database is required.
- **Full PostgreSQL + pgvector storage**:

  Start the database container (recommended; migrations are applied automatically when the `pgdata` volume is first created):

  ```bash
  docker compose up -d db
  ```

  Or use your own PostgreSQL 16+ server with the pgvector extension and apply the migrations in order:

  ```bash
  psql -h localhost -U ctxflow -d ctxflow -f migrations/001_memory_schema.sql
  psql -h localhost -U ctxflow -d ctxflow -f migrations/004_bge_small_384_dimension.sql
  psql -h localhost -U ctxflow -d ctxflow -f migrations/005_memory_scope_and_run_events.sql
  psql -h localhost -U ctxflow -d ctxflow -f migrations/006_project_graph.sql
  psql -h localhost -U ctxflow -d ctxflow -f migrations/007_claim_embeddings.sql
  ```

  Then set the same database credentials and enable PostgreSQL storage in `.env`:

  ```dotenv
  DB_HOST=localhost
  DB_PORT=5432
  DB_NAME=ctxflow
  DB_USER=ctxflow
  DB_PASSWORD=change-me
  RESEARCHOS_GRAPH_BACKEND=postgres
  RESEARCHOS_MEMORY_ENABLED=true
  ```

  If host port `5432` is already in use, set `DB_PUBLISH_PORT=5433` in `.env` for the composed `db` container and use `DB_PORT=5433` in your local API config.

  Note for existing Docker volumes: init scripts only run on an empty `pgdata` volume. Apply new migrations manually against existing databases.

- **Enable the LLM gateway (optional)** — rename the key for your chosen provider:

  ```dotenv
  RESEARCHOS_MODEL_ENABLED=1
  RESEARCHOS_MODEL_PROVIDER=gemini
  GEMINI_API_KEY=your_gemini_api_key
  RESEARCHOS_MODEL_ID=gemini-4-hydrogen
  RESEARCHOS_MODEL_REASONING_EFFORT=low
  # RESEARCHOS_LLM_CLAIM_EXTRACTION=1   # use the model to extract claims from abstracts
  # GROQ_API_KEY=...                    # or use provider=groq / fallbacks=groq
  ```

  **PowerShell tip:** after editing `.env`, restart the API process so the new values are loaded. `researchos-api` loads the project-root `.env` automatically.

#### 4. Rebuild the UI (only if you changed `frontend/`)

The compiled UI already exists in `src/researchos/web/`; normal installation and runs use it directly. To rebuild after frontend changes:

```bash
cd frontend
npm install
npm run build
cd ..
```

`npm run build` writes the bundle to `src/researchos/web`. For live frontend development, keep the API running and run `npm run dev` in `frontend/`; Vite serves <http://localhost:5173> and proxies `/api` and `/health` to `http://localhost:8000`.

#### 5. Start the application

```bash
researchos-api
# or, equivalently:
python -m researchos.api.main
```

Optional live reload (PowerShell):

```powershell
$env:RESEARCHOS_RELOAD="true"
researchos-api
```

For automatic reload in bash/zsh set `RESEARCHOS_RELOAD=true` in `.env`, then restart the process once.

Open:

- **Workspace UI:** <http://127.0.0.1:8000>
- **Swagger/OpenAPI docs:** <http://127.0.0.1:8000/docs>
- **Health/stats:** <http://127.0.0.1:8000/health>

Check health from a terminal:

```bash
curl http://127.0.0.1:8000/health
```

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

The first run creates `.researchos_data/` (or `RESEARCHOS_DATA_DIR`) for project metadata, run records, and JSON graphs.

### Verify the installation

```bash
# Full test suite (offline-deterministic; model calls and network are disabled in tests)
pytest -q

# Evaluation harness comparing the CtxFlow graph + agents against flat-RAG baselines
python -m researchos.eval
```

Usable feature checks in the running UI:

1. Chat a research question; without an LLM key the answer is a deterministic evidence digest.
2. Ingest a paper or upload a PDF via the UI/API (`POST /api/papers/ingest` or `/api/papers/upload`).
3. Open the Graph/Memory tabs to inspect nodes, layers, and tiers (PostgreSQL mode enables the durable memory view).

### Troubleshooting

| Symptom | Fix |
|---|---|
| `researchos-api: command not found` | Activate the virtualenv, or run `python -m researchos.api.main`; reinstall with `pip install -e ".[researchos]"`. |
| `set DB_PASSWORD in .env` from Docker Compose | Add `DB_PASSWORD=change-me` to the project-root `.env`. |
| Port `8000` or `5432` already in use | Set `RESEARCHOS_PORT=8001` (local) or `API_PORT=8001` (Docker); set `DB_PUBLISH_PORT=5433` for the composed database. |
| PostgreSQL errors about `vector` or missing tables | Use the `pgvector/pgvector:pg16` image (or install the extension) and apply all migrations in order: `001`, `004`, `005`, `006`, `007`. |
| UI shows stale content after frontend edits | Rebuild with `cd frontend && npm install && npm run build`, then restart the API. |
| Answers are not LLM-generated | The gateway is off by default. Set `RESEARCHOS_MODEL_ENABLED=1`, a provider, and its API key in `.env`, then restart the API. |
| Semantic claim dedup falls back to lexical rules | Install the `local-embeddings` extra; without `sentence-transformers` the app uses hash embeddings and word rules. |
| Core query retrieval has no semantic effect | The default hybrid embedder is the offline `HashEmbedder`. Set `embedding_backend="auto"`/`"bge"` in `CtxFlowConfig` and install `local-embeddings` for BGE vectors. |
| A pre-existing test failure appears in `test_turn_coordination.py` | Known unrelated baseline failure in this checkout; all other tests should pass. |

---

## Layer 1 delivery status

The following memory deliverables are implemented and locally verified:

- project-scoped memory records and fail-closed in-memory/PostgreSQL retrieval;
- atomic supersession and degree-cap regression coverage;
- optional token-budgeted context adapter and maintenance retention command;
- offline compaction in [`scripts/compact_graph.py`](scripts/compact_graph.py);
- the 10,000-node benchmark in
  [`scripts/bench_graph.py`](scripts/bench_graph.py);
- additive scope/run-event migration, backup/restore tooling, and a
  non-destructive archive rehearsal in
  [`scripts/rehearse_restore.py`](scripts/rehearse_restore.py).

Verification run on 25 October 2026:

```text
python -m pytest -q
172 passed, 5 skipped

python -m pytest -q tests/test_graph.py tests/test_governance.py \
  tests/test_serialization.py tests/test_memory_vertical_slice.py \
  tests/test_postgres_runtime.py
53 passed, 1 skipped

python -m researchos.eval
# ctxflow_graph: 100% answer accuracy, 100% supersession defence,
# 100% provenance accuracy
```

The optional `ContextProvider` is now wired into `create_app(memory_store=...)`
behind `RESEARCHOS_MEMORY_ENABLED`; the default app remains memory-disabled.
When enabled, every research run's `memory` stage retrieves durable project
memory (25% of the run token budget) and passes it to structured synthesis as
non-citable background. Set `LAYA_CONTEXT_SELECTION=true` to replace greedy
packing with the Laya System-1 selector (`ctxflow.laya_provider`); without the
`laya` package installed it uses a deterministic `HeuristicLayaRouter`. Run
results expose `memory_context`, `memory_context_ids`, and `memory_selector`,
and the previous turn's IDs feed Laya's continuity signal.
The built-in memory stores now expose optional append-only
`append_run_event()` and `verify_run_event_chain()` capabilities. These methods
are deliberately not required by the shared `MemoryStore` protocol.

The only remaining operational gate is executing and recording a live restore
against a separate staging database. No staging configuration is present in
this checkout, so the source database has not been used as a restore target.

The existing rehearsal command validates a custom backup archive with
`pg_restore --list` without modifying the source database. Backup and restore
are driven by [`scripts/backup_restore.py`](scripts/backup_restore.py); always
restore into a separate staging database, never the source.

---

## Docker

> Full setup steps (`.env`, database password, model providers, verification and troubleshooting) are in [Run the full application (end to end)](#run-the-full-application-end-to-end) above.

```bash
# .env must define DB_PASSWORD (see .env.example for the other variables)
docker compose up --build                # PostgreSQL+pgvector and the API/UI on :8000
docker compose --profile ollama up       # adds a local Ollama model server
docker compose --profile dev up          # adds the Vite dev server on :5173
```

- Migrations in `migrations/` are applied once, when the `pgdata` volume is first created.
- Project graphs are stored in PostgreSQL (`project_graph_*` tables, migration `006`) when
  `RESEARCHOS_GRAPH_BACKEND=postgres`, which compose sets by default; outside compose the
  default is the JSON files under `RESEARCHOS_DATA_DIR`. Existing JSON graphs are imported
  into PostgreSQL on first load. Existing `pgdata` volumes need `migrations/006_project_graph.sql`
  applied by hand, because init scripts only run on an empty volume.
- Run records and project metadata still live in `RESEARCHOS_DATA_DIR`.
- `INSTALL_LAYA=false` (build arg) skips the Laya extra (torch) for a much smaller image.
- Set `RESEARCHOS_MODEL_PROVIDER=ollama` and `RESEARCHOS_MODEL_BASE_URL=http://ollama:11434/v1` to use the Ollama service.
- The Laya extra requires Python 3.10+: `pip install "ctxflow[laya]"`.
- The context graph routes edges into four layers (`temporal`, `provenance`,
  `causal`, `entity`) via `ctxflow.vocabulary`. `ContextGraph` uses the Rust
  topology core by default when the optional `ctxflow_rust` extension is built
  (`python -m pip install .\rust\ctxflow-python`), and falls back to NetworkX.
  Set `CTXFLOW_GRAPH_BACKEND=python` or `rust` to override. See
  [`docs/architecture/CONTEXT_MANAGEMENT.md`](docs/architecture/CONTEXT_MANAGEMENT.md).
- The graph view loads through the paged `GET /api/graph/page?project_id=&cursor=&limit=` endpoint.
- Durable memory is browsable by storage tier (hot/warm/cold) through `GET /api/memory/page`
  and the UI's Memory tab. `advise=true` adds Laya tier proposals when `LAYA_TIERING=true`;
  proposals are advisory and never override the deterministic tier rules.

---

## Installation

```bash
pip install -e .
# Optional extras:
# pip install -e ".[nlp]"     # spaCy support
# pip install -e ".[binary]"  # MessagePack binary serialization
```

---

## Quickstart

```python
from ctxflow import CtxFlow, CtxFlowConfig

# Initialize framework facade
ctx = CtxFlow()

# 1. Ingest context units
obs_id = ctx.ingest(
    "The agent detected a wall obstacle directly ahead at distance 2 meters.",
    node_type="observation",
)

dec_id = ctx.ingest(
    "The agent decided to turn left to avoid the obstacle.",
    node_type="decision",
    source_id=obs_id,  # Explicit edge: dec_id follows obs_id
)

# 2. Query graph memory
results = ctx.query("What obstacle was detected?", k=3, anchor=dec_id)
for r in results:
    print(f"[{r.node.node_type}] Score: {r.score:.3f} | {r.node.summary}")

# 3. Prune stale nodes
removed_ids = ctx.prune(threshold=0.8, strategy="summarize")

# 4. Export state
ctx.export("agent_memory.json")
```

---

## Configuration

Customize framework knobs using `CtxFlowConfig`:

```python
config = CtxFlowConfig(
    degree_cap=30,             # Max fan-out per node
    max_link_k=3,              # Top-k similar auto-links
    alpha=0.6,                 # Relevance score weight
    beta=0.2,                  # Recency score weight
    gamma=0.2,                 # Proximity score weight
    bfs_max_depth=3,           # Max BFS hops from anchor
    degree_normalization=True, # Dampen hub scores by degree
    retrieval_mode="hybrid",   # "hybrid" (dense+BM25+tags) or "lexical" (tags only)
    embedding_backend="hash",  # "hash" (offline default), "bge" (local model), or "auto"
)

ctx = CtxFlow(config=config)
```

---

## Testing

Run the full test suite with `pytest`:

```bash
pytest tests
```

## Memory vertical slice

The `ctxflow.memory` package includes the production memory path while
retaining the deterministic in-memory implementation for local tests:

```python
from ctxflow.memory import (
    Event, EventIngestor, HashEmbedder, InMemoryMemoryStore, utc_now,
)

store = InMemoryMemoryStore()
ingestor = EventIngestor(store, HashEmbedder())
result = await ingestor.ingest(Event(
    event_id="event-1",
    session_id="session-1",
    ts=utc_now(),
    role="user",
    content="The deployment uses the blue environment.",
))
matches = await store.search(
    await HashEmbedder().embed("blue deployment"),
    "blue deployment",
    k=5,
)
neighbors = await store.neighbors(result.memory_ids[0], depth=2)
```

`PostgresMemoryStore` uses the schema in
`migrations/001_memory_schema.sql` and pgvector cosine search. Embeddings,
tokenizers, and the PostgreSQL driver are intentionally adapter boundaries;
`HashEmbedder` and `SimpleTokenizer` provide deterministic development
fallbacks without requiring a model server or database in CI.

Each ingested memory is classified, embedded, token-counted, importance-scored,
and checked for duplicate links before persistence. An `LLMEdgeProposer` can be passed to `EventIngestor` when semantic graph edges
are desired. Core memories and deterministic edges are persisted atomically;
LLM-proposed edges are added in a separate post-commit enrichment step so
provider failures cannot roll back committed ingestion.

Deduplication retrieves at most five same-type ANN candidates, then applies a
cosine similarity threshold of `>= 0.95`. A qualifying candidate is
treated as the canonical memory: the new memory is retained, a `duplicate_of`
edge is added, and the canonical memory's access count and importance are
updated. PostgreSQL uses the `memories_embedding_hnsw_idx` pgvector HNSW index
for current-memory retrieval. Historical `as_of` searches use version rows and
are not HNSW-indexed.

For the PostgreSQL-backed event path, place `DB_HOST`, `DB_PORT`, `DB_NAME`,
`DB_USER`, `DB_PASSWORD`, and optionally `GROQ_API_KEY` in the project-root
`.env` file. Groq uses the `openai/gpt-oss-20b` model for structured memory
extraction and graph edge proposals. No embedding API key is required.
Provider behavior can be configured through `create_groq_extractor`,
`create_groq_edge_proposer`, and `PostgresMemoryRuntime.create`, including the
LLM request timeout, extraction retries, ingestion provider timeout, and
ingestion provider retries.

CtxFlow uses one embedding implementation: the local
`BAAI/bge-small-en-v1.5` Sentence Transformers model. It produces normalized
384-dimensional vectors for both stored memories and retrieval queries. This
replaces the earlier 128-dimensional embedding configuration; existing
databases must run the migration and re-embedding process below. It
does not make embedding API calls during inference after the model is cached.
The first initialization may download the model into the Sentence Transformers
cache; verify it locally with:

```powershell
python -c "from sentence_transformers import SentenceTransformer; m=SentenceTransformer('BAAI/bge-small-en-v1.5'); print(m.get_sentence_embedding_dimension())"
```

The PostgreSQL schema must use `vector(384)` for both `memories.embedding` and
`memory_versions.embedding`. Before applying
`migrations/004_bge_small_384_dimension.sql`, take a database backup. The
migration preserves old vectors in a backup table, changes the vector columns
without truncating or padding, and rebuilds the HNSW index. Run
`scripts/reembed_bge.py` immediately afterward to regenerate vectors from the
stored memory/version text. The script updates only embedding columns and
`embedding_model`; memories, IDs, versions, provenance, graph edges, and
ingestion events are preserved.

Runtime creation prefers the local BGE model. If the optional
`sentence-transformers` dependency or the cached BGE model is unavailable,
`PostgresMemoryRuntime.create()` automatically falls back to the deterministic
384-dimensional `HashEmbedder` and logs a warning. The hash fallback is
appropriate for development and availability, but it does not provide the
same semantic quality as BGE. An explicitly supplied embedder is always used
unchanged.

```python
from ctxflow.memory import PostgresMemoryRuntime

async with await PostgresMemoryRuntime.create() as runtime:
    result = await runtime.ingestor.ingest(event)
```

---

## ResearchOS — multi-agent research workspace

`src/researchos/` is the application layer from the FYP proposal: four
agents (Retriever → Reader → Synthesizer → Critic), four schema-registered
skills, a FastAPI backend, a bundled Research Trace UI, and an evaluation
harness with two flat-RAG baselines.

The end-to-end workspace design is in
[`docs/architecture/MVP_SYSTEM_DESIGN.md`](docs/architecture/MVP_SYSTEM_DESIGN.md); [`docs/architecture/Executionplan.md`](docs/architecture/Executionplan.md)
tracks its implementation phases and verified status.

### Install and run

For the complete walkthrough (Docker, PostgreSQL/pgvector, `.env`, model provider keys, frontend rebuild, verification, troubleshooting), see [Run the full application (end to end)](#run-the-full-application-end-to-end) above. The minimal local commands are:

```bash
pip install -e ".[researchos,orchestration,mcp,web,documents]"
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
researchos-api
# or: python -m researchos.api.main
```

Open <http://127.0.0.1:8000>. The workspace exposes:

| Area | Endpoint |
|---|---|
| Workspace UI / Research Trace | `GET /` |
| Health & graph stats | `GET /health` |
| Agent chat (SSE also at `/api/stream`) | `POST /api/chat` |
| Paper ingestion (metadata + abstract) | `POST /api/papers/ingest` |
| PDF ingestion (Paper Reader skill) | `POST /api/papers/upload` |
| Document upload (PDF/HTML/Markdown/text/DOCX), ingestors, DOI lookup | `POST /api/papers/upload`, `GET /api/papers/ingestors`, `POST /api/papers/resolve-doi` |
| Claims and review (`?project_id=`) | `GET /api/claims` (`?priority=&sort=priority`), `GET /api/claims/{id}`, `POST /api/claims/{id}/review`, `GET /api/claims/review-queue`, `POST /api/claims/review-batch` |
| Project objective, report policy, milestones, decisions, activity | `PATCH /api/projects/{id}`, `POST .../milestones`, `POST .../decisions`, `GET .../activity` |
| Overview, lineage, sharing, cross-search | `GET .../overview`, `GET .../lineage`, `PUT .../sharing`, `POST .../cross-search` |
| Project export / restore-only import | `GET /api/projects/{id}/export`, `POST /api/projects/import` |
| Researcher notes | `POST/GET /api/notes` |
| Graph data / stats / quality | `GET /api/graph/data`, `GET /api/graph/stats`, `GET /api/graph/quality` |
| Paper reader (claims in place) / research gaps | `GET /api/papers/{source_id}/view`, `GET /api/gaps` |
| Research Trace | `POST /api/trace` |
| Model token/latency usage | `GET /api/model/usage` |
| Skill discovery | `GET /api/skills` |
| OpenAPI docs | `GET /docs` |

The UI is a React app built from `frontend/` into `src/researchos/web`, so the
wheel ships the built files and needs no npm at runtime. Clicking a citation,
claim or graph node shows it in the Inspector: provenance chain, superseded
claims, contradictions, and source papers.

### Claims: identity, review and report policy

**One claim per proposition.** Every ingestion path (paper ingest, document
upload, the research reader) creates claims through
`researchos.claim_identity.ingest_claim`. A claim with the same normalized text
(case, spacing, quotes, list markers and trailing punctuation ignored) resolves
to the existing claim: the extraction is appended to its `extractions`
provenance and a new source gets its own `extracted_from` edge, so support is
counted by distinct sources. Sources without a DOI or arXiv id are matched by
canonical URL or by title plus year, so re-ingesting them is a no-op.

**Near-duplicates (two stages).** Paraphrases are found semantically, not by
word overlap (`researchos.claim_similarity`):

1. *Retrieval* — each claim is embedded with BGE (`BAAI/bge-small-en-v1.5`) and
   stored in PostgreSQL + pgvector (`project_claim_embeddings`, HNSW cosine
   index, migration 007) when the graph backend is `postgres`, otherwise in
   memory. Claims above the candidate cosine (0.75) are retrieved.
2. *Verification* — embedding cosine alone cannot tell "X holds" from
   "X does not hold" (BGE scores them 0.99), so each candidate is checked by an
   NLI cross-encoder (`cross-encoder/nli-deberta-v3-xsmall`): both directions
   must be entailed (≥ 0.5) and the numbers must match.

A verified match is created as a separate claim marked `possible_duplicate`
(with a `possible_duplicate_of` edge recording cosine, entailment score and
verifier) for review; it is never merged automatically. Install the
`local-embeddings` extra (bundled in the Docker image by default) for this
behaviour; without it the system falls back to a lexical hash embedding with
word rules (same negations, numbers, modal and quantifier words). On the
labelled set, BGE + NLI flags 80% of paraphrases with no false flags or merges;
the lexical fallback flags none. Configure with `RESEARCHOS_CLAIM_EMBEDDER`,
`RESEARCHOS_CLAIM_VERIFIER`, `RESEARCHOS_CLAIM_VECTOR_STORE`,
`RESEARCHOS_CLAIM_SIMILARITY_THRESHOLD` and
`RESEARCHOS_CLAIM_ENTAILMENT_THRESHOLD` (see `.env.example`).

Existing projects can be audited and cleaned up (stop the API before applying):

```bash
python scripts/claim_dedup.py --project default --summary   # dry run
python scripts/claim_dedup.py --project default --apply     # merge exact duplicates
python scripts/claim_dedup.py --project default --apply --flag-near  # also flag paraphrases
python -m researchos.eval.claim_resolution                  # similarity metrics
```

Merging keeps every source, edge and extraction; claims whose duplicates had
conflicting review decisions return to `unreviewed` with a `review_conflict`
flag. `researchos.eval.claim_resolution` holds a labelled set of same,
reworded, paraphrased and materially different claim pairs; its false-merge
and false-flag rates must stay at zero (`tests/test_claim_pipeline.py` enforces it).

**Prioritized review.** Unreviewed claims get a deterministic review priority
(`high` / `medium` / `low`) with reasons: conflicts, merge disagreements, use
in a report, missing provenance, duplicate candidates and relevance to the
objective raise it; framing sentences ("In this paper we …") are `low`. The
Evidence view sorts by priority, filters by tier, and reviews selected claims
or every unreviewed claim of a source in one batch, each with its own history.

**Report policy** (per project, `PATCH /api/projects/{id}` `report_policy`)
decides which claims a report may use, and the Coordinator gates drafting on
the claims the report would actually use, never on unrelated unreviewed ones:

| Policy | Claims used | Drafting blocked when |
|---|---|---|
| `provisional` (default) | accepted and unreviewed; unreviewed are flagged under "Pending verification" | there is no relevant evidence |
| `verified_only` | accepted only; relevant unreviewed claims are counted as left out | no relevant claim is accepted while some await review |
| `review_complete` | accepted only | any relevant claim is still unreviewed |

Rejected claims are never used. `GET /api/graph/quality` reports integrity
issues (claims without a source, references to missing nodes, duplicates,
unresolved duplicate candidates) and metrics such as provenance and location
coverage, duplicate rate, multi-source claims, conflicts and the review
backlog by priority; the Overview shows them.

### Paper reader and research gaps

**Reader** (Sources → *Read*) shows a source's text with every claim
highlighted where it occurs, coloured by evidence state: *contested*
(contradicted or superseded), *stated gap*, *corroborated* (more than one
source or a supporting claim), *single source* and *rejected*. A solid underline
means accepted and a dashed one means unreviewed. Clicking a highlight opens the
claim in the Inspector and lets you accept or reject it in place. Each claim is
placed by its recorded character span, then by exact text, then by the same
words ignoring case and punctuation, and finally by the closest sentence
(content-word Dice ≥ 0.6, marked *approximate*). Claims that can't be placed are
listed separately. Sentences in which the authors name a limitation, open
question or future work are marked even when they were not extracted as claims.

The text each claim came from (abstract, excerpts or parsed full text) is
stored beside the graph in `<data dir>/projects/<id>/source_texts/`, not in the
graph. Sources ingested before this feature still work: papers with abstract
metadata recover their abstract, uploads are re-parsed from the stored
original, and other sources show their claims without text.

**Gaps** ranks what the evidence does not settle yet, using deterministic
signals only (no model calls):

| Kind | Signal | Severity |
|---|---|---|
| `conflict` | Two unrejected claims contradict each other | high |
| `objective_coverage` | A term in the project objective has no claim (high), or claims from only one source (low) | high / low |
| `author_stated` | A claim or source sentence names a limitation, open question or future work ("remains unclear", "we leave … to future work"; "overcomes these limitations" is ignored) | medium |
| `uncorroborated` | An accepted, objective-relevant or result claim rests on one source with no supporting claim | medium / low |
| `untested_hypothesis` | A hypothesis with no supporting, contradicting or qualifying evidence | medium |
| `shallow_evidence` | Most sources are held as abstract or metadata only | low |

Each gap lists its claims and sources (with links into the Reader) and a
suggested next step.

### Orchestration (LangGraph) and arXiv MCP

The eight-stage research loop (`plan → retrieve → read → memory → pack →
synthesize → verify → persist`) runs on a **LangGraph `StateGraph`** by default,
with a plain sequential fallback:

```bash
export RESEARCHOS_ORCHESTRATOR=langgraph   # or "sequential"
```

The graph adds explicit node/edge topology, a `MemorySaver` checkpointer keyed
by `run_id`, and a bounded `verify → pack` repair edge that removes citations
the critic flags and re-packs once. Both engines return the same result
dictionary and SSE events; the result and `done` event include
`"engine": "langgraph" | "sequential"`.

arXiv search goes through **`uvx arxiv-mcp-server`** over MCP when available:

```bash
uvx --version                                  # ships with uv
export RESEARCHOS_MCP_ENABLED=1                # default
export RESEARCHOS_MCP_TIMEOUT=60               # per tool call
export RESEARCHOS_EXTERNAL_SEARCH=auto         # auto | force | off
```

A missing `uvx`, a protocol error, or a rate limit is not fatal: the skill
retries the same query against the plain arXiv HTTP API, records
`transport: "http"` and `last_mcp_error`, and the run is marked degraded rather
than failed. `LiteratureSearchSkill.transport_stats` exposes
`mcp_calls` / `http_fallbacks` / `last_mcp_error` for diagnostics.

### Coordinator

The Coordinator tab runs a bounded loop that advances a project **with the
researcher**: it snapshots project state (including the researcher's
hypotheses and guidance), lists eligible actions with fixed rules, lets a
selector pick one, and — unless the step is pre-approved — proposes it to the
researcher before running it through the `ToolHarness`. Actions are research
runs on the objective, supporting and challenging searches for each open
hypothesis, Spearman correlation tests when a hypothesis names dataset columns,
dataset analysis, a chart per analysed dataset, weighing the evidence for a
hypothesis (`hypothesis_assess`), a drafted cited report, and rebuilding stale
reports.

**Collaborative sessions (default).** When the chosen action's checkpoint is
`ask` (or `ask_first_time` and not yet approved this session) the session
pauses as `awaiting_researcher` with a `proposal`: the action, its rationale,
its arguments, which of them are editable (for example the research query),
alternative actions, and blocked actions. The researcher responds with
`approve`, `edit` (only listed fields; text is re-screened by the guardrails),
`reject` (not offered again this session), `choose` (an alternative),
`continue` (re-plan, for example after adding guidance) or `stop`. Tasks only
the researcher can do — setting the objective, reviewing claims, confirming a
proposed hypothesis verdict — also pause the session instead of ending it.
Waiting time does not count against the minute budget, and a paused session
survives a server restart. Every response is stored on the session
(`researcher_decisions`) and in the activity log (`researcher_decision`).

**Researcher input.** Hypotheses, guidance and checkpoint policy are stored per
project (`researchos.collaboration`). Focus guidance is appended to research
queries; exclusions and instructions, together with the hypotheses, are given
to synthesis as researcher context (background, never citable), and answers
state the evidence for and against each relevant hypothesis. Researcher
information (prior results, constraints, known facts) is saved as typed notes
that retrieval can surface, labelled as researcher-provided. The system only
*proposes* a hypothesis verdict; only the researcher sets it. Input can be
given while a session is live (`.../sessions/{sid}/input`) or typed in chat:
`hypothesis: …`, `my hypothesis is …`, `focus on: …`, `exclude: …`,
`instruction: …`, `note: …`, `prior result: …`, `constraint: …`, `fact: …`.

Default checkpoints: research runs, hypothesis tests and report drafting ask
every time; rebuilding a stale report asks once per session; analyses, charts
and evidence weighing run automatically. Start a session with
`"autonomous": true` to skip checkpoints entirely; it then ends as
`waiting_human` at the first task that needs the researcher, as before.

Actions that are needed but cannot run are returned as `blocked` with a reason
code (`review_policy`, `no_evidence`, `budget_max_research_runs`, `low_yield`)
in the preview, on every step and on the session, so a recommended action is
never shown as executable when it is not. The preview is what would happen if a
session started now; it is separate from a stored session's status.

```bash
export RESEARCHOS_COORDINATOR_SELECTOR=laya            # laya (default) | rules
export RESEARCHOS_COORDINATOR_LAYA_MIN_CONFIDENCE=0.5  # below this, use rules
export RESEARCHOS_COORDINATOR_LAYA_TIMEOUT=30          # seconds per choice
```

Without the `laya` package, or on timeout, error or low confidence, the rule
choice is used and the reason is stored on the step. Sessions start `running`,
may pause as `awaiting_researcher` and resume any number of times, and end in
exactly one terminal status (`done`, `waiting_human`, `budget_exhausted`,
`stopped`, `failed`, `no_progress`, `interrupted`); each transition is
validated and recorded with its reason in `transitions`, and the latest
decision (candidates, blocked actions, report evaluation) is stored as
`decision`. Sessions stop on `done`, the step/minute/research-run budgets, two
consecutive failures, two steps with no state change, or a research run that
added no claims (`no_progress` / `low_yield`). `usage` reports the steps,
minutes and research runs actually used next to their limits, plus
`waiting_minutes` spent waiting for the researcher.

| Purpose | Route |
|---|---|
| Preview next step | `GET /api/projects/{id}/coordinator/next?selector=` |
| Start / list sessions | `POST` / `GET /api/projects/{id}/coordinator/sessions` (`autonomous`, budgets, `selector`) |
| Session detail / stop | `GET .../sessions/{sid}`, `POST .../sessions/{sid}/stop` |
| Answer a proposal | `POST .../sessions/{sid}/respond` (`decision`, `proposal_id`, `args`, `alternative_key`, `reason`, `guidance`) |
| Steer a live session | `POST .../sessions/{sid}/input` (`type`: guidance / hypothesis / note) |
| Hypotheses | `GET` / `POST /api/projects/{id}/hypotheses`, `GET` / `PATCH` / `DELETE .../hypotheses/{hid}` |
| Guidance | `GET` / `POST /api/projects/{id}/guidance`, `PATCH` / `DELETE .../guidance/{gid}` |
| Checkpoint policy | `GET` / `PUT /api/projects/{id}/checkpoints` |
| Researcher information | `POST /api/notes` with `kind` (`note`, `prior_result`, `constraint`, `known_fact`, `data_description`) |

### Model consumption

Model calls are **off by default**. Without `RESEARCHOS_MODEL_ENABLED=1`,
`create_app()` builds no model client and agents keep their deterministic
paths, so tests and offline runs do not make network calls.

Enable the gateway and pick a provider (install the model extra first:
`pip install -e ".[researchos,llm]"`; add `gemini` for the native SDK):

```bash
export RESEARCHOS_MODEL_ENABLED=1
export RESEARCHOS_MODEL_PROVIDER=gemini     # gemini (default) | gemini-native | groq | ollama | nvidia | openrouter | hf
export GEMINI_API_KEY=...                   # or GOOGLE_API_KEY
export RESEARCHOS_MODEL_ID=gemini-4-hydrogen
export RESEARCHOS_MODEL_REASONING_EFFORT=low  # none|minimal|low|medium|high|xhigh|default
export RESEARCHOS_MODEL_TIMEOUT_S=20
export RESEARCHOS_MODEL_MAX_TOKENS=8192
export RESEARCHOS_MAX_RETRIES=2
export RESEARCHOS_MODEL_TPM=8000            # optional: provider tokens-per-minute allowance
export RESEARCHOS_MODEL_FALLBACKS=groq      # optional failover (needs GROQ_API_KEY)
export RESEARCHOS_LLM_CLAIM_EXTRACTION=1
researchos-api
```

Gemini is the default provider and is available two ways:

- `gemini` calls Gemini's OpenAI-compatible endpoint
  (`https://generativelanguage.googleapis.com/v1beta/openai/`) through the
  `openai` client, so it needs only the `llm` extra.
- `gemini-native` uses Google's `google-genai` SDK (`pip install -e ".[gemini]"`)
  with native JSON-schema output, thinking levels, and streamed thought
  summaries shown as reasoning.

Both read `GEMINI_API_KEY` (falling back to `GOOGLE_API_KEY`), default to
`gemini-4-hydrogen` with `low` reasoning effort, and allow 8192 completion
tokens, because Gemini's thinking tokens count toward that limit. Set
`RESEARCHOS_MODEL_REASONING_EFFORT=default` to send no effort at all. Prompts
go to Google when a Gemini provider is selected.

`RESEARCHOS_MODEL_ID` defaults to the provider preset (`openai/gpt-oss-20b`
for Groq, `qwen3:8b` for Ollama, `meta/llama-3.3-70b-instruct` for NVIDIA, and
so on). `RESEARCHOS_MODEL_MAX_TOKENS` sets the maximum completion length
(default `2048`, or `8192` for Gemini). `RESEARCHOS_MODEL_BASE_URL`
and `RESEARCHOS_MODEL_API_KEY` are optional escape hatches for self-hosted or
proxied OpenAI-compatible endpoints. Only `src/researchos/gateway/` imports a
provider SDK; agents and skills receive a plain
`(prompt, system="") -> str` callable.

`RESEARCHOS_MODEL_FALLBACKS` is an opt-in, ordered list of `provider` or
`provider:model` entries. When a call still fails after its retries, the next
provider is tried with its own preset endpoint and API-key variable (for
example `OPENROUTER_API_KEY`); a stream fails over only before its first answer
text. Prompts are sized for the smallest context window in the chain. Usage
totals include fallback calls, and `/api/model/usage` lists them per model.

### How a chat turn works

Each chat message is routed before any work starts
(`researchos.orchestration.turn_router`):

| Route | When | What runs |
| --- | --- | --- |
| `conversation` | Follow-ups about the conversation ("explain point 2", "make that a table", "why?") | No retrieval or search; answers from the conversation plus the evidence earlier turns already used |
| `research` | Substantive questions | Project evidence (plus the session's working set); external search only when project memory has a gap or new literature is requested |
| `deep_research` | Broad or multi-part questions ("literature review of …") | A lead plans 2–4 subtasks, parallel analyst subagents work them, the lead synthesizes their findings |
| `clarify` | Uninterpretable turns ("explain that" with no conversation) | Asks a question instead of guessing |
| `coordinate` | "What should we do next?", "run the coordinator" | Previews or starts the project coordinator |

`conversation` and `deep_research` need a synthesis model; without one they
fall back to `research`. Rules route by default, with no model call before the
first token. `RESEARCHOS_TURN_ROUTER=model` (or `laya`) lets a model (or Laya)
choose among the allowed routes, falling back to the rule decision on timeout
(`RESEARCHOS_TURN_ROUTER_TIMEOUT`, default 8 s), error, invalid route or
confidence below 0.5.

**Context-window budgeting.** The prompt is sized from the model's real
context window: the window minus the reply reserve
(`RESEARCHOS_MODEL_MAX_TOKENS`), prompt scaffolding and a 3% margin. The window
comes from `RESEARCHOS_MODEL_CONTEXT_WINDOW` when set, otherwise from the known
window of the model ID (for example 131k for gpt-oss and Llama 3.3, 1M for
Gemini). Ollama defaults to 8k because it serves its configured `num_ctx`.
Without a model, `RESEARCHOS_CONTEXT_WINDOW` sizes the evidence path.
`RESEARCHOS_CONTEXT_MAX_INPUT_TOKENS` optionally caps the prompt for cost or
latency. When the provider's per-request limit is known — `RESEARCHOS_MODEL_TPM`,
or the tokens-per-minute allowance the gateway learns from the provider's first
rate-limit or 413 "request too large" error — the prompt is also sized so one
request (prompt plus reply) fits under it. The budget is split by route between
conversation, project memory, evidence and subagent findings, and any share a
section cannot use flows to the others; memory and findings are trimmed to
their shares.

**Evidence packing** (`researchos.orchestration.packing`) scores candidates by
retrieval score, relevance to the question and continuity (evidence this
conversation or a subagent already used), drops near-duplicates, picks with
maximal marginal relevance, and fits each item at the richest tier the budget
allows: full text, the most relevant passages, or a one-line summary. Sources
are grouped, the strongest material is placed at the start and end of the
prompt, and the run records what was included, condensed or dropped and why.

**Streaming.** When the gateway can stream, the answer streams as Markdown with
inline `[Node:id]` citations (SSE `delta` events), plus the provider's reasoning
summary when it sends one (`thinking` events). Citations to evidence that was
not supplied are removed and reported. Set `RESEARCHOS_STREAM_ANSWERS=0` to use
the structured JSON answer instead. A follow-up typed while an answer is
streaming is queued, and closing the stream (Stop) cancels the run.

A model outage is never fatal. A failed call degrades the answer to the
deterministic evidence bullets and sets `"status": "degraded"` on the run
(`success` stays `true`). An invalid API key also trips a circuit breaker after
the first 401, so ingestion does not retry a dead provider for every node.
Rate-limit responses are retried after the provider's own hint (for example
Groq's `try again in 18.4s`), capped at 30 s per attempt.

A prompt the provider rejects as too large (HTTP 413) is not retried
unchanged: the gateway records the stated limit, the workflow repacks the
evidence into a smaller budget and retries once, and the run carries a
`context_reduced` alert. Deep-research analysts do the same for their own
evidence packs. Once the tokens-per-minute allowance is known, the gateway
paces calls (including parallel analysts) to stay inside the rolling minute,
waiting at most 60 s per call, and trims the reply reserve when a prompt would
otherwise push one request over the limit.

Free provider tiers cap tokens per minute (Groq's free tier is 8k TPM).
Reading a batch of fresh abstracts can spend that entire window before the
answer is written, so set `RESEARCHOS_LLM_CLAIM_EXTRACTION=0` to keep abstract
claim extraction on the deterministic sentence splitter and reserve the model
call budget for synthesis and verification.

```python
from researchos.gateway import create_model_gateway

gateway = create_model_gateway()          # None when disabled
if gateway is not None:
    text = gateway.complete("Summarize this abstract...", system="Be terse.")
    data = gateway.complete_json("Return {\"claims\": [...]}")
```

Every call records prompt/completion/total tokens and latency (estimating at
4 characters per token when a provider omits usage). Inspect the running
process totals at `GET /api/model/usage`; `gateway.usage()` and
`gateway.usage_by_model()` expose the same counters in-process.

Failures are not hidden: the gateway raises `ModelCallError` after its bounded
retries, and the synthesizer reports `success=false` with an `llm_failure`
alert instead of returning a 200 that looks successful. `RESEARCHOS_MAX_RETRIES`
is capped at 10, and `temperature` overrides are validated against `0..2`.
The test suite clears model variables and ignores the project `.env`, so local
provider settings never leak into it.

### Literature search outcomes

Provider failures are no longer flattened into an empty result list. The
list-returning functions remain for compatibility, and the outcome-aware API
reports what actually happened:

```python
from researchos.skills.literature_search import LiteratureSearchSkill

skill = LiteratureSearchSkill()
outcome = skill.search_with_outcome("graph neural networks", provider="both")

outcome.status          # ok | empty | partial | error
outcome.results         # deduplicated list[PaperResult]
outcome.errors          # {"semantic_scholar": "HTTPError: 429 ..."}
outcome.to_dict()       # per-provider status, error type, cache/latency/transport
```

`provider="both"` queries arXiv, Semantic Scholar, and the keyless OpenAlex API;
pass `"arxiv"`, `"semantic_scholar"`, or `"openalex"` to narrow it. Each
per-provider entry reports `transport` (`mcp` or `http` for arXiv), so a run
can show that the MCP server actually served the query.

`RetrieverAgent` exposes the same payload as
`data["external_search"]` and mirrors the status in its metadata, so an
outage is visible in the API/SSE stream instead of looking like "no papers
found". It reports `skipped` when the graph already has enough context, and
`unknown` for injected custom skills that only implement `search()`. Provider
errors are never cached; successful and genuinely empty responses are.

The status is carried all the way out:

- `POST /api/search` returns `status` (`ok` / `empty` / `partial` / `error` /
  `unknown`), per-provider `providers` detail (error type, HTTP status, cache
  hit, latency), and an `errors` map, alongside the usual `results` / `total`.
- `POST /api/chat` and the `/api/stream` `done` event include the
  `external_search` payload, so a client can distinguish "no papers" from
  "provider down".
- A total provider failure marks the retriever step failed
  (`success=false`, error listing per-provider causes) and the router reports
  `success=false` with `metadata.partial` and `metadata.failed_agents`. A
  partial failure stays successful but is flagged `metadata.degraded`.
- The cache opens one SQLite connection per thread, so the API's worker-thread
  pipeline (`/api/stream`) no longer crashes the retriever.

### Evaluation

```bash
researchos-eval
# or: python -m researchos.eval --json --out benchmark-report.json
```

The harness compares:

1. **CtxFlow graph + four agents** (`ctxflow_graph`)
2. **Baseline A** — flat vector retrieval, single agent (`flat_rag`)
3. **Baseline B** — flat vector retrieval, four-agent pipeline
   (`flat_rag_multi_agent`)

Metrics: answer accuracy, supersession-defence rate, provenance accuracy,
and estimated prompt tokens per query. The flat baselines use a deterministic
hashed bag-of-words embedder so the benchmark runs offline; swap in a real
embedding model via `researchos.eval.baselines.HashingEmbedder`-compatible
objects when available.

### ResearchOS tests

```bash
pytest tests/test_agents.py tests/test_skills.py tests/test_api.py \
       tests/test_workspace_api.py tests/test_eval_harness.py \
       tests/test_model_gateway.py tests/test_literature_search_outcomes.py \
       tests/test_evidence_api.py
```
