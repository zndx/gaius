"""Coordination Activities — the gaius engine's view of inter-project intent.

An Activity (``zndx.engine.v1.Activity``) is intent with a lifetime, declared by
a peer ENGINE to the Signals engine and materialised by Signals as a run of its
own Airflow DAG. The gaius engine is the peer that WATCHES Signals
(``Scheduler/WatchActivities``); everything below the engine — flows, the CLI,
the resident Nautilus — reads the view from THIS engine (``Engine/ServerQuery
kind=ACTIVITIES``, ``EngineSupervision`` ``ActivityEvent``) and never connects
to Signals or Airflow. Two hops, never one.

What the engine does with an Activity (protocol spec
``specification/protocol/coordination_activities.md``):

- **Cede.** A RUNNING activity with posture ``gaius.endpoint.<alias>: hold-uptime``
  cedes that endpoint's intent (owner, activity, horizon): the orchestrator does
  not chase its uptime, the workload profile carries no unmet intent for it, the
  root watchdog sees nothing to recycle. A healthy ceded endpoint keeps running.
  When the activity ends the desired set is restored.
- **Admit around it.** ``precludes[]`` names YK leaves nothing may be admitted
  into while the activity runs; ``sentinel_claim.apply_and_admit`` defers those
  classes (``#YK.00000012.PRECLUDED``) — leaves not named keep admitting.
- **Tell the supervisor.** Every transition the engine observes is a
  ``KIND_ACTIVITY`` bus event (→ ``ActivityEvent``) with ``ceded[]`` naming this
  engine's process ids held by it.

Every watch event REPLACES the view (absence = ended). The horizon is the
safety: an activity whose ``horizon_ns`` has passed is dropped — and its cession
restored — even while Signals is dark. A silent stream (> 150 s) is a dead
stream and is redialled; a Signals that predates the Activity RPCs
(UNIMPLEMENTED) is logged once and retried every 5 min.

- **Run our own.** (2026-09-07) Airflow ORDERS workloads: a scheduled Airflow run
  declares an activity at Signals with ``peer=gaius`` and ``kind=<workload>``
  whose ``claims[]`` are the workload's YuniKorn queue configuration; Signals
  asserts those claims into the arbiter while the run is in force. When THIS
  engine sees its own activity RUNNING it starts the workload (one
  ``scheduled_tasks`` row — the row is the memory, so a repeated event or an
  engine restart never double-runs), heartbeats the lease every 60 s while the
  row is queued or in flight, and RELEASES the activity when the row books a
  terminal outcome — which completes the Airflow ``hold`` sensor and retracts
  the queue configuration. The activity's ``claims`` are the YuniKorn
  configuration for that run. An Airflow-ordered Metaflow child does not
  apply its own sentinel. A deferral (YuniKorn backpressure) is retried while
  the activity is in force. pg_cron is NOT a fallback for enabled kinds — that
  hid WatchActivities STREAMDROP for days. Missed Airflow ticks and a dead
  watch stream are first-class failures on Engine/Status.

The active workload profile is that view joined to ``Scheduler/ListWorkloads``.
``ListWorkloads`` is the catalogue peers submitted: id, kind, dag, runner,
source, and the postures a run of that workload would carry. A catalogue row
is not a running workload. A RUNNING activity is the Airflow run in force.
Its ``claims[].gpu`` values are queue-token counts, not device indexes, and
its postures are the endpoint intent for that run only. Gaius resolves the
profile to the model processes it should have up. Signals does not report
which card a model occupies, and it does not start those processes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

GURU_NOACTIVITIES = "#CO.00000001.NOACTIVITIES"   # Signals predates Scheduler/WatchActivities
GURU_STREAMDROP = "#CO.00000002.STREAMDROP"       # the watch stream ended / failed
GURU_SILENT = "#CO.00000003.SILENT"               # no event (not even a heartbeat) for SILENCE_S
GURU_NOWATCHER = "#CO.00000004.NOWATCHER"         # watcher not running (disabled or booting)
GURU_RENEWFAIL = "#CO.00000006.RENEWFAIL"         # lease heartbeat refused/unreachable (retry next pass)
GURU_RELEASEFAIL = "#CO.00000007.RELEASEFAIL"     # release refused/unreachable (the lease TTL expires it)
GURU_ENQUEUEFAIL = "#CO.00000008.ENQUEUEFAIL"     # could not start/attach the workload row
GURU_MISSTICK = "#CO.0000000D.MISSTICK"           # enabled Airflow kind missed its cadence (no pg_cron cover)
GURU_NOHANDOVER = "#CO.00000010.NOHANDOVER"       # decisions: peers still hold GPU leases

# Failed and skipped ticks book completed_at and used to clear MISSTICK
# (article_curate 2026-09-13 NOSOURCES; prospects_check gate_false skip).
# Only a completed run that produced the intended result is a hub tick.
LAST_AIRFLOW_TICK_SQL = (
    "SELECT max(completed_at) FROM scheduled_tasks "
    "WHERE task_type = $1 AND source = 'airflow' "
    "AND completed_at IS NOT NULL "
    "AND COALESCE(error, '') = '' "
    "AND COALESCE(NULLIF(result->>'status', ''), 'completed') "
    "IN ('completed', 'ok', 'success')"
)

# Previous ISO week caught up: a completed row whose consolidation thought
# is what the cognition loop will read. Pair counters are not that thought.
# A blank pass is not caught up. A tick for a different slice is not either.
THETA_CAUGHT_UP_SQL = (
    "SELECT 1 FROM theta_consolidation_runs r "
    "WHERE r.slice_id = $1 AND r.status = 'completed' "
    "AND COALESCE(r.error, '') = '' "
    "AND EXISTS ("
    "  SELECT 1 FROM cognition_thoughts t "
    "  WHERE t.thought_type = 'consolidation' "
    "    AND t.status = 'active' "
    "    AND t.generation_context->>'slice_id' = r.slice_id "
    "    AND char_length(btrim(t.content)) >= 240"
    ") "
    "LIMIT 1"
)
THETA_TICK_LIMIT_S = 8 * 86400  # weekly Monday 06:00 + 1 d net
THETA_NET_S = 5 * 3600          # run_net_slot 5

# ── workloads Airflow orders (kind → how pg_cron enqueued the same class) ─────
# (2026-09-07) The WORKLOAD CATALOGUE (services.workload_catalog) is the one
# source: every scheduled class with pg_cron's task_type / payload / gate
# VERBATIM, so an Airflow-declared run and a cron-declared run are the same
# workload to the processor. The watcher starts ANY catalogued kind whose own
# Activity is in force; a gate that says no releases the activity as "skipped"
# (Airflow close then fails #CO.0000000F.NOEFFECT — skip is not success).
# Classes whose schedule already lives in the
# Signals Airflow are the catalogue's `enabled` entries (ServerQuery SCHEDULES
# reports source=airflow for them; pg_cron stays the source for the rest).
from gaius.engine.services import workload_catalog as _catalog


def theta_still_in_admission(now: Any) -> bool:
    """True until this week's Monday 06:00 UTC + 5 h net has passed.

    The previous ISO week flips at Monday 00:00; the DAG is due 06:00. Flagging
    'not caught up' inside that window would be an admission, not a miss.
    """
    from datetime import datetime, timedelta, timezone

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    monday = now.replace(hour=6, minute=0, second=0, microsecond=0)
    monday = monday - timedelta(days=monday.weekday())
    return now <= monday + timedelta(seconds=THETA_NET_S)


def _spec_of(entry: Any) -> dict[str, Any]:
    return {
        "task_type": entry.task_type,
        "payload": dict(entry.payload),
        "gate_sql": entry.gate_sql,
        "kind": entry.kind,
        # Never true for enabled kinds. pg_cron cover hid Airflow death.
        "coexists_with_pg_cron": bool(entry.pg_cron_active) and not entry.enabled,
    }


# A gate that says no still RELEASES the lease (so the hold ends) with
# outcome ``skipped: …``. That is not DAG success: Signals close fails
# ``#CO.0000000F.NOEFFECT``. Skip is a fail — the intended effect did not
# occur (gaius_prospects_check 07:00 green-skip 12–15 Sep 2026).


WORKLOAD_KINDS: dict[str, dict[str, Any]] = {e.kind: _spec_of(e) for e in _catalog.entries()}
# While a class's pg_cron job is still active, an Airflow-declared run waits
# this long after its declaration before ENQUEUEING, so pg_cron's row of the
# same class+payload (fired at the same cron minute, seconds earlier or later)
# is there to ATTACH to. Airflow's scheduler lags the cron minute by seconds;
# pg_cron fires at second 0 — without the grace the Airflow row could land
# first and pg_cron, which has no memory of it, would add a second run.
# Only for catalogued kinds that are still pg_cron-sourced (enabled=False).
# Enabled Airflow kinds enqueue at once — a 90s wait was a hidden fallback.
ATTACH_GRACE_S = 90.0
AIRFLOW_SOURCED_CLASSES: dict[str, str] = {
    e.kind: _catalog.airflow_dag_id(e) for e in _catalog.enabled_entries()
}
WORKLOAD_SOURCE = "airflow"
WORKLOAD_HEARTBEAT_S = 60.0          # Signals' lease TTL is 180 s
WORKLOAD_HORIZON_S = 2 * 3600.0      # each heartbeat re-sets the horizon this far ahead
WORKLOAD_RETRY_S = 120.0             # a deferred/yielded row is re-enqueued after this while in force
# Terminal outcomes that release the activity. deferred/yielded are NOT terminal
# for an Airflow-ordered workload: the cadence that would retry them is gone, so
# the watcher re-enqueues while the activity is in force.
RELEASE_STATUSES = frozenset({"completed", "failed", "error", "stalled", "skipped"})
RETRY_STATUSES = frozenset({"deferred", "yielded"})
RPC_TIMEOUT_S = 15.0

PROJECT = "gaius"
POSTURE_HOLD_UPTIME = "hold-uptime"
POSTURE_DEPLOY = "deploy"
# Kind `decisions` is a queue-token handover: heavy floor 4, light floor 2.
# `claims[].gpu` counts tokens on a YuniKorn leaf. It does not name a device.
# Gaius sends `federation.gpu=yield` on the declare so a Signals process that
# has not yet loaded the stamp still broadcasts the handover. Light and heavy
# are the claims, not precludes. Signals stores the activity; this engine
# decides which of its processes the running activity requires.
DECISIONS_KIND = "decisions"
DECISIONS_KINDS = frozenset({"decisions", "systemone"})
AGENT_RTC_LEAF = "root.internal.inference.agent-rtc"
POSTURE_FEDERATION_GPU = "federation.gpu"
POSTURE_YIELD = "yield"
HANDOVER_HORIZON_S = 2 * 3600.0
HANDOVER_HEARTBEAT_S = 60.0
HANDOVER_WAIT_S = 150.0
HANDOVER_MEM_MIB = 2048
DECISIONS_CLAIMS = (
    {"leaf": "root.internal.inference.heavy", "gpu": 4},
    {"leaf": "root.internal.inference.light", "gpu": 2},
)
DECISIONS_PRECLUDES = (
    "root.internal.inference.agent-rtc",
    "root.internal.inference.medium",
    "root.internal.inference.extract",
)
KIND_ACTIVITY = "activity"  # supervision bus kind (mirrored in supervision_bus)

# ActivityState enum → the lowercase vocabulary ActivityEvent.state carries.
STATE_NAMES = {
    0: "unspecified",
    1: "queued",
    2: "running",
    3: "released",
    4: "expired",
    5: "failed",
    6: "superseded",
}
IN_FORCE = frozenset({"queued", "running"})
TERMINAL = frozenset({"released", "expired", "failed", "superseded"})

# Signals emits at least every 60 s; five quiet reads of 30 s = a dead stream.
READ_TIMEOUT_S = 30.0
SILENCE_S = 150.0
BACKOFF_MIN_S = 1.0
BACKOFF_MAX_S = 60.0
UNIMPLEMENTED_RETRY_S = 300.0


def signals_target() -> str:
    """Same resolution as queue_share._addr(): the Signals engine's lattice port."""
    return (
        os.environ.get("SIGNALS_ENGINE_GRPC")
        or os.environ.get("SIGNALS_ENGINE_TARGET")
        or "127.0.0.1:50551"
    )


def now_ns() -> int:
    return time.time_ns()


# ── proto ↔ dict ─────────────────────────────────────────────────────────────
def activity_to_dict(a: Any) -> dict[str, Any]:
    """zndx.engine.v1.Activity → flat, JSON-safe dict (the view's unit)."""
    state = a.state
    return {
        "activity_id": str(a.activity_id),
        "kind": str(a.kind),
        "peer": str(a.peer),
        "owner": str(a.owner),
        "dag_id": str(a.dag_id),
        "run_id": str(a.run_id),
        "state": STATE_NAMES.get(int(state), "unspecified") if isinstance(state, int) else str(state),
        "declared_ns": int(a.declared_ns),
        "horizon_ns": int(a.horizon_ns),
        "renewed_ns": int(a.renewed_ns),
        "ended_ns": int(a.ended_ns),
        "claims": [{"leaf": str(c.leaf), "gpu": int(c.gpu)} for c in a.claims],
        "precludes": [str(p) for p in a.precludes],
        "postures": {str(k): str(v) for k, v in a.postures.items()},
        "reason": str(a.reason),
        "note": str(a.note),
    }


def dict_to_proto(d: dict[str, Any]) -> Any:
    """Flat dict → zndx.engine.v1.Activity (for ServerQuery kind=ACTIVITIES)."""
    from gaius.engine.generated.zndx.engine.v1 import engine_pb2 as zpb

    state_num = next((k for k, v in STATE_NAMES.items() if v == str(d.get("state") or "")), 0)
    a = zpb.Activity(
        activity_id=str(d.get("activity_id") or ""),
        kind=str(d.get("kind") or ""),
        peer=str(d.get("peer") or ""),
        owner=str(d.get("owner") or ""),
        dag_id=str(d.get("dag_id") or ""),
        run_id=str(d.get("run_id") or ""),
        state=state_num,
        declared_ns=int(d.get("declared_ns") or 0),
        horizon_ns=int(d.get("horizon_ns") or 0),
        renewed_ns=int(d.get("renewed_ns") or 0),
        ended_ns=int(d.get("ended_ns") or 0),
        precludes=[str(p) for p in (d.get("precludes") or [])],
        reason=str(d.get("reason") or ""),
        note=str(d.get("note") or ""),
    )
    for c in d.get("claims") or []:
        a.claims.add(leaf=str(c.get("leaf") or ""), gpu=int(c.get("gpu") or 0))
    for k, v in (d.get("postures") or {}).items():
        a.postures[str(k)] = str(v)
    return a


# ── pure view logic ──────────────────────────────────────────────────────────
_EMBED_READY = frozenset({"healthy", "running", "ready"})
# While an interactive deploy holds the leftover cards, scheduled work
# (CLT ticks, standing embedders) must not load back onto them. Cleared
# when that activity releases so the Airflow schedule can place them again.
_imperative_leftover = False
GURU_IMPERATIVE = "#CO.00000012.IMPERATIVE"


@dataclass(frozen=True)
class ModelOrder:
    """One Signals-mediated model change.

    A vision swap stops ``stop`` and starts one tensor-parallel endpoint.
    An embed deploy names the model and a replica count. This engine
    assigns the cards when it applies the order.
    """

    activity_id: str
    stop: tuple[str, ...]
    start: str
    model: str
    precision: str
    tensor_parallel: int
    replicas: int = 1
    gpus: tuple[int, ...] = ()
    thinking_gpus: tuple[int, ...] = ()
    start_thinking: bool = False


# Claim leaves of RUNNING activities. None until the watcher has read
# Signals. An empty set means Signals was read and nothing is in force.
_in_force_queues: set[str] | None = None


def observed_in_force_queues() -> set[str] | None:
    if _in_force_queues is None:
        return None
    return set(_in_force_queues)


def set_in_force_queues(queues: set[str] | None) -> None:
    global _in_force_queues
    _in_force_queues = None if queues is None else set(queues)


def queues_in_force(activities: dict[str, Any]) -> set[str]:
    """YuniKorn leaves a RUNNING activity is still claiming.

    An ``interactive_session`` counts as ``agent-rtc`` even when the run
    has not repeated the leaf. A catalogue row does not.
    """
    leaves: set[str] = set()
    for activity in activities.values():
        if activity.get("state") != "running":
            continue
        for claim in activity.get("claims") or []:
            if isinstance(claim, dict) and claim.get("leaf"):
                leaves.add(str(claim["leaf"]))
        if str(activity.get("kind") or "") == "interactive_session":
            leaves.add(AGENT_RTC_LEAF)
        if str(activity.get("kind") or "") in DECISIONS_KINDS:
            leaves.add("kind:decisions")
    return leaves


def imperative_leftover_held() -> bool:
    """True while an interactive deploy owns the leftover cards."""
    return _imperative_leftover


def set_imperative_leftover(held: bool) -> None:
    global _imperative_leftover
    _imperative_leftover = bool(held)


def holder_disposition(command: str, workload: str) -> str:
    """``imperative`` or ``declarative``.

    Thinking is the baseline. Moshi is imperative only while Signals has a
    running agent-rtc session. A decisions replica is imperative only while
    a decisions activity is running. Until Signals has been read, a live
    moshi or d3 process is left alone. After that reading, a process with
    no running workload is scheduled residue and may be evicted.
    """
    text = (command or "").lower()
    queues = observed_in_force_queues()
    if workload == "thinking" or ("vllm" in text and "embed" not in text):
        return "imperative"
    if "moshi" in text:
        if queues is None or AGENT_RTC_LEAF in queues:
            return "imperative"
        return "declarative"
    if workload == "d3" or str(workload).startswith("d3-flash") or "d3_server" in text:
        if queues is None or "kind:decisions" in queues:
            return "imperative"
        return "declarative"
    return "declarative"


def assign_embed_gpus(replicas: int, occupants: list[Any]) -> tuple[int, ...]:
    """Cards for ``replicas`` embed processes.

    The standing layout pins thinking to 0–3. Light work takes the leftover
    pair, highest index first, which is the same order ``ResourceManager``
    uses for a 1-GPU alias. A card held by another imperative workload is
    skipped. A declarative holder is chosen so the caller can stop it.
    """
    from gaius.engine.resources.manager import LEFTOVER_GPUS

    chosen: list[int] = []
    for gpu in reversed(LEFTOVER_GPUS):
        if len(chosen) >= replicas:
            break
        if embed_card_decision(int(gpu), occupants) == "wait":
            continue
        chosen.append(int(gpu))
    return tuple(chosen)


def embed_card_decision(gpu: int, occupants: list[Any]) -> str:
    """``free``, ``reclaim``, or ``wait`` for one leftover card.

    A free card is taken. A declarative holder is stopped so the
    interactive embedder can bind the card. An imperative holder stays.
    """
    holders = [
        occ
        for occ in occupants
        if int(getattr(occ, "gpu", -1)) == int(gpu)
        and int(getattr(occ, "memory_mib", 0) or 0) > 100
    ]
    if not holders:
        return "free"
    if any(
        holder_disposition(str(getattr(occ, "command", "")), str(getattr(occ, "workload", "")))
        == "imperative"
        for occ in holders
    ):
        return "wait"
    return "reclaim"


DECISION_ALIASES = ("d3-flash-0", "d3-flash-1")


@dataclass(frozen=True)
class ActiveWorkload:
    """One Airflow run that is in force, joined to its catalogue entry.

    ``claims`` are the run's queue tokens (leaf, count), not card indexes.
    ``postures`` are the run's postures. A catalogue entry that has no
    running activity is not in this profile, even when the entry itself
    names postures.
    """

    workload_id: str
    kind: str
    peer: str
    dag_id: str
    run_id: str
    runner: str
    source: str
    claims: tuple[tuple[str, int], ...]
    postures: tuple[tuple[str, str], ...]
    activity_id: str


def _claim_leaves(activity: dict[str, Any]) -> set[str]:
    leaves: set[str] = set()
    for claim in activity.get("claims") or []:
        if isinstance(claim, dict):
            leaves.add(str(claim.get("leaf") or ""))
    return leaves


def _catalogue_row(activity: dict[str, Any], catalogue: list[dict[str, Any]] | tuple) -> dict[str, Any] | None:
    dag = str(activity.get("dag_id") or "")
    kind = str(activity.get("kind") or "")
    peer = str(activity.get("peer") or "")
    for row in catalogue:
        if dag and str(row.get("dag_id") or "") == dag:
            return row
        if str(row.get("kind") or "") == kind and str(row.get("peer") or "") == peer:
            return row
    return None


def _workload_record(record: Any) -> dict[str, Any]:
    """One Scheduler/ListWorkloads row, flat."""
    hint = record.workload
    return {
        "id": str(hint.id),
        "kind": str(hint.kind),
        "peer": str(record.peer),
        "dag_id": str(record.dag_id),
        "runner": str(hint.runner),
        "source": str(hint.source),
        "state": str(record.state),
        "enabled": bool(hint.enabled),
        "claims": [{"leaf": str(c.leaf), "gpu": int(c.gpu)} for c in hint.claims],
        "postures": {str(k): str(v) for k, v in hint.postures.items()},
    }


def active_profile(
    activities: dict[str, dict[str, Any]],
    catalogue: list[dict[str, Any]] | tuple = (),
) -> tuple[ActiveWorkload, ...]:
    """RUNNING activities joined to Scheduler/ListWorkloads.

    The catalogue is what peers submitted. A row there is not an active
    workload. Only a run Signals still reports as running is.
    """
    out: list[ActiveWorkload] = []
    for aid, activity in activities.items():
        if activity.get("state") != "running":
            continue
        row = _catalogue_row(activity, catalogue) or {}
        claims = tuple(
            (str(c.get("leaf") or ""), int(c.get("gpu") or 0))
            for c in (activity.get("claims") or [])
            if isinstance(c, dict)
        )
        postures = tuple(sorted((str(k), str(v)) for k, v in (activity.get("postures") or {}).items()))
        out.append(
            ActiveWorkload(
                workload_id=str(row.get("id") or ""),
                kind=str(activity.get("kind") or row.get("kind") or ""),
                peer=str(activity.get("peer") or row.get("peer") or ""),
                dag_id=str(activity.get("dag_id") or row.get("dag_id") or ""),
                run_id=str(activity.get("run_id") or ""),
                runner=str(row.get("runner") or ""),
                source=str(row.get("source") or ""),
                claims=claims,
                postures=postures,
                activity_id=str(aid),
            )
        )
    return tuple(out)


def deployment_required(
    view: dict[str, dict[str, Any]],
    catalogue: list[dict[str, Any]] | tuple = (),
) -> frozenset[str]:
    """Models a running workload still requires. Catalogue rows do not count."""
    need: set[str] = set()
    for workload in active_profile(view, catalogue):
        leaves = {leaf for leaf, _tokens in workload.claims}
        postures = dict(workload.postures)
        if workload.kind == "interactive_session" or AGENT_RTC_LEAF in leaves:
            need.add("moshi")
        if workload.kind in DECISIONS_KINDS or postures.get("gaius.endpoint.decisions") == POSTURE_DEPLOY:
            need.add("decisions")
    return frozenset(need)


def embed_order_ready(order: ModelOrder, endpoints: dict[str, Any]) -> bool:
    """True when the engine has as many healthy embed replicas as the order asked for."""
    if order.start != "embed":
        return True
    healthy = 0
    for alias, ep in endpoints.items():
        if not str(alias).startswith("embed-"):
            continue
        if str((ep or {}).get("status") or "").lower() in _EMBED_READY:
            healthy += 1
    return healthy >= max(1, int(order.replicas or 1))


# Cards left beside thinking on 0–3. Used only when the activity does not
# name devices. One embed process per card.
LEFTOVER_EMBED_GPUS = (5, 4)


def assigned_gpus(raw: str) -> tuple[int, ...] | None:
    """Device ids from an activity posture. Empty is unset. Bad text is refused."""
    text = (raw or "").strip()
    if not text:
        return ()
    out: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part.isdigit():
            return None
        out.append(int(part))
    return tuple(out)


def model_orders(view: dict[str, dict[str, Any]], project: str = PROJECT) -> list[ModelOrder]:
    """RUNNING activities that deploy a model.

    ``gaius.endpoint.thinking=yield`` plus ``gaius.endpoint.vision=deploy``
    is the AgentRTC vision swap. NVFP4 is ignored. Tensor parallel is 2 or 4.

    ``gaius.endpoint.embed=deploy`` is read from a RUNNING activity, not from
    a catalogue row. The activity names the model and ``gaius.embed.replicas``.
    It does not name devices. This engine assigns one leftover card per
    replica, skipping a card an imperative session already holds.
    ``gaius.endpoint.thinking=deploy`` starts thinking through the standing
    pin (GPUs 0–3). Device lists on the activity are ignored.
    """
    prefix = f"{project}."
    endpoint = prefix + "endpoint."
    out: list[ModelOrder] = []
    for aid, activity in view.items():
        if activity.get("state") != "running":
            continue
        postures = {str(k): str(v) for k, v in (activity.get("postures") or {}).items()}
        yields = tuple(
            key[len(endpoint):]
            for key, val in postures.items()
            if key.startswith(endpoint) and val == POSTURE_YIELD and key[len(endpoint):]
        )
        deploys = [
            key[len(endpoint):]
            for key, val in postures.items()
            if key.startswith(endpoint) and val == POSTURE_DEPLOY and key[len(endpoint):]
        ]
        if not deploys:
            continue
        if "embed" in deploys:
            replica_text = postures.get(f"{prefix}embed.replicas", "").strip()
            if replica_text:
                try:
                    replicas = int(replica_text)
                except ValueError:
                    logger.warning(
                        "coordination: activity %s embed.replicas is not an integer",
                        aid,
                    )
                    continue
            else:
                replicas = 1
            if replicas < 1:
                continue
            model = postures.get(f"{prefix}embed.model", "").strip()
            if not model:
                logger.warning(
                    "coordination: activity %s embed deploy names no gaius.embed.model",
                    aid,
                )
                continue
            out.append(
                ModelOrder(
                    activity_id=str(aid),
                    stop=tuple(alias for alias in yields if alias != "thinking"),
                    start="embed",
                    model=model,
                    precision="",
                    tensor_parallel=1,
                    replicas=replicas,
                    gpus=(),
                    start_thinking="thinking" in deploys,
                )
            )
            continue
        precision = postures.get(f"{prefix}vision.precision", "bf16").strip().lower()
        if precision in {"nvfp4", "fp4"}:
            logger.warning("coordination: refusing NVFP4 vision deploy on activity %s", aid)
            continue
        try:
            tp = int(postures.get(f"{prefix}vision.tensor_parallel", "4"))
        except ValueError:
            tp = 4
        if tp not in (2, 4):
            tp = 4
        out.append(
            ModelOrder(
                activity_id=str(aid),
                stop=yields,
                start=deploys[0],
                model=postures.get(f"{prefix}vision.model", ""),
                precision=precision,
                tensor_parallel=tp,
            )
        )
    return out


def hold_aliases(view: dict[str, dict[str, Any]], project: str = PROJECT) -> dict[str, str]:
    """alias → activity_id for every RUNNING activity holding one of OUR endpoints."""
    prefix = f"{project}.endpoint."
    out: dict[str, str] = {}
    for aid, a in view.items():
        if a.get("state") != "running":
            continue
        for key, val in (a.get("postures") or {}).items():
            if key.startswith(prefix) and str(val) == POSTURE_HOLD_UPTIME:
                alias = key[len(prefix):]
                if alias:
                    out.setdefault(alias, aid)
    return out


def precluded(view: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """leaf FQN → the RUNNING activity precluding it (first wins)."""
    out: dict[str, dict[str, Any]] = {}
    for a in view.values():
        if a.get("state") != "running":
            continue
        for leaf in a.get("precludes") or []:
            out.setdefault(str(leaf), a)
    return out


@dataclass
class CoordinationView:
    """The engine's replaceable picture of every activity Signals showed it.

    Pure: ``replace``/``sweep`` return the transitions they imply; the watcher
    turns those into bus events and cessions. Testable without gRPC.
    """

    project: str = PROJECT
    activities: dict[str, dict[str, Any]] = field(default_factory=dict)
    observed_ns: int = 0

    def replace(self, incoming: list[dict[str, Any]], at_ns: int) -> list[tuple[dict[str, Any], str]]:
        """Adopt a full snapshot; return [(activity, transition)] for what changed."""
        out: list[tuple[dict[str, Any], str]] = []
        new: dict[str, dict[str, Any]] = {}
        for a in incoming:
            aid = str(a.get("activity_id") or "")
            if not aid:
                continue
            a = dict(a)
            # Horizon safety: in-force past its horizon is expired, whatever Signals says.
            if a.get("state") in IN_FORCE and 0 < int(a.get("horizon_ns") or 0) <= at_ns:
                a["state"] = "expired"
                a["ended_ns"] = a.get("ended_ns") or at_ns
            new[aid] = a

        for aid, a in new.items():
            old = self.activities.get(aid)
            st = a.get("state")
            if old is None:
                if st == "running":
                    out.append((a, "started"))
                elif st in TERMINAL:
                    out.append((a, st))
                else:
                    out.append((a, "observed"))
                continue
            if a.get("run_id") != old.get("run_id") and st in IN_FORCE:
                out.append((a, "renewed"))
            elif old.get("state") != st:
                if st == "running":
                    out.append((a, "started"))
                elif st in TERMINAL:
                    out.append((a, st))
                else:
                    out.append((a, "observed"))
        for aid, old in self.activities.items():
            if aid not in new and old.get("state") in IN_FORCE:
                # Signals stopped showing an in-force activity: it ended. Before
                # its horizon that is a release; at/after it an expiry. The
                # transition vocabulary is shared with Hermes's engine:
                # declared | observed | started | renewed | released | expired | failed.
                gone = dict(old)
                horizon = int(gone.get("horizon_ns") or 0)
                gone["state"] = "expired" if 0 < horizon <= at_ns else "released"
                gone["ended_ns"] = at_ns
                out.append((gone, gone["state"]))
        # Keep terminal activities Signals still shows (its trailing window);
        # drop the ones it stopped showing.
        self.activities = new
        self.observed_ns = at_ns
        return out

    def sweep(self, at_ns: int) -> list[tuple[dict[str, Any], str]]:
        """Expire in-force activities past their horizon without new data (Signals dark)."""
        out: list[tuple[dict[str, Any], str]] = []
        for a in self.activities.values():
            if a.get("state") in IN_FORCE and 0 < int(a.get("horizon_ns") or 0) <= at_ns:
                a["state"] = "expired"
                a["ended_ns"] = a.get("ended_ns") or at_ns
                out.append((a, "expired"))
        return out

    def holds(self) -> dict[str, str]:
        return hold_aliases(self.activities, self.project)

    def precluded(self) -> dict[str, dict[str, Any]]:
        return precluded(self.activities)

    def snapshot(self, include_ended: bool = True) -> list[dict[str, Any]]:
        rows = [dict(a) for a in self.activities.values()]
        if not include_ended:
            rows = [a for a in rows if a.get("state") in IN_FORCE]
        rows.sort(key=lambda a: (a.get("state") not in IN_FORCE, -int(a.get("declared_ns") or 0)))
        return rows


# ── the watcher ──────────────────────────────────────────────────────────────
@dataclass
class CoordinationWatcher:
    """Owns the view, the Signals watch stream, and the cessions it implies."""

    orchestrator: Any
    bus: Any = None
    target: str = field(default_factory=signals_target)
    project: str = PROJECT
    view: CoordinationView = field(default_factory=CoordinationView)
    # Returns the engine's shared asyncpg pool (or None while booting): the
    # workload pass reads/writes scheduled_tasks through it.
    pool_getter: Any = None
    _task: asyncio.Task | None = None
    _stop: asyncio.Event = field(default_factory=asyncio.Event)
    _ceded: dict[str, str] = field(default_factory=dict)  # alias → activity_id we applied
    # activity_id → {task_id, task_type, state, last_heartbeat_ns} for OUR workloads
    _workloads: dict[str, dict[str, Any]] = field(default_factory=dict)
    _released: set[str] = field(default_factory=set)      # we released these (gate said no / done)
    _wl_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    connected: bool = False
    last_event_ns: int = 0
    events: int = 0
    reconnects: int = 0
    last_guru: str = ""
    last_guru_detail: str = ""
    last_guru_ns: int = 0
    missed_ticks: list[str] = field(default_factory=list)
    theta_not_caught_up: bool = False
    _unimplemented_logged: bool = False
    # Live start() turns this on. Tests leave it off so a pass does not call Airflow.
    reconcile_airflow: bool = False
    _tick_refreshed_at: float = 0.0
    # Scheduler/ListWorkloads. A row is the catalogue, not a running workload.
    catalogue: tuple[dict[str, Any], ...] = ()

    # ── lifecycle ────────────────────────────────────────────────────────────
    def start(self) -> asyncio.Task:
        if self._task is None or self._task.done():
            self.reconcile_airflow = True
            self._stop.clear()
            self._task = asyncio.create_task(self.run(), name="coordination-watch")
        return self._task

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    # ── read API (local processes ask THIS engine) ───────────────────────────
    def snapshot(self, include_ended: bool = True) -> list[dict[str, Any]]:
        return self.view.snapshot(include_ended=include_ended)

    def precluded_leaves(self) -> set[str]:
        return set(self.view.precluded().keys())

    def precluding_activity(self, leaf: str) -> dict[str, Any] | None:
        return self.view.precluded().get(str(leaf))

    def is_ceded(self, alias: str) -> bool:
        return alias in self._ceded

    def ceded(self) -> dict[str, str]:
        return dict(self._ceded)

    def status(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "target": self.target,
            "last_event_ms": self.last_event_ns // 1_000_000,
            "observed_ms": self.view.observed_ns // 1_000_000,
            "events": self.events,
            "reconnects": self.reconnects,
            "last_guru": self.last_guru,
            "last_guru_detail": self.last_guru_detail,
            "missed_ticks": list(self.missed_ticks),
            "theta_not_caught_up": bool(self.theta_not_caught_up),
            "persistent_failures": self.persistent_failures(),
            "hub_healthy": bool(self.connected) and not self.last_guru and not self.missed_ticks,
            "activities": len(self.view.activities),
            "ceded": dict(self._ceded),
            "workloads": {aid: dict(w) for aid, w in self._workloads.items()},
        }

    def persistent_failures(self) -> list[str]:
        """Previous ISO week the cognition loop cannot yet read. Not a missing hub tick."""
        if "theta_cycle" in self.missed_ticks or self.theta_not_caught_up:
            return ["theta_cycle"]
        return []

    def _note_guru(self, guru: str, detail: str = "") -> None:
        self.last_guru = guru
        self.last_guru_detail = (detail or "")[:240]
        self.last_guru_ns = now_ns()

    def workload_for(self, activity_id: str) -> dict[str, Any] | None:
        w = self._workloads.get(str(activity_id))
        return dict(w) if w else None

    def workload_label(self, activity_id: str) -> str:
        w = self._workloads.get(str(activity_id))
        if not w:
            return ""
        return f"{w.get('task_type')} #{w.get('task_id')} {w.get('state')}"

    # ── our own workloads (Airflow orders; the row is the memory) ────────────
    def own_running(self) -> list[dict[str, Any]]:
        """Our RUNNING activities whose kind names a workload we know how to start."""
        return [
            a for a in self.view.activities.values()
            if a.get("peer") == self.project
            and a.get("state") == "running"
            and str(a.get("kind") or "") in WORKLOAD_KINDS
            and str(a.get("activity_id") or "") not in self._released
        ]

    async def workload_pass(self, at_ns: int | None = None) -> list[tuple[str, str]]:
        """Start / attach / retry / heartbeat our own in-force workloads.

        Idempotent: the scheduled_tasks row carrying ``payload.activity_id`` is
        the memory, so repeated watch events and engine restarts converge on one
        run. Returns [(activity_id, action)] for what happened this pass.
        """
        pool = self.pool_getter() if callable(self.pool_getter) else None
        if pool is None:
            return []
        at = int(at_ns if at_ns is not None else now_ns())
        await self._flag_missed_airflow(pool, at)
        actions: list[tuple[str, str]] = []
        async with self._wl_lock:
            for a in self.own_running():
                aid = str(a.get("activity_id") or "")
                kind = str(a.get("kind") or "")
                spec = WORKLOAD_KINDS[kind]
                try:
                    action = await self._workload_step(pool, a, aid, kind, spec, at)
                except Exception as e:  # noqa: BLE001 — one activity's failure never stops the pass
                    logger.warning("%s workload step for activity %s (%s): %s", GURU_ENQUEUEFAIL, aid, kind, e)
                    continue
                if action:
                    actions.append((aid, action))
        return actions

    def _workload_payload(self, spec: dict[str, Any], a: dict[str, Any], aid: str, kind: str) -> dict[str, Any]:
        payload = dict(spec.get("payload") or {})
        from gaius.engine.services.theta_cycle import slice_id_from_activity, window_date_from_activity

        sid = slice_id_from_activity(a)
        wd = window_date_from_activity(a)
        if sid:
            payload["slice_id"] = sid
        if wd:
            payload["window_date"] = wd
        payload.update({"activity_id": aid, "activity_kind": kind, "source": WORKLOAD_SOURCE})
        return payload

    async def _workload_step(self, pool: Any, a: dict[str, Any], aid: str, kind: str, spec: dict[str, Any], at: int) -> str:
        task_type = str(spec["task_type"])
        row = await pool.fetchrow(
            "SELECT id, task_type, picked_up_at, completed_at, result, error FROM scheduled_tasks "
            "WHERE payload->>'activity_id' = $1 ORDER BY id DESC LIMIT 1",
            aid,
        )
        if row is None:
            gate = spec.get("gate_sql")
            if gate:
                ok = await pool.fetchval(str(gate))
                if not ok:
                    outcome = f"skipped: {gate} is false"
                    payload = self._workload_payload(spec, a, aid, kind)
                    tid = await pool.fetchval(
                        "INSERT INTO scheduled_tasks (task_type, payload, source, scheduled_for, picked_up_at, completed_at, result) "
                        "VALUES ($1, $2::jsonb, $3, NOW(), NOW(), NOW(), $4::jsonb) RETURNING id",
                        str(spec["task_type"]),
                        json.dumps(payload),
                        WORKLOAD_SOURCE,
                        json.dumps({"status": "skipped", "reason": "gate_false"}),
                    )
                    await self.release_activity(aid, outcome)
                    self._workloads[aid] = {"task_id": int(tid), "task_type": task_type, "state": "skipped", "last_heartbeat_ns": at}
                    logger.info("coordination: workload %s for activity %s skipped (%s)", task_type, aid, gate)
                    self._publish(a, "skipped_workload", [], at)
                    return "skipped"
            # Attach key: same class AND the catalogue payload contained in the
            # row's (the publish slots share one task_type — a predawn activity
            # must never attach to the afternoon row), not yet stamped by
            # another activity.
            contained = dict(spec.get("payload") or {})
            from gaius.engine.services.theta_cycle import slice_id_from_activity, window_date_from_activity

            sid = slice_id_from_activity(a)
            wd = window_date_from_activity(a)
            if sid:
                contained["slice_id"] = sid
            if wd:
                contained["window_date"] = wd
            live = await pool.fetchrow(
                "SELECT id, picked_up_at FROM scheduled_tasks WHERE task_type = $1 AND completed_at IS NULL "
                "AND COALESCE(payload, '{}'::jsonb) @> $2::jsonb AND payload->>'activity_id' IS NULL "
                "ORDER BY id DESC LIMIT 1",
                task_type,
                json.dumps(contained, sort_keys=True),
            )
            state = "queued"
            if live is not None:
                tid = int(live["id"])
                await pool.execute(
                    "UPDATE scheduled_tasks SET payload = COALESCE(payload, '{}'::jsonb) || $2::jsonb, source = $3 WHERE id = $1",
                    tid,
                    json.dumps({"activity_id": aid, "activity_kind": kind}),
                    WORKLOAD_SOURCE,
                )
                action = "attached_workload"
                state = "running" if live["picked_up_at"] is not None else "queued"
                logger.info("coordination: attached workload %s #%d to activity %s (already %s)", task_type, tid, aid, state)
            elif spec.get("coexists_with_pg_cron") and at - int(a.get("declared_ns") or 0) < ATTACH_GRACE_S * 1_000_000_000:
                # Only pg_cron-sourced (enabled=False) classes wait. Enabled
                # Airflow kinds must not — that wait hid STREAMDROP.
                self._workloads.setdefault(aid, {"task_id": 0, "task_type": task_type, "state": "awaiting_pg_cron", "last_heartbeat_ns": 0})
                await self._heartbeat(aid, at)
                return "awaiting_pg_cron"
            else:
                extra: dict[str, Any] = {}
                if sid:
                    extra["slice_id"] = sid
                if wd:
                    extra["window_date"] = wd
                tid = await self._enqueue(pool, spec, aid, kind, extra=extra or None)
                action = "started_workload"
                logger.info("coordination: started workload %s #%d for activity %s", task_type, tid, aid)
            self._workloads[aid] = {"task_id": tid, "task_type": task_type, "state": state, "last_heartbeat_ns": 0}
            self._publish(a, action, [], at)
            await self._heartbeat(aid, at)
            return action

        tid = int(row["id"])
        state = self._row_state(row)
        wl = self._workloads.setdefault(aid, {"task_id": tid, "task_type": task_type, "state": state, "last_heartbeat_ns": 0})
        wl.update({"task_id": tid, "task_type": task_type, "state": state})
        if row["completed_at"] is None:
            await self._heartbeat(aid, at)
            return ""
        if state in RETRY_STATUSES:
            completed_ns = int(row["completed_at"].timestamp() * 1_000_000_000)
            if at - completed_ns >= WORKLOAD_RETRY_S * 1_000_000_000:
                new_tid = await self._enqueue(pool, spec, aid, kind)
                wl.update({"task_id": new_tid, "state": "queued"})
                logger.info(
                    "coordination: re-enqueued workload %s #%d for activity %s after %s #%d",
                    task_type, new_tid, aid, state, tid,
                )
                self._publish(a, "retried_workload", [], at)
                await self._heartbeat(aid, at)
                return "retried_workload"
            await self._heartbeat(aid, at)
            return ""
        # Terminal. The processor's release_for_task releases the rows IT books; a
        # row that went terminal outside it (an operator skip, a watchdog reset that
        # booked the row, a completion whose release hook failed) would otherwise
        # leave the lease to lapse by TTL — 2026-09-07 21:26: three operator-skipped
        # rows left three Airflow runs waiting the full TTL for a heartbeat that
        # never came. Release here, once.
        if aid not in self._released:
            outcome = f"{state}: {task_type} #{tid} (terminal outside the processor)"
            if await self.release_activity(aid, outcome):
                logger.info("coordination: released activity %s (%s)", aid, outcome)
                return "released_workload"
        return ""

    @staticmethod
    def _row_state(row: Any) -> str:
        if row["completed_at"] is None:
            return "running" if row["picked_up_at"] is not None else "queued"
        result = row["result"]
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                result = {}
        status = str((result or {}).get("status") or "") if isinstance(result, dict) else ""
        if status:
            return status
        return "error" if row["error"] else "completed"

    async def _flag_missed_airflow(self, pool: Any, at: int) -> None:
        """Enabled kinds with no recent Airflow *success* are a hub failure.

        pg_cron rows do not count — that is how publish looked healthy while
        WatchActivities was dead. Failed and skipped rows book completed_at
        but did not achieve the intended result; they do not count.
        """
        from datetime import datetime, timezone

        missed: list[str] = []
        seen: set[str] = set()
        now = datetime.now(timezone.utc)
        await self._refresh_ticks(pool)
        for entry in _catalog.enabled_entries():
            tt = entry.task_type
            if tt in seen:
                continue
            seen.add(tt)
            try:
                last_row = await pool.fetchval(LAST_AIRFLOW_TICK_SQL, tt)
            except Exception:  # noqa: BLE001
                last_row = None
            try:
                from gaius.engine.services.airflow_ticks import LAST_NOTED_TICK_SQL, later

                last_noted = await pool.fetchval(LAST_NOTED_TICK_SQL, tt)
                last = later(last_row, last_noted)
            except Exception:  # noqa: BLE001
                last = last_row
            limit_s = {
                "cognition_cycle": 8 * 3600,
                "article_curate": 40 * 3600,
                "agenda_brief": 36 * 3600,
                "prospects_check": 36 * 3600,
                "prospects_update": 36 * 3600,
                "weekly_signals_summary": 10 * 86400,
                "theta_cycle": THETA_TICK_LIMIT_S,
                "publish_cards": 30 * 3600,
                "ambient_synthesis": 60 * 60,   # 3 × */20
                "fmp_roll": 90 * 60,            # 3 × :07/:37
                # 8h cron. One late slot is still inside the 24h ticket;
                # flag before that ticket expires.
                "impala_krb_renew": 18 * 3600,
                # 12h cron. One late slot is still before the root disk fills.
                "disk_reclaim": 20 * 3600,
            }.get(tt, max(int(entry.horizon_s) * 3, 8 * 3600))
            age = None if last is None else (now - last).total_seconds()
            if last is None or (age is not None and age > limit_s):
                missed.append(tt)
        not_caught = False
        # A caught-up previous week is not a backfill we are going to run.
        # The session opening must not announce it. A missing hub row
        # (the Sep 22 success never booked scheduled_tasks) is not that signal.
        # During the Monday admission window the scheduled run is the plan.
        if not theta_still_in_admission(now):
            try:
                from gaius.agents.theta.consolidation import get_previous_week_slice_id

                slice_id = get_previous_week_slice_id(now)
                caught = await pool.fetchval(THETA_CAUGHT_UP_SQL, slice_id)
            except Exception:  # noqa: BLE001
                caught = None
            if not caught:
                not_caught = True
                if "theta_cycle" not in missed:
                    missed.append("theta_cycle")
            elif "theta_cycle" in missed:
                missed.remove("theta_cycle")
        elif "theta_cycle" in missed:
            missed.remove("theta_cycle")
        self.theta_not_caught_up = not_caught
        if missed != self.missed_ticks:
            if missed:
                self._note_guru(GURU_MISSTICK, ",".join(missed))
                logger.warning("%s Airflow kinds with no recent completion: %s", GURU_MISSTICK, ",".join(missed))
            elif self.last_guru == GURU_MISSTICK:
                self.last_guru = ""
                self.last_guru_detail = ""
        self.missed_ticks = missed

    async def _refresh_ticks(self, pool: Any) -> None:
        """Pull Airflow's successful runs into the durable tick table, at most once a minute."""
        if not self.reconcile_airflow:
            return
        import time as _time

        now_m = _time.monotonic()
        if now_m - self._tick_refreshed_at < 60.0:
            return
        self._tick_refreshed_at = now_m
        try:
            from gaius.engine.services.airflow_ticks import reconcile_airflow_ticks

            await reconcile_airflow_ticks(pool)
        except Exception:  # noqa: BLE001 — a dark Airflow must not blank the ticks we have
            logger.warning("airflow tick reconcile failed", exc_info=True)

    async def _enqueue(
        self, pool: Any, spec: dict[str, Any], aid: str, kind: str, extra: dict[str, Any] | None = None
    ) -> int:
        payload = dict(spec.get("payload") or {})
        if extra:
            payload.update(extra)
        payload.update({"activity_id": aid, "activity_kind": kind, "source": WORKLOAD_SOURCE})
        tid = await pool.fetchval(
            "INSERT INTO scheduled_tasks (task_type, payload, source, scheduled_for) "
            "VALUES ($1, $2::jsonb, $3, NOW()) RETURNING id",
            str(spec["task_type"]),
            json.dumps(payload),
            WORKLOAD_SOURCE,
        )
        return int(tid)

    async def _heartbeat(self, aid: str, at: int) -> None:
        wl = self._workloads.get(aid)
        if wl is None:
            return
        if at - int(wl.get("last_heartbeat_ns") or 0) < WORKLOAD_HEARTBEAT_S * 1_000_000_000:
            return
        horizon = at + int(WORKLOAD_HORIZON_S * 1_000_000_000)
        if await self.renew_activity(aid, horizon):
            wl["last_heartbeat_ns"] = at

    # ── Scheduler RPCs the ENGINE (the peer) makes for its own activities ─────
    async def renew_activity(self, activity_id: str, horizon_ns: int) -> bool:
        try:
            resp = await _scheduler_call(self.target, "RenewActivity", peer=self.project, activity_id=activity_id, horizon_ns=int(horizon_ns))
        except Exception as e:  # noqa: BLE001
            logger.warning("%s RenewActivity(%s) on %s: %s — retry next pass (lease TTL bounds it)", GURU_RENEWFAIL, activity_id, self.target, e)
            return False
        if not resp.accepted:
            logger.warning("%s RenewActivity(%s) refused: %s", GURU_RENEWFAIL, activity_id, resp.error)
            return False
        return True

    async def release_activity(self, activity_id: str, outcome: str) -> bool:
        ok = await release_rpc(self.target, activity_id, outcome, peer=self.project)
        if ok:
            self._released.add(activity_id)
            a = self.view.activities.get(activity_id)
            if a is not None:
                self._publish(dict(a, state="released", note=outcome), "released", [], now_ns())
        return ok

    # ── ingest ───────────────────────────────────────────────────────────────
    def ingest(self, incoming: list[dict[str, Any]], at_ns: int | None = None) -> list[tuple[dict[str, Any], str]]:
        """Adopt a snapshot (from the stream or a test), reconcile cessions, publish."""
        at = int(at_ns if at_ns is not None else now_ns())
        transitions = self.view.replace(incoming, at)
        self.last_event_ns = at
        self.events += 1
        self._reconcile(transitions, at)
        return transitions

    def sweep(self, at_ns: int | None = None) -> list[tuple[dict[str, Any], str]]:
        at = int(at_ns if at_ns is not None else now_ns())
        transitions = self.view.sweep(at)
        if transitions:
            self._reconcile(transitions, at)
        return transitions

    def _reconcile(self, transitions: list[tuple[dict[str, Any], str]], at_ns: int) -> None:
        wanted = self.view.holds()
        by_activity: dict[str, list[str]] = {}
        # Restore first: an endpoint whose activity ended (or stopped holding it).
        for alias, aid in list(self._ceded.items()):
            if wanted.get(alias) != aid:
                self._restore(alias, aid)
        for alias, aid in wanted.items():
            by_activity.setdefault(aid, []).append(f"endpoint.{alias}")
            if self._ceded.get(alias) != aid:
                self._cede(alias, self.view.activities[aid])
        for a, transition in transitions:
            self._publish(a, transition, by_activity.get(str(a.get("activity_id") or ""), []), at_ns)
        set_in_force_queues(queues_in_force(self.view.activities))
        self._reconcile_models()
        self._converge_deployment()

    def _reconcile_models(self) -> None:
        """Apply or undo a vision deploy carried on a RUNNING activity."""
        wanted = {order.activity_id: order for order in model_orders(self.view.activities, self.project)}
        applied: dict[str, ModelOrder] = getattr(self, "_model_orders", {})
        for aid, order in list(applied.items()):
            if aid in wanted:
                continue
            fn = getattr(self.orchestrator, "restore_model_order", None)
            if callable(fn):
                fn(order)
            applied.pop(aid, None)
        endpoints: dict[str, Any] = {}
        status_fn = getattr(self.orchestrator, "get_status", None)
        if callable(status_fn):
            endpoints = (status_fn() or {}).get("endpoints") or {}
        for aid, order in wanted.items():
            if applied.get(aid) == order and embed_order_ready(order, endpoints):
                continue
            fn = getattr(self.orchestrator, "apply_model_order", None)
            if not callable(fn):
                continue
            fn(order)
            if order.start != "embed" or embed_order_ready(order, endpoints):
                applied[aid] = order
            else:
                applied.pop(aid, None)
        self._model_orders = applied

    def _converge_deployment(self) -> None:
        """Drive the orchestrator from the active Airflow workload profile."""
        profile = active_profile(self.view.activities, self.catalogue)
        fn = getattr(self.orchestrator, "converge_deployment", None)
        if not callable(fn):
            self._release_surplus()
            return
        try:
            fn(profile)
        except Exception:  # noqa: BLE001 — a converge miss must not kill the watcher
            logger.exception("coordination: converge_deployment failed")

    def _release_surplus(self) -> None:
        """Stop moshi and decisions replicas the resolved deployment omits."""
        fn = getattr(self.orchestrator, "release_surplus", None)
        if not callable(fn):
            return
        try:
            fn(deployment_required(self.view.activities, self.catalogue))
        except Exception:  # noqa: BLE001 — a release miss must not kill the watcher
            logger.exception("coordination: release_surplus failed")

    def _cede(self, alias: str, a: dict[str, Any]) -> None:
        aid = str(a.get("activity_id") or "")
        fn = getattr(self.orchestrator, "cede_endpoint", None)
        try:
            if callable(fn):
                fn(
                    alias,
                    owner=f"{a.get('peer') or '?'}:{a.get('owner') or '?'}",
                    activity_id=aid,
                    horizon_ns=int(a.get("horizon_ns") or 0),
                    kind=str(a.get("kind") or ""),
                )
            self._ceded[alias] = aid
            logger.info(
                "coordination: ceded endpoint %s to %s %s (%s:%s) until %s",
                alias, a.get("kind"), aid, a.get("peer"), a.get("owner"),
                _iso(int(a.get("horizon_ns") or 0)),
            )
        except Exception:  # noqa: BLE001 — a cession failure must not kill the watcher
            logger.exception("coordination: cede_endpoint(%s) failed", alias)

    def _restore(self, alias: str, aid: str) -> None:
        fn = getattr(self.orchestrator, "restore_endpoint", None)
        try:
            if callable(fn):
                fn(alias, activity_id=aid)
            self._ceded.pop(alias, None)
            logger.info("coordination: restored endpoint %s (activity %s ended)", alias, aid)
        except Exception:  # noqa: BLE001
            logger.exception("coordination: restore_endpoint(%s) failed", alias)

    def _publish(self, a: dict[str, Any], transition: str, ceded: list[str], at_ns: int) -> None:
        bus = self.bus
        if bus is None:
            return
        try:
            # `kind` is the bus's own positional (the event kind); the activity's
            # kind travels as `activity_kind` and the servicer maps it back to
            # ActivityEvent.kind — the same payload shape Hermes's engine emits.
            bus.publish(
                KIND_ACTIVITY,
                at_unix_ms=at_ns // 1_000_000,
                activity_id=str(a.get("activity_id") or ""),
                activity_kind=str(a.get("kind") or ""),
                peer=str(a.get("peer") or ""),
                owner=str(a.get("owner") or ""),
                dag_id=str(a.get("dag_id") or ""),
                run_id=str(a.get("run_id") or ""),
                state=str(a.get("state") or ""),
                declared_ns=int(a.get("declared_ns") or 0),
                horizon_ns=int(a.get("horizon_ns") or 0),
                ended_ns=int(a.get("ended_ns") or 0),
                precludes=[str(p) for p in (a.get("precludes") or [])],
                postures={str(k): str(v) for k, v in (a.get("postures") or {}).items()},
                reason=str(a.get("reason") or ""),
                transition=transition,
                ceded=list(ceded),
            )
        except Exception:  # noqa: BLE001 — bookkeeping never disturbs the watcher
            logger.debug("coordination: bus publish skipped", exc_info=True)

    # ── the stream ───────────────────────────────────────────────────────────
    async def run(self) -> None:
        import grpc
        from grpc import aio

        backoff = BACKOFF_MIN_S
        while not self._stop.is_set():
            try:
                await self._watch_once()
                backoff = BACKOFF_MIN_S
            except asyncio.CancelledError:
                raise
            except aio.AioRpcError as e:
                self.connected = False
                if e.code() == grpc.StatusCode.UNIMPLEMENTED:
                    if not self._unimplemented_logged:
                        logger.warning(
                            "%s Signals at %s has no Scheduler/WatchActivities (protocol older than "
                            "2026-09-06); coordination view stays empty — retrying every %.0fs",
                            GURU_NOACTIVITIES, self.target, UNIMPLEMENTED_RETRY_S,
                        )
                        self._unimplemented_logged = True
                    await self._sleep(UNIMPLEMENTED_RETRY_S)
                    continue
                self._note_guru(
                    GURU_STREAMDROP,
                    f"{e.code().name} {(e.details() or '')[:160]}",
                )
                logger.warning(
                    "%s WatchActivities on %s: %s %s — redial in %.0fs",
                    GURU_STREAMDROP, self.target, e.code().name, (e.details() or "")[:160], backoff,
                )
            except _Silent:
                self.connected = False
                self._note_guru(GURU_SILENT, f"silent {SILENCE_S:.0f}s")
                logger.warning(
                    "%s no activity event from %s for %.0fs (Signals heartbeats every 60 s) — redial",
                    GURU_SILENT, self.target, SILENCE_S,
                )
            except Exception as e:  # noqa: BLE001
                self.connected = False
                self._note_guru(GURU_STREAMDROP, str(e)[:160])
                logger.warning("%s WatchActivities on %s: %s — redial in %.0fs", GURU_STREAMDROP, self.target, e, backoff)
            self.sweep()
            self.reconnects += 1
            await self._sleep(backoff)
            backoff = min(BACKOFF_MAX_S, backoff * 2)

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def refresh_catalogue(self) -> None:
        """Scheduler/ListWorkloads. Failure keeps the previous catalogue."""
        from grpc import aio

        from gaius.engine.generated.zndx.scheduler.v1 import scheduler_pb2 as spb
        from gaius.engine.generated.zndx.scheduler.v1 import scheduler_pb2_grpc as spb_grpc

        try:
            async with aio.insecure_channel(self.target) as channel:
                resp = await spb_grpc.SchedulerStub(channel).ListWorkloads(
                    spb.ListWorkloadsRequest(), timeout=5
                )
        except Exception as exc:  # noqa: BLE001 — the activity snapshot still stands
            logger.warning("coordination: ListWorkloads failed: %s", exc)
            return
        self.catalogue = tuple(_workload_record(record) for record in resp.records)

    async def _watch_once(self) -> None:
        from grpc import aio

        from gaius.engine.generated.zndx.scheduler.v1 import scheduler_pb2 as spb
        from gaius.engine.generated.zndx.scheduler.v1 import scheduler_pb2_grpc as spb_grpc

        async with aio.insecure_channel(self.target) as channel:
            stub = spb_grpc.SchedulerStub(channel)
            call = stub.WatchActivities(spb.WatchActivitiesRequest(peer=self.project))
            # One outstanding read at a time. asyncio.wait(timeout=) does NOT
            # cancel the pending read (cancelling a grpc.aio read cancels the
            # RPC), so a quiet 30 s is a sweep + silence check, not a redial.
            reader: asyncio.Task | None = None
            quiet_s = 0.0
            try:
                while not self._stop.is_set():
                    if reader is None:
                        reader = asyncio.ensure_future(call.read())
                    done, _ = await asyncio.wait({reader}, timeout=READ_TIMEOUT_S)
                    if not done:
                        quiet_s += READ_TIMEOUT_S
                        self.sweep()
                        await self._workload_pass_safely()
                        if quiet_s >= SILENCE_S:
                            raise _Silent()
                        continue
                    msg = reader.result()  # raises AioRpcError on a failed stream
                    reader = None
                    quiet_s = 0.0
                    if msg is aio.EOF:
                        raise _StreamClosed("stream closed by Signals")
                    if not self.connected:
                        self.connected = True
                        self._unimplemented_logged = False
                        if self.last_guru in (GURU_STREAMDROP, GURU_SILENT, GURU_NOACTIVITIES):
                            self.last_guru = ""
                            self.last_guru_detail = ""
                        logger.info("coordination: watching activities on %s", self.target)
                    at = int(msg.observed_ns) if int(msg.observed_ns) > 0 else now_ns()
                    # The local clock decides horizons; Signals' observed_ns
                    # timestamps the view.
                    await self.refresh_catalogue()
                    self.ingest([activity_to_dict(a) for a in msg.activities], now_ns())
                    self.view.observed_ns = at
                    await self._workload_pass_safely()
            finally:
                if reader is not None and not reader.done():
                    reader.cancel()
                try:
                    call.cancel()
                except Exception:  # noqa: BLE001
                    pass


    async def _workload_pass_safely(self) -> None:
        try:
            await self.workload_pass()
        except Exception:  # noqa: BLE001 — the workload pass never kills the watch stream
            logger.exception("coordination: workload pass failed")


class _Silent(Exception):
    pass


class _StreamClosed(Exception):
    pass


def _iso(ns: int) -> str:
    if not ns:
        return "-"
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ns / 1e9))


# ── Scheduler RPC helpers (grpc.aio; the engine is the peer) ─────────────────
async def _scheduler_call(target: str, method: str, **fields: Any) -> Any:
    from grpc import aio

    from gaius.engine.generated.zndx.scheduler.v1 import scheduler_pb2 as spb
    from gaius.engine.generated.zndx.scheduler.v1 import scheduler_pb2_grpc as spb_grpc

    req_cls = getattr(spb, f"{method}Request")
    async with aio.insecure_channel(target) as channel:
        stub = spb_grpc.SchedulerStub(channel)
        return await getattr(stub, method)(req_cls(**fields), timeout=RPC_TIMEOUT_S)


def decisions_handover_declaration() -> dict[str, Any]:
    """The activity Gaius declares when a workload asks for ``decisions``.

    Signals stores the activity and asserts its claims. The claims are a
    heavy floor of 4 tokens and a light floor of 2 tokens, plus
    ``federation.gpu=yield`` for every other project. They are not a device
    map. This engine reads the running activity and places its own replicas.
    """
    return {
        "kind": DECISIONS_KIND,
        "claims": [dict(c) for c in DECISIONS_CLAIMS],
        "precludes": list(DECISIONS_PRECLUDES),
        "postures": {POSTURE_FEDERATION_GPU: POSTURE_YIELD},
        "reason": (
            "decisions capability: heavy floor 4 tokens, light floor 2 tokens; "
            "this engine places its own replicas while the activity is running"
        ),
    }


def gpu_memory_mib() -> dict[int, int]:
    """Used MiB per GPU index from nvidia-smi. Fail-fast if the query fails."""
    import subprocess

    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(
            f"{GURU_NOHANDOVER} nvidia-smi failed while waiting for GPU handover: {e}"
        ) from e
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:200]
        raise RuntimeError(
            f"{GURU_NOHANDOVER} nvidia-smi exited {result.returncode}: {detail}"
        )
    out: dict[int, int] = {}
    for line in result.stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 2:
            continue
        try:
            out[int(parts[0])] = int(float(parts[1]))
        except ValueError:
            continue
    if not out:
        raise RuntimeError(f"{GURU_NOHANDOVER} nvidia-smi returned no GPU rows")
    return out


async def declare_decisions_handover(owner: str) -> str:
    """Ask Signals to tell every other project to hand over its GPUs.

    Returns the activity id. The caller heartbeats and releases it.
    """
    from grpc import aio

    from gaius.engine.generated.zndx.scheduler.v1 import scheduler_pb2 as spb
    from gaius.engine.generated.zndx.scheduler.v1 import scheduler_pb2_grpc as spb_grpc
    from gaius.engine.queue_share import mint_uuid7

    decl = decisions_handover_declaration()
    req = spb.DeclareActivityRequest(
        peer=PROJECT,
        request_id=mint_uuid7(),
        kind=decl["kind"],
        owner=owner,
        horizon_ns=now_ns() + int(HANDOVER_HORIZON_S * 1_000_000_000),
        precludes=decl["precludes"],
        reason=decl["reason"],
    )
    for claim in decl["claims"]:
        req.claims.add(leaf=claim["leaf"], gpu=int(claim["gpu"]))
    for key, val in decl["postures"].items():
        req.postures[key] = val
    target = signals_target()
    try:
        async with aio.insecure_channel(target) as channel:
            stub = spb_grpc.SchedulerStub(channel)
            resp = await stub.DeclareActivity(req, timeout=RPC_TIMEOUT_S)
    except Exception as e:
        raise RuntimeError(
            f"{GURU_NOHANDOVER} DeclareActivity for decisions failed at {target}: {e}\n"
            "  Signals publishes the handover. Peers do not get a direct Yield.\n"
            "  Try: /activities"
        ) from e
    activity_id = str(resp.activity.activity_id or "") if resp.accepted else ""
    if not activity_id:
        raise RuntimeError(
            f"{GURU_NOHANDOVER} Signals refused the decisions handover: "
            f"{resp.error or 'no activity id'}\n"
            "  Try: /activities"
        )
    logger.info("coordination: decisions handover %s owner=%s", activity_id, owner)
    return activity_id


async def decisions_activity_state(activity_id: str) -> str:
    """Lowercase state of one activity, or ``""`` when Signals no longer lists it."""
    resp = await _scheduler_call(
        signals_target(),
        "ListActivities",
        peer=PROJECT,
        kind=DECISIONS_KIND,
        # In-force only. active_only=False walks every historical lease and
        # blows the 15s RPC deadline, so the handover never observes RUNNING.
        active_only=True,
        limit=20,
    )
    for activity in resp.activities:
        if str(activity.activity_id) == activity_id:
            return STATE_NAMES.get(int(activity.state), "unspecified")
    return ""


async def renew_decisions_handover(activity_id: str) -> None:
    horizon_ns = now_ns() + int(HANDOVER_HORIZON_S * 1_000_000_000)
    resp = await _scheduler_call(
        signals_target(),
        "RenewActivity",
        peer=PROJECT,
        activity_id=activity_id,
        horizon_ns=horizon_ns,
    )
    if not resp.accepted:
        raise RuntimeError(resp.error or "renew refused")


async def wait_for_gpu_handover(activity_id: str, held: set[int]) -> None:
    """Block until the activity is RUNNING and ``held`` GPUs are actually free.

    ``held`` is the foreign lease set captured before the declare. Peers
    yield only once the activity is RUNNING. A lease file disappearing is
    not enough: the card has to drop its used memory too.
    """
    from gaius.engine.resources.gpu_leases import live_foreign_leased_gpu_ids

    deadline = time.monotonic() + HANDOVER_WAIT_S
    last = "declared"
    while time.monotonic() < deadline:
        try:
            state = await decisions_activity_state(activity_id)
        except Exception as e:  # noqa: BLE001 — keep waiting until the deadline
            last = f"list failed: {e}"
            state = ""
        foreign = live_foreign_leased_gpu_ids()
        if state == "running" and not foreign:
            try:
                mem = gpu_memory_mib()
            except RuntimeError:
                raise
            busy = {gpu: mem.get(gpu, 0) for gpu in held if mem.get(gpu, 0) > HANDOVER_MEM_MIB}
            if not busy and not live_foreign_leased_gpu_ids():
                logger.info(
                    "coordination: decisions handover %s in force; GPUs %s free",
                    activity_id,
                    sorted(held) or "none",
                )
                return
            last = f"memory still held {busy}"
        else:
            last = f"state={state or 'absent'} foreign={sorted(foreign)}"
        await asyncio.sleep(2)
    raise RuntimeError(
        f"{GURU_NOHANDOVER} federated projects did not hand over GPUs "
        f"for decisions activity {activity_id} within {int(HANDOVER_WAIT_S)}s ({last}).\n"
        "  The activity tells peers federation.gpu=yield. They stop their own GPU processes.\n"
        "  Gaius does not place dual-d3-flash on a foreign lease.\n"
        "  Try: /activities"
    )


async def release_rpc(target: str, activity_id: str, outcome: str, *, peer: str = PROJECT) -> bool:
    """ReleaseActivity at Signals. Never raises: a failed release is logged with
    its guru and the lease TTL (no more heartbeats) expires the activity."""
    try:
        resp = await _scheduler_call(target, "ReleaseActivity", peer=peer, activity_id=activity_id, outcome=str(outcome)[:200])
    except Exception as e:  # noqa: BLE001
        logger.warning("%s ReleaseActivity(%s) on %s: %s — the lease TTL will expire it", GURU_RELEASEFAIL, activity_id, target, e)
        return False
    if not resp.accepted:
        logger.warning("%s ReleaseActivity(%s) refused: %s", GURU_RELEASEFAIL, activity_id, resp.error)
        return False
    logger.info("coordination: released activity %s (%s)", activity_id, outcome)
    return True


async def release_for_task(payload: Any, status: str, task_type: str, task_id: int) -> bool:
    """Called by the task processor when a row books a TERMINAL outcome.

    A row carrying ``payload.activity_id`` belongs to an Airflow-ordered
    workload: releasing the activity completes the Airflow ``hold`` sensor and
    Signals retracts the workload's queue configuration. Deferred / yielded
    outcomes are not terminal here (the watcher retries while in force).
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    aid = str((payload or {}).get("activity_id") or "") if isinstance(payload, dict) else ""
    if not aid or str(status) not in RELEASE_STATUSES:
        return False
    outcome = f"{status}: {task_type} #{task_id}"
    co = get_coordination()
    if str(status) in {"completed", "ok", "success"} and co is not None and callable(co.pool_getter):
        pool = co.pool_getter()
        if pool is not None:
            try:
                from gaius.engine.services.airflow_ticks import note_airflow_tick

                await note_airflow_tick(pool, task_type, outcome=outcome)
            except Exception:  # noqa: BLE001
                logger.debug("airflow tick note failed for %s", task_type, exc_info=True)
    if co is not None:
        ok = await co.release_activity(aid, outcome)
        wl = co._workloads.get(aid)
        if wl is not None:
            wl["state"] = str(status)
        return ok
    return await release_rpc(signals_target(), aid, outcome)


def schedule_hints() -> list[Any]:
    """ServerQuery kind=SCHEDULES: the whole WORKLOAD CATALOGUE — every scheduled
    class with its cadence, ordering (`after`), claims (its YK queue config),
    horizon and runner; `source=airflow` for the classes whose schedule lives
    in the Signals Airflow, `pg_cron` for the rest (catalogued, paused there)."""
    return _catalog.schedule_hints()


# ── singleton ────────────────────────────────────────────────────────────────
_COORD: CoordinationWatcher | None = None


def init_coordination(
    orchestrator: Any, bus: Any = None, target: str | None = None, pool_getter: Any = None
) -> CoordinationWatcher:
    global _COORD
    if _COORD is None:
        _COORD = CoordinationWatcher(
            orchestrator=orchestrator, bus=bus, target=target or signals_target(), pool_getter=pool_getter
        )
    elif pool_getter is not None and _COORD.pool_getter is None:
        _COORD.pool_getter = pool_getter
    return _COORD


def coordination_endpoint_detail(st: dict[str, Any] | None) -> str:
    """Guru and missed kinds for Engine/Status Endpoint.detail.

    One shape for every workload: ``miss:<kind>,…``. A Theta week that is
    actually behind is ``theta_cycle`` in that list, not its own token.
    Surface.url stays the Watch target.
    """
    st = st or {}
    bits: list[str] = []
    guru = str(st.get("last_guru") or "").strip()
    if guru:
        bits.append(guru)
    missed = [str(x) for x in (st.get("missed_ticks") or []) if x]
    if missed:
        bits.append("miss:" + ",".join(missed))
    return " ".join(bits)


def get_coordination() -> CoordinationWatcher | None:
    return _COORD


def reset_coordination_for_tests() -> None:
    global _COORD
    _COORD = None
