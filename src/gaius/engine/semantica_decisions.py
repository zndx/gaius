"""Record an agent decision on Semantica.

Semantica is the only server of ``zndx.semantica.v1``. Gaius dials it.
The peer sends ``x-signals-project`` and does not send a Semantica credential.
"""

from __future__ import annotations

import os
from typing import Any

TARGET = os.environ.get("SEMANTICA_GRPC_TARGET", "127.0.0.1:50751")
GURU_NORECORD = "#SM.00000001.NORECORD"
GURU_NONCOMPLIANT = "#SM.00000002.NONCOMPLIANT"


def decision_call(
    outcome: dict[str, Any],
    *,
    run_id: str = "",
) -> tuple[Any, list[tuple[str, str]]]:
    """Build the Record request for one prospects synthesis.

    The recommendation is the decision. The filing note is the reasoning.
    A conviction float is not a decision by itself.
    """
    from gaius.engine.generated.zndx.semantica.v1 import decisions_pb2

    symbol = str(outcome.get("symbol") or "").strip()
    if not symbol:
        raise RuntimeError(f"{GURU_NORECORD} prospects outcome has no symbol.")
    recommendation = str(outcome.get("recommendation") or "").strip()
    if not recommendation:
        raise RuntimeError(
            f"{GURU_NORECORD} {symbol} synthesis has no recommendation."
        )
    conviction = outcome.get("conviction")
    if not isinstance(conviction, (int, float)):
        raise RuntimeError(
            f"{GURU_NORECORD} {symbol} synthesis has no conviction."
        )
    path = str(outcome.get("synthesis_path") or "")
    change = str(outcome.get("change") or "").strip()
    reasoning = (
        f"Prospects synthesis for {symbol}. "
        f"Passage: {path or 'current/prospects'}. "
        f"Risk: {outcome.get('risk') or 'unspecified'}. "
        f"{change}"
    ).strip()
    request = decisions_pb2.RecordDecisionRequest(
        category="prospects",
        scenario=symbol,
        reasoning=reasoning,
        outcome=recommendation,
        confidence=float(conviction),
        decision_maker="gaius",
    )
    metadata = [
        ("x-signals-project", "gaius"),
        ("x-signals-agent", "prospects-update"),
    ]
    if run_id:
        metadata.append(("x-signals-run-id", run_id))
    return request, metadata


def check_decision(
    *,
    update_recommended: bool,
    reason: str,
    symbols: list[str],
    run_id: str = "",
) -> tuple[Any, list[tuple[str, str]]]:
    """The prospects check decides whether the update runs.

    That is a decision. ``update`` starts the synthesis. ``watch`` leaves
    the book as it is. The reason string is the evidence.
    """
    from gaius.engine.generated.zndx.semantica.v1 import decisions_pb2

    outcome = "update" if update_recommended else "watch"
    names = [str(s).strip() for s in symbols if str(s).strip()]
    scenario = ",".join(names) if names else "watchlist"
    request = decisions_pb2.RecordDecisionRequest(
        category="prospects-check",
        scenario=scenario[:500],
        reasoning=(reason or "prospects check completed").strip(),
        outcome=outcome,
        confidence=1.0,
        decision_maker="gaius",
    )
    metadata = [
        ("x-signals-project", "gaius"),
        ("x-signals-agent", "prospects-check"),
    ]
    if run_id:
        metadata.append(("x-signals-run-id", run_id))
    return request, metadata


def refusal(decision_id: str, compliant: bool, violations: list[str]) -> str | None:
    """A decision with a violates edge does not proceed."""
    if compliant:
        return None
    listed = ", ".join(violations) or "unspecified"
    return (
        f"{GURU_NONCOMPLIANT} {decision_id} is not compliant: {listed}.\n"
        "  The decision is recorded. The workflow does not continue on it."
    )


async def _record(stub: Any, request: Any, metadata: list[tuple[str, str]], target: str) -> str:
    import grpc

    try:
        recorded = await stub.Record(request, metadata=metadata, timeout=15)
    except grpc.aio.AioRpcError as exc:
        raise RuntimeError(
            f"{GURU_NORECORD} Decisions.Record failed for "
            f"{request.scenario}: {exc.code().name} {exc.details()}\n"
            f"  Target: {target}"
        ) from exc
    decision_id = str(getattr(recorded, "decision_id", "") or "")
    if not decision_id:
        raise RuntimeError(
            f"{GURU_NORECORD} Decisions.Record for {request.scenario} "
            "returned no decision_id."
        )
    return decision_id


async def _verify(stub: Any, decision_id: str, target: str) -> dict[str, Any]:
    """Decisions.Compliance is the verification of a decision we just recorded."""
    import grpc

    from gaius.engine.generated.zndx.semantica.v1 import decisions_pb2

    try:
        report = await stub.Compliance(
            decisions_pb2.ComplianceRequest(decision_id=decision_id),
            metadata=[("x-signals-project", "gaius")],
            timeout=15,
        )
    except grpc.aio.AioRpcError as exc:
        raise RuntimeError(
            f"{GURU_NONCOMPLIANT} Decisions.Compliance failed for "
            f"{decision_id}: {exc.code().name} {exc.details()}\n"
            f"  Target: {target}"
        ) from exc
    violations = [
        str(item.type or item.policy_id or "violation")
        for item in report.violations
    ]
    message = refusal(decision_id, bool(report.compliant), violations)
    if message:
        raise RuntimeError(message)
    return {
        "decision_id": decision_id,
        "compliant": True,
        "violations": [],
    }


async def record_prospect_outcomes(
    outcomes: list[dict[str, Any]],
    *,
    run_id: str = "",
    target: str = TARGET,
) -> list[dict[str, Any]]:
    """Record each synthesis, then verify it. Raise if either call fails."""
    import grpc

    from gaius.engine.generated.zndx.semantica.v1 import decisions_pb2_grpc

    if not outcomes:
        return []
    channel = grpc.aio.insecure_channel(target)
    verified: list[dict[str, Any]] = []
    try:
        stub = decisions_pb2_grpc.DecisionsStub(channel)
        for outcome in outcomes:
            request, metadata = decision_call(outcome, run_id=run_id)
            decision_id = await _record(stub, request, metadata, target)
            verified.append(await _verify(stub, decision_id, target))
    finally:
        await channel.close()
    if len(verified) >= 2:
        from gaius.engine.semantica_analysis import analyze_decisions

        analysis = await analyze_decisions(
            [item["decision_id"] for item in verified], target=target
        )
        for item in verified:
            item["analysis"] = analysis
    return verified


async def record_prospects_check(
    *,
    update_recommended: bool,
    reason: str,
    symbols: list[str],
    run_id: str = "",
    target: str = TARGET,
) -> dict[str, Any]:
    """Record the check's update-or-watch decision and verify it."""
    import grpc

    from gaius.engine.generated.zndx.semantica.v1 import decisions_pb2_grpc

    request, metadata = check_decision(
        update_recommended=update_recommended,
        reason=reason,
        symbols=symbols,
        run_id=run_id,
    )
    channel = grpc.aio.insecure_channel(target)
    try:
        stub = decisions_pb2_grpc.DecisionsStub(channel)
        decision_id = await _record(stub, request, metadata, target)
        return await _verify(stub, decision_id, target)
    finally:
        await channel.close()
