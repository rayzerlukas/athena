# Semester files

One YAML file per semester in the semesters directory (`athena/semesters/` in the repo,
`ATHENA_SEMESTERS_DIR` at runtime). The **file name is the semester id**: `ws25.yaml` →
`ws25`. Files starting with `_` are templates and ignored
([`_example.yaml`](../../athena/semesters/_example.yaml)).

Unknown keys are rejected, so typos fail with an error instead of being ignored.

## Example

```yaml
label: WS25/26
start: 2025-10-13            # first day of lectures
end: 2026-02-13              # last day of lectures
no_lectures:                 # holidays / breaks
  - 2025-11-01
  - { from: 2025-12-22, to: 2026-01-06 }

modules:
  - id: os
    name: Betriebssysteme
    ects: 6
    ilias_ref: 123456
    lectures:
      - { weekday: mon, time: "10:00", duration_min: 90, room: "HS 1" }
    exercises:
      - { weekday: thu, time: "14:00" }
    sheets:                  # weekly rhythm (optional)
      release_weekday: tue   # a new sheet every Tuesday
      due_weekday: wed       # due on Wednesday ...
      due_weeks_after: 1     # ... one week after the release
      due_time: "23:59"
    admission:
      min_points_percent: 50
      min_presentations: 1
    exam:
      date: 2026-02-20T10:00
      registration_deadline: 2026-01-31
      room: "Audimax"
```

## Reference

### Semester

| Key | Required | Description |
|---|---|---|
| `label` | yes | Display name, e.g. `WS25/26` (alias: `semester`) |
| `start`, `end` | yes | First and last day of lectures (`YYYY-MM-DD`) |
| `no_lectures` | no | List of dates or `{from: date, to: date}` ranges without lectures |
| `modules` | no | List of modules |
| `id` | no | Must equal the file name if given |

### Module

| Key | Required | Description |
|---|---|---|
| `id` | yes | Short id, lowercase letters/digits/`-` (e.g. `os`). Used in folder names, search filters and commands |
| `name` | yes | Full name |
| `ects` | no | Credit points |
| `ilias_ref` | no | ILIAS course `ref_id` (the number in the course URL, `…ref_id=123456`). Only modules with it are crawled |
| `lectures`, `exercises` | no | Weekly slots: `weekday` (`mon`…`sun`), `time` (`"HH:MM"`), `duration_min` (default 90), `room` |
| `sheets` | no | Exercise-sheet rhythm, see below |
| `track_sheets` | no | Default `true`. `false`: the module's exercise sheets never count as open (e.g. a course that only contains old material) |
| `admission` | no | Exam admission rules: `min_points_percent`, `min_presentations`, `notes` |
| `exam` | no | `date` (date or date-time; a date alone is shown without a time), `registration_deadline` (date), `room` |

### Sheet rhythm (`sheets`)

| Key | Default | Description |
|---|---|---|
| `release_weekday` | – | Weekday a new sheet appears. Without it there is no rhythm: sheets only show up once found in ILIAS, without a deadline |
| `first_release` | first `release_weekday` on/after `start` | Release date of sheet 1 |
| `due_weekday` | – | Deadline weekday |
| `due_weeks_after` | `1` | Weeks between release and deadline; the date then moves forward to `due_weekday` |
| `due_time` | `23:59` | Deadline time |

Sheet *n* is expected on the *n*-th release day, skipping lecture-free days. Example:
release Tuesday, `due_weekday: wed`, `due_weeks_after: 1` → due on Wednesday of the
following week (8 days). With `due_weeks_after: 0` it is due the next day.

The deadline is set on every sheet athena knows (found in ILIAS or marked via
`/abgabe`) with the same number, and `/offen` lists the next expected sheet.

## What the sync does

On every worker start (and `python -m athena sync-semesters`):

- semesters and modules are created or updated; the full module definition is stored in
  `modules.config`,
- lectures and tutorials are generated from the weekly slots, skipping `no_lectures`,
  numbered chronologically, timezone-aware (DST-safe),
- the exam becomes an item (`due_at` = registration deadline, 23:59),
- release and deadline from the sheet rhythm are applied to known exercise sheets
  (also after every crawl),
- personal state on items (submitted, points, notes, …) is **never** overwritten,
- sessions that disappear from the schedule are deleted, or marked `cancelled` if they
  already carry personal state,
- modules removed from the file are kept with their data and reported in the log.
