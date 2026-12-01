# api/endpoints/pipeline.py

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from api.auth import User, get_current_active_user
from api.dependencies import get_dor
from api.schemas.pipeline import (
    PipelineListResponse,
    PipelineStatusResponse,
    RequirementsResponse,
    StartPipelineRequest,
    UpdateRequirementsRequest,
)
from domain.principal import Principal
from runtime.context import ContextError
from runtime.core import DORRuntime, NotFoundError
from runtime.pipeline_orchestrator import PipelineOrchestrator
from runtime.pipeline_registry import get_pipeline_registry

import yaml

router = APIRouter(prefix="/pipeline", tags=["pipeline"])


def _pipeline_context(runtime: DORRuntime, current_user: User, organization_id: str):
    principal = Principal(
        id=current_user.username,
        type="user",
        metadata={"username": current_user.username},
    )
    try:
        return runtime.establish_context(
            principal=principal,
            organization_id=organization_id,
            actor_id=current_user.username,
        )
    except (ContextError, NotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Organization access denied",
        ) from exc


def _create_pipeline_orchestrator(
    runtime: DORRuntime, organization_id: str
) -> PipelineOrchestrator:
    return get_pipeline_registry(runtime, organization_id=organization_id).orchestrator


def _workflow_for_organization(
    orchestrator: PipelineOrchestrator,
    workflow_id: str,
    organization_id: str,
):
    workflow = orchestrator._get_workflow(workflow_id)
    if workflow is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pipeline not found",
        )
    metadata = dict(workflow.metadata or {})
    context = dict(workflow.context or {})
    workflow_organization_id = (
        metadata.get("organization_id")
        or context.get("organization_id")
        or getattr(workflow, "organization_id", None)
    )
    if workflow_organization_id != organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pipeline not found",
        )
    return workflow


def _previous_pipeline_change(
    orchestrator: PipelineOrchestrator,
    organization_id: str,
    project_id: str,
    requirements: Any,
) -> dict[str, Any] | None:
    """The change from the project's newest pipeline with approved contracts, if any.

    Decision 49: a new pipeline on a project that already has contracts is a
    change pipeline; its councils revise the previous artefacts.
    """
    from execution.change_mode import build_change

    previous = sorted(
        (
            wf
            for wf in orchestrator._workflows.values()
            if (wf.context or {}).get("project_id") == project_id
            and ((wf.metadata or {}).get("organization_id") or (wf.context or {}).get("organization_id"))
            == organization_id
            and ((wf.context or {}).get("contracts") or {}).get("council")
        ),
        key=lambda wf: wf.updated_at,
    )
    if not previous:
        return None
    return build_change(previous[-1].context, requirements, from_workflow=previous[-1].id)


def _require_software_project(
    runtime: DORRuntime, organization_id: str, project_id: str
) -> str:
    """The project's key, if it exists here and is produced in the software factory."""
    from execution.factories import SOFTWARE, project_factories, project_keys
    from infrastructure.persistence.models import ProjectModel
    from services.runtime_settings import RuntimeSettingsStore

    with runtime.database.session(organization_id) as session:
        project = session.get(ProjectModel, project_id)
    if project is None or project.organization_id != organization_id:
        raise HTTPException(status_code=404, detail="Project not found")
    settings = RuntimeSettingsStore(runtime.database)
    factory = project_factories(settings, organization_id).get(project_id)
    if factory != SOFTWARE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Projektet er ikke knyttet til softwarefabrikken; vælg fabrik under "
                "Fabrik → Fabrikker"
                if factory is None
                else f"Fabrikken {factory!r} kan ikke køre endnu"
            ),
        )
    return project_keys(settings, organization_id)[project_id]


@router.post("/start", response_model=PipelineStatusResponse)
def start_pipeline(
    request: StartPipelineRequest,
    runtime: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
    organization_id: str = Query(...),
) -> PipelineStatusResponse:
    """Start a new software factory pipeline from requirements YAML."""
    _pipeline_context(runtime, current_user, organization_id)
    project_key = (
        _require_software_project(runtime, organization_id, request.project_id)
        if request.project_id
        else None
    )
    baseline = None
    requirements_yaml = request.requirements_yaml
    if request.project_id:
        # Decision 49: a project's pipeline builds on its approved baseline.
        import yaml

        from api.dependencies import get_requirement_version_store

        baseline = get_requirement_version_store().baseline(
            organization_id, request.project_id
        )
        if baseline is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Projektet har ingen godkendt kravbaseline; godkend en kravversion "
                    "under Fabrik → Krav"
                ),
            )
        requirements_yaml = yaml.safe_dump(
            baseline["spec"], allow_unicode=True, sort_keys=False
        )
    elif not (requirements_yaml or "").strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="requirements_yaml mangler",
        )
    try:
        orchestrator = _create_pipeline_orchestrator(runtime, organization_id)
        change = (
            _previous_pipeline_change(orchestrator, organization_id, request.project_id, baseline["spec"])
            if baseline is not None
            else None
        )
        workflow_id = orchestrator.start_pipeline(
            requirements_yaml=requirements_yaml,
            organization_id=organization_id,
            created_by=current_user.username,
            project_id=request.project_id,
            project_key=project_key,
            baseline=baseline,
            change=change,
        )
        orchestrator.advance_pipeline(workflow_id)
        pipeline_status = orchestrator.get_pipeline_status(workflow_id)
        return PipelineStatusResponse(**pipeline_status)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to start pipeline",
        ) from exc


@router.get("/{workflow_id}", response_model=PipelineStatusResponse)
def get_pipeline_status(
    workflow_id: str,
    runtime: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
    organization_id: str = Query(...),
) -> PipelineStatusResponse:
    """Get the status of a pipeline in the authenticated organization."""
    _pipeline_context(runtime, current_user, organization_id)
    orchestrator = _create_pipeline_orchestrator(runtime, organization_id)
    _workflow_for_organization(orchestrator, workflow_id, organization_id)
    try:
        return PipelineStatusResponse(**orchestrator.get_pipeline_status(workflow_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Pipeline not found"
        ) from exc


@router.get("/{workflow_id}/requirements", response_model=RequirementsResponse)
def get_pipeline_requirements(
    workflow_id: str,
    runtime: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
    organization_id: str = Query(...),
) -> RequirementsResponse:
    """Get the requirements spec bound to a pipeline."""
    _pipeline_context(runtime, current_user, organization_id)
    orchestrator = _create_pipeline_orchestrator(runtime, organization_id)
    _workflow_for_organization(orchestrator, workflow_id, organization_id)
    try:
        spec = orchestrator.get_requirements(workflow_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Pipeline not found"
        ) from exc
    return RequirementsResponse(
        workflow_id=workflow_id,
        requirements_yaml=yaml.safe_dump(spec, allow_unicode=True, sort_keys=False),
    )


@router.put("/{workflow_id}/requirements", response_model=RequirementsResponse)
def update_pipeline_requirements(
    workflow_id: str,
    request: UpdateRequirementsRequest,
    runtime: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
    organization_id: str = Query(...),
) -> RequirementsResponse:
    """Replace the requirements spec of a pipeline in REQUIREMENTS_DRAFT."""
    _pipeline_context(runtime, current_user, organization_id)
    orchestrator = _create_pipeline_orchestrator(runtime, organization_id)
    _workflow_for_organization(orchestrator, workflow_id, organization_id)
    try:
        spec = orchestrator.update_requirements(
            workflow_id, request.requirements_yaml
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return RequirementsResponse(
        workflow_id=workflow_id,
        requirements_yaml=yaml.safe_dump(spec, allow_unicode=True, sort_keys=False),
    )


@router.post("/{workflow_id}/advance")
def advance_pipeline(
    workflow_id: str,
    runtime: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
    organization_id: str = Query(...),
) -> dict:
    """Advance a pipeline only inside the authenticated organization boundary."""
    _pipeline_context(runtime, current_user, organization_id)
    orchestrator = _create_pipeline_orchestrator(runtime, organization_id)
    _workflow_for_organization(orchestrator, workflow_id, organization_id)
    try:
        orchestrator.advance_pipeline(workflow_id)
        return {"status": "ok", "message": "Pipeline advanced"}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.get("/", response_model=PipelineListResponse)
def list_pipelines(
    runtime: DORRuntime = Depends(get_dor),
    current_user: User = Depends(get_current_active_user),
    organization_id: str = Query(...),
    state: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> PipelineListResponse:
    """List all canonical workflows for the authenticated organization."""
    context = _pipeline_context(runtime, current_user, organization_id)
    workflows = [
        workflow
        for workflow in runtime.list_workflows(context)
        if state is None or workflow.current_state.value == state
    ]
    total = len(workflows)
    workflows = workflows[offset : offset + limit]

    return PipelineListResponse(
        items=[
            {
                "workflow_id": workflow.id,
                "name": workflow.name,
                "current_state": workflow.current_state.value,
                "project_name": (workflow.context or {}).get("project_name"),
                "created_at": workflow.created_at.isoformat(),
                "updated_at": workflow.updated_at.isoformat(),
            }
            for workflow in workflows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )
