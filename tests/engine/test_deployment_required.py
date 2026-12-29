"""The running activities are the deployment."""

from gaius.engine.services.coordination import deployment_required, resolve_deployment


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


def test_decisions_alone_takes_both_leftover_cards() -> None:
    view = {"act": _running("decisions", declared_ns=1)}
    slots = {slot.alias: slot.gpus for slot in resolve_deployment(view)}
    assert slots["thinking"] == (0, 1, 2, 3)
    assert slots["d3-flash-0"] == (5,)
    assert slots["d3-flash-1"] == (4,)
    assert "moshi" not in slots


def test_an_interactive_session_keeps_gpu_5_from_the_embedders() -> None:
    view = {
        "session": _running("interactive_session", declared_ns=1),
        "embed": _running(
            "maintenance_pause",
            declared_ns=2,
            postures={
                "gaius.endpoint.thinking": "hold-uptime",
                "gaius.endpoint.embed": "deploy",
                "gaius.embed.model": "mistralai/Mistral-Multimodal-Embed-1B",
                "gaius.embed.replicas": "2",
            },
        ),
    }
    slots = {slot.alias: slot.gpus for slot in resolve_deployment(view)}
    assert slots["moshi"] == (5,)
    assert slots["thinking"] == (0, 1, 2, 3)
    assert slots["embed-4"] == (4,)
    assert "embed-5" not in slots


def test_a_newer_embed_request_chooses_before_an_older_decisions_run() -> None:
    view = {
        "dec": _running("decisions", declared_ns=1),
        "embed": _running(
            "maintenance_pause",
            declared_ns=5,
            postures={
                "gaius.endpoint.embed": "deploy",
                "gaius.embed.model": "mistralai/Mistral-Multimodal-Embed-1B",
                "gaius.embed.replicas": "1",
            },
        ),
    }
    aliases = {slot.alias for slot in resolve_deployment(view)}
    assert "embed-5" in aliases
    assert "d3-flash-0" in aliases
    assert "d3-flash-1" not in aliases


def test_a_scheduled_tick_does_not_keep_either_model() -> None:
    view = {"act": _running("article_curate", peer="gaius")}
    assert deployment_required(view) == frozenset()
