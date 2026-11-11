# hephaistos – parked decisions

Moved from the olymp monorepo's `docs/decisions.md` and `docs/github-setup.md` (issue #54). Links point to the old monorepo layout.

### hephaistos serves many repositories and gets its own repository
The pipeline is generic: repositories bring their own config, risk rules, required checks
and sandbox image (devcontainer). One orchestrator serves all of them with isolated jobs
and a shared budget. hephaistos moves into its own repository before implementation; olymp
becomes one of its users. Team repositories run without auto-merge; use for graded
university work only where course rules allow it.

### hephaistos: orchestrator on the home server, GitHub Actions as referee
The automated pipeline runs as an orchestrator service on the Umbrel: it polls GitHub (no
inbound exposure), queues jobs in Postgres, runs each agent in a disposable sandbox container
with Claude Code on the subscription, and reports via Telegram. The deterministic checks stay
in GitHub Actions, where agents cannot change them, and are required for every merge. Pipeline
logic (state machine, risk gate, verdict parsing, budgets) is a pure Python core behind ports.
The risk class comes from path rules, never from an agent. Design:
[hephaistos/README.md](../hephaistos/README.md).

## GitHub setup for hephaistos (later)

See [README.md](README.md); needed only when its phases start.

- [ ] *Allow auto-merge* (*Settings → General*), so Talos can enable it.
- [ ] GitHub App for the orchestrator (minimal permissions, never `workflows`), installed
      only on the repositories it works on.
- [ ] Repository secrets / server env: Claude token from `claude setup-token`, Telegram
      bot token and chat id.
