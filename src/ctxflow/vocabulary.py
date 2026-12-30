"""Relation and node-type vocabulary for the typed context multigraph.

The graph stays open-vocabulary: unknown relation or node types are accepted.
The registry classifies known relations along two axes:

* ``RelationCategory`` — semantic meaning used by traversal code (provenance,
  contradiction, structural, research).
* ``GraphLayer`` — physical storage layer in the Rust memory core (temporal,
  provenance, causal, entity).

Every relation belongs to exactly one storage layer. Its layer is fixed once
the relation is registered because existing edges already live in that layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict, FrozenSet, Optional


class GraphLayer(str, Enum):
    """Physical edge layer in the four-layer context graph."""

    TEMPORAL = "temporal"      # ordering, supersession, validity
    PROVENANCE = "provenance"  # lineage and audit
    CAUSAL = "causal"          # confidence-weighted influence
    ENTITY = "entity"          # entity/entity relations and unknown relations

    @classmethod
    def parse(cls, value: str) -> Optional["GraphLayer"]:
        try:
            return cls(str(value).strip().lower())
        except ValueError:
            return None


class RelationCategory(str, Enum):
    PROVENANCE = "provenance"  # walked backward to find sources
    CONTRADICTION = "contradiction"  # supersession / conflict between claims
    STRUCTURAL = "structural"  # dependency, summary, duplication, similarity
    RESEARCH = "research"  # literature and evidence relations


@dataclass(frozen=True)
class RelationSpec:
    name: str
    category: Optional[RelationCategory]
    description: str = ""
    layer: GraphLayer = GraphLayer.ENTITY


RELATIONS: Dict[str, RelationSpec] = {}

# Built-in routing table. Mirrors ``rust/ctxflow-core/src/vocab.rs`` so the
# Python fallback and the Rust topology store agree on every edge layer.
_BUILTIN_RELATIONS = (
    ("follows", GraphLayer.TEMPORAL, RelationCategory.PROVENANCE),
    ("supersedes", GraphLayer.TEMPORAL, RelationCategory.CONTRADICTION),
    ("precedes", GraphLayer.TEMPORAL, None),
    ("derived_from", GraphLayer.PROVENANCE, RelationCategory.PROVENANCE),
    ("extracted_from", GraphLayer.PROVENANCE, RelationCategory.PROVENANCE),
    ("references", GraphLayer.PROVENANCE, RelationCategory.PROVENANCE),
    ("cites", GraphLayer.PROVENANCE, RelationCategory.RESEARCH),
    ("summary_of", GraphLayer.PROVENANCE, RelationCategory.STRUCTURAL),
    ("summarizes", GraphLayer.PROVENANCE, RelationCategory.STRUCTURAL),
    ("duplicate_of", GraphLayer.PROVENANCE, RelationCategory.STRUCTURAL),
    ("possible_duplicate_of", GraphLayer.PROVENANCE, RelationCategory.STRUCTURAL),
    ("caused_by", GraphLayer.CAUSAL, RelationCategory.STRUCTURAL),
    ("causes", GraphLayer.CAUSAL, RelationCategory.STRUCTURAL),
    ("depends_on", GraphLayer.CAUSAL, RelationCategory.STRUCTURAL),
    ("based_on", GraphLayer.CAUSAL, RelationCategory.STRUCTURAL),
    ("supports", GraphLayer.CAUSAL, RelationCategory.RESEARCH),
    ("extends", GraphLayer.CAUSAL, RelationCategory.RESEARCH),
    ("qualifies", GraphLayer.CAUSAL, RelationCategory.RESEARCH),
    ("contradicts", GraphLayer.CAUSAL, RelationCategory.CONTRADICTION),
    ("related_to", GraphLayer.ENTITY, RelationCategory.STRUCTURAL),
    ("evaluated_on", GraphLayer.ENTITY, RelationCategory.RESEARCH),
    ("mentions", GraphLayer.ENTITY, None),
    ("is_a", GraphLayer.ENTITY, None),
    ("part_of", GraphLayer.ENTITY, None),
)


def register_relation(
    name: str,
    category: Optional[RelationCategory],
    description: str = "",
    *,
    layer: Optional[GraphLayer | str] = None,
) -> RelationSpec:
    """Register or update a relation type.

    The storage *layer* is set on first registration and cannot be changed
    afterwards. When omitted, built-in relations use their canonical layer and
    custom relations default to the entity layer.
    """
    if not name or not name.strip():
        raise ValueError("relation name must be non-empty")
    name = name.strip()
    resolved_layer: Optional[GraphLayer]
    if layer is None:
        resolved_layer = None
    elif isinstance(layer, GraphLayer):
        resolved_layer = layer
    else:
        resolved_layer = GraphLayer.parse(layer)
        if resolved_layer is None:
            raise ValueError(
                f"unknown graph layer {layer!r}; expected temporal, provenance, causal or entity"
            )

    existing = RELATIONS.get(name)
    if existing is not None:
        if resolved_layer is not None and resolved_layer != existing.layer:
            raise ValueError(
                f"relation {name!r} is stored in the {existing.layer.value} layer "
                f"and cannot move to {resolved_layer.value}"
            )
        spec = RelationSpec(
            name,
            category,
            description,
            existing.layer,
        )
    else:
        if resolved_layer is None:
            resolved_layer = next(
                (built_in_layer for built_in_name, built_in_layer, _ in _BUILTIN_RELATIONS
                 if built_in_name == name),
                GraphLayer.ENTITY,
            )
        spec = RelationSpec(name, category, description, resolved_layer)
    RELATIONS[name] = spec
    return spec


def layer_for_relation(name: str) -> GraphLayer:
    """Storage layer for *name*; unknown relations default to ``entity``."""
    spec = RELATIONS.get(name)
    return spec.layer if spec is not None else GraphLayer.ENTITY


def relations_in_layer(layer: GraphLayer | str) -> FrozenSet[str]:
    """All registered relations routed to *layer*."""
    resolved = layer if isinstance(layer, GraphLayer) else GraphLayer.parse(layer)
    if resolved is None:
        raise ValueError(f"unknown graph layer {layer!r}")
    return frozenset(n for n, s in RELATIONS.items() if s.layer == resolved)


def relation_category(name: str) -> Optional[RelationCategory]:
    spec = RELATIONS.get(name)
    return spec.category if spec else None


def is_known_relation(name: str) -> bool:
    return name in RELATIONS


def relations_in(category: RelationCategory) -> FrozenSet[str]:
    return frozenset(n for n, s in RELATIONS.items() if s.category == category)


for _name, _layer, _category in _BUILTIN_RELATIONS:
    register_relation(_name, _category, layer=_layer)
del _name, _layer, _category


# Memory types from ctxflow.memory.store.MemoryType plus research node types.
NODE_TYPES: FrozenSet[str] = frozenset({
    "conversation", "fact", "decision", "observation", "tool_result",
    "document", "task", "correction", "summary", "user_preference",
    "claim", "paper", "dataset", "analysis", "artifact", "generic",
    # Claim and source variants produced by ResearchOS extraction and search.
    "result", "method", "finding", "hypothesis", "source", "web_source", "note",
})


def is_known_node_type(name: str) -> bool:
    return name in NODE_TYPES
