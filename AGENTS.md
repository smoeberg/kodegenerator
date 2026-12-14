# Repository-first agent protocol

This file is the mandatory operating contract for every human-operated or
autonomous coding agent working in this repository.

## Authority order

Current repository evidence has this precedence:

1. fetched `origin/main`
2. the active pull-request head
3. production code, tests, migrations, and CI configuration
4. `docs/CURRENT_STATE.json` and other repository documentation
5. conversations, memories, audit reports, and roadmaps

Memory is historical context, never evidence of current implementation state.

## Mandatory preflight

Before analysis, planning, or mutation, run:

```bash
git fetch origin --prune
python scripts/repository_state.py --base origin/main --validate
```

The response or pull-request description must state the active branch, HEAD,
`origin/main`, ahead/behind counts, dirty state, and canonical Alembic head.
If fetch or validation cannot be completed, stop and label repository status
`UNKNOWN`; do not infer it from memory.

## Evidence labels

Material status claims must be classified as:

- `VERIFIED`: observed in the fetched repository, CI, or GitHub state
- `INFERRED`: derived from verified evidence but not directly proven
- `STALE`: present only in older documentation, audit, or memory
- `UNKNOWN`: not accessible or not verified

Never call a phase missing, complete, green, or merged from memory alone.

## Completion plan

The binding plan for completing DOR is
[`docs/plan/FAERDIGGOERELSESPLAN_V3.md`](docs/plan/FAERDIGGOERELSESPLAN_V3.md)
(Danish, version 3.0). The former
[`docs/plan/FAERDIGGOERELSESPLAN.md`](docs/plan/FAERDIGGOERELSESPLAN.md)
is historical and must not be used as the active completion plan. The approved
house rules for generated code are
[`docs/plan/HUSREGLER_V1.md`](docs/plan/HUSREGLER_V1.md).
Where older documentation, roadmaps, or audits disagree with v3.0, v3.0 wins;
repository evidence still has the precedence given above.

Key consequences for agents working on the completion:

- The pipeline (`/pipeline/start`, `runtime/pipeline_orchestrator.py`) is the
  backbone and the only track. Do not extend the Swarm track; it is being
  retired. The nine-page GUI chain is kept for maintenance only.
- DOR does not build its own coding agent. Ready-made coding agents (first
  Claude Code and Codex) run as workers under DOR's control through a worker
  adapter. `phase4/implementation_agent`, `generation/scaffold_engine`, and
  `generation/contract_generator` are scheduled for replacement.
- Every artifact carries the requirement ids and the requirement
  specification version it was derived from; every agent job gets a job
  record.
- `main` is the shared foundation. Code is collected in short-lived
  milestone branches that are rebased onto the latest `main` at every sprint
  start; only a milestone branch goes to `main`, after human approval. Every
  work package is bound to a commit, a requirements revision, and a contract
  version, and is rebased and re-checked when any of them becomes stale.
- Foundation principle: DOR is role-process logic. The process is a fixed
  chain of roles in `config/role_process/catalog.v2.yaml` (data, approved by
  the project board); `domain/role_process.py` validates it and the
  pipeline takes every job's role from it. A role is a prompt plus a context
  packet in a fresh job, so any agent may hold any role. On the same work
  package a control role (code auditor, context controller, reviewer) comes
  from a different producer (brand) and runs in a different session than the
  role it controls; it gets a fixed context packet, never the controlled
  agent's conversation. If independence cannot be verified, the assignment
  is rejected; with no other producer available, control waits. Do not add
  roles or task types in code; change the catalog.
- Governance follows PRINCE2 Agile (plan decision 40): the human is the
  project board and the only role that decides or approves. Product owner
  (owns the kravspec and the mandate check of the whole), system architect
  (owns the architecture), project manager, quality manager and release
  manager are agent roles that own an artefact, steer and recommend; they
  never approve. Prompts are versioned data, not code (decision 42).
- Generated code that fails is discarded and rebuilt rather than debugged,
  after the cause has been found in the agent log and fixed in the input
  (requirements, contract, prompt). Every agent job keeps an immutable agent
  log.
- Governance v0 (below) is relaxed for the completion work: the Human Owner
  approves scope and solution through the pull request, and the full
  ProblemBrief role sequence is not required. Tenant isolation, authority
  boundaries, and fail-closed behavior remain untouched, and every change
  still needs branch isolation, executable tests, and the checks in the
  change protocol.

## Development Governance v0

For changes after governance boundary
`7f91611e2a3f0bf81449551f72a85418f3f27e3d`, the mandatory development-
governance contract is `docs/GOVERNANCE_V0.md` and the executable routing
surface is `phase4.development_governance`.

WQ-101 through WQ-104 are explicitly grandfathered. This prospective rule does
not retroactively invalidate their approved artifacts.

Semantic changes must not move directly from one proposing agent to coding.
They must be routed automatically through the Governance v0 sequence:

```text
ProblemBrief
-> Product Owner problem approval
-> Orchestrator design
-> Product Owner exact solution approval
-> Coder
-> deterministic Evidence Gate
-> Auditor proof/conformance verification
-> Independent Reviewer
```

The Human Owner is not the normal prompt router or scheduler for these roles.
`GovernanceCoordinator` owns sequencing once distinct role providers are bound.

### Provider-neutral governance resolution

Governance roles (GovernanceCoordinator, Product Owner, Orchestrator, Coder,
Auditor, Independent Reviewer) resolve their LLM provider through the
provider-neutral connection model, never through OpenAI-specific configuration:

- `GovernanceCoordinator` uses the tenant-configured provider connection
  (for example `mistral-eu-01`).
- The API key is resolved internally via `BotProviderCredentialStore`; it is
  never an environment-variable contract.
- Provider, endpoint, and model come from the Bot Catalog, not from process
  environment variables.
- `OPENAI_API_KEY` must not be required for governance. OpenAI remains one
  possible provider, not a system dependency.
- Coders and the four governance roles use the same provider-neutral
  resolution path.
- The five roles retain separate logical provider identities (`provider_id`
  must remain pairwise distinct in governance bootstrap).
- Credentials must never be returned to the GUI, logs, or audit output.

A semantic change is any change to domain meaning, lifecycle/state transitions,
persisted meaning, consistency or concurrency guarantees, dependency semantics,
authority boundaries, acceptance invariants, explicit non-goals, or approved
scope. If an agent cannot determine whether one of those dimensions changes,
it must fail closed to the semantic gates. Ordinary technical difficulty is
not an escalation.

Mechanical work may use the safe harbor only when it preserves the exact
approved observable contract. Scope expansion discovered during design returns
to a newer ProblemBrief; it cannot be silently approved only at the solution
gate.

No claimed artifact fact may be promoted to review merely from a coder report.
Source-of-truth identity, lineage, diff, tests, CI/migration/dependency evidence
must be checked deterministically where possible. The Auditor owns the semantic
residue, including whether proof construction actually exercises its claimed
invariant and whether the artifact conforms to the exact approved solution.

## Change protocol

- Search for an existing canonical component before creating a new model,
  service, agent, migration hierarchy, or runtime path.
- Create changes on a separate branch from the fetched approved base; never
  write directly to `main`. When a governed WorkUnit supplies an exact approved
  integration/base SHA, that immutable SHA is the base for that WorkUnit.
- Preserve one canonical runtime identity and extend existing boundaries where
  possible.
- Keep the diff within the requested scope and add executable tests.
- Run `python scripts/repository_state.py --base origin/main --validate`, the
  relevant tests, and `python scripts/ci_merge_gate.py --base origin/main
  --head HEAD` before publication where those checks apply to the target branch.
- Report exact commit SHAs and distinguish locally run checks from CI results.

## Prohibited behavior

- Do not use conversation history as the source of truth for repository state.
- Do not invent files, commits, test results, PRs, or merge status.
- Do not duplicate canonical architecture because an older audit proposes a
  different directory or class name.
- Do not continue when the target repository, branch, or relevant source files
  cannot be read.
- Do not bypass Development Governance v0 by asking the Human Owner to manually
  relay routine Product Owner, Auditor, Reviewer, or Coder prompts.
