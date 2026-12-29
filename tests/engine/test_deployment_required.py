"""Deployed models follow the activities Signals is still running."""

from gaius.engine.services.coordination import deployment_required


def _running(kind: str, **extra: object) -> dict:
    row = {"state": "running", "kind": kind, "postures": {}, "claims": []}
    row.update(extra)
    return row


def test_nothing_running_requires_neither_moshi_nor_decisions() -> None:
    assert deployment_required({}) == frozenset()
    assert deployment_required({"old": {"state": "released", "kind": "interactive_session"}}) == frozenset()


def test_an_interactive_session_keeps_moshi() -> None:
    view = {"act": _running("interactive_session", peer="hermes")}
    assert deployment_required(view) == frozenset({"moshi"})


def test_an_agent_rtc_claim_keeps_moshi() -> None:
    view = {
        "act": _running(
            "maintenance_pause",
            claims=[{"leaf": "root.internal.inference.agent-rtc", "gpu": 1}],
        )
    }
    assert "moshi" in deployment_required(view)


def test_a_decisions_activity_keeps_the_replicas() -> None:
    view = {"act": _running("decisions")}
    assert deployment_required(view) == frozenset({"decisions"})


def test_a_scheduled_tick_does_not_keep_either_model() -> None:
    view = {"act": _running("article_curate", peer="gaius")}
    assert deployment_required(view) == frozenset()
