# CI Gates — Lint og Typecheck

Denne fil beskriver de to baseline-gates, der blev indført i fase A3:

1. **Ruff baseline gate** (blokerende — en del af `lint`-jobbet i `phase7.yml`).
2. **Mypy baseline gate** (advarselstilstand — separat `typecheck`-job, **ikke** på `release-candidate`'s `needs`-liste).

Begge gates følger samme mekanik: en indfrosset baseline af eksisterende overtrædelser
tolereres, mens **nye** overtrædelser fejler gaten med exit-kode 1. Baser mår kun
skrumpe — de kan aldrig vokse uden en eksplicit, revisioneret `--update`.

## Ruff (blokerende)

- **Regelsæt** (`ruff.toml`): `E4`, `E7`, `E9`, `F`, `B008` med `target-version = "py311"`.
- **Per-file-ignores**: `B008` (funktionkald i default-argumenter, fx FastAPI `Depends`)
  er ignoreret for `api/endpoints/**`.
- **Pin**: `ruff==0.16.4`. Gaten afviser at køre med en anden version (exit 2),
  fordi en ny ruff-version kan rapportere forskelligt og derved gøre basinen
  inkomparabel.
- **Baseline**: `ci/lint/ruff_baseline.json` (922 overtrædelser ved indførelsen,
  genereret 2026-12-01 ved commit `6337559`). Filen registrerer
  `generated`, `commit`, `ruff_version`, `count` og `violations`. Alle stier i
  basinen er repo-relative, så basinen er runner-uafhængig.
- **Kørsel i CI**: `python scripts/ruff_baseline.py` som sidste trin i `lint`-jobbet.

### Sådan skrumpes basinen

```bash
# 1. Ret eksisterende overtrædelser (fx én fil eller ét regel-område ad gangen)
# 2. Regenerér basinen — forældede indgange beskæres automatisk
python scripts/ruff_baseline.py --update
# 3. Verificér at gaten stadig er grøn
python scripts/ruff_baseline.py
```

Gaten udskriver en `note:`-linje med antallet af forældede indgange, når der er
noget at skrumpe. Commit altid scriptet, basinen og rettelserne i samme PR, så
`main` altid er grøn.

## Mypy (advarselstilstand, ikke-blokerende)

- **Omfang**: `execution/`, `domain/`, `services/`.
- **Pin**: `mypy==2.4.1` med `--explicit-package-bases` (nødvendigt, ellers
  fejler mypy med "Source file found twice"). Jobbet installerer
  `requirements.lock` først, så import-overfladen svarer til basinen.
- **Baseline**: `ci/typecheck/mypy_baseline.txt` (356 fejl-linjer ved
  indførelsen). Én fejl-linje pr. fund, relative stier.
- **Kørsel i CI**: separat job `typecheck` (name: `Mypy (warning mode)`).
  Jobbet er bevidst **ikke** tilføjet `release-candidate`'s `needs`-liste:
  eksisterende fejl blokerer ikke merges, men **nye** typefejl fejler jobbet
  og bliver synlige på PR'en.

### Sådan gøres mypy blokerende (pakke for pakke)

Gaten bliver blokerende ved at flytte en pakke ud af det tolererede sæt, når
dens fejl er rettet:

1. Ret alle fejl for én pakke (fx `domain/`) lokalt:
   `mypy --explicit-package-bases domain/`.
2. Kør `python scripts/mypy_baseline.py --update` og verificér, at
   `ci/typecheck/mypy_baseline.txt` ikke længere indeholder linjer for pakken.
3. Fjern pakken fra `PACKAGES`-toleransen i `scripts/mypy_baseline.py`, så
   pakken i stedet håndhæves med en ren `mypy --explicit-package-bases <pakke>`
   i CI.
4. Tilføj til sidst `typecheck` til `release-candidate`'s `needs`-liste, når
   alle tre pakker er blokerende.

## Lokal brug

```bash
# Ruff gate (hurtig)
python scripts/ruff_baseline.py

# Mypy gate (langsom; kræver mypy==2.4.1 på PATH eller i .venv-test-ci)
python scripts/mypy_baseline.py

# Nye overtrædelser tilladt under aktiv udvikling? Nej — ret dem eller
# (kun ved dokumenteret, gennemgået beslutning) regenerér basinen med --update.
```
