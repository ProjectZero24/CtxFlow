"""Benchmark greedy context packing against Laya context selection.

Both systems run on the same case, store and candidate set. The only
difference is the selector:

* ``greedy`` — :class:`researchos.memory.context.MemoryContextProvider`
  takes the retrieval-ranked candidates until the token budget is full.
* ``laya:heuristic`` — :class:`ctxflow.laya_selector.LayaContextSelector`
  with the deterministic :class:`HeuristicLayaRouter` fallback.
* ``laya:laya`` — the same selector with the real ``laya.Router`` checkpoint.

The default candidate mode (``all``) deliberately over-retrieves every
memory in the case so the selector, not the retriever, decides what enters
context. ``store`` mode uses the real store search for an end-to-end view.

Usage::

    python -m researchos.eval.selector --systems greedy,heuristic
    python -m researchos.eval.selector --systems greedy,laya --json
"""

from __future__ import annotations

import asyncio
import platform
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from ctxflow.laya_provider import LayaMemoryContextProvider
from ctxflow.laya_selector import HeuristicLayaRouter, LayaContextSelector
from ctxflow.memory.inMemorystore import InMemoryMemoryStore
from ctxflow.memory.store import Memory, ScoredId
from researchos.eval.selector_dataset import (
    BASE_TIMESTAMP_ISO,
    SelectorBenchmarkSuite,
    SelectorCase,
    get_default_selector_benchmark,
)
from researchos.eval.selector_metrics import (
    AggregateResult,
    CaseResult,
    aggregate_results,
    evaluate_case,
)
from researchos.memory.context import MemoryContextProvider

SUPPORTED_SYSTEMS = ("greedy", "laya:heuristic", "laya:laya", "laya:auto")

_BASE_TIMESTAMP = datetime.fromisoformat(BASE_TIMESTAMP_ISO)


def _system_alias(value: str) -> str:
    normalized = value.strip().lower()
    aliases = {
        "greedy": "greedy",
        "baseline": "greedy",
        "heuristic": "laya:heuristic",
        "laya:heuristic": "laya:heuristic",
        "laya": "laya:laya",
        "laya:laya": "laya:laya",
        "auto": "laya:auto",
        "laya:auto": "laya:auto",
    }
    try:
        return aliases[normalized]
    except KeyError as exc:
        raise ValueError(
            f"Unknown system {value!r}; choose from {', '.join(SUPPORTED_SYSTEMS)}"
        ) from exc


class AllCandidatesStore:
    """Store adapter that returns every memory in the project.

    Retrieval is held constant so the comparison measures the selector. The
    score is plain lexical overlap (the same signal the in-memory store uses
    without embeddings), which gives greedy a realistic ranking without
    leaking the relevance labels.
    """

    def __init__(self, store: InMemoryMemoryStore, query: str) -> None:
        self._store = store
        self._query_terms = set(re.findall(r"\w+", query.lower()))

    async def search(
        self,
        query_emb: Optional[Sequence[float]],
        query_text: str,
        k: int,
        *,
        project_id: str = "default",
        **_: Any,
    ) -> List[ScoredId]:
        if k <= 0:
            return []
        scored: List[ScoredId] = []
        for memory in self._store.memories.values():
            if memory.project_id != project_id:
                continue
            terms = set(re.findall(r"\w+", memory.text.lower()))
            overlap = (
                len(self._query_terms & terms) / len(self._query_terms)
                if self._query_terms
                else 0.0
            )
            scored.append(ScoredId(memory_id=memory.id, score=overlap))
        scored.sort(key=lambda item: (-item.score, item.memory_id))
        return scored[:k]

    async def get(
        self, memory_id: str, *, project_id: str = "default", **_: Any
    ) -> Optional[Memory]:
        return await self._store.get(memory_id, project_id=project_id)

    async def get_provenance(
        self, memory_id: str, *, project_id: str = "default"
    ) -> Any:
        return await self._store.get_provenance(memory_id, project_id=project_id)


async def _async_build_store(
    case: SelectorCase, candidate_mode: str
) -> Any:
    store = InMemoryMemoryStore()
    for labeled in case.memories:
        await store.add(
            Memory(
                id=labeled.id,
                text=labeled.text,
                memory_type=labeled.memory_type,
                tier=labeled.tier,
                created_at=_BASE_TIMESTAMP - timedelta(days=labeled.created_days_ago),
                session_id=labeled.session_id,
                project_id=case.project_id,
                source=labeled.source,
                importance=labeled.importance,
                access_count=labeled.access_count,
                validity=labeled.validity,
                entities=list(labeled.entities),
            )
        )
    if candidate_mode == "all":
        return AllCandidatesStore(store, case.query)  # type: ignore[return-value]
    return store


def _create_provider(
    system: str,
    store: Any,
    candidate_limit: int,
    real_router: Any = None,
) -> Any:
    if system == "greedy":
        return MemoryContextProvider(store, candidate_limit=candidate_limit)
    if system == "laya:heuristic":
        selector = LayaContextSelector(
            store,
            router=HeuristicLayaRouter(),
            candidate_limit=candidate_limit,
        )
        return LayaMemoryContextProvider(
            store, selector=selector, candidate_limit=candidate_limit
        )
    if system == "laya:laya":
        if real_router is None:
            from laya import Router  # type: ignore[import-not-found]

            real_router = Router()
        selector = LayaContextSelector(
            store, router=real_router, candidate_limit=candidate_limit
        )
        return LayaMemoryContextProvider(
            store, selector=selector, candidate_limit=candidate_limit
        )
    if system == "laya:auto":
        router = real_router if real_router is not None else HeuristicLayaRouter()
        selector = LayaContextSelector(
            store, router=router, candidate_limit=candidate_limit
        )
        return LayaMemoryContextProvider(
            store, selector=selector, candidate_limit=candidate_limit
        )
    raise ValueError(f"Unsupported system: {system}")


def _package_version(name: str) -> Optional[str]:
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _router_device(router: Any) -> str:
    """Best-effort device of a loaded router; ``cpu`` for the heuristic."""

    if router is None:
        return "cpu"
    for attribute in ("device", "_device"):
        value = getattr(router, attribute, None)
        if value is not None:
            return str(value)
    torch = sys.modules.get("torch")
    if torch is not None:
        try:
            return "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:  # pragma: no cover - defensive
            return "unknown"
    return "unknown"


def run_environment(systems: Sequence[str], real_router: Any = None) -> Dict[str, Any]:
    """Metadata every published result must carry (date, versions, device)."""

    uses_real = any(system in {"laya:laya", "laya:auto"} for system in systems)
    return {
        "run_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "laya_version": _package_version("laya"),
        "laya_router": (
            None
            if real_router is None
            else str(getattr(real_router, "name", type(real_router).__name__))
        ),
        "device": _router_device(real_router) if uses_real else "cpu",
    }


async def _candidate_ids(
    store: Any, case: SelectorCase, candidate_limit: int
) -> List[str]:
    scored = await store.search(
        None,
        case.query,
        candidate_limit,
        project_id=case.project_id,
        include_archived=False,
        include_history=False,
    )
    return [item.memory_id for item in scored]


@dataclass
class SelectorBenchmarkReport:
    """Full report for one benchmark run."""

    suite_name: str
    suite_version: str
    candidate_mode: str
    candidate_limit: int
    systems: Dict[str, AggregateResult]
    cases: List[CaseResult]
    environment: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "suite": {
                "name": self.suite_name,
                "version": self.suite_version,
                "cases": len({result.case_id for result in self.cases}),
            },
            "environment": dict(self.environment),
            "candidate_mode": self.candidate_mode,
            "candidate_limit": self.candidate_limit,
            "systems": {
                name: result.to_dict() for name, result in self.systems.items()
            },
            "cases": [result.to_dict() for result in self.cases],
        }

    def format_markdown(self) -> str:
        """Render the aggregate comparison table."""

        header = (
            "| System | Must-include recall | Must-exclude violation | "
            "Precision | nDCG | Answer-key recall | Tokens/case | "
            "Budget use | Latency p50 | Errors |"
        )
        divider = "|---|---|---|---|---|---|---|---|---|---|"
        rows = [header, divider]
        for name, result in self.systems.items():
            rows.append(
                "| {name} | {recall:.1%} | {violation:.1%} | {precision:.1%} | "
                "{ndcg:.3f} | {answer:.1%} | {tokens:.1f} | {budget:.1%} | "
                "{latency:.1f} ms | {errors} |".format(
                    name=name,
                    recall=result.must_include_recall,
                    violation=result.must_exclude_violation,
                    precision=result.precision,
                    ndcg=result.ndcg,
                    answer=result.answer_key_recall,
                    tokens=result.tokens_per_case,
                    budget=result.budget_utilization,
                    latency=result.latency_p50_ms,
                    errors=result.errors,
                )
            )
        return "\n".join(rows)

    def format_category_markdown(self) -> str:
        """Render a per-category recall / violation / nDCG table."""

        categories = sorted(
            {category for result in self.systems.values() for category in result.by_category}
        )
        header = (
            "| System | Category | Must-include recall | "
            "Must-exclude violation | nDCG |"
        )
        divider = "|---|---|---|---|---|"
        rows = [header, divider]
        for name, result in self.systems.items():
            for category in categories:
                values = result.by_category.get(category)
                if values is None:
                    continue
                rows.append(
                    "| {name} | {category} | {recall:.1%} | {violation:.1%} | "
                    "{ndcg:.3f} |".format(
                        name=name,
                        category=category,
                        recall=values["must_include_recall"],
                        violation=values["must_exclude_violation"],
                        ndcg=values["ndcg"],
                    )
                )
        return "\n".join(rows)


class SelectorBenchmarkRunner:
    """Run greedy and Laya selectors over the selector suite."""

    def __init__(
        self,
        suite: Optional[SelectorBenchmarkSuite] = None,
        *,
        candidate_mode: str = "all",
        candidate_limit: int = 200,
        real_router: Any = None,
        warmup: bool = True,
    ) -> None:
        if candidate_mode not in {"all", "store"}:
            raise ValueError("candidate_mode must be 'all' or 'store'")
        if candidate_limit < 1:
            raise ValueError("candidate_limit must be positive")
        self.suite = suite or get_default_selector_benchmark()
        self.candidate_mode = candidate_mode
        self.candidate_limit = candidate_limit
        self.real_router = real_router
        self.warmup = warmup

    async def run(
        self,
        systems: Sequence[str] = ("greedy", "laya:heuristic"),
        *,
        progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> SelectorBenchmarkReport:
        normalized = tuple(_system_alias(system) for system in systems)
        if not normalized:
            raise ValueError("At least one system is required")
        if len(set(normalized)) != len(normalized):
            raise ValueError("Duplicate systems are not allowed")

        real_router = self.real_router
        if "laya:laya" in normalized and real_router is None:
            from laya import Router  # type: ignore[import-not-found]

            real_router = Router()
        if "laya:auto" in normalized and real_router is None:
            try:
                from laya import Router  # type: ignore[import-not-found]
            except ImportError:
                real_router = None
            else:
                real_router = Router()
        if self.warmup and real_router is not None:
            # Load the checkpoint once, outside the timed cases. The first
            # real prediction otherwise carries several seconds of model load.
            try:
                real_router.predict(
                    "warmup",
                    {
                        "warmup": {
                            "type": "noul",
                            "instructions": "Is this a warmup request?",
                        }
                    },
                    model="english",
                    max_len=64,
                )
            except Exception:  # pragma: no cover - warmup must not fail the run
                pass

        results: Dict[str, List[CaseResult]] = {
            system: [] for system in normalized
        }
        selector_names: Dict[str, str] = {}

        total = len(self.suite.cases)
        for index, case in enumerate(self.suite.cases, start=1):
            store = await _async_build_store(case, self.candidate_mode)
            candidate_count = len(
                await _candidate_ids(store, case, self.candidate_limit)
            )
            for system in normalized:
                provider = _create_provider(
                    system, store, self.candidate_limit, real_router
                )
                selector_name = str(
                    getattr(provider, "selector_name", system)
                )
                selector_names[system] = selector_name
                started = time.perf_counter()
                try:
                    records = await provider.retrieve(
                        case.project_id,
                        case.query,
                        case.token_budget,
                        task_description=case.task_description,
                        required_skills=list(case.required_skills),
                        previous_context_ids=list(case.previous_context_ids),
                    )
                    error = None
                except Exception as exc:  # pragma: no cover - reported, not raised
                    records = []
                    error = f"{type(exc).__name__}: {exc}"
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                results[system].append(
                    evaluate_case(
                        case,
                        system=system,
                        selector_name=selector_name,
                        selected_ids=[record.memory_id for record in records],
                        selected_texts=[record.text for record in records],
                        selected_tokens=sum(record.tokens for record in records),
                        candidate_count=candidate_count,
                        latency_ms=elapsed_ms,
                        error=error,
                        fallback=selector_name == "laya:heuristic",
                    )
                )
            if progress is not None:
                progress(index, total, case.id)

        aggregates = {
            system: aggregate_results(
                system, selector_names.get(system, system), results[system]
            )
            for system in normalized
        }
        all_cases = [result for system in normalized for result in results[system]]
        return SelectorBenchmarkReport(
            suite_name=self.suite.name,
            suite_version=self.suite.version,
            candidate_mode=self.candidate_mode,
            candidate_limit=self.candidate_limit,
            systems=aggregates,
            cases=all_cases,
            environment=run_environment(normalized, real_router),
        )


def run_benchmark(
    systems: Sequence[str] = ("greedy", "laya:heuristic"),
    *,
    candidate_mode: str = "all",
    candidate_limit: int = 200,
    real_router: Any = None,
    warmup: bool = True,
) -> SelectorBenchmarkReport:
    """Synchronous convenience wrapper around :class:`SelectorBenchmarkRunner`."""

    runner = SelectorBenchmarkRunner(
        candidate_mode=candidate_mode,
        candidate_limit=candidate_limit,
        real_router=real_router,
        warmup=warmup,
    )
    return asyncio.run(runner.run(systems))


__all__ = [
    "AllCandidatesStore",
    "SUPPORTED_SYSTEMS",
    "SelectorBenchmarkReport",
    "SelectorBenchmarkRunner",
    "run_benchmark",
]
