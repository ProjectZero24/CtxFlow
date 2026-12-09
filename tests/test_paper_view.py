"""Paper reader view (claims located in source text) and research-gap detection."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ctxflow import CtxFlow
from ctxflow.models import Edge
from researchos.api.server import create_app
from researchos.claim_identity import ingest_claim
from researchos.claims import review_claim
from researchos.paper_view import locate_claim, paper_view
from researchos.persistence import ResearchWorkspace
from researchos.research_gaps import find_research_gaps, gap_cues
from researchos.source_text import SourceTextStore

ABSTRACT = (
    "Graph memory improves multi-hop recall on HotpotQA. "
    "Retrieval latency grows linearly with the number of stored passages. "
    "However, it remains unclear whether graph memory helps on long-form generation tasks."
)
MARKDOWN = (
    b"# Graph memory\n\n## Introduction\n\nGraph memory stores entities and relations between passages. "
    b"It improves recall on multi-hop questions compared to flat retrieval.\n\n"
    b"## Limitations\n\nThe evaluation is limited to English benchmarks with short answers.\n"
)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCHOS_LATEX_ENGINE", "off")
    with TestClient(create_app(workspace=ResearchWorkspace(data_dir=tmp_path))) as test_client:
        assert test_client.post("/api/projects", json={"project_id": "p", "name": "p"}).status_code == 200
        yield test_client


def _view(client, source_id):
    response = client.get(f"/api/papers/{source_id}/view", params={"project_id": "p"})
    assert response.status_code == 200, response.text
    return response.json()


def test_ingested_abstract_is_stored_and_every_claim_is_highlighted_in_place(client, tmp_path):
    paper = client.post("/api/papers/ingest", json={
        "project_id": "p", "title": "Graph memory for QA", "abstract": ABSTRACT, "year": 2024,
    }).json()["paper_node_id"]
    assert (tmp_path / "projects" / "p" / "source_texts" / f"{paper}.json").exists()

    view = _view(client, paper)
    assert view["text_available"] and view["text_kind"] == "abstract" and view["text"] == ABSTRACT
    assert view["stats"]["claims"] == 3 and view["stats"]["unlocated"] == 0
    for claim in view["claims"]:
        start, end = claim["location"]["start"], claim["location"]["end"]
        assert view["text"][start:end] == claim["text"]
    by_text = {c["text"][:20]: c for c in view["claims"]}
    assert by_text["However, it remains "]["highlight"] == "stated_gap"
    assert by_text["However, it remains "]["gap_cue"] == "open_question"
    assert by_text["Graph memory improve"]["highlight"] == "single_source"
    assert [g["kind"] for g in view["gaps"]] == ["author_stated"]

    gaps = client.get("/api/gaps", params={"project_id": "p"}).json()
    assert gaps["counts"]["author_stated"] == 1
    assert client.get("/api/papers/missing/view", params={"project_id": "p"}).status_code == 404


def test_uploaded_document_text_is_kept_and_recovered_for_older_uploads(client, tmp_path):
    body = client.post("/api/papers/upload", data={"project_id": "p"},
                       files={"file": ("notes.md", MARKDOWN, "text/markdown")}).json()
    source = body["paper_node_id"]
    view = _view(client, source)
    assert view["text_kind"] == "full_text"
    assert [s["title"] for s in view["sections"]][-1] == "Limitations"
    assert view["stats"]["located"] == view["stats"]["claims"] > 0

    # Uploads from before this feature have no stored text: re-parse the original.
    stored = tmp_path / "projects" / "p" / "source_texts" / f"{source}.json"
    stored.unlink()
    recovered = _view(client, source)
    assert recovered["text"] == view["text"] and stored.exists()


def test_locate_claim_prefers_valid_spans_then_exact_normalized_and_approximate():
    text = "Intro line.\nGraph memory improves  multi-hop recall (HotpotQA). Other sentence here."
    claim = "Graph memory improves multi-hop recall (HotpotQA)."
    assert locate_claim(text, claim, hints=[(12, 63)])["match"] == "span"
    assert locate_claim(text, claim, hints=[(0, 11)])["match"] == "normalized"
    assert locate_claim(text, "Other sentence here.")["match"] == "exact"
    reworded = locate_claim(text, "Multi-hop recall on HotpotQA improves with graph memory.")
    assert reworded["match"] == "approximate" and text[reworded["start"]:reworded["end"]].startswith("Graph")
    assert locate_claim(text, "Transformers dominate image classification benchmarks today.") is None


def test_gap_cues_find_limitations_open_questions_and_future_work():
    text = (
        "We propose a method. A key limitation is the small evaluation set. "
        "Whether it transfers to other languages remains unexplored. "
        "We leave multilingual evaluation to future work."
    )
    assert [c["kind"] for c in gap_cues(text)] == ["limitation", "open_question", "future_work"]
    # Claiming to fix a limitation is not a gap.
    assert gap_cues("Our agent overcomes these limitations by planning retrieval steps explicitly.") == []
    assert gap_cues("Agentic RAG transcends the limitations of static pipelines with autonomous agents.") == []


def _graph():
    ctx = CtxFlow()
    papers = [ctx.ingest(f"Paper: {t}", node_type="paper", metadata={"project_id": "p", "title": t},
                         check_contradictions=False) for t in ("A", "B")]

    def claim(text, source):
        return ingest_claim(ctx, content=text, source_id=source, project_id="p",
                            check_contradictions=False).claim_id

    return ctx, papers, claim


def test_gaps_report_conflicts_coverage_and_single_source_claims_but_skip_rejected():
    ctx, (a, b), claim = _graph()
    yes = claim("Graph memory improves multi-hop recall.", a)
    no = claim("Graph memory does not improve multi-hop recall.", b)
    ctx.graph.add_edge(Edge(source_id=no, target_id=yes, relation_type="contradicts"))
    accepted = claim("Retrieval latency grows linearly with corpus size.", a)
    review_claim(ctx, "p", accepted, "accepted")
    rejected = claim("Graph memory is a limitation for all retrieval systems.", b)
    review_claim(ctx, "p", rejected, "rejected")

    result = find_research_gaps(ctx, "p", objective="graph memory latency hallucination")
    kinds = {(g["kind"], g.get("term")) for g in result["gaps"]}
    conflict = next(g for g in result["gaps"] if g["kind"] == "conflict")
    assert set(conflict["claim_ids"]) == {yes, no} and set(conflict["source_ids"]) == {a, b}
    assert ("objective_coverage", "hallucination") in kinds
    assert any(g["kind"] == "uncorroborated" and g["claim_ids"] == [accepted] for g in result["gaps"])
    assert not any(rejected in g["claim_ids"] for g in result["gaps"])
    assert result["gaps"][0]["severity"] == "high"

    view = paper_view(ctx, "p", a, texts=SourceTextStore())
    assert not view["text_available"]
    assert {c["claim_id"]: c["highlight"] for c in view["claims"]}[yes] == "contested"
    assert all(g["kind"] != "objective_coverage" for g in view["gaps"])


def test_claims_shared_by_two_sources_are_shown_as_corroborated():
    ctx, (a, b), claim = _graph()
    shared = claim("Graph memory improves multi-hop recall.", a)
    assert claim("Graph memory improves multi-hop recall.", b) == shared
    texts = SourceTextStore()
    texts.save("p", b, kind="abstract", text="Intro. Graph memory improves multi-hop recall. End.")
    view = paper_view(ctx, "p", b, texts=texts)
    assert view["highlights"] == [{"claim_id": shared, "kind": "corroborated", "review_status": "unreviewed",
                                   "start": 7, "end": 46, "match": "exact"}]
