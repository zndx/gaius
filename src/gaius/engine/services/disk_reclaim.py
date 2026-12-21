"""One reclaim of the root disk so kubelet can leave DiskPressure.

``nix-collect-garbage -d`` and ``uv cache clean`` run on this host. Airflow
is the clock (``gaius_disk_reclaim``). A pod cannot see the Nix store, so
the handler does not run inside the scheduler.

Guru: #ND.00000001.DISKGC
"""

from __future__ import annotations

import subprocess
from pathlib import Path

GURU = "#ND.00000001.DISKGC"


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "scripts" / "disk_reclaim.sh").is_file():
            return parent
    raise RuntimeError(f"{GURU} scripts/disk_reclaim.sh not found from {here}")


def reclaim_disk(root: Path | None = None) -> dict[str, str]:
    """Collect the Nix store and purge the uv cache. One shot."""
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
    return {"status": "completed", "output": out[:500]}
