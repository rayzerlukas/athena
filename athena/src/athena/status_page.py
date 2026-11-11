"""Read-only status page in the browser (`athena status`, port 8081).

Shows what `/offen` shows (all open sheets, expected sheets, deadlines), the last
crawl of the worker, documents without text or with extraction errors, a search box
and the version. Server-rendered HTML, no JavaScript.

It has no authentication. It runs as its own process on its own port, so the
Tailscale Funnel in front of the connector (port 8080) never reaches it; bind it to
localhost and reach it through Tailscale (`tailscale serve`, not Funnel) or the Umbrel.
"""

import contextlib
import datetime as dt
import re
from collections.abc import Callable
from html import escape
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from athena.assignments import Overview, current_semester, open_overview, open_sheets
from athena.common.logging import get_logger
from athena.common.version import app_version
from athena.db.models import DocumentPage, Event, File, Semester
from athena.health import Beat, backup_problem, fmt_age, heartbeats, parse_time
from athena.search import SearchHit, search
from athena.semester import Semester as SemesterSpec
from athena.telegram_text import fmt_date, relative_days

log = get_logger("athena.status")

MAX_LISTED = 20
"""Documents listed per problem section (the count is always shown)."""

STYLE = """
:root { color-scheme: light dark; --fg: #1d1d1f; --bg: #fafafa; --muted: #6e6e73;
  --card: #fff; --line: #e3e3e6; --accent: #2a5bd7; --on-accent: #fff; --warn: #b3261e;
  --ok: #1e7b34; }
@media (prefers-color-scheme: dark) { :root { --fg: #ececf0; --bg: #161618; --muted: #9a9aa2;
  --card: #1f1f22; --line: #333338; --accent: #7aa2ff; --on-accent: #10131a; --warn: #ff8a80;
  --ok: #7bd88f; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 860px; margin: 0 auto; padding: 24px 16px 48px; }
header { display: flex; justify-content: space-between; align-items: baseline; gap: 12px;
  flex-wrap: wrap; }
h1 { font-size: 22px; margin: 0; }
h2 { font-size: 16px; margin: 0 0 8px; }
section { background: var(--card); border: 1px solid var(--line); border-radius: 10px;
  padding: 14px 16px; margin-top: 16px; }
ul { margin: 0; padding-left: 20px; }
li { margin: 2px 0; overflow-wrap: anywhere; }
a { color: var(--accent); }
.muted { color: var(--muted); }
.warn { color: var(--warn); }
.ok { color: var(--ok); }
form { display: flex; gap: 8px; }
input[type=search] { flex: 1; min-width: 0; padding: 8px 10px; font: inherit; color: inherit;
  background: var(--bg); border: 1px solid var(--line); border-radius: 8px; }
button { padding: 8px 14px; font: inherit; border: 0; border-radius: 8px;
  background: var(--accent); color: var(--on-accent); }
.hit { margin-top: 12px; }
.snippet { margin: 2px 0 0; color: var(--muted); }
.snippet b { color: var(--fg); }
"""


def _when(value: dt.datetime, now: dt.datetime, tz: ZoneInfo) -> str:
    return f"{fmt_date(value, tz)} ({relative_days(value, now, tz)})"


def _ago(value: dt.datetime, now: dt.datetime) -> str:
    minutes = int((now - value).total_seconds() // 60)
    if minutes < 1:
        return "gerade eben"
    if minutes < 60:
        return f"vor {minutes} min"
    if minutes < 48 * 60:
        return f"vor {minutes // 60} h"
    return f"vor {minutes // (24 * 60)} Tagen"


def file_link(file_id: int, label: str, page: int | None = None) -> str:
    anchor = f"#page={page}" if page else ""
    return f'<a href="/files/{file_id}{anchor}">{escape(label)}</a>'


def render_overview(overview: Overview, now: dt.datetime, tz: ZoneInfo) -> str:
    rows = []
    for s in overview.open_sheets:
        sheet = f"Blatt {s.number}" if s.number is not None else "Blatt"
        estimated = ", geschätzt" if s.due_source == "rhythm" else ""
        if s.due_at:
            urgent = (s.due_at - now) <= dt.timedelta(days=1)
            due = f"Abgabe {_when(s.due_at, now, tz)}{estimated}"
            due = f'<span class="warn">{due}</span>' if urgent else due
        else:
            due = '<span class="muted">Abgabe unbekannt</span>'
        rows.append(f"<li><b>{escape(s.module_name)}</b> {sheet}: {due}</li>")
    body = f"<ul>{''.join(rows)}</ul>" if rows else '<p class="ok">Keine offenen Blätter.</p>'

    if overview.expected:
        today = now.astimezone(tz).date()
        items = []
        for e in overview.expected:
            release = (
                f"seit {fmt_date(e.released_on, tz)} erwartet, noch nicht in ILIAS"
                if e.released_on <= today
                else f"erscheint {fmt_date(e.released_on, tz)}"
            )
            items.append(
                f"<li>{escape(e.module_name)} Blatt {e.number}: {release}, "
                f"Abgabe {fmt_date(e.due_at, tz)}</li>"
            )
        body += f"<h2 style='margin-top:12px'>Erwartet</h2><ul>{''.join(items)}</ul>"

    if overview.deadlines:
        items = []
        for d in overview.deadlines:
            what = "Klausuranmeldung bis" if d.what == "exam_registration" else "Klausur"
            when = fmt_date(d.at, tz, with_time=not d.date_only)
            items.append(f"<li>{escape(d.module_name)}: {what} {when}</li>")
        body += f"<h2 style='margin-top:12px'>Fristen</h2><ul>{''.join(items)}</ul>"
    return body


def render_processes(beats: dict[str, Beat], now: dt.datetime, tz: ZoneInfo) -> str:
    """Heartbeats of worker and bot, and the worker's next planned crawl."""
    names = {"worker": "Worker", "bot": "Telegram-Bot"}
    items = []
    for component, name in names.items():
        found = beats.get(component)
        if found is None:
            items.append(f"<li>{name}: <span class='muted'>noch kein Lebenszeichen</span></li>")
            continue
        age = fmt_age(found.age(now))
        if not found.alive(now):
            items.append(f"<li>{name}: <span class='warn'>meldet sich seit {age} nicht</span></li>")
            continue
        detail = ""
        if component == "worker":
            if found.data.get("state") == "crawling":
                detail = " · crawlt gerade"
            elif next_at := found.data.get("next_crawl_at"):
                with contextlib.suppress(ValueError):
                    detail = f" · nächster Crawl {fmt_date(dt.datetime.fromisoformat(next_at), tz)}"
        items.append(f"<li>{name}: <span class='ok'>läuft</span> (vor {age}){detail}</li>")
    items.append(render_backup(beats.get("backup"), now, tz))
    return f"<ul>{''.join(items)}</ul>"


def render_backup(backup: Beat | None, now: dt.datetime, tz: ZoneInfo) -> str:
    if backup is None:
        return "<li>Backup: <span class='muted'>nicht eingerichtet</span></li>"
    problem = backup_problem(now, backup)
    last = parse_time(backup.data.get("last_success"))
    when = f"letztes {fmt_date(last, tz)}" if last else "noch keins erfolgreich"
    if problem is None:
        file = escape(str(backup.data.get("file") or ""))
        return f"<li>Backup: <span class='ok'>ok</span> ({when}, {file})</li>"
    what = "fehlgeschlagen" if problem.kind == "backup_failed" else "überfällig"
    detail = escape(str(backup.data.get("error") or when))
    return f"<li>Backup: <span class='warn'>{what}</span> ({detail})</li>"


def render_crawl(event: Event | None, now: dt.datetime, tz: ZoneInfo) -> str:
    if event is None:
        return '<p class="muted">Noch kein Crawl aufgezeichnet.</p>'
    data = event.data or {}
    status = data.get("status", "?")
    label = {
        "ok": '<span class="ok">ok</span>',
        "failed": '<span class="warn">ILIAS-Download fehlgeschlagen</span>',
        "error": f'<span class="warn">Fehler ({escape(str(data.get("error") or "?"))})</span>',
    }.get(status, escape(status))
    when = event.created_at
    lines = [f"<p>{fmt_date(when, tz)} ({_ago(when, now)}): {label}"]
    if data.get("download_ok") is None and status != "error":
        lines.append(' <span class="muted">· ohne ILIAS-Download</span>')
    lines.append("</p>")
    if status != "error":
        lines.append(
            f"<p class='muted'>{data.get('added_count', 0)} neue, "
            f"{data.get('changed_count', 0)} geänderte Dateien · "
            f"{data.get('extracted_count', 0)} Texte extrahiert</p>"
        )
    added = data.get("added") or []
    if added:
        more = data.get("added_count", len(added)) - len(added)
        extra = f"<li class='muted'>… und {more} weitere</li>" if more > 0 else ""
        lines.append(f"<ul>{''.join(f'<li>{escape(p)}</li>' for p in added)}{extra}</ul>")
    return "".join(lines)


def render_problems(failed: list[File], n_failed: int, empty: list[File], n_empty: int) -> str:
    if not n_failed and not n_empty:
        return '<p class="ok">Alle Dokumente haben Text.</p>'
    parts = []
    if n_failed:
        items = "".join(
            f"<li>{file_link(f.id, f.path)}<br><span class='muted'>"
            f"{escape(f.extraction_error or '')}</span></li>"
            for f in failed
        )
        parts.append(f"<p class='warn'>{n_failed} mit Extraktionsfehler</p><ul>{items}</ul>")
    if n_empty:
        items = "".join(f"<li>{file_link(f.id, f.path)}</li>" for f in empty)
        parts.append(
            f"<p>{n_empty} ohne Text <span class='muted'>(gescannt? Claude kann sie nicht "
            f"lesen)</span></p><ul>{items}</ul>"
        )
    more = (n_failed - len(failed)) + (n_empty - len(empty))
    if more > 0:
        parts.append(f"<p class='muted'>… und {more} weitere</p>")
    return "".join(parts)


def highlight(snippet: str) -> str:
    """Escape a search snippet and turn its `**term**` markers into bold text."""
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escape(snippet))


def render_hits(query: str, hits: list[SearchHit]) -> str:
    if not hits:
        return f"<p class='muted'>Keine Treffer für „{escape(query)}“.</p>"
    parts = []
    for hit in hits:
        chapter = f" · {escape(hit.chapter)}" if hit.chapter else ""
        more = (
            f" <span class='muted'>(auch S. {', '.join(map(str, hit.other_pages))})</span>"
            if hit.other_pages
            else ""
        )
        snippet = highlight(" ".join(hit.snippet.split()))
        parts.append(
            f"<div class='hit'>{file_link(hit.file_id, hit.path, hit.page)}, "
            f"S. {hit.page}{chapter}{more}<p class='snippet'>{snippet}</p></div>"
        )
    return "".join(parts)


async def _documents_without_text(session: AsyncSession) -> tuple[list[File], int]:
    has_text = exists().where(DocumentPage.file_id == File.id, func.length(DocumentPage.text) > 0)
    cond = (File.text_sha256.is_not(None), File.extraction_error.is_(None), ~has_text)
    count = await session.scalar(select(func.count(File.id)).where(*cond)) or 0
    files = (
        await session.scalars(select(File).where(*cond).order_by(File.path).limit(MAX_LISTED))
    ).all()
    return list(files), count


async def _documents_with_errors(session: AsyncSession) -> tuple[list[File], int]:
    cond = File.extraction_error.is_not(None)
    count = await session.scalar(select(func.count(File.id)).where(cond)) or 0
    files = (
        await session.scalars(select(File).where(cond).order_by(File.path).limit(MAX_LISTED))
    ).all()
    return list(files), count


async def render_page(
    session: AsyncSession,
    now: dt.datetime,
    tz: ZoneInfo,
    semesters: list[SemesterSpec],
    query: str = "",
    max_age_days: int = 14,
) -> str:
    sem: Semester | None = await current_semester(session, now.astimezone(tz).date())
    if sem is None:
        open_html = '<p class="muted">Kein Semester in der Datenbank.</p>'
        sem_label = ""
    else:
        overview = await open_overview(
            session, sem.id, semesters, now, tz, max_age_days=max_age_days
        )
        # all open sheets, not only the next one per module as in /offen
        overview.open_sheets = await open_sheets(session, now, sem.id, max_age_days=max_age_days)
        open_html = render_overview(overview, now, tz)
        sem_label = sem.label

    beats = await heartbeats(session)
    crawl = await session.scalar(
        select(Event).where(Event.action == "crawl").order_by(Event.id.desc()).limit(1)
    )
    failed, n_failed = await _documents_with_errors(session)
    empty, n_empty = await _documents_without_text(session)
    n_files = await session.scalar(select(func.count(File.id))) or 0

    search_html = ""
    if query.strip():
        hits = await search(session, query, limit=20)
        search_html = f"<section><h2>Suche</h2>{render_hits(query, hits)}</section>"

    subtitle = " · ".join(
        escape(part) for part in (sem_label, fmt_date(now, tz), f"Version {app_version()}") if part
    )
    return f"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>athena</title>
<style>{STYLE}</style>
</head>
<body>
<main>
<header>
  <h1>athena</h1>
  <span class="muted">{subtitle}</span>
</header>
<section>
  <form action="/" method="get">
    <input type="search" name="q" value="{escape(query)}" placeholder="In den Unterlagen suchen"
      aria-label="Suche">
    <button type="submit">Suchen</button>
  </form>
</section>
{search_html}
<section><h2>Offen</h2>{open_html}</section>
<section><h2>Prozesse</h2>{render_processes(beats, now, tz)}</section>
<section><h2>Letzter Crawl</h2>{render_crawl(crawl, now, tz)}</section>
<section><h2>Dokumente <span class="muted">({n_files})</span></h2>
{render_problems(failed, n_failed, empty, n_empty)}</section>
</main>
</body>
</html>
"""


def _semesters(loader: Callable[[], list[SemesterSpec]]) -> list[SemesterSpec]:
    try:
        return loader()
    except Exception:  # a broken semester file must not take the page down
        log.exception("could not load the semester files, expected sheets not shown")
        return []


def create_status_app(
    sessions: async_sessionmaker[AsyncSession],
    data_dir: Path,
    tz: ZoneInfo,
    semesters_loader: Callable[[], list[SemesterSpec]],
    max_age_days: int = 14,
) -> Starlette:
    """The ASGI app. `semesters_loader()` returns the semester files (read per request,
    so edits show up without a restart)."""
    root = data_dir.resolve()

    async def index(request: Request) -> Response:
        query = request.query_params.get("q", "")[:200]
        async with sessions() as session:
            html = await render_page(
                session,
                dt.datetime.now(tz),
                tz,
                _semesters(semesters_loader),
                query=query,
                max_age_days=max_age_days,
            )
        return HTMLResponse(html)

    async def document(request: Request) -> Response:
        try:
            file_id = int(request.path_params["file_id"])
        except ValueError:
            return Response("not found", status_code=404)
        async with sessions() as session:
            file = await session.get(File, file_id)
        if file is None:
            return Response("not found", status_code=404)
        path = (root / file.path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return Response("not found", status_code=404)
        # PDFs inline, so the browser's viewer opens them and honours #page=N; everything
        # else (e.g. downloaded HTML) as a download, so nothing from ILIAS runs on this page
        kind = "inline" if path.suffix.lower() == ".pdf" else "attachment"
        headers = {
            "Content-Disposition": f"{kind}; filename*=UTF-8''{quote(path.name)}",
            "X-Content-Type-Options": "nosniff",
        }
        return FileResponse(path, headers=headers)

    async def health(_: Request) -> Response:
        return JSONResponse({"status": "ok"})

    return Starlette(
        routes=[
            Route("/", index),
            Route("/files/{file_id}", document),
            Route("/health", health),
        ]
    )
