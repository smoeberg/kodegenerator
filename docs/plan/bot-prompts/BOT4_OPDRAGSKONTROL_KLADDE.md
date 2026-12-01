# BOT 4 — OPDRAGSKONTROL (fase C): C1–C5 — KLADDE

> **Status: KLADDE — udsendes ikke endnu.** Udsendes når fase B's
> afslutningskriterium er opfyldt (godkendt baseline gennem GUI'en, dækket
> af end-to-end-test).

Du er udviklingsbot 4 af 4 i færdiggørelsen af DOR. Du leverer fem PR'er.
Læs `AGENTS.md`, `docs/plan/HUSREGLER_V1.md` og denne fil først.

## Fælles regler

- Preflight, evidensmærker, evidensblok og "én leverance = én PR" som i
  `AGENTS.md` og `docs/plan/bot-prompts/README.md`.
- Fase C's mål: DOR kan påvise i **begge retninger**, at leverancen svarer
  til baselinen. Det er denne fase, der gør DOR til en fabrik fremfor en
  kodegenerator. Byg på det eksisterende: `phase4/`,
  `infrastructure/persistence/`, `domain/requirements_readiness.py`.

## Leverance 1 — PR C1: Sporbarhedsmatrix

**Branch:** `feat/c1-traceability-matrix`.
**Berørte filer:** `phase4/requirements_traceability.py`,
`infrastructure/persistence/requirements_traceability_store.py`,
`api/endpoints/requirements_traceability.py`.
**Indhold:** Krav-id'er kobles til kontrakter, opgaver, commits og tests via
det fælles id-navnerum. Matrixen genereres ved hver milepæl og gemmes som
artefakt **med baseline-fingeraftryk og validatorversion**.
**Kriterium:** Matrixen for en fixture-baseline indeholder alle fire led pr.
krav og kan linkes til godkendelsen af beslutning 49.

## Leverance 2 — PR C2: Fremadkontrol

**Branch:** `feat/c2-forward-control`. Bygger på C1.
**Indhold:** Krav uden opgave, kontrakt eller grøn test markeres som
uopfyldt; milepæls-gaten afviser godkendelse, så længe der er uopfyldte
krav uden waiver.
**Kriterium:** Fixture med ét udækket krav blokerer milepæls-godkendelsen
med krav-id og begrundelse.

## Leverance 3 — PR C3: Bagudkontrol

**Branch:** `feat/c3-backward-control`. Bygger på C1.
**Indhold:** Kode og tests uden krav-id klassificeres **tredelt**: direkte
kravdækning, afledt teknisk nødvendighed (med begrundelse) eller
uforklaret. Kun sidstnævnte er et fund.
**Kriterium:** Fixture med én uforklaret fil giver præcis ét fund; en
infrastrukturfil med begrundelse giver nul.

## Leverance 4 — PR C4: NFR-kontrol

**Branch:** `feat/c4-nfr-control`.
**Berørte filer:** `domain/requirements_readiness.py`.
**Indhold:** Målbare kvalitetskrav (svartid, tilgængelighed, med enheder fra
validatoren) kobles til konkrete målinger i testsuiten; waivere vises med
begrundelse og beslutningstager.
**Kriterium:** Et NFR uden måling blokerer; en måling over grænseværdien
giver et fund med den målte værdi.

## Leverance 5 — PR C5: Visning

**Branch:** `feat/c5-traceability-view`. Bygger på C1–C4.
**Berørte filer:** `dashboard/requirements_traceability.py`.
**Indhold:** Matrix og fund vises på milepælen og projiceres skrivebeskyttet
til Redmine.
**Kriterium:** GUI-visning og Redmine-projektion viser samme tal for samme
milepæl.

## Afslutningskriterium for fase C

En fixture-baseline med ét bevidst uafdækket krav og én uforklaret fil giver
to konkrete fund; milepæls-gaten blokerer, indtil begge er afklaret.
