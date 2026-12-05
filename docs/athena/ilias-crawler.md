# ILIAS crawler

athena downloads course material from KIT ILIAS on a schedule and indexes it.

## How it works

1. For every ILIAS course of a module (`modules.ilias_refs`, added with
   `athena modules add`, see [operations.md](operations.md#modules)), athena configures one
   [PFERD](https://github.com/Garmelon/PFERD) crawler (`kit-ilias-web`) and runs it as a
   library. PFERD handles the KIT Shibboleth login, the course structure and downloads.
2. athena replaces PFERD's interactive prompts with its own authenticators
   (`src/athena/ilias/auth.py`): username and password come from the settings, and the
   6-digit TOTP code is generated from `ATHENA_ILIAS_TOTP_SECRET` (pyotp). Wrong
   credentials raise an error instead of prompting.
3. Files land in `<data_dir>/<module>/<ILIAS folder structure>` (with several
   courses: `<data_dir>/<module>/<ref>/…`). PFERD keeps
   cookies and reports in hidden files there; they are ignored by the indexer.
4. The **indexer** (`src/athena/indexer.py`) walks the data directory, stores each file with
   its SHA-256 in `files`, and logs new and changed files as one `files_indexed` event.
5. The **extractor** stores the text per page ([search.md](search.md)).

PFERD settings chosen by athena: one request at a time with a 1 s delay, no videos or
forums (unless `ATHENA_CRAWL_VIDEOS=true`), links ignored, `on_conflict = no-delete`
(never prompts, never deletes local copies of files removed on ILIAS),
`redownload = never-smart`. PFERD is pinned to an exact version in
`pyproject.toml`; all PFERD-specific code lives in `src/athena/ilias/`.

The **login test** (`test_login` job, [operations.md](operations.md#jobs);
`src/athena/ilias/login.py`) runs PFERD's Shibboleth login with the same authenticators
in a fresh HTTP session (no stored cookies), opens the ILIAS dashboard and checks with
PFERD's `is_logged_in` that ILIAS shows a logged-in page. Nothing is crawled or
downloaded.

When the KIT login asks for a TOTP code but no secret is set, crawls and the login test
fail with that message (`TotpMissing`) instead of prompting: every crawler always gets a
TOTP authenticator, without a secret one that refuses. Before, PFERD fell back to a
terminal prompt, which never returns in a container and hung the worker.

## Exercise-sheet detection

Files that belong to an exercise sheet are attached to an `exercise_sheet` item with
that number (created if missing). The rules (`src/athena/indexer.py`, `sheet_number`) look
at the path below the module folder, in this order:

| Rule | Examples |
|---|---|
| the file name names a sheet (`Blatt`, `Übungsblatt`, `Aufgabenblatt`, `Sheet`, `Exercise`, `Assignment`, `asst`, `ex` + number) | `Blatt05.pdf`, `blatt_5_loesung.pdf`, `Übungsblatt 12.pdf`, `Sheet 7.pdf`, `asst01-templates.tar.gz` |
| the file name is a numbered solution | `loesung01.pdf`, `Lösung 3.pdf`, `solution_02.pdf` |
| a folder names a sheet (innermost wins) | `Übungsblatt 03/Aufgaben.pdf`, `Assignment 2/main.c` |
| a number directly inside a sheet folder (`Übungsblätter`, `Blätter`, `Sheets`, `Exercises`, `Assignments`) | `Übungsblätter/03.pdf`, `Übungsblätter/UE04.pdf` |

Never sheets: words that merely contain a keyword (`Index 2.pdf`), lecture files
(`Vorlesung 05.pdf`), numbers with more than two digits (`Blatt 2025.pdf`), tutors'
material and info sheets (`tutorial-03-….pdf`, `tutoren03-www.pdf`, `Merkblatt-….pdf`),
exams (`Klausur…`), and a bare `Übung`/`UE` + number outside a sheet folder, because those
are usually the slides of the exercise class (`Übung 1 - Zahlendarstellung.pdf`).
File names are compared after Unicode normalisation; doubled extensions
(`Blatt 3.pdf.pdf`) are ignored. Solutions are attached to the same sheet.

The rules are applied to every file on every index run, not only to new ones, so an
improved rule also fixes files indexed earlier (`reassigned` in the `files indexed` log).
Sheets the crawler created that no file belongs to any more and that are not marked as
submitted are then deleted (`sheets_removed`).

## Sheet deadlines

A sheet's deadline comes **only from ILIAS** (`items.due_source = ilias`). ILIAS
exercise assignments carry a deadline. PFERD ignores it, but saves every crawled page
(`dump_pages`) to `<data_dir>/.pferd-pages/<crawler>/<run>/` (crawler = module key, or
`<key>.<ref>` for a module with several courses; keys contain no dot, so names of
different modules never collide). Pages of crawlers that belong to no module are ignored
with one warning per crawler. Every crawl, athena reads the
assignment pages (`ass_id=` in the URL) of the newest run, finds the title and a labelled
deadline ("Abgabetermin", "Ende der Bearbeitungszeit", "Deadline", "Edit Until", …; ILIAS
formats like `16. Nov 2026, 09:00` or `Heute, 23:59`, other spellings such as
`12.11.2026, 23:59` or `November 16th, 2026 - 09:00` too) and deletes older runs. The title
gives the sheet number (`Übungsblatt 3` → sheet 3); sheets announced in ILIAS before any
file exists are created.

A deadline that changes (e.g. extended in ILIAS) is updated and logged as a
`deadline_changed` event. A deadline that disappears from ILIAS (or from the saved pages)
is **not** cleared: a crawl that fails partway must not wipe deadlines, so the last one
seen stays. A deadline given as a date only (`16. Nov 2026`) is due at the end of that
day (23:59); "Heute", "Morgen" and "Gestern" are resolved in `ATHENA_TIMEZONE`, not in the
container's timezone; ILIAS assignments whose title names no sheet number are reported
in the log. A sheet without an ILIAS deadline has none: it is shown as "deadline unknown"
and counts as open for a while after it appeared ([open sheets](connector.md#open-sheets)).
athena does not read deadlines from the sheet text and has no sheet rhythm any more (both
removed in #73; the upgrade resets deadlines that came from them).

The ILIAS page parser is tolerant on purpose (labels and dates in the visible text), but
it is based on the documented ILIAS layout, not on recorded KIT pages. If deadlines are
missing after a real crawl, the saved pages in `.pferd-pages/` show what ILIAS delivered.

## Own submissions

Files you uploaded to an ILIAS exercise are downloaded into its submission folder
(`…/Submission/Blatt01_Tut13.pdf`; also recognised: `Abgabe(n)/`, `Meine Abgaben/`).
After each crawl:

- a submission that belongs to a sheet (its name or folder gives the number) marks that
  sheet as **submitted** (event `sheet_submitted`, source `crawler`), also one marked as
  not submitted by hand: an ILIAS submission wins over a manual mark. It is never set back
  to "not submitted" automatically. Marks by hand: [web app](web-app.md#sheets),
- submissions without a recognisable sheet number are reported in the log,
- submissions are not course material: search leaves them out unless asked
  (`include_submissions`), and they are never used to find a sheet's deadline.

## KIT 2FA (TOTP)

athena needs the **secret** of an authenticator token, not a one-time code. Recommended:
create an additional TOTP token only for athena in the KIT self-service, save its secret
(the base32 text behind the QR code) in your password manager and put it into
`ATHENA_ILIAS_TOTP_SECRET`. You can revoke that token at any time without touching the
authenticator app on your phone.

## Running it

```bash
uv run python -m athena crawl --module os   # one course
uv run python -m athena crawl               # all courses
uv run python -m athena crawl --index-only  # no ILIAS, only index/extract local files
```

The worker (`python -m athena run`) crawls every `ATHENA_CRAWL_INTERVAL_MINUTES`.

## Tests

Tests never contact ILIAS. They cover the authenticators, the generated PFERD
configuration (loaded by PFERD itself, without network), sheet detection and indexing.
The real login must be checked manually: see [operations.md](operations.md).
