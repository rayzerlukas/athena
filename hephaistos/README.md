# hephaistos

**Status: design only.** This document defines the workflow and architecture so it can be
implemented step by step. Nothing here is built yet. See [Roadmap](#roadmap).

hephaistos is the automated development pipeline for this monorepo: an idea written as a
GitHub issue becomes a specified, implemented, independently validated and released change,
without manual work in between, and with stricter validation than an interactive session.
Humans decide only where the risk requires it.

Named after the smith of the gods who forged their tools. Its roles:

| Role | Name | Myth | Does |
|---|---|---|---|
| Specification and plan | **Daidalos** | the master architect | turns an issue into a spec, acceptance criteria and a plan |
| Implementation | **Hephaistos** | the smith | writes code, tests and docs on a branch and opens the PR |
| Review and acceptance | **Argos** | the giant with a hundred eyes | reviews, verifies every acceptance criterion with evidence, attacks risky changes |
| Gate | **Talos** | the bronze guardian built by Hephaistos | decides from fixed rules whether a PR merges automatically or waits for a human |
| Notifications | **Hermes** | the messenger | reports to Telegram: waiting for you, stuck, released, failed in production |

## Contents

- [Principles](#principles)
- [Workflow](#workflow)
- [State machine](#state-machine)
- [Validation layers](#validation-layers)
- [Risk classes and the gate](#risk-classes-and-the-gate)
- [Architecture](#architecture)
- [Orchestration modes](#orchestration-modes)
- [Agent contracts](#agent-contracts)
- [Configuration](#configuration)
- [Security and guardrails](#security-and-guardrails)
- [Usage budget](#usage-budget)
- [Observability](#observability)
- [Planned layout](#planned-layout)
- [Roadmap](#roadmap)
- [Open questions](#open-questions)

## Principles

1. **Who writes the code does not approve it.** Implementation, review and acceptance are
   separate agent runs with separate instructions and permissions. No self-grading.
2. **Deterministic checks first, AI judgement second.** Everything a program can check is
   checked by a program (CI). AI reviewers add findings; they can never turn a red CI green.
3. **Risk decides the gate, not the AI.** The risk class comes from fixed path rules. Agents
   cannot classify their own change.
4. **Evidence or it didn't happen.** Every acceptance criterion and every review finding needs
   evidence: a test, a command and its output, or a concrete failing input.
5. **GitHub is the source of truth.** State lives in labels, specs in issue comments, code in
   PRs, verdicts in reviews, logs in workflow runs. Everything is visible and can be taken
   over by hand at any point.
6. **The core is independent of the conductor.** State transitions, the gate, budgets and
   notifications live in a small Python library; agent instructions live in Markdown files.
   GitHub Actions and a future orchestrator both use the same core
   ([Orchestration modes](#orchestration-modes)).
7. **Claude via the owner's subscription.** Agents run Claude Code authenticated with an OAuth
   token from the subscription (`claude setup-token`), never with a pay-per-token API key.

## Workflow

```
  owner: issue + label "auto"
        │
        ▼
 ① Daidalos ─── spec, acceptance criteria, plan, affected areas  → issue comment
        │        (questions? → label needs-human, stop)
        ▼
 ② Hephaistos ─ branch auto/<issue>-<slug>: code, tests, docs → pull request
        │
        ▼
 ③ CI ───────── deterministic validation (layers A)            red → ② fix (max 3)
        │
        ▼
 ④ Argos ────── review · acceptance · attack (risky only)      findings → ② fix (max 3)
        │
        ▼
 ⑤ Talos ────── risk class from paths + all checks + verdicts
        ├── auto-merge allowed  → squash merge
        └── human required      → label needs-human, Hermes notifies, wait
        │
        ▼
 ⑥ Release ──── release workflow (SemVer from commit types), image to GHCR
        │
        ▼
 ⑦ Deploy ───── staging on the server → smoke tests → production; rollback on failure
        │
        ▼
 ⑧ Observe ──── health checks, nightly checks, alerts → new bug issue (label auto?) → ①
```

Every stage writes a short, structured result (see [Agent contracts](#agent-contracts)) so
that the next stage, and a human, can pick up from there.

## State machine

State is stored as labels (prefix `forge:`) on the issue and its PR. Exactly one state label
is set at a time; transitions are done only by the core library (`state.py`), never by hand
in workflow YAML.

| State | Set by | Next |
|---|---|---|
| `forge:queued` | owner adds `auto` | Daidalos starts → `forge:specifying` |
| `forge:specifying` | Daidalos | spec posted → `forge:spec-ready`; open questions → `forge:needs-human` |
| `forge:spec-ready` | Daidalos (or owner, after editing the spec) | Hephaistos starts → `forge:building` |
| `forge:building` | Hephaistos | PR opened → `forge:validating` |
| `forge:validating` | CI | green → `forge:reviewing`; red → `forge:fixing` |
| `forge:reviewing` | Argos | approve → `forge:gate`; changes requested → `forge:fixing` |
| `forge:fixing` | Hephaistos | pushed fix → `forge:validating`; attempts exhausted → `forge:needs-human` |
| `forge:gate` | Talos | auto-merge → `forge:merged`; human required → `forge:needs-human` |
| `forge:needs-human` | any stage | owner resolves and sets the state to continue, or closes |
| `forge:merged` | Talos / merge | release → `forge:released` |
| `forge:released` | release workflow | deployed → `forge:deployed`; failed → bug issue |
| `forge:deployed` | deploy | final |
| `forge:stopped` | owner (label `stop`) | nothing runs until removed |

Counters as labels (`forge:fix-1` … `forge:fix-3`) limit fix rounds per PR.

## Validation layers

### A. Deterministic, on every PR (required checks)

| Check | Catches |
|---|---|
| ruff lint and format, `uv lock --check` | style, obvious errors, stale lockfile |
| strict type checking (pyright or mypy) | wrong types, unhandled `None` |
| unit and database tests | logic errors |
| diff coverage (e.g. ≥ 90 % of changed lines) | new code without tests |
| property-based tests (Hypothesis) for parsers and time logic | edge cases (sheet names, `/abgabe`, schedules, DST) |
| golden/contract tests (recorded, anonymised ILIAS pages; MCP tool schemas; bot texts) | unnoticed interface changes |
| migration test: database of the last release → upgrade → checks | broken upgrades |
| end-to-end: `docker compose up` with the real images, health checks, MCP client calls, bot against a fake Telegram API, `.env.example` loads | integration bugs (e.g. nested data dirs, empty env values) |
| docs check: every setting documented in `configuration.md` and `.env.example`, links valid | stale docs |
| security: gitleaks, dependency audit (pip-audit/OSV), static analysis (Semgrep/Bandit), image scan (Trivy) | secrets, vulnerable dependencies, risky code |

### B. Scheduled (nightly)

- **Mutation testing** of core modules (e.g. mutmut): checks that tests actually detect
  injected bugs.
- **Live smoke tests** (read-only): one ILIAS course crawl, connector queries, bot health.
  Detect changes on the outside (KIT, PFERD, Telegram) before they hit daily use.

### C. AI reviewers (Argos), on every PR

| Reviewer | Mandate | Output |
|---|---|---|
| Review | find bugs; every finding needs a concrete failure scenario | review comments + `VERDICT` |
| Acceptance | verify each acceptance criterion with evidence; no evidence = not met | checklist with evidence + `VERDICT` |
| Attack (risk ≥ high) | try to bypass auth, inject prompts through documents, escape paths, leak secrets | findings + `VERDICT` |
| Docs reader (optional) | can someone set up and use the change from the docs alone? | findings |

### D. Deployment

Staging instance with its own database → smoke tests → production → health checks →
automatic rollback to the previous image if checks fail.

## Risk classes and the gate

Talos is **not** an agent. It is a deterministic function:

```
inputs:  changed files, risk rules, CI status, Argos verdicts, labels, budget
output:  merge | wait-for-human (with reason)
```

Risk rules (`risk.yml`, highest matching class wins):

| Class | Examples (paths) | Gate |
|---|---|---|
| `low` | `docs/**`, `**/tests/**`, bot texts | auto-merge when all checks are green |
| `medium` | application code not listed elsewhere | auto-merge only if Argos approves without findings |
| `high` | `athena/src/athena/connector/**`, `athena/src/athena/ilias/**`, `**/migrations/**`, `**/config.py`, `pyproject.toml`, `uv.lock`, `Dockerfile`s, `docker-compose*.yml` | always a human |
| `forbidden` | `.github/workflows/**`, `.github/agents/**`, `.github/risk.yml`, `hephaistos/**` | agents must not touch; PR is closed and flagged |

A change to the pipeline itself is always made by a human.

## Architecture

### Components

```
┌──────────────────────────── conductor (replaceable) ─────────────────────────────┐
│  Mode A: GitHub Actions workflows        Mode B: orchestrator service            │
│  (events: issues, labels, PRs, checks)   (queue, scheduler, webhooks/polling)     │
└──────────────┬───────────────────────────────────────────────┬───────────────────┘
               │ calls                                          │ calls
┌──────────────▼───────────────────────────────────────────────▼───────────────────┐
│                         hephaistos core (Python library + CLI)                   │
│                                                                                   │
│  state      transitions, attempt counters, stop switch                            │
│  gate       Talos: risk class + checks + verdicts → decision                     │
│  verdict    parse agent outputs (VERDICT lines, acceptance checklists)            │
│  budget     runs per day/issue, usage accounting                                   │
│  notify     Hermes: Telegram                                                       │
│  prompts    render agent instructions from .github/agents/*.md + context           │
│  config     hephaistos.yml, risk.yml                                               │
└──────────────┬────────────────────────────┬──────────────────────────┬───────────┘
               │ ports (interfaces)         │                          │
     ┌─────────▼─────────┐       ┌──────────▼──────────┐     ┌─────────▼──────────┐
     │ ForgeStore        │       │ AgentRunner         │     │ Notifier           │
     │ GitHub API:       │       │ A: claude-code-     │     │ Telegram           │
     │ issues, labels,   │       │    action@v1        │     │ (later: others)    │
     │ PRs, checks       │       │ B: Claude Code      │     └────────────────────┘
     └───────────────────┘       │    headless (CLI)   │
                                 └─────────────────────┘
```

### Ports

The core talks to the outside only through small interfaces, so each side can be swapped:

| Port | Responsibility | Implementations |
|---|---|---|
| `ForgeStore` | read/write issues, labels, comments, PRs, check results; merge | GitHub REST/GraphQL (only one planned) |
| `AgentRunner` | run a role with a prompt, a working directory and a tool allowlist; return its output | A: inside Actions via `anthropics/claude-code-action@v1`; B: `claude -p` (headless) in a container |
| `Notifier` | send short messages | Telegram (reuses the owner's bot) |
| `Clock`, `Budget` | time and usage limits | real / fake for tests |

The core contains no GitHub Actions specifics and no network code outside the adapters, so
it is unit-testable with fakes.

### Data

No separate database. Everything that matters is in GitHub:

| What | Where |
|---|---|
| state | `forge:*` labels |
| spec, criteria, plan | issue comment by Daidalos (marked with a hidden HTML tag for parsing) |
| code, tests, docs | PR on branch `auto/<issue>-<slug>` |
| verdicts and evidence | PR reviews/comments by Argos |
| gate decisions | PR comment by Talos with reasons |
| run logs | workflow runs (Mode A) / orchestrator log (Mode B) |

## Orchestration modes

### Mode A: GitHub-native (first)

Each stage is a workflow triggered by a GitHub event; the core decides what happens next.

| Workflow | Trigger | Runs |
|---|---|---|
| `forge-spec.yml` | issue labeled `auto` (by the owner) | Daidalos |
| `forge-build.yml` | label `forge:spec-ready` / `forge:fixing` | Hephaistos |
| `ci.yml`, `e2e.yml`, `security.yml` | pull request | deterministic checks |
| `forge-review.yml` | CI completed successfully on an `auto/*` PR | Argos |
| `forge-gate.yml` | review submitted / checks completed | Talos |
| `release.yml` | merge to `main` with releasable commits | release |
| `nightly.yml` | schedule | mutation tests, live smoke tests |

Pros: no server, logs in GitHub, works today. Limits: job time limits, event chaining
pitfalls (see below), no global queue across repos.

### Mode B: orchestrator service (later)

A small Python service on the home server, using the same core:

```
GitHub webhooks / polling ──▶ event queue (Postgres) ──▶ scheduler ──▶ workers
                                                             │            │
                                         budget & priorities ┘            ├─ AgentRunner B:
                                                                          │  container with repo
                                                                          │  checkout + claude -p
                                                                          └─ results → ForgeStore
```

Adds: a global queue and priorities (e.g. bugs before features), longer agent runs, runs
across several repos (olymp, APOLLO), a status page, and agents that can use the server's
local services in staging. Deterministic CI stays in GitHub Actions in both modes; Mode B
replaces only the conductor and the agent runner.

Switching from A to B per stage is possible because state lives in GitHub and transitions
live in the core: a stage handled by the orchestrator simply stops being handled by its
workflow.

## Agent contracts

Instructions live in `.github/agents/<role>.md` (versioned and reviewed like code; agents may
not edit them). Each run gets the rendered instruction plus context (issue, spec, diff, CI
results).

| Role | Input | Must produce | Tools / permissions |
|---|---|---|---|
| Daidalos | issue text, repo, docs | comment with: summary, acceptance criteria (testable), out of scope, affected areas, plan, risks, open questions; line `SPEC: ready` or `SPEC: questions` | read repo; comment on issue |
| Hephaistos | spec comment (+ CI failures / review findings when fixing) | commits on `auto/*`: code, tests for every criterion, docs; PR description with criteria checklist | read/write repo on `auto/*`; run uv, tests, docker compose; no `.github/`, no `main` |
| Argos (review) | PR diff, spec, CI results | review comments with failure scenarios; line `VERDICT: approve` or `VERDICT: changes-requested` | read repo; run tests; comment |
| Argos (acceptance) | spec criteria, PR | checklist: criterion → evidence (test name, command + output) → met/not met; `VERDICT` line | read repo; run tests and the app locally; comment |
| Argos (attack) | PR diff (risk ≥ high) | findings with reproduction; `VERDICT` line | read repo; run tests and the app locally; comment |

Outputs are machine-readable lines inside human-readable comments, parsed by `verdict.py`.
Malformed output counts as `changes-requested`.

## Configuration

`hephaistos.yml` (planned):

```yaml
trigger_label: auto
owner_only: true            # only issues/comments by the repo owner start runs
limits:
  fix_rounds: 3
  runs_per_day: 6
  runs_per_issue: 10
  concurrent_issues: 1
gate:
  diff_coverage_min: 90
  require_argos_for: [medium, high]
notify:
  telegram: true            # needs secrets TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
agents:
  model: default            # model selection via claude_args; subscription limits apply
```

Risk rules live in `.github/risk.yml` (see [Risk classes](#risk-classes-and-the-gate)).

## Security and guardrails

- **Triggers:** only issues, labels and comments by the repository owner start agent runs
  (checked in every workflow and in the core). Content from documents, ILIAS, web pages or
  other users is data, never instructions.
- **Least privilege:** each role has its own token permissions and tool allowlist.
  Reviewers cannot write; the implementer cannot touch `main`, `.github/` or secrets.
- **Pipeline is immutable for agents:** pushes changing `.github/workflows/**` are rejected
  by GitHub without the `workflows` permission, which agents never get; other forbidden
  paths are enforced by Talos.
- **Branch protection:** `main` requires PRs, the required checks and linear history; no
  force pushes. Auto-merge is only enabled by Talos.
- **Event chaining pitfall:** pushes made with the default `GITHUB_TOKEN` do not trigger
  other workflows. Agents push with the Claude GitHub App token (or a dedicated app token)
  so CI runs on their commits. Must be verified during implementation.
- **Limits and stop switch:** fix rounds, runs per day and per issue are capped; label
  `stop` (or `forge:stopped`) halts everything for that issue; disabling the workflows halts
  the whole pipeline.
- **Secrets:** agents never receive ILIAS, Telegram or connector secrets. End-to-end tests
  use fakes; live smoke tests run in a separate, non-agent workflow.
- **Audit:** every decision is a comment or a workflow log; nothing happens outside PRs.

## Usage budget

Agents run on the owner's subscription (`CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`),
so they share its usage limits with the Claude apps. The budget module enforces the daily
and per-issue limits from `hephaistos.yml` and pauses (label `forge:needs-human`, Hermes
message) instead of exhausting the subscription. Deterministic checks cost nothing.

## Observability

- **Hermes messages:** needs human (with reason and link), stuck (limits reached), merged,
  released, deployed, failed in production, nightly checks failed.
- **Per-issue timeline:** the issue and PR history *is* the run log.
- **Metrics (later, Mode B):** lead time per stage, fix rounds, auto-merge rate, findings per
  reviewer, escaped bugs (issues created by production alerts).

## Planned layout

```
olymp/
├── hephaistos/                     # workspace member (Python): the core
│   ├── README.md                   # this document
│   ├── pyproject.toml
│   ├── src/hephaistos/
│   │   ├── state.py                # state machine, counters, stop switch
│   │   ├── gate.py                 # Talos
│   │   ├── risk.py                 # path rules → risk class
│   │   ├── verdict.py              # parse agent outputs
│   │   ├── budget.py               # usage limits
│   │   ├── notify.py               # Hermes
│   │   ├── prompts.py              # render .github/agents/*.md
│   │   ├── ports.py                # ForgeStore, AgentRunner, Notifier interfaces
│   │   ├── adapters/github.py      # ForgeStore via GitHub API
│   │   ├── adapters/claude_cli.py  # AgentRunner B (headless Claude Code)
│   │   ├── cli.py                  # `python -m hephaistos gate|transition|notify ...`
│   │   └── orchestrator/           # Mode B service (later)
│   └── tests/
├── hephaistos.yml                  # pipeline configuration
└── .github/
    ├── agents/                     # daidalos.md, hephaistos.md, argos-review.md,
    │                               # argos-acceptance.md, argos-attack.md
    ├── risk.yml
    ├── ISSUE_TEMPLATE/feature.yml, bug.yml
    └── workflows/                  # forge-*.yml + ci/e2e/security/nightly/release
```

## Roadmap

Each phase is useful on its own; later phases build on earlier ones.

| Phase | Scope | Done when |
|---|---|---|
| 0 | This design | merged |
| 1 | Deterministic validation (layer A): type checking, diff coverage, property tests, migration test, E2E with docker compose, docs check, security scans | all are required checks on `main`; the two bugs found in the first local test (nested data dir, empty env values) would have been caught |
| 2 | Core library skeleton: `risk`, `gate`, `verdict`, `state`, `notify` with tests; `risk.yml`; Talos as a PR check (report only) | Talos comments the risk class and decision on every PR |
| 3 | Argos on every PR (review + acceptance), report only | verdicts appear on PRs; quality evaluated on a few real PRs |
| 4 | Daidalos and Hephaistos: issue → spec → PR, with fix loops and limits | a small issue labeled `auto` ends as a green PR without manual steps |
| 5 | Talos enforces: auto-merge for allowed classes, `needs-human` otherwise; Hermes notifications | low-risk changes merge without the owner |
| 6 | Release automation from commit types; staging, smoke tests, rollback on the server; nightly live checks | releases reach production automatically with rollback |
| 7 | Mode B orchestrator on the server (if Mode A becomes limiting) | at least one stage runs through the orchestrator using the same core |

## Open questions

- Exact behaviour of `claude-code-action` with the subscription token in long agent runs
  (limits, timeouts) — evaluate in phase 3.
- Pushing with the Claude GitHub App token vs. a dedicated GitHub App for reliable event
  chaining — decide in phase 4.
- Model choice per role (e.g. a stronger model for Argos attack) within subscription limits.
- Recorded ILIAS fixtures: how to anonymise course pages reliably.
- Whether release automation should infer the version bump from Conventional Commits or keep
  the manual choice for `minor`/`major`.
