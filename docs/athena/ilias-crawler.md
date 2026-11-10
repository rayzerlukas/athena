# ILIAS crawler

athena downloads course material from KIT ILIAS on a schedule and indexes it.

## How it works

1. For every module with an `ilias_ref`, athena configures one
   [PFERD](https://github.com/Garmelon/PFERD) crawler (`kit-ilias-web`) and runs it as a
   library. PFERD handles the KIT Shibboleth login, the course structure and downloads.
2. athena replaces PFERD's interactive prompts with its own authenticators
   (`athena/ilias/auth.py`): username and password come from the settings, and the
   6-digit TOTP code is generated from `ATHENA_ILIAS_TOTP_SECRET` (pyotp). Wrong
   credentials raise an error instead of prompting.
3. Files land in `<data_dir>/<semester>/<module>/<ILIAS folder structure>`. PFERD keeps
   cookies and reports in hidden files there; they are ignored by the indexer.
4. The **indexer** (`athena/indexer.py`) walks the data directory, stores each file with
   its SHA-256 in `files`, and logs new and changed files as one `files_indexed` event.
5. The **extractor** stores the text per page ([search.md](search.md)).

PFERD settings chosen by athena: one request at a time with a 1 s delay, no videos or
forums (unless `ATHENA_CRAWL_VIDEOS=true`), links ignored, `on_conflict = no-delete`
(never prompts, never deletes local copies of files removed on ILIAS),
`redownload = never-smart`. PFERD is pinned to an exact version in
`athena/pyproject.toml`; all PFERD-specific code lives in `athena/ilias/`.

## Exercise-sheet detection

File names like these are attached to an `exercise_sheet` item with that number
(created if missing):

`Blatt05.pdf`, `blatt_5_loesung.pdf`, `Übungsblatt 12.pdf`, `uebungsblatt-03.pdf`,
`Sheet 7.pdf`, `exercise_02.pdf`, `OS_UE04.pdf`, `Übung Nr. 9.pdf`

Not matched: words that merely contain a keyword (`Index 2.pdf`), lecture files
(`Vorlesung 05.pdf`), numbers with more than two digits (`Blatt 2025.pdf`).
Solutions (`Lösung`, `solution`) are attached to the same sheet.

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
