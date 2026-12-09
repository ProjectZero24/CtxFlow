# ResearchOS — Detailed Product, UX & Frontend Design Specification

> **Vision:** an integrated research workstation for conducting research end-to-end.

ResearchOS should be closer to a scientific workbench, research IDE, and integrated knowledge environment than a conversational AI application.

The inspiration behind the workstation feel is an integrated environment such as Prism: a cohesive workspace in which tools, documents, and workflows coexist. ResearchOS takes that philosophy and applies it to the entire research lifecycle, not just scientific writing.

The researcher should be able to enter a project, discover literature, read papers, collect evidence, formulate hypotheses, analyse datasets, run experiments, synthesize findings, draft a manuscript, validate claims, and produce deliverables without having research context fragmented across applications.

**Reference concepts**

> **Research workstation** — Persistent workspace, multiple surfaces, research-first interaction.
>
> **Evidence-first reading** — Paper, annotations, claims, evidence and provenance in one environment.
>
> **Knowledge workspace** — Relationships, claims, observations and research context.
>
> **Research execution** — Datasets, analysis, experiments, charts and reproducible outputs.

This specification is intended to guide Copilot and frontend implementation, not merely describe a landing-page redesign.

## Table of contents

- [1. Product philosophy](#1-product-philosophy)
- [2. The research lifecycle](#2-the-research-lifecycle)
- [3. Application shell — the workstation](#3-application-shell--the-workstation)
- [4. The individual ResearchOS workspaces](#4-the-individual-researchos-workspaces)
  - [4.1 Project Overview — the research control room](#41-project-overview--the-research-control-room)
  - [4.2 Literature Workspace — discovery, import and management](#42-literature-workspace--discovery-import-and-management)
  - [4.3 Paper Reading Workspace — PDF as a first-class object](#43-paper-reading-workspace--pdf-as-a-first-class-object)
  - [4.4 Knowledge Workspace — claims, evidence, observations and graph](#44-knowledge-workspace--claims-evidence-observations-and-graph)
  - [4.5 Research Design Workspace](#45-research-design-workspace)
  - [4.6 Dataset Workspace — data exploration](#46-dataset-workspace--data-exploration)
  - [4.7 Analysis Workspace — a scientific analysis environment](#47-analysis-workspace--a-scientific-analysis-environment)
  - [4.8 Experiment Workspace — reproducibility](#48-experiment-workspace--reproducibility)
  - [4.9 Writing Workspace — manuscripts, reports and LaTeX](#49-writing-workspace--manuscripts-reports-and-latex)
  - [4.10 Citation & Reference Workspace](#410-citation--reference-workspace)
  - [4.11 Validation Workspace — research integrity](#411-validation-workspace--research-integrity)
- [5. AI interaction — integrated intelligence, not chatbot-first](#5-ai-interaction--integrated-intelligence-not-chatbot-first)
- [6. CtxFlow Inspector — making memory/context visible](#6-ctxflow-inspector--making-memorycontext-visible)
- [7. Agent and task execution workspace](#7-agent-and-task-execution-workspace)
- [8. MCP, integrations and tool management](#8-mcp-integrations-and-tool-management)
- [9. Design system — how ResearchOS should look](#9-design-system--how-researchos-should-look)
- [10. Recommended frontend packages — detailed stack](#10-recommended-frontend-packages--detailed-stack)
- [11. How I'd actually organize the frontend](#11-how-id-actually-organize-the-frontend)
- [12. The UI package installation strategy](#12-the-ui-package-installation-strategy)
- [13. The implementation roadmap I'd give Copilot](#13-the-implementation-roadmap-id-give-copilot)

## 1. Product philosophy

### What ResearchOS is

ResearchOS is a persistent, multi-surface, AI-assisted research environment that integrates the research lifecycle through connected artifacts, workflows, tools, and contextual intelligence.

It should be built around five principles:

1. **Research is the primary interaction.** The researcher works with papers, graphs, datasets, experiments and documents. Chat is a contextual tool.
2. **Everything is interconnected.** A claim can link to evidence, a paper, a dataset, an experiment, a hypothesis and a manuscript.
3. **Context is inspectable.** The researcher can understand what CtxFlow retrieved, why it was selected, what was excluded and how context is allocated.
4. **AI is integrated into the environment.** The AI can operate on selected artifacts and workflows rather than being a separate chat destination.
5. **The environment is persistent.** Sessions, decisions, annotations, evidence, outputs and research state survive interruptions.

### What it should not be

- Not a ChatGPT clone with a sidebar.
- Not an admin dashboard filled with statistics.
- Not a collection of disconnected AI tools.
- Not an autonomous agent that silently makes research decisions.
- Not a replacement for every specialist scientific application.

## 2. The research lifecycle

The entire product should revolve around a connected workflow.

| # | Stage | Activities |
| - | ----- | ---------- |
| 1 | **Discover** | Search · Explore · Import · Organize |
| 2 | **Read & Extract** | PDF · Annotations · Claims · Evidence |
| 3 | **Synthesize & Understand** | Knowledge · Graphs · Contradictions · Gaps |
| 4 | **Plan & Design** | Questions · Hypotheses · Methodology |
| 5 | **Execute & Analyze** | Data · Experiments · Notebooks · Results |
| 6 | **Write & Produce** | Manuscript · LaTeX · Reports · Figures |
| 7 | **Validate & Publish** | Verification · Citations · Reproducibility · Export |

These are not seven isolated applications. They are connected modes of working within the same project.

## 3. Application shell — the workstation

The shell should remain consistent regardless of what research task the user is performing.

### Proposed layout

#### A. Global top bar

Persistent across the entire application.

Contains:

- ResearchOS logo / workspace identity.
- Current project selector.
- Workspace tab navigation.
- Global search.
- Command palette shortcut.
- Background task indicator.
- Context engine status.
- Settings and profile.

Example:

```text
ResearchOS  │  Project: Context-Aware Retrieval  │  Search…
Literature · Knowledge · Analysis · Writing · Tasks
```

The top bar should be compact. It should not occupy the visual space of a landing page.

#### B. Left navigation — project structure

The left panel should act as the research project's explorer.

```text
PROJECT EXPLORER
Context-Aware Retrieval
├── Literature
│   ├── Imported Papers
│   ├── Reading Queue
│   └── Collections
├── Knowledge
│   ├── Claims
│   ├── Evidence
│   ├── Graph
│   └── Observations
├── Research
│   ├── Questions
│   ├── Hypotheses
│   └── Methodology
├── Data
│   ├── Datasets
│   ├── Analysis
│   └── Experiments
└── Documents
    ├── Drafts
    ├── Reports
    └── Exports
```

*Illustrative explorer. The project hierarchy should be backed by actual research objects and permissions, not a fake file tree.*

##### Navigation behaviour

- Expand/collapse sections.
- Open research artifacts.
- Drag artifacts into supported collections or workflows where appropriate.
- Search within the project.
- Create new research objects.
- Context menus for supported operations.
- Track recent artifacts.
- Pin frequently used workspaces.

**Package recommendation:** build this with shadcn/ui, Lucide and your own project-explorer components. Don't install an entire IDE framework to reproduce a tree view.

#### C. Workspace tabs — the actual working environment

This is a key part of the Prism-like experience.

When a researcher opens:

- A paper.
- A claim.
- The knowledge graph.
- A dataset.
- An experiment.
- A manuscript.

It should open as a working surface inside the project.

Example:

```text
Overview │ Paper: RAG Survey │ Claim Graph │ Dataset Analysis
```

Workspace tabs should allow:

- Switching without losing state.
- Closing and reopening surfaces.
- Persisting layout where feasible.
- Navigating between related artifacts.
- Restoring the project workspace.

**Package:** `react-resizable-panels` for the pane layout, custom tab state and routing for workspace management.

#### D. Main working canvas

The central area is not permanently a chat. It is a surface that adapts to the artifact.

| Active surface  | Main canvas                       |
| --------------- | --------------------------------- |
| Literature      | Paper browser / reading workspace |
| Knowledge       | Interactive graph                 |
| Claim           | Claim and evidence view           |
| Dataset         | Data explorer                     |
| Analysis        | Notebook / analytical workspace   |
| Writing         | Manuscript editor                 |
| Research design | Hypothesis and methodology editor |
| Experiment      | Experiment tracking view          |
| Overview        | Project activity and research map |

The canvas should be the largest region of the application.

#### E. Right inspector — context-aware intelligence

This is one of the most important elements of the workstation. The inspector should change according to the selected object.

| Selection   | Inspector content                           |
| ----------- | ------------------------------------------- |
| Paper       | Metadata, tags, extraction status, notes    |
| Claim       | Confidence, evidence, provenance, relations |
| Evidence    | Source passage, page, extraction metadata   |
| Graph node  | Node properties, neighbors, relations       |
| Dataset     | Schema, dimensions, profile, issues         |
| Experiment  | Parameters, execution state, results        |
| Manuscript  | Citations, comments, writing checks         |
| Task        | Agent status, execution details, outputs    |

This means the researcher can select something in the main canvas and inspect it without leaving their workflow.

**Package:** custom panel with shadcn/ui, resizable panels and contextual data components.

## 4. The individual ResearchOS workspaces

### 4.1 Project Overview — the research control room

**Purpose:** understand the state of research, not display dashboard vanity metrics.

The overview should answer:

- What am I researching?
- What is my current research objective?
- What have I done?
- What needs attention?
- What is the next meaningful action?
- What research artifacts have changed recently?

#### Components

```text
RESEARCH OBJECTIVE
Context-aware retrieval for LLM agents
Investigate mechanisms for managing and allocating context to improve grounding and agent efficiency.

LITERATURE      CLAIMS        EXPERIMENTS     DRAFT
38              126           4               3
Indexed papers  Extracted…    Tracked…        Active documents

RECENT ACTIVITY
Imported: Selective Context Retrieval — Paper indexed and evidence extracted
Claim graph updated — 6 new relationships identified
Experiment 04 completed — Results ready for analysis
```

*Illustrative data only. These numbers are not real project statistics.*

#### Overview modules

- Research objective.
- Research progress / milestones.
- Recent activity.
- Pending review items.
- Latest papers.
- Current hypotheses.
- Experiment status.
- Research task queue.
- Latest artifacts.
- Context activity summary.

#### Example interaction

A researcher opens ResearchOS.

Instead of:

> Hi! What can I help you research today?

They see:

- Current research objective.
- A recently edited paper.
- An incomplete literature comparison.
- A pending evidence verification task.
- An experiment awaiting analysis.
- A quick command to continue their last research session.

The interface should invite them to continue working.

### 4.2 Literature Workspace — discovery, import and management

This should be a fully functional literature workspace.

#### A. Literature discovery

Provide a search surface that supports:

- arXiv.
- Semantic Scholar.
- Crossref, where appropriate.
- OpenAlex, where appropriate.
- DOI lookup.
- Local paper imports.
- Web research through configured tools.

The discovery surface should not be just an input box and AI-generated summaries.

#### Proposed layout

```text
LITERATURE
Discovery: "Context management for language model agents"
Filters: Year · Venue · Author · Open access

2025 · PAPER
Context Management for LLM Agents
Example paper result with abstract, metadata, source and import action.
[View] [Import] [Add to collection]

2024 · PAPER
Memory and Retrieval in Autonomous Agents
Example result showing the paper as a research artifact.
[View] [Import] [Add to collection]
```

*Illustrative UI, not actual search results.*

#### B. Literature matrix

This is more useful than merely listing papers. Researchers should be able to compare multiple papers along dimensions such as:

| Paper   | Method              | Dataset   | Main findings | Limitations  |
| ------- | ------------------- | --------- | ------------- | ------------ |
| Paper A | Retrieval strategy  | Dataset A | Finding A     | Limitation A |
| Paper B | Memory architecture | Dataset B | Finding B     | Limitation B |
| Paper C | Context compression | Dataset C | Finding C     | Limitation C |

The fields should be customizable.

#### Functional requirements

- Select multiple papers.
- Generate comparison tables grounded in the imported papers.
- Edit extracted fields.
- Link comparison rows to evidence.
- Export the matrix.
- Filter and sort.
- Create custom comparison schemas.
- View extraction confidence or missing fields.

#### Packages

| Package          | Purpose                            |
| ---------------- | ---------------------------------- |
| TanStack Table   | Comparison and literature matrices |
| TanStack Virtual | Large collections                  |
| shadcn/ui        | Filters, selection, dialogs        |
| cmdk             | Quick actions                      |
| React-PDF        | Document viewing                   |

### 4.3 Paper Reading Workspace — PDF as a first-class object

This should be one of the best-developed experiences in ResearchOS.

#### Proposed layout

```text
PAPER READER — Page 6 / 18
DOCUMENT: Selective Context Retrieval

3. Methodology
The proposed method retrieves relevant contextual information using a combination of relevance scoring and context selection…

▸ Selected passage
The selection strategy aims to minimize irrelevant context while preserving information relevant to the task.

4. Evaluation
The method is evaluated across a range of benchmarks…

INSPECTOR
Selected passage

ACTIONS
Extract claim · Create observation · Add annotation · Ask about passage · Link to hypothesis

LINKED CLAIMS
Claim 014 · Claim 026
```

*Illustrative layout. The real PDF content, selection and page position would be interactive.*

#### Reading features

- PDF rendering.
- Page navigation.
- Text selection.
- Highlights.
- Annotations.
- Bookmarks.
- Extracted claims.
- Evidence creation.
- Source-linked observations.
- Ask about selected text.
- Link passage to claims, hypotheses, methodology or other papers.
- Citation metadata.
- PDF search.
- Document outline.

#### Contextual actions

When a researcher selects a passage, the selection becomes the target of an action, not merely text submitted to a chatbot.

- **Extract claim** — turn a passage into a traceable claim.
- **Create observation** — record a research insight.
- **Link to graph** — connect to existing knowledge.
- **Ask about selection** — use the passage as contextual input.

#### Example

The researcher highlights a methodology paragraph.

They click **Extract claim**.

ResearchOS proposes:

- Claim text.
- Claim type.
- Evidence passage.
- Source document.
- Page.
- Extraction method.
- Confidence, if meaningful and calibrated.
- Links to existing claims.

The researcher accepts, edits or rejects the proposed claim.

The accepted claim becomes a research object and is connected to the original passage.

#### Packages

- `react-pdf` — PDF rendering.
- `pdfjs-dist` — PDF.js functionality where direct integration is needed.
- `Tiptap` — annotations or associated notes, not PDF rendering itself.
- `shadcn/ui` — selection menus, inspector, actions.
- `Floating UI` — positioning contextual selection controls.

I'd first evaluate React-PDF rather than building a PDF renderer from scratch.

### 4.4 Knowledge Workspace — claims, evidence, observations and graph

This is where CtxFlow and ResearchOS become visibly different from conventional research managers.

The Knowledge workspace should not be a single graph page. It should have multiple ways of interacting with the knowledge layer:

- Graph.
- Claims.
- Evidence.
- Observations.
- Contradictions.
- Relationships.
- Knowledge exploration.

#### A. Claim explorer

A sortable, filterable, searchable claim collection.

| Claim                                              | Source  | Status       | Relationships |
| -------------------------------------------------- | ------- | ------------ | ------------- |
| Retrieval quality varies with context selection    | Paper A | Supported    | 4             |
| Context compression may introduce information loss | Paper B | Mixed        | 6             |
| Memory retrieval improves task continuity          | Paper C | Needs review | 3             |

*Illustrative records.*

The claim explorer should support:

- Claim types.
- Source filters.
- Review status.
- Support / contradict / qualify relationships.
- Provenance.
- Confidence metadata, where justified.
- Tags.
- Full-text search.
- Grouping by topic, paper or research question.
- Bulk operations.

#### B. Evidence explorer

Evidence should be a distinct object.

An evidence object should contain:

- Source document.
- Page or location.
- Original passage.
- Claim it supports or challenges.
- Context surrounding the passage.
- Extraction information.
- Researcher annotations.
- Link to the PDF.

```text
EVIDENCE OBJECT
Evidence E-043
Source: Selective Context Retrieval · Page 6

Original passage
> Context selection aims to retain relevant information while minimizing unnecessary content within the model's input.

LINKED CLAIM
Claim 014 — Retrieval strategy affects the composition of model context.

[Open source] [Inspect claim] [Add annotation]
```

#### C. Graph explorer

The graph should be a genuinely interactive knowledge environment.

Graph objects might include:

- Paper.
- Claim.
- Evidence.
- Research question.
- Hypothesis.
- Observation.
- Dataset.
- Experiment.
- Method.
- Research decision.

Relationships might include:

- Supports.
- Contradicts.
- Qualifies.
- Derived from.
- Cites.
- Tests.
- Related to.
- Observed in.
- Depends on.

##### Graph interactions

- Select node.
- Expand neighbors.
- Collapse subgraphs.
- Search nodes.
- Filter by node type.
- Filter by relation.
- Trace provenance.
- Focus on a claim.
- Group by paper, theme or research question.
- Zoom and pan.
- Navigate to the source artifact.
- Create relationships through explicit interactions.
- Save graph views.
- View the graph in different layouts.

##### Example workflow

A researcher opens a claim.

They click **Explore connections**.

The graph opens centered on that claim.

```text
CLAIM
Selective retrieval can improve context relevance.
│
├── Supports → Evidence from Paper A
├── Qualifies → Evidence from Paper B
├── Related → Claim 022
└── Derived from → Observation 008
```

*Illustrative relationship diagram, not a graph renderer.*

The graph is a navigation and reasoning aid, not an assertion that every relationship is objectively true.

##### Graph package

Use XYFlow (React Flow).

| Package                            | Role                                                           |
| ---------------------------------- | -------------------------------------------------------------- |
| `@xyflow/react`                    | Interactive graph canvas                                       |
| `dagre`                            | Hierarchical graph layouts                                     |
| `elkjs`                            | More complex automated layouts                                 |
| `@xyflow/react` built-in utilities | Graph interaction, custom nodes, edges and viewport management |

Start with XYFlow and one layout engine, preferably Dagre for a simple first implementation. Add ELK only if the graph layout requirements justify it. Graph state and graph semantics must remain backend/domain-independent.

### 4.5 Research Design Workspace

The researcher should have a place to develop the research itself. This isn't a generic task manager.

#### Research questions

A research question object:

- Question.
- Motivation.
- Related literature.
- Scope.
- Research objectives.
- Status.
- Associated hypotheses.
- Associated methodology.

#### Hypotheses

Hypothesis objects:

- Hypothesis statement.
- Rationale.
- Supporting evidence.
- Contradicting evidence.
- Proposed tests.
- Status.
- Related research questions.

#### Methodology

Methodology workspace:

- Experimental design.
- Data sources.
- Variables.
- Evaluation criteria.
- Baselines.
- Methods.
- Constraints.
- Limitations.

#### Example

```text
RESEARCH QUESTION
Can adaptive context allocation improve evidence grounding while reducing token consumption?

HYPOTHESIS H-003
An adaptive retrieval strategy can improve evidence relevance per token compared with a fixed retrieval budget.

PROPOSED EVALUATION
- Compare fixed-budget and adaptive retrieval.
- Measure evidence relevance and answer quality.
- Measure token usage.
- Track retrieval latency.
- Evaluate across a predefined benchmark.

LINKED ARTIFACTS
12 papers · 8 claims · 2 experiments
```

*Example of a hypothetical research hypothesis and evaluation design.*

#### Features

- Research-question editor.
- Hypothesis management.
- Methodology builder.
- Experimental planning.
- Link research objects.
- AI-assisted proposal generation.
- Researcher approval.
- Version history.
- Research decision log.

#### AI interaction

Instead of:

> Chat with AI about methodology.

The researcher selects the hypothesis and invokes **Review experimental design**.

The AI produces a structured review:

- Potential confounders.
- Missing baselines.
- Measurement concerns.
- Alternative methods.
- Evaluation gaps.

Each item should link to relevant literature or be clearly marked as model-generated reasoning that still requires verification.

### 4.6 Dataset Workspace — data exploration

This should enable a researcher to import and inspect data within the research project.

#### Dataset import

Support progressively:

- CSV.
- Excel.
- JSON.
- Parquet.
- SQLite.
- Potentially other structured formats.

The import workflow:

1. Select or upload dataset.
2. Detect format.
3. Preview data.
4. Inspect schema.
5. Profile columns.
6. Identify missing values.
7. Detect potential anomalies.
8. Save dataset artifact.

#### Dataset profile

**Dataset: Experimental Results**

**ROWS:** 12,480 · **COLUMNS:** 14

| Column        | Type    | Missing |
| ------------- | ------- | ------- |
| experiment_id | String  | 0%      |
| accuracy      | Float   | 0.3%    |
| token_count   | Integer | 0%      |
| latency_ms    | Float   | 1.2%    |

*Illustrative dataset profile.*

#### Data explorer

- Sort.
- Filter.
- Search.
- Column visibility.
- Row selection.
- Data preview.
- Export.
- Profile.
- Charts.
- Transformation history.

#### Packages

| Package          | Role                                          |
| ---------------- | --------------------------------------------- |
| TanStack Table   | Data grid foundation                          |
| TanStack Virtual | Efficient large-row rendering                 |
| Recharts         | Standard charts                               |
| Apache ECharts   | More advanced charts, if required             |
| `react-dropzone` | File import UX, if needed                     |
| `Papa Parse`     | CSV parsing in browser for suitable workflows |

Avoid trying to turn the browser into a full data-processing engine. Larger datasets should be profiled and processed by the backend or a dedicated analytical engine.

### 4.7 Analysis Workspace — a scientific analysis environment

This should support actual analytical workflows rather than just generating charts from AI prompts.

#### The analysis workspace

A researcher should be able to:

- Explore datasets.
- Run analysis.
- Generate plots.
- Compare experiment results.
- Perform statistical analysis.
- Record analysis decisions.
- Save reproducible analytical artifacts.

#### Example workspace

**Analysis Notebook** — *Saved*

**Cell 01 · Markdown**

> Retrieval strategy comparison
>
> Compare the token cost and evidence relevance across retrieval configurations.

**Cell 02 · Code**

```python
results.groupby("strategy").agg({
    "token_count": "mean",
    "relevance": "mean",
    "latency_ms": "mean",
})
```

**Cell 03 · Output**

> Results table · Visualization · Statistics

Outputs should be linked to the source dataset and execution.

*Illustrative notebook interface.*

#### Notebook strategy

I would not build a Jupyter replacement in your first version. There are two practical approaches:

**Option A — lightweight native analysis cells**

- Markdown cells.
- SQL cells.
- Python cells.
- Output cells.
- Charts and tables.
- Saved execution results.

This is simpler, but building secure execution, dependency management, state persistence and kernel isolation can become substantial work.

**Option B — integrate a notebook runtime**

- Connect to Jupyter infrastructure.
- Render notebook content.
- Manage execution.
- Store notebook artifacts.
- Integrate notebook results with ResearchOS research objects.

I'd prioritize dataset profiling, SQL/Python analysis workflows and reproducible experiment artifacts before implementing a full notebook runtime.

#### Candidate packages

| Package                    | Role                                            |
| -------------------------- | ----------------------------------------------- |
| `@jupyterlab/services`     | Communicate with Jupyter services               |
| `@jupyterlab/notebook`     | Notebook infrastructure, if integrating Jupyter |
| `react-markdown`           | Markdown output                                 |
| `react-syntax-highlighter` | Code display                                    |
| Recharts                   | Analytical charts                               |
| TanStack Table             | Results tables                                  |

JupyterLab packages are substantial and version-sensitive. I'd integrate the notebook ecosystem only when its execution and collaboration requirements are clear.

### 4.8 Experiment Workspace — reproducibility

Experiments should be first-class research artifacts.

#### Experiment record

- Experiment name.
- Research question.
- Hypothesis.
- Method.
- Dataset version.
- Parameters.
- Model.
- Environment.
- Execution status.
- Metrics.
- Results.
- Logs.
- Artifacts.
- Researcher notes.

#### Experiment comparison

| Metric             | Baseline | Adaptive |
| ------------------ | -------- | -------- |
| Evidence relevance | 0.72     | 0.81     |
| Tokens             | 4,200    | 2,800    |
| Latency            | 1.4 s    | 1.2 s    |

*Hypothetical results; illustrative comparison only.*

#### Features

- Create experiment.
- Duplicate experiment configuration.
- Run.
- Pause or cancel supported executions.
- Compare experiments.
- Track metrics.
- Store artifacts.
- Link experiments to hypotheses.
- Generate summaries.
- Track failures.
- Export results.

#### Package recommendation

For the initial ResearchOS implementation:

- Build a custom experiment registry and results UI.
- Store experiment metadata in PostgreSQL.
- Store artifacts in suitable storage.
- Use backend workers for execution.
- Evaluate MLflow integration later if experiment tracking becomes sufficiently complex.

Don't introduce MLflow just to display a metrics table.

### 4.9 Writing Workspace — manuscripts, reports and LaTeX

Writing should be a native workspace, not an export-only feature.

#### Document types

- Literature reviews.
- Research proposals.
- Papers.
- Technical reports.
- Seminar reports.
- Experiment reports.
- Research notes.
- LaTeX manuscripts.

#### Proposed writing workspace

```text
Literature Review — Draft 03

Context Management in LLM Agents

1. Introduction
Context management has emerged as an important challenge in designing language model agents, particularly as systems increasingly operate over long-lived tasks…

2. Retrieval and Context Selection
Recent research investigates the role of selective retrieval, memory, context compression and prioritization…
[Citation inserted · Paper A]

3. Existing Limitations
The literature presents several unresolved trade-offs…

WRITING INSPECTOR
References: Paper A · Paper B · Paper C
Actions: Insert citation · Check evidence · Review paragraph · Find related claims
```

*Illustrative writing environment.*

#### Editor requirements

- Structured document.
- Markdown support.
- Rich-text editing.
- Citation insertion.
- Bibliography.
- Inline comments.
- Section navigation.
- Revision history.
- Tables.
- Images and figures.
- Equation support.
- LaTeX support.
- Export.

#### Tiptap vs CodeMirror vs Monaco

| Package      | Best use                                     |
| ------------ | -------------------------------------------- |
| Tiptap       | Rich-text scientific document editing        |
| CodeMirror 6 | Lightweight LaTeX / Markdown / code editing  |
| Monaco       | IDE-like code and advanced technical editing |

I'd use Tiptap for the primary document experience and CodeMirror for LaTeX source editing if required.

I wouldn't use Monaco as the default manuscript editor.

#### LaTeX support

Possible architecture:

- LaTeX source editor.
- Build pipeline.
- Compilation logs.
- PDF preview.
- Citation management.
- Template support.
- Artifact export.

Candidate packages:

| Package      | Purpose                              |
| ------------ | ------------------------------------ |
| CodeMirror 6 | LaTeX editing                        |
| `react-pdf`  | PDF preview                          |
| KaTeX        | Mathematical rendering               |
| Pandoc       | Backend conversion                   |
| Tectonic     | LaTeX compilation, where appropriate |

Pandoc and Tectonic are backend tooling, not frontend UI packages.

### 4.10 Citation & Reference Workspace

This should not be hidden inside the manuscript editor. The citation system should be shared across the project.

#### Reference record

- Title.
- Authors.
- DOI.
- URL.
- Year.
- Abstract.
- Venue.
- BibTeX.
- Associated paper.
- Citation relationships.
- Imported source.
- Metadata verification status.

#### Features

- DOI lookup.
- BibTeX import/export.
- Reference deduplication.
- Citation insertion.
- Bibliography generation.
- Citation styles.
- Reference linking.
- Metadata editing.
- Paper collections.

#### Packages

| Package                              | Role                                                 |
| ------------------------------------ | ---------------------------------------------------- |
| `citation-js`                        | Citation parsing and formatting ecosystem            |
| `bibtex-js` / suitable BibTeX parser | BibTeX parsing; evaluate maintenance before adoption |
| Tiptap                               | Citation nodes and document integration              |
| Pandoc                               | Citation-aware document export and conversion        |

I'd use a shared reference model and citation formatting layer rather than letting every workspace implement citations independently.

### 4.11 Validation Workspace — research integrity

ResearchOS should be able to inspect a manuscript and identify statements that need verification.

#### Validation categories

- Citation exists.
- Citation metadata valid.
- Source accessible.
- Claim supported by cited evidence.
- Citation relevance.
- Unsupported assertions.
- Contradictory evidence.
- Methodology consistency.
- Dataset provenance.
- Statistical reporting checks.
- Missing references.
- Citation formatting.

#### Example

```text
MANUSCRIPT VALIDATION
Paragraph 04
The paragraph contains three factual claims and two citations.

Claim 1
Evidence located in cited source.

Claim 2
Evidence found, but the cited passage may not establish the full assertion.

Claim 3
No directly linked evidence in the current project.
```

*Illustrative validation UI. Validation findings are suggestions that require appropriate verification, not guarantees of truth.*

This must be evidence-based. A model's declaration that a citation is valid isn't sufficient.

## 5. AI interaction — integrated intelligence, not chatbot-first

AI should be a capability accessible from every research surface.

ResearchOS can still have a conversational research interface. I wouldn't remove chat. I would stop making it the entire application.

### 5.1 Contextual AI actions

Every research artifact should expose relevant actions.

| Selected object | AI actions                                               |
| --------------- | -------------------------------------------------------- |
| Paper           | Summarize, critique methodology, extract claims, compare |
| Passage         | Explain, extract claim, find related evidence            |
| Claim           | Verify, find counterevidence, expand connections         |
| Graph           | Analyze clusters, explore relationships                  |
| Dataset         | Profile, analyze, generate visualization                 |
| Experiment      | Compare, interpret, investigate failures                 |
| Manuscript      | Critique, validate, review citations                     |
| Hypothesis      | Critique, propose tests, review evidence                 |

#### Example: a contextual AI interaction

A researcher selects Claim 014.

```text
SELECTED OBJECT
Claim 014
Selective retrieval improves relevance of information available to an LLM.

CONTEXTUAL ACTIONS
[Find counterevidence] [Verify claim] [Explore connections] [Draft synthesis]
```

*Illustrative contextual action menu.*

The AI action should inherit the relevant selection and project context automatically.

### 5.2 Research command center

A command center is different from a chatbot. It should support:

- Commands.
- Search.
- Quick actions.
- Contextual queries.
- Workflow invocation.
- Artifact navigation.
- Task monitoring.

Example:

```text
ResearchOS Command Center
> Search papers, artifacts, commands or ask about the current selection…

SUGGESTED ACTIONS
Search literature · Open knowledge graph · Create research note
Analyze dataset · Ask about current project
```

*Illustrative command palette.*

#### Example commands

- `Search papers on agent memory`
- `Open Claim 014`
- `Compare selected papers`
- `Create experiment`
- `Find contradictory evidence`
- `Analyze dataset`
- `Generate literature matrix`
- `Draft literature review`
- `Show recent research decisions`

#### Package

`cmdk` with a custom command registry and context-aware action dispatcher.

The command system should not be a separate backend. It should invoke real ResearchOS workflows.

### 5.3 Research Chat — a secondary but powerful workspace

Chat should exist as a research surface, perhaps opened as a tab, split pane or contextual workspace.

#### What it should support

- Project-scoped conversations.
- Research-object context.
- Citations.
- Evidence links.
- Tool execution.
- Research task delegation.
- Conversation persistence.
- Context inspection.
- Follow-up questions.
- Saved findings.

#### Chat should not

- Be the only place where research happens.
- Replace document navigation.
- Replace the graph.
- Replace literature search.
- Replace dataset exploration.
- Hide research artifacts inside conversation history.

#### Example

A researcher asks:

> Compare the methodologies used in the papers I've imported on adaptive context retrieval.

ResearchOS:

1. Resolves the query to the current project.
2. Retrieves relevant papers and methodology sections.
3. Selects context through CtxFlow.
4. Executes the research workflow.
5. Produces a comparison table.
6. Links every row to its source.
7. Saves the output as a research artifact.

```text
GENERATED ARTIFACT
Methodology Comparison
3 papers · 5 comparison dimensions · 8 source passages

Methodology differences
A structured table comparing retrieval mechanisms, evaluation protocols,
context budgets, datasets and limitations.

[Open artifact] [View sources] [Add to manuscript]
```

*Illustrative generated artifact.*

The output should become an artifact, not just another message.

## 6. CtxFlow Inspector — making memory/context visible

This should be a dedicated inspector or workspace panel.

CtxFlow is the context-management engine, and the frontend should make its behavior inspectable.

### 6.1 What the context inspector shows

#### Context sources

- Research question.
- Current artifact.
- Selected passage.
- Relevant claims.
- Evidence.
- Papers.
- Observations.
- Research decisions.
- Experiment history.
- Project context.

#### Context allocation

For a context-consuming workflow, show:

- Available budget.
- Used budget.
- Selected items.
- Item relevance or priority metadata, where available.
- Inclusion rationale.
- Excluded candidates, where appropriate.
- Source provenance.

```text
CONTEXT INSPECTOR
Context compiled for: Methodology Comparison

BUDGET
7,420 / 12,000 tokens (62%)

SELECTED CONTEXT
Paper A — Methodology section · 1,840 tokens
Claim cluster 03 — Relevant claims · 1,220 tokens
Evidence E-043 — Source passage · 860 tokens
Observation O-012 — Research observation · 420 tokens

CONTEXT MANAGEMENT
[View retrieval trace] [Inspect provenance] [Review selection]
```

*Illustrative context inspector. The numbers and items are fictional.*

### 6.2 Context selection trace

When a workflow executes, the researcher should be able to inspect the process.

**Context compilation**

1. **Query interpreted** — methodology comparison across selected papers.
2. **Candidate context retrieved** — documents, claims, observations and project context.
3. **Context ranked and filtered** — candidate selection under the configured context policy.
4. **Budget allocation** — selected items fit within the workflow's context budget.
5. **Context compiled** — compiled context passed to the execution layer.

*Conceptual trace, not a claim about the current CtxFlow implementation.*

### 6.3 Context graphs

CtxFlow's graph-based architecture should not necessarily be exposed as one giant graph.

ResearchOS could expose distinct graph views for:

- Evidence.
- Claims.
- Observations.
- Research decisions.
- Research tasks.
- Research artifacts.
- Temporal history.

The UI should let researchers understand the graph they are inspecting without needing to understand every internal memory structure.

The frontend visualizes CtxFlow's relevant outputs and traces; it shouldn't become coupled to CtxFlow's internal storage implementation.

## 7. Agent and task execution workspace

ResearchOS should expose its research execution workflows, not hide them behind a spinner.

If a literature synthesis, dataset analysis or evidence validation task is running, the user should know what's happening.

### Task monitor

#### Task states

- Queued.
- Planning.
- Running.
- Awaiting input.
- Completed.
- Failed.
- Cancelled.

#### Example: literature synthesis task

```text
LITERATURE SYNTHESIS
Task R-208 · 12 papers

1. Search and selection — Completed
   12 papers selected
2. Evidence extraction — Completed
   Claims and passages extracted
3. Comparison — Running
   Methodology and evaluation comparison
4. Synthesis — Pending
   Structured report generation

EXECUTION DETAILS
Current stage · Comparison
Artifacts · Evidence extraction results
Actions · Inspect · Pause if supported · Cancel
```

*Illustrative execution state.*

#### Task execution features

- View task stages.
- Inspect execution details.
- See task outputs.
- See errors.
- Cancel.
- Retry.
- Review agent activity.
- Inspect tool calls.
- Review context used.
- Open generated artifacts.
- Approve actions that require human approval.

#### Task DAG

For more complex workflows, a DAG can expose task dependencies.

```mermaid
flowchart LR
    RQ[Research Question] --> SP[Search Papers]
    SP --> IS[Import Sources]
    IS --> EE[Extract Evidence]
    EE --> CM[Compare Methods]
    CM --> CG[Build Claim Graph]
    CG --> SY[Synthesize]
    SY --> GR[Generate Report]
```

*This is a workflow illustration. Actual execution must reflect the real orchestrator state.*

#### Packages

- `@xyflow/react` for interactive task DAG visualization where appropriate.
- shadcn/ui for task controls and status components.
- Motion for subtle state transitions.
- TanStack Table for task history.

Don't make the agent execution UI a decorative animation. It should display actual execution data.

## 8. MCP, integrations and tool management

ResearchOS should eventually be an MCP-capable research environment, with integrations handled by a controlled host/runtime.

The UI should expose integrations without overwhelming the researcher.

### Integrations workspace

- Connected research sources.
- MCP servers.
- Tool capabilities.
- Permissions.
- Integration status.
- Configuration.
- Tool logs.
- Access controls.

#### Example

| Integration      | Capability             | Status    |
| ---------------- | ---------------------- | --------- |
| arXiv            | Literature discovery   | Connected |
| Semantic Scholar | Paper metadata         | Connected |
| Local documents  | File ingestion         | Available |
| Jupyter          | Analysis execution     | Optional  |
| LaTeX engine     | Manuscript compilation | Available |

*Illustrative integrations.*

The researcher should not need to understand MCP internals to use research capabilities.

#### UI requirements

- Add integration.
- Configure.
- Connect.
- Disconnect.
- Enable or disable tools.
- Inspect permissions.
- Review errors.
- See tool execution history.

Keep integrations behind a stable capability abstraction. The frontend should not become coupled to individual MCP server implementations.

## 9. Design system — how ResearchOS should look

This is where I'd aggressively enforce the anti-slop approach.

### 9.1 Visual identity

#### Preferred style

- Neutral surfaces.
- High contrast text.
- Subtle borders.
- Small, intentional accent colours.
- Compact but readable typography.
- Clean hierarchy.
- Consistent spacing.
- Minimal visual decoration.
- Functional animations only.

#### Suggested colour direction

**Light theme**

| Role             | Value     |
| ---------------- | --------- |
| Surface          | `#F7F7F5` |
| Secondary        | `#E9E9E6` |
| Border           | `#D8D8D3` |
| Text             | `#252A31` |
| Accent           | `#658C75` |
| Secondary accent | `#C5A36A` |

*Example palette, not a finalized design system. Colour should be tested for contrast, accessibility and semantic usage.*

#### Dark theme

A dark theme should not merely invert every colour.

- Dark neutral surfaces.
- Readable typography.
- Controlled contrast.
- No excessive pure-black panels.
- Semantic colours consistent with the light theme.
- Graph colours optimized for visibility.
- Highlight colours distinguishable.

### 9.2 Typography

I'd use a typography system rather than randomly mixing fonts.

#### Suggested font pairing

| Font           | Use                                           |
| -------------- | --------------------------------------------- |
| Inter          | General UI                                    |
| Geist          | Alternative modern UI                         |
| IBM Plex Sans  | Technical UI                                  |
| IBM Plex Mono  | Code, metadata, technical identifiers         |
| Source Serif 4 | Optional editorial text and long-form reading |

Choose one primary UI font and one monospace font. Avoid loading four families.

#### Typography hierarchy

- Small metadata.
- Section labels.
- Compact navigation.
- Body text.
- Document headings.
- Scientific titles.
- Technical identifiers.

ResearchOS will display large amounts of information. Typography matters more than decorative graphics.

### 9.3 Spacing and density

The interface should support a dense mode and a comfortable mode.

| Element          | Suggested approach |
| ---------------- | ------------------ |
| Navigation       | Compact            |
| Toolbar          | Compact            |
| Tables           | Dense              |
| Document reading | Comfortable        |
| Graph            | Spacious           |
| Inspector        | Compact            |
| Dialogs          | Comfortable        |
| Metadata         | Compact            |

#### Avoid

- 32px padding on every card.
- Huge headings in every panel.
- Giant empty sections.
- Excessive pill badges.
- Every component having 24px rounded corners.
- Floating elements everywhere.

### 9.4 Design tokens

Define the tokens centrally.

Examples:

- `--surface`
- `--surface-secondary`
- `--surface-elevated`
- `--border`
- `--text-primary`
- `--text-secondary`
- `--accent`
- `--success`
- `--warning`
- `--danger`
- `--spacing-1` through `--spacing-8`
- `--radius-sm`
- `--radius-md`
- `--radius-lg`

Tokens should drive the entire UI, including graph nodes, PDF controls, tables, inspectors, documents and dialogs.

## 10. Recommended frontend packages — detailed stack

This is the stack I'd evaluate for ResearchOS, not an instruction to install every package immediately.

### Foundation

| Package                                                         | Purpose                | Recommendation                   |
| --------------------------------------------------------------- | ---------------------- | -------------------------------- |
| [shadcn/ui](https://ui.shadcn.com/)                             | Component foundation   | Use                              |
| [Tailwind CSS](https://tailwindcss.com/)                        | Styling                | Use                              |
| [Lucide](https://lucide.dev/)                                   | Icons                  | Use                              |
| [Motion](https://motion.dev/)                                   | Animation              | Use                              |
| [Sonner](https://sonner.emilkowal.ski/)                         | Notifications          | Use                              |
| [Radix UI](https://www.radix-ui.com/)                           | Interaction primitives | Through shadcn where appropriate |

### Workstation

| Package                                                                       | Purpose                                         |
| ----------------------------------------------------------------------------- | ----------------------------------------------- |
| [react-resizable-panels](https://github.com/bvaughn/react-resizable-panels)  | Resizable panes                                 |
| [cmdk](https://cmdk.paco.me/)                                                 | Command palette                                 |
| [Floating UI](https://floating-ui.com/)                                       | Contextual positioning                          |
| [react-hotkeys](https://github.com/withspectrum/react-hotkeys)                | Keyboard interactions; evaluate before adoption |
| React Router or your existing router                                          | Workspace navigation                            |

### Knowledge and graph

| Package                                                              | Purpose                   |
| -------------------------------------------------------------------- | ------------------------- |
| [XYFlow / React Flow](https://reactflow.dev/)                        | Graph canvas              |
| [Dagre](https://github.com/dagrejs/dagre)                            | Graph layout              |
| [ELK.js](https://github.com/kieler/elkjs)                            | Advanced layout, optional |

### Research documents

| Package                                                                                                                 | Purpose                        |
| ----------------------------------------------------------------------------------------------------------------------- | ------------------------------ |
| [React-PDF](https://github.com/wojtekmaj/react-pdf)                                                                     | PDF rendering                  |
| [Tiptap](https://tiptap.dev/)                                                                                            | Rich-text editor               |
| [CodeMirror 6](https://codemirror.net/)                                                                                  | LaTeX / Markdown / code editor |
| [KaTeX](https://katex.org/)                                                                                              | Mathematical rendering         |
| [React Markdown](https://github.com/remarkjs/react-markdown)                                                             | Markdown rendering             |
| [React Syntax Highlighter](https://github.com/react-syntax-highlighter/react-syntax-highlighter)                         | Code display                   |

### Data and analytical surfaces

| Package                                                                  | Purpose                     |
| ------------------------------------------------------------------------ | --------------------------- |
| [TanStack Table](https://tanstack.com/table)                             | Data grids                  |
| [TanStack Virtual](https://tanstack.com/virtual)                         | Virtualization              |
| [Recharts](https://recharts.org/)                                        | Standard charting           |
| [ECharts](https://echarts.apache.org/)                                   | Advanced charting, optional |
| [React Dropzone](https://react-dropzone.js.org/)                         | File import UX              |
| [Papa Parse](https://www.papaparse.com/)                                 | CSV parsing                 |

### Writing and references

| Package                                                             | Purpose                         |
| ------------------------------------------------------------------- | ------------------------------- |
| [Citation.js](https://citation.js.org/)                             | Citation formatting and parsing |
| [Remark](https://github.com/remarkjs/remark)                        | Markdown processing             |
| Pandoc                                                              | Document conversion backend     |
| Tectonic                                                            | LaTeX compilation backend       |

### Testing and quality

| Package                                                                                                       | Purpose              |
| ------------------------------------------------------------------------------------------------------------- | -------------------- |
| [Playwright](https://playwright.dev/)                                                                         | E2E testing          |
| [Vitest](https://vitest.dev/)                                                                                 | Unit testing         |
| [React Testing Library](https://testing-library.com/docs/react-testing-library/intro/)                        | UI component tests   |
| [axe-core](https://axe-core.org/)                                                                             | Accessibility checks |

## 11. How I'd actually organize the frontend

I'd structure the code around research domains and reusable workstation primitives, rather than creating one massive `components` folder.

```text
researchos/
├── app/
│   ├── shell/
│   │   ├── AppShell
│   │   ├── ProjectExplorer
│   │   ├── WorkspaceTabs
│   │   ├── WorkspaceLayout
│   │   ├── Inspector
│   │   └── CommandCenter
│   │
│   ├── workspaces/
│   │   ├── overview/
│   │   ├── literature/
│   │   ├── reader/
│   │   ├── knowledge/
│   │   ├── research-design/
│   │   ├── datasets/
│   │   ├── analysis/
│   │   ├── experiments/
│   │   ├── writing/
│   │   ├── validation/
│   │   └── tasks/
│   │
│   ├── components/
│   │   ├── tables/
│   │   ├── graph/
│   │   ├── documents/
│   │   ├── evidence/
│   │   ├── citations/
│   │   ├── context/
│   │   ├── task-monitor/
│   │   └── charts/
│   │
│   ├── features/
│   │   ├── research-search/
│   │   ├── document-import/
│   │   ├── claim-extraction/
│   │   ├── evidence-linking/
│   │   ├── context-inspection/
│   │   ├── task-execution/
│   │   └── artifact-generation/
│   │
│   ├── design-system/
│   │   ├── tokens/
│   │   ├── primitives/
│   │   ├── typography/
│   │   └── themes/
│   │
│   ├── services/
│   │   ├── api/
│   │   ├── research/
│   │   ├── documents/
│   │   ├── datasets/
│   │   └── tasks/
│   │
│   └── state/
│       ├── project/
│       ├── workspace/
│       ├── selection/
│       └── tasks/
```

*Illustrative architecture. Copilot should adapt this to the existing frontend instead of creating a second architecture alongside it.*

### 11.1 Shared workstation components

These should be reusable across every workspace.

| Component           | Purpose                       |
| ------------------- | ----------------------------- |
| `AppShell`          | Global layout                 |
| `ProjectExplorer`   | Project navigation            |
| `WorkspaceTabs`     | Surface management            |
| `SplitWorkspace`    | Resizable panels              |
| `InspectorPanel`    | Selected object inspection    |
| `CommandCenter`     | Commands and search           |
| `ArtifactHeader`    | Artifact identity and actions |
| `ContextMenu`       | Contextual actions            |
| `ContextInspector`  | CtxFlow context inspection    |
| `TaskMonitor`       | Execution status              |
| `EvidenceReference` | Source-linked evidence        |
| `ArtifactToolbar`   | Artifact-specific actions     |

The goal is to reuse interaction patterns, not force every workspace to look identical.

## 12. The UI package installation strategy

Don't let Copilot install 25 packages in one shot. I'd install them in phases.

### Phase A — workstation foundation

Start with:

- shadcn/ui.
- Tailwind CSS, if not already installed.
- Lucide.
- Motion.
- Sonner.
- `react-resizable-panels`.
- cmdk.

These establish the design system, navigation, interactions and persistent layout.

### Phase B — research surfaces

Install as needed:

- `@xyflow/react`.
- `@tanstack/react-table`.
- `@tanstack/react-virtual`.
- `react-pdf`.
- Tiptap.

These establish the core research interaction surfaces.

### Phase C — analytical surfaces

Add only when those features are implemented:

- Recharts.
- Papa Parse.
- CodeMirror.
- KaTeX.
- Citation.js.

### Phase D — testing

- Playwright.
- Vitest.
- React Testing Library.
- axe-core.

## 13. The implementation roadmap I'd give Copilot

The frontend should be rebuilt incrementally. Do not ask Copilot to build the entire product in one pass.

### Phase 1 — Workstation foundation

Build the shell, design system, navigation, tabs, inspectors and command palette.

### Phase 2 — Literature workflow

Search, import, paper management, PDF reader, annotation and evidence extraction.

### Phase 3 — Knowledge system

Claims, evidence, observations, graph, provenance and knowledge navigation.

### Phase 4 — Contextual intelligence

CtxFlow inspector, context trace, contextual AI actions and research chat.

### Phase 5 — Research planning

Research questions, hypotheses, methodology, decisions and planning artifacts.

### Phase 6 — Data and analysis

Dataset import, profiling, exploration, visualizations and analysis artifacts.

### Phase 7 — Experiments

Experiment records, metrics, comparisons, execution and reproducibility.

### Phase 8 — Writing

Documents, rich-text editing, citations, LaTeX, figures and exports.

### Phase 9 — Validation

Evidence validation, citation checking, manuscript review and reproducibility checks.

These phases are a product development sequence, not nine separate applications.
