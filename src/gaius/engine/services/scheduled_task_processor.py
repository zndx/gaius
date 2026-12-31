"""Scheduled Task Processor - LISTEN/NOTIFY driven task execution.

Processes tasks from the `scheduled_tasks` table when notified by pg_cron.
Uses PostgreSQL LISTEN/NOTIFY for real-time processing while engine is running.

Design:
- LISTEN on 'scheduled_task_ready' channel for immediate pickup
- Task handlers registered by task_type
- Cognition pipeline types (feed_check, triage, cognition_cycle, …)
  are bound from CognitionService so LISTEN executes them. Types with
  no STP handler stay pending for their owner — never completed as
  #STP.00000003.NOHANDLER (that poison starved fetch → tape).
- Marks owned tasks complete with result/error
- Prospects check/update catch up on engine start after 07:00 UTC
  so a recycle cannot skip the daily Data Product clock, and does
  not steal Airflow's 07:00 tick. The check records symbols. Airflow
  starts the update when that run ends; Signals asserts the extract
  claim. This processor does not insert the update row, and an
  Airflow-ordered Metaflow child does not apply its own sentinel.
- Due pickup is non-blocking (create_task). A LuxCore enrich must
  not stall LISTEN / board_reindex. publish_cards is a singleton.

Guru Meditation Codes:
- #STP.00000001.CONNFAIL: LISTEN connection failed
- #STP.00000002.TASKFAIL: Task execution failed
- #STP.00000003.NOHANDLER: Claimed a type with no handler (released, not completed)
- #STP.00000004.PICKUPFAIL: Failed to pick up task
"""

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Protocol

import asyncpg

from .base_daemon import BaseDaemon, DaemonCriticality, DaemonHealth

# Metaflow step start in a spawned child's output, e.g.
# "2026-09-04 03:35:10.809 [2507/analyze_filings/9941 (pid 2432531)] Task is starting."
_STEP_START_RE = re.compile(r"\[\d+/([A-Za-z_][A-Za-z0-9_]*)/\d+ \(pid \d+\)\] Task is starting")

logger = logging.getLogger(__name__)

# Progress heartbeat cadence for spawned flows (2026-09-04): stamp
# scheduled_tasks.heartbeat_at at most once per interval from the child's
# output lines. Metaflow prints a status line at least every 5 min while a
# step runs, so a live flow is never silent longer than that; the
# task-watchdog (migration 20260904000002) resets on 45 min of SILENCE since
# the last heartbeat, never on age since pick-up.
HEARTBEAT_INTERVAL_S = 60.0


def _dedupe_symbols(*groups: Any) -> list[str]:
    """Stable union of symbol groups. A bare string is one symbol."""
    out: list[str] = []
    for group in groups:
        if group is None:
            continue
        if isinstance(group, str):
            items: list[Any] = [group]
        elif isinstance(group, dict):
            items = list(group.keys())
        else:
            items = list(group)
        for item in items:
            text = str(item).strip()
            if text and text not in out:
                out.append(text)
    return out


def _ms(ts: Any) -> int:
    try:
        return int(ts.timestamp() * 1000) if ts is not None else 0
    except Exception:  # noqa: BLE001
        return 0


def _prospects_stances() -> list[dict[str, Any]]:
    """Standing calls from current/prospects/*/synthesis.md. Fail-open."""
    try:
        from pathlib import Path

        from gaius.flows.prospects.flow import load_watchlist
        from gaius.flows.prospects.update_flow import load_synthesis_from_kb

        kb = Path(os.environ.get("GAIUS_KB_ROOT", "build/dev"))
        out: list[dict[str, Any]] = []
        for entry in load_watchlist():
            sym = str(entry.get("symbol") or "").upper()
            if not sym:
                continue
            syn = load_synthesis_from_kb(kb, sym)
            out.append(
                {
                    "symbol": sym,
                    "recommendation": getattr(syn, "recommendation", "") if syn else "",
                    "conviction": getattr(syn, "conviction_score", None) if syn else None,
                }
            )
        return out
    except Exception:  # noqa: BLE001
        logger.debug("prospects stances unreadable", exc_info=True)
        return []


def prospects_catchup_should_enqueue(due: bool, *, hour: int) -> bool:
    """Airflow owns 07:00 UTC; catch-up only after that hour."""
    return bool(due) and int(hour) >= 7


async def _coord_release(done_row: Any, task: Any, status: str, task_id: int) -> None:
    """Release the coordination Activity an Airflow-ordered row belongs to.

    Fail-open: coordination bookkeeping never fails a task; a missed release
    is logged there and the Signals lease TTL expires the activity.
    """
    try:
        payload: Any = None
        if done_row is not None:
            try:
                payload = done_row["payload"]
            except (KeyError, TypeError):
                payload = None
        if payload is None:
            payload = getattr(task, "payload", None)
        from .coordination import release_for_task

        await release_for_task(payload, status, str(getattr(task, "task_type", "")), int(task_id))
    except Exception:  # noqa: BLE001
        logger.debug("coordination release skipped for task %s", task_id, exc_info=True)


def _sv_publish_task(row: Any, state: str, **extra: Any) -> None:
    """Emit a TaskLifecycle event to the supervision bus (the resident Nautilus's
    view of this queue). Fail-open bookkeeping — never disturbs the task.

    ``row`` is a scheduled_tasks record (or a dict with the same keys); the
    payload carries the row's own timestamps (SOURCE time), so replayed and live
    events sort identically on the supervisor's side.
    """
    try:
        from gaius.engine.services.supervision_bus import KIND_TASK, get_bus

        bus = get_bus()
        if bus is None:
            return
        g = row.get if hasattr(row, "get") else (lambda k, d=None: getattr(row, k, d))
        result = g("result") or {}
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except Exception:  # noqa: BLE001
                result = {}
        at_key = {"CLAIMED": "picked_up_at", "HEARTBEAT": "heartbeat_at"}.get(state, "completed_at")
        at_ms = _ms(g(at_key)) or None
        bus.publish(
            KIND_TASK,
            at_unix_ms=at_ms,
            task_id=int(g("id") or 0),
            task_type=str(g("task_type") or ""),
            state=state,
            reason=str(extra.pop("reason", "") or (result.get("reason") if isinstance(result, dict) else "") or ""),
            error=str(extra.pop("error", "") or g("error") or "")[:300],
            source=str(g("source") or ""),
            scheduled_for_unix_ms=_ms(g("scheduled_for")),
            picked_up_unix_ms=_ms(g("picked_up_at")),
            heartbeat_unix_ms=_ms(g("heartbeat_at")),
            completed_unix_ms=_ms(g("completed_at")),
            workload_id=str(extra.pop("workload_id", "") or (result.get("workload_id") if isinstance(result, dict) else "") or ""),
            **extra,
        )
    except Exception:  # noqa: BLE001 — bookkeeping only
        logger.debug("supervision task publish skipped", exc_info=True)


@dataclass
class ScheduledTask:
    """A scheduled task from the database."""

    id: int
    task_type: str
    payload: dict[str, Any]
    scheduled_for: datetime
    source: str | None = None

    @classmethod
    def from_row(cls, row: asyncpg.Record) -> "ScheduledTask":
        """Create from database row."""
        payload = row["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        return cls(
            id=row["id"],
            task_type=row["task_type"],
            payload=payload or {},
            scheduled_for=row["scheduled_for"],
            source=row.get("source"),
        )


# Type alias for task handlers
TaskHandler = Callable[[ScheduledTask], Awaitable[dict[str, Any]]]

# Long GPU/Metaflow clocks: one in-process run at a time. Watchdog
# 15m reset of publish_cards while LuxCore was still rendering left
# the listen loop blocked and duplicate restore rows unclaimed.
SINGLETON_TASK_TYPES = frozenset(
    {
        "publish_cards",
        "article_curate",
        "tier_settle",
        "fmp_roll",
        "ambient_synthesis",
        "theta_cycle",
        "prospects_update",
        "portfolio_cycle",
    }
)


class CognitionTaskRunner(Protocol):
    """CognitionService surface STP needs to execute pipeline clocks."""

    SUPPORTED_TASK_TYPES: list[str]

    async def run_claimed_task(
        self, task_type: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...


class ScheduledTaskProcessor(BaseDaemon):
    """PostgreSQL LISTEN/NOTIFY processor for scheduled tasks.

    Listens for task insertions and executes registered handlers.
    Prospects product tasks catch up on start so ``gaius.prospects.corpus``
    stays current across ``signals.target`` recycles.
    """

    def __init__(
        self,
        database_url: str | None = None,
        channel: str = "scheduled_task_ready",
    ):
        if database_url:
            self._database_url = database_url
        else:
            from gaius.core.config import get_database_url
            self._database_url = get_database_url()
        self._channel = channel

        self._running = False
        self._connection: asyncpg.Connection | None = None
        self._pool: asyncpg.Pool | None = None
        self._listen_task: asyncio.Task | None = None
        self._health_task: asyncio.Task | None = None
        self._catchup_task: asyncio.Task | None = None

        # Task handlers by type
        self._handlers: dict[str, TaskHandler] = {}
        self._cognition: CognitionTaskRunner | None = None
        self._theta: Any | None = None
        self._inflight_ids: set[int] = set()
        self._inflight_types: set[str] = set()
        self._inflight_tasks: dict[int, asyncio.Task[None]] = {}
        self._exec_lock = asyncio.Lock()

        # Metrics
        self._tasks_processed = 0
        self._tasks_failed = 0
        self._connection_failures = 0
        self._last_task_at: datetime | None = None
        self._connected_at: datetime | None = None

    @property
    def name(self) -> str:
        return "scheduled_task_processor"

    @property
    def criticality(self) -> DaemonCriticality:
        return DaemonCriticality.OPTIONAL  # Landing page isn't critical to engine

    @property
    def is_running(self) -> bool:
        return self._running

    async def _run_spawned_metaflow(
        self,
        *,
        kind: str,
        task: ScheduledTask,
        argv: list[str],
        log_prefix: str,
        idle_timeout: int = 900,
        metaflow_mode: str = "local",
    ) -> dict[str, Any]:
        """Spawn a Metaflow CLI child, register it for Yield, optional YK sentinel.

        ``metaflow_mode`` picks the child's Metaflow profile. "local" is right
        for host ticks — the platform profile's @kubernetes / S3 step hangs
        after start. A flow whose datastore is the Signals system of record
        must ask for "platform": it calls ``require_signals_metaflow()`` and
        fail-fasts on a local datastore.

        An Airflow-ordered run (``source=airflow`` or a payload ``activity_id``)
        does not apply a sentinel. Signals already asserted the catalogue
        claims for that activity. A pg_cron child still admits its own
        Application until that class moves to Airflow.
        """
        import time

        from gaius.engine.flow_processes import (
            SpawnedFlow,
            flow_processes,
            workload_id_for,
        )
        from gaius.engine.sentinel_claim import (
            GURU_ENVELOPE,
            GURU_NOTADMITTED,
            GURU_PRECLUDED,
            YkAdmitError,
            apply_and_admit,
            bind_workload_id,
            delete_flow_sentinel,
        )

        proposed = workload_id_for(kind, task.id)
        activity_id = str((task.payload or {}).get("activity_id") or "").strip()
        mediated = (task.source or "") == "airflow" or bool(activity_id)
        from gaius.flows.config import metaflow_child_env

        env = metaflow_child_env(mode=metaflow_mode)
        env["GAIUS_YK_KIND"] = kind
        cwd = os.environ.get("GAIUS_ROOT", "/home/rch/local/src/zndx/gaius")
        table = flow_processes()
        if mediated:
            wid = activity_id or proposed
            minted = False
            env["GAIUS_YK_ACTIVITY_ID"] = wid
            logger.info(
                "%s activity %s: Signals holds the YK claims; no peer sentinel",
                log_prefix,
                wid,
            )
        else:
            try:
                # Off-loop: the bind may Yield a lower-priority holder (C2
                # round trip) when the leaf is at cap.
                wid = await asyncio.to_thread(bind_workload_id, kind, proposed)
            except YkAdmitError as e:
                if GURU_ENVELOPE in str(e):
                    # The leaf is full. This run did not complete. The next
                    # cadence tick retries. status=deferred is not success.
                    logger.warning(
                        "%s deferred: %s's leaf at cap, no lower-priority holder to yield — "
                        "next cadence tick retries (%s)",
                        log_prefix, kind, str(e)[:160].replace("\n", " "),
                    )
                    return {
                        "status": "deferred",
                        "reason": "yk_envelope",
                        "error": str(e)[:300],
                        "workload_id": proposed,
                    }
                logger.error(f"{log_prefix} YK bind failed: {e}")
                return {"status": "error", "error": str(e), "workload_id": proposed}
            minted = True
            # pg_cron children still place their own Application. Airflow
            # runs do not reach this branch.
            env["GAIUS_YK_APPLICATION_ID"] = wid
            try:
                # Off-loop: the admit wait (up to GPU_ADMIT_TIMEOUT_S) must never
                # block the engine's event loop.
                await asyncio.to_thread(apply_and_admit, wid, kind)
            except YkAdmitError as e:
                if GURU_PRECLUDED in str(e):
                    # A RUNNING coordination Activity precludes this leaf.
                    # This run did not complete. The next tick retries after
                    # the activity ends. status=deferred is not success.
                    logger.warning(
                        "%s deferred: %s's leaf precluded by a coordination activity — "
                        "next cadence tick retries (%s)",
                        log_prefix, kind, str(e)[:200].replace("\n", " "),
                    )
                    await asyncio.to_thread(delete_flow_sentinel, wid)
                    return {
                        "status": "deferred",
                        "reason": "yk_precluded",
                        "error": str(e)[:300],
                        "workload_id": wid,
                    }
                logger.error(f"{log_prefix} YK admit failed: {e}")
                await asyncio.to_thread(delete_flow_sentinel, wid)
                # Efficacy ledger (timeout doctrine): the admission timeout is
                # INCONCLUSIVE about the workload ("would it have been
                # admitted?") — it is not evidence the queue is broken. What
                # it IS evidence of gets its own theory: forecast, crisply
                # resolvable against runs_v3 (is a curation-class flow
                # occupying the queue right now?). Last night's Sweeps 12–14
                # showed exactly this verdict being wrong on every curation
                # window and self-resolving on retry.
                try:
                    from gaius.engine.fsm import (
                        ADMIT_NOTADMITTED,
                        position_for_admission,
                    )
                    from gaius.engine.services.efficacy_ledger import get_ledger

                    ledger = get_ledger()
                    if ledger is not None:
                        pos = position_for_admission(kind, ADMIT_NOTADMITTED)
                        await ledger.record_forecast(
                            observer="timeout:yk.admit",
                            observer_kind="timeout",
                            call_site="scheduled_task_processor._run_spawned_metaflow",
                            proposition=f"workload {wid} admitted within window",
                            verdict="inconclusive",
                            evidence={"kind": kind, "error": str(e)[:300]},
                            side_effect="spawn_failed",
                            position=pos,
                        )
                        await ledger.record_forecast(
                            observer="theory:yk.queue_starved",
                            observer_kind="theory",
                            call_site="scheduled_task_processor._run_spawned_metaflow",
                            proposition=(
                                f"a long-running flow occupies {kind}'s queue "
                                f"during task {task.id}"
                            ),
                            verdict="pass",
                            p=0.7,
                            evidence={"kind": kind, "workload_id": wid},
                            position=pos,
                        )
                except Exception:  # noqa: BLE001 — ledger is fail-open
                    logger.debug("ledger record for YK admit skipped", exc_info=True)
                if GURU_NOTADMITTED in str(e) or GURU_ENVELOPE in str(e):
                    # Not placed. This run did not complete. The next tick
                    # retries. status=deferred is not a completed run.
                    return {
                        "status": "deferred",
                        "reason": "yk_admission",
                        "error": str(e)[:300],
                        "workload_id": wid,
                    }
                return {"status": "error", "error": str(e), "workload_id": wid}
            # Efficacy ledger: the Signals arbiter's apply latency is itself a
            # forecast — "share APPLIED within QUEUE_SHARE_APPLY_EXPECTED_S" —
            # scored like every other observer. The wait in queue_share is
            # progress-based (APPLYING resets patience under an outer net); it
            # hands its outcome back through LAST_APPLY_WAIT for this row.
            try:
                from gaius.core.budgets import QUEUE_SHARE_APPLY_EXPECTED_S
                from gaius.engine import queue_share as _qs
                from gaius.engine.services.efficacy_ledger import get_ledger
                w = _qs.LAST_APPLY_WAIT.pop(kind.replace("_", "-"), None)
                ledger = get_ledger()
                if w and ledger is not None:
                    applied = w.get("final_state") == "APPLIED"
                    elapsed_s = float(w.get("elapsed_s") or 0.0)
                    within = applied and elapsed_s <= QUEUE_SHARE_APPLY_EXPECTED_S
                    await ledger.record_forecast(
                        observer="probe:queue_share.apply",
                        observer_kind="probe",
                        call_site="scheduled_task_processor._run_spawned_metaflow",
                        proposition=(
                            f"queue share for {kind} APPLIED within "
                            f"{QUEUE_SHARE_APPLY_EXPECTED_S:.0f}s"
                        ),
                        verdict="pass" if within else ("fail" if applied else "inconclusive"),
                        evidence=w,
                        elapsed_ms=int(elapsed_s * 1000),
                    )
            except Exception:  # noqa: BLE001 — ledger is fail-open
                logger.debug("ledger record for queue-share apply skipped", exc_info=True)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                cwd=cwd,
            )
        except Exception as e:
            logger.error(f"{log_prefix} spawn failed: {e}")
            return {"status": "error", "error": str(e), "workload_id": wid}

        table.register(
            SpawnedFlow(
                workload_id=wid, kind=kind, proc=proc, task_id=task.id
            )
        )
        last_output = time.monotonic()
        last_heartbeat = 0.0  # first output line stamps immediately
        output_lines: list[str] = []
        current_phase: str | None = None
        from gaius.engine.queue_share import (
            emit_phase_intents as _qs_emit,
            end_phase_intents as _qs_end,
        )
        try:
            assert proc.stdout is not None
            while True:
                try:
                    raw = await asyncio.wait_for(
                        proc.stdout.readline(),
                        timeout=idle_timeout,
                    )
                except TimeoutError:
                    idle_s = time.monotonic() - last_output
                    if proc.returncode is not None:
                        break
                    logger.error(f"{log_prefix} stalled: no output for {idle_s:.0f}s")
                    proc.kill()
                    await proc.wait()
                    return {
                        "status": "stalled",
                        "workload_id": wid,
                        "idle_seconds": idle_s,
                        "last_lines": output_lines[-10:],
                    }
                if raw:
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    last_output = time.monotonic()
                    output_lines.append(line)
                    logger.info(f"  {log_prefix}: {line}")
                    # Progress heartbeat (2026-09-04): every output line is a
                    # progress signal — Metaflow prints one at least every
                    # 5 min while a step runs. Stamp scheduled_tasks.heartbeat_at
                    # (throttled) so the task-watchdog measures SILENCE since
                    # the last heartbeat instead of age since pick-up — the
                    # 17:25 reset of a compaction that was generating at 10–30
                    # tok/s was a wall-clock false positive. Fail-open: the
                    # stamp never disturbs the run.
                    if (
                        self._pool is not None
                        and time.monotonic() - last_heartbeat >= HEARTBEAT_INTERVAL_S
                    ):
                        last_heartbeat = time.monotonic()
                        try:
                            await self._pool.execute(
                                "UPDATE scheduled_tasks SET heartbeat_at = NOW() "
                                "WHERE id = $1 AND completed_at IS NULL",
                                task.id,
                            )
                            # Supervision: the progress signal itself — what the
                            # resident Nautilus measures silence against.
                            _sv_publish_task(
                                {"id": task.id, "task_type": task.task_type, "heartbeat_at": datetime.now(timezone.utc),
                                 "picked_up_at": getattr(task, "picked_up_at", None), "source": getattr(task, "source", None)},
                                "HEARTBEAT", workload_id=wid,
                            )
                        except Exception:  # noqa: BLE001 — bookkeeping only
                            logger.debug("heartbeat stamp skipped", exc_info=True)
                    # Phase transitions (in-engine interim for Nautilus): a
                    # Metaflow step start names the source step; the
                    # supervision instance maps it to a phase whose declared
                    # resource intents are emitted to the arbiter with the
                    # phase horizon as validity, ahead of the phase's claims.
                    m_step = _STEP_START_RE.search(line)
                    if m_step is not None:
                        step = m_step.group(1)
                        spec = None
                        hit = None
                        try:
                            from gaius.engine.supervision_spec import load_spec
                            spec = load_spec()
                            hit = spec.phase_for_step(kind, step) if spec else None
                        except Exception:  # noqa: BLE001 — bookkeeping only
                            hit = None
                        if spec is not None and hit is not None and hit[1].id != current_phase:
                            machine_id, phase = hit
                            current_phase = phase.id
                            horizon_s = int(phase.horizon.window_seconds or 0)
                            intents = spec.phase_intents(phase, machine_id)
                            n = await asyncio.to_thread(
                                _qs_emit, wid, kind, intents, horizon_s
                            )
                            logger.info(
                                f"{log_prefix} phase {machine_id}/{phase.id} entered at step "
                                f"{step}: {len(intents)} intent(s), {n} share request(s)"
                            )
                            # Supervision: an INFERRED position (step start → phase)
                            # for the resident Nautilus's process view.
                            try:
                                from gaius.engine.services.supervision_bus import KIND_POSITION, publish as _sv_pub

                                _sv_pub(KIND_POSITION, process=f"task.{kind.replace('-', '_')}", machine=machine_id,
                                        phase=phase.id, run_id=wid, step=step, detail=f"task {task.id}")
                            except Exception:  # noqa: BLE001
                                logger.debug("supervision position publish skipped", exc_info=True)
                else:
                    break
            retcode = await proc.wait()
            if table.get(wid) is None and retcode not in (0, None):
                logger.info(f"{log_prefix} yielded workload_id={wid} rc={retcode}")
                return {
                    "status": "yielded",
                    "workload_id": wid,
                    "returncode": retcode,
                    "last_lines": output_lines[-10:],
                }
            if retcode == 0:
                logger.info(f"{log_prefix} completed workload_id={wid}")
                return {
                    "status": "completed",
                    "workload_id": wid,
                    "returncode": 0,
                    "last_lines": output_lines[-10:],
                }
            # Admission timed out. This run did not complete. The next
            # cadence tick retries. status=deferred is not a completed run.
            # Booking it as `error` made the row look like a flow crash and
            # the cadence still retries either way.
            tail = "\n".join(output_lines[-40:])
            if "#YK.00000002.NOTADMITTED" in tail or "#CLT.00000002.NOLIGHT" in tail:
                logger.warning(
                    f"{log_prefix} deferred: YK admission not granted in time "
                    f"(queue busy) — next cadence tick retries"
                )
                return {
                    "status": "deferred",
                    "reason": "yk_admission",
                    "workload_id": wid,
                    "returncode": retcode,
                    "last_lines": output_lines[-10:],
                }
            if "#YK.00000012.PRECLUDED" in tail:
                logger.warning(
                    f"{log_prefix} deferred: leaf precluded by a coordination "
                    f"activity — next cadence tick retries"
                )
                return {
                    "status": "deferred",
                    "reason": "yk_precluded",
                    "workload_id": wid,
                    "returncode": retcode,
                    "last_lines": output_lines[-10:],
                }
            logger.error(f"{log_prefix} failed (exit {retcode})")
            return {
                "status": "failed",
                "workload_id": wid,
                "returncode": retcode,
                "last_lines": output_lines[-20:],
            }
        except Exception as e:
            logger.error(f"{log_prefix} error: {e}")
            return {"status": "error", "workload_id": wid, "error": str(e)}
        finally:
            # Phase intents held for this run get their zero floors now —
            # the run ended, died, or was killed; a floor must not outlive it.
            try:
                await asyncio.to_thread(_qs_end, wid, kind)
            except Exception:  # noqa: BLE001 — bookkeeping only
                logger.debug("phase intent end skipped", exc_info=True)
            # Natural end of the host child. Yield path already unregistered
            # and deleted the claim. Do not delete at spawn.
            if table.get(wid) is not None:
                table.unregister(wid)
                if minted:
                    await asyncio.to_thread(delete_flow_sentinel, wid)

    def register_handler(self, task_type: str, handler: TaskHandler) -> None:
        """Register a handler for a task type.

        Args:
            task_type: Task type string (e.g., 'publish_cards')
            handler: Async callable that receives ScheduledTask, returns result dict
        """
        self._handlers[task_type] = handler
        logger.info(f"Registered handler for task type: {task_type}")

    def bind_cognition(self, cognition: CognitionTaskRunner) -> None:
        """Delegate CognitionService types that STP does not already own.

        article_curate / other STP Metaflow clocks keep their existing
        handler. feed_check, triage, cognition_cycle, engine_audit, …
        run through CognitionService.run_claimed_task after STP claims.
        """
        types = list(cognition.SUPPORTED_TASK_TYPES)
        if not types:
            raise RuntimeError(
                "CognitionService.SUPPORTED_TASK_TYPES is empty.\n"
                "  Guru: #STP.00000003.NOHANDLER\n"
                "  Try: /health fix engine"
            )
        self._cognition = cognition

        async def _delegate(task: ScheduledTask) -> dict[str, Any]:
            runner = self._cognition
            if runner is None:
                raise RuntimeError(
                    f"CognitionService unbound while handling {task.task_type}.\n"
                    "  Guru: #STP.00000003.NOHANDLER\n"
                    "  Try: restart engine (bind_cognition before start_all)"
                )
            return await runner.run_claimed_task(task.task_type, task.payload)

        bound = 0
        for task_type in types:
            if task_type not in self._handlers:
                self.register_handler(task_type, _delegate)
                bound += 1
        logger.info(
            "Bound CognitionService: %s pipeline type(s) delegated",
            bound,
        )

    def bind_theta(self, theta: Any) -> None:
        """Engine ThetaService — consolidation must not spawn a second agent."""
        self._theta = theta

    async def start(self) -> None:
        """Start the task processor."""
        if self._running:
            return

        logger.info("Starting ScheduledTaskProcessor...")
        self._running = True

        # Create connection pool for task execution
        self._pool = await asyncpg.create_pool(
            self._database_url,
            min_size=1,
            max_size=3,
        )

        # Register default handlers
        await self._register_default_handlers()

        # Start LISTEN loop
        self._listen_task = asyncio.create_task(self._listen_loop())

        # Start health check
        self._health_task = asyncio.create_task(self._health_check_loop())

        # Catch-up must not block start(). DaemonRegistry times out at 30s;
        # awaiting prospects_check here cancelled LISTEN on signals.target recycle.
        self._catchup_task = asyncio.create_task(self._run_startup_catchup())

        logger.info(f"ScheduledTaskProcessor started, listening on '{self._channel}'")

    async def _run_startup_catchup(self) -> None:
        try:
            await self._catch_up_prospects()
        except Exception:
            logger.exception("prospects catch-up failed; LISTEN clock still running")
        try:
            await self._catch_up_board_reindex()
        except Exception:
            logger.exception("board reindex catch-up failed; LISTEN clock still running")

    async def stop(self) -> None:
        """Stop the task processor."""
        if not self._running:
            return

        logger.info("Stopping ScheduledTaskProcessor...")
        self._running = False

        # Cancel tasks
        for task in [self._listen_task, self._health_task, self._catchup_task]:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        # Close connections
        if self._connection:
            try:
                await self._connection.close()
            except Exception:
                pass
            self._connection = None

        if self._pool:
            await self._pool.close()
            self._pool = None

        logger.info("ScheduledTaskProcessor stopped")

    async def health_check(self) -> DaemonHealth:
        """Check processor health."""
        if not self._running:
            return DaemonHealth(
                healthy=False,
                message="Processor not running",
                guru_code="#STP.00000001.CONNFAIL",
            )

        connected = self._connection is not None and not self._connection.is_closed()

        return DaemonHealth(
            healthy=connected,
            message="Listening" if connected else "Disconnected (reconnecting)",
            details={
                "channel": self._channel,
                "tasks_processed": self._tasks_processed,
                "tasks_failed": self._tasks_failed,
                "connection_failures": self._connection_failures,
                "last_task_at": self._last_task_at.isoformat() if self._last_task_at else None,
                "handlers": list(self._handlers.keys()),
            },
        )

    async def _register_default_handlers(self) -> None:
        """Register handlers for known task types."""
        # Import here to avoid circular imports
        from .collection_service import CollectionService, inflow_should_admit

        async def handle_publish_cards(task: ScheduledTask) -> dict[str, Any]:
            """Handle publish_cards task.

            Enriches unenriched pending cards before publishing so the
            pg_cron critical path is self-sustaining — cards created by
            the curation flow (or backfills) that failed enrichment get
            retried here before each publish slot.
            """
            count = task.payload.get("count", 3)
            slot = task.payload.get("slot", "unknown")

            service = CollectionService(self._pool)

            # Admit when nothing is *publishable*. A single unenriched
            # pending card (open_weights timeout) must not starve inflow
            # the way article_curate emptying featured starved the site
            # from March through August.
            ready = await service.count_featured_ready()
            admitted = 0
            if inflow_should_admit(
                ready,
                await service.featured_ready_head() if ready else None,
                await service.public_inflow_head(),
            ):
                admitted = await service.admit_public_inflow(limit=max(count * 2, 6))
                logger.info(
                    "Admitted %s public inflow cards (featured ready=%s)",
                    admitted,
                    ready,
                )
                if ready == 0 and admitted == 0 and await service.count_featured_pending() == 0:
                    raise RuntimeError(
                        "Featured collection has no pending cards and no public "
                        "inflow URLs to admit.\n"
                        "  Guru: #COL.00000015.NOINFLOW\n"
                        "  Try: /gpu status; confirm feed_check writes https URLs"
                    )

            # Enrich unenriched pending cards first (summaries + images)
            # This ensures the enrichment gate in publish_cards() has
            # candidates to select from, even if the curation flow's
            # enrichment step partially failed or cards were backfilled.
            enrich_result = await service.enrich_pending_cards(limit=count * 2)
            enrich_count = enrich_result.get("enriched_count", 0)
            enrich_failed = enrich_result.get("failed_count", 0)
            if enrich_count or enrich_failed:
                logger.info(
                    f"Pre-publish enrichment (slot={slot}): "
                    f"{enrich_count} enriched, {enrich_failed} failed"
                )

            # Now publish (only fully enriched cards pass the gate)
            logger.info(f"Publishing {count} cards (slot: {slot})")
            result = await service.publish_and_sync(count=count)

            logger.info(
                f"Published {result.get('published_count', 0)} cards, "
                f"KV sync: {result.get('kv_sync', {}).get('success', False)}"
            )

            published_count = int(result.get("published_count", 0) or 0)
            if published_count == 0:
                raise RuntimeError(
                    "No CURRENT card passed the enrichment gate "
                    "(source_date within surface_integrity's current_days, "
                    "LuxCore image, local open-weights).\n"
                    "  Guru: #COL.00000016.NOENRICH\n"
                    f"  admitted={admitted} enriched={enrich_count} "
                    f"failed={enrich_failed}\n"
                    "  DAG stage: feed_check inflow (no current feed items) or "
                    "enrichment; a slot never publishes stale content to fill the gap.\n"
                    "  Try: /objective verify surface_integrity; RenderCards + summaries, then /publish cards"
                )
            # Per-card KV sync outcomes were previously collected by
            # publish_and_sync and then discarded here — cards could be
            # 'published' in Postgres yet absent from the public KV,
            # with the task green (found 2026-09-01: aging live site).
            # The old kv_sync_success field was tautological (sync_to_kv
            # returns success or raises; it could never be False).
            card_syncs = result.get("card_syncs", [])
            card_sync_failed = [c for c in card_syncs if not c.get("success")]
            published = {
                "slot": slot,
                "admitted_count": admitted,
                "enriched_count": enrich_count,
                "enriched_failed": enrich_failed,
                "published_count": published_count,
                "card_synced_count": len(card_syncs) - len(card_sync_failed),
                "card_sync_failed_count": len(card_sync_failed),
            }
            # Agenda entry as a real Brief. A missing brief fails this task.
            from gaius.engine.services.agenda_emit import emit_publish_brief

            brief_payload = dict(published)
            brief_payload["published"] = result.get("published", [])
            await emit_publish_brief(brief_payload, self._pool)
            # The publish task's own claim, as a scored forecast: "the
            # cards from this slot are publicly served." The
            # site_freshness objective silver-resolves it (3-way compare)
            # — the loop that catches local success divorced from the
            # public objective.
            try:
                from gaius.engine.fsm import FsmPosition, TASK_CLAIMED
                from gaius.engine.services.efficacy_ledger import get_ledger

                ledger = get_ledger()
                if ledger is not None:
                    pos = FsmPosition(
                        task_class="publish_cards",
                        task_id=task.id,
                        task_lifecycle=TASK_CLAIMED,
                    )
                    await ledger.record_forecast(
                        observer="probe:publish.cards_public",
                        observer_kind="probe",
                        call_site="scheduled_task_processor.handle_publish_cards",
                        proposition=f"slot {slot} cards are publicly served",
                        verdict="fail" if card_sync_failed else "pass",
                        evidence={
                            "published_count": published_count,
                            "card_sync_failed": len(card_sync_failed),
                        },
                        position=pos,
                    )
                    # INTENT-level self-report (the schedule's objective is
                    # a CURRENT public surface, not merely a served one):
                    # the publisher knows the source dates of what it just
                    # selected and must say honestly whether it served the
                    # present or the backlog. Resolved by the
                    # content_currency objective.
                    published_ids = [
                        c.get("card_id")
                        for c in result.get("published", [])
                        if c.get("card_id")
                    ]
                    if published_ids:
                        newest_src = await self._pool.fetchval(
                            """
                            SELECT max(source_date) FROM collections.cards
                            WHERE card_id = ANY($1::text[])
                            """,
                            published_ids,
                        )
                        is_current = await self._pool.fetchval(
                            "SELECT $1::date > (NOW() - INTERVAL '7 days')::date",
                            newest_src,
                        ) if newest_src is not None else False
                        await ledger.record_forecast(
                            observer="probe:publish.content_current",
                            observer_kind="probe",
                            call_site="scheduled_task_processor.handle_publish_cards",
                            proposition=(
                                f"slot {slot} serves current content "
                                "(source within 7d)"
                            ),
                            verdict="pass" if is_current else "fail",
                            evidence={
                                "newest_source_date": str(newest_src),
                                "published_ids": published_ids,
                            },
                            position=pos,
                        )
            except Exception:  # noqa: BLE001 — ledger is fail-open
                logger.debug("publish forecast record skipped", exc_info=True)
            if card_sync_failed:
                failed_ids = [c.get("card_id", "?") for c in card_sync_failed]
                raise RuntimeError(
                    f"#COL.00000017.CARDKVFAIL {len(card_sync_failed)} card "
                    f"page(s) are in Postgres and not in KV: "
                    f"{', '.join(failed_ids)}\n"
                    "  Try: /health fix pipeline; or gaius-cli '/publish sync'"
                )
            return published

        async def handle_article_curate(task: ScheduledTask) -> dict[str, Any]:
            """ArticleCurationFlow via Metaflow CLI (Yield-visible child)."""
            env = dict(os.environ)
            logger.info(
                "Triggering ArticleCurationFlow "
                f"XAI_API_KEY={'present' if 'XAI_API_KEY' in env else 'MISSING'} "
                f"BRAVE_API_KEY={'present' if 'BRAVE_API_KEY' in env else 'MISSING'}"
            )
            return await self._run_spawned_metaflow(
                kind="article-curate",
                task=task,
                argv=["uv", "run", "--no-sync", "python", "-m", "gaius.flows.article_curation.flow", "run"],
                log_prefix="ArticleCuration",
            )

        async def handle_prospects_check(task: ScheduledTask) -> dict[str, Any]:
            """Daily FMP check. Records the symbol set; does not start the update.

            Airflow starts ``gaius_prospects_update`` when this run's ended
            Asset fires. The update reads ``symbols`` from this result.
            """
            from .prospects_service import ProspectsService, ProspectsConfig

            force = task.payload.get("force", False)
            logger.info(f"Running prospects daily check (force={force})...")

            # Create fresh service with shared pool
            kb_root = os.environ.get("GAIUS_KB_ROOT", "build/dev")
            config = ProspectsConfig(kb_root=kb_root)
            service = ProspectsService(pool=self._pool, config=config)
            await service.start()

            try:
                result = await service.run_check(force=force)

                # Mark cooldown state
                async with self._pool.acquire() as conn:
                    await conn.execute("SELECT meta.mark_prospects_check_started()")

                logger.info(
                    f"Prospects check complete: update_recommended={result.get('update_recommended')}, "
                    f"reason={result.get('reason', 'none')}"
                )

                symbols_for_update: list[str] = []
                if result.get("update_recommended"):
                    filings = result.get("symbols_with_new_filings") or []
                    pending = list((result.get("pending_analysis_by_symbol") or {}).keys())
                    synthesis = result.get("pending_synthesis_symbols") or []
                    symbols_for_update = _dedupe_symbols(filings, pending, synthesis)
                else:
                    from gaius.flows.prospects.publish import record_availability

                    from gaius.engine.services.agenda_emit import emit_prospects_watch
                    from gaius.engine.services.rebalance import tape_headlines

                    headlines = await tape_headlines(self._pool)
                    if not headlines and self._pool is not None:
                        from datetime import datetime, timezone

                        from gaius.engine.services.sla_escalation import (
                            escalation_level,
                            note_breach,
                        )

                        async with self._pool.acquire() as conn:
                            newest = await conn.fetchval(
                                "SELECT max(created_at) FROM buffer_entries "
                                "WHERE buffer = 'prospects'"
                            )
                        if newest is None:
                            age_h = 24.0 * 21
                        else:
                            now = datetime.now(timezone.utc)
                            ts = newest if newest.tzinfo else newest.replace(tzinfo=timezone.utc)
                            age_h = max(0.0, (now - ts).total_seconds() / 3600.0)
                        note_breach("fmp-roll", escalation_level(age_h))
                    emit_prospects_watch(
                        reason=str(result.get("reason") or "no new filings"),
                        stances=_prospects_stances(),
                        headlines=headlines,
                    )
                    avail = record_availability(
                        reason=str(result.get("reason") or "no new filings")
                    )
                    result["availability"] = {
                        k: avail.get(k)
                        for k in (
                            "needs_update",
                            "snapshot_uri",
                            "tx_id",
                            "reason",
                        )
                    }
                    if avail.get("needs_update"):
                        from gaius.flows.prospects.flow import load_watchlist

                        symbols_for_update = _dedupe_symbols(
                            str(e.get("symbol"))
                            for e in load_watchlist()
                            if e.get("symbol")
                        )

                from gaius.engine.semantica_decisions import record_prospects_check

                recorded = await record_prospects_check(
                    update_recommended=bool(result.get("update_recommended")),
                    reason=str(result.get("reason") or ""),
                    symbols=symbols_for_update,
                    run_id=str(task.id),
                )
                return {
                    "update_recommended": result.get("update_recommended", False),
                    "reason": result.get("reason", ""),
                    "new_filings_count": result.get("new_filings_count", 0),
                    "symbols_checked": len(result.get("symbols_with_new_filings", [])),
                    "symbols": symbols_for_update,
                    "availability": result.get("availability"),
                    "semantica_decision": recorded,
                }
            finally:
                await service.stop()

        async def handle_prospects_update(task: ScheduledTask) -> dict[str, Any]:
            """ProspectsUpdateFlow via Metaflow. Airflow orders it; Signals admits it.

            The catalogue payload has no symbols. An explicit payload list
            (a hand-enqueued row) wins; otherwise the latest successful
            prospects_check result supplies them. An empty set completes.
            A skip would fail the Airflow lease (#CO.0000000F.NOEFFECT).
            """
            raw = (task.payload or {}).get("symbols") or []
            symbols = _dedupe_symbols(raw)
            if not symbols:
                symbols = await self._symbols_from_latest_check()
            if not symbols:
                logger.info("prospects_update: check recorded no symbols")
                return {
                    "status": "completed",
                    "reason": "nothing to update",
                    "symbols": [],
                }
            symbols_csv = ",".join(symbols)
            # force=true re-analyzes all extracted filings and
            # re-synthesizes positions — the recovery lever for
            # backlog/hollow-content repair (2026-09-02: eight months
            # of empty theses round-tripped through the reuse path).
            force = bool(task.payload.get("force", False))
            logger.info(
                f"Triggering ProspectsUpdateFlow symbols={symbols_csv} "
                f"force={force} "
                f"FMP_API_KEY={'present' if 'FMP_API_KEY' in os.environ else 'MISSING'} "
                f"XAI_API_KEY={'present' if 'XAI_API_KEY' in os.environ else 'MISSING'}"
            )
            result = await self._run_spawned_metaflow(
                kind="prospects-update",
                task=task,
                argv=[
                    "uv", "run", "--no-sync", "python", "-m",
                    "gaius.flows.prospects.update_flow", "run",
                    f"--symbols={symbols_csv}",
                    *(["--force=True"] if force else []),
                ],
                log_prefix="ProspectsUpdate",
                idle_timeout=3600,
                # Prospects reads and writes the Signals datastore; its steps
                # are plain @step, so the platform profile runs them on this
                # host without the @kubernetes hang.
                metaflow_mode="platform",
            )
            result["symbols"] = symbols
            from pathlib import Path

            from gaius.engine.services.agenda_emit import emit_prospects_update

            kb = Path(os.environ.get("GAIUS_KB_ROOT", "build/dev"))
            outcomes_path = kb / "current/prospects/last_update_outcomes.json"
            try:
                if outcomes_path.is_file():
                    result["outcomes_summary"] = json.loads(
                        outcomes_path.read_text(encoding="utf-8")
                    )
            except (OSError, ValueError):
                logger.warning("prospects outcomes file unreadable: %s", outcomes_path)
            outcomes = (result.get("outcomes_summary") or {}).get("outcomes") or []
            if outcomes:
                # The recommendation is the agent decision. It lands on
                # Semantica before the agenda note. Semantica is the only
                # server; this process only dials it.
                from gaius.engine.semantica_decisions import record_prospect_outcomes

                result["semantica_decisions"] = await record_prospect_outcomes(
                    outcomes, run_id=str(task.id)
                )
            emit_prospects_update(result)
            return result

        async def handle_metabase_sync(task: ScheduledTask) -> dict[str, Any]:
            """Handle metabase_sync task — sync Metabase models from PostgreSQL views."""
            from .metaagent_service import get_metaagent_service

            full_refresh = task.payload.get("full_refresh", False)
            logger.info(f"Triggering Metabase sync (full_refresh={full_refresh})")

            svc = get_metaagent_service()
            resp = await svc.trigger_sync(full_refresh=full_refresh)

            if resp.success:
                logger.info(
                    f"Metabase sync completed: {resp.models_synced} models, "
                    f"{resp.dashboards_synced} dashboards"
                )
            else:
                logger.error(f"Metabase sync failed: {resp.error}")

            return {
                "status": "completed" if resp.success else "failed",
                "models_synced": resp.models_synced,
                "dashboards_synced": resp.dashboards_synced,
                "error": resp.error or None,
            }

        async def handle_metaagent_audit(task: ScheduledTask) -> dict[str, Any]:
            """Handle metaagent_audit task — run MetaAgent LLM audit."""
            from .metaagent_service import get_metaagent_service

            scope = task.payload.get("scope", "full")
            use_remote = task.payload.get("use_remote_llm", True)
            logger.info(f"Triggering MetaAgent audit (scope={scope}, remote={use_remote})")

            svc = get_metaagent_service()
            resp = await svc.trigger_audit(scope=scope, use_remote_llm=use_remote)

            if resp.success:
                logger.info(
                    f"MetaAgent audit completed: {len(resp.findings)} findings, "
                    f"{len(resp.recommendations)} recommendations"
                )
            else:
                logger.error(f"MetaAgent audit failed: {resp.error}")

            return {
                "status": "completed" if resp.success else "failed",
                "audit_id": resp.audit_id,
                "findings_count": len(resp.findings),
                "recommendations_count": len(resp.recommendations),
                "error": resp.error or None,
            }

        self.register_handler("publish_cards", handle_publish_cards)
        self.register_handler("article_curate", handle_article_curate)
        self.register_handler("prospects_check", handle_prospects_check)
        self.register_handler("prospects_update", handle_prospects_update)
        async def handle_board_reindex(task: ScheduledTask) -> dict[str, Any]:
            """Publish the live KB onto current_state. The board IS this row."""
            from gaius.storage.kb_board import (
                build_board_snapshot,
                load_content_index,
                publish_board_snapshot,
            )

            kb_root = str(
                task.payload.get("kb_root")
                or os.environ.get("GAIUS_KB_ROOT", "build/dev")
            )
            snap = build_board_snapshot(
                kb_root, catalog=await load_content_index()
            )
            generation = await publish_board_snapshot(snap)
            if self._pool:
                async with self._pool.acquire() as conn:
                    try:
                        await conn.execute(
                            "SELECT meta.mark_board_reindex_started($1, $2)",
                            generation,
                            snap.n_documents,
                        )
                    except Exception as e:
                        logger.warning("mark_board_reindex_started: %s", e)
            logger.info(
                "board_reindex generation=%s docs=%s iced=%s cells=%s",
                generation,
                snap.n_documents,
                snap.n_iceberg,
                snap.cells_occupied,
            )
            return {**snap.summary(), "generation": generation}

        async def handle_weekly_signals_summary(task: ScheduledTask) -> dict[str, Any]:
            """S2S remotes + week log → scratch YYYY-MM-DD-HHmmss_wWW-summary.md."""
            from gaius.engine.services.weekly_signals_summary import (
                WeeklySummaryError,
                run_weekly_summary,
            )

            previous = bool(task.payload.get("previous", True))
            week = str(task.payload.get("week") or "")
            try:
                result = await run_weekly_summary(
                    week=week,
                    previous=previous and not week,
                )
            except WeeklySummaryError as e:
                logger.error("weekly_signals_summary: %s", e)
                return {"status": "failed", "error": str(e)}
            if self._pool:
                async with self._pool.acquire() as conn:
                    try:
                        await conn.execute(
                            "SELECT meta.mark_weekly_signals_summary_started($1, $2)",
                            result.week.label,
                            result.path,
                        )
                    except Exception as e:
                        logger.warning("mark_weekly_signals_summary_started: %s", e)
            logger.info(
                "weekly_signals_summary week=%s path=%s projects=%s",
                result.week.label,
                result.path,
                ",".join(p.project for p in result.participants),
            )
            await self._enqueue_knowledge_summary(
                week=result.week.label, source="weekly_signals_summary"
            )
            return {
                "status": "completed",
                "week": result.week.label,
                "path": result.path,
                "projects": [p.project for p in result.participants],
                "commits": len(result.commits),
                "notes": len(result.notes),
                "acp_used": result.acp_used,
            }

        async def handle_knowledge_summary(task: ScheduledTask) -> dict[str, Any]:
            """KnowledgeSummaryFlow: ontology + heuristics summary.md (foreach)."""
            week = str(task.payload.get("week") or "")
            section = str(task.payload.get("section") or "")
            argv = [
                "uv",
                "run",
                "--no-sync",
                "python",
                "-m",
                "gaius.flows.summary.flow",
                "run",
            ]
            if week:
                argv.extend(["--week", week])
            if section:
                argv.extend(["--section", section])
            return await self._run_spawned_metaflow(
                kind="knowledge-summary",
                task=task,
                argv=argv,
                log_prefix="KnowledgeSummary",
            )

        self.register_handler("publish_cards", handle_publish_cards)
        self.register_handler("article_curate", handle_article_curate)
        self.register_handler("prospects_check", handle_prospects_check)
        self.register_handler("prospects_update", handle_prospects_update)
        self.register_handler("metabase_sync", handle_metabase_sync)
        self.register_handler("metaagent_audit", handle_metaagent_audit)
        self.register_handler("board_reindex", handle_board_reindex)
        self.register_handler("weekly_signals_summary", handle_weekly_signals_summary)
        self.register_handler("knowledge_summary", handle_knowledge_summary)

        # (2026-09-04) The engine's three private model timers — FMP roll +
        # compaction, ambient synthesis cycle, publishing axis roll — became
        # two flows on pg_cron. Both reach thinking through Engine/Complete
        # and write the durable buffers (buffer_entries); the engine reads
        # through. Metaflow mode "platform": the Signals store is the record.
        async def handle_portfolio_cycle(task: ScheduledTask) -> dict[str, Any]:
            """Mark the paper book from the FMP tape and cognition, then the Agenda."""
            from gaius.engine.services.portfolio.cycle import run_portfolio_cycle

            return await run_portfolio_cycle(self._pool)

        self.register_handler("portfolio_cycle", handle_portfolio_cycle)

        async def _observe_after_harvest(pool, buffer: str, result: dict) -> dict:
            from gaius.engine.services.ontology_buffer.observe import observe_after

            return await observe_after(pool, buffer, result)

        async def handle_fmp_roll(task: ScheduledTask) -> dict[str, Any]:
            """FmpMarketBufferFlow: market-wide FMP streams → prospects buffer, compact."""
            result = await self._run_spawned_metaflow(
                kind="fmp-roll",
                task=task,
                argv=[
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "gaius.flows.prospects.market_buffer_flow",
                    "run",
                ],
                log_prefix="FmpRoll",
                idle_timeout=1800,
                metaflow_mode="platform",
            )
            return await _observe_after_harvest(self._pool, "prospects", result)

        async def handle_ambient_synthesis(task: ScheduledTask) -> dict[str, Any]:
            """AmbientSynthesisFlow: HN + publishing refresh → compact → cognition synthesis.

            The operator switch (/ambient stop) lives in ambient_daemon_state;
            a disabled schedule skips honestly instead of failing.
            """
            if self._pool is not None:
                async with self._pool.acquire() as conn:
                    disabled = await conn.fetchval(
                        "SELECT operator_disabled FROM ambient_daemon_state WHERE id = 1"
                    )
                if disabled:
                    return {
                        "status": "skipped",
                        "reason": "operator_disabled",
                        "message": "ambient synthesis is operator-disabled (/ambient start to resume)",
                    }
            result = await self._run_spawned_metaflow(
                kind="ambient-synthesis",
                task=task,
                argv=[
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "gaius.flows.ambient.synthesis_flow",
                    "run",
                ],
                log_prefix="AmbientSynthesis",
                idle_timeout=3600,
                metaflow_mode="platform",
            )
            return await _observe_after_harvest(self._pool, "ambient", result)

        async def handle_theta_cycle(task: ScheduledTask) -> dict[str, Any]:
            """ThetaCycleFlow in platform mode (YK claim on the spawn)."""
            argv = [
                "uv",
                "run",
                "--no-sync",
                "python",
                "-m",
                "gaius.flows.theta.cycle",
                "run",
                "--scheduled-task-id",
                str(task.id),
            ]
            slice_id = str(task.payload.get("slice_id") or "")
            if slice_id:
                argv.extend(["--slice-id", slice_id])
            window_date = str(task.payload.get("window_date") or "")
            if window_date:
                argv.extend(["--window-date", window_date])
            return await self._run_spawned_metaflow(
                kind="theta-cycle",
                task=task,
                argv=argv,
                log_prefix="ThetaCycle",
                idle_timeout=1800,
                metaflow_mode="platform",
            )

        async def handle_fmp_warehouse(task: ScheduledTask) -> dict[str, Any]:
            payload = task.payload or {}
            symbols = payload.get("symbols") or []
            if isinstance(symbols, str):
                symbols_csv = symbols
            else:
                symbols_csv = ",".join(str(s) for s in symbols)
            tools = payload.get("tools") or ["quote", "filings", "calendar"]
            if isinstance(tools, list):
                tools_csv = ",".join(str(t) for t in tools)
            else:
                tools_csv = str(tools)
            argv = [
                "uv",
                "run",
                "--no-sync",
                "python",
                "-m",
                "gaius.flows.fmp.warehouse",
                "run",
                "--scheduled-task-id",
                str(task.id),
                "--symbols",
                symbols_csv,
                "--tools",
                tools_csv,
            ]
            return await self._run_spawned_metaflow(
                kind="fmp-warehouse",
                task=task,
                argv=argv,
                log_prefix="FmpWarehouse",
                idle_timeout=1800,
                metaflow_mode="platform",
            )

        self.register_handler("fmp_roll", handle_fmp_roll)
        self.register_handler("ambient_synthesis", handle_ambient_synthesis)
        self.register_handler("theta_cycle", handle_theta_cycle)

        async def handle_market_briefing(task: ScheduledTask) -> dict[str, Any]:
            # The DAG stays paused. A stray enqueue must not look like a briefing.
            return {
                "status": "skipped",
                "reason": (
                    "market_briefing is specified and not scheduled; "
                    "options quotes are not a verified adapter"
                ),
            }

        self.register_handler("market_briefing", handle_market_briefing)
        self.register_handler("fmp_warehouse", handle_fmp_warehouse)

        # gpu_metrics settle retired 2026-08-28: superseded by the product-generic
        # tier_settle (signal_tier0 carries the DCGM families now). gpu_metrics_tier1
        # is kept as read-only history; gpu_metrics_settle.py stays for reference but
        # is no longer scheduled or dispatched. See tier_settle below.

        async def handle_tier_settle(task: ScheduledTask) -> dict[str, Any]:
            # Product-generic Kudu->Iceberg/HDF5 settle (Transparent Hierarchical
            # Storage). payload={'product': 'signal'|...}; the work is per-product.
            if not (os.environ.get("SIGNALS_ROOT") or "").strip():
                raise RuntimeError(
                    "#SL.00000026.SETTLE SIGNALS_ROOT required for tier_settle"
                )
            product = str(task.payload.get("product") or "signal")
            return await self._run_spawned_metaflow(
                kind=f"tier-settle-{product}",
                task=task,
                argv=[
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "gaius.engine.services.tier_settle",
                    product,
                ],
                log_prefix="TierSettle",
                idle_timeout=1800,
            )

        self.register_handler("tier_settle", handle_tier_settle)

        async def handle_impala_krb_renew(task: ScheduledTask) -> dict[str, Any]:
            from gaius.engine.services.impala_krb_renew import renew_impala_ticket

            result = await asyncio.to_thread(renew_impala_ticket)
            result["task_id"] = str(task.id)
            return result

        self.register_handler("impala_krb_renew", handle_impala_krb_renew)

        async def handle_disk_reclaim(task: ScheduledTask) -> dict[str, Any]:
            from gaius.engine.services.disk_reclaim import reclaim_disk

            result = await asyncio.to_thread(reclaim_disk)
            result["task_id"] = str(task.id)
            return result

        self.register_handler("disk_reclaim", handle_disk_reclaim)

        async def handle_objective_verify(task: ScheduledTask) -> dict[str, Any]:
            """Verify declared objectives (all, or payload {"objective": name}).

            The outcome side of the efficacy ledger: internal probes
            forecast; this establishes whether the objective actually
            happened and resolves those forecasts (Brier).
            """
            from gaius.engine.services.objective_service import ObjectiveService

            service = ObjectiveService(
                self._pool, collection_service=CollectionService(self._pool)
            )
            name = (task.payload or {}).get("objective")
            if name:
                results = [await service.verify(name)]
            else:
                results = await service.verify_all()
            failed = [r for r in results if r.get("verdict") == "fail"]
            out: dict[str, Any] = {
                "verified": len(results),
                "failed": len(failed),
                "results": results,
            }
            if failed:
                out["status"] = "failed"
                out["error"] = (
                    "#OBJ.00000002.OBJFAIL "
                    + ", ".join(r["objective"] for r in failed)
                    + " objective(s) FAILED\n"
                    "  Try: /objective history; /objective verify <name>"
                )
            return out

        self.register_handler("objective_verify", handle_objective_verify)

        async def handle_feature_probe(task: ScheduledTask) -> dict[str, Any]:
            from .feature_probe import run_probe_batch

            gpu = int(task.payload.get("gpu_index") or 4)
            if not self._pool:
                raise RuntimeError("feature_probe needs db pool")
            return await run_probe_batch(self._pool, gpu_index=gpu)

        self.register_handler("feature_probe", handle_feature_probe)

        async def handle_clt_skos_admit(task: ScheduledTask) -> dict[str, Any]:
            return await self._run_spawned_metaflow(
                kind="clt-skos-admit",
                task=task,
                argv=[
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "gaius.flows.clt_skos.admit",
                    "run",
                    "--scheduled-task-id",
                    str(task.id),
                ],
                log_prefix="CltSkosAdmit",
            )

        async def handle_clt_skos_label(task: ScheduledTask) -> dict[str, Any]:
            return await self._run_spawned_metaflow(
                kind="clt-skos-label",
                task=task,
                argv=[
                    "uv",
                    "run",
                    "--no-sync",
                    "python",
                    "-m",
                    "gaius.flows.clt_skos.label",
                    "run",
                    "--scheduled-task-id",
                    str(task.id),
                ],
                log_prefix="CltSkosLabel",
            )

        self.register_handler("clt_skos_admit", handle_clt_skos_admit)
        self.register_handler("clt_skos_label", handle_clt_skos_label)

    async def _enqueue_knowledge_summary(self, *, week: str, source: str) -> None:
        """Fan out KNOWLEDGE pages after the weekly zettel. Does not block it."""
        if not self._pool:
            return
        async with self._pool.acquire() as conn:
            pending_count = await conn.fetchval(
                """
                SELECT COUNT(*) FROM scheduled_tasks
                WHERE task_type = 'knowledge_summary'
                  AND picked_up_at IS NULL
                  AND completed_at IS NULL
                """,
            )
            if pending_count:
                logger.info("Skipping knowledge_summary scheduling: %s pending", pending_count)
                return
            await conn.execute(
                """
                INSERT INTO scheduled_tasks (task_type, payload, source, scheduled_for)
                VALUES ('knowledge_summary', $1, $2, NOW())
                """,
                json.dumps({"week": week}),
                source,
            )
        logger.info("Scheduled knowledge_summary from %s week=%s", source, week)

    async def _symbols_from_latest_check(self) -> list[str]:
        """Symbols the latest successful prospects_check stored for the update.

        Airflow's update payload is the catalogue payload (no symbols). The
        check row is the handoff. A missing pool is a failure: completing
        with an empty set would release the activity as if there were
        nothing to update.
        """
        if not self._pool:
            raise RuntimeError(
                "ScheduledTaskProcessor has no database pool; "
                "cannot read prospects_check symbols.\n"
                "  Try: /health fix postgres"
            )
        async with self._pool.acquire() as conn:
            raw = await conn.fetchval(
                """
                SELECT result FROM scheduled_tasks
                WHERE task_type = 'prospects_check'
                  AND completed_at IS NOT NULL
                  AND COALESCE(error, '') = ''
                ORDER BY completed_at DESC
                LIMIT 1
                """
            )
        if raw is None:
            return []
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                return []
        if not isinstance(raw, dict):
            return []
        return _dedupe_symbols(raw.get("symbols") or [])

    async def _catch_up_prospects(self) -> None:
        """Re-arm the daily clock after engine recycle; run leftover tasks.

        Airflow owns 07:00 UTC. Catch-up after that hour covers a missed
        morning; before 07:00 it would steal the DAG's tick (gate_false skip
        ≠ success).
        """
        if not self._pool:
            return
        async with self._pool.acquire() as conn:
            try:
                due = await conn.fetchval("SELECT meta.should_run_prospects_check()")
            except Exception as e:
                logger.warning("prospects cooldown function missing: %s", e)
                due = False
            hour = datetime.now(timezone.utc).hour
            if prospects_catchup_should_enqueue(bool(due), hour=hour):
                await conn.execute(
                    """
                    INSERT INTO scheduled_tasks (task_type, payload, source, scheduled_for)
                    SELECT 'prospects_check', '{}'::jsonb, 'engine-catchup', NOW()
                    WHERE NOT EXISTS (
                        SELECT 1 FROM scheduled_tasks
                        WHERE task_type = 'prospects_check'
                          AND picked_up_at IS NULL
                          AND completed_at IS NULL
                    )
                    """
                )
            pending = await conn.fetch(
                """
                SELECT id FROM scheduled_tasks
                WHERE task_type IN ('prospects_check', 'prospects_update')
                  AND picked_up_at IS NULL
                  AND completed_at IS NULL
                ORDER BY id
                """
            )
        for row in pending:
            logger.info("prospects catch-up executing task %s", row["id"])
            await self._execute_task(row["id"])

    async def _catch_up_board_reindex(self) -> None:
        """Arm the board clock after recycle so the UI is never an empty cache."""
        if not self._pool:
            return
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO scheduled_tasks (task_type, payload, source, scheduled_for)
                SELECT 'board_reindex', '{}'::jsonb, 'engine-catchup', NOW()
                WHERE NOT EXISTS (
                    SELECT 1 FROM scheduled_tasks
                    WHERE task_type = 'board_reindex'
                      AND picked_up_at IS NULL
                      AND completed_at IS NULL
                )
                """
            )
            pending = await conn.fetch(
                """
                SELECT id FROM scheduled_tasks
                WHERE task_type = 'board_reindex'
                  AND picked_up_at IS NULL
                  AND completed_at IS NULL
                ORDER BY id
                """
            )
        for row in pending:
            logger.info("board_reindex catch-up executing task %s", row["id"])
            await self._execute_task(row["id"])

    async def _listen_loop(self) -> None:
        """Main LISTEN loop with reconnection."""
        backoff_ms = 500
        max_backoff_ms = 30000

        while self._running:
            try:
                # Dedicated connection for LISTEN
                self._connection = await asyncpg.connect(self._database_url)
                self._connected_at = datetime.now()
                backoff_ms = 500

                logger.info(f"Connected for LISTEN on '{self._channel}'")

                # Register listener
                await self._connection.add_listener(
                    self._channel,
                    self._on_notification,
                )

                # Keep alive; pick tasks whose scheduled_for has arrived.
                due_ticks = 0
                while self._running and not self._connection.is_closed():
                    await asyncio.sleep(1)
                    due_ticks += 1
                    if due_ticks >= 15:
                        due_ticks = 0
                        await self._pickup_due()

            except asyncio.CancelledError:
                break
            except Exception as e:
                self._connection_failures += 1
                logger.warning(f"LISTEN connection lost (#STP.00000001.CONNFAIL): {e}")

                if self._connection:
                    try:
                        await self._connection.close()
                    except Exception:
                        pass
                    self._connection = None
                    self._connected_at = None

                # Exponential backoff
                wait_time = min(backoff_ms / 1000, max_backoff_ms / 1000)
                logger.info(f"Reconnecting in {wait_time:.1f}s...")
                await asyncio.sleep(wait_time)
                backoff_ms = min(backoff_ms * 2, max_backoff_ms)

    def _on_notification(
        self,
        connection: asyncpg.Connection,
        pid: int,
        channel: str,
        payload: str,
    ) -> None:
        """Handle PostgreSQL notification."""
        logger.debug(f"Received notification: {payload}")
        asyncio.create_task(self._process_notification(payload))

    async def _process_notification(self, payload: str) -> None:
        """Process a notification by picking up and executing the task."""
        try:
            data = json.loads(payload)
            task_id = data.get("id")
            task_type = data.get("task_type")

            if not task_id:
                logger.warning(f"Notification missing task id: {payload}")
                return

            # Leave types we do not own pending. Completing them as
            # #STP.00000003.NOHANDLER starved feed_check → fetch_jobs → tape.
            if task_type not in self._handlers:
                logger.info(
                    "Ignoring notify for '%s' (no STP handler); leaving pending",
                    task_type,
                )
                return

            # Pick up and execute task
            await self._execute_task(task_id)

        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse notification: {e}")
        except Exception as e:
            logger.error(f"Error processing notification: {e}")

    async def _pickup_due(self) -> None:
        """Run owned tasks whose scheduled_for is due (NOTIFY fires at INSERT)."""
        if self._pool is None or not self._handlers:
            return
        owned = list(self._handlers)
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, task_type FROM scheduled_tasks
                 WHERE picked_up_at IS NULL
                   AND completed_at IS NULL
                   AND scheduled_for <= NOW()
                   AND task_type = ANY($1::text[])
                 ORDER BY scheduled_for
                 LIMIT 4
                """,
                owned,
            )
        for r in rows:
            tid = int(r["id"])
            ttype = str(r["task_type"])
            if tid in self._inflight_ids:
                continue
            if ttype in SINGLETON_TASK_TYPES and ttype in self._inflight_types:
                continue
            task = asyncio.create_task(
                self._execute_task(tid),
                name=f"stp-{ttype}-{tid}",
            )
            self._inflight_tasks[tid] = task
            task.add_done_callback(
                lambda _t, i=tid: self._inflight_tasks.pop(i, None)
            )

    async def _execute_task(self, task_id: int) -> None:
        """Pick up and execute a task.

        Connection management: acquire/release around DB operations only,
        never hold a connection during handler execution. Handlers may need
        their own connections from the same pool. The listen loop must not
        await this — LuxCore enrich is minutes.
        """
        async with self._exec_lock:
            if task_id in self._inflight_ids:
                return
            self._inflight_ids.add(task_id)

        owned_type: list[str] = []
        try:
            await self._execute_task_body(task_id, owned_type)
        finally:
            async with self._exec_lock:
                self._inflight_ids.discard(task_id)
                for t in owned_type:
                    self._inflight_types.discard(t)

    async def _execute_task_body(self, task_id: int, owned_type: list[str]) -> None:
        """Claim the row and run the handler.

        Appends the singleton task_type to owned_type when this run owns it
        so the caller can drop the type even if the body raises.
        """
        async with self._pool.acquire() as conn:
            # heartbeat_at = NULL on claim (2026-09-04): a re-claimed row used to
            # inherit the previous attempt's stale heartbeat, so a fresh claim
            # could be a watchdog victim at the very next tick.
            row = await conn.fetchrow(
                """
                UPDATE scheduled_tasks
                SET picked_up_at = NOW(), heartbeat_at = NULL
                WHERE id = $1
                  AND picked_up_at IS NULL
                  AND completed_at IS NULL
                  AND scheduled_for <= NOW()
                RETURNING *
                """,
                task_id,
            )

        if not row:
            logger.debug(f"Task {task_id} already picked up or doesn't exist")
            return

        task = ScheduledTask.from_row(row)
        _sv_publish_task(row, "CLAIMED")
        if task.task_type in SINGLETON_TASK_TYPES:
            defer = False
            async with self._exec_lock:
                if task.task_type in self._inflight_types:
                    defer = True
                else:
                    self._inflight_types.add(task.task_type)
                    owned_type.append(task.task_type)
            if defer:
                logger.info(
                    "Deferring %s task %s; singleton already in flight",
                    task.task_type,
                    task_id,
                )
                await self._release_claim(task_id)
                return

        logger.info(f"Executing task {task_id}: {task.task_type}")

        handler = self._handlers.get(task.task_type)
        if not handler:
            logger.error(
                "Claimed '%s' with no handler; releasing "
                "(#STP.00000003.NOHANDLER)",
                task.task_type,
            )
            await self._release_claim(task_id)
            return

        try:
            result = await handler(task)
            self._tasks_processed += 1
            self._last_task_at = datetime.now()

            result_status = result.get("status", "completed") if isinstance(result, dict) else "completed"
            error_msg = None
            if (
                isinstance(result, dict)
                and result.get("error")
                and result_status not in ("deferred", "yielded", "skipped")
            ):
                error_msg = str(result.get("error"))
                if result_status not in ("failed", "error", "stalled"):
                    result_status = "failed"
            elif result_status in ("failed", "error", "stalled"):
                if isinstance(result, dict):
                    # Blank trailing output lines must not null the error:
                    # a failed ProspectsUpdateFlow (2026-09-02 01:42) ended
                    # with an empty line, error_msg became "" → error=NULL
                    # → every downstream truth check (health cadence
                    # filter, FSM DONE_OK, landing checks) read the failed
                    # flow as a clean success.
                    last_lines = [
                        ln for ln in result.get("last_lines", []) if ln.strip()
                    ]
                    error_msg = (
                        result.get("error")
                        or (last_lines[-1] if last_lines else None)
                        or f"Handler returned status: {result_status}"
                    )
                else:
                    error_msg = f"Handler returned status: {result_status}"
                self._tasks_failed += 1

            async with self._pool.acquire() as conn:
                done_row = await conn.fetchrow(
                    """
                    UPDATE scheduled_tasks
                    SET completed_at = NOW(),
                        result = $2,
                        error = $3
                    WHERE id = $1
                    RETURNING *
                    """,
                    task_id,
                    json.dumps(result),
                    error_msg[:1000] if error_msg else None,
                )

            if error_msg:
                logger.error(f"Task {task_id} handler failed: {error_msg}")
            else:
                logger.info(f"Task {task_id} completed: {result}")
            # Supervision: the terminal state as the row records it. A deferral is
            # a clean row with status='deferred' — the Backlog's slot-0 entry — so
            # the state comes from result.status, never from error alone.
            _sv_publish_task(
                done_row if done_row is not None else {"id": task_id, "task_type": task.task_type},
                {"completed": "COMPLETED", "deferred": "DEFERRED", "failed": "FAILED", "error": "ERROR",
                 "stalled": "STALLED", "yielded": "YIELDED", "skipped": "SKIPPED"}.get(str(result_status), "COMPLETED"),
                reason=str(result.get("reason") or "") if isinstance(result, dict) else "",
            )
            # (2026-09-07) An Airflow-ordered workload carries payload.activity_id:
            # a TERMINAL outcome releases the activity at Signals (the hold sensor
            # completes, the queue configuration is retracted). Read the payload
            # from the RETURNING row — an activity may have been ATTACHED to this
            # row after it was claimed.
            await _coord_release(done_row, task, str(result_status), task_id)

        except Exception as e:
            self._tasks_failed += 1
            error_msg = str(e)
            logger.error(f"Task {task_id} failed (#STP.00000002.TASKFAIL): {e}")

            async with self._pool.acquire() as conn:
                done_row = await conn.fetchrow(
                    """
                    UPDATE scheduled_tasks
                    SET completed_at = NOW(),
                        error = $2
                    WHERE id = $1
                    RETURNING *
                    """,
                    task_id,
                    error_msg[:1000],
                )
            _sv_publish_task(done_row if done_row is not None else {"id": task_id, "task_type": task.task_type}, "ERROR", error=error_msg[:300])
            await _coord_release(done_row, task, "error", task_id)

    async def _mark_task_error(self, task_id: int, error: str) -> None:
        """Mark a task as failed with error."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE scheduled_tasks
                SET completed_at = NOW(),
                    error = $2
                WHERE id = $1
                """,
                task_id,
                error[:1000],
            )

    async def _release_claim(self, task_id: int) -> None:
        """Drop a mistaken claim so the owning daemon can pick the row up."""
        if self._pool is None:
            return
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE scheduled_tasks
                   SET picked_up_at = NULL, heartbeat_at = NULL
                 WHERE id = $1
                   AND completed_at IS NULL
                RETURNING *
                """,
                task_id,
            )
        if row is not None:
            _sv_publish_task(row, "RESET", reason="released")

    async def _health_check_loop(self) -> None:
        """Periodic health check."""
        while self._running:
            try:
                await asyncio.sleep(30)

                if self._connection and not self._connection.is_closed():
                    await self._connection.fetchval("SELECT 1")
                    logger.debug("LISTEN health check OK")

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"Health check failed: {e}")
                if self._connection:
                    try:
                        await self._connection.close()
                    except Exception:
                        pass
                    self._connection = None
