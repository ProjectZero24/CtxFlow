"""Claim-resolution evaluation: does deduplication merge only what it should?

Each labelled pair says how the claim-identity layer must treat two texts:

``same``
    Presentation-only differences (case, spacing, quotes, list markers,
    trailing punctuation). Must resolve to one claim (exact fingerprint).
``reworded``
    The same proposition in largely the same words. Should be flagged as a
    possible duplicate for review, never merged automatically.
``paraphrase``
    The same proposition in different words (little word overlap). Lexical
    measures such as Jaccard miss these; semantic embeddings should flag them.
``different``
    Materially different claims (negation, numbers, modality, quantifiers,
    scope). Must never be merged: a false merge destroys context. Flagging
    one only costs a review, but should stay rare.

:func:`evaluate_claim_resolution` reports merge precision/recall, flag recall
for rewordings and paraphrases, and the false merge and false flag rates, so
changes to normalization, the embedder or the threshold can be compared
against this baseline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from researchos.claim_identity import claim_fingerprint, is_possible_duplicate
from researchos.claim_similarity import ClaimSimilarity, get_claim_similarity


@dataclass(frozen=True)
class ClaimPair:
    left: str
    right: str
    label: str  # same | reworded | different
    note: str = ""


CLAIM_PAIRS: Tuple[ClaimPair, ...] = (
    ClaimPair("Graph memory improves multi-hop recall.", "graph memory improves multi-hop recall", "same", "case/punct"),
    ClaimPair("Graph memory improves  multi-hop recall.", "Graph memory improves multi-hop recall.", "same", "spacing"),
    ClaimPair("1. Retrieval quality degrades with context length.",
              "Retrieval quality degrades with context length.", "same", "list marker"),
    ClaimPair("The model \u201cforgets\u201d early tokens.", 'The model "forgets" early tokens.', "same", "quotes"),
    ClaimPair("Dense retrievers don't generalize out of domain.",
              "Dense retrievers do not generalize out of domain.", "same", "contraction"),
    ClaimPair("Theorem 2 holds for all convex losses.", "Theorem 2 holds for all convex losses;", "same", "trailing"),
    ClaimPair("\u2022 Sparse attention reduces memory use by half.",
              "Sparse attention reduces memory use by half.", "same", "bullet"),

    ClaimPair("Graph-based memory substantially improves recall on multi-hop questions.",
              "On multi-hop questions, graph-based memory substantially improves recall.", "reworded", "reordered"),
    ClaimPair("Long-context models lose accuracy when relevant facts sit in the middle of the prompt.",
              "Long-context models lose accuracy when the relevant facts sit in the prompt middle.", "reworded"),
    ClaimPair("Retrieval augmentation reduces hallucination in open-domain question answering tasks.",
              "Retrieval augmentation reduces hallucination in open-domain question answering.", "reworded"),
    ClaimPair("Contrastive pretraining improves dense retrieval on low-resource benchmark languages.",
              "Contrastive pretraining improves dense retrieval for low-resource benchmark languages.", "reworded"),

    ClaimPair("Retrieval augmentation lowers the hallucination rate of large language models.",
              "Augmenting large language models with retrieved documents makes them hallucinate less often.",
              "paraphrase"),
    ClaimPair("Accuracy drops when the relevant passage is placed in the middle of a long context.",
              "Models answer less accurately if the key passage sits mid-way through a lengthy input.",
              "paraphrase"),
    ClaimPair("Graph-structured memory helps agents answer questions that require several reasoning hops.",
              "Storing memory as a knowledge graph improves agent performance on multi-hop questions.",
              "paraphrase"),
    ClaimPair("Increasing the chunk size beyond a few hundred tokens hurts retrieval precision.",
              "Retrieval precision degrades when documents are split into larger chunks of several hundred tokens.",
              "paraphrase"),
    ClaimPair("The proposed method cuts inference latency substantially without losing accuracy.",
              "Our approach makes inference much faster while keeping accuracy unchanged.",
              "paraphrase"),

    ClaimPair("Graph memory improves multi-hop recall on HotpotQA.",
              "Graph memory does not improve multi-hop recall on HotpotQA.", "different", "negation"),
    ClaimPair("The method reaches 71% accuracy on the benchmark.",
              "The method reaches 61% accuracy on the benchmark.", "different", "number"),
    ClaimPair("Sparse attention reduces memory use by half on long documents.",
              "Sparse attention may reduce memory use by half on long documents.", "different", "modality"),
    ClaimPair("All convex losses satisfy the stability bound in Theorem 2.",
              "Some convex losses satisfy the stability bound in Theorem 2.", "different", "quantifier"),
    ClaimPair("Fine-tuning improves retrieval accuracy on biomedical question answering.",
              "Fine-tuning improves retrieval accuracy on legal question answering.", "different", "scope"),
    ClaimPair("The bound holds for strongly convex losses with Lipschitz gradients.",
              "The bound holds for convex losses without Lipschitz gradients.", "different", "assumption"),
    ClaimPair("Chunk sizes above 512 tokens degrade retrieval precision.",
              "Chunk sizes above 1024 tokens degrade retrieval precision.", "different", "threshold"),
    ClaimPair("Knowledge graphs reduce hallucination in clinical summarization.",
              "Knowledge graphs increase latency in clinical summarization.", "different", "predicate"),
    ClaimPair("The conjecture holds for planar graphs.", "The theorem holds for planar graphs.", "different", "status"),
    ClaimPair("Retrieval augmentation lowers the hallucination rate of large language models.",
              "Retrieval augmentation does not lower the hallucination rate of large language models.",
              "different", "negation, semantic neighbour"),
    ClaimPair("Graph-structured memory helps agents answer multi-hop questions.",
              "Vector-store memory helps agents answer multi-hop questions.", "different", "subject"),
    ClaimPair("Dense retrievers outperform BM25 on in-domain benchmarks.",
              "BM25 outperforms dense retrievers on out-of-domain benchmarks.", "different", "direction and scope"),
)


def resolve_pair(left: str, right: str, similarity: Optional[ClaimSimilarity] = None) -> Tuple[str, float]:
    """How the identity layer treats a pair (``merged``/``flagged``/``separate``) and its score."""
    if claim_fingerprint(left) == claim_fingerprint(right):
        return "merged", 1.0
    similar, score = is_possible_duplicate(left, right, similarity)
    return ("flagged" if similar else "separate"), score


def evaluate_claim_resolution(
    pairs: Tuple[ClaimPair, ...] = CLAIM_PAIRS, similarity: Optional[ClaimSimilarity] = None
) -> Dict[str, object]:
    similarity = similarity or get_claim_similarity()
    outcomes: List[Dict[str, Any]] = []
    for pair in pairs:
        outcome, score = resolve_pair(pair.left, pair.right, similarity)
        outcomes.append({"label": pair.label, "outcome": outcome, "score": round(score, 4), "note": pair.note})

    def of(label: str) -> List[Dict[str, Any]]:
        return [o for o in outcomes if o["label"] == label]

    def rate(part: int, whole: int) -> float:
        return round(part / whole, 4) if whole else 0.0

    merged = [o for o in outcomes if o["outcome"] == "merged"]
    expected = {"same": "merged", "reworded": "flagged", "paraphrase": "flagged", "different": "separate"}
    return {
        "pairs": len(outcomes),
        "similarity": similarity.describe(),
        "merge_precision": rate(sum(1 for o in merged if o["label"] == "same"), len(merged)),
        "merge_recall": rate(sum(1 for o in of("same") if o["outcome"] == "merged"), len(of("same"))),
        "reworded_flag_recall": rate(sum(1 for o in of("reworded") if o["outcome"] == "flagged"), len(of("reworded"))),
        "paraphrase_flag_recall": rate(
            sum(1 for o in of("paraphrase") if o["outcome"] == "flagged"), len(of("paraphrase"))),
        "rewording_merge_rate": rate(
            sum(1 for o in of("reworded") + of("paraphrase") if o["outcome"] == "merged"),
            len(of("reworded")) + len(of("paraphrase"))),
        "false_merge_rate": rate(sum(1 for o in of("different") if o["outcome"] == "merged"), len(of("different"))),
        "false_flag_rate": rate(sum(1 for o in of("different") if o["outcome"] == "flagged"), len(of("different"))),
        "scores": {label: [o["score"] for o in of(label)] for label in expected},
        "failures": [
            {"label": p.label, "outcome": o["outcome"], "score": o["score"], "note": p.note,
             "left": p.left, "right": p.right}
            for p, o in zip(pairs, outcomes) if o["outcome"] != expected[p.label]
        ],
    }


if __name__ == "__main__":
    import json

    print(json.dumps(evaluate_claim_resolution(), indent=2))
