"""Cross-project GPU lease awareness.

Sibling zndx engines (aegir, atelier) register advisory GPU leases in a
shared directory (default ``/tmp/zndx-gpu-leases``): per-GPU-set lock files
beside ``*.owner.json`` payloads carrying the holder's pid and project.
Gaius cleanup paths must never kill a live lease holder or its descendants
— those are the sibling engines' vLLM workers, not stale gaius processes.

Bash twin: ``scripts/lib/gpu-helpers.sh`` (``_kill_unleased``) guards the
shell cleanup paths (engine startup, ``just gpu-cleanup``/``gpu-deep-cleanup``);
this module guards the engine-internal paths (``cleanup_stale_processes``).

A stale lease (holder pid no longer running) is ignored, so dead siblings
never block cleanup. If the lease dir is missing or unreadable, behavior
degrades to the historical kill-everything semantics.
"""

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_LEASE_DIR = Path("/tmp/zndx-gpu-leases")


def _lease_dir(lease_dir: Path | None = None) -> Path:
    if lease_dir is not None:
        return lease_dir
    return Path(os.environ.get("ZNDX_GPU_LEASE_DIR", str(DEFAULT_LEASE_DIR)))


def live_lease_holder_pids(lease_dir: Path | None = None) -> set[int]:
    """Return pids of live cross-project lease holders.

    Reads every ``*.owner.json`` in the lease dir; entries whose pid is no
    longer running (stale leases) are ignored. Malformed files are logged
    and skipped — a broken lease must not block cleanup.
    """
    holders: set[int] = set()
    directory = _lease_dir(lease_dir)
    try:
        owner_files = sorted(directory.glob("*.owner.json"))
    except OSError:
        return holders

    for owner_file in owner_files:
        try:
            payload = json.loads(owner_file.read_text())
            pid = int(payload["pid"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            logger.warning(f"Ignoring malformed GPU lease {owner_file}: {e}")
            continue
        if Path(f"/proc/{pid}").is_dir():
            holders.add(pid)
    return holders


def _lease_payloads(lease_dir: Path | None = None) -> list[dict]:
    directory = _lease_dir(lease_dir)
    try:
        owner_files = sorted(directory.glob("*.owner.json"))
    except OSError:
        return []
    payloads: list[dict] = []
    for owner_file in owner_files:
        try:
            payload = json.loads(owner_file.read_text())
            payload["pid"] = int(payload["pid"])
            payload["gpus"] = [int(g) for g in payload.get("gpus", [])]
        except (OSError, ValueError, KeyError, TypeError) as e:
            logger.warning(f"Ignoring malformed GPU lease {owner_file}: {e}")
            continue
        payloads.append(payload)
    return payloads


def live_foreign_leased_gpu_ids(
    own_project: str = "gaius",
    lease_dir: Path | None = None,
    in_force_queues: set[str] | None = None,
) -> set[int]:
    """GPUs a live foreign lease holds.

    A dead holder does not count. When ``in_force_queues`` is set, a live
    holder counts only if its ``queue`` is one of those leaves. That set is
    the running Signals workload profile. A supervisor left behind after
    agent-rtc ends does not keep the card. ``None`` means the caller has
    not read Signals yet, so every live foreign lease still counts.
    """
    leased: set[int] = set()
    for payload in _lease_payloads(lease_dir):
        if payload.get("project") == own_project:
            continue
        if not Path(f"/proc/{int(payload['pid'])}").is_dir():
            continue
        queue = str(payload.get("queue") or "")
        if in_force_queues is not None and queue not in in_force_queues:
            continue
        leased.update(payload["gpus"])
    return leased


def unbacked_lease_holders(
    in_force_queues: set[str],
    own_project: str = "gaius",
    lease_dir: Path | None = None,
) -> list[tuple[int, str]]:
    """Live foreign holders whose queue is not a running Signals workload.

    Each item is ``(pid, queue)``. The caller stops the process. The lease
    file is not authority once Signals says that workload is not running.
    """
    holders: list[tuple[int, str]] = []
    for payload in _lease_payloads(lease_dir):
        if payload.get("project") == own_project:
            continue
        pid = int(payload["pid"])
        if not Path(f"/proc/{pid}").is_dir():
            continue
        queue = str(payload.get("queue") or "")
        if queue in in_force_queues:
            continue
        holders.append((pid, queue))
    return holders


def _ppid_of(pid: int) -> int | None:
    """Parent pid of ``pid`` via /proc, robust to spaces/parens in comm."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # Format: "pid (comm) state ppid ..." — comm may contain ') ' itself,
    # so split after the LAST closing paren.
    fields = stat.rpartition(")")[2].split()
    try:
        return int(fields[1])
    except (IndexError, ValueError):
        return None


def lease_holder_protecting(pid: int, holders: set[int] | None = None) -> int | None:
    """Return the lease-holder pid protecting ``pid``, or None.

    A pid is protected when it *is* a live lease holder or is a descendant
    of one (vLLM workers are children of the sibling engine's supervisor).
    """
    if holders is None:
        holders = live_lease_holder_pids()
    if not holders:
        return None

    current: int | None = pid
    for _ in range(64):  # bounded ancestry walk
        if current is None or current <= 1:
            return None
        if current in holders:
            return current
        current = _ppid_of(current)
    return None
