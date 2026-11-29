"""Claim provenance, review API and the rejected-claim citation policy."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ctxflow import CtxFlow
from researchos.api.server import create_app
from researchos.claims import ClaimError, list_claims, review_claim
from researchos.demo import load_corpus, seed_demo_corpus
from researchos.orchestration.workflow import ResearchWorkflow
from researchos.persistence import ResearchWorkspace
from researchos.project_store import ProjectStore
from researchos.sources import SourceError, SourceRegistry


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    monkeypatch.setenv("RESEARCHOS_MCP_ENABLED", "0")
    with TestClient(create_app(workspace=ResearchWorkspace(data_dir=tmp_path))) as test_client:
        yield test_client


def _seed(client, project="claims"):
    assert client.post("/api/demo/seed", json={"project_id": project}).status_code == 200


def test_demo_claims_carry_provenance(client):
    _seed(client)
    body = client.get("/api/claims", params={"project_id": "claims", "limit": 500}).json()

    assert body["total"] > 0
    claim = body["claims"][0]
    assert claim["origin"] == "author_reported"
    assert claim["review_status"] == "unreviewed"
    assert claim["extraction_method"] == "demo_abstract_split"
    assert claim["extractor_version"]
    assert claim["section"] == "abstract"
    assert claim["source_ids"]
    assert body["review_counts"]["unreviewed"] == body["total"]


def test_ingested_claims_carry_provenance(client):
    response = client.post(
        "/api/papers/ingest",
        json={
            "project_id": "ing",
            "title": "Sparse Attention Study",
            "abstract": "Sparse attention reduces memory use substantially. It keeps accuracy within one point.",
            "doi": "10.1000/sparse",
        },
    )
    assert response.status_code == 200
    claim_id = response.json()["claim_node_ids"][0]
    detail = client.get(f"/api/claims/{claim_id}", params={"project_id": "ing"}).json()

    assert detail["extraction_method"] == "sentence_split"
    assert detail["origin"] == "author_reported"
    assert detail["source_content_hash"]
    assert detail["source"]["doi"] == "10.1000/sparse"


def test_review_records_history_and_persists(client, tmp_path):
    _seed(client)
    claim_id = client.get("/api/claims", params={"project_id": "claims"}).json()["claims"][0]["claim_id"]

    first = client.post(
        f"/api/claims/{claim_id}/review",
        json={"project_id": "claims", "decision": "accepted", "note": "checked p.2"},
    ).json()
    assert first["review_status"] == "accepted"
    second = client.post(
        f"/api/claims/{claim_id}/review",
        json={"project_id": "claims", "decision": "rejected", "note": "misread"},
    ).json()
    assert second["review_status"] == "rejected"
    assert [h["to"] for h in second["review_history"]] == ["accepted", "rejected"]

    rejected = client.get("/api/claims", params={"project_id": "claims", "review_status": "rejected"}).json()
    assert [c["claim_id"] for c in rejected["claims"]] == [claim_id]
    reloaded = ResearchWorkspace(data_dir=tmp_path).get_graph("claims").graph.get_node(claim_id)
    assert reloaded.metadata["review_status"] == "rejected"
    activity = (tmp_path / "projects" / "claims" / "activity" / "log.jsonl").read_text(encoding="utf-8")
    assert "claim_reviewed" in activity


def test_review_rejects_sources_bad_decisions_and_other_projects(client):
    _seed(client)
    paper = next(
        n for n in client.get("/api/graph/data", params={"project_id": "claims"}).json()["nodes"]
        if n["node_type"] == "paper"
    )
    bad_source = client.post(
        f"/api/claims/{paper['id']}/review", json={"project_id": "claims", "decision": "accepted"}
    )
    assert bad_source.status_code == 400
    claim_id = client.get("/api/claims", params={"project_id": "claims"}).json()["claims"][0]["claim_id"]
    assert client.post(
        f"/api/claims/{claim_id}/review", json={"project_id": "claims", "decision": "maybe"}
    ).status_code == 422
    assert client.get(f"/api/claims/{claim_id}", params={"project_id": "other"}).status_code == 404
    assert client.post(
        f"/api/claims/{claim_id}/review", json={"project_id": "other", "decision": "accepted"}
    ).status_code == 404


def test_rejected_claims_are_not_citable_or_packed(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    ctxflow = CtxFlow()
    seed_demo_corpus(ctxflow, project_id="demo", papers=load_corpus()[:3])
    query = "What does the research say about long-context retrieval?"
    baseline = ResearchWorkflow(ctxflow).run(query, run_id="r1", project_id="demo")
    target = next(
        node_id for node_id in baseline["context_usage"]["selected_node_ids"]
        if ctxflow.graph.get_node(node_id).node_type == "claim"
    )

    review_claim(ctxflow, "demo", target, "rejected", note="wrong")
    registry = SourceRegistry(ProjectStore(tmp_path))
    registry.sync("demo", ctxflow)
    with pytest.raises(SourceError, match="rejected"):
        registry.resolve("demo", ctxflow, target)

    rerun = ResearchWorkflow(ctxflow).run(query, run_id="r2", project_id="demo")
    assert target not in rerun["context_usage"]["selected_node_ids"]
    assert target not in rerun["cited_nodes"]
    assert target in rerun["context_usage"]["excluded_node_ids"]
    assert list_claims(ctxflow, "demo", review="rejected")["total"] == 1


def test_review_claim_rejects_unknown_ids():
    with pytest.raises(ClaimError):
        review_claim(CtxFlow(), "demo", "missing", "accepted")
