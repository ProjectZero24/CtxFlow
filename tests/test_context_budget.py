"""Tests for per-request context budgeting."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ctxflow import CtxFlow
from tests.graph_fixtures import seed_via_api
from researchos.agents.synthesizer import SynthesizerAgent
from researchos.api.server import create_app


def _client() -> TestClient:
    return TestClient(create_app(ctxflow=CtxFlow()))


class TestContextBudget:
    def test_request_budget_controls_packed_nodes(self):
        with _client() as client:
            seed_via_api(client, "demo")
            query = "How does GraphRAG compare with flat vector retrieval?"

            small = client.post(
                "/api/chat",
                json={"query": query, "token_budget": 400},
            )
            large = client.post(
                "/api/chat",
                json={"query": query, "token_budget": 6000},
            )

        assert small.status_code == 200
        assert large.status_code == 200

        small_usage = small.json()["metadata"]["context_usage"]
        large_usage = large.json()["metadata"]["context_usage"]

        assert small_usage["token_budget"] == 400
        assert large_usage["token_budget"] == 6000
        assert small_usage["nodes_used"] < large_usage["nodes_used"]
        assert small_usage["nodes_dropped"] > 0
        assert small_usage["tokens_used"] <= 400
        assert len(small.json()["cited_nodes"]) == small_usage["nodes_used"]
        assert len(large.json()["cited_nodes"]) == large_usage["nodes_used"]

    def test_synthesizer_falls_back_to_default_for_invalid_budget(self):
        ctxflow = CtxFlow()
        ctxflow.ingest("Graph memory stores claims as linked nodes.", tags={"graph"})
        synthesizer = SynthesizerAgent(ctxflow, token_budget=1024)

        result = synthesizer.run(
            query="graph memory",
            context={"token_budget": "not-a-number"},
        )

        assert result.metadata["token_budget"] == 1024
