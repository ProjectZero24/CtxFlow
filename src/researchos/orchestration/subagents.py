"""Analyst subagents for deep research.

The lead agent (the research workflow) splits a broad question into subtasks.
For each subtask an analyst subagent receives its own evidence pack, budgeted
from the lead's evidence budget, and returns structured findings. Every
finding must name the evidence nodes that support it; IDs outside the
analyst's pack are discarded, so a subagent cannot introduce an unsupported
citation. Analysts run in parallel with a shared deadline, and a failed
analyst degrades only its own subtask.
"""

from __future__ import annotations

import concurrent.futures
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from researchos.context_window import output_reserve, reduced_budget
from researchos.gateway.model import ModelRequestTooLargeError
from researchos.orchestration.packing import EvidenceCandidate, pack_evidence, render_evidence

logger = logging.getLogger(__name__)

MAX_ANALYSTS = 4
MAX_FINDINGS = 8
MAX_STATEMENT_CHARS = 600
MAX_GAPS = 5

_ANALYST_SYSTEM = (
    "You are a research analyst subagent working on one subtask of a larger research "
    "question. Use ONLY the supplied evidence items. Extract the findings that matter "
    "for your subtask, including disagreements and limitations. Return JSON: "
    '{"findings": [{"statement": "<one finding>", "node_ids": ["<supporting node id>"]}], '
    '"gaps": ["<what the evidence does not answer>"]}. Each finding must list the '
    "allowed node IDs that support it. Never invent IDs or sources."
)

EventSink = Callable[[Dict[str, Any]], None]
Wrap = Callable[[str, str], str]


@dataclass
class AnalystTask:
    task_id: str
    query: str
    purpose: str = ""
    candidates: List[EvidenceCandidate] = field(default_factory=list)


def _event(task: AnalystTask, status: str, message: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "event": "agent",
        "stage": "pack",
        "agent": "analyst",
        "task_id": task.task_id,
        "status": status,
        "message": message,
        "ts": time.time(),
        "data": data or {},
    }


def _validate(parsed: Any, allowed: List[str]) -> Dict[str, Any]:
    allowed_set = set(allowed)
    findings: List[Dict[str, Any]] = []
    gaps: List[str] = []
    if isinstance(parsed, dict):
        for item in parsed.get("findings") or []:
            if not isinstance(item, dict):
                continue
            statement = " ".join(str(item.get("statement") or "").split())[:MAX_STATEMENT_CHARS]
            node_ids = [
                node_id
                for node_id in item.get("node_ids") or []
                if isinstance(node_id, str) and node_id in allowed_set
            ]
            if statement and node_ids:
                findings.append({"statement": statement, "node_ids": list(dict.fromkeys(node_ids))})
            if len(findings) >= MAX_FINDINGS:
                break
        gaps = [
            " ".join(str(gap).split())[:300]
            for gap in parsed.get("gaps") or []
            if str(gap).strip()
        ][:MAX_GAPS]
    return {"findings": findings, "gaps": gaps}


def _analyse(
    llm: Any,
    question: str,
    task: AnalystTask,
    budget: int,
    wrap: Wrap,
    emit: EventSink,
) -> Dict[str, Any]:
    base = {"task_id": task.task_id, "query": task.query, "findings": [], "gaps": []}
    pack = pack_evidence(task.query, task.candidates, budget)
    if not pack.items:
        emit(_event(task, "skipped", f"No evidence for: {task.query}"))
        return {**base, "status": "skipped", "gaps": ["No project evidence matched this subtask."]}
    emit(
        _event(
            task,
            "started",
            f"Analysing {len(pack.items)} evidence item(s) for: {task.query}",
            {"evidence": len(pack.items), "tokens": pack.tokens_used},
        )
    )

    def prompt_for(items_pack: Any) -> str:
        return (
            f"Overall question: {question}\nYour subtask: {task.query}\n"
            f"Purpose: {task.purpose or 'answer the subtask'}\n\nEvidence:\n"
            + render_evidence(items_pack.items, wrap)
            + "\n\nAllowed node IDs: "
            + ", ".join(items_pack.node_ids)
        )

    try:
        parsed = llm.complete_json(prompt_for(pack), system=_ANALYST_SYSTEM)
    except ModelRequestTooLargeError as exc:
        smaller = reduced_budget(budget, exc.limit_tokens, output_reserve(llm))
        if smaller is None:
            raise
        pack = pack_evidence(task.query, task.candidates, smaller)
        if not pack.items:
            raise
        emit(
            _event(
                task,
                "started",
                f"Prompt too large for the provider; retrying with {smaller:,} evidence tokens.",
                {"evidence": len(pack.items), "tokens": pack.tokens_used},
            )
        )
        parsed = llm.complete_json(prompt_for(pack), system=_ANALYST_SYSTEM)
    result = _validate(parsed, pack.node_ids)
    emit(
        _event(
            task,
            "completed",
            f"{len(result['findings'])} finding(s) for: {task.query}",
            {"findings": len(result["findings"]), "gaps": len(result["gaps"])},
        )
    )
    return {**base, **result, "status": "completed"}


def run_analysts(
    llm: Any,
    question: str,
    tasks: List[AnalystTask],
    budget_per_task: int,
    *,
    wrap: Wrap,
    emit: EventSink,
    timeout_s: float = 90.0,
) -> List[Dict[str, Any]]:
    """Run one analyst per subtask in parallel and collect validated findings."""

    tasks = tasks[:MAX_ANALYSTS]
    if not tasks or not callable(getattr(llm, "complete_json", None)):
        return []
    results: Dict[str, Dict[str, Any]] = {}
    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=len(tasks), thread_name_prefix="analyst"
    )
    try:
        futures = {
            pool.submit(_analyse, llm, question, task, budget_per_task, wrap, emit): task
            for task in tasks
        }
        done, pending = concurrent.futures.wait(futures, timeout=timeout_s)
        for future in done:
            task = futures[future]
            try:
                results[task.task_id] = future.result()
            except Exception as exc:  # noqa: BLE001 - one analyst must not fail the run
                logger.warning("Analyst %s failed: %s", task.task_id, exc)
                emit(_event(task, "failed", f"Analyst failed: {exc}"))
                results[task.task_id] = {
                    "task_id": task.task_id,
                    "query": task.query,
                    "status": "failed",
                    "error": str(exc),
                    "findings": [],
                    "gaps": [],
                }
        for future in pending:
            task = futures[future]
            future.cancel()
            emit(_event(task, "failed", "Analyst timed out"))
            results[task.task_id] = {
                "task_id": task.task_id,
                "query": task.query,
                "status": "failed",
                "error": "timeout",
                "findings": [],
                "gaps": [],
            }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return [results[task.task_id] for task in tasks if task.task_id in results]


def findings_text(findings: List[Dict[str, Any]]) -> str:
    """Render subagent findings for the lead's synthesis prompt."""

    blocks: List[str] = []
    for item in findings:
        if not item.get("findings") and not item.get("gaps"):
            continue
        lines = [f"Subtask: {item.get('query')}"]
        for finding in item.get("findings") or []:
            refs = ", ".join(f"Node:{node_id}" for node_id in finding["node_ids"])
            lines.append(f"- {finding['statement']} [{refs}]")
        for gap in item.get("gaps") or []:
            lines.append(f"- Gap: {gap}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def findings_node_ids(findings: List[Dict[str, Any]]) -> List[str]:
    ids: List[str] = []
    for item in findings:
        for finding in item.get("findings") or []:
            for node_id in finding.get("node_ids") or []:
                if node_id not in ids:
                    ids.append(node_id)
    return ids
