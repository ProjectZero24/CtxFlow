# Documentation index

This directory holds the product, architecture, and operating documents for
CtxFlow / ResearchOS. Files are grouped by purpose so it is clear which ones are
current guidance and which are point-in-time records.

## Authoritative order

When documents disagree, use them in this order:

1. **Code and tests** — the running system.
2. **Architecture → `Executionplan.md`** — implementation sequencing and verified status.
3. **Architecture → `MVP_SYSTEM_DESIGN.md`** — MVP boundaries and invariants.
4. **Accepted ADRs** — binding architecture decisions.
5. **Product documents** — vision and intent; target state, not a claim of implementation.
6. Everything else — supporting material.

## Product

- [`product/read.md`](product/read.md) — long-form product vision and principles.
- [`product/RESEARCHOS_WORKSTATION_INTENT.md`](product/RESEARCHOS_WORKSTATION_INTENT.md) — target capability requirements and baseline gaps.
- [`product/frontend.md`](product/frontend.md) — product, UX, and frontend design specification.

## Architecture

- [`architecture/Executionplan.md`](architecture/Executionplan.md) — authoritative implementation plan with phase gates.
- [`architecture/MVP_SYSTEM_DESIGN.md`](architecture/MVP_SYSTEM_DESIGN.md) — end-to-end MVP workspace design.
- [`architecture/Systemdesign.md`](architecture/Systemdesign.md) — broader long-form target architecture. Older and more aspirational than the MVP design; prefer `Executionplan.md` and the ADRs where they conflict.

## Guides

- [`guides/UNDER_THE_HOOD_WORKFLOW.md`](guides/UNDER_THE_HOOD_WORKFLOW.md) — how the current code works, from request to stored run.

## Architecture decision records

- [`adr/001-orchestration-runtime.md`](adr/001-orchestration-runtime.md) — LangGraph default with a sequential fallback.
- [`adr/002-rust-memory-core.md`](adr/002-rust-memory-core.md) — proposed Rust memory core and four graph layers.

## Benchmarks

- [`benchmarks/RUST_BINDING_BENCHMARK.md`](benchmarks/RUST_BINDING_BENCHMARK.md) — experimental PyO3 binding vs the Python graph.
- [`benchmarks/SELECTOR_BENCHMARK.md`](benchmarks/SELECTOR_BENCHMARK.md) — greedy vs Laya context selection.

## Assessments and audits

Point-in-time reports. They are useful history, not current status claims.

- [`assessments/honest.md`](assessments/honest.md) — capability report as inspected in late October 2026.
- [`assessments/SRC_RESEARCHER_AUDIT_FINDINGS.md`](assessments/SRC_RESEARCHER_AUDIT_FINDINGS.md) — researcher-facing correctness audit (1 December 2026).

## Design notes

- [`design-notes/ResearchOS_problem_diagnosis_and_solutions.md`](design-notes/ResearchOS_problem_diagnosis_and_solutions.md) — original diagnosis of the claim/review/coordinator pipeline and the changes made against it.

## Runbooks

- [`runbooks/rollback.md`](runbooks/rollback.md) — backup, restore, and rollback procedure.

## Maintenance

- Add new design documents to the closest folder above and link them here.
- Keep `Executionplan.md` current when a phase gate passes; do not mark work
  complete because a feature flag or design document exists.
- Remove or archive documents that describe a superseded architecture instead of
  leaving contradictory guidance in place. Deleted material remains in git
  history.
