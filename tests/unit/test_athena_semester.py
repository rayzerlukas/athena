import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from athena.semester import (
    Exam,
    Semester,
    Slot,
    Weekday,
    load_semester,
    load_semesters,
    planned_sessions,
)

TZ = ZoneInfo("Europe/Berlin")
EXAMPLE = Path(__file__).parents[2] / "semesters" / "_example.yaml"


def make_semester(**overrides) -> Semester:
    data = {
        "id": "ws25",
        "label": "WS25/26",
        "start": dt.date(2025, 10, 13),  # Monday
        "end": dt.date(2025, 10, 26),  # Sunday, two weeks
        "modules": [{"id": "os", "name": "Betriebssysteme"}],
    }
    return Semester.model_validate(data | overrides)


def test_example_template_is_valid():
    sem = load_semester(EXAMPLE, semester_id="example")
    os_module = sem.module("os")
    assert os_module.admission.min_points_percent == 50
    assert sem.is_lecture_free(dt.date(2025, 11, 1))
    assert sem.is_lecture_free(dt.date(2025, 12, 30))
    assert not sem.is_lecture_free(dt.date(2026, 1, 7))


def test_templates_are_ignored(tmp_path):
    (tmp_path / "_template.yaml").write_text(EXAMPLE.read_text())
    (tmp_path / "ss26.yaml").write_text(
        "label: SS26\nstart: 2026-04-20\nend: 2026-07-31\nmodules: []\n"
    )
    semesters = load_semesters(tmp_path)
    assert [s.id for s in semesters] == ["ss26"]


def test_id_must_match_file_name(tmp_path):
    path = tmp_path / "ws25.yaml"
    path.write_text("id: ss26\nlabel: x\nstart: 2025-10-13\nend: 2026-02-13\n")
    with pytest.raises(ValueError, match="must match the file name"):
        load_semester(path)


def test_unknown_keys_are_rejected():
    with pytest.raises(ValidationError):
        make_semester(modules=[{"id": "os", "name": "OS", "lecturess": []}])


def test_duplicate_module_ids_are_rejected():
    with pytest.raises(ValidationError, match="duplicate module ids: os"):
        make_semester(modules=[{"id": "os", "name": "A"}, {"id": "os", "name": "B"}])


def test_end_before_start_is_rejected():
    with pytest.raises(ValidationError):
        make_semester(start=dt.date(2026, 1, 1), end=dt.date(2025, 1, 1))


def test_planned_sessions_numbers_chronologically_and_skips_holidays():
    sem = make_semester(no_lectures=[dt.date(2025, 10, 15)])  # first Wednesday
    slots = [
        Slot(weekday=Weekday.WED, time=dt.time(12, 0)),
        Slot(weekday=Weekday.MON, time=dt.time(10, 0), duration_min=60, room="HS 1"),
    ]
    sessions = planned_sessions(sem, slots, TZ)

    assert [s.starts_at.date() for s in sessions] == [
        dt.date(2025, 10, 13),
        dt.date(2025, 10, 20),
        dt.date(2025, 10, 22),
    ]
    assert [s.number for s in sessions] == [1, 2, 3]
    first = sessions[0]
    assert first.starts_at == dt.datetime(2025, 10, 13, 10, 0, tzinfo=TZ)
    assert first.ends_at - first.starts_at == dt.timedelta(minutes=60)
    assert first.room == "HS 1"


def test_planned_sessions_handle_dst_change():
    # DST ends on 2025-10-26; a 10:00 lecture stays at 10:00 local time.
    sem = make_semester(start=dt.date(2025, 10, 20), end=dt.date(2025, 11, 2))
    sessions = planned_sessions(sem, [Slot(weekday=Weekday.MON, time=dt.time(10, 0))], TZ)
    assert [s.starts_at.utcoffset() for s in sessions] == [
        dt.timedelta(hours=2),
        dt.timedelta(hours=1),
    ]
    assert all(s.starts_at.hour == 10 for s in sessions)


def test_sheet_schedule_weekly_with_holidays_and_due_dates():
    from athena.semester import sheet_due, sheet_schedule

    sem = make_semester(
        start=dt.date(2025, 10, 13),  # Monday
        end=dt.date(2025, 11, 9),
        no_lectures=[dt.date(2025, 10, 28)],  # second release Tuesday skipped
        modules=[
            {
                "id": "os",
                "name": "OS",
                "sheets": {"release_weekday": "tue", "due_weekday": "wed", "due_time": "12:00"},
            }
        ],
    )
    sheets = sheet_schedule(sem, sem.module("os"), TZ)
    assert [(s.number, s.released_on) for s in sheets] == [
        (1, dt.date(2025, 10, 14)),
        (2, dt.date(2025, 10, 21)),
        (3, dt.date(2025, 11, 4)),
    ]
    # released Tuesday, due one week later moved to Wednesday -> 8 days
    assert sheets[0].due_at == dt.datetime(2025, 10, 22, 12, 0, tzinfo=TZ)

    rules = sem.module("os").sheets.model_copy(update={"due_weeks_after": 0})
    assert sheet_due(rules, dt.date(2025, 10, 14), TZ).date() == dt.date(2025, 10, 15)


def test_sheet_schedule_needs_release_weekday():
    from athena.semester import sheet_schedule

    sem = make_semester(modules=[{"id": "os", "name": "OS", "sheets": {"due_weekday": "wed"}}])
    assert sheet_schedule(sem, sem.module("os"), TZ) == []


def test_sheet_schedule_every_two_weeks():
    from athena.semester import sheet_schedule

    # TGI: a sheet every second Monday, due two weeks later.
    sem = make_semester(
        start=dt.date(2025, 10, 13),
        end=dt.date(2025, 11, 30),
        modules=[
            {
                "id": "tgi",
                "name": "TGI",
                "sheets": {"release_weekday": "mon", "every_weeks": 2, "due_weeks_after": 2},
            }
        ],
    )
    sheets = sheet_schedule(sem, sem.module("tgi"), TZ)
    assert [(s.number, s.released_on, s.due_at.date()) for s in sheets] == [
        (1, dt.date(2025, 10, 13), dt.date(2025, 10, 27)),
        (2, dt.date(2025, 10, 27), dt.date(2025, 11, 10)),
        (3, dt.date(2025, 11, 10), dt.date(2025, 11, 24)),
        (4, dt.date(2025, 11, 24), dt.date(2025, 12, 8)),
    ]


def test_sheet_schedule_last_release_and_deadlines_out_of_breaks():
    from athena.semester import sheet_schedule

    # OS: weekly on Sunday, Christmas break 22.12.-06.01. Found in real use: 14 sheets
    # until the end of the lectures, and the sheet of 21.12. due on 28.12.
    def os_semester(**sheet_rules):
        return make_semester(
            start=dt.date(2025, 10, 13),
            end=dt.date(2026, 2, 13),
            no_lectures=[{"from": dt.date(2025, 12, 22), "to": dt.date(2026, 1, 6)}],
            modules=[
                {
                    "id": "os",
                    "name": "OS",
                    "sheets": {"release_weekday": "sun", "due_weekday": "sun"} | sheet_rules,
                }
            ],
        )

    sem = os_semester()
    before = sheet_schedule(sem, sem.module("os"), TZ)
    christmas = next(s for s in before if s.released_on == dt.date(2025, 12, 21))
    assert christmas.due_at.date() == dt.date(2025, 12, 28)

    sem = os_semester(last_release=dt.date(2026, 1, 25), move_due_out_of_breaks=True)
    sheets = sheet_schedule(sem, sem.module("os"), TZ)
    assert sheets[-1].released_on == dt.date(2026, 1, 25)
    assert len(sheets) == len(before) - 2  # no sheets on 01.02. and 08.02.
    christmas = next(s for s in sheets if s.released_on == dt.date(2025, 12, 21))
    # 28.12. and 04.01. are in the break -> next Sunday after it
    assert christmas.due_at == dt.datetime(2026, 1, 11, 23, 59, tzinfo=TZ)
    after = next(s for s in sheets if s.released_on == dt.date(2026, 1, 11))
    assert after.due_at.date() == dt.date(2026, 1, 18)  # outside the break: unchanged


def test_sheet_schedule_explicit_dates():
    from athena.semester import sheet_schedule

    # GKI: irregular notebooks.
    sem = make_semester(
        modules=[
            {
                "id": "gki",
                "name": "GKI",
                "sheets": {
                    "due_time": "12:00",
                    "dates": [
                        {"release": "2025-10-14", "due": "2025-10-28"},
                        {"release": "2025-11-04", "due": "2025-11-25T18:00"},
                    ],
                },
            }
        ],
    )
    sheets = sheet_schedule(sem, sem.module("gki"), TZ)
    assert [(s.number, s.released_on, s.due_at) for s in sheets] == [
        (1, dt.date(2025, 10, 14), dt.datetime(2025, 10, 28, 12, 0, tzinfo=TZ)),
        (2, dt.date(2025, 11, 4), dt.datetime(2025, 11, 25, 18, 0, tzinfo=TZ)),
    ]


@pytest.mark.parametrize(
    ("sheets", "message"),
    [
        (
            {"release_weekday": "mon", "dates": [{"release": "2025-10-14", "due": "2025-10-21"}]},
            "either release_weekday",
        ),
        ({"dates": [{"release": "2025-10-14", "due": "2025-10-13"}]}, "due before its release"),
        (
            {"release_weekday": "mon", "first_release": "2025-11-03", "last_release": "2025-11-01"},
            "before first_release",
        ),
        ({"release_weekday": "mon", "every_weeks": 0}, "every_weeks"),
    ],
)
def test_invalid_sheet_rules_are_rejected(sheets, message):
    with pytest.raises(ValidationError, match=message):
        make_semester(modules=[{"id": "os", "name": "OS", "sheets": sheets}])


def test_ilias_ref_can_be_a_list_of_courses():
    sem = make_semester(
        modules=[
            {"id": "os", "name": "OS", "ilias_ref": 111},
            {"id": "ti", "name": "TI", "ilias_ref": [222, {"ref": 333, "folder": "RO"}]},
            {"id": "x", "name": "X"},
        ]
    )
    assert [c.ref for c in sem.module("os").ilias_courses] == [111]
    assert [(c.ref, c.folder_name) for c in sem.module("ti").ilias_courses] == [
        (222, "222"),
        (333, "RO"),
    ]
    assert sem.module("x").ilias_courses == []


@pytest.mark.parametrize(
    "ilias_ref",
    [
        [],
        [1, 1],
        [{"ref": 1, "folder": "A"}, {"ref": 2, "folder": "A"}],
        [{"ref": 1, "folder": "../x"}],
    ],
)
def test_invalid_ilias_courses_are_rejected(ilias_ref):
    with pytest.raises(ValidationError):
        make_semester(modules=[{"id": "ti", "name": "TI", "ilias_ref": ilias_ref}])


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2027-03-08", dt.date(2027, 3, 8)),  # a day without time stays a date
        (dt.date(2027, 3, 8), dt.date(2027, 3, 8)),  # what YAML yields for 2027-03-08
        ("2027-03-08T09:00", dt.datetime(2027, 3, 8, 9, 0)),
        (dt.datetime(2027, 3, 8, 9, 0), dt.datetime(2027, 3, 8, 9, 0)),
    ],
)
def test_exam_date_keeps_whether_a_time_was_given(value, expected):
    date = Exam.model_validate({"date": value}).date
    assert date == expected
    assert type(date) is type(expected)
