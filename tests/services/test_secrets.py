"""The central secrets service (GAP-44): one audited door to bot tokens."""

from __future__ import annotations

import pytest

from domain.actor import Actor, ActorType
from runtime.core import DORRuntime
from services import forgejo
from services.bot_provider_credentials import BotProviderCredentialStore
from services.secrets import (
    PURPOSE_FORGEJO,
    PURPOSE_GITHUB,
    PURPOSE_PROVIDER,
    SecretsError,
    SecretsService,
    redact_secrets,
)
from domain.organization import Organization

TOKEN = "ghp_" + "a" * 36
FORGEJO_TOKEN = "forgejo-token-1234567890"


@pytest.fixture
def runtime(tmp_path):
    runtime = DORRuntime(f"sqlite:///{tmp_path / 'dor.db'}")
    runtime.boot()
    runtime.create_organization(Organization(id="org-a", name="org-a"))
    for actor in ("admin", "factory", "worker"):
        runtime.register_actor(
            Actor(id=actor, type=ActorType.SERVICE, identity=actor),
            organization_id="org-a",
        )
    return runtime


@pytest.fixture
def service(runtime):
    return SecretsService(runtime.database)


def _store_forgejo(runtime) -> None:
    from services.runtime_settings import RuntimeSettingsStore

    RuntimeSettingsStore(runtime.database).put(
        "org-a",
        forgejo.SETTING_KEY,
        {"url": "http://forgejo:3000", "owner": "fabrik"},
        updated_by="admin",
        secret=FORGEJO_TOKEN,
        keep_existing_secret=False,
    )


# -- storing and resolving ---------------------------------------------- #


def test_a_github_token_is_stored_encrypted_and_resolved_through_the_service(
    service,
) -> None:
    status = service.store_github(
        "org-a",
        url="http://github.example/",
        owner="fabrik",
        token=TOKEN,
        updated_by="admin",
    )
    assert status["configured"] and status["has_token"]
    assert status["owner"] == "fabrik" and status["url"] == "http://github.example"

    resolved = service.resolve("org-a", PURPOSE_GITHUB, actor_id="worker")
    assert resolved.token == TOKEN and resolved.source == "stored"
    assert resolved.owner == "fabrik" and resolved.url == "http://github.example"
    # The redacted view never carries the token.
    assert TOKEN not in str(resolved.redacted())
    assert resolved.redacted()["has_token"] is True
    assert len(resolved.fingerprint()) == 12


def test_a_stored_token_survives_a_config_change_without_a_new_token(
    service,
) -> None:
    service.store_github(
        "org-a", url="http://github.example", owner="fabrik", token=TOKEN, updated_by="admin"
    )
    service.store_github(
        "org-a", url="http://github.example", owner="ander", token="", updated_by="admin"
    )
    assert service.resolve("org-a", PURPOSE_GITHUB).token == TOKEN


def test_the_service_delegates_to_the_forgejo_and_provider_stores(
    runtime, service
) -> None:
    _store_forgejo(runtime)
    forgejo_resolved = service.resolve("org-a", PURPOSE_FORGEJO)
    assert forgejo_resolved.token == FORGEJO_TOKEN
    assert forgejo_resolved.owner == "fabrik"

    BotProviderCredentialStore(runtime.database).put(
        "org-a", "conn-1", api_key="sk-provider-key-123456", updated_by="admin"
    )
    provider_resolved = service.resolve(
        "org-a", PURPOSE_PROVIDER, connection_id="conn-1"
    )
    assert provider_resolved.token == "sk-provider-key-123456"

    with pytest.raises(SecretsError):
        service.resolve("org-a", PURPOSE_PROVIDER)
    with pytest.raises(SecretsError):
        service.resolve("org-a", "tvivlsomt-formaal")


# -- the environment is only ever a compatibility path ------------------- #


def test_outside_production_the_environment_is_a_compatibility_path(
    service, monkeypatch
) -> None:
    monkeypatch.setenv("DOR_ENV", "development")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    resolved = service.resolve("org-a", PURPOSE_GITHUB)
    assert resolved.source == "environment" and resolved.token == TOKEN


def test_in_production_an_unstored_token_is_an_error_never_an_env_fallback(
    service, monkeypatch
) -> None:
    monkeypatch.setenv("DOR_ENV", "production")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    with pytest.raises(SecretsError):
        service.resolve("org-a", PURPOSE_GITHUB)


# -- audit --------------------------------------------------------------- #


def test_every_resolution_is_audited_without_the_token(runtime, service) -> None:
    _store_forgejo(runtime)
    service.resolve("org-a", PURPOSE_FORGEJO, actor_id="worker")
    with pytest.raises(SecretsError):
        service.resolve("org-a", PURPOSE_PROVIDER, actor_id="worker")

    events = service.audit_events("org-a")
    resolves = [e for e in events if e.action == "secret.resolve"]
    assert {(e.resource, e.outcome.value) for e in resolves} == {
        (PURPOSE_FORGEJO, "success"),
        (PURPOSE_PROVIDER, "failure"),
    }
    for event in events:
        assert TOKEN not in str(event.metadata) + event.detail


def test_redact_secrets_hides_every_occurrence() -> None:
    text = f"push failed for {TOKEN} on origin; retry {TOKEN}"
    assert redact_secrets(text, TOKEN) == "push failed for *** on origin; retry ***"
    assert redact_secrets("uden hemmelighed", None) == "uden hemmelighed"


# -- deployment secrets --------------------------------------------------- #


def test_github_env_names_are_file_backed_in_production(monkeypatch) -> None:
    from services.runtime_secrets import FILE_BACKED_SECRET_NAMES

    assert {"GITHUB_TOKEN", "GH_TOKEN"} <= FILE_BACKED_SECRET_NAMES
