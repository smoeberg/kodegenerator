# Første gennemløb (trin 8a) — drejebog

Besluttet af styregruppen 27. november 2026: Mistral er tredje producent, og backuppen ligger uden for GitHub. Besluttet 1. december 2026: koden opbevares i Forgejo, og Redmine viser projektet (beslutning 44–46). Besluttet 30. november 2026: DOR bruges som webapp; alt efter installationen sker i GUI'en, og fabrikkens arbejder kører som en container i DOR-stakken. Rollefordelingen står i `config/first_run/factory.yaml`.

| Producent | Roller |
|---|---|
| Anthropic | Testdesigner (Claude Code), arkitekt, kontraktforfatter, opgaveproducent |
| OpenAI | Kodere (Codex) |
| Mistral | Arkitekturreviewer, kontekstkontrollant, systemarkitekt, kodeauditør, sikkerhedsansvarlig, produktejer, release-ansvarlig |

Fordelingen kontrolleres mod rollekataloget, når opsætningen anvendes (og med `python -m execution.first_run check`). Den giver tre advarsler: systemarkitekt, produktejer og release-ansvarlig er alle Mistral, selv om kataloget lader dem kontrollere hinanden. De kontroller køres ikke i første gennemløb; i milestonen kører de efter hinanden og ser hinandens resultater, men ingen af dem kontrollerer en andens output. Kræver det at blive ægte, skal der en fjerde producent til.

## 1. Installation og opdatering (det eneste i terminalen)

DOR installeres som beskrevet i [`docs/DEMO_INSTALLATION.md`](../DEMO_INSTALLATION.md). En opdatering er:

```bash
cd <klonen af kodegenerator> && git pull
DOR_BUILD_REVISION=$(git rev-parse --short HEAD) docker compose -p dor -f compose.yml up -d --build
```

Stakken har tjenesten `factory-worker`: fabrikkens arbejder med Bubblewrap, Claude Code og Codex. Den beviser ved start, at dens sandkasse virker (intet netværk, værtens filer usynlige, kun arbejdsmappen skrivbar), og tager ingen opgaver uden. For at Bubblewrap kan lave sin sandkasse, kører netop den container uden Dockers seccomp- og AppArmor-profil og uden Dockers maskering af dele af `/proc` (`systempaths=unconfined`; ellers kan sandkassen ikke montere sit eget `/proc`); den har ingen capabilities, ikke root og ikke Docker-socket. Viser GUI'en "Sandkassen virker ikke i arbejderen", står årsagen der; på Ubuntu 24.04 og nyere er den typiske årsag, at værten begrænser user namespaces (`kernel.apparmor_restrict_unprivileged_userns`).

## 2. Fabriksopsætning (GUI: Fabrik → Opsætning)

Indtil opsætningen er lavet, viser Overblik et link, og Fabrik viser opsætningen først. Den findes også under Administration → Fabriksopsætning.

1. Indtast API-nøglen til Anthropic, OpenAI og Mistral. De gemmes krypteret i DOR og vises aldrig igen; et tomt felt beholder den gemte nøgle.
2. Tryk **Anvend opsætningen**. DOR opretter forbindelser, modeller og profiler i Bot Catalog, gemmer nøglerne, kontrollerer at hver rolle kan bruges (aktiv profil, gemt nøgle) og gemmer rollefordelingen. En rolle, der ikke kan bruges, stopper opsætningen med navn og årsag.
3. Under Administration → **Forgejo**: Forgejos adresse, som arbejderen kan nå (fx `http://<værtens adresse>:3000`), ejeren (en Forgejo-bruger eller -organisation) og en adgangsnøgle. Nøglen laves i Forgejo under Indstillinger → Applikationer med rettighederne repository (læs og skriv), organization (læs) og user (læs). Tryk **Test forbindelsen**.
4. I Redmine (som administrator): opret trackerne **Krav**, **Opgave** og **Kravændring** under Administration → Trackere, og lav en API-nøgle til en administrator. Under Administration → **Redmine** i DOR: adresse, nøglen og et projekt til DOR's fejlsager. DOR opretter selv et Redmine-projekt pr. DOR-projekt.
5. Tjeklisten skal vise: kryptering ✅, nøgler ✅, rollefordeling ✅, fabrikkens arbejder ✅ klar, kodelager (Forgejo) ✅ skubbet, projektvisning (Redmine) ✅. Arbejderen skubber første gang, når den har bygget organisationens fabrik, og derefter efter hver beslutning.

Rådene og kontrollerne kalder deres modeller med nøglerne i DOR; kodeagenterne får deres nøgle fra DOR pr. job og kun i hukommelsen.

## 3. Projektet (GUI: Sager og Fabrik → Fabrikker)

1. Opret projektet som sag: Sager → **Opret ny sag**, navn fx *Husregel-register*.
2. Under Fabrik → **Fabrikker**: vælg fabrikken *Software* til projektet. Projektet får da en fast nøgle ud fra navnet (`husregel-register`), som navngiver dets milestones (`husregel-register-M1`) og repository (også i Forgejo). Nøglen ændres ikke, hvis projektet omdøbes.

## 4. Kravbaseline (GUI: Fabrik → Krav)

1. Vælg projektet, upload `docs/plan/kravspec/husregel-register.yaml`, og tryk **Opret kladde**. Kravvalidatoren viser straks blokeringer, advarsler og noter; husregel-kravspec'en har ingen blokeringer og to noter (status i dokumentet ignoreres; ingen datasektion). En kladde kan rettes og gemmes, til den er klar.
2. **Indsend til styregruppen**: versionen låses.
3. Som styregruppe: **Godkend som baseline** (kun muligt uden blokeringer) eller afvis. Ønsker om ændringer kommer som kravændringer, i DOR eller fra Redmine-trackeren «Kravændring», og står på samme fane; styregruppen tager dem ind i en ny kladde eller afviser dem. Den godkendte version er projektets baseline og ændres aldrig; en ændring er en ny version, og visningen siger, hvilke krav den tilføjer, ændrer eller fjerner.

## 5. Kravspec til kontrakter (GUI: Fabrik → Start pipeline)

Vælg projektet og tryk **Start pipeline**. Pipelinen bygger på projektets baseline, og styregruppens godkendelse af baselinen er krav-gatens godkendelse; den spørges ikke om igen. Kun projekter med en fabrik, der kan køre, og en godkendt baseline kan startes. Arkitekturrådet, kontraktrådet og opgaveproducenten kører med rollefordelingen; styregruppen godkender ved arkitektur-gaten og kontrakt-gaten (med arbejdsplan og skaleringsplan) under **Godkendelsesindbakke**. Pipelinen skal stå i `contracts_approved`; går den videre i skabelonsporet, afviser milestonen den.

## 6. Milestonen (GUI: Fabrik → Kørsel)

1. **Start milestone husregel-register-M1** står ved pipelinen med godkendte kontrakter. Vælg gennemsyn (hver sprint, eller kun sprints med undtagelser).
2. **Kør sprint 1**, følg kørslen (slå "Følg live" til), og **Gennemse sprint 1**: godkend, godkend med rettelse (afvigelser bliver nyt arbejde) eller kassér (rul tilbage til sprintstart).
3. Gentag for de næste sprints. GUI'en tilbyder kun det næste skridt, der giver mening, og kun én beslutning ad gangen; kun administratorer i organisationen kan beslutte.
4. **Afslut milestonen**: genbasering på main, hele testsuiten, niveau 2 på helheden, systemarkitekt, produktejer, tjekliste og release.
Godkender styregruppen en ny kravversion, mens milestonen kører, startes en ny pipeline på projektet (ændringspipelinen). Når dens kontrakter er godkendt, tilbyder Kørsel **Tag ændringen i brug**; den gælder fra næste sprintstart.
5. **Godkend milestonen** og **Flet til main**: projektets `main` spoles frem til den godkendte milestone, `known-good/husregel-register-M1` sættes, og der tages backup (git bundle, tilstand, release-bevis).

Redmine viser projektets krav, milestone og opgaver og opdateres efter hver beslutning og hvert femte minut; ændringer foretages i DOR, ikke i Redmine. Hver beslutning udføres af arbejderen med den, der besluttede, som aktør; udfaldet står under **Beslutninger** og i kørselsloggen. Kørselsloggen viser hvert skridt (se [`docs/FACTORY_RUN_LOG.md`](../FACTORY_RUN_LOG.md)), og agentlogs (prompt, forløb, diff) åbnes fra hændelsen. Fabrikken holder selv projektets repository (et pr. DOR-projekt i `factory-data`) og skubber det til Forgejo efter hver beslutning; der flettes intet i Forgejo (beslutning 44).

## Tillæg: kommandolinjen og arbejder på værten

Til udvikling og fejlsøgning kan de samme skridt køres fra kommandolinjen med en arbejder på værten. Det er ikke vejen i drift.

### Maskinen

1. Opret en UpCloud-server med Ubuntu 24.04 LTS (2 CPU, 4 GB RAM er nok til første gennemløb) og indsæt `deploy/worker/cloud-init.yaml` som user data; skift SSH-nøglen ud med din egen først.
2. Opret en bucket i UpCloud Object Storage og et adgangsnøglepar, der kun må skrive til den bucket.
3. Log ind som `admin`, skift til `dor` med `sudo -iu dor`, kopiér `/etc/dor/worker.env.example` til `/etc/dor/worker.env`, `chmod 600`, og udfyld nøglerne. Ingen nøgler i repoet, i chat eller i logs. `admin` administrerer maskinen; agenterne og kontrollerne kører som `dor`, der ikke har sudo.

**På en eksisterende server** i stedet for en ny: `sudo bash deploy/worker/setup_existing_host.sh` fra en opdateret klon gør det samme som cloud-init uden at røre kørende containere, firewall eller andre brugere. Den opretter `dor` uden sudo og uden for docker-gruppen (begge ville give en agent hele maskinen), installerer Bubblewrap, Claude Code og Codex, lægger repo og venv i `/srv/dor`, opretter en tom `/etc/dor/worker.env` og prøver sandkassen som `dor`. Den kan køres igen. På en delt server sættes `DOR_MAX_PARALLEL_PACKAGES=1`, fordi hver kontrol må bruge 2 GiB.

### DOR og Bot Catalog

```bash
set -a; . /etc/dor/worker.env; set +a
cd /srv/dor/kodegenerator && . /srv/dor/venv/bin/activate
python -m execution.first_run check
python -m execution.first_run setup --api http://localhost:8000 --organization <org>   # DOR_API_TOKEN sat
eval "$(python -m execution.first_run env)"
```

`setup` slår hver post op først: findes den, skal den passe felt for felt, ellers stopper setup og siger hvad der afviger; den overskriver aldrig en eksisterende post. Manglende poster oprettes, og nøgler gemmes krypteret og vises aldrig; en gemt nøgle beholdes, medmindre `--rotate-keys` gives. Setup kan køres igen efter en afbrydelse og ender i samme tilstand.

#### Registrér arbejderen og følg kørslen

```bash
python -m execution.first_run register-worker --api http://localhost:8000 --organization <org>   # DOR_API_TOKEN sat, som admin
set -a; . /etc/dor/worker.env; set +a
```

`register-worker` laver arbejderens egen identitet i DOR (kun et salted hash gemmes i DOR), og skriver `DOR_API_URL`, `DOR_FACTORY_WORKER_ID` og `DOR_FACTORY_WORKER_CREDENTIAL` i `/etc/dor/worker.env`; nøglen vises aldrig. Herefter holder arbejderen milestonens tilstand og agentlogs i DOR og sender hvert skridt til hændelsesloggen, så GUI'en kan vise kørslen. Arbejderen logger selv ind med sin identitet og fornyer sit token, så en sprint, der varer længere end et admin-token, stadig rapporterer.

I GUI'en følges kørslen under **Fabrik → Kørsel** (slå "Følg live" til). Hændelsesloggen skrives altid også lokalt, også hvis forbindelsen til DOR falder ud:

```bash
tail -f /srv/dor/var/run-logs/<org>/M1.log      # læsbar, én linje pr. skridt
jq -c 'select(.level != "info")' /srv/dor/var/run-logs/<org>/M1.jsonl   # kun advarsler og fejl
```

Hvert skridt har tid, sprint, pakke og rolle: milestone og sprint startet, pakke startet med koder og model, koderens forsøg (varighed, filer, agentlog-reference), hvert kontrolled (faktakontrol med testkørslen, niveau 1, sikkerhed, niveau 2) med fund, beslutningen (bestået, rework, ny bygning, eskaleret), integration og genbasering, hele testsuiten med de sidste linjer af output, milestonens afsluttende kontroller og fejl med årsag og traceback. Detaljer i [`docs/FACTORY_RUN_LOG.md`](../FACTORY_RUN_LOG.md).

### Kravspec til kontrakter

Start pipelinen på husregel-registeret (`docs/plan/kravspec/husregel-register.yaml`). Arkitekturrådet, kontraktrådet og opgaveproducenten kører med profilerne; styregruppen godkender ved arkitektur-gaten og kontrakt-gaten (med arbejdsplan og skaleringsplan). Pipelinen skal stå i `contracts_approved`; går den videre i skabelonsporet, afviser milestonen den.

### Milestonen

Målprojektet er sit eget git-repo med en `main`-branch, fx `/srv/dor/projects/husregel-register`. Hver kommando læser pipelinen direkte fra DOR (`--workflow`) og regner alle fingeraftryk efter: arbejdsplan, kontrakter, kravspec (mod plan og revision) og arkitektur. Passer de ikke, sker der intet.

**Fra GUI'en (anbefalet).** Start milestonen og lad arbejderen følge styregruppens beslutninger:

```bash
A=http://localhost:8000; O=<org>; W=<workflow-id>; R=/srv/dor/projects/husregel-register
C="--api $A --organization $O --workflow $W"
python -m execution.first_run start $C --repo $R --actor <dig>
python -m execution.first_run follow --organization $O --workflow $W --repo $R   # kør i tmux eller screen
```

Derefter beslutter styregruppen under **Fabrik → Kørsel**: "Kør sprint 1", "Gennemse sprint 1" (godkend, godkend med rettelse eller kassér), "Kør sprint 2", …, "Afslut milestonen" og "Godkend milestonen". GUI'en tilbyder kun det næste skridt, der giver mening, og kun én beslutning ad gangen pr. milestone; kun administratorer i organisationen kan beslutte. Arbejderen tager beslutningen, kontrollerer pipelinen fra DOR igen og udfører den med den, der besluttede, som aktør; udfaldet står under "Beslutninger" og i kørselsloggen (`command_started`, `command_finished`, `command_failed`). Stopper arbejderen midt i en kommando, meldes den som mislykket ved næste start, så milestonen ikke låses.

**Fra kommandolinjen** (samme skridt, uden GUI):

```bash
python -m execution.first_run sprint $C --repo $R --actor <dig> --number 1
python -m execution.milestone --repo $R --organization $O --milestone M1 review-sprint --sprint 1 --decision approved --reviewer <dig>
python -m execution.first_run sprint $C --repo $R --actor <dig> --number 2
python -m execution.milestone --repo $R --organization $O --milestone M1 review-sprint --sprint 2 --decision approved --reviewer <dig>
python -m execution.first_run finish $C --repo $R --actor <dig>
python -m execution.first_run report $C > M1-gennemloeb.json
python -m execution.milestone --repo $R --organization $O --milestone M1 approve --approver <dig>
```

Efter godkendelsen skubber du `milestone/M1` og fletter den ene PR til `main` i målprojektet. Derefter:

```bash
python -m execution.milestone --repo $R --organization $O --milestone M1 mark-merged --main-sha <sha> --actor <dig>
```

Det sætter `known-good/M1`, tager en verificeret `git bundle`, kopierer milestone-tilstand og release-bevis og lægger dem i Object Storage med kontrolsum.

Fabrikkens filer er delt pr. organisation: milestone-tilstand i `$DOR_MILESTONE_DIR/<org>/`, agentlogs i `$DOR_AGENT_LOG_DIR/<org>/`, backup i `<backup-dir>/<org>/<milestone>/` og i Object Storage under `dor/<org>/<milestone>/`. En milestone-fil fra en anden organisation afvises, også hvis den lægges i den forkerte mappe.

## Hvad "bestået" betyder

Rapporten (statistikken under Fabrik → Kørsel → Afslutning og `first_run report`) siger for hvert led, om det kørte automatisk, blev udført af et menneske eller blev sprunget over, og tæller kontrakt- og kontrolfund, integrationsfejl, testkørsler, rework, genopbygninger og menneskelige indgreb. Et bestået første gennemløb betyder kun det, rapporten viser. Hypotesen, der skal afprøves, er: to uafhængige kodeagenter med de samme godkendte kontrakter producerer ændringer, der integreres og består den samlede kontrol.

## 7. Hvad der måles

Statistikken står i milestonens tilstand og i release-beviset: pr. rolle og producent, pr. promptversion og pr. koder og opgavetype. Den er grundlaget for at afgøre, om rådene gøres obligatoriske og skabelonsporet fjernes.
