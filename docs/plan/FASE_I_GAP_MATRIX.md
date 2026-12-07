# DOR – fase I Gap-matrix: Agent Execution Infrastructure (50 GAP-punkter)

Kortlægning af gap-listen "Agent Execution Environment" mod repository'et.

**Klassifikationsmetode** (jf. `AGENTS.md`'s evidensmærker):
- **VERIFIED** — komponent fundet i koden i dag med filreference; dækker kravet.
- **PARTIAL** — komponent findes, men dækker ikke hele kravet (del + manglende del angivet).
- **MISSING** — ingen komponent fundet ved dagens søgning.

**Forbehold:** MISSING/PARTIAL er baseret på målrettet søgning (filstruktur +
dokusortering + nøgleordsgrep), ikke udtømmende audit. En klassifikation kan
skrue sig, når fase B's kravgrundlag spejder dybere. Ingen påstand om grønne
tests her — koden er klassificeret, ikke eksekveret.

**Hovedkonklusion:** DOR's største fase I-aktiver er allerede bygget —
`phase6/execution` (OS-sandbox med rlimits og netværks-allowlist),
`services/git_pr_publisher.py` (isolerede worktrees, signing, PR, aldrig merge),
`services/agent_log_store.py` (uforanderlige, content-addressed logs),
Work Queue med lease/retry, receipts, delivery certificates og merge-gate.
De ægte huller er: **persistente bot-workspaces, runtime/dependency-provisionering
i sandboxen, GitHub PR-status-konsum, konflikthåndtering, dynamisk testdiscovery,
regressionssammenligning, per-bot fil-/branch-ejerskabsregistrering, fuld
kørselsvindue i GUI og centraliseret secrets-styring.**

---

## 1. Eksekveringsmiljø

| ID | Funktion | Status | Eksisterende komponent / filref | Konkret opgave (hvis PARTIAL/MISSING) |
|---|---|---|---|---|
| GAP-01 | Isoleret workspace | VERIFIED | `services/bot_workspace.py` (`BotWorkspaceManager.ensure`/`release`: vedvarende worktree pr. (bot, projekt), genanvendt mellem leverancer, fail-closed validering); `services/git_pr_publisher.py:57`; `phase4/implementation_agent/patch_adapter.py` (isolated sandbox apply) | — |
| GAP-02 | Shell | PARTIAL | `phase4/implementation_agent/sandbox_tool_runner.py` (bridge til Phase 6-sandbox); `phase6/execution/process.py` (kører spec med limits) | Generel (men policy-styret) kommandokørsel ud over registrerede `TrustedToolSpec`s |
| GAP-03 | Git | VERIFIED | `git_pr_publisher.py` (fetch/branch/commit/push, signing); `patch_adapter.py` (isolated git context) | — |
| GAP-04 | Runtime | PARTIAL | Python forudinstallert i sandboxflowet | Node/Rust-provisionering pr. projektprofil i sandbox-spec |
| GAP-05 | Afhængigheder | PARTIAL | `requirements.lock` (hash-pinned) bruges i CI; `make test-ci` (A0) | Dependencies-install-trin inde i sandboxen før testkørsel |
| GAP-06 | Persistence | VERIFIED | `services/bot_workspace.py` (workspace overlever mellem kørsler og genoptages via fetch/reset/clean til eksakt base-sha); `phase4/brain_persistence/store.py`; `services/agent_log_store.py` | — |
| GAP-07 | Cleanup | VERIFIED | `git_pr_publisher.py:118` `cleanup_worktree(force)` | — |
| GAP-08 | Ressourcekontrol | VERIFIED | `phase6/execution/process.py:293-296` (RLIMIT_CPU/AS/NPROC + wall-time); `services/resource_governor.py` (rate limits LLM/system) | — |

## 2. GitHub-integration

| ID | Funktion | Status | Eksisterende komponent / filref | Konkret opgave |
|---|---|---|---|---|
| GAP-09 | Repository discovery | PARTIAL | `phase4/project_audit/collector.py`; `phase4/project_identity_bridge.py`; `dashboard/forgejo_integration.py` | Eksplicit repo-matching-regel (opdrag → repo) med validering |
| GAP-10 | Branch management | VERIFIED | `git_pr_publisher.py:102,205` (detached worktree fra base-sha; push_branch) | — |
| GAP-11 | Commit | VERIFIED | `git_pr_publisher.py:160` `stage_and_commit` + commit-signing; `infrastructure/persistence/worker_identity_models.py` | — |
| GAP-12 | Push | VERIFIED | `git_pr_publisher.py:205` `push_branch` | — |
| GAP-13 | Pull request | VERIFIED | `git_pr_publisher.py:234` `GitPRPublisher` (automatisk PR, fail-closed) | — |
| GAP-14 | PR-status | VERIFIED | `services/forgejo_pr_status.py` (checks/reviews/CI-resultater læst ind i kørselsrecorden); endpoint `api/endpoints/factory_runs.py` (`GET /forgejo/pr-status`); `GitHubAPIClientMixin` (i `git_pr_publisher.py`) | — |
| GAP-15 | Konflikthåndtering | VERIFIED | `execution/conflict_report.py` (konflikt indsamles i worktree før abort; berørte pakker fra write scopes; `rebuild_on_new_base`-strategi); `execution/milestone.py` (`integration_conflict`-event, `conflict_plan()` read-model) | — |
| GAP-16 | Merge-restriktion | VERIFIED | `git_pr_publisher.py` ("publisher never merges"); ruleset på `main` (required checks, human merge) | — |

## 3. Test og kvalitetssikring

| ID | Funktion | Status | Eksisterende komponent / filref | Konkret opgave |
|---|---|---|---|---|
| GAP-17 | Test discovery | VERIFIED | `services/test_discovery.py` (dynamisk testkommando-discovery pr. projekt); `patch_adapter.py:579` (pytest som `TrustedToolSpec`); `Makefile`/`pytest.ini` | — |
| GAP-18 | Test execution | VERIFIED | sandbox tool runner (`ToolKind.TEST`); `merge_gate.yml` (fuld suite) | — |
| GAP-19 | CI-paritet | VERIFIED | `make test-ci` (A0): `.venv-test-ci`, hash-pinned lock, git-isolering; `docs/TEST_ENVIRONMENT.md`, `docs/TEST_ENV_DIFF.md` | — |
| GAP-20 | Testresultater | VERIFIED | `services/agent_log_store.py` (uforanderlig, sha256 content-addressed: prompt, stream, diff, test-output); `factory_run_store.py` | — |
| GAP-21 | Regression | VERIFIED | `execution/regression_report.py` (samme suite på urørt base vs. efter patch; klassifikation regression/arvet/utilgængelig — aldrig en pass); `execution/worker_adapter.py` (doven baseline kun ved gate-fejl); rapport i agent_job/agent-log og `tests_finished`-event | — |
| GAP-22 | Coverage | VERIFIED | Branch coverage gate (`phase7.yml`); `.coveragerc` | — |
| GAP-23 | Static analysis | VERIFIED | Ruff baseline gate + mypy warning mode (A3, `docs/CI_GATES.md`); bandit + pip-audit (`ci.yml` security) | — |
| GAP-24 | Merge gate | VERIFIED | `scripts/ci_merge_gate.py` + `.github/workflows/merge_gate.yml`; required checks på `main` (ruleset 28548263) | — |

## 4. Bot- og agentstyring

| ID | Funktion | Status | Eksisterende komponent / filref | Konkret opgave |
|---|---|---|---|---|
| GAP-25 | Agent assignment | VERIFIED | `infrastructure/runtime/work_queue.py` (`claim_next_ready(worker_id, capabilities)`); `bot_catalog_store.py` | — |
| GAP-26 | Workspace isolation | VERIFIED | `services/bot_workspace.py` (ét workspace pr. (bot, projekt) — samtidige bots deler ikke state); OS-sandbox pr. eksekvering (`phase6/execution`) | — |
| GAP-27 | File ownership | VERIFIED | `BotOwnershipPolicy` i `phase4/agent_registry/bot_profiles.py` (allowed/denied paths med prefix-semantik; denied vinder; tom policy admiterer intet) persistert i `bot_catalog` (`bot_catalog_models.py`, migration 042, store round-trip) | — |
| GAP-28 | Branch ownership | VERIFIED | `services/branch_claims.py` (`BranchClaimRegistry`: én aktiv claim pr. work unit, kryds-bot-konflikt, branch-prefix, TTL med injicerbart ur, push-validering); work-queue lease pr. work unit | — |
| GAP-29 | Context persistence | VERIFIED | `phase4/brain_persistence/store.py`; `agent_log_store.py`; `phase4/execution/durable_ledger.py` | — |
| GAP-30 | Handoff | VERIFIED | `domain/handoff.py` (eksplicit bot-til-bot handoff-kontrakt med forseglet evidens) wiret i `execution/package_control.py`; `phase4/delivery_certificate.py`; `pipeline_state_store.py` | — |
| GAP-31 | Retry | VERIFIED | `infrastructure/runtime/work_queue_lease.py` (WQ-105: lease renewal, expiry recovery, fenced submission); `durable_ledger.py` (EMPTY→PENDING→SUCCEEDED/FAILED/ABANDONED) | — |
| GAP-32 | Stop controls | VERIFIED | `infrastructure/runtime/work_queue_stop.py` (orchestrator-udløst stop af aktiv bot-kørsel); `worker_loop.py` (graceful shutdown); `swarm_control_models.py` | — |
| GAP-33 | Human approval | VERIFIED | `infrastructure/persistence/artifact_acceptance_store.py`; `authority_repositories.py`; human-only merge (ruleset) | — |

## 5. Procesmonitorering

| ID | Funktion | Status | Eksisterende komponent / filref | Konkret opgave |
|---|---|---|---|---|
| GAP-34 | Execution status | VERIFIED | `api/endpoints/execution_overview.py`, `execution.py` | — |
| GAP-35 | Command monitoring | VERIFIED | `execution/command_feed.py` (read-model over milestone-events); `api/endpoints/factory_runs.py` (`GET …/command-feed`); GUI Kommandofeed-fane | — |
| GAP-36 | Live logs | VERIFIED | `api/endpoints/execution_realtime.py` (autentificeret websocket-stream) | — |
| GAP-37 | Duration | VERIFIED | `execution/command_feed.py` (varighed pr. agent-, test- og suitekommando); run-timeline (`kode sek`, `tests sek`) i GUI | — |
| GAP-38 | Resource monitoring | VERIFIED | `execution/resource_usage.py` (getrusage-delta + disk-walk); `execution/worker_adapter.py` (resources i agent_job, knyttet til execution_id); run-timeline-endpoint + GUI-kolonner (cpu/ram/disk) | — |
| GAP-39 | Error classification | VERIFIED | `services/error_classification.py` (systematisk klassifikator: miljø/kode/agent i produktkoden); `docs/TEST_ENV_DIFF.md` (metoden bevist i A0) | — |
| GAP-40 | Process history | VERIFIED | `factory_run_store.py` (milepæle, events, agentlogs); `llm_replay_store.py` | — |
| GAP-41 | Execution evidence | VERIFIED | Alembic `041_factory_execution_receipts`; `delivery_certificate.py`; `agent_log_store.py` (sha256) | — |
| GAP-42 | GUI integration | VERIFIED | `dashboard/factory_run_view.py` (samlet botkørsels-vindue: opgave → kommandoer → tests → commit/PR → branch, følgende hvert attempt end to end); `dashboard/` + `execution_realtime` | — |

## 6. Sikkerhed og rettigheder

| ID | Funktion | Status | Eksisterende komponent / filref | Konkret opgave |
|---|---|---|---|---|
| GAP-43 | Container isolation | VERIFIED | Bubblewrap-sandbox (`sandbox_tool_runner.py`, `process.py`); CI verificerer bwrap (`ci.yml`, `merge_gate.yml`) | — |
| GAP-44 | Secrets management | VERIFIED | `services/secrets.py` (`SecretsService`: forgejo/github/provider, hash-chained adgangs-audit, production fail-closed uden env-fallback); tokens krypteret i runtime settings (fernet); `GITHUB_TOKEN`/`GH_TOKEN` file-backed i produktion (`runtime_secrets.py`); GitHub-administration via `/api/v1/integrations/github/*` | — |
| GAP-45 | Least privilege | VERIFIED | `BotOwnershipPolicy` i `phase4/agent_registry/bot_profiles.py` (eksplicit privilegiumodel pr. bot: paths, netværks-allowlist, branch-prefix) registreret i `bot_catalog` (migration 042); sandbox-allowlists; netværks-allowlist | — |
| GAP-46 | Network policy | VERIFIED | `phase6/execution/sandbox.py:88-118` (`network_allowlist`, wildcard afvist); bwrap `--unshare-net` | — |
| GAP-47 | Filesystem restrictions | VERIFIED | `phase6/execution/filesystem.py` (policy-primitiver); `patch_adapter.py:221`; bwrap ro-bind `/` read-only | — |
| GAP-48 | Audit trail | VERIFIED | `phase6/execution/audit.py` + `audit_harness.py`; `agent_log_store.py`; execution receipts | — |
| GAP-49 | Human-controlled merge | VERIFIED | `git_pr_publisher.py` (merger aldrig); ruleset på `main` (krævet checks + human merge) | — |
| GAP-50 | Destruction protection | VERIFIED | `services/destruction_protection.py` (hård policy: runtime-DB, database-filer, secret-materiale, git-internals, CI/gates, kritiske filer, plan-dokumenter); håndhævet i `FactoryWorkspaceManager._validate_paths` — ingen write_scope kan tillade dem; `destruction_protection`-finding i fact_check | — |

---

## Samlet status

- **VERIFIED: 46** — Execution-miljøets sikre kerne, Git/PR-automation, test/resultater/evidens, work queue med retry, audit og merge-kontrol findes og er i drift (blandt andet bevist gennem fase A's CI-værn). D1-linjen (PR #366–#377) og D3-linjen (PR #378–#381) har desuden lukket workspace-persistens, ejerskabsregistre, handoff, stopkontrol, GUI-integration, secrets, konflikthåndtering, regressionssammenligning og destruktionsbeskyttelse.
- **PARTIAL: 4** — Resterende huller: runtime/dependencies-provisionering i sandbox (04–05), policy-styret generel kommandokørsel (02) og eksplicit repo-matching (09).
- **MISSING: 0** — Ingen af de 50 punkter er helt uden grundlag; alle har mindst en nabokomponent at bygge videre på.

## Prioritering (justeret efter kortlægningen)

Foreslåelsen (P0/P1/P2) holder, men matricen flytter tyngdepunktet:

1. **P0-kernen er VERIFIED.** Byg ikke nyt — brug `phase6/execution` +
   `git_pr_publisher` + work queue som fundamentslag. Det ændrer P0 til et
   **integrationsprojekt**: bot-catalog får workspace-, ownership- og
   privilegium-felter (GAP-01, 26–28, 45), og sandbox-spec får
   dependency/runtime-profil (GAP-04–05).
2. **P1's kritiske punkt er GAP-14/15** (PR-status tilbage ind i DOR +
   konflikthåndtering) — uden dem kan orchestrator ikke lukke loopen omkring
   en afleveret PR. GAP-17/21 (testdiscovery + regression) er forudsætningen
   for den selvstændige udviklingsloop.
3. **P2 startes med GAP-39+42** (fejlklassifikator + samlet kørselsvindue),
   da begge er forudsætninger for selvhelbredelses-loopen, og GAP-44/45
   (secrets + privilegiumodel) før botterne får skrivetokens til fjerntliggende
   repos.

## Den første ende-til-ende-test (afsnit 8) kortlagt mod eksisterende kode

| Trin | Dækning i dag |
|---|---|
| 1. Orchestrator modtager opgave | VERIFIED — work_queue + orchestrator engine |
| 2. Isoleret workspace | PARTIAL — worktree engangs; GAP-01/06 |
| 3. Fetch + branch | VERIFIED — git_pr_publisher |
| 4. Læse kode/dokumentation | PARTIAL — context_packet (`phase4/context_packet`); projektprofillæsning |
| 5. Afgrænset kodeændring | VERIFIED — patch_adapter (fail-closed apply) |
| 6. Køre testpakke | PARTIAL — pytest via TrustedToolSpec; GAP-17 (discovery) |
| 7. Resultater + logs med kørsels-ID | VERIFIED — agent_log_store + receipts |
| 8. Commit + PR | VERIFIED — git_pr_publisher (signing, fail-closed) |
| 9. Forløb i GUI | PARTIAL — GAP-35/37/42 |
| 10. Kontrolbot + human merge | VERIFIED — delivery verification + human-only merge |

**End-to-end-testen kan gennemføres uden nogen af de 50 punkter bygges færdigt
først** — den vil kunne køre på dagens VERIFIED-kerne med to suppleringer:
GAP-17 (testdiscovery) og GAP-01 (persistent workspace). Det anbefales som
fase I's første vertikale slice.

## Beslutninger (truffet af ejeren, 2026-12-02)

1. **fase I godkendt som selvstændig leverancestrækning — parallelt spor.**
   Projektchefens anbefaling, der nu gælder: fase I starter som *smalt
   parallelt spor* til fase B, fordi de to spor ikke deler filområder
   (fase B: `domain/requirements*`, kravdialog; fase I: `services/`,
   `infrastructure/`, `phase6/execution`). Sekventering ville kun give
   ventetid, ikke kvalitet.
2. **Bot 3 skriver fase I's kravgrundlag** (samme krav-sporbarhed som resten
   af DOR). Fase I's implementeringsslices starter, når Bot 3's tilhørende
   kravkladde er godkendt — jf. fase B's baseline-mekanik.
3. **Forgejo er primær integration for GAP-14/15** (PR-status ind i
   kørselsrecorden + konflikthåndtering). `GitHubAPIClientMixin` bevares som
   sekundær adapter bag den samme interne kontrakt — DOR skal ikke afhænge
   af én forge-leverandør.

### Fase I-leveranceplan (projektchefens forslag, udfoldes i bot-prompts)

| Slice | Str. | Indhold (GAP-punkter) | Kriterium |
|---|---|---|---|
| **D0** | S | fase I-kravgrundlag (Bot 3-kladde, beslutning 2) + Forgejo-kontrakten fæstnet (beslutning 3) | Godkendt kravkladde gennem fase B's dialog |
| **D1** | M | Første vertikale slice: persistente bot-workspaces (GAP-01/06) + dynamisk testdiscovery (GAP-17) + Forgejo PR-status ind i kørselsrecorden (GAP-14) | Den 10-trins ende-til-ende-test (afsnit 8) gennemført med kørsels-ID |
| **D2** | M | Ejerskabsregistre i bot_catalog + håndhævelse (GAP-26–28, 45), orchestrator-stop og handoff-kontrakt (GAP-30/32), fejlklassifikator (GAP-39) | Fire samtidige bots kan ikke overskrive hinanden; fejlet kørsel klassificeres automatisk |
| **D3** | L | Secrets-service (GAP-44), konflikthåndtering/rebase (GAP-15), regressionssammenligning (GAP-21), fuldt kørselsvindue i GUI (GAP-35/37/42), destruktionsbeskyttelse (GAP-50) | fase I-P1/P2-kriterierne; selvhelbredelses-loop kan åbnes |

**Sekvens i forhold til fase B/C:** D0 og D1 løber **parallelt med B1–B4**
(ingen filkollision; Bot 3 leverer kravkladder til begge spor). D2 starter,
når fase B's baseline er godkendt; fase C (Bot 4) forbliver afhængig af
fase B som i planen. fase I ændrer ikke fase A's arbejdsmodel: botten leverer
kladder, projektchefen udfører og verificerer — før en bot har shell, er
GAP-01–02 netop den infrastruktur, fase I bygger.
