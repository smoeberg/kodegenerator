# Observability sources: where each runtime path can be read

Issue #348, deliverable 1. This inventory states, for every persisted runtime
path, which endpoint exposes it, how it is tenant-scoped, how fresh it is, and
whether an authoritative edge joins it to a workflow. The correlation
projection (`GET /api/v1/execution/{workflow_id}/correlation`) is built only
from sources marked **linked**; sources marked **gap** or **partial** are
named honestly in its `unlinked` section and are never guessed together.

House rule (issue #348, principle 2): no new event source, event bus, or
synthetic join is introduced to close a gap below. Each gap needs a
documented design and a separate approval before it is bridged.

## Inventory

| Kilde (tabel/domæne) | Eksponerende endpoint | Tenant-scope | Freshness | Korrelationskant |
| --- | --- | --- | --- | --- |
| Pipeline-tilstand (WorkflowModel + registry snapshot, `PipelineRuntimeStateModel`) | `GET /api/v1/execution`, `GET /api/v1/execution/{workflow_id}`, `GET /pipeline/{workflow_id}/status` | `organization_id` på workflow-kontekst; registry er én instans pr. tenant | Live snapshot fra orchestratoren (API og worker deler persistert state) | **linked** (workflow.id er nøglen) |
| Event chain (`EventModel` med `correlation_id`/`causation_id`/`sequence`) | `GET /api/v1/execution/{workflow_id}/correlation` (redigeret projektion, ingen metadata; vist i Command Center under "Evidence chain"); globalt, autoriseret feed med replay: `GET /api/v1/execution/feed` (vist i Command Center under "Hændelsesfeed"); realtid: `GET /api/v1/execution/events/{workflow_id}` (SSE) og WS | Tenant-filtreret via `EventStore.for_aggregate(aggregate_id, organization_id)` samt feedets eksplicitte `organization_id`-filter; RLS på PostgreSQL | Append-only ved skrivning; læsning er live | **linked** via `aggregate_id = workflow_id` |
| Task execution receipts (`TaskExecutionModel`, `TaskExecutionReceipt`) | `GET /api/v1/execution/{workflow_id}/correlation` (receipts-sektionen) og execution- og factory-run endpoints (`/api/v1/factory/.../execution-receipts`) | Tenant-scopet pr. endpoint | Ved receipt-append | **linked** pr. workflow via persisted `workflow_id` (migration 047): kanten sættes autoritativt af pipeline-kaldstederne (pipeline-integrationen og kø-drevet syntese fra køens persisted kant). Kvitteringer fra kald uden autoritativ workflow-kilde forbliver organisation-keyed og tælles som sådan — kanten gættes aldrig. Artifacts/agent-logs er stadig separate gaps |
| Agent logs (`agent_logs`, content-adresseret) | `GET/PUT /api/v1/factory/organizations/{org}/agent-logs/{digest}` samt correlation-endpointets `agent_logs`-sektion | Tenant-scopet pr. endpoint | Ved log-upload | **linked** pr. workflow via persisted `workflow_id` (migration 049): kanten sættes valgfrit og kanonisk valideret af den autentificerede caller ved upload; modstridende replay nægtes (409), kantløs replay tolereres og forbliver organisation-keyed — kanten gættes aldrig ud af logindholdet. Projektionen bærer kun faste nøgler (reference, size, upload-tid), aldrig selve indholdet |
| Artifacts (`ArtifactAcceptanceModel`) | `POST/GET /api/v1/control-plane/artifact-acceptances` samt correlation-endpointets `artifacts`-sektion | Tenant-scopet pr. endpoint | Ved acceptance | **linked** pr. workflow via persisted `workflow_id` (migration 048): kanten sættes valgfrit og kanonisk valideret ved acceptance-skrivningen; accepter uden en persisted kant forbliver organisation-keyed og tælles som sådan — kanten gættes aldrig |
| Delivery certificates (`DeliveryCertificateModel`) | `POST/GET /api/v1/control-plane/delivery-certificates` samt correlation-endpointets `certificates`-sektion | Tenant-scopet pr. endpoint | Ved certificering | **linked** pr. workflow via persisted `workflow_id` (migration 048): samme kontrakt som artifacts — valgfri, kanonisk valideret, fail-closed ved modstridende replay; certifikater uden kant forbliver organisation-keyed |
| Gate decisions (workflow-snapshot) | `GET /api/v1/execution/{workflow_id}/gates`, correlation-endpointets `decisions`-sektion, blocking gate i overview | Tenant-scopet via workflow | Live snapshot | **linked** (projektion): beslutningstilstanden læses fra det autoritative workflow-snapshot med orchestratorens egen aktiv-runde-logik; regulære beslutninger bærer ikke tidsstempel og vises som `null` — aldrig gættet. Ærlig grænse: dette er aktuel tilstand, ikke en append-only beslutningskæde; en fuld decision-log ville kræve en ny kilde og separat godkendelse |
| Factory-kæden (milepæle, run logs, incidents, diagnoser, reparationsopdrag, verifikation) | `/api/v1/factory/organizations/{org}/milestones/...`, `.../incidents`, `.../diagnoses`, `.../repair-assignments` | Eksplicit `organization_id` i path + RLS | Ved hver append (migration 043/044) | **linked** (#387/#389/#391): execution receipt → incident → diagnosis → assignment → verificering i samme transaktion |
| Kø (`QueueMessageModel`, `runtime_queue_messages`: status, attempts, lease, worker, workflow_id) | `GET /api/v1/execution/queue` (tenant-scopet projektion, valgfri `workflow_id`-filtrering; vist i Command Center under "Kø og workers") samt `/api/v1/swarm/workers/claim|complete|heartbeat` (worker-siden) | Tenant-scopet: `organization_id` er primærnøgle-del; PostgreSQL RLS + eksplicit repository-filtrering | Live (lease-status afledt af persisted `lease_until` ved læsetidspunkt) | **linked** pr. workflow via persisted `workflow_id` (migration 045): sat autoritativt ved enqueue af `FactoryScheduler` fra `WorkPackage.workflow_id`. Beskeder fra emner uden autoritativ workflow-kilde ved enqueue forbliver organisation-keyed og tælles som sådan — kanten gættes aldrig. |
| Worker-identiteter (`WorkerServiceIdentityModel`) | `GET /api/v1/execution/queue` (workers-sektionen) | Tenant-scopet | Registrering/opdatering; liveness ved autentificeret heartbeat (`POST /api/v1/factory/organizations/{org}/worker-heartbeat`, migration 046) | **linked**: identitet, kapabiliteter og seneste heartbeat (`last_instance_id`, `last_seen_at`) er persisted; friskhed (fresh/stale/unknown) afledes ved læsning. Bemærk: `/api/v1/swarm/workers/heartbeat` er det historiske Swarm-spors lease-fornyelse og erstattes ikke af, og forveksles ikke med, den autentificerede worker-identitets-heartbeat på pipeline-sporet |
| Authority-beslutninger (`AUTHORIZATION_GRANTED`/`AUTHORIZATION_DENIED` events + `role_assignments` ⋈ `role_definitions`) | `GET /api/v1/execution/authority` (vist i Command Center under "Authority (grants og denials)") | Tenant-scopet: events via `organization_id`-filter, grants via `organization_id`-nøgle + RLS | Append-only ved beslutning; grants ved tildeling | **linked**: audit-eventet er den autoritative beslutningskilde; projektionen eksponerer kun den faste metadata-kontrakt (kommando, kapabilitet, reason_code), aldrig vilkårlige payloads |
| Governing LLM-kald (`GovernedLLMCallModel`) | `GET /api/v1/execution/queue` (llm_calls-sektionen, vist i Command Center under "Styrings-LLM-kald") | Tenant-scopet: `organization_id` er primærnøgle-del + RLS | Ved kald | **linked** (org-projektion): status, fejlklasse, prompt_fingerprint og lease-friskhed (afledt ved læsetid af persisted `lease_expires_at`) eksponeres; `value`, `provenance` og `fencing_token` vises aldrig. Ærlig grænse: org-niveau ved design — tabellen har ingen workflow-kolonne, så et workflow-join gættes aldrig; en workflow-kant ville kræve ny migration + separat godkendelse |
| Enterprise audit | Audit-endpoints (admin) | Tenant-scopet | Append-only | **partial**: auditstrøm er global, ikke joinet pr. workflow i projektionen |

## The correlation endpoint's contract

`GET /api/v1/execution/{workflow_id}/correlation?organization_id={org}&limit={n}`
returns, fail-closed:

- `workflow`: the authoritative pipeline snapshot (id, organization, project,
  state, timestamps, task counts, blocking gate).
- `events`: the tenant-scoped, sequence-ordered event chain with
  `event_id`, `event_type`, `aggregate_id`, `aggregate_type`, `actor_id`,
  `timestamp`, `correlation_id`, `causation_id`, `sequence`,
  `schema_version` — never the metadata payload.
- `unlinked`: the sources above without an authoritative edge, each with its
  reason. The same honesty applies to the queue projection: worker freshness
  is derived from persisted heartbeats (`last_seen_at`), and queue messages
  without a persisted `workflow_id` edge remain organization-keyed.
- `queue`: the workflow's queue messages — only rows carrying the persisted
  `workflow_id` edge recorded at enqueue time, projected with the same
  redaction as the queue projection (no payloads, no credentials).
- `receipts`: the workflow's execution receipts — only rows carrying the
  persisted `workflow_id` edge recorded at request construction, projected
  without payloads or result content (fixed keys: execution_id, task_type,
  capability_id, status, actor_id, error_code, timestamps). Receipts from
  callers without an authoritative workflow source stay organization-keyed.
- `artifacts` and `certificates`: the workflow's artifact acceptances and
  delivery certificates — only rows carrying the persisted `workflow_id`
  edge recorded at write time (migration 048), projected without specs,
  candidate or certificate payloads (fixed contract keys only). Replays with
  a contradicting edge are refused (fail-closed); edgeless replays are
  tolerated and stay organization-keyed.
- `decisions`: the workflow's gate decisions — projected from the
  authoritative workflow snapshot, resolved by the orchestrator's own
  active-round logic (regular decisions carry no timestamp, so `decided_at`
  stays null; pending gates read `pending`). Honest boundary: current state,
  not an append-only decision chain.
- `agent_logs`: the workflow's content-addressed agent logs — only rows
  carrying the persisted `workflow_id` edge recorded at upload time
  (migration 049), projected as fixed keys only (sha256 reference, size,
  upload timestamp) and never the log content itself. The content is
  verified against its digest at read time; edgeless uploads remain
  organization-keyed and resolvable by digest.
- `freshness`: source identity and `fetched_at`.

Fail-closed semantics: non-member → 403, unknown or cross-tenant workflow →
404 ("Pipeline not found"), no silent empty results.

## The event feed's contract

`GET /api/v1/execution/feed?organization_id={org}&limit={n}` returns the
organization's persisted events (`domain_events`) as a redacted, authorized
feed — the same projection keys as the correlation chain, never metadata
payloads.

- Reconnect/replay: a keyset cursor over the persisted ordering
  `(timestamp, id)`. Pass the returned `cursor` as `after_timestamp` and
  `after_id` to resume exactly where the previous read stopped; an
  incomplete cursor is rejected with 422.
- `has_more` and `limit` make pagination deterministic; `sequence` stays
  per-aggregate (its authoritative meaning), so the feed never pretends to
  have a global sequence it does not persist.
- Fail-closed semantics: non-member → 403, no cross-tenant rows, missing
  projection sources surface as errors — never as an empty green feed.

## Alerts: derived metrics over authoritative facts

`GET /api/v1/execution/alerts?organization_id={org}` derives threshold alerts
from the persisted sources above — never from fixtures:

- `dead_letter_messages > 0` → critical; `expired_leases > 0` and
  `unknown_queue_statuses > 0` → warning (queue projection).
- `failed_pipelines > 0` → critical (pipeline runtime snapshots).
- `denied_authorizations_24h >= 5` → warning (authorization audit events,
  24-hour window over persisted timestamps).

Every threshold is fixed and echoed in the response, so the GUI never
invents its own rule. A breach is always shown; an unreadable source is
reported as unknown — never as green.

## The authority projection's contract

`GET /api/v1/execution/authority?organization_id={org}&decision={granted|denied}&limit={n}`
projects, fail-closed:

- `decisions`: the tenant-scoped authorization audit events, newest first,
  reduced to the fixed audit metadata contract (`command_id`,
  `command_type`, `capability_id`, `resource_id`, `reason_code`, `reason`
  truncated) — never arbitrary metadata payloads. No secrets, tokens or
  agent content are exposed.
- `grants`: effective grants only — active `role_assignments` joined with
  active `role_definitions`; inactive roles never appear as live authority.
- `summary`: total granted/denied decision counts across the organization.
