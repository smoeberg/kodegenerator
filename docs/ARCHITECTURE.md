# Architecture map

**Status:** Orientation map — how the implemented system is put together.
**Authority:** This is a reading aid, not a normative contract. The
repository-first authority order in `AGENTS.md` applies: the canonical
system specification (`docs/CANONICAL_SYSTEM_SPECIFICATION.md`), production
code, tests, migrations and CI outrank this document. When this map
conflicts with the code, the code wins and the map must be corrected.

## 1. One-paragraph shape

DOR is a governed multi-bot software-delivery runtime: authenticated humans
work inside an organization boundary; an immutable onboarding intent leads to
a read-only project audit, human requirements with a non-executing plan, a
governed implementation proposal, human patch review, delivery verification,
an authoritative delivery certificate, requirement-to-artifact traceability,
human artifact acceptance — and a separate release/merge/deploy authority
boundary. The canonical pipeline (`runtime/pipeline_orchestrator.py`)
compiles tasks, publishes them to the durable queue, executes them through
sandboxed executors, and only accepts a result after the stamped
Definition-of-Done checklist and the role-process controls pass.

## 2. Bounded contexts (directory map)

| Context | Paths | Responsibility (verified) |
| --- | --- | --- |
| Domain model | `domain/` | Pure model and rules: pipeline states, task mapping (`pipeline_task_mapping.py`, incl. the DoD gate configuration), gates and transitions, events, authority, requirements provenance, agent job records |
| Runtime core | `runtime/core.py`, `runtime/pipeline_registry.py`, `runtime/pipeline_state_store.py` | DORRuntime boot/organization/actor registration, per-organization pipeline registry, snapshot persistence |
| Pipeline orchestration | `runtime/pipeline_orchestrator.py` | The canonical state machine: compiles tasks from `PipelineTaskMapping`, stamps provenance and the DoD checklist, opens/closes agent job records, publishes `QueuedTask` to the task queue, verifies completion (stale-check, role-process, DoD gate) before transitioning |
| Executors | `execution/pipeline_executors.py` | One executor per pipeline task type: architecture (ScaffoldEngine + AI-6 council), contracts, code (implementation agent, explicit `allowed_paths`), tests (verifier selection), run-tests (Bubblewrap sandbox), deploy, release (authority grant + side-effect idempotency) |
| Councils & controls | `phase4/`, `execution/*_council.py`, `phase4/adaptation/` | AI-6 council, task/contract/prompt councils, anti-tube controls (measurements are computed by controls, never by the agent's own report), delivery certification, artifact acceptance |
| Task & work intake | `execution/task_compiler.py`, `services/task_compiler.py`, `execution/pipeline_task_synthesizer.py`, `execution/factory_task_synthesizer.py` | Requirements/board items to compiled tasks and work packages |
| Queue & workers | `runtime/pipeline_registry.py` (`PipelineAwareQueue`), `services/swarm_task_queue.py`, `services/database_swarm_queue.py`, `services/swarm_supervisor.py`, `execution/worker_adapter.py`, `execution/factory_worker.py` | Durable task queue (workflow-keyed edges), leases and fencing, worker identity and heartbeats (`infrastructure/persistence/worker_identity_models.py`) |
| Governance services | `services/governed_llm.py`, `services/approval_gate.py`, `services/ship_gate.py` | Per-request LLM budget and replay protection, approval/ship gates, authority resolution |
| Persistence | `infrastructure/persistence/`, `alembic/versions/` | SQLAlchemy models and stores (events, task executions, artifact acceptances, delivery certificates, worker identities); Alembic graph with canonical head recorded in `docs/CURRENT_STATE.json` |
| API | `api/main.py`, `api/endpoints/`, `api/schemas/` | FastAPI control plane (read projections + governed write endpoints; inventory: `docs/api-endpoint-inventory.json`) |
| Operator GUI | `dashboard/command_center.py`, `dashboard/pages/`, `customer_gui/` | Streamlit Command Center: read-only projections, fail-closed cells ("ukendt"), drill-down with evidence chain, audit search, agent jobs, task budgets, DoD-gate view |
| Observability | `api/endpoints/execution_overview.py`, `domain/event.py`, `EventStore`, `docs/OBSERVABILITY_SOURCES.md` | Persisted event chain (`domain_events`), derived feed/authority/alerts/queue projections, correlation evidence chain — all tenant-scoped, keyset-replayable, fail-closed |

## 3. The evidence chain (who writes what)

Every join in the operator view follows one rule: a persisted
`workflow_id` edge is written **authoritatively at write time** — never
guessed at read time. Rows without an edge stay organization-keyed and are
named as gaps.

1. **Pipeline snapshot** — `PipelineStateStore` snapshots workflow/task/job
   state per transition (`orchestrator._persist()`).
2. **Domain events** — `EventStore.append` writes to `domain_events`
   (org-scoped sequence; metadata payloads are never projected).
3. **Queue messages** — `_publish_task` enqueues `QueuedTask` with a
   persisted `workflow_id` edge (`runtime_queue_messages`).
4. **Execution receipts** — task completion writes `task_executions` with a
   persisted `workflow_id` edge (contradicting replay → 409).
5. **Artifact acceptances / delivery certificates** — write-time
   `workflow_id` edges (migration `048`), correlated with 409-conflict
   semantics on replay.
6. **Agent job records** — opened at task compilation, closed exactly once
   per attempt; usage/cost/measurements feed the task-budget projection
   (80 % warning / 100 % critical) and the DoD gate verdict.

## 4. Gates and fail-closed rules (summary)

- **Requirements gate**: human-approved, bound to an exact requirements
  revision (decision 49); tasks carry `requirements_ref`.
- **DoD gate**: machine-checkable checklist per task type stamped at compile
  time (`dod_checklist`) and verified before acceptance (`evaluate_dod`);
  a failed item closes the job `FAILED` (`dod_failed: <items>`) and blocks
  the transition. Free-text acceptance criteria are *not* auto-verified —
  a named gap.
- **Task budgets**: declared per task (`max_total_tokens`) or via
  `DOR_TASK_BUDGET_TOKENS`; unknown spend is `unknown`, undeclared budget is
  `undeclared` — never green.
- **Authority**: release/deploy require a verified authority grant; merge
  authority stays human (squash-merge by a human only).
- **Read projections**: non-member → 403, incomplete cursor → 422, unknown
  filter values → 422; an unreadable source is reported as unknown.

## 5. Canonical documents and contracts

- `docs/CANONICAL_SYSTEM_SPECIFICATION.md` — normative system contract
- `docs/ARCHITECTURE_CONTRACT_V1.md`, `domain/architecture_contract_v1.py`
  — architecture verification contract
- `docs/API_SURFACE.md`, `docs/api-endpoint-inventory.json` — API contract
  and generated inventory
- `docs/OBSERVABILITY_SOURCES.md` — source-of-truth matrix for observability
- `docs/INCIDENT_EVIDENCE_ARCHITECTURE.md` — open incident/evidence gap list
- `docs/CURRENT_STATE.json` — canonical alembic head and runtime paths
- `AGENTS.md` — repository protocol (evidence labels, preflight, fail-closed)

## 6. Known orientation gaps (honest, as of this map)

- `agent_logs` remain content-addressed and are **not** workflow-keyed.
- `decisions` are only partially exposed (via the workflow's blocking gate).
- Release state is not yet a separate authoritative chain link.
- Distributed traces and duration trends are not implemented.
- Free-text acceptance criteria are not machine-verified by the DoD gate.
