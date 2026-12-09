"""Workspace lifecycle: objectives, milestones, decisions, sharing, lineage, export/import."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from researchos.api.server import create_app
from researchos.persistence import ResearchWorkspace

CSV = "dose,response\n1,2.1\n2,3.9\n3,6.2\n4,8.1\n5,9.8\n"


def _app(tmp_path):
    return create_app(workspace=ResearchWorkspace(data_dir=tmp_path))


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv("RESEARCHOS_EXTERNAL_SEARCH", "off")
    monkeypatch.setenv("RESEARCHOS_MCP_ENABLED", "0")
    monkeypatch.setenv("RESEARCHOS_LATEX_ENGINE", "off")


@pytest.fixture()
def client(env, tmp_path):
    with TestClient(_app(tmp_path / "a")) as test_client:
        yield test_client


def _ingest(client, project, title, abstract):
    response = client.post("/api/papers/ingest", json={
        "project_id": project, "title": title, "abstract": abstract, "authors": ["A. Author"], "year": 2024,
    })
    assert response.status_code == 200, response.text
    return response.json()


def _seed(client):
    for pid in ("alpha", "beta"):
        assert client.post("/api/projects", json={"project_id": pid, "name": pid.title()}).status_code == 200
    _ingest(client, "alpha", "Quantum annealing for retrieval",
            "Quantum annealing improves sparse retrieval ranking. The gain holds on long documents.")
    _ingest(client, "beta", "Protein folding dynamics",
            "Protein folding follows a funnel landscape. Misfolding is rare at low temperature.")


def test_objectives_milestones_and_decisions_are_logged(client):
    _seed(client)
    updated = client.patch("/api/projects/alpha", json={"objective": "Rank documents faster"})
    assert updated.status_code == 200 and updated.json()["objective"] == "Rank documents faster"
    assert client.patch("/api/projects/alpha", json={"name": " "}).status_code == 400
    assert client.patch("/api/projects/missing", json={"objective": "x"}).status_code == 404

    added = client.post("/api/projects/alpha/milestones", json={"title": "Baseline", "due": "2030-01-01"}).json()
    milestone_id = added["milestones"][0]["id"]
    done = client.patch(f"/api/projects/alpha/milestones/{milestone_id}", json={"status": "done"}).json()
    assert done["milestones"][0]["status"] == "done"
    assert client.patch("/api/projects/alpha/milestones/nope", json={"status": "done"}).status_code == 404
    assert client.post("/api/projects/alpha/milestones", json={"title": "x", "status": "bogus"}).status_code == 422

    decision = client.post("/api/projects/alpha/decisions", json={
        "title": "Use BM25 baseline", "rationale": "Cheap and strong.", "alternatives": ["DPR"],
    }).json()
    assert decision["kind"] == "decision"

    upload = client.post("/api/datasets/upload", data={"project_id": "alpha", "name": "trial"},
                         files={"file": ("trial.csv", CSV.encode(), "text/csv")})
    assert upload.status_code == 200, upload.text
    analysis = client.post("/api/analyses", json={
        "project_id": "alpha", "dataset_id": "trial", "operation": "linear_regression",
        "params": {"y": "response", "x": ["dose"]},
    })
    assert analysis.status_code == 200, analysis.text

    entries = client.get("/api/projects/alpha/activity").json()["entries"]
    kinds = [e["kind"] for e in entries]
    for kind in ("project_created", "paper_ingested", "project_updated", "milestone_added",
                 "milestone_updated", "decision", "dataset_uploaded", "analysis_run"):
        assert kind in kinds, kind
    assert entries[0]["at"] >= entries[-1]["at"]
    experiments = client.get("/api/projects/alpha/activity", params={"kind": "analysis_run"}).json()["entries"]
    assert experiments[0]["data"]["operation"] == "linear_regression"
    assert all(e["project_id"] == "alpha" for e in entries)
    beta_kinds = {e["kind"] for e in client.get("/api/projects/beta/activity").json()["entries"]}
    assert "decision" not in beta_kinds and "analysis_run" not in beta_kinds


def test_overview_and_lineage(client):
    _seed(client)
    claims = client.get("/api/claims", params={"project_id": "alpha"}).json()["claims"]
    client.post(f"/api/claims/{claims[0]['claim_id']}/review",
                json={"project_id": "alpha", "decision": "rejected"})
    overview = client.get("/api/projects/alpha/overview").json()
    assert overview["counts"]["sources"] == 1
    assert overview["counts"]["claims"] == len(claims)
    assert overview["claims_by_review"]["rejected"] == 1
    assert any("rejected" in n["message"] for n in overview["notices"])
    assert overview["project"]["project_id"] == "alpha"
    assert client.get("/api/projects/nope/overview").status_code == 404
    assert client.get("/api/projects/bad id/overview").status_code == 400

    lineage = client.get("/api/projects/alpha/lineage").json()
    kinds = {n["kind"] for n in lineage["nodes"]}
    assert {"source", "claim"} <= kinds
    assert any(e["relation"] == "extracted_from" for e in lineage["edges"])
    texts = " ".join(n["label"] for n in lineage["nodes"])
    assert "Protein" not in texts


def test_cross_search_is_default_deny_and_logged(client):
    _seed(client)
    private = client.post("/api/projects/beta/cross-search", json={"query": "quantum annealing retrieval"}).json()
    assert private["projects_searched"] == ["beta"]
    assert all(r["project_id"] == "beta" for r in private["results"])

    assert client.put("/api/projects/alpha/sharing", json={"shared_with": ["ghost"]}).status_code == 404
    shared = client.put("/api/projects/alpha/sharing", json={"shared_with": ["beta", "alpha"]})
    assert shared.status_code == 200 and shared.json()["shared_with"] == ["beta"]

    result = client.post("/api/projects/beta/cross-search", json={"query": "quantum annealing retrieval"}).json()
    assert set(result["projects_searched"]) == {"beta", "alpha"}
    alpha_hits = [r for r in result["results"] if r["project_id"] == "alpha"]
    assert alpha_hits and all(r["shared"] for r in alpha_hits)
    assert alpha_hits[0]["project_name"] == "Alpha"

    # Sharing is one-directional: alpha still cannot read beta.
    reverse = client.post("/api/projects/alpha/cross-search", json={"query": "protein folding"}).json()
    assert reverse["projects_searched"] == ["alpha"]

    log = client.get("/api/projects/beta/activity", params={"kind": "cross_search"}).json()["entries"]
    assert len(log) == 2 and set(log[0]["data"]["projects_searched"]) == {"beta", "alpha"}


def test_export_import_round_trip(env, client, tmp_path):
    _seed(client)
    client.patch("/api/projects/alpha", json={"objective": "Rank documents faster"})
    before = client.get("/api/claims", params={"project_id": "alpha"}).json()

    exported = client.get("/api/projects/alpha/export")
    assert exported.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(exported.content))
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["project_id"] == "alpha"
    assert "project/graph.json" in manifest["files"] and "project/meta.json" in manifest["files"]
    assert not any(name.startswith("project/") and "beta" in name for name in archive.namelist())

    assert client.post("/api/projects/import", files={
        "file": ("alpha.zip", exported.content, "application/zip")}).status_code == 409

    with TestClient(_app(tmp_path / "b")) as fresh:
        imported = fresh.post("/api/projects/import", files={
            "file": ("alpha.zip", exported.content, "application/zip")})
        assert imported.status_code == 200, imported.text
        after = fresh.get("/api/claims", params={"project_id": "alpha"}).json()
        assert after["total"] == before["total"]
        assert fresh.get("/api/projects/alpha").json()["objective"] == "Rank documents faster"
        assert fresh.get("/api/sources", params={"project_id": "alpha"}).json()["total"] == 1
        assert fresh.get("/api/projects/beta").status_code == 404
        kinds = {e["kind"] for e in fresh.get("/api/projects/alpha/activity").json()["entries"]}
        assert "project_imported" in kinds and "paper_ingested" in kinds


def _rezip(original: bytes, mutate) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(original))
    members = {name: source.read(name) for name in source.namelist()}
    mutate(members)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        for name, payload in members.items():
            target.writestr(name, payload)
    return buffer.getvalue()


def test_import_rejects_unsafe_or_tampered_archives(env, client, tmp_path):
    _seed(client)
    original = client.get("/api/projects/alpha/export").content

    def tamper(members):
        members["project/meta.json"] = members["project/meta.json"].replace(b"Alpha", b"Evil!")

    def slip(members):
        manifest = json.loads(members["manifest.json"])
        manifest["files"]["../escape.txt"] = {"sha256": "0" * 64, "bytes": 1}
        members["manifest.json"] = json.dumps(manifest).encode()
        members["../escape.txt"] = b"x"

    def extra(members):
        members["project/unlisted.txt"] = b"x"

    with TestClient(_app(tmp_path / "c")) as fresh:
        for mutate, needle in ((tamper, "Checksum"), (slip, "unsafe"), (extra, "manifest")):
            response = fresh.post("/api/projects/import", files={
                "file": ("a.zip", _rezip(original, mutate), "application/zip")})
            assert response.status_code == 400, response.text
            assert needle in response.json()["detail"]
        bad = fresh.post("/api/projects/import", files={"file": ("a.zip", b"not a zip", "application/zip")})
        assert bad.status_code == 400
        assert not (tmp_path / "escape.txt").exists()
        assert fresh.get("/api/projects/alpha").status_code == 404
