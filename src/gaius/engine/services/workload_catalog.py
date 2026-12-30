"""The gaius WORKLOAD CATALOGUE — every scheduled class this engine runs, with
the cadence, the way it is enqueued, its YuniKorn queue configuration and its
ordering, in one place.

Doctrine (user, 2026-09-07): "With workloads being synced from every project
soon, we need reliable ordering with associated YK configurations Signals (the
engine) can pick up and apply to YK for the duration of the scheduled active
workflow, be it Metaflow or otherwise, including the interactive workflow
defined today for agent-rtc from Hermes."

Three consumers read this catalogue:

- ``ServerQuery kind=SCHEDULES`` publishes it on this engine's own face
  (``schedule_hints()`` → ``zndx.engine.v1.ScheduleHint`` per entry).
- ``services.workload_sync`` SUBMITS it to Signals
  (``Scheduler/SyncWorkloads``, replace = the whole truth) so Signals
  materialises one Airflow DAG per enabled entry whose runs are Activities
  asserting ``claims`` for exactly the run's duration.
- ``services.coordination`` starts ANY catalogued kind when it sees this
  engine's own Activity of that kind in force — ``task_type``, ``payload`` and
  ``gate_sql`` are pg_cron's enqueue VERBATIM, so an Airflow-declared run and a
  cron-declared run are the same workload to the processor.

The entries mirror ``cron.job`` (the live enqueuers) — ``tests/engine/
test_workload_catalog.py`` holds them to the migrations. Claims come from the
declared intents in ``config/supervision/gaius.textproto`` (the same
precedence ``queue_share.share_for_class`` uses at admission), else from the
kind's resource class occupancy.

``enabled`` entries are the classes whose schedule lives in the Signals
Airflow. Airflow schedules Metaflow execution. The entry's ``claims`` are
the YuniKorn configuration, and Signals asserts them for the run. Gaius
does not apply a sentinel for that run. ``article_curate`` (pg_cron retired
2026-09-07 03:16); the AGENDA PRODUCERS — the four publish slots,
``prospects_check``, ``prospects_update`` (the Metaflow run after the
check), ``cognition_cycle``, ``weekly_signals_summary`` — whose Airflow
runs end with an Asset event that INITIATES ``agenda_brief``; and since
2026-09-12 ``ambient_synthesis`` and ``fmp_roll`` (pg_cron twins were still
launching Metaflow while the DAGs sat paused, so GPU burn had no Airflow
run). ``agenda_brief`` is asset-scheduled
``after`` ANY producer (``after_mode="any"``) and on the day rollover (``cron``):
time OR assets. Every other entry is catalogued so the whole procession is
visible in Airflow (materialised PAUSED) before it migrates by flipping
``enabled`` — one class at a time, pg_cron retired once the Airflow path has
proven a run. While a producer's pg_cron job is still active the watcher
ATTACHES the Airflow run to pg_cron's row of the same class and payload
(``services.coordination``) instead of running it twice.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

PEER = "gaius"
TIMEZONE = "UTC"

# Fibonacci-hour outer bounds for ONE run (the Airflow sensor's timeout base).
H1 = 1 * 3600
H2 = 2 * 3600
H3 = 3 * 3600
H5 = 5 * 3600

RUNNER_METAFLOW = "metaflow"
RUNNER_TASK = "task"

# ScheduleHint.after_mode (protocol ce31d5d): how `after` schedules the entry.
AFTER_ALL = "all"   # every named workload must end since the last run (Airflow AssetAll) — default
AFTER_ANY = "any"   # any one ending runs it (AssetAny); with `cron`, time OR assets

# The classes whose completed runs write Agenda items — `agenda_brief` follows
# ANY of them. prospects_update is the Metaflow run Airflow starts after
# prospects_check; its ended Asset refreshes the brief with the new synthesis.
AGENDA_PRODUCERS: tuple[str, ...] = (
    "task.publish_cards_predawn",
    "task.publish_cards_morning",
    "task.publish_cards_afternoon",
    "task.publish_cards_evening",
    "task.prospects_check",
    "task.prospects_update",
    "task.cognition_cycle",
    "task.weekly_signals_summary",
)


@dataclass(frozen=True)
class WorkloadEntry:
    """One scheduled class as pg_cron enqueues it, plus its Airflow shape."""

    kind: str                       # activity kind (unique in the catalogue)
    task_type: str                  # scheduled_tasks.task_type the processor runs
    payload: dict[str, Any]         # pg_cron payload VERBATIM
    cron: str                       # pg_cron schedule (UTC)
    description: str
    gate_sql: str | None = None     # pg_cron WHERE predicate, as a SELECT (None = unconditional)
    singleton: bool = False         # pg_cron guards with NOT EXISTS (one live row per class)
    runner: str = RUNNER_TASK
    horizon_s: int = H2
    after: tuple[str, ...] = ()     # catalogue ids this workload follows (Asset-scheduled)
    after_mode: str = AFTER_ALL     # "all" | "any" — how `after` schedules it (see AFTER_*)
    timezone: str = ""              # IANA zone for `cron` ("" → TIMEZONE); agenda_brief speaks the operator's
    enabled: bool = False           # True = its schedule lives in the Signals Airflow
    airflow_dag_id: str = ""        # "" → Signals assigns <peer>_<kind>
    pg_cron_job: str = ""           # the enqueuer's jobname (retired once Airflow proves a run)
    pg_cron_active: bool = True
    precludes: tuple[str, ...] = ()
    postures: dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"task.{self.kind}"

    @property
    def source(self) -> str:
        return "airflow" if self.enabled else "pg_cron"


WORKLOAD_CATALOG: tuple[WorkloadEntry, ...] = (
    WorkloadEntry(
        kind="article_curate", task_type="article_curate",
        payload={"check_cooldown": True}, cron="7 9 * * *",
        gate_sql="SELECT collections.should_run_curation()",
        runner=RUNNER_METAFLOW, horizon_s=H5,
        description="daily article curation (Brave + arXiv, goggle) — extract floor while docling runs",
        enabled=True, airflow_dag_id="gaius_article_curate", pg_cron_job="article-curate-daily",
        pg_cron_active=False,  # retired 2026-09-07 03:16 after the first full Airflow-ordered run
    ),
    WorkloadEntry(
        kind="ambient_synthesis", task_type="ambient_synthesis", payload={}, cron="*/20 * * * *",
        singleton=True, runner=RUNNER_METAFLOW, horizon_s=H1,
        description="ambient synthesis (HN fetch → compact → synthesize on thinking; shared embedding claim)",
        enabled=True, airflow_dag_id="gaius_ambient_synthesis", pg_cron_job="ambient-synthesis",
        pg_cron_active=False,  # Airflow hub 2026-09-12; pg_cron hid GPU burn from the hub
    ),
    WorkloadEntry(
        kind="fmp_roll", task_type="fmp_roll", payload={}, cron="7,37 * * * *",
        singleton=True, runner=RUNNER_METAFLOW, horizon_s=H3,
        description="FMP market buffer roll (rate-metered API; compaction on thinking)",
        enabled=True, airflow_dag_id="gaius_fmp_roll", pg_cron_job="fmp-roll",
        pg_cron_active=False,  # Airflow hub 2026-09-12; pg_cron hid GPU burn from the hub
    ),
    WorkloadEntry(
        kind="clt_skos_admit", task_type="clt_skos_admit", payload={}, cron="*/15 * * * *",
        gate_sql="SELECT public.should_run_clt_skos('admit')", runner=RUNNER_METAFLOW, horizon_s=H1,
        description="CLT/SKOS admit tick (light leaf probe)", pg_cron_job="clt-skos-admit",
    ),
    WorkloadEntry(
        kind="clt_skos_label", task_type="clt_skos_label", payload={}, cron="*/15 * * * *",
        gate_sql="SELECT public.should_run_clt_skos('label')", runner=RUNNER_METAFLOW, horizon_s=H1,
        after=("task.clt_skos_admit",),
        description="CLT/SKOS label tick — follows the admit tick", pg_cron_job="clt-skos-label",
    ),
    WorkloadEntry(
        kind="feature_probe", task_type="feature_probe", payload={"gpu_index": 4}, cron="*/5 * * * *",
        singleton=True, horizon_s=H1,
        description="CLT feature probe (gates the CLT worker's light admission)", pg_cron_job="feature-probe",
    ),
    WorkloadEntry(
        kind="board_reindex", task_type="board_reindex", payload={}, cron="* * * * *",
        gate_sql="SELECT meta.should_run_board_reindex()", singleton=True, horizon_s=H1,
        description="board reindex (per-minute, gated)", pg_cron_job="board-reindex",
    ),
    WorkloadEntry(
        kind="tier_settle", task_type="tier_settle", payload={"product": "signal"}, cron="20 * * * *",
        singleton=True, horizon_s=H1,
        description="hourly THS settle of the signal product (Kudu → HDF5 → RustFS → Iceberg)",
        pg_cron_job="tier-settle-signal",
    ),
    WorkloadEntry(
        kind="theta_cycle", task_type="theta_cycle", payload={}, cron="0 6 * * 1",
        singleton=True, runner=RUNNER_METAFLOW, horizon_s=H5,
        description="Previous-week consolidation: encode thoughts, CLT+MaxSim novel TBox pairs, BERTSubs Intra, KG",
        enabled=True, airflow_dag_id="gaius_theta_cycle",
        pg_cron_job="theta-weekly-consolidation", pg_cron_active=False,
    ),
    WorkloadEntry(
        kind="engine_audit", task_type="engine_audit", payload={}, cron="30 * * * *", horizon_s=H1,
        description="hourly engine audit", pg_cron_job="engine-audit-hourly",
    ),
    WorkloadEntry(
        kind="heuristic_triage", task_type="heuristic_triage", payload={"limit": 100}, cron="5 * * * *",
        horizon_s=H1, description="hourly heuristic triage", pg_cron_job="heuristic-triage-hourly",
    ),
    WorkloadEntry(
        kind="llm_triage", task_type="llm_triage", payload={"limit": 50}, cron="35 0,4,8,12,16,20 * * *",
        horizon_s=H2, description="LLM triage (4 h anchors, on thinking)", pg_cron_job="llm-triage-periodic",
    ),
    WorkloadEntry(
        kind="content_processing", task_type="content_processing", payload={"limit": 30}, cron="45 */2 * * *",
        horizon_s=H2, description="content processing (2 h cadence)", pg_cron_job="content-processing",
    ),
    WorkloadEntry(
        kind="cognition_cycle", task_type="cognition_cycle", payload={"trigger": "scheduled"},
        cron="43 0,4,8,12,16,20 * * *", horizon_s=H2,
        description="cognition cycle (4 h Airflow anchors; writes thoughts + thoughts brief) — agenda producer",
        enabled=True, airflow_dag_id="gaius_cognition_cycle", pg_cron_job="cognition-periodic",
        pg_cron_active=False,  # Airflow proven 2026-09-08/09 (released scheduled__ runs)
    ),
    WorkloadEntry(
        # Asset-scheduled: Airflow initiates a run when ANY agenda producer's run
        # ends (after_mode=any) and at the day rollover (cron, operator's zone) —
        # time OR assets. Its 4 h pg_cron enqueuer was deactivated 2026-09-07.
        kind="agenda_brief", task_type="agenda_brief", payload={}, cron="5 0 * * *",
        after=AGENDA_PRODUCERS, after_mode=AFTER_ANY, timezone="operator",
        singleton=True, horizon_s=H1,
        description="agenda brief — refreshed whenever a producer ends, and at the day rollover",
        enabled=True, airflow_dag_id="gaius_agenda_brief", pg_cron_job="agenda-brief",
        pg_cron_active=False,  # Airflow initiates it (2026-09-07); the 4 h job '13 1,5,9,13,17,21' is inactive
    ),
    WorkloadEntry(
        kind="feed_check", task_type="feed_check", payload={}, cron="17 */4 * * *", horizon_s=H2,
        description="feed check (pg_cron jitters up to 30 min)", pg_cron_job="check-due-fetches",
    ),
    WorkloadEntry(
        kind="objective_verify", task_type="objective_verify", payload={}, cron="38 1,7,13,19 * * *",
        horizon_s=H5, description="objective verification (6 h; judged verdicts run long)",
        pg_cron_job="objective-verify",
    ),
    # The four publish slots share ONE task_type; the payload's `slot` is what
    # tells them apart — the watcher's attach is keyed on it.
    WorkloadEntry(
        kind="publish_cards_predawn", task_type="publish_cards", payload={"count": 3, "slot": "predawn"},
        cron="0 12 * * *", horizon_s=H5, description="publish slot predawn (3 cards) — agenda producer",
        enabled=True, airflow_dag_id="gaius_publish_cards_predawn", pg_cron_job="publish-cards-predawn",
        pg_cron_active=False,  # Airflow hub 2026-09-11; WatchActivities restored
    ),
    WorkloadEntry(
        kind="publish_cards_morning", task_type="publish_cards", payload={"count": 1, "slot": "morning"},
        cron="0 17 * * *", horizon_s=H5, description="publish slot morning — agenda producer",
        enabled=True, airflow_dag_id="gaius_publish_cards_morning", pg_cron_job="publish-cards-morning",
        pg_cron_active=False,
    ),
    WorkloadEntry(
        kind="publish_cards_afternoon", task_type="publish_cards", payload={"count": 1, "slot": "afternoon"},
        cron="0 21 * * *", horizon_s=H5, description="publish slot afternoon — agenda producer",
        enabled=True, airflow_dag_id="gaius_publish_cards_afternoon", pg_cron_job="publish-cards-afternoon",
        pg_cron_active=False,
    ),
    WorkloadEntry(
        kind="publish_cards_evening", task_type="publish_cards", payload={"count": 1, "slot": "evening"},
        cron="0 2 * * *", horizon_s=H5, description="publish slot evening — agenda producer",
        enabled=True, airflow_dag_id="gaius_publish_cards_evening", pg_cron_job="publish-cards-evening",
        pg_cron_active=False,
    ),
    WorkloadEntry(
        kind="prospects_check", task_type="prospects_check", payload={}, cron="0 7 * * *",
        gate_sql="SELECT meta.should_run_prospects_check()", runner=RUNNER_TASK, horizon_s=H3,
        description="daily prospects check — records the symbol set; Airflow then starts prospects_update",
        enabled=True, airflow_dag_id="gaius_prospects_check", pg_cron_job="prospects-daily-check",
        pg_cron_active=False,  # Airflow orders the check; the update DAG follows it
    ),
    WorkloadEntry(
        # Asset-scheduled on the check's ended Asset. wire_cron drops the
        # daily stamp so the DAG does not also fire at 07:00 on its own.
        kind="prospects_update", task_type="prospects_update", payload={},
        cron="0 7 * * *", after=("task.prospects_check",),
        runner=RUNNER_METAFLOW, horizon_s=H3,
        description=(
            "ProspectsUpdateFlow. Airflow starts it when prospects_check ends. "
            "Signals asserts the extract claim for that run."
        ),
        enabled=True, airflow_dag_id="gaius_prospects_update",
        pg_cron_active=False,
    ),
    WorkloadEntry(
        kind="content_diversity_check", task_type="content_diversity_check", payload={}, cron="0 6,18 * * *",
        horizon_s=H2, description="content diversity check", pg_cron_job="content-diversity-check",
    ),
    WorkloadEntry(
        kind="content_summarization", task_type="content_summarization", payload={"batch_size": 20},
        cron="0 5 * * 1,4", horizon_s=H3, description="content summarization (Mon/Thu)",
        pg_cron_job="content-summarization-biweekly",
    ),
    WorkloadEntry(
        kind="weekly_summary", task_type="weekly_summary", payload={"use_llm": True, "write_to_kb": True},
        cron="0 20 * * 0", runner=RUNNER_METAFLOW, horizon_s=H3, description="weekly summary flow",
        pg_cron_job="weekly-summary",
    ),
    WorkloadEntry(
        kind="weekly_signals_summary", task_type="weekly_signals_summary", payload={"previous": False},
        cron="0 6 * * 5", timezone="America/Denver",
        gate_sql="SELECT meta.should_run_weekly_signals_summary()", singleton=True,
        horizon_s=H3, description="weekly Signals summary (Friday 06:00 America/Denver) — agenda producer",
        enabled=True, airflow_dag_id="gaius_weekly_signals_summary", pg_cron_job="weekly-signals-summary",
        pg_cron_active=False,
    ),
    WorkloadEntry(
        kind="evolution_cycle", task_type="evolution_cycle",
        payload={"agents": ["leader", "risk", "critic", "opportunity", "domain"], "num_items": 10, "source": "weekly_scheduled"},
        cron="0 3 * * 0", horizon_s=H5, description="weekly evolution cycle", pg_cron_job="evolution-weekly",
    ),
    WorkloadEntry(
        kind="research_processing", task_type="research_processing", payload={}, cron="30 4 * * 0",
        horizon_s=H3, description="weekly research processing", pg_cron_job="research-processing-weekly",
    ),
    WorkloadEntry(
        kind="tda_computation", task_type="tda_computation", payload={}, cron="0 6 * * 1,4",
        horizon_s=H3, description="TDA computation (Mon/Thu)", pg_cron_job="tda-biweekly",
    ),
    WorkloadEntry(
        kind="metaagent_audit", task_type="metaagent_audit", payload={"scope": "full", "use_remote_llm": True},
        cron="0 5 * * 1", horizon_s=H3, description="weekly metaagent audit", pg_cron_job="metaagent-weekly-audit",
    ),
    WorkloadEntry(
        kind="metabase_sync", task_type="metabase_sync", payload={"full_refresh": False}, cron="0 * * * *",
        horizon_s=H1, description="hourly Metabase sync (pg_cron job inactive)",
        pg_cron_job="metabase-hourly-sync", pg_cron_active=False,
    ),
    WorkloadEntry(
        kind="task_ideation", task_type="task_ideation", payload={"max_concepts": 5, "novelty_threshold": 0.4},
        cron="0 2 1 * *", horizon_s=H3, description="monthly task ideation", pg_cron_job="task-ideation-monthly",
    ),
    WorkloadEntry(
        kind="held_out_refresh", task_type="held_out_refresh", payload={"sample_size": 100}, cron="0 3 1 1,4,7,10 *",
        horizon_s=H3, description="quarterly held-out refresh", pg_cron_job="held-out-refresh-quarterly",
    ),
    WorkloadEntry(
        kind="model_merge", task_type="model_merge", payload={"agents": None}, cron="0 4 1 1,4,7,10 *",
        horizon_s=H5, description="quarterly model merge", pg_cron_job="model-merge-quarterly",
    ),
    # Paused on purpose. Enabling it would materialise a DAG and, once unpaused,
    # Airflow would create a run for an interval already past. The briefing
    # is a catalog plus formulas until the first six views have been run
    # against stored bars. Options are not part of this workload.
    WorkloadEntry(
        kind="market_briefing",
        task_type="market_briefing",
        payload={},
        cron="30 12 * * 1-5",
        singleton=True,
        runner=RUNNER_METAFLOW,
        horizon_s=H2,
        description=(
            "Market-to-valuation briefing. Not scheduled. "
            "Options quotes are not an FMP adapter."
        ),
        enabled=False,
        airflow_dag_id="gaius_market_briefing",
        pg_cron_active=False,
    ),
    # The Kudu Java client re-reads /tmp/krb5cc_impala. ticket_lifetime is 24h.
    # Airflow is the only clock — no pg_cron job and no resident loop.
    WorkloadEntry(
        kind="impala_krb_renew",
        task_type="impala_krb_renew",
        payload={},
        cron="20 */8 * * *",
        singleton=True,
        runner=RUNNER_TASK,
        horizon_s=H1,
        description="Refresh the Impala Kudu client ticket cache from impala.keytab",
        enabled=True,
        airflow_dag_id="gaius_impala_krb_renew",
        pg_cron_active=False,
    ),
    # Root disk. Kubelet DiskPressure unschedules Airflow, so this class
    # has to run on the host. Twice a day, before the store fills the node.
    WorkloadEntry(
        kind="portfolio_cycle",
        task_type="portfolio_cycle",
        payload={},
        cron="15 22 * * 1-5",
        singleton=True,
        runner=RUNNER_TASK,
        horizon_s=H2,
        description=(
            "Paper book from the live FMP tape and cognition views: "
            "basis points, cost band, price as-of, on the Agenda"
        ),
        pg_cron_job="portfolio-cycle",
        pg_cron_active=True,
    ),
    WorkloadEntry(
        kind="disk_reclaim",
        task_type="disk_reclaim",
        payload={},
        cron="40 4,16 * * *",
        singleton=True,
        runner=RUNNER_TASK,
        horizon_s=H1,
        description="nix-collect-garbage and uv cache clean on the host root disk",
        enabled=True,
        airflow_dag_id="gaius_disk_reclaim",
        pg_cron_active=False,
    ),
)

_BY_KIND: dict[str, WorkloadEntry] = {e.kind: e for e in WORKLOAD_CATALOG}
_BY_ID: dict[str, WorkloadEntry] = {e.id: e for e in WORKLOAD_CATALOG}


def entry_for(kind: str) -> WorkloadEntry | None:
    """The catalogue entry for an activity kind (or a catalogue id)."""
    k = str(kind or "")
    return _BY_KIND.get(k) or _BY_ID.get(k)


def entries() -> tuple[WorkloadEntry, ...]:
    return WORKLOAD_CATALOG


def enabled_entries() -> list[WorkloadEntry]:
    return [e for e in WORKLOAD_CATALOG if e.enabled]


def airflow_dag_id(entry: WorkloadEntry) -> str:
    return entry.airflow_dag_id or f"{PEER}_{entry.kind}"


# ── claims: the workload's YuniKorn queue configuration ──────────────────────
def claims_for(kind: str) -> list[dict[str, Any]]:
    """[{leaf, gpu}] Signals asserts for the whole activity.

    The run's own workload is its identity token (prospects-update on
    extract for the whole ProspectsUpdateFlow). A phase that borrows
    another workload — analyze borrowing the shared embedding seat — is
    not an activity floor. The processor emits that intent when the step
    starts. When the owner declares no workload of its own name, every
    declared intent counts (ambient's embedding seat). No declared
    intents falls through to the kind's resource class. Zero-GPU classes
    carry no claims."""
    entry = entry_for(kind)
    if entry is None:
        return []
    owner = entry.task_type.replace("_", "-")
    out: dict[str, int] = {}
    try:
        from gaius.engine.supervision_spec import load_spec

        spec = load_spec()
    except Exception:  # noqa: BLE001 — the instance's problems are logged by the loader
        spec = None
    if spec is not None:
        by_owner = getattr(spec, "_by_owner", {}) or {}
        grouped = by_owner.get(owner) or {}
        own = {
            workload: intents
            for workload, intents in grouped.items()
            if str(workload).replace("_", "-") == owner
        }
        chosen = own or grouped
        for _workload, intents in chosen.items():
            best = max(intents, key=lambda i: (int(i.floor), int(i.priority)))
            leaf = str(best.leaf)
            out[leaf] = max(out.get(leaf, 0), int(best.floor))
    if not out:
        try:
            from gaius.engine.sentinel_claim import resource_class_for

            rc = resource_class_for(entry.task_type)
            if int(rc.gpu_tokens) > 0:
                out[str(rc.queue)] = int(rc.gpu_tokens)
        except Exception:  # noqa: BLE001 — no resource class ⇒ no GPU occupancy
            pass
    return [{"leaf": leaf, "gpu": gpu} for leaf, gpu in sorted(out.items())]


# ── wire ─────────────────────────────────────────────────────────────────────
def timezone_for(entry: WorkloadEntry) -> str:
    """The IANA zone the entry's `cron` is read in. "operator" resolves to the
    zone the Agenda speaks (GAIUS_AGENDA_TZ → instance attr → UTC), so the day
    rollover of `agenda_brief` is the operator's midnight, not UTC's."""
    tz = (entry.timezone or "").strip()
    if not tz:
        return TIMEZONE
    if tz == "operator":
        from gaius.engine.services.agenda_brief import operator_timezone

        return operator_timezone()
    return tz


def wire_cron(entry: WorkloadEntry) -> str:
    """The cron the DAG is given. A plain `after` entry (mode all, e.g.
    clt_skos_label) is ASSET-scheduled only: its pg_cron cadence stays on the
    entry as the migration record — Signals refuses cron+after without a mode.
    An `after_mode=any` entry MAY carry a cron too: time OR assets."""
    if entry.after and entry.after_mode == AFTER_ALL:
        return ""
    return entry.cron


def to_hint(entry: WorkloadEntry) -> Any:
    from gaius.engine.generated.zndx.engine.v1 import engine_pb2 as zpb

    hint = zpb.ScheduleHint(
        id=entry.id,
        cron=wire_cron(entry),
        airflow_dag_id=airflow_dag_id(entry),
        source=entry.source,
        enabled=bool(entry.enabled),
        kind=entry.kind,
        precludes=list(entry.precludes),
        horizon_s=int(entry.horizon_s),
        after=list(entry.after),
        after_mode=entry.after_mode if entry.after else "",
        timezone=timezone_for(entry),
        description=entry.description,
        runner=entry.runner,
    )
    for c in claims_for(entry.kind):
        hint.claims.add(leaf=str(c["leaf"]), gpu=int(c["gpu"]))
    for k, v in entry.postures.items():
        hint.postures[str(k)] = str(v)
    return hint


def schedule_hints() -> list[Any]:
    """ServerQuery kind=SCHEDULES: the whole catalogue, every field filled."""
    return [to_hint(e) for e in WORKLOAD_CATALOG]


def as_dict(entry: WorkloadEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "kind": entry.kind,
        "task_type": entry.task_type,
        "payload": dict(entry.payload),
        "gate_sql": entry.gate_sql,
        "cron": entry.cron,
        "wire_cron": wire_cron(entry),
        "timezone": timezone_for(entry),
        "runner": entry.runner,
        "horizon_s": int(entry.horizon_s),
        "after": list(entry.after),
        "after_mode": entry.after_mode if entry.after else "",
        "claims": claims_for(entry.kind),
        "enabled": bool(entry.enabled),
        "source": entry.source,
        "airflow_dag_id": airflow_dag_id(entry),
        "pg_cron_job": entry.pg_cron_job,
        "pg_cron_active": bool(entry.pg_cron_active),
        "description": entry.description,
    }


def payload_json(entry: WorkloadEntry) -> str:
    return json.dumps(entry.payload, sort_keys=True)
