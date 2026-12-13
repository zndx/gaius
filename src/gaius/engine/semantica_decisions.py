"""Record an agent decision on Semantica.

Semantica is the only server of ``zndx.semantica.v1``. Gaius dials it.
The peer sends ``x-signals-project`` and does not send a Semantica credential.
"""

from __future__ import annotations

import os
from typing import Any

TARGET = os.environ.get("SEMANTICA_GRPC_TARGET", "127.0.0.1:50751")
GURU_NORECORD = "#SM.00000001.NORECORD"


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


async def record_prospect_outcomes(
    outcomes: list[dict[str, Any]],
    *,
    run_id: str = "",
    target: str = TARGET,
) -> list[str]:
    """Record each synthesis. Raise if Semantica does not accept one."""
    import grpc

    from gaius.engine.generated.zndx.semantica.v1 import decisions_pb2_grpc

    if not outcomes:
        return []
    channel = grpc.aio.insecure_channel(target)
    ids: list[str] = []
    try:
        stub = decisions_pb2_grpc.DecisionsStub(channel)
        for outcome in outcomes:
            request, metadata = decision_call(outcome, run_id=run_id)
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
            ids.append(decision_id)
    finally:
        await channel.close()
    return ids
