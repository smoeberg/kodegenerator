"""Authority signing keys: rotation, revocation and no known fallback key."""

from __future__ import annotations

import base64
import json
import secrets

import pytest

from phase4.authority import grants
from phase4.authority.grants import (
    AuthorityKeyError,
    AuthorityKeyRing,
    sign_configured_provenance,
    verify_configured_provenance,
)

PAYLOAD = {"receipt": "r-1", "sha": "a" * 40}


def key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in (
        "DOR_AUTHORITY_SIGNING_KEY",
        "DOR_AUTHORITY_SIGNING_KEYS",
        "DOR_AUTHORITY_ACTIVE_KEY_ID",
        "DOR_AUTHORITY_REVOKED_KEY_IDS",
        "DOR_ENV",
    ):
        monkeypatch.delenv(name, raising=False)


def test_without_a_key_development_gets_a_random_process_key_never_a_known_one() -> (
    None
):
    ring = AuthorityKeyRing.from_environment()
    assert ring.ephemeral and ring.keys["legacy"] != b"0" * 32
    assert (
        ring.keys["legacy"] == AuthorityKeyRing.from_environment().keys["legacy"]
    )  # stable in-process
    # Durable provenance never uses the process key.
    with pytest.raises(RuntimeError, match="required"):
        sign_configured_provenance("receipt", PAYLOAD)
    assert verify_configured_provenance("receipt", PAYLOAD, "0" * 64) is False


def test_production_without_a_key_fails_closed(monkeypatch) -> None:
    monkeypatch.setenv("DOR_ENV", "production")
    with pytest.raises(AuthorityKeyError, match="production"):
        AuthorityKeyRing.from_environment()


def test_rotation_keeps_old_signatures_valid_until_the_key_is_revoked(
    monkeypatch,
) -> None:
    old = key()
    monkeypatch.setenv("DOR_AUTHORITY_SIGNING_KEY", old)
    legacy_signature = sign_configured_provenance("receipt", PAYLOAD)
    assert (
        "." not in legacy_signature and len(legacy_signature) == 64
    )  # unchanged format

    # Rotate: a new active key; the old single key keeps verifying what it signed.
    monkeypatch.setenv("DOR_AUTHORITY_SIGNING_KEYS", json.dumps({"k2": key()}))
    monkeypatch.setenv("DOR_AUTHORITY_ACTIVE_KEY_ID", "k2")
    new_signature = sign_configured_provenance("receipt", PAYLOAD)
    assert new_signature.startswith("k2.")
    assert verify_configured_provenance("receipt", PAYLOAD, legacy_signature)
    assert verify_configured_provenance("receipt", PAYLOAD, new_signature)
    assert not verify_configured_provenance(
        "receipt", {**PAYLOAD, "sha": "b" * 40}, new_signature
    )

    # Emergency: revoke the old key; everything it signed stops verifying at once.
    monkeypatch.setenv("DOR_AUTHORITY_REVOKED_KEY_IDS", "legacy")
    assert not verify_configured_provenance("receipt", PAYLOAD, legacy_signature)
    assert verify_configured_provenance("receipt", PAYLOAD, new_signature)


def test_a_signature_naming_an_unknown_key_never_verifies(monkeypatch) -> None:
    monkeypatch.setenv("DOR_AUTHORITY_SIGNING_KEYS", json.dumps({"k2": key()}))
    monkeypatch.setenv("DOR_AUTHORITY_ACTIVE_KEY_ID", "k2")
    signature = sign_configured_provenance("receipt", PAYLOAD)
    forged = "k9." + signature.split(".", 1)[1]
    assert not verify_configured_provenance("receipt", PAYLOAD, forged)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        (
            {"DOR_AUTHORITY_SIGNING_KEY": base64.urlsafe_b64encode(b"short").decode()},
            "at least 32 bytes",
        ),
        ({"DOR_AUTHORITY_SIGNING_KEYS": "{not json"}, "JSON object"),
        ({"DOR_AUTHORITY_SIGNING_KEYS": json.dumps({"k1": key()})}, "ACTIVE_KEY_ID"),
        (
            {
                "DOR_AUTHORITY_SIGNING_KEYS": json.dumps({"k1": key()}),
                "DOR_AUTHORITY_ACTIVE_KEY_ID": "k1",
                "DOR_AUTHORITY_REVOKED_KEY_IDS": "k1",
            },
            "cannot be revoked",
        ),
        (
            {
                "DOR_AUTHORITY_SIGNING_KEYS": json.dumps({"legacy": key()}),
                "DOR_AUTHORITY_ACTIVE_KEY_ID": "legacy",
            },
            "invalid authority key id",
        ),
        (
            {
                "DOR_AUTHORITY_SIGNING_KEYS": json.dumps({"bad id": key()}),
                "DOR_AUTHORITY_ACTIVE_KEY_ID": "bad id",
            },
            "invalid authority key id",
        ),
    ],
)
def test_unsafe_key_configuration_is_refused(monkeypatch, env, message) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(AuthorityKeyError, match=message):
        AuthorityKeyRing.from_environment()


def test_grants_and_decisions_use_the_ring(monkeypatch) -> None:
    monkeypatch.setenv("DOR_AUTHORITY_SIGNING_KEYS", json.dumps({"k2": key()}))
    monkeypatch.setenv("DOR_AUTHORITY_ACTIVE_KEY_ID", "k2")
    signature = grants._signature_for("authority-grant", PAYLOAD)
    assert signature.startswith("k2.") and grants._signature_valid(
        "authority-grant", PAYLOAD, signature
    )
    monkeypatch.setenv("DOR_AUTHORITY_SIGNING_KEYS", json.dumps({"k3": key()}))
    monkeypatch.setenv("DOR_AUTHORITY_ACTIVE_KEY_ID", "k3")
    assert not grants._signature_valid(
        "authority-grant", PAYLOAD, signature
    )  # k2 removed
