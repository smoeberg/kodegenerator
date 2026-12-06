"""Ownership and privilege registries for bots (D2, GAP-26/27/28/45)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from domain.factory_work import WriteScope
from phase4.agent_registry.bot_profiles import (
    BotBudgetPolicy,
    BotDataPolicy,
    BotOwnershipPolicy,
    BotProfile,
)
from services.branch_claims import (
    BranchClaimConflictError,
    BranchClaimError,
    BranchClaimRegistry,
)


def test_the_privilege_model_is_explicit_per_bot() -> None:
    policy = BotOwnershipPolicy(
        allowed_paths=("src/rules", "tests/rules"),
        network_allowlist=("forgejo.internal",),
        branch_prefix="bots/rules-bot/",
    )
    assert policy.canonical() == {
        "allowed_paths": ["src/rules", "tests/rules"],
        "denied_paths": [],
        "network_allowlist": ["forgejo.internal"],
        "branch_prefix": "bots/rules-bot/",
    }
    with pytest.raises(ValueError, match="relative"):
        BotOwnershipPolicy(allowed_paths=("/etc",))
    with pytest.raises(ValueError, match="relative"):
        BotOwnershipPolicy(allowed_paths=("src/../secrets",))
    with pytest.raises(ValueError, match="prefix"):
        BotOwnershipPolicy(branch_prefix="no-trailing-slash")
    with pytest.raises(ValueError, match="bare hosts"):
        BotOwnershipPolicy(network_allowlist=("https://x.example",))


def test_a_bot_owns_its_paths_and_nothing_else() -> None:
    policy = BotOwnershipPolicy(allowed_paths=("src/rules", "tests/rules"))
    assert policy.admits(("src/rules/store.py", "tests/rules/test_store.py"))
    assert not policy.admits(("src/metrics/record.py",))
    # Denied wins over any coverage.
    denied = BotOwnershipPolicy(denied_paths=("contracts",))
    assert not denied.admits(("contracts/rules.py",))
    # An unregistered bot cannot be proven to own anything: no policy
    # admits no scope.
    assert not BotOwnershipPolicy().admits(("src/rules/store.py",))


def test_the_profile_carries_the_ownership_policy_through_the_fingerprint() -> None:
    base = dict(
        bot_profile_id="bot-1",
        organization_id="org-1",
        agent_identity="a" * 64,
        display_name="Rules bot",
        deployment_id="dep-1",
        deployment_revision=1,
        prompt_version="pv-1",
        capabilities=("code",),
        data_policy=BotDataPolicy(),
        budget_policy=BotBudgetPolicy(),
    )
    plain = BotProfile(**base)
    owned = BotProfile(
        **base,
        ownership_policy=BotOwnershipPolicy(
            allowed_paths=("src/rules",), branch_prefix="bots/rules-bot/"
        ),
    )
    assert owned.ownership_policy is not None
    assert owned.fingerprint != plain.fingerprint
    # The policy is re-validated through the profile: an invalid one fails.
    with pytest.raises(ValueError, match="relative"):
        BotProfile(
            **base,
            ownership_policy=BotOwnershipPolicy(allowed_paths=("/etc",)),
        )


def test_one_active_branch_per_bot_per_work_unit() -> None:
    registry = BranchClaimRegistry()
    registry.claim("bot-a", "wu-1", "bots/bot-a/wu-1")
    # Same bot re-claiming the same branch is idempotent.
    registry.claim("bot-a", "wu-1", "bots/bot-a/wu-1")
    # A second branch for the same work unit is a conflict.
    with pytest.raises(BranchClaimConflictError, match="already claims"):
        registry.claim("bot-a", "wu-1", "bots/bot-a/wu-1-b")
    # Another bot cannot claim the same branch while it is active.
    with pytest.raises(BranchClaimConflictError, match="claimed by 'bot-a'"):
        registry.claim("bot-b", "wu-2", "bots/bot-a/wu-1")


def test_the_push_gate_validates_the_claim_again() -> None:
    registry = BranchClaimRegistry()
    registry.claim("bot-a", "wu-1", "bots/bot-a/wu-1")
    registry.validate_push("bot-a", "wu-1", "bots/bot-a/wu-1")
    with pytest.raises(BranchClaimError, match="holds no active claim"):
        registry.validate_push("bot-b", "wu-9", "bots/bot-b/wu-9")
    with pytest.raises(BranchClaimError, match="claimed .* not"):
        registry.validate_push("bot-a", "wu-1", "bots/other/wu-1")
    registry.release("bot-a", "wu-1")
    with pytest.raises(BranchClaimError, match="no active claim"):
        registry.validate_push("bot-a", "wu-1", "bots/bot-a/wu-1")


def test_a_claim_outlives_its_ttl_and_can_be_reclaimed() -> None:
    start = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    clock = {"now": start}
    registry = BranchClaimRegistry(now=lambda: clock["now"])
    registry.claim("bot-a", "wu-1", "bots/bot-a/wu-1")
    clock["now"] = start + timedelta(seconds=901)
    # The expired claim no longer gates the push...
    with pytest.raises(BranchClaimError, match="no active claim"):
        registry.validate_push("bot-a", "wu-1", "bots/bot-a/wu-1")
    # ...and the branch is claimable again.
    registry.claim("bot-b", "wu-1", "bots/bot-a/wu-1")


def test_a_branch_outside_the_registered_prefix_is_refused() -> None:
    registry = BranchClaimRegistry()
    with pytest.raises(BranchClaimError, match="outside this bot's prefix"):
        registry.claim(
            "bot-a",
            "wu-1",
            "main-sneak",
            branch_prefix="bots/bot-a/",
        )


def test_the_write_scope_and_the_ownership_policy_fit_together() -> None:
    """GAP-27: a package can only go to a bot whose ownership admits it."""
    bot = BotOwnershipPolicy(allowed_paths=("src/rules", "tests/rules"))
    package_scope = WriteScope(("src/rules", "tests/rules"))
    assert bot.admits(package_scope.allowed_paths)
    other_scope = WriteScope(("src/metrics",))
    assert not bot.admits(other_scope.allowed_paths)
