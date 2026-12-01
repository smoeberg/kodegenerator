"""The JWT development fallback secret is opt-in only.

Completion-plan decision: the insecure development fallback in
``services.jwt_keyring`` must not activate by accident. Outside production it
requires ``DOR_ALLOW_DEV_JWT_FALLBACK=1``; production never had a fallback.
"""

from __future__ import annotations

import pytest

from services.jwt_keyring import JWTKeyConfigurationError, JWTKeyRing

DEV_FALLBACK_SECRET = "dev-insecure-secret-key-32-chars-long-xxx"


def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DOR_JWT_SIGNING_KEYS", raising=False)
    monkeypatch.delenv("DOR_JWT_ACTIVE_KEY_ID", raising=False)
    monkeypatch.delenv("DOR_JWT_SECRET_KEY", raising=False)
    monkeypatch.delenv("DOR_ALLOW_DEV_JWT_FALLBACK", raising=False)


def test_fallback_requires_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clean(monkeypatch)
    with pytest.raises(JWTKeyConfigurationError):
        JWTKeyRing.from_environment(production=False)


def test_fallback_activates_only_with_opt_in_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clean(monkeypatch)
    monkeypatch.setenv("DOR_ALLOW_DEV_JWT_FALLBACK", "1")
    keyring = JWTKeyRing.from_environment(production=False)
    assert keyring.signing_key == DEV_FALLBACK_SECRET


def test_explicit_secret_needs_no_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clean(monkeypatch)
    monkeypatch.setenv("DOR_JWT_SECRET_KEY", "explicit-secret-key-32-chars-long")
    keyring = JWTKeyRing.from_environment(production=False)
    assert keyring.signing_key == "explicit-secret-key-32-chars-long"


def test_production_never_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    _clean(monkeypatch)
    with pytest.raises(JWTKeyConfigurationError):
        JWTKeyRing.from_environment(production=True)
