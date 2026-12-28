"""Span facts for a cognition or theta cycle.

The Signals review is the commit. Postgres is written only after it returns.
"""

from __future__ import annotations

from typing import Any, Callable

from gaius.flows.dataproduct import DataProductError

GURU_NOREVIEW = "#AX.00000001.NOREVIEW"
GURU_NOOBJECT = "#AX.00000002.NOOBJECT"

COGNITION_PRODUCT = "gaius.cognition.cycle"
THETA_PRODUCT = "gaius.theta.cycle"

THOUGHT_TYPES = frozenset(
    {
        "pattern",
        "connection",
        "curiosity",
        "momentum",
        "observation",
        "synthesis",
        "self_observation",
        "engine_audit",
        "meta_reflection",
        "task_idea",
        "evolution_insight",
        "consolidation",
    }
)


def _kind(thought: dict[str, Any]) -> str:
    raw = str(thought.get("type") or thought.get("thought_type") or "pattern")
    return raw if raw in THOUGHT_TYPES else "pattern"


def cycle_product(thoughts: list[dict[str, Any]], tx_id: str, *, product_id: str) -> dict[str, Any]:
    """Product dict for review. thought_type is a details fact, not the span kind."""
    spans: list[dict[str, str]] = []
    facts: dict[str, Any] = {
        "id": product_id,
        "peer": "gaius",
        "tx_id": tx_id,
        "spans": spans,
    }
    for index, thought in enumerate(thoughts):
        kind = _kind(thought)
        agent = f"thought-{index}"
        text = str(
            thought.get("summary")
            or thought.get("content")
            or thought.get("title")
            or ""
        )
        spans.append(
            {
                "agent": agent,
                "actor": "cognition",
                "message": text,
                "trace": text,
                "quality": kind,
            }
        )
        facts[f"thought_type.{agent}"] = kind
    return facts


def commit_thoughts(
    thoughts: list[dict[str, Any]],
    *,
    product_id: str,
    review: Callable[..., dict[str, Any]] | None = None,
    tx_id: str | None = None,
) -> str:
    """Review the cycle. Return the tx id. Raise DataProductError on failure."""
    from gaius.engine.queue_share import mint_uuid7
    from gaius.flows.dataproduct import review_via_signals

    if not thoughts:
        raise DataProductError(GURU_NOREVIEW, product_id, "no thoughts to commit")
    tid = tx_id or mint_uuid7()
    product = cycle_product(thoughts, tid, product_id=product_id)
    fn = review or review_via_signals
    try:
        recorded = fn(product_id, product, kind="updated", summary=product_id)
    except DataProductError:
        raise
    except Exception as exc:
        raise DataProductError(GURU_NOREVIEW, product_id, str(exc)) from exc
    if str(recorded.get("trace_committed") or "") != "true":
        raise DataProductError(
            GURU_NOREVIEW, product_id, "review did not commit the span rows"
        )
    got = str(recorded.get("tx_id") or "")
    if not got:
        raise DataProductError(GURU_NOREVIEW, product_id, "review returned no tx_id")
    return got
