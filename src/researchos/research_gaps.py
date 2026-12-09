"""Deterministic research-gap detection over a project graph.

A gap is something the evidence does not settle yet. Six signals, none of
which need a model:

- ``conflict`` - two unrejected claims contradict each other;
- ``author_stated`` - a source itself names a limitation, open question or
  future work (cue phrases in claims and in stored source text);
- ``objective_coverage`` - a term of the project objective has no evidence, or
  only one source;
- ``uncorroborated`` - an accepted, objective-relevant or result claim rests on
  a single source with no supporting claim;
- ``untested_hypothesis`` - a hypothesis with no supporting or contradicting
  evidence;
- ``shallow_evidence`` - most sources are held as abstract or metadata only.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from researchos.claims import _FRAMING, is_claim, review_status
from researchos.project_store import stable_hash
from researchos.report_policy import topic_tokens
from researchos.sources import SOURCE_NODE_TYPES, claim_sources, node_status

GAP_KINDS = (
    "conflict", "author_stated", "objective_coverage",
    "uncorroborated", "untested_hypothesis", "shallow_evidence",
)
SEVERITIES = ("high", "medium", "low")
CUE_KINDS = ("limitation", "open_question", "future_work")
MAX_CUES_PER_SOURCE = 40
MAX_GAPS_PER_KIND = 60

_CUES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("future_work", re.compile(
        r"\b(?:future (?:work|research|studies|directions?|investigations?)"
        r"|(?:we )?leave (?:\w+ ){0,4}(?:for|to) future"
        r"|left (?:for|to) future"
        r"|remains? to be (?:seen|explored|investigated|determined|studied)"
        r"|further (?:work|research|investigation|study|studies|experiments?) (?:is|are|will be) "
        r"(?:needed|required|necessary|warranted)"
        r"|warrants? further (?:study|investigation|research))\b",
        re.IGNORECASE,
    )),
    ("open_question", re.compile(
        r"\b(?:open (?:question|problem|challenge|issue)s?"
        r"|(?:remains?|is still|are still|still) (?:unclear|unknown|unexplored|underexplored|"
        r"poorly understood|not well understood|an open|unresolved|unanswered)"
        r"|little is known|not well understood|poorly understood"
        r"|(?:has|have) (?:not yet|not|rarely|seldom) been (?:studied|explored|addressed|investigated|"
        r"examined|evaluated|considered)"
        r"|(?:under-?explored|under-?studied|under-?investigated)"
        r"|no (?:prior|previous|existing) (?:work|study|studies|research)"
        r"|(?:a |the )?lack of (?:\w+ ){0,3}(?:studies|research|evidence|work|data|benchmarks?|evaluation))\b",
        re.IGNORECASE,
    )),
    ("limitation", re.compile(
        r"\b(?:limitations?|(?:is|are) limited (?:to|by|in)|shortcomings?|drawbacks?|caveats?"
        r"|(?:does|do|did) not (?:generalize|scale|account for|address|consider|handle)"
        r"|(?:fails?|failed) to (?:generalize|scale|capture|account)"
        r"|(?:only|restricted to) (?:a )?(?:small|single|limited)"
        r"|struggles? (?:to|with))\b",
        re.IGNORECASE,
    )),
)

_RESOLVES = re.compile(
    r"\b(?:address\w*|overcom\w*|transcend\w*|mitigat\w*|alleviat\w*|tackl\w*|solv\w*|resolv\w*"
    r"|remed\w*|circumvent\w*|eliminat\w*|avoid\w*|remov\w*|bypass\w*|fix\w*)\b(?:\W+\w+){0,3}\W*$",
    re.IGNORECASE,
)

_SUGGESTIONS = {
    "conflict": "Find work that tests both positions directly, or check whether the claims differ in setting, data or metric.",
    "author_stated": "Search for follow-up work that addresses this; if none exists it is a candidate research direction.",
    "objective_coverage": "Search the literature for this aspect of the objective, or narrow the objective.",
    "uncorroborated": "Look for replications or independent evaluations before relying on this claim.",
    "untested_hypothesis": "Find or design evidence that supports or refutes this hypothesis.",
    "shallow_evidence": "Upload or fetch full texts; abstracts rarely state limitations and conditions.",
}
_SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}
_KIND_RANK = {k: i for i, k in enumerate(GAP_KINDS)}
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n\s*")
_CONFLICT_RELATIONS = frozenset({"contradicts"})
_EVIDENCE_RELATIONS = frozenset({"supports", "contradicts", "qualifies", "evaluated_on"})
_RESULT_TYPES = frozenset({"result", "finding"})


def cue_kind(sentence: str) -> Optional[Tuple[str, str]]:
    """``(kind, cue phrase)`` when *sentence* states a gap, else None."""
    for kind, pattern in _CUES:
        for match in pattern.finditer(sentence or ""):
            # "addresses / overcomes these limitations" claims a fix, not a gap.
            if kind == "limitation" and _RESOLVES.search(sentence[max(0, match.start() - 60):match.start()]):
                continue
            return kind, match.group(0)
    return None


def sentence_spans(text: str) -> List[Tuple[int, int]]:
    """Character spans of the sentences (and lines) of *text*."""
    spans: List[Tuple[int, int]] = []
    start = 0
    for match in _SENTENCE_BOUNDARY.finditer(text or ""):
        if match.start() > start:
            spans.append((start, match.start()))
        start = match.end()
    if start < len(text or ""):
        spans.append((start, len(text)))
    result = []
    for begin, end in spans:
        segment = text[begin:end]
        stripped = segment.strip()
        if stripped:
            begin += len(segment) - len(segment.lstrip())
            result.append((begin, begin + len(stripped)))
    return result


def gap_cues(text: str, *, limit: int = MAX_CUES_PER_SOURCE) -> List[Dict[str, Any]]:
    """Sentences of *text* in which the authors name a gap."""
    cues: List[Dict[str, Any]] = []
    for start, end in sentence_spans(text):
        sentence = text[start:end]
        if len(sentence) < 25:
            continue
        found = cue_kind(sentence)
        if found:
            cues.append({"start": start, "end": end, "kind": found[0], "cue": found[1], "text": sentence})
            if len(cues) >= limit:
                break
    return cues


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", (text or "").lower()))


def _in_project(node: Any, project_id: str) -> bool:
    return str((node.metadata or {}).get("project_id") or project_id) == project_id


def _title(graph: Any, source_id: str) -> str:
    node = graph.graph.get_node(source_id)
    if node is None:
        return ""
    return str((node.metadata or {}).get("title") or node.content or source_id)[:200]


def _gap(kind: str, severity: str, title: str, detail: str, *, key: Any,
         claim_ids: Sequence[str] = (), source_ids: Sequence[str] = (),
         evidence: Sequence[Dict[str, Any]] = (), **extra: Any) -> Dict[str, Any]:
    return {
        "gap_id": f"gap-{kind}-{stable_hash([kind, key], length=12)}",
        "kind": kind,
        "severity": severity,
        "title": title,
        "detail": detail,
        "claim_ids": list(dict.fromkeys(claim_ids)),
        "source_ids": sorted(set(source_ids)),
        "evidence": list(evidence),
        "suggestion": _SUGGESTIONS[kind],
        **extra,
    }


def find_research_gaps(
    graph: Any,
    project_id: str,
    *,
    objective: str = "",
    texts: Any = None,
    source_id: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    """Rank the project's open gaps; *source_id* keeps those involving one source."""
    nodes = [n for n in graph.graph.all_nodes() if _in_project(n, project_id)]
    claims = [n for n in nodes if is_claim(n) and review_status(n) != "rejected"]
    sources = [n for n in nodes if n.node_type in SOURCE_NODE_TYPES]
    claim_by_id = {n.id: n for n in claims}
    sources_of = {n.id: claim_sources(graph, n.id) for n in claims}

    def evidence_for(node: Any) -> Dict[str, Any]:
        ids = sources_of.get(node.id) or []
        return {
            "claim_id": node.id,
            "text": (node.content or "")[:400],
            "source_id": ids[0] if ids else None,
            "source_title": _title(graph, ids[0]) if ids else "",
            "review_status": review_status(node),
        }

    gaps: List[Dict[str, Any]] = []

    # 1. Unresolved contradictions between claims.
    seen_pairs: Set[Tuple[str, str]] = set()
    for node in claims:
        for edge in graph.graph.get_edges_from(node.id):
            other = claim_by_id.get(edge.target_id)
            if edge.relation_type not in _CONFLICT_RELATIONS or other is None:
                continue
            pair = tuple(sorted((node.id, other.id)))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            if "superseded" in (node_status(node), node_status(other)):
                continue
            gaps.append(_gap(
                "conflict", "high", "Sources disagree",
                f"“{(node.content or '')[:120]}” is contradicted by “{(other.content or '')[:120]}”.",
                key=pair, claim_ids=pair,
                source_ids=sources_of[node.id] + sources_of[other.id],
                evidence=[evidence_for(node), evidence_for(other)],
            ))

    # 2. Gaps the authors state themselves: in claims, then in stored source text.
    stated: Dict[str, Dict[str, Any]] = {}
    for node in claims:
        found = cue_kind(node.content or "")
        if not found:
            continue
        key = _norm(node.content)
        stated[key] = _gap(
            "author_stated", "medium", f"Stated {found[0].replace('_', ' ')}",
            (node.content or "")[:400], key=key, claim_ids=[node.id],
            source_ids=sources_of[node.id], evidence=[evidence_for(node)],
            cue_kind=found[0], cue=found[1],
        )
    if texts is not None:
        for source in sources:
            if source_id and source.id != source_id:
                continue
            record = texts.load(project_id, source.id)
            if not record:
                continue
            for cue in gap_cues(record["text"]):
                key = _norm(cue["text"])
                if key in stated:
                    continue
                stated[key] = _gap(
                    "author_stated", "medium", f"Stated {cue['kind'].replace('_', ' ')}",
                    cue["text"][:400], key=key, source_ids=[source.id],
                    evidence=[{"claim_id": None, "text": cue["text"][:400], "source_id": source.id,
                               "source_title": _title(graph, source.id), "span": [cue["start"], cue["end"]]}],
                    cue_kind=cue["kind"], cue=cue["cue"],
                )
    gaps.extend(stated.values())

    # 3. Objective terms the evidence does not cover.
    wanted = sorted(topic_tokens(objective))
    if wanted and not source_id:
        claim_tokens = {n.id: topic_tokens(n.content or "") for n in claims}
        for term in wanted:
            matching = [n for n in claims if term in claim_tokens[n.id]]
            covering = {s for n in matching for s in sources_of[n.id]}
            if not matching:
                gaps.append(_gap(
                    "objective_coverage", "high", f"No evidence for “{term}”",
                    f"The objective mentions “{term}” but no claim in the project does.",
                    key=term, term=term,
                ))
            elif len(covering) <= 1:
                gaps.append(_gap(
                    "objective_coverage", "low", f"Thin evidence for “{term}”",
                    f"Only {len(matching)} claim(s) from a single source mention “{term}”.",
                    key=term, claim_ids=[n.id for n in matching[:10]], source_ids=covering,
                    evidence=[evidence_for(n) for n in matching[:3]], term=term,
                ))

    # 4. Important claims resting on one source.
    objective_tokens = set(wanted)
    for node in claims:
        if node.node_type == "hypothesis" or _FRAMING.match(node.content or ""):
            continue
        if len(sources_of[node.id]) != 1 or node_status(node) in ("contested", "superseded"):
            continue
        relations = {e.relation_type for e in graph.graph.get_edges_to(node.id)
                     if e.source_id in claim_by_id}
        if "supports" in relations:
            continue
        accepted = review_status(node) == "accepted"
        relevant = bool(objective_tokens) and (
            len(objective_tokens & topic_tokens(node.content or "")) / len(objective_tokens) >= 0.3
        )
        if not (accepted or relevant or node.node_type in _RESULT_TYPES):
            continue
        gaps.append(_gap(
            "uncorroborated", "medium" if accepted or relevant else "low",
            "Single-source claim", (node.content or "")[:400], key=node.id,
            claim_ids=[node.id], source_ids=sources_of[node.id], evidence=[evidence_for(node)],
        ))

    # 5. Hypotheses no evidence speaks to.
    for node in claims:
        if node.node_type != "hypothesis":
            continue
        edges = graph.graph.get_edges_to(node.id) + graph.graph.get_edges_from(node.id)
        if any(e.relation_type in _EVIDENCE_RELATIONS for e in edges):
            continue
        gaps.append(_gap(
            "untested_hypothesis", "medium", "Untested hypothesis", (node.content or "")[:400],
            key=node.id, claim_ids=[node.id], source_ids=sources_of[node.id],
            evidence=[evidence_for(node)],
        ))

    # 6. Evidence held mostly as abstracts.
    if not source_id and len(sources) >= 2:
        shallow = [s for s in sources if not _has_full_text(s)]
        if len(shallow) / len(sources) > 0.5:
            gaps.append(_gap(
                "shallow_evidence", "low", "Mostly abstract-level evidence",
                f"{len(shallow)} of {len(sources)} sources are held as abstract or metadata only.",
                key=len(sources), source_ids=[s.id for s in shallow[:20]],
            ))

    if source_id:
        gaps = [g for g in gaps if source_id in g["source_ids"]]
    gaps = _cap_per_kind(gaps)
    gaps.sort(key=lambda g: (_SEVERITY_RANK[g["severity"]], _KIND_RANK[g["kind"]],
                             -len(g["claim_ids"]), g["gap_id"]))
    counts = {kind: 0 for kind in GAP_KINDS}
    severity_counts = {s: 0 for s in SEVERITIES}
    for gap in gaps:
        counts[gap["kind"]] += 1
        severity_counts[gap["severity"]] += 1
    return {
        "project_id": project_id,
        "objective": objective,
        "gaps": gaps[:limit],
        "total": len(gaps),
        "counts": counts,
        "severity_counts": severity_counts,
    }


def _has_full_text(node: Any) -> bool:
    metadata = node.metadata or {}
    return bool(
        metadata.get("page_count") or metadata.get("full_text_available")
        or metadata.get("access_status") == "full_text"
    )


def _cap_per_kind(gaps: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    kept: List[Dict[str, Any]] = []
    per_kind: Dict[str, int] = {}
    for gap in sorted(gaps, key=lambda g: (_SEVERITY_RANK[g["severity"]], g["gap_id"])):
        if per_kind.get(gap["kind"], 0) >= MAX_GAPS_PER_KIND:
            continue
        per_kind[gap["kind"]] = per_kind.get(gap["kind"], 0) + 1
        kept.append(gap)
    return kept
