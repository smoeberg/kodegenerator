# DOR – Færdiggørelsesplan v3.0

**Arbejdsplan for færdiggørelsen af DOR** · 1. december 2026 · Moeberg
Grundlag: *DOR – detaljeret plan for færdiggørelse* (1. dec 2026, fase A–H), fire kommentarer til planen samt Sørens efterprøvning af v2.0 (1. dec 2026, 16:50).
Efterprøvet mod `smoeberg/kodegenerator`, `main` = `4c33768`, alembic-head `041_factory_execution_receipts`.

---

## 0. Læsevejledning

Dette dokument **erstatter ikke** den detaljerede plans struktur. Det gør den til en arbejdsplan:

- Planens otte faser (A–H) og rækkefølgen ("fundamentet først") står uændret.
- De fire kommentarer er indarbejdet — men kun de påstande, der holder i forhold til repoet. Tre af kommentarernes centrale påstande er **gendrevet** ved efterprøvning, hvilket ændrer indholdet af fase A (§ 3).
- Hver leverance er nu defineret som en **PR med filer, test og afslutningskriterier** (§ 5), så planen kan omsættes direkte til arbejde i GitHub.
- Ejerens valg vedrørende første gennemløb er respekteret og gjort operationelt som et **parallelt spor** (§ 5.9) fremfor som en blokering.
- **v3.0 indarbejder Sørens efterprøvning af v2.0.** Elleve rettelser er ført ind; tre af dem ændrer arbejdet i fase A, fordi v2.0's A1, A2 og A6 byggede på fejl. Ændringerne er listet i § 0.1, så forskellen kan læses uden at sammenligne to dokumenter.

Dokumentet er tænkt som den styrende implementeringsplan. Når det er godkendt, markeres `docs/plan/FAERDIGGOERELSESPLAN.md` (v14) som historisk i samme PR, så udviklingsagenterne ikke præsenteres for to modstridende versioner.

### 0.1 Ændringer fra v2.0 til v3.0

| # | Emne | v2.0 sagde | Rettelse i v3.0 |
|---|---|---|---|
| 1 | A2's sletteliste | 5 manglende moduler + `infrastructure/database/`, `runtime/dor_runtime.py`, `runtime/workflow_engine.py` | Listen udvides med hele den døde klynge: `governance_engine`, `artifact_lifecycle_manager`, `intent_resolver`, `policy_engine`, `capability_registry`, `event_bus`, `task_executor_factory` og de tre task-executors (§ 5.1, bilag B) |
| 2 | `services/prompt_engine.py` | Skulle slettes som defekt | **Beholdes.** Den kan importeres (`ast_policy` står kun under `TYPE_CHECKING`) og har 25 grønne tests. Om den skal bruges i produktion, er et selvstændigt valg (beslutning 10) |
| 3 | `templates/` | `templates/*.py` (6) + `templates/__init__.py` slettes | Kun de seks `.py`-skabeloner og `runtime/workflow_template_registry.py` slettes. `templates/prompts/*.md` læses af `prompt_engine` og bliver |
| 4 | A1 | Otte rettelser i seks filer | Seks af dem lå i filer, A2 sletter. Kun **to** er reelle: `services/approval_gate.py:690` (`Tuple`) og `services/gatekeeper_daemon.py:595` (`audit_start`). De laves som to linjer i A2 |
| 5 | A6 | Krævede `DOR CI (3.11)` som påkrævet check | PR'er kører kun 3.12 i `ci.yml`. 3.11 ville låse `main` for alle PR'er. Kun checks, der faktisk kører på PR, gøres påkrævede |
| 6 | Ruff-version | 0.17.6 | CI pinner **0.16.4** (`phase7.yml:63`). A3's baseline bygges med 0.16.4 |
| 7 | `docs/TEST_ENVIRONMENT.md` | "Opdateres" | Filen findes ikke. A0 **opretter** den |
| 8 | Bilag A's stier | `execution/gatekeeper_daemon.py` | Filen ligger i `services/` |
| 9 | README | 3 forældede referencer | 2 (linje 48 og 114). Linje 155 linker til den eksisterende workflow-fil og er gyldig |
| 10 | Bølge 1–2 | A1 og A4 parallelt med A0 | Én kæde: A0 → A2 (inkl. A1) → A4 → A3 → A6. A1 som egen PR ville rette filer, A2 bagefter sletter |
| 11 | § 10 | Datoer (dag 1–10) | Rækkefølge uden datoer, som resten af dokumentet |

## 1. Grundlag og ejerens valg

### 1.1 Første gennemløb

Planen lyder: *"Første gennemløb er ikke en forudsætning for nogen fase."* Det er ejerens valg, og det fastholdes i denne plan.

Kommentar 3 og 4 anbefaler at gøre et tidligt gennemløb obligatorisk. Det gør vi ikke — men vi eliminerer den risiko, som anbefalingen forsøger at dække, på en måde, der ikke skaber en ny gate:

- Første gennemløb er placeret som **spor M1** med klare indgangskrav og et fast triggerpunkt (*når fase A er grøn*), og ikke som et afslutningskriterium for nogen fase.
- Fund fra M1 indgår som ændringsanmodninger via den eksisterende mekanisme, og M1 kan ikke blokere B, C eller D.
- Til gengæld må **ingen fase bygge oven på en leverancesti, der ikke er efterprøvet**. Derfor er fase A's test- og adfærdskriterier gjort skarpere, end de var i planen (§ 3.1).

### 1.2 Sådan er påstandene efterprøvet

| Metode | Omfang |
|---|---|
| GitHub API mod `main` | HEAD, branches, branch protection, åbne PR'er, workflow-filer, kørsler og job-trin |
| Kørselsinspektion | `DOR CI` #46640873837, `Merge Gate` #46640873790, `Phase 7 gates` #46640873623 (alle på `4c33768`) |
| Ruff 0.16.4 (CI's pin) | `ruff check --select F821` på hele repoet, herunder kontrol af de to resterende steder i `services/` |
| Sørens arbejdstræ | Fuld sletning af den døde klynge + komplet suite: **2831 bestået, 4 fejlet**, alle fire kendte Bubblewrap-som-root-fejl. Grundlaget for A2's udvidede liste |
| AST-importscan | Alle førstepartsmoduler: hvilke interne moduler kan ikke findes |
| Shallow klon | `4c33768`, 1.415 filer, 1.041 Python-filer |
| Ikke udført | Testsuiten er **ikke** kørt lokalt (miljøet er ikke reproduceret — netop derfor A0), og `athos` er ikke tilgængelig herfra |

Alt nedenstående er markeret i henhold til repoets egen konvention i `AGENTS.md`: VERIFIED, INFERRED, STALE eller UNKNOWN.

---

## 2. Verificeret status

| Påstand | Resultat | Betydning for planen |
|---|---|---|
| `main` = `4c33768`, head `041_factory_execution_receipts` | **VERIFIED** (`docs/CURRENT_STATE.json`, `git log`) | Udgangspunktet holder |
| Fuld testsuite kører på `main` | **VERIFIED** — `DOR CI` kørte *Run complete test suite* grønt på **Python 3.11 og 3.12** med `DOR_ENV=test` ved `4c33768` | Kommentar 2s påstand om, at "den fulde suite aldrig kører på `main`", er forkert. Se § 3.1 |
| "32 af 46 tests fejler med `DOR_ENV=test`" | **UNKNOWN / bestridt** af CI-evidensen | Kan ikke afvises, men skal **reproduceres før udbedring** → A0 |
| Fuld testsuite som gate på `main` | **VERIFIED** — findes allerede i `ci.yml` og `merge_gate.yml` (push til `main`) | Kommentar 2's tredje påbud er allerede opfyldt; det, der mangler, er en **daglig** kørsel og et værn om `known-good` |
| F821: 49 i alt, "8 reelle steder" | **VERIFIED** — 49 fund; 23 i `domain/`; 8 reelle steder i 6 filer; **6 af dem ligger i filer, A2 sletter**, så **to** står tilbage | A1 er ikke en fase: to linjer, lagt ind i A2 |
| CI-lint dækker næsten intet; ingen mypy | **VERIFIED** — `phase7.yml` kører ruff **0.16.4** på `ci/` + **én** testfil (`tests/test_platform_skip_manifest.py`); mypy findes ikke | A3 er nødvendig som beskrevet — men bygges på 0.16.4 |
| Branch protection på `main` | **VERIFIED: findes ikke** (`protected: false`) | A6 er reel og ukompliceret |
| `gui-api-coverage.json`: 16 planned | **VERIFIED** — 149 endpoints: 91 covered, 42 internal, 16 planned | G3's tal holder (planen og kommentar 2 er enige) |
| README peger på `phase7/` 3 steder | **VERIFIED, men 2** — linje 48 og 114; linje 155 peger på den *eksisterende* workflow-fil | Kommentar 2 har ret; planens "3" er upræcis |
| `DELIVERY_*`-filnavne er forkerte | **VERIFIED: planen har ret** — filerne hedder `docs/DELIVERY_CERTIFICATE.md` og `docs/DELIVERY_VERIFICATION_HANDOFF.md`; **intet filnavn i repoet indeholder `*`** | Kommentar 2's "otte bogstavelige stjerner" er gendrevet. Ingen omdøbning |
| Død kode: listen er større end to steder | **VERIFIED, men ikke 31 moduler** — 5 interne moduler kan ikke slås op, og dertil kommer en hel **klynge**, som godt kan importeres, men ikke har nogen levende importør (§ bilag B) | Beslutning 2 dækker hele listen, jf. § 3.2 |
| `services/prompt_engine.py` er defekt | **AFKRÆFTET** — `ast_policy` står kun under `TYPE_CHECKING` (linje 32–33), modulet importeres, og `tests/services/test_prompt_engine.py` har 25 grønne tests | Den er ubrugt, ikke i stykker. Separat valg (beslutning 10) |
| Navnekollisioner i den døde klynge | **VERIFIED** — `runtime/core.py` er den **levende** `DORRuntime` (`seed_data.py`, `cli/`, tests); `runtime/dor_runtime.py` er en død dublet med samme klassenavn. Samme mønster: `services/task_execution_service.py` (levende `TaskExecutorFactory`-protokol) over for `execution/task_executor_factory.py` (død) | A2 skal have værn mod at slette den forkerte af to filer med samme navn |
| Check-navne på `4c33768` | **VERIFIED** — `test (3.11)`, `test (3.12)`, `PostgreSQL migration graph`, `security`, `merge-gate`, `Ruff lint`, `Platform-skip manifest`, `Branch coverage gate`, `SDK proxy matrix (stripped/exported)`, `Integration runner (env-dependent suites)`, `Release candidate evaluation` | A6 kan kræve præcis de checks, der kører på PR |
| CI's `paths-ignore` | **VERIFIED** — `ci.yml` og `phase7.yml` springer hele workflowen over på PR'er, der kun rører `docs/**` og `**/*.md` | En påkrævet check ville aldrig rapportere på en dokumentations-PR, og PR'en ville stå fast på *Expected*. A6 skal løse det |
| Åben PR #354 (`feat/monitoring-incidents-gap-1-2`) | **VERIFIED** — 7 filer, +599/−41, tilføjer `alembic/versions/042_factory_incidents.py`, rører **ikke** `docs/CURRENT_STATE.json` | Vil fejle CI'ens canonical-head-trin. Skal placeres (beslutning 7) |
| `phase4/requirements_traceability.py`, `execution/statistics.py`, `execution/evaluation.py`, `domain/requirements_provenance.py` findes | **VERIFIED** | Fase C og E skal bygge videre på disse fremfor at genopfinde dem |
| `tests/conftest.py` sætter testmiljø | **VERIFIED, delvist** — sætter JWT-hemmelighed og admin-bruger, men **ikke** `DOR_ENV=test` | A4's ændring er stadig nødvendig, men er kun 5 linjer, ikke en hel fase |
| JWT dev-fallback | **VERIFIED** — `services/jwt_keyring.py:55` og `api/auth.py` falder tilbage uden for production | Gøres opt-in i A4 |
| Forgejo på athos :8181, Redmine-projektion, Bubblewrap som ikke-root, portene 8000/8501 | **UNKNOWN** herfra | Skal afprøves på athos, før de tælles som færdige (F4) |

**Bemærkning:** CodeQL-kørslen på `4c33768` er markeret som `skipped`, og check-navnet står uudfoldet som `Analyze (${{ matrix.language }})`. Sikkerhedsscanningen blev derfor ikke kørt på det commit, der er angivet i `known-good`-sporet, og workflowet ser ud til at have en fejl i navngivningen. Det hører hjemme i A6/F3. `security`-jobbet i `ci.yml` (Bandit + `pip-audit`) kørte derimod grønt og er den scanning, A6 kan kræve.

## 3. Rettelser til kommentarerne

Kommentarerne er værdifulde, men to af dem bygger på præmisser, der ikke holder. En plan, der følger dem uden videre, bliver dyrere end nødvendigt. Samme efterprøvning er herefter vendt mod v2.0 selv (§ 3.4).

### 3.1 "32 fejl vedbliver med `DOR_ENV=test`" — reproducér før du reparerer

CI kørte den **komplette** suite grønt på `main` ved `4c33768` for begge Python-versioner med `DOR_ENV=test` og `requirements.lock`. Forklaringen i kommentar 2 ("den fulde suite kører aldrig på `main`") er derfor forkert.

Det betyder ikke, at kommentaren er uden værdi. Det betyder, at de 32 fejl med overvejende sandsynlighed skyldes **afvigelser i det lokale miljø** (Python-version, ikke-låste pakker, manglende `bwrap`, manglende `DATABASE_URL`/alembic-opgradering, `TMPDIR`, arbejdsmappe) — eller at kørslen er foretaget på et andet commit end `4c33768`. Det kan dog også være ægte fejl, som CI's rækkefølge maskerer.

**Konsekvens:** Fase A starter med **A0: reproducér**. Først når en fejl er klassificeret som *ægte* i et låst miljø, bliver den til en A5-reparation. Det er billigere og mere korrekt end at basere en A5 på et uprøvet grundlag — og det bevarer planens princip om, at hvert afslutningskriterium kan efterprøves.

### 3.2 "31 ikke-importérbare moduler" — tallet er forkert, men klyngen er større, end jeg antog

Kommentaren tæller 31. Min scanning finder **5** interne moduler, der ikke kan slås op. Men det tal dækker kun den halve sandhed: dertil kommer en hel **klynge af moduler, der godt kan importeres, men som ingen levende kode importerer**. Den kan kun findes ved at slette og køre suiten, ikke ved at scanne.

Sørens arbejdstræ gør netop det: hele klyngen slettes, suiten køres, og resultatet er **2831 bestået og 4 fejlet** — alle fire de kendte Bubblewrap-som-root-fejl. Det er det stærkeste evidensstykke i hele materialet, fordi det er et negativt bevis: klyngen kan undværes.

Klyngen omfatter `runtime/governance_engine`, `artifact_lifecycle_manager`, `intent_resolver`, `policy_engine`, `capability_registry`, `event_bus`, samt `execution/task_executor_factory` og de tre task-executors. De to sidste peger på en vigtig detalje: `runtime/event_bus.py` er død, mens `services/event_bus.py` er **levende** og bruges af `api/endpoints/execution_realtime.py`. Samme mønster går igen med `runtime/core.py` (levende `DORRuntime`) over for `runtime/dor_runtime.py` (død dublet med samme klassenavn). Derfor skal A2 slette efter importgraf, navn for navn — ikke efter mønster.

Til gengæld tog jeg fejl om `services/prompt_engine.py`: dens `ast_policy`-import står kun under `TYPE_CHECKING`, modulet importeres fint, og dens 25 tests er grønne. Den er ubrugt, ikke i stykker, og hører derfor hjemme som et selvstændigt valg (beslutning 10) frem for i en slette-PR.

`phase5/` er fortsat en anden kategori: de 17 slices *kan* importeres, men kun via `sys.path`-hacks, og `pytest.ini` holder dem derfor ude af suiten.

**Konsekvens:** A2's kriterium er **"importgrafen er grøn for alle pakker, og `phase5` er eksplicit markeret som legacy"**, og slettelisten er den udvidede klynge i bilag B.

### 3.3 `DELIVERY_***`-fundet skal ikke "omgøres"

Kommentar 2 beder om, at planens afvisning omgøres. Det skal den ikke: der findes ingen fil med `*` i navnet. Til gengæld skal planens formulering præciseres, så den ikke lyder som en afvisning af et fund, men som en konstatering. Det gøres i A4 ved at tilføje en linje i `docs/TEST_ENVIRONMENT.md`, så spørgsmålet ikke opstår igen.

### 3.4 A6 må ikke låse `main`

`ci.yml` kører på pull requests kun Python **3.12**; 3.11 kører kun ved push til `main`, fordi release-evidensen kræver begge versioner (§ `python-version: fromJSON(...)`). Bliver `test (3.11)` en påkrævet check, venter hver PR evigt på en check, der aldrig starter.

Der er en fælde mere: `ci.yml` og `phase7.yml` har `paths-ignore` for `docs/**` og `**/*.md`. En PR, der kun ændrer dokumentation, får derfor **ingen** check-kørsel, og en påkrævet check ville stå på *Expected* i stedet for at bestå. Det rammer præcis de PR'er, denne plan selv består af.

**Konsekvens:** A6 gør kun disse checks påkrævede: `test (3.12)`, `PostgreSQL migration graph`, `security`, `merge-gate`, `Ruff lint` og `Platform-skip manifest` — alle verificeret som kørende på PR ved `4c33768`. 3.11 dækkes af den daglige kørsel på `main`. `paths-ignore` fjernes fra `ci.yml`, og de dyre jobs får i stedet en job-niveau-betingelse, så en dokumentations-PR stadig rapporterer grønt med det samme.

---

## 4. Principper

Planens principper fastholdes uændret (én PR pr. leverance, intet stabilt oven på et ustabilt fundament, ingen nye begreber uden beslutning, kun DOR beslutter). Fire tilføjes:

1. **Reproducér før du reparerer.** En fejl, der ikke kan genskabes i det låste miljø, er `UNKNOWN` — ikke en opgave.
2. **Ingen påstand uden dokumentation.** Hver PR-beskrivelse og hvert fasedokument bruger `AGENTS.md`'s fire mærker. "CI er grøn" er kun gyldigt med kørsels-id og commit.
3. **Ingen migration uden state-opdatering.** Enhver PR, der tilføjer en Alembic-revision, opdaterer `docs/CURRENT_STATE.json` og `docs/api-endpoint-inventory.json` i samme PR (PR #354 viser, hvad der ellers sker).
4. **`known-good` må kun sættes fra en grøn `main`-kørsel.** Tagget er en påstand om kvalitet og skal kunne spores til en kørsel.

## 5. Leveranceplan

Størrelse: **S** ≤ 1 dag, **M** 2–4 dage, **L** ≥ 1 uge. Alle PR'er går mod `main`; Søren merger.

### 5.1 Fase A — fundament og hygiejne (blokerer alt)

**Udførelsesrækkefølge: A0 → A2 (som indeholder A1) → A4 → A3 → A6.** A5 er betinget af A0. Rækkefølgen er ikke kosmetisk: A1 som egen PR ville rette otte steder, hvoraf seks ligger i filer, A2 bagefter sletter.

| PR | Titel | Berørte filer | Indhold | Test / kriterium | Str. |
|---|---|---|---|---|---|
| **A0** | Reproducér testsuiten i låst miljø | `Makefile`, `docs/TEST_ENVIRONMENT.md` *(oprettes)*, `docs/TEST_ENV_DIFF.md` *(oprettes)* | `make test-ci` opsætter præcis CI's miljø (`pip install --require-hashes -r requirements.lock`, `DATABASE_URL=sqlite:///./dor_runtime.db`, `DOR_ENV=test`, `PYTHONPATH=.`, `TMPDIR=/tmp`, `alembic upgrade head` først) og kører `pytest -q`. Standard er 3.12 som på PR; 3.11 som på push. Ruff 0.16.4, som CI pinner. Alle afvigelser klassificeres som *miljø* eller *ægte* med testnavn og fejltekst. En lille PR — ikke en fase | `make test-ci` på en frisk klon giver samme resultat som `DOR CI` #46640873837 på 3.12. Forventet udfald: grønt bortset fra de fire kendte Bubblewrap-som-root-tests. Klassifikationsfilen dækker 100 % af de rapporterede fejl | S |
| **A2** | Død kode: hele klyngen | Slettes: `infrastructure/database/` (5 filer inkl. `migrations/alembic/env.py`), `runtime/{dor_runtime,workflow_engine,workflow_template_registry,governance_engine,artifact_lifecycle_manager,intent_resolver,policy_engine,capability_registry,event_bus}.py`, `execution/{task_executor_factory,ai_task_executor,human_task_executor,service_task_executor}.py`, `templates/{bug_fix,deployment,feature_development,hotfix,incident_response,security_review}.py`. **Beholdes:** `templates/__init__.py`, `templates/prompts/*.md`, `services/prompt_engine.py` + dens test, `runtime/core.py`, `services/event_bus.py`, `services/task_execution_service.py`, `phase5/` | Slet i tre trin med suiten kørende mellem hvert: (1) blade uden importører, (2) moduler der kun importeres af hinanden, (3) `dor_runtime`/`workflow_engine`. Hver fil i listen skal have **nul** levende importører, verificeret med `rg`, og navnet skal tjekkes mod sin levende navnebror. Ny **importgraf-test** (`tests/test_import_graph.py`), der fejler ved uløselige interne importer. `phase5/` får `README.md` og holdes uden for `testpaths`. A1 indgår: `Tuple` importeres i `services/approval_gate.py`, og `audit_start` initialiseres i `services/gatekeeper_daemon.py:595` | Importgrafen er grøn; `rg` for hvert slettet modulnavn er tom uden for dokumentation; suiten er grøn på CI (2831 passed + de 4 kendte bwrap-fejl er reference fra arbejdstræet); `ruff check --select F821` = 0 uden for `domain/`; `tests/services/test_prompt_engine.py` stadig grøn | M |
| **A1** | *(indgår i A2)* | `services/approval_gate.py:690`, `services/gatekeeper_daemon.py:595` | De to resterende udefinerede navne. De øvrige seks steder lå i filer, A2 sletter, og forsvinder med dem — derfor ingen selvstændig PR | Se A2 | — |
| **A4** | Testmiljø og dokumentation | `tests/conftest.py`, `services/jwt_keyring.py`, `api/auth.py`, `README.md:48,114`, `docs/plan/FAERDIGGOERELSESPLAN.md`, `docs/CANONICAL_SYSTEM_SPECIFICATION.md`, `docs/TEST_ENVIRONMENT.md` | `DOR_ENV=test` som `setdefault` i conftest; JWT-dev-fallback kræver nu `DOR_ALLOW_DEV_JWT_FALLBACK=1`; README's **2** forældede `phase7/`-referencer rettes (workflow-linket på linje 155 er gyldigt); plan v14 markeres som historisk; projektbeskrivelsen opdateres; `docs/TEST_ENVIRONMENT.md` udvides med konstateringen om, at intet filnavn i repoet indeholder `*` | Hele suiten er grøn **uden** ekstra miljøvariabler ud over `make test-ci`; README har ingen døde links; fallback kan ikke aktiveres ved et uheld | S |
| **A3** | CI-gates | `ci/lint/ruff_baseline.json`, `scripts/ruff_baseline.py`, `.github/workflows/phase7.yml`, `docs/CI_GATES.md` | Ruff **0.16.4** (CI's pin, ikke nyeste) på hele kodebasen via baseline-fil, der **kun må skrumpe** (ruff har ingen indbygget baseline; derfor et lille sammenligningsscript). Regelsæt vælges eksplicit; `B008` undtages for FastAPI-endpoints (per-file ignore). Mypy i advarselstilstand på `execution/`, `domain/`, `services/`, gjort blokerende pakke for pakke. De 49 F821 i `domain/` ryddes med `TYPE_CHECKING`-importer | Gaten fejler ved et **bevidst indført** brud (efterprøves i PR'en); baselinen er versioneret med dato + commit; mypy-listen skrumper | L |
| **A5** | Adfærdsreparation *(betinget)* | Afgøres af A0 | **Kun** fejl, som A0 klassificerer som ægte. Kandidater fra kommentarerne: patch-materialisering (`VALUE = 2` efterlades som `1`), receipt-replay klassificeret som `conflict` i stedet for `succeeded`, milepælens valideringsrækkefølge, pakkekontrol-flowet. Hver reparation starter med en fejlende test, der genskaber fundet | De konkrete tests er røde før og grønne efter; A0's klassifikationsfil opdateres | M–L |
| **A6** | Branch protection og CI-vagt | GitHub-indstillinger (ikke filer), `.github/workflows/ci.yml` (daglig kørsel, `paths-ignore`) | `main` beskyttes: kræv PR, lineær historik, conversation resolution, ingen force push. Påkrævede checks: **kun dem, der kører på PR** — `test (3.12)`, `PostgreSQL migration graph`, `security`, `merge-gate`, `Ruff lint`, `Platform-skip manifest`. `paths-ignore` fjernes fra `ci.yml`, og de dyre jobs får en job-betingelse i stedet, så en dokumentations-PR rapporterer grønt med det samme. Daglig `schedule`-kørsel af den fulde suite på 3.11 **og** 3.12; fejl opretter en hændelse i indbakken (genbruger #353-mekanismen) | `GET /branches/main` viser `protected: true` med de seks checks; en PR der kun rører `docs/` bliver ikke hængende på *Expected*; en daglig kørsel findes og har kørt mindst én gang; `known-good` kan ikke sættes fra et rødt commit | S |

**Afslutningskriterier for fase A (skærpet):**
1. `make test-ci` er grøn, og forskellen til CI er forklaret linje for linje i `docs/TEST_ENV_DIFF.md`.
2. Ruff F821 = 0 uden for `domain/`; importgrafen er grøn.
3. Ruff-baselinen findes, er versionsstyret, bygget på 0.16.4 og har bevist, at den fanger nye fejl.
4. `main` er beskyttet, og den daglige kørsel har været grøn to gange i træk.
5. Ingen af punkterne hviler på en påstand uden tilhørende kørsels-id.

> A er stadig "fire små PR'er" i ånden: A0, A2 (med A1), A4 og A3 er arbejdet; A6 er en indstilling. A0 og A2 er tilføjet, fordi de er forudsætningen for, at kriterierne for A3–A4 giver mening. A5 findes kun, hvis A0 kræver det.

### 5.2 Fase B — kravgrundlaget

Mål: ethvert opdrag ender i en godkendt baseline, som validatoren accepterer — uanset om det starter som fritekst eller som et eksisterende repo.

| PR | Titel | Bygger på | Indhold | Test / kriterium |
|---|---|---|---|---|
| **B1** | Kravafklaring som dialog | `domain/requirements.py`, `domain/requirements_readiness.py`, `api/endpoints/requirements*.py`, kravvisningen i dashboardet | Prompt til `requirements_analyst` (godkendes efter beslutning 42): læser kladden, stiller afklaringsspørgsmål i GUI'en og skriver svarene ind som nye kravversioner. Udskudte spørgsmål (`deferred`) kræver berørte krav, ansvarlig og begrundelse — validatoren findes allerede | En kladde med tre åbne spørgsmål kan føres til "klar til godkendelse" gennem dialogen alene; et udskudt spørgsmål blokerer ikke stille |
| **B2** | Repo-analyse til kravspec | `phase4/requirements_traceability.py`, `domain/requirements_provenance.py`, `generation/` | For et eksisterende repo udleder en agent funktioner, grænseflader og kendte NFR'er til et **draft**, som styregruppen retter og godkender som baseline 1 | Et af de fire evalueringsrepoer i `config/evaluation/repos/` genererer et draft, hvor hvert krav har en kilde |
| **B2b** | Kravproveniens | `domain/requirements_provenance.py` | Hvert udledt krav bærer **kilde** (kode, test, dokumentation, menneske), **konfidens**, **status** (udledt → afklaret → godkendt) og **modstridende observationer**. AI-udledte krav kan aldrig stå som verificerede fakta. Vises i baseline-diffen | Et krav udledt af en fejlbehæftet implementation kan ses som `udledt`, og godkendelsen kan ikke arve dets status |
| **B3** | Strammere format | `domain/requirements_readiness.py`, `docs/schemas/` | Validatorens regler samles i et dokumenteret skema med versionsnummer; readiness-rapporten peger på konkret linje *og* regel; waivere vises i baseline-diffen med begrundelse og beslutningstager | En fixture med én waiver og én blokering giver to præcise linjehenvisninger |
| **B4** | Godkendelse af ændringsprompts | `config/role_process/catalog.v2.yaml`, promptfiler | De tre prompts (`architect/revise_architecture`, `contract_author/revise_contracts`, `task_producer/split_change`) forelægges styregruppen og sættes i drift (beslutning 1) | `take_change` kan køres ende-til-ende på en fixture; promptversionen fremgår af beslutningen |

**Afslutningskriterium:** Et fritekst-opdrag og et eksisterende repo går hver især fra input til godkendt baseline i GUI'en; et ændringsforslag går fra Redmine til ny baseline og ændret milepælsplan. Begge forløb er dækket af en end-to-end-test med fixtures.

### 5.3 Fase C — opdragskontrol

Mål: DOR kan påvise i **begge retninger**, at leverancen svarer til baselinen. Det er denne fase, der gør DOR til en fabrik fremfor en kodegenerator — og den skal bygge på det eksisterende, ikke ved siden af det.

| PR | Titel | Bygger på | Indhold | Test / kriterium |
|---|---|---|---|---|
| **C1** | Sporbarhedsmatrix | `phase4/requirements_traceability.py`, `infrastructure/persistence/requirements_traceability_store.py`, `api/endpoints/requirements_traceability.py` | Krav-id'er kobles til kontrakter, opgaver, commits og tests via det fælles id-navnerum. Matrixen genereres ved hver milepæl og gemmes som artefakt **med baseline-fingeraftryk og validatorversion** | Matrixen for en fixture-baseline indeholder alle fire led pr. krav og kan linkes til godkendelsen af beslutning 49 |
| **C2** | Fremadkontrol | C1 | Krav uden opgave, kontrakt eller grøn test markeres som uopfyldt; milepælsgaten afviser godkendelse, så længe der er uopfyldte krav uden waiver | Fixture med ét udækket krav blokerer milepælsgodkendelsen med krav-id og begrundelse |
| **C3** | Bagudkontrol | C1 | Kode og tests uden krav-id klassificeres **tredelt**: direkte kravdækning, afledt teknisk nødvendighed (med begrundelse) eller uforklaret. Kun sidstnævnte betragtes som et fund | Fixture med én uforklaret fil giver præcis ét fund; en infrastrukturfil med begrundelse giver nul |
| **C4** | NFR-kontrol | `domain/requirements_readiness.py` | Målbare kvalitetskrav (svartid, tilgængelighed, med enheder fra validatoren) kobles til konkrete målinger i testsuiten; waivere vises med begrundelse og beslutningstager | Et NFR uden måling blokerer; en måling over grænseværdien giver et fund med den målte værdi |
| **C5** | Visning | C1–C4, `dashboard/requirements_traceability.py` | Matrix og fund vises på milepælen og projiceres skrivebeskyttet til Redmine | GUI-visning og Redmine-projektion viser samme tal for samme milepæl |

**Afslutningskriterium:** En fixture-baseline med ét bevidst uafdækket krav og én uforklaret fil giver to konkrete fund; milepæls-gaten blokerer, indtil begge er afklaret.

### 5.4 Fase D — styring og erfaring

| PR | Titel | Indhold | Afhænger af |
|---|---|---|---|
| **D1** | Projektleder | Prompt til `project_manager`: planlæg sprints ud fra baseline og milepæl, følg fremdriften, skriv highlight-rapporter. Må styre **inden for** godkendte tolerancer | B |
| **D2** | Kvalitetsansvarlig | Prompt til `quality_manager`: før kvalitetsregister, vurder gate-resultater og opdragskontrol, indstil til godkendelse. Kan blokere ved definerede gate-fejl, kan **ikke** godkende egne indstillinger eller tilsidesætte styregruppen | C |
| **D3** | Rapporter | Highlight-, exception- og end-stage-rapporter som skabeloner, udfyldt ud fra DOR-data, vist i indbakken | D1 |
| **D4** | Tolerancer | Tolerancer for tid, omkostninger (tokens), kvalitet og omfang pr. projekt; overskridelse udløser en exception og **standser** fabrikken, indtil styregruppen har truffet en beslutning | D3 |
| **D5** | Regelsløjfe | Erfaringer fra afviste gates og ændringer foreslås som husregler i fire tilstande: *observeret → foreslået → afprøvet → godkendt*. Kun styregruppen kan flytte en regel til "godkendt", og reglerne versionsstyres i husregelregisteret (`docs/plan/HUSREGLER_V1.md` → v2) | D2 |

**Myndighedsmatrix (beslutning 3):** Projektlederen planlægger og styrer inden for rammerne; kvalitetsansvarlig kontrollerer og blokerer ved definerede fejl; styregruppen afgør undtagelser, uenigheder og godkendelser — altid, og ikke kun inden for tolerancen.

**Afslutningskriterium:** En kunstig toleranceoverskridelse i en testkørsel udløser en exception-rapport i indbakken og standser fabrikken; driften genoptages først efter styregruppens beslutning. En godkendt erfaring implementeres som en ny husregel med versionsnummer.

### 5.5 Fase E — agentstatistik, agentvalg og evaluering

| PR | Titel | Indhold |
|---|---|---|
| **E1** | Statistik i drift | Kvitteringerne fra #349 (`execution/statistics.py`) kobles til statistik pr. **rolle, model og opgavetype**: gate-gennemløb, revisioner, tokens, tid. Vises pr. projekt og samlet |
| **E2** | Agentvalg | Valgregel pr. rolle: fast model eller bedst målt inden for en omkostningsgrænse. Der lægges vægt på (1) kvalitet på den konkrete opgavetype, (2) antal opgaver og statistisk sikkerhed, (3) revisioner og ombygninger, (4) uafhængige kontrolresultater, (5) forbrug og gennemløbstid, (6) resultaternes aktualitet. Et modelskift er en logget beslutning og kan rulles tilbage |
| **E3** | DOR som kandidat | DOR implementerer `Candidate`-protokollen i `execution/evaluation.py`, så fabrikken kan køres mod samme opgavesuite som enkeltagenter — og vi kan måle, om fabrikken udkonkurrerer en enkelt agent |
| **E4** | Evalueringssuite | Fast opgavesæt med kendt facit, herunder ændringsopgaver mod en baseline; køres ved hvert prompt- og modelskift; resultatet gemmes som referencetal |
| **E5** | Leverandører | DeepSeek og Rool afprøves gennem samme suite, **før** de kan vælges i E2 |

**Afslutningskriterium:** Et promptskift udløser en suitekørsel, og resultatet vises ved siden af det forrige; agentvalget for én rolle kan ændres i GUI'en på baggrund af tallene og rulles tilbage.

### 5.6 Fase F — drift, sikkerhed, backup og observability

F er i høj grad en **integrations- og acceptfase**: `services/offsite_backup.py`, `services/runtime_secrets.py`, `monitoring/` og Bubblewrap-sandkassen er på plads. Det, der mangler, er beviset.

| PR | Titel | Indhold | Afslutningskriterium |
|---|---|---|---|
| **F1** | Backup og genskabelse | DB-dump ved hvert `known-good`-tag og dagligt, gemt uden for `athos`; kode ligger i GitHub og Forgejo. Genskabelse dækker DB, branches, milepælstilstand, agentlogs, kvitteringer og hemmelighedskonfiguration | En genskabelse på en tom maskine er gennemført og dokumenteret i `docs/FIRE_DRILL.md` med tidsforbrug |
| **F2** | Hemmeligheder | Alle nøgler (Forgejo, Redmine, modeller) indtastes kun i admin-GUI'en og gemmes krypteret; ingen nøgler i logs, env-filer eller agentarbejdsmapper. Skelnen mellem API-nøgler og de bootstrap-hemmeligheder, som installationen selv kræver, dokumenteres | En scanning af repo, logs og compose-filer finder ingen hemmeligheder; JWT uden dev-fallback i drift (følger A4) |
| **F3** | Observability | Struktureret log med pipeline-, projekt- og milepæls-id; health/readiness for Forgejo, Redmine og `factory-worker` samlet ét sted; alarm i indbakken ved fejlet mirror eller sync; visning i GUI'en: hvilken agent, hvilket projekt, hvilken opgave, hvilket trin, hvor længe, og hvorfor venter den | En stoppet Forgejo-container giver en synlig fejl og en indbakkehændelse inden for få minutter |
| **F4** | Sikkerhed | Branch protection (A6); Bubblewrap som **ikke-root** på `athos`; portene 8000/8501 bag login og rate-limit **plus** en egentlig sikkerhedsvurdering (TLS, reverse proxy, firewall, adgangsbegrænsning). Den midlertidige eksponering beskrives i `SECURITY.md` som en bevidst, tidsubestemt risiko | Sandkassetestene er grønne på `athos`; vurderingen er skrevet og godkendt; `SECURITY.md` nævner risikoen |
| **F5** | Opgradering | Dokumenteret procedure: pull, `alembic upgrade`, genstart af worker, verifikation med `scripts/repository_state.py` og `docs/CURRENT_STATE.json` | Proceduren er kørt én gang fra start til slut |

### 5.7 Fase G — samlet GUI

| PR | Titel | Indhold |
|---|---|---|
| **G1** | Command Center som primær arbejdsflade | Én forside pr. projekt: status, næste beslutning, åbne exceptions, seneste milepæl, aktive agentopgaver. Herfra skal man kunne gå direkte til projekt → agent/opgave/kontrol/beslutning. Bygger videre på `dashboard/command_center.py` — ikke en ny side. (#348; hænger sammen med #354) |
| **G2** | Oprydning i navigation | Alle faner gennemgås ud fra princippet "én entitet ét sted"; overflødige faner fjernes eller flettes sammen |
| **G3** | Dækningskontrakt | De 16 `planned` endpoints bygges **eller** nedgraderes til `internal` med en reel, dokumenteret begrundelse. Målet om 0 planned må ikke nås ved at omklassificere funktioner, som brugeren har brug for |
| **G4** | Nye visninger | Sporbarhedsmatrix, rapporter, tolerancer og agentstatistik (fra C–E) |
| **G5** | Teknologivalg | Styregruppen afgør, om Streamlit bevares i den endelige version. Anbefaling: **behold** til én færdig version; beslutningen må ikke forsinke G1–G4 |

**Afslutningskriterium:** Coverage-testen viser 0 planlagte, og et projekt kan føres fra oprettelse til godkendt milepæl uden at forlade Command Center-flowet.

### 5.8 Fase H — samlet test og selvudvikling

| PR | Titel | Indhold |
|---|---|---|
| **H1** | Samlet end-to-end-test | Ny, målrettet accepttest af den **aktuelle** produktionsarkitektur: krav, baseline, milepæl, kode, opgavekontrol, rapport og Forgejo-push, med mockede og deterministiske modelkald. `tests/acceptance/test_full_factory_pipeline_e2e.py` dækker et ældre forløb og skal ikke genbruges som dokumentation |
| **H2** | Ændringsforløb | Samme test med en ændringsanmodning midt i milepælen: konsekvensanalyse, `take_change`, ændringstilstand, ny baseline |
| **H3** | DOR på DOR | DOR's eget repo analyseres (B2), en lille reel ændring løses af fabrikken med rigtige kodeagenter, kontrolleres uafhængigt, testes samlet og afleveres som PR mod `main` |
| **H4** | Definition of Done | H1–H3 er grønne, og fase A–G's afslutningskriterier er opfyldt og registreret som end-stage-rapport i DOR |

Herefter sker videreudviklingen gennem DOR selv.

### 5.9 Parallelt spor M1 — kontrolleret første gennemløb

Hverken en fase, en gate eller en forudsætning.

- **Indgangskrav:** fase A er grøn (§ 5.1), og der foreligger en godkendt kravbaseline (B1/B3 er ikke nødvendige; husreglens kravspecifikation kan anvendes).
- **Omfang:** drejebogen i `docs/plan/FOERSTE_GENNEMLOEB.md` med korrekte modeller og den rollefordeling, der er angivet i `config/first_run/factory.yaml`.
- **Formål:** at se Claude Code, Codex og Mistral arbejde i den kæde, vi har designet — før vi bygger styringslag ovenpå.
- **Output:** fund, der fører til ændringsanmodninger. Ingen fund ændrer en faseplan uden en beslutning.
- **Trigger:** startes når A er grøn; helst parallelt med B1. Dette er et ønske om tempo, ikke et krav.

---

## 6. Rækkefølge, bølger og kritisk vej

| Bølge | Indhold | Kan starte uden nye beslutninger |
|---|---|---|
| 1 | A0 | Ja |
| 2 | A2 (inkl. A1's to rettelser), A4 | A2 kræver beslutning 2 |
| 3 | A3 | Ja |
| 4 | A6, og A5 hvis A0 kræver det | A6 kræver Sørens GitHub-adgang og beslutning 7 afklaret |
| 5 | B1, B2, B2b, **M1 starter** | B1 kræver beslutning 1 vedr. prompten |
| 6 | B3, B4 (beslutning 1), C1 | B4 kræver beslutning 1 |
| 7 | C2–C5, D1, D2 | Ja |
| 8 | D3–D5, E1, E2, F1, F2 | D4 kræver beslutning 4; E2 kræver beslutning 5 |
| 9 | E3–E5, F3–F5, G1–G3 | Ja (G5 venter) |
| 10 | G4, G5, H1–H4 | G5 kræver beslutning 6 |

A4 kan teknisk set løbe parallelt med A2, men holdes i bølge 2 efter den, fordi A2 fjerner filer, som A4's tests ellers ville referere til. A0 og A2 er de to PR'er, der skal lykkes først: A0 fordi den afgør, om der overhovedet er noget at reparere, og A2 fordi den fjerner det, der gør importgrafen uigennemsigtig.

**Kritisk vej:** A → B → C → H. D, E, F og G kan køre parallelt efter A, men **E skal være klar til G4**, og **F skal være klar før H**. G1 er den eneste GUI-leverance, der bør fremrykkes, da efterfølgende beslutninger træffes her.

Der sættes ingen datoer. Tempoet afhænger af, hvor hurtigt PR'erne merges.

---

## 7. Beslutningsark

De seks beslutninger fra planen, inklusiv anbefalinger og tilføjelser undervejs.

| # | Beslutning | Anbefaling | Senest før |
|---|---|---|---|
| 1 | Godkendelse af de tre ændringsprompts | Godkend efter promptreview; de er det sidste led i en kæde, der ellers er bygget | B4 afsluttes |
| 2 | Skal den døde klynge slettes? *(dækker også det tidligere beslutning 8)* | **Ja, hele klyngen** i bilag B — ikke stykvis. Beviset er Sørens arbejdstræ: 2831 bestået, 4 kendte fejl. `phase5` bevares som legacy med `README.md` uden for `testpaths`; ingen imports fra pakken | A2 |
| 3 | Hvem afgør uenighed mellem kvalitetsansvarlig og projektleder? | **Altid styregruppen.** Kvalitetsrollen kan blokere, men ikke træffe den endelige beslutning | D2 |
| 4 | Standardtolerancer pr. projekt | Defineres i én fælles projektprofil; startværdier sættes i D4's første PR og justeres efter E1's tal | D4 |
| 5 | DeepSeek og Rool i evalueringen? | **Ja, som kandidater** gennem E5 — ikke som automatisk produktionsvalg | E2 |
| 6 | Bevares Streamlit? | **Ja** til én færdig version; spørgsmålet genåbnes ikke før H | G5 |
| **7** | **Hvad sker der med PR #354?** *(ny)* | Rebasér efter fase A og brug `042_factory_incidents` som nyt kanonisk head **i samme PR**, inkl. opdatering af `docs/CURRENT_STATE.json` og `docs/api-endpoint-inventory.json`. Alternativt lukkes den og genåbnes som to mindre PR'er | Inden A6 (ellers vil den være rød ved siden af en beskyttet `main`) |
| **8** | *Skal `phase5`-slices bevares?* | **Indgår i beslutning 2.** Bevares som legacy uden for `testpaths`, med en `phase5/README.md`, der forklarer hvorfor | A2 |
| **9** | **Er `make test-ci` definitionen på "grøn"?** *(ny)* | **Ja.** Ellers kan to personer køre samme suite og få to forskellige resultater | A0 |
| **10** | **Skal `services/prompt_engine.py` og `templates/prompts/*.md` bevares?** *(ny)* | **Ja, indtil videre.** Den er ikke defekt (25 grønne tests), men heller ikke i brug i produktion. Beslutningen er ikke en del af A2; den tages når G2 rydder op i, hvad der faktisk kalder promptlaget | Ikke blokerende |
| **11** | **Skal AEI-spor omdøbes til fase I?** *(ny)* | **Ja.** Kollisionen med planens fasebrev D er fjernet: gap-matrix-filen hedder nu `docs/plan/FASE_I_GAP_MATRIX.md`, og leverancestrækningerne læses som fase I D1/D2/D3. Nye beslutningsnumre fortsætter herfra | Afgjort 2026-12-06 |
| **12** | **Aktiveres CodeQL?** *(ny)* | **Ja:** repo-variabel `CODEQL_ENABLED=true` + notits i `SECURITY.md` om at grøn CI med CodeQL sprunget over ikke er fuld sikkerhedsvalidering | Afgjort 2026-12-06 |
| **13** | **Oprydning — rester af beslutning 8?** *(ny)* | **Ja:** branches `crt`, `pr292`, `t1` og `docs/completion-plan` slettes; issue #353 (incidents fra fejlede execution receipts) **bevares** som aktivt arbejde | Afgjort 2026-12-06 |

---

## 8. Definition of Done for hver PR

1. **Én leverance**, én PR, ingen stablede PR'er, ingen force push.
2. PR-beskrivelsen indeholder evidensblok: branch, HEAD, `origin/main`, ahead/behind, canonical alembic-head (`AGENTS.md`'s preflight).
3. Berørte filer og stier er nævnt eksplicit — herunder også filer, der *ikke* er ændret, men som er blevet undersøgt.
4. Test er tilføjet eller ændret. En fejlrettelse uden en test, der dækker den relevante linje, betragtes ikke som færdig.
5. Afslutningskriteriet er formuleret således, at en anden kan efterprøve det med en kommando.
6. CI er grøn på begge Python-versioner. Migration medfører state-opdatering.
7. Søren merger.

## 9. Risici

| Risiko | Sandsynlighed | Modforholdsregel |
|---|---|---|
| Den lokale suite-afvigelse maskerer ægte fejl — eller omvendt: vi reparerer miljøstøj | Høj | A0 før A5; klassifikation pr. test |
| Kryds-PR-drift ved `known-good` | Middel | A6's daglige kørsel + regel om kun at tagge fra grøn `main` |
| A2 sletter en levende fil, fordi to filer deler navn (`runtime/core.py` vs `runtime/dor_runtime.py`, `services/event_bus.py` vs `runtime/event_bus.py`) | Høj | Slet i tre trin med suiten kørende mellem; hver fil skal have nul levende importører, og navnebrødrene nævnes eksplicit i PR-beskrivelsen |
| A6 låser `main` for PR'er | Middel | Kun PR-kørende checks gøres påkrævede; `paths-ignore` løses med job-betingelser; efterprøves med en dokumentations-PR |
| A3 vokser til en ugelang oprydning | Middel | Baseline, der kun skrumper; `B008` undtages; mypy pakke for pakke |
| Fase G vokser og blokerer H | Middel | G1 først som tynd slice; G3 må nedgradere aggressivt, men begrundet; G5 udskydes |
| "Styring før bevis" (kommentar 3's hovedindvending) | Middel | M1 starter efter A; E1 tages i bølge 6 i stedet for til sidst |
| PR #354's `042`-head kolliderer med en beskyttet `main` | Høj | Beslutning 7, inden A6 |
| `athos`-antagelser (Forgejo, Redmine, bwrap ikke-root, porte) er forkerte | Ukendt | F4 verificerer tidligt; alt hvad der ikke er set, står som UNKNOWN |
| To sandheder i dokumentationen | Middel | A4 mærker v14 som historisk; denne plan er styrende |

---

## 10. Rækkefølgen frem mod en lukket fase A

Ingen datoer — kun rækkefølge, som resten af dokumentet.

1. **Først:** Beslutning 2 (hele klyngen) og beslutning 9 (`make test-ci`). A0's PR oprettes.
2. **Derefter:** A2 med den udvidede sletteliste, importgraf-testen og A1's to rettelser. Her afgøres også beslutning 10 om `prompt_engine` (behold).
3. **Så:** A4: fem linjer i conftest, JWT opt-in, README's to referencer, v14 markeret historisk.
4. **Så:** A3's baseline-script på ruff 0.16.4 og ruff-gaten; mypy starter i advarselstilstand.
5. **Så:** Beslutning 7 om PR #354, inden `main` beskyttes.
6. **Så:** A6: branch protection med de seks PR-checks og den daglige kørsel (Søren logger ind). Hvis A0 afdækkede ægte fejl, oprettes A5 med de konkrete testnavne.
7. **Så:** Fase A's afslutningskriterier gennemgås punkt for punkt. Er alt grønt, erklæres A for lukket — og M1's indgangskrav er opfyldt, så det første gennemløb kan starte parallelt med B1.

## Bilag A — F821-listen (ruff 0.16.4, `4c33768`)

**I `domain/` (23 forekomster, inkl. forward refs):** `department.py`, `intent.py`, `organization.py`, `policy.py:196`, `role.py:60`, `team.py`, `workflow.py:108`. Ryddes op i A3 med `TYPE_CHECKING`-importer.

**Uden for `domain/` (8 faktiske steder i 6 filer):**

| Fil | Linje | Navn | Skæbne |
|---|---|---|---|
| `services/approval_gate.py` | 690 | `Tuple` | **A2** (to linjer) |
| `services/gatekeeper_daemon.py` | 595 | `audit_start` | **A2** (to linjer) |
| `execution/human_task_executor.py` | 39 | `timezone` | A2 sletter filen |
| `runtime/governance_engine.py` | 32, 62 | `Signature` | A2 sletter filen |
| `runtime/artifact_lifecycle_manager.py` | 64, 88 | `Signature` | A2 sletter filen |
| `runtime/dor_runtime.py` | 98 | `Policy` | A2 sletter filen |
| `infrastructure/database/dor_db_adapter.py` | 405 | `Signature` | A2 sletter filen |
| `infrastructure/database/repositories.py` | 83–84 | `actor_capability` | A2 sletter filen |

Efter A2 er der **to** faktiske steder tilbage, begge i `services/`. De rettes i A2's PR, så fasen aldrig har en mellemtilstand med en kendt, uløst F821 uden for `domain/`.

## Bilag B — død kode: den udvidede klynge

To kategorier, som kræver hver sin metode. Kategori 1 findes ved at scanne; kategori 2 findes kun ved at slette og køre suiten.

### B.1 Moduler og filer uden levende importør (slettes)

| Klynge | Filer | Bevis |
|---|---|---|
| Forældet databasepakke | `infrastructure/database/` (5 filer, inkl. `migrations/alembic/env.py`) | `infrastructure.database.base` og `.models` kan ikke slås op; `dor_db_adapter.py` er den eneste bruger af `domain.role_definition` |
| Død runtime-dublet | `runtime/dor_runtime.py`, `runtime/workflow_engine.py` | `DORRuntime` i `runtime/core.py` er den levende klasse (bruges af `seed_data.py`, `cli/`, tests). `dor_runtime.py` har **samme klassenavn** og nul importører |
| Governance-klynge | `runtime/governance_engine.py`, `artifact_lifecycle_manager.py`, `intent_resolver.py`, `policy_engine.py`, `capability_registry.py`, `runtime/event_bus.py` | Importeres kun af hinanden og af `dor_runtime.py`/`workflow_engine.py`. `services/event_bus.py` er den levende eventbus (bruges af `api/endpoints/execution_realtime.py`) |
| Task-executors | `execution/task_executor_factory.py`, `ai_task_executor.py`, `human_task_executor.py`, `service_task_executor.py` | `TaskExecutorFactory` i `services/task_execution_service.py` er den levende protokol; `DictTaskExecutorFactory` bruges af `cli/worker.py` |
| Workflow-skabeloner | `templates/{bug_fix,deployment,feature_development,hotfix,incident_response,security_review}.py`, `runtime/workflow_template_registry.py` | Afhænger af `domain.workflow_template`, som ikke findes |

**Samlet bevis:** hele klyngen slettet i et arbejdstræ gav **2831 bestået, 4 fejlet**, og de fire er kendte Bubblewrap-som-root-fejl.

### B.2 Bevares

| Fil | Grund |
|---|---|
| `templates/prompts/*.md`, `templates/__init__.py` | Læses af `services/prompt_engine.py` som filstier, ikke som Python-moduler |
| `services/prompt_engine.py` + `tests/services/test_prompt_engine.py` | Kan importeres; `ast_policy` står kun under `TYPE_CHECKING`; 25 grønne tests. Separat valg (beslutning 10) |
| `runtime/core.py`, `services/event_bus.py`, `services/task_execution_service.py` | Levende kode med samme navn som noget dødt — skal nævnes eksplicit i A2's PR for at undgå fejlsletning |
| `phase5/` (17 slices) | Kan importeres, men kun via `sys.path`-hacks; holdes uden for `testpaths` og får `README.md` som legacy-erklæring |

### B.3 Moduler, der slet ikke kan slås op

`domain.workflow_template`, `runtime.task_scheduler`, `domain.ast_policy` *(kun under `TYPE_CHECKING` — defekt, men harmløs)*, `domain.role_definition`, `infrastructure.database.base`, `infrastructure.database.models`. Alle forsvinder med B.1, bortset fra `ast_policy`, som A3 rydder op i.

## Bilag C — A0's reproduktionskommandoer

```bash
git clone https://github.com/smoeberg/kodegenerator && cd kodegenerator
git log -1 --format=%H          # skal give 4c33768 (eller nyere main)
python3.12 -m venv .venv && source .venv/bin/activate
pip install --upgrade pip
pip install --require-hashes -r requirements.lock
pip install "ruff==0.16.4"      # samme pin som phase7.yml
export DATABASE_URL=sqlite:///./dor_runtime.db DOR_ENV=test PYTHONPATH=. TMPDIR=/tmp
export DOR_JWT_SECRET_KEY=ci-only-test-secret-change-me
export DOR_ADMIN_USERNAME=admin DOR_ADMIN_PASSWORD=ci-admin-password
export DOR_ENCRYPTION_KEY=32-byte-fernet-key-string-placeholder==
alembic upgrade head
pytest -q                       # sammenlign med DOR CI #46640873837
```

Afvigelser klassificeres pr. test i `docs/TEST_ENV_DIFF.md`: **miljø** (kan fjernes ved at matche kommandoen ovenfor) eller **ægte** (kræver A5). Python 3.11 skal prøves tilsvarende, da CI kører begge på push.

---

*v3.0 er udarbejdet 1. december 2026 på grundlag af den detaljerede plan, fire kommentarer og Sørens efterprøvning af v2.0, efterprøvet mod `main` = `4c33768`. Påstande uden evidensmærke er `UNKNOWN` og skal efterprøves, før de bruges som grundlag for en beslutning.*
