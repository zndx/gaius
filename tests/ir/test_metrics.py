"""Fixed rankings. No engine and no model."""
from __future__ import annotations

import math

from gaius.core.budgets import AGENT_TURN_MAX_TOKENS
from gaius.ir.metrics import (
    dcg,
    macro_average,
    mrr_at_k,
    ndcg_at_k,
    recall_at_k,
    score_ranking,
)
from gaius.ir.runner import answer_deadline_s


def test_perfect_binary_ranking_is_one():
    gains = [1, 1, 1]
    assert ndcg_at_k(gains, n_relevant=3) == 1.0
    assert mrr_at_k(gains) == 1.0
    assert recall_at_k(gains, n_relevant=3) == 1.0


def test_relevant_only_at_rank_two():
    gains = [0, 1]
    assert mrr_at_k(gains) == 0.5
    assert ndcg_at_k(gains, n_relevant=1) == 1.0 / math.log2(3)
    assert recall_at_k(gains, n_relevant=1) == 1.0


def test_unjudged_hits_score_zero_and_keep_their_rank():
    gains = [0, 0, 1]
    assert mrr_at_k(gains) == 1.0 / 3
    assert recall_at_k(gains, n_relevant=1, k=5) == 1.0
    assert dcg([1], 10) == 1.0


def test_nothing_relevant_is_zero():
    scored = score_ranking([0, 0, 0], n_relevant=0)
    assert scored == {"ndcg@10": 0.0, "mrr@10": 0.0, "recall@5": 0.0}


def test_duplicate_qrels_shrink_recall_not_the_first_rank():
    # Five relevant hits, seventy-one judged copies.
    gains = [1, 1, 1, 1, 1]
    assert mrr_at_k(gains) == 1.0
    assert recall_at_k(gains, n_relevant=71) == 5 / 71
    assert ndcg_at_k(gains, n_relevant=71) < 1.0


def test_macro_average_weights_topics_equally():
    mean = macro_average(
        [
            {"ndcg@10": 1.0, "mrr@10": 1.0, "recall@5": 1.0},
            {"ndcg@10": 0.0, "mrr@10": 0.0, "recall@5": 0.0},
        ]
    )
    assert mean["ndcg@10"] == 0.5


def test_answer_deadline_comes_from_the_token_budget():
    one = max(420, AGENT_TURN_MAX_TOKENS // 8 + 180)
    assert answer_deadline_s(1) == one
    assert answer_deadline_s(2) == one * 2
    assert one == 8372
