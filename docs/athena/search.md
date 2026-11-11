# Text extraction and search

## Extraction

After indexing, every new or changed file is processed (`src/athena/extract.py`):

| File type | Result |
|---|---|
| PDF | one row per page in `document_pages` (via `pypdf`) |
| `.txt`, `.md`, `.tex`, `.csv`, source code | one row (page 1) |
| everything else (images, archives, …) | skipped |

- A file is re-extracted whenever its hash changes (`files.text_sha256` ≠ `files.sha256`).
- Errors (broken or protected PDFs) are stored in `files.extraction_error`; the file is
  retried only after it changes.
- The text is normalised: umlauts that older LaTeX PDFs store as a separate accent
  (`f ¨ur`, `L ¨osung`, `ungl¨ucklich`) are recombined (`für`, `Lösung`, `unglücklich`),
  then Unicode NFKC turns ligatures (`ﬁ`, `ﬂ`, `ﬀ`) and similar characters into plain
  letters. Whether a gap before such an accent is part of the word (`f ¨ur`) or a word
  boundary (`ist ¨uber`) is decided per page: if most accents on the page come with a
  gap, the gap is dropped before lowercase umlauts.
- Pages without text are kept empty so page numbers stay correct. Files without any
  text are reported in the log; these are usually scans. OCR is not implemented.
- `python -m athena extract --force` re-extracts everything. Run it once after an update
  that improves the extractor (the release notes say so); otherwise only new or changed
  files get the new text.

## Outline

During extraction athena also builds an outline per document (`outline_entries`,
`src/athena/outline.py`), rule-based:

1. **PDF bookmarks**, with their levels (LaTeX beamer and most scripts have them),
2. otherwise **slide titles**: the first meaningful line of each page. Lines that start
   at least 30 % of the pages (course name, running headers) and page numbers are skipped;
   consecutive pages with the same title (animation steps) become one entry. Not used for
   documents over 200 pages without bookmarks (books, manuals),
3. Markdown (`#`) and LaTeX (`\section`, …) headings for text files.

Each entry covers a page range. Search hits name the deepest entry containing their page
(`chapter`), and the connector's `outline` tool returns the whole outline, so Claude can
go to the right section before reading pages.

The migration that introduced outlines marks all documents for re-extraction; the next
crawl rebuilds text and outlines (this also applies the umlaut normalisation to older
documents).

## Past exams

After each crawl that extracted something, athena rebuilds an index of past exams
(`src/athena/exams.py`, tables `exam_tasks` and `exam_task_links`), rule-based:

- **Exams** are documents whose name or folder says so: `Altklausur…`, `Klausur…`,
  `Probeklausur`, `Nachklausur`, `exam` (as a word). A solution (`…_Loesung`, `solution`,
  `mit Lösungen`) is paired with its exam by name.
- **Tasks** start at a heading at the beginning of a line: `Aufgabe 3 (12 Punkte): Paging`,
  `Task 2`, `Problem 1`, `Frage 4`. Numbers must increase by one, so references in the text
  ("siehe Aufgabe 2") and sub-tasks (`Aufgabe 2.1`) don't split a task. Points are removed
  from the title. Exams without such headings are logged ("exam without recognisable
  tasks").
- **Solution pages** come from the solution's own task headings.
- **Related pages:** the 40 most frequent terms of a task are searched (OR) in the same
  module's other documents (not exams, solutions or own submissions); the best page of
  each of the top 3 documents is stored with its score and chapter.

The links are hints, not judgements: Claude reads the pages and decides when asked. The
connector exposes them as `exam_tasks` and `exam_tasks_for_lecture`.

## Search

Own submissions (files in ILIAS submission folders, see
[ilias-crawler.md](ilias-crawler.md#own-submissions)) are left out unless
`include_submissions` is set.


Postgres full-text search on a generated `tsvector` column with a GIN index. The vector
combines **German and English** stemming because the material mixes both languages:

- `Seitentabelle` finds `Seitentabellen`, `Verklemmung` finds `Verklemmungen`
- `schedule` finds `scheduling`

Query syntax (Postgres `websearch_to_tsquery`):

| Query | Meaning |
|---|---|
| `paging tlb` | both words |
| `"page table"` | exact phrase |
| `paging or segmentation` | either word |
| `scheduling -linux` | without "linux" |

Results are individual pages with a snippet where matches are wrapped in `**`.
Filters: module (id or part of the name) and semester.

### Ranking

Postgres ranks the matching pages (`ts_rank_cd`) and returns the best 200; athena then
re-scores and folds them (`src/athena/search.py`):

| Rule | Why |
|---|---|
| the rank saturates: `rank / (rank + 0.5)` | a paper that says "fork" on every line is not ten times as relevant as the slide that explains it |
| documents over 100 pages: × `(pages / 100) ^ -0.75` (1,772 pages → × 0.12) | manuals and whole books (Intel SDM) must not push the slides away |
| a folder like `Related Work`, `Literatur`, `Papers`, `Further Reading`, `Zusatzmaterial`, `Archiv`: × 0.3 | background material comes after the lecture |
| identical files (same hash, e.g. `blatt07.pdf` in two folders) appear once | duplicates |
| identical page texts (the same deck as `03_Scheduling` and `03_1_Scheduling`) appear once | duplicates |
| at most 2 hits per file; further matching pages, and pages next to a hit (animation steps of one slide), are folded into the hit as `other_pages` | one document must not fill the result list |

A query that names an exercise sheet by number (`Übungsblatt 2`, `Blatt 02`, `Sheet 2`,
`assignment 2`) searches the files attached to that sheet (see
[sheet detection](ilias-crawler.md#exercise-sheet-detection)), so it works whatever the
sheet is called in its file name (OS: `Assignment 2.pdf`). Without further words the
result is the first page of each of the sheet's files; with words
(`Blatt 2 Deadlock`) they are searched within the sheet, falling back to its first pages.
If the sheet is unknown, the query is a normal full-text search.

The relevance set in `tests/unit/test_athena_search_relevance.py` holds the queries
from real use that ranked badly; add a case there when a query ranks badly again.

```bash
uv run python -m athena search "seitentabelle" --module os --limit 5
```

The same functions (`athena.search.search` and `read_pages`) back the connector tools
`search_documents` and `read_document` ([connector.md](connector.md)).
