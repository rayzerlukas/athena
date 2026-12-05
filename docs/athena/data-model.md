# Data model

Postgres, managed with Alembic (`src/athena/db/`). Migrations run when the
worker starts. A test fails if models and migrations drift apart.

| Table | Contents | Written by |
|---|---|---|
| `modules` | key (`os`, unique; also the module's folder in the data dir), name, `ilias_refs` (one or more ILIAS course ref ids). No semesters | `athena modules add/remove` ([operations.md](operations.md#modules)) |
| `items` | exercise sheets (`kind = exercise_sheet`, number, title), `due_at` with `due_source` (always `ilias`), `submitted` | indexer (sheets from file names), crawl (deadlines from ILIAS assignments; submitted, from own ILIAS submissions), web app (`submitted` by hand; an ILIAS submission wins, [web-app.md](web-app.md#sheets)) |
| `files` | downloaded documents: path relative to the data dir, SHA-256, size, MIME type, link to module and item, extraction status (`text_sha256`, `page_count`, `extraction_error`) | indexer, extractor |
| `document_pages` | text per page with a generated `search` tsvector (German + English, GIN index) | extractor |
| `outline_entries` | outline per document from its PDF bookmarks: title, level, page range, position ([outline](search.md#outline)) | extractor |
| `heartbeats` | last sign of life of the `worker`, with the worker's state (`idle`, `crawling`, `test_login`), current job, next planned crawl and crawl interval; `backup`: result of the last backup run | worker, backup script ([operations.md](operations.md#health-checks)) |
| `jobs` | work the web process asks the worker to do: `kind` (`crawl`, `test_login`), `state` (`queued`, `running`, `done`, `failed`), `requested_at`, `started_at`, `finished_at`, `progress` (current step), `result` (JSON), `error` (plain words, never secrets) ([operations.md](operations.md#jobs)) | web process (inserts), worker (runs) |
| `events` | append-only log: source (`crawler`, `manual`, `web`; `schedule` and `bot` in old rows), action, JSON payload | indexer, worker (`crawl`: outcome of each crawl, for the web app; with `job_id` for a `crawl` job), `athena modules` (`module_added`, `module_removed`), web process (`module_added`, `module_removed`, `sheet_marked`, `job_requested`; `config_changed` with the changed keys, never secret values) |

Conventions:

- All timestamps are timezone-aware (`timestamptz`).
- Enums are stored as strings, not native Postgres enums, so adding values needs no
  type migration.
- Removing a module deletes its files (with pages and outline) and sheets; its events
  stay. Files keep their path relative to the data dir: `<module>/…`.
- Semesters, schedules, exams and personal state other than `submitted` were removed in
  #72 ([decisions.md](../decisions.md#modules-only-managed-in-the-database)).
- The connector only reads. The web process writes jobs, events, modules and manual
  sheet marks; settings and secrets go into the env file, never into the database
  ([configuration.md](configuration.md#live-settings)).
