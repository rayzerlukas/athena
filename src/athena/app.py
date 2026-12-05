import argparse
import asyncio
import contextlib
import datetime as dt
import signal
import sys
from zoneinfo import ZoneInfo

from athena import health
from athena.common.logging import configure_logging, get_logger
from athena.common.version import app_version
from athena.config import Settings
from athena.crawl_job import crawl_once, extract_all, record_crawl
from athena.db import migrate
from athena.db.session import create_engine, create_sessionmaker
from athena.modules import (
    ModuleError,
    add_module,
    get_summary,
    list_modules,
    module_dir,
    remove_module,
)
from athena.search import search

log = get_logger("athena")


def _confirm(question: str) -> bool:
    """Ask on the terminal; without one (e.g. `docker exec` without -it) the answer is no."""
    if not sys.stdin.isatty():
        print(f"{question}\nno terminal to confirm on: answering no")
        return False
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "j", "ja")
    except EOFError:
        return False


async def _modules(settings: Settings, args: argparse.Namespace) -> int:
    """`athena modules list|add|remove`; returns the exit code."""
    engine = create_engine(settings.database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            if args.modules_command == "list":
                modules = await list_modules(session)
                if not modules:
                    print("no modules; add one with: athena modules add <key> <ilias_ref>...")
                for m in modules:
                    refs = ", ".join(map(str, m.ilias_refs))
                    print(f"{m.key}\t{m.name}\tILIAS {refs}\t{m.files} files, {m.sheets} sheets")
            elif args.modules_command == "add":
                module = await add_module(session, args.key, args.ilias_refs, args.name)
                print(f"added {module.key} ({module.name}); the next crawl downloads it")
            else:
                folder = module_dir(settings.data_dir, args.key)
                summary = await get_summary(session, args.key)
                question = (
                    f"Remove module {summary.key} ({summary.name}) with {summary.files} files "
                    f"and {summary.sheets} sheets from the database, and delete {folder}?"
                )
                if not args.yes and not _confirm(question):
                    print("aborted, nothing removed (use --yes to skip the question)")
                    return 1
                removal = await remove_module(session, args.key, settings.data_dir)
                deleted = "" if folder in removal.left_over else f" and deleted {folder}"
                print(f"removed {summary.key}{deleted}")
                for path in removal.left_over:
                    print(f"warning: could not delete {path}; delete it by hand", file=sys.stderr)
    except ModuleError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    return 0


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
    try:
        while not stop.is_set():
            if interval > 0:
                state.update(state="crawling", next_crawl_at=None)
                error = None
                result = None
                started_at = dt.datetime.now(dt.UTC)
                try:
                    result = await crawl_once(settings)
                    status = result.status
                except Exception as e:
                    log.exception("crawl failed, retrying next cycle")
                    status, error = "error", type(e).__name__
                try:
                    await record_crawl(settings, started_at, result, error)
                except Exception:
                    log.exception("could not record the crawl for the status page")
                if status == "ok":
                    await asyncio.to_thread(health.ping, settings.healthcheck_url)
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
        tz=ZoneInfo(settings.timezone),
        crawl_interval_minutes=settings.crawl_interval_minutes,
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
    sub.add_parser("run", help="migrate, then crawl periodically (default)")
    sub.add_parser("migrate", help="apply database migrations")
    modules = sub.add_parser("modules", help="list, add or remove modules (courses)")
    modules_sub = modules.add_subparsers(dest="modules_command", required=True)
    modules_sub.add_parser("list", help="list the modules")
    add = modules_sub.add_parser("add", help="add a module by its ILIAS course ref(s)")
    add.add_argument("key", help="short id, e.g. os (lowercase letters, digits, - and _)")
    add.add_argument(
        "ilias_refs", type=int, nargs="+", metavar="ilias_ref", help="ref_id of an ILIAS course"
    )
    add.add_argument("--name", help="display name (default: the key)")
    remove = modules_sub.add_parser(
        "remove", help="remove a module with its files, sheets and downloads"
    )
    remove.add_argument("key")
    remove.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    crawl = sub.add_parser("crawl", help="download new files from ILIAS once and index them")
    crawl.add_argument(
        "--module", action="append", dest="modules", metavar="KEY", help="only this module"
    )
    crawl.add_argument(
        "--index-only", action="store_true", help="skip ILIAS, only index files on disk"
    )
    extract = sub.add_parser("extract", help="extract text from new or changed files")
    extract.add_argument("--force", action="store_true", help="re-extract all files")
    search_cmd = sub.add_parser("search", help="full-text search over all documents")
    search_cmd.add_argument("query", help='e.g. paging tlb, "page table", scheduling -linux')
    search_cmd.add_argument("--module", help="module key or part of its name")
    search_cmd.add_argument("--limit", type=int, default=10)
    sub.add_parser("mcp", help="serve the MCP connector for Claude (Streamable HTTP at /mcp)")
    sub.add_parser("status", help="serve the read-only status page (browser, port 8081)")
    health_cmd = sub.add_parser("health", help="exit 0 if the process beat recently (health check)")
    health_cmd.add_argument("component", choices=["worker"])
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings.load()
    configure_logging(settings.log_level, json=settings.log_json)
    command = args.command or "run"
    if command == "health":  # runs every minute as a container health check: no logging
        sys.exit(asyncio.run(_health(settings, args.component)))
    log.info("starting", version=app_version(), command=command)

    if command in ("run", "migrate", "modules", "crawl", "extract", "search"):
        migrate.upgrade(settings.database_url)
    if command == "modules":
        sys.exit(asyncio.run(_modules(settings, args)))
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
    if command == "run":
        asyncio.run(_worker(settings))
