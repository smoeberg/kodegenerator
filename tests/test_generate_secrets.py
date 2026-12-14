"""The production secrets generator honors the runtime secret contracts.

Formats must match scripts/demo_installation.py (the demo generator), the
files must satisfy services/runtime_secrets.py's input rules (absolute
paths, regular files, bounded size) and services/runtime_configuration.py's
validation (Fernet encryption key, JWT keyring JSON with the active key id,
credentials of at least 32 characters). Values are never printed.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

from cryptography.fernet import Fernet

from scripts.generate_secrets import (
    SECRET_NAMES,
    build_env_fragment,
    generate_values,
    main,
)


def _generate(tmp_path: Path) -> Path:
    directory = tmp_path / "secrets"
    assert main(["--output-dir", str(directory)]) == 0
    return directory


def test_every_compose_secret_is_generated_with_the_demo_formats(tmp_path):
    directory = _generate(tmp_path)

    assert sorted(path.name for path in directory.iterdir()) == sorted(SECRET_NAMES)
    values = {name: (directory / name).read_text(encoding="utf-8") for name in SECRET_NAMES}

    # Passwords and credentials: token_urlsafe(32) is 43 characters.
    for name in (
        "postgres_password",
        "minio_root_password",
        "dor_admin_password",
        "dor_worker_credential",
    ):
        assert len(values[name]) >= 43, name
    assert values["minio_root_user"] == "dor"

    # The encryption key must satisfy runtime_configuration's Fernet check.
    Fernet(values["dor_encryption_key"].encode("ascii"))

    # The authority signing key is base64url(32 bytes) and at least 32 chars.
    assert len(values["dor_authority_signing_key"]) >= 32

    # The keyring parses as the compact JSON object jwt_keyring expects.
    keyring = json.loads(values["dor_jwt_signing_keys"])
    assert list(keyring) == ["dor-2026-09"]
    assert len(next(iter(keyring.values()))) >= 43


def test_generated_values_carry_the_demo_formats_directly():
    values = generate_values("dor-2026-09")

    assert sorted(values) == sorted(SECRET_NAMES)
    Fernet(values["dor_encryption_key"].encode("ascii"))
    keyring = json.loads(values["dor_jwt_signing_keys"])
    assert list(keyring) == ["dor-2026-09"]
    assert len(keyring["dor-2026-09"]) >= 43
    assert len(values["dor_authority_signing_key"]) >= 32
    assert len(values["dor_worker_credential"]) >= 43
    # A fresh call never reuses a value.
    fresh = generate_values("dor-2026-09")
    assert fresh["dor_worker_credential"] != values["dor_worker_credential"]
    assert fresh["dor_encryption_key"] != values["dor_encryption_key"]


def test_jwt_keyring_matches_the_active_key_id(tmp_path):
    directory = _generate(tmp_path)
    values = {name: (directory / name).read_text(encoding="utf-8") for name in SECRET_NAMES}

    keyring = json.loads(values["dor_jwt_signing_keys"])
    fragment = build_env_fragment(directory, "dor-2026-09")
    active_line = next(
        line for line in fragment.splitlines() if line.startswith("DOR_JWT_ACTIVE_KEY_ID=")
    )
    assert list(keyring) == [active_line.split("=", 1)[1]]


def test_env_fragment_points_at_every_secret_file(tmp_path):
    directory = tmp_path / "pointed"
    fragment = build_env_fragment(directory, "dor-2026-09")

    lines = dict(
        line.split("=", 1) for line in fragment.splitlines() if line and not line.startswith("#")
    )
    for name in SECRET_NAMES:
        assert lines[f"DOR_SECRET_{name.upper()}_FILE"] == str(directory / name)
    assert lines["DOR_JWT_ACTIVE_KEY_ID"] == "dor-2026-09"
    assert lines["DOR_WORKER_CAPABILITIES"].startswith("pipeline.")


def test_files_are_private_regular_files_without_trailing_newline(tmp_path):
    directory = _generate(tmp_path)

    for path in directory.iterdir():
        metadata = path.stat()
        assert stat.S_ISREG(metadata.st_mode)
        assert metadata.st_mode & 0o777 == 0o600
        assert not path.read_text(encoding="utf-8").endswith("\n")


def test_generation_never_prints_a_secret_value(tmp_path, capsys):
    directory = tmp_path / "printed"

    assert main(["--output-dir", str(directory)]) == 0

    printed = capsys.readouterr().out
    values = {name: (directory / name).read_text(encoding="utf-8") for name in SECRET_NAMES}
    for value in values.values():
        assert value not in printed
    # Only the non-secret summary lines are printed.
    assert printed.startswith(f"wrote {len(SECRET_NAMES)} secret files under")


def test_existing_files_are_never_overwritten_without_force(tmp_path):
    directory = _generate(tmp_path)
    target = directory / "postgres_password"
    original = target.read_text(encoding="utf-8")

    try:
        main(["--output-dir", str(directory)])
    except SystemExit as exit_call:
        assert "use --force" in str(exit_call)
    assert target.read_text(encoding="utf-8") == original

    assert main(["--output-dir", str(directory), "--force"]) == 0
    # The rewritten file is a fresh secret, still valid and private.
    assert target.read_text(encoding="utf-8") != original
    assert target.stat().st_mode & 0o777 == 0o600


def test_a_world_accessible_output_directory_is_refused(tmp_path):
    directory = tmp_path / "open"
    directory.mkdir()
    directory.chmod(0o757)

    try:
        main(["--output-dir", str(directory)])
    except SystemExit as exit_call:
        assert "group/world accessible" in str(exit_call)
    else:
        raise AssertionError("an unsafe directory must be refused")
