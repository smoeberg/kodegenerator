"""Gate current ruff violations against the pinned baseline.

The baseline (ci/lint/ruff_baseline.json) records every violation present
when the gate was introduced. It may only shrink: any violation that is not
in the baseline fails the gate with a non-zero exit code. Regenerate the
baseline explicitly with ``--update`` (stale entries are pruned at the same
time); the file records the generating date, commit and ruff version.

Usage:
    python scripts/ruff_baseline.py            # gate (CI)
    python scripts/ruff_baseline.py --update   # regenerate baseline
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = REPO_ROOT / "ci" / "lint" / "ruff_baseline.json"
EXPECTED_RUFF_VERSION = "0.16.4"


def _relative_path(filename: str) -> str:
    path = Path(filename)
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _ruff_binary() -> str:
    import shutil

    found = shutil.which("ruff")
    if found:
        return found
    venv_ruff = REPO_ROOT / ".venv-test-ci" / "bin" / "ruff"
    if venv_ruff.exists():
        return str(venv_ruff)
    raise SystemExit("ruff was not found on PATH or in .venv-test-ci")


def _ruff_version(ruff: str) -> str:
    result = subprocess.run(
        [ruff, "--version"], capture_output=True, text=True, check=True
    )
    return result.stdout.strip().split()[-1]


def _current_violations(ruff: str) -> list[str]:
    result = subprocess.run(
        [ruff, "check", "--output-format=json", "."],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        sys.stderr.write(result.stdout)
        sys.stderr.write(result.stderr)
        raise SystemExit(f"ruff check failed unexpectedly (exit {result.returncode})")
    findings = json.loads(result.stdout or "[]")
    keys = []
    for finding in findings:
        keys.append(
            "|".join(
                (
                    str(finding.get("code")),
                    _relative_path(str(finding.get("filename"))),
                    str(finding.get("location", {}).get("row")),
                    str(finding.get("location", {}).get("column")),
                    str(finding.get("message")),
                )
            )
        )
    return sorted(set(keys))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update",
        action="store_true",
        help="regenerate the baseline from the current violations",
    )
    args = parser.parse_args()

    ruff = _ruff_binary()
    version = _ruff_version(ruff)
    if version != EXPECTED_RUFF_VERSION:
        print(
            f"ruff version {version} != pinned {EXPECTED_RUFF_VERSION}; "
            "the baseline is only comparable within the pin",
            file=sys.stderr,
        )
        return 2

    current = _current_violations(ruff)

    if args.update:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        BASELINE_PATH.write_text(
            json.dumps(
                {
                    "generated": datetime.now(timezone.utc).date().isoformat(),
                    "commit": commit,
                    "ruff_version": version,
                    "count": len(current),
                    "violations": current,
                },
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"baseline updated: {len(current)} violations -> {BASELINE_PATH}")
        return 0

    if not BASELINE_PATH.exists():
        print(f"missing baseline: {BASELINE_PATH}", file=sys.stderr)
        return 2

    baseline_doc = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    baseline = set(baseline_doc["violations"])
    current_set = set(current)

    new = sorted(current_set - baseline)
    stale = sorted(baseline - current_set)

    for entry in new:
        code, path, row, col, message = entry.split("|", 4)
        print(f"NEW VIOLATION {code} {path}:{row}:{col}: {message}")

    if stale:
        print(
            f"note: {len(stale)} baseline entries no longer occur; "
            "run scripts/ruff_baseline.py --update to shrink the baseline"
        )

    print(
        f"ruff baseline gate: {len(new)} new, {len(stale)} stale, "
        f"{len(current_set)} current (baseline {baseline_doc['count']}, "
        f"generated {baseline_doc['generated']} at {baseline_doc['commit'][:12]})"
    )
    return 1 if new else 0


if __name__ == "__main__":
    raise SystemExit(main())
