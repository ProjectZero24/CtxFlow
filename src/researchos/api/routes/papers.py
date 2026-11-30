"""Paper & Graph Routes — paper ingestion, graph data, and trace endpoints."""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from starlette.concurrency import run_in_threadpool

from ctxflow.models import NodeStatus
from researchos.api.schemas import (
    DemoSeedRequest,
    DemoSeedResponse,
    DoiResolveRequest,
    EdgeResponse,
    GraphDataResponse,
    GraphPageResponse,
    GraphStatsResponse,
    NodeResponse,
    PaperIngestRequest,
    PaperIngestResponse,
    TraceRequest,
    TraceResponse,
    TraceStepResponse,
)
from researchos.api.graph_revision import bump_graph_revision, get_graph_revision
from researchos.claim_identity import ClaimIndex, ingest_claim
from researchos.claims import SENTENCE_SPLIT_VERSION, claim_provenance
from researchos.graph_quality import graph_quality
from researchos.demo import seed_demo_corpus
from researchos.ingest import (
    MAX_INGEST_BYTES,
    IngestError,
    capabilities as ingest_capabilities,
    ingest_document,
)
from researchos.persistence import sanitize_project_id
from researchos.project_store import ProjectStore, sha256_bytes
from researchos.skills import literature_search
from researchos.skills.paper_reader import PaperReaderSkill, PaperSection
from researchos.sources import find_source
from researchos.source_text import remember_source_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["papers", "graph"])


# ---------------------------------------------------------------------------
# Shared app state (injected at startup)
# ---------------------------------------------------------------------------
_app_state: dict = {}


def set_app_state(state: dict) -> None:
    """Inject application state."""
    global _app_state
    _app_state = state


# ---------------------------------------------------------------------------
# Paper Ingestion
# ---------------------------------------------------------------------------

def _superseded_count(ctxflow: Any) -> int:
    return sum(
        1
        for node in ctxflow.graph.all_nodes()
        if node.status == NodeStatus.SUPERSEDED
    )


def _title_tags(title: str) -> set:
    tags = set()
    for word in title.lower().split():
        cleaned = word.strip(".,;:!?()[]{}\"'")
        if len(cleaned) > 3:
            tags.add(cleaned)
    return tags


def _resolve_ctxflow(project_id: str = "default") -> Any:
    """Return the project-scoped CtxFlow graph, falling back to the global."""
    try:
        sanitize_project_id(project_id)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from None
    ws = _app_state.get("workspace")
    if ws is not None:
        return ws.get_graph(project_id)
    ctx = _app_state.get("ctxflow")
    if ctx is None:
        raise HTTPException(503, detail="CtxFlow not initialized")
    return ctx


def _save_graph(project_id: str = "default") -> None:
    bump_graph_revision(project_id)
    ws = _app_state.get("workspace")
    if ws is not None:
        ws.save_graph(project_id)


def _log(project_id: str, kind: str, data: Dict[str, Any]) -> None:
    log = _app_state.get("activity")
    if log is not None:
        log.record(project_id, kind, data)


def _find_identity(
    ctxflow: Any, doi: str, arxiv_id: str, url: str = "", title: str = "", year: Any = None
) -> Optional[str]:
    """Return an existing source with the same DOI, arXiv id, URL or title and year."""
    return find_source(ctxflow, doi=doi, arxiv_id=arxiv_id, url=url, title=title, year=year)


@router.post("/demo/seed", response_model=DemoSeedResponse)
async def seed_demo(request: DemoSeedRequest) -> DemoSeedResponse:
    """Load the checked-in demo corpus into the graph (idempotent)."""
    ctxflow = _resolve_ctxflow(request.project_id)

    try:
        stats = seed_demo_corpus(ctxflow, project_id=request.project_id)
        _save_graph(request.project_id)
        total = stats["papers_ingested"] + stats["papers_skipped"]
        return DemoSeedResponse(
            **stats,
            message=(
                f"Demo corpus ready: ingested {stats['papers_ingested']} paper(s) "
                f"and {stats['claims_ingested']} claim(s); skipped "
                f"{stats['papers_skipped']} of {total} already present. "
                f"{stats.get('superseded_claims', 0)} superseded and "
                f"{stats.get('contested_claims', 0)} contested claim(s)."
            ),
        )
    except Exception as exc:
        logger.error("Demo seed failed: %s", exc, exc_info=True)
        raise HTTPException(500, detail=str(exc))


@router.post("/papers/ingest", response_model=PaperIngestResponse)
async def ingest_paper(request: PaperIngestRequest) -> PaperIngestResponse:
    """Ingest a paper into the knowledge graph."""
    ctxflow = _resolve_ctxflow(request.project_id)

    existing = _find_identity(
        ctxflow, request.doi, request.arxiv_id, request.url, request.title, request.year
    )
    if existing is not None:
        return PaperIngestResponse(
            success=True,
            paper_node_id=existing,
            project_id=request.project_id,
            status="duplicate",
            duplicate_of=existing,
            message="A source with the same identity (DOI, arXiv id, URL or title and year) "
            "is already in this project.",
        )

    try:
        # Create paper reference node
        paper_content = f"Paper: {request.title}"
        if request.authors:
            paper_content += f"\nAuthors: {', '.join(request.authors[:5])}"
        if request.year:
            paper_content += f"\nYear: {request.year}"
        if request.doi:
            paper_content += f"\nDOI: {request.doi}"

        paper_tags = _title_tags(request.title)
        superseded_before = _superseded_count(ctxflow)

        paper_node_id = ctxflow.ingest(
            content=paper_content,
            node_type="paper",
            tags=paper_tags,
            metadata={
                "project_id": request.project_id,
                "title": request.title,
                "authors": request.authors,
                "year": request.year,
                "doi": request.doi,
                "arxiv_id": request.arxiv_id,
                "url": request.url,
            },
            check_contradictions=False,
        )

        # Ingest claims from abstract/content
        claim_ids: list = []
        text_to_process = request.abstract or request.content
        if request.abstract and request.content:
            remember_source_text(request.project_id, paper_node_id, kind="content",
                                 sections=[("Abstract", request.abstract, None), ("", request.content, None)])
        elif text_to_process:
            remember_source_text(request.project_id, paper_node_id,
                                 kind="abstract" if request.abstract else "content", text=text_to_process)

        if text_to_process:
            text_hash = sha256_bytes(text_to_process.encode("utf-8"))
            sentences = re.split(r'(?<=[.!?])\s+', text_to_process)
            index = ClaimIndex(ctxflow, request.project_id)
            for sentence in sentences:
                sentence = sentence.strip()
                if len(sentence) < 20:
                    continue

                resolution = ingest_claim(
                    ctxflow,
                    content=sentence,
                    node_type="claim",
                    source_id=paper_node_id,
                    project_id=request.project_id,
                    tags=paper_tags,
                    metadata={
                        "project_id": request.project_id,
                        "source_paper": request.title,
                        "source_doi": request.doi,
                        **claim_provenance(
                            "sentence_split",
                            SENTENCE_SPLIT_VERSION,
                            section="abstract" if request.abstract else "content",
                            source_content_hash=text_hash,
                        ),
                    },
                    check_contradictions=True,
                    index=index,
                )
                if resolution.claim_id not in claim_ids:
                    claim_ids.append(resolution.claim_id)

        contradictions = max(
            0, _superseded_count(ctxflow) - superseded_before
        )
        _save_graph(request.project_id)
        _log(request.project_id, "paper_ingested", {
            "source_id": paper_node_id, "title": request.title, "claims": len(claim_ids),
        })

        return PaperIngestResponse(
            success=True,
            paper_node_id=paper_node_id,
            claim_node_ids=claim_ids,
            contradictions_found=contradictions,
            project_id=request.project_id,
            message=f"Ingested paper '{request.title}' with {len(claim_ids)} claims.",
        )
    except Exception as exc:
        logger.error("Paper ingest failed: %s", exc, exc_info=True)
        raise HTTPException(500, detail=str(exc))


@router.post("/papers/resolve-doi")
async def resolve_doi_route(request: DoiResolveRequest) -> dict:
    """Look up a DOI on Crossref and optionally ingest it (deduped by identity)."""
    ctxflow = _resolve_ctxflow(request.project_id)
    try:
        paper = await run_in_threadpool(literature_search.resolve_doi, request.doi)
    except ValueError as exc:
        raise HTTPException(400, detail=str(exc)) from None
    except Exception as exc:  # noqa: BLE001 — upstream outage is not a client error
        raise HTTPException(502, detail=f"Crossref lookup failed: {type(exc).__name__}: {exc}"[:500]) from None
    if paper is None:
        raise HTTPException(404, detail=f"Crossref has no record for DOI {request.doi!r}.")
    record = {
        "title": paper.title, "authors": paper.authors, "abstract": paper.abstract,
        "year": paper.year, "doi": paper.doi, "url": paper.url,
        "venue": paper.metadata.get("venue", ""), "provider": "crossref",
    }
    ingested = None
    if request.ingest:
        ingested = await ingest_paper(
            PaperIngestRequest(
                project_id=request.project_id, title=paper.title or paper.doi,
                abstract=paper.abstract, authors=paper.authors, year=paper.year,
                doi=paper.doi, url=paper.url,
            )
        )
        node = ctxflow.graph.get_node(ingested.paper_node_id)
        if node is not None and ingested.status != "duplicate":
            node.metadata = {**(node.metadata or {}), "venue": record["venue"], "provider": "crossref"}
            _save_graph(request.project_id)
    return {"paper": record, "ingested": ingested.model_dump() if ingested else None}


@router.get("/papers/ingestors")
async def list_ingestors() -> dict:
    """Document parsers and whether each is installed."""
    return {"ingestors": ingest_capabilities()}


_INGEST_STATUS = {"empty": 400, "too_large": 413, "tabular": 415, "unsupported": 415}


def _upload_dir(project_id: str, digest: str) -> Optional[Path]:
    workstation = _app_state.get("workstation")
    if workstation is None:
        return None
    return workstation.store.kind_dir(project_id, "uploads", digest)


@router.post("/papers/upload", response_model=PaperIngestResponse)
async def upload_paper(
    file: UploadFile = File(...),
    project_id: str = Form("default"),
    title: str = Form(""),
) -> PaperIngestResponse:
    """Parse a PDF, Markdown, HTML, text or DOCX upload and ingest its claims."""
    ctxflow = _resolve_ctxflow(project_id)
    filename = Path(file.filename or "upload").name
    payload = await file.read(MAX_INGEST_BYTES + 1)
    digest = sha256_bytes(payload) if payload else ""

    upload_dir = _upload_dir(project_id, digest) if digest else None
    if upload_dir is not None:
        previous = ProjectStore.read_json(upload_dir / "upload.json")
        if isinstance(previous, dict) and ctxflow.graph.get_node(str(previous.get("paper_node_id"))):
            return PaperIngestResponse(
                success=True,
                paper_node_id=previous["paper_node_id"],
                claim_node_ids=list(previous.get("claim_node_ids") or []),
                project_id=project_id,
                status="duplicate",
                duplicate_of=previous["paper_node_id"],
                content_hash=digest,
                media_type=str(previous.get("media_type") or ""),
                parser=str(previous.get("parser") or ""),
                message=f"'{filename}' was already ingested; returning the existing source.",
            )

    try:
        result = await run_in_threadpool(ingest_document, payload, filename)
    except IngestError as exc:
        if exc.code == "unavailable":
            raise HTTPException(
                422,
                detail={
                    "status": "unavailable",
                    "parser": exc.parser,
                    "message": str(exc),
                    "install": "pip install ctxflow[documents]" if exc.parser == "python-docx"
                    else "pip install ctxflow[researchos]",
                },
            ) from None
        raise HTTPException(_INGEST_STATUS.get(exc.code, 400), detail=str(exc)) from None
    if result.status == "error":
        raise HTTPException(
            422,
            detail={"status": "error", "parser": result.parser, "message": "; ".join(result.warnings)},
        )

    paper_reader = _app_state.get("paper_reader") or PaperReaderSkill()
    sections = [
        PaperSection(title=s.title, text=s.text, page_numbers=[s.page] if s.page else [])
        for s in result.sections
    ]
    try:
        extracted = await run_in_threadpool(paper_reader.extract_claims_from_sections, sections)
    except Exception as exc:  # noqa: BLE001
        logger.error("Claim extraction failed: %s", exc, exc_info=True)
        raise HTTPException(500, detail=f"Claim extraction failed: {exc}") from None
    method = "llm_sections" if getattr(paper_reader, "_llm", None) else "heuristic_sentences"
    extractor_version = f"{result.parser}@{result.parser_version}"

    paper_title = title.strip() or result.title or Path(filename).stem or "Untitled document"
    paper_tags = _title_tags(paper_title)
    superseded_before = _superseded_count(ctxflow)

    paper_node_id = ctxflow.ingest(
        content=f"Paper: {paper_title}\n\n{result.full_text[:5000]}",
        node_type="paper",
        tags=paper_tags,
        metadata={
            "project_id": project_id,
            "title": paper_title,
            "filename": filename,
            "page_count": result.page_count or 0,
            "full_text_available": True,
            "content_hash": digest,
            "media_type": result.media_type,
            "parser": result.parser,
            "parser_version": result.parser_version,
            "ingest_status": result.status,
            "reference_count": len(result.references),
        },
        check_contradictions=False,
    )
    remember_source_text(project_id, paper_node_id, kind="full_text",
                         sections=[(s.title, s.text, s.page) for s in result.sections])

    claim_ids = []
    index = ClaimIndex(ctxflow, project_id)
    for claim in extracted:
        claim_tags = paper_tags | set(claim.tags)
        resolution = ingest_claim(
            ctxflow,
            content=claim.text,
            node_type=claim.claim_type,
            source_id=paper_node_id,
            project_id=project_id,
            tags=claim_tags,
            metadata={
                "project_id": project_id,
                "source_paper": paper_title,
                "source_paper_node_id": paper_node_id,
                "confidence": claim.confidence,
                **claim_provenance(
                    method,
                    extractor_version,
                    page=claim.page_number,
                    section=claim.source_section,
                    source_content_hash=digest,
                ),
            },
            check_contradictions=True,
            index=index,
        )
        if resolution.claim_id not in claim_ids:
            claim_ids.append(resolution.claim_id)

    contradictions = max(0, _superseded_count(ctxflow) - superseded_before)
    _save_graph(project_id)

    if upload_dir is not None:
        workstation = _app_state["workstation"]
        suffix = Path(filename).suffix.lower()[:10] or ".bin"
        workstation.store.write_bytes(upload_dir / f"original{suffix}", payload)
        workstation.store.write_json(
            upload_dir / "upload.json",
            {
                "content_hash": digest,
                "filename": filename,
                "size_bytes": len(payload),
                "paper_node_id": paper_node_id,
                "claim_node_ids": claim_ids,
                **result.to_dict(),
                "ingested_at": time.time(),
            },
        )
    _log(project_id, "document_ingested", {
        "source_id": paper_node_id, "filename": filename, "parser": result.parser,
        "status": result.status, "claims": len(claim_ids),
    })

    return PaperIngestResponse(
        success=True,
        paper_node_id=paper_node_id,
        claim_node_ids=claim_ids,
        contradictions_found=contradictions,
        project_id=project_id,
        status=result.status,
        warnings=result.warnings,
        content_hash=digest,
        media_type=result.media_type,
        parser=result.parser,
        message=(
            f"Ingested {result.parser} document '{paper_title}' with {len(claim_ids)} claims."
        ),
    )


# ---------------------------------------------------------------------------
# Graph Data
# ---------------------------------------------------------------------------

@router.get("/graph/quality")
async def graph_quality_report(project_id: str = "default") -> dict:
    """Integrity issues and quality metrics (duplicates, provenance, conflicts, review backlog)."""
    ctxflow = _resolve_ctxflow(project_id)
    objective = ""
    workspace = _app_state.get("workspace")
    if workspace is not None:
        try:
            objective = workspace.get_meta(project_id).objective
        except Exception:  # noqa: BLE001 - metrics do not need the objective
            objective = ""
    return await run_in_threadpool(graph_quality, ctxflow, project_id, objective=objective)

@router.get("/graph/stats", response_model=GraphStatsResponse)
async def graph_stats(project_id: str = "default") -> GraphStatsResponse:
    """Get knowledge graph statistics."""
    ctxflow = _resolve_ctxflow(project_id)

    graph = ctxflow.graph
    all_nodes = graph.all_nodes()

    status_dist: dict = {}
    type_dist: dict = {}
    for node in all_nodes:
        status = node.status if isinstance(node.status, str) else node.status.value
        status_dist[status] = status_dist.get(status, 0) + 1
        type_dist[node.node_type] = type_dist.get(node.node_type, 0) + 1

    return GraphStatsResponse(
        total_nodes=graph.node_count,
        total_edges=graph.edge_count,
        revision=get_graph_revision(project_id),
        status_distribution=status_dist,
        type_distribution=type_dist,
    )


def _node_response(node: Any) -> NodeResponse:
    return NodeResponse(
        id=node.id,
        content=node.content[:500],
        summary=node.summary,
        node_type=node.node_type,
        status=node.status if isinstance(node.status, str) else node.status.value,
        tags=sorted(node.tags),
        superseded_by=node.superseded_by,
        metadata=node.metadata,
        timestamp=node.timestamp,
    )


@router.get("/graph/page", response_model=GraphPageResponse)
async def graph_page(
    project_id: str = "default",
    cursor: Optional[str] = None,
    limit: int = Query(500, ge=1, le=2000),
) -> GraphPageResponse:
    """Return one bounded page of graph nodes; follow ``next_cursor`` for more.

    Edges are those leaving the page's nodes; targets may be on a later page.
    """
    ctxflow = _resolve_ctxflow(project_id)
    graph = ctxflow.graph
    page, next_cursor = graph.page_nodes(after=cursor, limit=limit)
    edges = [
        EdgeResponse(
            source_id=edge.source_id,
            target_id=edge.target_id,
            relation_type=edge.relation_type,
            weight=edge.weight,
            metadata=edge.metadata,
            confidence=edge.confidence,
            created_by=edge.created_by,
        )
        for node in page
        for edge in graph.get_edges_from(node.id)
    ]
    return GraphPageResponse(
        nodes=[_node_response(node) for node in page],
        edges=edges,
        next_cursor=next_cursor,
        total_nodes=graph.node_count,
        revision=get_graph_revision(project_id),
    )


@router.get("/graph/data", response_model=GraphDataResponse)
async def graph_data(project_id: str = "default") -> GraphDataResponse:
    """Get full graph data for visualization."""
    ctxflow = _resolve_ctxflow(project_id)

    graph = ctxflow.graph
    all_nodes = graph.all_nodes()

    nodes = []
    edges = []

    for node in all_nodes:
        nodes.append(NodeResponse(
            id=node.id,
            content=node.content[:500],
            summary=node.summary,
            node_type=node.node_type,
            status=node.status if isinstance(node.status, str) else node.status.value,
            tags=sorted(node.tags),
            superseded_by=node.superseded_by,
            metadata=node.metadata,
            timestamp=node.timestamp,
        ))

        for edge in graph.get_edges_from(node.id):
            edges.append(EdgeResponse(
                source_id=edge.source_id,
                target_id=edge.target_id,
                relation_type=edge.relation_type,
                weight=edge.weight,
                metadata=edge.metadata,
                confidence=edge.confidence,
                created_by=edge.created_by,
            ))

    return GraphDataResponse(nodes=nodes, edges=edges)


# ---------------------------------------------------------------------------
# Research Trace
# ---------------------------------------------------------------------------

@router.post("/trace", response_model=TraceResponse)
async def research_trace(request: TraceRequest, project_id: str = "default") -> TraceResponse:
    """Build a research trace for a node."""
    ctxflow = _resolve_ctxflow(project_id)

    try:
        trace = ctxflow.research_trace(request.node_id)

        chain_steps = []
        for step in trace.supporting_chain.steps:
            chain_steps.append(TraceStepResponse(
                node_id=step.node.id,
                content=step.node.content[:500],
                summary=step.node.summary,
                node_type=step.node.node_type,
                status=step.node.status if isinstance(step.node.status, str) else step.node.status.value,
                edge_relation=step.edge.relation_type if step.edge else None,
                edge_weight=step.edge.weight if step.edge else None,
            ))

        superseded = [
            NodeResponse(
                id=n.id,
                content=n.content[:500],
                summary=n.summary,
                node_type=n.node_type,
                status=n.status if isinstance(n.status, str) else n.status.value,
                superseded_by=n.superseded_by,
            )
            for n in trace.superseded_claims
        ]

        contradictions = [
            {
                "node_id": n.id,
                "content": n.content[:500],
                "relation": e.relation_type,
                "confidence": e.metadata.get("confidence", 0.0),
                "evidence": e.metadata.get("evidence", ""),
            }
            for n, e in trace.contradicting_claims
        ]

        sources = [
            NodeResponse(
                id=n.id,
                content=n.content[:500],
                summary=n.summary,
                node_type=n.node_type,
                status=n.status if isinstance(n.status, str) else n.status.value,
                tags=sorted(n.tags),
            )
            for n in trace.source_papers
        ]

        return TraceResponse(
            answer_node_id=trace.answer_node_id,
            provenance_chain=chain_steps,
            superseded_claims=superseded,
            contradictions=contradictions,
            source_papers=sources,
        )
    except Exception as exc:
        logger.error("Trace endpoint failed: %s", exc, exc_info=True)
        raise HTTPException(500, detail=str(exc))
