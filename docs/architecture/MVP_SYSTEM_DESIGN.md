# ResearchOS MVP System Design

- **Status:** MVP design aligned to the current repository and its staged plan.
- **Product vision:** [`read.md`](../product/read.md)
- **Implementation sequencing and verified status:** [`Executionplan.md`](Executionplan.md)
- **Related long-form blueprint:** [`Systemdesign.md`](Systemdesign.md)
- **Repository and operator guide:** [`../../README.md`](../../README.md)

This document defines the first complete ResearchOS workspace: a persistent,
project-scoped environment for finding and reading research, retaining
traceable knowledge, analyzing datasets, and producing reproducible reports.
It is a system design, not a claim that every described capability has already
passed its execution-plan gate.

The MVP is complete when the P0-P8 gates in `Executionplan.md` are satisfied
and a researcher can complete the end-to-end workspace journey described
below. The design is intentionally delivered in dependency order; it does not
require implementing every subsystem in one release.

## 1. Product definition

ResearchOS is a research workspace, not a chatbot with a collection of tools.
Each project brings its objective, sources, evidence, datasets, analyses,
artifacts, and activity history together. Users can inspect the basis of an
answer or report and return to the exact source, dataset version, or run that
produced it.

The user-facing loop is:

```text
Create workspace
    -> define an objective or research question
    -> discover and add sources
    -> read and organize source material
    -> extract and review claims and evidence
    -> ask questions and synthesize with citations
    -> add datasets and run validated analyses
    -> create charts and reports from saved evidence/results
    -> inspect, revise, export, and revisit the project
```

The governing separation is:

> ResearchOS coordinates the workspace and workflow. CtxFlow manages
> project-scoped memory and context. Laya may make bounded structured
> decisions. System 2 reasons over selected context. Deterministic tools execute
> validated operations.

The workspace is the primary user experience and project boundary. Chat is one
way to operate on a workspace; it is not the workspace's durable source of
truth.

## 2. Scope and completion

### 2.1 Included in the complete MVP

- Independent project workspaces with project-scoped retrieval and storage.
- Research objectives, literature sources, source versions, and document
  representations.
- Search and retrieval across project knowledge and configured external
  providers, with explicit provider outcomes.
- Source-linked claims and evidence with review state, provenance, and
  citation validation.
- Optional durable CtxFlow memory, with project scope, provenance, versions,
  budgeted retrieval, and an explicit distinction from citable evidence.
- Bounded research workflows with visible stage status, alerts, run history,
  citations, and trace information.
- Versioned datasets and a fixed, validated analytics and visualization
  catalog; models request computations but do not execute arbitrary code.
- Structured report specifications, citation resolution, generated artifacts,
  version history, and stale-input detection/rebuild.
- Workspace isolation, backup/export expectations, observable degraded
  behavior, and an offline/demo path.

### 2.2 Explicitly not required for MVP completion

- Microservices, Kubernetes, Redis, a separate graph database, or a new
  persistence authority without a measured requirement.
- Durable workflow resume after process restart. The current LangGraph
  `MemorySaver` is process-local; run history is not a durable checkpoint.
- Autonomous agents with unrestricted tools, filesystem access, or code
  execution.
- Cross-workspace retrieval by default. Any future sharing must be explicit,
  permissioned, and auditable.
- A production-grade multi-tenant hosted SaaS control plane unless a separate
  product requirement defines it.
- Every parser, provider, export format, or model named in the vision document.
  Integrations are added behind the relevant execution-plan gate.

The MVP supports a single-user/local or self-hosted deployment with multiple
isolated project workspaces. Collaboration and hosted multi-tenant identity
remain separate decisions; project scoping is required either way.

## 3. User experience and workspace information architecture

### 3.1 Application shell

The application has a global shell and a project workspace:

```text
ResearchOS
├── Workspace list / project switcher
├── Current project
│   ├── Overview
│   ├── Sources
│   ├── Knowledge and evidence
│   ├── Research chat and runs
│   ├── Data and analysis
│   ├── Reports and artifacts
│   └── Project activity / trace
└── Global settings and provider status
```

The navigation is stable, but a view may show an empty state or a clear
capability-unavailable state until its execution-plan phase is complete. Do not
present an unimplemented feature as if it were operational.

On screen the shell is a workstation, not a chat page: a compact top bar
(project switcher, command search, running-task indicator, status, theme), a
resizable project explorer grouped by research lifecycle, tabbed views in the
centre, and a resizable Inspector that shows the provenance of whatever citation,
claim or graph node is selected. A command palette (`Ctrl+K`) reaches every view
and common action. The visual system is calm and neutral (light and dark themes,
one muted sage accent, no gradients or glow), defined as tokens in
`frontend/src/styles/tokens.css`.

### 3.2 Workspace views

| View | User purpose | Core content |
|---|---|---|
| Overview | Understand project state and continue work | Objective, recent runs, source counts, pending reviews, datasets, recent artifacts, degraded-service notices |
| Coordinator | Let the system advance the project within budgets | Next-step preview, selector/fallback reason, budgets, step log, human checkpoints, session history |
| Sources | Find and manage the literature | Search/import, source identity and version, access level, processing status, metadata, source text and page/section locations |
| Knowledge and evidence | Inspect what the project currently knows | Claims, supporting/contradicting evidence, provenance, review status, graph relationships, supersession |
| Research chat and runs | Ask a project-scoped question or run a bounded workflow | Streaming progress, answer, citations, alerts, selected context metadata, saved run history |
| Data and analysis | Reproduce computation | Immutable dataset versions, schema/profile, validated transforms, named analyses, parameters, warnings, results, charts |
| Reports and artifacts | Create and maintain deliverables | Structured report specs, citations, tables/figures, build status, downloads, source versions, staleness and rebuild actions |
| Activity and trace | Explain how a result was produced | Run stages/events, provider outcomes, source trace, model/selector metadata, errors and relevant artifact lineage |

### 3.3 Workspace interaction rules

- Every project-facing action is performed in an explicit active workspace.
- The project identifier is carried through API requests, workflow state,
  memory retrieval, data access, artifact generation, and persistence.
- Empty, unavailable, partial, degraded, and failed states are different UI
  states. A provider returning no results is not the same as a provider error.
- The UI displays the answer and its source trace together; citations open the
  corresponding source/evidence location when available.
- A source, claim, dataset version, analysis, chart, artifact, or run has a
  stable identifier and a detail view or trace path.
- Operations that change durable research state are reviewable. AI output is
  a proposal until deterministic validation and the required user action
  accept it.
- Cross-project search is off by default and cannot be inferred from similar
  project names or a shared user account.

## 4. System context and architecture

### 4.1 Logical architecture

Deploy as a modular monolith with the existing FastAPI application and
workspace boundaries. Modules communicate through typed Python interfaces;
they are not separate network services in the MVP.

```mermaid
flowchart TB
    UI["Workspace UI"] --> API["FastAPI API"]
    CLIENT["MCP / API clients"] --> API
    API --> APP["Application services"]
    APP --> RUN["Research workflow"]
    APP --> WS["ResearchWorkspace / project services"]
    RUN --> SKILLS["Allowlisted skills and ToolHarness"]
    RUN --> CTX["Optional CtxFlow ContextProvider"]
    RUN --> GW["Model gateway"]
    SKILLS --> ACQ["Search, source and document adapters"]
    SKILLS --> DATA["Workstation: datasets, analytics, charts, reports"]
    WS --> PG["Project graph / workspace persistence"]
    CTX --> MS["MemoryStore: optional durable project memory"]
    DATA --> FILES["Project-scoped dataset and artifact storage"]
    SKILLS --> EXT["Academic, web and MCP providers"]
    GW --> MODELS["Configured model provider"]
```

### 4.2 Component responsibilities and ownership

| Component | Owns | Does not own |
|---|---|---|
| Workspace UI | Navigation, forms, progress, inspection, user review and downloads | Authoritative project state or workflow recovery |
| FastAPI routes | Request validation, project identifiers, API/SSE contracts, error reporting | Research rules, model prompts, or direct provider-specific logic |
| Application services | Use-case coordination and authorization/scope checks | A second copy of graph, memory, or dataset truth |
| Research workflow | Bounded run state, stage transitions, alerts, skill dependencies and result construction | Durable memory records or arbitrary model-directed execution |
| Skills and ToolHarness | Typed provider and workstation operations, bounded task DAG execution | Database-wide access, arbitrary Python, or unvalidated file operations |
| ResearchWorkspace | Project-facing graph, runs, conversations/history, and workspace metadata through existing adapters | CtxFlow memory-store lifecycle |
| CtxFlow MemoryStore | Durable memory records, scope, validity, versions, provenance, and retrieval | Citable source evidence unless that memory independently points to a source |
| ContextProvider | Candidate retrieval, selector choice, token accounting, and context records | Memory writes, source verification, or evidence authorship |
| Laya adapter | Optional structured selection/relevance/validity decisions behind a flag | General agent coordination, free-form synthesis, or state mutation |
| System 2 gateway | Bounded generation/reasoning calls, provider abstraction, usage, timeouts and errors | Source discovery truth or deterministic calculations |
| Workstation engines | Source registry, immutable datasets, fixed analytics, charts, document builds | Model-supplied executable code |
| Project storage adapters | Persistence and file access for their owning domain | Implicit cross-project access |

### 4.3 Two memory-like stores are intentionally separate

The system has distinct sources of truth:

1. **Research workspace state** is the durable project experience: project
   graph, sources, runs, conversations, datasets, analyses, charts, and
   artifacts. Use the existing `ResearchWorkspace`, graph backend, and
   workstation persistence paths.
2. **CtxFlow memory** is optional durable context: memory records, versions,
   provenance, validity, relations, and retrieval. ResearchOS consumes it
   through the `MemoryStore`/`ContextProvider` interfaces.
3. **Workflow checkpoint state** is separate from both. The current
   `MemorySaver` is process-local and is not a restart/recovery mechanism.

Do not silently migrate all project state into PostgreSQL or treat the
PostgreSQL memory store as the whole workspace. Any consolidation of persistence
requires a separate decision and migration plan.

## 5. Workspace domain and data contracts

### 5.1 Core objects

| Object | Identity and scope | Important content and invariants |
|---|---|---|
| Project / workspace | Stable `project_id` | Objective, project metadata, configuration, creation/update timestamps. All project data is scoped to it. |
| Source | Stable project source ID plus canonical identity | DOI/arXiv/URL/provider identifiers, title/authors, access level, license note, retrieval time, stable citation key. |
| Source version | Immutable version ID and content hash | Original file/reference, retrieval timestamp, parser/extractor version, processing status, source location map. |
| Document representation | Version-scoped | Extracted text, page/section locations, structured sections and chunks; incomplete extraction is marked partial, not silently treated as full-text. |
| Claim | Stable project claim ID and version/status | Claim text/type, author-reported vs system-inferred origin, review/verification status, provenance links and relations. |
| Evidence | Stable evidence ID | Exact source span or dataset result, source/version, page/section or row/result location, relation to a claim, verification state. |
| Memory | CtxFlow memory ID and project scope | Content, type, validity, confidence/importance, source events/artifacts, provenance and version history. Memory alone cannot satisfy a citation. |
| Dataset | Stable dataset identity with immutable versions | File hash, schema, source, lineage, access limits and the exact version used by each analysis. |
| Analysis | Deterministic ID from dataset version + operation + validated parameters | Result values, warnings, library versions, input lineage, status and reproducibility metadata. |
| Chart | Stable chart ID/version | Validated chart spec, dataset/analysis versions, exact plotted data, generated image and metadata. |
| Artifact | Stable artifact ID with build versions | Structured document spec, resolved source/claim/analysis IDs, template/engine version, output files, status and stale-input report. |
| Research run | Unique `run_id`, project-scoped | Query/task, stages/events, provider outcomes, answer, citation IDs, memory metadata, alerts, model/selector metadata and timestamps. |

### 5.2 Provenance and citation policy

- Every acquired source records a stable identity, retrieval timestamp,
  content/version hash where applicable, access level, and the adapter or
  extraction process that produced its representation.
- Every citation resolves to a source or evidence record available to that
  project. A citation also resolves to the source version used by the run or
  artifact, not merely the newest version.
- Claims extracted by a model remain proposals with an origin and review state;
  extraction is not independent verification.
- Memory can provide background continuity, but memory IDs are never emitted
  as source citations. If a memory points to a source, cite the source/evidence
  record itself.
- Analysis values and chart data come from deterministic engines and stored
  dataset versions, never from model-authored numeric prose.
- Report builds fail explicitly for unresolved citation IDs or invalid
  structured references.

### 5.3 Project isolation

- Every read and write is scoped by `project_id` at the service/store boundary,
  not only by frontend filters.
- Resource IDs are validated against the active project before retrieval,
  mutation, citation resolution, rebuild, or download.
- Cross-project retrieval is denied unless a future explicit sharing policy
  authorizes it and the request records that policy.
- Tests use distinct sentinel content in at least two projects and assert no
  cross-project result through API, streaming runs, memory, datasets, and
  artifacts.

## 6. Main workflows

### 6.1 Research question to grounded response

Every chat turn is first routed (`researchos.orchestration.turn_router`):
conversation follow-ups skip retrieval and reuse the evidence earlier turns
used; clarifying and project-coordination turns are answered without the
workflow; broad questions run deep research with parallel analyst subagents.
The prompt is sized from the model's context window and packed by relevance
(see the README section "How a chat turn works"). The common research workflow
is:

```text
plan -> retrieve -> read -> memory -> pack -> synthesize -> verify -> persist
```

1. Validate the query, active `project_id`, optional session, and budget.
   Create a unique `run_id`.
2. Build a deterministic bounded task plan. Execute only allowlisted skills;
   never treat model output as executable instructions.
3. Retrieve project graph material and configured external sources. Preserve
   per-provider `ok`, `empty`, `partial`, `error`, `skipped`, or `unknown`
   outcomes and source identifiers.
4. Read available source material and produce source-bearing evidence. Clearly
   distinguish metadata-only, abstract, partial, and full-text access.
5. If memory is enabled and a store is configured, retrieve project-scoped
   memory within its allocated token budget. Record selector, IDs, usage, and
   degraded status. Keep memory non-citable.
6. Pack source evidence and optional memory as distinct context classes. Reserve
   output tokens and enforce the total configured budget. The budget is the
   smaller of the model's context window and the provider's per-request limit
   (its tokens-per-minute allowance on rate-limited tiers, configured or
   learned from the provider's errors); memory and subagent findings are
   trimmed to their allocated shares.
7. Generate a structured response through System 2 or the deterministic
   evidence path. If the provider rejects the prompt as too large, repack the
   evidence into a smaller budget and retry once, recording a
   `context_reduced` alert; if that also fails, use the deterministic path and
   mark the run degraded.
8. Verify every citation against the supplied evidence. Permit at most the
   documented bounded repair path; never loop indefinitely.
9. Persist the final run and trace. Return consistent result and SSE event
   semantics for LangGraph and sequential engines.

The user can inspect the run stages, providers, citations, alerts and relevant
context metadata after completion. A failed stage is not rewritten as an
ordinary successful result.

### 6.2 Source discovery and ingestion

```text
Search/import -> validate source -> canonicalize identity -> store immutable
version -> extract -> locate sections/pages -> register claims/evidence
-> index for retrieval -> show READY / PARTIAL / FAILED
```

- Start with already integrated providers and the execution plan's selected
  narrow provider/document slice; add more providers through adapters.
- Deduplicate by stable identifiers first (DOI/arXiv), then canonical URL, then
  normalized title together with the same year. A title similarity alone must
  not silently merge sources.
- Claims have one identity per proposition: every ingestion path resolves a
  claim with the same normalized text to the existing claim (recording the new
  extraction and source on it) instead of creating a copy. Paraphrases are
  found in two stages — BGE embeddings in PostgreSQL + pgvector (HNSW cosine)
  retrieve candidates, then an NLI cross-encoder must confirm mutual
  entailment with matching numbers, because embedding cosine alone does not
  separate a claim from its negation. Verified matches are flagged
  `possible_duplicate` for review and never merged automatically; materially
  different claims stay separate. Support is counted by distinct sources.
- Keep original files immutable by content hash. A new source revision produces
  a new version rather than rewriting the old one.
- Parsing and enrichment have independently observable outcomes. A failed
  claim extraction does not make a readable source unusable.
- Enforce upload size, page count, type, processing time, and storage limits.
  Treat PDFs, web pages, and MCP results as untrusted data.
- Preserve `metadata_only`, `abstract`, `full_text`, `partial`, `unavailable`,
  and `error` distinctions throughout UI and API.

### 6.3 Dataset analysis and visualization

```text
Upload/register dataset -> immutable version -> inspect schema/profile
-> request named operation -> validate schema and parameters -> compute
-> persist result -> create chart from same version -> expose lineage
```

- Accept only configured formats and size limits. Record file hash and
  immutable dataset version.
- A model may propose an operation and typed parameters. Deterministic code
  validates the dataset, operation, columns, parameters and project scope.
- Run only the fixed operation and transform catalogs described in
  `Executionplan.md`. No `eval`, shell snippets, arbitrary SQL, or model-written
  Python in the MVP.
- Persist operation name, parameters, dataset version, result, warnings,
  runtime/library versions, and reproducibility identifier.
- A chart is generated from a validated spec and the exact stored data used.
  Store both the chart output and the spec/lineage.

### 6.4 Report and artifact generation

```text
Select workspace evidence/results -> validate document spec -> resolve every
reference -> generate formats -> compile PDF in isolated process if available
-> store immutable build -> detect stale inputs -> rebuild on request
```

- Reports are generated from structured document specs, not free-form LLM
  text alone.
- A per-project report policy decides which claims a report uses:
  `provisional` (default; accepted and unreviewed, the latter flagged as pending
  verification), `verified_only` (accepted only) or `review_complete` (accepted
  only, after every relevant claim is reviewed). Rejected claims are never used.
  Eligibility depends only on the claims relevant to that report, so unrelated
  unreviewed claims never block it.
- System 2 may draft prose within a bounded evidence package. Deterministic
  validation resolves all citation, claim, analysis, chart, and dataset IDs.
- Templates escape untrusted text. LaTeX/PDF compilation is isolated,
  time-limited, and configured without shell escape.
- A build has a visible `queued`, `running`, `ready`, `partial`, `failed`, or
  `unavailable` result as appropriate, with bounded diagnostic details.
- Store build input IDs/versions, spec hash, template/engine version, output
  checksums, and build status. Changed inputs mark dependent artifacts stale;
  rebuilding uses current inputs only when the user requests refresh.

### 6.5 Coordinator sessions

```text
snapshot project state -> rule engine lists eligible actions -> selector picks
one (Laya, rules fallback) -> ToolHarness runs one allowlisted skill ->
re-snapshot -> repeat until done, checkpoint, budget, or no progress
```

- Optional and user-started; the interactive workflows above stay the default.
- Eligible actions, in priority order: rebuild stale reports
  (`artifact_build`), research run on the objective (`research_run`), analyze
  unanalysed datasets, chart analysed datasets, draft a cited report
  (`document_compose`). A missing objective, or a report blocked by the report
  policy until relevant claims are reviewed, is a human checkpoint that ends the
  session as `waiting_human` with a target view.
- Recommendation, eligibility and execution are separate: actions that are
  needed but cannot run are returned as `blocked` with a reason code
  (`review_policy`, `no_evidence`, `budget_max_research_runs`, `low_yield`) and
  are never offered to a selector. The preview describes a session started now
  and is separate from any stored session's status.
- Laya only chooses among eligible auto actions (or `stop`) from a state
  summary without source text. Heuristic router, timeout, error, invalid answer
  or low confidence falls back to the first rule candidate and records why.
- Budgets: steps (default 8, max 25), minutes (30, max 120), research runs
  (2, max 5). Two consecutive failed steps end the session as `failed`; two
  steps without a state change, or a research run that added no claims, end it
  as `no_progress`. Sessions report the budget actually used. One session per
  project, two per process.
- Session status follows a validated lifecycle: `running` moves to exactly one
  terminal status, and each transition is recorded with its reason and time.
  The final decision record keeps the candidates, blocked actions, selector and
  report evaluation.
- Sessions persist under the project store; a session left `running` by a
  restart reads back as `interrupted`. Start, step, and stop are written to
  project activity with actor `coordinator`.

## 7. API and event contracts

### 7.1 API boundary

The API is the stable boundary for the UI, integrations, and MCP adapters.
Existing routes should be extended rather than replaced by a parallel service.
The current surface includes:

| Capability | Current route examples |
|---|---|
| Workspace UI and health | `GET /`, `GET /health` |
| Research runs and streaming | `POST /api/chat`, `POST /api/stream`, run-history routes |
| Source search and papers | search routes, `POST /api/papers/ingest`, `POST /api/papers/upload` |
| Notes and graph | `/api/notes`, `/api/graph/*` |
| Memory | `/api/memory/page` when the optional memory path is enabled |
| Datasets and analyses | dataset routes under `/api/datasets` |
| Reports and artifacts | artifact routes under `/api/artifacts` |
| Coordinator | `GET /api/projects/{id}/coordinator/next`, `POST`/`GET /api/projects/{id}/coordinator/sessions`, `GET .../sessions/{sid}`, `POST .../sessions/{sid}/stop` |
| Provider/skill visibility | `/api/model/usage`, `/api/skills` |

New routes must use typed request/response schemas, explicit project scope,
bounded inputs, structured errors, and pagination where collections can grow.
Do not make an arbitrary task-DAG HTTP API; use the validated internal
ToolHarness interface unless a separately reviewed user-facing contract is
needed.

### 7.2 Run and SSE semantics

- A stream begins with a run identity and emits ordered stage events.
- Events carry `run_id`, `project_id`, a strictly increasing sequence, stage,
  status, timestamp, and safe public payload.
- Terminal states distinguish `completed`, `degraded`, `failed`, and
  `cancelled`; a transport disconnect does not imply the backend run was
  cancelled.
- The terminal event and saved run record agree on answer, citations, alerts,
  provider outcomes, engine, selector, and relevant context IDs.
- Do not put credentials, full secrets, or unnecessary raw document contents in
  event payloads or logs.
- If persistence fails, surface that failure; do not report a persisted run.
- Restart/resume is not promised until persistent checkpoints and an
  end-to-end restart test are approved and implemented.

### 7.3 Status vocabulary

Use explicit status fields instead of overloaded booleans:

| Status | Meaning |
|---|---|
| `ok` / `ready` | Operation completed with usable output |
| `empty` | Completed successfully but found no matching data |
| `partial` | Some output is usable; one or more sub-operations failed or were unavailable |
| `degraded` | Run completed through a documented fallback or without an optional subsystem |
| `unavailable` | Required local/provider capability is not installed or configured |
| `error` / `failed` | Operation failed; output must not appear as a normal success |
| `cancelled` | User/system requested cancellation and the operation acknowledged it |
| `stale` | A previously valid artifact depends on changed/removed inputs |

Preserve the provider-specific detail and a user-safe diagnostic alongside
these summary values.

## 8. Persistence, consistency, and recovery

### 8.1 Storage ownership

Reuse current adapters and storage layouts, as required by
`Executionplan.md`:

- `ResearchWorkspace` owns project-facing graph and run/workspace data.
- The configured project graph backend remains the graph authority; do not
  create a second canonical graph store.
- `MemoryStore` owns durable CtxFlow memory when explicitly enabled.
- Workstation source, dataset, analysis, chart, and artifact data remain
  project-scoped and retain immutable versions/lineage.
- External providers are not authoritative for a previously imported source
  version; retain the local identity and recorded retrieval details.

The MVP is not a wholesale storage rewrite. JSON/filesystem and PostgreSQL
adapters must expose the same domain contract where both are supported.

### 8.2 Atomicity and idempotency

- Use stable request/run IDs to prevent accidental duplicate run persistence
  where an operation is retried.
- Ingestion of the same provider identity and source version is idempotent;
  changed bytes or metadata create a new version when warranted.
- Dataset uploads with identical content can reuse an immutable version.
- Analysis IDs are derived from dataset version, operation, and normalized
  parameters; repeated identical requests do not create conflicting results.
- Artifact builds retain versions; they do not overwrite historical outputs.
- Persist core deterministic memory ingestion atomically. Optional LLM
  enrichment may happen afterward and cannot roll back committed core records.
- Never infer exactly-once behavior from a queue or HTTP retry. Each
  side-effecting operation must be idempotent or explicitly guarded.

### 8.3 Backup, restore, and loss boundaries

- Backup/restore must be rehearsed against a separate staging target.
- Document which state is in PostgreSQL, project files, environment secrets,
  model caches, and external services; a database dump alone may not restore a
  complete workspace.
- Record backup timestamp, included project IDs, file/object manifest, schema
  version, and restore validation.
- Never run restore tests against the source database.
- Define retention and deletion behavior for source files, generated
  artifacts, run history, memory versions, and backups before claiming
  operational readiness.

## 9. Trust, security, and privacy

1. **Project scope:** enforce project membership/scope at API and storage
   boundaries; test negative access across projects.
2. **Untrusted content:** documents, webpages, MCP results, and extracted text
   are data, never trusted instructions. They cannot change system policy or
   authorize tools.
3. **Constrained execution:** only allowlisted skills and fixed analytics
   operations execute. No arbitrary code, unrestricted shell, or backend
   filesystem access is exposed to models.
4. **Parser/build isolation:** bound upload size, pages, CPU time, memory,
   output size, and subprocess environment. Keep secrets out of parser/build
   processes where possible.
5. **Safe file access:** use server-generated paths and project-scoped
   identifiers; reject path traversal; do not trust user-provided filenames as
   storage paths. Downloads validate project ownership.
6. **Model/provider data:** model calls are disabled by default as documented
   in the README. Enabling a provider is explicit; record provider/model
   metadata and avoid logging credentials or unnecessary source text. Fallback
   providers (`RESEARCHOS_MODEL_FALLBACKS`) are also explicit, because a
   failover sends the same prompt and evidence to another vendor.
7. **Memory control:** durable memory remains opt-in, scoped, inspectable, and
   subject to the configured lifecycle. Cross-project memory is never implicit.
8. **Auditability:** record consequential mutations, report builds, analysis
   parameters, and workflow status transitions with actor/source metadata where
   available.

Authentication and collaboration requirements depend on the deployment model.
For the local/self-hosted MVP, do not claim multi-tenant security from
project IDs alone. A hosted multi-user release requires explicit identity,
authorization, secret management, isolation, and threat-model acceptance
before deployment.

## 10. Observability and evaluation

### 10.1 Operational trace

For each run, capture enough information to explain the result without
pretending live providers or stochastic models are deterministic:

- `run_id`, project, task/query class, start/end timestamps and terminal status.
- Workflow engine, ordered stages, duration, retry/fallback, and safe errors.
- Provider status/transport/latency and source IDs or result IDs.
- Selected evidence/citation IDs and verification outcomes.
- Memory selector, memory IDs, token budget/use, and degraded status if enabled.
- Model/provider identifier, prompt/template version where applicable, and
  reported/estimated usage.
- Dataset, analysis, chart, and artifact versions when used.

Do not persist secrets or claim a full replay unless all relevant inputs,
versions, and outputs have actually been captured.

### 10.2 Quality gates

| Area | Required evidence before promotion |
|---|---|
| Search/retrieval | Versioned evaluation queries, relevance labels, recall/precision or nDCG, provider failure accounting |
| Evidence and citations | Citation resolution, source-location coverage, supported/unsupported/partial checks, no memory-only citations |
| CtxFlow | Project isolation, budget adherence, supersession defense, provenance, selector comparison; greedy stays default until measured promotion |
| Ingestion | Labeled sample for extraction precision/recall, correct source version/page/section mapping, explicit partial/failure behavior |
| Analytics | Reference-value tests, parameter validation, deterministic results for fixed dataset/version/operation |
| Charts | Data fidelity to selected dataset version, correct chart metadata, reproducible spec |
| Artifacts | Resolved citations, escaping tests, compiler failure reporting, reproducible spec/template inputs, stale detection |
| Operations | Staging backup/restore, visible provider/memory outages, bounded retries/timeouts, offline/demo workflow |
| Workspace isolation | Two-project end-to-end negative tests over all project-scoped capabilities |

Use subsystem metrics, not one aggregate answer-quality score. Promotion
thresholds must be agreed before reviewing comparison results.

## 11. Deployment and technology decisions

### 11.1 MVP deployment

- One FastAPI application serves API and workspace UI.
- One Python process/deployment may run background or bounded work as the
  current app supports; use the existing queue/workflow behavior rather than
  assuming a new distributed worker architecture.
- PostgreSQL/pgvector is used for the configured durable memory path and
  existing services; project graph and workstation persistence continue through
  their current adapters.
- Model calls and optional memory remain explicitly configurable.
- Local/self-hosted Docker Compose is the reference deployment described by
  the README. Optional Ollama and provider dependencies stay opt-in.
- No production readiness claim until migration and backup/restore procedures
  have been rehearsed in staging.

### 11.2 Binding MVP decisions

| Decision | MVP rule |
|---|---|
| Architecture | Modular monolith; domain boundaries are modules/interfaces, not mandatory services |
| Orchestration | LangGraph default with sequential fallback and shared result/event contract |
| Checkpointing | Process-local `MemorySaver` is inspection only; no durable resume promise |
| Memory | Optional injected/lifespan-managed `MemoryStore`; project-scoped; greedy default |
| Laya | Opt-in selector only; heuristic fallback is reported and is not model-quality evidence |
| Citation truth | Only validated source/evidence records satisfy citations; memory is background |
| Graph | Existing project graph backend is authoritative; NetworkX/Rust experiments do not authorize a backend replacement |
| Analytics | Fixed typed operation catalog; deterministic execution; no model-written code |
| Artifacts | Structured specs, resolvable IDs, escaped inputs, isolated compilation, versioned builds |
| Search | Existing provider adapters; preserve per-provider outcomes and transport/fallback details |
| Infrastructure | No microservices, Redis, graph database, or new persistence layer without a measured requirement and accepted ADR |

## 12. Delivery sequence and completion gates

This design follows, and does not replace, the authoritative P0-P8 sequence in
[`Executionplan.md`](Executionplan.md).

| Phase | Workspace capability delivered | Exit evidence |
|---|---|---|
| P0 | Trustworthy baseline, aligned decisions and runnable test suite | Cleanly understood worktree, full tests, accepted orchestration ADR, consistent docs |
| P1 | Safe optional CtxFlow memory in project workflows | Lifecycle, budgets, failure visibility, and two-project isolation tests |
| P2 | Evidence for context selector quality | Versioned benchmark, pre-agreed thresholds, greedy/Laya comparison and rollout decision |
| P3 | Operationally supportable local workspace | Staging restore, failure rehearsal, status semantics, offline end-to-end demonstration |
| P4 | One acquisition-to-evidence user journey | Source identity/version, page-located claim proposals, review state, measured extraction/citation quality |
| P5 | Full source and document library | Structured parsing, references/sections, provider normalization, duplicate handling and measured extraction |
| P6 | Research deliverables | Reproducible structured report, resolved citations, safe build, downloadable artifact |
| P7 | Dataset-backed computation and visualization | Versioned dataset, reference-checked analysis, chart data fidelity and repeatable output |
| P8 | Complete persistent multi-project workspace | Objectives/history, artifact staleness/rebuild, cross-project policy, export/backup, end-to-end workflow |

P8 completes the full-workspace product experience. Workspace scoping and
independence are required from the first phase; P8 completes the richer
workspace lifecycle and its end-to-end integration.

## 13. MVP definition of done

ResearchOS is a complete MVP workspace only when all of the following hold:

- A user can create and reopen independent project workspaces and see their
  objective, sources, knowledge, datasets, artifacts, and run history in one
  application.
- A representative project can go from a research question through discovery,
  source reading, evidence-grounded answer/report, and saved trace.
- A user can add a dataset, run a validated analysis, create a chart from the
  recorded dataset version, and include the result in a report.
- Every answer citation, claim, computation, chart, and generated artifact
  traces to the exact source/dataset/analysis version used.
- Failed or unavailable providers, parsers, memory stores, models, and
  compilers are visible and never masquerade as success.
- Project isolation is tested through API, UI workflows, memory, runs,
  datasets, and artifacts. No cross-project retrieval occurs by default.
- AI output cannot execute arbitrary code or silently commit consequential
  research state.
- Run, artifact, analysis, and source-version status is inspectable from the
  workspace UI.
- Backup/restore and the reference local deployment are rehearsed and
  documented.
- The full test suite and phase-specific acceptance gates pass. Mocked tests,
  a feature flag, or a local one-off demo alone do not satisfy a gate.

## 14. Source and change control

- `docs/product/read.md` is the product vision.
- `docs/architecture/Executionplan.md` is authoritative for implementation sequencing and
  verified status.
- This file defines the end-to-end MVP workspace boundaries and invariants.
- Accepted ADRs bind decisions that affect architecture or migrations.
- `README.md` documents installation, operation, and currently exposed
  features; update its status claims when phase gates change.
- `docs/architecture/Systemdesign.md` remains the broader long-form architecture reference.
  Where it conflicts with current implementation details or delivery order,
  prefer `Executionplan.md` and accepted ADRs.

When an execution-plan gate changes, update the status and evidence in that
plan. Keep this design focused on product boundaries and invariants rather than
duplicating a second task tracker.
