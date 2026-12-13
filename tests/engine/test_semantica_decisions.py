"""Prospects recommendations are Semantica decisions, not conviction floats."""

from __future__ import annotations

import pytest

from gaius.engine.semantica_decisions import GURU_NORECORD, decision_call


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


def test_a_missing_recommendation_does_not_record() -> None:
    with pytest.raises(RuntimeError, match=GURU_NORECORD):
        decision_call({"symbol": "SLB", "conviction": 0.5})
