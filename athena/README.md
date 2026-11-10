# athena

Study tracker for KIT: keeps an overview of lectures, exercise sheets, exams
and deadlines, crawls ILIAS for new material and answers via Telegram and a
Claude connector (MCP).

## Status

- Milestone 1 (foundation): semester definitions, database model, migrations,
  YAML → database sync. Done.
- Milestone 2 (ILIAS crawler): unattended KIT login with TOTP, downloads via
  PFERD, file index with exercise-sheet detection, periodic worker. Done.
- Milestone 3 (text & search): text extraction from PDFs and text files, full-text
  search (German + English) per page. Done.
- Next: MCP connector so Claude (via the Claude app/subscription) can search and read
  the material; then a Telegram bot for fixed commands (`/offen`, `/abgabe`, `/semester`).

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

## ILIAS crawler

Login, crawling and downloading are done by [PFERD](https://github.com/Garmelon/PFERD)
(MIT, built for KIT ILIAS), pinned to an exact version and used as a library. athena
only adds non-interactive authenticators (credentials from settings, TOTP code generated
from `ATHENA_ILIAS_TOTP_SECRET`) and generates PFERD's config from the semester YAML:

- one crawler per module with an `ilias_ref`, output to `<data_dir>/<semester>/<module>/`
- polite defaults: one request at a time with a delay, no videos/forums unless enabled
- never prompts and never deletes local copies of files removed on ILIAS
- PFERD keeps cookies and reports in hidden files inside the data directory

After downloading, the **indexer** walks the data directory, stores every file with its
SHA-256 in `files`, logs new/changed files as events, and attaches files that look like
exercise sheets (`Blatt05.pdf`, `Übungsblatt 3 Lösung.pdf`, `Sheet 7.pdf`, ...) to an
`exercise_sheet` item with that number. Indexing works on any files you put there, with
or without ILIAS.

`python -m athena run` crawls every `ATHENA_CRAWL_INTERVAL_MINUTES` (default 180) and
stops cleanly on SIGTERM. Without ILIAS credentials it only indexes.

### First local test

1. Put your real semester file (with `ilias_ref`s from the course URLs) into `semesters/`.
2. Fill `ATHENA_ILIAS_*` in `.env` (never commit it).
3. `uv run python -m athena crawl --module <id>` for one course, then without `--module`.

## Text extraction & search

After indexing, `extract` stores the text of every PDF (per page) and plain-text file
(`.txt`, `.md`, `.tex`, source code, ...) in `document_pages`. A file is re-extracted
whenever its hash changes. Broken files are recorded in `files.extraction_error` and
skipped until they change; files without any text (scans) are reported. Uses `pypdf`
(BSD); OCR for scans is not implemented yet.

Search uses Postgres full-text search with German and English stemming combined
("Seitentabelle" finds "Seitentabellen", "schedule" finds "scheduling") and web-search
syntax (`"page table"`, `paging -linux`). Results are pages, ranked, with a highlighted
snippet. `athena.search.search()` and `read_pages()` are the building blocks for the
MCP connector.

## Data model

| Table | Contents |
|---|---|
| `semesters`, `modules` | from the YAML files; the full module definition is kept in `modules.config` |
| `items` | lectures, tutorials, exercise sheets, exams with dates and personal state |
| `files` | downloaded documents (metadata; the files live in the data directory) |
| `document_pages` | extracted text per page with a generated full-text search vector |
| `events` | append-only log of changes and their source (schedule, crawler, bot, manual) |

## Commands

```bash
uv run python -m athena                  # migrate, sync, crawl periodically (default: run)
uv run python -m athena migrate
uv run python -m athena sync-semesters
uv run python -m athena crawl [--module os] [--index-only]
uv run python -m athena extract [--force]
uv run python -m athena search "seitentabelle" [--module os]
cd athena && uv run alembic revision --autogenerate -m "describe change"
```

A test fails if the models and migrations drift apart, so every model change needs a migration.
