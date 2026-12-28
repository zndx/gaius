"""Land CLT findings in the Signals warehouse.

A firing is one ``clt_activation_tier0`` row per text position and layer.
``ref`` is the join: a UUIDv7 tx id for agent text, a KB path or
``content:{id}`` for open text. ``epoch_hour`` and ``ts_ns`` sit on the
same clock as ``signal_tier0``, so a DCGM sample from that hour is the
device cost of the operation. The hx row with that tx id is the direct
output. Labels are an append to ``clt_label``; a later name is a new
``valid_from_ns`` and does not rewrite the firing.

Postgres ``feature_tape`` is the probe cache, written after this land.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

MODEL_NAME = "clt-qwen3-1.7b-base-20k"
TOP_K = 115

GURU_NOLAND = (
    "CLT activation did not land in clt_activation_tier0.\n"
    "  Guru: #CLT.00000020.NOLAND\n"
    "  The firing stays unprobed. Retry the probe once the warehouse accepts the row."
)
GURU_NOLABEL = (
    "CLT label did not land in clt_label.\n"
    "  Guru: #CLT.00000021.NOLABEL\n"
    "  A new name is a new valid_from_ns. Do not update an old label row."
)


def model_id_of(name: str = MODEL_NAME) -> int:
    """Stable positive int32. The schema's model key is this name's hash."""
    digest = hashlib.blake2s(name.encode(), digest_size=4).digest()
    return int.from_bytes(digest, "big") & 0x7FFFFFFF


def text_id_of(text: str) -> int:
    """Stable positive int63 of the exact text the extractor saw."""
    digest = hashlib.blake2b(text.encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") & 0x7FFFFFFFFFFFFFFF


def _stamp(ts: datetime) -> tuple[int, int]:
    when = ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
    when = when.astimezone(timezone.utc)
    epoch = int(when.timestamp())
    ts_ns = epoch * 1_000_000_000 + when.microsecond * 1_000
    return epoch // 3600, ts_ns


def activation_rows(
    features: list[dict[str, Any]],
    *,
    ts: datetime,
    text: str,
    ref: str,
    agent: str = "clt",
    top_k: int = TOP_K,
) -> list[dict[str, Any]]:
    """One warehouse row per (position, layer). Strongest features are kept."""
    if not features or not ref:
        return []
    grouped: dict[tuple[int, int], dict[int, float]] = {}
    for feature in features:
        layer = int(feature.get("layer_idx", feature.get("layer", 0)))
        pos = int(feature.get("position", 0))
        idx = int(feature["feature_idx"])
        raw = feature.get("activation", feature.get("feat_val", 0.0))
        value = float(raw)
        slot = grouped.setdefault((pos, layer), {})
        if value > slot.get(idx, float("-inf")):
            slot[idx] = value
    hour, ts_ns = _stamp(ts)
    text_id = text_id_of(text)
    rows: list[dict[str, Any]] = []
    for (pos, layer), fired in sorted(grouped.items()):
        ranked = sorted(fired.items(), key=lambda item: item[1], reverse=True)[:top_k]
        rows.append(
            {
                "epoch_hour": hour,
                "ts_ns": ts_ns,
                "text_id": text_id,
                "pos": pos,
                "layer": layer,
                "feat_idx": [idx for idx, _value in ranked],
                "feat_val": [value for _idx, value in ranked],
                "nnz": len(ranked),
                "agent": agent,
                "ref": ref,
            }
        )
    return rows


async def write_activations(pool: Any, rows: list[dict[str, Any]]) -> int:
    """INSERT through impala_fdw kudu_scan. Empty input writes nothing."""
    if not rows:
        return 0
    payload = [
        (
            row["epoch_hour"],
            row["ts_ns"],
            row["text_id"],
            row["pos"],
            row["layer"],
            row["feat_idx"],
            row["feat_val"],
            row["nnz"],
            row["agent"],
            row["ref"],
        )
        for row in rows
    ]
    try:
        async with pool.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO clt_activation_tier0 (
                    epoch_hour, ts_ns, text_id, pos, layer,
                    feat_idx, feat_val, nnz, agent, ref
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                """,
                payload,
            )
    except Exception as exc:
        raise RuntimeError(f"{GURU_NOLAND}\n  {exc}") from exc
    return len(rows)


async def write_label(
    pool: Any,
    *,
    layer: int,
    feature_idx: int,
    label: str,
    valid_from_ns: int,
    evidence_ref: str,
    agent: str = "thinking",
    confidence: float = 0.9,
) -> None:
    """Append one codebook row. valid_from_ns is part of the primary key."""
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO clt_label (
                    model_id, layer, feature_idx, valid_from_ns,
                    label, agent, confidence, evidence_ref
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                """,
                model_id_of(),
                int(layer),
                int(feature_idx),
                int(valid_from_ns),
                label,
                agent,
                float(confidence),
                evidence_ref,
            )
    except Exception as exc:
        raise RuntimeError(f"{GURU_NOLABEL}\n  {exc}") from exc
