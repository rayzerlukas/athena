"""Past exams the user uploads (`/modules/<key>/exams`): list, upload, delete. This process
checks and stores the files (`athena.uploads`) and queues an `index` job; the worker then
reads their text."""

import asyncio
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from athena import jobs, uploads
from athena.common.logging import get_logger
from athena.db.models import File, JobKind
from athena.health import heartbeats
from athena.modules import ModuleError, ModuleSummary, get_summary
from athena.webapp.site import Site, not_found, path_id, redirect
from athena.webapp.status import POLL_SECONDS, job_view, shown_job

log = get_logger("athena.webapp")

MAX_FILES = 50
MAX_REQUEST_BYTES = 200 * 1024 * 1024
BUSY = "athena is reading files right now. Try again when it is done."


@dataclass(frozen=True)
class ExamView:
    name: str
    id: int | None = None
    """None: stored, not indexed yet."""
    note: str = ""


def _note(file: File) -> str:
    if file.extraction_error:
        return "Not readable"
    if file.text_sha256 is None:
        return "Waiting to be read"
    return f"{file.page_count} page{'s' if file.page_count != 1 else ''}"


async def _module(session: AsyncSession, request: Request) -> ModuleSummary:
    try:
        return await get_summary(session, request.path_params["key"])
    except ModuleError:
        raise not_found() from None


async def _page(
    site: Site,
    request: Request,
    stored: int = 0,
    problems: list[tuple[str, str]] | None = None,
) -> Response:
    async with site.sessions() as session:
        module = await _module(session, request)
        files = await uploads.indexed(session, module.key)
        job = next(iter(await jobs.latest_jobs(session, JobKind.INDEX, limit=1)), None)
        worker = (await heartbeats(session)).get("worker")
    exams = {f.path: ExamView(f.path.rsplit("/", 1)[-1], f.id, _note(f)) for f in files}
    for path in uploads.exams_dir(site.data_dir, module.key).glob("*.pdf"):
        rel = path.relative_to(site.data_dir).as_posix()
        exams.setdefault(rel, ExamView(path.name, note="Waiting to be read"))
    now = site.now()
    view = job_view(job, worker, now) if job is not None and shown_job(job, now) else None
    return await site.render(
        request,
        "exams.html",
        {
            "active": "modules",
            "module": module,
            "exams": [exams[path] for path in sorted(exams)],
            "job": view,
            "stored": stored,
            "problems": problems or [],
            "max_files": MAX_FILES,
            "max_mb": uploads.MAX_FILE_BYTES // 1024 // 1024,
            "max_request_mb": MAX_REQUEST_BYTES // 1024 // 1024,
            "poll_seconds": POLL_SECONDS,
            "head_refresh": POLL_SECONDS * 2 if view and view.poll else None,
        },
        status_code=400 if problems else 200,
    )


async def exams_page(site: Site, request: Request) -> Response:
    return await _page(site, request)


async def upload(site: Site, request: Request) -> Response:
    form = await site.form(request, max_bytes=MAX_REQUEST_BYTES, max_files=MAX_FILES)
    try:
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile) and f.filename]
        async with site.sessions() as session:
            key = (await _module(session, request)).key
            known = await uploads.known_files(session, key)
        known |= await asyncio.to_thread(uploads.files_on_disk, site.data_dir, key)
        stored: list[str] = []
        problems: list[tuple[str, str]] = [] if files else [("No file", "choose at least one PDF")]
        for file in files:
            name = file.filename or ""
            try:
                path = await asyncio.to_thread(
                    uploads.store, site.data_dir, key, name, file.file, known
                )
            except uploads.UploadError as e:
                problems.append((name, str(e)))
            except OSError as e:
                log.error("could not store an upload", error=type(e).__name__, errno=e.errno)
                problems.append((name, "could not be stored; check the free disk space"))
            else:
                stored.append(path.relative_to(site.data_dir).as_posix())
    finally:
        await form.close()
    if stored:
        async with site.sessions() as session:
            await uploads.log_upload(session, key, stored)
            try:
                await jobs.request_job(session, JobKind.INDEX)
            except jobs.JobError:  # the next crawl reads them
                log.warning("could not queue an index job")
    if problems:
        return await _page(site, request, len(stored), problems)
    return redirect(f"/modules/{key}/exams", done="exams_uploaded")


async def _upload_of(session: AsyncSession, request: Request) -> tuple[ModuleSummary, File]:
    """The module and its uploaded file named by the path; 404 for anything else, also for
    a file downloaded from ILIAS."""
    module = await _module(session, request)
    file_id = path_id(request, "file_id")
    for file in await uploads.indexed(session, module.key):
        if file.id == file_id:
            return module, file
    raise not_found()


async def confirm_delete(site: Site, request: Request) -> Response:
    async with site.sessions() as session:
        module, file = await _upload_of(session, request)
    return await site.render(
        request,
        "exam_delete.html",
        {
            "active": "modules",
            "module": module,
            "file_id": file.id,
            "name": file.path.rsplit("/", 1)[-1],
        },
    )


async def delete(site: Site, request: Request) -> Response:
    await site.form(request)
    async with site.sessions() as session:
        module, file = await _upload_of(session, request)
        worker = (await heartbeats(session)).get("worker")
        # the worker may be writing this file's pages
        state = worker.data.get("state") if worker and worker.alive(site.now()) else None
        if state in ("crawling", JobKind.INDEX.value):
            return await site.render(
                request, "error.html", {"status": 503, "detail": BUSY}, status_code=503
            )
        try:
            await uploads.delete_upload(session, site.data_dir, file, module.key)
        except OSError as e:
            log.error("could not delete an upload", error=type(e).__name__, errno=e.errno)
            raise HTTPException(500) from e
    return redirect(f"/modules/{module.key}/exams", done="exam_deleted")
