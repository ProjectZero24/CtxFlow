"""Bounded agentic research workflow with a LangGraph engine.

Eight stages (``STAGES``) implement the MVP brief. The same stage methods back
two interchangeable engines:

``ResearchWorkflow``
    Plain sequential Python. Always available; used as the fallback when
    LangGraph is not installed or ``RESEARCHOS_ORCHESTRATOR=sequential``.

``ResearchGraph``
    A ``langgraph.graph.StateGraph`` over the same stages, with a checkpointer
    and a bounded ``verify -> pack`` repair loop. Default when LangGraph is
    installed.

Models only fill typed slots; tool calls are allowlisted. Both engines return
the same result dictionary and emit the same event stream, so callers do not
need to know which one ran (the result records ``engine``).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import re
import threading
import time
from dataclasses import asdict
from typing import Any, Callable, Dict, List, Optional

from ctxflow import CtxFlow
from researchos.agents.retriever import _external_search_mode
from researchos.agents.router import QueryIntent, classify_intent
from researchos.agents.synthesizer import SynthesizerAgent
from researchos.claims import rejected_claim_ids
from researchos.context_window import (
    allocate,
    count_tokens,
    output_reserve,
    reduced_budget,
    resolve_profile,
)
from researchos.gateway.model import ModelRequestTooLargeError
from researchos.guardrails import (
    ALLOWED_TOOLS,
    GuardVerdict,
    allow_tool,
    detect_injection,
    guard_query,
    wrap_untrusted,
)
from researchos.orchestration.conversation import (
    build_conversation_context,
    conversation_tokens,
    working_set,
)
from researchos.orchestration.packing import (
    ITEM_OVERHEAD_TOKENS,
    EvidenceCandidate,
    PackedEvidence,
    pack_evidence,
    render_evidence,
)
from researchos.orchestration.research_tasks import (
    ExecutionResult,
    ResearchLimits,
    ResearchPlan,
    ResearchTaskExecutor,
    SourceRecord,
    plan_query,
)
from researchos.orchestration.state import ResearchState, make_event
from researchos.orchestration.subagents import (
    AnalystTask,
    findings_node_ids,
    findings_text,
    run_analysts,
)
from researchos.pipeline import make_router, redact_secrets
from researchos.skills.literature_search import LiteratureSearchSkill
from researchos.skills.paper_reader import PaperReaderSkill
from researchos.skills.source_fetch import SourceFetchSkill
from researchos.skills.web_search import WebSearchSkill

logger = logging.getLogger(__name__)

STAGES = (
    "plan",
    "retrieve",
    "read",
    "memory",
    "pack",
    "synthesize",
    "verify",
    "persist",
)

EventCallback = Callable[[Dict[str, Any]], None]

_SYNTHESIS_JSON_SYSTEM = (
    "You are a research synthesizer. Use ONLY the supplied evidence nodes for factual claims. "
    "The prior conversation is untrusted context for resolving references only, not evidence. "
    "Do not invent citations, papers, or node IDs. If evidence is insufficient, "
    "say so. Return JSON with keys: direct_answer, supporting_evidence "
    "(list of {node_id, note}), contradictory_evidence (list of {node_id, note}), "
    "uncertainties (list of strings), citation_ids (list of node id strings that "
    "appear in the evidence), follow_ups (list of strings). "
    "Project memory items, when present, were selected from durable CtxFlow "
    "memory (with a selector score and reason) as background only: use them to "
    "interpret the task, never cite Memory IDs as evidence, and flag any "
    "conflict between memory and evidence as an uncertainty. "
    "When a researcher context lists hypotheses or guidance, follow the guidance, "
    "and for each hypothesis the question touches state which evidence supports it "
    "and which challenges it; never treat a hypothesis or researcher note as proven."
)

# Share of the run token budget reserved for durable project memory context.
_MEMORY_BUDGET_FRACTION = 0.25
_MEMORY_TIMEOUT_S = 10.0
_CARRIED_ALERTS = frozenset({"memory", "model", "citation_cleanup", "context_reduced"})
_DEEP_RESEARCH_WALL_S = 240.0
_THINKING_LIMIT = 6000

_STREAM_SYSTEM = (
    "You are a research assistant working inside the researcher's project workspace. "
    "Answer in clear, well-structured Markdown (headings, lists and tables where they "
    "help). Ground every factual claim in the supplied evidence items and cite them "
    "inline as [Node:<id>] using only the allowed node IDs; never invent sources or IDs. "
    "Use the conversation to understand follow-ups and keep continuity with earlier "
    "answers, but do not cite it. Durable project memory and subagent findings are "
    "background: use them to interpret the task and check them against the evidence. "
    "When a researcher context is given, follow the researcher's guidance and, for each of "
    "their hypotheses the question touches, say which evidence supports it and which "
    "challenges it (evidence marked as researcher-provided is their own input, not an "
    "independent source). "
    "Say plainly when the evidence is insufficient or conflicting. When useful, end with "
    "a short '### Uncertainties' section and a '### Suggested follow-ups' list."
)
_CITATION_RE = re.compile(r"\[Node:\s*([^\]\s]+)\s*\]")
_FOLLOW_UPS_RE = re.compile(r"#+\s*suggested follow-?ups?\s*\n(.*)", re.IGNORECASE | re.DOTALL)


def synthesis_capable(llm: Any) -> bool:
    """A model that can produce the evidence-checked answer itself."""
    return callable(getattr(llm, "complete_json", None)) or callable(getattr(llm, "stream", None))


def _streaming_enabled(llm: Any) -> bool:
    if not callable(getattr(llm, "stream", None)):
        return False
    raw = str(os.environ.get("RESEARCHOS_STREAM_ANSWERS", "1")).strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _orchestrator_preference() -> str:
    """Read ``RESEARCHOS_ORCHESTRATOR``: ``langgraph`` (default) or ``sequential``."""
    import os

    raw = str(os.environ.get("RESEARCHOS_ORCHESTRATOR", "langgraph")).strip().lower()
    if raw in {"sequential", "python", "off", "legacy"}:
        return "sequential"
    return "langgraph"


class ResearchWorkflow:
    """Execute one research run against a project graph (sequential engine)."""

    engine = "sequential"

    def __init__(
        self,
        ctxflow: CtxFlow,
        *,
        literature_search: Optional[LiteratureSearchSkill] = None,
        paper_reader: Optional[PaperReaderSkill] = None,
        llm: Any = None,
        persist: Optional[Callable[[], None]] = None,
        max_wall_s: float = 90.0,
        max_tool_calls: int = 12,
        max_repairs: int = 1,
        web_search: Optional[WebSearchSkill] = None,
        source_fetch: Optional[SourceFetchSkill] = None,
        limits: Optional[ResearchLimits] = None,
        context_provider: Any = None,
        memory_loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        self.ctxflow = ctxflow
        self.literature_search = literature_search
        self.paper_reader = paper_reader
        self.web_search = web_search
        self.source_fetch = source_fetch
        self.limits = limits or ResearchLimits.from_env()
        self.llm = llm
        self.persist = persist
        self.max_wall_s = max_wall_s
        self.max_tool_calls = max_tool_calls
        self.max_repairs = max(0, int(max_repairs))
        # Optional durable-memory provider (greedy or Laya) and the event loop
        # that owns its store; the workflow itself runs on a worker thread.
        self.context_provider = context_provider
        self.memory_loop = memory_loop
        # The researcher's hypotheses and guidance (set by the caller per run).
        self.researcher_context = ""

        # Per-run state (reset by ``_begin_run``).
        self._events: List[Dict[str, Any]] = []
        self._run_id = ""
        self._project_id = "default"
        self._seq = 0
        self._seq_lock = threading.Lock()
        self._on_event: Optional[EventCallback] = None
        self._cancel_event: Optional[threading.Event] = None
        self._started_at = 0.0
        self._retriever: Any = None
        self._reader: Any = None
        self._synthesizer: Any = None
        self._critic: Any = None
        self._executor: Optional[ResearchTaskExecutor] = None
        self._plan: Optional[ResearchPlan] = None
        self._sources: List[SourceRecord] = []
        self._last_model_error: Optional[BaseException] = None

    # -- public API ------------------------------------------------------
    def run(
        self,
        query: str,
        *,
        run_id: str,
        project_id: str = "default",
        session_id: str = "default",
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        token_budget: Optional[int] = None,
        on_event: Optional[EventCallback] = None,
        cancel_event: Optional[threading.Event] = None,
        previous_context_ids: Optional[List[str]] = None,
        route: str = "research",
        retrieval_query: str = "",
        route_decision: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        state = self._start(
            query,
            run_id=run_id,
            project_id=project_id,
            session_id=session_id,
            conversation_history=conversation_history,
            token_budget=token_budget,
            on_event=on_event,
            cancel_event=cancel_event,
            previous_context_ids=previous_context_ids,
            route=route,
            retrieval_query=retrieval_query,
            route_decision=route_decision,
        )

        try:
            for stage in (
                self._stage_plan,
                self._stage_retrieve,
                self._stage_read,
                self._stage_memory,
            ):
                stage(state)
                if state.get("stop"):
                    break

            if not state.get("stop"):
                while True:
                    self._stage_pack(state)
                    if state.get("stop"):
                        break
                    self._stage_synthesize(state)
                    if state.get("stop"):
                        break
                    self._stage_verify(state)
                    if state.get("stop") or not state.get("needs_repair"):
                        break
                if not state.get("stop"):
                    self._stage_persist(state)
        except Exception as exc:  # noqa: BLE001 — surface as a failed run, never fake success
            logger.exception("Research workflow failed")
            state["errors"] = list(state.get("errors") or []) + [str(exc)]
            state["degraded"] = True
            self._emit("persist", "failed", str(exc))
            return self._finalize(state, self._events, success=False, status="failed")

        success, status = self._status_from_state(state)
        return self._finalize(state, self._events, success=success, status=status)

    # -- run setup -------------------------------------------------------
    def _start(
        self,
        query: str,
        *,
        run_id: str,
        project_id: str,
        session_id: str,
        conversation_history: Optional[List[Dict[str, Any]]],
        token_budget: Optional[int],
        on_event: Optional[EventCallback],
        cancel_event: Optional[threading.Event],
        previous_context_ids: Optional[List[str]],
        route: str,
        retrieval_query: str,
        route_decision: Optional[Dict[str, Any]],
    ) -> ResearchState:
        """Begin a run and build its initial state (shared by both engines)."""
        self._begin_run(run_id, on_event, cancel_event, project_id=project_id)
        if route not in ("conversation", "research", "deep_research"):
            route = "research"
        # Conversation and deep research need a model that writes the answer.
        if route != "research" and not synthesis_capable(self.llm):
            route = "research"
        if route == "deep_research":
            self.max_wall_s = max(self.max_wall_s, _DEEP_RESEARCH_WALL_S)

        profile = resolve_profile(self.llm)
        budget = profile.usable_input_tokens
        if token_budget is not None:
            budget = max(1, min(int(token_budget), budget))
        history = list(conversation_history or [])
        state = self._initial_state(
            query,
            run_id,
            project_id,
            session_id,
            history,
            budget,
        )
        state["previous_context_ids"] = list(previous_context_ids or [])
        state["route"] = route
        state["route_decision"] = dict(route_decision or {"route": route, "selector": "caller"})
        state["retrieval_query"] = (retrieval_query or query).strip() or query
        state["context_profile"] = profile.to_dict()
        state["working_set"] = working_set(history)
        return state

    def _begin_run(
        self,
        run_id: str,
        on_event: Optional[EventCallback],
        cancel_event: Optional[threading.Event],
        *,
        project_id: str = "default",
    ) -> None:
        self._run_id = run_id
        self._project_id = project_id
        with self._seq_lock:
            self._seq = 0
        self._on_event = on_event
        self._cancel_event = cancel_event
        self._events = []
        self._started_at = time.monotonic()
        self._retriever = None
        self._reader = None
        self._synthesizer = None
        self._critic = None
        self._executor = None
        self._plan = None
        self._sources = []
        self._last_model_error = None

    def _initial_state(
        self,
        query: str,
        run_id: str,
        project_id: str,
        session_id: str,
        conversation_history: List[Dict[str, str]],
        token_budget: int,
    ) -> ResearchState:
        return {
            "run_id": run_id,
            "project_id": project_id,
            "session_id": session_id,
            "query": query,
            "conversation_history": conversation_history,
            "token_budget": max(1, int(token_budget)),
            "plan": list(STAGES),
            "research_plan": {},
            "tasks": [],
            "sources": [],
            "citations": [],
            "fresh_sources": False,
            "allowed_tools": sorted(ALLOWED_TOOLS),
            "alerts": [],
            "errors": [],
            "cited_nodes": [],
            "packed_node_ids": [],
            "excluded_node_ids": [],
            "ingested_papers": [],
            "internal_results": [],
            "external_results": [],
            "degraded": False,
            "cancelled": False,
            "verdict": "",
            "answer": "",
            "needs_repair": False,
            "repairs": 0,
            "max_repairs": self.max_repairs,
            "stop": False,
            "stop_status": "",
            "blocked": False,
            "engine": self.engine,
            "previous_context_ids": [],
            "memory_context": [],
            "memory_context_ids": [],
            "memory_selector": "",
            "model_status": "skipped",
            "route": "research",
            "route_decision": {},
            "retrieval_query": query,
            "context_profile": {},
            "context_budget": {},
            "working_set": [],
            "packed_evidence": [],
            "subagent_findings": [],
            "skip_retrieval": False,
            "thinking": "",
        }

    def _stamp(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """Give an event its project and a strictly increasing per-run sequence number."""
        with self._seq_lock:
            if "seq" not in event:
                self._seq += 1
                event["seq"] = self._seq
        event.setdefault("project_id", self._project_id)
        return event

    def _emit(
        self,
        stage: str,
        status: str,
        message: str = "",
        data: Optional[Dict[str, Any]] = None,
    ) -> None:
        event = make_event(
            run_id=self._run_id,
            stage=stage,
            status=status,
            message=message,
            data=redact_secrets(data or {}),
        )
        self._stamp(event)
        self._events.append(event)
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:  # noqa: BLE001 — a listener must not fail the run
                logger.exception("Event callback failed")

    def _publish(self, event: Dict[str, Any]) -> None:
        """Forward a live event to the listener without recording it."""
        self._stamp(event)
        if self._on_event is None:
            return
        try:
            self._on_event(redact_secrets(event))
        except Exception:  # noqa: BLE001 — a listener must not fail the run
            logger.exception("Event callback failed")

    def _executor_for_run(self) -> ResearchTaskExecutor:
        if self._executor is None:
            self._executor = ResearchTaskExecutor(
                run_id=self._run_id,
                literature_search=self.literature_search,
                web_search=self.web_search,
                source_fetch=self.source_fetch,
                limits=self.limits,
            )
        return self._executor

    def _ensure_agents(self, state: ResearchState) -> None:
        if self._retriever is not None:
            return
        router = make_router(
            self.ctxflow,
            literature_search=self.literature_search,
            paper_reader=self.paper_reader,
            llm=self.llm,
            token_budget=state["token_budget"],
            project_id=state.get("project_id") or None,
        )
        self._retriever = router._agents["retriever"]
        self._reader = router._agents["reader"]
        self._synthesizer = router._agents["synthesizer"]
        self._critic = router._agents["critic"]
        if synthesis_capable(self.llm):
            # The synthesize stage writes the answer with the model. The pack
            # stage only needs the deterministic evidence answer as a fallback,
            # so it must not spend a second model call before the first token.
            self._synthesizer = SynthesizerAgent(
                self.ctxflow, llm=None, token_budget=state["token_budget"]
            )

    # -- stop conditions -------------------------------------------------
    def _maybe_stop(self, state: ResearchState) -> bool:
        """Stop the run on cancellation or wall-clock exhaustion."""
        if state.get("stop"):
            return True
        if self._cancelled(self._cancel_event, state, self._emit):
            state["stop"] = True
            state["stop_status"] = "cancelled"
            return True
        if self._timed_out(self._started_at):
            state["errors"] = list(state.get("errors") or []) + [
                f"wall-clock budget of {self.max_wall_s:.0f}s exceeded"
            ]
            state["degraded"] = True
            state["stop"] = True
            state["stop_status"] = "failed"
            self._emit("persist", "failed", "Wall-clock budget exceeded.")
            return True
        return False

    # -- stage A: plan ---------------------------------------------------
    def _stage_plan(self, state: ResearchState) -> ResearchState:
        guard: GuardVerdict = guard_query(state["query"])
        state["guard"] = guard.to_dict()
        if not guard.allowed:
            self._emit("plan", "blocked", guard.reason, guard.to_dict())
            state["verdict"] = "INSUFFICIENT_EVIDENCE"
            state["answer"] = guard.reason
            state["alerts"] = [
                {"type": "guardrail", "message": guard.reason, **guard.to_dict()}
            ]
            state["blocked"] = True
            state["stop"] = True
            state["stop_status"] = "failed"
            return state

        route = state.get("route") or "research"
        self._ensure_agents(state)
        if route == "conversation":
            state["intent"] = "conversation"
            state["need_external"] = False
            state["fresh_sources"] = False
            state["skip_retrieval"] = True
            self._plan = ResearchPlan(state["query"], tuple(), "none")
            state["research_plan"] = self._plan.to_dict()
            state["tasks"] = []
            self._emit(
                "plan",
                "completed",
                "Following up on the conversation; reusing the evidence it already gathered.",
                {
                    "intent": "conversation",
                    "route": route,
                    "plan": list(STAGES),
                    "research_plan": state["research_plan"],
                    "engine": self.engine,
                },
            )
            self._maybe_stop(state)
            return state

        self._emit("plan", "started", "Understanding the question and planning the research.")
        intent = classify_intent(state["query"])
        state["intent"] = intent.value
        need_external = intent in (
            QueryIntent.NEW_LITERATURE,
            QueryIntent.UNKNOWN,
            QueryIntent.CLAIM_VERIFICATION,
        )
        deep = route == "deep_research"
        state["need_external"] = need_external or deep
        state["fresh_sources"] = intent is QueryIntent.NEW_LITERATURE or deep

        providers = (
            ()
            if _external_search_mode() == "off"
            else self._executor_for_run().available_providers()
        )
        # A model-written plan only pays off when the run will search: explicit
        # requests for new literature and deep research. Otherwise the
        # deterministic splitter keeps the model call off the critical path.
        plan = plan_query(
            state.get("retrieval_query") or state["query"],
            providers=providers,
            llm=self.llm if state["fresh_sources"] else None,
            max_tasks=self.limits.max_subtasks,
            force_model=deep,
        )
        self._plan = plan
        state["research_plan"] = plan.to_dict()
        state["tasks"] = [
            {**task.to_dict(), "status": "pending", "provider_results": [], "result_count": 0}
            for task in plan.subtasks
        ]
        searching = (
            "will search new sources"
            if state["fresh_sources"]
            else "will search outside the project only if its evidence is insufficient"
        )
        self._emit(
            "plan",
            "completed",
            f"Planned {len(plan.subtasks)} research subtask(s); {searching}.",
            {
                "intent": intent.value,
                "route": route,
                "plan": list(STAGES),
                "research_plan": state["research_plan"],
                "limits": self.limits.to_dict(),
                "allowed_tools": state["allowed_tools"],
                "engine": self.engine,
            },
        )
        self._maybe_stop(state)
        return state

    # -- stage B: retrieve -----------------------------------------------
    def _stage_retrieve(self, state: ResearchState) -> ResearchState:
        if state.get("stop"):
            return state
        if state.get("skip_retrieval"):
            state["internal_results"] = []
            state["external_results"] = []
            state["knowledge_gap"] = False
            state["external_search"] = {
                "status": "skipped",
                "reason": "conversation follow-up",
            }
            self._emit(
                "retrieve",
                "skipped",
                f"No new retrieval: {len(state.get('working_set') or [])} evidence item(s) "
                "from this conversation are reused.",
                {"working_set": len(state.get("working_set") or [])},
            )
            return state
        self._emit("retrieve", "started", "Searching the project's evidence.")
        tool_guard = allow_tool("graph_query")
        if not tool_guard.allowed:
            raise RuntimeError(tool_guard.reason)

        query = state.get("retrieval_query") or state["query"]
        retrieve_result = self._retriever.run(
            query=query, max_results=8, skip_external=True
        )
        retrieve_data = retrieve_result.data or {}
        state["internal_results"] = retrieve_data.get("internal_results") or []
        knowledge_gap = bool(retrieve_data.get("knowledge_gap"))
        state["knowledge_gap"] = knowledge_gap
        external_search = retrieve_data.get("external_search")

        execution = self._run_research_tasks(state, knowledge_gap, external_search)
        external_search = execution.external_search
        self._events.extend(execution.events)
        self._sources = list(execution.sources)
        state["tasks"] = execution.tasks
        state["sources"] = [source.to_public_dict() for source in execution.sources]
        state["external_results"] = [
            source.to_reader_dict()
            for source in execution.sources
            if self._has_evidence(source)
        ]
        state["external_search"] = external_search
        if execution.errors:
            state["errors"] = list(state.get("errors") or []) + execution.errors
        if execution.degraded:
            state["degraded"] = True
        if not retrieve_result.success:
            state["degraded"] = True
            state["errors"] = list(state.get("errors") or []) + [
                retrieve_result.error or "retriever failed"
            ]
        self._emit(
            "retrieve",
            "completed"
            if retrieve_result.success and not execution.degraded
            else "degraded",
            f"Found {len(state['internal_results'])} relevant project item(s) and "
            f"{len(state['external_results'])} new source(s).",
            {
                "knowledge_gap": knowledge_gap,
                "internal_count": len(state["internal_results"]),
                "external_count": len(state["external_results"]),
                "external_search": external_search,
                "tasks": [self._task_brief(task) for task in execution.tasks],
                "sources": [
                    {k: s[k] for k in ("source_id", "title", "url", "provider", "source_kind", "access_status")}
                    for s in state["sources"]
                ],
            },
        )
        self._maybe_stop(state)
        return state

    @staticmethod
    def _has_evidence(source: SourceRecord) -> bool:
        """Only sources with real text enter the graph; snippets never do."""
        if source.source_kind == "web":
            return source.access_status == "full_text" and bool(source.excerpts)
        return True

    @staticmethod
    def _task_brief(task: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "task_id": task.get("task_id"),
            "query": task.get("query"),
            "status": task.get("status"),
            "result_count": task.get("result_count", 0),
            "elapsed_ms": task.get("elapsed_ms", 0.0),
            "providers": [
                {k: r.get(k) for k in ("provider", "status", "result_count", "elapsed_ms")}
                for r in task.get("provider_results") or []
            ],
        }

    def _run_research_tasks(
        self,
        state: ResearchState,
        knowledge_gap: bool,
        retriever_external: Optional[Dict[str, Any]],
    ) -> ExecutionResult:
        """Fan planned subtasks out to bounded workers, or skip with a reason."""
        plan = self._plan
        assert plan is not None  # set by the plan stage
        mode = _external_search_mode()
        executor = self._executor_for_run()
        fresh = bool(state.get("fresh_sources"))

        reason = ""
        if mode == "off":
            reason = "external search disabled"
        elif not (knowledge_gap or fresh):
            reason = "project memory has sufficient evidence"
        elif not executor.available_providers():
            reason = "no research providers configured"
        elif not allow_tool("literature_search").allowed:
            reason = "search tool not allowed"

        if reason:
            result = ResearchTaskExecutor.skipped_result(plan, self._run_id, reason)
            if retriever_external:
                result.external_search = retriever_external
            for event in result.events:
                self._publish(event)
            return result

        return executor.execute(
            plan,
            cancel_event=self._cancel_event,
            deadline=self._started_at + self.max_wall_s,
            on_event=self._publish,
        )

    # -- stage C: read ---------------------------------------------------
    def _stage_read(self, state: ResearchState) -> ResearchState:
        if state.get("stop"):
            return state
        self._emit(
            "read",
            "started",
            f"Reading {len(state.get('external_results') or [])} new source(s) and extracting claims.",
        )
        if state["external_results"]:
            read_guard = allow_tool("paper_reader")
            if read_guard.allowed:
                read_result = self._reader.run(
                    query=state["query"],
                    context={
                        "previous_output": {
                            "internal_results": state["internal_results"],
                            "external_results": state["external_results"],
                            "knowledge_gap": state.get("knowledge_gap"),
                            "external_search": state.get("external_search"),
                            "fulltext_deadline": self._started_at + self.max_wall_s,
                        }
                    },
                    previous_results=[],
                )
                read_data = read_result.data or {}
                state["ingested_papers"] = read_data.get("ingested_papers") or []
                self._attach_node_ids(state)
                if not read_result.success:
                    # A paper that could not be read costs evidence but must
                    # not discard the graph answer; surface it as degradation.
                    state["degraded"] = True
                    state["errors"] = list(state.get("errors") or []) + [
                        read_result.error or "paper reader failed"
                    ]
                self._emit(
                    "read",
                    "completed" if read_result.success else "degraded",
                    f"Ingested {len(state['ingested_papers'])} paper(s).",
                    {
                        "ingested_papers": state["ingested_papers"],
                        "total_nodes_created": read_data.get("total_nodes_created", 0),
                    },
                )
            else:
                self._emit("read", "blocked", read_guard.reason, read_guard.to_dict())
        else:
            self._emit("read", "skipped", "No new papers to read; using project memory.")
        return state

    @staticmethod
    def _attach_node_ids(state: ResearchState) -> None:
        """Record which graph nodes each ingested source produced."""
        by_source = {
            item.get("source_id"): item
            for item in state.get("ingested_papers") or []
            if item.get("source_id")
        }
        for source in state.get("sources") or []:
            item = by_source.get(source.get("source_id"))
            if item is not None:
                source["node_ids"] = list(item.get("node_ids") or [])
                source["source_node_id"] = item.get("source_node_id", "")
                source["reused"] = bool(item.get("reused"))

    # -- stage D: memory -------------------------------------------------
    def _stage_memory(self, state: ResearchState) -> ResearchState:
        if state.get("stop"):
            return state
        ingested = len(state.get("ingested_papers") or [])
        if ingested:
            # New evidence entered the graph: save it before the (slower) answer
            # so a failed synthesis cannot lose it. Otherwise nothing changed
            # and saving waits for the persist stage, off the critical path.
            self._emit("memory", "started", f"Saving {ingested} new source(s) to the project.")
            if self.persist is not None:
                self.persist()
            self._emit(
                "memory",
                "completed",
                "Project graph saved.",
                {
                    "nodes": self.ctxflow.graph.node_count,
                    "edges": self.ctxflow.graph.edge_count,
                },
            )
        else:
            self._emit(
                "memory",
                "completed",
                "No new sources to save.",
                {
                    "nodes": self.ctxflow.graph.node_count,
                    "edges": self.ctxflow.graph.edge_count,
                },
            )
        if state.get("route") != "conversation":
            self._load_memory_context(state)
        self._maybe_stop(state)
        return state

    @staticmethod
    def _memory_alerts(state: ResearchState) -> List[Dict[str, Any]]:
        """Alerts from optional subsystems (memory, model) that later stages must keep."""
        return [a for a in state.get("alerts") or [] if a.get("type") in _CARRIED_ALERTS]

    @staticmethod
    def _task_profile(state: ResearchState) -> tuple[str, List[str]]:
        """Describe the run for task-aware (Laya) memory selection."""
        intent = str(state.get("intent") or "unknown")
        skills = sorted(
            {
                str(provider)
                for task in state.get("tasks") or []
                for provider in task.get("providers") or []
            }
        )
        return f"research:{intent}", skills

    def _await_memory(self, coro: Any) -> Any:
        """Run a provider coroutine from the (synchronous) workflow thread."""
        loop = self.memory_loop
        if loop is not None and loop.is_running():
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            try:
                return future.result(timeout=_MEMORY_TIMEOUT_S)
            except concurrent.futures.TimeoutError:
                future.cancel()
                raise TimeoutError(
                    f"memory retrieval exceeded {_MEMORY_TIMEOUT_S:.0f}s"
                ) from None
        return asyncio.run(asyncio.wait_for(coro, _MEMORY_TIMEOUT_S))

    def _load_memory_context(self, state: ResearchState) -> None:
        provider = self.context_provider
        if provider is None or state.get("stop"):
            return
        selector = str(getattr(provider, "selector_name", type(provider).__name__))
        task_description, skills = self._task_profile(state)
        total = int(state["token_budget"])
        shares = allocate(
            total,
            str(state.get("route") or "research"),
            {
                "conversation": conversation_tokens(state.get("conversation_history") or []),
                "memory": None,
                "evidence": None,
            },
        )
        budget = max(0, min(shares.get("memory", 0), int(total * _MEMORY_BUDGET_FRACTION)))
        self._emit(
            "memory",
            "started",
            f"Selecting durable project memory ({selector}).",
            {"selector": selector, "token_budget": budget},
        )
        started = time.monotonic()
        try:
            records = self._await_memory(
                provider.retrieve(
                    project_id=state["project_id"],
                    query=state["query"],
                    token_budget=budget,
                    task_description=task_description,
                    required_skills=skills,
                    previous_context_ids=list(state.get("previous_context_ids") or []),
                )
            )
        except Exception as exc:  # noqa: BLE001 — memory is optional; degrade, never fail
            logger.warning("Memory context retrieval failed: %s", exc)
            state["degraded"] = True
            state["alerts"] = list(state.get("alerts") or []) + [
                {
                    "type": "memory",
                    "message": f"Durable memory context unavailable: {exc}",
                }
            ]
            self._emit("memory", "degraded", f"Memory context unavailable: {exc}")
            return

        items = [
            {
                "memory_id": record.memory_id,
                "text": record.text,
                "tokens": int(record.tokens),
                "memory_type": record.memory_type,
                "validity": record.validity,
                "score": round(float(record.score), 4),
                "reason": str(getattr(record, "reason", "") or ""),
                "source_type": getattr(record, "source_type", None),
                "source_id": getattr(record, "source_id", None),
            }
            for record in records or []
        ]
        state["memory_context"] = items
        state["memory_context_ids"] = [item["memory_id"] for item in items]
        state["memory_selector"] = selector
        self._emit(
            "memory",
            "completed",
            f"Selected {len(items)} memory item(s) via {selector}.",
            {
                "selector": selector,
                "task": task_description,
                "required_skills": skills,
                "selected": len(items),
                "tokens_used": sum(item["tokens"] for item in items),
                "token_budget": budget,
                "latency_ms": round((time.monotonic() - started) * 1000, 1),
                "decisions": [
                    {
                        "memory_id": item["memory_id"],
                        "score": item["score"],
                        "reason": item["reason"],
                    }
                    for item in items
                ],
            },
        )

    # -- stage E: pack ---------------------------------------------------
    def _stage_pack(self, state: ResearchState) -> ResearchState:
        if state.get("stop"):
            return state
        route = str(state.get("route") or "research")
        capable = synthesis_capable(self.llm)
        self._emit(
            "pack",
            "started",
            "Choosing the most relevant evidence for the model's context window.",
        )
        excluded = set(state.get("excluded_node_ids") or [])
        rejected = rejected_claim_ids(self.ctxflow)

        if capable and route == "deep_research" and not state.get("subagent_findings"):
            self._run_subagents(state, excluded | rejected)
            if self._maybe_stop(state):
                return state

        # Deterministic evidence answer: the answer itself without a capable
        # model, otherwise only the fallback if the model call fails.
        synth_result = self._synthesizer.run(
            query=state["query"] if self.llm is not None else state.get("retrieval_query") or state["query"],
            context={
                "token_budget": state["token_budget"] if not capable else min(state["token_budget"], 4096),
                "conversation_history": state.get("conversation_history") or [],
            },
        )
        synth_data = synth_result.data or {}
        state["synthesis_data"] = {
            "answer": synth_data.get("answer") or "",
            "alerts": list(synth_data.get("alerts") or []),
        }
        state["synthesis_ok"] = bool(synth_result.success)
        state["synthesis_error"] = synth_result.error or ""

        if capable:
            message = self._apply_model_pack(state, excluded | rejected)
        else:
            packed_ids = list(synth_data.get("cited_nodes") or [])
            if excluded:
                filtered = [node_id for node_id in packed_ids if node_id not in excluded]
                if filtered:
                    packed_ids = filtered
            if rejected:
                packed_ids = [node_id for node_id in packed_ids if node_id not in rejected]
                excluded |= rejected & set(synth_data.get("cited_nodes") or [])
            state["packed_node_ids"] = packed_ids
            usage = synth_result.metadata or {}
            retrieved_n = int(usage.get("nodes_retrieved") or 0)
            used_n = int(usage.get("nodes_used") or len(packed_ids))
            state["context_usage"] = {
                "nodes_retrieved": retrieved_n,
                "nodes_used": used_n,
                "nodes_dropped": int(
                    usage.get("nodes_dropped") or max(0, retrieved_n - used_n)
                ),
                "tokens_used": usage.get("tokens_used"),
                "token_budget": usage.get("token_budget", state["token_budget"]),
                "selected_node_ids": packed_ids,
                "excluded_node_ids": sorted(excluded),
            }
            message = f"Selected {len(packed_ids)} evidence item(s)."
        self._emit("pack", "completed", message, state["context_usage"])
        self._maybe_stop(state)
        return state

    # -- evidence packing helpers ----------------------------------------
    def _apply_model_pack(self, state: ResearchState, excluded: set) -> str:
        """Pack evidence for the model into ``state`` and describe the result."""
        result, allocation, tokens_used = self._pack_for_model(state, excluded)
        packed_ids = result.node_ids
        state["packed_node_ids"] = packed_ids
        state["packed_evidence"] = [asdict(item) for item in result.items]
        report = result.report()
        state["context_budget"] = {
            "route": str(state.get("route") or "research"),
            "profile": state.get("context_profile") or {},
            "total": state["token_budget"],
            "allocation": allocation,
            "evidence": report,
        }
        state["context_usage"] = {
            "nodes_retrieved": result.candidates,
            "nodes_used": len(packed_ids),
            "nodes_dropped": len(result.dropped),
            "tokens_used": tokens_used,
            "token_budget": state["token_budget"],
            "context_window": (state.get("context_profile") or {}).get("context_window"),
            "allocation": allocation,
            "tiers": report["tiers"],
            "selected_node_ids": packed_ids,
            "excluded_node_ids": sorted(excluded),
        }
        tiers = ", ".join(f"{count} {tier}" for tier, count in report["tiers"].items()) or "none"
        return (
            f"Packed {len(packed_ids)} of {result.candidates} evidence item(s) ({tiers}) "
            f"into {tokens_used:,} of {state['token_budget']:,} tokens."
        )

    @staticmethod
    def _node_status(node: Any) -> str:
        return node.status if isinstance(node.status, str) else node.status.value

    def _candidate(self, node: Any, score: float, origin: str) -> EvidenceCandidate:
        meta = node.metadata or {}
        source_key = (
            meta.get("source_paper_node_id")
            or meta.get("source_url")
            or meta.get("url")
            or (node.id if node.node_type == "paper" else "")
        )
        return EvidenceCandidate(
            node_id=node.id,
            text=node.content or "",
            summary=node.summary or "",
            score=float(score),
            node_type=node.node_type or "",
            status=self._node_status(node),
            source_key=str(source_key or ""),
            title=str(meta.get("title") or meta.get("source_paper") or ""),
            origin=origin,
        )

    def _evidence_candidates(
        self,
        state: ResearchState,
        k: int,
        excluded: set,
    ) -> List[EvidenceCandidate]:
        """Candidates from retrieval, this run's sources, the session and subagents."""
        graph = self.ctxflow.graph
        results: List[Any] = []
        if not state.get("skip_retrieval"):
            try:
                results = self.ctxflow.query(
                    context=state.get("retrieval_query") or state["query"],
                    k=k,
                    include_superseded=False,
                )
            except Exception as exc:  # noqa: BLE001 - other channels still apply
                logger.warning("Evidence retrieval for packing failed: %s", exc)
        top = max((float(r.score) for r in results), default=1.0) or 1.0

        candidates: List[EvidenceCandidate] = []

        def add(node: Any, score: float, origin: str) -> None:
            if node is None or node.id in excluded:
                return
            if self._node_status(node) == "superseded":
                return
            if (node.metadata or {}).get("review_status") == "rejected":
                return
            candidates.append(self._candidate(node, score, origin))

        for result in results:
            add(result.node, float(result.score), "retrieved")
        for paper in state.get("ingested_papers") or []:
            for node_id in [paper.get("source_node_id"), *(paper.get("node_ids") or [])]:
                if node_id:
                    add(graph.get_node(node_id), top * 0.7, "ingested")
        for node_id in state.get("working_set") or []:
            add(graph.get_node(node_id), top * 0.6, "session")
        for node_id in findings_node_ids(state.get("subagent_findings") or []):
            add(graph.get_node(node_id), top * 0.8, "subagent")
        return candidates

    def _pack_for_model(
        self, state: ResearchState, excluded: set
    ) -> tuple:
        """Allocate the context window and pack evidence into its share."""
        route = str(state.get("route") or "research")
        total = int(state["token_budget"])
        history = state.get("conversation_history") or []
        memory_tokens = sum(int(item.get("tokens") or 0) for item in state.get("memory_context") or [])
        if memory_tokens:
            memory_tokens += 64 + 48 * len(state.get("memory_context") or [])
        findings = findings_text(state.get("subagent_findings") or [])
        demands: Dict[str, Optional[int]] = {
            "conversation": conversation_tokens(history),
            "memory": memory_tokens,
            "evidence": None,
        }
        if findings:
            demands["findings"] = count_tokens(findings) + 96
        preliminary = allocate(total, route, demands)
        # Retrieve more widely when the window can hold more.
        k = max(20, min(300, preliminary.get("evidence", 0) // 150))
        candidates = self._evidence_candidates(state, k, excluded)
        demands["evidence"] = sum(
            count_tokens(c.text or c.summary) + ITEM_OVERHEAD_TOKENS for c in candidates
        )
        allocation = allocate(total, route, demands)
        result = pack_evidence(
            state.get("retrieval_query") or state["query"],
            candidates,
            allocation.get("evidence", 0),
            exclude=excluded,
        )
        tokens_used = (
            result.tokens_used
            + min(demands["conversation"] or 0, allocation.get("conversation", 0))
            + min(memory_tokens, allocation.get("memory", 0))
            + min(demands.get("findings") or 0, allocation.get("findings", 0))
        )
        return result, allocation, tokens_used

    def _run_subagents(self, state: ResearchState, excluded: set) -> None:
        """Lead agent: delegate each planned subtask to a parallel analyst."""
        subtasks = list(self._plan.subtasks) if self._plan is not None else []
        if len(subtasks) < 2:
            self._emit(
                "pack",
                "skipped",
                "The question did not split into several subtasks; answering directly.",
                {"subagents": 0},
            )
            return
        sources = state.get("sources") or []
        tasks: List[AnalystTask] = []
        for task in subtasks:
            try:
                results = self.ctxflow.query(context=task.query, k=25, include_superseded=False)
            except Exception:  # noqa: BLE001 - an analyst with less evidence still helps
                results = []
            top = max((float(r.score) for r in results), default=1.0) or 1.0
            candidates = [
                self._candidate(r.node, float(r.score), "retrieved")
                for r in results
                if r.node.id not in excluded
            ]
            for source in sources:
                if task.task_id not in (source.get("task_ids") or []):
                    continue
                for node_id in source.get("node_ids") or []:
                    node = self.ctxflow.graph.get_node(node_id)
                    if node is not None and node_id not in excluded:
                        candidates.append(self._candidate(node, top * 0.8, "ingested"))
            tasks.append(AnalystTask(task.task_id, task.query, task.purpose, candidates))

        share = allocate(
            int(state["token_budget"]),
            "deep_research",
            {"conversation": 0, "memory": 0, "evidence": None, "findings": 0},
        ).get("evidence", 0)
        per_task = max(1024, min(24_000, share // max(1, len(tasks))))
        self._emit(
            "pack",
            "started",
            f"Delegating {len(tasks)} subtask(s) to analyst subagents.",
            {"subagents": len(tasks), "budget_per_subagent": per_task},
        )
        remaining = self.max_wall_s - (time.monotonic() - self._started_at) - 45.0
        findings = run_analysts(
            self.llm,
            state["query"],
            tasks,
            per_task,
            wrap=lambda text, source: wrap_untrusted(text, source=source),
            emit=self._record,
            timeout_s=max(15.0, remaining),
        )
        state["subagent_findings"] = findings
        completed = sum(1 for item in findings if item.get("status") == "completed")
        self._emit(
            "pack",
            "started",
            f"{completed} of {len(tasks)} analyst(s) reported findings; the lead is synthesizing.",
            {"subagents": len(tasks), "completed": completed},
        )

    def _record(self, event: Dict[str, Any]) -> None:
        """Stamp, keep in the run trace and forward a live (non-stage) event."""
        self._stamp(event)
        event = redact_secrets(event)
        self._events.append(event)
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:  # noqa: BLE001 — a listener must not fail the run
                logger.exception("Event callback failed")

    # -- stage F: synthesize ---------------------------------------------
    def _stage_synthesize(self, state: ResearchState) -> ResearchState:
        if state.get("stop"):
            return state
        self._emit("synthesize", "started", "Writing the answer.")
        packed_ids = list(state.get("packed_node_ids") or [])
        synth_data = state.get("synthesis_data") or {}

        answer_text, cited, structured, model_status, model_error = self._model_answer(
            state, packed_ids
        )
        # A too-large prompt is repacked into a smaller context and retried.
        packed_ids = list(state.get("packed_node_ids") or [])
        if answer_text is not None:
            state["structured"] = structured or {}
            state["answer"] = answer_text
            state["cited_nodes"] = cited
        else:
            state["answer"] = synth_data.get("answer") or ""
            state["cited_nodes"] = packed_ids
            if not packed_ids:
                state["answer"] = self._insufficient_answer(state) or state["answer"]
            if not state.get("synthesis_ok", True):
                state["degraded"] = True
                state["errors"] = list(state.get("errors") or []) + [
                    state.get("synthesis_error") or "synthesis failed"
                ]
        state["alerts"] = [
            a
            for a in self._memory_alerts(state)
            if a.get("type") not in ("model", "citation_cleanup")
        ] + list(synth_data.get("alerts") or []) + list(state.pop("model_alerts", None) or [])
        state["model_status"] = model_status
        if model_status in ("error", "invalid_output"):
            state["degraded"] = True
            if answer_text is not None:
                message = (
                    f"The model stream was interrupted ({model_error}); the answer is incomplete."
                )
            elif model_status == "error":
                message = (
                    f"The model call failed ({model_error}); the answer uses the "
                    "deterministic evidence path."
                )
            else:
                message = (
                    "The model returned malformed output; the answer uses the "
                    "deterministic evidence path."
                )
            state["alerts"].append({"type": "model", "message": message})
            errors = list(state.get("errors") or [])
            if message not in errors:
                state["errors"] = errors + [message]
        self._emit(
            "synthesize",
            "completed" if state.get("synthesis_ok", True) else "degraded",
            f"Answer written with {len(state['cited_nodes'])} citation(s).",
            {
                "cited_nodes": state["cited_nodes"],
                "structured": bool(structured),
                "degraded": state.get("degraded"),
                "model_status": model_status,
            },
        )
        self._maybe_stop(state)
        return state

    # -- stage G: verify -------------------------------------------------
    def _stage_verify(self, state: ResearchState) -> ResearchState:
        if state.get("stop"):
            return state
        self._emit("verify", "started", "Checking every citation against the evidence.")
        packed_ids = list(state.get("packed_node_ids") or [])
        critic_result = self._critic.run(
            query=state["query"],
            context={
                "previous_output": {
                    "answer": state["answer"],
                    "cited_nodes": state["cited_nodes"],
                    "alerts": state["alerts"],
                },
                "packed_node_ids": packed_ids,
            },
            previous_results=[],
        )
        critic_data = critic_result.data or {}
        extra_alerts = self._citation_guard(
            state["cited_nodes"], packed_ids, self.ctxflow
        )
        alerts = self._memory_alerts(state) + [
            item
            for item in critic_data.get("alerts") or []
            if item.get("type") not in _CARRIED_ALERTS
        ] + extra_alerts
        citations, source_alerts = self._resolve_citations(
            state["cited_nodes"], self.ctxflow
        )
        alerts += source_alerts
        state["citations"] = citations
        verdict = str(critic_data.get("verdict") or "INSUFFICIENT_EVIDENCE")
        if extra_alerts:
            if any(item.get("type") == "invalid_citation" for item in extra_alerts):
                verdict = "WARNINGS_FOUND"
            if not state["cited_nodes"]:
                verdict = "INSUFFICIENT_EVIDENCE"
        if state.get("route") == "conversation" and not state["cited_nodes"]:
            # A rephrasing or clarification of the conversation makes no new
            # factual claims to verify; say so instead of "insufficient".
            verdict = "CONVERSATIONAL"
        state["verdict"] = verdict
        state["validations"] = critic_data.get("validations") or []
        state["alerts"] = alerts

        # Repair: only when the verifier found citations that can actually be
        # excluded from the pack. This keeps the loop bounded and corrective
        # (a plain re-run with identical input would change nothing).
        repairs = int(state.get("repairs") or 0)
        max_repairs = int(state.get("max_repairs") or 0)
        flagged = {
            item.get("node_id")
            for item in alerts
            if item.get("type") in {"invalid_citation", "superseded"}
            and item.get("node_id")
        }
        already_excluded = set(state.get("excluded_node_ids") or [])
        new_exclusions = flagged - already_excluded
        needs_repair = bool(
            verdict == "WARNINGS_FOUND" and new_exclusions and repairs < max_repairs
        )
        if needs_repair:
            state["excluded_node_ids"] = sorted(already_excluded | new_exclusions)
            state["repairs"] = repairs + 1
        state["needs_repair"] = needs_repair

        self._emit(
            "verify",
            "completed",
            f"Verification verdict: {verdict}",
            {
                "verdict": verdict,
                "validations": state["validations"],
                "alerts": alerts,
                "repair": needs_repair,
                "repair_attempt": state.get("repairs", 0),
            },
        )
        self._maybe_stop(state)
        return state

    # -- stage H: persist ------------------------------------------------
    def _stage_persist(self, state: ResearchState) -> ResearchState:
        if state.get("stop"):
            return state
        self._emit("persist", "started", "Saving the research run.")
        if self.persist is not None:
            self.persist()
        self._emit("persist", "completed", "Run record ready.")
        return state

    # -- synthesis helpers ----------------------------------------------
    @staticmethod
    def _insufficient_answer(state: ResearchState) -> str:
        """Explain an empty evidence pack when external sources failed."""
        search = state.get("external_search") or {}
        failed_sources = [
            s for s in state.get("sources") or [] if s.get("access_status") == "failed"
        ]
        if search.get("status") not in {"error", "partial"} and not failed_sources:
            return ""
        reasons = [f"{k}: {v}" for k, v in (search.get("errors") or {}).items()]
        reasons += [
            f"{s.get('url')}: {s.get('metadata', {}).get('fetch_error', 'fetch failed')}"
            for s in failed_sources
        ]
        detail = f" ({'; '.join(reasons)})" if reasons else ""
        return (
            "Insufficient evidence: project memory had nothing relevant and the "
            f"external sources could not supply usable evidence{detail}."
        )

    @staticmethod
    def _source_label(node: Any) -> str:
        meta = node.metadata or {}
        if node.node_type == "note" or meta.get("origin") == "researcher":
            kind = meta.get("note_kind") or "note"
            return f" [researcher-provided {kind}]"
        url = meta.get("source_url") or meta.get("url") or ""
        access = meta.get("access_status") or ""
        parts = [f"url={url}" if url else "", f"access={access}" if access else ""]
        label = " ".join(p for p in parts if p)
        return f" [source {label}]" if label else ""

    # -- System 2 answer -------------------------------------------------
    @staticmethod
    def _fit_memory(items: List[Dict[str, Any]], budget: Optional[int]) -> List[Dict[str, Any]]:
        """Memory items, in selector order, that fit the allocated memory share."""
        if budget is None:
            return list(items)
        kept: List[Dict[str, Any]] = []
        used = 64  # section header
        for item in items:
            cost = int(item.get("tokens") or count_tokens(str(item.get("text") or ""))) + 48
            if used + cost > budget:
                break
            kept.append(item)
            used += cost
        return kept

    @staticmethod
    def _fit_lines(text: str, budget: Optional[int]) -> str:
        """Leading whole lines of ``text`` that fit the allocated share."""
        if budget is None or not text:
            return text
        kept: List[str] = []
        used = 0
        for line in text.split("\n"):
            cost = count_tokens(line) + 1
            if used + cost > budget:
                break
            kept.append(line)
            used += cost
        return "\n".join(kept).strip()

    def _synthesis_prompt(self, state: ResearchState, packed_ids: List[str]) -> str:
        """Prompt with every context section sized by the run's allocation."""
        history = state.get("conversation_history") or []
        budget = state.get("context_budget") or {}
        allocation = budget.get("allocation") or {}
        conversation_budget = allocation.get("conversation")
        if conversation_budget is None:
            conversation_budget = allocate(
                int(state["token_budget"]),
                str(state.get("route") or "research"),
                {"conversation": conversation_tokens(history), "memory": 0, "evidence": None},
            ).get("conversation", 0)
        conversation_context, conversation_stats = build_conversation_context(
            history, int(conversation_budget)
        )
        if budget:
            budget["conversation"] = conversation_stats

        task_type, skills = self._task_profile(state)
        sections = [
            f"Question: {state['query']}",
            f"Task type: {task_type}\nRequired skills: {', '.join(skills) if skills else 'none'}",
        ]
        if conversation_context:
            sections.append(conversation_context)
        researcher_context = str(getattr(self, "researcher_context", "") or "").strip()
        if researcher_context:
            sections.append(
                "Researcher context (the researcher's own hypotheses and guidance; background "
                "for framing the answer, not evidence and not citable):\n"
                + wrap_untrusted(researcher_context, source="researcher_context")
            )
        memory_context = self._fit_memory(
            state.get("memory_context") or [], allocation.get("memory")
        )
        if memory_context:
            memory_blocks = [
                wrap_untrusted(
                    f"[Memory:{item.get('memory_id')}] ({item.get('memory_type')}, "
                    f"validity={item.get('validity')}, score={item.get('score')}, "
                    f"reason={item.get('reason') or 'n/a'}) "
                    f"{str(item.get('text') or '')}",
                    source=f"memory:{item.get('memory_id')}",
                )
                for item in memory_context
            ]
            sections.append(
                "Project memory (background, selected by "
                f"{state.get('memory_selector') or 'memory provider'}; not citable):\n"
                + "\n\n".join(memory_blocks)
            )
        findings = self._fit_lines(
            findings_text(state.get("subagent_findings") or []), allocation.get("findings")
        )
        if findings:
            sections.append(
                "Findings from research subagents (each lists the evidence it relies on; "
                "check them against the evidence before citing):\n"
                + wrap_untrusted(findings, source="subagent_findings")
            )

        packed = [PackedEvidence(**item) for item in state.get("packed_evidence") or []]
        if packed:
            graph = self.ctxflow.graph

            def label(item: PackedEvidence) -> str:
                node = graph.get_node(item.node_id)
                return self._source_label(node) if node is not None else ""

            evidence = render_evidence(
                packed, lambda text, source: wrap_untrusted(text, source=source), label
            )
        else:
            blocks = []
            for node_id in packed_ids:
                node = self.ctxflow.graph.get_node(node_id)
                if node is None:
                    continue
                blocks.append(
                    wrap_untrusted(
                        f"[Node:{node.id}] ({node.node_type}){self._source_label(node)} "
                        f"{node.summary or node.content}",
                        source=f"node:{node.id}",
                    )
                )
            evidence = "\n\n".join(blocks)
        sections.append("Evidence:\n" + (evidence or "(no evidence items for this turn)"))
        sections.append("Allowed node IDs: " + (", ".join(packed_ids) if packed_ids else "none"))
        return "\n\n".join(sections)

    def _model_answer(
        self, state: ResearchState, packed_ids: List[str]
    ) -> tuple:
        """Return ``(answer, cited, structured, model_status, error)``.

        ``answer`` is ``None`` when the model did not produce one and the
        deterministic evidence answer must be used.
        """
        if not synthesis_capable(self.llm):
            return None, [], None, "disabled", ""
        conversational = state.get("route") == "conversation"
        if not packed_ids and not conversational:
            return None, [], None, "skipped", ""
        result = self._model_attempt(state, packed_ids)
        if result[0] is None and self._shrink_after_too_large(state):
            result = self._model_attempt(state, list(state.get("packed_node_ids") or []))
        return result

    def _shrink_after_too_large(self, state: ResearchState) -> bool:
        """Repack into a smaller budget after the provider rejected the prompt size.

        Returns ``True`` when a smaller context was packed and one more
        attempt is worthwhile. The reduced budget also applies to any repair
        pass later in the run.
        """
        exc = self._last_model_error
        if not isinstance(exc, ModelRequestTooLargeError):
            return False
        current = int(state["token_budget"])
        smaller = reduced_budget(current, exc.limit_tokens, output_reserve(self.llm))
        if smaller is None:
            return False
        state["token_budget"] = smaller
        excluded = set(state.get("excluded_node_ids") or []) | rejected_claim_ids(self.ctxflow)
        message = self._apply_model_pack(state, excluded)
        if not state.get("packed_node_ids") and state.get("route") != "conversation":
            return False
        self._emit(
            "synthesize",
            "started",
            f"The provider rejected the prompt as too large; retrying with a smaller context. {message}",
            state.get("context_usage") or {},
        )
        state["model_alerts"] = list(state.get("model_alerts") or []) + [
            {
                "type": "context_reduced",
                "message": (
                    "The prompt exceeded the model provider's request limit, so the answer "
                    f"was written from a smaller context ({current:,} → {smaller:,} tokens)."
                ),
            }
        ]
        return True

    def _model_attempt(self, state: ResearchState, packed_ids: List[str]) -> tuple:
        """One synthesis call (streamed or structured); records the failure cause."""
        self._last_model_error = None
        conversational = state.get("route") == "conversation"
        prompt = self._synthesis_prompt(state, packed_ids)
        if _streaming_enabled(self.llm):
            return self._stream_answer(state, prompt, packed_ids)

        try:
            parsed = self.llm.complete_json(prompt, system=_SYNTHESIS_JSON_SYSTEM)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Structured synthesis failed: %s", exc)
            self._last_model_error = exc
            return None, [], None, "error", type(exc).__name__
        if not isinstance(parsed, dict) or not parsed:
            return None, [], None, "invalid_output", ""
        citations = parsed.get("citation_ids") or []
        if isinstance(citations, list):
            parsed["citation_ids"] = [
                item for item in citations if isinstance(item, str) and item in packed_ids
            ]
        cited = [item for item in parsed.get("citation_ids") or [] if isinstance(item, str)]
        if not cited and not conversational:
            cited = list(packed_ids)
        return self._format_structured(parsed), cited, parsed, "ok", ""

    def _live(self, name: str, **fields: Any) -> None:
        self._publish(
            {
                "event": name,
                "run_id": self._run_id,
                "stage": "synthesize",
                "status": "streaming",
                "message": "",
                "ts": time.time(),
                **fields,
            }
        )

    def _stream_answer(
        self, state: ResearchState, prompt: str, packed_ids: List[str]
    ) -> tuple:
        """Stream the answer as Markdown, forwarding text as it arrives."""
        self._live("answer_reset")
        parts: List[str] = []
        thinking: List[str] = []
        pending = {"delta": [], "thinking": []}
        last_flush = [time.monotonic()]

        def flush(force: bool = False) -> None:
            now = time.monotonic()
            for name, buffer in pending.items():
                if buffer and (force or sum(map(len, buffer)) >= 48 or now - last_flush[0] >= 0.05):
                    self._live(name, text="".join(buffer))
                    buffer.clear()
            last_flush[0] = now

        error = ""
        try:
            for kind, text in self.llm.stream(prompt, system=_STREAM_SYSTEM):
                if self._cancel_event is not None and self._cancel_event.is_set():
                    break
                if kind == "reasoning":
                    thinking.append(text)
                    pending["thinking"].append(text)
                else:
                    parts.append(text)
                    pending["delta"].append(text)
                flush()
        except Exception as exc:  # noqa: BLE001 - surfaced as degraded
            logger.warning("Streaming synthesis failed: %s", exc)
            self._last_model_error = exc
            error = str(exc).strip() or type(exc).__name__
        flush(force=True)
        state["thinking"] = "".join(thinking)[:_THINKING_LIMIT]

        raw = "".join(parts).strip()
        if not raw:
            if error:
                self._live("answer_reset")
                return None, [], None, "error", error
            return None, [], None, "invalid_output", ""
        answer, cited, removed = self._normalize_citations(raw, packed_ids)
        if removed:
            state["model_alerts"] = list(state.get("model_alerts") or []) + [
                {
                    "type": "citation_cleanup",
                    "message": f"Removed {removed} citation(s) to evidence that was not supplied.",
                }
            ]
        if not cited and packed_ids and state.get("route") != "conversation":
            cited = list(packed_ids)
        structured: Dict[str, Any] = {}
        follow_ups = self._follow_ups(answer)
        if follow_ups:
            structured["follow_ups"] = follow_ups
        if error:
            answer += "\n\n_The answer was cut off because the model stream was interrupted._"
            return answer, cited, structured, "error", error
        return answer, cited, structured, "ok", ""

    @staticmethod
    def _normalize_citations(text: str, packed_ids: List[str]) -> tuple:
        """Split ``[Node:a, Node:b]`` into chips; drop IDs that were not supplied."""
        allowed = set(packed_ids)
        cited: List[str] = []
        removed = 0

        def replace(match: "re.Match[str]") -> str:
            nonlocal removed
            ids = re.findall(r"Node:\s*([^\s,;\]]+)", match.group(0))
            kept = []
            for node_id in ids:
                if node_id in allowed:
                    kept.append(f"[Node:{node_id}]")
                    if node_id not in cited:
                        cited.append(node_id)
                else:
                    removed += 1
            return "".join(kept)

        normalized = re.sub(r"\[[^\[\]]*Node:[^\[\]]*\]", replace, text)
        return normalized, cited, removed

    @staticmethod
    def _follow_ups(answer: str) -> List[str]:
        match = _FOLLOW_UPS_RE.search(answer)
        if not match:
            return []
        items = []
        for line in match.group(1).splitlines():
            stripped = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line).strip()
            if not stripped:
                continue
            if line.lstrip().startswith("#"):
                break
            items.append(re.sub(r"\[Node:[^\]]+\]", "", stripped).strip())
            if len(items) >= 5:
                break
        return [item for item in items if item]

    @staticmethod
    def _format_structured(payload: Dict[str, Any]) -> str:
        """Render the JSON answer as Markdown with ``[Node:id]`` citation chips."""
        parts = [str(payload.get("direct_answer") or "").strip()]

        def evidence_section(title: str, items: Any) -> None:
            lines = [
                f"- [Node:{item.get('node_id')}] {item.get('note') or ''}".rstrip()
                for item in items or []
                if isinstance(item, dict) and item.get("node_id")
            ]
            if lines:
                parts.append(f"### {title}\n" + "\n".join(lines))

        def list_section(title: str, items: Any) -> None:
            lines = [f"- {item}" for item in items or [] if str(item).strip()]
            if lines:
                parts.append(f"### {title}\n" + "\n".join(lines))

        evidence_section("Supporting evidence", payload.get("supporting_evidence"))
        evidence_section("Contradictory or limiting evidence", payload.get("contradictory_evidence"))
        list_section("Uncertainties", payload.get("uncertainties"))
        list_section("Suggested follow-ups", payload.get("follow_ups"))
        return "\n\n".join(part for part in parts if part)

    @staticmethod
    def _resolve_citations(
        cited: List[str], ctxflow: CtxFlow
    ) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Resolve cited nodes to their source URL and access status."""
        citations: List[Dict[str, Any]] = []
        alerts: List[Dict[str, Any]] = []
        for node_id in cited:
            node = ctxflow.graph.get_node(node_id)
            if node is None:
                continue
            meta = node.metadata or {}
            source_node = node if node.node_type == "paper" else None
            source_node_id = meta.get("source_paper_node_id")
            if source_node is None and source_node_id:
                source_node = ctxflow.graph.get_node(source_node_id)
            source_meta = (source_node or node).metadata or {}
            url = meta.get("source_url") or source_meta.get("url") or ""
            access = meta.get("access_status") or source_meta.get("access_status") or ""
            status = node.status if isinstance(node.status, str) else node.status.value
            citations.append(
                {
                    "node_id": node_id,
                    "node_type": node.node_type,
                    "status": status,
                    "summary": (node.summary or node.content or "")[:200],
                    "source_node_id": source_node.id if source_node is not None else "",
                    "title": source_meta.get("title") or meta.get("source_paper") or "",
                    "source_url": url,
                    "provider": meta.get("provider") or source_meta.get("provider") or "",
                    "source_kind": meta.get("source_kind") or source_meta.get("source_kind") or "",
                    "access_status": access,
                    "retrieved_at": meta.get("retrieved_at") or source_meta.get("retrieved_at") or "",
                    "review_status": meta.get("review_status") or "",
                    "origin": meta.get("origin") or "",
                }
            )
            if (meta.get("source_kind") or source_meta.get("source_kind")) and not (url and access):
                alerts.append(
                    {
                        "type": "missing_source",
                        "node_id": node_id,
                        "message": f"Cited node [{node_id}] lacks a source URL or access status.",
                    }
                )
        return citations, alerts

    @staticmethod
    def _citation_guard(
        cited: List[str], packed_ids: List[str], ctxflow: CtxFlow
    ) -> List[Dict[str, Any]]:
        alerts: List[Dict[str, Any]] = []
        packed = set(packed_ids)
        for node_id in cited:
            node = ctxflow.graph.get_node(node_id)
            if node is None:
                alerts.append(
                    {
                        "type": "invalid_citation",
                        "node_id": node_id,
                        "message": f"Cited node [{node_id}] does not exist in project memory.",
                    }
                )
                continue
            status = node.status if isinstance(node.status, str) else node.status.value
            if (node.metadata or {}).get("review_status") == "rejected":
                alerts.append(
                    {
                        "type": "rejected_claim",
                        "node_id": node_id,
                        "message": f"Cited node [{node_id}] was rejected in review and is not evidence.",
                    }
                )
            if status == "superseded":
                alerts.append(
                    {
                        "type": "superseded",
                        "node_id": node_id,
                        "superseded_by": node.superseded_by,
                        "message": f"Cited node [{node_id}] is superseded and is not current evidence.",
                    }
                )
            if packed and node_id not in packed:
                alerts.append(
                    {
                        "type": "invalid_citation",
                        "node_id": node_id,
                        "message": (
                            f"Cited node [{node_id}] was not in the packed context."
                        ),
                    }
                )
        return alerts

    # -- shared utilities ------------------------------------------------
    def _timed_out(self, started: float) -> bool:
        return (time.monotonic() - started) > self.max_wall_s

    @staticmethod
    def _cancelled(
        cancel_event: Optional[threading.Event],
        state: ResearchState,
        emit: Callable[..., None],
    ) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            state["cancelled"] = True
            emit("persist", "cancelled", "Run cancelled.")
            return True
        return False

    @staticmethod
    def _status_from_state(state: ResearchState) -> tuple[bool, str]:
        """Map run state to ``(success, status)``.

        ``degraded`` is still a *successful* run: the graph produced an answer
        and a verdict, but a model call, a paper reader, an external provider,
        or the miss part of the pipeline was unavailable. Only a guardrail
        block, cancellation, or an exceeded wall-clock budget (all of which set
        ``stop``) is a failed run. The accumulated ``errors`` strings are kept
        for the UI; they do not by themselves fail the run.
        """
        if state.get("stop"):
            return False, str(state.get("stop_status") or "failed")
        if state.get("degraded"):
            return True, "degraded"
        return True, "completed"

    def _finalize(
        self,
        state: ResearchState,
        events: List[Dict[str, Any]],
        *,
        success: bool,
        status: str,
    ) -> Dict[str, Any]:
        events = sorted(events, key=lambda item: int(item.get("seq") or 0))
        return {
            "run_id": state.get("run_id"),
            "project_id": state.get("project_id"),
            "session_id": state.get("session_id") or "default",
            "query": state.get("query"),
            "status": status,
            "success": success,
            "engine": state.get("engine") or self.engine,
            "intent": state.get("intent"),
            "plan": state.get("plan"),
            "research_plan": state.get("research_plan") or {},
            "tasks": state.get("tasks") or [],
            "sources": state.get("sources") or [],
            "citations": state.get("citations") or [],
            "stage": events[-1]["stage"] if events else "plan",
            "answer": state.get("answer") or "",
            "verdict": state.get("verdict") or "",
            "cited_nodes": state.get("cited_nodes") or [],
            "packed_node_ids": state.get("packed_node_ids") or [],
            "alerts": state.get("alerts") or [],
            "validations": state.get("validations") or [],
            "context_usage": state.get("context_usage") or {},
            "external_search": state.get("external_search"),
            "ingested_papers": state.get("ingested_papers") or [],
            "structured": state.get("structured") or {},
            "errors": state.get("errors") or [],
            "degraded": bool(state.get("degraded")),
            "repairs": int(state.get("repairs") or 0),
            "excluded_node_ids": state.get("excluded_node_ids") or [],
            "memory_context": state.get("memory_context") or [],
            "memory_context_ids": state.get("memory_context_ids") or [],
            "memory_selector": state.get("memory_selector") or "",
            "model_status": state.get("model_status") or "skipped",
            "route": state.get("route") or "research",
            "route_decision": state.get("route_decision") or {},
            "retrieval_query": state.get("retrieval_query") or "",
            "context_budget": state.get("context_budget") or {},
            "subagent_findings": state.get("subagent_findings") or [],
            "thinking": state.get("thinking") or "",
            "events": events,
            "graph_nodes": self.ctxflow.graph.node_count,
            "graph_edges": self.ctxflow.graph.edge_count,
        }


class ResearchGraph(ResearchWorkflow):
    """LangGraph ``StateGraph`` engine over the shared eight stages.

    The graph adds three things the sequential loop cannot express directly:

    * an explicit node/edge topology (inspectable and checkpointed),
    * a ``verify -> pack`` conditional edge for bounded repair, and
    * a checkpointer keyed by ``run_id`` (``thread_id``), so the final state of
      any run can be inspected after the fact.

    It returns exactly the same result dictionary and emits exactly the same
    events as :class:`ResearchWorkflow`.
    """

    engine = "langgraph"

    def __init__(
        self,
        ctxflow: CtxFlow,
        *,
        literature_search: Optional[LiteratureSearchSkill] = None,
        paper_reader: Optional[PaperReaderSkill] = None,
        llm: Any = None,
        persist: Optional[Callable[[], None]] = None,
        max_wall_s: float = 90.0,
        max_tool_calls: int = 12,
        max_repairs: int = 1,
        checkpointer: Any = None,
        web_search: Optional[WebSearchSkill] = None,
        source_fetch: Optional[SourceFetchSkill] = None,
        limits: Optional[ResearchLimits] = None,
        context_provider: Any = None,
        memory_loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        super().__init__(
            ctxflow,
            literature_search=literature_search,
            paper_reader=paper_reader,
            llm=llm,
            persist=persist,
            max_wall_s=max_wall_s,
            max_tool_calls=max_tool_calls,
            max_repairs=max_repairs,
            web_search=web_search,
            source_fetch=source_fetch,
            limits=limits,
            context_provider=context_provider,
            memory_loop=memory_loop,
        )
        self._checkpointer = checkpointer
        self._compiled: Any = None

    # -- graph construction ---------------------------------------------
    def _make_checkpointer(self) -> Any:
        if self._checkpointer is not None:
            return self._checkpointer
        try:
            from langgraph.checkpoint.memory import MemorySaver

            self._checkpointer = MemorySaver()
        except ImportError:  # pragma: no cover - older/newer layouts
            from langgraph.checkpoint.memory import InMemorySaver

            self._checkpointer = InMemorySaver()
        return self._checkpointer

    def _build(self) -> Any:
        if self._compiled is not None:
            return self._compiled

        from langgraph.graph import END, START, StateGraph

        graph: Any = StateGraph(ResearchState)
        graph.add_node("plan", self._node(self._stage_plan))
        graph.add_node("retrieve", self._node(self._stage_retrieve))
        graph.add_node("read", self._node(self._stage_read))
        graph.add_node("memory", self._node(self._stage_memory))
        graph.add_node("pack", self._node(self._stage_pack))
        graph.add_node("synthesize", self._node(self._stage_synthesize))
        graph.add_node("verify", self._node(self._stage_verify))
        graph.add_node("persist", self._node(self._stage_persist))

        graph.add_edge(START, "plan")
        graph.add_conditional_edges(
            "plan", self._route_after_plan, {"retrieve": "retrieve", END: END}
        )
        graph.add_conditional_edges(
            "retrieve", self._route_after_retrieve, {"read": "read", END: END}
        )
        graph.add_conditional_edges(
            "read", self._route_after_read, {"memory": "memory", END: END}
        )
        graph.add_conditional_edges(
            "memory", self._route_after_memory, {"pack": "pack", END: END}
        )
        graph.add_conditional_edges(
            "pack", self._route_after_pack, {"synthesize": "synthesize", END: END}
        )
        graph.add_conditional_edges(
            "synthesize",
            self._route_after_synthesize,
            {"verify": "verify", END: END},
        )
        graph.add_conditional_edges(
            "verify",
            self._route_after_verify,
            {"pack": "pack", "persist": "persist", END: END},
        )
        graph.add_edge("persist", END)

        self._compiled = graph.compile(checkpointer=self._make_checkpointer())
        return self._compiled

    def _node(self, stage: Callable[[ResearchState], ResearchState]) -> Callable[[ResearchState], ResearchState]:
        def run_stage(state: ResearchState) -> ResearchState:
            return stage(state)

        return run_stage

    @staticmethod
    def _stopped(state: ResearchState) -> bool:
        return bool(state.get("stop"))

    @staticmethod
    def _end() -> str:
        # Imported lazily so importing this module never requires LangGraph.
        from langgraph.graph import END

        return END

    def _route_after_plan(self, state: ResearchState) -> str:
        return self._end() if self._stopped(state) else "retrieve"

    def _route_after_retrieve(self, state: ResearchState) -> str:
        return self._end() if self._stopped(state) else "read"

    def _route_after_read(self, state: ResearchState) -> str:
        return self._end() if self._stopped(state) else "memory"

    def _route_after_memory(self, state: ResearchState) -> str:
        return self._end() if self._stopped(state) else "pack"

    def _route_after_pack(self, state: ResearchState) -> str:
        return self._end() if self._stopped(state) else "synthesize"

    def _route_after_synthesize(self, state: ResearchState) -> str:
        return self._end() if self._stopped(state) else "verify"

    def _route_after_verify(self, state: ResearchState) -> str:
        if self._stopped(state):
            return self._end()
        if state.get("needs_repair"):
            return "pack"
        return "persist"

    # -- execution -------------------------------------------------------
    def run(
        self,
        query: str,
        *,
        run_id: str,
        project_id: str = "default",
        session_id: str = "default",
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        token_budget: Optional[int] = None,
        on_event: Optional[EventCallback] = None,
        cancel_event: Optional[threading.Event] = None,
        previous_context_ids: Optional[List[str]] = None,
        route: str = "research",
        retrieval_query: str = "",
        route_decision: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        state = self._start(
            query,
            run_id=run_id,
            project_id=project_id,
            session_id=session_id,
            conversation_history=conversation_history,
            token_budget=token_budget,
            on_event=on_event,
            cancel_event=cancel_event,
            previous_context_ids=previous_context_ids,
            route=route,
            retrieval_query=retrieval_query,
            route_decision=route_decision,
        )
        config = {
            "configurable": {"thread_id": run_id},
            "recursion_limit": 50,
        }

        try:
            compiled = self._build()
            final_state = compiled.invoke(state, config=config)
        except Exception as exc:  # noqa: BLE001 — never report a crash as success
            logger.exception("LangGraph research run failed")
            recovered: ResearchState = dict(state)
            try:
                snapshot = compiled.get_state(config)
                if snapshot and snapshot.values:
                    recovered = dict(snapshot.values)
            except Exception:  # noqa: BLE001 - best effort recovery
                pass
            recovered["engine"] = self.engine
            recovered["errors"] = list(recovered.get("errors") or []) + [str(exc)]
            recovered["degraded"] = True
            self._emit("persist", "failed", str(exc))
            return self._finalize(
                recovered, self._events, success=False, status="failed"
            )

        success, status = self._status_from_state(final_state)
        return self._finalize(final_state, self._events, success=success, status=status)

    def get_state(self, run_id: str) -> Any:
        """Return the checkpoint snapshot for ``run_id`` (None before a run)."""
        compiled = self._build()
        try:
            return compiled.get_state({"configurable": {"thread_id": run_id}})
        except Exception:  # noqa: BLE001
            return None


def maybe_langgraph_available() -> bool:
    try:
        import langgraph  # noqa: F401
    except ImportError:
        return False
    return True


def build_orchestrator(
    ctxflow: CtxFlow,
    *,
    literature_search: Optional[LiteratureSearchSkill] = None,
    paper_reader: Optional[PaperReaderSkill] = None,
    llm: Any = None,
    persist: Optional[Callable[[], None]] = None,
    max_wall_s: float = 90.0,
    max_tool_calls: int = 12,
    max_repairs: int = 1,
    checkpointer: Any = None,
    web_search: Optional[WebSearchSkill] = None,
    source_fetch: Optional[SourceFetchSkill] = None,
    limits: Optional[ResearchLimits] = None,
    context_provider: Any = None,
    memory_loop: Optional[asyncio.AbstractEventLoop] = None,
) -> ResearchWorkflow:
    """Return the preferred orchestrator for this process.

    ``RESEARCHOS_ORCHESTRATOR=sequential`` forces the plain loop. Otherwise
    LangGraph is used when importable, falling back to the loop when it is not.
    Tests and embedders can also pass an explicit checkpointer.
    """
    kwargs = {
        "literature_search": literature_search,
        "paper_reader": paper_reader,
        "llm": llm,
        "persist": persist,
        "max_wall_s": max_wall_s,
        "max_tool_calls": max_tool_calls,
        "max_repairs": max_repairs,
        "web_search": web_search,
        "source_fetch": source_fetch,
        "limits": limits,
        "context_provider": context_provider,
        "memory_loop": memory_loop,
    }
    if _orchestrator_preference() == "langgraph" and maybe_langgraph_available():
        return ResearchGraph(ctxflow, checkpointer=checkpointer, **kwargs)
    return ResearchWorkflow(ctxflow, **kwargs)
