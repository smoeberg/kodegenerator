# Bot-prompts — fase A og frem

Arbejdsplan for de fire udviklingsbots. Styrende dokument:
[`docs/plan/FAERDIGGOERELSESPLAN.md`](../FAERDIGGOERELSESPLAN.md) (plan v14,
markeret historisk af A4) og Færdiggørelsesplan v3.0 (arbejdsplan).

## Status

| Bot | Leverancer | Branch(e) | Status |
|---|---|---|---|
| 1 — Fundament | A0 → A2 (inkl. A1) | `feat/a0-reproducible-test-env`, `feat/a2-dead-code-cluster` | **Udsendt** |
| 2 — Kvalitet | A3 → A4 (A4 først efter A2 er merged) | `feat/a3-ci-lint-gates`, `feat/a4-test-env-docs` | **Udsendt** |
| 3 — Kravgrundlag | B1, B2/B2b, B3, B4 | `feat/b1-requirements-dialog`, `feat/b2-repo-requirements-draft`, `feat/b3-readiness-schema`, `feat/b4-change-prompts` | Kladde — udsendes når fase A er grøn |
| 4 — Opdragskontrol | C1–C5 | `feat/c1-traceability-matrix`, `feat/c2-forward-control`, `feat/c3-backward-control`, `feat/c4-nfr-control`, `feat/c5-traceability-view` | Kladde — udsendes når fase B's afslutningskriterium er opfyldt |

## Trufne beslutninger

- **Beslutning 2 (JA):** hele den døde klynge i bilag B slettes i A2 — ikke stykvis.
- **Beslutning 9 (JA):** `make test-ci` er definitionen på "grøn".

## Samling (projektchefens ansvar)

Rækkefølge: **A0 → A2 → A4 → A3 → A6**, derefter B og C. Hver PR merges
af Søren. Ingen bot ændrer en anden bots filer (se hvert prompt). A6 er
ikke en bot-opgave (GitHub-indstillinger + Sørens login).

## Fælles regler for alle bots (gentaget i hvert prompt)

1. `AGENTS.md` er obligatorisk: preflight (`git fetch origin --prune &&
   python scripts/repository_state.py --base origin/main --validate`),
   evidensmærkerne VERIFIED / INFERRED / STALE / UNKNOWN i alle påstande.
2. Én leverance = én PR. Ingen stablede PR'er, ingen force push.
3. Evidensblok i hver PR-beskrivelse: branch, HEAD, `origin/main`,
   ahead/behind, canonical alembic-head.
4. Test med i hver PR. Et afslutningskriterium skal kunne efterprøves med
   en kommando af en anden.
5. Ingen nye dependencies, ingen omfattende refaktorering uden for
   leverancens filer.
