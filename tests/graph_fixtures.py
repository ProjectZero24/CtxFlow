"""Deterministic offline papers used by workflow tests.

These are synthetic records, not a shipped corpus. Tests that need a populated
project graph seed them through the same paths the application uses.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from ctxflow import CtxFlow
from researchos.claims import SENTENCE_SPLIT_VERSION, claim_provenance
from researchos.project_store import sha256_bytes
from researchos.source_text import remember_source_text

SAMPLE_PAPERS: List[Dict[str, Any]] = [
    {
        "arxiv_id": "0000.0001",
        "title": "Graph Retrieval Augmented Generation for Research",
        "authors": ["A. Researcher"],
        "year": 2024,
        "abstract": (
            "GraphRAG links claims to papers so retrieval can follow evidence "
            "relationships that a flat passage index would not expose to the reader. "
            "Flat vector retrieval ranks passages independently and often misses "
            "connected context when the answer requires evidence from several "
            "sources that use different wording. Graph memory improves answer "
            "grounding when questions require multi-hop evidence, because the "
            "retriever can walk typed edges instead of guessing from similarity. "
            "Long-context retrieval also benefits from compact graph packing that "
            "keeps the most connected claims inside the model context window."
        ),
    },
    {
        "arxiv_id": "0000.0002",
        "title": "Long-Context Retrieval and Evidence Synthesis",
        "authors": ["B. Researcher"],
        "year": 2024,
        "abstract": (
            "Long-context retrieval places more evidence inside the model context "
            "window, but the benefit depends on how carefully the evidence is "
            "selected and ordered before the prompt is assembled. Bounded packing "
            "keeps retrieved evidence within a fixed token budget and reports what "
            "was dropped, so a long-context model cannot silently lose supporting "
            "claims. Evidence synthesis improves when citations resolve back to "
            "source claims with provenance, because the verifier can check each "
            "statement against the exact passage it came from. Long-context models "
            "still lose accuracy when irrelevant passages dilute the prompt or push "
            "the strongest evidence into the lost-in-the-middle position."
        ),
    },
    {
        "arxiv_id": "0000.0003",
        "title": "Limitations of LLM Evidence Synthesis",
        "authors": ["C. Researcher"],
        "year": 2024,
        "abstract": (
            "LLM evidence synthesis can cite claims that the packed evidence does "
            "not support, especially when the prompt mixes background memory with "
            "source claims and does not label which items may be cited. Citation "
            "verification checks generated answers against retrieved nodes and "
            "flags identifiers that were never supplied to the model. Superseded "
            "claims must be excluded from the final answer context so an older "
            "result cannot reappear as current evidence. Review workflows help "
            "researchers reject unsupported claims and record why a claim was "
            "accepted or contested."
        ),
    },
    {
        "arxiv_id": "0000.0004",
        "title": "Comparing GraphRAG with Flat Vector Retrieval",
        "authors": ["D. Researcher"],
        "year": 2025,
        "abstract": (
            "GraphRAG expands retrieval candidates by following typed edges between "
            "claims and sources, which surfaces supporting evidence that shares few "
            "surface words with the question. Flat vector retrieval depends on "
            "embedding similarity alone and can miss evidence that sits one hop "
            "away from a strongly matching passage. GraphRAG costs more index "
            "maintenance than flat vector retrieval because every new claim must be "
            "linked to its source and checked for duplicates. Hybrid systems combine "
            "graph traversal with vector recall for better coverage, using graph "
            "edges for connected evidence and dense retrieval for broad recall. "
            "Benchmarks show GraphRAG answering multi-hop questions that flat vector "
            "retrieval cannot answer within the same token budget."
        ),
    },
    {
        "arxiv_id": "0000.0005",
        "title": "Evaluating Retrieval Augmented Generation Pipelines",
        "authors": ["E. Researcher"],
        "year": 2025,
        "abstract": (
            "Retrieval augmented generation pipelines vary in recall, latency, and "
            "the amount of context they consume for each answered question. GraphRAG "
            "retrieval returns related claims that a top-k vector search would miss "
            "because the connection is structural rather than lexical. Flat vector "
            "retrieval remains cheaper for single-hop questions where one passage "
            "contains the whole answer and graph traversal adds little value. "
            "Evaluation should report precision, recall, and answer grounding "
            "together so a pipeline cannot trade citation accuracy for superficial "
            "coverage. Pipeline comparisons need fixed evidence budgets to be fair, "
            "otherwise the pipeline with the largest context window looks best. "
            "Retrieval quality limits every downstream synthesis step."
        ),
    },
    {
        "arxiv_id": "0000.0006",
        "title": "Hybrid Graph and Vector Search for Question Answering",
        "authors": ["F. Researcher"],
        "year": 2025,
        "abstract": (
            "Hybrid search merges graph neighbours with dense vector candidates so "
            "structural evidence and broad recall can be ranked together. Graph "
            "memory contributes provenance edges that vector indexes discard, which "
            "lets the verifier trace a citation from the answer back to the paper "
            "that supplied it. Vector retrieval contributes broad recall when no "
            "graph path exists, especially for questions phrased with vocabulary "
            "that does not appear in the stored claims. GraphRAG and flat vector "
            "retrieval are complementary rather than interchangeable, because each "
            "fails on a different class of question. Fusion weights should be tuned "
            "on labelled questions instead of chosen once for every project. Hybrid "
            "retrieval improves evidence coverage without unbounded context growth."
        ),
    },
]

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def load_sample_papers() -> List[Dict[str, Any]]:
    """Return independent copies of the sample records."""
    return [dict(paper) for paper in SAMPLE_PAPERS]


def _sentences(abstract: str) -> List[str]:
    return [
        " ".join(sentence.split())
        for sentence in _SENTENCE_RE.split(abstract or "")
        if len(" ".join(sentence.split())) >= 20
    ]


def seed_sample_corpus(
    ctxflow: CtxFlow,
    *,
    project_id: str = "default",
    papers: List[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Ingest sample papers with the source/claim shape the workflow expects."""
    records = papers if papers is not None else load_sample_papers()
    papers_ingested = 0
    claims_ingested = 0

    for record in records:
        title = str(record.get("title") or "").strip()
        abstract = str(record.get("abstract") or "")
        if not title:
            continue

        authors = list(record.get("authors") or [])
        arxiv_id = str(record.get("arxiv_id") or "").strip()
        metadata = {
            "project_id": project_id,
            "title": title,
            "authors": authors,
            "year": record.get("year"),
            "arxiv_id": arxiv_id,
            "url": str(record.get("url") or ""),
        }

        paper_content = f"Paper: {title}"
        if authors:
            paper_content += f"\nAuthors: {', '.join(authors[:5])}"
        if record.get("year"):
            paper_content += f"\nYear: {record['year']}"
        if arxiv_id:
            paper_content += f"\narXiv: {arxiv_id}"

        tags = ctxflow.extractor.extract_tags(f"{title} {abstract}")
        paper_id = ctxflow.ingest(
            content=paper_content,
            node_type="paper",
            tags=tags,
            metadata=metadata,
            check_contradictions=False,
        )
        papers_ingested += 1

        remember_source_text(project_id, paper_id, kind="abstract", text=abstract)
        abstract_hash = sha256_bytes(abstract.encode("utf-8"))
        for sentence in _sentences(abstract):
            ctxflow.ingest(
                content=sentence,
                node_type="claim",
                source_id=paper_id,
                relation_type="extracted_from",
                tags=tags,
                metadata={
                    **metadata,
                    "source_paper": title,
                    "source_paper_node_id": paper_id,
                    **claim_provenance(
                        "sentence_split",
                        SENTENCE_SPLIT_VERSION,
                        section="abstract",
                        source_content_hash=abstract_hash,
                    ),
                },
                check_contradictions=False,
            )
            claims_ingested += 1

    return {
        "papers_ingested": papers_ingested,
        "claims_ingested": claims_ingested,
        "nodes": ctxflow.graph.node_count,
        "edges": ctxflow.graph.edge_count,
    }


def seed_via_api(client: Any, project_id: str) -> None:
    """Populate a project through the public paper-ingestion endpoint."""
    for paper in load_sample_papers():
        response = client.post(
            "/api/papers/ingest",
            json={
                "project_id": project_id,
                "title": paper["title"],
                "abstract": paper["abstract"],
                "authors": paper["authors"],
                "year": paper["year"],
                "arxiv_id": paper["arxiv_id"],
            },
        )
        assert response.status_code == 200, response.text
