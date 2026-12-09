# ResearchOS / CtxFlow — Honest Capability Report

Read-only analysis of the source at the current checkout. No code was modified.
Line references are from the files as they exist in this repo. The `graphify-out/`
graph was built at `2026-10-27` and returns mostly file-level nodes, so every claim
below was verified against source, not the graph snapshot.

---

## 0. One clarification up front

"Harness" means two different things in this repo, and conflating them causes most
of the confusion:

| Thing | What it is | Where |
|---|---|---|
| **Request path** | `POST /api/chat` -> `SkillRouter` -> agent pipeline | `api/routes/chat.py:46` |
| **`ToolHarness`** | A bounded DAG executor for *validated tool plans* | `harness.py:81` |
| **`ResearchWorkflow` / `ResearchGraph`** | 8-stage research run engine | `orchestration/workflow.py:58` |

The chat endpoint does **not** call `ToolHarness` directly. `ToolHarness` is
constructed at `api/server.py:376` and is the execution substrate for tool plans;
the chat path goes through agents. Both are covered below.

---

## 1. How a request is processed

**Entry:** `POST /api/chat` -> `chat()` at `api/routes/chat.py:46`.

1. Pulls the `SkillRouter` from app state; 503 if unset (`chat.py:53-55`).
2. Loads conversation history for `(project_id, session_id)` (`chat.py:61-65`).
3. Writes a `"running"` run record (`chat.py:69-81`).
4. Calls `skill_router.run(query=..., context={"token_budget", "conversation_history"})` (`chat.py:82-88`).
5. Bumps graph revision and persists the project graph (`chat.py:89-91`).
6. Extracts `answer`, `cited_nodes`, `alerts`; optionally builds a provenance trace (`chat.py:96-121`).
7. Writes the completed/failed run record and returns `ChatResponse` (`chat.py:123-158`).

**Routing:** `SkillRouter` (`agents/router.py:142`) is a **rule-based keyword
classifier -- no LLM call** -- that picks the minimal agent pipeline for one of four
intents:

- `NEW_LITERATURE` -> Retriever -> Reader -> Synthesizer -> Critic
- `EXISTING_KNOWLEDGE` -> Synthesizer -> Critic
- `CLAIM_VERIFICATION` -> Critic only
- `EXPLORATORY_TRACE` -> GraphQuery -> provenance tracer

It is assembled by `make_router()` in `pipeline.py:20`.

**The other path:** `ResearchWorkflow` runs 8 fixed stages (`workflow.py:58-67`):

```
plan -> retrieve -> read -> memory -> pack -> synthesize -> verify -> persist
```

`ResearchGraph` is the LangGraph engine over the *same* stage methods, with a
checkpointer and a bounded `verify -> pack` repair loop (`workflow.py:10-17`). Both
emit the same event stream and return the same result dict, so callers do not care
which one ran.

**`ToolHarness`** (`harness.py:81`) is what executes a plan when one is used:

- max **32 tasks** (`harness.py:18`), max **4 in parallel** (`harness.py:93`).
- Only **allowlisted, registered** skills; `allow_tool()` + `registry.has_skill()` are
  checked per task (`harness.py:118-134`).
- `{"$ref": "task_id.path"}` arguments are resolved **as data, never evaluated**
  (`harness.py:29-30`, `137`).
- A failed task marks dependents `"blocked"` while unrelated tasks keep running
  (`harness.py:184-198`).

---

## 2. How memory changes

There are **two** memory systems, deliberately separate (`persistence.py:1-8`).

### A. The project CtxFlow graph -- the source of truth for papers/claims

- `ReaderAgent` ingests papers and extracted claims with provenance and dedupe
  (`agents/reader.py`).
- `CtxFlow.ingest()` creates nodes, tags them, adds **implicit links by tag
  similarity** (`max_link_k=5`, `min_link_similarity=0.1` -- `models.py:122-125`),
  and can run contradiction detection (`models.py:159`).
- Retrieval scoring is **lexical/tag-based**, not embeddings:
  `score = 0.5 * tag_overlap + 0.3 * recency + 0.2 * proximity` (`models.py:139-145`).
- Superseded nodes are excluded by default; contested nodes are included but flagged
  (`query.py:8-10`).
- Persisted per project as `graph.json` or to `project_graph_*` Postgres tables
  (`persistence.py:3-7`, `save_graph` at `:216`).

### B. The optional durable `MemoryStore` (`src/ctxflow/memory/`)

- Typed memories: `conversation`, `fact`, `decision`, `observation`, `tool_result`,
  `document`, `task`, `correction`, `summary`, `user_preference` (`store.py:21-33`).
- Append-only versioning, embeddings, duplicate detection, importance scoring,
  LLM-proposed edges, tiers, paging (LRU), retention (`retention.py`: run events kept
  90 days).
- Wired in only when memory is enabled (`server.py:174`).

### What the `memory` stage actually does (`workflow.py:600-725`)

- Reserves **25% of the token budget** (`_MEMORY_BUDGET_FRACTION = 0.25`,
  `workflow.py:86`) with a **10 s timeout** (`:87`).
- Selects items via greedy or Laya ranking, and records a per-item decision:
  `memory_id`, `score`, `reason` (`workflow.py:716-723`).
- Memory is **background only** -- the synthesis prompt explicitly says never cite
  Memory IDs as evidence and flag memory/evidence conflicts as uncertainty
  (`workflow.py:79-82`).

---

## 3. How long-context research works

It does not hold long context. It **budgets and externalizes**.

- **Per-request token budget**, default 2048 (`synthesizer.py:117`), overridable per
  request (`chat.py:85`).
- **Retrieve top-20** nodes (`synthesizer.py:159`), then **greedy-pack** into the
  budget; overflow is dropped and reported as `nodes_retrieved` / `nodes_used` /
  `nodes_dropped` / `tokens_used` (`workflow.py:756-769`).
- **Conversation history capped at 8 turns and 512 tokens**, and at
  `min(512, budget // 4)` (`synthesizer.py:50-58`).
- **Memory capped at 25%** of budget with a hard 10 s timeout.
- **Bias-aware ordering**: critical findings/corrections are placed at the start/end
  of the prompt to mitigate "lost-in-the-middle" (`synthesizer.py:1-7`).
- **Knowledge lives in the graph**, not the prompt -- so context size stays flat as
  the corpus grows; recall is limited by retrieval quality.
- A **single bounded repair pass** (`verify -> pack`) can re-pack if verification
  fails (`workflow.py:10-17`).

So "long context" here means small, budgeted, provenance-tagged evidence slices plus
graph retrieval -- not million-token windows.

---

## 4. Can it run a research workflow?

**Yes -- but explicitly demo-grade and tightly bounded.**

`ResearchLimits` (`orchestration/research_tasks.py:68-78`):

| Bound | Value |
|---|---|
| Subtasks | 4 |
| Workers | 2 |
| Results per provider | 3 |
| Fetched pages | 4 |
| Merged sources | 12 |
| Fetch timeout | 8 s |
| Max page size | 1 MB |
| Max research time | 60 s |

Workflow-level (`workflow.py:113-115`): **90 s wall clock, 12 tool calls, 1 repair**.
Reader full-text: **3 papers, 8 s phase budget** (`reader.py:29-30`).

Planning: `plan_query()` consults the model **only for compound questions**; any
failure falls back to a deterministic splitter (`research_tasks.py:272-297`).
LangGraph is optional -- sequential Python is the always-available fallback.

This is a real end-to-end loop (plan -> search -> read -> ingest -> pack ->
synthesize -> verify -> persist), but sized for a demo, not a systematic review.

---

## 5. Can it identify research gaps in papers?

**Partially -- and this should not be oversold.**

What exists:

- **`knowledge_gap`** in the retriever -- but this is *internal retrieval
  sufficiency*, not a literature gap. It fires when internal results < 2 or average
  score < 0.3, then falls back to external search (`agents/retriever.py:105-134`,
  `_has_knowledge_gap` at `:237`).
- **Contradiction and supersession detection** via `CriticAgent` (`agents/critic.py`).
- The report prompt says to **"note disagreements and gaps explicitly"**
  (`artifacts.py:1235`).
- Generated artifacts include a **"Limitations"** section and contested/superseded
  findings (`artifacts.py:1356`).

What does **not** exist:

- No dedicated **literature-gap miner** -- nothing extracts "future work", "open
  problems", or finds holes in a citation network.
- No novelty assessment, no coverage analysis against a field taxonomy.

So it can surface gaps **indirectly** as: insufficient evidence, contradictions
between claims, and boilerplate limitations text. That is not the same as "here is an
unexplored research question."

---

## 6. Can it do accurate math and calculation?

**Only through typed engines -- there is no general calculator.**

- The model **never computes**. `eval` and `python` are on the prohibited list
  (`guardrails.py:40-41`).
- **`dataset_analyze`** exposes a **fixed catalog of 13 operations** (numpy/scipy),
  e.g. `describe`, `missing_summary`, `value_counts`, plus regression/trend ops
  (`analytics.py:1642+`). Requests are schema-validated; results record dataset
  content hash, parameters, and library versions so reruns reproduce identical
  numbers (`analytics.py:1-8`, `1703-1729`).
- **`proof_check`** runs a **bounded Lean 4** checker and reports `verified` /
  `failed` / `error` / `unavailable`; it screens `#eval`, `IO`, `unsafe`, and custom
  elaborators (`proof.py:1-12`). It never presents model confidence as a proof.
- **`create_chart`** for plots (`workstation.py:202`).

**Honest limitation:** arbitrary arithmetic ("what's 17.3% of 4.2M?", unit
conversions, symbolic algebra) has **no tool**. It only works if the question can be
expressed as a dataset operation. Anything else would be the model guessing -- which
the architecture is specifically designed to prevent.

---

## Bottom line

| Question | Answer |
|---|---|
| Request processing | `/api/chat` -> rule-based `SkillRouter` -> minimal agent pipeline; 8-stage workflow available; `ToolHarness` executes validated DAG plans separately |
| Memory changes | Project graph (papers + claims + tag links + provenance) persisted per project; optional durable `MemoryStore` with versioning/embeddings/retention |
| Long context | No long context -- per-request budget, top-20 retrieval, greedy packing, 8-turn/512-token history, 25% memory cap |
| Research workflow | Yes, bounded demo-grade: 4 subtasks, 12 sources, 90 s, 12 tool calls, 1 repair |
| Research gaps | Partial only -- retrieval-sufficiency gaps, contradictions, limitations text; no real gap miner |
| Accurate math | Only via 13 typed dataset operations + Lean proofs + charts; no general calculator, `eval`/`python` blocked |

The consistent design principle across all six: **the model proposes, typed engines
execute, and everything is bounded and provenance-tagged.** The weak spots are exactly
where that principle has no engine yet -- open-ended gap analysis and free-form
arithmetic.
