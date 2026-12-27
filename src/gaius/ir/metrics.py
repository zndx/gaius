"""Binary Cranfield metrics used by the KB suite.

Gains are 1 (judged relevant) or 0. An unjudged hit is 0 and still
occupies its rank. ``n_relevant`` is the number of judged relevant
documents, not the number returned.
"""
from __future__ import annotations

import math


def dcg(gains: list[float], k: int) -> float:
    """Discounted cumulative gain. Rank 1 uses log base 2 of 2."""
    total = 0.0
    for index, gain in enumerate(gains[:k], start=1):
        total += (2.0 ** float(gain) - 1.0) / math.log2(index + 1)
    return total


def ndcg_at_k(gains: list[float], n_relevant: int, k: int = 10) -> float:
    """Normalized DCG. Zero when nothing was judged relevant."""
    if n_relevant <= 0 or k <= 0:
        return 0.0
    ideal = dcg([1.0] * min(k, n_relevant), k)
    if ideal == 0.0:
        return 0.0
    return dcg(gains, k) / ideal


def mrr_at_k(gains: list[float], k: int = 10) -> float:
    """Reciprocal rank of the first relevant hit inside the cutoff."""
    for index, gain in enumerate(gains[:k], start=1):
        if gain > 0:
            return 1.0 / index
    return 0.0


def recall_at_k(gains: list[float], n_relevant: int, k: int = 5) -> float:
    """Relevant hits inside the cutoff, divided by every judged relevant."""
    if n_relevant <= 0 or k <= 0:
        return 0.0
    found = sum(1 for gain in gains[:k] if gain > 0)
    return found / n_relevant


def score_ranking(gains: list[float], n_relevant: int) -> dict[str, float]:
    """Headline nDCG@10, with MRR@10 and Recall@5 beside it."""
    return {
        "ndcg@10": ndcg_at_k(gains, n_relevant, 10),
        "mrr@10": mrr_at_k(gains, 10),
        "recall@5": recall_at_k(gains, n_relevant, 5),
    }


def macro_average(rows: list[dict[str, float]]) -> dict[str, float]:
    """Unweighted mean across topics. An empty arm is zero."""
    keys = ("ndcg@10", "mrr@10", "recall@5")
    if not rows:
        return {key: 0.0 for key in keys}
    return {key: sum(row[key] for row in rows) / len(rows) for key in keys}
