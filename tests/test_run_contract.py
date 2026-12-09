"""Run/SSE contract: event sequence, project identity, model outcome and run scoping."""

from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from ctxflow import CtxFlow
from tests.graph_fixtures import load_sample_papers, seed_sample_corpus
from researchos.orchestration.workflow import (
    ResearchGraph,
    ResearchWorkflow,
    maybe_langgraph_available,
)

QUERY = "What does the research say about long-context retrieval?"

ENGINES = [ResearchWorkflow]
if maybe_langgraph_available():
    ENGINES.append(ResearchGraph)


class _FailingModel:
    def __call__(self, prompt: str, system: str = "") -> str:
        return "Long-context retrieval is discussed in the evidence."

    def complete_json(self, prompt: str, system: str = "") -> Any:
        raise TimeoutError("provider timed out")


class _MalformedModel(_FailingModel):
    def complete_json(self, prompt: str, system: str = "") -> Any:
        return ["not", "an", "object"]


@pytest.fixture()
def corpus(monkeypatch) -> CtxFlow:
    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    ctxflow = CtxFlow()
    seed_sample_corpus(ctxflow, project_id="demo", papers=load_sample_papers()[:3])
    return ctxflow


@pytest.mark.parametrize("engine", ENGINES)
def test_events_carry_project_and_strictly_increasing_seq(engine, corpus):
    live: List[Dict[str, Any]] = []
    result = engine(corpus).run(
        QUERY, run_id="seq-run", project_id="demo", on_event=live.append
    )

    seqs = [event["seq"] for event in live]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert seqs[0] == 1
    assert all(event["project_id"] == "demo" for event in live)
    recorded = [event["seq"] for event in result["events"]]
    assert recorded == sorted(recorded)
    assert result["model_status"] == "disabled"


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    ("model", "expected"), [(_FailingModel(), "error"), (_MalformedModel(), "invalid_output")]
)
def test_model_failure_is_visible_and_degrades(engine, model, expected, corpus):
    result = engine(corpus, llm=model).run(QUERY, run_id="model-run", project_id="demo")

    assert result["model_status"] == expected
    assert result["status"] == "degraded"
    assert result["degraded"] is True
    assert any(alert["type"] == "model" for alert in result["alerts"])
    assert result["answer"]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from researchos.api.server import create_app
    from researchos.persistence import ResearchWorkspace

    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    monkeypatch.setenv("RESEARCHOS_MCP_ENABLED", "0")
    with TestClient(create_app(workspace=ResearchWorkspace(data_dir=tmp_path))) as test_client:
        yield test_client


def _stream(client, project: str) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    current = None
    with client.stream("GET", "/api/stream", params={"query": QUERY, "project_id": project}) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if line.startswith("event:"):
                current = line[6:].strip()
            elif line.startswith("data:"):
                items.append({"event": current, "data": json.loads(line[5:].strip())})
                if current == "done":
                    break
    return items


def test_stream_sequence_runs_from_start_to_done(client):
    items = _stream(client, "seq-a")
    seqs = [item["data"]["seq"] for item in items]

    assert items[0]["event"] == "start" and seqs[0] == 0
    assert items[-1]["event"] == "done"
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert all(item["data"].get("project_id") == "seq-a" for item in items)
    assert items[-1]["data"]["model_status"] == "disabled"


def test_stream_rejects_invalid_project_id(client):
    response = client.get("/api/stream", params={"query": QUERY, "project_id": "../etc"})
    assert response.status_code == 400


def test_runs_are_scoped_to_their_project(client):
    _stream(client, "scope-a")
    runs_a = client.get("/api/runs", params={"project_id": "scope-a"}).json()["runs"]
    assert len(runs_a) == 1
    run_id = runs_a[0]["run_id"]

    assert client.get("/api/runs", params={"project_id": "scope-b"}).json()["runs"] == []
    assert client.get("/api/runs").json()["runs"] == []
    assert client.get(f"/api/runs/{run_id}", params={"project_id": "scope-b"}).status_code == 404
    assert client.get(f"/api/runs/{run_id}").status_code == 404
    found = client.get(f"/api/runs/{run_id}", params={"project_id": "scope-a"}).json()
    assert found["model_status"] == "disabled"
    assert client.get("/api/runs", params={"project_id": "bad/id"}).status_code in (400, 404)
