"""Read Semantica graph analysis for decisions we just recorded.

Analytics.Get is degree centrality, community, and connectivity of the
graph Semantica already holds. It is worth calling when a batch has two
or more decisions, so a community and a component are distinguishable.
One decision is not a community.
"""

from __future__ import annotations

import os
from typing import Any

TARGET = os.environ.get("SEMANTICA_GRPC_TARGET", "127.0.0.1:50751")
GURU_NOANALYSIS = "#SM.00000003.NOANALYSIS"
METRICS = ("centrality", "community", "connectivity")


def slice_for_decisions(report: dict[str, Any], decision_ids: list[str]) -> dict[str, Any]:
    """Keep the analysis rows that name a decision in this batch."""
    wanted = set(decision_ids)
    centrality = report.get("centrality") or {}
    scores = centrality.get("centrality") if isinstance(centrality, dict) else {}
    rankings = centrality.get("rankings") if isinstance(centrality, dict) else []
    if not isinstance(scores, dict):
        scores = {}
    if not isinstance(rankings, list):
        rankings = []
    community = report.get("community") or {}
    groups = community.get("communities") if isinstance(community, dict) else None
    if groups is None and isinstance(community, dict):
        groups = community.get("community")
    kept_groups: list[list[str]] = []
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, list):
                continue
            members = [str(node) for node in group if str(node) in wanted]
            if members:
                kept_groups.append(members)
    connectivity = report.get("connectivity") if isinstance(report.get("connectivity"), dict) else {}
    return {
        "partial": bool(report.get("partial")),
        "centrality": [
            {"node": node, "score": score}
            for node, score in scores.items()
            if str(node) in wanted
        ] or [
            item for item in rankings
            if isinstance(item, dict) and str(item.get("node")) in wanted
        ],
        "communities": kept_groups,
        "connectivity": {
            "is_connected": connectivity.get("is_connected"),
            "num_components": connectivity.get("num_components"),
            "density": connectivity.get("density"),
        },
    }


async def analyze_decisions(
    decision_ids: list[str],
    *,
    target: str = TARGET,
) -> dict[str, Any] | None:
    """Call Analytics.Get when two or more decisions were recorded."""
    if len(decision_ids) < 2:
        return None
    import grpc
    from google.protobuf.json_format import MessageToDict

    from gaius.engine.generated.zndx.semantica.v1 import (
        analytics_pb2,
        analytics_pb2_grpc,
    )

    channel = grpc.aio.insecure_channel(target)
    try:
        stub = analytics_pb2_grpc.AnalyticsStub(channel)
        try:
            response = await stub.Get(
                analytics_pb2.AnalyticsRequest(metrics=list(METRICS)),
                metadata=[("x-signals-project", "gaius"), ("x-signals-agent", "prospects-update")],
                timeout=30,
            )
        except grpc.aio.AioRpcError as exc:
            raise RuntimeError(
                f"{GURU_NOANALYSIS} Analytics.Get failed: {exc.code().name} {exc.details()}\n"
                f"  Target: {target}"
            ) from exc
    finally:
        await channel.close()
    report = {
        "partial": bool(response.partial),
        "centrality": MessageToDict(response.centrality),
        "community": MessageToDict(response.community),
        "connectivity": MessageToDict(response.connectivity),
    }
    if not any(report[name] for name in ("centrality", "community", "connectivity")):
        raise RuntimeError(
            f"{GURU_NOANALYSIS} Analytics.Get returned no centrality, community, or connectivity."
        )
    return slice_for_decisions(report, decision_ids)
