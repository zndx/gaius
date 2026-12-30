"""One reclaim of the root disk so kubelet can leave DiskPressure.

``nix-collect-garbage -d`` and ``uv cache clean`` run on this host. Airflow
is the usual clock (``gaius_disk_reclaim``). When Airflow itself is evicted
the host engine calls the same script before refusing a child. A pod cannot
see the Nix store.

Success is the settle envelope: at least 32 GiB free on ``/`` and under
98% used. A script that deletes nothing while the floor is still breached
is ``#ND.00000001.DISKGC``, not a completed task.

Guru: #ND.00000001.DISKGC
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

GURU = "#ND.00000001.DISKGC"
MIN_FREE_GIB = 32.0
MAX_USED_PCT = 98.0


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "scripts" / "disk_reclaim.sh").is_file():
            return parent
    raise RuntimeError(f"{GURU} scripts/disk_reclaim.sh not found from {here}")


def root_envelope_ok(path: str = "/") -> tuple[bool, str]:
    """True when ``path`` meets the settle floor."""
    usage = shutil.disk_usage(path)
    free_gib = usage.free / (1024**3)
    used_pct = (usage.used / usage.total) * 100 if usage.total else 100.0
    detail = f"{path} free {free_gib:.1f}Gi ({used_pct:.0f}% used)"
    return free_gib >= MIN_FREE_GIB and used_pct < MAX_USED_PCT, detail


def reclaim_disk(root: Path | None = None) -> dict[str, str]:
    """Collect the Nix store and purge the uv cache. One shot.

    Raises when the script fails or ``/`` is still under the floor.
    """
    root = root or repo_root()
    script = root / "scripts" / "disk_reclaim.sh"
    if not script.is_file():
        raise RuntimeError(f"{GURU} missing {script}")
    try:
        proc = subprocess.run(
            ["bash", str(script)],
            cwd=str(root),
            check=True,
            capture_output=True,
            text=True,
            timeout=3600,
        )
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "").strip()
        raise RuntimeError(f"{GURU} reclaim failed: {detail[:400]}") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"{GURU} reclaim timed out") from e
    out = (proc.stdout or "").strip()
    ok, envelope = root_envelope_ok()
    if not ok:
        raise RuntimeError(
            f"{GURU} reclaim did not clear the envelope: {envelope}\n{out[:300]}"
        )
    return {"status": "completed", "output": out[:500], "envelope": envelope}
