# Data model

Postgres, managed with Alembic (`athena/src/athena/db/`). Migrations run when the
worker starts. A test fails if models and migrations drift apart.

| Table | Contents | Written by |
|---|---|---|
| `semesters` | id, label, start/end date | semester sync |
| `modules` | key (`os`), name, ECTS, `ilias_ref` (the first course if there are several), full YAML definition in `config` | semester sync |
| `items` | things you attend, hand in or sit: `lecture`, `tutorial`, `exercise_sheet`, `exam`; dates (`starts_at`, `ends_at`, `due_at` with `due_source`: `ilias` / `text` / `rhythm`), room, `cancelled`, and personal state (`attended`, `submitted`, `presented`, `points`, `max_points`, `grade`, `notes`) | sync (schedule, rhythm deadlines), crawl (deadlines from ILIAS and sheet text), indexer (sheets), Telegram bot (`/abgabe`: submitted, points), crawl (submitted, from own ILIAS submissions) |
| `files` | downloaded documents: path relative to the data dir, SHA-256, size, MIME type, link to module and item, extraction status (`text_sha256`, `page_count`, `extraction_error`) | indexer, extractor |
| `document_pages` | text per page with a generated `search` tsvector (German + English, GIN index) | extractor |
| `exam_tasks` | tasks of past exams: exam file, number, title, pages, solution file and pages ([past exams](search.md#past-exams)) | exam index (rebuilt after crawls) |
| `exam_task_links` | lecture/sheet pages related to an exam task: file, page, score, rank | exam index |
| `outline_entries` | outline per document: title, level, page range, position ([outline](search.md#outline)) | extractor |
| `heartbeats` | last sign of life per process (`worker`, `bot`), with the worker's state and next planned crawl; `backup`: result of the last backup run | worker, bot, backup script ([operations.md](operations.md#health-checks)) |
| `events` | append-only log: source (`schedule`, `crawler`, `bot`, `manual`), action, JSON payload | sync, indexer, bot, worker (`crawl`: outcome of each crawl, for the status page) |

Conventions:

- All timestamps are timezone-aware (`timestamptz`).
- Enums are stored as strings, not native Postgres enums, so adding values needs no
  type migration.
- Items generated from the schedule have `source = schedule`; the sync only touches
  those and never personal-state columns.
- The connector only reads; the bot only writes submission state.
