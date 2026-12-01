"""Gate current mypy errors against the pinned baseline (warning mode).

The baseline (ci/typecheck/mypy_baseline.txt) records every mypy error
present when warning mode was introduced for ``execution/``, ``domain/`` and
``services/``. Existing errors are tolerated; any NEW error fails with a
non-zero exit code. Regenerate with ``--update``; stale entries are pruned at
the same time. The gate is made blocking package by package by moving a
package out of the tolerated set as its errors are fixed.

Usage:
    python scripts/mypy_baseline.py            # gate (CI)
    python scripts/mypy_baseline.py --update   # regenerate baseline
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = REPO_ROOT / "ci" / "typecheck" / "mypy_baseline.txt"
PACKAGES = ("execution/", "domain/", "services/")
EXPECTED_MYPY_VERSION = "2.4.1"


def _mypy_binary() -> str:
    found = shutil.which("mypy")
    if found:
        return found
    venv_mypy = REPO_ROOT / ".venv-test-ci" / "bin" / "mypy"
    if venv_mypy.exists():
        return str(venv_mypy)
    raise SystemExit("mypy was not found on PATH or in .venv-test-ci")


def _mypy_version(mypy: str) -> str:
    result = subprocess.run(
        [mypy, "--version"], capture_output=True, text=True, check=True
    )
    return result.stdout.strip().split()[1]


def _current_errors(mypy: str) -> list[str]:
    result = subprocess.run(
        [
            mypy,
            "--explicit-package-bases",
            "--cache-dir",
            str(REPO_ROOT / ".mypy-gate-cache"),
            "--no-error-summary",
            "--no-pretty",
            *PACKAGES,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        sys.stderr.write(result.stdout)
        sys.stderr.write(result.stderr)
        raise SystemExit(f"mypy failed unexpectedly (exit {result.returncode})")
    errors = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if "error:" in line:
            errors.append(line)
    return sorted(set(errors))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update",
        action="store_true",
        help="regenerate the baseline from the current errors",
    )
    args = parser.parse_args()

    mypy = _mypy_binary()
    version = _mypy_version(mypy)
    if version != EXPECTED_MYPY_VERSION:
        print(
            f"mypy version {version} != pinned {EXPECTED_MYPY_VERSION}; "
            "the baseline is only comparable within the pin",
            file=sys.stderr,
        )
        return 2

    current = _current_errors(mypy)

    if args.update:
        BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        BASELINE_PATH.write_text(
            "\n".join(current) + ("\n" if current else ""),
            encoding="utf-8",
        )
        print(f"baseline updated: {len(current)} errors -> {BASELINE_PATH}")
        return 0

    if not BASELINE_PATH.exists():
        print(f"missing baseline: {BASELINE_PATH}", file=sys.stderr)
        return 2

    baseline = {
        line.strip()
        for line in BASELINE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    current_set = set(current)
    new = sorted(current_set - baseline)
    stale = sorted(baseline - current_set)

    for entry in new:
        print(f"NEW TYPE ERROR {entry}")

    if stale:
        print(
            f"note: {len(stale)} baseline errors no longer occur; "
            "run scripts/mypy_baseline.py --update to shrink the baseline"
        )

    print(
        f"mypy warning-mode gate: {len(new)} new, {len(stale)} stale, "
        f"{len(current_set)} current (baseline {len(baseline)})"
    )
    return 1 if new else 0


if __name__ == "__main__":
    raise SystemExit(main())
