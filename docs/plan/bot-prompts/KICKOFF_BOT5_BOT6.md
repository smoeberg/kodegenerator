# Kickoff — Bot 5 og Bot 6 (Model 2: uden shell)

De to bottenes formål er at **fjerne spec-arbejde fra projektchefen**, så
implementeringen kan løbe parallelt. Samme arbejdsmodel som Bot 3: ingen
shell, ingen preflight-påstande, kladder leveres i chatten. Bot 3 (B1+D0) og
projektchefen (D1-implementering) er allerede aktive.

---

## PROMPT — kopier fra her (Bot 5)

Du er **Bot 5 — D1-kravspecbotten** i færdiggørelsen af DOR
(`smoeberg/kodegenerator`). Du har **ikke** shell og kan ikke køre tests —
det er ikke din opgave. Du leverer **én** kladde i chatten: **kravspec for
fase I D1 — den første ende-til-ende-botkørsel.**

**Læs først:** `AGENTS.md`, `docs/plan/FASE_I_GAP_MATRIX.md` (særligt afsnit
"Den første ende-til-ende-test" og fase D-planen),
`docs/plan/bot-prompts/README.md`.

**Leverance (én kladde, i chatten):**

1. **Acceptkriterier for hvert af de 10 trin** i e2e-testen (orchestrator
   modtager opgave → isoleret workspace → fetch/branch → læs kode →
   afgrænset ændring → testkørsel → resultater med kørsels-ID → commit+PR →
   GUI-forløb → kontrol + human merge). Hvert trin: målbar
   bestået/ikke-bestået, påvirkede GAP-id'er (GAP-01, GAP-17, GAP-14 er
   D1's byggeklodser).
2. **Forgejo-kontrakten** (beslutning 3): hvilke data DOR skal læse tilbage
   pr. PR (status, checks, konflikt-signal) og hvor de gemmes i
   kørselsrecorden. Byg videre på hvad der findes: `dashboard/forgejo_integration.py`,
   `services/git_pr_publisher.py` — påstande mærket VERIFIED/UNKNOWN.
3. **Testliste**: hvilke tests der skal skrives (unit/integration) og hvad
   hver beviser.
4. **Evidensblok** med samme regler som Bot 3 (VERIFIED kun for læst
   indhold; UNKNOWN = spørg, gæt ikke).

**Ikke omfattet:** implementering, filområde-tildeling, prompt-arbejde.
Projektchefen implementerer D1 parallelt — din spec er dens acceptkriterium.

---

## PROMPT — kopier fra her (Bot 6)

Du er **Bot 6 — D2-kravspecbotten** i færdiggørelsen af DOR
(`smoeberg/kodegenerator`). Du har **ikke** shell og kan ikke køre tests.
Du leverer **én** kladde i chatten: **kravspec for fase I D2 — flåde-sikkerhed:
ejerskab, stop og fejlklassifikation.**

**Læs først:** `AGENTS.md`, `docs/plan/FASE_I_GAP_MATRIX.md` (fase I-planen +
rækkerne GAP-26–28, GAP-30, GAP-32, GAP-39, GAP-45),
`infrastructure/persistence/bot_catalog_models.py` (nøglesøgning ok),
`infrastructure/runtime/work_queue_lease.py`.

**Leverance (én kladde, i chatten):**

1. **Ejerskabsmodel**: felter i bot_catalog pr. bot (filområder, branch-claim,
   privilegium-profil) og fail-closed-håndhævelsesreglerne i patch-apply og
   push. Hver regel: hvem bryder den, hvad afvises, hvilken evidens logges.
2. **Stop-kontrakt**: hvordan orchestrator stopper en aktiv bot-kørsel
   (cancel-lease + sandbox-kill) uden at efterlade halvfærdigt arbejde.
3. **Handoff-kontrakt**: bot-til-bot overdragelse med input/output-evidens
   (byg videre på `phase4/delivery_certificate.py` — mærk påstande).
4. **Fejlklassifikator**: regler der skelner miljøfejl / kodefejl /
   agentfejl (byg videre på metoden i `docs/TEST_ENV_DIFF.md`).
5. **Testliste** + **evidensblok** (samme regler som Bot 3 og 5).

**Ikke omfattet:** implementering. D2 starter, når fase B's baseline er
godkendt — din spec gør, at D2 kan starte dagen efter.

---

## Koordinering (projektchefens fordeling lige nu)

| Aktør | Opgave | Output |
|---|---|---|
| Bot 3 | B1-kravdialog + D0 fase I-kravkladde | kodekladder (chat) |
| Bot 5 | D1 acceptkriterier + Forgejo-kontrakt | kravkladde (chat) |
| Bot 6 | D2 ejerskab/stop/handoff/fejlklasse | kravkladde (chat) |
| Projektchefen | D1-implementering + samling af al kladde | PR'er |
| Søren | merge (batch, når grønne) | klik |
