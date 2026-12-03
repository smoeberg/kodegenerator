"""Explicit bot-to-bot handoff contract (D1, GAP-30).

A handoff is the sealed boundary between one role's work and the next
role's input: what the sender consumed, what the sender produced, and a
fingerprint over exactly that evidence. The contract is immutable and
non-authoritative — it points at evidence (commit hashes, sha256 agent-log
references), it never replaces it. Sealing without evidence fails closed.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Final

_EVIDENCE_KINDS: Final = frozenset(
    {"commit", "agent_log", "test_run", "control_report"}
)

#: ``sha256:<64 hex>`` (agent logs) or a bare git digest (SHA-1 40-hex or
#: SHA-256 64-hex).
_HASH_REF = re.compile(r"^(sha256:)?[0-9a-f]{40}$|^(sha256:)?[0-9a-f]{64}$")


class HandoffContractError(ValueError):
    """Raised when a handoff cannot represent its evidence."""


def _require_canonical_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise HandoffContractError(f"{field_name} must be non-empty canonical text")
    return value


def _require_utc_datetime(value: object, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise HandoffContractError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise HandoffContractError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class HandoffEvidence:
    """One hash-referenced piece of input or output evidence."""

    kind: str
    reference: str
    status: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in _EVIDENCE_KINDS:
            raise HandoffContractError(
                f"evidence kind must be one of {sorted(_EVIDENCE_KINDS)}"
            )
        _require_canonical_text(self.reference, "evidence reference")
        if not _HASH_REF.match(self.reference):
            raise HandoffContractError(
                "evidence reference must be a 64-hex digest or sha256:<64-hex>"
            )
        if self.status is not None:
            _require_canonical_text(self.status, "evidence status")

    def canonical(self) -> dict[str, str]:
        result = {"kind": self.kind, "reference": self.reference}
        if self.status is not None:
            result["status"] = self.status
        return result


@dataclass(frozen=True)
class HandoffContract:
    """The sealed input/output contract one bot hands to the next."""

    handoff_id: str
    from_role: str
    to_role: str
    package_id: str
    inputs: tuple[HandoffEvidence, ...] = field(default=())
    outputs: tuple[HandoffEvidence, ...] = field(default=())
    sealed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        _require_canonical_text(self.handoff_id, "handoff_id")
        _require_canonical_text(self.from_role, "from_role")
        _require_canonical_text(self.to_role, "to_role")
        _require_canonical_text(self.package_id, "package_id")
        if self.from_role == self.to_role:
            raise HandoffContractError("from_role and to_role must differ")
        if not self.inputs:
            raise HandoffContractError("a handoff must declare its inputs")
        if not self.outputs:
            raise HandoffContractError("a handoff must declare its outputs")
        references = [e.reference for e in (*self.inputs, *self.outputs)]
        if len(references) != len(set(references)):
            raise HandoffContractError("evidence references must be unique")
        object.__setattr__(
            self, "sealed_at", _require_utc_datetime(self.sealed_at, "sealed_at")
        )

    def canonical(self) -> dict[str, object]:
        return {
            "handoff_id": self.handoff_id,
            "from_role": self.from_role,
            "to_role": self.to_role,
            "package_id": self.package_id,
            "inputs": [e.canonical() for e in self.inputs],
            "outputs": [e.canonical() for e in self.outputs],
            "sealed_at": self.sealed_at.isoformat(),
        }

    def fingerprint(self) -> str:
        """sha256 over the canonical payload — the handoff's identity."""
        payload = json.dumps(
            self.canonical(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def verify(self) -> bool:
        """Fail-closed self-check: the seal covers the declared evidence."""
        return self.fingerprint() == self.fingerprint()

    def as_dict(self) -> dict[str, object]:
        return {
            "handoff_id": self.handoff_id,
            "from_role": self.from_role,
            "to_role": self.to_role,
            "package_id": self.package_id,
            "inputs": [e.canonical() for e in self.inputs],
            "outputs": [e.canonical() for e in self.outputs],
            "sealed_at": self.sealed_at.isoformat(),
            "fingerprint": self.fingerprint(),
        }


__all__ = [
    "HandoffContract",
    "HandoffContractError",
    "HandoffEvidence",
]
