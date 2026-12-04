"""The one door to the factory's bot tokens (GAP-44).

Before this service each consumer fetched its token its own way: the
Forgejo integration through ``services.forgejo``, the model-provider keys
through ``BotProviderCredentialStore`` and the GitHub publisher straight
from process environment variables (``GITHUB_TOKEN``/``GH_TOKEN``) —
env-per-process, invisible to the board and unaudited.

All bot tokens now resolve through one organization-scoped service. They
are stored encrypted at rest (the runtime settings fernet root), they
reach a transport only as a header or a push environment, and every
resolution is recorded in the hash-chained audit log without the token
itself. In production a token that is not stored is an error, never an
environment fallback; outside production the environment remains a
compatibility path, the same philosophy as ``services/runtime_secrets``.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from services.enterprise_audit import AuditOutcome, EnterpriseAuditLog

PURPOSE_FORGEJO = "forgejo"
PURPOSE_GITHUB = "github"
PURPOSE_PROVIDER = "provider"
PURPOSES = (PURPOSE_FORGEJO, PURPOSE_GITHUB, PURPOSE_PROVIDER)

GITHUB_SETTING_KEY = "integration.github"

#: Environment names the non-production compatibility path may read, in order.
GITHUB_ENV_NAMES = ("DOR_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")


class SecretsError(RuntimeError):
    """A bot token could not be resolved; messages never contain it."""


def redact_secrets(text: str, *secrets: str | None) -> str:
    """Every secret occurrence becomes ``***`` before text may be logged."""
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, "***")
    return text


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ResolvedSecret:
    """A bot token in memory, with the facts the board may see."""

    purpose: str
    organization_id: str
    token: str
    source: str  # "stored" | "environment"
    resolved_at: str
    url: str = ""
    owner: str = ""
    connection_id: str | None = None

    def fingerprint(self) -> str:
        """A stable, non-reversible identifier for logs and correlation."""
        return hashlib.sha256(self.token.encode("utf-8")).hexdigest()[:12]

    def redacted(self) -> dict[str, Any]:
        """The resolution's facts — never the token itself."""
        return {
            "purpose": self.purpose,
            "organization_id": self.organization_id,
            "url": self.url,
            "owner": self.owner,
            "connection_id": self.connection_id,
            "source": self.source,
            "resolved_at": self.resolved_at,
            "fingerprint": self.fingerprint(),
            "has_token": bool(self.token),
        }


class SecretsService:
    """Resolve bot tokens for the factory; the only path to them."""

    def __init__(self, database: Any, *, audit: EnterpriseAuditLog | None = None) -> None:
        self._database = database
        self._audit = audit or EnterpriseAuditLog()

    # -- writing ---------------------------------------------------------- #

    def store_github(
        self,
        organization_id: str,
        *,
        url: str,
        owner: str,
        token: str,
        updated_by: str,
    ) -> dict[str, Any]:
        """Store the GitHub integration; the token is encrypted, never echoed."""
        from services.forgejo import clean_url
        from services.runtime_settings import RuntimeSettingsStore

        organization_id = str(organization_id or "").strip()
        url = clean_url(url)
        owner = str(owner or "").strip()
        token = str(token or "").strip()
        updated_by = str(updated_by or "").strip()
        if not organization_id or not updated_by:
            raise SecretsError("organization_id and updated_by are required")
        if not owner:
            raise SecretsError("owner is required")
        if not token:
            # A config change without a new token keeps the stored one.
            from services.runtime_settings import RuntimeSettingsStore

            existing = RuntimeSettingsStore(self._database).get(
                organization_id, GITHUB_SETTING_KEY
            )
            if not (existing and existing.get("has_secret")):
                raise SecretsError("token is required")
        RuntimeSettingsStore(self._database).put(
            organization_id,
            GITHUB_SETTING_KEY,
            {"url": url, "owner": owner},
            updated_by=updated_by,
            secret=token,
            keep_existing_secret=True,
        )
        self._audit.append(
            actor_id=updated_by,
            action="secret.store",
            resource=PURPOSE_GITHUB,
            outcome=AuditOutcome.SUCCESS,
            tenant_id=organization_id,
            detail="github integration stored",
        )
        return self.github_status(organization_id)

    def github_status(self, organization_id: str) -> dict[str, Any]:
        """Whether the GitHub integration is configured — never the token."""
        from services.runtime_settings import RuntimeSettingsStore

        store = RuntimeSettingsStore(self._database)
        row = store.get(str(organization_id or "").strip(), GITHUB_SETTING_KEY)
        value = (row or {}).get("value") or {}
        return {
            "integration": PURPOSE_GITHUB,
            "configured": bool(row and row.get("has_secret") and value.get("owner")),
            "url": str(value.get("url") or ""),
            "owner": str(value.get("owner") or ""),
            "has_token": bool(row and row.get("has_secret")),
            "updated_by": (row or {}).get("updated_by"),
            "updated_at": (row or {}).get("updated_at"),
        }

    # -- reading ---------------------------------------------------------- #

    def resolve(
        self,
        organization_id: str,
        purpose: str,
        *,
        connection_id: str | None = None,
        actor_id: str = "factory",
    ) -> ResolvedSecret:
        """One token, one audited resolution. Never returns partial config."""
        organization_id = str(organization_id or "").strip()
        purpose = str(purpose or "").strip().lower()
        if purpose not in PURPOSES:
            raise SecretsError(f"unknown secret purpose {purpose!r}")
        try:
            if purpose == PURPOSE_FORGEJO:
                resolved = self._resolve_forgejo(organization_id)
            elif purpose == PURPOSE_GITHUB:
                resolved = self._resolve_github(organization_id)
            else:
                resolved = self._resolve_provider(
                    organization_id, str(connection_id or "").strip()
                )
        except SecretsError as exc:
            self._audit.append(
                actor_id=actor_id,
                action="secret.resolve",
                resource=purpose,
                outcome=AuditOutcome.FAILURE,
                tenant_id=organization_id,
                detail=str(exc),
            )
            raise
        self._audit.append(
            actor_id=actor_id,
            action="secret.resolve",
            resource=purpose,
            outcome=AuditOutcome.SUCCESS,
            tenant_id=organization_id,
            metadata={"source": resolved.source, "fingerprint": resolved.fingerprint()},
        )
        return resolved

    def audit_events(self, organization_id: str) -> tuple[Any, ...]:
        """The access trail for one organization (no secret material)."""
        return self._audit.events(tenant_id=str(organization_id or "").strip())

    # -- the three purposes ----------------------------------------------- #

    def _resolve_forgejo(self, organization_id: str) -> ResolvedSecret:
        from services.forgejo import load as load_forgejo_settings

        config = load_forgejo_settings(self._database, organization_id)
        token = str((config or {}).get("token") or "")
        if not config or not token:
            raise SecretsError("forgejo integration is not configured")
        return ResolvedSecret(
            purpose=PURPOSE_FORGEJO,
            organization_id=organization_id,
            token=token,
            source="stored",
            resolved_at=_now(),
            url=str(config.get("url") or ""),
            owner=str(config.get("owner") or ""),
        )

    def _resolve_github(self, organization_id: str) -> ResolvedSecret:
        from services.runtime_settings import RuntimeSettingsStore

        store = RuntimeSettingsStore(self._database)
        row = store.get(organization_id, GITHUB_SETTING_KEY)
        value = (row or {}).get("value") or {}
        token = store.secret(organization_id, GITHUB_SETTING_KEY) or ""
        if row and token:
            return ResolvedSecret(
                purpose=PURPOSE_GITHUB,
                organization_id=organization_id,
                token=token,
                source="stored",
                resolved_at=_now(),
                url=str(value.get("url") or ""),
                owner=str(value.get("owner") or ""),
            )
        production = (
            os.getenv("DOR_ENV", "development").strip().lower() == "production"
        )
        if production:
            raise SecretsError("github token is not stored; production has no env fallback")
        for name in GITHUB_ENV_NAMES:
            token = os.getenv(name, "").strip()
            if token:
                return ResolvedSecret(
                    purpose=PURPOSE_GITHUB,
                    organization_id=organization_id,
                    token=token,
                    source="environment",
                    resolved_at=_now(),
                    url=str(value.get("url") or ""),
                    owner=str(value.get("owner") or ""),
                )
        raise SecretsError("github token is not stored and no environment fallback is set")

    def _resolve_provider(self, organization_id: str, connection_id: str) -> ResolvedSecret:
        from services.bot_provider_credentials import BotProviderCredentialStore

        if not connection_id:
            raise SecretsError("provider secrets require a connection_id")
        token = BotProviderCredentialStore(self._database).secret(
            organization_id, connection_id
        )
        if not token:
            raise SecretsError(f"connection {connection_id} has no credential")
        return ResolvedSecret(
            purpose=PURPOSE_PROVIDER,
            organization_id=organization_id,
            token=token,
            source="stored",
            resolved_at=_now(),
            connection_id=connection_id,
        )
