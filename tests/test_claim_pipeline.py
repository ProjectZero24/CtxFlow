"""Regression scenarios for claim identity, review policy, report policy and graph quality."""

from __future__ import annotations

import asyncio
import importlib.util
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ctxflow import CtxFlow
from researchos.api.server import create_app
from researchos.artifacts import ArtifactError, compose_report_spec
from researchos.claim_identity import (
    ClaimIndex,
    duplicate_groups,
    flag_near_duplicates,
    ingest_claim,
    merge_duplicate_group,
    near_duplicate_pairs,
)
from researchos.claim_similarity import (
    ClaimSimilarity,
    MemoryClaimVectorStore,
    NliVerifier,
    PgVectorClaimStore,
    cosine,
    create_claim_embedder,
    create_claim_verifier,
)
from researchos.claims import review_claim, review_priority
from researchos.coordinator import transition_session
from researchos.eval.claim_resolution import evaluate_claim_resolution
from researchos.graph_quality import graph_quality
from researchos.persistence import ResearchWorkspace

ABSTRACT = (
    "Graph memory improves multi-hop recall on HotpotQA. "
    "Retrieval quality degrades with context length in long prompts. "
    "In this paper we present a new benchmark for memory systems."
)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCHOS_LATEX_ENGINE", "off")
    with TestClient(create_app(workspace=ResearchWorkspace(data_dir=tmp_path))) as test_client:
        assert test_client.post("/api/projects", json={"project_id": "p", "name": "p"}).status_code == 200
        yield test_client


def _ingest(client, **body):
    payload = {"project_id": "p", "title": "Graph memory for QA", "abstract": ABSTRACT, "year": 2024, **body}
    response = client.post("/api/papers/ingest", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _claims(client, **params):
    return client.get("/api/claims", params={"project_id": "p", "limit": 500, **params}).json()


def _paper(ctx, title="Graph memory for QA"):
    return ctx.ingest(f"Paper: {title}", node_type="paper", metadata={"project_id": "p", "title": title},
                      check_contradictions=False)


def _claim(ctx, text, source, index=None):
    return ingest_claim(ctx, content=text, source_id=source, project_id="p", index=index,
                        check_contradictions=False)


# -- identity and idempotency -------------------------------------------------


def test_reingesting_a_source_without_doi_is_idempotent(client):
    first = _ingest(client, url="https://example.org/paper?utm_source=x")
    total = _claims(client)["total"]
    by_title = _ingest(client, title="graph memory for QA!")
    by_url = _ingest(client, title="A different title", year=2023, url="https://example.org/paper")
    assert by_title["status"] == "duplicate" and by_title["duplicate_of"] == first["paper_node_id"]
    assert by_url["status"] == "duplicate" and by_url["duplicate_of"] == first["paper_node_id"]
    assert _claims(client)["total"] == total


def test_the_same_passage_from_two_sources_is_one_claim_with_both_sources(client):
    _ingest(client)
    _ingest(client, title="Another study", year=2025, abstract="Graph memory improves multi-hop recall on HotpotQA!")
    matches = [c for c in _claims(client)["claims"] if c["text"].startswith("Graph memory improves")]
    assert len(matches) == 1
    assert matches[0]["source_count"] == 2 and matches[0]["extraction_count"] == 2
    assert matches[0]["resolution"] == "created_new"


def test_qualifiers_stay_separate_and_rewordings_are_flagged_not_merged():
    ctx = CtxFlow()
    paper = _paper(ctx)
    index = ClaimIndex(ctx, "p")
    base = _claim(ctx, "Graph memory improves multi-hop recall on HotpotQA.", paper, index)
    negated = _claim(ctx, "Graph memory does not improve multi-hop recall on HotpotQA.", paper, index)
    numeric = _claim(ctx, "Graph memory improves multi-hop recall by 5% on HotpotQA.", paper, index)
    same = _claim(ctx, "1. graph memory improves multi-hop recall on hotpotqa", paper, index)
    reworded = _claim(ctx, "On HotpotQA, graph memory improves multi-hop recall.", paper, index)

    assert {negated.outcome, numeric.outcome} == {"created_new"}
    assert len({base.claim_id, negated.claim_id, numeric.claim_id}) == 3
    assert (same.outcome, same.claim_id) == ("matched_existing", base.claim_id)
    assert (reworded.outcome, reworded.duplicate_of) == ("possible_duplicate", base.claim_id)
    assert ctx.graph.has_edge(reworded.claim_id, base.claim_id, "possible_duplicate_of")
    assert len(ctx.graph.get_node(base.claim_id).metadata["extractions"]) == 2


def test_merging_legacy_duplicates_keeps_provenance_and_flags_review_conflicts():
    ctx = CtxFlow()
    first, second = _paper(ctx, "A"), _paper(ctx, "B")
    ids = [
        ctx.ingest("Sparse attention halves memory use.", node_type="claim", source_id=source,
                   relation_type="extracted_from", metadata={"project_id": "p"}, check_contradictions=False)
        for source in (first, second)
    ]
    review_claim(ctx, "p", ids[0], "accepted")
    review_claim(ctx, "p", ids[1], "rejected")
    assert len(duplicate_groups(ctx, "p")) == 1

    merged = merge_duplicate_group(ctx, ids)
    kept = ctx.graph.get_node(merged["kept"])
    assert sorted([merged["kept"], *merged["removed"]]) == sorted(ids) and merged["review_conflict"]
    assert kept.metadata["review_status"] == "unreviewed"
    assert kept.metadata["review_conflict"] == ["accepted", "rejected"]
    assert {e.source_id for e in ctx.graph.get_edges_to(kept.id)} >= {first, second}
    assert duplicate_groups(ctx, "p") == []
    priority = review_priority(ctx, kept)
    assert priority["tier"] == "high" and "review_conflict" in priority["reasons"]


def test_claim_dedup_script_reports_then_applies(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "claim_dedup", Path(__file__).resolve().parents[1] / "scripts" / "claim_dedup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    workspace = ResearchWorkspace(data_dir=tmp_path)
    ctx = workspace.get_graph("p")
    paper = _paper(ctx)
    for _ in range(3):
        ctx.ingest("Chunking hurts recall.", node_type="claim", source_id=paper,
                   relation_type="extracted_from", metadata={"project_id": "p"}, check_contradictions=False)

    dry = module.run("p", apply=False, workspace=workspace)
    assert (dry["duplicate_groups"], dry["redundant_claims"], dry["same_source_groups"]) == (1, 2, 1)
    assert "applied" not in dry
    applied = module.run("p", apply=True, workspace=workspace)
    assert applied["applied"]["removed_claims"] == 2
    assert module.run("p", apply=False, workspace=workspace)["duplicate_groups"] == 0


# -- review ------------------------------------------------------------------


def test_review_queue_prioritizes_and_batch_review_by_source(client):
    paper = _ingest(client)["paper_node_id"]
    client.patch("/api/projects/p", json={"objective": "graph memory multi-hop recall"})
    queue = client.get("/api/claims/review-queue", params={"project_id": "p"}).json()
    tiers = [item["review_priority"]["tier"] for item in queue["items"]]
    framing = next(i for i in queue["items"] if i["text"].startswith("In this paper"))
    assert framing["review_priority"]["tier"] == "low" and "framing_sentence" in framing["review_priority"]["reasons"]
    assert tiers == sorted(tiers, key=["high", "medium", "low"].index)
    assert queue["items"][0]["text"].startswith("Graph memory improves")

    result = client.post("/api/claims/review-batch", json={
        "project_id": "p", "decision": "accepted", "source_id": paper}).json()
    assert len(result["updated"]) == queue["claims"] and not result["errors"]
    assert _claims(client)["review_counts"]["accepted"] == queue["claims"]
    kinds = [e["kind"] for e in client.get("/api/projects/p/activity").json()["entries"]]
    assert "claims_batch_reviewed" in kinds
    assert client.post("/api/claims/review-batch", json={"project_id": "p", "decision": "accepted"}).status_code == 400


# -- report policy -----------------------------------------------------------


def _report_graph():
    ctx = CtxFlow()
    relevant, unrelated = _paper(ctx, "Graph memory for QA"), _paper(ctx, "Cooking pasta at home")
    accepted = _claim(ctx, "Graph memory improves multi-hop recall.", relevant).claim_id
    pending = _claim(ctx, "Graph memory needs entity linking.", relevant).claim_id
    rejected = _claim(ctx, "Graph memory solves every QA task.", relevant).claim_id
    _claim(ctx, "Pasta cooks in ten minutes.", unrelated)
    review_claim(ctx, "p", accepted, "accepted")
    review_claim(ctx, "p", rejected, "rejected")
    return ctx, accepted, pending, rejected


def _claim_blocks(spec):
    return [b["claim_id"] for s in spec["sections"] for b in s["blocks"] if b.get("type") == "claim"]


def test_report_policy_controls_which_claims_are_used():
    ctx, accepted, pending, rejected = _report_graph()

    provisional, _ = compose_report_spec("p", ctx, topic="graph memory")
    assert set(_claim_blocks(provisional)) == {accepted, pending}
    assert "Pending verification" in [s["heading"] for s in provisional["sections"]]

    verified, warnings = compose_report_spec("p", ctx, topic="graph memory", policy="verified_only")
    assert _claim_blocks(verified) == [accepted] and rejected not in _claim_blocks(verified)
    assert any("left out" in w for w in warnings)

    with pytest.raises(ArtifactError, match="review_complete"):
        compose_report_spec("p", ctx, topic="graph memory", policy="review_complete")
    # Unreviewed claims irrelevant to the report do not block it.
    review_claim(ctx, "p", pending, "accepted")
    complete, _ = compose_report_spec("p", ctx, topic="graph memory", policy="review_complete")
    assert set(_claim_blocks(complete)) == {accepted, pending}


def test_verified_only_with_no_accepted_claims_is_blocked_by_review():
    ctx = CtxFlow()
    paper = _paper(ctx)
    _claim(ctx, "Graph memory improves multi-hop recall.", paper)
    with pytest.raises(ArtifactError, match="No relevant claim has been accepted"):
        compose_report_spec("p", ctx, topic="graph memory", policy="verified_only", analysis_ids=["an-1"])


# -- integrity, state and evaluation -----------------------------------------


def test_graph_quality_reports_missing_provenance_and_duplicates(client):
    _ingest(client)
    report = client.get("/api/graph/quality", params={"project_id": "p"}).json()
    assert report["healthy"] and report["metrics"]["provenance_coverage"] == 1.0

    ctx = CtxFlow()
    orphan = ctx.ingest("An unsourced claim about memory.", node_type="claim",
                        metadata={"project_id": "p"}, check_contradictions=False)
    quality = graph_quality(ctx, "p")
    assert not quality["healthy"]
    assert {i["code"] for i in quality["issues"]} >= {"claim_without_source"}
    assert "missing_provenance" in review_priority(ctx, ctx.graph.get_node(orphan))["reasons"]


def test_session_transitions_are_validated_and_recorded():
    session = {"session_id": "s", "status": "running"}
    assert transition_session(session, "waiting_human", "review_claims")
    assert not transition_session(session, "done", "late_update")
    assert not transition_session({"status": "running"}, "paused", "unknown_status")
    assert session["status"] == "waiting_human"
    assert [(t["from"], t["to"], t["reason"]) for t in session["transitions"]] == [
        ("running", "waiting_human", "review_claims")]


def test_claim_resolution_never_merges_materially_different_claims():
    metrics = evaluate_claim_resolution()
    assert metrics["false_merge_rate"] == 0.0, metrics["failures"]
    assert metrics["rewording_merge_rate"] == 0.0
    assert metrics["merge_recall"] == 1.0 and metrics["merge_precision"] == 1.0
    assert metrics["reworded_flag_recall"] >= 0.75
    assert metrics["false_flag_rate"] <= 0.1, metrics["failures"]


@pytest.mark.skipif(os.getenv("RESEARCHOS_RUN_MODEL_TESTS") != "1",
                    reason="Set RESEARCHOS_RUN_MODEL_TESTS=1 to run BGE + NLI (downloads models once)")
def test_semantic_similarity_flags_paraphrases_without_false_flags():
    pytest.importorskip("sentence_transformers")
    similarity = ClaimSimilarity(create_claim_embedder("bge"), MemoryClaimVectorStore(),
                                 verifier=create_claim_verifier("nli"))
    metrics = evaluate_claim_resolution(similarity=similarity)
    assert metrics["false_merge_rate"] == 0.0 and metrics["false_flag_rate"] == 0.0, metrics["failures"]
    assert metrics["paraphrase_flag_recall"] >= 0.8, metrics["failures"]
    assert metrics["reworded_flag_recall"] >= 0.75, metrics["failures"]


# -- similarity pipeline (fakes: no model download) ---------------------------


class _Embedder:
    """Maps known texts to fixed vectors so retrieval order is controlled."""

    model = "fake"
    dimension = 3

    def __init__(self, vectors):
        self.vectors = vectors

    def embed(self, texts):
        return [list(self.vectors.get(t, (0.0, 0.0, 1.0))) for t in texts]


class _CrossEncoder:
    """NLI stand-in: entailment probability from a premise -> hypothesis table."""

    class model:  # noqa: N801 - mirrors sentence_transformers.CrossEncoder.model
        class config:  # noqa: N801
            id2label = {0: "contradiction", 1: "entailment", 2: "neutral"}

    def __init__(self, table):
        self.table = table

    def predict(self, pairs, apply_softmax=True, show_progress_bar=False):
        return [[0.0, self.table.get(pair, 0.0), 0.0] for pair in pairs]


BASE = "Graph memory improves multi-hop recall on HotpotQA."
PARAPHRASE = "Storing memory as a graph helps answer HotpotQA questions needing several hops."
NEIGHBOUR = "Vector memory improves multi-hop recall on HotpotQA."


def _semantic(table):
    embedder = _Embedder({BASE: (1.0, 0.0, 0.0), NEIGHBOUR: (0.99, 0.14, 0.0), PARAPHRASE: (0.9, 0.0, 0.43)})
    verifier = NliVerifier(model=_CrossEncoder(table), threshold=0.5)
    return ClaimSimilarity(embedder, MemoryClaimVectorStore(), threshold=0.75, verifier=verifier)


def test_nli_requires_mutual_entailment_and_equal_numbers():
    verifier = NliVerifier(model=_CrossEncoder({
        ("a holds for 5 seeds", "a holds for 7 seeds"): 0.99, ("a holds for 7 seeds", "a holds for 5 seeds"): 0.99,
        ("x implies y here", "x here"): 0.95, ("x here", "x implies y here"): 0.2,
    }), threshold=0.5)
    assert verifier.verify("a holds for 5 seeds", [("a holds for 7 seeds", 0.99)]) == [(False, 0.99)]
    assert verifier.verify("x implies y here", [("x here", 0.9)]) == [(False, 0.2)]


def test_paraphrase_is_flagged_after_verification_and_close_neighbour_is_not():
    table = {(PARAPHRASE, BASE): 0.9, (BASE, PARAPHRASE): 0.8}
    ctx = CtxFlow()
    paper = _paper(ctx)
    index = ClaimIndex(ctx, "p", _semantic(table))
    base = ingest_claim(ctx, content=BASE, source_id=paper, project_id="p", index=index, check_contradictions=False)
    # The neighbour is nearest in embedding space but NLI rejects it.
    neighbour = ingest_claim(ctx, content=NEIGHBOUR, source_id=paper, project_id="p", index=index,
                             check_contradictions=False)
    paraphrase = ingest_claim(ctx, content=PARAPHRASE, source_id=paper, project_id="p", index=index,
                              check_contradictions=False)
    assert neighbour.outcome == "created_new"
    assert (paraphrase.outcome, paraphrase.duplicate_of) == ("possible_duplicate", base.claim_id)
    record = ctx.graph.get_node(paraphrase.claim_id).metadata["duplicate_similarity"]
    assert record["verification"] == 0.8 and record["verifier"].startswith("nli:")
    [edge] = [e for e in ctx.graph.get_edges_between(paraphrase.claim_id, base.claim_id)
              if e.relation_type == "possible_duplicate_of"]
    assert edge.confidence == 0.8 and edge.metadata["cosine"] >= 0.75


def test_audit_flags_near_duplicates_in_existing_claims(tmp_path):
    table = {(PARAPHRASE, BASE): 0.9, (BASE, PARAPHRASE): 0.8}
    ctx = CtxFlow()
    paper = _paper(ctx)
    ids = [ctx.ingest(text, node_type="claim", source_id=paper, relation_type="extracted_from",
                      metadata={"project_id": "p"}, check_contradictions=False) for text in (BASE, PARAPHRASE)]
    similarity = _semantic(table)
    pairs = near_duplicate_pairs(ctx, "p", similarity)
    [pair] = pairs
    assert {pair["claim_id"], pair["possible_duplicate_of"]} == set(ids)
    assert flag_near_duplicates(ctx, pairs, similarity) == 1
    assert ctx.graph.get_node(pair["claim_id"]).metadata["resolution"] == "possible_duplicate"
    assert near_duplicate_pairs(ctx, "p", similarity)[0]["already_flagged"]


class _PgConnection:
    def __init__(self):
        self.rows = {}
        self.executed = []

    async def execute(self, sql, *args):
        self.executed.append(" ".join(sql.split())[:60])

    async def executemany(self, sql, payload):
        assert "ON CONFLICT (project_id, claim_id, embedding_model)" in sql
        for scope, cid, model, fp, vec in payload:
            assert vec.startswith("[") and vec.endswith("]")
            self.rows[(scope, cid, model)] = (fp, [float(v) for v in vec.strip("[]").split(",")])

    async def fetch(self, sql, *args):
        scope, model = args[0], args[1]
        if sql.startswith("SELECT claim_id, fingerprint"):
            return [{"claim_id": k[1], "fingerprint": v[0]} for k, v in self.rows.items() if k[0] == scope and k[2] == model]
        if "<=>" in sql:
            query = [float(v) for v in args[2].strip("[]").split(",")]
            scored = [{"claim_id": k[1], "score": cosine(query, v[1])}
                      for k, v in self.rows.items() if k[0] == scope and k[2] == model]
            return sorted(scored, key=lambda r: -r["score"])[: args[3]]
        if sql.startswith("DELETE"):
            for key in [k for k in self.rows if k[0] == scope and k[1] in args[1]]:
                del self.rows[key]
            return []
        raise AssertionError(sql)


def test_pgvector_store_schema_upsert_nearest_and_delete():
    connection = _PgConnection()

    class Pool:
        def acquire(self):
            class Ctx:
                async def __aenter__(self):
                    return connection

                async def __aexit__(self, *exc):
                    return False
            return Ctx()

    store = PgVectorClaimStore(Pool(), asyncio.run, dimension=3)
    store.upsert("p", "m", [("a", "fa", [1.0, 0.0, 0.0]), ("b", "fb", [0.0, 1.0, 0.0])])
    assert any("CREATE TABLE IF NOT EXISTS project_claim_embeddings" in sql for sql in connection.executed)
    assert store.fingerprints("p", "m") == {"a": "fa", "b": "fb"}
    assert [cid for cid, _ in store.nearest("p", "m", [0.9, 0.1, 0.0], 2)] == ["a", "b"]
    store.delete("p", ["a"])
    assert store.fingerprints("p", "m") == {"b": "fb"} and store.fingerprints("other", "m") == {}
