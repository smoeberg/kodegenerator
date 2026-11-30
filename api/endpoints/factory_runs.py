"""Factory runs: what a milestone is doing, for the board and the GUI.

The worker that runs a milestone (on the worker host, where git and the
coding agents are) writes the milestone state, its event log and the agent
logs here; the GUI reads them. Two kinds of caller:

* **the factory worker** signs in with its worker identity
  (``POST .../worker-token``) and gets a short-lived token bound to one
  organization; only it may write;
* **a member of the organization** (a user token) may read.

This router authenticates its own requests, so it is mounted outside the
user-only canonical routers.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from api.auth import (
    ALGORITHM,
    IS_PRODUCTION,
    authenticate_access_token,
    create_access_token,
)
from api.dependencies import get_dor, get_factory_run_store, get_worker_identity_store
from infrastructure.persistence.factory_run_store import (
    FactoryRunConflict,
    FactoryRunError,
    FactoryRunNotFound,
    FactoryRunStore,
)
from infrastructure.persistence.models import OrganizationMembershipModel
from runtime.core import DORRuntime
from services.jwt_keyring import JWTKeyRejectedError, JWTKeyRing
from services.worker_identity import (
    WorkerIdentityConflictError,
    WorkerIdentityError,
    WorkerIdentityStore,
)

router = APIRouter(
    prefix="/api/v1/factory/organizations/{organization_id}",
    tags=["factory_runs"],
)

#: The one capability a factory worker identity carries.
FACTORY_RUN_CAPABILITY = "factory.run"
WORKER_TOKEN_TYPE = "factory-worker"
WORKER_TOKEN_MINUTES = 30
MAX_EVENTS_PER_CALL = 500


class Caller(BaseModel):
    kind: str  # "worker" | "user"
    name: str


class WorkerTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service_id: str = Field(min_length=1, max_length=128)
    instance_id: str = Field(min_length=1, max_length=128)
    credential: SecretStr = Field(min_length=32, max_length=512)


class WorkerTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class RegisterWorkerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service_id: str = Field(min_length=1, max_length=128)
    credential: SecretStr = Field(min_length=32, max_length=512)


class EventBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    events: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_EVENTS_PER_CALL)


class AgentLogContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=2)


# --------------------------------------------------------------------- #
# Authentication
# --------------------------------------------------------------------- #
def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return authorization.split(" ", 1)[1].strip()


def _worker_claims(token: str) -> dict[str, Any] | None:
    """The claims of a valid factory-worker token, or None if it is not one."""
    import jwt

    try:
        keyring = JWTKeyRing.from_environment(production=IS_PRODUCTION)
        header = jwt.get_unverified_header(token)
        if header.get("alg") != ALGORITHM:
            return None
        payload = jwt.decode(
            token, keyring.verification_key(header.get("kid")), algorithms=[ALGORITHM]
        )
    except (jwt.PyJWTError, JWTKeyRejectedError):
        return None
    return payload if payload.get("typ") == WORKER_TOKEN_TYPE else None


def _caller(
    organization_id: str,
    authorization: str | None,
    dor: DORRuntime,
    identities: WorkerIdentityStore,
) -> Caller:
    token = _bearer(authorization)
    claims = _worker_claims(token)
    if claims is not None:
        if claims.get("org") != organization_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Organization access denied")
        try:
            identities.require_active(
                organization_id=organization_id,
                service_id=str(claims.get("svc")),
                credential_version=claims.get("cv"),
                capability=FACTORY_RUN_CAPABILITY,
            )
        except WorkerIdentityError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Worker identity is no longer valid",
            ) from exc
        return Caller(kind="worker", name=f"{claims.get('svc')}@{claims.get('inst')}")
    user = authenticate_access_token(token)
    with dor.database.session() as session:
        membership = session.get(
            OrganizationMembershipModel, (user.username, organization_id)
        )
    if membership is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Organization access denied")
    return Caller(kind="user", name=user.username)


def _reader(
    organization_id: str,
    authorization: str | None = Header(default=None),
    dor: DORRuntime = Depends(get_dor),
    identities: WorkerIdentityStore = Depends(get_worker_identity_store),
) -> Caller:
    return _caller(organization_id, authorization, dor, identities)


def _writer(caller: Caller = Depends(_reader)) -> Caller:
    if caller.kind != "worker":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the factory worker records the run",
        )
    return caller


def _errors(exc: FactoryRunError) -> HTTPException:
    if isinstance(exc, FactoryRunNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, FactoryRunConflict):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc))


# --------------------------------------------------------------------- #
# Worker identity
# --------------------------------------------------------------------- #
@router.post("/workers", status_code=status.HTTP_201_CREATED)
def register_worker(
    organization_id: str,
    request: RegisterWorkerRequest,
    authorization: str | None = Header(default=None),
    dor: DORRuntime = Depends(get_dor),
    identities: WorkerIdentityStore = Depends(get_worker_identity_store),
) -> dict[str, Any]:
    """An organization admin registers the factory worker's identity.

    The worker generates its own credential and sends it once; DOR keeps only
    a salted hash. Registering the same identity again with another credential
    is refused rather than silently replacing it.
    """
    user = authenticate_access_token(_bearer(authorization))
    with dor.database.session() as session:
        membership = session.get(
            OrganizationMembershipModel, (user.username, organization_id)
        )
    if membership is None or not membership.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "organization_admin_required")
    try:
        identities.provision(
            organization_id=organization_id,
            service_id=request.service_id,
            credential=request.credential.get_secret_value(),
            capabilities=(FACTORY_RUN_CAPABILITY,),
        )
    except WorkerIdentityConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return {
        "organization_id": organization_id,
        "service_id": request.service_id,
        "capabilities": [FACTORY_RUN_CAPABILITY],
    }


@router.post("/worker-token", response_model=WorkerTokenResponse)
def worker_token(
    organization_id: str,
    request: WorkerTokenRequest,
    identities: WorkerIdentityStore = Depends(get_worker_identity_store),
) -> WorkerTokenResponse:
    try:
        principal = identities.authenticate(
            organization_id=organization_id,
            service_id=request.service_id,
            instance_id=request.instance_id,
            credential=request.credential.get_secret_value(),
        )
    except (WorkerIdentityError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Worker authentication failed",
        ) from exc
    if FACTORY_RUN_CAPABILITY not in principal.capabilities:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not a factory worker")
    token = create_access_token(
        {
            "sub": f"worker:{principal.worker_id}",
            "typ": WORKER_TOKEN_TYPE,
            "org": principal.organization_id,
            "svc": principal.service_id,
            "inst": principal.instance_id,
            "cv": principal.credential_version,
        },
        expires_delta=timedelta(minutes=WORKER_TOKEN_MINUTES),
    )
    return WorkerTokenResponse(access_token=token, expires_in=WORKER_TOKEN_MINUTES * 60)


# --------------------------------------------------------------------- #
# Milestones
# --------------------------------------------------------------------- #
@router.get("/milestones")
def list_milestones(
    organization_id: str,
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    return {"milestones": store.list_milestones(organization_id)}


@router.get("/milestones/{milestone_id}")
def get_milestone(
    organization_id: str,
    milestone_id: str,
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    try:
        return store.get_milestone(organization_id, milestone_id)
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.post("/milestones", status_code=status.HTTP_201_CREATED)
def create_milestone(
    organization_id: str,
    state: dict[str, Any],
    _: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    try:
        return store.create_milestone(organization_id, state)
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.put("/milestones/{milestone_id}")
def put_milestone(
    organization_id: str,
    milestone_id: str,
    state: dict[str, Any],
    _: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    if state.get("milestone_id") != milestone_id:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "milestone id does not match"
        )
    try:
        return store.put_milestone(organization_id, state)
    except FactoryRunError as exc:
        raise _errors(exc) from exc


# --------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------- #
@router.post("/events", status_code=status.HTTP_201_CREATED)
def append_events(
    organization_id: str,
    batch: EventBatch,
    caller: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    try:
        ids = store.append_events(organization_id, caller.name, batch.events)
    except FactoryRunError as exc:
        raise _errors(exc) from exc
    return {"event_ids": ids}


@router.get("/milestones/{milestone_id}/events")
def list_events(
    organization_id: str,
    milestone_id: str,
    after_id: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=2000),
    package: str | None = Query(default=None, max_length=128),
    level: str | None = Query(default=None, pattern="^(debug|info|warning|error)$"),
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    events = store.list_events(
        organization_id,
        milestone_id,
        after_id=after_id,
        limit=limit,
        package_id=package,
        level=level,
    )
    return {"events": events, "last_id": events[-1]["event_id"] if events else after_id}


# --------------------------------------------------------------------- #
# Agent logs
# --------------------------------------------------------------------- #
@router.put("/agent-logs/{digest}")
def put_agent_log(
    organization_id: str,
    digest: str,
    body: AgentLogContent,
    _: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, str]:
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid digest")
    try:
        return {"reference": store.put_agent_log(organization_id, digest, body.content)}
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.get("/agent-logs/{digest}")
def get_agent_log(
    organization_id: str,
    digest: str,
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    try:
        return json.loads(store.get_agent_log(organization_id, digest))
    except FactoryRunError as exc:
        raise _errors(exc) from exc
