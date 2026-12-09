"""Per-turn coordination, context-window budgeting, packing and streaming."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from ctxflow import CtxFlow
from researchos.context_window import ContextProfile, allocate, fit_request_limit, resolve_profile
from tests.graph_fixtures import load_sample_papers, seed_sample_corpus
from researchos.gateway import (
    ModelConfig,
    ModelConfigError,
    ModelRequestTooLargeError,
    known_context_window,
    load_model_config,
)
from researchos.orchestration.conversation import build_conversation_context, working_set
from researchos.orchestration.packing import EvidenceCandidate, pack_evidence
from researchos.orchestration.subagents import AnalystTask, run_analysts
from researchos.orchestration.turn_router import decide_route, rule_route
from researchos.orchestration.workflow import (
    ResearchGraph,
    ResearchWorkflow,
    maybe_langgraph_available,
)

QUERY = "What does the research say about long-context retrieval?"
ENGINES = [ResearchWorkflow] + ([ResearchGraph] if maybe_langgraph_available() else [])
HISTORY = [{"query": "How does graph memory compare with vector RAG?", "answer": "Graph memory keeps relations."}]


@pytest.fixture()
def corpus(monkeypatch) -> CtxFlow:
    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    ctxflow = CtxFlow()
    seed_sample_corpus(ctxflow, project_id="demo", papers=load_sample_papers()[:3])
    return ctxflow


class StreamingModel:
    """Model with streaming, a large context window and call accounting."""

    context_window = 131_072
    config = SimpleNamespace(max_tokens=2048)

    def __init__(self, findings: bool = False) -> None:
        self.calls: List[tuple] = []
        self.findings = findings

    def complete_json(self, prompt: str, system: str = "") -> Any:
        self.calls.append(("json", prompt))
        allowed = [i for i in prompt.rsplit("Allowed node IDs: ", 1)[-1].split(", ") if i.strip()]
        if "Your subtask" in prompt:
            return {"findings": [{"statement": "Retrieval degrades with length.", "node_ids": allowed[:1] + ["made-up"]}],
                    "gaps": ["No cost data."]}
        if "plan literature research" in system:
            return {"subtasks": [{"query": "long-context retrieval accuracy"}, {"query": "long-context retrieval cost"}]}
        return {"direct_answer": "ok", "citation_ids": allowed[:1]}

    def stream(self, prompt: str, system: str = ""):
        self.calls.append(("stream", prompt))
        allowed = [i for i in prompt.rsplit("Allowed node IDs: ", 1)[-1].split(", ") if i.strip() and i != "none"]
        yield "reasoning", "Weighing the evidence."
        cite = f" [Node:{allowed[0]}, Node:invented-id]" if allowed else ""
        yield "content", f"Long-context retrieval is discussed{cite}."
        yield "content", "\n\n### Suggested follow-ups\n- How costly is it?\n- Which benchmarks?"


# -- context window -----------------------------------------------------------

def test_context_window_comes_from_model_preset_env_and_validation():
    assert known_context_window("groq", "openai/gpt-oss-20b") == 131_072
    assert known_context_window("ollama", "qwen3:8b") == 8_192
    cfg = load_model_config({"GEMINI_API_KEY": "k", "RESEARCHOS_MODEL_CONTEXT_WINDOW": "1000000"})
    assert cfg.resolved_context_window == 1_000_000
    with pytest.raises(ModelConfigError):
        ModelConfig(context_window=1000, max_tokens=2048)


def test_profile_budgets_the_real_window_and_honours_cap():
    profile = resolve_profile(StreamingModel(), env={})
    assert profile.source == "model"
    assert profile.usable_input_tokens > 100_000
    capped = resolve_profile(StreamingModel(), env={"RESEARCHOS_CONTEXT_MAX_INPUT_TOKENS": "20000"})
    assert capped.usable_input_tokens == 20_000
    assert resolve_profile(None, env={"RESEARCHOS_CONTEXT_WINDOW": "10000"}).context_window == 10_000
    rate_limited = StreamingModel()
    rate_limited.request_token_limit = 8_000  # e.g. a learned Groq TPM allowance
    assert resolve_profile(rate_limited, env={}).usable_input_tokens == fit_request_limit(8_000, 2048)


def test_allocation_redistributes_unused_share():
    shares = allocate(100_000, "research", {"conversation": 500, "memory": 0, "evidence": None})
    assert shares["conversation"] == 500 and shares["memory"] == 0
    assert shares["evidence"] >= 99_000
    limited = allocate(10_000, "research", {"conversation": None, "memory": 100, "evidence": 2_000})
    assert limited["evidence"] == 2_000 and limited["memory"] == 100
    assert sum(limited.values()) <= 10_000


# -- packing -------------------------------------------------------------------

def _long_text(topic: str) -> str:
    filler = " ".join(f"Unrelated background sentence {i} about other matters." for i in range(80))
    return f"{filler}\n\nThe key result: {topic} improves recall on long documents.\n\n{filler}"


def test_packer_fits_budget_drops_duplicates_and_excerpts_long_text():
    candidates = [
        EvidenceCandidate("a", _long_text("long-context retrieval"), score=0.9, source_key="p1", title="P1"),
        EvidenceCandidate("b", "Long-context retrieval needs chunking.", score=0.8, source_key="p2"),
        EvidenceCandidate("c", "Long-context retrieval needs chunking.", score=0.7, source_key="p3"),
        EvidenceCandidate("d", "Cooking pasta takes ten minutes.", score=0.05, source_key="p4"),
    ]
    result = pack_evidence("long-context retrieval recall", candidates, budget=600)

    assert result.tokens_used <= 600
    reasons = {item["node_id"]: item["reason"] for item in result.dropped}
    assert reasons["c"].startswith("duplicate of")
    assert reasons["d"] == "below relevance floor"
    packed = {item.node_id: item for item in result.items}
    assert packed["a"].tier == "excerpt" and "key result" in packed["a"].text
    assert result.items[0].node_id == "a"


def test_bigger_budget_keeps_full_text():
    candidates = [EvidenceCandidate("a", _long_text("long-context retrieval"), score=0.9)]
    assert pack_evidence("long-context retrieval", candidates, budget=20_000).items[0].tier == "full"


# -- conversation ----------------------------------------------------------------

def test_conversation_keeps_recent_turns_verbatim_and_condenses_older():
    turns = [
        {"query": f"Question {i}", "answer": "Sentence one. " + "More detail here. " * 60,
         "cited_nodes": [f"n{i}"], "packed_node_ids": [f"n{i}", f"m{i}"]}
        for i in range(6)
    ]
    text, stats = build_conversation_context(turns, budget=900)
    assert stats["verbatim"] >= 1 and stats["condensed"] >= 1
    assert "Question 5" in text
    assert working_set(turns, recent_turns=2) == ["n5", "m5", "n4", "m4"]


# -- routing --------------------------------------------------------------------

def test_rule_routes():
    assert rule_route("explain point 2", HISTORY, model_available=True).route == "conversation"
    assert rule_route("explain that", [], model_available=True).route == "clarify"
    assert rule_route("Explain retrieval-augmented generation", [], model_available=True).route == "research"
    coordinate = rule_route("What should we do next?", [], model_available=False)
    assert coordinate.route == "coordinate" and coordinate.action == "preview"
    assert rule_route("run the coordinator", [], model_available=False).action == "start"
    assert rule_route("Write a literature review of graph RAG", [], model_available=True).route == "deep_research"
    assert rule_route("Write a literature review of graph RAG", [], model_available=False).route == "research"
    follow_up = rule_route("what about its cost?", HISTORY, model_available=False)
    assert follow_up.route == "research"
    assert HISTORY[0]["query"] in follow_up.retrieval_query


def test_model_router_falls_back_to_rules_on_invalid_route():
    class Router:
        def complete_json(self, prompt, system=""):
            return {"route": "delete_everything", "confidence": 0.99}

    decision = decide_route("Compare graph memory and RAG", HISTORY, llm=Router(), selector="model")
    assert decision.route == "research" and decision.fallback_reason == "model_invalid_route"

    class Chooser:
        def complete_json(self, prompt, system=""):
            return {"route": "conversation", "confidence": 0.9, "retrieval_query": "graph memory cost"}

    chosen = decide_route("and the cost?", HISTORY, llm=Chooser(), selector="model")
    assert chosen.route == "conversation" and chosen.selector == "model"


# -- workflow -------------------------------------------------------------------

@pytest.mark.parametrize("engine", ENGINES)
def test_streamed_answer_with_inline_citations_and_single_model_call(engine, corpus):
    model = StreamingModel()
    events: List[Dict[str, Any]] = []
    result = engine(corpus, llm=model).run(QUERY, run_id="stream", project_id="demo", on_event=events.append)

    assert [kind for kind, _ in model.calls] == ["stream"]  # no extra pack/planner call
    deltas = "".join(e["text"] for e in events if e["event"] == "delta")
    assert deltas.startswith("Long-context retrieval is discussed")
    assert any(e["event"] == "thinking" for e in events)
    assert result["thinking"] == "Weighing the evidence."
    assert "invented-id" not in result["answer"]
    assert result["cited_nodes"] == result["packed_node_ids"][:1]
    assert any(a["type"] == "citation_cleanup" for a in result["alerts"])
    assert result["structured"]["follow_ups"] == ["How costly is it?", "Which benchmarks?"]
    budget = result["context_budget"]
    assert budget["total"] > 100_000 and budget["evidence"]["included"]
    assert result["context_usage"]["context_window"] == 131_072


@pytest.mark.parametrize("engine", ENGINES)
def test_conversation_route_reuses_session_evidence_without_retrieval(engine, corpus):
    first = engine(corpus, llm=StreamingModel()).run(QUERY, run_id="t1", project_id="demo")
    history = [{"query": QUERY, "answer": first["answer"],
                "cited_nodes": first["cited_nodes"], "packed_node_ids": first["packed_node_ids"]}]
    events: List[Dict[str, Any]] = []
    second = engine(corpus, llm=StreamingModel()).run(
        "Make that shorter", run_id="t2", project_id="demo",
        conversation_history=history, route="conversation", on_event=events.append,
    )

    retrieve = [e for e in events if e.get("stage") == "retrieve" and e["event"] == "stage"]
    assert [e["status"] for e in retrieve] == ["skipped"]
    assert set(second["packed_node_ids"]) <= set(first["packed_node_ids"]) | set(first["cited_nodes"])
    assert second["cited_nodes"] and second["route"] == "conversation"


def test_conversation_route_needs_a_capable_model(corpus):
    result = ResearchWorkflow(corpus).run(QUERY, run_id="t3", project_id="demo", route="conversation")
    assert result["route"] == "research"


def test_deep_research_runs_analyst_subagents(corpus):
    model = StreamingModel()
    events: List[Dict[str, Any]] = []
    result = ResearchWorkflow(corpus, llm=model).run(
        QUERY, run_id="deep", project_id="demo", route="deep_research", on_event=events.append
    )

    findings = result["subagent_findings"]
    assert len(findings) == 2 and all(f["status"] == "completed" for f in findings)
    assert all("made-up" not in finding["node_ids"] for f in findings for finding in f["findings"])
    assert {e["status"] for e in events if e["event"] == "agent"} >= {"started", "completed"}
    final_prompt = next(prompt for kind, prompt in model.calls if kind == "stream")
    assert "Findings from research subagents" in final_prompt


class TooLargeOnceModel(StreamingModel):
    """Rejects the first synthesis prompt the way Groq's TPM limit does."""

    def stream(self, prompt: str, system: str = ""):
        if not any(kind == "stream" for kind, _ in self.calls):
            self.calls.append(("stream", prompt))
            raise ModelRequestTooLargeError(
                "model request too large", limit_tokens=8_000, requested_tokens=50_000
            )
        yield from super().stream(prompt, system)


@pytest.mark.parametrize("engine", ENGINES)
def test_too_large_prompt_is_repacked_smaller_and_retried(engine, corpus):
    model = TooLargeOnceModel()
    result = engine(corpus, llm=model).run(QUERY, run_id="big", project_id="demo")

    assert [kind for kind, _ in model.calls] == ["stream", "stream"]
    assert result["answer"].startswith("Long-context retrieval is discussed")
    assert result["status"] == "completed"
    assert result["context_budget"]["total"] <= fit_request_limit(8_000, 2048)
    assert any(alert["type"] == "context_reduced" for alert in result["alerts"])
    assert set(result["cited_nodes"]) <= set(result["packed_node_ids"])


def test_analyst_retries_a_too_large_prompt_with_less_evidence():
    class Model:
        config = SimpleNamespace(max_tokens=512)

        def __init__(self) -> None:
            self.prompts: List[str] = []

        def complete_json(self, prompt: str, system: str = "") -> Any:
            self.prompts.append(prompt)
            if len(self.prompts) == 1:
                raise ModelRequestTooLargeError("too large", limit_tokens=3_000)
            allowed = prompt.rsplit("Allowed node IDs: ", 1)[-1].split(", ")
            return {"findings": [{"statement": "Recall drops.", "node_ids": allowed[:1]}]}

    candidates = [
        EvidenceCandidate(
            f"n{i}",
            " ".join(f"Detail {i}-{j} about long-context retrieval sample." for j in range(150)),
            score=0.9 - i * 0.01,
            source_key=f"p{i}",
        )
        for i in range(6)
    ]
    model = Model()
    task = AnalystTask("task-01", "long-context retrieval", candidates=candidates)

    [finding] = run_analysts(model, QUERY, [task], 20_000, wrap=lambda text, _: text, emit=lambda _: None)

    assert finding["status"] == "completed" and len(finding["findings"]) == 1
    assert len(model.prompts) == 2 and len(model.prompts[1]) < len(model.prompts[0])


# -- server -----------------------------------------------------------------------

def test_stream_answers_a_clarifying_turn_directly(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from researchos.api.server import create_app
    from researchos.persistence import ResearchWorkspace

    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    monkeypatch.setenv("RESEARCHOS_MCP_ENABLED", "0")
    items: List[Dict[str, Any]] = []
    with TestClient(create_app(workspace=ResearchWorkspace(data_dir=tmp_path))) as client:
        current = None
        with client.stream("GET", "/api/stream", params={"query": "explain that", "project_id": "p"}) as response:
            for line in response.iter_lines():
                if line.startswith("event:"):
                    current = line[6:].strip()
                elif line.startswith("data:"):
                    items.append({"event": current, "data": json.loads(line[5:].strip())})
        runs = client.get("/api/runs", params={"project_id": "p"}).json()["runs"]

    assert [i["event"] for i in items] == ["start", "delta", "done"]
    assert items[0]["data"]["route"]["route"] == "clarify"
    assert items[-1]["data"]["answer"].startswith("I don't have an earlier answer")
    assert runs[0]["route"] == "clarify"
