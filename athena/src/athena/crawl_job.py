"""One crawl cycle: download from ILIAS (PFERD), index files, extract their text, set
sheet deadlines (ILIAS assignments, sheet text, semester-file rhythm)."""

import datetime as dt
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from olymp_shared.logging import get_logger

from athena.config import Settings
from athena.db.models import Event, Source
from athena.db.session import create_engine, create_sessionmaker
from athena.deadlines import DeadlineReport, apply_deadlines
from athena.exams import has_exam_index, rebuild_exam_index
from athena.extract import ExtractReport, extract_pending
from athena.ilias.crawl import crawl_targets, run_pferd, stray_paths
from athena.ilias.exercises import read_exercise_deadlines
from athena.indexer import IndexReport, index_files
from athena.semester import load_semesters
from athena.submissions import apply_submissions
from athena.sync import apply_sheet_schedules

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


async def crawl_once(
    settings: Settings, modules: set[str] | None = None, download: bool = True
) -> CrawlResult:
    semesters = load_semesters(settings.semesters_dir)
    targets = crawl_targets(semesters, settings.data_dir, modules)

    download_ok: bool | None = None
    if download:
        if not settings.ilias_configured:
            log.warning("ILIAS credentials not set, skipping download")
        elif not targets:
            log.warning("no modules with ilias_ref to crawl")
        else:
            log.info("crawling ILIAS", targets=[t.name for t in targets])
            download_ok = await run_pferd(settings, targets)
            if not download_ok:
                log.error("some ILIAS crawlers failed, indexing what was downloaded")

    tz = ZoneInfo(settings.timezone)
    # all crawler names of the semester files, also for `--index-only` runs
    crawler_modules = {
        t.name: (t.semester_id, t.module_id) for t in crawl_targets(semesters, settings.data_dir)
    }
    exercises = read_exercise_deadlines(settings.data_dir, tz, dt.datetime.now(tz).date())
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            report = await index_files(session, settings.data_dir)
            extracted = await extract_pending(session, settings.data_dir)
            deadlines = await apply_deadlines(session, exercises, crawler_modules, tz)
            submissions = await apply_submissions(session)
            exams = None
            if extracted.extracted or not await has_exam_index(session):
                exams = await rebuild_exam_index(session)
            await apply_sheet_schedules(session, semesters, tz)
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
        log.warning("directory does not match a module in the semester YAML", dir=d)
    for path in stray_paths(semesters, settings.data_dir):
        log.warning(
            "left over from before the module had several ILIAS courses; move or delete it",
            path=path,
        )
    log_extract_report(extracted)
    log_deadline_report(deadlines)
    if exams is not None:
        log.info("exam index rebuilt", exams=exams.exams, tasks=exams.tasks)
        for path in exams.without_tasks:
            log.info("exam without recognisable tasks", path=path)
    for sheet in submissions.marked:
        log.info("sheet submitted (found own submission)", sheet=sheet)
    for path in submissions.unmatched:
        log.warning("own submission without a sheet number", path=path)
    return CrawlResult(index=report, download_ok=download_ok, extract=extracted)


def log_deadline_report(report: DeadlineReport) -> None:
    log.info("deadlines", from_ilias=report.from_ilias, from_text=report.from_text)
    for change in report.changed:
        log.info("deadline set", sheet=change)
    for title in report.unmatched:
        log.warning("ILIAS assignment without a sheet number", assignment=title)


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


async def record_crawl(
    settings: Settings,
    started_at: dt.datetime,
    result: CrawlResult | None,
    error: str | None = None,
) -> None:
    """Store the outcome of a worker crawl as an `Event` (action `crawl`) for the status page.

    `result` is None when the crawl raised; `error` then names the exception.
    """
    finished_at = dt.datetime.now(dt.UTC)
    data: dict[str, Any] = {
        "status": result.status if result else "error",
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "error": error,
    }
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
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            session.add(Event(source=Source.CRAWLER, action="crawl", entity="crawl", data=data))
            await session.commit()
    finally:
        await engine.dispose()
