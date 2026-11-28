# Context Selector Benchmark: Greedy vs Laya

This benchmark measures CtxFlow as a **context engine** with and without
Laya. It holds retrieval constant and changes only the selector, so the
comparison answers one question:

> Given the same candidates and token budget, which selector puts the
> memories that matter into the context without putting the memories that
> must not appear there?

## Systems

| System | What runs |
|---|---|
| `greedy` | `researchos.memory.context.MemoryContextProvider` — take retrieval-ranked candidates until the token budget is full. This is the production default. |
| `laya:heuristic` | `ctxflow.laya_selector.LayaContextSelector` with `HeuristicLayaRouter` — the deterministic offline fallback. It answers the same typed questions from lexical overlap, validity, continuity and importance. |
| `laya:laya` | The same selector with the real `laya.Router` checkpoint (`convaiinnovations/laya`, English). Requires the `laya` extra and downloads the checkpoint on first use. |

`laya:heuristic` is **not** a measurement of the learned model. Report it
separately, as the tables below do.

## Dataset

The suite is versioned in
[`src/researchos/eval/selector_dataset.py`](../src/researchos/eval/selector_dataset.py)
as `selector-benchmark` v1.0.0.

- **36 cases** = 6 realistic domains × 6 scenario shapes.
- Domains: research/arXiv, software/migrations, billing/refunds,
  analytics/DuckDB, security/key rotation, travel/rebooking.
- Scenario shapes:
  - `task_relevance` — a relevant core plus query-adjacent distractions.
  - `stale` — a stale memory that is still lexically attractive.
  - `superseded` — a memory whose facts were replaced.
  - `continuity` — a memory that matters because the previous turn used it.
  - `boundary_budget` — a tight budget, a long budget hog and a stale memory.
  - `mixed` — all of the above at once.
- Every memory is labelled `must_include`, `must_exclude`, or neutral by
  construction. IDs, timestamps and ordering are deterministic.

The default candidate mode is **`all`**: the benchmark over-retrieves every
memory in the case, including stale and superseded ones, so the selector
gets to decide. This is the controlled comparison. `--candidates store`
instead uses the real in-memory retrieval path for an end-to-end view; the
store itself filters superseded rows, so that mode cannot exercise the
selector's supersession filter.

## Metrics

| Metric | Definition | Better |
|---|---|---|
| Must-include recall | fraction of required memories selected | higher |
| Must-exclude violation | fraction of forbidden memories selected | lower |
| Precision | selected memories that were required | higher |
| nDCG | graded ranking quality (`must_include`=2, neutral=1, `must_exclude`=0) | higher |
| Answer-key recall | required answer substrings present in the selected text | higher |
| Tokens/case | selected tokens per case | context-dependent |
| Budget use | selected tokens / token budget | context-dependent |
| Latency | wall-clock retrieval time per case | lower |
| Errors | cases that raised | lower |

An error case scores zero on recall and answer-key recall and is counted in
the error column; it is not silently dropped.

## Running it

Fast, deterministic fallback (no model download):

```powershell
python -m researchos.eval.selector --systems greedy,heuristic --quiet
```

Real Laya checkpoint (downloads ~843 MB on first use; CPU inference is slow):

```powershell
python -m researchos.eval.selector --systems greedy,heuristic,laya --quiet --out out/selector_benchmark.json
```

Useful options:

```text
--systems greedy,heuristic,laya,auto
--candidates all|store
--candidate-limit 200
--categories stale,superseded,mixed
--limit 6
--json
--out out/report.json
```

The console script `researchos-selector-eval` is equivalent after install.

## Results

Results are machine- and checkpoint-dependent. Record the suite version,
`laya` version, device and date with every run.

### Controlled candidates (`--candidates all`)

_Placeholder: fill from `out/selector_benchmark.json`._

### By category

_Placeholder._

## Interpretation

Use the benchmark as a rollout gate, not as a leaderboard:

- **Hard invariants first.** A selector that emits a superseded memory is
  disqualified regardless of recall or nDCG.
- **Recall second.** A selector that drops a required memory is worse than
  one that includes a harmless neutral memory.
- **Then precision, nDCG and tokens.** These trade off against each other.
- **Latency is a real constraint.** The real Laya checkpoint is a CPU-heavy
  forward pass per candidate; the heuristic fallback exists for a reason.
- **Never mix rows.** Do not average `laya:heuristic` and `laya:laya`, and
  do not present the heuristic as model accuracy.

## Adapter fix found by the benchmark

The first real-Laya run exposed a response-shape bug in the integration:
`laya.Router.predict` returns
`{"answers": {"task_match": {"choice": "yes", ...}}}`, while the adapter
read `result["task_match"]["answer"]`. With the real checkpoint every
question therefore defaulted to "no" and the selector silently returned an
empty context. `_answer_value` / `_answer_confidence` in
[`src/ctxflow/laya_selector.py`](../src/ctxflow/laya_selector.py) now read
both the real nested shape and the flat heuristic/mock shape. The same
helpers are used by [`src/ctxflow/laya_tiering.py`](../src/ctxflow/laya_tiering.py),
whose tier proposals were also silently falling back to rules.

## Caveats

- The suite is synthetic. It is deterministic and covers the failure modes
  the execution plan calls out, but it is not a substitute for expert labels
  on real project memory.
- Retrieval is held constant in the default mode. The benchmark measures
  selection quality, not the quality of hybrid search or embeddings.
- The real Laya checkpoint is evaluated on CPU in this checkout. Latency
  numbers are not representative of a GPU deployment. The runner warms up
  the checkpoint before timing, so the one-off model load is excluded.
- The `boundary_budget` case uses a 60-token budget deliberately; the
  absolute token numbers are small and should be read as ratios.
- Laya's confidence scores are not used to gate selection in the current
  adapter; only the typed answers are. A confidence-aware gate is future
  work.

## Files

- [`src/researchos/eval/selector_dataset.py`](../src/researchos/eval/selector_dataset.py) — versioned suite.
- [`src/researchos/eval/selector_metrics.py`](../src/researchos/eval/selector_metrics.py) — metrics.
- [`src/researchos/eval/selector_benchmark.py`](../src/researchos/eval/selector_benchmark.py) — runner.
- [`src/researchos/eval/selector.py`](../src/researchos/eval/selector.py) — CLI.
- [`tests/test_selector_benchmark.py`](../tests/test_selector_benchmark.py) — tests.
