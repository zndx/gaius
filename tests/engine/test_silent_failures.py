"""A miss is a failure. These paths used to return success after one."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from gaius.engine.services.agenda_emit import GURU_EMITFAIL, upsert
from gaius.engine.services.objective_service import (
    theta_encode_passed,
    theta_kg_passed,
)
from gaius.viz.data import require_curvature
from gaius.viz.grammar import expand_grammar


def test_agenda_upsert_raises_on_a_bad_kind(tmp_path) -> None:
    (tmp_path / "scratch").mkdir()
    with pytest.raises(RuntimeError, match="EMITFAIL"):
        upsert(
            kind="not-a-kind",
            title="x",
            body="y",
            now=datetime.now(timezone.utc),
            root=tmp_path,
        )
    assert "EMITFAIL" in GURU_EMITFAIL


def test_theta_encode_fails_on_no_understanding() -> None:
    err = "#THETA.00000014.NOUNDERSTANDING week 2026-W49 did not produce an understanding"
    assert theta_encode_passed(err, completed=False, within=True) is False
    assert theta_encode_passed(err, completed=True, within=True) is False
    assert theta_encode_passed("", completed=False, within=True) is False
    assert theta_encode_passed("", completed=True, within=True) is True
    assert theta_encode_passed("", completed=True, within=False) is True
    assert theta_encode_passed("#THETA.00000009.X", completed=True, within=True) is False


def test_escalation_does_not_reset_on_a_calendar_edge() -> None:
    from gaius.engine.services.sla_escalation import escalation_level

    assert escalation_level(0) == 0
    assert escalation_level(5) >= escalation_level(2)
    # Three weeks is past the 34-hour ladder and keeps climbing in days.
    three_weeks = 24 * 21
    one_monday = 24 * 7
    assert escalation_level(three_weeks) > escalation_level(one_monday)


def test_theta_kg_fails_when_nothing_was_selected() -> None:
    assert theta_kg_passed(True, 0, False) is False
    assert theta_kg_passed(True, 3, False) is True
    assert theta_kg_passed(False, 3, False) is False


def test_card_grammar_refuses_a_missing_curvature() -> None:
    with pytest.raises(RuntimeError, match="NORICCI"):
        expand_grammar({"card_id": "c", "persistence": 0.2, "complexity": 0.2})
    with pytest.raises(RuntimeError, match="NORICCI"):
        require_curvature({})
