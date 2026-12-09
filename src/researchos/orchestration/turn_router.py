"""Per-turn coordinator: decide how much work a chat turn actually needs.

Every chat message is routed before anything runs:

``conversation``
    The turn refers to the conversation itself ("explain point 2", "make that
    a table", "why?"). Answer from the conversation plus the evidence earlier
    turns already used; no retrieval, no search.
``research``
    A substantive question. Use project evidence (and the session's working
    set); search external sources only when project memory has a gap or the
    user asks for new literature.
``deep_research``
    A broad or multi-part question ("literature review of ...", "comprehensive
    comparison ..."). A lead agent splits it into subtasks, analyst subagents
    work them in parallel, and the lead synthesizes their findings.
``clarify``
    The turn cannot be interpreted (e.g. "explain that" with no conversation).
    Ask instead of guessing.
``coordinate``
    The user asks what to do next or to advance the project; hand the turn to
    the project coordinator. Explicit researcher input ("hypothesis: ...",
    "focus on: ...", "note: ...") is also a coordinate turn (action
    ``capture``): it is saved to the project and steers the coordinator.

Rules decide by default (no extra model call before the first token). With
``RESEARCHOS_TURN_ROUTER=model`` or ``=laya`` a model or Laya chooses among the
allowed routes, and any timeout, error, invalid or low-confidence answer falls
back to the rule decision. Code, not the selector, enforces which routes are
allowed (``deep_research`` and ``conversation`` need a synthesis model).
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

from researchos.agents.router import QueryIntent, classify_intent
from researchos.orchestration.packing import query_terms

logger = logging.getLogger(__name__)

ROUTES = ("conversation", "research", "deep_research", "clarify", "coordinate")
SELECTORS = ("rules", "model", "laya")

ROUTE_LABELS = {
    "conversation": "Answering from this conversation",
    "research": "Researching with project evidence",
    "deep_research": "Deep research with subagents",
    "clarify": "Asking a clarifying question",
    "coordinate": "Planning the project's next step",
}

_COORDINATE_RE = re.compile(
    r"\b(what should (i|we) (do|work on) next|what('s| is) (the )?next( step)?|next steps?\b|"
    r"advance (the|this|my|our) project|run (the )?coordinator|start (the )?coordinator|"
    r"continue (the|this|my|our) project|where are we (on|with)|project status|"
    r"run (it )?autonomously|work on (it|the project) autonomously)\b"
)
_COORDINATE_START_RE = re.compile(
    r"\b(run|start|launch|kick off)\b.*\b(coordinator|autonomous(ly)?|session)\b|"
    r"\b(advance|continue) (the|this|my|our) project\b|\bwork on (it|the project) autonomously\b"
)
_DEEP_RE = re.compile(
    r"\b(literature review|systematic review|comprehensive|in[- ]depth|deep dive|thorough(ly)?|"
    r"state[- ]of[- ]the[- ]art|survey (of|the) (literature|field|work|research)|"
    r"everything (known|we know)|full (overview|review)|research report)\b"
)
_REFERENCE_RE = re.compile(
    r"\b(you (said|mention(ed)?|wrote|meant|listed|described)|your (answer|last|previous|response|point)|"
    r"(the|that|this) (answer|response|point|part|list|table|summary|paragraph|section)|"
    r"above|earlier|previous(ly)?|point \d+|item \d+|#\d+|(first|second|third|last) (one|point|item))\b"
)
_TRANSFORM_RE = re.compile(
    r"^(please\s+)?(explain|elaborate|expand( on)?|clarify|simplify|rephrase|reword|summari[sz]e|"
    r"shorten|condense|translate|format|turn|convert|make (it|this|that)|rewrite|tl;?dr|"
    r"give (me )?(an )?example|in simpler terms|bullet|put (it|this|that))\b"
)
_PRONOUN_RE = re.compile(r"\b(it|its|that|this|those|these|they|them|their)\b")
_SHORT_FOLLOWUP_RE = re.compile(
    r"^(why|how( so)?|really|and( then)?|so|examples?|sources?|go on|continue|more|"
    r"what else|anything else|ok(ay)?,? and)\W*$"
)
_GREETING_RE = re.compile(
    r"^(hi|hello|hey|thanks|thank you|good (morning|afternoon|evening)|"
    r"what can you do|help|who are you)\W*$"
)
# Explicit researcher input typed into chat ("hypothesis: ...", "focus on: ...").
# A colon (or "my hypothesis is") is required so ordinary questions never match.
_CAPTURE_PATTERNS = (
    (re.compile(r"^\s*(?:new\s+)?hypothesis\s*:\s*(?P<text>.+)$", re.I | re.S), "hypothesis", ""),
    (re.compile(r"^\s*(?:my|our)\s+hypothesis\s+is\s+(?:that\s+)?(?P<text>.+)$", re.I | re.S), "hypothesis", ""),
    (re.compile(r"^\s*focus(?:\s+on)?\s*:\s*(?P<text>.+)$", re.I | re.S), "guidance", "focus"),
    (re.compile(r"^\s*(?:exclude|avoid)\s*:\s*(?P<text>.+)$", re.I | re.S), "guidance", "exclude"),
    (re.compile(r"^\s*(?:guidance|instruction)\s*:\s*(?P<text>.+)$", re.I | re.S), "guidance", "instruction"),
    (re.compile(r"^\s*note\s*:\s*(?P<text>.+)$", re.I | re.S), "note", "note"),
    (re.compile(r"^\s*prior\s+results?\s*:\s*(?P<text>.+)$", re.I | re.S), "note", "prior_result"),
    (re.compile(r"^\s*constraints?\s*:\s*(?P<text>.+)$", re.I | re.S), "note", "constraint"),
    (re.compile(r"^\s*(?:known\s+)?facts?\s*:\s*(?P<text>.+)$", re.I | re.S), "note", "known_fact"),
)


def parse_researcher_input(query: str) -> Optional[Dict[str, str]]:
    """``{type, kind, text}`` when the turn is explicit researcher input, else ``None``."""

    for pattern, kind_type, kind in _CAPTURE_PATTERNS:
        match = pattern.match(query or "")
        if match:
            text = " ".join(match.group("text").split()).strip()
            if text:
                return {"type": kind_type, "kind": kind, "text": text}
    return None


@dataclass
class RouteDecision:
    route: str
    reason: str
    selector: str = "rules"
    confidence: Optional[float] = None
    fallback_reason: Optional[str] = None
    retrieval_query: str = ""
    action: str = ""  # coordinate: "preview" | "start" | "capture"
    message: str = ""  # clarify: the question to ask
    # coordinate/capture: researcher input to save ({type, kind, text}).
    capture: Optional[Dict[str, str]] = None

    @property
    def label(self) -> str:
        return ROUTE_LABELS.get(self.route, self.route)

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["label"] = self.label
        return payload


def _env_selector(env: Optional[Mapping[str, str]] = None) -> str:
    values = os.environ if env is None else env
    raw = str(values.get("RESEARCHOS_TURN_ROUTER") or "rules").strip().lower()
    return raw if raw in SELECTORS else "rules"


def _normalized(query: str) -> str:
    return " ".join(query.lower().split())


def _new_terms(query: str, history: Sequence[Mapping[str, Any]]) -> set:
    recent = " ".join(
        f"{turn.get('query') or ''} {turn.get('answer') or ''}" for turn in list(history)[-3:]
    )
    return query_terms(query) - query_terms(recent)


def _retrieval_query(query: str, history: Sequence[Mapping[str, Any]], referential: bool) -> str:
    """Make a follow-up self-contained for retrieval by adding the topic it refers to."""

    if not history or not (referential or len(query.split()) < 8):
        return query
    previous = str(history[-1].get("query") or "").strip()
    return f"{query} {previous}".strip()[:600] if previous else query


def allowed_routes(model_available: bool) -> List[str]:
    routes = ["research", "clarify", "coordinate"]
    if model_available:
        routes[0:0] = ["conversation", "deep_research"]
    return routes


def rule_route(
    query: str,
    history: Sequence[Mapping[str, Any]] = (),
    *,
    model_available: bool = False,
) -> RouteDecision:
    """Deterministic route for one turn."""

    text = _normalized(query)
    has_history = bool(history)

    capture = parse_researcher_input(query)
    if capture is not None:
        return RouteDecision("coordinate", f"researcher {capture['type']} input", action="capture",
                             capture=capture)

    if _COORDINATE_RE.search(text):
        action = "start" if _COORDINATE_START_RE.search(text) else "preview"
        return RouteDecision("coordinate", "asks to plan or advance the project", action=action)

    if _GREETING_RE.match(text):
        if model_available:
            return RouteDecision("conversation", "conversational message")
        return RouteDecision(
            "clarify",
            "conversational message without a synthesis model",
            message=(
                "Hi! Ask me a research question about this project — for example what the "
                "evidence says about a method, or to find new papers on a topic. I'll answer "
                "from the project's sources and cite them."
            ),
        )

    referential = bool(
        _REFERENCE_RE.search(text)
        or _TRANSFORM_RE.match(text)
        or _SHORT_FOLLOWUP_RE.match(text)
        or (len(text.split()) <= 12 and _PRONOUN_RE.search(text) and len(_new_terms(query, history)) <= 1)
    )

    if referential and not has_history:
        if _TRANSFORM_RE.match(text) and len(query_terms(query)) >= 2:
            # "Explain retrieval-augmented generation" is a question, not a reference.
            referential = False
        else:
            return RouteDecision(
                "clarify",
                "refers to an earlier answer, but this conversation has none",
                message=(
                    "I don't have an earlier answer in this conversation to refer to. "
                    "What topic or question should I look into?"
                ),
            )

    if _DEEP_RE.search(text) or text.count("?") >= 3:
        if model_available:
            return RouteDecision(
                "deep_research",
                "broad or multi-part question",
                retrieval_query=query,
            )
        return RouteDecision(
            "research",
            "broad question; deep research needs a synthesis model",
            retrieval_query=query,
        )

    if referential and has_history:
        intent = classify_intent(query)
        wants_new_sources = intent is QueryIntent.NEW_LITERATURE
        if model_available and not wants_new_sources:
            return RouteDecision(
                "conversation",
                "follow-up about the conversation",
                retrieval_query=_retrieval_query(query, history, True),
            )
        return RouteDecision(
            "research",
            "follow-up; retrieving with the conversation topic",
            retrieval_query=_retrieval_query(query, history, True),
        )

    return RouteDecision(
        "research",
        "substantive question",
        retrieval_query=_retrieval_query(query, history, False),
    )


_ROUTER_SYSTEM = (
    "You route one turn of a research assistant conversation. Choose exactly one route "
    "from the allowed list: conversation (answer from the conversation and evidence "
    "already used, no retrieval), research (retrieve project evidence, search external "
    "sources only if needed), deep_research (broad or multi-part question that benefits "
    "from parallel subagents), clarify (the request cannot be interpreted), coordinate "
    "(the user asks what to do next or to advance the project). Return JSON with keys "
    "route, reason, confidence (0-1) and retrieval_query (a self-contained search query "
    "for the turn, resolving references to the conversation)."
)

_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="turn-router")


def _history_digest(history: Sequence[Mapping[str, Any]]) -> str:
    lines = []
    for turn in list(history)[-4:]:
        lines.append(f"User: {str(turn.get('query') or '')[:300]}")
        lines.append(f"Assistant: {str(turn.get('answer') or '')[:300]}")
    return "\n".join(lines) or "(no earlier turns)"


def _model_route(
    query: str, history: Sequence[Mapping[str, Any]], llm: Any, allowed: List[str], timeout_s: float
) -> Dict[str, Any]:
    prompt = (
        f"Allowed routes: {', '.join(allowed)}\n\nConversation:\n{_history_digest(history)}"
        f"\n\nNew user message: {query}"
    )
    future = _executor.submit(llm.complete_json, prompt, system=_ROUTER_SYSTEM)
    parsed = future.result(timeout=timeout_s)
    return parsed if isinstance(parsed, dict) else {}


def _laya_route(
    query: str, history: Sequence[Mapping[str, Any]], allowed: List[str], timeout_s: float
) -> Dict[str, Any]:
    from ctxflow.laya_selector import _answer_confidence, _answer_value, default_router

    router, name = default_router()
    if name == "heuristic":
        raise RuntimeError("laya unavailable")
    criteria = {route: ROUTE_LABELS[route] for route in allowed}
    questions = {
        "route": {
            "type": "choice",
            "instructions": "How should the assistant handle the new user message?",
            "criteria": criteria,
        }
    }
    text = f"{_history_digest(history)}\nNew user message: {query}"
    future = _executor.submit(router.predict, text, questions, model="english", max_len=1024)
    result = future.result(timeout=timeout_s)
    return {
        "route": str(_answer_value(result, "route", "") or ""),
        "confidence": _answer_confidence(result, "route"),
        "reason": "selected by Laya",
    }


def decide_route(
    query: str,
    history: Sequence[Mapping[str, Any]] = (),
    *,
    llm: Any = None,
    selector: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> RouteDecision:
    """Route one chat turn; a model or Laya may choose, rules always back it up."""

    model_available = llm is not None
    rules = rule_route(query, history, model_available=model_available)
    name = selector if selector in SELECTORS else _env_selector(env)
    if name == "rules" or rules.route in ("clarify", "coordinate"):
        return rules

    values = os.environ if env is None else env
    try:
        timeout_s = float(values.get("RESEARCHOS_TURN_ROUTER_TIMEOUT") or 8.0)
    except ValueError:
        timeout_s = 8.0
    allowed = allowed_routes(model_available)
    try:
        if name == "model":
            if not callable(getattr(llm, "complete_json", None)):
                rules.fallback_reason = "model_unavailable"
                return rules
            answer = _model_route(query, history, llm, allowed, timeout_s)
        else:
            answer = _laya_route(query, history, allowed, timeout_s)
    except concurrent.futures.TimeoutError:
        rules.fallback_reason = f"{name}_timeout"
        return rules
    except Exception as exc:  # noqa: BLE001 - the selector is advisory
        logger.warning("Turn router (%s) failed: %s", name, exc)
        rules.fallback_reason = f"{name}_error"
        return rules

    route = str(answer.get("route") or "").strip()
    try:
        confidence = float(answer.get("confidence")) if answer.get("confidence") is not None else None
    except (TypeError, ValueError):
        confidence = None
    if route not in allowed or route in ("clarify", "coordinate"):
        rules.fallback_reason = f"{name}_invalid_route"
        return rules
    if confidence is not None and confidence < 0.5:
        rules.fallback_reason = f"{name}_low_confidence"
        return rules
    retrieval_query = str(answer.get("retrieval_query") or "").strip()[:600] or rules.retrieval_query
    return RouteDecision(
        route,
        str(answer.get("reason") or f"selected by {name}")[:300],
        selector=name,
        confidence=confidence,
        retrieval_query=retrieval_query,
    )
