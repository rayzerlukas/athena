import argparse
import asyncio
import contextlib
import datetime as dt
import signal
import sys
from zoneinfo import ZoneInfo

from athena import health, notify
from athena.common.logging import configure_logging, get_logger
from athena.common.version import app_version
from athena.config import Settings
from athena.crawl_job import crawl_once, extract_all, record_crawl
from athena.db import migrate
from athena.db.session import create_engine, create_sessionmaker
from athena.search import search
from athena.semester import load_semesters
from athena.sync import SyncReport, sync_semesters

log = get_logger("athena")


async def _sync(settings: Settings) -> SyncReport:
    semesters = load_semesters(settings.semesters_dir)
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            report = await sync_semesters(session, semesters, ZoneInfo(settings.timezone))
    finally:
        await engine.dispose()
    log.info("semesters synced", **vars(report))
    for orphan in report.orphaned_modules:
        log.warning("module no longer in YAML, kept in database", module=orphan)
    return report


async def _worker(settings: Settings, stop: asyncio.Event | None = None) -> None:
    """Long-running loop: crawl ILIAS every `crawl_interval_minutes` until stopped
    (SIGTERM/SIGINT, or `stop` from tests)."""
    if stop is None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):  # not available on Windows
                loop.add_signal_handler(sig, stop.set)

    interval = settings.crawl_interval_minutes * 60
    if interval <= 0:
        log.info("crawling disabled (crawl_interval_minutes=0), idling")
    # what the heartbeat reports (status page, health checks)
    state: dict[str, str | None] = {
        "started_at": dt.datetime.now(dt.UTC).isoformat(),
        "state": "idle",
        "next_crawl_at": None,
    }
    engine = create_engine(settings.database_url)
    beating = asyncio.create_task(
        health.heartbeat_loop(create_sessionmaker(engine), "worker", lambda: dict(state), stop)
    )
    status: str | None = None  # last crawl status, for alerts on changes
    try:
        while not stop.is_set():
            if interval > 0:
                state.update(state="crawling", next_crawl_at=None)
                error = None
                result = None
                started_at = dt.datetime.now(dt.UTC)
                try:
                    result = await crawl_once(settings)
                    new_status = result.status
                except Exception as e:
                    log.exception("crawl failed, retrying next cycle")
                    new_status, error = "error", type(e).__name__
                try:
                    await record_crawl(settings, started_at, result, error)
                except Exception:
                    log.exception("could not record the crawl for the status page")
                if alert := notify.crawl_alert(status, new_status, error):
                    await notify.send(settings, alert)
                if new_status == "ok":
                    await asyncio.to_thread(health.ping, settings.healthcheck_url)
                status = new_status
                next_at = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=interval)
                state.update(state="idle", next_crawl_at=next_at.isoformat())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval if interval > 0 else None)
    finally:
        stop.set()
        await beating
        await engine.dispose()
    log.info("worker stopped")


async def _search(settings: Settings, query: str, module: str | None, limit: int) -> None:
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            hits = await search(session, query, module=module, limit=limit)
    finally:
        await engine.dispose()
    if not hits:
        print("no results")
    for hit in hits:
        snippet = " ".join(hit.snippet.split())
        more = f", also pages {', '.join(map(str, hit.other_pages))}" if hit.other_pages else ""
        print(
            f"[{hit.rank:.3f}] {hit.path} (page {hit.page}/{hit.page_count}{more})\n    {snippet}"
        )


def _serve_mcp(settings: Settings) -> None:
    import uvicorn

    from athena.connector.app import create_app

    engine = create_engine(settings.database_url)
    token = settings.mcp_token.get_secret_value() if settings.mcp_token else None
    app = create_app(
        create_sessionmaker(engine),
        token=token,
        host=settings.mcp_host,
        max_pages=settings.mcp_max_pages,
        open_sheet_max_age_days=settings.open_sheet_max_age_days,
    )
    if not token:
        log.warning("MCP connector runs WITHOUT authentication (localhost only)")
    log.info("MCP connector listening", host=settings.mcp_host, port=settings.mcp_port, path="/mcp")
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port, log_level="warning")


def _serve_status(settings: Settings) -> None:
    import uvicorn

    from athena.status_page import create_status_app

    engine = create_engine(settings.database_url)
    app = create_status_app(
        create_sessionmaker(engine),
        data_dir=settings.data_dir,
        tz=ZoneInfo(settings.timezone),
        semesters_loader=lambda: load_semesters(settings.semesters_dir),
        max_age_days=settings.open_sheet_max_age_days,
    )
    log.info("status page listening", host=settings.status_host, port=settings.status_port)
    uvicorn.run(app, host=settings.status_host, port=settings.status_port, log_level="warning")


async def _health(settings: Settings, component: str) -> int:
    engine = create_engine(settings.database_url)
    try:
        alive = await health.check(create_sessionmaker(engine), component)
    except Exception as e:  # database down, table missing before the first migration, ...
        print(f"{component}: unknown ({type(e).__name__})")
        return 1
    finally:
        await engine.dispose()
    print(f"{component}: {'healthy' if alive else 'no heartbeat'}")
    return 0 if alive else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="athena", description="Study tracker.")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="migrate, sync semesters, then crawl periodically (default)")
    sub.add_parser("migrate", help="apply database migrations")
    sub.add_parser("sync-semesters", help="import semester YAML files into the database")
    crawl = sub.add_parser("crawl", help="download new files from ILIAS once and index them")
    crawl.add_argument(
        "--module", action="append", dest="modules", metavar="ID", help="only this module"
    )
    crawl.add_argument(
        "--index-only", action="store_true", help="skip ILIAS, only index files on disk"
    )
    extract = sub.add_parser("extract", help="extract text from new or changed files")
    extract.add_argument("--force", action="store_true", help="re-extract all files")
    search_cmd = sub.add_parser("search", help="full-text search over all documents")
    search_cmd.add_argument("query", help='e.g. paging tlb, "page table", scheduling -linux')
    search_cmd.add_argument("--module", help="module id or part of its name")
    search_cmd.add_argument("--limit", type=int, default=10)
    sub.add_parser("mcp", help="serve the MCP connector for Claude (Streamable HTTP at /mcp)")
    sub.add_parser("status", help="serve the read-only status page (browser, port 8081)")
    health_cmd = sub.add_parser("health", help="exit 0 if the process beat recently (health check)")
    health_cmd.add_argument("component", choices=["worker", "bot"])
    sub.add_parser("bot", help="run the Telegram bot (/offen, /abgabe, /semester, daily /offen)")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings.load()
    configure_logging(settings.log_level, json=settings.log_json)
    command = args.command or "run"
    if command == "health":  # runs every minute as a container health check: no logging
        sys.exit(asyncio.run(_health(settings, args.component)))
    log.info("starting", version=app_version(), command=command)

    if command in ("run", "migrate", "crawl", "extract", "search"):
        migrate.upgrade(settings.database_url)
    if command in ("run", "sync-semesters", "crawl"):
        asyncio.run(_sync(settings))
    if command == "crawl":
        modules = set(args.modules) if args.modules else None
        asyncio.run(crawl_once(settings, modules, download=not args.index_only))
    if command == "extract":
        asyncio.run(extract_all(settings, force=args.force))
    if command == "search":
        asyncio.run(_search(settings, args.query, args.module, args.limit))
    if command == "mcp":
        _serve_mcp(settings)
    if command == "status":
        _serve_status(settings)
    if command == "bot":
        from athena.telegram_bot import run_bot

        run_bot(settings)
    if command == "run":
        asyncio.run(_worker(settings))
