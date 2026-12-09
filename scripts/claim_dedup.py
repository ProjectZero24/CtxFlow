"""Audit and clean up duplicate claims in a project graph.

Dry run (default) reports every group of claims with the same normalized text
(ids, sources, extraction methods, review decisions) and every pair of
semantically near-duplicate claims found by embedding similarity
(:mod:`researchos.claim_similarity`):

    python scripts/claim_dedup.py --project default

``--apply`` folds each exact-duplicate group into its oldest claim. Sources,
edges and extraction provenance move to the kept claim; conflicting review
decisions reset it to ``unreviewed`` and are flagged instead of picking one.
``--flag-near`` marks unreviewed near-duplicates as ``possible_duplicate`` for
review. Near-duplicates are never merged by this script.

    python scripts/claim_dedup.py --project default --apply --flag-near

The graph is read and written through the same workspace (JSON or PostgreSQL
backend, from ``RESEARCHOS_GRAPH_BACKEND``) the API uses, and claim vectors go
to pgvector in the PostgreSQL case. Stop the API first when applying, so the
running server does not overwrite the result.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, Optional

from researchos.claim_identity import (
    duplicate_groups,
    flag_near_duplicates,
    merge_duplicate_group,
    near_duplicate_pairs,
)
from researchos.claim_similarity import ClaimSimilarity, configure_claim_similarity
from researchos.claims import _in_project, is_claim
from researchos.graph_backend import PostgresGraphBackend, graph_backend_choice
from researchos.persistence import ResearchWorkspace


def audit(graph: Any, project_id: str, similarity: Optional[ClaimSimilarity] = None,
          *, near: bool = True) -> Dict[str, Any]:
    groups = duplicate_groups(graph, project_id)
    claims = [n for n in graph.graph.all_nodes() if is_claim(n) and _in_project(n, project_id)]
    pairs = near_duplicate_pairs(graph, project_id, similarity) if near else []
    redundant = sum(len(g["claims"]) - 1 for g in groups)
    cross_source = sum(
        1 for g in groups if len({s for c in g["claims"] for s in c["source_ids"]}) > 1
    )
    return {
        "project_id": project_id,
        "claims": len(claims),
        "duplicate_groups": len(groups),
        "redundant_claims": redundant,
        "cross_source_groups": cross_source,
        "same_source_groups": len(groups) - cross_source,
        "near_duplicate_pairs": len(pairs),
        "near_duplicates_unflagged": sum(1 for p in pairs if not p["already_flagged"]),
        "similarity": similarity.describe() if similarity is not None else None,
        "groups": groups,
        "near": pairs,
    }


def run(project_id: str, *, apply: bool, flag_near: bool = False, near: bool = True,
        data_dir: Optional[Path] = None, workspace: Optional[ResearchWorkspace] = None,
        similarity: Optional[ClaimSimilarity] = None) -> Dict[str, Any]:
    backend = None
    if workspace is None:
        backend = PostgresGraphBackend.start() if graph_backend_choice() == "postgres" else None
        workspace = ResearchWorkspace(data_dir=data_dir, graph_backend=backend)
    try:
        if similarity is None and near:
            similarity = configure_claim_similarity(backend)
        graph = workspace.get_graph(project_id)
        report = audit(graph, project_id, similarity, near=near)
        applied: Dict[str, Any] = {}
        if apply and report["groups"]:
            merges = [
                merge_duplicate_group(graph, [c["claim_id"] for c in group["claims"]])
                for group in report["groups"]
            ]
            removed = [cid for m in merges for cid in m["removed"]]
            if similarity is not None and removed:
                similarity.remove(project_id, removed)
            applied.update({
                "merged_groups": len(merges),
                "removed_claims": len(removed),
                "review_conflicts": [m["kept"] for m in merges if m["review_conflict"]],
            })
        if flag_near and similarity is not None:
            pairs = near_duplicate_pairs(graph, project_id, similarity) if apply else report["near"]
            applied["flagged_near_duplicates"] = flag_near_duplicates(graph, pairs, similarity)
        if applied:
            workspace.save_graph(project_id)
            report["applied"] = applied
        return report
    finally:
        if backend is not None:
            backend.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", default="default")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--apply", action="store_true", help="merge exact duplicates (default: dry run)")
    parser.add_argument("--flag-near", action="store_true", help="flag semantic near-duplicates for review")
    parser.add_argument("--no-near", action="store_true", help="skip the embedding-based near-duplicate scan")
    parser.add_argument("--summary", action="store_true", help="omit per-group details")
    args = parser.parse_args()
    report = run(args.project, apply=args.apply, flag_near=args.flag_near, near=not args.no_near,
                 data_dir=args.data_dir)
    if args.summary:
        report = {k: v for k, v in report.items() if k not in ("groups", "near")}
    print(json.dumps(report, indent=2, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
