"""One Foundry trace query for project gaius. The engine dials the lattice."""

from __future__ import annotations

import json
import os

GURU_DOWN = "#QS.00000009.HELIXDOWN"


def search_traces(query: str, *, timeout: float = 3.0) -> list[dict[str, str]]:
    """Return trace hits. Raise RuntimeError with the guru when Foundry is down."""
    import grpc

    from gaius.engine.generated.zndx.foundry.v1 import foundry_pb2 as fpb
    from gaius.engine.generated.zndx.foundry.v1 import foundry_pb2_grpc as fpb_grpc

    target = (
        os.environ.get("FOUNDRY_ENGINE_TARGET")
        or os.environ.get("HELIX_FOUNDRY_ENGINE_TARGET")
        or "127.0.0.1:51051"
    )
    channel = grpc.insecure_channel(target)
    try:
        stub = fpb_grpc.FoundryStub(channel)
        answer = stub.ReadGraph(
            fpb.ReadGraphRequest(
                workspace_slug="vista",
                body_json=json.dumps({"op": "search_traces", "query": query}),
            ),
            timeout=timeout,
            metadata=(("x-signals-project", "gaius"),),
        )
    except grpc.RpcError as exc:
        raise RuntimeError(f"{GURU_DOWN} {exc.details()}") from exc
    finally:
        channel.close()
    body = json.loads(answer.body_json or "{}")
    hits = []
    for row in body.get("hits") or []:
        tx_id = str(row.get("tx_id") or "")
        if not tx_id:
            continue
        uri = str(row.get("uri") or "")
        hits.append(
            {
                "title": str(row.get("thought_type") or row.get("genus_label") or "AGENT"),
                "url": uri or f"tx://{tx_id}",
                "snippet": str(row.get("text") or "")[:240],
                "source": "foundry",
                "score": 1.0,
                "record_id": tx_id,
            }
        )
    return hits
