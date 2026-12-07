# Bot-prompts — fase A og frem

Arbejdsplan for de fire udviklingsbots. Styrende dokument:
[`docs/plan/FAERDIGGOERELSESPLAN.md`](../FAERDIGGOERELSESPLAN.md) (plan v14,
markeret historisk af A4) og Færdiggørelsesplan v3.0 (arbejdsplan).

## Status

| Bot | Leverancer | Branch(e) | Status |
|---|---|---|---|
| 1 — Fundament | A0 → A2 (inkl. A1) | `feat/a0-reproducible-test-env`, `feat/a2-dead-code-cluster` | **Udsendt** |
| 2 — Kvalitet | A3 → A4 (A4 først efter A2 er merged) | `feat/a3-ci-lint-gates`, `feat/a4-test-env-docs` | **Udsendt** |
| 3 — Kravgrundlag | B1, B2/B2b, B3, B4 + D0 (fase I-kravkladde) | kladdeleverandør (uden shell); projektchefen udfører og leverer | **Udsendt** 2026-12-02 — identitetslæsning bekræftet |
| 4 — Opdragskontrol | C1–C5 | reviewer (uden shell); projektchefen udfører og leverer | Kickoff klar: `KICKOFF_BOT3_BOT4.md` — udsendes når fase B's afslutningskriterium er opfyldt |
| 5 — D1-kravspec | D1 acceptkriterier + Forgejo-kontrakt | kladdeleverandør (uden shell) | **Udsendt** 2026-12-02: `KICKOFF_BOT5_BOT6.md` |
| 6 — D2-kravspec | D2 ejerskab/stop/handoff/fejlklassifikator | kladdeleverandør (uden shell) | **Udsendt** 2026-12-02: `KICKOFF_BOT5_BOT6.md` |

## Trufne beslutninger

- **Beslutning 2 (JA):** hele den døde klynge i bilag B slettes i A2 — ikke stykvis.
- **Beslutning 9 (JA):** `make test-ci` er definitionen på "grøn".

## Samling (projektchefens ansvar)

Rækkefølge: **A0 → A2 → A4 → A3 → A6**, derefter B og C. Hver PR merges
af Søren. Ingen bot ændrer en anden bots filer (se hvert prompt). A6 er
ikke en bot-opgave (GitHub-indstillinger + Sørens login).

Bemærk: Bot 1 og 2 strandede, fordi de ikke har shell og derfor ikke kan
køre den obligatoriske preflight. Bot 3 og 4 udsendes derfor i Model 2:
uden shell arbejder de som kladdeleverandør (Bot 3) hhv. reviewer (Bot 4),
og projektchefen udfører, verificerer og leverer. Se
`KICKOFF_BOT3_BOT4.md`.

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
