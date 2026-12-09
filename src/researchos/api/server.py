"""FastAPI Application Server for ResearchOS.

Creates and configures the FastAPI application instance:
- CORS middleware
- Lifespan context initializing CtxFlow, ResearchWorkspace, Skills, Agents, Workflow
- SSE (Server-Sent Events) streaming endpoint for live 8-stage workflow events
- REST routes (chat, papers, notes, projects, runs)
- Health checks and skill registry discovery
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Dict, List, Optional, Tuple

# ── Load .env before anything reads os.environ ────────────────────────────────
try:
    from dotenv import load_dotenv as _load_dotenv
    _load_dotenv(dotenv_path=Path(__file__).parents[3] / ".env", override=False)
except ImportError:
    pass  # python-dotenv optional — set env vars manually if not installed
# ──────────────────────────────────────────────────────────────────────────────

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sse_starlette.sse import EventSourceResponse

from ctxflow import CtxFlow
from ctxflow.models import CtxFlowConfig
from researchos.agents.critic import CriticAgent
from researchos.agents.reader import ReaderAgent
from researchos.agents.retriever import RetrieverAgent
from researchos.agents.router import SkillRouter
from researchos.agents.synthesizer import SynthesizerAgent
from researchos.agents.trace import TraceAgent
from researchos.api.routes import artifacts as artifacts_routes
from researchos.api.routes import chat as chat_routes
from researchos.api.routes import claims as claims_routes
from researchos.api.routes import coordinator as coordinator_routes
from researchos.api.routes import collaboration as collaboration_routes
from researchos.api.routes import datasets as datasets_routes
from researchos.api.routes import notes as notes_routes
from researchos.api.routes import papers as papers_routes
from researchos.api.routes import projects as projects_routes
from researchos.api.routes import runs as runs_routes
from researchos.api.graph_revision import bump_graph_revision
from researchos.api.schemas import (
    HealthResponse,
    MemoryEdgeResponse,
    MemoryItemResponse,
    MemoryPageResponse,
    ModelUsageResponse,
    RunResponse,
    SkillInfoResponse,
    SkillListResponse,
)
from researchos.gateway import ModelGateway, create_model_gateway
from researchos.harness import ToolHarness
from researchos.coordinator import CoordinatorManager
from researchos.workstation import Workstation
from researchos.activity import ActivityLog
from researchos.collaboration import ResearcherCollaboration, make_assess_skill
from researchos.orchestration.research_tasks import ResearchLimits
from researchos.orchestration.turn_router import RouteDecision, decide_route
from researchos.orchestration.workflow import synthesis_capable, build_orchestrator
from researchos.claim_similarity import configure_claim_similarity
from researchos.source_text import configure_source_texts
from researchos.graph_backend import PostgresGraphBackend, graph_backend_choice
from researchos.persistence import ResearchWorkspace, new_run_id, sanitize_project_id
from researchos.pipeline import make_router, redact_secrets
from researchos.skills.graph_query import GraphQuerySkill
from researchos.skills.literature_search import LiteratureSearchSkill
from researchos.skills.paper_reader import PaperReaderSkill
from researchos.skills.registry import SkillRegistry
from researchos.skills.review_writer import ReviewWriterSkill
from researchos.skills.source_fetch import SourceFetchSkill
from researchos.skills.web_search import WebSearchSkill
from researchos.memory.context import (
    create_context_provider,
    laya_tiering_enabled,
    memory_enabled,
)
from ctxflow.laya_tiering import LayaTierAdvisor
from ctxflow.memory.paging import PagedMemoryGraph
from ctxflow.memory.store import StorageTier, storage_tier

logger = logging.getLogger(__name__)

# Workflow events forwarded under their own SSE event name (others use the stage).
_LIVE_EVENTS = frozenset({"task", "agent", "delta", "thinking", "answer_reset"})

# Bundled static workspace UI (works from a source checkout and a wheel).
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def create_app(
    ctxflow: Optional[CtxFlow] = None,
    skill_registry: Optional[SkillRegistry] = None,
    router_agent: Optional[SkillRouter] = None,
    memory_store: Any | None = None,
    enable_cors: bool = True,
    model_gateway: Optional[ModelGateway] = None,
    workspace: Optional[ResearchWorkspace] = None,
    workstation: Optional[Workstation] = None,
) -> FastAPI:
    """Create and configure the FastAPI application.

    Parameters
    ----------
    ctxflow : CtxFlow | None
        Existing CtxFlow instance. When *workspace* is also None, this is
        the single shared graph (legacy / test mode). When *workspace* is
        provided, this is ignored for project-scoped runs and only used as the
        default fallback for the old /api/chat route.
    skill_registry : SkillRegistry | None
        Existing SkillRegistry instance. If None, created and populated.
    router_agent : SkillRouter | None
        Existing SkillRouter instance. If None, composed with all agents.
    enable_cors : bool
        Whether to enable permissive CORS for web frontends.
    model_gateway : ModelGateway | None
        Injected gateway (tests/embedders). If None, the gateway is created
        from ``RESEARCHOS_MODEL_*`` only when ``RESEARCHOS_MODEL_ENABLED`` is
        truthy; otherwise no model is wired.
    workspace : ResearchWorkspace | None
        Injected workspace (tests). If None, created from env / data dir.
    workstation : Workstation | None
        Injected dataset/analysis/chart/artifact engines. If None, engines
        store under the workspace data dir, or a temporary directory removed
        at shutdown when the workspace is not persistent.
    """

    # Shared state container
    state: Dict[str, Any] = {}

    def _prepare_research_run(
        project_id: str,
        query: str,
        session_id: str,
        token_budget: Optional[int],
        memory_loop: Optional[asyncio.AbstractEventLoop],
        *,
        history: Optional[List[Dict[str, Any]]] = None,
        decision: Optional[RouteDecision] = None,
    ) -> Tuple[str, Any, Callable[..., Dict[str, Any]]]:
        """Persist a running record and return (run_id, workflow, execute(on_event, cancel_event)).

        ``token_budget`` caps the prompt; ``None`` uses the model's context
        window. ``decision`` is the per-turn route (default: research).
        """
        ws: ResearchWorkspace = state["workspace"]
        run_id = new_run_id()
        started_at = time.time()
        conversation_history = (
            history if history is not None else ws.conversation_history(project_id, session_id)
        )
        route_payload = decision.to_dict() if decision is not None else None
        previous_context_ids: List[str] = []
        try:
            last_runs = ws.list_runs(project_id=project_id, limit=1, session_id=session_id)
        except Exception:  # noqa: BLE001 — continuity is a hint, never a requirement
            logger.warning("Could not load the previous run for memory continuity")
            last_runs = []
        if last_runs:
            previous_context_ids = [
                str(item) for item in last_runs[0].get("memory_context_ids") or []
            ]
        try:
            ws.save_run(
                {
                    "run_id": run_id,
                    "project_id": project_id,
                    "session_id": session_id,
                    "query": query,
                    "status": "running",
                    "success": None,
                    "started_at": started_at,
                    "ended_at": None,
                    "answer": "",
                }
            )
        except Exception as exc:
            logger.exception("Failed to persist incoming research prompt")
            raise RuntimeError("Could not persist the conversation prompt.") from exc

        def _save_graph() -> None:
            bump_graph_revision(project_id)
            ws.save_graph(project_id)

        workflow = build_orchestrator(
            ws.get_graph(project_id),
            literature_search=state.get("literature_search"),
            paper_reader=state.get("paper_reader"),
            llm=state.get("model_gateway"),
            persist=_save_graph,
            web_search=state.get("web_search"),
            source_fetch=state.get("source_fetch"),
            limits=state.get("research_limits"),
            context_provider=state.get("context_provider"),
            memory_loop=memory_loop,
        )
        collaboration = state.get("collaboration")
        if collaboration is not None:
            try:
                workflow.researcher_context = collaboration.context_text(project_id)
            except Exception:  # noqa: BLE001 - researcher context is background, never required
                logger.warning("Could not load researcher context for %s", project_id)

        def execute(
            on_event: Optional[Callable[[Dict[str, Any]], None]],
            cancel_event: Optional[threading.Event],
        ) -> Dict[str, Any]:
            try:
                result = workflow.run(
                    query=query,
                    run_id=run_id,
                    project_id=project_id,
                    session_id=session_id,
                    conversation_history=conversation_history,
                    token_budget=max(1, int(token_budget)) if token_budget else None,
                    on_event=on_event,
                    cancel_event=cancel_event,
                    previous_context_ids=previous_context_ids,
                    route=decision.route if decision is not None else "research",
                    retrieval_query=decision.retrieval_query if decision is not None else "",
                    route_decision=route_payload,
                )
            except Exception as exc:
                logger.exception("Research workflow raised outside its failure handler")
                result = {
                    "run_id": run_id,
                    "project_id": project_id,
                    "session_id": session_id,
                    "query": query,
                    "status": "failed",
                    "success": False,
                    "answer": "",
                    "errors": [str(exc)],
                    "alerts": [],
                    "events": [],
                }
            result["session_id"] = session_id
            result["started_at"] = started_at
            result["ended_at"] = time.time()
            try:
                ws.save_run(result)
            except Exception:
                logger.exception("Failed to persist completed research run")
                result["degraded"] = True
                result["status"] = "degraded" if result.get("success") else "failed"
                result["errors"] = list(result.get("errors") or []) + [
                    "Conversation history could not be updated with the final answer."
                ]
                result["alerts"] = list(result.get("alerts") or []) + [
                    {
                        "type": "persistence",
                        "message": "The answer was generated but could not be saved to conversation history.",
                    }
                ]
            activity = state.get("activity")
            if activity is not None:
                try:
                    activity.record(project_id, "run_completed", {
                        "run_id": run_id,
                        "query": query[:300],
                        "status": result.get("status"),
                        "model_status": result.get("model_status"),
                    })
                except Exception:  # noqa: BLE001 - activity is best-effort
                    logger.warning("Could not record run activity")
            return result

        return run_id, workflow, execute

    def _research_run_skill(
        project_id: str, query: str, token_budget: Optional[int] = None, cancel_token: str = ""
    ) -> Dict[str, Any]:
        project = sanitize_project_id(project_id)
        _run_id, _workflow, execute = _prepare_research_run(
            project, query, "coordinator", token_budget, state.get("event_loop")
        )
        coordinator = state.get("coordinator")
        cancel_event = (
            coordinator.cancel_event_for(cancel_token)
            if coordinator is not None and cancel_token
            else None
        )
        result = execute(None, cancel_event)
        return {
            "run_id": result.get("run_id"),
            "status": result.get("status"),
            "success": bool(result.get("success")),
            "cited_nodes": len(result.get("cited_nodes") or []),
            "graph_nodes": result.get("graph_nodes", 0),
            "errors": [str(e)[:300] for e in (result.get("errors") or [])][:5],
        }

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal ctxflow, skill_registry, router_agent, workspace, workstation
        state["event_loop"] = asyncio.get_running_loop()

        # 1a. Resolve the ResearchWorkspace (project-scoped persistence)
        graph_backend = None
        if workspace is None:
            if graph_backend_choice() == "postgres":
                # Fail startup: silently falling back to JSON would split project graphs.
                graph_backend = PostgresGraphBackend.start()
            workspace = ResearchWorkspace(
                injected_ctxflow=ctxflow, graph_backend=graph_backend
            )
        state["workspace"] = workspace
        # Claim near-duplicate detection: embeddings in pgvector next to the
        # project graph when it lives in PostgreSQL, else in-process.
        state["claim_similarity"] = configure_claim_similarity(graph_backend)
        # Source texts for the paper reader live beside the graph, not in it.
        state["source_texts"] = configure_source_texts(
            Path(workspace.data_dir) if workspace.persist else None
        )

        # 1b. Resolve the default CtxFlow (used for legacy /api/chat)
        if ctxflow is None:
            ctxflow = workspace.get_graph("default")
        state["ctxflow"] = ctxflow
        active_memory_store = memory_store
        memory_runtime = None
        app.state.memory_status = "disabled"
        if active_memory_store is not None:
            app.state.memory_status = "injected"
        elif memory_enabled():
            # Created on this loop; the workflow reaches it via memory_loop.
            try:
                from ctxflow.memory.runtime import PostgresMemoryRuntime

                memory_runtime = await PostgresMemoryRuntime.create()
                active_memory_store = memory_runtime.store
                app.state.memory_status = "runtime"
            except Exception as exc:  # noqa: BLE001 — memory is optional; run without it
                logger.error(
                    "Durable memory enabled but runtime unavailable (%s: %s); "
                    "continuing without memory.",
                    type(exc).__name__, exc,
                )
                app.state.memory_status = f"unavailable: {type(exc).__name__}"
        if active_memory_store is not None:
            state["memory_store"] = active_memory_store
            provider = create_context_provider(active_memory_store)
            if provider is not None:
                state["context_provider"] = provider
                app.state.context_provider = provider

        # 1c. Resolve the optional model gateway — gracefully degrade when
        #     the API key is missing or the provider is misconfigured.
        from researchos.gateway.model import ModelConfigError  # local import to avoid circular
        owns_gateway = model_gateway is None
        gateway = model_gateway
        if gateway is None:
            try:
                gateway = create_model_gateway()
            except (ModelConfigError, Exception) as exc:
                logger.warning(
                    "Model gateway not available (%s: %s); running in heuristic mode.",
                    type(exc).__name__, exc,
                )
                gateway = None
        state["model_gateway"] = gateway
        llm = gateway if gateway is not None else None
        if gateway is not None:
            logger.info(
                "Model gateway enabled: provider=%s model=%s",
                gateway.config.provider,
                gateway.config.model_id,
            )

        # 2. Initialize Skills
        #    arXiv search goes through the MCP server (``uvx arxiv-mcp-server``)
        #    when available; LiteratureSearchSkill falls back to the HTTP API
        #    on any MCP failure so the demo still works offline.
        arxiv_mcp = None
        try:
            from researchos.mcp import ArxivMCPClient
            from researchos.mcp.arxiv import mcp_enabled

            if mcp_enabled():
                arxiv_mcp = ArxivMCPClient()
                logger.info("arXiv MCP client enabled (uvx arxiv-mcp-server)")
        except Exception as exc:  # noqa: BLE001 — MCP is optional
            logger.warning("arXiv MCP client unavailable: %s", exc)
            arxiv_mcp = None
        state["arxiv_mcp"] = arxiv_mcp

        lit_search = LiteratureSearchSkill(arxiv_client=arxiv_mcp)
        research_limits = ResearchLimits.from_env()
        web_search = WebSearchSkill(max_results=research_limits.results_per_provider)
        source_fetch = SourceFetchSkill(
            timeout=research_limits.fetch_timeout_s,
            max_bytes=research_limits.max_page_bytes,
        )
        paper_reader = PaperReaderSkill(llm=llm)
        graph_query = GraphQuerySkill(ctxflow)
        review_writer = ReviewWriterSkill(ctxflow, llm=llm)

        state["literature_search"] = lit_search
        state["web_search"] = web_search
        state["source_fetch"] = source_fetch
        state["research_limits"] = research_limits
        state["paper_reader"] = paper_reader
        state["graph_query"] = graph_query
        state["review_writer"] = review_writer

        # 3. Populate SkillRegistry
        if skill_registry is None:
            skill_registry = SkillRegistry()

            skill_registry.register_function(
                name="web_search",
                fn=lambda query, max_results=None: web_search.search_with_outcome(
                    query, max_results
                ).to_dict(),
                description=(
                    "Search the general web (opt-in: RESEARCHOS_WEB_SEARCH=on). "
                    "Returns an outcome summary, never page content."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "max_results": {"type": ["integer", "null"], "minimum": 1},
                    },
                    "required": ["query"],
                },
                output_schema={"type": "object"},
                tags=["search", "web"],
            )
            skill_registry.register_function(
                name="fetch_source",
                fn=lambda url: source_fetch.fetch(url).to_dict(),
                description=(
                    "Fetch one public HTTP(S) page with size, redirect, robots and "
                    "private-network limits. Returns a fetch summary."
                ),
                input_schema={
                    "type": "object",
                    "properties": {"url": {"type": "string"}},
                    "required": ["url"],
                },
                output_schema={"type": "object"},
                tags=["fetch", "web", "source"],
            )
            skill_registry.register_function(
                name="literature_search",
                fn=lit_search.search,
                description="Search academic papers on arXiv and Semantic Scholar.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "max_results": {"type": "integer", "minimum": 1},
                        "provider": {
                            "type": "string",
                            "enum": [
                                "arxiv",
                                "semantic_scholar",
                                "openalex",
                                "both",
                            ],
                        },
                    },
                    "required": ["query"],
                },
                output_schema={"type": "array"},
                tags=["search", "literature", "arxiv"],
            )
            skill_registry.register_function(
                name="paper_reader",
                fn=paper_reader.read_pdf,
                description="Extract structured sections and text from PDF documents.",
                input_schema={
                    "type": "object",
                    "properties": {"pdf_path": {"type": "string"}},
                    "required": ["pdf_path"],
                },
                output_schema={"type": "object"},
                tags=["pdf", "parsing", "reader"],
            )
            skill_registry.register_function(
                name="graph_query",
                fn=graph_query.query,
                description="Search internal CtxFlow knowledge graph with multi-signal ranking.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query_text": {"type": "string"},
                        "k": {"type": "integer", "minimum": 1},
                        "anchor": {"type": ["string", "null"]},
                        "include_superseded": {"type": "boolean"},
                        "token_budget": {"type": ["integer", "null"]},
                    },
                    "required": ["query_text"],
                },
                output_schema={"type": "array"},
                tags=["graph", "query", "memory"],
            )
            skill_registry.register_function(
                name="research_trace",
                fn=graph_query.research_trace,
                description="Trace provenance, supersession, and contradictions for a claim node.",
                input_schema={
                    "type": "object",
                    "properties": {"node_id": {"type": "string"}},
                    "required": ["node_id"],
                },
                output_schema={"type": "object"},
                tags=["trace", "provenance", "audit"],
            )
            skill_registry.register_function(
                name="review_writer",
                fn=review_writer.write_review,
                description="Synthesize structured multi-paper literature reviews.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "topic": {"type": "string"},
                        "max_sources": {"type": "integer", "minimum": 1},
                        "include_superseded": {"type": "boolean"},
                        "token_budget": {"type": "integer", "minimum": 1},
                    },
                    "required": ["topic"],
                },
                output_schema={"type": "object"},
                tags=["synthesis", "review", "writing"],
            )
        state["skill_registry"] = skill_registry

        # 3b. Workstation engines (datasets, analytics, charts, artifacts,
        #     documents/OCR, proofs) registered as allowlisted skills.
        workstation_tempdir = None
        if workstation is None:
            if workspace.persist:
                workstation_root = Path(workspace.data_dir)
            else:
                workstation_tempdir = tempfile.TemporaryDirectory(prefix="researchos-workstation-")
                workstation_root = Path(workstation_tempdir.name)
            workstation = Workstation(workstation_root)
        workstation.register_skills(
            skill_registry, graph_for=workspace.get_graph, llm=llm,
            policy_for=lambda project_id: workspace.get_meta(project_id).report_policy,
        )
        if not skill_registry.has_skill("research_run"):
            skill_registry.register_function(
                name="research_run",
                fn=_research_run_skill,
                description="Run the full research workflow for a project query and persist the run.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "project_id": {"type": "string"},
                        "query": {"type": "string"},
                        "token_budget": {"type": "integer", "minimum": 1},
                        "cancel_token": {"type": "string"},
                    },
                    "required": ["project_id", "query"],
                },
                output_schema={"type": "object"},
                tags=["research", "workflow"],
            )
        state["workstation"] = workstation
        app.state.workstation = workstation
        state["activity"] = ActivityLog(workstation.store)
        collaboration = ResearcherCollaboration(workstation.store, state["activity"])
        state["collaboration"] = collaboration
        if not skill_registry.has_skill("hypothesis_assess"):
            skill_registry.register_function(
                name="hypothesis_assess",
                fn=make_assess_skill(collaboration, workspace.get_graph, llm=llm),
                description=(
                    "Link project claims to a researcher hypothesis and propose (not set) a verdict."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "project_id": {"type": "string"},
                        "hypothesis_id": {"type": "string"},
                        "claims_seen": {"type": "integer", "minimum": 0},
                    },
                    "required": ["project_id", "hypothesis_id"],
                },
                output_schema={"type": "object"},
                tags=["research", "hypothesis"],
            )

        tool_harness = ToolHarness(skill_registry)
        state["tool_harness"] = tool_harness
        coordinator = CoordinatorManager(state)
        state["coordinator"] = coordinator
        app.state.coordinator = coordinator

        # 4. Initialize Multi-Agent Pipeline (legacy /api/chat path)
        if router_agent is None:
            retriever = RetrieverAgent(
                ctxflow=ctxflow, literature_search=lit_search, llm=llm
            )
            reader = ReaderAgent(
                ctxflow=ctxflow, paper_reader=paper_reader, llm=llm, project_id="default"
            )
            synthesizer = SynthesizerAgent(ctxflow=ctxflow, llm=llm)
            critic = CriticAgent(ctxflow=ctxflow, llm=llm)
            tracer = TraceAgent(ctxflow=ctxflow, llm=llm)

            router_agent = SkillRouter(
                agents={
                    "retriever": retriever,
                    "reader": reader,
                    "synthesizer": synthesizer,
                    "critic": critic,
                    "graph_query": tracer,
                },
                llm=llm,
            )
        state["router"] = router_agent

        # Expose the wired objects on app.state for tests and embedders.
        app.state.ctxflow = ctxflow
        app.state.skill_registry = skill_registry
        app.state.tool_harness = tool_harness
        app.state.router = router_agent
        app.state.model_gateway = gateway
        app.state.workspace = workspace

        # 5. Inject dependencies into routes
        chat_routes.set_app_state(state)
        papers_routes.set_app_state(state)
        notes_routes.set_app_state(state)
        projects_routes.set_app_state(state)
        runs_routes.set_app_state(state)
        datasets_routes.set_app_state(state)
        artifacts_routes.set_app_state(state)
        claims_routes.set_app_state(state)
        coordinator_routes.set_app_state(state)
        collaboration_routes.set_app_state(state)

        yield

        # Teardown
        coordinator.shutdown()
        if workstation_tempdir is not None:
            workstation_tempdir.cleanup()
        try:
            lit_search.close()
        except Exception:
            pass
        try:
            if state.get("arxiv_mcp") is not None:
                state["arxiv_mcp"].close()
        except Exception:
            pass
        if owns_gateway and gateway is not None:
            gateway.close()
        if memory_runtime is not None:
            try:
                await memory_runtime.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Memory runtime close failed: %s", exc)
        if graph_backend is not None:
            try:
                graph_backend.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Graph backend close failed: %s", exc)

    app = FastAPI(
        title="ResearchOS API",
        description="Autonomous Multi-Agent Scientific Research Operating System powered by CtxFlow",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.state.context_provider = None

    if enable_cors:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # Mount Route Modules
    app.include_router(chat_routes.router)
    app.include_router(papers_routes.router)
    app.include_router(notes_routes.router)
    app.include_router(projects_routes.router)
    app.include_router(runs_routes.router)
    app.include_router(datasets_routes.router)
    app.include_router(artifacts_routes.router)
    app.include_router(claims_routes.router)
    app.include_router(coordinator_routes.router)
    app.include_router(collaboration_routes.router)

    # Root & Health Endpoints
    @app.get("/health", response_model=HealthResponse, tags=["system"])
    async def health() -> HealthResponse:
        c = state.get("ctxflow")
        ws: Optional[ResearchWorkspace] = state.get("workspace")
        gw: Optional[ModelGateway] = state.get("model_gateway")
        nodes = c.graph.node_count if c else 0
        edges = c.graph.edge_count if c else 0
        return HealthResponse(
            status="ok",
            version="0.2.0",
            graph_nodes=nodes,
            graph_edges=edges,
            persistence=ws.backend if ws else "memory",
            model_enabled=gw is not None,
            model_provider=gw.config.provider if gw else None,
            model_id=gw.config.model_id if gw else None,
        )

    @app.get("/api/memory/page", response_model=MemoryPageResponse, tags=["memory"])
    async def memory_page(
        project_id: str = "default",
        cursor: Optional[str] = None,
        limit: int = Query(100, ge=1, le=500),
        tier: Optional[str] = Query(None, pattern="^(hot|warm|cold)$"),
        advise: bool = False,
    ) -> MemoryPageResponse:
        """One bounded page of durable project memory and its outgoing edges.

        ``advise=true`` adds Laya tier proposals (requires ``LAYA_TIERING``).
        """
        store = state.get("memory_store")
        if store is None or not hasattr(store, "list_page"):
            raise HTTPException(status_code=503, detail="Durable memory is not enabled.")
        advisor = None
        if advise:
            if not laya_tiering_enabled():
                raise HTTPException(status_code=400, detail="Laya tiering is disabled (LAYA_TIERING).")
            advisor = state.get("tier_advisor")
            if advisor is None:
                advisor = state["tier_advisor"] = LayaTierAdvisor()
        graphs: Dict[str, PagedMemoryGraph] = state.setdefault("paged_graphs", {})
        graph = graphs.setdefault(project_id, PagedMemoryGraph(store, project_id))
        page = await graph.page(
            cursor, tier=StorageTier(tier) if tier else None, limit=limit
        )
        proposals = (
            {p.memory_id: p for p in advisor.propose(page.memories)} if advisor else {}
        )
        return MemoryPageResponse(
            memories=[
                MemoryItemResponse(
                    id=item.id,
                    text=item.text[:500],
                    memory_type=item.memory_type.value,
                    tier=item.tier.value,
                    storage_tier=storage_tier(item).value,
                    validity=item.validity.value,
                    importance=item.importance,
                    access_count=item.access_count,
                    created_at=item.created_at.isoformat(),
                    proposed_tier=(
                        proposals[item.id].proposed_tier.value if item.id in proposals else None
                    ),
                    tier_reason=proposals[item.id].reason if item.id in proposals else None,
                    tier_router=proposals[item.id].router if item.id in proposals else None,
                )
                for item in page.memories
            ],
            edges=[
                MemoryEdgeResponse(
                    src=edge.src,
                    dst=edge.dst,
                    relation=edge.relation.value,
                    weight=edge.weight,
                    confidence=edge.confidence,
                    created_by=edge.created_by,
                )
                for edge in page.edges
            ],
            next_cursor=page.next_cursor,
        )

    @app.get("/api/skills", response_model=SkillListResponse, tags=["skills"])
    async def list_skills() -> SkillListResponse:
        reg: Optional[SkillRegistry] = state.get("skill_registry")
        if not reg:
            return SkillListResponse(skills=[])
        schemas = reg.list_skills()
        return SkillListResponse(
            skills=[
                SkillInfoResponse(
                    name=s.name,
                    description=s.description,
                    version=s.version,
                    tags=s.tags,
                    input_schema=s.input_schema,
                    output_schema=s.output_schema,
                )
                for s in schemas
            ]
        )

    @app.get(
        "/api/model/usage",
        response_model=ModelUsageResponse,
        tags=["system"],
    )
    async def model_usage() -> ModelUsageResponse:
        """Cumulative model token/latency accounting for this process."""
        gateway: Optional[ModelGateway] = state.get("model_gateway")
        if gateway is None:
            return ModelUsageResponse(enabled=False)
        return ModelUsageResponse(
            enabled=True,
            provider=gateway.config.provider,
            model=gateway.config.model_id,
            usage=gateway.usage(),
            by_model=gateway.usage_by_model(),
        )

    # ---------------------------------------------------------------------------
    # Legacy SSE stream (old SkillRouter path — kept for backward compatibility)
    # ---------------------------------------------------------------------------

    @app.get("/api/stream", tags=["stream"])
    async def stream_query(
        query: str,
        request: Request,
        token_budget: Optional[int] = Query(None, ge=1),
        project_id: str = "default",
        session_id: str = Query(
            "default",
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9._-]+$",
        ),
    ):
        """SSE streaming endpoint for one chat turn.

        The turn is routed first (see ``researchos.orchestration.turn_router``):
        clarifying questions and project-coordination turns are answered
        directly; conversation, research and deep-research turns run the
        workflow on the LangGraph orchestrator by default (unless
        ``RESEARCHOS_ORCHESTRATOR=sequential`` or LangGraph is unavailable).

        Events: ``start``; ``route`` (the routing decision); one event per
        workflow stage (data: {run_id, stage, status, message, ts, data});
        ``task`` (research subtask progress); ``agent`` (subagent progress);
        ``answer_reset``/``delta`` (streamed answer text) and ``thinking``
        (streamed reasoning summary, when the provider sends one); and finally
        ``done`` with the full run record. ``token_budget`` optionally caps the
        prompt; by default the model's context window sizes it.
        """
        ws: Optional[ResearchWorkspace] = state.get("workspace")
        if not ws:
            raise HTTPException(503, detail="Workspace not initialized")
        try:
            project_id = sanitize_project_id(project_id)
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc

        history = await asyncio.to_thread(ws.conversation_history, project_id, session_id)
        gateway = state.get("model_gateway")
        decision = await asyncio.to_thread(
            decide_route,
            query,
            history,
            llm=gateway if synthesis_capable(gateway) else None,
        )
        if decision.route in ("clarify", "coordinate"):
            return EventSourceResponse(
                _direct_turn(project_id, session_id, query, decision)
            )

        # Thread-safe event queue: workflow runs in a thread; SSE reads here
        event_queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        try:
            run_id, workflow, execute = _prepare_research_run(
                project_id, query, session_id, token_budget, loop,
                history=history, decision=decision,
            )
        except RuntimeError as exc:
            raise HTTPException(500, detail=str(exc)) from exc

        def on_event(ev: Dict[str, Any]) -> None:
            loop.call_soon_threadsafe(event_queue.put_nowait, ev)

        cancel_event = threading.Event()
        result_holder: Dict[str, Any] = {}

        def _run_workflow() -> None:
            result_holder["result"] = execute(on_event, cancel_event)
            loop.call_soon_threadsafe(event_queue.put_nowait, None)  # sentinel

        async def event_generator() -> AsyncGenerator[Dict[str, Any], None]:
            # Start the workflow in a background thread
            thread = threading.Thread(target=_run_workflow, daemon=True)
            thread.start()
            last_seq = 0

            yield {
                "event": "start",
                "data": json.dumps({
                    "run_id": run_id,
                    "seq": 0,
                    "query": query,
                    "project_id": project_id,
                    "session_id": session_id,
                    "engine": getattr(workflow, "engine", "sequential"),
                    "route": decision.to_dict(),
                    "message": decision.label,
                }),
            }

            try:
                while True:
                    # Check for client disconnect
                    if await request.is_disconnected():
                        cancel_event.set()
                        break

                    try:
                        ev = await asyncio.wait_for(event_queue.get(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue

                    if ev is None:  # sentinel — workflow finished
                        break

                    last_seq = max(last_seq, int(ev.get("seq") or 0))
                    kind = ev.get("event")
                    yield {
                        "event": kind if kind in _LIVE_EVENTS else ev.get("stage", "stage"),
                        "data": json.dumps(redact_secrets(ev)),
                    }
            finally:
                cancel_event.set()

            # Emit final done event
            result = result_holder.get("result") or {}

            yield {
                "event": "done",
                "data": json.dumps(redact_secrets({
                    "run_id": run_id,
                    "project_id": project_id,
                    "seq": max(
                        [last_seq]
                        + [int(e.get("seq") or 0) for e in result.get("events") or []]
                    ) + 1,
                    "session_id": session_id,
                    "status": result.get("status", "unknown"),
                    "success": result.get("success", False),
                    "engine": result.get("engine", getattr(workflow, "engine", "sequential")),
                    "answer": result.get("answer", ""),
                    "verdict": result.get("verdict", ""),
                    "cited_nodes": result.get("cited_nodes", []),
                    "alerts": result.get("alerts", []),
                    "context_usage": result.get("context_usage", {}),
                    "external_search": result.get("external_search"),
                    "degraded": result.get("degraded", False),
                    "errors": result.get("errors", []),
                    "graph_nodes": result.get("graph_nodes", 0),
                    "graph_edges": result.get("graph_edges", 0),
                    "structured": result.get("structured", {}),
                    "research_plan": result.get("research_plan", {}),
                    "tasks": result.get("tasks", []),
                    "sources": result.get("sources", []),
                    "citations": result.get("citations", []),
                    "memory_selector": result.get("memory_selector", ""),
                    "memory_context_ids": result.get("memory_context_ids", []),
                    "memory_context": result.get("memory_context", []),
                    "model_status": result.get("model_status", "skipped"),
                    "route": result.get("route", decision.route),
                    "route_decision": result.get("route_decision") or decision.to_dict(),
                    "context_budget": result.get("context_budget", {}),
                    "subagent_findings": result.get("subagent_findings", []),
                    "thinking": result.get("thinking", ""),
                })),
            }

        return EventSourceResponse(event_generator())

    def _capture_researcher_input(project_id: str, capture: Dict[str, str]) -> str:
        """Save researcher input typed in chat and steer any live coordinator session."""
        collaboration = state.get("collaboration")
        if collaboration is None:
            return "Researcher input cannot be saved in this deployment."
        kind_type, kind, text = capture["type"], capture.get("kind") or "", capture["text"]
        try:
            if kind_type == "hypothesis":
                saved = collaboration.create_hypothesis(project_id, statement=text)
                entry = {"type": "hypothesis", "hypothesis_id": saved["hypothesis_id"], "text": text[:300]}
                reply = (f"Saved your hypothesis (`{saved['hypothesis_id']}`). The coordinator will look "
                         "for supporting **and** challenging evidence, link what it finds, and propose a "
                         "verdict for you to confirm in the **Hypotheses** view.")
            elif kind_type == "guidance":
                saved = collaboration.add_guidance(project_id, kind=kind, text=text)
                entry = {"type": "guidance", "guidance_id": saved["guidance_id"], "kind": kind, "text": text}
                effect = {"focus": "added to research queries",
                          "exclude": "passed to synthesis as something to de-emphasise",
                          "instruction": "passed to synthesis and shown to the coordinator"}[kind]
                reply = f"Saved your {kind} guidance; it is {effect} from now on."
            else:
                from researchos.api.routes.notes import create_researcher_note

                node = create_researcher_note(project_id, text, kind=kind or "note")
                entry = {"type": "note", "node_id": node.id, "kind": kind, "text": text[:300]}
                reply = (f"Saved your {kind.replace('_', ' ')} as researcher-provided information "
                         f"(`{node.id}`). Answers can draw on it and will label it as yours.")
        except ValueError as exc:
            return f"I could not save that: {exc}"
        manager: Optional[CoordinatorManager] = state.get("coordinator")
        if manager is not None:
            live = next((s for s in manager.list(project_id, limit=1)
                         if s.get("status") in ("running", "awaiting_researcher")), None)
            if live is not None:
                try:
                    manager.add_input(project_id, live["session_id"], entry)
                    reply += f" The live coordinator session (`{live['session_id']}`) will use it on its next step."
                except Exception:  # noqa: BLE001 - the input itself is saved
                    pass
        return reply

    def _coordinator_answer(project_id: str, decision: RouteDecision) -> str:
        """Plain-language answer for a project-coordination turn."""
        if decision.action == "capture" and decision.capture:
            return _capture_researcher_input(project_id, decision.capture)
        manager: Optional[CoordinatorManager] = state.get("coordinator")
        if manager is None:
            return "The project coordinator is not available in this deployment."
        if decision.action == "start":
            try:
                session = manager.start(project_id)
            except Exception as exc:  # noqa: BLE001 - explained to the user
                return f"I could not start a coordinator session: {exc}"
            budgets = session.get("budgets") or {}
            return (
                f"Started a coordinator session (`{session.get('session_id')}`) that works with you. "
                f"It will take up to {budgets.get('max_steps', '?')} steps within "
                f"{budgets.get('max_minutes', '?')} minutes, pausing for your approval at the "
                "project's checkpoints (by default before research runs and reports) and whenever "
                "a step needs your decision. You can add hypotheses, guidance or notes while it "
                "runs. Follow it in the **Coordinator** view."
            )
        try:
            preview = manager.preview(project_id)
        except Exception as exc:  # noqa: BLE001 - explained to the user
            return f"I could not assess the project state: {exc}"
        nxt = preview.get("next") or {}
        snapshot = preview.get("snapshot") or {}
        counts = snapshot.get("counts") or {}
        lines = [
            f"**Recommended next step:** {nxt.get('action', 'none')}",
            "",
            str(nxt.get("rationale") or ""),
            "",
            "**Where the project stands:** "
            + ", ".join(f"{counts.get(key, 0)} {key}" for key in ("sources", "claims", "datasets", "analyses", "artifacts")),
        ]
        others = [c for c in preview.get("candidates") or [] if c.get("key") != nxt.get("key")][:4]
        if others:
            lines += ["", "**Other options:**"] + [f"- {c.get('action')}: {c.get('rationale')}" for c in others]
        if nxt.get("kind") == "human":
            lines += ["", "This step needs your input before anything can run automatically."]
        else:
            lines += [
                "",
                "Say **“run the coordinator”** and I'll carry out these steps within budgets, "
                "or ask me a research question to work on something specific.",
            ]
        return "\n".join(lines).strip()

    async def _direct_turn(
        project_id: str, session_id: str, query: str, decision: RouteDecision
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Answer a clarify/coordinate turn without running the research workflow."""
        ws: ResearchWorkspace = state["workspace"]
        run_id = new_run_id()
        started_at = time.time()
        yield {
            "event": "start",
            "data": json.dumps({
                "run_id": run_id,
                "seq": 0,
                "query": query,
                "project_id": project_id,
                "session_id": session_id,
                "engine": "direct",
                "route": decision.to_dict(),
                "message": decision.label,
            }),
        }
        if decision.route == "coordinate":
            answer = await asyncio.to_thread(_coordinator_answer, project_id, decision)
        else:
            answer = decision.message or "Could you say a little more about what you need?"
        yield {
            "event": "delta",
            "data": json.dumps({
                "event": "delta",
                "run_id": run_id,
                "seq": 1,
                "project_id": project_id,
                "stage": "synthesize",
                "status": "streaming",
                "text": answer,
            }),
        }
        record = {
            "run_id": run_id,
            "project_id": project_id,
            "session_id": session_id,
            "query": query,
            "status": "completed",
            "success": True,
            "engine": "direct",
            "route": decision.route,
            "route_decision": decision.to_dict(),
            "answer": answer,
            "verdict": "CONVERSATIONAL",
            "cited_nodes": [],
            "alerts": [],
            "model_status": "skipped",
            "started_at": started_at,
            "ended_at": time.time(),
            "events": [],
        }
        try:
            await asyncio.to_thread(ws.save_run, record)
        except Exception:  # noqa: BLE001 - the answer is still useful
            logger.exception("Failed to persist a direct chat turn")
        yield {
            "event": "done",
            "data": json.dumps({**{k: v for k, v in record.items() if k != "events"}, "seq": 2}),
        }

    # Workspace UI: mounted last so /api, /docs and /openapi.json win.
    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="workspace")
    else:  # pragma: no cover - only if a wheel was built without package data
        logger.warning("Workspace UI assets not found at %s", WEB_DIR)

    return app
