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
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from api.auth import (
    ALGORITHM,
    IS_PRODUCTION,
    authenticate_access_token,
    create_access_token,
)
from api.dependencies import (
    get_change_request_store,
    get_dor,
    get_factory_run_store,
    get_requirement_version_store,
    get_worker_identity_store,
)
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
    kind: str = Field(pattern="^(start|run_sprint|review_sprint|finish|approve|merge|take_change)$")
    workflow_id: str | None = Field(default=None, max_length=128)
    review_mode: str | None = Field(default=None, pattern="^(daily|exceptions)$")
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
    workflow_id: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_canonical(self) -> "AgentLogContent":
        if self.workflow_id is not None and (
            not self.workflow_id
            or self.workflow_id != self.workflow_id.strip()
            or any(character.isspace() for character in self.workflow_id)
        ):
            raise ValueError(
                "workflow_id must be a non-empty canonical identifier when set"
            )
        return self


class ExecutionReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: int = Field(ge=1, le=1)
    receipt_id: str = Field(min_length=1, max_length=64)
    execution_id: str = Field(min_length=1, max_length=128)
    milestone_id: str = Field(min_length=1, max_length=128)
    requested_actor_id: str = Field(min_length=1, max_length=128)
    stage: str = Field(min_length=1, max_length=64)
    candidate: dict[str, Any]
    runner: dict[str, Any]
    command: list[str] = Field(min_length=1, max_length=64)
    started_at: str = Field(min_length=1, max_length=64)
    finished_at: str = Field(min_length=1, max_length=64)
    timeout_seconds: int = Field(ge=1, le=86400)
    status: str = Field(pattern="^(passed|failed)$")
    exit_code: int | None = None
    output_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    output_bytes: int = Field(ge=0)
    ignored: list[str] = Field(default_factory=list, max_length=500)


class IncidentTransitionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to_status: str = Field(pattern="^(acknowledged|resolved|open)$")
    note: str = Field(default="", max_length=2000)
    expected_version: int | None = Field(default=None, ge=1)


class DiagnosisRequest(BaseModel):
    """The documented signals a diagnosis may read; nothing else."""

    model_config = ConfigDict(extra="forbid")
    exit_code: int | None = Field(default=None, ge=0, le=255)
    detail: str = Field(default="", max_length=4000)
    failed_tests: dict[str, list[str]] | None = None


class RepairAssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repair_producer: str = Field(min_length=1, max_length=64)
    verifier_producer: str = Field(min_length=1, max_length=64)


class RepairVerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verifier_producer: str = Field(min_length=1, max_length=64)
    evidence_receipt_id: str = Field(min_length=1, max_length=64)
    expected_version: int | None = Field(default=None, ge=1)


class RepairCandidateRequest(BaseModel):
    """The delivered repair's own candidate, recorded by the worker chain."""

    model_config = ConfigDict(extra="forbid")
    commit_sha: str = Field(pattern="^[0-9a-f]{40}$")
    tree_sha: str = Field(pattern="^[0-9a-f]{40}$")
    expected_version: int | None = Field(default=None, ge=1)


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


@router.post("/worker-heartbeat")
def worker_heartbeat(
    organization_id: str,
    authorization: str | None = Header(default=None),
    identities: WorkerIdentityStore = Depends(get_worker_identity_store),
) -> dict[str, Any]:
    """A factory worker reports liveness for its own authenticated instance.

    The heartbeat is bound to the worker token's own identity (org, service
    and instance come from the verified claims, never from the request body),
    so an instance can only ever refresh itself. Freshness is derived at read
    time in the queue projection.
    """
    claims = _worker_claims(_bearer(authorization))
    if claims is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Worker authentication failed",
        )
    if claims.get("org") != organization_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization access denied",
        )
    try:
        identities.require_active(
            organization_id=organization_id,
            service_id=str(claims.get("svc")),
            credential_version=claims.get("cv"),
            capability=FACTORY_RUN_CAPABILITY,
        )
        last_seen_at = identities.record_heartbeat(
            organization_id=organization_id,
            service_id=str(claims.get("svc")),
            instance_id=str(claims.get("inst")),
        )
    except WorkerIdentityError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Worker identity is no longer valid",
        ) from exc
    return {
        "organization_id": organization_id,
        "service_id": claims.get("svc"),
        "instance_id": claims.get("inst"),
        "last_seen_at": last_seen_at.isoformat(),
    }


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


@router.get("/milestones/{milestone_id}/run-timeline")
def get_run_timeline(
    organization_id: str,
    milestone_id: str,
    limit: int = Query(default=2000, ge=1, le=2000),
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """One bot attempt per row: what ran, when, with which result, on which
    branch (D1, GAP-34/40/41/42).

    A pure read-model over the recorded events — nothing is recomputed or
    interpreted here. An attempt without a closing decision is returned as
    an open attempt, so a crashed run is still visible.
    """
    events = store.list_events(organization_id, milestone_id, limit=limit)
    from execution.run_timeline import run_timeline

    return run_timeline(events, milestone_id)


@router.get("/milestones/{milestone_id}/command-feed")
def get_command_feed(
    organization_id: str,
    milestone_id: str,
    limit: int = Query(default=2000, ge=1, le=2000),
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """One row per executed command in this run (D1, GAP-35/37).

    A pure read-model over the recorded events: the coder agent, the
    workspace test command and the integrated milestone suite, each with
    start, finish, duration and exit. An event without its closing
    counterpart is reported as running, so a hung command stays visible.
    """
    from execution.command_feed import command_feed

    events = store.list_events(organization_id, milestone_id, limit=limit)
    return {"milestone_id": milestone_id, "commands": command_feed(events)}


# --------------------------------------------------------------------- #
# Immutable execution evidence
# --------------------------------------------------------------------- #
@router.post("/execution-receipts", status_code=status.HTTP_201_CREATED)
def append_execution_receipt(
    organization_id: str,
    request: ExecutionReceiptRequest,
    worker: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    try:
        return store.append_execution_receipt(
            organization_id,
            worker.name,
            request.model_dump(mode="json"),
        )
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.get("/milestones/{milestone_id}/execution-receipts")
def list_execution_receipts(
    organization_id: str,
    milestone_id: str,
    limit: int = Query(default=200, ge=1, le=500),
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    return {
        "receipts": store.list_execution_receipts(
            organization_id, milestone_id, limit=limit
        )
    }


# --------------------------------------------------------------------- #
# Incidents from failed execution receipts (#353)
# --------------------------------------------------------------------- #
@router.get("/milestones/{milestone_id}/incidents")
def list_incidents(
    organization_id: str,
    milestone_id: str,
    status_filter: str | None = Query(
        default=None, pattern="^(open|acknowledged|resolved)$"
    ),
    limit: int = Query(default=200, ge=1, le=500),
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """The tenant's incidents for one milestone, oldest first."""
    return {
        "incidents": store.list_incidents(
            organization_id, milestone_id=milestone_id, status=status_filter, limit=limit
        )
    }


@router.get("/incidents/{incident_id}")
def get_incident(
    organization_id: str,
    incident_id: str,
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """One incident with its immutable, versioned transition history."""
    try:
        return store.get_incident(organization_id, incident_id)
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.post("/incidents/{incident_id}/transitions")
def record_incident_transition(
    organization_id: str,
    incident_id: str,
    request: IncidentTransitionRequest,
    caller: Caller = Depends(_admin_user),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """The board moves an incident's lifecycle; every step is audited."""
    try:
        return store.record_incident_transition(
            organization_id,
            incident_id,
            request.to_status,
            caller.name,
            note=request.note,
            expected_version=request.expected_version,
        )
    except FactoryRunError as exc:
        raise _errors(exc) from exc


# --------------------------------------------------------------------- #
# Self-repair chain: diagnose, repair assignment, independent verification
# --------------------------------------------------------------------- #
@router.post("/incidents/{incident_id}/diagnoses")
def record_diagnosis(
    organization_id: str,
    incident_id: str,
    request: DiagnosisRequest,
    caller: Caller = Depends(_admin_user),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """Diagnose an incident from documented signals; idempotent, fail-closed."""
    try:
        return store.record_diagnosis(
            organization_id,
            incident_id,
            caller.name,
            exit_code=request.exit_code,
            detail=request.detail,
            failed_tests=request.failed_tests,
        )
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.get("/incidents/{incident_id}/diagnoses")
def list_diagnoses(
    organization_id: str,
    incident_id: str,
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """The incident's diagnoses, oldest first."""
    return {"diagnoses": store.list_diagnoses(organization_id, incident_id)}


@router.get("/diagnoses/{diagnosis_id}")
def get_diagnosis(
    organization_id: str,
    diagnosis_id: str,
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """One sealed diagnosis."""
    try:
        return store.get_diagnosis(organization_id, diagnosis_id)
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.post("/diagnoses/{diagnosis_id}/repair-assignments")
def create_repair_assignment(
    organization_id: str,
    diagnosis_id: str,
    request: RepairAssignmentRequest,
    caller: Caller = Depends(_admin_user),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """Create the controlled repair delivery; only classified code failures."""
    try:
        return store.create_repair_assignment(
            organization_id,
            diagnosis_id,
            caller.name,
            repair_producer=request.repair_producer,
            verifier_producer=request.verifier_producer,
        )
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.get("/milestones/{milestone_id}/repair-assignments")
def list_repair_assignments(
    organization_id: str,
    milestone_id: str,
    status_filter: str | None = Query(
        default=None, pattern="^(open|verified|rejected|escalated)$"
    ),
    limit: int = Query(default=200, ge=1, le=500),
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """The tenant's repair assignments for one milestone, oldest first."""
    return {
        "repair_assignments": store.list_repair_assignments(
            organization_id, milestone_id=milestone_id, status=status_filter, limit=limit
        )
    }


@router.get("/repair-assignments/{assignment_id}")
def get_repair_assignment(
    organization_id: str,
    assignment_id: str,
    _: Caller = Depends(_reader),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """One controlled repair assignment with its verification state."""
    try:
        return store.get_repair_assignment(organization_id, assignment_id)
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.post("/repair-assignments/{assignment_id}/candidate")
def record_repair_candidate(
    organization_id: str,
    assignment_id: str,
    request: RepairCandidateRequest,
    worker: Caller = Depends(_writer),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """The worker chain records the delivered repair's own candidate.

    One-shot and immutable; verification is refused until this is set
    and refuses a receipt bound to any other candidate.
    """
    try:
        return store.record_repair_candidate(
            organization_id,
            assignment_id,
            worker.name,
            repair_candidate_commit_sha=request.commit_sha,
            repair_candidate_tree_sha=request.tree_sha,
            expected_version=request.expected_version,
        )
    except FactoryRunError as exc:
        raise _errors(exc) from exc


@router.post("/repair-assignments/{assignment_id}/verification")
def verify_repair_assignment(
    organization_id: str,
    assignment_id: str,
    request: RepairVerificationRequest,
    caller: Caller = Depends(_admin_user),
    store: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """Record the independent after-verification with recorded evidence."""
    try:
        return store.verify_repair_assignment(
            organization_id,
            assignment_id,
            caller.name,
            verifier_producer=request.verifier_producer,
            evidence_receipt_id=request.evidence_receipt_id,
            expected_version=request.expected_version,
        )
    except FactoryRunError as exc:
        raise _errors(exc) from exc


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
        return {
            "reference": store.put_agent_log(
                organization_id, digest, body.content, workflow_id=body.workflow_id
            )
        }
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
    from execution.factory_follow import PipelineNotFound, pipeline_snapshot

    try:
        return pipeline_snapshot(dor, organization_id, workflow_id)
    except PipelineNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pipeline not found") from exc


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
    settings = RuntimeSettingsStore(dor.database)
    row = settings.get(organization_id, SETTING_KEY)
    worker = settings.get(organization_id, "factory.worker")
    credentials = BotProviderCredentialStore(dor.database)
    from services.forgejo import SETTING_KEY as FORGEJO_KEY

    forgejo = settings.get(organization_id, FORGEJO_KEY)
    forgejo_value = (forgejo or {}).get("value") or {}
    redmine = settings.get(organization_id, "integration.redmine")
    return {
        "encryption_ready": _encryption_ready(),
        "applied": (row or {}).get("value"),
        "worker": (worker or {}).get("value"),
        "forgejo": {
            "configured": bool(
                forgejo
                and forgejo.get("has_secret")
                and forgejo_value.get("url")
                and forgejo_value.get("owner")
            ),
            "url": forgejo_value.get("url"),
            "owner": forgejo_value.get("owner"),
        },
        "redmine": {
            "configured": bool(
                redmine
                and redmine.get("has_secret")
                and ((redmine.get("value") or {}).get("url"))
            ),
        },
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


@router.get("/forgejo/pr-status")
def get_forgejo_pr_status(
    organization_id: str,
    repo: str = Query(min_length=1, max_length=200),
    number: int = Query(ge=1),
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Read one Forgejo pull request back into the board (D1, GAP-14/42).

    The stored Forgejo integration supplies URL, owner and the encrypted
    token; the token never appears in the response, only in request
    headers to Forgejo. This endpoint reads — it never merges.
    """
    from services.forgejo_pr_status import (
        ForgejoStatusError,
        fetch_pull_request_status_from_settings,
    )

    try:
        pr = fetch_pull_request_status_from_settings(
            dor.database, organization_id, repo, number
        )
    except ForgejoStatusError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return {
        "number": pr.number,
        "state": pr.state,
        "merged": pr.merged,
        "title": pr.title,
        "head_sha": pr.head_sha,
        "url": pr.url,
        "checks": [
            {"context": c.context, "state": c.state, "target_url": c.target_url}
            for c in pr.checks
        ],
        "all_checks_passed": pr.all_checks_passed(),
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


# --------------------------------------------------------------------- #
# Factories and projects (decision 48)
# --------------------------------------------------------------------- #


class CustomFactoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    catalog_yaml: str = Field(min_length=1, max_length=200_000)


class AssignFactoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    factory_id: str = Field(min_length=1, max_length=64)


def _known_factories(dor: DORRuntime, organization_id: str) -> list[dict[str, Any]]:
    from execution.factories import factories
    from execution.factory_setup import SETTING_KEY
    from services.runtime_settings import RuntimeSettingsStore

    settings = RuntimeSettingsStore(dor.database)
    return factories(
        settings,
        organization_id,
        software_applied=settings.get(organization_id, SETTING_KEY) is not None,
    )


@router.get("/factories")
def list_factories(
    organization_id: str,
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """The templates, the organization's factories and a starting catalog."""
    from execution.factories import CUSTOM_SKELETON, TEMPLATES

    return {
        "templates": [{"template": k, **v} for k, v in TEMPLATES.items()],
        "factories": _known_factories(dor, organization_id),
        "custom_skeleton": CUSTOM_SKELETON,
    }


@router.put("/factories/{factory_id}")
def save_factory(
    organization_id: str,
    factory_id: str,
    request: CustomFactoryRequest,
    board: Caller = Depends(_admin_user),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Create or change an organization's own factory; its catalog must hold."""
    from execution.factories import FactoryError, save_custom
    from services.runtime_settings import RuntimeSettingsStore

    try:
        saved = save_custom(
            RuntimeSettingsStore(dor.database),
            organization_id,
            factory_id=factory_id,
            name=request.name,
            catalog_yaml=request.catalog_yaml,
            actor=board.name,
        )
    except FactoryError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "factory_invalid", "message": str(exc)},
        ) from exc
    return {"factory_id": factory_id.strip().lower(), **saved}


def _projects(dor: DORRuntime, organization_id: str) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from infrastructure.persistence.models import ProjectModel

    with dor.database.session(organization_id) as session:
        rows = session.execute(
            select(ProjectModel.id, ProjectModel.name, ProjectModel.status)
            .where(ProjectModel.organization_id == organization_id)
            .order_by(ProjectModel.name, ProjectModel.id)
        ).all()
    return [{"project_id": r[0], "name": r[1], "status": r[2]} for r in rows]


@router.get("/projects")
def list_factory_projects(
    organization_id: str,
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
) -> list[dict[str, Any]]:
    """DOR's projects with their factory, milestone prefix and repository name."""
    from execution.factories import project_factories, project_keys
    from services.runtime_settings import RuntimeSettingsStore

    store = RuntimeSettingsStore(dor.database)
    links = project_factories(store, organization_id)
    keys = project_keys(store, organization_id)
    return [
        {
            **project,
            "factory_id": links.get(project["project_id"]),
            # Fixed when the factory is first chosen; names milestones and repositories.
            "key": keys.get(project["project_id"]),
        }
        for project in _projects(dor, organization_id)
    ]


@router.put("/projects/{project_id}/factory")
def assign_project_factory(
    organization_id: str,
    project_id: str,
    request: AssignFactoryRequest,
    board: Caller = Depends(_admin_user),
    dor: DORRuntime = Depends(get_dor),
) -> dict[str, Any]:
    """Choose the factory a DOR project is produced in."""
    from execution.factories import FactoryError, assign
    from services.runtime_settings import RuntimeSettingsStore

    project = next(
        (p for p in _projects(dor, organization_id) if p["project_id"] == project_id), None
    )
    if project is None:
        raise HTTPException(status_code=404, detail={"error": "project_not_found"})
    try:
        link = assign(
            RuntimeSettingsStore(dor.database),
            organization_id,
            project_id,
            request.factory_id,
            known={f["factory_id"] for f in _known_factories(dor, organization_id)},
            actor=board.name,
            name=project["name"],
        )
    except FactoryError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "factory_unknown", "message": str(exc)},
        ) from exc
    return {"project_id": project_id, **link}


# --------------------------------------------------------------------- #
# Requirement versions of a project (decision 49)
# --------------------------------------------------------------------- #


class RequirementDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec_yaml: str = Field(min_length=1, max_length=500_000)


class RequirementDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str = Field(pattern="^(approved|rejected)$")
    note: str = Field(default="", max_length=4000)


def _member_user(caller: Caller = Depends(_reader)) -> Caller:
    """A person in the organization; the worker does not write requirements."""
    if caller.kind != "user":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "requirements are written by people")
    return caller


def _parse_spec(text: str) -> dict[str, Any]:
    import yaml

    try:
        spec = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"error": "invalid_yaml", "message": f"Kravspec'en er ikke gyldig YAML: {exc}"},
        ) from exc
    if not isinstance(spec, dict):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"error": "invalid_yaml", "message": "Kravspec'en skal være et dokument med felter"},
        )
    return spec


def _project_or_404(dor: DORRuntime, organization_id: str, project_id: str) -> None:
    if project_id not in {p["project_id"] for p in _projects(dor, organization_id)}:
        raise HTTPException(status_code=404, detail={"error": "project_not_found"})


def _version_errors(call):
    from domain.requirement_versions import RequirementVersionError
    from domain.requirements_readiness import RequirementsNotReady

    try:
        return call()
    except RequirementsNotReady as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"error": "requirements_not_ready", "message": str(exc), "readiness": exc.result},
        ) from exc
    except RequirementVersionError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, {"error": "requirement_version", "message": str(exc)}
        ) from exc


@router.get("/projects/{project_id}/requirements")
def list_requirement_versions(
    organization_id: str,
    project_id: str,
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
    versions: Any = Depends(get_requirement_version_store),
) -> dict[str, Any]:
    """The project's versions, newest first, and which one is the baseline."""
    _project_or_404(dor, organization_id, project_id)
    listed = versions.list(organization_id, project_id)
    baseline = next((v["version"] for v in listed if v["status"] == "approved"), None)
    return {"project_id": project_id, "baseline": baseline, "versions": listed}


@router.get("/projects/{project_id}/requirements/{version}")
def get_requirement_version(
    organization_id: str,
    project_id: str,
    version: int,
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
    versions: Any = Depends(get_requirement_version_store),
) -> dict[str, Any]:
    _project_or_404(dor, organization_id, project_id)
    return _version_errors(lambda: versions.get(organization_id, project_id, version))


@router.post("/projects/{project_id}/requirements", status_code=201)
def create_requirement_draft(
    organization_id: str,
    project_id: str,
    request: RequirementDraftRequest,
    person: Caller = Depends(_member_user),
    dor: DORRuntime = Depends(get_dor),
    versions: Any = Depends(get_requirement_version_store),
) -> dict[str, Any]:
    """A new draft, based on the baseline; only one version is open at a time."""
    _project_or_404(dor, organization_id, project_id)
    spec = _parse_spec(request.spec_yaml)
    return _version_errors(
        lambda: versions.create(organization_id, project_id, spec, actor=person.name)
    )


@router.put("/projects/{project_id}/requirements/{version}")
def edit_requirement_draft(
    organization_id: str,
    project_id: str,
    version: int,
    request: RequirementDraftRequest,
    person: Caller = Depends(_member_user),
    dor: DORRuntime = Depends(get_dor),
    versions: Any = Depends(get_requirement_version_store),
) -> dict[str, Any]:
    _project_or_404(dor, organization_id, project_id)
    spec = _parse_spec(request.spec_yaml)
    return _version_errors(
        lambda: versions.edit(organization_id, project_id, version, spec, actor=person.name)
    )


@router.post("/projects/{project_id}/requirements/{version}/submit")
def submit_requirement_version(
    organization_id: str,
    project_id: str,
    version: int,
    person: Caller = Depends(_member_user),
    dor: DORRuntime = Depends(get_dor),
    versions: Any = Depends(get_requirement_version_store),
) -> dict[str, Any]:
    """Ask the board to decide; the spec is frozen from now on."""
    _project_or_404(dor, organization_id, project_id)
    return _version_errors(
        lambda: versions.submit(organization_id, project_id, version, actor=person.name)
    )


@router.post("/projects/{project_id}/requirements/{version}/reopen")
def reopen_requirement_version(
    organization_id: str,
    project_id: str,
    version: int,
    person: Caller = Depends(_member_user),
    dor: DORRuntime = Depends(get_dor),
    versions: Any = Depends(get_requirement_version_store),
) -> dict[str, Any]:
    """Take a submitted version back to a draft, before the board decides."""
    _project_or_404(dor, organization_id, project_id)
    return _version_errors(
        lambda: versions.reopen(organization_id, project_id, version, actor=person.name)
    )


@router.post("/projects/{project_id}/requirements/{version}/decide")
def decide_requirement_version(
    organization_id: str,
    project_id: str,
    version: int,
    request: RequirementDecisionRequest,
    board: Caller = Depends(_admin_user),
    dor: DORRuntime = Depends(get_dor),
    versions: Any = Depends(get_requirement_version_store),
) -> dict[str, Any]:
    """The board approves (only a ready version) or rejects; approved becomes the baseline."""
    _project_or_404(dor, organization_id, project_id)
    return _version_errors(
        lambda: versions.decide(
            organization_id, project_id, version, request.decision, board=board.name, note=request.note
        )
    )


# --------------------------------------------------------------------- #
# Change requests (decisions 44, 49)
# --------------------------------------------------------------------- #


class ChangeRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=20_000)


class ChangeRequestDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str = Field(pattern="^(take_in|rejected)$")
    note: str = Field(default="", max_length=4000)


@router.get("/projects/{project_id}/change-requests")
def list_change_requests(
    organization_id: str,
    project_id: str,
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
    requests: Any = Depends(get_change_request_store),
) -> list[dict[str, Any]]:
    _project_or_404(dor, organization_id, project_id)
    return requests.list(organization_id, project_id)


@router.post("/projects/{project_id}/change-requests", status_code=201)
def create_change_request(
    organization_id: str,
    project_id: str,
    request: ChangeRequestCreate,
    person: Caller = Depends(_member_user),
    dor: DORRuntime = Depends(get_dor),
    requests: Any = Depends(get_change_request_store),
) -> dict[str, Any]:
    """Anyone in the organization may ask for a change; the board decides."""
    _project_or_404(dor, organization_id, project_id)
    return _version_errors(
        lambda: requests.create(
            organization_id,
            project_id,
            title=request.title,
            description=request.description,
            actor=person.name,
        )
    )


@router.post("/projects/{project_id}/change-requests/{request_id}/decide")
def decide_change_request(
    organization_id: str,
    project_id: str,
    request_id: str,
    request: ChangeRequestDecision,
    board: Caller = Depends(_admin_user),
    dor: DORRuntime = Depends(get_dor),
    requests: Any = Depends(get_change_request_store),
) -> dict[str, Any]:
    """Take the request into the project's draft version, or reject it with a reason."""
    _project_or_404(dor, organization_id, project_id)
    if request_id not in {r["request_id"] for r in requests.list(organization_id, project_id)}:
        raise HTTPException(status_code=404, detail={"error": "change_request_not_found"})
    if request.decision == "take_in":
        return _version_errors(lambda: requests.take_in(organization_id, request_id, board=board.name))
    return _version_errors(
        lambda: requests.reject(organization_id, request_id, board=board.name, note=request.note)
    )


@router.get("/projects/{project_id}/requirements/{version}/impact")
def requirement_version_impact(
    organization_id: str,
    project_id: str,
    version: int,
    _: Caller = Depends(_reader),
    dor: DORRuntime = Depends(get_dor),
    versions: Any = Depends(get_requirement_version_store),
    runs: FactoryRunStore = Depends(get_factory_run_store),
) -> dict[str, Any]:
    """What a version changes downstream of the baseline it is based on (decision 49)."""
    from domain.requirement_impact import impact
    from execution.factory_follow import organization_pipelines

    _project_or_404(dor, organization_id, project_id)
    current = _version_errors(lambda: versions.get(organization_id, project_id, version))
    if not current.get("based_on"):
        return {"version": version, "based_on": None, "summary": ["Første version; der er intet at ændre."]}
    base = versions.get(organization_id, project_id, current["based_on"])
    own = sorted(
        (
            p
            for p in organization_pipelines(dor, organization_id)
            if p["context"].get("project_id") == project_id and p["context"].get("contracts")
        ),
        key=lambda p: p["updated_at"],
    )
    context = own[-1]["context"] if own else {}
    proposal = ((context.get("contracts") or {}).get("council") or {}).get("proposal")
    plan = context.get("work_plan")
    milestone = None
    if plan and plan.get("milestone_id"):
        try:
            milestone = runs.get_milestone(organization_id, str(plan["milestone_id"]))
        except FactoryRunNotFound:
            milestone = None
    return {
        "version": version,
        "based_on": current["based_on"],
        **impact(base["spec"], current["spec"], contracts=proposal, plan=plan, milestone=milestone),
    }
