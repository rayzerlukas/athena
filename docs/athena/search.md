# Text extraction and search

## Extraction

After indexing, every new or changed file is processed (`athena/extract.py`):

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

## Search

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

Results are individual pages, ranked (`ts_rank_cd`), with a snippet where matches are
wrapped in `**`. Filters: module (id or part of the name) and semester.

```bash
uv run python -m athena search "seitentabelle" --module os --limit 5
```

The same functions (`athena.search.search` and `read_pages`) back the connector tools
`search_documents` and `read_document` ([connector.md](connector.md)).
