"""YK light CLT probe → feature_tape. Salience corpus, not chat."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from gaius.engine.sentinel_claim import (
    apply_and_admit,
    capability_workload_id,
    gpu_start_allowed,
    light_wait_available,
)

logger = logging.getLogger(__name__)

GURU_NOLIGHT = (
    "CLT probe needs a light YK slot.\n"
    "  Guru: #CLT.00000002.NOLIGHT\n"
    "  Try: wait for internal.inference.light"
)
GURU_NOSTART = (
    "CLT probe GPU start refused (no admitted Application).\n"
    "  Guru: #CLT.00000003.NOADMIT\n"
    "  Try: Signals YK admit clt-probe"
)

KIND = "clt-probe"
BATCH = 8
WINDOW = timedelta(days=7)


def _collapse_features(raw: list[dict[str, Any]]) -> list[tuple[int, int, float]]:
    """Max activation per (layer, feature) across token positions."""
    best: dict[tuple[int, int], float] = {}
    for f in raw:
        key = (int(f["layer_idx"]), int(f["feature_idx"]))
        act = float(f["activation"])
        if act > best.get(key, 0.0):
            best[key] = act
    # Keep a compact top set so disk/index stay lean
    ranked = sorted(best.items(), key=lambda kv: kv[1], reverse=True)[:64]
    return [(layer, idx, act) for (layer, idx), act in ranked]


async def run_probe_batch(pool: Any, *, gpu_index: int = 4) -> dict[str, Any]:
    from gaius.engine.services.clt_service import get_clt_service
    from gaius.engine.services.clt_warehouse import activation_rows, write_activations
    from gaius.engine.services.feature_tape import (
        ensure_tape,
        insert_activations,
        pick_unprobed_inflow,
        pick_unprobed_thoughts,
        tape_stats,
    )

    await ensure_tape(pool)
    # No light GPU token free. This probe did not run. The 5-minute
    # cadence retries. status=deferred is not a completed probe.
    # Standing CLT worker process ↔ gaius-clt: a LIGHT claim (one GPU token,
    # like embedding). The free-slot gate applies only while our own claim is
    # not yet admitted — once gaius-clt holds its token, light_wait_available
    # would count it (and an in-engine embedding claim) as the two slots and
    # defer the probe against itself.
    wid = capability_workload_id("clt")
    if not gpu_start_allowed(wid) and not light_wait_available():
        return {"status": "deferred", "reason": "no light YK slot", "probed": 0,
                "rows_written": 0, "remaining_hint": True}
    import asyncio as _aio

    try:
        # A probe on a 5-min cadence must never wait longer than its cadence:
        # with the default 600 s admit net, ticks stacked two-deep while a
        # prospects run held every token (08:25–10:15, 19 deferrals). The
        # next tick is the retry; 120 s covers YuniKorn placement latency.
        await _aio.to_thread(apply_and_admit, wid, KIND, timeout_s=120.0)  # off-loop
    except Exception as e:  # noqa: BLE001 — classify, never mask
        if "#YK.00000002.NOTADMITTED" in str(e):
            return {"status": "deferred", "reason": "yk_admission", "probed": 0,
                    "rows_written": 0, "remaining_hint": True}
        raise
    if not gpu_start_allowed(wid):
        raise RuntimeError(GURU_NOSTART)

    # (2026-09-04) Everything that talks to the CLT worker is synchronous IPC
    # (pipe round-trips of several seconds per item) and the source-text
    # extraction reads files. Run all of it OFF the event loop: on-loop, one
    # probe tick starved every async health probe for 30–60 s and the
    # orchestrator restarted a serving thinking twice (06:05, 06:11).
    svc = get_clt_service(gpu_index=gpu_index)
    await _aio.to_thread(svc.ensure_loaded)

    since = datetime.now(timezone.utc) - WINDOW
    items = await pick_unprobed_inflow(pool, since=since, limit=BATCH)
    probed = 0
    rows_written = 0
    worker = f"gpu{gpu_index}"

    def _source_text(row: Any) -> str:
        from gaius.engine.services.clt_skos_admit import extracted_source_text
        from gaius.ingest.htmlplain import to_plain_text

        try:
            text, _origin = extracted_source_text(
                title=str(row["title"] or ""),
                summary=str(row["body"] or ""),
                kb_path=str(row["kb_path"] or ""),
            )
        except RuntimeError:
            text = to_plain_text(f"{row['title']}\n\n{row['body']}")
        return text[:4000]

    async def _record(event_id: str, stream: str, source_id: str, ts, text: str, ref: str):
        nonlocal probed, rows_written
        resp = await _aio.to_thread(
            svc._send_command,
            {"method": "extract", "params": {"text": text, "top_k": 32}},
            timeout=180.0,
        )
        if "error" in resp:
            logger.warning("CLT extract failed %s: %s", event_id, resp["error"])
            return
        raw = resp.get("result", {}).get("features") or []
        landed = activation_rows(raw, ts=ts, text=text, ref=ref, agent="clt")
        await write_activations(pool, landed)
        feats = _collapse_features(raw)
        n = await insert_activations(
            pool,
            event_id=event_id,
            stream=stream,
            source_id=source_id,
            ts=ts,
            rows=feats,
            worker=worker,
        )
        probed += 1
        rows_written += n

    for row in items:
        text = await _aio.to_thread(_source_text, row)
        ref = str(row["kb_path"] or "") or f"content:{row['id']}"
        await _record(
            f"inflow:{row['id']}",
            "inflow",
            str(row["id"]),
            row["fetched_at"],
            text,
            ref,
        )

    thoughts = await pick_unprobed_thoughts(pool, since=since, limit=BATCH)
    for thought in thoughts:
        await _record(
            f"thought:{thought['id']}",
            "cognition",
            str(thought["id"]),
            thought["created_at"],
            str(thought["content"] or ""),
            str(thought["tx_id"]),
        )

    stats = await tape_stats(pool, since=since)
    return {
        "status": "ok",
        "probed": probed,
        "rows_written": rows_written,
        "remaining_hint": len(items) == BATCH,
        "workload_id": wid,
        "gpu": gpu_index,
        **stats,
    }
