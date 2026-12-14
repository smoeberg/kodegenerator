# DOR – Unified Incident & Evidence Architecture

**Status:** Draft for architecture review  
**Issue:** #343  
**Branch:** feature/343-incident-evidence-architecture  
**Scope:** Architecture and integration design only. No runtime implementation is authorized by this document.  
**Decision authority:** The human steering group under the current DOR governance model.

## 1. Executive summary

DOR already contains useful components for structured logging, factory run events, domain events, OpenTelemetry, execution audit, tenant-scoped persistence, durable queues and artifact storage. The architectural gap is not the absence of observability primitives. It is the absence of one verified chain connecting an observed failure to a durable incident, trustworthy evidence, a diagnosis and an independently verified resolution.

The design keeps existing event and telemetry mechanisms separate and introduces a shared incident/evidence contract and persistence boundary. It does not introduce another event bus, logging platform or tracing backend.

The central rule is:

> An agent may make a claim. Only evidence captured by trusted runtime components can establish what happened, and only an independent verifier can establish that a repair worked.

This document is intentionally a draft. It records code observations and proposes a direction, but leaves schema, migration and security decisions open until the complete persistence and runtime wiring review is finished.

## 2. Vocabulary and trust model

| Concept | Meaning | Authority |
|---|---|---|
| Event | A fact that a component reports as having happened | Source component; durability depends on its sink |
| Incident | A tracked problem or invariant violation requiring investigation or action | DOR incident service and authorized lifecycle transitions |
| Evidence | A captured, provenance-bound record or artifact supporting or refuting a claim | Trusted runtime/runner or identified human source |
| Diagnosis | A reasoned interpretation of available evidence | Agent or human; always marked as a claim with provenance |
| Verification | An independently executed check of a proposed repair against a precise candidate | Trusted verifier/runner, not the repair agent |

### Trust classes

1. **Trusted runtime facts:** authenticated principal, worker identity, execution result returned by an approved runner, commit/tree digest obtained by the runtime, database commit receipt.
2. **Captured but untrusted content:** stdout/stderr, exception text, test reports, webhook payloads and agent-produced files. These require bounds, redaction and provenance.
3. **Agent claims:** summaries, diagnoses, statements that tests passed, and proposed root causes. These are never promoted to trusted facts merely because they are structured or signed by an agent.
4. **Human decisions:** approvals, dismissals and governance decisions recorded with actor, authority, timestamp and reason.

## 3. Verified repository observations

The following observations were checked against the new branch, created from current main. They are code-level observations, not proof of production wiring or a complete test run.

| Component | Verified behaviour | Architectural implication |
|---|---|---|
| monitoring/logger.py | Configures structlog JSON output, merges contextvars and renders exception information. | Useful log formatter; no shared incident contract or central redaction policy is visible in this module. |
| execution/factory_events.py | Emits factory run events to file and API sinks; file path is scoped by an organization supplied to FileSink. | Reuse as a source/adapter, not as the authoritative incident store. |
| Factory FanoutSink | Sink exceptions are swallowed after writing a stderr diagnostic so the run continues. | Correct for best-effort telemetry; insufficient for a gate that requires durable evidence. |
| Factory ApiSink | Holds a bounded in-memory pending list; oldest entries are discarded when the configured maximum is exceeded. | Retry buffer is not durable evidence and can lose events under sustained failure. |
| Factory BoundSink | Merges bound context first and event fields second. | A caller-supplied event field can override bound context; tenant identity must not be trusted from this event map. |
| domain/event.py | Domain event has optional organization_id, correlation_id, causation_id, schema version and sequence. | Good correlation fields, but optional organization and model fields do not enforce identity or persistence. |
| runtime/event_bus.py | Stores events in an in-process list and calls subscribers synchronously. | Process-local dispatch/history, not durable incident evidence. |
| services/tenant_paths.py | Validates organization IDs and derives organization-specific directories. | Useful path isolation helper; authorization must be established before the organization ID is supplied. |
| services/tenant_manager.py | In-process tenant registry, API-key verification, quotas and workspace provisioning. | Not by itself the canonical durable tenant identity source for all runtime paths. |
| infrastructure/persistence/database.py | SQLAlchemy session helper can bind one organization and set transaction-local PostgreSQL dor.organization_id for RLS. | Existing tenant-aware persistence boundary should be reused. |
| infrastructure/runtime/queue.py | Database-backed queue rows include organization ID; queue instance is bound to one organization and applies tenant context when reading/writing. | Candidate for incident-processing work; queue is at-least-once, so consumers must be idempotent. |
| infrastructure/runtime/transactional_execution.py | Persists execution receipt and queue message in the same transaction; rejects organization mismatch between request and queue. | Useful precedent for atomic receipt plus dispatch. |
| infrastructure/runtime/outbox.py | Defines a transactional outbox contract with append/claim/mark-published. | Potential event publication integration; concrete persistence implementation and tenant enforcement still need verification. |
| infrastructure/runtime/artifacts.py | S3-compatible artifact port returns SHA-256 and size; retrieval checks the stored digest when metadata is present. | Candidate for large evidence blobs, but key immutability, tenant authorization and mandatory digest metadata are not guaranteed by this adapter alone. |
| monitoring/tracer.py | OpenTelemetry FastAPI instrumentation is opt-in via OTLP endpoint. | Trace IDs are useful correlation references, not durable evidence; worker/queue propagation remains to be verified. |
| phase6/execution/audit.py | Defines immutable execution audit event and structured logger; explicit NullAuditSink exists. | Good lifecycle event shape, but logger/no-op sink is not durable persistence. |
| phase6/execution/sandbox.py | Defines bounded execution spec, security context, outcome and result; optional audit sink emits lifecycle records. | Strong execution boundary; candidate identity, command provenance and evidence manifest need to be added/connected. |
| services/enterprise_audit.py | Hash-chained records and verification exist in an in-memory list; JSONL/SIEM exporters are separate. | Hash chaining is reusable logic, but the shown store is not a durable authoritative incident ledger. |
| docs/PIPELINE_PERSISTENCE.md | Documents organization-scoped SQL persistence, authenticated worker tenant binding, durable queue/snapshots and fail-closed unscoped registry lookups in demo/production. | Existing canonical database and organization-scoped worker model are the preferred foundation. |

### Important qualification

The repository contains more persistence and security code than the modules listed above. This first pass has not yet established every ORM model, migration, RLS policy, artifact-store deployment setting, API endpoint wiring, worker bootstrap path or CI test. The next design pass must verify these before choosing exact tables and migrations.

## 4. Architectural decision direction

### 4.1 Reuse the canonical database

**Proposal:** Store incident metadata, lifecycle transitions and evidence manifests in the existing SQLAlchemy/Alembic database, using the established organization-scoped session and repository patterns.

Do not create a second incident database.

Use the existing artifact-store port only for larger evidence payloads (for example, redacted test output or structured reports). Keep canonical metadata, digest, size, content type, provenance and tenant ownership in the database.

This is a direction, not yet a final ADR decision. It depends on confirming:
- canonical persistence model registration and migration conventions;
- applicable RLS policies and repository filtering;
- actual production artifact-store configuration and access policy;
- transaction and failure semantics for database rows plus object storage.

### 4.2 Separate mutable projection from append-only evidence

Proposed logical records:

- **Incident:** current status, severity, classification, deduplication fingerprint, tenant and links to workflow/run/task.
- **IncidentTransition:** append-only record of every state transition, including actor, authority, timestamp, reason and expected version.
- **EvidenceRecord:** append-only metadata for one captured item, including source, provenance, candidate/execution binding, digest and safe artifact reference.
- **DiagnosisRecord:** append-only agent/human assessment, explicitly labelled as hypothesis or conclusion and linked to the evidence it used.
- **VerificationRecord:** append-only result from an independent verifier, bound to the exact candidate and verification execution.

The Incident row is a queryable projection. The transition/evidence/diagnosis/verification records preserve history. Corrections add records; they do not rewrite historical evidence.

Use optimistic concurrency/version checks for incident transitions. The exact table layout and whether some records can reuse existing audit/task-execution tables remain open pending the full ORM audit.

### 4.3 No new event bus

Keep current mechanisms in their roles:

- domain event bus: domain-level notifications;
- factory events: live run progress and worker-side operational log;
- runtime queue/outbox: durable asynchronous work and publication;
- OpenTelemetry: diagnostic traces;
- audit: governance and security actions.

Adapters translate relevant source events into the shared incident contract. The incident service persists authoritative incident/evidence records. Live buses and traces may point to incident IDs but are not the source of truth.

### 4.4 Trustworthy tenant binding

The organization ID must be derived from a verified request principal or authenticated worker principal. It must not be accepted as authoritative from an event payload, agent output, queue payload or arbitrary header.

At the persistence boundary:
- bind each session to exactly one organization;
- apply the existing RLS context;
- include explicit organization filters in repositories;
- reject mismatches between principal, queue, execution and resource ownership;
- test both PostgreSQL RLS and SQLite repository filtering.

**Security caveat:** the existing PostgreSQL RLS helper sets a transaction-local custom GUC. This is useful defense-in-depth, but a custom GUC is not cryptographic proof of identity against a compromised application/database role that can set it arbitrarily. The threat model and database-role privileges must be reviewed; the application must authenticate the principal before setting the context.

## 5. Proposed contract (logical, not final schema)

A versioned incident envelope should carry the following fields where applicable:

| Field | Rule |
|---|---|
| schema_version | Required; explicit compatibility policy |
| event_id | Stable unique source-event ID |
| incident_id | Stable incident identity; absent only before incident creation |
| organization_id | Required for tenant-owned records; injected from trusted security context |
| correlation_id | Stable across one end-to-end run/workflow |
| causation_id | Parent event/action where known |
| actor_id, principal_id | Verified actor and authenticated principal, not agent-provided identity |
| project_id, workflow_id, task_id, run_id, worker_id, execution_id | Optional typed references |
| error_code, error_class, severity | Bounded machine-readable classification |
| occurred_at, observed_at | Source time and DOR capture time kept distinct |
| candidate | Repository identity, base commit, candidate commit/tree digest and dirty-state indicator |
| trace_id, span_id | Optional trace correlation references |
| idempotency_key | Required for retried ingestion |
| evidence_refs | Safe references to append-only evidence metadata |

Validation must reject missing trusted tenant identity, invalid IDs, unsupported schema versions, oversize payloads and mismatched execution/candidate identity. Unknown optional fields may be preserved only under a versioning policy; they must never override trusted fields.

## 6. Evidence model for test and execution results

A successful test claim is not evidence. The runner must produce a manifest from what it actually executed.

Minimum manifest fields:

- repository identity;
- base commit and exact candidate commit, or content digest for a dirty/uncommitted tree;
- runner and adapter identity/version;
- exact argv and working directory (with secret-bearing values removed);
- test command/tool and test-suite/version identifiers;
- start/end timestamps and timeout/resource limits;
- exit code and normalized outcome: succeeded, failed, timed_out, rejected or infrastructure_error;
- stdout/stderr/report references, byte counts and SHA-256 digests;
- environment fingerprint containing only approved non-secret facts;
- whether the candidate changed during or after the run.

Before accepting a verification result, the verifier must establish that the current candidate still matches the tested commit/tree digest. Any mutation invalidates the prior verification.

### Output handling

- Never persist environment secrets, tokens, credentials or full secret-bearing command arguments.
- Apply centralized redaction before evidence is exposed to agents, GUI users or logs.
- Keep bounded redacted output as the normal evidence artifact.
- If raw output retention is ever required, it needs a separate encrypted store, stricter capability, explicit retention and audited access; this is not part of the first slice.
- Preserve the original digest and byte count of the captured source where policy permits, while making clear whether the stored bytes are raw or redacted.

## 7. Incident lifecycle

Proposed states:

DETECTED → EVIDENCE_COLLECTED → DIAGNOSIS → REPAIR_PROPOSED → VERIFICATION → RESOLVED

Additional states:
- INSUFFICIENT_EVIDENCE: minimum evidence or trusted context is missing;
- BLOCKED: progress is stopped by an external dependency, authority or infrastructure issue;
- DISMISSED: authorized human decision that no action is required, with reason;
- REOPENED: a previously resolved incident recurs or its resolution is invalidated.

Rules:
1. Every transition is an append-only transition record and uses optimistic version checking.
2. Only trusted capture components can move an incident to EVIDENCE_COLLECTED.
3. Agent diagnoses remain hypotheses, even if multiple agents agree.
4. Repair proposal is not repair authorization; existing DOR authority and human approval rules remain in force.
5. Only an independent verifier may create a successful verification record.
6. RESOLVED requires a successful verification record bound to the current candidate and all required gates.
7. A new failure or candidate mutation can reopen/invalidate a prior resolution.
8. Missing evidence, failed persistence or untrusted tenant identity blocks any gate that depends on that evidence.

The exact transition graph, actor permissions and re-open rules require governance review.

## 8. First vertical slice

Target path:

authenticated factory run → runner execution → captured result manifest → normalized failure event → incident/evidence transaction → correlated logs/traces → diagnosis packet

Implementation should begin with one factory test-run path, not every event source.

1. Establish organization and actor from the authenticated worker principal.
2. Snapshot the exact candidate identity before execution.
3. Execute through the existing approved runner/sandbox.
4. Capture exit status, timeout/rejection, command identity and bounded output.
5. Re-check candidate identity after execution.
6. Redact and hash the evidence artifacts.
7. Persist incident, evidence and transition records in a tenant-bound transaction.
8. Publish follow-up work through the existing durable queue/outbox only after commit.
9. Build a diagnosis packet from persisted evidence, with agent claims clearly separated.
10. Verify the tenant cannot read any record or artifact belonging to another tenant.

The factory run log remains best-effort telemetry. A gate requiring durable evidence must consult the incident/evidence persistence result, not the success of emit().

## 9. Failure semantics

| Failure | Required behaviour |
|---|---|
| Factory log/API sink unavailable | Run may continue if policy permits; local diagnostic is emitted; do not claim durable evidence was recorded. |
| Incident/evidence database unavailable | Evidence-required gate fails closed or enters an explicit blocked state; never report success. |
| Artifact upload fails | Do not commit a manifest claiming the artifact exists; retry idempotently or mark evidence incomplete. |
| Queue/outbox publication fails after commit | Durable outbox/queue row remains recoverable; no duplicate incident/evidence on retry. |
| Duplicate source event | Idempotency key returns the existing result; no duplicate transition. |
| Out-of-order event | Preserve source timestamp and ingestion timestamp; reject invalid state transition or store as an unprocessed observation. |
| Tenant identity missing/mismatched | Reject before persistence and do not fall back to payload tenant ID. |
| Redaction cannot safely complete | Do not expose or persist the unredacted content through normal evidence paths. |
| Candidate changed after tests | Verification is stale and cannot resolve the incident. |

## 10. Required adversarial tests

- Tenant A cannot list, fetch, search, correlate or infer Tenant B incident/evidence/trace/artifact records.
- Spoofed organization IDs in event payload, queue payload, headers and agent output are rejected or ignored in favour of verified principal context.
- A queue worker cannot process a message under a different organization scope.
- Correlation and causation survive queue, worker, factory and execution boundaries.
- Secret canaries do not appear in normal logs, trace attributes, exception strings, GUI payloads or persisted redacted evidence.
- Duplicate, retried and out-of-order events are deterministic and idempotent.
- Database outage, artifact outage, disk full, timeout and partial write cannot be mistaken for successful evidence capture.
- Evidence manifest with a different commit/tree digest is rejected.
- Mutation after test invalidates verification.
- Tampering, truncation, deletion or reordering of append-only evidence/transition records is detected.
- A no-op audit sink cannot satisfy an evidence-required gate.
- An agent cannot transition an incident to verified or resolved.

## 11. Open questions before final ADR

1. Which existing SQLAlchemy models and repositories are canonical for execution receipts, artifact metadata, workflow/run state and audit records? Can any be extended without weakening their invariants?
2. Which concrete migrations enforce RLS on the queue, pipeline snapshots and related execution tables, and what are the policies' exact roles/privileges?
3. Is the production artifact store configured as S3-compatible immutable/versioned storage, and what tenant-level access control is enforced outside this adapter?
4. Which authenticated worker principal type is canonical for the factory run path, and where is it created/verified?
5. What is the actual CI workflow/gate set on current main, and which full test suites run on a PR?
6. Should incident creation be synchronous in the runner completion path, or should a durable outbox record be committed atomically with the execution receipt? This depends on the factory execution transaction boundary.

## 12. Work plan and approval gates

**Stage 1 – finish repository audit**
- map ORM models, repositories, migrations, RLS policies and artifact wiring;
- trace authenticated identity from API/worker bootstrap to factory and sandbox;
- map the exact test runner and CI workflows;
- update this document with file/symbol-level evidence.

**Stage 2 – finalize ADR**
- select schema and persistence reuse;
- define the exact incident state machine and authorization matrix;
- define contract versioning, redaction and retention;
- define transaction/outbox and artifact failure semantics;
- obtain independent architecture/security review and human approval.

**Stage 3 – implementation proposal**
- create a narrowly scoped vertical-slice implementation plan and tests;
- no automatic repair-agent code mutation until evidence capture and independent verification are proven.

No implementation is authorized by this draft. The human steering group decides whether the ADR and implementation proposal are approved.


## 13. Additional persistence and identity findings (verified follow-up)

A deeper review found an important existing capability that was not visible in the first module-only inventory: the factory already has a durable, tenant-scoped persistence path. This materially changes the reuse assessment.

### 13.1 Durable factory run records already exist

- infrastructure/persistence/factory_run_models.py defines FactoryMilestoneModel, FactoryEventModel, FactoryAgentLogModel and FactoryCommandModel.
- infrastructure/persistence/factory_run_store.py implements FactoryRunStore. append_events writes event batches inside a database transaction and returns database event IDs. list_events reads them using an explicit organization filter and a tenant-bound session.
- FactoryEventModel stores organization_id, milestone_id, occurred_at, recorded_at, source, kind, level, sprint, package, role, message and JSON data.
- put_agent_log stores content under the pair (organization_id, SHA-256 digest), verifies the digest before writing and verifies it again when reading. The current maximum agent-log entry is 32 MiB.
- FactoryRunStore bounds event data at 64 KiB and truncates oversized data to an excerpt; message is bounded to 4,000 characters.
- alembic/versions/037_factory_runs.py creates factory_milestones, factory_events and factory_agent_logs and enables/forces PostgreSQL RLS on all three.
- alembic/versions/038_factory_commands.py creates tenant-scoped factory commands and applies the same RLS policy.

This means factory events are not only local JSONL or best-effort API telemetry: the server-side FactoryRunStore is already a durable append path. It is still not an incident ledger or complete execution evidence model: the event schema has no first-class correlation/causation, source event ID/idempotency key, candidate digest or runner attestation; large event data is truncated; and the agent log's content hash proves byte integrity, not the truth of the agent's claims.

The existing database event table should therefore be evaluated as a reusable source/event history and possible integration point before proposing any new event table. Do not silently reinterpret its existing schema as the final incident/evidence contract.

### 13.2 Factory worker identity is already tenant-bound

- services/worker_identity.py defines WorkerPrincipal with organization_id, service_id, instance_id, capabilities and credential_version.
- WorkerIdentityStore stores a salted PBKDF2 credential hash in WorkerServiceIdentityModel, authenticates the worker and returns a tenant-bound principal.
- api/endpoints/factory_runs.py issues a short-lived factory-worker JWT containing organization, service, instance and credential version claims.
- The same endpoint validates that the token organization matches the organization in the route and rechecks that the identity is active and still has the factory.run capability.
- Only a factory worker can write milestone state, events and agent logs; an organization member can read; an organization admin controls factory commands.
- The factory event endpoint passes the authenticated caller identity to FactoryRunStore.append_events as the source.

This is a strong starting point for the first vertical slice. The next audit must still trace how the worker's local checkout/candidate identity is established and ensure the organization used by the local sink, API route and authenticated token cannot diverge.

### 13.3 Existing tenant RLS coverage is broader than initially inspected

- alembic/versions/015_core_tenant_rls.py enables and forces RLS for core tenant tables including domain_events and task_executions.
- alembic/versions/016_extended_tenant_rls.py adds pipeline, side-effect and council tables.
- alembic/versions/017_queue_replay_tenant_scope.py makes queue and replay identities organization-scoped and applies RLS.
- alembic/versions/024_worker_service_identities.py applies RLS to worker service identities.
- alembic/versions/037_factory_runs.py and 038_factory_commands.py apply RLS to the factory run tables.
- tests/infrastructure/test_tenant_rls.py verifies transaction-local tenant context, tenant rebinding rejection, migration policy generation and canonical session-scoping patterns.

The existing tests are useful, but they do not yet prove the requested end-to-end negative case across incident, factory event, agent log, trace and artifact references. The custom-GUC threat-model caveat in section 4.4 remains open.

### 13.4 CI evidence and documentation-only changes

The repository has both .github/workflows/ci.yml and .github/workflows/phase7.yml, plus .github/workflows/merge_gate.yml. The standard CI and Phase 7 workflows ignore documentation-only paths on pull_request; the merge gate still runs for pull requests and executes tests/test/. A documentation-only branch therefore does not automatically prove that the Phase 7 or full release-candidate gates ran. Record exactly which checks ran on the eventual PR rather than describing documentation changes as fully CI-verified.

### 13.5 Revised reuse conclusion

The first implementation slice should begin by testing whether FactoryRunStore, FactoryEventModel and FactoryAgentLogModel can be extended or adapted to carry the missing trusted provenance and correlation fields. A separate incident/evidence schema may still be justified for lifecycle and typed evidence records, but it must be justified against these existing durable factory tables and the canonical SQLAlchemy/Alembic patterns.

No new persistence table should be selected until this comparison is complete.


## 14. Candidate provenance and independent verification primitives (verified follow-up)

A further review found that candidate provenance and verification contracts already exist. These should be reused and connected to incident capture rather than recreated.

### 14.1 Immutable candidate-delivery contract

- domain/factory_work.py defines WorkPackage, CandidateDelivery and CandidateSelection as frozen dataclasses with canonical content fingerprints.
- CandidateDelivery carries organization_id, work_package_id and fingerprint, execution_id, assignment_id, base_sha, branch, head_sha, ordered commit_shas, patch_fingerprint, affected_paths and attestations.
- CandidateDelivery validates exact Git SHA values, requires the final commit SHA to equal head_sha, and fingerprints its content.
- infrastructure/persistence/factory_store.py persists candidate deliveries and selections in organization-scoped transactions. append_candidate verifies the referenced work package and its fingerprint; get_candidate recomputes and verifies the candidate fingerprint.
- alembic/versions/022_factory_work_candidates.py creates tenant-scoped package, candidate and selection tables, including candidate-to-package foreign key and uniqueness for organization/execution/head. It applies PostgreSQL RLS.
- tests/infrastructure/test_factory_store.py covers package replay, tenant scoping, candidate selection and durable candidate binding.

This is a strong source of candidate identity. However, CandidateDelivery.attestations is currently a tuple of strings. The contract does not itself prove that each named check ran, who ran it, which command/version ran, or what exact bytes were tested. Candidate identity is durable; the truth and provenance of its attestations still need independent verification.

### 14.2 Independent verification contracts already exist

- domain/verification.py defines Evidence, DeliveredProduct, VerificationCheck and VerificationResult. Evidence is bound to package, contract, dispatch and artifact fingerprints.
- services/verification_execution.py defines ExecutionBinding and CommandEvidenceAdapter. Commands are fixed in trusted application code, run with shell=False and a timeout, and converted into structured pass/fail Evidence.
- services/verification_execution_service.py runs configured evidence adapters and delegates the result to VerificationService.
- services/verification_service.py independently checks output permissions, required evidence classes (test, audit, security, architecture and provenance) and the evidence bindings. It does not rely on an LLM's PASS claim.
- The verification result itself has a deterministic fingerprint.

These are valuable primitives, but the inspected implementation leaves important gaps for incident-grade execution evidence:

1. ExecutionBinding contains package, contract, dispatch and artifact fingerprints, but no organization, candidate ID, candidate head SHA, runner identity or environment fingerprint.
2. Evidence contains no runner identity, actual command/version, start/end timestamps, exit code, timeout result, output digest or durable artifact reference.
3. CommandEvidenceAdapter captures stdout/stderr but does not persist or bind them into Evidence; it reduces execution to a pass/fail statement.
4. CommandEvidenceAdapter.execution_id is deterministic from adapter ID, kind and command, so repeated executions of the same command receive the same evidence ID rather than a unique run identity.
5. Timeout and process-start errors raise VerificationExecutionError rather than producing a normalized durable execution result.
6. provenance_adapter runs git rev-parse HEAD, but the generic adapter discards stdout. The resulting Evidence only says the command completed; it does not record or compare the actual commit SHA.
7. VerificationExecutionService returns an in-memory DeliveredProduct and VerificationResult; the inspected service does not persist the verification result or evidence manifest.

Therefore P3-20/P3-21 can provide independent deterministic verification logic, but they do not yet constitute the complete durable, candidate-bound evidence chain required by #343.

### 14.3 Integration and release already have a durable attestation chain

- domain/factory_integration.py defines immutable IntegrationPlan, IntegrationReceipt and ReleaseHandoff contracts. Plans bind repository, base SHA, candidate identities, required checks and an integration branch. Receipts bind the successful integration head and suite attestation.
- infrastructure/persistence/factory_integration_store.py persists plans and receipts in organization-scoped transactions, checks fingerprints, and validates a receipt against a completed terminal side effect and its result fingerprint.
- alembic/versions/023_factory_integration.py creates tenant-scoped integration plan and receipt tables with PostgreSQL RLS.
- services/delivery_evidence_gate.py verifies the durable integration receipt, plan, test attestation and VerifiedAuthorityGrant before deploy/release side effects. It derives patch and test results from the durable receipt rather than trusting caller-supplied values.
- tests/services/test_delivery_evidence_gate.py exercises forged payload, stale receipt, cross-tenant grant and missing handoff rejection.

This is an important existing pattern: immutable plans, durable receipts, fingerprints, side-effect reconciliation and authority binding. Incident resolution should follow the same evidence-derived pattern and must not bypass these delivery gates.

### 14.4 Revised first-slice direction

The best first slice is not a new generic test runner. It is an incident capture integration around one existing factory verification path, provided the runtime audit confirms that the relevant candidate and verification services are connected in production.

Target flow to validate:

WorkPackage → CandidateDelivery → actual verification execution → persisted execution manifest/evidence → PASS/FAIL VerificationResult → Incident/Evidence record when a failure or invariant violation occurs → independent re-verification after repair.

Use existing candidate and integration fingerprints as references. Extend the execution binding with a precise candidate identity and persist the actual run receipt. Do not treat the CandidateDelivery attestation strings or an in-memory VerificationResult as sufficient proof.

The repository audit must now establish whether the factory's live execution path calls the P3-20/P3-21 services or whether those services remain separate building blocks. The implementation design must connect the real path, not an attractive but unused abstraction.


## 15. Runtime wiring review: integration checks versus P3-20/P3-21 (verified follow-up)

The source review now distinguishes three different things that must not be conflated:

1. Candidate provenance and selection are durable domain/persistence contracts.
2. P3-20/P3-21 provide an independent verification API that creates in-memory evidence and a deterministic verification result.
3. Factory integration has a separate suite-execution path and persists an integration receipt consumed by the release evidence gate.

### 15.1 Factory integration executes its own suite runner

In `services/factory_integration_controller.py`:

- `FactoryIntegrationController` receives a `SuiteRunner` protocol in its constructor.
- `integrate()` validates the authority grant and the selected candidate against durable candidate/selection records, including the exact base SHA, head SHA and ordered commit ancestry.
- `_execute()` creates a detached Git worktree at the planned base, cherry-picks the selected candidate commits, and invokes `self._suite.run(path, plan.required_checks)`.
- The returned mapping is accepted when `status == "passed"`; the controller then publishes the integration branch and creates an immutable `IntegrationReceipt` containing the integration head and suite-attestation key/value pairs.
- `FactoryIntegrationStore` persists the receipt, and `DeliveryEvidenceGate` later checks the durable receipt and authority before release/deploy side effects.

The controller therefore has a durable integration-and-release attestation path. However, the suite result is a generic mapping, not a P3-21 `Evidence` collection or P3-20 `VerificationResult`. The receipt's suite attestation is not, by itself, the detailed execution manifest described in section 6.

The existing test `tests/services/test_factory_integration_controller.py` constructs the controller directly with a test `SuiteRunner`. This proves the controller's tested behaviour; it does not prove that the production factory runtime constructs and invokes this controller.

### 15.2 P3-20/P3-21 are a separate execution contract

The inspected `VerificationExecutionService.execute()`:

- builds an `ExecutionBinding` from dispatch package/contract/dispatch fingerprints and the delivered artifact fingerprint;
- runs the configured evidence adapters;
- appends the returned `Evidence` objects to the delivered product;
- calls `VerificationService.verify()`;
- returns the delivered product and verification result to its caller.

The inspected service has no persistence dependency and does not append a factory event, integration receipt, incident record or durable verification manifest. Its generic command adapter also discards stdout/stderr after process completion. The `provenance_adapter` therefore records only that `git rev-parse HEAD` exited successfully; the actual SHA output is not included in the resulting Evidence.

### 15.3 Runtime call-graph status: not yet proven

The direct source and test inspection above establishes the two distinct service contracts. It does **not** establish whether a higher-level production orchestrator connects them.

A repository-wide call-site search through the available GitHub code-search index returned no results for the relevant class and module names. That is an index/search limitation, not evidence that no call sites exist. No claim is made here that P3-20/P3-21 are definitely unused, nor that `FactoryIntegrationController` is definitely the production integration path.

The following runtime-wiring questions remain open and are now explicit blockers for the final ADR:

- Which production composition root constructs `FactoryIntegrationController`, and which concrete `SuiteRunner` is injected?
- Does the active factory execution/finish path call `VerificationExecutionService.execute()`? If so, where are its adapters configured and where is its result consumed?
- Does a successful P3-20 result gate candidate selection, integration, release or deployment, or is it currently only returned to a caller?
- Are factory worker execution IDs, WorkPackage/CandidateDelivery fingerprints and the integration plan fingerprint carried unchanged across these boundaries?
- Which durable record is authoritative when the P3-20 result and the integration suite receipt disagree?

Until these questions are answered from the actual composition root and call graph, the architecture must treat P3-20/P3-21 and factory integration as separate verified subsystems, not as one end-to-end verified pipeline.

### 15.4 Updated architectural conclusion

Do not replace the factory integration suite with P3-21, and do not assume P3-21 already gates release. First identify the live runtime composition. Then define one explicit hand-off contract that binds:

`organization + work_package + candidate_id + candidate_head/tree_digest + verification_run_id + verification_result_fingerprint + integration_plan_fingerprint`

The integration/release gate should accept only a durable, independently verifiable receipt for the exact candidate being integrated. A PASS for a dispatch/artifact pair must not silently authorize a different candidate head. A missing, stale, unpersisted or mismatched verification receipt must fail closed.

This is a wiring and contract gap, not a reason to introduce another runner, event bus or parallel verification platform.


## 16. Active first-run worker path: concrete composition root found (verified follow-up)

The previously open call-graph question can now be narrowed substantially. The repository's first-run worker CLI provides a concrete composition root:

- `execution/first_run.py::_follow()` imports `execution.factory_follow.follow`, creates a `FactoryApi`, and supplies a `build()` callback.
- That callback calls `build_runner(args.repo, args.organization, config)` and returns the resulting runner, coder and runner event sink.
- `build_runner()` constructs `execution.milestone.MilestoneRunner` with a `FactoryWorkspaceManager`, `PackageLine`, package control, `factory_backend(organization_id)` milestone/event stores and configured governance agents.
- `execution.factory_follow.follow()` claims authenticated worker commands and calls `execute()`; the `run_sprint` command invokes `MilestoneRunner.run_sprint()`, and the `finish` command invokes `MilestoneRunner.finish()`.

### 16.1 The active first-run test path is MilestoneRunner's own suite runner

In `execution/milestone.py`:

- `MilestoneRunner.__init__()` defaults `suite_runner` to `run_full_suite`.
- `run_full_suite()` runs pytest inside `execution.check_sandbox.run_isolated`, returning a dictionary with status, exit code, command, output and sandbox metadata.
- `run_sprint()` executes this suite against the integrated milestone candidate and emits `suite_started` / `suite_finished` factory events. The stored sprint result retains only selected fields such as status, exit code and ignored tests; event output is bounded through the factory event tail helper.
- `finish()` rebases the milestone onto the latest main, runs the same suite again, records the suite outcome and, on success, proceeds to the milestone review stages.
- `_milestone_stages()` builds its review packet with `factory_test_results: {"full_suite": "passed"}` after the suite has passed, then runs the level-2/context, architecture, product-owner and release-manager stages.

This is the concrete first-run worker's test-and-finish path. In the inspected composition, it does not call `VerificationExecutionService.execute()`, does not create P3-20 `VerificationResult` records, and does not route the run through `FactoryIntegrationController`. It uses its own `SuiteRunner` and the existing milestone state/event backend.

### 16.2 What this proves — and what it does not

This establishes that the documented first-run worker path has a separate test evidence implementation from P3-20/P3-21 and from the standalone FactoryIntegrationController path.

It does **not** prove that no other entry point in the repository uses P3-20/P3-21 or FactoryIntegrationController. It also does not establish that the milestone suite result is lost: the worker records milestone state and factory events through `factory_backend`, and the server has durable factory run event storage. The narrower and verified point is that the active first-run suite result is not represented as the P3-20/P3-21 typed Evidence/VerificationResult contract, and no durable, candidate-bound verification manifest is created by the inspected MilestoneRunner code.

The milestone suite result has useful provenance in its local result dictionary (command, exit code, sandbox and output), but the normal milestone state/event projection keeps a reduced subset. The exact full-output retention and transfer path must be audited separately before deciding whether to reuse the existing agent-log/artifact facilities.

### 16.3 Revised #343 implementation target

The first vertical slice should now target this concrete path rather than a hypothetical generic verification path:

`first_run worker → MilestoneRunner.run_sprint/finish → run_full_suite/check_sandbox → candidate-bound execution manifest → durable evidence receipt → incident capture on failure → independent re-verification after repair`

The implementation should preserve the existing sandbox, suite runner, factory event path, worker identity and milestone governance. P3-20/P3-21 may be adapted as the independent verifier only after its binding and persistence gaps are closed; it should not be assumed to be the current runner.

The standalone `FactoryIntegrationController` and `DeliveryEvidenceGate` remain relevant to their own integration/release path, but must not be described as the active first-run milestone finish path unless a separate composition root proves that connection.

**This is now a confirmed architectural finding:** DOR already has several good pieces, but the first-run factory currently has multiple distinct verification/evidence mechanisms. #343 must unify their trust contract and durable hand-offs, not add another runner or simply wire an unused service name into the code.


## 17. Active worker persistence and check-sandbox semantics (verified follow-up)

### 17.1 The first-run worker can persist milestone state and events in DOR

`execution/factory_backend.py::factory_backend()` has three modes:

- When running inside the DOR stack, it uses `FactoryRunStore` through `DbMilestoneStore` and `DbAgentLogStore`, and sends events to `FactoryRunStore.append_events`.
- When running as a registered external worker, it uses `ApiMilestoneStore`, `ApiAgentLogStore` and the authenticated factory API event sink.
- Without a registered worker API, it falls back to local file milestone/agent-log stores and a local event sink.

The first-run CLI's `follow` command requires `FactoryApi.from_environment()` to return a registered worker API before it starts. Therefore that command is designed to use the DOR-backed worker path, not the unregistered local fallback.

The database-backed milestone state is tenant-scoped, revision-checked and stored as JSON by `FactoryRunStore`. This means the final milestone review, including the suite result dictionary returned by `run_full_suite`, can be retained in the milestone state. The separate `FactoryEventModel` event stream remains bounded and is not a substitute for that state or for an execution manifest.

### 17.2 The check sandbox has strong isolation but a thin evidence contract

`execution/check_sandbox.py::run_isolated()`:

- defaults `DOR_CHECK_SANDBOX` to `required`;
- uses the Phase 6 Bubblewrap process adapter;
- fails closed when the sandbox is unavailable rather than silently running the untrusted check unsandboxed;
- rejects execution as root;
- configures no network, a restricted filesystem view, the checked-out worktree as the writable path, and CPU/time/memory/process/output/file-size/open-file limits;
- returns the command, exit code, bounded output and sandbox adapter identity;
- truncates captured output to an 8,000-character tail.

The explicit `off` mode is available for development/tests and runs the command unsandboxed; the result records `sandbox: none`. Production policy must ensure this mode cannot be selected accidentally for an evidence-required run.

A provenance limitation is visible in the current adapter boundary: `run_isolated` creates an `ExecutionSecurityContext` with the fixed values `organization_id="dor-factory"`, `principal_id="dor-factory"` and `actor_id="fact_check"`. This may be an internal sandbox identity rather than the authenticated tenant/worker identity, but the result does not carry a separate verified caller identity or candidate binding. The incident/evidence layer must preserve the real worker principal and organization from the outer authenticated execution context; it must not infer them from this sandbox context.

### 17.3 Updated evidence assessment — superseded by current implementation

The original finding above is now partly superseded by the implementation already present on the assessed main:

- `MilestoneRunner._run_suite_with_receipt()` creates a unique execution and receipt ID.
- It captures commit SHA, tree SHA and working-tree digests before and after the suite; a mutation forces the result to failed.
- The manifest records runner/sandbox identity, argv, start/end timestamps, timeout, status, exit code, output digest/byte count and ignored tests.
- `execution.first_run.build_runner()` passes the registered backend's `receipt_recorder` into `MilestoneRunner`; it refuses to start if durable receipt persistence is unavailable.
- `FactoryRunStore.append_execution_receipt()` validates and hashes the manifest, persists it in the existing tenant-scoped database, and creates a tenant-scoped incident for a failed receipt in the same transaction. If the receipt/incident transaction fails, the receipt is not accepted.
- The external worker writes through the authenticated factory-worker API; the database records the authenticated caller in `recorded_by`.

Therefore a durable, candidate-bound suite receipt and failed-receipt-to-incident path already exist. #343 must extend and harden this path, not recreate it.

Remaining evidence limitations:
- The manifest uses a fixed runner identifier and does not carry a structured runner build/environment fingerprint.
- Outcomes are normalized only to `passed` / `failed`; timeout, rejected execution and infrastructure failure are not distinct typed outcomes.
- The manifest stores output digest and byte count, but not a separately addressable, retained evidence artifact with explicit redaction/retention metadata.
- PR #427 adds an authoritative persisted `workflow_id` edge to execution receipts and derived incidents. The edge is copied from the tenant-scoped milestone state at receipt ingestion (never accepted from the receipt payload), retained on both records, and exposed through a read-only workflow evidence query. Legacy rows without a provable edge remain unlinked; no milestone-name join or guessed backfill is performed.
- The Command Center has not yet consumed the workflow-level projection; that GUI integration remains a follow-up slice.
- The receipt's `recorded_by` worker identity is persisted separately, but the selected verifier producer in the repair request is not yet cryptographically/authoritatively bound to the producer that executed the verification.

The remaining design work is to close those gaps while preserving the existing runner, sandbox, receipt store and tenant boundary.


## 18. Concrete check-sandbox evidence and fail-closed findings (verified follow-up)

Two implementation-level details in the active first-run test path need explicit treatment.

### 18.1 Sandbox identity projection — fixed before this assessment

The current `execution/milestone.py` emits `suite_finished` with `sandbox=suite.get("sandbox")`, matching the key returned by `execution.check_sandbox.run_isolated()`. The earlier `isolation` / `sandbox` key-mismatch finding is stale and is not an outstanding defect on the assessed main.

The regression surface should remain covered when this event contract changes, but this specific mismatch must not be carried forward as an open #343 task.

### 18.2 Explicit sandbox bypass — function-level guard is now present

The current `execution.check_sandbox.sandbox_mode()` rejects `DOR_CHECK_SANDBOX=off` unless `DOR_ENV` is explicitly one of `development`, `dev`, `test` or `testing`. Production, staging, unset and unrecognized environments are rejected at the function boundary.

`tests/execution/test_check_sandbox.py` covers the explicit test-mode allowance and rejects production, staging and unset environments. The old finding that the bypass was unrestricted is therefore stale on the assessed main.

Still required for #343/F4 is deployment-level evidence that production configuration cannot set a development `DOR_ENV` accidentally, and that the effective mode is visible in the persisted execution receipt. The current receipt records the sandbox adapter identifier (or `none` / `unavailable`), which is useful evidence; host certification remains separate.

### 18.3 Priority

The two earlier findings in sections 18.1 and 18.2 are not open runtime defects on the assessed main: the event projection uses the correct sandbox key, and the explicit bypass is restricted to development/test environments. Target-host configuration and certification remain separate operational proof.


## 19. Stale-candidate repair verification hardening (PR #423)

The code review found a concrete acceptance gap in the existing self-repair chain: a recorded passing receipt was checked for tenant (by lookup), milestone and stage, but not against the candidate that originally failed. Consequently, a passing receipt for the original failed commit/tree could be presented as evidence that a repair had succeeded. A passing status also was not required to agree with exit code zero and an unchanged worktree.

PR #423 closes this narrow gap:

- Repair assignments persist both the failed commit SHA and failed tree SHA; migration 050 backfills the tree SHA from the linked incident for existing assignments.
- A verification receipt must have status \`passed\`, exit code 0, and a valid candidate binding.
- The candidate commit, tree and working-tree digests must be unchanged throughout verification.
- Both the commit and tree must differ from the failed candidate.
- A receipt claiming \`passed\` is rejected at ingestion if its exit code is non-zero or its candidate changed during execution.
- Tests cover stale original-candidate evidence, changed candidate during verification, non-zero exit and a successful changed-candidate receipt through the API.

This proves that the verification receipt is not simply a passing rerun of the failed commit/tree and that the tested candidate did not mutate during the run. It does **not** yet prove that the receipt is for the exact candidate produced by the repair worker: the assignment does not persist an expected repair-candidate ID/head/tree. That hand-off must be added before claiming full candidate-to-verification identity.

This is one necessary hardening slice, not closure of #343. Remaining blockers include authoritative verifier-producer identity (the producer label is currently supplied in the admin request rather than proven from the execution identity), workflow correlation for the factory incident/receipt chain, durable redacted output artifact references, normalized infrastructure/timeout outcomes, and broader adversarial tests for replay, persistence failure and cross-source correlation. No automatic repair-agent code mutation is introduced by this PR.
