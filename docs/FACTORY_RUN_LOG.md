# Fabrikkens kørselslog

Når en arbejder kører en milestone, skriver den hvert skridt til en hændelseslog (`execution/factory_events.py`). Formålet er, at styregruppen kan se, hvad fabrikken gør, mens den gør det, og bagefter kan finde ud af, hvorfor noget gik, som det gik.

## Hvor loggen ligger

| Sted | Indhold | Hvornår |
|---|---|---|
| `$DOR_RUN_LOG_DIR/<org>/<milestone>.log` | Én læsbar linje pr. skridt, til `tail -f` | Altid |
| `$DOR_RUN_LOG_DIR/<org>/<milestone>.jsonl` | Samme hændelser som JSON med alle data | Altid |
| DOR: `factory_events` | Samme hændelser, til GUI'en | Når arbejderen er registreret (`first_run register-worker`) |
| DOR: `factory_milestones` | Milestonens tilstand (sprints, pakker, binding, kontrolresultater) | Når arbejderen er registreret |
| DOR: `factory_agent_logs` | Agentlog pr. job: prompt, kontekstpakke, agentens forløb, diff, stderr; indholdsadresseret og verificeret ved læsning | Når arbejderen er registreret |

Uden registrering bliver tilstand og agentlogs i filer på arbejderen (`DOR_MILESTONE_DIR`, `DOR_AGENT_LOG_DIR`). Alt er delt pr. organisation.

## I GUI'en

**Fabrik → Kørsel** i operatørcentret viser den valgte milestone:
- status, pakker flettet, nuværende sprint, antal advarsler og fejl, og den seneste hændelse;
- **Kørselslog**: alle hændelser, filtrerbare på niveau, pakke, hændelse og tekst; en hændelses data, og knapper til de agentlogs, den peger på (prompt, agentens forløb, diff, stderr, kontekstpakke);
- **Kommandofeed**: agentforsøg, testkommandoer og den samlede testsuite med start, varighed, status og exitkode;
- **Trin-inspektør** under Kommandofeed: vælg en registreret hændelse og se dens rå data samt åbne tilknyttede agentlogs. Det er den konkrete dokumentation for et trin — der opfindes ikke output, som arbejderen ikke har registreret;
- **Sprints og pakker**: sprintenes status, gennemsyn og undtagelser; hver pakkes status, hvem der leverede, antal forsøg og årsag;
- **Kontroller**: ét forsøg pr. række med faktakontrol, niveau 1, sikkerhed og niveau 2;
- **Fund**: alle fund fra kontrollerne og milestonens afsluttende led;
- **Afslutning**: milestonens afsluttende led og statistikken.

Øverst står **styregruppens næste skridt**: GUI'en tilbyder det, der kan besluttes nu (køre den næste sprint, gennemse en sprint, afslutte eller godkende milestonen). Beslutningen gemmes i DOR (`factory_commands`), og arbejderen (`first_run follow`) udfører den. Fanen **Beslutninger** viser hvem der besluttede hvad, og med hvilket udfald.

"Følg live" opdaterer hvert 5. sekund. Fabrik har også pipelines, godkendelsesindbakken og start af en pipeline.

## Sporbarhed for første end-to-end-kørsel

Trin-inspektøren gør den eksisterende hændelses- og agentlog tilgængelig fra ét sted. Den viser nu særskilt registrerede kommandoer/argv, input/prompt, stdout, stderr, output, exitkode, varighed og sandbox-status, når hændelsen indeholder felterne. Den integrerede testsuite gemmer kommando og målt varighed i `suite_finished`; `run_isolated` måler varigheden for både sandboxed og eksplicit udviklings-/testkørsel. Bubblewrap-adapterens `output` er fortsat én samlet outputstreng og må ikke præsenteres som adskilt stdout/stderr. Ved accept af første reelle gennemløb skal vi særskilt kontrollere, at alle faktiske eksekveringsadaptere registrerer præcist argv/kommando, input eller prompt, stdout, stderr, exitkode, varighed og tilknyttet rolle/job. Agentens stream skal kunne vise værktøjskald og værktøjssvar, hvor producenten leverer dem. Manglende felter skal vises som manglende evidens — aldrig udfyldes med en rekonstrueret forklaring.

Hemmelige værdier (API-nøgler, tokens og credentials) må ikke skrives til hændelser eller agentlogs. Logning må ikke ændre kørselsresultatet; fejl i logtransport skal fortsat håndteres af den eksisterende lokale kø og API-sink.

## Hændelser

| Hændelse | Hvad den fortæller |
|---|---|
| `milestone_started`, `sprint_started`, `sprint_finished`, `sprint_reviewed`, `sprint_exception` | Milestonens og sprintens forløb og styregruppens beslutninger |
| `package_started` | Pakke, koder, model, startpunkt; om det er en ny bygning |
| `coder_started`, `coder_finished` | Forsøg nr., slags (første, rework, ny generation), status, varighed, ændrede filer, agentlog-reference, forbrug |
| `control_stage` | Faktakontrol (med fabrikkens egen testkørsel og hemmelighedsscanning), niveau 1, sikkerhed, niveau 2: status, fund, afviste fund, modelkald |
| `decision` | Sorteringen: bestået, rework, ny bygning, eskaleret, venter |
| `integration_started`, `rebase`, `suite_started`, `suite_finished` | Integration på milestone-toppen, genbasering, hele testsuiten med de sidste linjer af output |
| `package_result` | Flettet, eller hvorfor ikke |
| `milestone_finish_started`, `milestone_suite`, `milestone_stage`, `milestone_reviewed` | Afslutningen: genbasering, testsuite, niveau 2 på helheden, systemarkitekt, produktejer, tjekliste, release |
| `milestone_approved`, `milestone_merged` | Godkendelse, fletning, tag og backup |
| `command_started`, `command_finished`, `command_failed`, `commands_abandoned` | Styregruppens beslutninger, når arbejderen tager, udfører eller ikke kan udføre dem |
| `input_change_recorded`, `input_change_applied` | En godkendt ændring er registreret i milestonen, og ved sprintstart taget i brug: hvilke pakker beholdes, bygges om, tilføjes og annulleres |
| `forgejo_pushed`, `forgejo_push_failed` | Koden er skubbet til Forgejo (hvilke refs), eller hvorfor ikke |
| `redmine_synced`, `redmine_sync_failed` | Redmine-visningen er opdateret (hvor meget pr. projekt), eller hvorfor ikke |
| `error`, `waiting` | En pakke stoppede med en fejl (med traceback), eller kontrollen venter på en uafhængig producent |

Niveauerne er `info`, `warning` (noget gik ikke som planlagt, men kørslen håndterer det) og `error`.

## API

`/api/v1/factory/organizations/{org}/…` (`api/endpoints/factory_runs.py`). Kun den registrerede arbejder må skrive; medlemmer af organisationen må læse.

| Metode | Sti | Hvem |
|---|---|---|
| POST | `/workers` | Admin i organisationen: registrér arbejderens identitet |
| POST | `/worker-token` | Arbejderen: identitet til token (30 min, bundet til organisationen) |
| GET | `/milestones`, `/milestones/{id}` | Læser |
| POST, PUT | `/milestones`, `/milestones/{id}` | Arbejderen; PUT kræver den revision, der blev læst |
| POST | `/events` | Arbejderen, op til 500 ad gangen |
| GET | `/milestones/{id}/events?after_id=&level=&package=` | Læser |
| PUT, GET | `/agent-logs/{sha256}` | Arbejderen skriver, læsere læser |
| POST | `/milestones/{id}/commands` | Admin: start milestonen, kør sprint, gennemse sprint, afslut, godkend, flet til main; én åben ad gangen pr. milestone |
| GET | `/milestones/{id}/commands` | Læser |
| POST | `/commands/claim`, `/commands/{id}/finish`, `/commands/abandon` | Arbejderen |
| GET | `/pipelines/{workflow_id}` | Arbejderen læser den godkendte pipeline med sin egen identitet |

En deaktiveret eller roteret arbejder-identitet mister adgangen ved næste kald, også med et token, der ikke er udløbet.
