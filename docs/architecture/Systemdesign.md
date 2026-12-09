# ResearchOS — the full system architecture

Based on the product vision in your document, ResearchOS should be designed as an artifact-centric research platform with an intelligent context runtime, not a collection of AI features glued together.

The fundamental architectural decision is this:

> ResearchOS owns research state. CtxFlow decides what context is relevant. AI models perform tasks. The orchestration layer connects everything.

These should be separate subsystems with well-defined boundaries.

Your system should be able to handle a researcher going from:

**Research question → Discovery → Papers → Evidence → Synthesis → Research design → Experiments → Writing → Validation**

while preserving the relationships between every artifact throughout that lifecycle.

I'll treat this as a full technical architecture, covering services, data storage, pipelines, context retrieval, agents, model abstraction, workflow orchestration, security, deployment, and the implementation roadmap—not frontend design.

> **Note on this document:** This file was rebuilt from a plain-text ChatGPT export. The original rendered diagrams (Mermaid SVG/CSS) could not be recovered, so the diagrams below were reconstructed from the surrounding text. Tables, code, and math have been restored to proper Markdown.

## 1. System architecture at a glance

**Recommended architecture: modular core + asynchronous workers + dedicated context runtime**

```mermaid
flowchart TD
    UI["Web UI / MCP clients / integrations"] --> API["Client / API layer"]
    API --> APP["Application layer"]
    APP --> DOMAIN["Domain layer"]
    APP --> CTX["CtxFlow context runtime"]
    APP --> WF["Workflow engine + workers"]
    CTX --> RET["Retrieval - vector, lexical, graph"]
    WF --> ING["Ingestion pipeline"]
    DOMAIN --> PG[("PostgreSQL + pgvector")]
    ING --> PG
    RET --> PG
    DOMAIN --> OBJ[("Object storage")]
    WF --> REDIS[("Redis queue")]
    CTX --> GW["Model gateway"]
    GW --> LLM["Model providers"]
```

This is the logical architecture, not a requirement to deploy 15 microservices.

Initially, I'd implement this as:

- One primary backend application.
- One CtxFlow runtime module, with a clean interface that can later be independently deployed.
- A worker process for long-running tasks.
- PostgreSQL as the primary database.
- PostgreSQL with pgvector for vector retrieval.
- Object storage for PDFs, datasets, exports, and artifacts.
- Redis only where it genuinely helps with job queues, ephemeral state or caching.
- A model gateway to standardize LLM and embedding access.

Start with a modular monolith. Do not start with microservices.

## 2. Architectural layers

The system should have seven distinct layers.

| Layer | Responsibility |
| --- | --- |
| 1. Client/API layer | Exposes operations to UI, integrations and MCP |
| 2. Application layer | Coordinates user actions and workflows |
| 3. Domain layer | Owns research objects and business rules |
| 4. Intelligence layer | CtxFlow, retrieval, reasoning and context construction |
| 5. Processing layer | Parsing, extraction, indexing and background jobs |
| 6. Infrastructure layer | Database, object storage, queue, model providers |
| 7. Observability layer | Logging, tracing, evaluation and auditability |

The application layer must not depend directly on specific LLM providers or vector search implementations.

That separation prevents ResearchOS from becoming an unmaintainable collection of prompt calls.

## 3. The core domain model — the most important part

ResearchOS is fundamentally a research artifact management system.

The research artifacts should be modeled explicitly rather than stored as blobs of conversation history.

### 3.1 Primary entities

The data model should be centered around a Research Project.

```mermaid
flowchart TD
    P["Research Project"] --> RQ["Research Questions"]
    P --> H["Hypotheses"]
    P --> D["Documents"]
    P --> COL["Collections"]
    P --> CL["Claims"]
    CL --> EV["Evidence"]
    D --> EV
    P --> EX["Experiments"]
    EX --> RS["Results"]
    P --> SYN["Syntheses"]
    P --> MS["Manuscripts"]
    P --> RD["Research Decisions"]
    P --> KG["Knowledge graph projection"]
```

This is simplified; relations such as claim-evidence and claim-claim should use explicit relation entities rather than simple direct relationships.

### 3.2 Domain objects

#### A. Project

The project is the root boundary of research activity.

```text
Project
├── Research questions
├── Hypotheses
├── Literature collection
├── Documents
├── Annotations
├── Claims
├── Evidence
├── Knowledge graph
├── Notes
├── Datasets
├── Experiments
├── Results
├── Synthesis documents
├── Manuscripts
├── Research decisions
└── Context state
```

A project should have:

- ID
- Owner
- Collaborators
- Title
- Description
- Research domain
- Status
- Configuration
- Creation and update timestamps
- Project-level permissions
- Version information

Everything that is relevant to the project should be discoverable through its relationships.

#### B. Document

A document is not simply a PDF file.

It is a canonical research entity with multiple representations.

```text
Document
├── Metadata
├── Original file
├── Extracted text
├── Structured sections
├── Page mappings
├── Chunks
├── Embeddings
├── Annotations
├── Claims
├── Evidence
├── References
└── Processing status
```

A paper should retain a canonical identity even if it is imported multiple times.

For example:

- A PDF downloaded from arXiv.
- A PDF uploaded manually.
- A DOI metadata record.
- A Semantic Scholar result.

All may refer to the same paper.

You need a document identity resolution mechanism based on DOI, arXiv ID, normalized title, authors, year and other metadata.

#### C. Research question

```text
ResearchQuestion
├── Project ID
├── Parent question
├── Question text
├── Scope
├── Status
├── Hypotheses
├── Supporting claims
├── Related literature
├── Research decisions
└── Version history
```

Research questions should evolve. Avoid overwriting their previous versions.

#### D. Claim

Claims are one of the central knowledge objects.

```text
Claim
├── ID
├── Project ID
├── Text
├── Claim type
├── Confidence
├── Status
├── Source context
├── Created by
├── Extraction method
├── Verification status
├── Version
└── Relationships
```

Possible claim types:

- Empirical
- Methodological
- Theoretical
- Interpretative
- Comparative
- Limitation
- Hypothesis
- Research gap

A claim should not be treated as a verified fact simply because an LLM extracted it.

The claim should have a provenance trail and verification status.

#### E. Evidence

Evidence should be an independent entity.

```text
Evidence
├── ID
├── Claim ID
├── Document ID
├── Chunk ID
├── Page number
├── Section
├── Exact text span
├── Bounding coordinates
├── Evidence type
├── Extraction method
├── Verification status
└── Confidence
```

This allows a claim to be supported by multiple papers, contradicted by papers, or supported only under certain conditions.

#### F. Research decisions

This is an important artifact that many research systems miss.

```text
ResearchDecision
├── ID
├── Project ID
├── Decision
├── Rationale
├── Alternatives considered
├── Evidence considered
├── Decision maker
├── Date
└── Related research question
```

ResearchOS should preserve why a researcher chose a methodology, dataset, metric, model, scope or hypothesis.

This will later become important for CtxFlow, because research decisions are often more valuable than a random historical conversation.

## 4. Database architecture

### 4.1 PostgreSQL as the system of record

I'd use PostgreSQL for almost everything structured.

**Recommended stack**

| Component | Technology | Purpose |
| --- | --- | --- |
| Primary database | PostgreSQL | All structured research state |
| Vector retrieval | pgvector | Semantic search |
| Full-text retrieval | PostgreSQL FTS initially | Lexical search |
| Object storage | MinIO / S3 | Files, PDFs, datasets |
| Queue | Redis + Celery or equivalent | Async jobs |
| Cache | Redis, selectively | Cache and transient state |
| Graph representation | PostgreSQL relations + graph projection | Knowledge relationships |
| Search engine | Optional OpenSearch later | Advanced search |

Do not add Neo4j, Elasticsearch, Kafka and multiple databases at the start.

The data model is relational. Graph traversal and hybrid search can initially be implemented on PostgreSQL.

### 4.2 Database schema organization

I'd organize the schema logically into domains.

| Schema/domain | Contains |
| --- | --- |
| identity | Users, sessions, credentials |
| workspace | Projects, memberships, permissions |
| literature | Papers, authors, references, collections |
| documents | Files, document representations, sections, chunks |
| knowledge | Claims, evidence, relations, observations |
| research | Questions, hypotheses, methodologies, decisions |
| experiments | Runs, datasets, metrics, results |
| writing | Manuscripts, sections, citations, revisions |
| context | Context state, snapshots, memory, retrieval metadata |
| workflow | Jobs, executions, step states |
| audit | Events and activity records |

These could be schemas, or simply module-level boundaries inside a single schema initially.

### 4.3 Document and chunk storage

A paper might be represented as:

```sql
Document
    id
    project_id
    canonical_id
    title
    abstract
    authors
    doi
    arxiv_id
    publication_year
    source_type
    metadata_json
    created_at
```

```sql
DocumentVersion
    id
    document_id
    file_id
    checksum
    parser_version
    processing_status
    created_at
```

```sql
DocumentSection
    id
    document_version_id
    section_title
    section_type
    order_index
    content
```

```sql
Chunk
    id
    document_version_id
    section_id
    content
    token_count
    page_start
    page_end
    chunk_index
    embedding
    metadata_json
```

Chunks must preserve source location and structure.

Do not create chunks by blindly slicing every PDF into 500-token blocks. A scientific paper has sections, equations, tables, figures, captions, references and methodological structure.

## 5. Document ingestion pipeline

This is one of the most critical subsystems.

ResearchOS needs a robust pipeline that transforms raw literature into searchable, structured, traceable research material.

### 5.1 Pipeline architecture

```mermaid
flowchart LR
    SRC["Import source - PDF, DOI, arXiv, provider"] --> VAL["Validation"]
    VAL --> PARSE["Parsing / extraction"]
    PARSE --> STRUCT["Structuring - sections, pages"]
    STRUCT --> CHUNK["Chunking"]
    CHUNK --> EMB["Embeddings"]
    CHUNK --> IDX["Indexing - FTS + vector"]
    PARSE --> REF["Reference extraction"]
    PARSE --> CLAIM["Claim / evidence extraction"]
    EMB --> READY["Ready document"]
    IDX --> READY
    REF --> READY
    CLAIM --> READY
```

### 5.2 Import sources

ResearchOS should accept:

- PDF uploads.
- DOI.
- arXiv URL or ID.
- Semantic Scholar results.
- Crossref records.
- OpenAlex results.
- BibTeX.
- RIS.
- URLs where permitted.
- Later, institutional repositories and other providers.

The import interface should be provider-agnostic.

Define a provider interface:

```python
class LiteratureProvider:
    async def search(self, query, filters): ...
    async def fetch_metadata(self, identifier): ...
    async def fetch_document(self, identifier): ...
    async def fetch_references(self, identifier): ...
```

Implement separate adapters for each provider.

Don't allow provider-specific logic to leak into your domain models.

### 5.3 Extraction engine

I'd make document processing a pluggable pipeline.

**Possible processing tools**

| Tool | Role |
| --- | --- |
| GROBID | Scientific document structure, metadata, references |
| PyMuPDF | PDF text extraction, page information |
| Docling | Structured document conversion |
| OCR engine | Scanned PDFs |
| Table extraction tools | Structured tables |
| Image processing | Figures, captions, visual content |

These aren't all required simultaneously.

I'd initially test GROBID and Docling against a representative corpus. Use PyMuPDF as a useful low-level PDF utility. Add OCR when scanned documents demand it.

### 5.4 Processing state

Every document should have a processing lifecycle:

```text
IMPORTED
    ↓
VALIDATING
    ↓
EXTRACTING
    ↓
STRUCTURING
    ↓
CHUNKING
    ↓
INDEXING
    ↓
ENRICHING
    ↓
READY
```

And failure states:

```text
FAILED
PARTIALLY_READY
RETRY_PENDING
```

A document should still be readable if claim extraction failed.

Processing stages should be independently retryable.

For example, a failed embedding generation task should not require parsing the PDF again.

## 6. Search and retrieval infrastructure

ResearchOS needs more than a single vector search function.

It needs a search subsystem capable of retrieving:

- Papers.
- Document chunks.
- Claims.
- Evidence.
- Notes.
- Research questions.
- Hypotheses.
- Experiments.
- Results.
- Research decisions.
- Previous syntheses.

### 6.1 Retrieval architecture

```mermaid
flowchart TD
    Q["Query / context request"] --> V["Vector search"]
    Q --> L["Lexical search"]
    Q --> S["Structured filters"]
    Q --> R["Relationship traversal"]
    V --> F["Candidate fusion"]
    L --> F
    S --> F
    R --> F
    F --> RR["Reranking + diversification"]
    RR --> OUT["Ranked candidates"]
```

### 6.2 Hybrid retrieval

I would use a combination of:

**1. Semantic retrieval**

Embedding-based search using pgvector.

Useful for:

- Conceptually similar passages.
- Questions expressed differently from source terminology.
- Discovery of related work.

**2. Lexical retrieval**

PostgreSQL full-text search initially.

Useful for:

- Exact terminology.
- Method names.
- Equations or unusual identifiers.
- Acronyms.
- Specific author names.

**3. Structured retrieval**

SQL queries based on:

- Author.
- Year.
- Research domain.
- Project.
- Document type.
- Claim type.
- Evidence status.
- Experimental metrics.
- Methodology.

**4. Relationship retrieval**

Retrieval across explicit relationships:

- Claim supported by evidence.
- Claim contradicted by evidence.
- Paper cites paper.
- Experiment tests hypothesis.
- Research decision adopted methodology.
- Result produced by experiment.
- Observation relates to research question.

### 6.3 Retrieval ranking

A candidate scoring function could combine:

$$
S(c,q) =
w_v S_{\text{vector}} +
w_l S_{\text{lexical}} +
w_r S_{\text{relevance}} +
w_p S_{\text{provenance}} +
w_t S_{\text{temporal}} +
w_d S_{\text{diversity}}
$$

Where:

- $S_{\text{vector}}$: semantic similarity.
- $S_{\text{lexical}}$: lexical relevance.
- $S_{\text{relevance}}$: contextual relevance.
- $S_{\text{provenance}}$: source quality and traceability.
- $S_{\text{temporal}}$: recency, where relevant.
- $S_{\text{diversity}}$: coverage across papers or viewpoints.

The weights should be task-dependent, not a universal formula.

For a literature review, diversity and coverage may be important.

For answering a question about a particular paper, source relevance and precise provenance should dominate.

For a methodology comparison, retrieving different studies is more valuable than retrieving ten nearly identical chunks.

### 6.4 Search result diversification

A retrieval system that returns the top 20 chunks from the same paper is often not useful.

Use a diversity mechanism such as maximal marginal relevance (MMR), source quotas, or a task-specific selection policy.

For example:

```text
Candidate set: 100 chunks

    ↓ relevance filtering

    ↓ reranking

    ↓ source diversity

    ↓ claim/evidence expansion

Final context candidate set: 20–40 items
```

The final numbers should be empirically determined.

## 7. CtxFlow — the context intelligence runtime

CtxFlow is not merely a memory database. It is a context construction, selection, lifecycle and delivery runtime.

ResearchOS generates a large amount of research state.

The problem is not storing it. The problem is deciding what should be given to an AI model, when, in what form, at what cost, and with what provenance.

CtxFlow should own this responsibility.

### 7.1 What CtxFlow actually does

When a user invokes an AI capability, CtxFlow should:

1. Receive the task and its context requirements.
2. Identify the active research scope.
3. Resolve task type.
4. Retrieve relevant artifacts.
5. Retrieve related claims and evidence.
6. Retrieve relevant research decisions.
7. Retrieve context from previous interactions where useful.
8. Rank and filter candidates.
9. Calculate context utility.
10. Allocate token budgets.
11. Construct a context package.
12. Record what was selected.
13. Deliver the context to the model or agent.
14. Capture resulting observations and outputs.
15. Update context state where appropriate.

### 7.2 CtxFlow internal architecture

```mermaid
flowchart TD
    REQ["Context request"] --> CLS["Task classification + scope resolution"]
    CLS --> RET["Candidate retrieval"]
    RET --> SCORE["Scoring / context utility"]
    SCORE --> BUD["Budget allocation"]
    BUD --> SEL["Selection + assembly"]
    SEL --> SNAP["Context snapshot"]
    SNAP --> DEL["Delivery to model / agent"]
    DEL --> OBS["Observation capture"]
    OBS --> MEM["Memory lifecycle update"]
```

### 7.3 Context types

CtxFlow should not treat all context as equivalent.

| Context category | Examples | Lifecycle |
| --- | --- | --- |
| Task context | Current request | Short-lived |
| Session context | Conversation/session state | Session-bound |
| Active working context | Selected paper, current question | Changes frequently |
| Research state | Hypotheses, decisions, project state | Persistent |
| Knowledge context | Claims, evidence, synthesis | Persistent |
| Episodic context | Previous actions and interactions | Selectively persistent |
| Preference context | Researcher preferences | Persistent, user-controlled |
| Procedural context | Tool instructions, skills, workflow | Versioned |

This distinction is crucial.

A previous chat message is not automatically worth preserving.

A research decision such as "We rejected dataset X because its evaluation labels were unreliable" might be worth preserving for months.

### 7.4 Context objects

CtxFlow should use explicit typed objects.

```python
class ContextCandidate:
    id: str
    source_type: str
    source_id: str
    content: str
    token_count: int
    relevance_score: float
    provenance_score: float
    confidence: float
    importance: float
    freshness: float
    relationships: list[str]
    metadata: dict
```

A context candidate could represent:

- A paper section.
- A claim.
- An evidence snippet.
- A research decision.
- A hypothesis.
- An observation.
- A note.
- A previous interaction.
- A result.

Not all candidates need the same scoring or selection logic.

### 7.5 Context utility

The system should estimate the usefulness of each context candidate.

Conceptually:

$$
U_i = f(R_i, P_i, I_i, C_i, D_i, T_i)
$$

Where:

- $R_i$: relevance to current task.
- $P_i$: provenance quality.
- $I_i$: importance to research state.
- $C_i$: confidence or certainty.
- $D_i$: dependency on other context.
- $T_i$: temporal relevance.

The exact function can be deterministic, learned, model-assisted, or a hybrid.

I would not begin with an LLM scoring every context candidate.

Use a deterministic baseline, and evaluate the performance of more sophisticated selection methods later.

### 7.6 Token budget allocation

CtxFlow needs a budget-aware selection mechanism.

Suppose the model context limit is $B$.

The available budget is:

$$
B_{\text{available}} =
B_{\text{model}} -
B_{\text{system}} -
B_{\text{task}} -
B_{\text{output reserve}} -
B_{\text{safety margin}}
$$

The context selection problem can be approximated as:

$$
\max \sum_{i=1}^{n} x_i U_i
$$

Subject to:

$$
\sum_{i=1}^{n} x_i T_i \leq B_{\text{available}}
$$

$$
x_i \in \{0,1\}
$$

Where:

- $x_i$: whether a candidate is selected.
- $U_i$: utility.
- $T_i$: token cost.

This is a budgeted selection problem.

You could use a greedy algorithm as the baseline:

$$
\text{Priority}_i = \frac{U_i}{T_i}
$$

However, this ignores dependencies and redundancy.

A stronger selector could:

- Group related candidates.
- Preserve evidence paired with claims.
- Penalize redundancy.
- Enforce source diversity.
- Prefer complete methodology context.
- Include high-priority project state.

This is where your CtxFlow research can genuinely become technically interesting.

### 7.7 Context snapshots

Every model invocation should be reproducible as far as the underlying inputs and configuration permit.

A context snapshot should contain:

```text
ContextSnapshot
├── Snapshot ID
├── Task ID
├── Context request
├── Selected candidate IDs
├── Candidate scores
├── Candidate exclusions
├── Budget allocation
├── Token estimates
├── Context ordering
├── Prompt template version
├── Retrieval configuration
├── Model configuration
├── Timestamp
└── Snapshot hash
```

The snapshot should reference the selected content or versioned content representations, not only mutable database IDs.

This makes the AI layer inspectable.

When the researcher asks, "Why did the AI say this?", you can inspect the context that was supplied.

## 8. CtxFlow memory and context lifecycle

This is where CtxFlow differs from ordinary retrieval systems.

Retrieval alone is not memory.

ResearchOS should maintain a memory lifecycle.

### 8.1 The memory pipeline

```mermaid
flowchart LR
    EV["Events / interactions"] --> OBS["Observations"]
    OBS --> CONS["Consolidation"]
    CONS --> CAND["Memory candidates"]
    CAND --> CONF["Confidence + provenance"]
    CONF --> STORE["Memory store"]
    STORE --> RETR["Retrieval for future tasks"]
    RETR --> CTX["Context construction"]
```

### 8.2 Observation vs memory vs knowledge

These should be separate entities.

| Object | Definition |
| --- | --- |
| Observation | A recorded event, fact or outcome from an interaction |
| Memory | Information retained for future contextual usefulness |
| Knowledge | Research-domain information with structured relationships and evidence |
| Context | Information selected for a specific task |
| Snapshot | Immutable record of what was supplied to a particular model invocation |

Example:

**Observation**

The researcher asked to compare three approaches for extracting evidence from PDFs.

**Memory**

The project currently prioritizes structured evidence extraction over general conversational assistance.

**Knowledge**

Approach A requires section-aware document parsing; evidence extracted from its output is linked to a source passage.

**Context**

The current paper, the research objective, two previous extraction evaluations, and the relevant decision.

**Context snapshot**

The exact selected representations, their identifiers, ordering, scoring and budget used for the current extraction task.

### 8.3 Memory types

I'd begin with the following:

- **Semantic memory:** stable information about the project, its research objectives and knowledge.
- **Episodic memory:** important events, experiments, interactions and decisions.
- **Procedural memory:** workflows, reusable task instructions and operational knowledge.
- **Working memory:** active task state and short-lived context.

Avoid creating a complex cognitive architecture with dozens of memory classes before proving that four are useful.

### 8.4 Memory consolidation

Consolidation should be an explicit pipeline, not an automatic process where every AI output becomes permanent memory.

Potential consolidation operations:

- Extract candidate observations.
- Identify candidate research decisions.
- Extract reusable task preferences.
- Detect duplicate memories.
- Identify relationships to existing memories.
- Update stale memory.
- Preserve important conflicting information.
- Summarize repetitive events.
- Assign retention policy.
- Assign confidence.
- Link evidence.

Memory changes should be auditable.

A model should not silently rewrite the researcher's important decisions.

### 8.5 Memory confidence and provenance

Every retained memory should have a provenance trail.

```text
Memory
├── Memory ID
├── Content
├── Type
├── Confidence
├── Importance
├── Source events
├── Related artifacts
├── Created timestamp
├── Last confirmed
├── Status
└── Version history
```

A memory might be:

- Directly stated by the researcher.
- Extracted from a research artifact.
- Inferred from repeated behavior.
- Derived from multiple observations.

These categories should not be silently conflated.

### 8.6 Memory conflicts

Suppose a project initially used Dataset A and later changed to Dataset B.

A memory system should not simply delete Dataset A.

It should preserve:

```text
Dataset A → previously selected
Dataset B → currently selected

Decision:
Dataset B replaces Dataset A

Reason:
Dataset A had insufficient coverage
```

The current project state and historical context should coexist.

Use temporal relationships or explicit memory versions to maintain this.

## 9. AI orchestration and agent architecture

ResearchOS should not use one giant autonomous agent for everything.

Instead, implement bounded task capabilities that operate on the research domain through controlled interfaces.

### 9.1 AI task architecture

```mermaid
flowchart TD
    USER["User request"] --> TASK["Task API"]
    TASK --> HANDLER["Bounded task handler"]
    HANDLER --> CTXREQ["Context request via CtxFlow"]
    CTXREQ --> PLAN["Plan creation + validation"]
    PLAN --> TOOLS["Allowlisted tools"]
    TOOLS --> DOMAIN["Domain API"]
    HANDLER --> OUT["Structured output"]
    OUT --> REVIEW["Human review"]
    REVIEW --> ART["Artifact commit"]
```

This is a logical design. The agents need not run as independent services.

### 9.2 Task types

I'd implement specialized task handlers rather than initially implementing independent, freely roaming agents.

| Capability | Responsibility |
| --- | --- |
| Literature discovery | Find, filter and expand literature |
| Paper analysis | Analyze a specific paper |
| Evidence extraction | Extract claims and source evidence |
| Literature synthesis | Compare and synthesize studies |
| Research planning | Help define research questions and methodologies |
| Experiment assistance | Plan and manage experiment workflows |
| Writing assistance | Draft and revise manuscript sections |
| Validation | Verify citations, evidence and claims |
| Context intelligence | Context selection and delivery |

Each task should have:

- Defined input.
- Output schema.
- Allowed tools.
- Context requirements.
- Validation requirements.
- Execution limits.
- Retry policy.
- Human approval policy.

### 9.3 Agent execution model

A task should follow a structured execution lifecycle.

```text
Task Submitted
    ↓
Task Classification
    ↓
Task Specification
    ↓
Context Request
    ↓
Plan Creation
    ↓
Plan Validation
    ↓
Execution
    ↓
Output Validation
    ↓
Artifact Creation
    ↓
User Review
    ↓
Commit / Accept / Reject
```

A task may involve multiple steps.

For example, a literature synthesis:

1. Define synthesis scope
2. Retrieve relevant studies
3. Retrieve supporting evidence
4. Group by theme
5. Identify agreements
6. Identify contradictions
7. Identify methodological differences
8. Draft synthesis
9. Verify every citation
10. Produce synthesis artifact

### 9.4 Agent tools

Agents should not directly access your database.

They should access an allowlisted tool interface.

Example:

```text
search_papers
get_paper
get_document_sections
search_evidence
search_claims
get_claim
get_research_question
get_experiment
get_dataset
create_note
create_synthesis
propose_research_decision
create_experiment
```

Each tool should have:

- Schema.
- Description.
- Authorization requirements.
- Execution limits.
- Validation.
- Logging.
- Output structure.

The domain API performs the actual operation.

AI-generated actions should have a distinction between proposals and committed state changes.

For example:

- AI proposes a new research hypothesis.
- Researcher accepts it.
- The application creates the actual hypothesis object.

This is especially important for high-value research state.

## 10. Model gateway

ResearchOS should never couple its business logic to a specific model provider.

### 10.1 Architecture

```mermaid
flowchart LR
    APP["Application / agents"] --> GW["Model gateway"]
    GW --> POL["Policy - routing, retries, cost, limits"]
    POL --> P1["Provider A"]
    POL --> P2["Provider B"]
    POL --> P3["Local model / Ollama"]
    GW --> EMB["Embedding provider"]
    GW --> LOG["Request + cost logging"]
```

### 10.2 Provider abstraction

Define a provider-neutral interface:

```python
class ModelProvider:
    async def generate(self, request): ...
    async def generate_structured(self, request, schema): ...
    async def embed(self, texts): ...
    async def stream(self, request): ...
    async def capabilities(self): ...
```

Don't force every provider to implement capabilities it doesn't support. Capability discovery and adapters should handle the differences.

### 10.3 Model selection

Model routing should be based on task capability, not just price.

| Task | Requirements |
| --- | --- |
| Metadata normalization | Low latency, structured output |
| Chunk classification | Low cost, consistency |
| Claim extraction | Structured output, high precision |
| Evidence extraction | Source-grounded, strong extraction |
| Research synthesis | Strong reasoning, long context |
| Citation validation | Structured verification |
| Embeddings | Embedding model compatibility |
| Local/offline analysis | Local model capability |

### 10.4 Model policy

The model gateway should handle:

- Provider configuration.
- API credentials.
- Rate limits.
- Retries.
- Timeouts.
- Token limits.
- Cost tracking.
- Structured output.
- Streaming.
- Fallbacks.
- Model version tracking.
- Request logging.
- Provider errors.

It should not silently switch models when a task requires specific capabilities without recording the change.

### 10.5 Prompt management

Prompts should be versioned.

```text
Prompt
├── Prompt ID
├── Version
├── Task type
├── Model requirements
├── Template
├── Output schema
├── Context requirements
├── Evaluation metrics
└── Status
```

Store prompt versions in source control, and record the exact prompt configuration used for important tasks.

## 11. Workflow orchestration and background jobs

ResearchOS is going to have many operations that cannot be performed in one synchronous API request.

Examples:

- Importing 100 papers.
- Parsing a PDF.
- Generating embeddings.
- Extracting claims.
- Expanding citation networks.
- Building a literature matrix.
- Running experiment batches.
- Generating a long synthesis.
- Exporting a manuscript.

These need durable workflows.

### 11.1 Recommended architecture

Initially: Celery + Redis or a comparable task queue.

You do not need a heavyweight distributed workflow platform immediately.

However, you should implement your own workflow abstraction above the queue.

```mermaid
flowchart TD
    API["API call / domain event"] --> WF["Workflow definition"]
    WF --> Q["Queue - Redis"]
    Q --> W1["Worker - step 1"]
    W1 --> W2["Worker - step N"]
    W1 --> STATE[("Workflow + step state - PostgreSQL")]
    W2 --> STATE
    STATE --> PROG["Progress / retries / cancellation"]
```

### 11.2 Workflow state

```text
Workflow
├── ID
├── Project ID
├── Workflow type
├── Status
├── Input
├── Configuration
├── Created at
├── Updated at
└── Steps
```

```text
WorkflowStep
├── ID
├── Workflow ID
├── Step type
├── Status
├── Input
├── Output
├── Retry count
├── Error
├── Started at
└── Completed at
```

### 11.3 Important workflow requirements

- Durable state.
- Retry policies.
- Idempotency.
- Cancellation.
- Timeouts.
- Progress reporting.
- Partial completion.
- Failure isolation.
- Dependency management.
- Auditability.

Never let the frontend become the source of truth for workflow progress.

The workflow state must be stored in the backend.

### 11.4 Example: importing a collection of papers

```mermaid
flowchart TD
    IN["Import collection"] --> META["Resolve metadata per paper"]
    META --> FETCH["Fetch files"]
    FETCH --> STORE["Store in object storage"]
    STORE --> PARSE["Parse + structure"]
    PARSE --> CHUNK["Chunk"]
    CHUNK --> EMB["Embeddings"]
    PARSE --> REFS["References"]
    EMB --> DONE["Collection ready"]
    REFS --> DONE
```

The workflow should not necessarily be strictly sequential.

Embedding generation and reference extraction may be independent after canonical document processing.

The workflow engine should be able to execute independent steps concurrently while respecting dependencies.

## 12. Research knowledge graph

The knowledge graph is not a decorative visualization. It should be a queryable knowledge structure.

### 12.1 Graph entities

I'd initially model these as relational entities:

- Papers.
- Authors.
- Research questions.
- Hypotheses.
- Claims.
- Evidence.
- Methods.
- Datasets.
- Experiments.
- Results.
- Research decisions.
- Concepts.
- Notes.

### 12.2 Relationships

| Relationship | Example |
| --- | --- |
| CITES | Paper A cites Paper B |
| SUPPORTS | Evidence supports Claim A |
| CONTRADICTS | Evidence contradicts Claim A |
| QUALIFIES | Evidence limits Claim A |
| DERIVED_FROM | Claim extracted from Paper A |
| USES_METHOD | Paper uses Method A |
| USES_DATASET | Experiment uses Dataset A |
| TESTS | Experiment tests Hypothesis A |
| PRODUCES | Experiment produces Result A |
| RELATES_TO | Claim relates to Research Question A |
| SUPERSEDES | Decision B supersedes Decision A |
| DEPENDS_ON | Method B depends on Method A |

### 12.3 Graph architecture

I'd implement the graph in two parts.

**Canonical graph state**

Stored in PostgreSQL through typed entities and relationship tables.

**Graph projection**

A derived representation for:

- Traversal.
- Visualization.
- Network analysis.
- Graph-based retrieval.

The graph projection could initially be constructed with NetworkX for selected graph operations, while persistent canonical state remains in PostgreSQL.

For example:

```text
PostgreSQL
    ↓
Graph Projection
    ↓
NetworkX
    ↓
Graph Traversal / Analysis / Visualization
```

Don't make NetworkX your persistent database.

Don't introduce Neo4j until you have measured a specific query or scale problem that PostgreSQL can't solve adequately.

## 13. Literature discovery subsystem

Discovery should be its own bounded domain, not a general web-search agent.

### 13.1 Discovery pipeline

```mermaid
flowchart LR
    Q["Query / seed paper"] --> PROV["Provider adapters - Crossref, arXiv, S2, OpenAlex"]
    PROV --> NORM["Normalize + deduplicate"]
    NORM --> RANK["Rank / filter"]
    RANK --> COLL["Add to collection"]
    COLL --> EXP["Citation / reference expansion"]
    EXP --> PROV
```

### 13.2 Discovery capabilities

- Keyword search.
- Semantic search.
- Author search.
- DOI search.
- Citation traversal.
- Reference traversal.
- Related paper discovery.
- Year filtering.
- Publication filtering.
- Open-access filtering.
- Research topic clustering.
- Collection management.
- Saved searches.

### 13.3 Citation network expansion

A paper could produce:

```text
Paper A
├── References
│   ├── Paper B
│   ├── Paper C
│   └── Paper D
│
└── Cited by
    ├── Paper E
    ├── Paper F
    └── Paper G
```

Citation metadata should be sourced from provider APIs and normalized into a common representation.

The discovery subsystem should avoid silently pretending that an unavailable full-text paper has been read.

Metadata-only and full-text records need clear distinctions.

## 14. Synthesis engine

Synthesis is a separate capability from summarization.

A paper summary describes one source.

A synthesis engine examines relationships across sources.

### 14.1 Synthesis workflow

```mermaid
flowchart TD
    SCOPE["Define scope + research question"] --> SRC["Select source set"]
    SRC --> EVD["Retrieve claims + evidence"]
    EVD --> THEME["Thematic grouping"]
    THEME --> COMP["Agreement / contradiction / method comparison"]
    COMP --> DRAFT["Draft synthesis"]
    DRAFT --> VER["Verify citations + evidence"]
    VER --> ART["Synthesis artifact + source set"]
```

### 14.2 Synthesis artifact

A synthesis should be an actual research artifact.

```text
Synthesis
├── ID
├── Project ID
├── Scope
├── Research question
├── Source set
├── Themes
├── Claims
├── Evidence
├── Contradictions
├── Limitations
├── Draft
├── Citation mapping
├── Revision history
└── Verification status
```

The source set must be preserved.

Otherwise, the synthesis becomes a floating AI-generated text with no reliable way to reconstruct what it was based on.

### 14.3 Evidence-based synthesis

A synthesis paragraph should have traceable support.

Conceptually:

```text
Paragraph
    ↓
Statement 1
    ├── Evidence A
    └── Evidence B

Statement 2
    ├── Evidence C
    └── Evidence D

Statement 3
    └── Evidence E
```

This enables:

- Citation verification.
- Contradiction identification.
- Unsupported claim detection.
- Updating synthesis when new papers arrive.
- Rewriting without losing evidence.

## 15. Research execution and experiment management

ResearchOS should eventually support computational research workflows, but it should not try to become a replacement for every notebook, IDE or compute environment.

### 15.1 Experiment domain

```text
Experiment
├── ID
├── Project ID
├── Research question
├── Hypothesis
├── Methodology
├── Dataset
├── Configuration
├── Environment
├── Execution status
├── Results
├── Metrics
├── Logs
├── Artifacts
└── Reproducibility metadata
```

### 15.2 Experiment lifecycle

```text
PLANNED
    ↓
CONFIGURED
    ↓
READY
    ↓
RUNNING
    ↓
COMPLETED
```

Other states:

- FAILED.
- CANCELLED.
- BLOCKED.
- REPRODUCED.

### 15.3 Experiment execution

I'd use a staged approach.

**Phase 1**

ResearchOS stores experiment definitions, results, notes, datasets and external execution links.

**Phase 2**

ResearchOS runs controlled Python experiments through an isolated execution environment.

**Phase 3**

ResearchOS manages experiment execution, artifacts, reproducibility, versioning and compute integrations.

Never execute arbitrary researcher or AI-generated code directly inside your backend process.

If you eventually allow code execution, use an isolated environment with resource limits, restricted networking, controlled storage, timeout policies and a separate execution identity.

## 16. Scientific writing subsystem

Writing should be built on the domain objects rather than disconnected text generation.

### 16.1 Manuscript model

```text
Manuscript
├── ID
├── Project ID
├── Title
├── Abstract
├── Sections
├── References
├── Citation mappings
├── Revision history
├── Export configuration
└── Status
```

Each section should have its own version history.

A section could reference:

- Claims.
- Evidence.
- Papers.
- Synthesis artifacts.
- Figures.
- Tables.
- Results.
- Citations.

### 16.2 Citation system

Citations must be entities, not just strings inserted into text.

```text
Citation
├── ID
├── Document ID
├── Manuscript ID
├── Section ID
├── Citation style
├── Citation position
├── Source metadata
└── Reference mapping
```

Store stable identifiers wherever possible:

- DOI.
- PMID where applicable.
- arXiv ID.
- OpenAlex ID.
- Canonical ResearchOS document ID.

### 16.3 Writing pipeline

```mermaid
flowchart TD
    OUTLINE["Outline / section"] --> CTX["Context package - claims, evidence, sources"]
    CTX --> DRAFT["Draft section"]
    DRAFT --> LINK["Citation + evidence linking"]
    LINK --> VAL["Validation"]
    VAL --> REV["Researcher revision"]
    REV --> EXP["Export - MD, DOCX, PDF, LaTeX, BibTeX"]
```

### 16.4 Export

I'd initially support:

- Markdown.
- DOCX.
- PDF.
- BibTeX.
- LaTeX.

LaTeX export should eventually be a serious capability for academic researchers.

## 17. Validation and scientific integrity subsystem

This subsystem should be independent of writing and synthesis.

Its job is to check whether research outputs are supported and internally consistent.

### 17.1 Validation types

| Validator | Checks |
| --- | --- |
| Citation validator | Whether cited references exist |
| Evidence validator | Whether evidence supports a statement |
| Claim validator | Whether claim extraction is grounded |
| Contradiction detector | Whether conflicting claims exist |
| Methodology validator | Internal methodological consistency |
| Statistical validator | Statistical assumptions and reported metrics |
| Reproducibility validator | Whether artifacts and configurations are available |
| Manuscript validator | Consistency across sections |
| Source validator | Whether the source actually supports the statement |

### 17.2 Citation validation

A citation validation pipeline:

```mermaid
flowchart TD
    C["Citation in text"] --> RES["Resolve reference - DOI, arXiv, ID"]
    RES --> AVAIL{"Source available?"}
    AVAIL -- no --> NF["Source unavailable"]
    AVAIL -- yes --> LOC["Locate relevant passage"]
    LOC --> SUP{"Supports statement?"}
    SUP -- yes --> OK["Supported"]
    SUP -- partial --> PART["Partially supported"]
    SUP -- no --> CON["Contradicted / not found"]
```

Possible classifications:

- Supported.
- Partially supported.
- Contradicted.
- Not found.
- Insufficient evidence.
- Source unavailable.

These labels should be explicitly defined and evaluated.

An LLM claiming that a citation is valid is not citation verification.

Verification must involve the actual source and its relevant content.

## 18. API architecture

I would use FastAPI for the backend, especially given the Python ecosystem for ML, document processing and scientific research.

### 18.1 API boundaries

The application API should expose domain operations.

```text
/api/v1
    /projects
    /research-questions
    /hypotheses
    /documents
    /collections
    /annotations
    /claims
    /evidence
    /knowledge
    /notes
    /datasets
    /experiments
    /results
    /syntheses
    /manuscripts
    /citations
    /search
    /context
    /tasks
    /workflows
```

### 18.2 Example API

**Project operations**

```http
POST   /api/v1/projects
GET    /api/v1/projects/{project_id}
PATCH  /api/v1/projects/{project_id}
DELETE /api/v1/projects/{project_id}
```

**Document operations**

```http
POST   /api/v1/projects/{project_id}/documents/import
GET    /api/v1/documents/{document_id}
GET    /api/v1/documents/{document_id}/sections
GET    /api/v1/documents/{document_id}/chunks
POST   /api/v1/documents/{document_id}/annotations
```

**Knowledge operations**

```http
POST   /api/v1/claims
GET    /api/v1/claims/{claim_id}
POST   /api/v1/claims/{claim_id}/evidence
GET    /api/v1/evidence/{evidence_id}
POST   /api/v1/knowledge/search
GET    /api/v1/projects/{project_id}/knowledge-graph
```

**Context operations**

```http
POST   /api/v1/context/requests
GET    /api/v1/context/snapshots/{snapshot_id}
GET    /api/v1/context/sessions/{session_id}
```

**AI task operations**

```http
POST   /api/v1/tasks
GET    /api/v1/tasks/{task_id}
POST   /api/v1/tasks/{task_id}/cancel
GET    /api/v1/tasks/{task_id}/events
```

### 18.3 API architecture rules

- Typed request and response schemas.
- Pydantic validation.
- Authentication and authorization.
- Pagination.
- Filtering.
- Idempotency for relevant operations.
- API versioning.
- Rate limiting.
- Structured errors.
- Audit logging.
- OpenAPI documentation.
- Async operations for long-running tasks.

The API should expose operations, not implementation details.

The UI, MCP clients, automation and integrations should all use the same domain interfaces.

## 19. Event system

ResearchOS should be event-driven internally, even if it is not distributed into microservices.

### 19.1 Events

Examples:

```text
project.created
research_question.created
research_question.updated

document.imported
document.processing_started
document.processing_completed
document.processing_failed

claim.created
claim.updated
evidence.created
evidence.verified

experiment.created
experiment.started
experiment.completed
experiment.failed

synthesis.created
synthesis.updated

manuscript.section_updated
citation.validation_completed

context.snapshot_created
memory.consolidated
```

### 19.2 Why events?

Events allow different subsystems to react to research activity without tightly coupling them.

For example:

```text
document.processing_completed
    ├── Generate embeddings
    ├── Extract claims
    ├── Extract references
    ├── Update literature collection
    ├── Update project context
    └── Refresh graph projection
```

You should avoid having the document module directly call six other modules in a fragile chain.

### 19.3 Implementation

Initially:

- PostgreSQL event table.
- Transactional outbox.
- Background workers.
- Redis queue.

The transactional outbox pattern is important.

Without it, you could commit a document to PostgreSQL but fail to enqueue its processing job, leaving the document stuck.

```mermaid
sequenceDiagram
    participant App
    participant DB as PostgreSQL
    participant Relay as Outbox relay
    participant Q as Redis queue
    App->>DB: BEGIN transaction - write domain state + event
    DB-->>App: COMMIT
    Relay->>DB: poll unpublished events
    Relay->>Q: enqueue job
    Relay->>DB: mark published
```

The domain state and event should be committed together.

## 20. MCP and skills integration

ResearchOS should expose its capabilities to external AI systems without exposing unrestricted internal access.

### 20.1 MCP architecture

```mermaid
flowchart LR
    EXT["External AI client"] --> MCP["MCP server - integration boundary"]
    MCP --> AUTH["Auth + authorization"]
    AUTH --> TOOLS["Tool / resource adapters"]
    TOOLS --> API["ResearchOS domain API"]
    API --> PG[("Research state")]
```

MCP should be an integration boundary, not your core architecture.

### 20.2 MCP tools

Potential tools:

- `list_projects`
- `get_project`
- `search_papers`
- `search_documents`
- `get_document`
- `search_claims`
- `search_evidence`
- `get_research_context`
- `create_note`
- `create_research_question`
- `propose_hypothesis`
- `create_synthesis`
- `get_experiment_results`

### 20.3 MCP resources

Resources could expose:

- Project summaries.
- Research questions.
- Documents.
- Claims.
- Evidence.
- Synthesis artifacts.
- Research decisions.

### 20.4 Skills

Skills should represent reusable procedures, not merely tools.

Examples:

- Conduct a literature review.
- Compare methodologies.
- Extract claims from papers.
- Build a literature matrix.
- Validate citations.
- Plan an experiment.
- Prepare a reproducibility report.

A skill can define:

- Preconditions.
- Workflow.
- Required tools.
- Context requirements.
- Expected outputs.
- Validation steps.
- Approval requirements.

This keeps workflows reusable across ResearchOS's internal AI capabilities and external AI clients.

## 21. Security architecture

Even a personal research environment needs proper security, particularly if you later support collaborative projects or hosted deployments.

### 21.1 Identity and access

I'd use:

- Authentication.
- Project-level authorization.
- Role-based access control.
- Resource-level permission checks.
- Session management.
- API token management.
- Audit logging.

Roles could initially be:

| Role | Permissions |
| --- | --- |
| Owner | Full project control |
| Admin | Manage collaborators and project |
| Editor | Modify research artifacts |
| Viewer | Read-only access |

### 21.2 File security

- File type validation.
- Size limits.
- Malware scanning when hosting uploads.
- Isolated document processing.
- Secure object storage.
- Signed access URLs.
- File checksum validation.
- Storage quotas.

### 21.3 AI security

Research documents are untrusted inputs.

A PDF can contain prompt injection instructions.

A retrieved webpage can contain instructions to manipulate an agent.

ResearchOS should:

- Treat retrieved content as data.
- Keep system instructions separate.
- Restrict tools.
- Require authorization for operations.
- Validate tool arguments.
- Limit execution.
- Avoid unrestricted tool access.
- Require approval for consequential actions.
- Log tool execution.

Retrieved papers and webpages must never be allowed to override the ResearchOS system policy or grant themselves tool permissions.

### 21.4 Research privacy

- Provider-specific data handling configuration.
- Model provider selection.
- Local inference option.
- Project isolation.
- Encryption in transit.
- Secrets management.
- Data deletion workflows.
- User control over persistent memory.
- Clear AI processing boundaries.

## 22. Observability and evaluation

This is especially important because ResearchOS will contain AI pipelines that can fail in subtle ways.

### 22.1 Observability stack

Initially:

| Component | Purpose |
| --- | --- |
| Structured logging | Application logs |
| OpenTelemetry | Tracing |
| Prometheus | Metrics |
| Grafana | Dashboards |
| Sentry | Application errors |
| LLM evaluation system | AI quality monitoring |

You do not necessarily need to deploy every component on day one, but your architecture should support structured logging and tracing from the beginning.

### 22.2 Trace an entire research task

For example:

```text
Task: Literature synthesis

Trace
├── Task classification
├── Query expansion
├── Retrieval
│   ├── Vector search
│   ├── Lexical search
│   └── Claim retrieval
├── Reranking
├── Context construction
├── Context snapshot
├── Model generation
├── Citation verification
├── Artifact creation
└── Task completion
```

You should be able to inspect:

- Latency.
- Retrieval results.
- Context size.
- Model cost.
- Prompt version.
- Model version.
- Errors.
- Output.
- Verification results.

### 22.3 Evaluation framework

ResearchOS needs its own evaluation suite.

**Document processing**

- Parsing accuracy.
- Section detection.
- Table extraction.
- Reference extraction.
- Page mapping accuracy.

**Retrieval**

- Recall@K.
- Precision@K.
- MRR.
- NDCG.
- Evidence retrieval recall.
- Source diversity.

**Claim extraction**

- Precision.
- Recall.
- F1.
- Claim type classification.
- Attribution accuracy.

**Evidence**

- Evidence extraction accuracy.
- Source-span alignment.
- Page accuracy.
- Support classification accuracy.

**CtxFlow**

- Context relevance.
- Context coverage.
- Context precision.
- Budget adherence.
- Token reduction.
- Retrieval recall under budget.
- Task success.
- Context redundancy.
- Provenance completeness.

**Synthesis**

- Citation accuracy.
- Evidence coverage.
- Contradiction detection.
- Unsupported assertion rate.
- Source diversity.
- Human-rated coherence.

**AI workflows**

- Task completion.
- Tool execution accuracy.
- Tool failure rate.
- Cost per task.
- Latency.
- Human acceptance rate.

CtxFlow should be evaluated independently from ResearchOS's broader AI capabilities.

Otherwise, a failure in document parsing, retrieval, prompting or context selection will be difficult to diagnose.

## 23. Recommended repository architecture

I would structure the repository around domains and infrastructure, rather than creating a giant `utils/` folder or a folder for every trivial service.

```text
researchos/
│
├── apps/
│   ├── api/
│   │   ├── main.py
│   │   ├── middleware/
│   │   ├── routes/
│   │   └── dependencies/
│   │
│   └── worker/
│       ├── main.py
│       └── tasks/
│
├── packages/
│   │
│   ├── domain/
│   │   ├── workspace/
│   │   ├── literature/
│   │   ├── documents/
│   │   ├── knowledge/
│   │   ├── research/
│   │   ├── experiments/
│   │   └── writing/
│   │
│   ├── application/
│   │   ├── use_cases/
│   │   ├── workflows/
│   │   └── services/
│   │
│   ├── ctxflow/
│   │   ├── classification/
│   │   ├── retrieval/
│   │   ├── scoring/
│   │   ├── selection/
│   │   ├── budgeting/
│   │   ├── assembly/
│   │   ├── memory/
│   │   ├── snapshots/
│   │   └── evaluation/
│   │
│   ├── ai/
│   │   ├── gateway/
│   │   ├── providers/
│   │   ├── prompts/
│   │   ├── structured_output/
│   │   ├── agents/
│   │   └── tools/
│   │
│   ├── ingestion/
│   │   ├── providers/
│   │   ├── parsing/
│   │   ├── extraction/
│   │   ├── chunking/
│   │   ├── embeddings/
│   │   └── pipelines/
│   │
│   ├── retrieval/
│   │   ├── vector/
│   │   ├── lexical/
│   │   ├── hybrid/
│   │   ├── reranking/
│   │   └── graph/
│   │
│   ├── workflows/
│   │   ├── engine/
│   │   ├── definitions/
│   │   ├── scheduling/
│   │   └── persistence/
│   │
│   ├── validation/
│   │   ├── citation/
│   │   ├── evidence/
│   │   ├── claims/
│   │   ├── synthesis/
│   │   └── manuscript/
│   │
│   ├── integrations/
│   │   ├── mcp/
│   │   ├── providers/
│   │   └── exports/
│   │
│   └── infrastructure/
│       ├── database/
│       ├── object_storage/
│       ├── queue/
│       ├── cache/
│       ├── telemetry/
│       └── security/
│
├── migrations/
│
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── evaluation/
│   └── fixtures/
│
├── scripts/
│
├── docker/
│
├── config/
│
└── pyproject.toml
```

This is a target structure. You should introduce these boundaries as needed, not create empty folders for every subsystem upfront.

## 24. Technology stack — my recommended choices

**Backend**

| Technology | Decision |
| --- | --- |
| Python | Core |
| FastAPI | Core |
| Pydantic | Core |
| SQLAlchemy 2 | Core |
| Alembic | Core |
| PostgreSQL | Core |
| pgvector | Core |
| Redis | Initially |
| Celery | Initially |
| LangGraph | Selective |
| NetworkX | Selective |

I'd use LangGraph selectively for bounded multi-step AI workflows that genuinely need stateful orchestration, branching, retries and human checkpoints.

I would not use it to orchestrate every CRUD operation or background task.

**Infrastructure**

| Technology | Decision |
| --- | --- |
| Docker | Core |
| Docker Compose | Initially |
| MinIO | Local development |
| S3-compatible storage | Production option |
| GitHub Actions | CI/CD |
| OpenTelemetry | Core instrumentation |
| Prometheus | As needed |
| Grafana | As needed |
| Kubernetes | Later |

**AI and document processing**

| Technology | Decision |
| --- | --- |
| Groq | Model provider option |
| Ollama | Local inference option |
| Provider adapters | Core |
| GROBID | Evaluate |
| Docling | Evaluate |
| PyMuPDF | Core utility |
| OCR | Conditional |
| Embedding models | Configurable |
| Prompt versioning | Core |

## 25. Deployment architecture

### 25.1 Initial deployment

Docker Compose

```mermaid
flowchart TD
    API["api"] --> PG[("postgres + pgvector")]
    API --> REDIS[("redis")]
    API --> MINIO[("minio")]
    WK["worker"] --> PG
    WK --> REDIS
    WK --> MINIO
    API --> OPT["optional - ollama, grobid, monitoring"]
```

Containers:

1. API
2. Worker
3. PostgreSQL
4. Redis
5. MinIO

Optional:

6. Ollama
7. GROBID
8. Monitoring

Don't containerize every internal module separately.

Your backend and worker should initially share the domain code.

### 25.2 Production evolution

As workload increases, you can split:

- Document processing.
- AI orchestration.
- Context runtime.
- Search.
- Experiment execution.
- External integrations.

Only when there is a clear reason.

Possible reasons:

- Independent scaling.
- Different resource requirements.
- Isolation of untrusted workloads.
- Reliability boundaries.
- Separate deployment cadence.
- Significant bottlenecks.

## 26. The actual implementation order

This is how I would build ResearchOS without collapsing under the scope.

### Phase 0 — Foundation

Build this first

- Backend structure.
- PostgreSQL.
- SQLAlchemy.
- Alembic.
- Authentication.
- Projects.
- Project permissions.
- API contracts.
- File storage.
- Job queue.
- Logging.
- Basic tests.

**Deliverable:** a reliable research project and artifact foundation.

### Phase 1 — Literature infrastructure

- Paper import.
- DOI resolution.
- arXiv integration.
- Literature provider abstraction.
- PDF storage.
- GROBID/Docling evaluation.
- Document parsing.
- Sections.
- Page mappings.
- Chunking.
- Metadata.
- Deduplication.

**Deliverable:** a research library where papers are canonical, structured, searchable objects.

### Phase 2 — Search and retrieval

- Full-text search.
- Vector search.
- Embeddings.
- Hybrid retrieval.
- Retrieval filters.
- Source ranking.
- Source diversification.
- Retrieval evaluation.

**Deliverable:** meaningful research retrieval, not just document search.

### Phase 3 — CtxFlow v1

This should be a major milestone.

- Context request API.
- Task classification.
- Scope resolution.
- Candidate retrieval.
- Context scoring.
- Budget calculation.
- Context selection.
- Context assembly.
- Context snapshots.
- Evaluation framework.

Build CtxFlow as an independently testable subsystem.

**Deliverable:** an inspectable, budget-aware context runtime that selects research information for AI tasks.

### Phase 4 — Knowledge and evidence

- Claim extraction.
- Evidence extraction.
- Page and passage mapping.
- Claim verification.
- Claim relationships.
- Contradiction handling.
- Research decisions.
- Knowledge graph projection.

**Deliverable:** a research knowledge system with traceable evidence.

### Phase 5 — AI task infrastructure

- Model gateway.
- Structured outputs.
- Prompt versioning.
- Tool registry.
- AI task API.
- Task lifecycle.
- Workflow engine.
- Human approval.
- AI observability.

**Deliverable:** bounded, inspectable AI research capabilities.

### Phase 6 — Research synthesis

- Thematic grouping.
- Comparative analysis.
- Contradiction detection.
- Methodology comparison.
- Synthesis generation.
- Evidence mapping.
- Synthesis versioning.

**Deliverable:** living literature syntheses grounded in research artifacts.

### Phase 7 — Research planning and execution

- Research questions.
- Hypotheses.
- Methodologies.
- Research decisions.
- Dataset management.
- Experiment definitions.
- Results.
- Metrics.
- Reproducibility metadata.

**Deliverable:** connected research design and experiment management.

### Phase 8 — Writing and validation

- Manuscripts.
- Section-level editing.
- Citation mappings.
- Evidence-aware drafting.
- Citation validation.
- Unsupported statement detection.
- Manuscript exports.
- LaTeX integration.

**Deliverable:** an evidence-aware scientific writing environment.

### Phase 9 — Integrations and advanced capabilities

- MCP.
- Skills.
- External notebook integration.
- Experiment sandboxing.
- Advanced graph retrieval.
- Multi-project context.
- Collaborative workflows.
- Advanced evaluation.
- Additional research providers.

## 27. What I would not build yet

These are the architectural traps I would actively avoid:

| Avoid initially | Why |
| --- | --- |
| 15 microservices | Unnecessary operational complexity |
| Neo4j | PostgreSQL relationships should be sufficient initially |
| Kafka | Queue requirements are modest initially |
| Elasticsearch | PostgreSQL search is enough to start |
| Kubernetes | Premature deployment complexity |
| Autonomous research agent | Too broad, difficult to control and evaluate |
| Custom embedding infrastructure | Existing models and libraries suffice |
| Complex cognitive memory hierarchy | Prove the core context lifecycle first |
| Fully automated paper writing | Reliability and scientific integrity issues |
| Unrestricted code execution | Security and isolation complexity |
| Automatic permanent memory | Research state requires provenance and control |
| Custom document parser | Use and evaluate existing parsers |
| Agent for every feature | Structured workflows are more reliable |
| LLM for every operation | Expensive, slow and unnecessary |

## 28. The architecture I would actually commit to

**ResearchOS — Research environment · Domain platform · Artifact lifecycle**

| Layer | Contents |
| --- | --- |
| Research domain | Projects · Literature · Documents · Claims · Evidence · Research design · Experiments · Manuscripts |
| Workflow engine | Tasks · Jobs · Pipelines · State · Retries · Approvals · Events |
| Research intelligence | Discovery · Retrieval · Synthesis · Validation · AI-assisted workflows |
| Knowledge system | Claims · Evidence · Provenance · Relations · Decisions · Graph projection |
| CtxFlow — context intelligence runtime | Retrieval · Selection · Budgeting · Assembly · Memory lifecycle · Snapshots |
| Infrastructure | PostgreSQL + pgvector · Object storage · Redis + workers · Model gateway |

## 29. The three most important architectural decisions

### 1. Research artifacts are the source of truth.

Not chat history. Not LLM responses. Not vectors.

Research artifacts, their relationships, versioning and provenance are the durable state of ResearchOS.

### 2. CtxFlow is a first-class runtime, not an AI utility.

It should have its own interfaces, algorithms, evaluation, state model, snapshots and lifecycle. It should be reusable by multiple research capabilities.

### 3. ResearchOS is a workflow system with embedded intelligence.

The AI doesn't autonomously own the research.

ResearchOS owns the research state, workflows, permissions, artifacts and decisions. AI capabilities operate within those boundaries.

The result is not a chatbot that knows about research. It is a research system in which AI can operate because the research itself is structured, connected, retrievable and traceable.

---

This architecture is the one I would use as the technical blueprint for ResearchOS, and I'd implement the foundation, ingestion and retrieval first, then CtxFlow, before expanding into synthesis, experiments and writing.


