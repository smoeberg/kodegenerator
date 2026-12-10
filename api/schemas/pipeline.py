# api/schemas/pipeline.py

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class StartPipelineRequest(BaseModel):
    # Without a project, the spec itself; on a project, its approved baseline is used.
    requirements_yaml: str | None = None
    project_name: str | None = None
    # The DOR project the pipeline produces (decision 48); its factory must run.
    project_id: str | None = None


class TaskStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    task_type: str
    status: str
    # DoD-gate result recorded at task completion; None until the task is
    # judged against its stamped checklist (honestly unknown, never green).
    dod: dict[str, Any] | None = None

class PipelineStatusResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    workflow_id: str
    current_state: str
    project_name: str | None
    created_at: str
    updated_at: str
    tasks: list[TaskStatusResponse]
    error: str | None
    context: dict[str, Any]
    # Job records (completion plan, step 1); see
    # docs/PIPELINE_PROVENANCE_AND_JOB_RECORDS.md.
    jobs: list[dict[str, Any]] = Field(default_factory=list)

class PipelineListItem(BaseModel):
    workflow_id: str
    name: str
    current_state: str
    project_name: str | None
    created_at: str
    updated_at: str

class PipelineListResponse(BaseModel):
    items: list[PipelineListItem]
    total: int
    limit: int
    offset: int


class RequirementsResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    workflow_id: str
    requirements_yaml: str


class UpdateRequirementsRequest(BaseModel):
    requirements_yaml: str
