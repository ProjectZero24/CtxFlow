"""Core context graph with explicit four-layer edge storage.

The graph keeps node payloads (text, tags, embeddings, metadata) in Python and
routes edges into four layers: ``temporal``, ``provenance``, ``causal`` and
``entity``. When the optional ``ctxflow_rust`` extension is available it owns
the compact node table and per-layer adjacency (CSR + delta tombstones), and
BFS/degree queries run in Rust. Otherwise a NetworkX multigraph is used as a
drop-in fallback so installations without the native build keep working.

ContextGraph provides O(1) node/edge insertion, BFS traversal, and tag-based
candidate retrieval. It does NOT implement scoring or governance — those are
separate modules that operate on the graph.
"""

from __future__ import annotations

import logging
import os
from collections import deque
from typing import Any, Dict, List, Optional, Set, Tuple

import networkx as nx

from ctxflow.models import Edge, Node, NodeStatus, ProvenanceChain, ProvenanceStep
from ctxflow.vocabulary import (
    RELATIONS,
    GraphLayer,
    RelationCategory,
    layer_for_relation,
    relations_in,
)

_LOGGER = logging.getLogger(__name__)
_BACKEND_ENV = "CTXFLOW_GRAPH_BACKEND"
_REQUIRED_RUST_METHODS = (
    "add_edge",
    "add_node",
    "bfs_distances",
    "edges_between",
    "edges_from",
    "edges_to",
    "has_edge",
    "has_node",
    "in_degree",
    "layer_counts",
    "out_degree",
    "register_relation",
    "relation_layer",
    "remove_edge",
    "remove_node",
)

# Internal edge tuple:
# (source, target, relation, weight, confidence, origin,
#  valid_from_micros, valid_to_micros, layer)
_EdgeRow = Tuple[str, str, str, float, float, str, int, int, str]


def _micros(seconds: float) -> int:
    """Convert Python epoch seconds to the core's epoch microseconds."""
    return int(round(float(seconds) * 1_000_000))


def _rust_graph_class() -> Any:
    try:
        import ctxflow_rust  # type: ignore[import-not-found]
    except ImportError:
        return None
    cls = getattr(ctxflow_rust, "Graph", None)
    if cls is None or not all(hasattr(cls, name) for name in _REQUIRED_RUST_METHODS):
        # An older experimental wheel only exposes a subset; fall back until
        # the binding is rebuilt.
        return None
    return cls


def resolve_graph_backend(backend: Optional[str] = None) -> str:
    """Resolve ``auto`` / ``rust`` / ``python`` to an available backend name.

    ``backend=None`` reads ``CTXFLOW_GRAPH_BACKEND`` (default ``auto``).
    An explicit ``auto`` also defers to the environment override.
    """
    raw = backend
    if raw is None:
        raw = os.getenv(_BACKEND_ENV, "auto")
    choice = str(raw or "auto").strip().lower()
    if choice == "auto":
        env_raw = os.getenv(_BACKEND_ENV)
        if env_raw:
            env_choice = env_raw.strip().lower() or "auto"
            if env_choice not in {"auto", "rust", "python", "networkx"}:
                raise ValueError(
                    f"unknown graph backend {env_raw!r}; expected auto, rust or python"
                )
            choice = env_choice
    if choice == "networkx":
        choice = "python"
    if choice not in {"auto", "rust", "python"}:
        raise ValueError(
            f"unknown graph backend {raw!r}; expected auto, rust or python"
        )
    if choice == "python":
        return "python"
    if _rust_graph_class() is not None:
        return "rust"
    if choice == "rust":
        raise ImportError(
            "The Rust graph backend was requested but ctxflow_rust is not built. "
            "Install it with: python -m pip install .\\rust\\ctxflow-python"
        )
    return "python"


class _PythonTopology:
    """NetworkX fallback implementing the same topology surface as Rust."""

    def __init__(self) -> None:
        self._g: nx.MultiDiGraph = nx.MultiDiGraph()

    @staticmethod
    def _row(source: str, target: str, data: dict) -> _EdgeRow:
        relation = data.get("relation_type", "related_to")
        timestamp = float(data.get("timestamp", 0.0))
        micros = _micros(timestamp)
        return (
            source,
            target,
            relation,
            float(data.get("weight", 1.0)),
            float(data.get("confidence", 1.0)),
            str(data.get("created_by", "rule")),
            micros,
            micros,
            layer_for_relation(relation).value,
        )

    def add_node(self, node: Node) -> None:
        self._g.add_node(node.id, data=node)

    def remove_node(self, node_id: str) -> bool:
        if node_id not in self._g:
            return False
        self._g.remove_node(node_id)
        return True

    def add_edge(self, edge: Edge) -> bool:
        self._g.add_edge(
            edge.source_id,
            edge.target_id,
            key=edge.relation_type,
            relation_type=edge.relation_type,
            weight=edge.weight,
            timestamp=edge.timestamp,
            metadata=edge.metadata,
            confidence=edge.confidence,
            created_by=edge.created_by,
        )
        return True

    def remove_edge(
        self, source_id: str, target_id: str, relation_type: Optional[str]
    ) -> int:
        if not self._g.has_edge(source_id, target_id):
            return 0
        if relation_type is None:
            keys = list(self._g[source_id][target_id])
            for key in keys:
                self._g.remove_edge(source_id, target_id, key=key)
            return len(keys)
        if relation_type not in self._g[source_id][target_id]:
            return 0
        self._g.remove_edge(source_id, target_id, key=relation_type)
        return 1

    def has_edge(
        self, source_id: str, target_id: str, relation_type: Optional[str] = None
    ) -> bool:
        if relation_type is None:
            return self._g.has_edge(source_id, target_id)
        return self._g.has_edge(source_id, target_id, key=relation_type)

    def edges_from(self, node_id: str) -> List[_EdgeRow]:
        if node_id not in self._g:
            return []
        return [
            self._row(node_id, target, data)
            for _, target, data in self._g.out_edges(node_id, data=True)
        ]

    def edges_to(self, node_id: str) -> List[_EdgeRow]:
        if node_id not in self._g:
            return []
        return [
            self._row(source, node_id, data)
            for source, _, data in self._g.in_edges(node_id, data=True)
        ]

    def edges_between(self, source_id: str, target_id: str) -> List[_EdgeRow]:
        if not self._g.has_edge(source_id, target_id):
            return []
        return [
            self._row(source_id, target_id, data)
            for data in self._g[source_id][target_id].values()
        ]

    def out_degree(self, node_id: str) -> int:
        if node_id not in self._g:
            return 0
        return int(self._g.out_degree(node_id))

    def in_degree(self, node_id: str) -> int:
        if node_id not in self._g:
            return 0
        return int(self._g.in_degree(node_id))

    def bfs_distances(self, start_id: str, max_depth: int) -> Dict[str, int]:
        if start_id not in self._g:
            return {}
        visited: Dict[str, int] = {}
        queue: deque[Tuple[str, int]] = deque([(start_id, 0)])
        seen: Set[str] = {start_id}
        while queue:
            current, depth = queue.popleft()
            if depth > 0:
                visited[current] = depth
            if depth >= max_depth:
                continue
            neighbors = set(self._g.successors(current)) | set(
                self._g.predecessors(current)
            )
            for nbr in neighbors:
                if nbr not in seen:
                    seen.add(nbr)
                    queue.append((nbr, depth + 1))
        return visited

    def smooth_layer_counts(self) -> Dict[str, int]:
        counts = {layer.value: 0 for layer in GraphLayer}
        for _, _, data in self._g.edges(data=True):
            layer = layer_for_relation(data.get("relation_type", "related_to"))
            counts[layer.value] = counts.get(layer.value, 0) + 1
        return counts

    def register_relation(
        self,
        name: str,
        layer: str,
        category: Optional[str],
        description: str,
    ) -> None:
        # The Python vocabulary registry already owns routing.
        return None

    def relation_layer(self, name: str) -> Optional[str]:
        return layer_for_relation(name).value

    def networkx_graph(self) -> nx.MultiDiGraph:
        return self._g


class _RustTopology:
    """Adapter around the optional PyO3 ``ctxflow_rust.Graph`` core."""

    def __init__(self) -> None:
        cls = _rust_graph_class()
        if cls is None:  # pragma: no cover - guarded by resolve_graph_backend
            raise ImportError("ctxflow_rust is not available")
        # Governance stays in Python's GovernanceEngine so direct ContextGraph
        # callers keep the exact historical semantics. The core's inferred
        # causal confidence floor is likewise opt-in via vocab/consumer code.
        self._g = cls(
            degree_cap=None,
            min_inferred_causal_confidence=0.0,
        )

    def add_node(self, node: Node) -> None:
        self._g.add_node(
            node.id,
            created_at=_micros(node.timestamp),
            node_type=node.node_type,
        )

    def remove_node(self, node_id: str) -> bool:
        return bool(self._g.remove_node(node_id))

    def add_edge(self, edge: Edge) -> bool:
        return bool(
            self._g.add_edge(
                edge.source_id,
                edge.target_id,
                edge.relation_type,
                weight=float(edge.weight),
                confidence=float(edge.confidence),
                origin=edge.created_by or "rule",
                valid_from=_micros(edge.timestamp),
                valid_to=None,
            )
        )

    def remove_edge(
        self, source_id: str, target_id: str, relation_type: Optional[str]
    ) -> int:
        return int(self._g.remove_edge(source_id, target_id, relation_type))

    def has_edge(
        self, source_id: str, target_id: str, relation_type: Optional[str] = None
    ) -> bool:
        return bool(self._g.has_edge(source_id, target_id, relation_type))

    def edges_from(self, node_id: str) -> List[_EdgeRow]:
        return [tuple(row) for row in self._g.edges_from(node_id)]  # type: ignore[misc]

    def edges_to(self, node_id: str) -> List[_EdgeRow]:
        return [tuple(row) for row in self._g.edges_to(node_id)]  # type: ignore[misc]

    def edges_between(self, source_id: str, target_id: str) -> List[_EdgeRow]:
        return [tuple(row) for row in self._g.edges_between(source_id, target_id)]  # type: ignore[misc]

    def out_degree(self, node_id: str) -> int:
        return int(self._g.out_degree(node_id))

    def in_degree(self, node_id: str) -> int:
        return int(self._g.in_degree(node_id))

    def bfs_distances(self, start_id: str, max_depth: int) -> Dict[str, int]:
        return {str(key): int(distance) for key, distance in self._g.bfs_distances(start_id, max_depth).items()}

    def smooth_layer_counts(self) -> Dict[str, int]:
        counts = {layer.value: 0 for layer in GraphLayer}
        for key, value in self._g.layer_counts().items():
            if key in counts:
                counts[key] = int(value)
        return counts

    def register_relation(
        self,
        name: str,
        layer: str,
        category: Optional[str],
        description: str,
    ) -> None:
        self._g.register_relation(name, layer, category, description or "")

    def relation_layer(self, name: str) -> Optional[str]:
        return self._g.relation_layer(name)

    def layer_counts(self) -> Dict[str, int]:
        return self.smooth_layer_counts()


class ContextGraph:
    """In-memory typed multigraph with four-layer edge storage.

    Nodes are stored in Python keyed by ``node.id``. Edges are routed by
    relation type into the temporal, provenance, causal or entity layer. Several
    edges may connect the same pair when their relation types differ; adding
    the same ``(source, target, relation)`` again replaces that edge.
    """

    def __init__(self, backend: Optional[str] = None) -> None:
        self._backend = resolve_graph_backend(backend)
        if self._backend == "rust":
            self._topology: Any = _RustTopology()
        else:
            self._topology = _PythonTopology()
        self._nodes: Dict[str, Node] = {}
        # Fast lookup: tag → set of node IDs that have this tag.
        self._tag_index: Dict[str, Set[str]] = {}
        # Payload kept outside the hot core: edge timestamp, metadata, full
        # Python-float attributes (the core stores f32), and an insertion
        # sequence for deterministic ordering across layers.
        self._edge_meta: Dict[
            Tuple[str, str, str],
            Tuple[float, Dict[str, Any], int, float, float, str],
        ] = {}
        self._next_seq = 0
        self._registered_relations: Dict[str, Tuple[str, Optional[str], str]] = {}
        if self._backend == "rust":
            self._sync_relations()

    # -- Backend / layer metadata -------------------------------------------

    @property
    def backend_name(self) -> str:
        """Active topology backend: ``"rust"`` or ``"python"``."""
        return self._backend

    @property
    def uses_rust(self) -> bool:
        return self._backend == "rust"

    def layer_of(self, relation_type: str) -> GraphLayer:
        """Storage layer that would receive an edge with *relation_type*."""
        return layer_for_relation(relation_type)

    def layer_counts(self) -> Dict[str, int]:
        """Edge count per storage layer, including empty layers."""
        counts = {layer.value: 0 for layer in GraphLayer}
        counts.update(self._topology.smooth_layer_counts())
        return counts

    def layer_summary(self) -> Dict[str, Dict[str, Any]]:
        """Per-layer edge counts and the relation types present in each."""
        relations: Dict[str, Set[str]] = {layer.value: set() for layer in GraphLayer}
        for edge in self.all_edges():
            relations[layer_for_relation(edge.relation_type).value].add(
                edge.relation_type
            )
        counts = self.layer_counts()
        return {
            layer.value: {
                "edges": counts.get(layer.value, 0),
                "relations": sorted(relations[layer.value]),
            }
            for layer in GraphLayer
        }

    def describe(self) -> Dict[str, Any]:
        """Structured view of what lives in this graph and where."""
        return {
            "backend": self._backend,
            "nodes": self.node_count,
            "edges": self.edge_count,
            "layers": self.layer_summary(),
            "node_payload_fields": [
                "id", "content", "summary", "embedding", "tags", "node_type",
                "timestamp", "metadata", "last_accessed", "access_count",
                "status", "superseded_by",
            ],
            "edge_hot_fields": [
                "source_id", "target_id", "relation_type", "weight",
                "confidence", "created_by", "valid_from", "valid_to",
            ],
            "edge_payload_fields": ["timestamp", "metadata"],
        }

    def _sync_relation(self, name: str) -> None:
        spec = RELATIONS.get(name)
        layer = layer_for_relation(name).value
        category = spec.category.value if spec is not None and spec.category else None
        description = spec.description if spec is not None else ""
        signature = (layer, category, description)
        if self._registered_relations.get(name) == signature:
            return
        self._topology.register_relation(name, layer, category, description)
        self._registered_relations[name] = signature

    def _sync_relations(self) -> None:
        for name in tuple(RELATIONS):
            self._sync_relation(name)

    # -- Properties ---------------------------------------------------------

    @property
    def node_count(self) -> int:
        return len(self._nodes)

    @property
    def edge_count(self) -> int:
        return int(self._topology_edges_count())

    def _topology_edges_count(self) -> int:
        if self._backend == "rust":
            return int(self._topology._g.edge_count)
        return self._topology.networkx_graph().number_of_edges()

    # -- Node operations ----------------------------------------------------

    def add_node(self, node: Node) -> None:
        """Insert a node in O(1). Overwrites if *node.id* already exists."""
        previous = self._nodes.get(node.id)
        if previous is not None:
            for tag in previous.tags:
                bucket = self._tag_index.get(tag)
                if bucket is not None:
                    bucket.discard(node.id)
                    if not bucket:
                        del self._tag_index[tag]
        self._nodes[node.id] = node
        self._topology.add_node(node)
        for tag in node.tags:
            self._tag_index.setdefault(tag, set()).add(node.id)

    def get_node(self, node_id: str) -> Optional[Node]:
        """Return the Node with *node_id*, or ``None``."""
        return self._nodes.get(node_id)

    def has_node(self, node_id: str) -> bool:
        return node_id in self._nodes

    def remove_node(self, node_id: str) -> Optional[Node]:
        """Remove a node and all its incident edges. Returns the removed Node."""
        node = self._nodes.pop(node_id, None)
        if node is None:
            return None
        for tag in node.tags:
            bucket = self._tag_index.get(tag)
            if bucket is not None:
                bucket.discard(node_id)
                if not bucket:
                    del self._tag_index[tag]
        for row in (
            self._topology.edges_from(node_id) + self._topology.edges_to(node_id)
        ):
            self._edge_meta.pop((row[0], row[1], row[2]), None)
        self._topology.remove_node(node_id)
        return node

    def all_nodes(self) -> List[Node]:
        """Return all nodes (order is insertion-dependent)."""
        return list(self._nodes.values())

    def page_nodes(
        self, after: Optional[str] = None, limit: int = 500
    ) -> Tuple[List[Node], Optional[str]]:
        """Return up to *limit* nodes ordered by id, strictly after the *after* cursor.

        The second value is the cursor for the next page, or ``None`` when the
        last page was returned. Keyset paging stays stable if nodes are added
        between calls (new ids sort into place instead of shifting offsets).
        """
        if limit < 1:
            raise ValueError("limit must be positive")
        ids = sorted(nid for nid in self._nodes if after is None or nid > after)
        page = ids[:limit]
        next_cursor = page[-1] if len(ids) > limit else None
        return [self._nodes[nid] for nid in page], next_cursor

    def get_nodes_by_status(self, status: str) -> List[Node]:
        """Return all nodes with the given status."""
        return [n for n in self.all_nodes() if n.status == status]

    # -- Edge operations ----------------------------------------------------

    def _edge_from_row(self, row: _EdgeRow) -> Edge:
        source, target, relation, weight, confidence, origin, valid_from, _, _ = row
        meta = self._edge_meta.get((source, target, relation))
        if meta is not None:
            timestamp, metadata, _, weight, confidence, origin = meta
        else:
            timestamp = valid_from / 1_000_000.0
            metadata = {}
        return Edge(
            source_id=source,
            target_id=target,
            relation_type=relation,
            weight=weight,
            timestamp=timestamp,
            metadata=metadata,
            confidence=confidence,
            created_by=origin,
        )

    def _rows_to_edges(self, rows: List[_EdgeRow]) -> List[Edge]:
        def sort_key(row: _EdgeRow) -> int:
            meta = self._edge_meta.get((row[0], row[1], row[2]))
            return meta[2] if meta is not None else 1 << 62

        return [self._edge_from_row(row) for row in sorted(rows, key=sort_key)]

    def all_edges(self) -> List[Edge]:
        """Every edge across all layers, in insertion order."""
        edges: List[Edge] = []
        for node_id in self._nodes:
            edges.extend(self.get_edges_from(node_id))
        edges.sort(
            key=lambda e: self._edge_meta.get(
                (e.source_id, e.target_id, e.relation_type),
                (0.0, {}, 1 << 62),
            )[2]
        )
        return edges

    def add_edge(self, edge: Edge) -> bool:
        """Insert a directed edge. Returns ``False`` if source or target is missing."""
        if edge.source_id not in self._nodes or edge.target_id not in self._nodes:
            return False
        if self._backend == "rust":
            self._sync_relation(edge.relation_type)
        key = (edge.source_id, edge.target_id, edge.relation_type)
        existing = self._edge_meta.get(key)
        if existing is not None:
            seq = existing[2]
        else:
            seq = self._next_seq
            self._next_seq += 1
        accepted = self._topology.add_edge(edge)
        if accepted is False:
            return False
        self._edge_meta[key] = (
            float(edge.timestamp),
            edge.metadata,
            seq,
            float(edge.weight),
            float(edge.confidence),
            str(edge.created_by),
        )
        return True

    def has_edge(
        self, source_id: str, target_id: str, relation_type: Optional[str] = None
    ) -> bool:
        return self._topology.has_edge(source_id, target_id, relation_type)

    def get_edges_between(self, source_id: str, target_id: str) -> List[Edge]:
        """Return every parallel edge from *source_id* to *target_id*."""
        return self._rows_to_edges(
            self._topology.edges_between(source_id, target_id)
        )

    def remove_edge(
        self,
        source_id: str,
        target_id: str,
        relation_type: Optional[str] = None,
    ) -> Optional[Edge]:
        """Remove one edge, or every parallel edge when *relation_type* is omitted.

        Returns the first removed edge, or ``None`` if nothing matched.
        """
        edges = [
            edge
            for edge in self.get_edges_between(source_id, target_id)
            if relation_type is None or edge.relation_type == relation_type
        ]
        if not edges:
            return None
        self._topology.remove_edge(source_id, target_id, relation_type)
        for edge in edges:
            self._edge_meta.pop(
                (source_id, target_id, edge.relation_type), None
            )
        return edges[0]

    def get_edges_from(self, node_id: str) -> List[Edge]:
        """Return all outgoing edges from *node_id*."""
        return self._rows_to_edges(self._topology.edges_from(node_id))

    def get_edges_to(self, node_id: str) -> List[Edge]:
        """Return all incoming edges to *node_id*."""
        return self._rows_to_edges(self._topology.edges_to(node_id))

    def get_edges_by_type(
        self, node_id: str, relation_type: str, *, direction: str = "both"
    ) -> List[Edge]:
        """Return edges incident to *node_id* with a specific relation type."""
        edges: List[Edge] = []
        if direction in ("out", "both"):
            edges.extend(
                e for e in self.get_edges_from(node_id)
                if e.relation_type == relation_type
            )
        if direction in ("in", "both"):
            edges.extend(
                e for e in self.get_edges_to(node_id)
                if e.relation_type == relation_type
            )
        return edges

    def edges_in_layer(self, layer: GraphLayer | str) -> List[Edge]:
        """Return all edges stored in *layer*, in insertion order."""
        resolved = layer if isinstance(layer, GraphLayer) else GraphLayer.parse(layer)
        if resolved is None:
            raise ValueError(f"unknown graph layer {layer!r}")
        return [
            edge for edge in self.all_edges()
            if layer_for_relation(edge.relation_type) == resolved
        ]

    def out_degree(self, node_id: str) -> int:
        """Number of outgoing edges from *node_id*."""
        return int(self._topology.out_degree(node_id))

    def in_degree(self, node_id: str) -> int:
        """Number of incoming edges to *node_id*."""
        return int(self._topology.in_degree(node_id))

    def total_degree(self, node_id: str) -> int:
        """Sum of in-degree and out-degree."""
        return self.in_degree(node_id) + self.out_degree(node_id)

    # -- Traversal ----------------------------------------------------------

    def bfs_distances(
        self, start_id: str, max_depth: int = 3
    ) -> Dict[str, int]:
        """Bounded undirected BFS from *start_id*.

        Returns ``{node_id: hop_distance}`` for all reachable nodes within
        *max_depth* hops (excluding the start node itself). Traverses both
        outgoing and incoming edges across all layers.
        """
        return self._topology.bfs_distances(start_id, max_depth)

    # -- Provenance traversal -----------------------------------------------

    @staticmethod
    def _provenance_relations() -> frozenset:
        return relations_in(RelationCategory.PROVENANCE)

    @staticmethod
    def _contradiction_relations() -> frozenset:
        return relations_in(RelationCategory.CONTRADICTION)

    def trace_provenance(
        self,
        node_id: str,
        max_depth: int = 10,
    ) -> ProvenanceChain:
        """Walk backward through provenance edges from *node_id*."""
        root = self.get_node(node_id)
        if root is None:
            return ProvenanceChain(
                root=Node(content="", id=node_id),
                steps=[],
                contradictions=[],
            )

        steps: List[ProvenanceStep] = [ProvenanceStep(node=root, edge=None)]
        provenance_relations = self._provenance_relations()
        contradiction_relations = self._contradiction_relations()
        contradictions: List[Tuple[Node, Edge]] = []
        visited: Set[str] = {node_id}
        queue: deque[Tuple[str, int]] = deque([(node_id, 0)])

        while queue:
            current_id, depth = queue.popleft()
            if depth >= max_depth:
                continue

            incoming = self.get_edges_to(current_id)
            outgoing = self.get_edges_from(current_id)
            for edge in incoming:
                if edge.relation_type in provenance_relations:
                    if edge.source_id not in visited:
                        visited.add(edge.source_id)
                        source_node = self.get_node(edge.source_id)
                        if source_node is not None:
                            steps.append(
                                ProvenanceStep(node=source_node, edge=edge)
                            )
                            queue.append((edge.source_id, depth + 1))

            for edge in incoming:
                if edge.relation_type in contradiction_relations:
                    contra_node = self.get_node(edge.source_id)
                    if contra_node is not None:
                        contradictions.append((contra_node, edge))

            for edge in outgoing:
                if edge.relation_type in contradiction_relations:
                    contra_node = self.get_node(edge.target_id)
                    if contra_node is not None:
                        contradictions.append((contra_node, edge))

        return ProvenanceChain(
            root=root,
            steps=steps,
            contradictions=contradictions,
        )

    # -- Tag-based retrieval ------------------------------------------------

    @staticmethod
    def jaccard(a: Set[str], b: Set[str]) -> float:
        """Jaccard similarity between two tag sets."""
        if not a or not b:
            return 0.0
        intersection = len(a & b)
        union = len(a | b)
        return intersection / union if union else 0.0

    def candidates_for_tags(
        self,
        tags: Set[str],
        exclude: Set[str] | None = None,
    ) -> Set[str]:
        """Return IDs of nodes sharing at least one tag with *tags*."""
        excluded = exclude or set()
        candidate_ids: Set[str] = set()
        for tag in tags:
            bucket = self._tag_index.get(tag)
            if bucket:
                candidate_ids.update(bucket)
        candidate_ids -= excluded
        return candidate_ids

    def find_similar_by_tags(
        self, tags: Set[str], k: int = 5, min_similarity: float = 0.0,
        exclude: Set[str] | None = None,
    ) -> List[Tuple[Node, float]]:
        """Find the top-*k* nodes most similar to *tags* by Jaccard overlap."""
        if not tags:
            return []

        candidate_ids = self.candidates_for_tags(tags, exclude=exclude)

        scored: List[Tuple[Node, float]] = []
        for nid in candidate_ids:
            node = self.get_node(nid)
            if node is None:
                continue
            sim = self.jaccard(tags, node.tags)
            if sim >= min_similarity:
                scored.append((node, sim))

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:k]

    # -- Internals (for serialization) --------------------------------------

    @property
    def _graph(self) -> nx.MultiDiGraph:
        """NetworkX view of the graph.

        The Python fallback returns its live graph. The Rust backend builds a
        read-only materialization on demand for legacy callers; mutations to
        that copy do not affect the graph.
        """
        if self._backend == "python":
            return self._topology.networkx_graph()
        mirror = nx.MultiDiGraph()
        for node in self.all_nodes():
            mirror.add_node(node.id, data=node)
        for edge in self.all_edges():
            mirror.add_edge(
                edge.source_id,
                edge.target_id,
                key=edge.relation_type,
                relation_type=edge.relation_type,
                weight=edge.weight,
                timestamp=edge.timestamp,
                metadata=edge.metadata,
                confidence=edge.confidence,
                created_by=edge.created_by,
            )
        return mirror
