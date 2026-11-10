"""One crawl cycle: download from ILIAS (PFERD), then index into the database."""

from olymp_shared.logging import get_logger

from athena.config import Settings
from athena.db.session import create_engine, create_sessionmaker
from athena.ilias.crawl import crawl_targets, run_pferd
from athena.indexer import IndexReport, index_files
from athena.semester import load_semesters

log = get_logger("athena.crawl")


async def crawl_once(
    settings: Settings, modules: set[str] | None = None, download: bool = True
) -> IndexReport:
    semesters = load_semesters(settings.semesters_dir)
    targets = crawl_targets(semesters, settings.data_dir, modules)

    if download:
        if not settings.ilias_configured:
            log.warning("ILIAS credentials not set, skipping download")
        elif not targets:
            log.warning("no modules with ilias_ref to crawl")
        else:
            log.info("crawling ILIAS", targets=[t.name for t in targets])
            ok = await run_pferd(settings, targets)
            if not ok:
                log.error("some ILIAS crawlers failed, indexing what was downloaded")

    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            report = await index_files(session, settings.data_dir)
    finally:
        await engine.dispose()

    log.info(
        "files indexed",
        added=len(report.added),
        changed=len(report.changed),
        sheets_created=report.sheets_created,
    )
    for path in report.added:
        log.info("new file", path=path)
    for d in report.unknown_dirs:
        log.warning("directory does not match a module in the semester YAML", dir=d)
    return report
