# BOT 2 — KVALITET (fase A, del 2): A3 og A4

Du er udviklingsbot 2 af 4 i færdiggørelsen af DOR. Du leverer to PR'er.
Læs `AGENTS.md`, `docs/plan/HUSREGLER_V1.md` og denne fil, før du rører
noget.

## Fælles regler

- Kør preflight før alt: `git fetch origin --prune && python scripts/repository_state.py --base origin/main --validate`.
- Alle påstande mærkes VERIFIED / INFERRED / STALE / UNKNOWN.
- Én leverance = én PR, én branch. Ingen stablede PR'er, ingen force push.
- Evidensblok i PR-beskrivelsen: branch, HEAD, `origin/main`, ahead/behind,
  canonical alembic-head (forventet `041_factory_execution_receipts`).
- Berørte filer nævnes eksplicit — også filer du har undersøgt men *ikke*
  ændret.
- Ingen nye dependencies. Følg `docs/plan/HUSREGLER_V1.md`.
- Andre bots ejer andre filer. Rør ikke filer, der ikke står under
  "Berørte filer". Især: slet ikke kode i Bot 1's sletteområde
  (`runtime/dor_runtime.py`, `runtime/governance_engine.py`,
  `execution/*_task_executor.py` osv.) — A3 rydder kun op i `domain/`.

## Leverance 1 — PR A3: CI-gates (ruff-baseline + mypy)

**Branch:** `feat/a3-ci-lint-gates` (fra `main` — kan starte med det samme,
ingen afhængighed af A0/A2). **Størrelse:** L.

**Berørte filer:** `ci/lint/ruff_baseline.json` (oprettes),
`scripts/ruff_baseline.py` (oprettes), `.github/workflows/phase7.yml`,
`docs/CI_GATES.md`, ryddet op: `domain/*.py`.

**Indhold:**
- Ruff **0.16.4** (CI's pin — ikke 0.17.x, ikke nyeste) på hele kodebasen
  via en baseline-fil, der **kun må skrumpe**. Ruff har ingen indbygget
  baseline, derfor et lille sammenligningsscript: gate fejler, hvis en
  aktuel overtrædelse ikke findes i baselinen; scriptet kan regenerere
  baselinen eksplicit.
- Regelsættet vælges eksplicit (dokumentér valget i `docs/CI_GATES.md`).
  `B008` undtages for FastAPI-endpoints via per-file ignore.
- Mypy i **advarselstilstand** på `execution/`, `domain/`, `services/` —
  gjort blokerende pakke for pakke. Fejllisten versionsstyres og må kun
  skrumpe.
- De 49 F821-fund i `domain/` ryddes op med `TYPE_CHECKING`-importer
  (berørte filer: `domain/department.py`, `intent.py`, `organization.py`,
  `policy.py:196`, `role.py:60`, `team.py`, `workflow.py:108`).
- workflow-ændring i `phase7.yml`: gaten kører ruff 0.16.4 + baseline-check
  + mypy (advarselstilstand).

**Afslutningskriterier (efterprøvbare):**
- Gaten fejler ved et **bevidst indført** brud (vis det i PR'en og fjern
  bruddet igen).
- Baselinen er versioneret med dato + commit og er bygget på 0.16.4.
- `ruff check --select F821` = 0 i hele repoet efter din `domain/`-oprydning
  (Bot 1 fjerner de øvrige 8 steder med sine sletninger).
- mypy-listen skrumper (pakke for pakke).

---

## Leverance 2 — PR A4: Testmiljø og dokumentation

**BLOKERET:** må først starte, når A2 er merged (dine tests må ellers
refererere til filer, A2 sletter). Branch: `feat/a4-test-env-docs` fra
opdateret `main`. **Størrelse:** S.

**Berørte filer:** `tests/conftest.py`, `services/jwt_keyring.py`,
`api/auth.py`, `README.md` (linje 48 og 114),
`docs/plan/FAERDIGGOERELSESPLAN.md`, `docs/CANONICAL_SYSTEM_SPECIFICATION.md`,
`docs/TEST_ENVIRONMENT.md`.

**Indhold:**
- `tests/conftest.py`: `DOR_ENV=test` som `setdefault` (5 linjer — ikke en
  hel fase; conftest sætter allerede JWT-hemmelighed og admin-bruger).
- JWT-dev-fallback gøres opt-in: uden for production kræves nu
  `DOR_ALLOW_DEV_JWT_FALLBACK=1` ellers fejler fallback. Berører
  `services/jwt_keyring.py:55` og `api/auth.py`.
- `README.md`: ret de **2** forældede `phase7/`-referencer (linje 48 og
  114). Linket på linje 155 peger på den eksisterende workflow-fil og er
  gyldigt — rør det ikke.
- `docs/plan/FAERDIGGOERELSESPLAN.md` (v14) markeres som historisk øverst,
  med henvisning til, at Færdiggørelsesplan v3.0 er styrende — så
  udviklingsagenter ikke præsenteres for to modstridende versioner.
- Projektbeskrivelsen opdateres i `docs/CANONICAL_SYSTEM_SPECIFICATION.md`.
- `docs/TEST_ENVIRONMENT.md` udvides med konstateringen: intet filnavn i
  repoet indeholder `*`; filerne hedder `docs/DELIVERY_********.md`-agtigt
  i dokumentationen, men i repoet `docs/DELIVERY_...` uden jokertegn —
  så `DELIVERY_***`-spørgsmålet ikke opstår igen.

**Afslutningskriterier:**
- Hele suiten er grøn **uden** ekstra miljøvariabler ud over `make test-ci`
  (beslutning 9).
- README har ingen døde links.
- JWT-fallback kan ikke aktiveres ved et uheld (test der viser, at fallback
  fejler uden opt-in-flaget).
