# athena

Study tracker for KIT: keeps an overview of lectures, exercise sheets, exams
and deadlines, crawls ILIAS for new material and answers via Telegram and a
Claude connector (MCP).

## Status

Milestone 1 (foundation) is done: semester definitions, database model,
migrations and the YAML → database sync. Crawler, bot and MCP server follow.

## Semester definitions

One YAML file per semester in `semesters/`, named after the semester id
(e.g. `ws25.yaml`). See [`semesters/_example.yaml`](semesters/_example.yaml);
files starting with `_` are ignored. Unknown keys are rejected, so typos fail loudly.

On every start (and with `python -m athena sync-semesters`) the files are synced
into the database:

- modules are created or updated,
- lectures and tutorials are generated from the weekly slots (lecture-free days
  skipped, numbered chronologically), the exam from `exam:`,
- personal state (attended, submitted, points, notes, ...) is never overwritten,
- sessions removed from the schedule are deleted, or marked cancelled if they
  already carry personal state; removed modules are kept and logged.

## Data model

| Table | Contents |
|---|---|
| `semesters`, `modules` | from the YAML files; the full module definition is kept in `modules.config` |
| `items` | lectures, tutorials, exercise sheets, exams with dates and personal state |
| `files` | downloaded documents (metadata; the files live in the data directory) |
| `events` | append-only log of changes and their source (schedule, crawler, bot, manual) |

## Commands

```bash
uv run python -m athena                  # migrate, sync, start worker (default: run)
uv run python -m athena migrate
uv run python -m athena sync-semesters
cd athena && uv run alembic revision --autogenerate -m "describe change"
```

A test fails if the models and migrations drift apart, so every model change needs a migration.
