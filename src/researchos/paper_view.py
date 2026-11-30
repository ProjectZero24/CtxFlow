"""Read a source with its claims located and coloured by evidence state.

Each claim of the source is placed in the stored source text, trying in order:

1. ``span`` - the extraction's recorded ``span_start``/``span_end`` when the
   text there still reads as the claim;
2. ``exact`` - the claim text verbatim;
3. ``normalized`` - the same words ignoring case, spacing and punctuation
   (also matches claims truncated at extraction);
4. ``approximate`` - the sentence sharing most content words (Dice >= 0.6),
   for claims an LLM reworded.

Claims that cannot be placed are listed as unlocated. Sentences in which the
authors name a limitation, open question or future work are marked too.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from researchos.claims import list_claims
from researchos.research_gaps import cue_kind, find_research_gaps, gap_cues, sentence_spans
from researchos.sources import SOURCE_NODE_TYPES

HIGHLIGHT_KINDS = ("contested", "stated_gap", "corroborated", "single_source", "rejected")
APPROXIMATE_MIN_DICE = 0.6
_WORD = re.compile(r"[^\W_]+")
_STOP = frozenset(
    "the a an and or of to in on for with by from as at is are was were be been this that these those "
    "we our it its their they which than then also can may not".split()
)


class PaperViewError(LookupError):
    """The requested source does not exist in the project."""


def _words(text: str) -> List[str]:
    return _WORD.findall((text or "").lower())


def _content(text: str) -> Set[str]:
    return {w for w in _words(text) if len(w) > 2 and w not in _STOP}


def _reads_as(segment: str, claim: str) -> bool:
    seg, want = _words(segment), _words(claim)
    return bool(want) and (seg == want or (len(want) >= 3 and seg[: len(want)] == want)
                           or (len(seg) >= 3 and want[: len(seg)] == seg))


def _word_pattern(claim: str) -> Optional[re.Pattern]:
    words = _WORD.findall(claim or "")[:60]
    if len(words) < 3:
        return None
    return re.compile(r"[\W_]+".join(re.escape(w) for w in words), re.IGNORECASE)


def locate_claim(
    text: str,
    claim: str,
    *,
    hints: Sequence[Tuple[int, int]] = (),
    sentences: Optional[List[Tuple[int, int]]] = None,
) -> Optional[Dict[str, Any]]:
    """Where *claim* appears in *text*: ``{start, end, match}`` or None."""
    if not text or not claim or not claim.strip():
        return None
    for start, end in hints:
        if 0 <= start < end <= len(text) and _reads_as(text[start:end], claim):
            return {"start": start, "end": end, "match": "span"}
    needle = claim.strip()
    position = text.find(needle)
    if position >= 0:
        return {"start": position, "end": position + len(needle), "match": "exact"}
    pattern = _word_pattern(needle)
    if pattern is not None:
        found = pattern.search(text)
        if found:
            return {"start": found.start(), "end": found.end(), "match": "normalized"}
    want = _content(needle)
    if len(want) < 4:
        return None
    best: Tuple[float, int, int] = (0.0, 0, 0)
    for start, end in sentences if sentences is not None else sentence_spans(text):
        have = _content(text[start:end])
        if not have:
            continue
        dice = 2 * len(want & have) / (len(want) + len(have))
        if dice > best[0]:
            best = (dice, start, end)
    if best[0] >= APPROXIMATE_MIN_DICE:
        return {"start": best[1], "end": best[2], "match": "approximate", "score": round(best[0], 3)}
    return None


def _span_hints(node: Any, source_id: str) -> List[Tuple[int, int]]:
    metadata = node.metadata or {}
    records = [r for r in metadata.get("extractions") or [] if isinstance(r, dict)
               and r.get("source_id") == source_id]
    if metadata.get("source_paper_node_id") == source_id:
        records.append(metadata)
    hints = []
    for record in records:
        start, end = record.get("span_start"), record.get("span_end")
        if isinstance(start, int) and isinstance(end, int):
            hints.append((start, end))
    return hints


def _relation_counts(graph: Any, claim_id: str) -> Dict[str, int]:
    counts = {"contradicts": 0, "supports": 0, "qualifies": 0}
    for edge in graph.graph.get_edges_to(claim_id) + graph.graph.get_edges_from(claim_id):
        other = edge.source_id if edge.target_id == claim_id else edge.target_id
        node = graph.graph.get_node(other)
        if node is None or node.node_type in SOURCE_NODE_TYPES:
            continue
        if edge.relation_type in ("contradicts", "supersedes"):
            counts["contradicts"] += 1
        elif edge.relation_type in counts:
            counts[edge.relation_type] += 1
    return counts


def highlight_kind(claim: Dict[str, Any]) -> str:
    """The one colour a claim is shown in (most actionable state first)."""
    if claim["review_status"] == "rejected":
        return "rejected"
    if claim["status"] in ("contested", "superseded") or claim["relations"]["contradicts"]:
        return "contested"
    if claim.get("gap_cue"):
        return "stated_gap"
    if (claim.get("source_count") or 0) > 1 or claim["relations"]["supports"]:
        return "corroborated"
    return "single_source"


def fallback_text(node: Any) -> Optional[Dict[str, Any]]:
    """Text recoverable from older sources ingested before texts were stored."""
    metadata = node.metadata or {}
    if metadata.get("demo_corpus"):
        try:
            from researchos.demo import load_corpus

            for record in load_corpus():
                same = (
                    (metadata.get("demo_id") and record.get("demo_id") == metadata.get("demo_id"))
                    or (metadata.get("arxiv_id") and record.get("arxiv_id") == metadata.get("arxiv_id"))
                    or str(record.get("title") or "").strip() == str(metadata.get("title") or "").strip()
                )
                if same and record.get("abstract"):
                    return {"kind": "abstract", "text": str(record["abstract"])}
        except Exception:  # noqa: BLE001 - corpus is optional
            pass
    if metadata.get("abstract"):
        return {"kind": "abstract", "text": str(metadata["abstract"])}
    # Uploads kept the first 5,000 characters after a "Paper: <title>" line.
    head, _, body = (node.content or "").partition("\n\n")
    if head.startswith("Paper:") and body.strip() and metadata.get("full_text_available"):
        return {"kind": "excerpts", "text": body}
    return None


def paper_view(
    graph: Any,
    project_id: str,
    source_id: str,
    *,
    texts: Any = None,
    text_record: Optional[Dict[str, Any]] = None,
    objective: str = "",
    cited: Sequence[str] = (),
) -> Dict[str, Any]:
    """The source, its text, located claim highlights, stated-gap cues and gaps."""
    node = graph.graph.get_node(source_id)
    if node is None or node.node_type not in SOURCE_NODE_TYPES:
        raise PaperViewError(f"Source {source_id!r} not found.")
    metadata = node.metadata or {}

    record = text_record
    if record is None and texts is not None:
        record = texts.load(project_id, source_id)
    if record is None:
        fallback = fallback_text(node)
        if fallback is not None:
            record = (texts.save(project_id, source_id, **fallback) if texts is not None else None) or {
                **fallback, "sections": [], "truncated": False,
            }
    text = str((record or {}).get("text") or "")
    sentences = sentence_spans(text) if text else []

    listed = list_claims(graph, project_id, source_id=source_id, limit=100_000,
                         objective=objective, cited=cited)["claims"]
    claims: List[Dict[str, Any]] = []
    highlights: List[Dict[str, Any]] = []
    for item in listed:
        claim_node = graph.graph.get_node(item["claim_id"])
        cue = cue_kind(item["text"] or "")
        item = {
            **item,
            "relations": _relation_counts(graph, item["claim_id"]),
            "gap_cue": cue[0] if cue else None,
        }
        item["highlight"] = highlight_kind(item)
        location = locate_claim(text, item["text"] or "", hints=_span_hints(claim_node, source_id),
                                sentences=sentences) if text else None
        item["location"] = location
        claims.append(item)
        if location:
            highlights.append({"claim_id": item["claim_id"], "kind": item["highlight"],
                               "review_status": item["review_status"], **location})
    highlights.sort(key=lambda h: (h["start"], -h["end"]))

    covered = [(h["start"], h["end"]) for h in highlights]
    cues = [
        cue for cue in (gap_cues(text) if text else [])
        if not any(start < cue["end"] and cue["start"] < end for start, end in covered)
    ]
    for cue in cues:
        cue.pop("text", None)

    gaps = find_research_gaps(graph, project_id, objective=objective, texts=texts,
                              source_id=source_id)["gaps"]
    located = [c for c in claims if c["location"]]
    return {
        "project_id": project_id,
        "source": {
            "source_id": source_id,
            "title": str(metadata.get("title") or node.content or source_id),
            "authors": list(metadata.get("authors") or []),
            "year": metadata.get("year"),
            "doi": metadata.get("doi") or None,
            "arxiv_id": metadata.get("arxiv_id") or None,
            "url": metadata.get("url") or metadata.get("source_url") or None,
            "access_status": metadata.get("access_status")
            or ("full_text" if metadata.get("full_text_available") else None),
        },
        "text_available": bool(text),
        "text_kind": (record or {}).get("kind") if text else None,
        "text": text,
        "truncated": bool((record or {}).get("truncated")),
        "sections": list((record or {}).get("sections") or []),
        "claims": claims,
        "highlights": highlights,
        "cues": cues,
        "gaps": gaps,
        "stats": {
            "claims": len(claims),
            "located": len(located),
            "approximate": sum(1 for c in located if c["location"]["match"] == "approximate"),
            "unlocated": len(claims) - len(located),
            "stated_gaps": len(cues) + sum(1 for c in claims if c["gap_cue"]),
            **{kind: sum(1 for c in claims if c["highlight"] == kind) for kind in HIGHLIGHT_KINDS},
        },
    }
