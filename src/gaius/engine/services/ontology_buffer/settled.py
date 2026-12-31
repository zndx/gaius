"""Settled aperture observations, read through Foundry. Helix is not dialed."""

from __future__ import annotations

import json
import os

GURU_FOUNDRY = (
    "Settled observations could not be read.\n"
    "  Guru: #OB.00000007.FOUNDRY\n"
    "  The call is Foundry/ReadGraph on the lattice. Helix is not dialed."
)


def search_settled(query: str, *, timeout: float = 5.0, dial=None) -> list[dict[str, str]]:
    """ReadGraph for observations already in Iceberg. The session may skip this."""
    payload = json.dumps({
        "op": "search_observations",
        "query": query,
        "product": "gaius.aperture.schema",
    })
    if dial is None:
        dial = _dial
    try:
        body = dial(payload, timeout)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"{GURU_FOUNDRY}\n  {exc}") from exc
    hits = []
    for row in body.get("hits") or []:
        text = str(row.get("narrative") or row.get("text") or "")
        if not text:
            continue
        hits.append({
            "id": str(row.get("slice_id") or row.get("id") or ""),
            "text": text,
            "class_iri": str(row.get("class_iri") or ""),
            "prev": str(row.get("prev_path") or row.get("prev") or ""),
            "next": str(row.get("next_path") or row.get("next") or ""),
        })
    return hits


def _dial(payload: str, timeout: float) -> dict:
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
            fpb.ReadGraphRequest(workspace_slug="vista", body_json=payload),
            timeout=timeout,
            metadata=(("x-signals-project", "gaius"),),
        )
    except grpc.RpcError as exc:
        raise RuntimeError(f"{GURU_FOUNDRY}\n  {exc.details()}") from exc
    finally:
        channel.close()
    return json.loads(answer.body_json or "{}")
