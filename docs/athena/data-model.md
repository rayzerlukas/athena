# Data model

Postgres, managed with Alembic (`src/athena/db/`). Migrations run when the
worker starts. A test fails if models and migrations drift apart.

| Table | Contents | Written by |
|---|---|---|
| `modules` | key (`os`, unique; also the module's folder in the data dir), name, `ilias_refs` (one or more ILIAS course ref ids). No semesters | `athena modules add/remove` ([operations.md](operations.md#modules)) |
| `items` | exercise sheets (`kind = exercise_sheet`, number, title), `due_at` with `due_source` (always `ilias`), `submitted` | indexer (sheets from file names), crawl (deadlines from ILIAS assignments; submitted, from own ILIAS submissions) |
| `files` | downloaded documents: path relative to the data dir, SHA-256, size, MIME type, link to module and item, extraction status (`text_sha256`, `page_count`, `extraction_error`) | indexer, extractor |
| `document_pages` | text per page with a generated `search` tsvector (German + English, GIN index) | extractor |
| `outline_entries` | outline per document from its PDF bookmarks: title, level, page range, position ([outline](search.md#outline)) | extractor |
| `heartbeats` | last sign of life of the `worker`, with the worker's state and next planned crawl; `backup`: result of the last backup run | worker, backup script ([operations.md](operations.md#health-checks)) |
| `events` | append-only log: source (`crawler`, `manual`; `schedule` and `bot` in old rows), action, JSON payload | indexer, worker (`crawl`: outcome of each crawl, for the status page), `athena modules` (`module_added`, `module_removed`) |

Conventions:

- All timestamps are timezone-aware (`timestamptz`).
- Enums are stored as strings, not native Postgres enums, so adding values needs no
  type migration.
- Removing a module deletes its files (with pages and outline) and sheets; its events
  stay. Files keep their path relative to the data dir: `<module>/…`.
- Semesters, schedules, exams and personal state other than `submitted` were removed in
  #72 ([decisions.md](../decisions.md#modules-only-managed-in-the-database)).
- The connector and the status page only read.
