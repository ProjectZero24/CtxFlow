# CtxFlow and ResearchOS: How the System Works Under the Hood

This guide explains the running code in plain language. It is for readers who
have not used this project before. It follows a question from the browser,
through the backend and its data, and back to the screen. It also explains how
papers and optional long-term memory enter the system.

> **In one sentence:** ResearchOS coordinates research tasks and the user
> workspace; CtxFlow stores and finds connected research evidence. An optional
> second CtxFlow store keeps durable context for future runs.

The design documents describe a broader product vision. This guide focuses on
the behavior implemented in the current code, and calls out optional paths
rather than presenting them as always enabled.

There is also an experimental Rust graph core with a PyO3 Python extension.
It is a parallel native implementation for benchmarking and parity work; the
main ResearchOS workflow currently uses the Python graph implementation.

## 1. Start with the mental model

Think of the system as a workshop with two kinds of shelves:

1. **The project evidence shelf** holds papers, claims, notes, and the links
   between them. It is a CtxFlow graph owned by a ResearchOS project.
2. **The durable memory shelf** holds optional, project-scoped context such as
   decisions or observations from events. It uses a separate `MemoryStore`.

When someone asks a question, ResearchOS looks at the project's evidence,
decides whether it needs new sources, selects a small amount of evidence that
fits the model's context limit, writes an answer, checks its citations, and
saves a record of the run.

The two shelves are deliberately not interchangeable:

- A memory item can help the system remember context, but **is not a
  citable paper or evidence source**.
- A graph node can support an answer when it represents evidence with source
  details. The system resolves citations back to that evidence.
- The workflow's temporary checkpoint is a third thing. It helps inspect a
  run in the current process; it is not the durable project store and does not
  guarantee recovery after a server restart.

## 2. The system at a glance

```mermaid
flowchart TD
    Browser["ResearchOS web app"] -->|GET /api/stream| API["FastAPI API"]
    API --> Route["Route the turn and create a run"]
    Route --> Workflow["Eight-stage research workflow"]
    Workflow --> ProjectGraph["Project evidence graph"]
    Workflow --> Search["Academic / web search, when needed"]
    Search --> Reader["Read source and extract claims"]
    Reader --> ProjectGraph
    Workflow -. optional .-> MemoryProvider["Durable memory context provider"]
    MemoryProvider --> MemoryStore["Separate project-scoped MemoryStore"]
    Workflow --> Pack["Select evidence within token budget"]
    Pack --> Model["Model gateway, if enabled"]
    Pack --> Fallback["Deterministic answer path"]
    Model --> Verify["Check citations and evidence"]
    Fallback --> Verify
    Verify --> Save["Save run and project changes"]
    Save --> API
    API -->|SSE progress and final result| Browser
```

The backend is organized as a **modular monolith**: these components are
separate Python modules with clear responsibilities, but they run in one
ResearchOS application rather than as a fleet of independent services.

The Rust/PyO3 graph is not another step in this request diagram today. It is an
optional native path that can be built and called directly from Python; the
ResearchOS app does not automatically switch to it.

## 3. What happens when a person asks a question

The React app opens a Server-Sent Events (SSE) connection to
`GET /api/stream`. SSE is a way for the server to send progress updates to the
browser while a request is still running. The app listens for stage updates,
task progress, streamed answer text, and a final `done` event. The main UI
client is in [`useWorkflow.ts`](../../frontend/src/hooks/useWorkflow.ts); the
server endpoint and run setup are in [`server.py`](../../src/researchos/api/server.py).

### Step 1: Identify the project and conversation

The API receives the question with a `project_id` and `session_id`. It checks
that the project ID has an allowed format, loads recent conversation history
for that project and session, and asks the turn router what kind of turn this
is.

The router can identify a clarification or a coordination instruction that
can be answered directly. Other turns are sent through the research workflow.
The workflow supports conversation follow-ups, ordinary research, and deeper
research. A follow-up can reuse evidence from the existing conversation rather
than starting a new search.

**Why the project ID matters:** it selects the project's graph and keeps one
project's research separate from another's.

### Step 2: Create a run record

Before doing research, the server creates a unique `run_id` and stores a
record with the question and a `running` status. This gives the run a stable
identity for progress events, history, and later inspection.

The server then creates the workflow with the active project's graph and the
available search, reading, model, and optional memory components. Conversation
history, the token limit, the chosen route, and previous memory IDs are passed
as run inputs.

### Step 3: Plan

The first workflow stage checks the question with the guardrails. A blocked
question stops here with a visible status; it is not silently treated as a
successful research answer.

For an allowed question, the planner classifies its intent and creates a
bounded list of research subtasks. It decides whether external search is
useful:

- A question about existing project evidence can often be answered without a
  new external search.
- A request for new literature, a deep-research turn, or an evidence gap can
  trigger external search.
- External search can also be disabled or unavailable; the run records that
  outcome rather than pretending that a successful empty search occurred.

### Step 4: Retrieve evidence

The retriever first searches the active project's CtxFlow graph. This is the
project's existing set of papers, claims, notes, and their relationships.

When the plan says new sources are needed, bounded research tasks can call
registered providers such as academic search or web search. The executor
records each task's provider, status, result count, and timing. A source may be
found but still not provide usable evidence; for example, a web result that
only has a snippet is not treated as full-text evidence.

For arXiv, the application can use an MCP server when it is available and
fall back to the regular HTTP API if that transport fails. Provider errors,
partial results, and successful searches with no matches are different
outcomes.

### Step 5: Read new sources and add evidence

If retrieval produced new readable sources, the reader parses their text and
extracts candidate claims. Depending on the source path, extraction can use a
model or a deterministic heuristic fallback.

The paper/document ingestion routes create a source node and connect extracted
claims to their source. Claim identity checks help avoid repeated data:

- An exact normalized match reuses the existing claim and adds extraction
  provenance and source links.
- A likely near-duplicate is flagged for review rather than automatically
  merged. Similar wording alone is not proof that two claims mean the same
  thing.
- Contradiction and supersession checks can mark an older claim as outdated or
  contested and link it to newer evidence.

The graph is saved after new sources are ingested, so evidence is not lost just
because a later answer-writing step fails. Extracted claims are not
automatically verified facts; their origin and review state matter.

### Step 6: Load optional durable memory

This stage has two jobs that share a workflow label:

1. Ensure newly ingested project-graph evidence has been saved.
2. If durable memory is enabled and a store is available, retrieve a small
   amount of relevant background context.

Durable memory is **off by default**. When enabled, retrieval is scoped to the
active `project_id`, receives the question and task hints, and is constrained
by a share of the run's token budget. The provider may use the default greedy
selector or the optional Laya selector. IDs from a previous turn may be supplied
as a continuity hint.

If memory retrieval fails, the workflow reports a degraded-memory alert and
continues without that context. Memory content is labeled as background in the
answer prompt; it cannot be cited as source evidence.

### Step 7: Pack evidence into the context window

The workflow now has candidates from graph retrieval, newly ingested sources,
the current conversation, and—in deep research—analyst subtask findings.
It chooses which evidence can fit in the model's allowed context.

The packer excludes superseded claims and rejected claims, honors any sources
flagged for removal during verification, and divides the available tokens
between conversation history, optional memory, findings, and evidence. It
reports what was included, what was left out, and token usage.

This is important because a model cannot use an unlimited amount of text. The
system aims to pass a relevant, bounded set instead of dumping the entire
project into a prompt.

### Step 8: Write an answer

If a model gateway is enabled and usable, the workflow asks it to synthesize an
answer from the selected context. The prompt separates source evidence from
conversation, researcher guidance, and memory background. The allowed citation
IDs are explicitly supplied.

Model calls are **off by default**. If no model is enabled, or if a model call
fails or returns invalid output, the workflow can use its deterministic
evidence-based path. The result is marked with its model status and any
degraded-state alerts; a fallback is not represented as a successful model
response.

### Step 9: Verify citations and evidence

The verifier checks the generated answer against the packed evidence and
validates the citation IDs. It resolves citations to graph nodes and source
details, and reports concerns such as invalid or superseded citations.

If a citation can be removed to address a warning, the workflow can exclude
that evidence and retry the pack-and-answer steps **at most once**. This is a
bounded repair, not an endless loop. The final result includes a verdict,
citations, validations, and alerts.

### Step 10: Save and return the result

The workflow saves the final project graph if needed. The server stores the
completed run with its status, answer, citations, alerts, source/provider
outcomes, token/context usage, selected memory metadata, and errors.

The server streams stage events during execution, then sends a final `done`
event. The browser uses that event to finish the assistant message, show
citations and warnings, refresh run history, and focus the relevant evidence in
the interface.

If saving the final answer fails, the run is marked degraded or failed and the
error is surfaced. A generated answer that could not be saved is not silently
reported as a fully successful persisted run.

## 4. The eight workflow stages

The main workflow stages are implemented in
[`workflow.py`](../../src/researchos/orchestration/workflow.py) and share the
typed state defined in [`state.py`](../../src/researchos/orchestration/state.py).

| Stage | Plain-language purpose | Typical result |
|---|---|---|
| `plan` | Check the question, classify it, and plan bounded work | Intent, route, subtasks, or a guardrail block |
| `retrieve` | Search the project graph and, when warranted, external providers | Existing evidence, new sources, provider outcomes |
| `read` | Parse new sources and extract claims | Source-linked graph nodes, or a visible skipped/degraded state |
| `memory` | Save new graph evidence and retrieve optional durable context | Saved graph plus selected background memories, if enabled |
| `pack` | Choose evidence that fits the prompt budget | Selected node IDs and token accounting |
| `synthesize` | Compose an answer from the selected context | Answer, structured output, or deterministic fallback |
| `verify` | Check citations and evidence support | Verdict, validations, alerts, and possibly one repair |
| `persist` | Save the final graph/run state | A run record that can be inspected later |

When LangGraph is installed, it runs these stages as an explicit state graph.
The default graph has a conditional `verify -> pack` edge for the one permitted
repair. If LangGraph is unavailable, or
`RESEARCHOS_ORCHESTRATOR=sequential` is set, the same stage methods run in a
plain sequential loop. Both paths are intended to return the same result
shape.

The current LangGraph checkpointer is in-process memory. It is useful for
inspection while the server is running, but it does not promise that an
interrupted workflow can resume after a process restart.

## 5. How papers become graph evidence

Papers can enter through several paths, including academic search followed by
the reader, paper ingestion, and document upload. The exact
parser depends on the source type and ingestion route.

A simplified paper-ingestion path looks like this:

```text
Paper metadata + abstract or document text
        |
        +--> identify project and check for an existing source
        |
        +--> create/reuse a paper node
        |
        +--> parse text and propose claim nodes
        |
        +--> connect claims to their source and record extraction details
        |
        +--> detect exact repeats, possible near-duplicates,
        |    contradictions, or supersession
        |
        +--> save the project's graph
```

The paper reader lives in
[`paper_reader.py`](../../src/researchos/skills/paper_reader.py). The shared
claim-identity logic is in
[`claim_identity.py`](../../src/researchos/claim_identity.py), and the upload and
paper-ingestion endpoints are in
[`papers.py`](../../src/researchos/api/routes/papers.py).

Source text used to display a paper and locate claims is stored separately from
the graph. This lets the graph represent relationships and concise claims
without treating it as a storage container for every full document.

## 6. What a CtxFlow graph is

CtxFlow is the reusable graph-memory library in
[`src/ctxflow/`](../../src/ctxflow). Its main parts are:

- **Node:** one piece of information, such as a paper, claim, observation, or
  decision.
- **Edge:** a typed relationship between two nodes, such as `derived_from`,
  `related_to`, `contradicts`, or `supersedes`.
- **ContextGraph:** the in-memory graph and lookup/traversal operations.
- **QueryEngine:** ranks nodes for a question.
- **Governance:** applies graph constraints such as degree caps.
- **Pruner:** optional maintenance for stale or oversized graph content.

The graph implementation uses a directed multigraph: an edge has a source and
target, and more than one relationship type can connect the same pair of
nodes. A tag index supports candidate lookup. The query engine scores eligible
nodes using query-tag overlap, recency, and—when an anchor node is provided—
graph proximity. Superseded nodes are excluded by default.

These are different operations:

- **ResearchOS retrieval** is the broader workflow that can combine graph
  results, external sources, conversation context, and optional durable memory.
- **A direct CtxFlow query** searches the graph itself and returns ranked
  nodes. It does not by itself run the full eight-stage research workflow.

## 7. Rust and PyO3: the experimental native graph path

The repository also contains a Rust implementation of graph operations. **PyO3**
is the bridge that lets Python import compiled Rust code as a native extension.
The build tool, Maturin, turns the Rust binding crate into an installable Python
package named `ctxflow-rust`, imported in Python as `ctxflow_rust`.

The pieces fit together like this:

```text
Python caller
  -> import ctxflow_rust
  -> ctxflow_rust.Graph (PyO3 wrapper)
  -> ctxflow-core::Graph (Rust graph implementation)
```

### What is in Rust

[`ctxflow-core`](../../rust/ctxflow-core) is the Rust graph library. Its graph is
designed around compact node and edge storage, four relationship layers
(temporal, provenance, causal, and entity), time-validity fields, bounded
traversals, and graph governance. The core also contains a separate
`MemoryEngine`: a single-writer actor that can batch graph changes, write a
write-ahead log (WAL), and publish read-only snapshots.

### What Python can call

The PyO3 wrapper crate is
[`ctxflow-python`](../../rust/ctxflow-python). It currently exposes a
`ctxflow_rust.Graph` with a deliberately smaller interface:

- Add/remove nodes and edges, or load a batch of nodes and edges.
- Run bounded breadth-first search (BFS) and provenance tracing.
- Compact the graph and inspect node count, edge count, and the core's heap
  estimate.

For example:

```python
import ctxflow_rust

graph = ctxflow_rust.Graph()
graph.add_node("paper-1", node_type="paper")
graph.add_node("claim-1", node_type="claim")
graph.add_edge("claim-1", "paper-1", "derived_from")
print(graph.bfs_distances("claim-1", max_depth=2))
```

`add_edge` returns `False` when either endpoint is missing. The native graph
stores graph structure and limited node metadata; it does **not** store the
Python graph's full text, tags, summaries, or embeddings. Consequently, it
cannot currently replace the full Python `ContextGraph` for ResearchOS
retrieval, which depends on those richer records.

### How to build and check it on Windows

The binding is a separate optional package. Installing the normal project does
not require Rust or build the extension:

```powershell
python -m pip install maturin
python -m pip install .\rust\ctxflow-python
```

Then Python can import `ctxflow_rust`. The Rust workspace tests and optional
Python parity test can be run with:

```powershell
cargo test --manifest-path .\rust\Cargo.toml
python -m pytest tests\test_rust_bindings.py -q
```

The parity test skips when the optional extension is not installed. The
benchmark utilities
[`bench_graph_backends.py`](../../scripts/bench_graph_backends.py) and
[`bench_graph_parity.py`](../../scripts/bench_graph_parity.py) compare the native
subset against the Python graph. The report
[`RUST_BINDING_BENCHMARK.md`](../benchmarks/RUST_BINDING_BENCHMARK.md) describes the
workload and its measurement caveats.

### Important boundary: this is not the active ResearchOS backend

The main workflow calls the Python `CtxFlow` facade, whose
[`ContextGraph`](../../src/ctxflow/graph.py) is backed by NetworkX. There is no
automatic runtime switch from that graph to `ctxflow_rust.Graph`. The
PyO3 wrapper also does not currently expose the Rust `MemoryEngine` actor or
its WAL configuration. To use the binding today, a Python caller must install
the separate package and explicitly create and operate on `ctxflow_rust.Graph`.

That means the Rust code is an **experimental native alternative and
benchmark/parity target**, not a hidden performance layer underneath the
ResearchOS request path. Replacing the Python graph would require adding the
missing data model and query capabilities, integrating persistence and
lifecycle behavior, and validating application-level parity first.

## 8. The separate durable-memory ingestion path

The optional `ctxflow.memory` package provides a second storage interface for
event-based memory. It is separate from the ResearchOS paper-to-graph path.
Applications that use it send an `Event` to `EventIngestor`; this is not the
same thing as automatically saving every chat turn.

The event pipeline in
[`ingestion.py`](../../src/ctxflow/memory/ingestion.py) works like this:

1. Build a stable event hash so a repeated event can be recognized.
2. Extract atomic memories from the event, or preserve the raw event if
   extraction is unavailable or fails.
3. Classify each memory and create an embedding for retrieval.
4. Count tokens and calculate an importance score.
5. Search for similar memories of the same type; create a `duplicate_of` link
   when a canonical match is found.
6. Add deterministic ordering/provenance links, then persist the memories and
   core links.
7. Optionally propose additional semantic links after the core records have
   committed. If this optional enrichment fails, the committed event remains
   available and the failure is reported.

`MemoryStore` is the shared storage contract. The repository has an in-memory
implementation for deterministic/local use and a PostgreSQL/pgvector
implementation for durable storage. The store records project scope,
versions, validity, embeddings, relations, and provenance. The ResearchOS
adapter that retrieves this store for a run is in
[`context.py`](../../src/researchos/memory/context.py).

## 9. Where information is stored

| Information | Owner | Typical storage |
|---|---|---|
| Project metadata, project graph, runs, and conversation history | `ResearchWorkspace` | Under `RESEARCHOS_DATA_DIR` (default `.researchos_data`); project graphs can use JSON or the configured PostgreSQL graph backend |
| Original source text and document representations | Source/document services | Project-scoped source-text storage beside the workspace data |
| Optional durable memories, versions, vectors, edges, and provenance | CtxFlow `MemoryStore` | In memory for local/test usage or PostgreSQL/pgvector when configured |
| Workflow checkpoint snapshot | LangGraph checkpointer | In-process memory by default; not a durable recovery store |
| Dataset, chart, and report artifacts | ResearchOS workstation | Project/workspace data storage |

The workspace graph and the optional memory database are distinct authorities.
For example, the project graph may be configured to use PostgreSQL while run
records and project metadata continue to use the workspace data directory.
The exact deployment configuration determines the backend.

Project graph/run persistence is managed in
[`persistence.py`](../../src/researchos/persistence.py). Application startup,
component wiring, and storage selection are handled in
[`server.py`](../../src/researchos/api/server.py).

## 10. How the browser sees progress

The frontend creates an `EventSource` for `/api/stream` and reacts to named
events. Workflow stages report statuses such as `started`, `completed`,
`skipped`, `degraded`, `blocked`, and `failed`. Research tasks and streamed
answer text have their own progress events.

The UI can therefore show not only an answer, but also:

- Which stage is active.
- Whether a search task completed, returned nothing, or failed.
- Which sources and citations were used.
- Whether context or memory was selected and how much budget it used.
- Warnings, verification verdict, and degraded components.

Closing the browser connection signals cancellation to the active workflow.
This live progress path is implemented by
[`useWorkflow.ts`](../../frontend/src/hooks/useWorkflow.ts) and the `/api/stream`
endpoint in [`server.py`](../../src/researchos/api/server.py).

There is also a `POST /api/chat` route for a compatibility/agent-router path.
It is not the same request path used by the React workflow hook.

## 11. Optional behavior and fallback behavior

The system has useful paths that are conditional. These settings are described
here so a new reader does not mistake an optional integration for a required
step:

| Capability | Default behavior | If unavailable or disabled |
|---|---|---|
| Model generation | Off unless model configuration enables it | Deterministic evidence-based answer path; status/alerts identify fallback |
| Durable memory retrieval | Off unless enabled and a store is available | Continue without memory; report a memory alert if an enabled lookup fails |
| Laya memory selection | Not used unless `LAYA_CONTEXT_SELECTION` is enabled | Use the default greedy selector |
| External search | Used when the plan needs fresh sources or finds a knowledge gap | Skip with a reason, or report a provider error/partial result |
| arXiv MCP | Used when configured and available | Fall back to the HTTP API |
| Workflow engine | LangGraph when installed and not explicitly set to sequential | Use the sequential engine |
| Deep-research analyst subagents | Used only for a deep-research route with multiple subtasks and a capable model | Answer without the parallel analyst step |

An empty result, a skipped step, a partial provider response, and an error are
not equivalent. The workflow records these differences so the UI and run
history can explain what happened.

## 12. Where to look in the code

| If you want to understand… | Start here |
|---|---|
| App startup and dependency wiring | [`server.py`](../../src/researchos/api/server.py) |
| Main eight-stage workflow | [`workflow.py`](../../src/researchos/orchestration/workflow.py) |
| Data carried from one stage to the next | [`state.py`](../../src/researchos/orchestration/state.py) |
| Project graph, run, and conversation persistence | [`persistence.py`](../../src/researchos/persistence.py) |
| Paper/document ingestion endpoints | [`papers.py`](../../src/researchos/api/routes/papers.py) |
| Parsing and claim extraction | [`paper_reader.py`](../../src/researchos/skills/paper_reader.py) |
| Claim identity and repeat handling | [`claim_identity.py`](../../src/researchos/claim_identity.py) |
| CtxFlow public interface | [`__init__.py`](../../src/ctxflow/__init__.py) |
| Graph data structure | [`graph.py`](../../src/ctxflow/graph.py) |
| Direct graph query scoring | [`query.py`](../../src/ctxflow/query.py) |
| Rust graph core | [`ctxflow-core`](../../rust/ctxflow-core) |
| PyO3 wrapper crate and Python package | [`ctxflow-python`](../../rust/ctxflow-python) |
| Rust/Python parity test | [`test_rust_bindings.py`](../../tests/test_rust_bindings.py) |
| Rust backend benchmark | [`RUST_BINDING_BENCHMARK.md`](../benchmarks/RUST_BINDING_BENCHMARK.md) |
| Durable memory event ingestion | [`ingestion.py`](../../src/ctxflow/memory/ingestion.py) |
| Durable memory storage contract | [`store.py`](../../src/ctxflow/memory/store.py) |
| ResearchOS memory-to-context adapter | [`context.py`](../../src/researchos/memory/context.py) |
| Browser workflow and event handling | [`useWorkflow.ts`](../../frontend/src/hooks/useWorkflow.ts) |
| Current implementation plan and known boundaries | [`Executionplan.md`](../architecture/Executionplan.md) |

## 13. Small glossary

- **Project/workspace:** A user's isolated research area, selected by
  `project_id`.
- **Run:** One attempt to answer a question, identified by `run_id`.
- **Session:** A conversation thread within a project, identified by
  `session_id`.
- **Node:** A piece of graph information, such as a paper or claim.
- **Edge:** A named relationship between graph nodes.
- **Evidence:** A source-backed item that can support an answer and citation.
- **Memory:** Background context stored through the optional `MemoryStore`;
  not automatically citable evidence.
- **Token budget:** A limit on how much text can be sent to a model.
- **SSE:** A streaming connection that lets the server send progress events to
  the browser.
- **Degraded run:** A run that returned some output but had a visible problem,
  such as a provider or optional-memory failure.
- **PyO3:** The Rust library used to expose Rust code as a Python-importable
  native extension.
- **Native extension:** Compiled code that Python imports as a module; here,
  the optional `ctxflow_rust` package.

## 14. The end-to-end flow in one line

```text
Browser question
  -> project/session routing
  -> run record
  -> plan
  -> project retrieval + conditional external search
  -> read and link new evidence
  -> save graph + optional durable-memory retrieval
  -> token-budgeted evidence packing
  -> model answer or deterministic fallback
  -> citation/evidence verification and one bounded repair
  -> persist run
  -> stream result, sources, citations, and status to the browser
```
