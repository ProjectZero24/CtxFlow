"""Metrics for the context-selector benchmark.

The metrics answer one question: given the same candidate set and token
budget, did a selector put the memories that matter into the context without
putting the memories that must not appear there?

Labels are per memory:

* ``must_include`` — required to answer the query (graded gain 2)
* ``neutral`` — harmless background (graded gain 1)
* ``must_exclude`` — stale, superseded, contradicted or unrelated (gain 0)

Reported metrics per case:

``must_include_recall``
    Fraction of required memories that reached the context.
``must_exclude_violation``
    Fraction of forbidden memories that reached the context (lower is better).
``precision``
    Fraction of selected memories that were required.
``ndcg``
    Graded ranking quality over the selected order.
``answer_key_recall``
    Fraction of required answer substrings present in the selected text.
``budget_utilization``
    Selected tokens divided by the token budget.
``latency_ms``
    Wall-clock retrieval time for the case.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from researchos.eval.selector_dataset import SelectorCase

MUST_INCLUDE_GAIN = 2.0
NEUTRAL_GAIN = 1.0
MUST_EXCLUDE_GAIN = 0.0


def _normalize(text: str) -> str:
    return " ".join(text.lower().split())


def text_contains(haystack: str, needle: str) -> bool:
    """Return whether *needle* appears in *haystack* after normalisation."""

    if not haystack or not needle:
        return False
    return _normalize(needle) in _normalize(haystack)


def _dcg(gains: Sequence[float]) -> float:
    return sum(
        (2.0 ** gain - 1.0) / math.log2(index + 2.0)
        for index, gain in enumerate(gains)
    )


def ndcg_at_k(selected_ids: Sequence[str], labels: Mapping[str, float]) -> float:
    """Normalised discounted cumulative gain for a selected ordering."""

    if not selected_ids:
        return 0.0
    gains = [labels.get(memory_id, NEUTRAL_GAIN) for memory_id in selected_ids]
    ideal = sorted(labels.values(), reverse=True)[: len(selected_ids)]
    ideal_dcg = _dcg(ideal)
    return _dcg(gains) / ideal_dcg if ideal_dcg > 0 else 0.0


def _percentile(values: Sequence[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(percentile / 100.0 * len(ordered)) - 1))
    return ordered[index]


@dataclass
class CaseResult:
    """One system's outcome on one case."""

    case_id: str
    category: str
    domain: str
    system: str
    selector_name: str
    candidate_count: int
    selected_ids: List[str]
    selected_count: int
    selected_tokens: int
    token_budget: int
    must_include_recall: float
    must_exclude_violation: float
    precision: float
    ndcg: float
    answer_key_recall: float
    budget_utilization: float
    latency_ms: float
    error: Optional[str] = None
    fallback: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "category": self.category,
            "domain": self.domain,
            "system": self.system,
            "selector_name": self.selector_name,
            "candidate_count": self.candidate_count,
            "selected_ids": list(self.selected_ids),
            "selected_count": self.selected_count,
            "selected_tokens": self.selected_tokens,
            "token_budget": self.token_budget,
            "must_include_recall": round(self.must_include_recall, 4),
            "must_exclude_violation": round(self.must_exclude_violation, 4),
            "precision": round(self.precision, 4),
            "ndcg": round(self.ndcg, 4),
            "answer_key_recall": round(self.answer_key_recall, 4),
            "budget_utilization": round(self.budget_utilization, 4),
            "latency_ms": round(self.latency_ms, 3),
            "error": self.error,
            "fallback": self.fallback,
        }


def evaluate_case(
    case: SelectorCase,
    *,
    system: str,
    selector_name: str,
    selected_ids: Sequence[str],
    selected_texts: Sequence[str],
    selected_tokens: int,
    candidate_count: int,
    latency_ms: float,
    error: Optional[str] = None,
    fallback: bool = False,
) -> CaseResult:
    """Score one selector output against a case's labels."""

    selected = list(selected_ids)
    if error is not None:
        return CaseResult(
            case_id=case.id,
            category=case.category,
            domain=case.domain,
            system=system,
            selector_name=selector_name,
            candidate_count=candidate_count,
            selected_ids=selected,
            selected_count=len(selected),
            selected_tokens=selected_tokens,
            token_budget=case.token_budget,
            must_include_recall=0.0,
            must_exclude_violation=0.0,
            precision=0.0,
            ndcg=0.0,
            answer_key_recall=0.0,
            budget_utilization=0.0,
            latency_ms=latency_ms,
            error=error,
            fallback=fallback,
        )

    selected_set = set(selected)
    required = set(case.must_include)
    forbidden = set(case.must_exclude)

    recall = (
        len(required & selected_set) / len(required) if required else 1.0
    )
    violation = (
        len(forbidden & selected_set) / len(forbidden) if forbidden else 0.0
    )
    precision = (
        len(required & selected_set) / len(selected_set) if selected_set else 0.0
    )

    labels = {memory.id: NEUTRAL_GAIN for memory in case.memories}
    labels.update({memory_id: MUST_INCLUDE_GAIN for memory_id in required})
    labels.update({memory_id: MUST_EXCLUDE_GAIN for memory_id in forbidden})
    ndcg = ndcg_at_k(selected, labels)

    combined_text = "\n".join(selected_texts)
    if case.answer_keys:
        hits = sum(
            1 for key in case.answer_keys if text_contains(combined_text, key)
        )
        answer_key_recall = hits / len(case.answer_keys)
    else:
        answer_key_recall = 1.0

    utilization = (
        selected_tokens / case.token_budget if case.token_budget > 0 else 0.0
    )

    return CaseResult(
        case_id=case.id,
        category=case.category,
        domain=case.domain,
        system=system,
        selector_name=selector_name,
        candidate_count=candidate_count,
        selected_ids=selected,
        selected_count=len(selected),
        selected_tokens=selected_tokens,
        token_budget=case.token_budget,
        must_include_recall=recall,
        must_exclude_violation=violation,
        precision=precision,
        ndcg=ndcg,
        answer_key_recall=answer_key_recall,
        budget_utilization=utilization,
        latency_ms=latency_ms,
        error=error,
        fallback=fallback,
    )


@dataclass
class AggregateResult:
    """Aggregate metrics for one system over a suite."""

    system: str
    selector_name: str
    cases: int
    errors: int
    fallback_cases: int
    must_include_recall: float
    must_exclude_violation: float
    precision: float
    ndcg: float
    answer_key_recall: float
    tokens_per_case: float
    budget_utilization: float
    latency_mean_ms: float
    latency_p50_ms: float
    latency_p95_ms: float
    by_category: Dict[str, Dict[str, float]] = field(default_factory=dict)
    case_results: List[CaseResult] = field(default_factory=list)

    @property
    def error_rate(self) -> float:
        return self.errors / self.cases if self.cases else 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "system": self.system,
            "selector_name": self.selector_name,
            "cases": self.cases,
            "errors": self.errors,
            "error_rate": round(self.error_rate, 4),
            "fallback_cases": self.fallback_cases,
            "must_include_recall": round(self.must_include_recall, 4),
            "must_exclude_violation": round(self.must_exclude_violation, 4),
            "precision": round(self.precision, 4),
            "ndcg": round(self.ndcg, 4),
            "answer_key_recall": round(self.answer_key_recall, 4),
            "tokens_per_case": round(self.tokens_per_case, 2),
            "budget_utilization": round(self.budget_utilization, 4),
            "latency_mean_ms": round(self.latency_mean_ms, 2),
            "latency_p50_ms": round(self.latency_p50_ms, 2),
            "latency_p95_ms": round(self.latency_p95_ms, 2),
            "by_category": self.by_category,
        }


def _mean(values: Iterable[float]) -> float:
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def aggregate_results(
    system: str, selector_name: str, results: Sequence[CaseResult]
) -> AggregateResult:
    """Aggregate per-case results, including a per-category breakdown."""

    if not results:
        return AggregateResult(
            system=system,
            selector_name=selector_name,
            cases=0,
            errors=0,
            fallback_cases=0,
            must_include_recall=0.0,
            must_exclude_violation=0.0,
            precision=0.0,
            ndcg=0.0,
            answer_key_recall=0.0,
            tokens_per_case=0.0,
            budget_utilization=0.0,
            latency_mean_ms=0.0,
            latency_p50_ms=0.0,
            latency_p95_ms=0.0,
        )

    by_category: Dict[str, Dict[str, float]] = {}
    for category in sorted({result.category for result in results}):
        subset = [result for result in results if result.category == category]
        by_category[category] = {
            "cases": len(subset),
            "must_include_recall": round(
                _mean(item.must_include_recall for item in subset), 4
            ),
            "must_exclude_violation": round(
                _mean(item.must_exclude_violation for item in subset), 4
            ),
            "precision": round(_mean(item.precision for item in subset), 4),
            "ndcg": round(_mean(item.ndcg for item in subset), 4),
            "answer_key_recall": round(
                _mean(item.answer_key_recall for item in subset), 4
            ),
        }

    latencies = [result.latency_ms for result in results]
    return AggregateResult(
        system=system,
        selector_name=selector_name,
        cases=len(results),
        errors=sum(1 for result in results if result.error is not None),
        fallback_cases=sum(1 for result in results if result.fallback),
        must_include_recall=_mean(result.must_include_recall for result in results),
        must_exclude_violation=_mean(
            result.must_exclude_violation for result in results
        ),
        precision=_mean(result.precision for result in results),
        ndcg=_mean(result.ndcg for result in results),
        answer_key_recall=_mean(result.answer_key_recall for result in results),
        tokens_per_case=_mean(result.selected_tokens for result in results),
        budget_utilization=_mean(result.budget_utilization for result in results),
        latency_mean_ms=_mean(latencies),
        latency_p50_ms=_percentile(latencies, 50),
        latency_p95_ms=_percentile(latencies, 95),
        by_category=by_category,
        case_results=list(results),
    )


__all__ = [
    "AggregateResult",
    "CaseResult",
    "aggregate_results",
    "evaluate_case",
    "ndcg_at_k",
    "text_contains",
]
