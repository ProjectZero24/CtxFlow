"""Budget-aware evidence packing.

Given candidate evidence nodes and a token budget, choose what the model sees:

1. Score each candidate by retrieval score, lexical relevance to the question
   and where it came from (evidence already used in this conversation, or cited
   by a research subagent, is preferred for continuity).
2. Drop near-duplicates.
3. Select greedily with maximal marginal relevance so one source cannot crowd
   out the rest.
4. Fit each pick at the richest detail tier the budget allows: the full text,
   the most relevant passages of a long text, or a one-line summary.
5. Group picks by source and order the groups so the strongest material sits
   at the start and end of the prompt (lost-in-the-middle mitigation).

The result records what was included, condensed or dropped and why.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set

from researchos.context_window import count_tokens

PASSAGE_TOKENS = 220
SUMMARY_TOKENS = 60
MMR_LAMBDA = 0.75
DUPLICATE_JACCARD = 0.85
RELEVANCE_FLOOR = 0.12
# One item may use at most this share of the budget unless it is alone.
MAX_ITEM_SHARE = 0.35
# Node header plus untrusted-content markers around each evidence block.
ITEM_OVERHEAD_TOKENS = 48
ORIGIN_BOOST = {"retrieved": 0.0, "ingested": 0.08, "session": 0.15, "subagent": 0.2}
# Kept even when weakly related lexically: continuity with this conversation.
PROTECTED_ORIGINS = frozenset({"session", "subagent"})

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9\-]+")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")
_STOPWORDS = frozenset(
    "the a an and or of to in on for with by from as at is are was were be been being "
    "this that these those it its into than then there their them they what which who "
    "whom how why when where does do did can could should would may might will shall "
    "about over under between versus vs not no yes more most less least any some such "
    "also only very much many each other compare compared explain describe".split()
)

TokenCounter = Callable[[str], int]


def _words(text: str) -> List[str]:
    return _WORD_RE.findall(text.lower())


def query_terms(query: str) -> Set[str]:
    return {w for w in _words(query) if len(w) > 2 and w not in _STOPWORDS}


def lexical_relevance(terms: Set[str], text: str) -> float:
    """Share of the question's content terms that appear in ``text``."""

    if not terms or not text:
        return 0.0
    words = set(_words(text))
    hits = sum(1 for term in terms if term in words or any(w.startswith(term) for w in words))
    return hits / len(terms)


def _shingles(text: str, size: int = 3) -> Set[str]:
    words = _words(text)
    if len(words) < size:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i : i + size]) for i in range(len(words) - size + 1)}


def _jaccard(left: Set[str], right: Set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def split_passages(text: str, max_tokens: int = PASSAGE_TOKENS, count: TokenCounter = count_tokens) -> List[str]:
    """Split on paragraphs, then sentences, into passages of about ``max_tokens``."""

    passages: List[str] = []
    for paragraph in re.split(r"\n\s*\n", text.strip()):
        paragraph = " ".join(paragraph.split())
        if not paragraph:
            continue
        if count(paragraph) <= max_tokens:
            passages.append(paragraph)
            continue
        current: List[str] = []
        for sentence in _SENTENCE_RE.split(paragraph):
            candidate = " ".join(current + [sentence])
            if current and count(candidate) > max_tokens:
                passages.append(" ".join(current))
                current = [sentence]
            else:
                current.append(sentence)
        if current:
            passages.append(" ".join(current))
    return passages


def condense(text: str, max_tokens: int, count: TokenCounter = count_tokens) -> str:
    """Leading sentences of ``text`` that fit in ``max_tokens``."""

    text = " ".join(text.split())
    if count(text) <= max_tokens:
        return text
    kept: List[str] = []
    for sentence in _SENTENCE_RE.split(text):
        if count(" ".join(kept + [sentence])) > max_tokens:
            break
        kept.append(sentence)
    if kept:
        return " ".join(kept) + " …"
    # A single sentence longer than the budget: cut on words.
    words = text.split()
    cut: List[str] = []
    for word in words:
        if count(" ".join(cut + [word])) > max_tokens:
            break
        cut.append(word)
    return " ".join(cut) + " …"


@dataclass
class EvidenceCandidate:
    node_id: str
    text: str
    score: float = 0.0
    summary: str = ""
    node_type: str = ""
    status: str = ""
    source_key: str = ""
    title: str = ""
    origin: str = "retrieved"


@dataclass
class PackedEvidence:
    node_id: str
    text: str
    tokens: int
    tier: str  # "full" | "excerpt" | "summary"
    score: float
    node_type: str = ""
    status: str = ""
    source_key: str = ""
    title: str = ""
    origin: str = "retrieved"


@dataclass
class PackResult:
    items: List[PackedEvidence]
    budget: int
    tokens_used: int
    candidates: int
    dropped: List[Dict[str, str]] = field(default_factory=list)

    @property
    def node_ids(self) -> List[str]:
        return [item.node_id for item in self.items]

    def report(self) -> Dict[str, object]:
        tiers: Dict[str, int] = {}
        for item in self.items:
            tiers[item.tier] = tiers.get(item.tier, 0) + 1
        return {
            "budget": self.budget,
            "tokens_used": self.tokens_used,
            "candidates": self.candidates,
            "included": [
                {
                    "node_id": item.node_id,
                    "tier": item.tier,
                    "tokens": item.tokens,
                    "score": round(item.score, 4),
                    "origin": item.origin,
                }
                for item in self.items
            ],
            "tiers": tiers,
            "dropped": self.dropped,
        }


def _excerpt(
    text: str, terms: Set[str], target: int, count: TokenCounter
) -> str:
    """Most relevant passages of a long text, in original order, within ``target``."""

    passages = split_passages(text, count=count)
    if not passages:
        return ""
    ranked = sorted(
        range(len(passages)),
        key=lambda i: (lexical_relevance(terms, passages[i]), -i),
        reverse=True,
    )
    chosen: List[int] = []
    used = 0
    for index in ranked:
        tokens = count(passages[index])
        if used + tokens > target:
            continue
        chosen.append(index)
        used += tokens
    if not chosen:
        return condense(passages[ranked[0]], target, count)
    chosen.sort()
    parts: List[str] = []
    previous = -1
    for index in chosen:
        if previous >= 0 and index != previous + 1:
            parts.append("…")
        parts.append(passages[index])
        previous = index
    return " ".join(parts)


def _ordered(items: List[PackedEvidence]) -> List[PackedEvidence]:
    """Group by source; strongest groups at the start and the end."""

    groups: Dict[str, List[PackedEvidence]] = {}
    for item in sorted(items, key=lambda x: x.score, reverse=True):
        groups.setdefault(item.source_key or item.node_id, []).append(item)
    ranked = list(groups.values())
    arranged = ranked[0::2] + list(reversed(ranked[1::2]))
    return [item for group in arranged for item in group]


def pack_evidence(
    query: str,
    candidates: Iterable[EvidenceCandidate],
    budget: int,
    *,
    count: TokenCounter = count_tokens,
    exclude: Optional[Set[str]] = None,
) -> PackResult:
    """Choose and fit evidence for ``query`` within ``budget`` tokens."""

    exclude = exclude or set()
    terms = query_terms(query)
    merged: Dict[str, EvidenceCandidate] = {}
    for candidate in candidates:
        if not candidate.node_id or not (candidate.text or candidate.summary):
            continue
        if candidate.node_id in exclude:
            continue
        existing = merged.get(candidate.node_id)
        if existing is None:
            merged[candidate.node_id] = candidate
            continue
        # Same node from several channels: keep the best score and origin.
        if ORIGIN_BOOST.get(candidate.origin, 0) > ORIGIN_BOOST.get(existing.origin, 0):
            existing.origin = candidate.origin
        existing.score = max(existing.score, candidate.score)

    pool = list(merged.values())
    dropped: List[Dict[str, str]] = []
    if not pool or budget <= 0:
        return PackResult([], max(0, budget), 0, len(pool), dropped)

    top_score = max((c.score for c in pool), default=0.0) or 1.0
    scored: List[tuple] = []
    for candidate in pool:
        body = candidate.text or candidate.summary
        relevance = lexical_relevance(terms, f"{candidate.title} {body}")
        retrieval = max(0.0, candidate.score) / top_score
        value = 0.55 * retrieval + 0.45 * relevance + ORIGIN_BOOST.get(candidate.origin, 0.0)
        scored.append((value, candidate, _shingles(body), set(_words(body))))
    scored.sort(key=lambda row: row[0], reverse=True)

    # Near-duplicate removal keeps the higher-valued copy.
    unique: List[tuple] = []
    for row in scored:
        duplicate_of = next(
            (kept[1].node_id for kept in unique if _jaccard(row[2], kept[2]) >= DUPLICATE_JACCARD),
            None,
        )
        if duplicate_of:
            dropped.append({"node_id": row[1].node_id, "reason": f"duplicate of {duplicate_of}"})
        elif row[0] < RELEVANCE_FLOOR and row[1].origin not in PROTECTED_ORIGINS:
            dropped.append({"node_id": row[1].node_id, "reason": "below relevance floor"})
        else:
            unique.append(row)

    selected: List[PackedEvidence] = []
    selected_words: List[Set[str]] = []
    used = 0
    remaining_rows = list(unique)
    while remaining_rows:
        def mmr(row: tuple) -> float:
            if not selected_words:
                return row[0]
            similarity = max(_jaccard(row[3], words) for words in selected_words)
            return MMR_LAMBDA * row[0] - (1 - MMR_LAMBDA) * similarity

        best = max(remaining_rows, key=mmr)
        remaining_rows.remove(best)
        value, candidate, _, words = best
        room = budget - used - ITEM_OVERHEAD_TOKENS
        if room <= 0:
            dropped.append({"node_id": candidate.node_id, "reason": "budget exhausted"})
            continue
        cap = room if not selected and not remaining_rows else max(
            SUMMARY_TOKENS, min(room, int(budget * MAX_ITEM_SHARE))
        )
        full = " ".join((candidate.text or candidate.summary).split())
        full_tokens = count(full)
        if full_tokens <= min(room, cap):
            text, tier, tokens = full, "full", full_tokens
        else:
            text = _excerpt(candidate.text, terms, min(room, cap), count) if candidate.text else ""
            tier = "excerpt"
            tokens = count(text)
            if not text or tokens > room:
                text = condense(candidate.summary or full, min(room, SUMMARY_TOKENS), count)
                tier = "summary"
                tokens = count(text)
            if not text or tokens > room:
                dropped.append({"node_id": candidate.node_id, "reason": "did not fit the budget"})
                continue
        selected.append(
            PackedEvidence(
                node_id=candidate.node_id,
                text=text,
                tokens=tokens,
                tier=tier,
                score=value,
                node_type=candidate.node_type,
                status=candidate.status,
                source_key=candidate.source_key,
                title=candidate.title,
                origin=candidate.origin,
            )
        )
        selected_words.append(words)
        used += tokens + ITEM_OVERHEAD_TOKENS

    return PackResult(_ordered(selected), budget, used, len(pool), dropped)


def render_evidence(
    items: Sequence[PackedEvidence],
    wrap: Callable[[str, str], str],
    label: Callable[[PackedEvidence], str] = lambda item: "",
) -> str:
    """Render packed evidence grouped under source headings for the prompt."""

    blocks: List[str] = []
    current_source: Optional[str] = None
    for item in items:
        source = item.source_key or item.node_id
        if source != current_source and item.title:
            blocks.append(f"### Source: {item.title}")
        current_source = source
        status = f", {item.status}" if item.status and item.status != "active" else ""
        detail = "" if item.tier == "full" else f", {item.tier}"
        blocks.append(
            wrap(
                f"[Node:{item.node_id}] ({item.node_type or 'node'}{status}{detail}){label(item)} {item.text}",
                f"node:{item.node_id}",
            )
        )
    return "\n\n".join(blocks)
