# TEST_ENV_DIFF.md — afvigelser mellem `make test-ci` og `DOR CI`

Referencekørsel: `DOR CI` run `46691808397` på `main` = `4e7dab3` —
`test (3.11)` success, `test (3.12)` success, `security` success,
`PostgreSQL migration graph` success; `Merge Gate & Diff Integrity` success;
`Phase 7 gates` success. (VERIFIED via GitHub Actions.)

## Første kørsel: 26 afvigelser

Første `make test-ci`-kørsel på `4e7dab3` i et nyt venv
(`.venv-test-ci`, Python 3.12.14, `requirements.lock` med hashes):
**2793 passed, 26 failed, 18 skipped** (16 min 12 s).

Alle 26 er klassificeret. **Resultat: 26 × miljø, 0 × ægte. A5 oprettes
derfor ikke.**

## Rodårsager (miljø)

### M1 — git resolves til et wrapper-script, der kræver `HOME` (25 tests)

`shutil.which("git")` fandt `/home/appuser/.local/bin/git` (wrapper-script,
linje 5: `HOME: parameter not set or null`). Patch-sandboksen i
`phase4/implementation_agent/patch_adapter.py` (`_apply_in_sandbox`)
saniterer bevidst miljøet (`PATH=os.defpath`, ingen `HOME`), så wrapperen
fejler: `PatchWorkspaceError: could not initialize isolated Git patch
context`. De berørte runtime-flows returnerer derefter
`ExecutionStatus.FAILED` / `conflict` i stedet for `succeeded`.

I CI resolves `git` til `/usr/bin/git` og fejlen findes ikke.

Fejltekst (deterministisk, også i isoleret kørsel):
`AssertionError: assert 'VALUE = 1\n' == 'VALUE = 2\n'` og
`AssertionError: assert 'conflict' == 'succeeded'`.

Berørte tests (25):
- `tests/services/test_factory_integration_controller.py` (4)
- `tests/phase4/test_governed_patch_execution.py` (8)
- `tests/phase4/development_governance/test_bootstrap.py` (1)
- `tests/execution/test_milestone.py` (11)
- `tests/e2e/test_multi_bot_factory_contract.py::test_mbf14_twenty_integrators_converge_to_one_receipt_and_one_pr` (1)

### M2 — arvet global git-config i sandboxen (delfaktor i M1)

Sandboxens globale git-config havde `commit.gpgsign=true` (SSH-signering).
Testene opretter egne git-repos og arver configen, så cherry-pick/commit i
testsandkassen fejler. Bemærk: M2 alene var **ikke tilstrækkelig** til at
fjerne fejlene — M1 var den bærende årsag; begge er rettet i `make test-ci`
(`GIT_CONFIG_GLOBAL` → tom fil; `PATH` med standardmapper først).

### M2b — `init.defaultBranch = main` må ikke sættes globalt (1 test)

Under klassifikationen viste sig en fjerde miljøafhængighed:
`tests/services/test_forgejo.py::test_main_the_milestone_branch_and_known_good_tags_are_pushed`
assert'erede `git branch --list` i et bare remote-repo. Sættes
`init.defaultBranch = main` globalt, peger bare-repos HEAD på `main` efter
init, og outputtet får `*`-markeringen: `['*', 'main', 'milestone/m1']`.
CI's miljø sætter den ikke — derfor fejlede testen kun med den første
gitconfig-forsøgsrettelse. `make test-ci`'s `GIT_CONFIG_GLOBAL`-fil er
derfor tom (fjerner kun arvet signering). Fejltekst:
`AssertionError: assert ['*', 'main', 'milestone/m1'] == ['main', 'milestone/m1']`.

### M3 — timing-følsomhed under CPU-begrænsning (1 test)

- `tests/dashboard/test_build_identity_app.py::test_login_sidebar_shows_build_and_revision`
- Fejltekst: `RuntimeError: AppTest script run timed out after 5(s)`
  (Streamlit `AppTest` med fast 5 s-timeout).
- Består i CI (run `46691808397`); fejler kun, når værtsprocessen er
  CPU-begrænset. Klassificeret **miljø**. Obs: en fast 5 s-timeout er
  skrøbelig overfor langsomme værter — flagges som muligt fremtidigt fund,
  men er ikke en fejl i leverancen og ikke en opgave for A5.

## Verifikation af klassifikationen

| Klynge | Kørsel efter miljørettelserne | Resultat |
|---|---|---|
| `test_factory_integration_controller.py` | isoleret, tom `GIT_CONFIG_GLOBAL` | 6 passed |
| `test_governed_patch_execution.py` + `test_bootstrap.py` | isoleret, tom `GIT_CONFIG_GLOBAL` + `PATH` | 35 passed, 1 skipped |
| `test_milestone.py` + `test_multi_bot_factory_contract.py` + `test_build_identity_app.py` | isoleret, samme miljø | 32 passed, 1 failed (M3) |
| `test_forgejo.py` | isoleret, tom `GIT_CONFIG_GLOBAL` | 10 passed (inkl. M2b-testen) |
| Fuldt `make test-ci` på `4e7dab3` | miljørettelserne indbygget i targetet | **2818 passed, 1 failed (M3), 18 skipped** (15 min 15 s); CI's grønne kørsel = 2819 passed — forskellen er udelukkende M3 |

## UNKNOWN

- Python 3.11 er ikke installeret i det lokale miljø; 3.11-konfigurationen
  er derfor kun verificeret via CI (`DOR CI` på push til `main`).

## Konklusion

Ingen af de 26 afvigelser er ægte fejl. Med `make test-ci`'s miljørettelser
matcher den lokale suite CI's resultat. **A5 oprettes ikke** på dette
grundlag. Planens tidligere A5-kandidater (patch-materialisering
`VALUE = 2` → `1`, receipt-replay `conflict` i stedet for `succeeded`,
milepælsvalideringsrækkefølge, pakkekontrol-flow) er **gendrevet som
miljøartefakter** (M1/M2) — ikke som kodefejl.
