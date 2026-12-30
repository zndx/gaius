"""Root-disk reclaim is one Airflow workload that runs on the host."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from gaius.engine.services import disk_reclaim as reclaim
from gaius.engine.services import workload_catalog as wc


def test_disk_reclaim_is_airflow_only() -> None:
    entry = wc.entry_for("disk_reclaim")
    assert entry is not None
    assert entry.enabled and entry.source == "airflow"
    assert entry.runner == wc.RUNNER_TASK
    assert not entry.pg_cron_active and entry.pg_cron_job == ""
    assert entry.cron == "40 4,16 * * *"
    assert wc.airflow_dag_id(entry) == "gaius_disk_reclaim"
    assert wc.claims_for("disk_reclaim") == []


def test_reclaim_runs_the_host_script(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = tmp_path / "scripts"
    script.mkdir()
    (script / "disk_reclaim.sh").write_text("#!/bin/bash\necho disk reclaim ok\n", encoding="utf-8")
    seen: dict[str, object] = {}

    def _run(argv, **kwargs):  # type: ignore[no-untyped-def]
        seen["argv"] = argv
        seen["cwd"] = kwargs["cwd"]
        return subprocess.CompletedProcess(argv, 0, stdout="disk reclaim ok\n", stderr="")

    monkeypatch.setattr(reclaim.subprocess, "run", _run)
    monkeypatch.setattr(reclaim, "root_envelope_ok", lambda path="/": (True, "/ free 40.0Gi"))
    out = reclaim.reclaim_disk(tmp_path)
    assert out["status"] == "completed"
    assert seen["argv"] == ["bash", str(script / "disk_reclaim.sh")]
    assert seen["cwd"] == str(tmp_path)


def test_reclaim_fails_when_the_floor_is_still_breached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = tmp_path / "scripts"
    script.mkdir()
    (script / "disk_reclaim.sh").write_text("#!/bin/bash\necho disk reclaim ok\n", encoding="utf-8")

    def _run(argv, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(argv, 0, stdout="0 store paths deleted\n", stderr="")

    monkeypatch.setattr(reclaim.subprocess, "run", _run)
    monkeypatch.setattr(
        reclaim, "root_envelope_ok", lambda path="/": (False, "/ free 14.0Gi (94% used)")
    )
    with pytest.raises(RuntimeError, match="DISKGC"):
        reclaim.reclaim_disk(tmp_path)
