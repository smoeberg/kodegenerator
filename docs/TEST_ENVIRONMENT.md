# TEST_ENVIRONMENT.md — det låste testmiljø

`make test-ci` er definitionen på "grøn" (færdiggørelsesplan, beslutning 9).
Den opsætter præcis det miljø, `DOR CI` kører i, og kører den fulde suite.
To personer, der kører `make test-ci` på samme commit, skal kunne forvente
samme resultat.

## Miljøet (1:1 med `.github/workflows/ci.yml`)

| Element | Værdi |
|---|---|
| Python | 3.12 (standard, som på PR); `make test-ci PY=python3.11` svarer til push-til-`main`-konfigurationen |
| Afhængigheder | `pip install --require-hashes -r requirements.lock` (hash-pinned; samme lock som CI) |
| Kildekompile | `python -m compileall -q .` |
| Alembic-head | verificeret som præcis én og lig `docs/CURRENT_STATE.json` → `canonical_alembic_head` |
| Database | `DATABASE_URL=sqlite:///./dor_runtime.db`, `rm -f dor_runtime.db` + `alembic upgrade head` før suiten |
| Miljøvariabler | `DOR_ENV=test`, `DOR_JWT_SECRET_KEY=ci-only-test-secret-change-me`, `DOR_ADMIN_USERNAME=admin`, `DOR_ADMIN_PASSWORD=ci-admin-password`, `DOR_ENCRYPTION_KEY=32-byte-fernet-key-string-placeholder==`, `PYTHONPATH=.`, `TMPDIR=/tmp` |
| Git | system-git fra standardstien (`/usr/bin/git`), `GIT_CONFIG_GLOBAL` peget på en tom venv-lokal fil — fjerner arvet global signering og `init.defaultBranch`, så testene ikke arver værten |
| Suite | `pytest -q --cov --cov-config=.coveragerc --cov-report=term-missing:skip-covered --cov-report=xml:coverage.xml` |

## Git-kravet

Patch-udførelsen (`phase4/implementation_agent/patch_adapter.py`) isolerer
git-kald med etsaniteret miljø uden `HOME` og forventer en rigtig git-binær
fra systemstien. Hvis `git` på maskinen er et wrapper-script (fx i
`~/.local/bin`), der kræver `HOME`, fejler patch-sandboksen deterministisk.
`make test-ci` forhindrer det ved at sætte `PATH` med standardmapperne først
og `GIT_CONFIG_GLOBAL` til en ren fil. Arbejder man uden for `make test-ci`,
skal man selv sørge for tilsvarende miljø.

## Hvad `make test-ci` ikke gør

- Den installerer ikke Bubblewrap; sandbox-relaterede tests skipper, hvis
  `bwrap` mangler.
- Den kører ikke CodeQL, Bandit/pip-audit, PostgreSQL migration graph,
  SDK-proxy-matrix eller Branch coverage gate — det er separate CI-jobs.
- Python 3.11 kræver en tolk på maskinen; CI kører den på push til `main`.

## Om `DELIVERY_*`-filnavnene

Efterprøvet 1. december 2026 på `main`: dokumentationen i repoet refererer
videre til leverancebeviset gennem filen `docs/DELIVERY_********.md`, og den
fil hedder faktisk med **otte bogstavelige stjerner** i navnet (sporet i git
siden 6. september 2026, commits `b2b33f9`, `5d5bed7`, `6418686`). Det er
altså ikke et jokertegn i denne tekst — filen findes præcis sådan. Dens
komplement hedder `docs/DELIVERY_VERIFICATION_HANDOFF.md`. Ethvert fremtidigt
opslag efter `DELIVERY_`-filer skal derfor escape stjernerne, ellers rammer
glob'et de to konkrete filnavne og spørgsmålet opstår igen.
