"""Conversation continuity for chat turns.

Two things carry over between turns of one session:

* the conversation itself, fitted to a token budget: the most recent turns
  verbatim, older turns condensed, the oldest omitted; and
* the session's working set: evidence nodes earlier answers used, so a
  follow-up can build on them instead of retrieving from scratch.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence, Tuple

from researchos.context_window import count_tokens
from researchos.guardrails import wrap_untrusted
from researchos.orchestration.packing import TokenCounter, condense

CONDENSED_ANSWER_TOKENS = 90
WORKING_SET_TURNS = 4
WORKING_SET_LIMIT = 40

_HEADER = (
    "Conversation so far in this session (oldest first). Use it to understand the "
    "user's intent and resolve references such as 'it', 'that' or 'point 2', and "
    "continue the discussion naturally. Earlier assistant answers are model "
    "output, not evidence: cite only [Node:...] evidence items."
)


def _verbatim(turn: Mapping[str, Any]) -> str:
    query = str(turn.get("query") or "").strip()
    answer = str(turn.get("answer") or "").strip()
    return f"User: {query}\nAssistant: {answer}"


def _condensed(turn: Mapping[str, Any], count: TokenCounter) -> str:
    query = str(turn.get("query") or "").strip()
    answer = condense(str(turn.get("answer") or ""), CONDENSED_ANSWER_TOKENS, count)
    return f"User: {query}\nAssistant (condensed): {answer}"


def conversation_tokens(turns: Sequence[Mapping[str, Any]], count: TokenCounter = count_tokens) -> int:
    """Tokens needed to include every turn verbatim (the section's demand)."""

    if not turns:
        return 0
    return count(_HEADER) + sum(count(_verbatim(turn)) + 2 for turn in turns) + 32


def build_conversation_context(
    turns: Sequence[Mapping[str, Any]],
    budget: int,
    count: TokenCounter = count_tokens,
) -> Tuple[str, Dict[str, int]]:
    """Fit the conversation into ``budget`` tokens, newest turns first."""

    usable = [turn for turn in turns if turn.get("query") or turn.get("answer")]
    stats = {"turns": len(usable), "verbatim": 0, "condensed": 0, "omitted": 0, "tokens": 0}
    if not usable or budget <= 0:
        stats["omitted"] = len(usable)
        return "", stats

    remaining = budget - count(_HEADER) - 32
    kept: List[str] = []
    for index, turn in enumerate(reversed(usable)):
        if remaining <= 0:
            stats["omitted"] = len(usable) - index
            break
        text = _verbatim(turn)
        tokens = count(text) + 2
        if tokens <= remaining:
            stats["verbatim"] += 1
        else:
            text = _condensed(turn, count)
            tokens = count(text) + 2
            if tokens > remaining:
                stats["omitted"] = len(usable) - index
                break
            stats["condensed"] += 1
        kept.append(text)
        remaining -= tokens

    if not kept:
        return "", stats
    body = "\n\n".join(reversed(kept))
    text = f"{_HEADER}\n" + wrap_untrusted(body, source="conversation_history")
    stats["tokens"] = count(text)
    return text, stats


def working_set(
    turns: Sequence[Mapping[str, Any]],
    *,
    recent_turns: int = WORKING_SET_TURNS,
    limit: int = WORKING_SET_LIMIT,
) -> List[str]:
    """Evidence node IDs used by the most recent turns, newest first."""

    seen: List[str] = []
    for turn in reversed(list(turns)[-recent_turns:]):
        for key in ("cited_nodes", "packed_node_ids"):
            for node_id in turn.get(key) or []:
                if isinstance(node_id, str) and node_id and node_id not in seen:
                    seen.append(node_id)
                    if len(seen) >= limit:
                        return seen
    return seen
