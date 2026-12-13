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


def test_analysis_keeps_only_this_batch() -> None:
    from gaius.engine.semantica_analysis import slice_for_decisions

    report = slice_for_decisions(
        {
            "partial": False,
            "centrality": {
                "centrality": {"d1": 0.4, "other": 0.9},
                "rankings": [],
            },
            "community": {"communities": [["d1", "d2"], ["other"]]},
            "connectivity": {"is_connected": False, "num_components": 2, "density": 0.1},
        },
        ["d1", "d2"],
    )
    assert report["centrality"] == [{"node": "d1", "score": 0.4}]
    assert report["communities"] == [["d1", "d2"]]
    assert report["connectivity"]["num_components"] == 2


def test_a_violates_edge_refuses_the_decision() -> None:
    assert refusal("d1", True, []) is None
    message = refusal("d1", False, ["violates"])
    assert message is not None and GURU_NONCOMPLIANT in message


def test_a_missing_recommendation_does_not_record() -> None:
    with pytest.raises(RuntimeError, match=GURU_NORECORD):
        decision_call({"symbol": "SLB", "conviction": 0.5})
