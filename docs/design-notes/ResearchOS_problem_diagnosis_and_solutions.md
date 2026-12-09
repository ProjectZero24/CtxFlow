# ResearchOS: Detailed Problem Diagnosis and Proposed Solutions

## Executive summary

Based on the Coordinator screenshot, ResearchOS appears to be facing a
combination of **knowledge integrity, claim-review scalability,
workflow-state clarity, orchestration policy, and UI information
architecture** issues.

The screenshot directly shows repeated claims in the selected-claim
panel and a Coordinator session waiting for human review of 204 claims,
while report drafting is listed as the next step. The graph counters
(229 nodes and 1109 edges) are not, by themselves, evidence of graph
quality or corruption.

This document distinguishes: - **Visible symptoms** --- directly
observable in the screenshot. - **Likely architectural risks** ---
plausible causes that need to be verified in the code and data. -
**Proposed solutions** --- design and implementation directions.

The recommendation is to temporarily prioritize the integrity of the
claim → evidence → validation → report pipeline before expanding
features.

------------------------------------------------------------------------

# 1. Claim duplication and lack of canonicalization

**Severity: Critical --- Knowledge integrity**

### Visible symptom

The Claim panel displays repeated theorem statements. The same
proposition appears more than once in the panel.

This could be duplicate graph records, duplicated rendering, or repeated
evidence/extraction entries. Inspect the underlying IDs and graph query
before concluding that the graph contains duplicate canonical nodes.

### Problem

ResearchOS may be treating every extraction as a new knowledge object
rather than resolving multiple extractions to a canonical proposition.

Possible causes to investigate: - Re-ingestion of the same source. -
Multiple extraction agents extracting overlapping passages. - Different
prompts producing reformulations. - Reprocessing a source after changing
extraction settings. - Multiple pipelines inserting claims without
coordination. - Missing uniqueness constraints or idempotency checks. -
The UI rendering repeated results from a query or join.

### Why it matters

-   Graph inflation and noisier retrieval.
-   Duplicate claims may be counted as independent corroboration.
-   Confidence calculations may become distorted.
-   Report drafts may repeat findings.
-   Review workload grows unnecessarily.
-   Graph traversal and analytics become less meaningful.
-   Source provenance becomes difficult to inspect.

### Solution: Canonical claim architecture

Do not simply delete similar claims. Preserve original extractions and
provenance, while resolving them to canonical claims when appropriate.

#### Separate the entities

  -----------------------------------------------------------------------
  Entity                              Purpose
  ----------------------------------- -----------------------------------
  `ClaimExtraction`                   A claim text extracted from a
                                      specific passage during a
                                      particular run

  `CanonicalClaim`                    A consolidated proposition in the
                                      knowledge system

  `EvidenceRecord`                    Evidence associated with a claim,
                                      including its source, location and
                                      interpretation

  `ClaimResolution`                   Record of whether an extraction
                                      matched, created, merged with, or
                                      remained separate from a canonical
                                      claim
  -----------------------------------------------------------------------

A `ClaimExtraction` should retain the original text, extraction run,
source passage and model/configuration information. It should not be
silently overwritten when the canonical claim changes.

#### Proposed resolution pipeline

1.  Extract a raw claim.
2.  Normalize superficial formatting and terminology.
3.  Extract structured attributes where feasible: subject, predicate,
    object, qualifiers, assumptions, scope, modality, polarity and
    domain.
4.  Generate a stable normalized fingerprint for exact matching.
5.  Search for candidate canonical claims using lexical and semantic
    retrieval.
6.  Compare candidates using structured attributes and context.
7.  Resolve the extraction to an existing claim, create a new canonical
    claim, or route it to a merge-review queue.
8.  Preserve the resolution decision and its rationale.

#### Matching strategy

  -----------------------------------------------------------------------
  Stage                   Technique               Purpose
  ----------------------- ----------------------- -----------------------
  1                       Exact normalized hash   Detect exact duplicates

  2                       Lexical similarity      Detect near-identical
                                                  text

  3                       Embedding similarity    Retrieve semantically
                                                  similar candidates

  4                       Structural comparison   Compare entities,
                                                  predicates, scope,
                                                  assumptions, qualifiers
                                                  and polarity

  5                       Resolution policy       Merge, link, keep
                                                  separate, or review
  -----------------------------------------------------------------------

**Semantic similarity must not automatically imply equivalence.** A
theorem with different assumptions, a claim with different scope, a
conjecture versus a proved result, or a negated proposition may be
materially different.

#### Idempotent ingestion

Repeated processing of the same document and configuration should not
create redundant records.

Use a stable identity chain such as:

``` text
source_identity
  └── document_version
        └── passage_identity
              └── extraction_run
                    └── claim_extraction
                          └── claim_resolution
                                └── canonical_claim
```

Consider stable fingerprints for source content, document versions and
passage boundaries. Extraction run IDs should still be recorded for
provenance, but they should not automatically force the creation of new
canonical claims.

#### Resolution outcomes

Use explicit statuses, for example: - `matched_existing` -
`created_new` - `possible_duplicate` - `merged` - `rejected_merge` -
`unresolved`

These decisions should be observable and auditable.

#### Implementation checks

-   Check whether the duplicates have distinct node IDs.
-   Inspect the graph query used to populate the claim panel.
-   Check joins and relationship traversal for result multiplication.
-   Re-ingest the same source twice in a test environment.
-   Confirm that canonical claim counts remain stable.
-   Confirm that multiple source passages can be attached to a single
    canonical claim without duplicating the canonical node.

------------------------------------------------------------------------

# 2. Human review is a bottleneck rather than a decision system

**Severity: Critical --- Workflow scalability**

### Visible symptom

-   204 claims need review.
-   The session is waiting for human review.
-   Report drafting appears to be the next step.
-   The research run is completed.

### Problem

The review process may be treating all extracted claims as equally
deserving of manual approval, and possibly blocking report generation
until the entire queue is reviewed.

The issue is not that human review exists. It is that review may lack
prioritization, batching, risk-based routing and a policy for using
claims with different levels of validation.

### Why it matters

-   Large research tasks can create hundreds or thousands of review
    items.
-   Users spend time approving routine claims rather than investigating
    substantive disagreements.
-   A single review gate may stall an otherwise complete session.
-   ResearchOS becomes an extraction system with a manual approval
    bottleneck instead of a research orchestrator.

### Solution: Risk-based human review

Replace a universal review gate with a routing policy.

``` text
Claim extraction
    ↓
Evidence/provenance validation
    ↓
Risk and quality assessment
    ↓
Decision routing
    ├── Eligible for provisional autonomous use
    ├── Prioritized human review
    ├── Conflict resolution
    └── Rejected / insufficient evidence
```

### Suggested review categories

  -----------------------------------------------------------------------
  Category                Example routing         Report policy
  ----------------------- ----------------------- -----------------------
  Strong provenance,      Eligible for autonomous May be used, with
  clear source support,   use under configured    citations and
  low conflict            policy                  disclosure

  Moderate confidence or  Review when relevant    Use cautiously or
  incomplete context                              exclude

  Conflicting sources or  Prioritized review      Highlight conflict;
  materially ambiguous                            avoid asserting as
  wording                                         settled

  Missing provenance or   Reject, re-extract or   Exclude from factual
  unsupported extraction  review                  claims

  High-impact claim or    Mandatory review based  Clearly flag pending
  conclusion-critical     on project policy       verification
  evidence                                        
  -----------------------------------------------------------------------

These categories should not be assigned from an LLM confidence score
alone. Combine provenance checks, extraction quality, source
characteristics, contradictions, context completeness and task-specific
risk. Confidence estimates should be calibrated and validated.

### Review interface improvements

-   Group near-duplicate claims into a single review item.
-   Show claim, source excerpt, surrounding context and citation
    location together.
-   Allow accept, reject, edit, defer and flag conflict.
-   Support batch actions for claims with strong, consistent provenance.
-   Prioritize claims that materially affect the research question or
    report conclusions.
-   Filter by source, topic, confidence/risk, status and claim type.
-   Show what accepting or rejecting the claim changes downstream.
-   Maintain a review audit trail.

### Avoid misleading autonomy

Do not automatically treat a claim as true because it is high
confidence. Autonomous use should mean that it meets a defined
provenance and quality policy, not that the system has established
truth.

------------------------------------------------------------------------

# 3. Coordinator state and next-step logic are unclear

**Severity: High --- Orchestration correctness and UX**

### Visible symptom

The Coordinator shows: - `draft report` as the next step. - Evidence is
ready. - `draft_report:auto` as eligible. - A completed research run. -
A session waiting for human review of claims.

The user is left to reconcile the apparently available report action
with the review-blocked session.

### Problem

The Coordinator may be exposing a candidate action without communicating
whether it is executable, whether it is blocked, or what prerequisite
prevents execution.

The backend may also be mixing action recommendation, action eligibility
and session state.

### Solution: Explicit workflow state machine

Define session states explicitly. Example:

``` text
created
  ↓
running
  ├── completed
  ├── failed
  ├── budget_exhausted
  ├── awaiting_user_input
  └── awaiting_review
          ↓
      review_resolved
          ↓
      ready_for_report
          ↓
      drafting_report
          ↓
      report_completed
```

The exact state model should fit ResearchOS's existing architecture. Do
not introduce states that overlap or contradict one another.

### Separate three concepts

  -----------------------------------------------------------------------
  Concept                             Meaning
  ----------------------------------- -----------------------------------
  Session state                       Overall status of the research
                                      session

  Next-action recommendation          What the Coordinator believes
                                      should happen next

  Action eligibility                  Whether an action can actually
                                      execute, including prerequisites
                                      and budget
  -----------------------------------------------------------------------

An action can be recommended but blocked. The UI should state this
explicitly.

### State transition rules

-   Define valid transitions.
-   Define prerequisites for each transition.
-   Validate transitions server-side.
-   Prevent contradictory state updates.
-   Make retries and resumption idempotent.
-   Record transition reasons and timestamps.
-   Ensure concurrent tasks cannot accidentally overwrite session state.
-   Distinguish user cancellation, system failure, budget exhaustion and
    review blocking.

### Example state display

``` text
Research execution       Completed
Source processing       Completed
Evidence extraction    Completed
Claim validation      Pending review
Report composition    Blocked by review policy
```

The Coordinator should then state the blocking reason and offer the
appropriate action.

------------------------------------------------------------------------

# 4. Action selection, eligibility and execution appear insufficiently separated

**Severity: High --- Agent reliability**

### Visible symptom

The UI presents an automatically chosen next step, a fallback selection
and an eligible action. The session panel simultaneously shows a
human-review blocker.

This is not proof that action selection is faulty, but it warrants an
audit of the decision pipeline.

### Problem

The Coordinator may be relying on a simple rules-based or
single-candidate fallback without a sufficiently explicit distinction
between:

-   Actions proposed by the planner.
-   Actions permitted by policy.
-   Actions whose prerequisites are satisfied.
-   Actions selected for execution.
-   Actions successfully completed.
-   Actions awaiting user approval.

If these concepts are conflated, the Coordinator may display an action
that cannot execute, repeatedly recommend the same action, or fail to
explain its decisions.

### Solution: Action lifecycle

Represent actions as structured objects rather than free-form strings.

Example conceptual schema:

``` json
{
  "action_id": "draft_report",
  "status": "blocked",
  "prerequisites": ["claim_review_policy_satisfied"],
  "reason": "Review threshold or configured report policy not satisfied",
  "selected_by": "coordinator_policy",
  "execution_state": "not_started"
}
```

This is an illustrative schema, not a claim about the existing codebase.

### Suggested action lifecycle

``` text
proposed
  ↓
validated
  ↓
eligible
  ↓
selected
  ↓
queued
  ↓
running
  ├── completed
  ├── failed
  ├── interrupted
  └── awaiting_user
```

A blocked action should be represented explicitly. It should not be
presented as executable.

### Action contract

Each action should define: - Preconditions. - Required inputs. - Budget
requirements. - Permission requirements. - Side effects. - Idempotency
strategy. - Timeout and retry policy. - Expected output. - Failure
states. - Whether human approval is required.

### Coordinator decision record

Persist: - Candidate actions. - Rejected candidates and reason codes
where useful. - Selected action. - Selection policy or selector
version. - Prerequisite validation. - Budget validation. - Execution
result. - Retry history.

This makes coordinator decisions reproducible and debuggable.

------------------------------------------------------------------------

# 5. The evidence model may not sufficiently distinguish claims from evidence

**Severity: Critical --- Research quality**

### Problem to verify

The screenshot shows claim review, but the selected claim appears to be
the primary object. It is unclear whether the system's underlying schema
separates the proposition, the source passage, evidence interpretation
and validation result.

If the system treats a claim as a self-contained knowledge unit, it
risks losing the context needed to verify it.

### Recommended conceptual model

  Object             Purpose
  ------------------ ----------------------------------------------
  Source             Original paper, webpage, dataset or document
  Source version     Specific content snapshot or version
  Passage            Location-specific excerpt from a source
  Claim extraction   Proposition extracted from a passage
  Canonical claim    Consolidated proposition
  Evidence record    Relationship between evidence and a claim
  Analysis           Derived reasoning or computation
  Observation        Result from an analysis
  Citation           Traceable source reference used in a report
  Research task      Workflow task performed by the Coordinator

### Evidence record should capture

-   Source and version.
-   Passage or location.
-   Supporting, contradicting or contextual relationship.
-   Original excerpt.
-   Evidence extraction method.
-   Relevant assumptions or scope.
-   Verification status.
-   Reviewer decision, if applicable.
-   Provenance to the extraction run.
-   Timestamp or processing context.

### Evidence relationship types

Consider explicitly representing relationships such as: - `supports` -
`contradicts` - `qualifies` - `contextualizes` - `derived_from`

Do not treat multiple evidence records as independent confirmation when
they originate from the same source or depend on the same underlying
information.

### Evidence validation pipeline

``` text
Extracted claim
    ↓
Locate source passage
    ↓
Validate source reference
    ↓
Check passage-context alignment
    ↓
Assess support / contradiction / qualification
    ↓
Store evidence relation
    ↓
Review or policy decision
```

### Validation checks

-   Does the passage actually contain the relevant information?
-   Does the extraction preserve qualifiers and scope?
-   Is the passage supporting, contradicting or merely discussing the
    claim?
-   Does the cited location resolve?
-   Is the source version recorded?
-   Is the claim based on an interpretation rather than explicit source
    wording?
-   Does the evidence depend on another claim or source?

------------------------------------------------------------------------

# 6. Graph quality and semantic discipline need measurable validation

**Severity: High --- Knowledge infrastructure**

### Visible symptom

The graph displays 229 nodes and 1109 edges.

These metrics are not inherently bad or good. The issue is that node and
edge counts alone do not tell the user whether the graph is useful,
coherent, grounded or contaminated by duplicates.

### Problem

If the graph is primarily populated by unconstrained extraction, it may
contain: - Duplicate nodes. - Incorrect relationships. - Unsupported
claims. - Missing provenance. - Inconsistent entity naming. - Unclear
edge semantics. - Contradictory statements represented without
context. - Dangling or invalid references.

### Solution: Graph integrity layer

Establish structural and semantic checks.

#### Structural invariants

-   Every evidence record points to a valid claim and source/passage.
-   Every source passage belongs to a valid source version.
-   Every canonical claim has a stable identity.
-   Every extraction has traceable provenance.
-   Every relationship uses an allowed type.
-   No unintended duplicate canonical nodes exist.
-   No orphaned records are left by failed processing.
-   Deletion, archival and versioning rules are consistent.

#### Semantic invariants

-   Claims preserve polarity and qualifiers.
-   Contradictions are not silently merged.
-   Source support is not conflated with truth.
-   Claims from different scopes remain distinguishable.
-   Derived observations retain their dependency lineage.
-   Evidence independence is not assumed without checking.

#### Graph metrics to monitor

  Metric                                What it tells you
  ------------------------------------- -----------------------------
  Canonical claims per source           Extraction volume
  Duplicate-candidate rate              Potential duplication
  Merge precision on reviewed samples   Quality of deduplication
  Claims with valid provenance          Grounding coverage
  Claims with evidence relations        Evidence linkage
  Orphan claim rate                     Graph integrity
  Conflicting claim clusters            Research ambiguity
  Sources per canonical claim           Cross-source linkage
  Evidence review rate                  Human workload
  Unresolved claim rate                 Quality or workflow backlog

Do not optimize the graph for raw density or edge count. Optimize for
reliable retrieval, traceability, useful relationships and correct
provenance.

------------------------------------------------------------------------

# 7. Report drafting is coupled too tightly to claim review

**Severity: High --- Product workflow**

### Visible symptom

The Coordinator lists `draft report` as the next step, while the session
waits for claim review.

### Problem

Report drafting may be blocked by a global review requirement, rather
than being governed by the quality and status of the evidence required
for the specific report.

This could prevent a user from receiving a useful preliminary report
even when a substantial amount of validated evidence is available.

### Solution: Evidence-aware report composition

Allow report generation under a defined policy, rather than requiring
every extracted claim to be reviewed.

Possible report modes:

  -----------------------------------------------------------------------
  Mode                                Policy
  ----------------------------------- -----------------------------------
  Verified-only                       Uses claims meeting the
                                      verification policy

  Provisional                         Uses eligible claims and clearly
                                      flags unresolved evidence

  Review-complete                     Requires the configured review
                                      threshold or review completion

  Evidence-gap report                 Summarizes findings, contradictions
                                      and missing evidence without
                                      asserting unresolved claims as
                                      facts
  -----------------------------------------------------------------------

### Report composition workflow

``` text
Research scope
    ↓
Retrieve relevant canonical claims
    ↓
Retrieve linked evidence and provenance
    ↓
Apply report policy
    ↓
Build outline
    ↓
Draft sections
    ↓
Citation verification
    ↓
Quality checks
    ↓
Render report
```

### Report quality gates

-   Every factual assertion is linked to evidence or explicitly labeled
    as inference.
-   Citations resolve to the source and passage.
-   Contradictions are represented appropriately.
-   Unverified claims are flagged or excluded according to policy.
-   Unsupported conclusions are identified.
-   Source limitations and gaps are disclosed.
-   The report retains traceability to underlying graph records.

### Important principle

A report should not be blocked merely because the graph contains
unreviewed claims that are irrelevant to that report. Its eligibility
should depend on the evidence it actually uses and the configured report
policy.

------------------------------------------------------------------------

# 8. The Coordinator UI does not adequately explain what the system is doing

**Severity: Medium--High --- Usability and trust**

### Visible symptom

The current screen contains: - Next step. - Automatic run settings. -
Session status. - Eligible actions. - History. - A review blocker.

These elements are useful, but the user must infer how they relate.

### Problem

The Coordinator exposes system state without giving enough contextual
explanation. A research orchestrator should make its decisions
understandable, not merely expose task labels and status strings.

### Solution: Contextual decision panel

Every Coordinator state should communicate:

1.  What has completed.
2.  What is currently happening.
3.  What is blocked.
4.  Why it is blocked.
5.  What will happen next.
6.  What the user can do.
7.  What the system will do automatically.
8.  What budget remains.

### Proposed layout

``` text
RESEARCH SESSION
Research execution: Completed
Evidence extraction: Completed
Claim validation: Pending review
Report composition: Blocked by policy

CURRENT BLOCKER
Review policy requires additional validation.
14 claims are prioritized for review.
The remaining claims are eligible for provisional use
under the current report policy.

NEXT ACTION
Review prioritized claims

AFTER REVIEW
The Coordinator will draft the report, validate citations,
and flag unresolved contradictions.
```

The example values are illustrative.

### Improve information hierarchy

-   Keep the session status and blocker at the top.
-   Make the next actionable task the primary focus.
-   Separate action settings from the session's actual state.
-   Keep history and diagnostics available but secondary.
-   Provide a detailed decision trace in an expandable section.
-   Avoid presenting eligibility, recommendation and execution as
    equivalent statuses.

------------------------------------------------------------------------

# 9. Automatic runs need clearer budget and stopping policies

**Severity: Medium--High --- Agent control**

### Visible symptom

The Coordinator has: - Max steps: 8. - Max minutes: 30. - Max research
runs: 2.

These are useful controls, but the screenshot does not show how the
system uses the budgets, or what happens when the budget is exhausted.

### Problem

A research agent can waste budget on repeated actions, redundant
searches, loops, or low-value tasks if it lacks effective stopping
criteria.

A budget cap alone does not guarantee useful execution.

### Solution: Budget-aware planning and stopping

Define separate budgets for: - Time. - Tool calls. - Research runs. -
Tokens or model cost. - Search depth. - Source processing. - Report
generation. - Optional computation.

### Stopping conditions

The Coordinator should stop or request user input when: - The research
question has adequate coverage under the configured policy. - Further
research has low expected value. - Sources are inaccessible. - A
critical ambiguity cannot be resolved. - The budget is exhausted. - A
review requirement is reached. - The task requires an unavailable
capability.

### Research task evaluation

Before executing another task, the Coordinator should consider: - What
uncertainty will this action reduce? - Does it add new evidence? - Is it
redundant with existing work? - Does the result affect the research
objective? - Is the expected benefit worth the cost?

### User-facing budget display

``` text
Time budget       18 / 30 minutes
Research runs      1 / 2
Tasks completed    5 / 8
Pending review     14 prioritized claims
```

Use real values and clearly identify whether the display reflects actual
usage or estimates.

------------------------------------------------------------------------

# 10. Missing evaluation and regression tests for the knowledge pipeline

**Severity: Critical --- Engineering confidence**

### Problem

The screenshot cannot tell us whether the system has automated tests for
deduplication, evidence grounding, coordinator state transitions or
report quality. These should be verified.

A research pipeline needs measurable quality, not just successful
execution.

### Solution: Establish an evaluation suite

#### A. Claim extraction

Measure: - Claim precision. - Claim recall on a curated sample. -
Qualifier preservation. - Scope preservation. - Negation handling. -
Extraction reproducibility.

#### B. Claim deduplication

Measure: - Merge precision. - Merge recall. - False merge rate. - False
split rate. - Duplicate canonical claims after repeated ingestion.

`<text color="warning" weight="medium">`{=html}False merges are
particularly dangerous.`</text>`{=html} Two distinct claims being
incorrectly merged can destroy important context, while false splits
usually create redundant objects. Both matter, but the risk profile is
different.

#### C. Evidence grounding

Measure: - Source passage retrieval accuracy. - Citation validity. -
Support classification precision. - Contradiction detection. -
Provenance completeness. - Evidence relation accuracy.

#### D. Coordinator

Measure: - Correct next-action selection. - Invalid action selection
rate. - Blocked action detection. - State transition correctness. -
Budget adherence. - Retry behavior. - Loop detection. - Resumption
correctness.

#### E. Report quality

Measure: - Citation coverage. - Unsupported assertion rate. - Citation
correctness. - Contradiction coverage. - Source diversity where
relevant. - Relevance to the research question. - Claim-to-source
traceability.

#### F. Regression scenarios

Build automated test cases for:

1.  Same source ingested twice.
2.  Same passage extracted by multiple agents.
3.  Similar claims with different qualifiers.
4.  Contradictory claims from two sources.
5.  Claim with missing provenance.
6.  Source version changed.
7.  Failed extraction retry.
8.  Interrupted coordinator run.
9.  Review queue containing hundreds of claims.
10. Report requested while review is pending.
11. Budget exhausted before report drafting.
12. Concurrent tasks attempting state transitions.
13. Rejected claim referenced by an existing report.
14. A report requiring only a subset of claims that are already
    verified.

------------------------------------------------------------------------

# 11. Proposed target architecture

The following is a conceptual architecture, not a description of your
existing implementation.

``` mermaid
flowchart TD
    A[Source ingestion] --> B[Document versioning]
    B --> C[Passage segmentation]
    C --> D[Claim extraction]
    D --> E[Claim normalization]
    E --> F[Claim resolution]
    F --> G[Canonical claim registry]
    C --> H[Evidence extraction]
    H --> I[Evidence validation]
    G --> J[Evidence and claim graph]
    I --> J
    J --> K[Risk-based review]
    K --> L[Report policy]
    L --> M[Report planning]
    M --> N[Draft generation]
    N --> O[Citation and quality validation]
    O --> P[Final report]
    Q[Coordinator and budget policy] --> A
    Q --> D
    Q --> H
    Q --> K
    Q --> L
    Q --> M
```

### Architectural principles

-   **Immutable provenance:** Original source passages and extraction
    records should remain traceable.
-   **Canonical knowledge:** Consolidated claims are separate from
    extraction outputs.
-   **Idempotent processing:** Repeated processing does not
    unintentionally create redundant canonical records.
-   **Evidence-first:** Reports depend on evidence and policy, not
    solely on generated claim text.
-   **Explicit state:** Session, task and action states are
    well-defined.
-   **Risk-based review:** Human attention is allocated where it is most
    valuable.
-   **Policy-driven execution:** Coordinator actions have validated
    prerequisites and permissions.
-   **Observable decisions:** Actions, resolutions, failures and state
    transitions are recorded.
-   **Evaluation-driven:** Quality metrics and regression tests are
    built into development.

------------------------------------------------------------------------

# 12. Recommended implementation order

## Phase 1 --- Investigate and stabilize data integrity

**Priority: P0**

-   [ ] Inspect the duplicated claims' IDs and query results.
-   [ ] Determine whether duplication is in storage or UI rendering.
-   [ ] Check source re-ingestion behavior.
-   [ ] Audit claim identity and uniqueness rules.
-   [ ] Implement idempotent ingestion.
-   [ ] Separate claim extractions from canonical claims.
-   [ ] Introduce claim resolution.
-   [ ] Build duplicate and false-merge tests.

**Exit criteria:** Repeated ingestion and overlapping extraction runs do
not create unintended duplicate canonical claims. Original extraction
provenance remains intact.

## Phase 2 --- Rebuild the review policy

**Priority: P0**

-   [ ] Define claim review categories.
-   [ ] Define risk and provenance-based routing.
-   [ ] Group duplicate candidates for review.
-   [ ] Implement prioritized review.
-   [ ] Add batch actions.
-   [ ] Add claim-level provenance display.
-   [ ] Define policy for provisional claims.
-   [ ] Ensure high-impact claims can be flagged for mandatory review.

**Exit criteria:** The system no longer requires uniform manual review
for every claim by default. Review decisions are auditable and
policy-driven.

## Phase 3 --- Formalize Coordinator states and action lifecycle

**Priority: P1**

-   [ ] Define session state machine.
-   [ ] Define task state machine.
-   [ ] Define action lifecycle.
-   [ ] Separate recommendation from eligibility.
-   [ ] Validate action prerequisites server-side.
-   [ ] Add transition validation.
-   [ ] Make retries and resumption safe.
-   [ ] Add decision records and reason codes.

**Exit criteria:** Coordinator states, actions and blockers are
consistent, explainable and recoverable.

## Phase 4 --- Improve evidence and graph integrity

**Priority: P1**

-   [ ] Formalize source and passage entities.
-   [ ] Define evidence records.
-   [ ] Define evidence relationship types.
-   [ ] Validate provenance.
-   [ ] Add structural graph invariants.
-   [ ] Add semantic integrity checks.
-   [ ] Track graph quality metrics.
-   [ ] Test contradiction and dependency handling.

**Exit criteria:** Claims and evidence are traceable, and graph
integrity is measurable.

## Phase 5 --- Make report drafting policy-aware

**Priority: P1**

-   [ ] Implement verified-only report mode.
-   [ ] Implement provisional report mode.
-   [ ] Implement review-complete mode.
-   [ ] Implement evidence-gap reporting.
-   [ ] Validate citations.
-   [ ] Detect unsupported assertions.
-   [ ] Highlight contradictions and unresolved claims.
-   [ ] Make report eligibility dependent on the evidence actually used.

**Exit criteria:** Report generation is governed by explicit quality
policy, and irrelevant unreviewed claims do not unnecessarily block a
report.

## Phase 6 --- Improve Coordinator workstation UX

**Priority: P2**

-   [ ] Redesign the next-step panel around actionable state.
-   [ ] Clearly display blockers.
-   [ ] Explain decisions and policy.
-   [ ] Show budget usage.
-   [ ] Show completed, active and pending tasks.
-   [ ] Keep history and diagnostics accessible.
-   [ ] Add contextual review workflows.

**Exit criteria:** Users can understand the state, blocker, next action
and expected outcome without interpreting multiple disconnected panels.

## Phase 7 --- Build evaluation and regression infrastructure

**Priority: P0/P1 --- Run continuously**

-   [ ] Create a curated evaluation dataset.
-   [ ] Evaluate claim extraction.
-   [ ] Evaluate claim resolution.
-   [ ] Evaluate evidence grounding.
-   [ ] Evaluate coordinator selection.
-   [ ] Evaluate report citation quality.
-   [ ] Run regression scenarios.
-   [ ] Track quality metrics across model and prompt changes.

**Exit criteria:** Changes to the pipeline can be evaluated
quantitatively and compared with prior baselines.

------------------------------------------------------------------------

# 13. What should not be prioritized right now

Until the claim/evidence/review/report pipeline is stable, avoid
prioritizing:

-   More graph visualizations without integrity improvements.
-   More agent types without action contracts.
-   More extraction volume without deduplication.
-   More autonomous runs without stopping criteria.
-   More report templates without citation validation.
-   Cosmetic Coordinator redesigns that do not fix state clarity.
-   Increasing graph node or edge counts as a success metric.

These may still be useful later, but they do not address the primary
risks exposed by the screenshot.

------------------------------------------------------------------------

# Final assessment

ResearchOS already has visible components of a research workflow: source
management, evidence, graph knowledge, a Coordinator, activity history
and report-oriented actions.

The main concern is whether these components operate on **reliable,
canonical, provenance-preserving knowledge** and whether the Coordinator
has enough policy and state discipline to orchestrate them without
creating excessive human workload.

The highest-value work is:

1.  **Claim canonicalization and idempotency.**
2.  **Evidence integrity and provenance.**
3.  **Risk-based review rather than universal blocking.**
4.  **Explicit Coordinator state and action lifecycle.**
5.  **Evidence-aware report generation.**
6.  **Automated quality evaluation and regression testing.**

The objective should not be to make ResearchOS extract more claims,
build a larger graph or run more agents. The objective should be to make
it reliably transform research sources into **traceable evidence,
defensible knowledge and reports whose claims can be verified**.

------------------------------------------------------------------------

# Implementation status

Verified against the code before implementation, then addressed:

| Area | Finding in the code | Change |
|---|---|---|
| 1. Claim duplication | Claim ids were random; no claim-text deduplication on any ingestion path; sources without DOI/arXiv were re-created on re-ingest; every abstract sentence became a claim | `researchos.claim_identity`: shared `ingest_claim` (exact-fingerprint resolution, extraction provenance list, multi-source edges, `possible_duplicate` flags); source identity by DOI, arXiv, canonical URL, then title + year; `scripts/claim_dedup.py` audit/merge with conflict flags |
| 2. Review bottleneck | Review gate counted every unreviewed claim in the project | Deterministic review priority with reasons, priority-sorted queue with grouped duplicate candidates, batch review by selection or source |
| 3/4. Coordinator state and actions | Statuses were free strings; blocked actions were not represented; preview and session state were conflated in the UI | Validated session lifecycle with recorded transitions, decision record, `blocked` actions with reason codes, `usage` against budgets, `low_yield` stop |
| 5/6. Evidence and graph integrity | No integrity checks or quality metrics; `qualifies` relation missing | `qualifies` / `possible_duplicate_of` relations; `researchos.graph_quality` and `GET /api/graph/quality`; support counted by distinct sources. Passages and source versions stay as claim metadata (section, page, span, source hash) for now |
| 7. Report coupling | The builder included unreviewed claims while the coordinator blocked on project-wide counts | Per-project report policy (`provisional`, `verified_only`, `review_complete`) used by both the composer and the coordinator gate, evaluated on the report's relevant claims only |
| 8/9. Coordinator UI and budgets | Configured limits shown instead of usage | Panel shows "if started now", blocked actions, report policy and evaluation, blocker, used/limit budgets and transitions |
| 10. Evaluation | No dedup or regression coverage | `researchos.eval.claim_resolution` labelled pairs (false-merge rate gated at zero) and `tests/test_claim_pipeline.py` regression scenarios |
| Claim similarity | Near-duplicate detection used word (Jaccard) overlap, which misses paraphrases | `researchos.claim_similarity`: BGE embeddings stored in pgvector (`migrations/007_claim_embeddings.sql`, HNSW cosine) or memory, candidates verified by NLI mutual entailment (`cross-encoder/nli-deberta-v3-xsmall`) plus a number check. Calibrated on the labelled set: paraphrase flag recall 0.8, false-flag and false-merge rate 0 (lexical fallback: recall 0) |
