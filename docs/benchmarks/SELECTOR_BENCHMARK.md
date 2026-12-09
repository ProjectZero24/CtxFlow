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
[`src/researchos/eval/selector_dataset.py`](../../src/researchos/eval/selector_dataset.py)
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

Results are machine- and checkpoint-dependent. Every JSON report now carries
an `environment` block (`run_at_utc`, `python`, `platform`, `laya_version`,
`laya_router`, `device`); quote it with any numbers you publish.

| Report | Systems | Environment |
|---|---|---|
| `out/selector_benchmark.json` | greedy, laya:heuristic, laya:laya | Project VM with `laya` installed, CPU. Produced before the `environment` block existed, so the `laya` version and date were not recorded. |
| `out/selector_benchmark_heuristic.json` | greedy, laya:heuristic | 2026-11-29 UTC, Python 3.12.13, Windows, CPU, `laya` not installed. |

Both reports were cross-checked: per-case scores were recomputed from the
v1.0.0 labels and every aggregate and category value matches. The greedy and
heuristic rows are identical across the two reports (only latency differs), so
the deterministic systems are reproducible.

### Controlled candidates (`--candidates all`)

| System | Must-include recall | Must-exclude violation | Precision | nDCG | Answer-key recall | Tokens/case | Budget use | Latency p50 | Latency p95 | Errors |
|---|---|---|---|---|---|---|---|---|---|---|
| greedy | 97.2% | 72.2% | 32.6% | 0.863 | 97.2% | 95.7 | 47.5% | 0.4 ms | 0.7 ms | 0 |
| laya:heuristic | 91.2% | 25.3% | 52.6% | 0.914 | 97.2% | 63.2 | 34.3% | 1.0 ms | 1.6 ms | 0 |
| laya:laya | 92.1% | 31.1% | 42.2% | 0.883 | 100.0% | 69.4 | 37.6% | 16,798 ms | 28,601 ms | 0 |

Latencies are from the VM run; `laya:heuristic` ran entirely as the
fallback (36/36 cases) and is not a model measurement.

### By category

Must-include recall / must-exclude violation / nDCG:

| Category | greedy | laya:heuristic | laya:laya |
|---|---|---|---|
| task_relevance | 100% / 100% / 0.870 | 91.7% / 16.7% / 0.933 | 91.7% / 33.3% / 0.890 |
| stale | 100% / 100% / 0.880 | 91.7% / 83.3% / 0.921 | 91.7% / 83.3% / 0.881 |
| superseded | 100% / 100% / 0.924 | 91.7% / 0.0% / 0.961 | 91.7% / 0.0% / 0.943 |
| continuity | 100% / 0.0% / 0.991 | 94.4% / 0.0% / 0.976 | 88.9% / 0.0% / 0.937 |
| boundary_budget | 83.3% / 33.3% / 0.641 | 83.3% / 25.0% / 0.762 | 100% / 33.3% / 0.799 |
| mixed | 100% / 100% / 0.873 | 94.4% / 26.7% / 0.930 | 88.9% / 36.7% / 0.847 |

### Hard invariant check

Superseded memories selected (36 cases): greedy **12**, laya:heuristic **0**,
laya:laya **0**. Greedy's 12 violations occur only because `all` mode bypasses
the store; the production store already filters superseded rows before greedy
packs them.

## Rollout decision (P2)

**Greedy stays the default. Laya stays opt-in behind `LAYA_CONTEXT_SELECTION`.**

The numeric promotion thresholds were not pre-registered before this run, so
the decision applies the qualitative order from [Interpretation](#interpretation)
rather than thresholds invented after the fact:

1. Hard invariants: both Laya systems pass (0 superseded); greedy depends on
   the store filter for this guarantee.
2. Recall: real Laya drops required memories (92.1% vs 97.2%), worst in
   `continuity` and `mixed`, and on the security domain (33-50% recall in five
      of its six cases). That is a regression against the default.
3. Precision / nDCG / tokens: real Laya improves all three over greedy, but
   by less than the deterministic heuristic.
4. Latency: ~17 s p50 per selection on CPU is not acceptable for an
   interactive run.

Both Laya variants keep **stale** memories (83% violation) because the adapter
maps `stale` to `uncertain` and keeps it. Deciding whether stale memory should
be dropped, down-ranked or kept is a policy question to settle before the
next run.

To revisit the decision: agree the primary metric and non-inferiority
thresholds (for example, recall no worse than greedy by more than 2 points,
no superseded selections, p95 latency budget), then rerun on the VM with
`--out` so the report includes its environment block.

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
[`src/ctxflow/laya_selector.py`](../../src/ctxflow/laya_selector.py) now read
both the real nested shape and the flat heuristic/mock shape (`choice`,
`score` or `answer`; `confidence` or the top of `probabilities`). The same
helpers are used by [`src/ctxflow/laya_tiering.py`](../../src/ctxflow/laya_tiering.py),
whose tier proposals were also silently falling back to rules. Both paths are
covered by stub routers with the real response shape in
`tests/test_selector_benchmark.py` and `tests/test_laya_tiering.py`, so the
fix is checked without installing `laya`.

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

- [`src/researchos/eval/selector_dataset.py`](../../src/researchos/eval/selector_dataset.py) — versioned suite.
- [`src/researchos/eval/selector_metrics.py`](../../src/researchos/eval/selector_metrics.py) — metrics.
- [`src/researchos/eval/selector_benchmark.py`](../../src/researchos/eval/selector_benchmark.py) — runner.
- [`src/researchos/eval/selector.py`](../../src/researchos/eval/selector.py) — CLI.
- [`tests/test_selector_benchmark.py`](../../tests/test_selector_benchmark.py) — tests.
