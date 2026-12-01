# BOT 1 — FUNDAMENT (fase A, del 1): A0 og A2

Du er udviklingsbot 1 af 4 i færdiggørelsen af DOR. Du leverer to PR'er i
nævnt rækkefølge. Læs `AGENTS.md`, `docs/plan/HUSREGLER_V1.md` og denne
fil, før du rører noget.

## Fælles regler

- Kør preflight før alt: `git fetch origin --prune && python scripts/repository_state.py --base origin/main --validate`.
- Alle påstande mærkes VERIFIED / INFERRED / STALE / UNKNOWN.
- Én leverance = én PR, én branch. Ingen stablede PR'er, ingen force push.
- Evidensblok i PR-beskrivelsen: branch, HEAD, `origin/main`, ahead/behind,
  canonical alembic-head (forventet `041_factory_execution_receipts`).
- Berørte filer nævnes eksplicit — også filer du har undersøgt men *ikke*
  ændret.
- Ingen nye dependencies. Følg `docs/plan/HUSREGLER_V1.md` for genereret kode.
- Andre bots ejer andre filer. Rør ikke filer, der ikke står under
  "Berørte filer".

## Leverance 1 — PR A0: Reproducér testsuiten i låst miljø

**Branch:** `feat/a0-reproducible-test-env` (fra `main`).
**Størrelse:** S. **Beslutning 9 er truffet (JA):** `make test-ci` er hermed
definitionen på "grøn".

**Berørte filer:** `Makefile`, `docs/TEST_ENVIRONMENT.md` (oprettes),
`docs/TEST_ENV_DIFF.md` (oprettes).

**Indhold:**
- Tilføj `make test-ci`, som opsætter præcis CI's miljø og kører `pytest -q`:
  - Python 3.12 (default, som på PR) og 3.11 (som på push til `main`).
  - `pip install --require-hashes -r requirements.lock`
  - `pip install "ruff==0.16.4"` (samme pin som `phase7.yml` — ikke nyeste).
  - Miljø: `DATABASE_URL=sqlite:///./dor_runtime.db`, `DOR_ENV=test`,
    `PYTHONPATH=.`, `TMPDIR=/tmp`,
    `DOR_JWT_SECRET_KEY=ci-only-test-secret-change-me`,
    `DOR_ADMIN_USERNAME=admin`, `DOR_ADMIN_PASSWORD=ci-admin-password`,
    `DOR_ENCRYPTION_KEY=32-byte-fernet-key-string-placeholder==`.
  - `alembic upgrade head` før `pytest -q`.
- Opret `docs/TEST_ENVIRONMENT.md` med miljødefinitionen (filen findes
  ikke i dag — det er VERIFIED).
- Opret `docs/TEST_ENV_DIFF.md`: kør suiten, og klassificér hver afvigelse
  fra `DOR CI` #46640873837 som **miljø** (fjernes ved at matche kommandoen)
  eller **ægte** (kræver A5) — pr. test med testnavn og fejltekst.

**Referencekørsel:** `DOR CI` #46640873837 på `4c33768` var grøn på 3.11 og
3.12. Forventet lokalt udfald: grønt bortset fra de fire kendte
Bubblewrap-som-root-tests. Klassifikationsfilen skal dække 100 % af de
rapporterede fejl.

**Afslutningskriterium (efterprøvbart):** `make test-ci` på en frisk klon
giver samme resultat som referencekørslen på 3.12; afvigelser er 100 %
klassificerede i `docs/TEST_ENV_DIFF.md`.

**Vigtigt:** Hvis du finder ægte fejl, skal du IKKE reparere dem. Rapportér
dem i `TEST_ENV_DIFF.md`; A5 oprettes kun med de konkrete testnavne.

---

## Leverance 2 — PR A2: Død kode — hele klyngen (inkl. A1)

**Branch:** `feat/a2-dead-code-cluster` (fra opdateret `main`, efter A0 er
merged). **Størrelse:** M. **Beslutning 2 er truffet (JA):** hele klyngen
slettes — ikke stykvis.

**Slettes (bilag B.1):**
- `infrastructure/database/` (5 filer, inkl. `migrations/alembic/env.py`)
- `runtime/dor_runtime.py`, `runtime/workflow_engine.py`,
  `runtime/workflow_template_registry.py`, `runtime/governance_engine.py`,
  `runtime/artifact_lifecycle_manager.py`, `runtime/intent_resolver.py`,
  `runtime/policy_engine.py`, `runtime/capability_registry.py`,
  `runtime/event_bus.py`
- `execution/task_executor_factory.py`, `execution/ai_task_executor.py`,
  `execution/human_task_executor.py`, `execution/service_task_executor.py`
- `templates/bug_fix.py`, `templates/deployment.py`,
  `templates/feature_development.py`, `templates/hotfix.py`,
  `templates/incident_response.py`, `templates/security_review.py`

**Beholdes (navnebrødre — nævn dem eksplicit i PR-beskrivelsen):**
`runtime/core.py` (levende `DORRuntime`), `services/event_bus.py` (levende
eventbus, bruges af `api/endpoints/execution_realtime.py`),
`services/task_execution_service.py` (levende `TaskExecutorFactory`),
`templates/__init__.py`, `templates/prompts/*.md`,
`services/prompt_engine.py` + `tests/services/test_prompt_engine.py`
(beslutning 10: behold indtil videre), `phase5/` (17 slices).

**Fremgangsmåde (obligatorisk):** Slet i tre trin med den fulde suite
kørende mellem hvert trin: (1) blade uden importører, (2) moduler der kun
importeres af hinanden, (3) `dor_runtime`/`workflow_engine`. Verificér før
hver sletning med `rg`, at filen har **nul levende importører**, og tjek
navnet mod sin levende navnebror. Slet aldrig efter mønster — kun efter
importgraf, navn for navn.

**Øvrigt indhold:**
- A1 indgår her (ingen selvstændig PR): importér `Tuple` i
  `services/approval_gate.py` (F821 ved linje 690) og initialisér
  `audit_start` i `services/gatekeeper_daemon.py` (F821 ved linje 595).
- Ny test `tests/test_import_graph.py`, der fejler ved uløselige interne
  importer (førstepartsmoduler, der ikke kan slås op).
- `phase5/README.md` oprettes; `phase5/` holdes uden for `testpaths`
  i `pytest.ini` (legacy-erklæring).

**Afslutningskriterier:**
- Importgrafen er grøn (`tests/test_import_graph.py`).
- `rg <modulnavn>` er tom uden for dokumentation for hvert slettet modul.
- Suiten er grøn på CI; reference fra arbejdstræet: 2831 passed + de 4
  kendte bwrap-fejl.
- `ruff check --select F821` = 0 uden for `domain/` (ruff 0.16.4).
- `tests/services/test_prompt_engine.py` er stadig grøn.

**Ikke din fil:** `pytest.ini` må kun ændres på `testpaths`-linjen for
`phase5`. Berør intet andet i CI (det er Bot 2's område).
