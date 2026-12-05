# Semester files

One YAML file per semester in the semesters directory (`semesters/` in the repo,
`ATHENA_SEMESTERS_DIR` at runtime). The **file name is the semester id**: `ws25.yaml` →
`ws25`. Files starting with `_` are templates and ignored
([`_example.yaml`](../../semesters/_example.yaml)).

Unknown keys are rejected, so typos fail with an error instead of being ignored
(except the removed `sheets`, see [module](#module)).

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
| `ilias_ref` | no | ILIAS course `ref_id` (the number in the course URL, `…ref_id=123456`). Only modules with it are crawled. A module spread over several courses takes a list, see [several ILIAS courses](#several-ilias-courses) |
| `lectures`, `exercises` | no | Weekly slots: `weekday` (`mon`…`sun`), `time` (`"HH:MM"`), `duration_min` (default 90), `room` |
| `sheets` | no | Removed (the sheet rhythm, #73): sheet deadlines come only from [ILIAS](ilias-crawler.md#sheet-deadlines). Still accepted and ignored, so older files load; delete it |
| `track_sheets` | no | Default `true`. `false`: the module's exercise sheets never count as open (e.g. a course that only contains old material) |
| `admission` | no | Exam admission rules: `min_points_percent`, `min_presentations`, `notes` |
| `exam` | no | `date` (date or date-time; a date alone is shown without a time), `registration_deadline` (date), `room` |

### Several ILIAS courses

Some modules are split over several ILIAS courses (e.g. lecture and exercise class, or
two lectures with a shared exam). `ilias_ref` then takes a list; each course is
downloaded into its own subfolder of the module, named after `folder` or the ref id:

```yaml
- id: ti
  name: Technische Informatik
  ilias_ref:
    - { ref: 2345678, folder: DT }   # -> <data>/ws25/ti/DT/...
    - { ref: 3456789, folder: RO }   # -> <data>/ws25/ti/RO/...
```

A single `ilias_ref` keeps downloading directly into the module folder.

**Switching an existing module to a list:** files downloaded before stay directly in the
module folder (athena never deletes downloads) and are indexed in addition to the new
copies in the course subfolders. Search shows identical files once, and sheets keep their
numbers, but the old copies are clutter: every crawl logs them ("left over from before the
module had several ILIAS courses"). Move them into the matching course folder or delete
them once.

Exercise sheets are numbered per module: if two courses both publish a "Blatt 1", they
count as the same sheet. For courses with separate sheet series, keep two modules.

## What the sync does

On every worker start (and `python -m athena sync-semesters`):

- semesters and modules are created or updated; the full module definition is stored in
  `modules.config`,
- lectures and tutorials are generated from the weekly slots, skipping `no_lectures`,
  numbered chronologically, timezone-aware (DST-safe),
- the exam becomes an item (`due_at` = registration deadline, 23:59),
- personal state on items (submitted, points, notes, …) is **never** overwritten,
- sessions that disappear from the schedule are deleted, or marked `cancelled` if they
  already carry personal state,
- modules removed from the file are kept with their data and reported in the log.
