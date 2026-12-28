"""One crawl cycle: download from ILIAS (PFERD), index files, extract their text, set
sheet deadlines (from ILIAS assignments, else from the sheets)."""

import datetime as dt
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from athena.common.logging import get_logger
from athena.config import Settings
from athena.db.models import Event, Module, Source
from athena.db.session import create_engine, create_sessionmaker
from athena.deadlines import DeadlineReport, apply_deadlines, apply_sheet_deadlines
from athena.extract import ExtractReport, extract_pending
from athena.ilias.crawl import crawl_targets, run_pferd
from athena.ilias.exercises import DUMP_DIR, read_exercise_deadlines
from athena.indexer import IndexReport, index_files
from athena.submissions import apply_submissions

log = get_logger("athena.crawl")


@dataclass
class CrawlResult:
    index: IndexReport
    download_ok: bool | None
    """True/False for a download attempt, None if no download was attempted."""
    extract: ExtractReport = field(default_factory=ExtractReport)

    @property
    def status(self) -> str:
        return "failed" if self.download_ok is False else "ok"


async def load_modules(settings: Settings) -> list[Module]:
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            return list((await session.scalars(select(Module).order_by(Module.key))).all())
    finally:
        await engine.dispose()


Progress = Callable[[str], Awaitable[None]]
"""Called with the step a crawl starts (`download`, `index`, `extract`, `deadlines`)."""


async def _no_progress(_step: str) -> None:
    pass


async def crawl_once(
    settings: Settings,
    modules: set[str] | None = None,
    download: bool = True,
    progress: Progress = _no_progress,
) -> CrawlResult:
    all_modules = await load_modules(settings)
    targets = crawl_targets(all_modules, settings.data_dir, modules)

    download_ok: bool | None = None
    if download:
        if not settings.ilias_configured:
            log.warning("ILIAS credentials not set, skipping download")
        elif not targets:
            log.warning("no modules to crawl: add one with `athena modules add`")
        else:
            log.info("crawling ILIAS", targets=[t.name for t in targets])
            await progress("download")
            download_ok = await run_pferd(settings, targets)
            if not download_ok:
                log.error("some ILIAS crawlers failed, indexing what was downloaded")

    tz = ZoneInfo(settings.timezone)
    # all crawler names of all modules, also for `--index-only` runs
    crawler_modules = {t.name: t.module_key for t in crawl_targets(all_modules, settings.data_dir)}
    exercises = read_exercise_deadlines(settings.data_dir, tz, dt.datetime.now(tz).date())
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            await progress("index")
            report = await index_files(session, settings.data_dir)
            await progress("extract")
            extracted = await extract_pending(session, settings.data_dir)
            await progress("deadlines")
            deadlines = await apply_deadlines(session, exercises, crawler_modules)
            await apply_sheet_deadlines(session, tz, deadlines)
            submissions = await apply_submissions(session)
    finally:
        await engine.dispose()

    log.info(
        "files indexed",
        added=len(report.added),
        changed=len(report.changed),
        sheets_created=report.sheets_created,
        reassigned=len(report.reassigned),
        sheets_removed=report.sheets_removed,
    )
    for path in report.added:
        log.info("new file", path=path)
    for d in report.unknown_dirs:
        log.warning("directory does not belong to a module (see `athena modules`)", dir=d)
    log_extract_report(extracted)
    log_deadline_report(deadlines)
    for sheet in submissions.marked:
        log.info("sheet submitted (found own submission)", sheet=sheet)
    for path in submissions.unmatched:
        log.warning("own submission without a sheet number", path=path)
    return CrawlResult(index=report, download_ok=download_ok, extract=extracted)


def log_deadline_report(report: DeadlineReport) -> None:
    log.info("deadlines", from_ilias=report.from_ilias, from_sheet=report.from_sheet)
    for change in report.changed:
        log.info("deadline set", sheet=change)
    for title in report.unmatched:
        log.warning("ILIAS assignment without a sheet number", assignment=title)
    for crawler in report.unknown_crawlers:
        log.warning(
            "saved pages of an unknown crawler, ignored (delete the folder)",
            folder=f"{DUMP_DIR}/{crawler}",
        )


def log_extract_report(report: ExtractReport) -> None:
    log.info("text extracted", files=len(report.extracted), failed=len(report.failed))
    for path, error in report.failed.items():
        log.warning("text extraction failed", path=path, error=error)
    for path in report.without_text:
        log.warning("no text found (scanned document?)", path=path)


async def extract_all(settings: Settings, force: bool = False) -> ExtractReport:
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            report = await extract_pending(session, settings.data_dir, force=force)
    finally:
        await engine.dispose()
    log_extract_report(report)
    return report


MAX_LISTED = 50
"""Paths stored per list in a crawl event (the counts are always complete)."""


def crawl_event_data(
    started_at: dt.datetime,
    result: CrawlResult | None,
    error: str | None = None,
    job_id: int | None = None,
) -> dict[str, Any]:
    """What a `crawl` event stores (and a `crawl` job's result): status, times, counts and
    the first `MAX_LISTED` paths. `error` names the exception, never its message."""
    data: dict[str, Any] = {
        "status": result.status if result else "error",
        "started_at": started_at.isoformat(),
        "finished_at": dt.datetime.now(dt.UTC).isoformat(),
        "error": error,
    }
    if job_id is not None:
        data["job_id"] = job_id
    if result is not None:
        data |= {
            "download_ok": result.download_ok,
            "added": result.index.added[:MAX_LISTED],
            "added_count": len(result.index.added),
            "changed_count": len(result.index.changed),
            "extracted_count": len(result.extract.extracted),
            "failed": dict(list(result.extract.failed.items())[:MAX_LISTED]),
            "failed_count": len(result.extract.failed),
            "without_text": result.extract.without_text[:MAX_LISTED],
            "without_text_count": len(result.extract.without_text),
        }
    return data


async def record_crawl(
    settings: Settings,
    started_at: dt.datetime,
    result: CrawlResult | None,
    error: str | None = None,
    job_id: int | None = None,
) -> dict[str, Any]:
    """Store the outcome of a worker crawl as an `Event` (action `crawl`) for the web app
    and return its data.

    `result` is None when the crawl raised; `error` then names the exception. `job_id`:
    the crawl ran for a job of the web app (`athena.jobs`).
    """
    data = crawl_event_data(started_at, result, error, job_id)
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            session.add(Event(source=Source.CRAWLER, action="crawl", entity="crawl", data=data))
            await session.commit()
    finally:
        await engine.dispose()
    return data
