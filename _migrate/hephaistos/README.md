# hephaistos

**Status: design only.** This document defines the workflow and architecture so it can be
implemented step by step. Nothing here is built yet. See [Roadmap](#roadmap).

hephaistos is the automated development pipeline for this monorepo: an idea (a GitHub issue,
a Telegram message or an alert) becomes a specified, implemented, independently validated and
released change, without manual work in between, and with stricter validation than an
interactive session. Humans decide only where the risk requires it.

It runs as an **orchestrator service on the home server (Umbrel)**. GitHub holds the state
and the code; GitHub Actions runs the deterministic checks as an independent referee that the
agents cannot influence.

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
- [Intake](#intake)
- [Architecture](#architecture)
- [Agent sandbox](#agent-sandbox)
- [Agent contracts](#agent-contracts)
- [Multiple repositories](#multiple-repositories)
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
6. **One orchestrator, independent referee.** The orchestrator on the home server drives the
   whole flow and runs the agents. The deterministic checks run in GitHub Actions, outside
   the orchestrator's control, so an agent can never make its own change pass.
7. **Logic separate from integrations.** State machine, gate, budgets and parsing are pure
   Python behind small interfaces (ports) to GitHub, the agent runtime and Telegram, so they
   are testable with fakes and integrations can be swapped.
8. **Claude via the owner's subscription.** Agents run Claude Code authenticated with an OAuth
   token from the subscription (`claude setup-token`), never with a pay-per-token API key.

## Workflow

```
  intake: issue + label "auto" · Telegram /idee · status page · alert / nightly failure
        │   (orchestrator creates the issue if needed)
        ▼
 ① Daidalos ─── spec, acceptance criteria, plan, affected areas  → issue comment
        │        (questions? → label needs-human, stop)
        ▼
 ② Hephaistos ─ branch auto/<issue>-<slug>: code, tests, docs → pull request
        │
        ▼
 ③ CI ───────── required checks (docs/quality.md) in Actions  red → ② fix (max 3)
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
is set at a time; transitions are done only by the orchestrator (`state.py`). The owner may
set a state label by hand to resume or redirect a run.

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

### A. Deterministic checks (prerequisite, not part of hephaistos)

The deterministic checks are the repo's general quality checks, defined in
[docs/quality.md](../../docs/quality.md): pre-commit, required pull-request checks in GitHub
Actions (lint, types, tests, diff coverage, E2E, docs, security), nightly mutation and live
smoke tests. They apply to every change, not only automated ones, and they are what hephaistos
is measured against: an agent's PR merges only if all required checks are green.

hephaistos adds nothing to this layer and cannot change it. It only reads the results
(red → fix round, green → Argos).

### B. AI reviewers (Argos), on every PR

| Reviewer | Mandate | Output |
|---|---|---|
| Review | find bugs; every finding needs a concrete failure scenario | review comments + `VERDICT` |
| Acceptance | verify each acceptance criterion with evidence; no evidence = not met | checklist with evidence + `VERDICT` |
| Attack (risk ≥ high) | try to bypass auth, inject prompts through documents, escape paths, leak secrets | findings + `VERDICT` |
| Docs reader (optional) | can someone set up and use the change from the docs alone? | findings |

### C. Deployment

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

## Intake

| Source | How | Result |
|---|---|---|
| GitHub issue | owner adds label `auto` (template: problem, value, idea) | run starts |
| Telegram | `/idee <text>` to the owner's bot; `/status`, `/stop <nr>`, `/weiter <nr>` | orchestrator creates the issue (label `auto`) and replies with the link |
| Status page | form "new idea" on the orchestrator's web UI (tailnet only) | issue created |
| Alerts | production health checks, nightly checks, dependency advisories | bug issue; label `auto` only for classes allowed in `hephaistos.yml` |

Every run is anchored to an issue, so history, spec, PR and decisions stay in one place.

## Architecture

### Overview

```
               ┌──────────────────────────── GitHub ─────────────────────────────┐
               │ issues · labels · comments · branches · PRs · reviews · merge     │
               │ GitHub Actions: deterministic checks (independent referee),       │
               │                 release workflow, image build → GHCR              │
               └──────▲───────────────────────────┬────────────────────────────────┘
          REST/GraphQL │ (GitHub App token)         │ polling (no inbound connection)
                       │                            ▼
┌──────────────────────┴──────── Umbrel: hephaistos ──────────────────────────────────┐
│                                                                                      │
│  intake ──▶ poller ──▶ event queue ──▶ scheduler ──▶ worker ──▶ agent sandbox       │
│  (Telegram,  (GitHub     (Postgres)     (priorities,   (one job    (container per    │
│   web UI)    changes)                    budget,        at a time)  run: repo        │
│                                          limits)                    checkout, tools, │
│                                                                     Claude Code      │
│                                              │                      headless)        │
│                                              ▼                                       │
│                     core: state · gate (Talos) · verdict · budget · prompts          │
│                                              │                                       │
│                     notify (Hermes) ──▶ Telegram      web UI (status, history)       │
│                                                                                      │
│  separate from: athena (own containers, own database, no shared secrets)             │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

### Components

| Component | Responsibility |
|---|---|
| **poller** | Every 1-2 minutes reads changes from GitHub (issues, labels, comments, PRs, reviews, check runs) for the configured repos and turns them into events. Polling instead of webhooks: no public endpoint needed, works behind any network |
| **intake** | Telegram commands and the web form create issues and control runs (`/stop`, `/weiter`) |
| **event queue** | Events and jobs in Postgres (`SKIP LOCKED`); survives restarts; deduplicates |
| **scheduler** | Decides the next job per issue from the state machine; applies priorities (bugs before features, fixes before new work) and the usage budget |
| **worker** | Runs one job at a time (configurable): prepares an agent sandbox, renders the role's instructions, runs the agent, collects its output, applies the transition |
| **agent sandbox** | Disposable container per job, see [Agent sandbox](#agent-sandbox) |
| **core** | Pure logic: `state` (transitions, counters, stop), `gate` (Talos), `risk`, `verdict` (parse agent outputs), `budget`, `prompts` |
| **notify (Hermes)** | Telegram messages via the owner's bot |
| **web UI** | Status of all runs, queue, budget, history; "new idea" form; reachable only via Tailscale |

### Ports

The core talks to the outside only through small interfaces, so it is testable with fakes and
integrations can be swapped:

| Port | Responsibility | Implementation |
|---|---|---|
| `ForgeStore` | read changes; write labels, comments, branches, PRs; merge | GitHub REST/GraphQL with a GitHub App installation token |
| `AgentRunner` | run a role with instructions, a checkout and a tool allowlist; return output and usage | Docker container with Claude Code in headless mode (`claude -p`), authenticated with the subscription token |
| `Notifier` | short messages | Telegram |
| `Clock`, `Budget` | time and limits | real / fakes in tests |

### Data

| What | Where |
|---|---|
| run state | `forge:*` labels on GitHub (source of truth) |
| spec, criteria, plan | issue comment by Daidalos (marked with a hidden HTML tag for parsing) |
| code, tests, docs | PR on branch `auto/<issue>-<slug>` |
| verdicts and evidence | PR reviews/comments by Argos |
| gate decisions | PR comment by Talos with reasons |
| queue, job history, usage, agent transcripts | orchestrator's Postgres (operational data; can be rebuilt from GitHub except history) |

If the server is off, nothing is lost: runs pause and continue from the labels when it is
back.

### Why GitHub Actions stays the referee

The orchestrator and its agents write the code; the checks that decide whether it is
correct must run somewhere the agents cannot change. Required checks on `main` (ruff, types,
tests, E2E, security) run in GitHub Actions on every push to an `auto/*` branch, and branch
protection makes them mandatory for every merge, including the orchestrator's.

## Agent sandbox

Each agent job runs in a fresh container that is removed afterwards:

- **Contents:** a checkout of the branch, the repo's toolchain (uv, Python, Postgres
  service for tests), Claude Code; nothing else.
- **Credentials:** the Claude subscription token and, for the implementer only, a
  short-lived GitHub App token limited to the repo and to `contents`/`pull-requests` (never
  `workflows`, never admin). No athena, Telegram or server secrets.
- **Isolation:** own Docker network, no Docker socket, no access to other containers or the
  host filesystem except the job directory; CPU/memory/time limits; outbound network limited
  to what the job needs (GitHub, package registries, Anthropic).
- **Tools:** per-role allowlist passed to Claude Code (e.g. Argos may read and run tests but
  not edit files).
- **Transcript:** the full agent transcript is stored with the job for later inspection.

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

## Multiple repositories

hephaistos is not specific to olymp. One orchestrator serves any number of repositories;
olymp is just the first. What is generic and what each repository brings:

| Generic (in hephaistos) | Per repository |
|---|---|
| state machine, Talos gate, verdict parsing, budget | `.hephaistos.yml`: enabled, triggers, limits, merge policy |
| poller, queue, scheduler, worker, sandbox runner | `.hephaistos/risk.yml`: path rules → risk classes |
| base instructions for Daidalos, Hephaistos, Argos | optional additions in `.hephaistos/agents/*.md` (project conventions; `CLAUDE.md` is read anyway) |
| Telegram notifications, web UI | **required checks** in its own CI (the referee) |
| GitHub App (one app, installed per repository) | **sandbox image**: from `.devcontainer/devcontainer.json`, or an image named in `.hephaistos.yml`, so Java, Node or LaTeX projects get their own toolchain |

### Onboarding a repository

1. Install the hephaistos GitHub App on the repository (only on that one).
2. Add `.hephaistos.yml` (and optionally `risk.yml`, agent additions, a devcontainer).
3. Make sure the repository has CI with tests; mark the checks as required on the default
   branch.
4. Add the repository to the orchestrator's list (`repos:` in the server config).

The orchestrator validates the setup and reports problems on Telegram instead of running.

### Rules that keep repositories apart

- **Minimum checks:** auto-merge only if the repository has required status checks on its
  default branch and at least the configured minimum (e.g. tests) ran green. A repository
  without CI never gets past `forge:needs-human`.
- **Isolation:** each job gets a sandbox and a GitHub token for exactly one repository; no
  shared caches or workspaces between repositories.
- **Budget:** one usage budget across all repositories with per-repository shares and
  priorities (e.g. olymp before experiments).
- **Who may trigger:** `owner_only: true` by default. Team repositories use an explicit
  allowlist of GitHub users and **no auto-merge** (`merge: never`), so every change is a PR
  for the team to review.

### Repository config (`.hephaistos.yml`)

```yaml
enabled: true
mode: personal            # personal | team
triggers:
  label: auto
  allowed_users: []       # team mode: GitHub users allowed to start runs
merge: risk-based         # risk-based | never
required_checks: [lint-test, e2e]
sandbox:
  devcontainer: true      # use .devcontainer/devcontainer.json if present
  image: null             # or an explicit image
limits:
  runs_per_day: 3
```

### Other forges

Many university projects live on a university GitLab instead of GitHub. All forge access
goes through the `ForgeStore` port, so a GitLab adapter can be added later (labels,
merge requests, pipelines map closely). Not planned for the first phases.

### Using it for university projects

Technically the same as for olymp. Before enabling it, check per course:

- **Exam rules:** graded work (exercise sheets, lab projects, theses) usually requires a
  declaration of independent work, and courses may restrict AI tools. An automated pipeline
  that writes graded solutions can violate these rules. Personal tools and ungraded
  projects are usually unproblematic. When in doubt, ask the course.
- **Team projects:** all members must agree; use `mode: team` (allowlist, no auto-merge).
- **Course material:** sending course code or tasks to Claude must be allowed by the course.

### Where hephaistos lives

hephaistos will move into its **own repository** before implementation starts: it has its
own lifecycle (versions, releases, orchestrator image) and serves several repositories, of
which olymp is one. olymp then only keeps its `.hephaistos.yml`, risk rules and required
checks. Until then this design stays here.

## Configuration

Server-wide configuration of the orchestrator (planned; per-repository settings: see [Multiple repositories](#multiple-repositories)):

```yaml
repos: [rayzerlukas/olymp]  # later more, e.g. APOLLO
poll_interval_seconds: 90
trigger_label: auto
owner_only: true            # only issues/comments by the repo owner start runs
auto_issues_from_alerts: [bug]   # alert issues that may start a run automatically
limits:
  fix_rounds: 3
  runs_per_day: 6
  runs_per_issue: 10
  concurrent_jobs: 1
  job_timeout_minutes: 60
gate:
  diff_coverage_min: 90
  require_argos_for: [medium, high]
notify:
  telegram: true
agents:
  model: default            # model selection via claude_args; subscription limits apply
```

Risk rules live in `.github/risk.yml` (see [Risk classes](#risk-classes-and-the-gate)).
Secrets (GitHub App key, Claude token, Telegram token) live in the orchestrator's env file on
the server, never in the repo.

## Security and guardrails

- **Triggers:** only issues, labels and comments by the repository owner (and the
  orchestrator's own alert issues) start agent runs. Content from documents, ILIAS, web pages or
  other users is data, never instructions.
- **Least privilege:** each role has its own token permissions and tool allowlist.
  Reviewers cannot write; the implementer cannot touch `main`, `.github/` or secrets.
- **Pipeline is immutable for agents:** the GitHub App has no `workflows` permission, so
  pushes changing `.github/workflows/**` are rejected by GitHub; other forbidden paths
  (agents' instructions, risk rules, the orchestrator itself) are enforced by Talos.
- **No inbound exposure:** the orchestrator polls GitHub and uses Telegram long polling;
  its web UI is reachable only via Tailscale.
- **Sandboxed agents:** see [Agent sandbox](#agent-sandbox).
- **Branch protection:** `main` requires PRs, the required checks and linear history; no
  force pushes. Auto-merge is only enabled by Talos.
- **GitHub identity:** a dedicated GitHub App (installed only on the configured repos) with
  minimal permissions. Its pushes trigger CI normally, unlike the default `GITHUB_TOKEN`.
- **Limits and stop switch:** fix rounds, runs per day and per issue are capped; label
  `stop` / `forge:stopped` or Telegram `/stop <nr>` halts an issue; `/stop all` or stopping
  the container halts the whole pipeline.
- **Secrets:** agents never receive ILIAS, Telegram or connector secrets. End-to-end tests
  use fakes; live smoke tests run in a separate, non-agent workflow.
- **Audit:** every decision is a GitHub comment, every agent run has a stored transcript;
  nothing reaches `main` outside PRs.

## Usage budget

Agents run on the owner's subscription (token from `claude setup-token`), so they share its
usage limits with the Claude apps. The budget module enforces the daily
and per-issue limits from `hephaistos.yml` and pauses (label `forge:needs-human`, Hermes
message) instead of exhausting the subscription. Deterministic checks cost nothing.

## Observability

- **Hermes messages:** needs human (with reason and link), stuck (limits reached), merged,
  released, deployed, failed in production, nightly checks failed.
- **Per-issue timeline:** the issue and PR history, plus job history and transcripts in the
  web UI.
- **Metrics:** lead time per stage, fix rounds, auto-merge rate, findings per reviewer,
  usage per run, escaped bugs (issues created by production alerts).

## Planned layout

```
olymp/
├── hephaistos/                     # workspace member (Python), deployed on the server
│   ├── README.md                   # this document
│   ├── pyproject.toml
│   ├── Dockerfile                  # orchestrator image
│   ├── sandbox/Dockerfile          # agent sandbox image (toolchain + Claude Code)
│   ├── src/hephaistos/
│   │   ├── core/                   # state.py, gate.py, risk.py, verdict.py, budget.py, prompts.py
│   │   ├── ports.py                # ForgeStore, AgentRunner, Notifier interfaces
│   │   ├── adapters/github.py      # ForgeStore (GitHub App)
│   │   ├── adapters/sandbox.py     # AgentRunner (Docker + headless Claude Code)
│   │   ├── adapters/telegram.py    # Notifier + intake commands
│   │   ├── poller.py, queue.py, scheduler.py, worker.py
│   │   ├── web/                    # status page
│   │   └── db/                     # models + migrations (queue, jobs, usage)
│   └── tests/
├── hephaistos.yml                  # pipeline configuration
└── .github/
    ├── agents/                     # daidalos.md, hephaistos.md, argos-review.md,
    │                               # argos-acceptance.md, argos-attack.md
    ├── risk.yml
    ├── ISSUE_TEMPLATE/feature.yml, bug.yml
    └── workflows/                  # ci, e2e, security, nightly, release: the referee,
                                    # defined in docs/quality.md, not by hephaistos
```

## Roadmap

**Prerequisite:** the required pull-request checks from [docs/quality.md](../../docs/quality.md),
at least end-to-end tests, configuration/docs checks, type checking and diff coverage. They are
built independently of hephaistos and are useful without it.

Each phase is useful on its own; later phases build on earlier ones.

| Phase | Scope | Done when |
|---|---|---|
| 0 | This design | merged |
| 1 | Core library: `state`, `gate`/`risk`, `verdict`, `budget`, `prompts`, ports and fakes, fully tested; `risk.yml` | the whole flow runs in tests against fake GitHub and fake agents |
| 2 | Orchestrator skeleton on the server: GitHub App, poller, queue, scheduler, worker, Telegram notifications and `/status`; agent sandbox image | a labeled issue moves through states with a stub agent; Telegram reports it |
| 3 | Argos (review + acceptance) on PRs, report only | verdicts with evidence appear on real PRs; quality evaluated |
| 4 | Daidalos + Hephaistos: issue → spec → PR, fix loops, limits; `/idee` intake | a small issue ends as a green PR without manual steps |
| 5 | Talos enforces auto-merge per risk class; web UI | low-risk changes merge without the owner |
| 6 | Release automation, staging/smoke/rollback on the server, alert issues | changes reach production automatically with rollback |

## Open questions

- Headless Claude Code with the subscription token in a container: authentication, usage
  limits and long runs — verify in phase 2.
- Sandbox network policy on Umbrel (egress allowlist) and how Umbrel's app framework
  handles the orchestrator starting sibling containers — evaluate in phase 2.
- GitLab adapter for university repositories: scope and API mapping.
- Server capacity (Intel N150, 16 GB): one agent job at a time plus E2E tests is expected to
  fit; measure in phase 2.
- Model choice per role (e.g. a stronger model for Argos attack) within subscription limits.
- Recorded ILIAS fixtures: how to anonymise course pages reliably.
- Whether release automation should infer the version bump from Conventional Commits or keep
  the manual choice for `minor`/`major`.
