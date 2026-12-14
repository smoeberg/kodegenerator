# DOR software factory — completion and gap status

**Assessment date:** 14 December 2026  
**Assessed repository:** smoeberg/kodegenerator  
**Assessed base:** main at 5773484970729c0df72e611cac82d216a7799bf7 (5773484)  
**Canonical Alembic head recorded in repository:** 049_agent_log_workflow_edge  
**Purpose:** reconcile the approved completion plan with the implementation and GitHub evidence currently visible. This is a status/gap assessment, not a claim that the factory has passed an end-to-end acceptance run.

## 1. Executive conclusion

DOR has a substantial working foundation: a canonical pipeline, governed worker execution, persistent workflow/evidence links, budget and DoD gates, and a much deeper Command Center. The repository is **not yet demonstrated to be a finished, self-developing software factory**.

The decisive distinction is:

- **Implemented slices:** many components and controls exist and have focused tests/green CI.
- **Integrated and accepted factory:** not yet proven by the completion criteria in phases B–H.
- **Operational installation:** not certified by this repository review; a written demo-installation procedure is not evidence that it has been run successfully on the target host.
- **First complete factory run / DOR-on-DOR:** not verified.

No completion percentage is assigned. The plan's phase criteria are outcome-based; counting merged PRs would overstate completion.

## 2. Evidence boundary

### Verified from GitHub/repository at assessment time

- main points to 5773484970729c0df72e611cac82d216a7799bf7.
- The latest commit is PR #419, “Governed LLM calls projected at organization grain on the queue endpoint”.
- Recorded canonical migration head is 049_agent_log_workflow_edge in docs/CURRENT_STATE.json.
- The four push workflows attached to the assessed commit completed successfully: **DOR CI**, **Merge Gate & Diff Integrity**, **CodeQL Advanced**, and **Phase 7 - Fase 7 Gates**.
- The latest PR search returned no open PRs. Issue #343, “DOR: Unified Incident & Evidence Architecture”, remains open.
- PRs #405–#419 added/extended worker heartbeat, workflow-linked receipts and artifacts, Command Center workflow drill-down/timeline, audit search, agent-job details, task budgets, DoD enforcement, architecture/context maps, hard budget stops, usage forwarding, workflow-linked agent logs, gate-decision projection and organization-level governed-LLM-call projection.

### Not verified in this assessment

- Local git fetch and python scripts/repository_state.py --base origin/main --validate.
- Local working-tree cleanliness, active local branch, ahead/behind counts, or local Alembic state.
- A full local test suite, a full installation certification, a real provider-backed factory run, or a DOR-on-DOR delivery.
- Runtime state on the target host (Forgejo, Redmine, workers, secrets, backup target, Bubblewrap non-root, firewall/reverse proxy and ports).

Accordingly, local preflight and host-level operational claims remain **UNKNOWN**. Green GitHub workflows are evidence for those workflow runs on this commit, not a substitute for the local preflight or a real factory run.

## 3. Phase-by-phase completion matrix

Status meanings:
- **VERIFIED** — the plan's stated outcome is directly demonstrated by current repository/CI/operational evidence.
- **PARTIAL** — relevant implementation exists, but one or more phase exit criteria are not demonstrated.
- **UNKNOWN** — available evidence is insufficient to classify the outcome.

| Plan area | Status | What is demonstrably in place | What still prevents closure |
|---|---|---|---|
| **A — Foundation and quality** | **PARTIAL** | Main CI, merge gate, security/CodeQL and Phase 7 workflows ran successfully on the assessed commit. Canonical migration head is recorded. | The complete A exit checklist has not been re-run against this exact main: locked-environment parity, full-suite evidence and two consecutive daily green runs, Ruff baseline behaviour, branch protection/check requirements and repository-state preflight need exact evidence. |
| **B — Requirements baseline** | **PARTIAL** | Requirements models, readiness/provenance foundations and governance/pipeline foundations exist in the repository. | No current evidence in this assessment proves the complete plan outcome: a free-text brief and an existing repository each reach a human-approved baseline through the GUI; change request → impact analysis → revised baseline is proven end-to-end. |
| **C — Mandate/requirements conformance** | **PARTIAL** | Requirement provenance/traceability components exist. Delivery certificates, artifact acceptance and workflow-linked records provide structural evidence links. | Structural traceability is not semantic satisfaction. The phase's bidirectional matrix, uncovered-requirement gate, unexplained-code classification, NFR-to-measurement checks and milestone blocking acceptance test are not demonstrated as a complete chain. |
| **D — Management and learning loop** | **UNKNOWN** | Governance roles, authority boundaries, task budgets, escalation and DoD controls exist. | No evidence here demonstrates the complete project-manager/quality-manager reporting flow, tolerance exception that stops work pending human decision, or approved/versioned lessons-to-house-rules loop. |
| **E — Agent statistics, selection and evaluation** | **PARTIAL** | Job records, usage forwarding, per-task token budgets, spend visibility and evaluation/statistics foundations exist. | The phase exit criterion is not met by budgets alone: no demonstrated role × model × task-type outcome dataset, evidence-based agent selection with confidence and rollback, fixed known-answer evaluation suite on prompt/model changes, or comparative DOR-vs-single-agent benchmark. |
| **F — Operations, security, backup and observability** | **PARTIAL** | Tenant-scoped queue/worker projections, persisted worker heartbeats, workflow correlation, event feed, execution receipts, agent-log integrity references, and a certified-demo installation procedure are present. | No host-level proof of restore drill, secret scan/configuration, Forgejo/Redmine/worker health and failure alert, non-root sandbox on target host, perimeter security review, or a complete upgrade drill. The demo procedure explicitly distinguishes installation certification from Golden Run success. |
| **G — Unified GUI** | **PARTIAL** | Command Center now includes workflow drill-down, evidence timeline, audit search, agent-job detail, worker freshness, execution filters/trends, budgets, DoD and gate decisions. | The full phase criterion is broader: navigation consolidation, endpoint coverage contract (zero genuinely planned endpoints), traceability/reports/tolerances/agent-statistics views, and a complete project-to-approved-milestone flow staying inside Command Center are not proven together. |
| **H — Integrated acceptance and self-development** | **UNKNOWN** | Focused tests and CI validate many individual components and slices. | No current evidence demonstrates the new acceptance flow required by H1, the mid-milestone change flow H2, a real DOR-on-DOR change by real coding workers H3, and an end-stage report satisfying A–G H4. Do not treat older acceptance tests as proof of the current production architecture. |
| **M1 — Controlled first run (parallel track)** | **UNKNOWN** | First-run readiness and worker execution components exist; the repository contains a demo-installation procedure. | No verified run record in this assessment proves the approved multi-provider first run completed on a certified installation. M1 remains a separate measurement track, not a substitute for phase acceptance. |

## 4. Current Command Center and evidence chain

The recent work materially improves operational visibility. The following are now present as implemented slices:

1. Persisted worker identity heartbeat and read-time freshness (fresh / stale / unknown).
2. Workflow-linked queue, execution receipts, artifact acceptances, delivery certificates and agent logs where the authoritative edge is written.
3. Workflow correlation projection and a combined Command Center timeline.
4. Authorized event feed with replay/filtering, audit search and agent-job detail.
5. Task budgets, usage-based escalation and a hard stop when declared spend is provably exhausted.
6. Fail-closed declared DoD checklists at task completion.
7. Gate decisions projected from the authoritative workflow snapshot.
8. Organization-grain governed LLM-call visibility with sensitive values/provenance/fencing token redacted.

These are not equivalent to a complete incident/evidence architecture. In particular, organization-level LLM-call projection is not a workflow edge, current gate-decision projection is not an append-only decision history, and old agent-log rows without an authoritative workflow edge are not retroactively joined by guessing.

## 5. Remaining critical gaps

### 5.1 Issue #343 — incident and evidence architecture

#343 remains open, but the code already contains a substantial first vertical slice. The earlier assessment understated what is implemented.

**Verified existing implementation:**
- `MilestoneRunner._run_suite_with_receipt()` captures a unique execution ID, before/after commit/tree/working-tree identity, runner/sandbox, command, timestamps, timeout, exit status and output digest/size.
- The first-run worker injects the registered backend's durable receipt recorder and refuses to start without it.
- `FactoryRunStore.append_execution_receipt()` stores the immutable receipt and creates an incident from a failed receipt in the same tenant-scoped transaction.
- Migrations 043/044 provide tenant-scoped incident, append-only transition, diagnosis and repair-assignment records with PostgreSQL RLS.
- Board-authorized lifecycle transitions are versioned; repair verification requires a recorded passed receipt and closes the incident in the same transaction.
- PR #423 adds a failed-tree binding to repair assignments, rejects a passing receipt for the original failed commit/tree, rejects candidate mutation and requires exit code zero for a passed receipt.

**Still open under #343:**
- A complete versioned envelope separating event, incident, evidence and diagnosis across all relevant runtime sources.
- An authoritative workflow edge from factory receipts/incidents into the pipeline correlation projection; current records are milestone-keyed.
- A durable, redacted output artifact reference and explicit retention/redaction policy; the receipt currently stores output digest/byte count.
- Distinct normalized timeout, rejected-execution and infrastructure-error outcomes.
- The exact repair-produced candidate is not yet persisted on the assignment; PR #423 only proves the verification candidate differs from the failed candidate and stayed unchanged during verification.
- Verifier-producer identity is still supplied as a label in the admin request, not proven from the authenticated execution/agent identity.
- Broader adversarial tests for cross-source correlation, spoofing, persistence failures, replay and evidence tampering.

The existing implementation must be extended in place. Do not introduce a parallel event bus, runner, incident database or observability platform.
### 5.2 Requirement-to-delivery closure

The DoD gate currently enforces declared checklists for task types. That is valuable, but it does not yet prove that every human-approved acceptance criterion was converted into a test and that every delivered change is semantically checked against the exact approved requirements revision. This is a phase B/C acceptance gap, not a reason to add another generic checklist.

### 5.3 Agent performance and selection

Budgets answer “how much was spent”; they do not answer “which provider/agent/prompt performs best for this role and task type”. Phase E requires measured outcomes, sample sufficiency, independent review results, repeatable benchmark tasks and a reversible selection decision.

### 5.4 Target installation and operational proof

docs/DEMO_INSTALLATION.md defines make demo-seed, make demo-preflight, make demo-up and make demo-certify. It explicitly says certification does not call the external model provider and is distinct from Golden Run success. Therefore the file is a procedure, not proof that the installation is certified or that a real task was delivered.

## 6. Documentation authority conflict to fix

There is a real instruction conflict:

- AGENTS.md says the binding completion plan is docs/plan/FAERDIGGOERELSESPLAN.md.
- That file labels itself **HISTORISK** and says it was replaced by docs/plan/FAERDIGGOERELSESPLAN_V3.md.
- The v3.0 document describes itself as the governing implementation plan and contains the A–H and M1 exit criteria.

This assessment uses v3.0 because the referenced v14 file explicitly says it is historical and replaced. A separate small documentation change should update AGENTS.md to point directly to v3.0 and state that the v14 file is historical. Until corrected, this remains a source-of-truth ambiguity for agents.

## 7. Recommended remaining work — in dependency order

This is the recommended execution order, not an authorization to bypass review or human approval.

1. **Close the status/evidence baseline.** Keep this matrix current against each merged PR and exact main SHA. First reconcile the plan reference in AGENTS.md.
2. **Finish the remaining #343 trust and correlation gaps.** Bind the repair-produced candidate and verifier to authoritative execution identities, connect the existing milestone receipts/incidents to the canonical workflow correlation, add durable redacted evidence references and normalized failure outcomes, then close the remaining adversarial tests. Extend the existing path; do not build a parallel platform.
3. **Close B/C acceptance gaps.** Deliver approved-baseline-to-test traceability and bidirectional requirement coverage, with fail-closed milestone acceptance.
4. **Close D/E.** Implement the human-governed management/learning loop and measured agent evaluation/selection; do not conflate budget reporting with performance evaluation.
5. **Close F/G operational and GUI criteria.** Run the documented certification and operational drills on the target host; finish only the missing Command Center/navigation/coverage views.
6. **Only after A–G evidence is complete, run H1/H2 and the real H3 DOR-on-DOR delivery.** Publish an end-stage report for H4. M1 can be run at its plan-defined trigger and reported separately.

## 8. Immediate next deliverable

The next engineering increment should not be a broad E2E test or another dashboard panel. It should be a code-level, evidence-backed review of the remaining #343 vertical slice against the current main, producing a narrow implementation plan with exact files, symbols, tests and trust boundaries. The design review required by #343 must precede implementation.

## 9. Validation record for this document

- Repository files read from GitHub default branch: AGENTS.md, docs/plan/FAERDIGGOERELSESPLAN_V3.md, docs/plan/FAERDIGGOERELSESPLAN.md, docs/CANONICAL_SYSTEM_SPECIFICATION.md, docs/ARCHITECTURE.md, docs/context_map.yaml, docs/CURRENT_STATE.json, docs/OBSERVABILITY_SOURCES.md, docs/DEMO_INSTALLATION.md, docs/plan/HUSREGLER_V1.md.
- GitHub commit and push-workflow state checked for 5773484.
- Open issue state checked for #343.
- **Not run:** local preflight, local tests, host certification, provider-backed run, H1–H4 acceptance.
- This is a documentation-only assessment. It does not change runtime code, migrations, governance or authority.
