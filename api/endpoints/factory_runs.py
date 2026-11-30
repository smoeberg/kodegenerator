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


class CommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern="^(run_sprint|review_sprint|finish|approve)$")
    sprint: int | None = Field(default=None, ge=1)
    decision: str | None = Field(
        default=None, pattern="^(approved|corrected|discarded)$"
    )
    note: str = Field(default="", max_length=2000)


class ClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    milestone_id: str | None = Field(default=None, max_length=128)


class FinishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str = Field(pattern="^(done|failed)$")
    outcome: str = Field(max_length=4000)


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


def _admin_user(
    organization_id: str,
    authorization: str | None = Header(default=None),
    dor: DORRuntime = Depends(get_dor),
) -> Caller:
    """An admin of the organization: the board, who may decide."""
    user = authenticate_access_token(_bearer(authorization))
    with dor.database.session() as session:
        membership = session.get(
            OrganizationMembershipModel, (user.username, organization_id)
        )
    if membership is None or not membership.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "organization_admin_required")
    return Caller(kind="user", name=user.username)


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


# --------------------------------------------------------------------- #
# Commands: the board decides in the GUI, the worker carries it out
# --------------------------------------------------------------------- #
@router.post("/milestones/{milestone_id}/commands", status_code=status.HTTP_201_CREATED)
def request_command(
    organization_id: str,
    milestone_id: str,
    request: CommandRequest,
    board: Caller = Depends(_admin_user),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    try:
        return store.request_command(
            organization_id,
            milestone_id,
            request.kind,
            request.model_dump(exclude={"kind"}, exclude_none=True),
            board.name,
        )
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.get("/milestones/{milestone_id}/commands")
def list_commands(
    organization_id: str,
    milestone_id: str,
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    return {"commands": store.list_commands(organization_id, milestone_id)}


@router.post("/commands/claim")
def claim_command(
    organization_id: str,
    request: ClaimRequest,
    worker: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    return {
        "command": store.claim_command(
            organization_id, worker.name, milestone_id=request.milestone_id
        )
    }


@router.post("/commands/abandon")
def abandon_commands(
    organization_id: str,
    worker: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    return {"abandoned": store.abandon_commands(organization_id, worker.name)}


@router.post("/commands/{command_id}/finish")
def finish_command(
    organization_id: str,
    command_id: str,
    request: FinishRequest,
    worker: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    try:
        return store.finish_command(
            organization_id,
            command_id,
            worker.name,
            status=request.status,
            outcome=request.outcome,
        )
    except FactoryRunError as exc:
        raise _errors(exc) from exc


# --------------------------------------------------------------------- #
# The approved pipeline, for the worker
# --------------------------------------------------------------------- #
@router.get("/pipelines/{workflow_id}")
def pipeline_for_worker(
    organization_id: str,
    workflow_id: str,
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """The pipeline status and its gates, as ``/pipeline/{id}`` and
    ``/api/v1/pipeline-gates/{id}`` give them to a user, so the worker can
    verify the pipeline before every command without a user's token."""
    from api.endpoints.pipeline import (
        _create_pipeline_orchestrator,
        _workflow_for_organization,
    )
    from api.schemas.pipeline import PipelineStatusResponse

    orchestrator = _create_pipeline_orchestrator(dor, organization_id)
    try:
        workflow = _workflow_for_organization(
            orchestrator, workflow_id, organization_id
        )
    except (AttributeError, LookupError) as exc:
        # An id the pipeline registry does not hold falls through to a lookup
        # without context; it is simply not a pipeline of this organization.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pipeline not found") from exc
    try:
        pipeline = PipelineStatusResponse(
            **orchestrator.get_pipeline_status(workflow_id)
        ).model_dump(mode="json")
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pipeline not found") from exc
    pending = {
        t.gate_id
        for t in workflow.transitions
        if t.from_state == workflow.current_state and t.gate_id
    }
    gates = [
        {
            "id": gate.id,
            "name": gate.name,
            "description": gate.description,
            "resolved": gate.decision_id is not None,
            "pending": gate.id in pending and gate.decision_id is None,
        }
        for gate in workflow.gates
    ]
    return {"pipeline": pipeline, "gates": gates}


# --------------------------------------------------------------------- #
# Factory setup (Administration → Fabriksopsætning)
# --------------------------------------------------------------------- #
class ApplySetupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    catalog_log: list[str] = Field(default_factory=list, max_length=200)


def _encryption_ready() -> bool:
    from services.runtime_settings import SettingsEncryptionUnavailable, _fernet

    try:
        _fernet()
    except SettingsEncryptionUnavailable:
        return False
    return True


@router.get("/setup")
def get_setup(
    organization_id: str,
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """The factory's setup: what is applied, which keys are stored, what is planned."""
    from execution.factory_setup import SETTING_KEY, load_config
    from services.bot_provider_credentials import BotProviderCredentialStore
    from services.runtime_settings import RuntimeSettingsStore

    config = load_config()
    row = RuntimeSettingsStore(dor.database).get(organization_id, SETTING_KEY)
    credentials = BotProviderCredentialStore(dor.database)
    return {
        "encryption_ready": _encryption_ready(),
        "applied": (row or {}).get("value"),
        "connections": [
            {
                "connection_id": c["connection_id"],
                "brand": c["brand"],
                "endpoint": c["endpoint"],
                "credential_configured": credentials.status(
                    organization_id, c["connection_id"]
                )["credential_configured"],
            }
            for c in config["connections"]
        ],
        "roles": [
            {
                "role": p["role"],
                "bot_profile_id": p["bot_profile_id"],
                "deployment_id": p["deployment_id"],
                "brand": next(
                    c["brand"]
                    for d in config["deployments"]
                    if d["deployment_id"] == p["deployment_id"]
                    for c in config["connections"]
                    if c["connection_id"] == d["connection_id"]
                ),
            }
            for p in config["profiles"]
        ],
        "agents": {
            slot: {k: v for k, v in agent.items() if k != "key_env"}
            for slot, agent in config["agents"].items()
        },
    }


@router.put("/setup")
def apply_setup(
    organization_id: str,
    request: ApplySetupRequest,
    board: Caller = Depends(_admin_user),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Record the factory setup once the Bot Catalog entries exist.

    Every role's profile is resolved first, exactly as a run will resolve it
    (active, with a stored key); one that does not resolve refuses the setup,
    so a stored setup is one the factory can run.
    """
    from api.dependencies import resolve_bot_model_for
    from execution.factory_setup import SETTING_KEY, load_config, setup_record
    from services.bot_llm_runtime import BotModelResolutionError
    from services.runtime_settings import RuntimeSettingsStore

    if not _encryption_ready():
        raise HTTPException(
            status.HTTP_409_CONFLICT, "DOR has no encryption root for stored keys"
        )
    config = load_config()
    problems = []
    for profile in config["profiles"]:
        try:
            resolve_bot_model_for(organization_id, profile["bot_profile_id"])
        except BotModelResolutionError as exc:
            problems.append(f"{profile['role']}: {exc}")
    if problems:
        raise HTTPException(status.HTTP_409_CONFLICT, "; ".join(problems))
    record = setup_record(
        config, applied_by=board.name, catalog_log=request.catalog_log
    )
    RuntimeSettingsStore(dor.database).put(
        organization_id, SETTING_KEY, record, updated_by=board.name
    )
    return record
