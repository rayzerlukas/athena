# Decisions

Short records of choices that shape the project. Newest first.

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

### Telegram bot with polling and change-only alerts
Long polling needs no public endpoint. The worker alerts only when the crawl status
changes (failing / working again), so a persisting problem causes one message instead of
one every cycle. The daily `/offen` message is sent even when nothing is open, as a
reliable morning routine and implicit sign of life.

### Bearer token for the connector
Claude connects to custom connectors from Anthropic's cloud, so the connector must be
reachable from the internet. Custom connectors can send fixed request headers, so a long
random bearer token over HTTPS is the simplest adequate protection for a single user.
OAuth would add a lot of moving parts for no gain here.

### Postgres full-text search instead of embeddings
Lecture material is searched by precise terms; Postgres FTS with German + English
stemming is fast, needs no model, no extra service and no API costs, and Claude can
refine queries itself. Embeddings (pgvector) can be added later if recall is not good
enough.

### pypdf for text extraction
BSD-licensed, pure Python, good enough for slides exported from PowerPoint/LaTeX.
PyMuPDF extracts better but is AGPL. Scanned PDFs need OCR, which is not implemented.

### PFERD for ILIAS
PFERD (MIT) is built for KIT ILIAS, maintained, and handles the Shibboleth login,
course structure and downloads. athena pins an exact version, uses it as a library and
only adds non-interactive authenticators (incl. TOTP). All PFERD-specific code lives in
`athena/ilias/` so it can be replaced if needed.

### Versions in git tags only
No version strings to bump by hand; the Release workflow computes the next SemVer from
the app's last tag and injects it into the image.

### Monorepo with a uv workspace
One person, several small apps sharing code and tooling: one repo, one lockfile, one CI,
separate images per app.

### Umbrel as the home server
Easy to run at home with an app store for standard apps. athena and apollo are deployed
as images from GHCR; a public app-store repo will only hold app definitions, no code.
Deployment details follow when the device is set up.
