"""Report policy: which claims a report may use, and whether it can be drafted.

A report is governed by the evidence it would actually use, not by the review
state of every claim in the project. :func:`select_report_evidence` is the one
selection both the report composer and the coordinator's drafting gate call:

``provisional`` (default)
    Accepted and unreviewed claims are used; unreviewed ones are labelled as
    pending verification in the report.
``verified_only``
    Only accepted claims are used; relevant unreviewed claims are left out and
    counted as an evidence gap. While no relevant claim is accepted and some
    await review, drafting is blocked (analyses alone do not unblock it).
``review_complete``
    Like ``verified_only``, but drafting waits until every relevant claim has
    been reviewed.

Rejected claims are never used under any policy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from researchos.sources import SOURCE_NODE_TYPES, claim_sources, node_status

REPORT_POLICIES = ("provisional", "verified_only", "review_complete")
DEFAULT_REPORT_POLICY = "provisional"
MAX_CONTESTED_PER_SOURCE = 3

_WORD = re.compile(r"[a-z0-9]{3,}")
_STOP = frozenset("the and for with that this from are was were has have been into using use our their its".split())


def topic_tokens(text: str) -> Set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def normalize_policy(value: Any) -> str:
    policy = str(value or DEFAULT_REPORT_POLICY).strip().lower()
    if policy not in REPORT_POLICIES:
        raise ValueError(f"report policy must be one of {list(REPORT_POLICIES)}.")
    return policy


def _review(node: Any) -> str:
    return str((node.metadata or {}).get("review_status") or "unreviewed")


@dataclass
class ReportSelection:
    """The sources and claims a report would use under a policy."""

    policy: str
    sources: List[Any] = field(default_factory=list)
    claims: Dict[str, List[Any]] = field(default_factory=dict)  # source id -> usable claims
    contested: List[Any] = field(default_factory=list)
    unreviewed: List[str] = field(default_factory=list)  # relevant unreviewed claim ids
    excluded_unreviewed: List[str] = field(default_factory=list)  # left out by the policy
    warnings: List[str] = field(default_factory=list)

    @property
    def claim_count(self) -> int:
        return sum(len(c) for c in self.claims.values())

    @property
    def accepted_count(self) -> int:
        return sum(1 for claims in self.claims.values() for c in claims if _review(c) == "accepted")

    @property
    def provisional_ids(self) -> List[str]:
        return [c.id for claims in self.claims.values() for c in claims if _review(c) == "unreviewed"]

    def eligibility(self, has_analyses: bool = False) -> Dict[str, Any]:
        """Whether a report can be drafted now, with a reason code and message."""
        pending = len(self.unreviewed)
        if self.policy == "review_complete" and pending:
            return {"eligible": False, "reason": "review_policy",
                    "message": f"{pending} relevant claim(s) must be reviewed first "
                               "(report policy: review_complete).",
                    "pending_review": pending}
        if self.policy != "provisional" and not self.claim_count and pending:
            # Analyses alone do not unblock a report whose relevant literature
            # is entirely unverified: it would silently omit all of it.
            return {"eligible": False, "reason": "review_policy",
                    "message": f"No relevant claim has been accepted yet; {pending} relevant claim(s) "
                               f"await review (report policy: {self.policy}).",
                    "pending_review": pending}
        if not self.sources and not has_analyses:
            return {"eligible": False, "reason": "no_evidence",
                    "message": "There are no relevant sources, analyses or charts to report on.",
                    "pending_review": pending}
        return {"eligible": True, "reason": "ok", "message": "", "pending_review": pending}

    def summary(self) -> Dict[str, Any]:
        return {
            "policy": self.policy,
            "sources": len(self.sources),
            "claims": self.claim_count,
            "accepted": self.accepted_count,
            "provisional": len(self.provisional_ids),
            "relevant_unreviewed": len(self.unreviewed),
            "excluded_unreviewed": len(self.excluded_unreviewed),
        }


def select_report_evidence(
    project_id: str,
    graph: Any,
    *,
    topic: str = "",
    policy: Optional[str] = None,
    max_sources: int = 12,
    max_claims_per_source: int = 6,
) -> ReportSelection:
    """Rank sources by topic and pick the claims the policy allows."""
    policy = normalize_policy(policy)
    selection = ReportSelection(policy=policy)
    nodes = [n for n in graph.graph.all_nodes()
             if str((n.metadata or {}).get("project_id") or project_id) == project_id]
    papers = [n for n in nodes if n.node_type in SOURCE_NODE_TYPES]
    claims_by_source: Dict[str, List[Any]] = {}
    for node in nodes:
        if node.node_type in SOURCE_NODE_TYPES or node.node_type == "note":
            continue
        if _review(node) == "rejected":
            continue
        for source_id in claim_sources(graph, node.id):
            claims_by_source.setdefault(source_id, []).append(node)

    usable_review = {"accepted", "unreviewed"} if policy == "provisional" else {"accepted"}
    tokens = topic_tokens(topic)

    def score(paper: Any) -> float:
        if not tokens:
            return 0.0
        text = paper.content + " " + " ".join(c.content for c in claims_by_source.get(paper.id, []))
        return len(tokens & topic_tokens(text)) / len(tokens)

    ranked = sorted(papers, key=lambda p: (-score(p), p.timestamp, p.id))
    if tokens:
        relevant = [p for p in ranked if score(p) > 0]
        if not relevant:
            selection.warnings.append("No source matched the topic; including the most recent sources instead.")
            relevant = ranked
        ranked = relevant

    seen: Set[str] = set()
    for paper in ranked:
        if len(selection.sources) >= max_sources:
            break
        claims = sorted(claims_by_source.get(paper.id, []), key=lambda c: (c.timestamp, c.id))
        # A claim backed by several sources is reported once, under the first.
        claims = [c for c in claims if c.id not in seen]
        active = [c for c in claims if node_status(c) == "active"]
        usable = [c for c in active if _review(c) in usable_review]
        unreviewed = [c.id for c in active if _review(c) == "unreviewed"]
        selection.unreviewed.extend(unreviewed)
        if policy != "provisional":
            selection.excluded_unreviewed.extend(unreviewed)
            if not usable:
                # Relevant but unverified: counted as pending review, not reported.
                seen.update(unreviewed)
                continue
        selection.sources.append(paper)
        seen.update(c.id for c in claims)
        if len(usable) > max_claims_per_source:
            selection.warnings.append(
                f"{len(usable) - max_claims_per_source} claim(s) from {paper.id} omitted."
            )
        selection.claims[paper.id] = usable[:max_claims_per_source]
        selection.contested.extend(
            [c for c in claims if node_status(c) != "active"][:MAX_CONTESTED_PER_SOURCE]
        )
    if selection.excluded_unreviewed:
        selection.warnings.append(
            f"{len(selection.excluded_unreviewed)} relevant unreviewed claim(s) left out "
            f"(report policy: {policy})."
        )
    return selection
