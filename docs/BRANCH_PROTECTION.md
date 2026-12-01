# Branch protection og CI-vagt (A6)

Denne fil er A6's driftsdokument: hvad der beskyttes, hvad der klikkes i
GitHub, og hvordan den daglige vagt rapporterer fejl.

## 1. Branch protection på `main` (Søren klikker — kræver admin)

`Settings → Branches → Add classic branch protection rule` for `main`:

| Indstilling | Værdi |
|---|---|
| Require a pull request before merging | **Til** (0 godkendelser er tilstrækkeligt; Søren er eneste reviewer) |
| Require status checks to pass before merging | **Til** |
| Require branches to be up to date before merging | **Til** |
| Required status checks | De seks checks nedenfor |
| Require conversation resolution before merging | **Til** |
| Require linear history | **Til** |
| Do not allow force pushes | **Til** |
| Do not allow deletions | **Til** |

**Påkrævede checks — kun dem, der kører på PR** (3.11 kører kun på push til
`main` og ville låse alle PR'er, hvis den blev gjort påkrævet):

1. `test (3.12)`
2. `PostgreSQL migration graph`
3. `security`
4. `merge-gate`
5. `Ruff lint`
6. `Platform-skip manifest`

Bevidst **ikke** påkrævet: `test (3.11)` (kører kun på `main`), `Branch
coverage gate`, `SDK proxy matrix (stripped/exported)`, `Integration runner
(env-dependent suites)`, `Mypy (warning mode)` (advarselstilstand pr.
`docs/CI_GATES.md`), `Release candidate evaluation` (kører kun på `main`),
CodeQL `Analyze`.

## 2. Dokumentations-PR'er rapporterer altid

`paths-ignore` er fjernet fra `ci.yml` og `phase7.yml`. I stedet klassificerer
et `changes`-job PR'en: rører den kun `docs/**` eller `*.md`, springes de dyre
jobs (`test`, `PostgreSQL migration graph`, `coverage-branch`, `sdk-proxy`,
`integration`, `typecheck`) over. Et sprunget job rapporterer `skipped`, som
tæller som opfyldt for påkrævede checks — dokumentations-PR'er står derfor
aldrig fast på *Expected*.

De billige, påkrævede checks (`security`, `merge-gate`, `Ruff lint`,
`Platform-skip manifest`) kører på **alle** PR'er.

## 3. Daglig vagt

`ci.yml` kører nu `schedule: cron "0 5 * * *"` — den fulde suite på både
Python 3.11 og 3.12, uanset hvad dagens push berørte. Det dækker den eneste
version, PR'er ikke ser (3.11), og opfylder kriteriet "den daglige kørsel har
kørt mindst én gang".

## 4. Incident-indbakken

Fejler den daglige kørsel, åbner jobbet `incident` automatisk et GitHub-issue
med titlen `CI incident (daily guard): DOR CI failed on <dato>` og label
`ci-incident`, med link til kørslen og commit-sha. Fejler flere dage i træk,
kommenteres det eksisterende issue i stedet for at oprette dubletter. Det er
CI-modstykket til produktets incident-mekanisme fra #353; når #353 merges,
kan indbakken samlet koordineres der.

## 5. Afslutningskriterier for A6

- `GET /repos/smoeberg/kodegenerator/branches/main` viser `protected: true`
  med de seks påkrævede checks (verificér efter Søren har klikket).
- En PR, der kun rører `docs/`, bliver ikke hængende på *Expected*.
- Den daglige kørsel findes og har kørt mindst én gang.
- `known-good` kan ikke sættes fra et rødt commit (kun grønne `main`-kørsler).
