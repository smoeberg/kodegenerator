"""Tamper-evident authority credentials for the Phase 4 execution boundary."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .models import AuthorityDecision

DEFAULT_GRANT_TTL_SECONDS = 300
_PROVENANCE_VERSION = "p4-authority-grant-v1"
_ISSUER_ID = "phase4.ai-3"


class AuthorityKeyError(RuntimeError):
    """The authority signing keys are missing or unsafe."""


_KEY_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
LEGACY_KEY_ID = "legacy"
#: A random key for this process only, when no key is configured outside
#: production. Never a known value: a fixed fallback key would let anyone who
#: reads the code forge grants on a host that forgot DOR_ENV=production.
_PROCESS_KEY = secrets.token_bytes(32)


def _decode_key(name: str, encoded: str) -> bytes:
    padded = encoded + "=" * (-len(encoded) % 4)
    try:
        key = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AuthorityKeyError(f"{name} must be URL-safe base64") from exc
    if len(key) < 32:
        raise AuthorityKeyError(
            f"{name} must decode to at least 32 bytes; got {len(key)} bytes"
        )
    return key


@dataclass(frozen=True)
class AuthorityKeyRing:
    """Signing keys with one active key, rotation and emergency revocation.

    ``DOR_AUTHORITY_SIGNING_KEYS`` is a JSON object ``{key_id: base64 key}``
    and ``DOR_AUTHORITY_ACTIVE_KEY_ID`` names the key that signs. The older
    single ``DOR_AUTHORITY_SIGNING_KEY`` is key id ``legacy`` and keeps its
    signature format (bare hex); keys from the ring sign as ``<id>.<hex>``.
    ``DOR_AUTHORITY_REVOKED_KEY_IDS`` (comma separated) makes every signature
    of those keys invalid at once; the active key cannot be revoked. Without
    any key, production fails closed and other environments get a random key
    for this process only (``ephemeral``), which durable provenance refuses.
    """

    keys: dict[str, bytes]
    active_id: str
    revoked: frozenset[str] = frozenset()
    ephemeral: bool = False

    @classmethod
    def from_environment(cls) -> AuthorityKeyRing:
        keys: dict[str, bytes] = {}
        single = os.environ.get("DOR_AUTHORITY_SIGNING_KEY")
        if single is not None:
            keys[LEGACY_KEY_ID] = _decode_key("DOR_AUTHORITY_SIGNING_KEY", single)
        raw = os.environ.get("DOR_AUTHORITY_SIGNING_KEYS")
        active = os.environ.get("DOR_AUTHORITY_ACTIVE_KEY_ID", "").strip()
        if raw is not None:
            try:
                ring = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise AuthorityKeyError(
                    "DOR_AUTHORITY_SIGNING_KEYS must be a JSON object"
                ) from exc
            if not isinstance(ring, dict) or not ring:
                raise AuthorityKeyError(
                    "DOR_AUTHORITY_SIGNING_KEYS must be a JSON object"
                )
            for key_id, encoded in ring.items():
                if (
                    not isinstance(key_id, str)
                    or key_id == LEGACY_KEY_ID
                    or not _KEY_ID.match(key_id)
                ):
                    raise AuthorityKeyError(f"invalid authority key id {key_id!r}")
                keys[key_id] = _decode_key(f"authority key {key_id}", str(encoded))
            if not active:
                raise AuthorityKeyError(
                    "DOR_AUTHORITY_ACTIVE_KEY_ID must name the signing key in DOR_AUTHORITY_SIGNING_KEYS"
                )
        revoked = frozenset(
            v.strip()
            for v in os.environ.get("DOR_AUTHORITY_REVOKED_KEY_IDS", "").split(",")
            if v.strip()
        )
        if not keys:
            if os.environ.get("DOR_ENV", "development").lower() == "production":
                raise AuthorityKeyError(
                    "DOR_AUTHORITY_SIGNING_KEY(S) must be configured in production. "
                    "Set a URL-safe base64 key of at least 32 bytes."
                )
            return cls(
                {LEGACY_KEY_ID: _PROCESS_KEY}, LEGACY_KEY_ID, revoked, ephemeral=True
            )
        active = active or LEGACY_KEY_ID
        if active not in keys:
            raise AuthorityKeyError(
                f"active authority key {active!r} is not configured"
            )
        if active in revoked:
            raise AuthorityKeyError(
                f"the active authority key {active!r} cannot be revoked"
            )
        return cls(keys, active, revoked)

    def sign(self, message: bytes) -> str:
        digest = hmac.new(
            self.keys[self.active_id], message, hashlib.sha256
        ).hexdigest()
        return (
            digest if self.active_id == LEGACY_KEY_ID else f"{self.active_id}.{digest}"
        )

    def verify(self, message: bytes, signature: str) -> bool:
        if not isinstance(signature, str) or not signature:
            return False
        key_id, _, digest = signature.rpartition(".")
        key_id = key_id or LEGACY_KEY_ID
        key = self.keys.get(key_id)
        if key is None or key_id in self.revoked:
            return False
        expected = hmac.new(key, message, hashlib.sha256).hexdigest()
        return hmac.compare_digest(digest, expected)


def _canonical_bytes(kind: str, payload: dict[str, object]) -> bytes:
    envelope = {"kind": kind, "payload": payload, "version": _PROVENANCE_VERSION}
    return json.dumps(
        envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _signature_for(kind: str, payload: dict[str, object]) -> str:
    return AuthorityKeyRing.from_environment().sign(_canonical_bytes(kind, payload))


def _signature_valid(kind: str, payload: dict[str, object], signature: str) -> bool:
    try:
        ring = AuthorityKeyRing.from_environment()
    except AuthorityKeyError:
        return False
    return ring.verify(_canonical_bytes(kind, payload), signature)


def sign_configured_provenance(kind: str, payload: dict[str, object]) -> str:
    """Sign detached integrity provenance using the configured authority key.

    Unlike authority-grant construction this helper never uses the process
    key: durable application receipts must remain unverifiable when key
    material is unavailable rather than silently acquiring a throw-away key.
    """
    ring = AuthorityKeyRing.from_environment()
    if ring.ephemeral:
        raise RuntimeError("DOR_AUTHORITY_SIGNING_KEY(S) is required for provenance")
    return ring.sign(_canonical_bytes(kind, payload))


def verify_configured_provenance(
    kind: str, payload: dict[str, object], signature: str
) -> bool:
    """Verify detached integrity provenance, failing closed without key material."""
    try:
        ring = AuthorityKeyRing.from_environment()
    except AuthorityKeyError:
        return False
    if ring.ephemeral:
        return False
    return ring.verify(_canonical_bytes(kind, payload), signature)


def _decision_payload(decision: AuthorityDecision) -> dict[str, object]:
    return {
        "request_id": decision.request_id,
        "decision": decision.decision.value,
        "agent_identity": decision.agent_identity,
        "action": decision.action,
        "resource": decision.resource,
        "context_packet_id": decision.context_packet_id,
        "policy_id": decision.policy_id,
        "policy_version": decision.policy_version,
        "matched_rule_ids": list(decision.matched_rule_ids),
        "reason": decision.reason,
        "evaluated_at": decision.evaluated_at,
        "parameters": [list(item) for item in decision.parameters],
        "organization_id": decision.organization_id,
        "actor_id": decision.actor_id,
        "capability": decision.capability,
    }


def _attach_decision_provenance(decision: AuthorityDecision) -> None:
    object.__setattr__(decision, "_provenance_issuer", _ISSUER_ID)
    object.__setattr__(
        decision,
        "_provenance_signature",
        _signature_for("authority-decision", _decision_payload(decision)),
    )


def _decision_has_valid_provenance(decision: AuthorityDecision) -> bool:
    if not isinstance(decision, AuthorityDecision):
        return False
    if getattr(decision, "_provenance_issuer", "") != _ISSUER_ID:
        return False
    supplied = getattr(decision, "_provenance_signature", "")
    if not supplied:
        return False
    return _signature_valid("authority-decision", _decision_payload(decision), supplied)


def _aware_utc(value: datetime | None = None) -> datetime:
    instant = value or datetime.now(timezone.utc)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("authority timestamps must be timezone-aware")
    return instant.astimezone(timezone.utc)


def _parse_timestamp(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class VerifiedAuthorityGrant:
    request_id: str
    agent_identity: str
    action: str
    resource: str
    context_packet_id: str
    policy_id: str
    policy_version: str
    matched_rule_ids: tuple[str, ...]
    decision: str
    parameters: tuple[tuple[str, str], ...] = ()
    organization_id: str | None = None
    actor_id: str | None = None
    capability: str | None = None
    issuer_id: str = ""
    grant_id: str = ""
    issued_at: str = ""
    expires_at: str = ""
    _signature: str = field(default="", init=False, repr=False, compare=False)

    @classmethod
    def from_decision(
        cls,
        decision: AuthorityDecision,
        *,
        ttl_seconds: int = DEFAULT_GRANT_TTL_SECONDS,
        now: datetime | None = None,
    ) -> VerifiedAuthorityGrant:
        if not _decision_has_valid_provenance(decision):
            raise ValueError("authority decision has no verified AI-3 provenance")
        if decision.decision.value != "allow":
            raise ValueError("authority decision is not ALLOW")
        if (
            type(ttl_seconds) is not int
            or not 1 <= ttl_seconds <= DEFAULT_GRANT_TTL_SECONDS
        ):
            raise ValueError(
                f"ttl_seconds must be between 1 and {DEFAULT_GRANT_TTL_SECONDS}"
            )
        issued = _aware_utc(now)
        expires = issued + timedelta(seconds=ttl_seconds)
        grant = cls(
            request_id=decision.request_id,
            agent_identity=decision.agent_identity,
            action=decision.action,
            resource=decision.resource,
            context_packet_id=decision.context_packet_id,
            policy_id=decision.policy_id,
            policy_version=decision.policy_version,
            matched_rule_ids=decision.matched_rule_ids,
            decision=decision.decision.value,
            parameters=decision.parameters,
            organization_id=decision.organization_id,
            actor_id=decision.actor_id,
            capability=decision.capability,
            issuer_id=_ISSUER_ID,
            grant_id=secrets.token_hex(16),
            issued_at=issued.isoformat(),
            expires_at=expires.isoformat(),
        )
        object.__setattr__(
            grant,
            "_signature",
            _signature_for("authority-grant", grant._signed_payload()),
        )
        return grant

    def _signed_payload(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "agent_identity": self.agent_identity,
            "action": self.action,
            "resource": self.resource,
            "context_packet_id": self.context_packet_id,
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "matched_rule_ids": list(self.matched_rule_ids),
            "decision": self.decision,
            "parameters": [list(item) for item in self.parameters],
            "organization_id": self.organization_id,
            "actor_id": self.actor_id,
            "capability": self.capability,
            "issuer_id": self.issuer_id,
            "grant_id": self.grant_id,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }

    def verify(self, *, at: datetime | None = None) -> bool:
        if self.issuer_id != _ISSUER_ID or not self.grant_id or not self._signature:
            return False
        issued = _parse_timestamp(self.issued_at)
        expires = _parse_timestamp(self.expires_at)
        if issued is None or expires is None or expires <= issued:
            return False
        instant = _aware_utc(at)
        if instant < issued or instant >= expires:
            return False
        return _signature_valid(
            "authority-grant", self._signed_payload(), self._signature
        )

    @property
    def verified(self) -> bool:
        return self.verify()

    def binds(self, request: Any, *, at: datetime | None = None) -> bool:
        return (
            self.verify(at=at)
            and self.request_id == request.request_id
            and self.agent_identity == request.agent_identity
            and self.action == request.action
            and self.resource == request.resource
            and self.context_packet_id == request.context_packet_id
            and self.parameters == tuple(request.parameters)
            and self.organization_id == getattr(request, "organization_id", None)
            and self.actor_id == getattr(request, "actor_id", None)
            and self.capability == getattr(request, "capability", None)
        )
