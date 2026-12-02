"""Bounded coordinator: plan the next research step *with* the researcher.

Rules derive the eligible actions and build every argument; Laya (when installed)
only chooses among them. Each step is one allowlisted tool call through
:class:`ToolHarness`.

Sessions are collaborative by default: the researcher's hypotheses and
guidance (``researchos.collaboration``) shape the candidates, and actions the
project's checkpoint policy marks ``ask`` pause the session
(``awaiting_researcher``) with a proposal the researcher can approve, edit,
reject, swap for an alternative, or answer with new guidance. An
``autonomous`` session skips checkpoints and ends at the first human task, as
the coordinator originally did. Either way the loop stops on done, a budget, a
stop request, repeated failures or no progress.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from researchos.collaboration import CHECKPOINT_ACTIONS
from researchos.guardrails import MAX_RESEARCH_RUN_QUERY_CHARS, guard_query
from researchos.harness import ToolTask
from researchos.project_store import stable_hash
from researchos.report_policy import DEFAULT_REPORT_POLICY, select_report_evidence
from researchos.workspace_views import project_overview

logger = logging.getLogger(__name__)

SELECTORS = ("laya", "rules")
ACTIVE_STATUSES = frozenset({"running"})
# Paused on a checkpoint: resumable (also after a restart) until the researcher
# responds or stops it.
PAUSED_STATUSES = frozenset({"awaiting_researcher"})
# Session lifecycle: a session starts running, may pause for the researcher and
# resume any number of times, and ends in exactly one terminal status.
# Terminal statuses never change again (a new session starts instead).
SESSION_STATUSES = (
    "running", "awaiting_researcher", "done", "waiting_human", "budget_exhausted", "stopped",
    "failed", "no_progress", "interrupted",
)
TERMINAL_STATUSES = frozenset(SESSION_STATUSES) - ACTIVE_STATUSES - PAUSED_STATUSES
SESSION_TRANSITIONS = {
    "running": TERMINAL_STATUSES | PAUSED_STATUSES,
    "awaiting_researcher": frozenset({"running", "stopped"}),
}
RESPONSES = ("approve", "edit", "reject", "choose", "continue", "stop")
# Arguments the researcher may change on a proposal, per action.
EDITABLE_ARGS = {
    "research_run": ("query",),
    "investigate_hypothesis": ("query",),
    "analyze_dataset": ("operation", "params"),
    "test_hypothesis": ("operation", "params"),
    "create_chart": ("spec",),
    "draft_report": ("topic", "template"),
}
MAX_ALTERNATIVES = 6
MAX_ACTIVE_HYPOTHESES = 3
MIN_CLAIMS = 3
MAX_DATASETS = 10
MAX_REPORT_INPUTS = 5
MAX_LAYA_CANDIDATES = 8
MAX_NO_PROGRESS = 2
MAX_CONSECUTIVE_FAILURES = 2
MAX_ACTIVE_SESSIONS = 2
DEFAULT_BUDGETS = {"max_steps": 8, "max_minutes": 30, "max_research_runs": 2}
BUDGET_LIMITS = {"max_steps": (1, 25), "max_minutes": (1, 120), "max_research_runs": (0, 5)}
NUMERIC_DTYPES = frozenset({"integer", "number"})


class CoordinatorError(Exception):
    """A coordinator request cannot be served."""


class CoordinatorBusy(CoordinatorError):
    """The project already has an active session."""


class CoordinatorLimit(CoordinatorError):
    """Too many sessions are active across projects."""


class SessionNotFound(CoordinatorError):
    pass


def transition_session(session: Dict[str, Any], status: str, reason: str) -> bool:
    """Move ``session`` to ``status`` if the lifecycle allows it, recording why.

    Returns ``False`` (and leaves the session unchanged) for an invalid
    transition, for example finishing a session that already ended.
    """
    current = str(session.get("status") or "running")
    if status not in SESSION_STATUSES or status not in SESSION_TRANSITIONS.get(current, frozenset()):
        logger.warning("Ignoring coordinator transition %s -> %s (%s) for %s",
                       current, status, reason, session.get("session_id"))
        return False
    session["status"] = status
    session.setdefault("transitions", []).append(
        {"from": current, "to": status, "reason": reason, "at": time.time()}
    )
    return True


def session_usage(session: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    """Budget actually used by a session, next to its limits."""
    end = session.get("ended_at") or now or time.time()
    steps = session.get("steps") or []
    budgets = session.get("budgets") or DEFAULT_BUDGETS
    paused = float(session.get("paused_seconds") or 0.0)
    if session.get("status") in PAUSED_STATUSES and session.get("paused_at"):
        paused += max(0.0, end - float(session["paused_at"]))
    return {
        "steps": len(steps),
        "max_steps": budgets.get("max_steps"),
        "research_runs": sum(1 for s in steps if s.get("tool") == "research_run"
                             or s.get("action") == "research_run"),
        "max_research_runs": budgets.get("max_research_runs"),
        # Time spent waiting for the researcher does not count against the budget.
        "elapsed_minutes": round(max(0.0, end - float(session.get("started_at") or end) - paused) / 60.0, 2),
        "waiting_minutes": round(paused / 60.0, 2),
        "max_minutes": budgets.get("max_minutes"),
    }


def default_selector_name() -> str:
    value = os.environ.get("RESEARCHOS_COORDINATOR_SELECTOR", "laya").strip().lower()
    return value if value in SELECTORS else "laya"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def normalize_budgets(values: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    budgets = dict(DEFAULT_BUDGETS)
    for key, value in (values or {}).items():
        if key in budgets and value is not None:
            low, high = BUDGET_LIMITS[key]
            budgets[key] = max(low, min(high, int(value)))
    return budgets


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------


def _safe(fn: Callable[[], Any], default: Any) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one broken store must not stop the coordinator
        logger.warning("Coordinator snapshot section failed: %s", exc)
        return default


def build_snapshot(state: Dict[str, Any], project_id: str) -> Dict[str, Any]:
    """Compact, deterministic view of project state; never includes source text."""
    workspace = state["workspace"]
    workstation = state.get("workstation")
    overview = project_overview(workspace, workstation, None, project_id)
    project = overview["project"]
    objective = str(project.get("objective") or "").strip()
    next_milestone = (overview.get("milestones") or {}).get("next") or {}

    analyses: List[Dict[str, Any]] = []
    charts: List[Dict[str, Any]] = []
    datasets: List[Dict[str, Any]] = []
    artifacts: List[Dict[str, Any]] = []
    if workstation is not None:
        analyses = _safe(lambda: workstation.analyses.list(project_id), [])
        charts = _safe(lambda: workstation.charts.list(project_id), [])
        artifacts = _safe(lambda: workstation.artifacts.list(project_id), [])
        manifests = _safe(lambda: workstation.datasets.list(project_id), [])
        for manifest in manifests[:MAX_DATASETS]:
            dataset_id = manifest.get("dataset_id")
            if not dataset_id:
                continue
            version = _safe(lambda: workstation.datasets.version(project_id, dataset_id), {})
            schema = version.get("schema") or []
            datasets.append({
                "dataset_id": dataset_id,
                "name": manifest.get("name") or dataset_id,
                "version": manifest.get("latest_version"),
                "numeric_columns": [c["name"] for c in schema if c.get("dtype") in NUMERIC_DTYPES],
                "categorical_columns": [c["name"] for c in schema if c.get("dtype") == "string"],
                "analysis_ids": [a["analysis_id"] for a in analyses
                                 if (a.get("dataset") or {}).get("dataset_id") == dataset_id],
                "chart_ids": [c["chart_id"] for c in charts
                              if (c.get("dataset") or {}).get("dataset_id") == dataset_id],
            })

    runs = _safe(lambda: workspace.list_runs(project_id=project_id, limit=200), [])
    objective_runs = sum(
        1 for run in runs if objective and str(run.get("query") or "").strip() == objective
    )
    counts = overview["counts"]
    analysis_ids = [a["analysis_id"] for a in analyses if a.get("analysis_id")]
    chart_ids = [c["chart_id"] for c in charts if c.get("chart_id")]
    policy = str(project.get("report_policy") or DEFAULT_REPORT_POLICY)
    selection = _safe(lambda: select_report_evidence(
        project_id, workspace.get_graph(project_id), topic=objective[:500], policy=policy), None)
    if selection is not None:
        report = {**selection.summary(),
                  "eligibility": selection.eligibility(bool(analysis_ids or chart_ids))}
    else:
        report = {"policy": policy, "eligibility": {
            "eligible": False, "reason": "unavailable",
            "message": "Report evidence could not be evaluated.", "pending_review": 0}}
    snapshot = {
        "project_id": project_id,
        "objective": objective,
        "next_milestone": str(next_milestone.get("title") or "") if isinstance(next_milestone, dict) else "",
        "counts": {k: counts.get(k, 0) for k in
                   ("sources", "claims", "datasets", "analyses", "charts", "artifacts", "runs")},
        "claims_by_review": dict(overview.get("claims_by_review") or {}),
        "stale_artifacts": [
            {"artifact_id": s["artifact_id"], "title": s.get("title") or s["artifact_id"]}
            for s in overview.get("stale_artifacts") or []
        ],
        "datasets": datasets,
        "analysis_ids": analysis_ids,
        "chart_ids": chart_ids,
        "artifact_ids": [a["artifact_id"] for a in artifacts if a.get("artifact_id")],
        "objective_runs": objective_runs,
        "report": report,
        "external_search": os.environ.get("RESEARCHOS_EXTERNAL_SEARCH", "auto").strip().lower(),
        "model_enabled": state.get("model_gateway") is not None,
    }
    collaboration = state.get("collaboration")
    if collaboration is not None:
        snapshot["collaboration"] = _safe(lambda: collaboration.snapshot_section(project_id), {})
    snapshot["digest"] = snapshot_digest(snapshot)
    return snapshot


def snapshot_digest(snapshot: Dict[str, Any]) -> str:
    """Hash of the research state only, so a run that adds nothing counts as no progress.

    Researcher input (hypotheses, guidance) is part of the state: new guidance
    is progress the next step should react to.
    """
    counts = snapshot["counts"]
    return stable_hash({
        "objective": snapshot["objective"],
        "counts": {k: v for k, v in counts.items() if k != "runs"},
        "claims_by_review": snapshot["claims_by_review"],
        "stale": [s["artifact_id"] for s in snapshot["stale_artifacts"]],
        "datasets": [(d["dataset_id"], d["version"], len(d["analysis_ids"]), len(d["chart_ids"]))
                     for d in snapshot["datasets"]],
        "artifacts": snapshot["artifact_ids"],
        "collaboration": (snapshot.get("collaboration") or {}).get("digest"),
        "hypothesis_work": [
            (h["hypothesis_id"], h.get("investigated"), h.get("tested"),
             (h.get("assessment") or {}).get("assessed_at"))
            for h in (snapshot.get("collaboration") or {}).get("hypotheses") or []
        ],
    })


def snapshot_text(snapshot: Dict[str, Any], history: Sequence[Dict[str, Any]] = ()) -> str:
    counts = snapshot["counts"]
    review = snapshot["claims_by_review"]
    recent = ", ".join(f"{s['action']}({s['status']})" for s in list(history)[-5:]) or "none"
    collab = snapshot.get("collaboration") or {}
    hypotheses = "; ".join(
        f"{h['statement'][:120]} [{h.get('status')}, p{h.get('priority')}]"
        for h in (collab.get("hypotheses") or [])[:MAX_ACTIVE_HYPOTHESES]
    ) or "none"
    guidance = "; ".join(
        [f"focus: {t}" for t in collab.get("focus") or []]
        + [f"exclude: {t}" for t in collab.get("exclude") or []]
        + [f"instruction: {t}" for t in collab.get("instructions") or []]
    )[:600] or "none"
    return (
        f"OBJECTIVE: {snapshot['objective'][:500]}\n"
        f"NEXT_MILESTONE: {snapshot['next_milestone'][:200] or 'none'}\n"
        f"RESEARCHER_HYPOTHESES: {hypotheses}\n"
        f"RESEARCHER_GUIDANCE: {guidance}\n"
        f"SOURCES: {counts['sources']}\n"
        f"CLAIMS: {counts['claims']} (accepted {review.get('accepted', 0)}, "
        f"unreviewed {review.get('unreviewed', 0)}, rejected {review.get('rejected', 0)})\n"
        f"REPORT_POLICY: {(snapshot.get('report') or {}).get('policy', DEFAULT_REPORT_POLICY)}\n"
        f"DATASETS: {counts['datasets']}; ANALYSES: {counts['analyses']}; CHARTS: {counts['charts']}\n"
        f"REPORTS: {counts['artifacts']}; STALE_REPORTS: {len(snapshot['stale_artifacts'])}\n"
        f"EXTERNAL_SEARCH: {snapshot['external_search']}\n"
        f"RECENT_ACTIONS: {recent}"
    )


# ---------------------------------------------------------------------------
# Action catalog (rules)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ActionCandidate:
    key: str
    action: str
    rationale: str
    kind: str = "auto"  # auto | human | done
    tool: Optional[str] = None
    args: Dict[str, Any] = field(default_factory=dict)
    view: Optional[str] = None
    # Links back to researcher records (for example the hypothesis an action serves).
    meta: Dict[str, Any] = field(default_factory=dict)

    def summary(self) -> Dict[str, Any]:
        out = {"key": self.key, "action": self.action, "kind": self.kind,
               "tool": self.tool, "rationale": self.rationale, "view": self.view}
        if self.meta:
            out["meta"] = dict(self.meta)
        return out


@dataclass
class CandidateContext:
    attempted: set = field(default_factory=set)
    research_runs: int = 0
    max_research_runs: int = DEFAULT_BUDGETS["max_research_runs"]
    # A research run in this session added no claims: more runs have low expected value.
    low_yield: bool = False
    # Filled by :func:`rule_candidates`: actions that are needed but cannot run now.
    blocked: List[Dict[str, Any]] = field(default_factory=list)


def _block(ctx: CandidateContext, action: str, reason: str, message: str, **extra: Any) -> None:
    ctx.blocked.append({"action": action, "status": "blocked", "reason": reason, "message": message, **extra})


def _with_focus(query: str, snapshot: Dict[str, Any]) -> str:
    """Append the researcher's focus terms (not already present) to a query."""
    focus = [t for t in (snapshot.get("collaboration") or {}).get("focus") or []
             if t.lower() not in query.lower()]
    if focus:
        query = f"{query} ({'; '.join(focus)})"
    return query[:MAX_RESEARCH_RUN_QUERY_CHARS]


def _research_query(snapshot: Dict[str, Any], runs_done: int) -> str:
    objective = snapshot["objective"]
    if runs_done and snapshot["next_milestone"]:
        objective = f"{objective} — {snapshot['next_milestone']}"
    return _with_focus(objective[:MAX_RESEARCH_RUN_QUERY_CHARS], snapshot)


def _hypothesis_query(statement: str, direction: str, snapshot: Dict[str, Any]) -> str:
    if direction == "challenge":
        statement = f"{statement} — limitations, failures and contradicting evidence"
    return _with_focus(statement[:MAX_RESEARCH_RUN_QUERY_CHARS], snapshot)


def _open_hypotheses(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    hypotheses = (snapshot.get("collaboration") or {}).get("hypotheses") or []
    return [h for h in hypotheses if h.get("status") == "open"][:MAX_ACTIVE_HYPOTHESES]


def _matched_columns(variables: Sequence[str], columns: Sequence[str]) -> List[str]:
    lookup = {c.lower(): c for c in columns}
    out: List[str] = []
    for variable in variables:
        column = lookup.get(str(variable).lower())
        if column and column not in out:
            out.append(column)
    return out


def _chart_spec(dataset: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if dataset["numeric_columns"]:
        column = dataset["numeric_columns"][0]
        return {"chart_type": "histogram", "dataset_id": dataset["dataset_id"], "x": column,
                "title": f"Distribution of {column}"[:200]}
    if dataset["categorical_columns"]:
        column = dataset["categorical_columns"][0]
        return {"chart_type": "bar", "dataset_id": dataset["dataset_id"], "x": column,
                "aggregate": "count", "title": f"Counts of {column}"[:200]}
    return None


def rule_candidates(snapshot: Dict[str, Any], ctx: CandidateContext) -> List[ActionCandidate]:
    """Eligible actions in priority order; always ends with a ``done`` candidate.

    Actions that are needed but cannot run (for example a report blocked by the
    review policy, or research blocked by its budget) are recorded in
    ``ctx.blocked`` with a reason code instead of being offered.
    """
    pid = snapshot["project_id"]
    objective = snapshot["objective"]
    counts = snapshot["counts"]
    ctx.blocked.clear()
    out: List[ActionCandidate] = []

    def add(candidate: ActionCandidate) -> None:
        if candidate.key not in ctx.attempted:
            out.append(candidate)

    if not objective:
        return [ActionCandidate(
            "set_objective", "set_objective", "The project has no research objective yet.",
            kind="human", view="overview")]
    verdict = guard_query(objective[:MAX_RESEARCH_RUN_QUERY_CHARS])
    if not verdict.allowed:
        return [ActionCandidate(
            "set_objective", "set_objective",
            f"The objective cannot be used as a research query: {verdict.reason}",
            kind="human", view="overview")]

    for stale in snapshot["stale_artifacts"]:
        add(ActionCandidate(
            f"rebuild_report:{stale['artifact_id']}", "rebuild_report",
            f"Report '{stale['title']}' is stale; refresh its inputs and rebuild it.",
            tool="artifact_build",
            args={"project_id": pid, "artifact_id": stale["artifact_id"], "refresh_inputs": True}))

    claims_short = counts["claims"] < MIN_CLAIMS
    wants_research = claims_short or (snapshot["objective_runs"] == 0 and ctx.research_runs == 0)
    if wants_research and ctx.research_runs >= ctx.max_research_runs:
        _block(ctx, "research_run", "budget_max_research_runs",
               f"The session's research-run budget ({ctx.max_research_runs}) is used up.")
    elif wants_research and ctx.low_yield:
        _block(ctx, "research_run", "low_yield",
               "The last research run added no new claims; another run is unlikely to help.")
    elif wants_research:
        query = _research_query(snapshot, ctx.research_runs)
        reason = (f"Only {counts['claims']} claim(s) so far; gather evidence for the objective."
                  if claims_short else "The objective has not been researched yet.")
        add(ActionCandidate(
            f"research_run:{stable_hash(query, length=10)}", "research_run", reason,
            tool="research_run", args={"project_id": pid, "query": query}))

    # Researcher hypotheses: look for supporting and challenging evidence.
    hypotheses = _open_hypotheses(snapshot)
    research_blocked = False
    for hypothesis in hypotheses:
        hid = hypothesis["hypothesis_id"]
        for direction in ("support", "challenge"):
            if direction in (hypothesis.get("investigated") or []):
                continue
            key = f"investigate_hypothesis:{hid}:{direction}"
            if key in ctx.attempted:
                continue
            if ctx.research_runs >= ctx.max_research_runs or ctx.low_yield:
                if not research_blocked:
                    research_blocked = True
                    if ctx.low_yield:
                        _block(ctx, "investigate_hypothesis", "low_yield",
                               "The last research run added no new claims; hypothesis searches are paused.")
                    else:
                        _block(ctx, "investigate_hypothesis", "budget_max_research_runs",
                               f"The session's research-run budget ({ctx.max_research_runs}) is used up "
                               "before every hypothesis was investigated.")
                continue
            query = _hypothesis_query(hypothesis["statement"], direction, snapshot)
            if not guard_query(query).allowed:
                continue
            what = "supporting " if direction == "support" else "challenging (counter-)"
            add(ActionCandidate(
                key, "investigate_hypothesis",
                f"Search for {what}evidence on your hypothesis: \"{hypothesis['statement'][:160]}\".",
                tool="research_run", args={"project_id": pid, "query": query},
                meta={"hypothesis_id": hid, "direction": direction}))

    # Hypotheses naming dataset columns: propose a rank correlation test.
    for hypothesis in hypotheses:
        hid = hypothesis["hypothesis_id"]
        for dataset in snapshot["datasets"]:
            if dataset["dataset_id"] in (hypothesis.get("tested") or []):
                continue
            columns = _matched_columns(hypothesis.get("variables") or [], dataset["numeric_columns"])
            if len(columns) < 2:
                continue
            add(ActionCandidate(
                f"test_hypothesis:{hid}:{dataset['dataset_id']}", "test_hypothesis",
                f"Dataset '{dataset['name']}' has the hypothesis variables {', '.join(columns)}; "
                "test their association (Spearman correlation).",
                tool="dataset_analyze",
                args={"project_id": pid, "dataset_id": dataset["dataset_id"], "operation": "correlation",
                      "params": {"columns": columns, "method": "spearman"}},
                meta={"hypothesis_id": hid, "dataset_id": dataset["dataset_id"], "columns": columns}))

    for dataset in snapshot["datasets"]:
        if dataset["analysis_ids"]:
            continue
        operation = "describe" if dataset["numeric_columns"] else "missing_summary"
        add(ActionCandidate(
            f"analyze_dataset:{dataset['dataset_id']}", "analyze_dataset",
            f"Dataset '{dataset['name']}' has no analysis yet; run {operation}.",
            tool="dataset_analyze",
            args={"project_id": pid, "dataset_id": dataset["dataset_id"], "operation": operation}))

    for dataset in snapshot["datasets"]:
        if not dataset["analysis_ids"] or dataset["chart_ids"]:
            continue
        spec = _chart_spec(dataset)
        if spec is None:
            continue
        add(ActionCandidate(
            f"create_chart:{dataset['dataset_id']}", "create_chart",
            f"Dataset '{dataset['name']}' is analysed but has no chart; plot {spec['x']}.",
            tool="create_chart", args={"project_id": pid, "spec": spec}))

    # Hypotheses with new evidence since their last assessment: link it and propose a verdict.
    for hypothesis in hypotheses:
        if not (hypothesis.get("investigated") or hypothesis.get("tested")):
            continue
        assessment = hypothesis.get("assessment") or {}
        if assessment and assessment.get("claims_seen") == counts["claims"]:
            continue
        hid = hypothesis["hypothesis_id"]
        add(ActionCandidate(
            f"assess_hypothesis:{hid}:{counts['claims']}", "assess_hypothesis",
            f"Weigh the evidence for and against your hypothesis \"{hypothesis['statement'][:160]}\" "
            "and propose a verdict for you to confirm.",
            tool="hypothesis_assess",
            args={"project_id": pid, "hypothesis_id": hid, "claims_seen": counts["claims"]},
            meta={"hypothesis_id": hid}))

    if not snapshot["artifact_ids"]:
        report = snapshot.get("report") or {}
        policy = report.get("policy") or DEFAULT_REPORT_POLICY
        verdict = report.get("eligibility") or {}
        if verdict.get("eligible"):
            pending = int(report.get("provisional") or 0)
            rationale = (
                f"Evidence is ready; compose a cited report ({report.get('claims', 0)} claim(s) from "
                f"{report.get('sources', 0)} source(s), policy {policy})."
            )
            if pending:
                rationale += f" {pending} unreviewed claim(s) will be flagged as pending verification."
            add(ActionCandidate(
                "draft_report", "draft_report", rationale,
                tool="document_compose",
                args={"project_id": pid, "topic": objective[:500], "template": "literature_review",
                      "analysis_ids": snapshot["analysis_ids"][:MAX_REPORT_INPUTS],
                      "chart_ids": snapshot["chart_ids"][:MAX_REPORT_INPUTS], "build": True,
                      "policy": policy}))
        elif verdict.get("reason") == "review_policy":
            message = str(verdict.get("message") or "Relevant claims need review.")
            _block(ctx, "draft_report", "review_policy", message,
                   pending_review=int(verdict.get("pending_review") or 0), policy=policy)
            out_review = ActionCandidate(
                "review_claims", "review_claims",
                f"{message} Review the prioritized claims in the Evidence view.",
                kind="human", view="evidence")
            add(out_review)
        else:
            _block(ctx, "draft_report", str(verdict.get("reason") or "no_evidence"),
                   str(verdict.get("message") or "There is no evidence to report on yet."), policy=policy)

    for hypothesis in hypotheses:
        assessment = hypothesis.get("assessment") or {}
        if assessment.get("verdict") not in ("supported", "refuted", "inconclusive"):
            continue
        hid = hypothesis["hypothesis_id"]
        add(ActionCandidate(
            f"review_hypothesis:{hid}:{assessment.get('assessed_at')}", "review_hypothesis",
            f"The evidence suggests your hypothesis \"{hypothesis['statement'][:160]}\" is "
            f"{assessment['verdict']}. Confirm, change or park it in the Hypotheses view.",
            kind="human", view="hypotheses", meta={"hypothesis_id": hid}))

    out.append(ActionCandidate("done", "done", "No further automatic steps are needed.", kind="done"))
    return out


# ---------------------------------------------------------------------------
# Selectors
# ---------------------------------------------------------------------------


@dataclass
class Selection:
    candidate: ActionCandidate
    selector: str
    fallback_reason: Optional[str] = None
    confidence: Optional[float] = None
    stop: bool = False

    def to_dict(self, candidates: Sequence[ActionCandidate]) -> Dict[str, Any]:
        return {"selector": self.selector, "fallback_reason": self.fallback_reason,
                "confidence": self.confidence, "stop": self.stop, "chosen": self.candidate.key,
                "candidates": [c.key for c in candidates]}


class RuleSelector:
    name = "rules"

    def select(self, snapshot: Dict[str, Any], candidates: Sequence[ActionCandidate],
               history: Sequence[Dict[str, Any]] = ()) -> Selection:
        return Selection(candidates[0], "rules")


class LayaActionSelector:
    """One Laya call per step, choosing among rule-eligible automatic actions."""

    name = "laya"

    def __init__(self, router: Any = None, *, min_confidence: Optional[float] = None,
                 timeout_s: Optional[float] = None, model_name: str = "english",
                 max_input_tokens: int = 1024) -> None:
        self._router = router
        self._router_name = str(getattr(router, "name", "laya")) if router is not None else None
        self.min_confidence = (min_confidence if min_confidence is not None
                               else _env_float("RESEARCHOS_COORDINATOR_LAYA_MIN_CONFIDENCE", 0.5))
        self.timeout_s = (timeout_s if timeout_s is not None
                          else _env_float("RESEARCHOS_COORDINATOR_LAYA_TIMEOUT", 30.0))
        self.model_name = model_name
        self.max_input_tokens = max_input_tokens
        self._lock = threading.Lock()
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="laya-coord")

    def _resolve_router(self) -> tuple:
        with self._lock:
            if self._router is None:
                from ctxflow.laya_selector import default_router

                self._router, self._router_name = default_router()
            return self._router, self._router_name

    def select(self, snapshot: Dict[str, Any], candidates: Sequence[ActionCandidate],
               history: Sequence[Dict[str, Any]] = ()) -> Selection:
        from ctxflow.laya_selector import _answer_confidence, _answer_value

        top = candidates[0]
        if top.kind != "auto":
            return Selection(top, "rules", "checkpoint" if top.kind == "human" else "no_auto_actions")
        auto = [c for c in candidates if c.kind == "auto"][:MAX_LAYA_CANDIDATES]
        if len(auto) == 1:
            return Selection(top, "rules", "single_candidate")
        try:
            router, router_name = self._resolve_router()
        except Exception as exc:  # noqa: BLE001 - Laya is advisory
            logger.warning("Laya router unavailable: %s", exc)
            return Selection(top, "rules", "laya_unavailable")
        if router_name == "heuristic":
            return Selection(top, "rules", "laya_unavailable")

        criteria = {c.key: f"{c.action}: {c.rationale}"[:300] for c in auto}
        criteria["stop"] = "Stop: the objective is adequately served for now."
        questions = {"next_action": {
            "type": "choice",
            "instructions": "Which single next step best advances the research objective?",
            "criteria": criteria,
        }}
        state_text = snapshot_text(snapshot, history)
        future = self._executor.submit(
            router.predict, state_text, questions, model=self.model_name, max_len=self.max_input_tokens)
        try:
            result = future.result(timeout=self.timeout_s)
        except concurrent.futures.TimeoutError:
            return Selection(top, "rules", "laya_timeout")
        except Exception as exc:  # noqa: BLE001 - Laya is advisory
            logger.warning("Laya action selection failed: %s", exc)
            return Selection(top, "rules", "laya_error")

        answer = str(_answer_value(result, "next_action", "") or "")
        confidence = _answer_confidence(result, "next_action")
        if answer not in criteria:
            return Selection(top, "rules", "laya_invalid_answer", confidence)
        if confidence < self.min_confidence:
            return Selection(top, "rules", "laya_low_confidence", confidence)
        if answer == "stop":
            return Selection(top, "laya", None, confidence, stop=True)
        chosen = next(c for c in auto if c.key == answer)
        return Selection(chosen, "laya", None, confidence)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


def _summarize(tool: Optional[str], data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    keys = {
        "research_run": ("run_id", "status", "success", "cited_nodes", "graph_nodes", "errors"),
        "dataset_analyze": ("analysis_id", "operation", "status", "warnings"),
        "create_chart": ("chart_id", "status", "warnings"),
        "document_compose": ("artifact_id", "status", "title", "compose_warnings"),
        "artifact_build": ("artifact_id", "status"),
        "hypothesis_assess": ("hypothesis_id", "status", "verdict", "supports", "contradicts", "related",
                              "method", "warnings"),
    }.get(tool or "", ("status",))
    summary = {k: data[k] for k in keys if k in data}
    for key in ("warnings", "compose_warnings", "errors"):
        if isinstance(summary.get(key), list):
            summary[key] = [str(item)[:200] for item in summary[key][:5]]
    return summary


def _step_failed(data: Any) -> Optional[str]:
    """Tools that report failure in their payload rather than raising."""
    if not isinstance(data, dict):
        return None
    if data.get("success") is False:
        errors = data.get("errors") or []
        return str(errors[0])[:300] if errors else f"Tool reported status {data.get('status')!r}."
    if str(data.get("status") or "").lower() in ("failed", "error", "cancelled"):
        return f"Tool reported status {data.get('status')!r}."
    return None


@dataclass
class _Active:
    session: Dict[str, Any]
    cancel: threading.Event
    token: str
    thread: Optional[threading.Thread] = None
    # Loop state that survives a pause for the researcher.
    attempted: set = field(default_factory=set)
    unchanged: int = 0
    failures: int = 0
    # Set by a researcher response: run this candidate key next (optionally with edited args).
    approved: Optional[Dict[str, Any]] = None


class CoordinatorManager:
    """Owns coordinator sessions: one live session per project, persisted after every step."""

    def __init__(self, state: Dict[str, Any], *, laya_selector: Optional[LayaActionSelector] = None,
                 max_active: int = MAX_ACTIVE_SESSIONS) -> None:
        self.state = state
        self.max_active = max_active
        self._laya = laya_selector
        self._rules = RuleSelector()
        self._lock = threading.RLock()
        self._active: Dict[str, _Active] = {}
        self._tokens: Dict[str, threading.Event] = {}

    # -- selectors / storage ------------------------------------------------

    def selector(self, name: Optional[str]) -> Any:
        if (name or default_selector_name()) == "rules":
            return self._rules
        with self._lock:
            if self._laya is None:
                self._laya = LayaActionSelector()
            return self._laya

    def _dir(self, project_id: str) -> Any:
        return self.state["workstation"].store.kind_dir(project_id, "coordinator")

    def _save(self, session: Dict[str, Any]) -> None:
        try:
            store = self.state["workstation"].store
            store.write_json(self._dir(session["project_id"]) / f"{session['session_id']}.json", session)
        except Exception:  # noqa: BLE001 - keep running; status is also in memory and activity
            logger.exception("Could not persist coordinator session %s", session.get("session_id"))

    def _log(self, project_id: str, kind: str, data: Dict[str, Any], actor: str = "coordinator") -> None:
        activity = self.state.get("activity")
        if activity is None:
            return
        try:
            activity.record(project_id, kind, data, actor=actor)
        except Exception:  # noqa: BLE001 - activity is best-effort
            logger.warning("Could not record %s activity", kind)

    def cancel_event_for(self, token: str) -> Optional[threading.Event]:
        with self._lock:
            return self._tokens.get(token)

    def _running_count(self) -> int:
        return sum(1 for a in self._active.values() if a.session.get("status") in ACTIVE_STATUSES)

    def _load(self, project_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        from researchos.project_store import StoreError, safe_key

        try:
            key = safe_key(session_id, label="session_id")
        except StoreError as exc:
            raise SessionNotFound(str(exc)) from None
        record = self.state["workstation"].store.read_json(self._dir(project_id) / f"{key}.json")
        return record if isinstance(record, dict) else None

    # -- preview ------------------------------------------------------------

    def preview(self, project_id: str, selector: Optional[str] = None) -> Dict[str, Any]:
        """What the coordinator would do if a session started now (not a session's state)."""
        snapshot = build_snapshot(self.state, project_id)
        ctx = CandidateContext()
        candidates = rule_candidates(snapshot, ctx)
        selection = self.selector(selector).select(snapshot, candidates)
        return {
            "project_id": project_id,
            "selector": selector or default_selector_name(),
            "computed_at": time.time(),
            "next": selection.candidate.summary(),
            "checkpoint": _checkpoint_mode(selection.candidate, snapshot),
            "selection": selection.to_dict(candidates),
            "candidates": [c.summary() for c in candidates],
            "blocked": list(ctx.blocked),
            "report": snapshot.get("report") or {},
            "snapshot": {k: v for k, v in snapshot.items() if k != "datasets"},
        }

    # -- lifecycle ----------------------------------------------------------

    def start(self, project_id: str, *, budgets: Optional[Dict[str, Any]] = None,
              selector: Optional[str] = None, autonomous: bool = False) -> Dict[str, Any]:
        selector_name = selector or default_selector_name()
        if selector_name not in SELECTORS:
            raise CoordinatorError(f"selector must be one of {', '.join(SELECTORS)}.")
        with self._lock:
            current = self._active.get(project_id)
            if current is not None and current.session.get("status") in TERMINAL_STATUSES:
                # Finished; its thread just has not unregistered it yet.
                self._active.pop(project_id, None)
                self._tokens.pop(current.token, None)
                current = None
            if current is not None:
                if current.session.get("status") in PAUSED_STATUSES:
                    raise CoordinatorBusy(
                        "A coordinator session is waiting for your decision; respond to it or stop it first.")
                raise CoordinatorBusy("A coordinator session is already running for this project.")
            if self._running_count() >= self.max_active:
                raise CoordinatorLimit("Too many coordinator sessions are running; try again later.")
            self._supersede_paused(project_id)
            session = {
                "session_id": "co-" + uuid.uuid4().hex[:12],
                "project_id": project_id,
                "status": "running",
                "stop_reason": None,
                "selector": selector_name,
                "autonomous": bool(autonomous),
                "budgets": normalize_budgets(budgets),
                "started_at": time.time(),
                "ended_at": None,
                "steps": [],
                "needs": None,
                "error": None,
                "transitions": [],
                "decision": None,
                "proposal": None,
                "paused_at": None,
                "paused_seconds": 0.0,
                "attempted": [],
                "approved_actions": [],
                "researcher_decisions": [],
                "researcher_inputs": [],
            }
            active = _Active(session=session, cancel=threading.Event(), token=uuid.uuid4().hex)
            self._active[project_id] = active
            self._tokens[active.token] = active.cancel
        self._save(session)
        self._log(project_id, "coordinator_started", {
            "session_id": session["session_id"], "selector": selector_name, "budgets": session["budgets"],
            "autonomous": session["autonomous"]})
        self._spawn(active)
        return self._copy(session)

    def _spawn(self, active: _Active) -> None:
        self._prepare_thread(active).start()

    def _prepare_thread(self, active: _Active) -> threading.Thread:
        thread = threading.Thread(target=self._run, args=(active,), daemon=True,
                                  name=f"coordinator-{active.session['session_id']}")
        active.thread = thread
        return thread

    def _supersede_paused(self, project_id: str) -> None:
        """A paused session left over from a previous process ends when a new one starts."""
        store = self.state["workstation"].store
        for record in store.iter_json(self._dir(project_id)):
            if record.get("status") in PAUSED_STATUSES:
                if transition_session(record, "stopped", "superseded"):
                    record.update(stop_reason="superseded", ended_at=time.time(), proposal=None)
                    self._save(record)

    def stop(self, project_id: str, session_id: str) -> Dict[str, Any]:
        with self._lock:
            active = self._active.get(project_id)
            if active is not None and active.session["session_id"] == session_id:
                if active.session.get("status") in PAUSED_STATUSES:
                    self._end_paused(active, "stop_requested")
                    return self._copy(active.session)
                active.cancel.set()
                return self._copy(active.session)
        record = self._load(project_id, session_id)
        if record is not None and record.get("status") in PAUSED_STATUSES:
            if transition_session(record, "stopped", "stop_requested"):
                record.update(stop_reason="stop_requested", ended_at=time.time(), proposal=None)
                self._save(record)
        return self.get(project_id, session_id)

    def _end_paused(self, active: _Active, reason: str) -> None:
        session = active.session
        with self._lock:
            if not transition_session(session, "stopped", reason):
                return
            self._unpause_clock(session)
            session.update(stop_reason=reason, ended_at=time.time(), proposal=None)
            session["usage"] = session_usage(session)
            self._active.pop(session["project_id"], None)
            self._tokens.pop(active.token, None)
        self._save(session)
        self._log(session["project_id"], "coordinator_stopped", {
            "session_id": session["session_id"], "status": "stopped", "reason": reason,
            "steps": len(session["steps"])})

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._lock:
            actives = list(self._active.values())
        for active in actives:
            active.cancel.set()
        for active in actives:
            if active.thread is not None:
                active.thread.join(timeout)

    def wait(self, project_id: str, timeout: float = 30.0) -> None:
        """Block until the project's session ends or pauses (tests and CLI)."""
        with self._lock:
            active = self._active.get(project_id)
        if active is not None and active.thread is not None:
            active.thread.join(timeout)

    # -- researcher responses -------------------------------------------------

    def _restore_paused(self, project_id: str, session_id: str) -> _Active:
        """Rebuild a paused session persisted by a previous process."""
        record = self._load(project_id, session_id)
        if record is None:
            raise SessionNotFound(f"Coordinator session {session_id!r} not found.")
        if record.get("status") not in PAUSED_STATUSES:
            raise CoordinatorError("This session is not waiting for a decision.")
        for key in ("researcher_decisions", "researcher_inputs", "attempted", "approved_actions", "steps"):
            record.setdefault(key, [])
        active = _Active(session=record, cancel=threading.Event(), token=uuid.uuid4().hex,
                         attempted=set(record.get("attempted") or []))
        self._active[project_id] = active
        self._tokens[active.token] = active.cancel
        return active

    def respond(self, project_id: str, session_id: str, response: Dict[str, Any]) -> Dict[str, Any]:
        """Apply the researcher's decision on a paused session's proposal and resume it.

        ``response`` has ``decision`` (one of :data:`RESPONSES`) plus, depending
        on it, ``args`` (edit), ``alternative_key`` (choose), ``reason`` and an
        optional ``guidance`` ``{kind, text}`` stored for the rest of the project.
        """
        decision = str(response.get("decision") or "").strip().lower()
        if decision not in RESPONSES:
            raise CoordinatorError(f"decision must be one of {', '.join(RESPONSES)}.")
        guidance = response.get("guidance") or None
        with self._lock:
            active = self._active.get(project_id)
            if active is None or active.session["session_id"] != session_id:
                if active is not None:
                    raise CoordinatorBusy("Another coordinator session is active for this project.")
                active = self._restore_paused(project_id, session_id)
            session = active.session
            if session.get("status") not in PAUSED_STATUSES:
                raise CoordinatorError("This session is not waiting for a decision.")
            proposal = session.get("proposal") or {}
            expected = response.get("proposal_id")
            if expected and expected != proposal.get("proposal_id"):
                raise CoordinatorError("That proposal is no longer current; reload the session.")
            if decision != "stop" and self._running_count() >= self.max_active:
                raise CoordinatorLimit("Too many coordinator sessions are running; try again later.")
            record = self._apply_response(active, proposal, decision, response)

        if guidance:
            self._add_guidance(project_id, session, guidance)
        self._log(project_id, "researcher_decision", {
            "session_id": session_id, **{k: v for k, v in record.items() if k != "at"}}, actor="researcher")
        if decision == "stop":
            self._end_paused(active, "researcher_stopped")
            return self._copy(session)

        with self._lock:
            transition_session(session, "running", f"researcher_{decision}")
            self._unpause_clock(session)
            session["proposal"] = None
            session["needs"] = None
            session["attempted"] = sorted(active.attempted)
            # Assigned under the lock so the paused thread's cleanup sees it was resumed.
            thread = self._prepare_thread(active)
        self._save(session)
        thread.start()
        return self._copy(session)

    def _apply_response(self, active: _Active, proposal: Dict[str, Any], decision: str,
                        response: Dict[str, Any]) -> Dict[str, Any]:
        session = active.session
        kind = proposal.get("kind")
        key = proposal.get("key")
        record: Dict[str, Any] = {"at": time.time(), "proposal_id": proposal.get("proposal_id"),
                                  "key": key, "action": proposal.get("action"), "decision": decision}
        reason = str(response.get("reason") or "").strip()[:500]
        if reason:
            record["reason"] = reason
        if decision in ("approve", "edit", "reject", "choose") and kind != "action":
            raise CoordinatorError("This step is a task for you; answer it with 'continue' or 'stop'.")
        if decision == "approve":
            active.approved = {"key": key, "args": None}
        elif decision == "edit":
            args = _validated_edit(proposal, response.get("args"))
            active.approved = {"key": key, "args": args}
            record["args"] = dict(args)
        elif decision == "reject":
            active.attempted.add(key)
        elif decision == "choose":
            alternative = str(response.get("alternative_key") or "")
            if alternative not in {a.get("key") for a in proposal.get("alternatives") or []}:
                raise CoordinatorError("alternative_key must be one of the proposal's alternatives.")
            active.approved = {"key": alternative, "args": None}
            record["alternative_key"] = alternative
        elif decision == "continue" and kind == "human":
            # The researcher handled (or deferred) the task; do not ask again this session.
            active.attempted.add(key)
        if decision in ("approve", "edit") and proposal.get("checkpoint_key"):
            approved = set(session.get("approved_actions") or [])
            approved.add(proposal["checkpoint_key"])
            session["approved_actions"] = sorted(approved)
        session.setdefault("researcher_decisions", []).append(record)
        return record

    def _add_guidance(self, project_id: str, session: Dict[str, Any], guidance: Dict[str, Any]) -> None:
        collaboration = self.state.get("collaboration")
        if collaboration is None:
            raise CoordinatorError("Researcher guidance is not available in this deployment.")
        entry = collaboration.add_guidance(project_id, kind=str(guidance.get("kind") or "instruction"),
                                           text=str(guidance.get("text") or ""),
                                           session_id=session["session_id"])
        with self._lock:
            session.setdefault("researcher_inputs", []).append(
                {"at": entry["created_at"], "type": "guidance", "guidance_id": entry["guidance_id"],
                 "kind": entry["kind"], "text": entry["text"]})
        self._save(session)

    def add_input(self, project_id: str, session_id: str, entry: Dict[str, Any]) -> Dict[str, Any]:
        """Record researcher input (guidance, hypothesis, note) given while a session is live.

        The input itself is stored by the caller; the next loop iteration sees it
        through the project snapshot. Recording it on the session keeps the
        timeline of who steered what.
        """
        with self._lock:
            active = self._active.get(project_id)
            if active is None or active.session["session_id"] != session_id:
                raise CoordinatorError("This session is not live; your input was saved to the project.")
            active.session.setdefault("researcher_inputs", []).append({"at": time.time(), **entry})
            session = active.session
        self._save(session)
        return self._copy(session)

    @staticmethod
    def _unpause_clock(session: Dict[str, Any]) -> None:
        if session.get("paused_at"):
            session["paused_seconds"] = float(session.get("paused_seconds") or 0.0) + max(
                0.0, time.time() - float(session["paused_at"]))
            session["paused_at"] = None

    # -- reads --------------------------------------------------------------

    @staticmethod
    def _copy(session: Dict[str, Any]) -> Dict[str, Any]:
        return {**session, "steps": [dict(s) for s in session["steps"]],
                "transitions": [dict(t) for t in session.get("transitions") or []],
                "researcher_decisions": [dict(d) for d in session.get("researcher_decisions") or []],
                "researcher_inputs": [dict(d) for d in session.get("researcher_inputs") or []],
                "usage": session_usage(session)}

    def _mark_interrupted(self, session: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            active = self._active.get(session["project_id"])
            if active is not None and active.session["session_id"] == session["session_id"]:
                return self._copy(active.session)
        if session.get("status") in ACTIVE_STATUSES:
            session = {**session, "transitions": list(session.get("transitions") or [])}
            transition_session(session, "interrupted", "server_restart")
            session.update(stop_reason="server_restart", ended_at=session.get("ended_at") or time.time())
            self._save(session)
        return {**session, "usage": session_usage(session)}

    def get(self, project_id: str, session_id: str) -> Dict[str, Any]:
        with self._lock:
            active = self._active.get(project_id)
            if active is not None and active.session["session_id"] == session_id:
                return self._copy(active.session)
        record = self._load(project_id, session_id)
        if record is None:
            raise SessionNotFound(f"Coordinator session {session_id!r} not found.")
        return self._mark_interrupted(record)

    def list(self, project_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        store = self.state["workstation"].store
        records = [r for r in store.iter_json(self._dir(project_id)) if isinstance(r, dict)]
        records.sort(key=lambda r: r.get("started_at") or 0, reverse=True)
        return [self._mark_interrupted(r) for r in records[:limit]]

    # -- loop ---------------------------------------------------------------

    def _finish(self, active: _Active, status: str, reason: str, *, needs: Optional[Dict[str, Any]] = None,
                error: Optional[str] = None) -> None:
        session = active.session
        with self._lock:
            if not transition_session(session, status, reason):
                return
            session.update(stop_reason=reason, needs=needs, error=error, ended_at=time.time(), proposal=None)
            session["attempted"] = sorted(active.attempted)
            session["usage"] = session_usage(session)
        self._save(session)
        self._log(session["project_id"], "coordinator_stopped", {
            "session_id": session["session_id"], "status": status, "reason": reason,
            "steps": len(session["steps"]), "needs": needs, "error": error})

    def _pause(self, active: _Active, proposal: Dict[str, Any], reason: str) -> None:
        session = active.session
        with self._lock:
            if not transition_session(session, "awaiting_researcher", reason):
                return
            session.update(proposal=proposal, paused_at=time.time(), attempted=sorted(active.attempted),
                           needs={"kind": proposal.get("action"), "message": proposal.get("rationale"),
                                  "view": proposal.get("view"), "blocked": proposal.get("blocked") or [],
                                  "proposal_id": proposal["proposal_id"]})
            session["usage"] = session_usage(session)
        self._save(session)
        self._log(session["project_id"], "coordinator_checkpoint", {
            "session_id": session["session_id"], "proposal_id": proposal["proposal_id"],
            "action": proposal.get("action"), "key": proposal.get("key"), "kind": proposal.get("kind")})

    def _run(self, active: _Active) -> None:
        session = active.session
        project_id = session["project_id"]
        try:
            self._loop(active)
        except Exception as exc:  # noqa: BLE001 - a crashed loop must still end the session
            logger.exception("Coordinator session %s crashed", session["session_id"])
            self._finish(active, "failed", "error", error=str(exc)[:500])
        finally:
            with self._lock:
                # A paused session stays registered so the researcher can resume it, and a
                # session resumed by another thread is no longer this thread's to clean up.
                if (session.get("status") not in PAUSED_STATUSES
                        and active.thread is threading.current_thread()
                        and self._active.get(project_id) is active):
                    self._active.pop(project_id, None)
                    self._tokens.pop(active.token, None)

    def _loop(self, active: _Active) -> None:
        session = active.session
        project_id = session["project_id"]
        budgets = session["budgets"]
        selector = self.selector(session["selector"])
        harness = self.state["tool_harness"]
        autonomous = bool(session.get("autonomous"))

        while True:
            deadline = (session["started_at"] + budgets["max_minutes"] * 60
                        + float(session.get("paused_seconds") or 0.0))
            if active.cancel.is_set():
                return self._finish(active, "stopped", "stop_requested")
            if len(session["steps"]) >= budgets["max_steps"]:
                return self._finish(active, "budget_exhausted", "max_steps")
            if time.time() >= deadline:
                return self._finish(active, "budget_exhausted", "max_minutes")

            snapshot = build_snapshot(self.state, project_id)
            research_runs = sum(1 for s in session["steps"] if s.get("tool") == "research_run")
            low_yield = any(
                s.get("tool") == "research_run" and s["status"] == "completed" and s.get("claims_added") == 0
                for s in session["steps"]
            )
            ctx = CandidateContext(attempted=active.attempted, research_runs=research_runs,
                                   max_research_runs=budgets["max_research_runs"], low_yield=low_yield)
            candidates = rule_candidates(snapshot, ctx)
            approved, active.approved = active.approved, None
            chosen_by_researcher = None
            if approved:
                chosen_by_researcher = next((c for c in candidates if c.key == approved["key"]), None)
                if chosen_by_researcher is None:
                    self._log(project_id, "coordinator_approval_dropped", {
                        "session_id": session["session_id"], "key": approved["key"],
                        "reason": "The approved step is no longer eligible after the project changed."})
            if chosen_by_researcher is not None:
                selection = Selection(chosen_by_researcher, "researcher")
            else:
                selection = selector.select(snapshot, candidates, session["steps"])
            chosen = selection.candidate
            decision = {**selection.to_dict(candidates), "blocked": list(ctx.blocked),
                        "report": snapshot.get("report") or {}, "digest": snapshot["digest"],
                        "at": time.time()}
            with self._lock:
                session["decision"] = decision
            if selection.stop:
                return self._finish(active, "done", "laya_stop")
            if chosen.kind == "done":
                reasons = {b["reason"] for b in ctx.blocked}
                if reasons & {"budget_max_research_runs", "low_yield"}:
                    # Work remains but cannot run: say so instead of reporting "done".
                    exhausted = "budget_max_research_runs" in reasons
                    needs = {"kind": "blocked", "view": "overview", "blocked": list(ctx.blocked),
                             "message": "; ".join(b["message"] for b in ctx.blocked)}
                    return self._finish(active, "budget_exhausted" if exhausted else "no_progress",
                                        "max_research_runs" if exhausted else "low_yield", needs=needs)
                return self._finish(active, "done", "nothing_to_do")
            if chosen.kind == "human":
                if autonomous:
                    needs = {"kind": chosen.action, "message": chosen.rationale, "view": chosen.view,
                             "blocked": list(ctx.blocked)}
                    return self._finish(active, "waiting_human", chosen.action, needs=needs)
                return self._pause(active, _proposal(chosen, candidates, ctx, selection, None),
                                   f"researcher_task:{chosen.action}")
            mode = _checkpoint_mode(chosen, snapshot)
            if (not autonomous and chosen_by_researcher is None
                    and _needs_approval(mode, chosen, session.get("approved_actions") or [])):
                return self._pause(active, _proposal(chosen, candidates, ctx, selection, mode),
                                   f"checkpoint:{chosen.action}")
            if active.cancel.is_set():
                return self._finish(active, "stopped", "stop_requested")

            active.attempted.add(chosen.key)
            args = dict(chosen.args)
            if chosen_by_researcher is not None and approved.get("args"):
                # Edited fields only; project_id and other fixed args come from the rules.
                args.update({k: v for k, v in approved["args"].items() if k != "project_id"})
            run_args = dict(args)
            if chosen.tool == "research_run":
                run_args["cancel_token"] = active.token
            step_no = len(session["steps"]) + 1
            started = time.time()
            try:
                result = asyncio.run(harness.run([ToolTask(f"step-{step_no}", chosen.tool, run_args)]))
                task = result.tasks[0]
                data, error = task.data, (None if task.success else task.error or "Tool failed.")
            except Exception as exc:  # noqa: BLE001 - a bad plan is a failed step, not a crash
                data, error = None, str(exc)
            error = error or _step_failed(data)
            after = build_snapshot(self.state, project_id)
            step = {
                "n": step_no,
                "key": chosen.key,
                "action": chosen.action,
                "tool": chosen.tool,
                "args": {k: v for k, v in args.items() if k != "project_id"},
                "rationale": chosen.rationale,
                "selection": selection.to_dict(candidates),
                "blocked": list(ctx.blocked),
                "status": "failed" if error else "completed",
                "error": str(error)[:500] if error else None,
                "result": _summarize(chosen.tool, data),
                "started_at": started,
                "duration_ms": round((time.time() - started) * 1000, 1),
                "digest_before": snapshot["digest"],
                "digest_after": after["digest"],
                "claims_added": after["counts"]["claims"] - snapshot["counts"]["claims"],
            }
            if chosen.meta:
                step["meta"] = dict(chosen.meta)
            if chosen_by_researcher is not None:
                step["approved_by"] = "researcher"
            self._record_hypothesis_work(project_id, chosen, args, step, data)
            with self._lock:
                session["steps"].append(step)
                session["attempted"] = sorted(active.attempted)
                session["usage"] = session_usage(session)
            self._save(session)
            self._log(project_id, "coordinator_step", {
                "session_id": session["session_id"], "n": step_no, "action": chosen.action,
                "key": chosen.key, "tool": chosen.tool, "status": step["status"], "error": step["error"],
                "selector": selection.selector, "fallback_reason": selection.fallback_reason,
                "confidence": selection.confidence, "result": step["result"]})

            active.failures = active.failures + 1 if error else 0
            active.unchanged = active.unchanged + 1 if after["digest"] == snapshot["digest"] else 0
            if active.failures >= MAX_CONSECUTIVE_FAILURES:
                return self._finish(active, "failed", "consecutive_failures", error=step["error"])
            if active.unchanged >= MAX_NO_PROGRESS:
                return self._finish(active, "no_progress", "state_unchanged")

    def _record_hypothesis_work(self, project_id: str, chosen: ActionCandidate, args: Dict[str, Any],
                                step: Dict[str, Any], data: Any) -> None:
        collaboration = self.state.get("collaboration")
        hypothesis_id = chosen.meta.get("hypothesis_id")
        if collaboration is None or not hypothesis_id:
            return
        payload = data if isinstance(data, dict) else {}
        try:
            if chosen.action == "investigate_hypothesis":
                collaboration.record_investigation(
                    project_id, hypothesis_id, direction=chosen.meta.get("direction", "support"),
                    query=str(args.get("query") or ""), run_id=payload.get("run_id"),
                    claims_added=step["claims_added"], status=step["status"])
            elif chosen.action == "test_hypothesis":
                collaboration.record_test(
                    project_id, hypothesis_id, analysis_id=payload.get("analysis_id"),
                    dataset_id=str(chosen.meta.get("dataset_id") or args.get("dataset_id")),
                    operation=str(args.get("operation") or ""),
                    columns=list((args.get("params") or {}).get("columns") or []), status=step["status"])
        except Exception:  # noqa: BLE001 - the step itself already succeeded or failed
            logger.warning("Could not record hypothesis work for %s", hypothesis_id, exc_info=True)


def _checkpoint_mode(candidate: ActionCandidate, snapshot: Dict[str, Any]) -> Optional[str]:
    if candidate.kind != "auto":
        return None
    key = CHECKPOINT_ACTIONS.get(candidate.action)
    policy = (snapshot.get("collaboration") or {}).get("checkpoints") or {}
    if key is None or not policy:
        return None
    return policy.get(key, "auto")


def _needs_approval(mode: Optional[str], candidate: ActionCandidate, approved_actions: Sequence[str]) -> bool:
    if mode == "ask":
        return True
    if mode == "ask_first_time":
        return CHECKPOINT_ACTIONS.get(candidate.action) not in set(approved_actions)
    return False


def _proposal(chosen: ActionCandidate, candidates: Sequence[ActionCandidate], ctx: CandidateContext,
              selection: Selection, mode: Optional[str]) -> Dict[str, Any]:
    kind = "action" if chosen.kind == "auto" else "human"
    return {
        "proposal_id": "pr-" + uuid.uuid4().hex[:10],
        "kind": kind,
        "key": chosen.key,
        "action": chosen.action,
        "tool": chosen.tool,
        "rationale": chosen.rationale,
        "view": chosen.view,
        "meta": dict(chosen.meta),
        "args": {k: v for k, v in chosen.args.items() if k != "project_id"},
        "editable": list(EDITABLE_ARGS.get(chosen.action, ())) if kind == "action" else [],
        "alternatives": [c.summary() for c in candidates
                         if c.kind == "auto" and c.key != chosen.key][:MAX_ALTERNATIVES],
        "blocked": list(ctx.blocked),
        "checkpoint": mode,
        "checkpoint_key": CHECKPOINT_ACTIONS.get(chosen.action),
        "selection": selection.to_dict(candidates),
        "responses": (["approve", "edit", "reject", "choose", "continue", "stop"] if kind == "action"
                      else ["continue", "stop"]),
        "created_at": time.time(),
    }


def _validated_edit(proposal: Dict[str, Any], changes: Any) -> Dict[str, Any]:
    """Merge researcher edits into a proposal's args; only listed fields, re-guarded."""
    if not isinstance(changes, dict) or not changes:
        raise CoordinatorError("An edit needs an 'args' object with the fields to change.")
    editable = set(proposal.get("editable") or [])
    unknown = sorted(set(changes) - editable)
    if unknown:
        raise CoordinatorError(
            f"These arguments cannot be edited: {', '.join(unknown)}. Editable: {', '.join(sorted(editable)) or 'none'}.")
    args = dict(proposal.get("args") or {})
    for name, value in changes.items():
        if name in ("query", "topic"):
            text = " ".join(str(value or "").split())
            limit = MAX_RESEARCH_RUN_QUERY_CHARS if name == "query" else 500
            if not text or len(text) > limit:
                raise CoordinatorError(f"{name} must be 1-{limit} characters.")
            verdict = guard_query(text)
            if not verdict.allowed:
                raise CoordinatorError(f"{name} was rejected: {verdict.reason}")
            value = text
        elif name in ("params", "spec"):
            if value is not None and not isinstance(value, dict):
                raise CoordinatorError(f"{name} must be an object.")
        elif not isinstance(value, str) or not value.strip():
            raise CoordinatorError(f"{name} must be a non-empty string.")
        args[name] = value
    return args


__all__ = [
    "ActionCandidate",
    "CandidateContext",
    "CoordinatorBusy",
    "CoordinatorError",
    "CoordinatorLimit",
    "CoordinatorManager",
    "LayaActionSelector",
    "PAUSED_STATUSES",
    "RESPONSES",
    "RuleSelector",
    "SESSION_STATUSES",
    "Selection",
    "SessionNotFound",
    "build_snapshot",
    "default_selector_name",
    "normalize_budgets",
    "rule_candidates",
    "session_usage",
    "snapshot_digest",
    "snapshot_text",
    "transition_session",
]
