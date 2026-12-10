# domain/pipeline_task_mapping.py

from collections.abc import Mapping
from typing import Any, Optional

from domain.pipeline_states import PipelineState

class PipelineTaskMapping:
    """Maps workflow states to task types"""
    
    STATE_TO_TASK = {
        PipelineState.ARCHITECTURE_GENERATING: {
            "task_type": "generate_architecture",
            "component": "phase4/council",
            "description": "Generate architecture using AI-6 Council",
        },
        PipelineState.CONTRACTS_GENERATING: {
            "task_type": "generate_contracts",
            "component": "generation",
            "description": "Generate OpenAPI/AsyncAPI contracts",
        },
        PipelineState.CODE_GENERATING: {
            "task_type": "generate_code",
            "component": "phase4/implementation_agent",
            "description": "Generate code from contracts",
        },
        PipelineState.TESTS_GENERATING: {
            "task_type": "generate_tests",
            "component": "phase4/verification",
            "description": "Generate tests from requirements and contracts",
        },
        PipelineState.TESTS_RUNNING: {
            "task_type": "run_tests",
            "component": "phase6",
            "description": "Execute tests in sandbox",
        },
        PipelineState.DEPLOYING: {
            "task_type": "deploy",
            "component": "services/docker",
            "description": "Deploy to target environment",
        },
        PipelineState.RELEASE_APPROVED: {
            "task_type": "release",
            "component": "services/release",
            "description": "Finalize release",
        },
    }
    
    @classmethod
    def get_task_config(cls, state: PipelineState) -> Optional[dict]:
        """Get task configuration for a state"""
        return cls.STATE_TO_TASK.get(state)
    
    @classmethod
    def is_task_state(cls, state: PipelineState) -> bool:
        """Check if a state requires a task to execute"""
        return state in cls.STATE_TO_TASK
    
    @classmethod
    def get_next_state(cls, task_type: str) -> Optional[PipelineState]:
        """Get the next pipeline state after a task completes"""
        reverse_map = {
            "generate_architecture": PipelineState.ARCHITECTURE_GENERATED,
            "generate_contracts": PipelineState.CONTRACTS_GENERATED,
            "generate_code": PipelineState.CODE_GENERATED,
            "generate_tests": PipelineState.TESTS_GENERATED,
            "run_tests": PipelineState.TESTS_PASSED,
            "deploy": PipelineState.DEPLOYED,
            "release": PipelineState.RELEASED,
        }
        return reverse_map.get(task_type)


#: Definition-of-Done items per task type. Items are machine-checkable only:
#: each id maps to a named check in ``_DOD_CHECKS`` evaluated against the
#: task result. Free-text acceptance criteria from the requirements are not
#: verified here and remain a named gap, never silently assumed passed.
DoD_ITEMS: dict[str, tuple[dict[str, str], ...]] = {
    "generate_architecture": (
        {
            "id": "architecture_defined",
            "description": "result['architecture'] must be a non-empty mapping",
        },
    ),
    "generate_contracts": (
        {
            "id": "contracts_openapi_defined",
            "description": "result['contracts']['openapi'] must be a non-empty mapping",
        },
    ),
    "generate_code": (
        {
            "id": "code_diff_present",
            "description": "result['code']['unified_diff'] must be a non-empty string",
        },
    ),
    "generate_tests": (
        {
            "id": "tests_defined",
            "description": "result['tests'] must be a non-empty mapping",
        },
    ),
    "run_tests": (
        {
            "id": "tests_passed",
            "description": "result['test_run']['status'] must be 'passed'",
        },
    ),
    "deploy": (
        {
            "id": "deployment_defined",
            "description": "result['deployment'] must be a non-empty mapping",
        },
    ),
    "release": (
        {
            "id": "release_defined",
            "description": "result['release'] must be a non-empty mapping",
        },
    ),
}


def dod_checklist(task_type: str) -> tuple[dict[str, str], ...]:
    """Return the serializable DoD checklist stamped onto a compiled task."""
    return DoD_ITEMS.get(task_type, ())


def _non_empty_mapping(value: Any) -> bool:
    return isinstance(value, Mapping) and len(value) > 0


def _code_diff_present(result: Mapping) -> bool:
    code = result.get("code")
    if not isinstance(code, Mapping):
        return False
    diff = code.get("unified_diff")
    return isinstance(diff, str) and bool(diff.strip())


_DOD_CHECKS = {
    "architecture_defined": lambda result: _non_empty_mapping(
        result.get("architecture")
    ),
    "contracts_openapi_defined": lambda result: _non_empty_mapping(
        (result.get("contracts") or {}).get("openapi")
        if isinstance(result.get("contracts"), Mapping)
        else None
    ),
    "code_diff_present": _code_diff_present,
    "tests_defined": lambda result: _non_empty_mapping(result.get("tests")),
    "tests_passed": lambda result: isinstance(result.get("test_run"), Mapping)
    and result["test_run"].get("status") == "passed",
    "deployment_defined": lambda result: _non_empty_mapping(
        result.get("deployment")
    ),
    "release_defined": lambda result: _non_empty_mapping(result.get("release")),
}


def evaluate_dod(task_type: str, result: Any) -> tuple[bool, list[dict[str, str]]]:
    """Evaluate the task type's DoD checklist against a task result.

    Fail-closed: an item whose evidence is missing or unreadable is failed,
    never assumed passed. Returns (passed, failed_items).
    """
    result = result if isinstance(result, Mapping) else {}
    failed: list[dict[str, str]] = []
    for item in dod_checklist(task_type):
        check = _DOD_CHECKS.get(item["id"])
        if check is None or not check(result):
            failed.append(dict(item))
    return (not failed, failed)
