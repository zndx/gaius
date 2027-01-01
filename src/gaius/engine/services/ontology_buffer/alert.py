"""Tell subscription Overwatch when a harvest cycle does not consolidate.

The judge is grok. It does not forge the buffer. A missing judge is recorded
and the cycle stays failed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gaius.engine.services.ontology_buffer.models import GURU_NOCONSOLIDATE

OBJECTIVE_NAME = "buffer_consolidation"
TRIGGER = "buffer_consolidation"
SCOPE = "objective:buffer_consolidation"
SOURCE_HARVEST = "engine.harvest"
WAVE_REL = Path("current/aperture/wave.json")

OBJECTIVE_TEXT = (
    "Each harvest cycle, the prime-agent session expresses its understanding "
    "of the raw content buffers as observations, as many as the slice warrants, "
    "and consolidates them into a schema HermiT accepts. "
    "Java and HermiT are provided by devenv. "
    "A cycle that does not produce that result means the session construction "
    "and/or this objective need refinement. "
    "Subscription grok is alerted to that refinement and does not forge the buffer."
)


def wave_path(root: Path) -> Path:
    return root / WAVE_REL


def activity_trace(root: Path) -> str:
    """The forge activity log, whole. This is the prime-agent session trace."""
    path = root / "current" / "aperture" / "forge" / "activity.md"
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def record_framing(root: Path, framing: dict[str, Any]) -> Path:
    """Keep the latest opening-prompt delta where the next forge session starts."""
    from datetime import datetime, timezone

    folder = root / "current" / "aperture" / "framing"
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["# Overwatch framing", ""]
    for heading in ("blind", "add", "drop"):
        lines.append(f"## {heading.title()}")
        for item in framing.get(heading) or []:
            lines.append(f"- {item}")
        lines.append("")
    body = "\n".join(lines)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (folder / f"{stamp}.md").write_text(body, encoding="utf-8")
    latest = folder / "latest.md"
    latest.write_text(body, encoding="utf-8")
    return latest


def opening_additions(forge: Path) -> str:
    """Sentences Overwatch said to put at the top of the next prime-agent opening."""
    path = forge.parent / "framing" / "latest.md"
    if not path.is_file():
        return ""
    additions: list[str] = []
    in_add = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_add = line.strip() == "## Add"
            continue
        if in_add and line.startswith("- "):
            additions.append(line[2:].strip())
    if not additions:
        return ""
    block = "Prior Overwatch framing, already decided:\n" + "\n".join(
        f"- {item}" for item in additions
    )
    return block[:1500]


def judge_snapshot(root: Path) -> str:
    """A map of the activity log. The log itself is a tool, not this string."""
    from gaius.engine.services.ontology_buffer.trace import load_events

    trace = activity_trace(root)
    if not trace:
        return ""
    events = load_events(root)
    return (
        "The prime-agent activity log is a resource, not this prompt. "
        f"It is {len(trace)} characters and {len(events)} events. "
        "Use trace_outline, trace_search, and trace_read on the forge-trace connection. "
        "trace_read returns one whole event. Do not expect the log in this message."
    )


def write_wave(root: Path, record: dict[str, Any]) -> None:
    path = wave_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, default=str, indent=2) + "\n", encoding="utf-8")


def load_wave(root: Path) -> dict[str, Any]:
    path = wave_path(root)
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def gates_for(root: Path, record: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Gates on the surfaced observations and the HermiT-accepted schema."""
    saved = load_wave(root) if record is None else record
    status = saved.get("status")
    admitted = int(saved.get("admitted") or 0)
    names = list(saved.get("observations") or [])
    ready = status == "observed" and admitted >= 1 and bool(names) and _observations_ready(root, names)
    detail = str(saved.get("detail") or OBJECTIVE_TEXT)
    if saved.get("judge_status") == "verdict":
        detail = f"{detail}\njudge FINAL CALL"
    guru = str(saved.get("guru") or "")
    expressed = {
        "gate": "expressed",
        "verdict": "pass" if ready else "fail",
        "evidence": detail if ready else f"{detail}\n{guru}".strip(),
    }
    if not ready:
        return [
            expressed,
            {
                "gate": "validated",
                "verdict": "fail",
                "evidence": guru or GURU_NOCONSOLIDATE,
            },
        ]
    try:
        _validate(root, admitted)
    except Exception as exc:
        return [
            expressed,
            {"gate": "validated", "verdict": "fail", "evidence": str(exc)},
        ]
    return [
        expressed,
        {
            "gate": "validated",
            "verdict": "pass",
            "evidence": f"HermiT accepted {admitted} individuals",
        },
    ]


def _observations_ready(root: Path, names: list[str]) -> bool:
    from gaius.engine.services.ontology_buffer.forge import observation_ready

    for name in names:
        path = root / name
        if not path.is_file() or not observation_ready(path):
            return False
    return True


def _validate(root: Path, admitted: int) -> None:
    from gaius.engine.services.ontology_buffer.forge import FORGE_REL, observation_files, read_schema, _menu
    from gaius.engine.services.ontology_buffer.hermit import hermit_reasoner

    forge = root / FORGE_REL
    from gaius.engine.services.ontology_buffer.ground import live_labels

    instances, _bad = read_schema(forge, _menu(forge), known=live_labels())
    if len(instances) < 1 or len(observation_files(forge)) < 1:
        raise RuntimeError(GURU_NOCONSOLIDATE)
    if len(instances) < admitted:
        raise RuntimeError(
            f"{GURU_NOCONSOLIDATE}\n  schema holds {len(instances)} of {admitted} admitted individuals"
        )
    hermit_reasoner(instances)


async def record_outcome(pool: Any, root: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Write the objective row for this cycle. No judge on a consolidation that held."""
    write_wave(root, record)
    if pool is None:
        return {"recorded": False}
    from gaius.engine.services.objective_service import OBJECTIVES, ObjectiveService

    return await ObjectiveService(pool)._record(OBJECTIVES[OBJECTIVE_NAME], gates_for(root, record))


async def alert_failed_wave(pool: Any, root: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Consult subscription grok and record the failed objective.

    The wave file is written before the consult so a judge outage still leaves
    the failure where the verifier and Nautilus can see it.
    """
    if pool is None:
        raise RuntimeError(
            f"{GURU_NOCONSOLIDATE}\n  no database pool to alert Overwatch"
        )
    write_wave(root, record)
    from gaius.engine.services.objective_service import OBJECTIVES, ObjectiveService
    from gaius.engine.services.overwatch_events import record_trigger
    from gaius.engine.services.overwatch_judge import get_judge

    consulted = await record_trigger(
        pool,
        get_judge(),
        trigger=TRIGGER,
        scope=SCOPE,
        detail=str(record.get("detail") or OBJECTIVE_TEXT),
        evidence={k: v for k, v in record.items() if k != "detail"},
        snapshot_markdown=judge_snapshot(root) or str(record.get("detail") or OBJECTIVE_TEXT),
        ledger_report=[],
        consult=True,
        source=SOURCE_HARVEST,
    )
    record = dict(record)
    record["judge_status"] = consulted.get("judge_status")
    verdict = consulted.get("judge_verdict") or {}
    if verdict:
        record["judge_action"] = verdict.get("recommended_action")
        framing = verdict.get("framing")
        if isinstance(framing, dict):
            record_framing(root, framing)
            record["framing"] = framing
    write_wave(root, record)
    recorded = await ObjectiveService(pool)._record(
        OBJECTIVES[OBJECTIVE_NAME], gates_for(root, record)
    )
    return {"consulted": consulted, "objective": recorded, "judge_status": record.get("judge_status")}
