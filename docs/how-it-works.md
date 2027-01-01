# How it works

## Processes

One image (`ghcr.io/rayzerlukas/athena`) runs two processes, next to Postgres and a
backup service:

| Service | Command | Does |
|---|---|---|
| worker | `athena run` | Migrates the database, crawls every `ATHENA_CRAWL_INTERVAL_MINUTES`, runs jobs, writes a heartbeat every minute |
| web | `athena web` | Web app at `/`, MCP connector at `/mcp`, `/health`, on one port |
| postgres | – | Database (Postgres 17) |
| backup | `backup.sh loop` | `pg_dump` at start and every 24 hours, with rotation; records a `backup` heartbeat |

On Umbrel, the `app_proxy` sits in front of the web service: `/` is behind the umbrelOS
login, `/mcp*` is whitelisted and protected by the bearer token. A one-shot `config-init`
service makes the config directory writable for uid 1000, and `backup-script` copies the
backup script from the athena image next to the backups.

```
ILIAS ──PFERD──▶ worker ──▶ files on disk ──▶ Postgres ◀── web ◀── /    web app (Umbrel login)
                   ▲                              │          ◀── /mcp Claude (Funnel, token)
                   └──────── jobs table ◀─────────┘
```

## Data flow

Each crawl (scheduled or as a job) runs these steps:

1. **Download.** For every ILIAS course of every module, athena runs a PFERD crawler.
2. **Index.** Files on disk go into `files` with their SHA-256; exercise sheets are
   detected from file and folder names.
3. **Extract.** Text per page goes into `document_pages`, PDF bookmarks into
   `outline_entries`.
4. **Deadlines.** Sheet deadlines are read from the saved ILIAS assignment pages, else from the
   sheets.
5. **Submissions.** Own ILIAS submissions mark their sheets as submitted.

The outcome is logged as a `crawl` event. The connector reads the database; only
`view_page` opens the PDF itself and renders the page with PDFium.

## Crawler

athena uses [PFERD](https://github.com/Garmelon/PFERD) (pinned exact version) as a
library; all PFERD-specific code lives in `src/athena/ilias/`. PFERD's `kit-ilias-web`
crawler handles the KIT Shibboleth login, course structure and downloads.

- Username and password come from the settings; the TOTP code is generated from
  `ATHENA_ILIAS_TOTP_SECRET`. Missing or wrong credentials raise an error, never a prompt.
- One request at a time with a 1 s delay; no videos (unless `ATHENA_CRAWL_VIDEOS`), no
  forums, links ignored. Files removed in ILIAS are kept locally.
- Files land in `<data_dir>/<module>/…`; with several courses in
  `<data_dir>/<module>/<ref>/…`.
- The login test (`test_login` job) logs in once in a fresh session and checks for a
  logged-in page. Nothing is downloaded.

## Uploaded exams

Past exams that are not in ILIAS are uploaded in the web app (**Modules → Exams**) and
stored in `<data_dir>/_uploads/<module>/Altklausuren/`. Module keys can't start with `_`, so
crawls never touch this folder, and deleting a module keeps it: the files are indexed again
once the module is back.

- PDFs only, up to 50 MB each, 50 files and 200 MB per upload. Damaged and password-protected
  files are refused, as is a file the module already has (same SHA-256) or a name already taken.
- The web process stores the files and queues an `index` job, which reads their text. They are
  searched like downloads, but never count as exercise sheets.
- The backup service copies them, since they can't be crawled again.

## Exercise sheets

A file belongs to sheet *n* when its name names a sheet (`Blatt05.pdf`,
`Übungsblatt 12.pdf`, `Sheet 7.pdf`, `Assignment 2.pdf`), is a numbered solution
(`loesung01.pdf`), sits in a folder that names a sheet (`Übungsblatt 03/…`), or is a
number in a sheet folder (`Übungsblätter/03.pdf`). Lecture files, exams, tutor material
and numbers with more than two digits are never sheets. The rules run on every index, so
an improved rule also fixes older files.

**Deadlines** come from ILIAS. PFERD saves every crawled page to
`<data_dir>/.pferd-pages/`; athena reads the exercise pages of the newest run and takes
each assignment's title (sheet number) and labelled deadline, also of past ones. A changed
deadline is updated and logged; one that disappears from ILIAS is kept.

Only for sheets without a deadline in ILIAS, athena uses the due date printed on the first
page of the sheet's PDF; as soon as ILIAS has one, that wins. The date must follow a label at
the start of a line ("Abgabetermin: …", "Submission Deadline: …", "Abgabe der Aufgaben …
bis …"); solutions, slides and own submissions are not read. A year that is not printed
comes from the semester named on the sheet. If anything is unclear (different dates, a
wrong weekday, a date outside the semester), the sheet has no deadline.

`items.due_source` is `ilias` or `sheet`. A date without a time is due at 23:59.

**Submissions.** Files in an exercise's submission folder mark that sheet as submitted.
Submissions are left out of search unless requested.

A sheet is **finished** once it is submitted or its deadline has passed, whichever comes
first; until then it is **open**. Without a deadline it counts as open for
`ATHENA_OPEN_SHEET_MAX_AGE_DAYS` after it appeared, then as finished. Sheets cannot be marked
by hand; those marked as submitted in an earlier version stay finished.

## Extraction and search

- PDFs are extracted page by page with pypdf; text files (`.txt`, `.md`, `.tex`, `.csv`,
  source code) as one page. Other files are skipped. Scans without text stay empty;
  there is no OCR, but Claude can look at such pages with `view_page`.
- A file is extracted again when its hash changes; `athena extract --force` redoes all.
- Text is normalised: separated LaTeX umlauts (`f ¨ur`) are recombined, ligatures are
  replaced (Unicode NFKC).
- The outline comes only from PDF bookmarks. Each entry covers a page range; search hits
  name the deepest entry containing their page.
- Search uses Postgres full-text search with German and English stemming and
  `websearch_to_tsquery` syntax (`"page table"`, `paging or segmentation`, `-linux`).
- Ranking: the rank saturates; documents over 100 pages and background folders
  (`Literatur`, `Papers`, `Zusatzmaterial`, …) are weighted down; duplicate files and
  pages appear once; at most two hits per file, further pages are folded in.
- A query naming a sheet (`Blatt 2`, `Sheet 2`) searches that sheet's files.

## Jobs

The web process never contacts ILIAS. It inserts a row into the `jobs` table; the worker
polls every 5 seconds and claims it with `SELECT … FOR UPDATE SKIP LOCKED`.

| Kind | Does |
|---|---|
| `crawl` | A full crawl, recorded like a scheduled one |
| `index` | Indexes files already on disk, after an upload; not recorded as a crawl |
| `test_login` | One ILIAS login with the current credentials |

- Jobs and crawls never run in parallel; queued jobs go first, oldest first.
- States: `queued` → `running` (with `progress`) → `done` or `failed` (with a plain
  `error`, never a secret).
- Requesting a job while one of the same kind is queued returns that one.
- A job left `running` by a stopped worker is marked failed at the next start.

## Data model

| Table | Contents |
|---|---|
| `modules` | key, name, ILIAS course refs |
| `items` | exercise sheets: number, deadline and its source, submitted |
| `files` | downloaded and uploaded documents: path, hash, extraction state |
| `document_pages` | text per page with a full-text index |
| `outline_entries` | PDF bookmarks with page ranges |
| `jobs` | requests from the web process to the worker |
| `heartbeats` | last sign of life of the worker and the backup |
| `events` | append-only log of crawls and changes |

Migrations (Alembic) run when the worker starts. Settings and secrets are never stored in
the database.

## Security

- The only public path is `/mcp`, through Tailscale Funnel, protected by a bearer token
  of at least 32 characters, compared in constant time. Without a valid token, every
  `/mcp*` request gets `401`.
- The web app has no login of its own and relies on the umbrelOS login. Its POST forms
  check the origin and an HMAC-signed CSRF token; responses carry a strict
  Content-Security-Policy.
- Secrets live only in the env file (mode 600), never in the database, images or logs.
  Events record changed key names, never secret values.
- The connector tools only read. They cannot change data, start crawls or reach ILIAS.
