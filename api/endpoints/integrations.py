"""Authenticated external-integration configuration and health endpoints."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from infrastructure.persistence.models import OrganizationMembershipModel
from runtime.core import DORRuntime
from services.implementation_ai_settings import (
    effective_implementation_ai_config,
    probe_implementation_ai,
    public_implementation_ai_config,
    save_implementation_ai_config,
)
from services.redmine_client import check_redmine_health
from services.runtime_settings import (
    RuntimeSettingsStore,
    SettingsEncryptionUnavailable,
    SettingsSecretUnreadable,
)

router = APIRouter(prefix="/api/v1/integrations", tags=["integrations"])
_REDMINE_KEY = "integration.redmine"


class RedmineTrackers(BaseModel):
    """Tracker names in Redmine for DOR's view (decision 44)."""

    requirement: str = Field(default="Krav", min_length=1, max_length=255)
    task: str = Field(default="Opgave", min_length=1, max_length=255)
    change: str = Field(default="Kravændring", min_length=1, max_length=255)


class RedmineConfigRequest(BaseModel):
    organization_id: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=1, max_length=2048)
    # The project DOR's error tickets go to; each DOR project gets its own.
    project_id: str = Field(min_length=1, max_length=255)
    api_key: str | None = Field(default=None, max_length=4096)
    trackers: RedmineTrackers = Field(default_factory=RedmineTrackers)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        try:
            parsed = urlparse(value)
        except ValueError as exc:
            raise ValueError("URL'en er ugyldig") from exc
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("URL'en skal starte med http:// eller https://")
        if parsed.username or parsed.password:
            raise ValueError("Brugernavn eller adgangskode må ikke ligge i URL'en")
        return value

    @field_validator("organization_id", "project_id")
    @classmethod
    def strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Værdien er påkrævet")
        return value


class RedmineConfigResponse(BaseModel):
    organization_id: str
    url: str
    project_id: str
    api_key_configured: bool
    trackers: RedmineTrackers = Field(default_factory=RedmineTrackers)
    source: str
    updated_by: str | None = None
    updated_at: datetime | None = None


class ImplementationAIConfigRequest(BaseModel):
    organization_id: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=255)
    base_url: str = Field(min_length=1, max_length=2048)
    api_key: str | None = Field(default=None, max_length=4096)

    @field_validator("organization_id", "model", "base_url")
    @classmethod
    def strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Værdien er påkrævet")
        return value


class ImplementationAIConfigResponse(BaseModel):
    organization_id: str
    provider: str
    model: str
    base_url: str
    api_key_configured: bool
    source: str
    active_for_new_tasks: bool
    applies_to: str
    updated_by: str | None = None
    updated_at: datetime | None = None


def _membership(
    dor: DORRuntime,
    *,
    username: str,
    organization_id: str,
    require_admin: bool,
) -> OrganizationMembershipModel:
    with dor.database.session() as session:
        membership = session.get(
            OrganizationMembershipModel,
            (username, organization_id),
        )
    if membership is None or (require_admin and not membership.is_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": (
                    "organization_admin_required"
                    if require_admin
                    else "organization_membership_required"
                )
            },
        )
    return membership


def _effective_config(dor: DORRuntime, organization_id: str) -> dict[str, Any]:
    store = RuntimeSettingsStore(dor.database)
    row = store.get(organization_id, _REDMINE_KEY)
    env_url = os.getenv("REDMINE_URL", "").strip().rstrip("/")
    env_project = os.getenv("REDMINE_PROJECT_ID", "").strip()
    env_key = os.getenv("REDMINE_API_KEY", "").strip()
    if row is None:
        return {
            "organization_id": organization_id,
            "url": env_url,
            "project_id": env_project,
            "api_key": env_key or None,
            "api_key_configured": bool(env_key),
            "source": "environment" if (env_url or env_project or env_key) else "none",
            "updated_by": None,
            "updated_at": None,
        }
    value = row["value"]
    try:
        stored_key = store.secret(organization_id, _REDMINE_KEY)
    except (SettingsEncryptionUnavailable, SettingsSecretUnreadable) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "settings_secret_unavailable", "message": str(exc)},
        ) from exc
    return {
        "organization_id": organization_id,
        "url": str(value.get("url") or "").strip().rstrip("/"),
        "project_id": str(value.get("project_id") or "").strip(),
        "api_key": stored_key or env_key or None,
        "api_key_configured": bool(stored_key or env_key),
        "trackers": dict(value.get("trackers") or {}),
        "source": "database",
        "updated_by": row["updated_by"],
        "updated_at": row["updated_at"],
    }


def _public(config: dict[str, Any]) -> RedmineConfigResponse:
    return RedmineConfigResponse(
        organization_id=config["organization_id"],
        url=config["url"],
        project_id=config["project_id"],
        api_key_configured=config["api_key_configured"],
        trackers=RedmineTrackers(**(config.get("trackers") or {})),
        source=config["source"],
        updated_by=config["updated_by"],
        updated_at=config["updated_at"],
    )


def _ai_config_or_503(dor: DORRuntime, organization_id: str) -> dict[str, Any]:
    try:
        return effective_implementation_ai_config(dor.database, organization_id)
    except (SettingsEncryptionUnavailable, SettingsSecretUnreadable) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "settings_secret_unavailable", "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_ai_configuration", "message": str(exc)},
        ) from exc


@router.get("/ai/config", response_model=ImplementationAIConfigResponse)
def get_implementation_ai_config(
    organization_id: str,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> ImplementationAIConfigResponse:
    """Return browser-safe implementation-AI settings for one organization."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=organization_id,
        require_admin=True,
    )
    return ImplementationAIConfigResponse(
        **public_implementation_ai_config(_ai_config_or_503(dor, organization_id))
    )


@router.put("/ai/config", response_model=ImplementationAIConfigResponse)
def put_implementation_ai_config(
    request: ImplementationAIConfigRequest,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> ImplementationAIConfigResponse:
    """Persist the model/endpoint; the API key is encrypted and never echoed."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=request.organization_id,
        require_admin=True,
    )
    try:
        config = save_implementation_ai_config(
            dor.database,
            request.organization_id,
            model=request.model,
            base_url=request.base_url,
            updated_by=current_user.username,
            api_key=request.api_key,
        )
    except SettingsEncryptionUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "settings_encryption_not_configured",
                "message": "Systemet mangler sin krypteringsnøgle til hemmelige indstillinger.",
            },
        ) from exc
    except (SettingsSecretUnreadable, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_ai_configuration", "message": str(exc)},
        ) from exc
    return ImplementationAIConfigResponse(
        **public_implementation_ai_config(config)
    )


@router.post("/ai/test")
def test_implementation_ai_connection(
    organization_id: str,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Verify endpoint, credential and model without sending a generation request."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=organization_id,
        require_admin=True,
    )
    return probe_implementation_ai(_ai_config_or_503(dor, organization_id))


@router.get("/redmine/config", response_model=RedmineConfigResponse)
def get_redmine_config(
    organization_id: str,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> RedmineConfigResponse:
    """Return non-secret Redmine configuration for one accessible organization."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=organization_id,
        require_admin=False,
    )
    return _public(_effective_config(dor, organization_id))


@router.put("/redmine/config", response_model=RedmineConfigResponse)
def put_redmine_config(
    request: RedmineConfigRequest,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> RedmineConfigResponse:
    """Persist Redmine settings; the API key is encrypted and never echoed back."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=request.organization_id,
        require_admin=True,
    )
    store = RuntimeSettingsStore(dor.database)
    try:
        store.put(
            request.organization_id,
            _REDMINE_KEY,
            {
                "url": request.url,
                "project_id": request.project_id,
                "trackers": request.trackers.model_dump(),
            },
            updated_by=current_user.username,
            secret=request.api_key,
            keep_existing_secret=True,
        )
    except SettingsEncryptionUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "settings_encryption_not_configured",
                "message": "Systemet mangler sin krypteringsnøgle til hemmelige indstillinger.",
            },
        ) from exc
    return _public(_effective_config(dor, request.organization_id))


@router.post("/redmine/test")
def test_redmine_connection(
    organization_id: str,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Test the saved configuration without returning credentials or upstream payloads."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=organization_id,
        require_admin=False,
    )
    config = _effective_config(dor, organization_id)
    return check_redmine_health(
        base_url=config["url"],
        api_key=config["api_key"],
        project_id=config["project_id"],
    )


@router.get("/redmine/health")
def redmine_health(
    organization_id: str | None = None,
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Verify Redmine without exposing credentials; env fallback remains migration-safe."""
    if not organization_id:
        return check_redmine_health()
    config = _effective_config(dor, organization_id)
    return check_redmine_health(
        base_url=config["url"],
        api_key=config["api_key"],
        project_id=config["project_id"],
    )


# --------------------------------------------------------------------- #
# Forgejo: the store for the factory's code (decision 44)
# --------------------------------------------------------------------- #


class ForgejoConfigRequest(BaseModel):
    organization_id: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=1, max_length=2048)
    owner: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9_.-]+$")
    token: str | None = Field(default=None, max_length=4096)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        from services.forgejo import clean_url

        return clean_url(value)

    @field_validator("organization_id", "owner")
    @classmethod
    def strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Værdien er påkrævet")
        return value


class ForgejoConfigResponse(BaseModel):
    organization_id: str
    url: str
    owner: str
    token_configured: bool
    updated_by: str | None = None
    updated_at: datetime | None = None


def _forgejo(dor: DORRuntime, organization_id: str) -> dict[str, Any]:
    from services.forgejo import load

    try:
        config = load(dor.database, organization_id)
    except (SettingsEncryptionUnavailable, SettingsSecretUnreadable) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error": "settings_secret_unavailable", "message": str(exc)},
        ) from exc
    return config or {
        "url": "",
        "owner": "",
        "token": "",
        "updated_by": None,
        "updated_at": None,
    }


def _forgejo_public(organization_id: str, config: dict[str, Any]) -> ForgejoConfigResponse:
    return ForgejoConfigResponse(
        organization_id=organization_id,
        url=config["url"],
        owner=config["owner"],
        token_configured=bool(config["token"]),
        updated_by=config["updated_by"],
        updated_at=config["updated_at"],
    )


@router.get("/forgejo/config", response_model=ForgejoConfigResponse)
def get_forgejo_config(
    organization_id: str,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> ForgejoConfigResponse:
    """Forgejo address and owner; whether a token is stored, never the token."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=organization_id,
        require_admin=False,
    )
    return _forgejo_public(organization_id, _forgejo(dor, organization_id))


@router.put("/forgejo/config", response_model=ForgejoConfigResponse)
def put_forgejo_config(
    request: ForgejoConfigRequest,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> ForgejoConfigResponse:
    """Store the Forgejo settings; the token is encrypted and never echoed back."""
    from services.forgejo import SETTING_KEY

    _membership(
        dor,
        username=current_user.username,
        organization_id=request.organization_id,
        require_admin=True,
    )
    try:
        RuntimeSettingsStore(dor.database).put(
            request.organization_id,
            SETTING_KEY,
            {"url": request.url, "owner": request.owner},
            updated_by=current_user.username,
            secret=(request.token or "").strip() or None,
            keep_existing_secret=True,
        )
    except SettingsEncryptionUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "settings_encryption_not_configured",
                "message": "Systemet mangler sin krypteringsnøgle til hemmelige indstillinger.",
            },
        ) from exc
    return _forgejo_public(
        request.organization_id, _forgejo(dor, request.organization_id)
    )


@router.post("/forgejo/test")
def test_forgejo_connection(
    organization_id: str,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Sign in with the stored token and find the owner; bounded result only."""
    from services.forgejo import check

    _membership(
        dor,
        username=current_user.username,
        organization_id=organization_id,
        require_admin=True,
    )
    config = _forgejo(dor, organization_id)
    return check(config["url"], config["owner"], config["token"])


class GithubConfigRequest(BaseModel):
    """GitHub integration (GAP-44): the secondary code store behind Forgejo."""

    organization_id: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=1, max_length=2048)
    owner: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9_.-]+$")
    token: str | None = Field(default=None, max_length=4096)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        from services.forgejo import clean_url

        return clean_url(value)

    @field_validator("organization_id", "owner")
    @classmethod
    def strip_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Værdien er påkrævet")
        return value


class GithubConfigResponse(BaseModel):
    organization_id: str
    url: str
    owner: str
    token_configured: bool
    updated_by: str | None = None
    updated_at: datetime | None = None


def _github_public(organization_id: str, status_map: dict[str, Any]) -> GithubConfigResponse:
    return GithubConfigResponse(
        organization_id=organization_id,
        url=status_map.get("url") or "",
        owner=status_map.get("owner") or "",
        token_configured=bool(status_map.get("has_token")),
        updated_by=status_map.get("updated_by"),
        updated_at=status_map.get("updated_at"),
    )


def _secrets(dor: DORRuntime):
    from services.secrets import SecretsService

    return SecretsService(dor.database)


@router.get("/github/config", response_model=GithubConfigResponse)
def get_github_config(
    organization_id: str,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> GithubConfigResponse:
    """GitHub address and owner; whether a token is stored, never the token."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=organization_id,
        require_admin=False,
    )
    return _github_public(organization_id, _secrets(dor).github_status(organization_id))


@router.put("/github/config", response_model=GithubConfigResponse)
def put_github_config(
    request: GithubConfigRequest,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> GithubConfigResponse:
    """Store the GitHub settings; the token is encrypted and never echoed back."""
    _membership(
        dor,
        username=current_user.username,
        organization_id=request.organization_id,
        require_admin=True,
    )
    try:
        new_status = _secrets(dor).store_github(
            request.organization_id,
            url=request.url,
            owner=request.owner,
            token=(request.token or "").strip() or "",
            updated_by=current_user.username,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "invalid_github_config", "message": str(exc)},
        ) from exc
    except SettingsEncryptionUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "settings_encryption_not_configured",
                "message": "Systemet mangler sin krypteringsnøgle til hemmelige indstillinger.",
            },
        ) from exc
    return _github_public(request.organization_id, new_status)


@router.post("/github/test")
def test_github_connection(
    organization_id: str,
    current_user: User = Depends(get_current_active_user),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Sign in with the stored token; bounded result, the token never leaves."""
    import requests

    from services.secrets import SecretsError

    _membership(
        dor,
        username=current_user.username,
        organization_id=organization_id,
        require_admin=True,
    )
    try:
        resolved = _secrets(dor).resolve(
            organization_id,
            "github",
            actor_id=current_user.username,
        )
    except SecretsError as exc:
        return {"integration": "github", "configured": False, "verified": False, "error": str(exc)}
    result: dict[str, Any] = {
        "integration": "github",
        "configured": True,
        "reachable": False,
        "verified": False,
        "user": None,
        "error": None,
    }
    api_base = resolved.url.rstrip("/")
    if "github.com" in api_base:
        api_base = "https://api.github.com"
    try:
        response = requests.get(
            f"{api_base}/user",
            headers={"Authorization": f"Bearer {resolved.token}"},
            timeout=(3.05, 10.0),
        )
    except requests.Timeout:
        result["error"] = "timeout"
        return result
    except requests.RequestException:
        result["error"] = "connection_error"
        return result
    result["reachable"] = True
    if response.status_code in {401, 403}:
        result["error"] = "authentication_failed"
        return result
    if response.status_code != 200:
        result["error"] = f"http_{response.status_code}"
        return result
    try:
        result["user"] = str(response.json().get("login") or "") or None
    except ValueError:
        result["error"] = "invalid_response"
        return result
    result["verified"] = True
    return result
