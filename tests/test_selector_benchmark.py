"""Tests for the greedy-vs-Laya context selector benchmark."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest

from ctxflow.laya_selector import LayaContextSelector
from ctxflow.memory.inMemorystore import InMemoryMemoryStore
from ctxflow.memory.store import Memory, MemoryType
from researchos.eval.selector_benchmark import (
    AllCandidatesStore,
    SelectorBenchmarkRunner,
)
from researchos.eval.selector_dataset import (
    SUITE_VERSION,
    SelectorBenchmarkSuite,
    get_default_selector_benchmark,
)
from researchos.eval.selector_metrics import (
    aggregate_results,
    evaluate_case,
    ndcg_at_k,
)


@pytest.fixture(scope="module")
def suite():
    return get_default_selector_benchmark()


def test_selector_suite_is_versioned_and_deterministic(suite):
    assert suite.version == SUITE_VERSION
    assert len(suite.cases) >= 30

    again = get_default_selector_benchmark()
    assert [case.id for case in suite.cases] == [case.id for case in again.cases]
    assert [
        [memory.id for memory in case.memories] for case in suite.cases
    ] == [[memory.id for memory in case.memories] for case in again.cases]

    categories = {case.category for case in suite.cases}
    assert categories == {
        "task_relevance",
        "stale",
        "superseded",
        "continuity",
        "boundary_budget",
        "mixed",
    }

    ids = [case.id for case in suite.cases]
    assert len(ids) == len(set(ids))
    for case in suite.cases:
        memory_ids = {memory.id for memory in case.memories}
        assert set(case.must_include) <= memory_ids
        assert set(case.must_exclude) <= memory_ids
        assert not (set(case.must_include) & set(case.must_exclude))
        assert case.answer_keys
        assert case.token_budget > 0


def test_perfect_selection_scores_one(suite):
    case = next(case for case in suite.cases if case.id == "research-task_relevance")
    selected = list(case.must_include)
    result = evaluate_case(
        case,
        system="oracle",
        selector_name="oracle",
        selected_ids=selected,
        selected_texts=[
            case.memory_by_id(memory_id).text for memory_id in selected
        ],
        selected_tokens=10,
        candidate_count=len(case.memories),
        latency_ms=1.0,
    )
    assert result.must_include_recall == pytest.approx(1.0)
    assert result.must_exclude_violation == pytest.approx(0.0)
    assert result.precision == pytest.approx(1.0)
    assert result.ndcg == pytest.approx(1.0)
    assert result.answer_key_recall == pytest.approx(1.0)


def test_forbidden_selection_is_penalised(suite):
    case = next(case for case in suite.cases if case.id == "research-superseded")
    selected = list(case.must_exclude)
    result = evaluate_case(
        case,
        system="bad",
        selector_name="bad",
        selected_ids=selected,
        selected_texts=[case.memory_by_id(memory_id).text for memory_id in selected],
        selected_tokens=10,
        candidate_count=len(case.memories),
        latency_ms=1.0,
    )
    assert result.must_include_recall == pytest.approx(0.0)
    assert result.must_exclude_violation == pytest.approx(1.0)
    assert result.precision == pytest.approx(0.0)
    assert result.ndcg == pytest.approx(0.0)


def test_ndcg_prefers_relevant_items_first():
    labels = {"a": 2.0, "b": 1.0, "c": 0.0}
    assert ndcg_at_k(["a", "b", "c"], labels) > ndcg_at_k(["c", "b", "a"], labels)
    assert ndcg_at_k([], labels) == 0.0


def test_all_candidates_store_over_retrieves_every_memory(suite):
    case = next(case for case in suite.cases if case.id == "research-mixed")
    store = InMemoryMemoryStore()
    for labeled in case.memories:
        store.memories[labeled.id] = Memory(
            id=labeled.id,
            text=labeled.text,
            memory_type=labeled.memory_type,
            validity=labeled.validity,
            project_id=case.project_id,
            created_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
        )
    adapter = AllCandidatesStore(store, case.query)

    scored = asyncio.run(
        adapter.search(None, case.query, 200, project_id=case.project_id)
    )
    assert {item.memory_id for item in scored} == {
        memory.id for memory in case.memories
    }


def test_runner_compares_greedy_and_heuristic_on_identical_cases(suite):
    case_ids = {"research-superseded", "software-stale", "billing-mixed"}
    subset = SelectorBenchmarkSuite(
        name="selector-subset",
        version=SUITE_VERSION,
        cases=tuple(case for case in suite.cases if case.id in case_ids),
    )
    runner = SelectorBenchmarkRunner(subset, candidate_mode="all")
    report = asyncio.run(runner.run(("greedy", "laya:heuristic")))

    assert set(report.systems) == {"greedy", "laya:heuristic"}
    for aggregate in report.systems.values():
        assert aggregate.cases == 3
        assert aggregate.errors == 0

    # Laya's deterministic hard filter must never emit a superseded memory.
    laya_cases = [
        result
        for result in report.cases
        if result.system == "laya:heuristic"
        and result.case_id == "research-superseded"
    ]
    assert laya_cases
    assert "research-superseded-superseded" not in laya_cases[0].selected_ids

    payload = report.to_dict()
    assert payload["suite"]["version"] == SUITE_VERSION
    assert "greedy" in payload["systems"]
    assert "laya:heuristic" in payload["systems"]
    assert "greedy" in report.format_markdown()
    assert "superseded" in report.format_category_markdown()


def test_aggregate_results_are_rounded_and_grouped():
    case = next(
        case
        for case in get_default_selector_benchmark().cases
        if case.id == "research-stale"
    )
    result = evaluate_case(
        case,
        system="s",
        selector_name="s",
        selected_ids=list(case.must_include),
        selected_texts=[case.memory_by_id(memory_id).text for memory_id in case.must_include],
        selected_tokens=12,
        candidate_count=len(case.memories),
        latency_ms=2.0,
    )
    aggregate = aggregate_results("s", "s", [result])
    payload = aggregate.to_dict()
    assert payload["cases"] == 1
    assert payload["by_category"]["stale"]["cases"] == 1
    assert payload["must_include_recall"] == pytest.approx(1.0)


class _RealShapeRouter:
    """Minimal stand-in for ``laya.Router`` using the real response shape."""

    name = "laya"

    def predict(self, state, questions, model="english", max_len=1024):
        if "billing" in state.lower():
            return {
                "answers": {
                    "task_match": {"type": "choice", "choice": "no"},
                    "validity_check": {"type": "choice", "choice": "valid"},
                    "continuity": {"type": "score", "score": 0.0},
                    "importance": {"type": "score", "score": 0.1},
                }
            }
        return {
            "answers": {
                "task_match": {"type": "choice", "choice": "yes"},
                "validity_check": {"type": "choice", "choice": "valid"},
                "continuity": {"type": "score", "score": 2.0},
                "importance": {"type": "score", "score": 2.0},
            }
        }


def test_real_laya_response_shape_is_supported():
    store = InMemoryMemoryStore()

    async def populate():
        await store.add(
            Memory(
                id="relevant",
                text="Transformer self-attention architecture for arXiv papers.",
                memory_type=MemoryType.FACT,
                project_id="default",
                importance=0.9,
            )
        )
        await store.add(
            Memory(
                id="irrelevant",
                text="Transformer billing invoice for the customer account.",
                memory_type=MemoryType.CONVERSATION,
                project_id="default",
                importance=0.1,
            )
        )

    asyncio.run(populate())
    selector = LayaContextSelector(store, router=_RealShapeRouter())
    selected = asyncio.run(
        selector.select_context(
            project_id="default",
            query="transformer self-attention papers",
            task_description="tool_call: arxiv_search",
            token_budget=100,
        )
    )
    selected_ids = {item["memory_id"] for item in selected}
    assert "relevant" in selected_ids
    assert "irrelevant" not in selected_ids
    assert next(item for item in selected if item["memory_id"] == "relevant")[
        "reason"
    ] == "task_match"


def test_cli_runs_the_heuristic_suite(capsys):
    from researchos.eval.selector import main

    exit_code = main(
        ["--systems", "greedy,heuristic", "--limit", "1", "--quiet", "--json"]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["suite"]["cases"] == 1
    assert set(payload["systems"]) == {"greedy", "laya:heuristic"}
    environment = payload["environment"]
    assert environment["run_at_utc"]
    assert environment["python"]
    assert environment["device"] == "cpu"
    assert "laya_version" in environment
