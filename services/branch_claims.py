"""Branch claims in the work queue (D2, GAP-28).

Ejerskab på branch-niveau: én aktiv branch pr. bot pr. opgave, valideret
ved push. Uden claim-registret kan to samtidige bots pushe til samme
branch — sidste writer vinder, og ingen ved hvem. Et claim er et
leaselignende ejerskab: det tages når en bot overtager et work unit,
bærer dens branch-forventning og valideres igen ved push, så en bot ikke
kan skubbe til en branch den ikke længere ejer (eller aldrig ejede).

Registret er process-lokalt (trådsikret) og holder kun aktive claims;
et work units lejekontrakt bærer branchen videre gennem køen, så
gentilskrivelse efter genstart sker gennem queue-laget.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock

_BRANCH = re.compile(r"^[A-Za-z0-9._/-]+$")

#: How long a claim outlives its last activity before it can be reclaimed.
#: Aligned with the work queue's default lease horizon.
CLAIM_TTL_SECONDS = 900


class BranchClaimError(RuntimeError):
    """The branch is not this bot's to push."""


class BranchClaimConflictError(BranchClaimError):
    """Another active holder owns the branch, or the claim contradicts itself."""


@dataclass(frozen=True)
class BranchClaim:
    bot_id: str
    work_unit_id: str
    branch: str
    claimed_at: datetime

    def active_at(self, at: datetime) -> bool:
        return (at - self.claimed_at).total_seconds() < CLAIM_TTL_SECONDS


def _canonical(name: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{name} must be canonical non-empty text")
    return value


class BranchClaimRegistry:
    """Who may push which branch for which work unit, right now."""

    def __init__(self, *, now: Callable[[], datetime] | None = None) -> None:
        self._claims: dict[str, BranchClaim] = {}
        self._lock = RLock()
        self._now = now or (lambda: datetime.now(timezone.utc))

    @staticmethod
    def _key(bot_id: str, work_unit_id: str) -> str:
        return f"{bot_id}::{work_unit_id}"

    def claim(
        self, bot_id: str, work_unit_id: str, branch: str, *, branch_prefix: str = ""
    ) -> BranchClaim:
        """Register the bot's branch ownership for the work unit.

        Fail-closed: a branch actively claimed by another bot is a
        conflict, a bot claiming a second branch for the same work unit
        is a conflict, and a branch outside the bot's registered prefix
        is refused.
        """
        _canonical("bot_id", bot_id)
        _canonical("work_unit_id", work_unit_id)
        if not _BRANCH.fullmatch(branch):
            raise ValueError("branch must be a canonical branch name")
        if branch_prefix and not branch.startswith(branch_prefix):
            raise BranchClaimError(
                f"branch {branch!r} is outside this bot's prefix {branch_prefix!r}"
            )
        now = self._now()
        with self._lock:
            self._expire(now)
            for claim in self._claims.values():
                if (
                    claim.branch == branch
                    and claim.bot_id != bot_id
                    and claim.active_at(now)
                ):
                    raise BranchClaimConflictError(
                        f"branch {branch!r} is claimed by {claim.bot_id!r}"
                    )
            existing = self._claims.get(self._key(bot_id, work_unit_id))
            if existing and existing.branch != branch and existing.active_at(now):
                raise BranchClaimConflictError(
                    f"{bot_id!r} already claims {existing.branch!r} "
                    f"for {work_unit_id!r}"
                )
            record = BranchClaim(
                bot_id=bot_id,
                work_unit_id=work_unit_id,
                branch=branch,
                claimed_at=now,
            )
            self._claims[self._key(bot_id, work_unit_id)] = record
            return record

    def validate_push(self, bot_id: str, work_unit_id: str, branch: str) -> None:
        """The push gate: the claim must still exist and name this branch."""
        _canonical("bot_id", bot_id)
        _canonical("work_unit_id", work_unit_id)
        with self._lock:
            claim = self._claims.get(self._key(bot_id, work_unit_id))
            if claim is None or not claim.active_at(self._now()):
                raise BranchClaimError(
                    f"{bot_id!r} holds no active claim on {work_unit_id!r}"
                )
            if claim.branch != branch:
                raise BranchClaimError(
                    f"{bot_id!r} claimed {claim.branch!r}, not {branch!r}"
                )

    def release(self, bot_id: str, work_unit_id: str) -> None:
        with self._lock:
            self._claims.pop(self._key(bot_id, work_unit_id), None)

    def _expire(self, now: datetime) -> None:
        expired = [key for key, claim in self._claims.items() if not claim.active_at(now)]
        for key in expired:
            del self._claims[key]

    def snapshot(self) -> tuple[BranchClaim, ...]:
        with self._lock:
            return tuple(self._claims.values())
