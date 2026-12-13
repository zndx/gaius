"""Prospects recommendations are Semantica decisions, not conviction floats."""

from __future__ import annotations

import pytest

from gaius.engine.semantica_decisions import (
    GURU_NORECORD,
    GURU_NONCOMPLIANT,
    check_decision,
    decision_call,
    refusal,
)


def test_recommendation_is_the_decision() -> None:
    request, metadata = decision_call(
        {
            "symbol": "SLB",
            "recommendation": "hold",
            "conviction": 0.42,
            "risk": "medium",
            "change": "unchanged",
            "synthesis_path": "current/prospects/slb/synthesis.md",
        },
        run_id="task-1",
    )
    assert request.category == "prospects"
    assert request.scenario == "SLB"
    assert request.outcome == "hold"
    assert request.confidence == pytest.approx(0.42)
    assert "current/prospects/slb/synthesis.md" in request.reasoning
    names = {key for key, _ in metadata}
    assert "x-signals-project" in names
    assert "x-signals-agent" in names
    assert "x-signals-run-id" in names


def test_check_records_update_or_watch() -> None:
    request, _metadata = check_decision(
        update_recommended=True,
        reason="3 new filings",
        symbols=["SLB", "CHTR"],
        run_id="task-2",
    )
    assert request.category == "prospects-check"
    assert request.outcome == "update"
    assert request.scenario == "SLB,CHTR"
    assert request.confidence == 1.0
    quiet, _metadata = check_decision(
        update_recommended=False,
        reason="no new filings",
        symbols=[],
    )
    assert quiet.outcome == "watch"
    assert quiet.scenario == "watchlist"


def test_a_violates_edge_refuses_the_decision() -> None:
    assert refusal("d1", True, []) is None
    message = refusal("d1", False, ["violates"])
    assert message is not None and GURU_NONCOMPLIANT in message


def test_a_missing_recommendation_does_not_record() -> None:
    with pytest.raises(RuntimeError, match=GURU_NORECORD):
        decision_call({"symbol": "SLB", "conviction": 0.5})
