# `src` Researcher-Use Audit Findings

**Audit date:** 2026-12-01  
**Focus:** Correctness and architecture risks affecting evidence selection, claim review, and literature-review output.

## Scope and method

This was a targeted static review of the researcher-facing evidence/reporting path through `src/researchos` and its `src/ctxflow` query dependency, informed by the source graph and existing tests. It was not a line-by-line audit of every module under `src`. The worktree already contained local changes; findings describe the source as inspected in this checkout and may not describe the committed baseline.

## Findings

### High — The registered literature-review tool can include claims a researcher rejected

The API registers `ReviewWriterSkill.write_review` as the `review_writer` tool ([server.py](../../src/researchos/api/server.py#L525)). The writer retrieves generic graph results directly through `CtxFlow.query` and groups claim nodes for synthesis ([review_writer.py](../../src/researchos/skills/review_writer.py#L142), [review_writer.py](../../src/researchos/skills/review_writer.py#L156)). The query engine excludes superseded node status, but does not inspect the claim's `review_status` metadata ([query.py](../../src/ctxflow/query.py#L91)). Consequently, a claim marked `review_status="rejected"` can be included in the review prompt, output, and references.

**Researcher impact:** A claim explicitly rejected during evidence review may reappear as ordinary literature-review material. This conflicts with the report composer, which filters rejected claims through the shared report-evidence policy.

**Verification:** A direct in-memory check using the report-policy test graph found the rejected claim ID in both the generated review text and its references. The existing report-policy test exercises `compose_report_spec`, not this registered review-writer path.

**Recommended direction:** Route review writing through the shared evidence-selection/review-policy layer, or apply the same rejected-claim and provenance rules before constructing prompts. Add a regression test that marks a claim rejected and asserts it cannot enter review text or references.

### Medium — Short research topics silently disable topic filtering

`topic_tokens` only recognizes alphanumeric tokens of at least three characters ([report_policy.py](../../src/researchos/report_policy.py#L33)). When the topic has no resulting tokens, every source receives a score of zero; the selector then skips its topic-match filter because that filter runs only when tokens exist ([report_policy.py](../../src/researchos/report_policy.py#L136)). Sources are consequently selected from the full set in ascending timestamp order, with no warning ([report_policy.py](../../src/researchos/report_policy.py#L142)).

**Researcher impact:** Common short topics or acronyms such as “AI” and “ML” can yield an unscoped report containing unrelated sources; with the current tie-break, older sources are preferred. A direct check confirmed `topic_tokens("AI") == set()`.

**Recommended direction:** Preserve short acronyms as topic terms, and make the empty-token fallback explicit and visible (for example, warn that topic filtering was unavailable rather than silently presenting the result as topic-matched).

### Medium — The legacy review writer returns graph-node references, not source-level citations

`ReviewWriterSkill` documents `max_sources` as a source limit, but passes it as `k` to a query that ranks all graph nodes ([review_writer.py](../../src/researchos/skills/review_writer.py#L118), [review_writer.py](../../src/researchos/skills/review_writer.py#L142)). Its references are then built from every returned node, using the node ID, type, summary, tags, and raw metadata rather than resolving claim provenance to a source record ([review_writer.py](../../src/researchos/skills/review_writer.py#L180), [review_writer.py](../../src/researchos/skills/review_writer.py#L354)). This differs from the source registry, which maintains stable citation keys and bibliographic metadata ([sources.py](../../src/researchos/sources.py#L104), [sources.py](../../src/researchos/sources.py#L346)).

**Researcher impact:** Claim nodes consume the same result budget as papers, so `max_sources` does not guarantee that many papers. The returned reference list can contain internal claim IDs instead of one resolvable scholarly citation per source, making reviews harder to verify or reuse.

**Recommended direction:** Select evidence at the source level, retain each claim's source links, and resolve the final bibliography through the source registry. Keep graph node IDs as trace links, not as the only citation identity.

## Cross-cutting architecture note

There are at least two active report-generation paths: the policy-aware artifact composer and the registered `ReviewWriterSkill`. Their evidence selection, review-state handling, and citation behavior differ. The high-severity issue above is a direct consequence of this split. Converging on one shared evidence-selection and source-citation pipeline would reduce duplicated policy logic and make researcher-visible outputs more consistent.

## Validation

- `python -m pytest -q tests/test_claim_pipeline.py` — **15 passed, 1 skipped**.
- Manual in-memory checks reproduced the rejected-claim inclusion and empty tokenization for “AI”.
- The full test suite was not run; this review is not an exhaustive audit of every `src` module.
