"""German message texts for the Telegram bot (HTML parse mode)."""

import datetime as dt
from decimal import Decimal, InvalidOperation
from html import escape
from zoneinfo import ZoneInfo

from athena.assignments import ModuleStatus, Overview

WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def num(value: Decimal | float | int) -> str:
    """18.00 -> "18", 17.50 -> "17.5", 6.0 -> "6" (database decimals keep their scale)."""
    return format(Decimal(str(value)).normalize(), "f")


HELP = """\
<b>athena</b>, dein Studien-Assistent

/offen: offene und erwartete Übungsblätter, anstehende Fristen
/abgabe <i>modul</i> <i>nr</i> [<i>punkte</i>]: Blatt als abgegeben markieren
   z. B. <code>/abgabe os 5</code> oder <code>/abgabe os 5 18/20</code>
/semester: Überblick über alle Module
/hilfe: diese Hilfe

Jeden Morgen kommt automatisch die Übersicht von /offen.
Fragen zum Stoff stellst du in der Claude-App (athena-Connector)."""


def fmt_date(value: dt.date | dt.datetime, tz: ZoneInfo, with_time: bool = True) -> str:
    if isinstance(value, dt.datetime):
        local = value.astimezone(tz)
        text = f"{WEEKDAYS[local.weekday()]} {local:%d.%m.}"
        return f"{text} {local:%H:%M}" if with_time else text
    return f"{WEEKDAYS[value.weekday()]} {value:%d.%m.}"


def relative_days(when: dt.datetime, now: dt.datetime, tz: ZoneInfo) -> str:
    days = (when.astimezone(tz).date() - now.astimezone(tz).date()).days
    if days == 0:
        return "heute"
    if days == 1:
        return "morgen"
    return f"in {days} Tagen"


def offen(overview: Overview, now: dt.datetime, tz: ZoneInfo, semester_label: str) -> str:
    lines = [f"📋 <b>Offen</b> · {fmt_date(now, tz, with_time=False)} · {escape(semester_label)}"]

    if overview.open_sheets:
        lines.append("")
        for s in overview.open_sheets:
            sheet = f"Blatt {s.number}" if s.number is not None else "Blatt"
            estimated = ", geschätzt" if s.due_source == "rhythm" else ""
            due = (
                f"Abgabe {fmt_date(s.due_at, tz)} ({relative_days(s.due_at, now, tz)}{estimated})"
                if s.due_at
                else "Abgabe unbekannt"
            )
            urgent = "❗ " if s.due_at and (s.due_at - now) <= dt.timedelta(days=1) else ""
            more = f" (+{s.more} weitere)" if s.more else ""
            lines.append(f"• {urgent}<b>{escape(s.module_name)}</b> {sheet}: {due}{more}")
    else:
        lines += ["", "✅ Keine offenen Blätter."]

    if overview.expected:
        lines += ["", "<b>Erwartet</b>"]
        today = now.astimezone(tz).date()
        for e in overview.expected:
            release = (
                f"seit {fmt_date(e.released_on, tz)} erwartet, noch nicht in ILIAS"
                if e.released_on <= today
                else f"erscheint {fmt_date(e.released_on, tz)}"
            )
            lines.append(
                f"• {escape(e.module_name)} Blatt {e.number}: {release}, "
                f"Abgabe {fmt_date(e.due_at, tz)}"
            )

    if overview.deadlines:
        lines += ["", "<b>Fristen</b>"]
        for d in overview.deadlines:
            what = "Klausuranmeldung bis" if d.what == "exam_registration" else "Klausur"
            when = fmt_date(d.at, tz, with_time=not d.date_only)
            lines.append(f"• 🎓 {escape(d.module_name)}: {what} {when}")
    return "\n".join(lines)


def semester(statuses: list[ModuleStatus], semester_label: str) -> str:
    if not statuses:
        return "Keine Module für dieses Semester definiert."
    lines = [f"📚 <b>{escape(semester_label)}</b>", ""]
    for st in statuses:
        ects = f" · {num(st.ects)} ECTS" if st.ects is not None else ""
        lines.append(f"<b>{escape(st.name)}</b> ({escape(st.module)}){ects}")
        detail = f"   Blätter: {st.submitted}/{st.released} abgegeben"
        if st.percent is not None and st.points is not None and st.max_points is not None:
            detail += f" · Punkte {num(st.points)}/{num(st.max_points)} ({st.percent:.0f} %)"
            if st.min_points_percent is not None:
                ok = st.percent >= st.min_points_percent
                detail += f" {'✅' if ok else '⚠️'} Zulassung ab {num(st.min_points_percent)} %"
        lines.append(detail)
    return "\n".join(lines)


class UsageError(ValueError):
    pass


ABGABE_USAGE = (
    "Benutzung: <code>/abgabe modul nr [punkte]</code>, z. B. <code>/abgabe os 5 18/20</code>"
)


def parse_abgabe(args: list[str]) -> tuple[str, int, Decimal | None, Decimal | None]:
    """`os 5`, `os 5 18`, `os 5 18/20`, `os 5 17,5/20` -> (module, number, points, max).

    Sheet numbers start at 1; points must not be negative or exceed the maximum.
    """
    if len(args) not in (2, 3):
        raise UsageError(ABGABE_USAGE)
    module, number_text = args[0], args[1]
    try:
        number = int(number_text.lstrip("#"))
    except ValueError as e:
        raise UsageError(ABGABE_USAGE) from e
    if number < 1:
        raise UsageError(f"Blattnummern beginnen bei 1. {ABGABE_USAGE}")
    points = max_points = None
    if len(args) == 3:
        try:
            parts = args[2].replace(",", ".").split("/")
            if len(parts) > 2:
                raise InvalidOperation
            points = Decimal(parts[0])
            max_points = Decimal(parts[1]) if len(parts) == 2 else None
        except InvalidOperation as e:
            raise UsageError(ABGABE_USAGE) from e
        if not points.is_finite() or (max_points is not None and not max_points.is_finite()):
            raise UsageError(ABGABE_USAGE)
        if points < 0:
            raise UsageError("Punkte können nicht negativ sein.")
        if max_points is not None and max_points <= 0:
            raise UsageError("Die maximale Punktzahl muss größer als 0 sein.")
        if max_points is not None and points > max_points:
            raise UsageError(
                f"Mehr Punkte als möglich: {num(points)} von {num(max_points)}. {ABGABE_USAGE}"
            )
    return module, number, points, max_points


def abgabe_confirmation(
    module_name: str, number: int, points: Decimal | None, max_points: Decimal | None
) -> str:
    text = f"✅ <b>{escape(module_name)}</b> Blatt {number} als abgegeben markiert"
    if points is not None:
        text += (
            f" ({num(points)}/{num(max_points)} Punkte)"
            if max_points
            else f" ({num(points)} Punkte)"
        )
    return text + "."
