#!/usr/bin/env python3
"""Generate the production secret files the canonical compose stack requires.

Formats mirror scripts/demo_installation.py (the demo generator) exactly:
only the transport differs. The demo stack writes one .env file; production
provides each secret as its own file mounted through Docker Compose secrets
(compose.yml resolves every DOR_SECRET_*_FILE). Values are never printed.

Fail-closed: existing files are never overwritten without --force; the
output directory must not be group/world accessible; every file is written
0600. The JWT keyring is emitted as the compact JSON object that
services/jwt_keyring.py parses, with the active key id matching.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import stat
import sys
from pathlib import Path

from cryptography.fernet import Fernet

#: The eight secrets compose.yml mounts; one output file per name.
SECRET_NAMES = (
    "postgres_password",
    "minio_root_user",
    "minio_root_password",
    "dor_jwt_signing_keys",
    "dor_authority_signing_key",
    "dor_encryption_key",
    "dor_admin_password",
    "dor_worker_credential",
)

#: Non-secret compose inputs that belong next to the secret pointers.
DEFAULT_ENV_FRAGMENT = {
    "POSTGRES_DB": "dor",
    "POSTGRES_USER": "dor",
    "DOR_ORGANIZATION_ID": "dor-org",
    "DOR_WORKER_SERVICE_ID": "factory-worker",
    "DOR_WORKER_CAPABILITIES": (
        "pipeline.architecture,pipeline.code,pipeline.contracts,"
        "pipeline.deploy,pipeline.release,pipeline.tests"
    ),
}


def generate_values(active_key_id: str) -> dict[str, str]:
    """One secret per compose secret; formats from the demo generator."""
    jwt_key = secrets.token_urlsafe(32)
    return {
        "postgres_password": secrets.token_urlsafe(32),
        "minio_root_user": "dor",
        "minio_root_password": secrets.token_urlsafe(32),
        "dor_jwt_signing_keys": json.dumps(
            {active_key_id: jwt_key}, separators=(",", ":")
        ),
        "dor_authority_signing_key": base64.urlsafe_b64encode(
            secrets.token_bytes(32)
        ).decode("ascii"),
        "dor_encryption_key": Fernet.generate_key().decode("ascii"),
        "dor_admin_password": secrets.token_urlsafe(32),
        "dor_worker_credential": secrets.token_urlsafe(32),
    }


def build_env_fragment(directory: Path, active_key_id: str) -> str:
    """The non-secret .env fragment pointing compose at the secret files."""
    lines = ["# Generated secret pointers for compose.yml (non-secret)."]
    lines.extend(f"{name}={value}" for name, value in DEFAULT_ENV_FRAGMENT.items())
    lines.append(f"DOR_JWT_ACTIVE_KEY_ID={active_key_id}")
    lines.extend(
        f"DOR_SECRET_{name.upper()}_FILE={directory / name}"
        for name in SECRET_NAMES
    )
    return "\n".join(lines) + "\n"


def _write(path: Path, value: str, *, force: bool) -> None:
    if path.exists() and not force:
        raise SystemExit(f"{path} exists; use --force to overwrite")
    # No trailing newline: services/runtime_secrets.py reads the raw file and
    # a newline would become part of the secret (the demo generator does the
    # same for the same reason).
    path.write_text(value, encoding="utf-8")
    path.chmod(0o600)


def _refuse_unsafe_directory(directory: Path) -> None:
    """Fail closed when the destination is readable beyond the owner."""
    if directory.exists() and directory.stat().st_mode & stat.S_IRWXO:
        raise SystemExit(
            f"{directory} is group/world accessible; tighten it first (chmod o-rwx)"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate production secret files for compose.yml.",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="directory for the secret files, e.g. /etc/dor/secrets",
    )
    parser.add_argument(
        "--active-key-id",
        default="dor-2026-09",
        help="DOR_JWT_ACTIVE_KEY_ID; the keyring is generated to match",
    )
    parser.add_argument(
        "--env-fragment",
        type=Path,
        help="also write a .env fragment with DOR_SECRET_*_FILE pointers",
    )
    parser.add_argument(
        "--force", action="store_true", help="overwrite existing files"
    )
    args = parser.parse_args(argv)

    directory: Path = args.output_dir
    _refuse_unsafe_directory(directory)
    directory.mkdir(parents=True, exist_ok=True)
    # A fresh directory must not inherit a permissive umask (0755 would be
    # world-readable and refused on the next run); owner-only from now on.
    os.chmod(directory, 0o700)

    values = generate_values(args.active_key_id)
    for name in SECRET_NAMES:
        _write(directory / name, values[name], force=args.force)

    if args.env_fragment is not None:
        _write(args.env_fragment, build_env_fragment(directory, args.active_key_id), force=args.force)

    print(f"wrote {len(SECRET_NAMES)} secret files under {directory}")
    if args.env_fragment is not None:
        print(f"wrote env fragment {args.env_fragment}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
