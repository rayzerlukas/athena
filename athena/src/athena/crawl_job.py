"""One crawl cycle: download from ILIAS (PFERD), index files, extract their text."""

from dataclasses import dataclass
from zoneinfo import ZoneInfo

from olymp_shared.logging import get_logger

from athena.config import Settings
from athena.db.session import create_engine, create_sessionmaker
from athena.extract import ExtractReport, extract_pending
from athena.ilias.crawl import crawl_targets, run_pferd
from athena.indexer import IndexReport, index_files
from athena.semester import load_semesters
from athena.sync import apply_sheet_schedules

log = get_logger("athena.crawl")


@dataclass
class CrawlResult:
    index: IndexReport
    download_ok: bool | None
    """True/False for a download attempt, None if no download was attempted."""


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

    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            report = await index_files(session, settings.data_dir)
            await apply_sheet_schedules(session, semesters, ZoneInfo(settings.timezone))
            extracted = await extract_pending(session, settings.data_dir)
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
    log_extract_report(extracted)
    return CrawlResult(index=report, download_ok=download_ok)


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
