"""Researcher collaboration: hypotheses, guidance and checkpoint policy.

The researcher steers a project through three kinds of records, all stored
per project under ``projects/<id>/collaboration/``:

* **Hypotheses** the researcher wants examined. The system investigates them
  (searching for supporting *and* challenging evidence), links the evidence it
  finds, and may *propose* a verdict. Only the researcher sets a hypothesis
  status to supported/refuted/inconclusive.
* **Guidance**: standing directives — focus terms added to research queries,
  exclusions and free-text instructions passed to synthesis as researcher
  context. Guidance never widens tool permissions.
* **Checkpoint policy**: which coordinator actions pause for the researcher's
  approval (``ask``), only the first time in a session (``ask_first_time``),
  or run automatically (``auto``).

Researcher-provided *information* (prior results, constraints, known facts) is
stored as typed notes in the project graph (see ``api/routes/notes.py``) so
retrieval can surface it like any other evidence, labelled as researcher-provided.
"""

from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from researchos.guardrails import guard_query
from researchos.project_store import ProjectStore, StoreError, safe_key, stable_hash
from researchos.report_policy import topic_tokens
from researchos.sources import SOURCE_NODE_TYPES, node_status

logger = logging.getLogger(__name__)

HYPOTHESIS_STATUSES = ("open", "supported", "refuted", "inconclusive", "parked")
OPEN_STATUSES = frozenset({"open"})
VERDICTS = ("supported", "refuted", "inconclusive", "insufficient_evidence", "undetermined")
GUIDANCE_KINDS = ("focus", "exclude", "instruction")
CHECKPOINT_MODES = ("ask", "ask_first_time", "auto")
# Coordinator action -> checkpoint-policy key.
CHECKPOINT_ACTIONS = {
    "research_run": "research_run",
    "investigate_hypothesis": "research_run",
    "analyze_dataset": "analyze_dataset",
    "create_chart": "create_chart",
    "test_hypothesis": "test_hypothesis",
    "assess_hypothesis": "assess_hypothesis",
    "draft_report": "draft_report",
    "rebuild_report": "rebuild_report",
}
DEFAULT_CHECKPOINTS = {
    "research_run": "ask",
    "analyze_dataset": "auto",
    "create_chart": "auto",
    "test_hypothesis": "ask",
    "assess_hypothesis": "auto",
    "draft_report": "ask",
    "rebuild_report": "ask_first_time",
}
NOTE_KINDS = ("note", "prior_result", "constraint", "known_fact", "data_description")

MAX_STATEMENT_CHARS = 1000
MAX_RATIONALE_CHARS = 2000
MAX_GUIDANCE_CHARS = 500
MAX_HYPOTHESES = 50
MAX_GUIDANCE = 50
MAX_VARIABLES = 6
MAX_HISTORY = 50
MAX_ASSESSED_CLAIMS = 12
MIN_RELEVANCE = 0.2
MAX_CONTEXT_CHARS = 3000

_ASSESS_SYSTEM = (
    "You assess research evidence against a researcher's hypothesis. For each "
    "numbered claim decide whether it supports the hypothesis, contradicts it, or "
    "is neutral/irrelevant. Judge only from the claim text; do not use outside "
    "knowledge. Return JSON: {\"judgements\": [{\"id\": <claim id>, \"stance\": "
    "\"supports\"|\"contradicts\"|\"neutral\", \"note\": <one short sentence>}]}."
)


class CollaborationError(ValueError):
    """Invalid researcher input (bad status, unsafe text, unknown id)."""


class NotFound(CollaborationError):
    pass


def _now() -> float:
    return time.time()


def _clean_text(value: Any, *, field: str, max_chars: int, required: bool = True,
                screen: bool = True) -> str:
    text = " ".join(str(value or "").split())
    if required and not text:
        raise CollaborationError(f"{field} cannot be empty.")
    if len(text) > max_chars:
        raise CollaborationError(f"{field} must be at most {max_chars} characters.")
    if text and screen:
        verdict = guard_query(text)
        if not verdict.allowed:
            raise CollaborationError(f"{field} was rejected: {verdict.reason}")
    return text


def _clean_variables(values: Optional[Iterable[Any]]) -> List[str]:
    out: List[str] = []
    for value in values or []:
        name = str(value or "").strip()[:100]
        if name and name not in out:
            out.append(name)
    if len(out) > MAX_VARIABLES:
        raise CollaborationError(f"At most {MAX_VARIABLES} variables can be linked to a hypothesis.")
    return out


class ResearcherCollaboration:
    """Per-project researcher records with an activity trail for every change."""

    def __init__(self, store: ProjectStore, activity: Any = None) -> None:
        self.store = store
        self.activity = activity

    # -- storage ------------------------------------------------------------

    def _dir(self, project_id: str, *parts: str) -> Path:
        return self.store.kind_dir(project_id, "collaboration", *parts)

    def _log(self, project_id: str, kind: str, data: Dict[str, Any], actor: str) -> None:
        if self.activity is None:
            return
        try:
            self.activity.record(project_id, kind, data, actor=actor)
        except Exception:  # noqa: BLE001 - activity is best-effort
            logger.warning("Could not record %s activity", kind)

    def _hypothesis_path(self, project_id: str, hypothesis_id: str) -> Path:
        try:
            key = safe_key(hypothesis_id, label="hypothesis_id")
        except StoreError as exc:
            raise NotFound(str(exc)) from None
        return self._dir(project_id, "hypotheses") / f"{key}.json"

    # -- hypotheses -----------------------------------------------------------

    def list_hypotheses(self, project_id: str, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
        items = list(self.store.iter_json(self._dir(project_id, "hypotheses")))
        if status:
            items = [h for h in items if h.get("status") == status]
        items.sort(key=lambda h: (-int(h.get("priority") or 0), float(h.get("created_at") or 0)))
        return items

    def get_hypothesis(self, project_id: str, hypothesis_id: str) -> Dict[str, Any]:
        record = self.store.read_json(self._hypothesis_path(project_id, hypothesis_id))
        if not isinstance(record, dict):
            raise NotFound(f"Hypothesis {hypothesis_id!r} not found.")
        return record

    def _save_hypothesis(self, project_id: str, record: Dict[str, Any]) -> None:
        record["history"] = list(record.get("history") or [])[-MAX_HISTORY:]
        self.store.write_json(self._hypothesis_path(project_id, record["hypothesis_id"]), record)

    def create_hypothesis(self, project_id: str, *, statement: str, rationale: str = "",
                          priority: int = 3, variables: Optional[Sequence[str]] = None,
                          actor: str = "researcher") -> Dict[str, Any]:
        statement = _clean_text(statement, field="statement", max_chars=MAX_STATEMENT_CHARS)
        rationale = _clean_text(rationale, field="rationale", max_chars=MAX_RATIONALE_CHARS, required=False)
        with self.store.lock:
            if len(self.list_hypotheses(project_id)) >= MAX_HYPOTHESES:
                raise CollaborationError(f"A project can hold at most {MAX_HYPOTHESES} hypotheses.")
            now = _now()
            record = {
                "hypothesis_id": "hy-" + uuid.uuid4().hex[:10],
                "project_id": project_id,
                "statement": statement,
                "rationale": rationale,
                "status": "open",
                "priority": max(1, min(5, int(priority))),
                "variables": _clean_variables(variables),
                "created_by": actor,
                "created_at": now,
                "updated_at": now,
                "investigations": [],
                "tests": [],
                "assessment": None,
                "history": [{"at": now, "actor": actor, "change": "created"}],
            }
            self._save_hypothesis(project_id, record)
        self._log(project_id, "hypothesis_created",
                  {"hypothesis_id": record["hypothesis_id"], "statement": statement[:300]}, actor)
        return record

    def update_hypothesis(self, project_id: str, hypothesis_id: str, changes: Dict[str, Any], *,
                          actor: str = "researcher") -> Dict[str, Any]:
        with self.store.lock:
            record = self.get_hypothesis(project_id, hypothesis_id)
            applied: Dict[str, Any] = {}
            if "statement" in changes and changes["statement"] is not None:
                applied["statement"] = _clean_text(changes["statement"], field="statement",
                                                   max_chars=MAX_STATEMENT_CHARS)
            if "rationale" in changes and changes["rationale"] is not None:
                applied["rationale"] = _clean_text(changes["rationale"], field="rationale",
                                                   max_chars=MAX_RATIONALE_CHARS, required=False)
            if "priority" in changes and changes["priority"] is not None:
                applied["priority"] = max(1, min(5, int(changes["priority"])))
            if "variables" in changes and changes["variables"] is not None:
                applied["variables"] = _clean_variables(changes["variables"])
            if "status" in changes and changes["status"] is not None:
                status = str(changes["status"]).strip().lower()
                if status not in HYPOTHESIS_STATUSES:
                    raise CollaborationError(f"status must be one of {list(HYPOTHESIS_STATUSES)}.")
                if actor != "researcher" and status not in ("open", record.get("status")):
                    # The system proposes verdicts; only the researcher decides them.
                    raise CollaborationError("Only the researcher can set a hypothesis verdict.")
                applied["status"] = status
            if "status_note" in changes and changes["status_note"]:
                applied["status_note"] = _clean_text(changes["status_note"], field="status_note",
                                                     max_chars=MAX_RATIONALE_CHARS, required=False)
            applied = {k: v for k, v in applied.items() if record.get(k) != v}
            if not applied:
                return record
            record.update(applied)
            record["updated_at"] = _now()
            record["history"].append({"at": record["updated_at"], "actor": actor,
                                      "change": "updated", "fields": sorted(applied)})
            self._save_hypothesis(project_id, record)
        self._log(project_id, "hypothesis_updated",
                  {"hypothesis_id": hypothesis_id, **{k: (str(v)[:300] if isinstance(v, str) else v)
                                                      for k, v in applied.items()}}, actor)
        return record

    def delete_hypothesis(self, project_id: str, hypothesis_id: str, *, actor: str = "researcher") -> None:
        path = self._hypothesis_path(project_id, hypothesis_id)
        with self.store.lock:
            if not path.exists():
                raise NotFound(f"Hypothesis {hypothesis_id!r} not found.")
            path.unlink()
        self._log(project_id, "hypothesis_deleted", {"hypothesis_id": hypothesis_id}, actor)

    def _append(self, project_id: str, hypothesis_id: str, field: str, entry: Dict[str, Any],
                change: str) -> Dict[str, Any]:
        with self.store.lock:
            record = self.get_hypothesis(project_id, hypothesis_id)
            entry = {"at": _now(), **entry}
            record[field] = (list(record.get(field) or []) + [entry])[-MAX_HISTORY:]
            record["updated_at"] = entry["at"]
            record["history"].append({"at": entry["at"], "actor": "coordinator", "change": change})
            self._save_hypothesis(project_id, record)
            return record

    def record_investigation(self, project_id: str, hypothesis_id: str, *, direction: str, query: str,
                             run_id: Optional[str], claims_added: int, status: str) -> Dict[str, Any]:
        return self._append(project_id, hypothesis_id, "investigations", {
            "direction": direction, "query": query[:500], "run_id": run_id,
            "claims_added": int(claims_added), "status": status}, f"investigated ({direction})")

    def record_test(self, project_id: str, hypothesis_id: str, *, analysis_id: Optional[str],
                    dataset_id: str, operation: str, columns: Sequence[str], status: str) -> Dict[str, Any]:
        return self._append(project_id, hypothesis_id, "tests", {
            "analysis_id": analysis_id, "dataset_id": dataset_id, "operation": operation,
            "columns": list(columns), "status": status}, f"tested with {operation}")

    def record_assessment(self, project_id: str, hypothesis_id: str,
                          assessment: Dict[str, Any]) -> Dict[str, Any]:
        with self.store.lock:
            record = self.get_hypothesis(project_id, hypothesis_id)
            record["assessment"] = assessment
            record["updated_at"] = assessment.get("assessed_at") or _now()
            record["history"].append({"at": record["updated_at"], "actor": "coordinator",
                                      "change": f"assessment proposed: {assessment.get('verdict')}"})
            self._save_hypothesis(project_id, record)
        self._log(project_id, "hypothesis_assessed", {
            "hypothesis_id": hypothesis_id, "verdict": assessment.get("verdict"),
            "supports": len(assessment.get("supports") or []),
            "contradicts": len(assessment.get("contradicts") or [])}, "coordinator")
        return record

    # -- guidance -------------------------------------------------------------

    def _guidance_path(self, project_id: str) -> Path:
        return self._dir(project_id) / "guidance.json"

    def list_guidance(self, project_id: str, *, active_only: bool = False) -> List[Dict[str, Any]]:
        items = self.store.read_json(self._guidance_path(project_id)) or []
        items = [g for g in items if isinstance(g, dict)]
        return [g for g in items if g.get("active", True)] if active_only else items

    def add_guidance(self, project_id: str, *, kind: str, text: str,
                     actor: str = "researcher", session_id: Optional[str] = None) -> Dict[str, Any]:
        kind = str(kind or "").strip().lower()
        if kind not in GUIDANCE_KINDS:
            raise CollaborationError(f"kind must be one of {list(GUIDANCE_KINDS)}.")
        text = _clean_text(text, field="text", max_chars=MAX_GUIDANCE_CHARS)
        with self.store.lock:
            items = self.list_guidance(project_id)
            if len(items) >= MAX_GUIDANCE:
                raise CollaborationError(f"A project can hold at most {MAX_GUIDANCE} guidance items.")
            entry = {"guidance_id": "gd-" + uuid.uuid4().hex[:10], "kind": kind, "text": text,
                     "active": True, "created_at": _now(), "created_by": actor}
            if session_id:
                entry["session_id"] = session_id
            items.append(entry)
            self.store.write_json(self._guidance_path(project_id), items)
        self._log(project_id, "guidance_added",
                  {"guidance_id": entry["guidance_id"], "kind": kind, "text": text[:300],
                   "session_id": session_id}, actor)
        return entry

    def update_guidance(self, project_id: str, guidance_id: str, *, active: Optional[bool] = None,
                        text: Optional[str] = None, actor: str = "researcher") -> Dict[str, Any]:
        with self.store.lock:
            items = self.list_guidance(project_id)
            entry = next((g for g in items if g.get("guidance_id") == guidance_id), None)
            if entry is None:
                raise NotFound(f"Guidance {guidance_id!r} not found.")
            if active is not None:
                entry["active"] = bool(active)
            if text is not None:
                entry["text"] = _clean_text(text, field="text", max_chars=MAX_GUIDANCE_CHARS)
            entry["updated_at"] = _now()
            self.store.write_json(self._guidance_path(project_id), items)
        self._log(project_id, "guidance_updated",
                  {"guidance_id": guidance_id, "active": entry["active"]}, actor)
        return entry

    def delete_guidance(self, project_id: str, guidance_id: str, *, actor: str = "researcher") -> None:
        with self.store.lock:
            items = self.list_guidance(project_id)
            kept = [g for g in items if g.get("guidance_id") != guidance_id]
            if len(kept) == len(items):
                raise NotFound(f"Guidance {guidance_id!r} not found.")
            self.store.write_json(self._guidance_path(project_id), kept)
        self._log(project_id, "guidance_deleted", {"guidance_id": guidance_id}, actor)

    # -- checkpoint policy ------------------------------------------------------

    def _policy_path(self, project_id: str) -> Path:
        return self._dir(project_id) / "checkpoints.json"

    def checkpoint_policy(self, project_id: str) -> Dict[str, str]:
        stored = self.store.read_json(self._policy_path(project_id)) or {}
        policy = dict(DEFAULT_CHECKPOINTS)
        for key, mode in stored.items() if isinstance(stored, dict) else ():
            if key in policy and mode in CHECKPOINT_MODES:
                policy[key] = mode
        return policy

    def set_checkpoint_policy(self, project_id: str, changes: Dict[str, Any], *,
                              actor: str = "researcher") -> Dict[str, str]:
        for key, mode in changes.items():
            if key not in DEFAULT_CHECKPOINTS:
                raise CollaborationError(
                    f"Unknown checkpoint {key!r}; expected one of {sorted(DEFAULT_CHECKPOINTS)}.")
            if mode not in CHECKPOINT_MODES:
                raise CollaborationError(f"Checkpoint mode must be one of {list(CHECKPOINT_MODES)}.")
        with self.store.lock:
            policy = self.checkpoint_policy(project_id)
            policy.update(changes)
            self.store.write_json(self._policy_path(project_id), policy)
        self._log(project_id, "checkpoint_policy_updated", dict(changes), actor)
        return policy

    # -- views ----------------------------------------------------------------

    def snapshot_section(self, project_id: str) -> Dict[str, Any]:
        """Compact, deterministic state the coordinator plans from."""
        hypotheses = []
        for h in self.list_hypotheses(project_id):
            assessment = h.get("assessment") or {}
            hypotheses.append({
                "hypothesis_id": h["hypothesis_id"],
                "statement": h["statement"],
                "status": h.get("status", "open"),
                "priority": h.get("priority", 3),
                "variables": list(h.get("variables") or []),
                "investigated": sorted({str(i.get("direction")) for i in h.get("investigations") or []
                                        if i.get("status") == "completed"}),
                "tested": [str(t.get("dataset_id")) for t in h.get("tests") or []],
                "assessment": {"verdict": assessment.get("verdict"),
                               "claims_seen": assessment.get("claims_seen"),
                               "assessed_at": assessment.get("assessed_at")} if assessment else None,
            })
        guidance = self.list_guidance(project_id, active_only=True)
        section = {
            "hypotheses": hypotheses,
            "focus": [g["text"] for g in guidance if g.get("kind") == "focus"],
            "exclude": [g["text"] for g in guidance if g.get("kind") == "exclude"],
            "instructions": [g["text"] for g in guidance if g.get("kind") == "instruction"],
            "checkpoints": self.checkpoint_policy(project_id),
        }
        section["digest"] = stable_hash({
            "h": [(h["hypothesis_id"], h["statement"], h["status"], h["priority"], h["variables"])
                  for h in hypotheses],
            "g": [(g["guidance_id"], g["text"]) for g in guidance],
        })
        return section

    def context_text(self, project_id: str) -> str:
        """Researcher context for synthesis prompts (background, never evidence)."""
        lines: List[str] = []
        hypotheses = [h for h in self.list_hypotheses(project_id) if h.get("status") != "parked"]
        if hypotheses:
            lines.append("Researcher hypotheses (assess evidence for AND against each that the "
                         "question touches; do not treat them as established):")
            for h in hypotheses[:10]:
                lines.append(f"- [{h['hypothesis_id']}] ({h.get('status', 'open')}, priority "
                             f"{h.get('priority', 3)}) {h['statement']}")
        guidance = self.list_guidance(project_id, active_only=True)
        labels = {"focus": "Focus on", "exclude": "Exclude / de-emphasise", "instruction": "Instruction"}
        if guidance:
            lines.append("Researcher guidance:")
            lines.extend(f"- {labels.get(g['kind'], g['kind'])}: {g['text']}" for g in guidance[:20])
        text = "\n".join(lines)
        return text[:MAX_CONTEXT_CHARS]


# ---------------------------------------------------------------------------
# Hypothesis assessment
# ---------------------------------------------------------------------------


def _claim_nodes(graph: Any, project_id: str) -> List[Any]:
    out = []
    for node in graph.graph.all_nodes():
        metadata = node.metadata or {}
        if str(metadata.get("project_id") or project_id) != project_id:
            continue
        if node.node_type in SOURCE_NODE_TYPES or node.node_type == "note":
            continue
        if str(metadata.get("review_status") or "unreviewed") == "rejected":
            continue
        if node_status(node) != "active":
            continue
        out.append(node)
    return out


def relevant_claims(graph: Any, project_id: str, statement: str,
                    limit: int = MAX_ASSESSED_CLAIMS) -> List[Any]:
    tokens = topic_tokens(statement)
    if not tokens:
        return []
    scored = []
    for node in _claim_nodes(graph, project_id):
        overlap = len(tokens & topic_tokens(node.summary or node.content)) / len(tokens)
        if overlap >= MIN_RELEVANCE:
            scored.append((overlap, node))
    scored.sort(key=lambda pair: (-pair[0], pair[1].id))
    return [node for _score, node in scored[:limit]]


def propose_verdict(supports: int, contradicts: int) -> str:
    if supports == 0 and contradicts == 0:
        return "insufficient_evidence"
    if supports >= 2 and supports >= 2 * max(1, contradicts) and contradicts == 0:
        return "supported"
    if contradicts >= 2 and contradicts >= 2 * max(1, supports) and supports == 0:
        return "refuted"
    return "inconclusive"


def assess_hypothesis(graph: Any, project_id: str, hypothesis: Dict[str, Any], *,
                      llm: Any = None, claims_seen: int = 0) -> Dict[str, Any]:
    """Link project claims to a hypothesis and propose (never set) a verdict.

    With a JSON-capable model each relevant claim is judged as supporting,
    contradicting or neutral; without one, relevant claims are only linked and
    the verdict is ``undetermined``.
    """
    statement = str(hypothesis.get("statement") or "")
    claims = relevant_claims(graph, project_id, statement)
    by_id = {node.id: node for node in claims}
    supports: List[Dict[str, str]] = []
    contradicts: List[Dict[str, str]] = []
    related: List[Dict[str, str]] = []
    method = "lexical"
    warnings: List[str] = []

    if claims and callable(getattr(llm, "complete_json", None)):
        listing = "\n".join(f"{node.id}: {(node.summary or node.content)[:400]}" for node in claims)
        try:
            from researchos.guardrails import wrap_untrusted

            payload = llm.complete_json(
                f"Hypothesis: {statement}\n\nClaims:\n" + wrap_untrusted(listing, source="claims"),
                system=_ASSESS_SYSTEM,
            )
            method = "model"
            for item in (payload or {}).get("judgements") or []:
                node_id = str((item or {}).get("id") or "")
                if node_id not in by_id:
                    continue
                entry = {"node_id": node_id, "note": str(item.get("note") or "")[:300]}
                stance = str(item.get("stance") or "").lower()
                (supports if stance == "supports" else contradicts if stance == "contradicts"
                 else related).append(entry)
        except Exception as exc:  # noqa: BLE001 - fall back to linking only
            logger.warning("Hypothesis assessment model call failed: %s", exc)
            warnings.append(f"Model judgement unavailable ({str(exc)[:120]}); claims linked only.")
            method = "lexical"
            supports, contradicts = [], []
    if method == "lexical":
        related = [{"node_id": node.id, "note": "lexically related"} for node in claims]
        verdict = "undetermined" if claims else "insufficient_evidence"
    else:
        judged = {e["node_id"] for e in supports + contradicts + related}
        related += [{"node_id": n.id, "note": "not judged"} for n in claims if n.id not in judged]
        verdict = propose_verdict(len(supports), len(contradicts))
    return {
        "verdict": verdict,
        "supports": supports,
        "contradicts": contradicts,
        "related": related,
        "method": method,
        "claims_seen": int(claims_seen),
        "assessed_at": _now(),
        "warnings": warnings,
        "note": "Proposed by the system; the researcher confirms or rejects the verdict.",
    }


def make_assess_skill(collaboration: ResearcherCollaboration, graph_for: Callable[[str], Any],
                      llm: Any = None) -> Callable[..., Dict[str, Any]]:
    """The ``hypothesis_assess`` tool used by the coordinator."""

    def hypothesis_assess(project_id: str, hypothesis_id: str, claims_seen: int = 0) -> Dict[str, Any]:
        hypothesis = collaboration.get_hypothesis(project_id, hypothesis_id)
        assessment = assess_hypothesis(graph_for(project_id), project_id, hypothesis,
                                       llm=llm, claims_seen=claims_seen)
        collaboration.record_assessment(project_id, hypothesis_id, assessment)
        return {"status": "completed", "hypothesis_id": hypothesis_id, "verdict": assessment["verdict"],
                "supports": len(assessment["supports"]), "contradicts": len(assessment["contradicts"]),
                "related": len(assessment["related"]), "method": assessment["method"],
                "warnings": assessment["warnings"]}

    return hypothesis_assess


__all__ = [
    "CHECKPOINT_ACTIONS",
    "CHECKPOINT_MODES",
    "CollaborationError",
    "DEFAULT_CHECKPOINTS",
    "GUIDANCE_KINDS",
    "HYPOTHESIS_STATUSES",
    "NOTE_KINDS",
    "NotFound",
    "ResearcherCollaboration",
    "assess_hypothesis",
    "make_assess_skill",
    "propose_verdict",
    "relevant_claims",
]
