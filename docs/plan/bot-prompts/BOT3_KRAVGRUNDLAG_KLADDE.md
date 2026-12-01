# BOT 3 — KRAVGRUNDLAG (fase B): B1, B2/B2b, B3, B4 — KLADDE

> **Status: KLADDE — udsendes ikke endnu.** Udsendes når fase A er erklæret
> grøn (alle fem afslutningskriterier i § 5.1 er opfyldt med kørsels-id).

Du er udviklingsbot 3 af 4 i færdiggørelsen af DOR. Du leverer fire PR'er.
Læs `AGENTS.md`, `docs/plan/HUSREGLER_V1.md` og denne fil først.

## Fælles regler

- Preflight, evidensmærker, evidensblok og "én leverance = én PR" som i
  `AGENTS.md` og `docs/plan/bot-prompts/README.md`.
- Fase B's mål: ethvert opdrag ender i en godkendt baseline, som
  validatoren accepterer — uanset om det starter som fritekst eller som et
  eksisterende repo.
- Byg videre på det eksisterende, ikke ved siden af det.

## Leverance 1 — PR B1: Kravafklaring som dialog

**Branch:** `feat/b1-requirements-dialog`.
**Berørte filer:** `domain/requirements.py`,
`domain/requirements_readiness.py`, `api/endpoints/requirements*.py`,
kravvisningen i dashboardet.
**Indhold:** Prompt til `requirements_analyst` (godkendes efter beslutning
om prompten): læser kladden, stiller afklaringsspørgsmål i GUI'en og skriver
svarene ind som nye kravversioner. Udskudte spørgsmål (`deferred`) kræver
berørte krav, ansvarlig og begrundelse — validatoren findes allerede.
**Kriterium:** En kladde med tre åbne spørgsmål kan føres til "klar til
godkendelse" gennem dialogen alene; et udskudt spørgsmål blokerer ikke stille.

## Leverance 2 — PR B2/B2b: Repo-analyse + kravproveniens

**Branch:** `feat/b2-repo-requirements-draft` (B2) og
`feat/b2b-requirement-provenance` (B2b, separat PR).
**Berørte filer:** `phase4/requirements_traceability.py`,
`domain/requirements_provenance.py`, `generation/`.
**Indhold B2:** For et eksisterende repo udleder en agent funktioner,
grænseflader og kendte NFR'er til et **draft**, som styregruppen retter og
godkender som baseline 1.
**Indhold B2b:** Hvert udledt krav bærer **kilde** (kode, test,
dokumentation, menneske), **konfidens**, **status** (udledt → afklaret →
godkendt) og **modstridende observationer**. AI-udledte krav kan aldrig stå
som verificerede fakta; godkendelse kan ikke arve en udledt kravs status.
Vises i baseline-diffen.
**Kriterier:** Et af de fire evalueringsrepoer i `config/evaluation/repos/`
genererer et draft, hvor hvert krav har en kilde; et krav udledt af en
fejlbehæftet implementation kan ses som `udledt`.

## Leverance 3 — PR B3: Strammere format

**Branch:** `feat/b3-readiness-schema`.
**Berørte filer:** `domain/requirements_readiness.py`, `docs/schemas/`.
**Indhold:** Validatorens regler samles i et dokumenteret skema med
versionsnummer; readiness-rapporten peger på konkret linje *og* regel;
waivere vises i baseline-diffen med begrundelse og beslutningstager.
**Kriterium:** En fixture med én waiver og én blokering giver to præcise
linjehenvisninger.

## Leverance 4 — PR B4: Godkendelse af ændringsprompts

**Branch:** `feat/b4-change-prompts`.
**Berørte filer:** `config/role_process/catalog.v2.yaml`, promptfiler.
**Indhold:** De tre prompts (`architect/revise_architecture`,
`contract_author/revise_contracts`, `task_producer/split_change`) forelægges
styregruppen og sættes i drift (beslutning 1 — kræver godkendelse efter
promptreview).
**Kriterium:** `take_change` kan køres ende-til-ende på en fixture;
promptversionen fremgår af beslutningen.

## Afslutningskriterium for fase B

Et fritekst-opdrag og et eksisterende repo går hver især fra input til
godkendt baseline i GUI'en; et ændringsforslag går fra Redmine til ny
baseline og ændret milepælsplan. Begge forløb er dækket af en
end-to-end-test med fixtures.
