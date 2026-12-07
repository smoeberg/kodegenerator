# 📚 Digital Organization Runtime (DOR) - Dokumentation

**Version:** 1.4.0

**Senest opdateret:** 6. december 2026

---

## 📍 Status (6. december 2026)

Den styrende plan er [docs/plan/FAERDIGGOERELSESPLAN_V3.md](docs/plan/FAERDIGGOERELSESPLAN_V3.md). [docs/plan/FAERDIGGOERELSESPLAN.md](docs/plan/FAERDIGGOERELSESPLAN.md) (v14) er det historiske forløb. [docs/ROADMAP.md](docs/ROADMAP.md) er fra september 2026 og er erstattet af planen; dens "Not started"-markeringer er forældede. GAP-status føres i [docs/plan/FASE_I_GAP_MATRIX.md](docs/plan/FASE_I_GAP_MATRIX.md) (46 VERIFIED / 4 PARTIAL).

- **Bygget:** rollekatalog med styregruppe og styringsroller, prompts som versionerede data, arkitektur- og kontraktråd, opgavekompiler og opgaveproducent, testdesigner, arbejder-adapter (Claude Code og Codex), pakkekontrol i fire led (faktakontrol, kodeauditør, sikkerhed, kontekstkontrollant), milestone-branches med styringsrollernes kontrol, statistik, backup uden for GitHub, Bubblewrap-sandkasse med ressourcegrænser, afstemning af eksterne sideeffekter og en evalueringssuite med 34 opgaver ([docs/plan/EVALUERING.md](docs/plan/EVALUERING.md)). Desuden: vedvarende bot-workspaces (`services/bot_workspace.py`), test discovery, Forgejo PR-status, fejlklassifikation (miljø/kode/agent), bot-til-bot handoff med forseglet evidens, orchestrator-stop af aktiv kørsel, samlet botkørselsvindue i GUI, central secrets-service, konfliktrapport med rebase-strategi, regressionssammenligning før/efter, destruktionsbeskyttelse af fabrikkens egne filer samt ejerskabs- og privilegiumodeller pr. bot med branch-claims.
- **Ikke bevist endnu:** at kæden udvikler software med de faktiske modeller. Første gennemløb ([docs/plan/FOERSTE_GENNEMLOEB.md](docs/plan/FOERSTE_GENNEMLOEB.md)) er ikke kørt, og DOR er endnu ikke tilsluttet evalueringssuiten som kandidat. Det er næste milepæl.
- **Ikke bygget:** projektleder-agenten, opdragskontrol og ændringsløb (trin 9–10), agentvalg ud fra statistik (trin 11) og den samlede GUI.

---

## 📌 Canonical architecture

The current Phase 4 target is **EIRA Brain & Workforce Control Plane**. The canonical specification is:

- [Phase 4 — EIRA Brain & Workforce Control Plane](docs/PHASE4_ARCHITECTURE.md)

This specification supersedes earlier Phase 4 concepts based on a generic conversation engine. Those concepts are historical and are not the implementation target.

### Phase 4 in one view (aligned with the repository)

```text
LibreChat / HTTP API (auth)
   │  Interactive surface — not the worker runtime
   ▼
EIRA Control Plane  (package: phase4/)
   ├── AI-1 Agent registry          phase4/agent_registry
   ├── AI-2 Context packets         phase4/context_packet
   ├── AI-3 Authority               phase4/authority  (HMAC VerifiedAuthorityGrant)
   ├── AI-4 Execution               phase4/execution  (grant-only + replay ledger)
   ├── Epistemic persistence        phase4/brain_persistence
   ├── Dialectical Council          phase4/council  (durable rounds + readiness)
   ├── Belief revision              phase4/epistemics
   ├── Anti-Tube adaptation         phase4/adaptation
   ├── Implementation agent         phase4/implementation_agent
   ├── Project audit                phase4/project_audit
   └── Verification / planner / …   phase4/verification, planner, …
           │
           ├─ Phase 5 work-product lifecycle    phase5/
           ├─ Phase 6 execution sandbox         phase6/
           └─ Phase 7 durable queue / workers   infrastructure/runtime/
```

**Canonical HTTP entrypoint:** `api/main.py` (health, auth, control_plane, workflows, implementation_agent).  
Every module in `api/endpoints/` is mounted in `api/main.py`; the legacy `tasks.py` router has been removed. `tests/test_router_inventory.py` fails if a router module exists without being mounted or explicitly listed with a reason — see [SECURITY.md](SECURITY.md).

The fundamental invariants are:

- **Agent ≠ Assignment ≠ Worker**
- **Context ≠ Knowledge** (`context_packet` vs `brain_persistence` / knowledge contracts)
- **Knowledge confirmation ≠ execution authority** (only `VerifiedAuthorityGrant` executes)
- **LibreChat ≠ autonomous worker runtime**
- **Phase 7 owns durable work execution and worker leases**
- **Phase 1–3 organization authority remains the multi-tenant API boundary**
- **AI-3 → AI-4 is fail-closed** (raw `AuthorityDecision` is not executable)
- **Council readiness ≠ authority** (`DecisionReadiness` must still pass AI-3)
- **Repeated identical failures force pivot** (Anti-Tube prevents blind retry)

### Authority and execution (implemented)

```text
AuthorityEngine.evaluate → AuthorityDecision (+ provenance)
        → VerifiedAuthorityGrant.from_decision (HMAC, TTL ≤ 5 min)
        → ExecutionEngine.execute(request, grant)
        → ExecutionReplayLedger claim (P4-01) → adapter
```

Details: [P4-00D security review](docs/phase4/P4_00D_SECURITY_REVIEW.md), [P4-01 replay ledger](docs/phase4/P4_01_REPLAY_LEDGER.md), [SECURITY.md](SECURITY.md).

---

## 📖 Introduktion

### Hvad er DOR?
**Digital Organization Runtime (DOR)** er et operativsystem for digitale organisationer, der gør det muligt at:
* Organisere AI-medarbejdere, roller og afdelinger som en traditionel virksomhed.
* Styre workflows, tasks og artefakter med versionering, godkendelser og historik.
* Integrere med LLM'er for at automatisere opgaver som kodegenerering, code review og dokumentation.
* Overvåge og spore alle handlinger med logging, metrics og tracing.

DOR er ikke et traditionelt multi-agent system. Det er en digital virksomhed, hvor:
* **Roller** er permanente organisatoriske definitioner.
* **Agenter** er persistente digitale medarbejderidentiteter.
* **Workers** er ephemeral compute og må ikke forveksles med agenter.
* **Artefakter** er versionerede og sporbare.
* **Workflows** er deterministiske og auditerbare.
* **Brain** vedligeholder organisationens epistemiske viden separat fra den kortvarige task context (`phase4/brain_persistence`).

### 🎯 Formål
DOR er designet til at:
* ✅ Strukturere AI-arbejde som en traditionel organisation.
* ✅ Automatisere softwareudvikling og senere andre domæner.
* ✅ Sikre kvalitet via governance, reviews og policies.
* ✅ Gøre systemet auditabelt med fuld historik og sporbarhed.
* ✅ Skalere horisontalt med elastiske workers.

---

## 🏗️ Arkitektur

DOR følger en lagdelt arkitektur med klare adskillelser mellem domain, application, infrastructure og interface.

| Lag / mappe | Ansvar |
|-------------|--------|
| `domain/` | Domæneobjekter og kontrakter |
| `phase4/` | EIRA control plane (authority, execution, agents, brain persistence) |
| `phase5/`–`phase6/` + `infrastructure/runtime/` | Work-product, sandbox, durable queue |
| `infrastructure/persistence/` | SQLAlchemy models, org-scoped repositories |
| `api/` | Canonical HTTP surface (`main.py`) |
| `runtime/` | Organization context, command/project runtimes |
| `tests/` | Phase-strukturerede tests (inkl. P4-00D adversarial) |

Yderligere: [docs/PHASE4_ARCHITECTURE.md](docs/PHASE4_ARCHITECTURE.md), [docs/plan/FAERDIGGOERELSESPLAN.md](docs/plan/FAERDIGGOERELSESPLAN.md) (gældende plan; [docs/ROADMAP.md](docs/ROADMAP.md) er historisk).

Fase 7 + Fase 8 (leveret 2026-08-30):
- [docs/RUNBOOKS.md](docs/RUNBOOKS.md) — drift-runbooks R-01–R-12 (on-/off-boarding, sikkerhed, restore, leverandørskift, staging, rollback, reconciliation).
- [docs/FIRE_DRILL.md](docs/FIRE_DRILL.md) — deploy-fiasko-fire drill (run `bash scripts/fire_drill.sh`).
- [ci/manifests/platform_skips.json](ci/manifests/platform_skips.json) — kontrolleret platform-skip-manifest for de tidligere 14 miljøfejl.
- [ci/release_candidate.py](ci/release_candidate.py) — release-candidate-evaluering fra alle CI-gates.
- [ci/staging/reconcile_cli.py](ci/staging/reconcile_cli.py) — staging-certificering og reconciliation (`certify`, `status`, `rollback`).

### Deployment and releases

The software-factory pipeline can build and push generated Docker images and
publish verified patches as governed GitHub pull requests. Configuration,
credential boundaries, payload examples, expected PR format, and troubleshooting
are documented in [Deployment and release operations](docs/DEPLOYMENT_AND_RELEASE.md).

Minimal deployment example:

```python
from execution.pipeline_executors import DeployExecutor

result = DeployExecutor().execute({
    "project_name": "orders-api",
    "environment": "staging",
    "target": "https://orders-staging.example.com",
    "files": [
        {"path": "Dockerfile", "content": "FROM python:3.12-slim\nCOPY . /app\n"},
        {"path": "app.py", "content": "print('ready')\n"},
    ],
})
```

### CI / release gate and operational runbooks (Fase 7 + Fase 8)

Promotion to `main` is governed by the reproducible production gate
([`.github/workflows/phase7.yml`](.github/workflows/phase7.yml)): Python
3.11/3.12, full pytest suite, branch coverage, Ruff, Bandit, dependency audit,
Alembic fresh install + upgrade, merge-gate, Bubblewrap, SDK tests with and
without proxy variables, and E2E on the dedicated integration runner. The 14
legacy environment failures are encoded as a controlled, versioned
platform-skip manifest
([`ci/manifests/platform_skips.json`](ci/manifests/platform_skips.json)) with
owner and reason; the release candidate is declared only when every gate is
green ([`ci/release_candidate.py`](ci/release_candidate.py)).

Operational runbooks for on-/off-boarding, database and container security
hardening, restore from backup, database / artifact-store / DNS vendor
switches, staging usage, staging rollback to a known digest, and
reconciliation of unknown PR / image / deployment status are in
[`docs/RUNBOOKS.md`](docs/RUNBOOKS.md). Staging certification is executed via
[`ci/staging/reconcile_cli.py`](ci/staging/reconcile_cli.py) (`certify`,
`status`, `rollback`), and the deploy-failure fire drill is run with
[`scripts/fire_drill.sh`](scripts/fire_drill.sh) (see
[`docs/FIRE_DRILL.md`](docs/FIRE_DRILL.md)).

---

## 📜 Changelog

* **1.4.0** (2026-08-30) – Reproducible CI + release-candidate gate (Fase 7: platform-skip manifest, branch coverage, Ruff, SDK proxy matrix, integration runner, release-candidate evaluation) and production operations tooling (Fase 8: drift-runbooks, staging certification/reconciliation CLI, deploy-failure fire drill).
* **1.3.0** (2026-08-27) – Durable dialectical Council runtime, content-addressed orchestrator turns, evidence-derived readiness and Anti-Tube preemption.
* **1.2.0** (2026-08-18) – README aligned to implemented control plane modules; SECURITY.md; P4-01 ledger overview; legacy API warning.
* **1.1.0** (2026-08-12) – Phase 4 redefined as EIRA Brain & Workforce Control Plane; LibreChat established as interaction surface.
* **1.0.0** (2026-08-03) – Initial DOR specification and architecture.
# Governed LLM proposals

Architecture, contract and test stages can optionally request schema-validated,
side-effect-free model proposals. Configuration, payloads, provenance and failure
behaviour are documented in [docs/GOVERNED_LLM.md](docs/GOVERNED_LLM.md).

Durable pipeline snapshots, migrations, worker recovery and cross-worker LLM
replay are documented in
[docs/PIPELINE_PERSISTENCE.md](docs/PIPELINE_PERSISTENCE.md).

Exactly-once coordination for Docker/deployment and pull-request side effects is
documented in
[docs/TERMINAL_SIDE_EFFECTS.md](docs/TERMINAL_SIDE_EFFECTS.md).
