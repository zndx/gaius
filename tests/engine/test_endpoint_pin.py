"""A transient GPU job must not evict an endpoint an answer turn holds."""

from gaius.engine.services.orchestrator_service import may_evict_endpoint


def test_pinned_endpoint_stays_up_even_when_baseline_eviction_is_allowed():
    allowed, reason = may_evict_endpoint(
        "thinking",
        pinned=True,
        baseline=True,
        allow_baseline_eviction=True,
    )
    assert allowed is False
    assert "#ORCH.00000011.PINNED" in reason


def test_baseline_endpoint_can_be_evicted_when_the_caller_allows_it():
    allowed, reason = may_evict_endpoint(
        "thinking",
        pinned=False,
        baseline=True,
        allow_baseline_eviction=True,
    )
    assert allowed is True
    assert reason == ""


def test_baseline_endpoint_stays_up_for_an_ordinary_flow():
    allowed, reason = may_evict_endpoint(
        "thinking",
        pinned=False,
        baseline=True,
        allow_baseline_eviction=False,
    )
    assert allowed is False
    assert "#ORCH.00000010.BASELINEPROTECT" in reason
