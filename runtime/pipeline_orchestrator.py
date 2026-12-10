# runtime/pipeline_orchestrator.py
"""Pipeline orchestrator for the DOR software factory.

Drives a workflow through the pipeline states by creating tasks for each
state, dispatching them through the canonical ``TaskExecutionService`` when
available, and advancing the workflow whenever gates/tasks complete.

Design note (2026-08): the canonical ``DORRuntime`` (runtime/core.py) exposes
``create_workflow(context, name, description)`` and
``transition_workflow(context, workflow_id, new_state, evidence)`` but no
task registry. The orchestrator therefore owns a small in-memory task
registry and adapts to whatever runtime it is handed:
  * if ``runtime.transition_workflow(context, workflow_id, new_state, evidence)``
    exists, it is used for state changes;
  * otherwise the workflow's ``current_state`` is advanced directly.
"""

import logging
import os
import yaml
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional, Protocol

from domain.agent_job import (
    DOR_PIPELINE_EXECUTOR,
    AgentIdentity,
    AgentJobRecord,
    AgentJobStatus,
    job_id_for,
)
from domain.pipeline_states import PipelineState
from domain.pipeline_task_mapping import (
    PipelineTaskMapping,
    dod_checklist,
    evaluate_dod,
)
from domain.task_budget import (
    budget_exhausted,
    resolve_task_budget,
    sum_task_usage,
)
from domain.role_process import (
    RoleAssignment,
    RoleCatalog,
    default_catalog,
    validate_assignment,
)
from domain.requirements_provenance import (
    RequirementsRef,
    requirements_fingerprint,
)
from domain.task import Task, TaskStatus
from domain.workflow import Workflow
from runtime.core import DORRuntime
from domain.requirements_readiness import RequirementsNotReady
from domain.requirements_readiness import assess as assess_requirements
from runtime.pipeline_state_store import PipelineStateStore
from services.pipeline_adapter import PipelineAdapter
from services.swarm_task_queue import QueuedTask

logger = logging.getLogger(__name__)

_TERMINAL = frozenset(
    {
        PipelineState.RELEASED,
        PipelineState.FAILED,
        PipelineState.CANCELLED,
    }
)
_SUPPORTED_GATE_DECISIONS = frozenset({"approved", "rejected"})
_REWORK_GATE_TASK_STATES = {
    "gate_architecture_approval": PipelineState.ARCHITECTURE_GENERATING,
    "gate_contracts_approval": PipelineState.CONTRACTS_GENERATING,
}
_ACTIVE_REWORK_TASK_STATUSES = frozenset(
    {
        TaskStatus.PENDING,
        TaskStatus.READY,
        TaskStatus.CLAIMED,
        TaskStatus.RUNNING,
        TaskStatus.RETRYING,
    }
)


class PipelineSnapshotStore(Protocol):
    """Persistence boundary shared by file and database state stores."""

    def save(self, snapshot: dict[str, Any]) -> None: ...
    def load(self) -> dict[str, Any] | None: ...



REQUIREMENTS_GATE = "gate_requirements_approval"


class RequirementsNotApproved(ValueError):
    """Work was about to start on requirements the board has not approved."""

class PipelineOrchestrator:
    """Orchestrates the software factory pipeline."""

    def __init__(
        self,
        runtime: DORRuntime,
        adapter: Optional[PipelineAdapter] = None,
        *,
        task_queue: Any = None,
        state_store: Optional[PipelineSnapshotStore] = None,
        role_catalog: RoleCatalog | None = None,
    ):
        self._runtime = runtime
        self._adapter = adapter or PipelineAdapter()
        # In-memory workflow/task registry (independent of DORRuntime).
        self._workflows: Dict[str, Workflow] = {}
        self._tasks: Dict[str, Task] = {}
        self._jobs: dict[str, AgentJobRecord] = {}
        # Foundation principle (plan decision 39): roles come from the
        # versioned role-process catalog, never from code.
        self._role_catalog: RoleCatalog = role_catalog or default_catalog()
        self._task_queue = task_queue
        self._state_store = state_store or self._configured_state_store()
        self._restore()
        if self._task_queue is not None:
            self.bind_task_queue(self._task_queue)

    @staticmethod
    def _configured_state_store() -> PipelineSnapshotStore | None:
        database_url = os.getenv("DOR_PIPELINE_DATABASE_URL")
        if database_url:
            organization_id = os.getenv("DOR_PIPELINE_STATE_ORGANIZATION_ID")
            if not organization_id:
                raise ValueError(
                    "DOR_PIPELINE_STATE_ORGANIZATION_ID is required with "
                    "DOR_PIPELINE_DATABASE_URL"
                )
            from infrastructure.persistence.pipeline_state_store import (
                SQLAlchemyPipelineStateStore,
            )
            from infrastructure.runtime.db import build_session_factory

            return SQLAlchemyPipelineStateStore(
                build_session_factory(database_url),
                organization_id=organization_id,
                store_id=os.getenv("DOR_PIPELINE_STATE_STORE_ID", "pipeline-default"),
            )
        state_path = os.getenv("DOR_PIPELINE_STATE_PATH")
        return PipelineStateStore(state_path) if state_path else None

    def bind_task_queue(self, task_queue: Any) -> None:
        """Bind a claim-capable queue and republish unfinished durable tasks."""
        self._task_queue = task_queue
        for task in self._tasks.values():
            if task.status == TaskStatus.PENDING:
                self._publish_task(task)

    # ------------------------------------------------------------------ #
    # Registry helpers
    # ------------------------------------------------------------------ #
    def _get_workflow(self, workflow_id: str) -> Optional[Workflow]:
        wf = self._workflows.get(workflow_id)
        if wf is not None:
            return wf
        # Fall back to the runtime (core signature: get_workflow(context, id))
        getter = getattr(self._runtime, "get_workflow", None)
        if getter is None:
            return None
        try:
            return getter(None, workflow_id)  # context may be unknown here
        except (TypeError, AttributeError):
            # AttributeError: the runtime requires an organization context, so
            # the unknown-context fallback must fail closed (return None) and
            # let callers surface "not found" instead of a server error.
            try:
                return getter(workflow_id)
            except Exception:
                return None

    def _transition(
        self,
        workflow: Workflow,
        new_state: PipelineState,
        evidence: Optional[dict] = None,
    ) -> None:
        """Advance a workflow state via canonical runtime transition.

        Fail-closed: If runtime is attached and transition fails, raise the exception
        instead of quietly mutating in-memory state.
        """
        transition = getattr(self._runtime, "transition_workflow", None)
        if transition is not None:
            # Only invoke the canonical runtime when the workflow is actually
            # persisted there (it then has an OrganizationContext + DB row).
            # Pipelines created via the adapter stay in-memory until they are
            # created in the runtime, so they advance locally.  Genuine
            # runtime rejections are still fail-closed (raised below).
            persisted = False
            try:
                persisted = (
                    self._runtime.get_workflow(
                        getattr(self._runtime, "_admin_context", None), workflow.id
                    )
                    is not None
                )
            except Exception:
                persisted = False
            if persisted:
                try:
                    transition(None, workflow.id, new_state, evidence)
                    workflow.current_state = new_state
                    return
                except (TypeError, AttributeError):
                    # Signature mismatch: runtime wants (workflow_id, ...)
                    # without context, or rejects None context.
                    try:
                        transition(workflow.id, new_state, evidence)
                        workflow.current_state = new_state
                        return
                    except (TypeError, AttributeError):
                        pass
                except Exception as exc:
                    # Fail-closed: real runtime failure propagates.
                    raise RuntimeError(
                        f"Workflow {workflow.id} transition to {new_state.value} "
                        f"rejected by runtime: {exc}"
                    ) from exc
        elif self._runtime is not None and hasattr(self._runtime, "workflow_engine"):
            engine = getattr(self._runtime, "workflow_engine", None)
            if engine is not None and hasattr(engine, "transition_workflow"):
                engine.transition_workflow(workflow.id, new_state, evidence)
                workflow.current_state = new_state
                return

        workflow.current_state = new_state

    # ------------------------------------------------------------------ #
    # Public API (synchronous, pipeline-level)
    # ------------------------------------------------------------------ #
    def start_pipeline(
        self,
        requirements_yaml: str,
        organization_id: str,
        created_by: str,
        project_id: str | None = None,
        project_key: str | None = None,
        baseline: Mapping[str, Any] | None = None,
        change: Mapping[str, Any] | None = None,
    ) -> str:
        """Create and start a pipeline from a requirements YAML document.

        ``project_id`` binds the pipeline to a DOR project; its milestones are
        named after the project's key, so projects never share one (decision 48).
        """
        workflow = self._adapter.create_pipeline_from_yaml(
            yaml_content=requirements_yaml,
            organization_id=organization_id,
            created_by=created_by,
        )
        if project_id:
            workflow.context["project_id"] = project_id
            workflow.context["project_key"] = project_key or project_id
        if change:
            # A change pipeline (decision 49): the councils revise the previous artefacts.
            workflow.context["change"] = dict(change)
        self._workflows[workflow.id] = workflow
        self._bind_requirements(workflow, workflow.context["requirements"])
        readiness = self._assess_requirements(workflow)
        if baseline is not None:
            self._record_baseline_approval(workflow, baseline, readiness)
        # Validate requirements => REQUIREMENTS_VALIDATED
        self._transition(
            workflow,
            PipelineState.REQUIREMENTS_VALIDATED,
            {"requirements_complete": True},
        )
        self._persist()
        logger.info(
            "Pipeline %s started (state=%s)", workflow.id, workflow.current_state
        )
        return workflow.id

    def get_requirements(self, workflow_id: str) -> Dict[str, Any]:
        """Return the requirements spec currently bound to a pipeline."""
        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        requirements = (workflow.context or {}).get("requirements")
        if not isinstance(requirements, Mapping):
            raise ValueError("Pipeline has no requirements")
        return dict(requirements)

    def update_requirements(self, workflow_id: str, requirements_yaml: str) -> Dict[str, Any]:
        """Replace the requirements spec of a pipeline in REQUIREMENTS_DRAFT.

        Validates the exact same way as pipeline start and persists the
        snapshot. Fail-closed: the pipeline is untouched if parsing or
        validation fails.
        """
        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        state_value = getattr(workflow.current_state, "value", workflow.current_state)
        if state_value not in (
            PipelineState.REQUIREMENTS_DRAFT.value,
            PipelineState.REQUIREMENTS_VALIDATED.value,
        ):
            raise ValueError(
                "Pipeline requirements kan kun redigeres foer requirements-gate godkendelse"
            )
        try:
            spec = yaml.safe_load(requirements_yaml)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML: {exc}")
        if not isinstance(spec, dict):
            raise ValueError("Empty or invalid YAML content")
        self._adapter._validate_spec(spec)
        self._bind_requirements(workflow, spec)
        workflow.context["requirements"] = spec
        self._assess_requirements(workflow)
        workflow.context["project_name"] = spec.get("project_name")
        workflow.context["requirements_version"] = spec.get("version", "1.0")
        workflow.updated_at = datetime.now(timezone.utc)
        self._persist()
        logger.info("Pipeline %s requirements updated", workflow_id)
        return dict(spec)

    def get_pipeline_status(self, workflow_id: str) -> Dict[str, Any]:
        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        tasks = [
            {
                "id": t.id,
                "task_type": (t.metadata or {}).get(
                    "task_type", getattr(t, "task_type", None) or t.name
                ),
                "status": getattr(
                    t.status, "name", str(getattr(t, "status", "pending"))
                ),
                "dod": (t.metadata or {}).get("dod_result"),
            }
            for t in self._tasks.values()
            if t.workflow_id == workflow_id
        ]
        return {
            "workflow_id": workflow_id,
            "current_state": getattr(
                workflow.current_state, "value", str(workflow.current_state)
            ),
            "state_name": getattr(
                workflow.current_state, "value", str(workflow.current_state)
            ),
            "tasks": tasks,
            "context": dict(workflow.context or {}),
            "project_name": (workflow.context or {}).get("project_name"),
            "created_at": workflow.created_at.isoformat(),
            "updated_at": workflow.updated_at.isoformat(),
            "error": (workflow.context or {}).get("error"),
            "jobs": [job.to_dict() for job in self.list_job_records(workflow_id)],
        }

    def advance_pipeline(self, workflow_id: str) -> None:
        """Create the next task for the current state (stops at gates)."""
        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")

        if workflow.current_state in _TERMINAL:
            return

        if self._has_pending_gate(workflow):
            logger.info(
                "Pipeline %s waiting at gate in state %s",
                workflow_id,
                workflow.current_state,
            )
            return

        # If the current state requires a task, create it.
        if PipelineTaskMapping.is_task_state(workflow.current_state):
            task_config = PipelineTaskMapping.get_task_config(workflow.current_state)
            existing = [
                t
                for t in self._tasks.values()
                if t.workflow_id == workflow_id
                and (t.metadata or {}).get("task_type") == task_config["task_type"]
            ]
            if existing:
                return
            task = Task(
                id=f"task-{workflow_id[:8]}-{task_config['task_type']}",
                name=task_config["task_type"],
                workflow_id=workflow_id,
                priority=1,
                metadata={
                    "task_type": task_config["task_type"],
                    "component": task_config.get("component", ""),
                    "organization_id": workflow.metadata.get("organization_id"),
                    "actor_id": workflow.metadata.get("created_by"),
                },
                execution_parameters={
                    "workflow_id": workflow_id,
                    "current_state": workflow.current_state.value,
                    "context": dict(workflow.context or {}),
                },
            )
            task.status = TaskStatus.PENDING
            self._register_task(workflow, task)
            self._publish_task(task)
            self._persist()
            logger.info("Created task %s for pipeline %s", task.name, workflow_id)
            return

        # No task required: advance to the next non-gated state (gate logic inside).
        next_state = self._get_next_state_for_pipeline(workflow)
        if next_state is not None:
            self._transition(workflow, next_state, {"auto_advance": True})
            self._persist()
            logger.info("Pipeline %s advanced to %s", workflow_id, next_state)
            self.advance_pipeline(workflow_id)  # continue until a task/gate/terminal

    def handle_task_completion(self, task: Task) -> None:
        """Handle a completed task: merge result, transition, continue."""
        task_type = (task.metadata or {}).get("task_type")
        if not task_type:
            task_type = getattr(task, "task_type", None) or task.name
        next_state = PipelineTaskMapping.get_next_state(task_type)
        if next_state is None:
            return
        workflow = self._get_workflow(task.workflow_id)
        if workflow is None:
            return

        if self._is_stale_against_requirements(workflow, task):
            return

        if not self._record_agent_jobs(task):
            return

        if (task.metadata or {}).get("rework_gate_id"):
            self._handle_rework_task_completion(workflow, task)
            return

        # DoD gate: verify the declared checklist against the result before
        # anything is accepted. A failed item rejects the result fail-closed:
        # the job closes FAILED, the workflow stays in the task state, and
        # the existing retry/rework mechanisms apply unchanged.
        dod_passed, dod_failed = evaluate_dod(task_type, getattr(task, "result", None))
        dod_metadata = dict(task.metadata or {})
        dod_metadata["dod_result"] = {
            "passed": dod_passed,
            "failed_items": [item["id"] for item in dod_failed],
        }
        task.metadata = dod_metadata
        if not dod_passed:
            error = "dod_failed: " + ", ".join(
                str(item["id"]) for item in dod_failed
            )
            self._close_job(task, AgentJobStatus.FAILED, error=error)
            task.status = TaskStatus.FAILED
            task.last_error = error
            self._tasks[task.id] = task
            self._persist()
            logger.info("Task %s rejected by the DoD gate: %s", task.id, error)
            return

        if getattr(task, "result", None):
            workflow.context.update(task.result)
        self._record_artifact_provenance(workflow, task, task_type)
        self._close_job(task, AgentJobStatus.SUCCEEDED)

        # A completed task clears its pending gate (if any).
        task.status = TaskStatus.SUCCEEDED
        self._transition(workflow, next_state, {"task_completed": task_type})
        self._tasks[task.id] = task
        self._persist()
        logger.info(
            "Pipeline %s -> %s after task %s", workflow.id, next_state, task_type
        )

        # Advance further automatically.
        self.advance_pipeline(workflow.id)

    def get_gate_decision(self, workflow_id: str, gate_id: str) -> str | None:
        """Return the active-round gate decision, preserving legacy round-one data."""
        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        gate = next((g for g in workflow.gates if g.id == gate_id), None)
        if gate is None:
            raise ValueError(f"Gate {gate_id} not found")
        return self._gate_decision(workflow, gate)

    def get_gate_round(self, workflow_id: str, gate_id: str) -> int:
        """Return the active decision round for a gate."""
        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        if not any(g.id == gate_id for g in workflow.gates):
            raise ValueError(f"Gate {gate_id} not found")
        return self._gate_round(workflow, gate_id)

    def get_blocking_gate(self, workflow_id: str) -> dict[str, str] | None:
        """Return the current gate that blocks progression, if any."""
        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        blocker = self._blocking_gate(workflow)
        if blocker is None:
            return None
        gate, decision = blocker
        return {"gate_id": gate.id, "decision": decision or "pending"}

    def get_gate_rework_status(self, workflow_id: str, gate_id: str) -> dict[str, Any]:
        """Return backend-owned rework capability and active-task state for a gate."""
        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        if not any(g.id == gate_id for g in workflow.gates):
            raise ValueError(f"Gate {gate_id} not found")

        task_state = _REWORK_GATE_TASK_STATES.get(gate_id)
        task_config = (
            PipelineTaskMapping.get_task_config(task_state) if task_state is not None else None
        )
        current_round = self._gate_round(workflow, gate_id)
        active = self._active_rework_task(workflow.id, gate_id, current_round)
        return {
            "supported": task_config is not None,
            "active": active is not None,
            "task_id": active.id if active is not None else None,
            "task_type": (
                (active.metadata or {}).get("task_type")
                if active is not None
                else (task_config or {}).get("task_type")
            ),
            "round": current_round,
        }

    def decide_gate(
        self,
        workflow_id: str,
        gate_id: str,
        approver: str,
        decision: str,
    ) -> dict[str, Any]:
        """Record a human gate decision and only advance on approval.

        A rejection is a completed human decision but remains fail-closed for
        progression. ``retry_gate`` opens a new decision round while retaining
        prior decisions in the audit history; simply calling ``advance_pipeline``
        cannot bypass a rejected or reopened gate.
        """
        normalized_decision = str(decision).strip().lower()
        if normalized_decision not in _SUPPORTED_GATE_DECISIONS:
            raise ValueError(
                "decision must be one of: "
                + ", ".join(sorted(_SUPPORTED_GATE_DECISIONS))
            )

        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        gate = next((g for g in workflow.gates if g.id == gate_id), None)
        if gate is None:
            raise ValueError(f"Gate {gate_id} not found")
        if gate.decision_id:
            existing = self._gate_decision(workflow, gate) or "unknown"
            raise ValueError(f"Gate {gate_id} already decided ({existing})")

        current_round = self._gate_round(workflow, gate_id)
        readiness = None
        if gate_id == REQUIREMENTS_GATE:
            # Decision 49: the board approves a spec that is ready, in this
            # exact version. Checked here, so every way in (GUI, API, CLI) meets it.
            readiness = self._assess_requirements(workflow)
            if normalized_decision == "approved" and not readiness["ready"]:
                self._persist()
                raise RequirementsNotReady(readiness)
        gate.decision_id = f"decision-{workflow_id[:8]}-{gate_id}-r{current_round}"
        record = {
            "gate_id": gate_id,
            "approver": approver,
            "decision": normalized_decision,
            "round": current_round,
        }
        if readiness is not None:
            record["requirements_fingerprint"] = readiness["requirements_fingerprint"]
            record["validator_version"] = readiness["validator_version"]
        workflow.context["gate_decision_history"] = list(
            workflow.context.get("gate_decision_history", []) or []
        ) + [record]
        if normalized_decision == "approved":
            workflow.context["gate_approvals"] = list(
                workflow.context.get("gate_approvals", []) or []
            ) + [record]

        state_before = workflow.current_state
        self._persist()
        if normalized_decision == "approved":
            self.advance_pipeline(workflow_id)

        return {
            "decision": normalized_decision,
            "approved": normalized_decision == "approved",
            "workflow_advanced": workflow.current_state != state_before,
        }

    def _record_baseline_approval(
        self,
        workflow: Workflow,
        baseline: Mapping[str, Any],
        readiness: Mapping[str, Any],
    ) -> None:
        """A pipeline on an approved baseline carries the board's approval.

        The board approved this version of the project's requirements
        (decision 49); the requirements gate records that decision instead of
        asking for it twice. Refused if the bound spec is not that version.
        """
        if baseline.get("fingerprint") != readiness["requirements_fingerprint"]:
            raise ValueError("the pipeline's requirements are not the approved baseline")
        if not readiness["ready"]:
            raise RequirementsNotReady(dict(readiness))
        gate = next(g for g in workflow.gates if g.id == REQUIREMENTS_GATE)
        round_number = self._gate_round(workflow, REQUIREMENTS_GATE)
        gate.decision_id = f"decision-{workflow.id[:8]}-{REQUIREMENTS_GATE}-r{round_number}"
        record = {
            "gate_id": REQUIREMENTS_GATE,
            "approver": str(baseline["decided_by"]),
            "decision": "approved",
            "round": round_number,
            "requirements_fingerprint": readiness["requirements_fingerprint"],
            "validator_version": readiness["validator_version"],
            "baseline_version": int(baseline["version"]),
            "approved_at": baseline.get("decided_at"),
        }
        workflow.context["requirements_baseline"] = {
            "version": int(baseline["version"]),
            "approved_by": baseline["decided_by"],
            "approved_at": baseline.get("decided_at"),
        }
        workflow.context["gate_decision_history"] = list(
            workflow.context.get("gate_decision_history", []) or []
        ) + [record]
        workflow.context["gate_approvals"] = list(
            workflow.context.get("gate_approvals", []) or []
        ) + [record]

    @staticmethod
    def _require_approved_requirements(workflow: Workflow, ref: Any) -> None:
        fingerprint = getattr(ref, "fingerprint", None)
        approvals = [
            a
            for a in (workflow.context or {}).get("gate_approvals") or []
            if a.get("gate_id") == REQUIREMENTS_GATE
        ]
        if fingerprint is None or not any(
            a.get("requirements_fingerprint") == fingerprint for a in approvals
        ):
            raise RequirementsNotApproved(
                f"pipeline {workflow.id}: no work is started until the board's approval "
                "names exactly the bound requirements"
            )

    def _assess_requirements(self, workflow: Workflow) -> dict[str, Any]:
        """Assess the bound spec and keep the result on the pipeline."""
        spec = (workflow.context or {}).get("requirements") or {}
        result = assess_requirements(spec)
        workflow.context["requirements_readiness"] = result
        return result

    def retry_gate(
        self,
        workflow_id: str,
        gate_id: str,
        actor: str,
        reason: str,
    ) -> dict[str, Any]:
        """Open a new decision round for the current rejected blocking gate.

        Retry is deliberately narrower than work re-execution: it does not move the
        workflow state or rerun an earlier task. The rejected decision remains in
        ``gate_decision_history`` and a separate retry audit record explains who
        reopened the gate and why.
        """
        normalized_reason = str(reason).strip()
        if not normalized_reason:
            raise ValueError("retry reason is required")

        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        gate = next((g for g in workflow.gates if g.id == gate_id), None)
        if gate is None:
            raise ValueError(f"Gate {gate_id} not found")

        blocker = self._blocking_gate(workflow)
        if blocker is None or blocker[0].id != gate_id:
            raise ValueError(f"Gate {gate_id} is not the current blocking gate")
        active_decision = blocker[1]
        if active_decision != "rejected":
            raise ValueError(
                f"Gate {gate_id} cannot be retried from decision "
                f"{active_decision or 'pending'}"
            )

        current_round = self._gate_round(workflow, gate_id)
        active_rework = self._active_rework_task(workflow_id, gate_id, current_round)
        if active_rework is not None:
            raise ValueError(
                f"Gate {gate_id} has active rework task {active_rework.id}"
            )

        next_round = current_round + 1
        workflow.context["gate_retry_history"] = list(
            workflow.context.get("gate_retry_history", []) or []
        ) + [
            {
                "gate_id": gate_id,
                "actor": actor,
                "reason": normalized_reason,
                "from_round": current_round,
                "to_round": next_round,
            }
        ]
        self._set_gate_round(workflow, gate_id, next_round)
        gate.decision_id = None
        self._persist()

        return {
            "gate_id": gate_id,
            "round": next_round,
            "decision": None,
            "blocking": True,
            "workflow_advanced": False,
        }

    def request_gate_rework(
        self,
        workflow_id: str,
        gate_id: str,
        actor: str,
        reason: str,
    ) -> dict[str, Any]:
        """Queue upstream work for a rejected architecture/contracts gate.

        The current rejection remains authoritative while rework is executing.
        A successful completion opens the next pending decision round; the request
        itself never changes workflow state or gate decision state.
        """
        normalized_reason = str(reason).strip()
        if not normalized_reason:
            raise ValueError("rework reason is required")

        workflow = self._get_workflow(workflow_id)
        if workflow is None:
            raise ValueError(f"Pipeline {workflow_id} not found")
        gate = next((g for g in workflow.gates if g.id == gate_id), None)
        if gate is None:
            raise ValueError(f"Gate {gate_id} not found")

        blocker = self._blocking_gate(workflow)
        if blocker is None or blocker[0].id != gate_id:
            raise ValueError(f"Gate {gate_id} is not the current blocking gate")
        if blocker[1] != "rejected":
            raise ValueError(
                f"Gate {gate_id} cannot be reworked from decision "
                f"{blocker[1] or 'pending'}"
            )

        task_state = _REWORK_GATE_TASK_STATES.get(gate_id)
        task_config = (
            PipelineTaskMapping.get_task_config(task_state) if task_state is not None else None
        )
        if task_config is None:
            raise ValueError(f"Gate {gate_id} does not support automated rework")

        current_round = self._gate_round(workflow, gate_id)
        active_rework = self._active_rework_task(workflow_id, gate_id, current_round)
        if active_rework is not None:
            raise ValueError(
                f"Gate {gate_id} has active rework task {active_rework.id}"
            )

        history = list(workflow.context.get("gate_rework_history", []) or [])
        attempt = 1 + sum(
            1
            for record in history
            if isinstance(record, dict)
            and record.get("gate_id") == gate_id
            and record.get("from_round") == current_round
        )
        task_type = task_config["task_type"]
        task_id = (
            f"task-{workflow_id[:8]}-{task_type}-rework-"
            f"r{current_round}-a{attempt}"
        )
        task = Task(
            id=task_id,
            name=task_type,
            workflow_id=workflow_id,
            priority=1,
            metadata={
                "task_type": task_type,
                "component": task_config.get("component", ""),
                "organization_id": workflow.metadata.get("organization_id"),
                "actor_id": workflow.metadata.get("created_by"),
                "rework_gate_id": gate_id,
                "rework_from_round": current_round,
                "rework_attempt": attempt,
                "rework_requested_by": actor,
                "rework_reason": normalized_reason,
            },
            execution_parameters={
                "workflow_id": workflow_id,
                "current_state": task_state.value,
                "context": dict(workflow.context or {}),
                "rework_gate_id": gate_id,
                "rework_from_round": current_round,
            },
        )
        task.status = TaskStatus.PENDING
        self._register_task(workflow, task)
        history.append(
            {
                "gate_id": gate_id,
                "actor": actor,
                "reason": normalized_reason,
                "from_round": current_round,
                "task_id": task.id,
                "task_type": task_type,
                "attempt": attempt,
                "status": "pending",
            }
        )
        workflow.context["gate_rework_history"] = history
        self._publish_task(task)
        self._persist()

        return {
            "gate_id": gate_id,
            "round": current_round,
            "decision": "rejected",
            "blocking": True,
            "workflow_advanced": False,
            "rework_status": "pending",
            "task_id": task.id,
            "task_type": task_type,
            "attempt": attempt,
        }

    def approve_gate(
        self, workflow_id: str, gate_id: str, approver: str, decision: str = "approved"
    ) -> bool:
        """Backward-compatible approval-only wrapper around ``decide_gate``."""
        if str(decision).strip().lower() != "approved":
            raise ValueError("approve_gate only accepts 'approved'; use decide_gate")
        result = self.decide_gate(
            workflow_id,
            gate_id,
            approver=approver,
            decision="approved",
        )
        return bool(result["approved"])

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #
    @staticmethod
    def _gate_round(workflow: Workflow, gate_id: str) -> int:
        rounds = workflow.context.get("gate_rounds", {}) or {}
        if not isinstance(rounds, dict):
            return 1
        try:
            value = int(rounds.get(gate_id, 1))
        except (TypeError, ValueError):
            return 1
        return max(1, value)

    @staticmethod
    def _set_gate_round(workflow: Workflow, gate_id: str, round_number: int) -> None:
        rounds = workflow.context.get("gate_rounds", {}) or {}
        normalized = dict(rounds) if isinstance(rounds, dict) else {}
        normalized[gate_id] = max(1, int(round_number))
        workflow.context["gate_rounds"] = normalized

    def _active_rework_task(
        self, workflow_id: str, gate_id: str, from_round: int
    ) -> Task | None:
        for task in self._tasks.values():
            metadata = dict(task.metadata or {})
            if task.workflow_id != workflow_id:
                continue
            if metadata.get("rework_gate_id") != gate_id:
                continue
            try:
                task_round = int(metadata.get("rework_from_round"))
            except (TypeError, ValueError):
                continue
            if task_round != from_round:
                continue
            if task.status in _ACTIVE_REWORK_TASK_STATUSES:
                return task
        return None

    @staticmethod
    def _replace_rework_history_record(
        workflow: Workflow,
        task_id: str,
        *,
        status: str,
        to_round: int | None = None,
    ) -> None:
        history = list(workflow.context.get("gate_rework_history", []) or [])
        updated: list[Any] = []
        for record in history:
            if not isinstance(record, dict) or record.get("task_id") != task_id:
                updated.append(record)
                continue
            replacement = dict(record)
            replacement["status"] = status
            if to_round is not None:
                replacement["to_round"] = to_round
            updated.append(replacement)
        workflow.context["gate_rework_history"] = updated

    def _handle_rework_task_completion(self, workflow: Workflow, task: Task) -> None:
        metadata = dict(task.metadata or {})
        gate_id = str(metadata.get("rework_gate_id") or "")
        try:
            from_round = int(metadata.get("rework_from_round"))
        except (TypeError, ValueError):
            from_round = -1

        task.status = TaskStatus.SUCCEEDED
        self._tasks[task.id] = task

        gate = next((g for g in workflow.gates if g.id == gate_id), None)
        current_round = self._gate_round(workflow, gate_id) if gate is not None else -1
        active_decision = self._gate_decision(workflow, gate) if gate is not None else None
        if gate is None or from_round != current_round or active_decision != "rejected":
            self._replace_rework_history_record(
                workflow,
                task.id,
                status="stale_completion",
            )
            self._close_job(
                task,
                AgentJobStatus.REJECTED_STALE,
                error="stale gate round",
            )
            self._persist()
            logger.warning(
                "Ignoring stale rework completion %s for gate %s (from_round=%s, current_round=%s, decision=%s)",
                task.id,
                gate_id,
                from_round,
                current_round,
                active_decision,
            )
            return

        if getattr(task, "result", None):
            workflow.context.update(task.result)
        self._record_artifact_provenance(
            workflow, task, str(metadata.get("task_type") or task.name)
        )
        self._close_job(task, AgentJobStatus.SUCCEEDED)

        next_round = current_round + 1
        self._replace_rework_history_record(
            workflow,
            task.id,
            status="succeeded",
            to_round=next_round,
        )
        self._set_gate_round(workflow, gate_id, next_round)
        gate.decision_id = None
        self._persist()
        logger.info(
            "Rework task %s succeeded for gate %s; opened decision round %s",
            task.id,
            gate_id,
            next_round,
        )

    @classmethod
    def _record_matches_gate_round(
        cls,
        workflow: Workflow,
        gate_id: str,
        record: dict[str, Any],
    ) -> bool:
        if record.get("gate_id") != gate_id:
            return False
        active_round = cls._gate_round(workflow, gate_id)
        if "round" not in record:
            return active_round == 1
        try:
            return int(record["round"]) == active_round
        except (TypeError, ValueError):
            return False

    @classmethod
    def _gate_decision(cls, workflow: Workflow, gate: Any) -> str | None:
        """Resolve the active-round decision with legacy round-one fallback."""
        history = workflow.context.get("gate_decision_history", []) or []
        if isinstance(history, list):
            for record in reversed(history):
                if not isinstance(record, dict):
                    continue
                if not cls._record_matches_gate_round(workflow, gate.id, record):
                    continue
                decision = str(record.get("decision") or "").strip().lower()
                if decision in _SUPPORTED_GATE_DECISIONS:
                    return decision

        # Historical versions stored all gate calls under gate_approvals,
        # including rejected values. They remain valid only for round one.
        legacy = workflow.context.get("gate_approvals", []) or []
        if isinstance(legacy, list):
            for record in reversed(legacy):
                if not isinstance(record, dict):
                    continue
                if not cls._record_matches_gate_round(workflow, gate.id, record):
                    continue
                decision = str(record.get("decision") or "").strip().lower()
                if decision in _SUPPORTED_GATE_DECISIONS:
                    return decision

        # A pre-fix persisted decision_id with no audit record was necessarily
        # treated as approval by the old progression logic. Keep that fallback
        # only for round one; a retry must never inherit an old implicit approval.
        if cls._gate_round(workflow, gate.id) == 1 and getattr(
            gate, "decision_id", None
        ):
            return "approved"
        return None

    def _blocking_gate(self, workflow: Workflow) -> tuple[Any, str | None] | None:
        """Find the current transition gate unless its decision is approved."""
        for transition in getattr(workflow, "transitions", []) or []:
            if not hasattr(transition, "from_state"):
                continue
            if transition.from_state != workflow.current_state:
                continue
            gate_id = getattr(transition, "gate_id", None)
            if not gate_id:
                continue
            gate = next((g for g in workflow.gates if g.id == gate_id), None)
            if gate is None:
                continue
            decision = self._gate_decision(workflow, gate)
            if decision != "approved":
                return gate, decision
        return None

    def _has_pending_gate(self, workflow: Workflow) -> bool:
        """True when the current transition is not explicitly approved."""
        return self._blocking_gate(workflow) is not None

    def _get_next_state_for_pipeline(
        self, workflow: Workflow
    ) -> Optional[PipelineState]:
        state_sequence = [
            PipelineState.REQUIREMENTS_VALIDATED,
            PipelineState.REQUIREMENTS_APPROVED,
            PipelineState.ARCHITECTURE_GENERATING,
            PipelineState.ARCHITECTURE_GENERATED,
            PipelineState.ARCHITECTURE_APPROVED,
            PipelineState.CONTRACTS_GENERATING,
            PipelineState.CONTRACTS_GENERATED,
            PipelineState.CONTRACTS_APPROVED,
            PipelineState.CODE_GENERATING,
            PipelineState.CODE_GENERATED,
            PipelineState.TESTS_GENERATING,
            PipelineState.TESTS_GENERATED,
            PipelineState.TESTS_RUNNING,
            PipelineState.TESTS_PASSED,
            PipelineState.DEPLOYING,
            PipelineState.DEPLOYED,
            PipelineState.RELEASE_APPROVED,
            PipelineState.RELEASED,
        ]
        try:
            current_index = state_sequence.index(workflow.current_state)
        except ValueError:
            return None
        if current_index + 1 >= len(state_sequence):
            return None

        next_state = state_sequence[current_index + 1]
        # skip states that have gates (they need human approval via decide_gate).
        if self._has_pending_gate(workflow):
            return None
        return next_state

    # ------------------------------------------------------------------ #
    # Requirements provenance and job records (completion plan, step 1)
    # ------------------------------------------------------------------ #
    @staticmethod
    def current_requirements_ref(workflow: Workflow) -> RequirementsRef | None:
        raw = (workflow.context or {}).get("requirements_ref")
        return RequirementsRef.from_dict(raw) if raw else None

    def _bind_requirements(self, workflow: Workflow, spec: Mapping[str, Any]) -> None:
        """Bind ``spec`` as the current requirements revision.

        An unchanged spec keeps its revision; a changed spec becomes a new
        revision and the previous reference is kept in the history.
        """
        context = workflow.context
        current = self.current_requirements_ref(workflow)
        if current is not None and current.fingerprint == requirements_fingerprint(spec):
            return
        revision = 1 if current is None else current.revision + 1
        ref = RequirementsRef.derive(spec, revision)
        if current is not None:
            history = list(context.get("requirements_history", []) or [])
            history.append(
                {
                    **current.to_dict(),
                    "superseded_by": revision,
                    "superseded_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            context["requirements_history"] = history
        context["requirements_ref"] = ref.to_dict()

    def _register_task(self, workflow: Workflow, task: Task) -> None:
        """Stamp a new task with the current requirements and open its job.

        Every task of the pipeline comes after the requirements gate (the
        architecture, the contracts and, in the template track, the code). No
        task is created unless the board's approval names exactly the bound
        requirements (decision 49), so no way in starts work on another spec.
        """
        ref = self.current_requirements_ref(workflow)
        spec = (workflow.context or {}).get("requirements")
        if ref is None and isinstance(spec, Mapping):
            # Pipeline restored from a snapshot written before provenance
            # existed: its current requirements become revision 1.
            self._bind_requirements(workflow, spec)
            ref = self.current_requirements_ref(workflow)
        self._require_approved_requirements(workflow, ref)
        metadata = dict(task.metadata or {})
        if ref is not None:
            metadata["requirements_ref"] = ref.to_dict()
        else:
            logger.warning(
                "Task %s created without requirements provenance: pipeline %s "
                "has no requirements spec",
                task.id,
                workflow.id,
            )
        # DoD gate (design note #3): stamp the machine-checkable checklist at
        # compile time so completion is judged against what was declared,
        # never against whatever the result happens to contain.
        task_type = str(metadata.get("task_type") or task.name)
        metadata["dod_checklist"] = [dict(item) for item in dod_checklist(task_type)]
        task.metadata = metadata
        self._tasks[task.id] = task
        self._open_job(task, attempt=1)

    def _open_job(self, task: Task, *, attempt: int) -> AgentJobRecord:
        metadata = dict(task.metadata or {})
        task_type = str(metadata.get("task_type") or task.name)
        role = self._role_catalog.role_for_task_type(task_type)
        raw_ref = metadata.get("requirements_ref")
        record = AgentJobRecord(
            job_id=job_id_for(task.id, attempt),
            organization_id=metadata.get("organization_id"),
            workflow_id=str(task.workflow_id),
            task_id=task.id,
            task_type=task_type,
            role=role.id,
            attempt=attempt,
            requirements=RequirementsRef.from_dict(raw_ref) if raw_ref else None,
            work_package_id=str(metadata.get("work_package_id") or task.id),
        )
        self._jobs[record.job_id] = record
        return record

    def _current_job(self, task_id: str) -> AgentJobRecord | None:
        jobs = [job for job in self._jobs.values() if job.task_id == task_id]
        return max(jobs, key=lambda job: job.attempt) if jobs else None

    def record_job_started(self, task_id: str, worker_id: str) -> None:
        job = self._current_job(task_id)
        if job is None or job.closed:
            return
        self._jobs[job.job_id] = job.start(worker_id)
        self._persist()

    def bind_job_agent(self, task_id: str, agent: AgentIdentity) -> AgentJobRecord:
        """Bind the agent that will hold the job's role, enforcing decision 39.

        Fails closed when the agent's producer or session collides with a
        job on the same work package whose output this role controls (or
        that controls this role), or when independence cannot be verified.
        """
        job = self._current_job(task_id)
        if job is None or job.closed:
            raise ValueError(f"no open job for task {task_id}")
        candidate = self._role_assignment(job.bind_agent(agent))
        others = [
            self._role_assignment(other)
            for other in self._jobs.values()
            if other.job_id != job.job_id and other.workflow_id == job.workflow_id
            and other.agent.tool != DOR_PIPELINE_EXECUTOR
        ]
        validate_assignment(self._role_catalog, candidate, others)
        bound = job.bind_agent(agent)
        self._jobs[job.job_id] = bound
        self._persist()
        return bound

    @staticmethod
    def _role_assignment(job: AgentJobRecord) -> RoleAssignment:
        return RoleAssignment(
            job_id=job.job_id,
            work_package_id=job.work_package_id or job.task_id,
            role_id=job.role,
            brand=job.agent.brand,
            session_id=job.agent.session_id,
        )

    def record_job_failed(
        self,
        task_id: str,
        error: str,
        *,
        retrying: bool,
        usage: Mapping[str, Any] | None = None,
    ) -> None:
        """Close the current attempt as failed; open the next one on retry.

        ``usage`` carries the tokens the failed attempt actually spent (as
        reported by the worker adapter); without it the attempt's spend is
        unknown and the hard budget stop cannot prove exhaustion.

        Hard budget stop: a retry is refused when the task's declared budget
        is provably spent. Unknown spend never proves exhaustion (it is
        flagged as a warning by the derived alerts), and an undeclared
        budget never stops a task. Attempt 1 is opened at compilation, so it
        is never blocked here.
        """
        job = self._current_job(task_id)
        if job is None or job.closed:
            return
        self._jobs[job.job_id] = job.close(
            AgentJobStatus.FAILED,
            error=error,
            usage=usage,
        )
        task = self._tasks.get(task_id)
        if retrying and task is not None:
            budget = resolve_task_budget(task.metadata)
            task_jobs = [
                record
                for record in self.list_job_records(str(task.workflow_id))
                if record.task_id == task_id
            ]
            spend = sum_task_usage(task_jobs)
            if budget_exhausted(budget, spend):
                exhausted = {
                    "budget_total_tokens": budget.budget_total_tokens,
                    "spent_total_tokens": spend.spent_total_tokens,
                    "stopped_after_attempt": job.attempt,
                }
                metadata = dict(task.metadata or {})
                metadata["budget_exhausted"] = exhausted
                task.metadata = metadata
                task.last_error = (
                    f"budget_exhausted: {spend.spent_total_tokens}/"
                    f"{budget.budget_total_tokens} tokens"
                )
                task.status = TaskStatus.FAILED
                self._tasks[task.id] = task
                self._persist()
                logger.info(
                    "Task %s stopped by the hard budget stop: %s",
                    task.id,
                    task.last_error,
                )
                return
            self._open_job(task, attempt=job.attempt + 1)
        self._persist()

    def _close_job(
        self, task: Task, status: AgentJobStatus, *, error: str | None = None
    ) -> None:
        job = self._current_job(task.id)
        if job is None or job.closed:
            return
        result = getattr(task, "result", None)
        usage = result.get("usage") if isinstance(result, Mapping) else None
        self._jobs[job.job_id] = job.close(
            status,
            error=error,
            usage=usage if isinstance(usage, Mapping) else None,
        )

    def _record_agent_jobs(self, task: Task) -> bool:
        """Turn the agent calls a task reports into job records.

        A task such as the architecture council runs several agents; each
        call becomes its own job record on the task's work package, and the
        role-process principle is checked again before anything is accepted.
        A violation rejects the whole result (fail closed).
        """
        result = getattr(task, "result", None)
        if not isinstance(result, Mapping) or "agent_jobs" not in result:
            return True
        result = dict(result)
        reported = list(result.pop("agent_jobs") or [])
        task.result = result
        parent = self._current_job(task.id)
        metadata = dict(task.metadata or {})
        raw_ref = metadata.get("requirements_ref")
        records: list[AgentJobRecord] = []
        try:
            for index, item in enumerate(reported, start=1):
                role = self._role_catalog.role(str(item["role"])).id
                attempt = parent.attempt if parent else 1
                records.append(
                    AgentJobRecord(
                        job_id=f"job-{task.id}-a{attempt}-{index:02d}-{role}",
                        organization_id=metadata.get("organization_id"),
                        workflow_id=str(task.workflow_id),
                        task_id=task.id,
                        task_type=str(metadata.get("task_type") or task.name),
                        role=role,
                        attempt=attempt,
                        requirements=RequirementsRef.from_dict(raw_ref) if raw_ref else None,
                        agent=AgentIdentity.from_dict(item["agent"]),
                        status=AgentJobStatus.SUCCEEDED,
                        prompt_version=item.get("prompt_version"),
                        work_package_id=task.id,
                        created_at=datetime.fromisoformat(item["started_at"]),
                        started_at=datetime.fromisoformat(item["started_at"]),
                        finished_at=datetime.fromisoformat(item["finished_at"]),
                        usage=dict(item.get("usage") or {}),
                        provenance=dict(item.get("provenance") or {}),
                    )
                )
            existing = [
                self._role_assignment(job)
                for job in self._jobs.values()
                if job.task_id == task.id and job.agent.tool != DOR_PIPELINE_EXECUTOR
            ]
            for record in records:
                validate_assignment(
                    self._role_catalog, self._role_assignment(record), existing
                )
                existing.append(self._role_assignment(record))
        except (KeyError, TypeError, ValueError) as exc:
            task.status = TaskStatus.FAILED
            task.last_error = f"agent jobs rejected: {exc}"
            self._tasks[task.id] = task
            self._close_job(task, AgentJobStatus.FAILED, error=task.last_error)
            self._persist()
            logger.warning("Rejected result of task %s: %s", task.id, task.last_error)
            return False
        for record in records:
            self._jobs[record.job_id] = record
        return True

    def _is_stale_against_requirements(self, workflow: Workflow, task: Task) -> bool:
        """Reject a result produced from a superseded requirements revision.

        Tasks created before provenance existed carry no reference and are
        accepted unchanged.
        """
        raw = (task.metadata or {}).get("requirements_ref")
        current = self.current_requirements_ref(workflow)
        if not raw or current is None:
            return False
        task_ref = RequirementsRef.from_dict(raw)
        if task_ref.same_revision(current):
            return False
        task.status = TaskStatus.FAILED
        task.last_error = (
            f"stale requirements: task built on revision {task_ref.revision}, "
            f"current revision is {current.revision}"
        )
        self._tasks[task.id] = task
        self._close_job(task, AgentJobStatus.REJECTED_STALE, error=task.last_error)
        self._persist()
        logger.warning("Rejected stale result of task %s: %s", task.id, task.last_error)
        return True

    @staticmethod
    def _record_artifact_provenance(
        workflow: Workflow, task: Task, task_type: str
    ) -> None:
        raw = (task.metadata or {}).get("requirements_ref")
        provenance = dict(workflow.context.get("artifact_provenance", {}) or {})
        provenance[task_type] = {
            "task_id": task.id,
            "requirements_ref": dict(raw) if raw else None,
            "result_keys": sorted((getattr(task, "result", None) or {}).keys())
            if isinstance(getattr(task, "result", None), Mapping)
            else [],
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        workflow.context["artifact_provenance"] = provenance

    def list_job_records(self, workflow_id: str) -> list[AgentJobRecord]:
        return sorted(
            (job for job in self._jobs.values() if job.workflow_id == workflow_id),
            key=lambda job: (job.created_at, job.attempt),
        )

    def list_tasks(self, workflow_id: str) -> list[Task]:
        return [t for t in self._tasks.values() if t.workflow_id == workflow_id]

    def _publish_task(self, task: Task) -> None:
        if self._task_queue is None:
            return
        metadata = {
            **dict(task.metadata or {}),
            "workflow_id": task.workflow_id,
            "execution_parameters": dict(task.execution_parameters or {}),
        }
        queued = QueuedTask(
            task_id=task.id,
            name=task.name,
            capabilities=(),
            priority=int(getattr(task.priority, "value", task.priority) or 0),
            metadata=metadata,
        )
        submit = getattr(self._task_queue, "submit_task", None)
        if callable(submit):
            submit(queued)
        else:
            self._task_queue.enqueue_wbs_plan([queued])

    def _persist(self) -> None:
        if self._state_store is None:
            return
        self._state_store.save(
            {
                "version": 1,
                "workflows": {
                    key: self._workflow_snapshot(value)
                    for key, value in self._workflows.items()
                },
                "tasks": {
                    key: self._task_snapshot(value)
                    for key, value in self._tasks.items()
                },
                "jobs": {key: value.to_dict() for key, value in self._jobs.items()},
            }
        )

    def _restore(self) -> None:
        if self._state_store is None:
            return
        snapshot = self._state_store.load()
        if not snapshot:
            return
        try:
            self._workflows = {
                key: self._workflow_from_snapshot(value)
                for key, value in dict(snapshot.get("workflows", {})).items()
            }
            self._tasks = {
                key: self._task_from_snapshot(value)
                for key, value in dict(snapshot.get("tasks", {})).items()
            }
            # Snapshots written before job records existed have no "jobs".
            self._jobs = {
                key: AgentJobRecord.from_dict(value)
                for key, value in dict(snapshot.get("jobs", {}) or {}).items()
            }
        except (KeyError, TypeError, ValueError):
            logger.exception("invalid pipeline snapshot; refusing partial restore")
            self._workflows = {}
            self._tasks = {}
            self._jobs = {}
            raise

    @staticmethod
    def _workflow_snapshot(workflow: Workflow) -> dict[str, Any]:
        return {
            "id": workflow.id,
            "name": workflow.name,
            "description": workflow.description,
            "current_state": workflow.current_state.value,
            "context": dict(workflow.context or {}),
            "metadata": dict(workflow.metadata or {}),
            "gate_decisions": {gate.id: gate.decision_id for gate in workflow.gates},
            "created_at": workflow.created_at.isoformat(),
            "updated_at": workflow.updated_at.isoformat(),
        }

    @staticmethod
    def _workflow_from_snapshot(data: dict[str, Any]) -> Workflow:
        from domain.pipeline_gates import get_pipeline_gates
        from domain.pipeline_transitions import get_pipeline_transitions

        workflow = Workflow(
            id=data["id"],
            name=data.get("name", ""),
            description=data.get("description", ""),
            current_state=PipelineState(data["current_state"]),
            states=list(PipelineState),
            transitions=get_pipeline_transitions(),
            gates=get_pipeline_gates(),
            context=dict(data.get("context", {})),
            metadata=dict(data.get("metadata", {})),
            created_at=datetime.fromisoformat(data["created_at"]),
            updated_at=datetime.fromisoformat(data["updated_at"]),
        )
        decisions = dict(data.get("gate_decisions", {}))
        for gate in workflow.gates:
            gate.decision_id = decisions.get(gate.id)
        return workflow

    @staticmethod
    def _task_snapshot(task: Task) -> dict[str, Any]:
        return {
            "id": task.id,
            "name": task.name,
            "workflow_id": task.workflow_id,
            "priority": task.priority,
            "status": task.status.value,
            "metadata": dict(task.metadata or {}),
            "execution_parameters": dict(task.execution_parameters or {}),
            "result": getattr(task, "result", None),
        }

    @staticmethod
    def _task_from_snapshot(data: dict[str, Any]) -> Task:
        task = Task(
            id=data["id"],
            name=data["name"],
            workflow_id=data["workflow_id"],
            priority=data.get("priority", 0),
            metadata=dict(data.get("metadata", {})),
            execution_parameters=dict(data.get("execution_parameters", {})),
        )
        task.status = TaskStatus(data.get("status", TaskStatus.PENDING.value))
        if data.get("result") is not None:
            task.result = data["result"]
        return task
