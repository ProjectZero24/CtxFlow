"""Query engine — hybrid dense + lexical + recency + proximity scoring.

Two scoring paths are supported:

* **Hybrid** (default when ``CtxFlowConfig.retrieval_mode == "hybrid"`` and
  ``embedding_enabled`` is true): tag Jaccard, BM25 and dense cosine are
  fused with reciprocal-rank fusion (RRF) into one normalized relevance
  feature. The composite score is still
  ``α·relevance + β·recency + γ·proximity``, so the existing weights remain
  meaningful, and ``score_breakdown`` exposes every individual signal.
* **Lexical** (``retrieval_mode="lexical"``, ``embedding_enabled=False``, or
  any query with an explicit ``weights`` override): the original
  ``α·tag_overlap + β·recency + γ·proximity`` formula is used unchanged.
  This is both the fallback and the backward-compatible manual control path.

When ``include_superseded`` is ``False`` (the default), nodes with
status ``"superseded"`` are excluded from results. Nodes with status
``"contested"`` are included but flagged in the score breakdown.
"""

from __future__ import annotations

import time
from typing import Dict, List, Optional, Set, Tuple

from ctxflow.extractors import Extractor
from ctxflow.governance import GovernanceEngine
from ctxflow.graph import ContextGraph
from ctxflow.models import CtxFlowConfig, Node, NodeStatus, QueryResult
from ctxflow.retrieval import QuerySignals, RetrievalService


class QueryEngine:
    """Stateless query processor."""

    def __init__(
        self,
        config: CtxFlowConfig,
        extractor: Extractor,
        governance: GovernanceEngine,
        retrieval: Optional[RetrievalService] = None,
    ) -> None:
        self.config = config
        self.extractor = extractor
        self.governance = governance
        self.retrieval = retrieval or RetrievalService(config)

    def query(
        self,
        graph: ContextGraph,
        context: str,
        k: int = 5,
        weights: Optional[Tuple[float, float, float]] = None,
        anchor: Optional[str] = None,
        include_superseded: bool = False,
    ) -> List[QueryResult]:
        """Score all nodes and return the top-*k* results.

        Parameters
        ----------
        graph : ContextGraph
            The graph to query.
        context : str
            Natural-language query string (tags are auto-extracted).
        k : int
            Number of results to return.
        weights : tuple[float, float, float] | None
            Override ``(alpha, beta, gamma)`` for this query. Providing
            explicit weights selects the legacy lexical scoring path so the
            requested weighting is applied exactly.
        anchor : str | None
            Node ID to use as the proximity anchor.
        include_superseded : bool
            If ``False`` (default), nodes with status ``"superseded"``
            are excluded from results. Set to ``True`` to include them
            (useful for provenance auditing).

        Returns
        -------
        list[QueryResult]
            Top-k nodes sorted by descending score.
        """
        alpha, beta, gamma = weights or (
            self.config.alpha,
            self.config.beta,
            self.config.gamma,
        )
        use_hybrid = weights is None and self.retrieval.hybrid_enabled

        # 1. Extract tags from the query context.
        query_tags: Set[str] = self.extractor.extract_tags(context)

        # 2. Compute BFS distances from anchor (if provided).
        bfs_distances: Dict[str, int] = {}
        if anchor and graph.has_node(anchor):
            bfs_distances = graph.bfs_distances(
                anchor, max_depth=self.config.bfs_max_depth
            )

        # 3. Score every node.
        now = time.time()
        all_nodes: List[Node] = graph.all_nodes()
        signals = QuerySignals()
        if use_hybrid and all_nodes:
            signals = self.retrieval.query_signals(
                graph, context, query_tags, nodes=all_nodes
            )
        results: List[QueryResult] = []

        for node in all_nodes:
            # Filter out superseded nodes unless explicitly requested.
            if not include_superseded and node.status == NodeStatus.SUPERSEDED:
                continue

            # Recency: 1 / (1 + age_in_seconds).
            age = max(now - node.timestamp, 0.0)
            recency_score = 1.0 / (1.0 + age)

            # Proximity: 1 / (1 + hop_distance), or 0 if unreachable / no anchor.
            if anchor and node.id in bfs_distances:
                proximity_score = 1.0 / (1.0 + bfs_distances[node.id])
            elif anchor and node.id == anchor:
                proximity_score = 1.0  # Anchor itself has max proximity.
            else:
                proximity_score = 0.0

            if use_hybrid:
                tag_score = signals.tag_overlap.get(node.id, 0.0)
                lexical_score = signals.lexical.get(node.id, 0.0)
                dense_score = signals.dense.get(node.id, 0.0)
                relevance = signals.relevance.get(node.id, 0.0)
                score = (
                    alpha * relevance
                    + beta * recency_score
                    + gamma * proximity_score
                )
                breakdown = {
                    "tag_overlap": tag_score,
                    "lexical": lexical_score,
                    "dense": dense_score,
                    "relevance": relevance,
                    "recency": recency_score,
                    "proximity": proximity_score,
                }
            else:
                # Legacy lexical formula (also the explicit-weights path).
                tag_score = ContextGraph.jaccard(query_tags, node.tags)
                score = (
                    alpha * tag_score
                    + beta * recency_score
                    + gamma * proximity_score
                )
                breakdown = {
                    "tag_overlap": tag_score,
                    "recency": recency_score,
                    "proximity": proximity_score,
                }

            # Degree normalization (if enabled).
            degree = graph.total_degree(node.id)
            score = self.governance.normalize_score(score, degree)

            # Flag contested nodes so consumers can surface warnings.
            if node.status == NodeStatus.CONTESTED:
                breakdown["contested"] = 1.0

            results.append(
                QueryResult(
                    node=node,
                    score=score,
                    score_breakdown=breakdown,
                )
            )

        # 4. Sort descending by score, take top-k.
        results.sort(key=lambda r: r.score, reverse=True)
        top_k = results[:k]

        # 5. Update access tracking on returned nodes.
        for result in top_k:
            result.node.touch()

        return top_k
