"""Resource usage per bot run (D1, GAP-38).

What a run consumed, captured at the point where the work actually
happens and tied to the run id by the caller. Pure stdlib: CPU seconds
and peak child RSS come from ``resource.getrusage(RUSAGE_CHILDREN)``
deltas around the executed command, disk footprint from a plain walk of
the run's workspace. Nothing is sampled in the background and nothing is
estimated: a value that cannot be observed honestly is omitted, not
guessed.
"""

from __future__ import annotations

import os
import resource
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def child_rusage() -> dict[str, float]:
    """Cumulative CPU seconds and peak RSS (KiB) of reaped children so far."""
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {
        "cpu_seconds": usage.ru_utime + usage.ru_stime,
        "max_rss_kb": float(usage.ru_maxrss),
    }


def resources_between(
    before: Mapping[str, float] | None, after: Mapping[str, float] | None
) -> dict[str, Any]:
    """The resources the child consumed between the two snapshots.

    CPU is the delta; RSS is the peak the kernel observed for reaped
    children at the closing snapshot (monotone, so the closing snapshot
    carries what the just-finished run peaked at). Missing snapshots
    yield ``{}`` \u2014 an honest blank, not a zero.
    """
    if not before or not after:
        return {}
    return {
        "cpu_seconds": round(
            max(after["cpu_seconds"] - before["cpu_seconds"], 0.0), 3
        ),
        "max_rss_kb": round(after["max_rss_kb"]),
    }


def disk_usage(path: Path) -> dict[str, Any]:
    """Bytes and file count of a directory tree (symlinks not followed)."""
    total = 0
    files = 0
    if not path.is_dir():
        return {}
    for current, _dirs, names in os.walk(path):
        for name in names:
            entry = Path(current) / name
            try:
                if entry.is_symlink():
                    continue
                total += entry.stat().st_size
                files += 1
            except OSError:
                continue
    return {"disk_bytes": total, "disk_files": files}
