"""Sheets (`/sheets`): every exercise sheet by module; mark one as submitted or not.

A manual mark holds until a crawl finds an ILIAS submission for the sheet, which wins
(`athena.submissions`)."""

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import select
from starlette.requests import Request
from starlette.responses import Response

from athena.db.models import Item, ItemKind, Module
from athena.submissions import SubmissionError, ilias_submitted, mark_submitted
from athena.timefmt import fmt_date, relative_days
from athena.webapp.site import Site, path_id, redirect


@dataclass(frozen=True)
class SheetRow:
    id: int
    label: str
    due: str
    status: str
    state: str
    """CSS class of the status: `ok`, `warn`, `muted`."""
    submitted: bool
    from_ilias: bool


@dataclass(frozen=True)
class ModuleSheets:
    key: str
    name: str
    sheets: list[SheetRow]


def sheet_row(item: Item, from_ilias: bool, now: dt.datetime, site: Site) -> SheetRow:
    label = f"Blatt {item.number}" if item.number is not None else (item.title or "Blatt")
    due = ""
    if item.due_at is not None:
        due = f"{fmt_date(item.due_at, site.tz)} ({relative_days(item.due_at, now, site.tz)})"
    if item.submitted:
        status, state = ("in ILIAS abgegeben" if from_ilias else "abgegeben (manuell)"), "ok"
    elif item.due_at is not None and item.due_at < now:
        status, state = "nicht abgegeben, Frist vorbei", "warn"
    else:
        status, state = "offen", "muted"
    return SheetRow(item.id, label, due, status, state, bool(item.submitted), from_ilias)


async def page(site: Site, request: Request, error: str | None = None) -> Response:
    now = site.now()
    async with site.sessions() as session:
        rows = await session.execute(
            select(Item, Module)
            .join(Module, Module.id == Item.module_id)
            .where(Item.kind == ItemKind.EXERCISE_SHEET)
            .order_by(Module.key, Item.number.asc().nulls_last(), Item.id)
        )
        from_ilias = await ilias_submitted(session)
        groups: dict[str, ModuleSheets] = {}
        for item, module in rows.all():
            group = groups.setdefault(module.key, ModuleSheets(module.key, module.name, []))
            group.sheets.append(sheet_row(item, item.id in from_ilias, now, site))
    return site.render(
        request,
        "sheets.html",
        {"active": "sheets", "modules": list(groups.values()), "error": error},
        status_code=400 if error else 200,
    )


async def sheets_page(site: Site, request: Request) -> Response:
    return await page(site, request)


async def mark(site: Site, request: Request) -> Response:
    form = await site.form(request)
    item_id = path_id(request, "item_id")
    if item_id is None:
        return await page(site, request, "Dieses Blatt gibt es nicht.")
    value = form.get("submitted")
    if value not in ("1", "0"):
        return await page(site, request, "Ungültige Angabe: abgegeben oder nicht abgegeben?")
    async with site.sessions() as session:
        try:
            await mark_submitted(session, item_id, value == "1")
        except SubmissionError as e:
            return await page(site, request, str(e))
    return redirect(f"/sheets#sheet-{item_id}")
