"""Modules (`/modules`): list, add (`/modules/new`), delete with a confirmation. The same
functions as `athena modules` (`athena.modules`), with events of source `web`."""

import re
from dataclasses import dataclass, field

from starlette.requests import Request
from starlette.responses import Response

from athena.db.models import Source
from athena.health import heartbeats
from athena.modules import (
    KEY_PATTERN,
    ModuleError,
    add_module,
    get_summary,
    list_modules,
    module_dir,
    remove_module,
)
from athena.webapp.site import Site, not_found, redirect

MAX_NAME = 200
"""Length of `modules.name`."""
MAX_REFS = 20
_KEY = re.compile(KEY_PATTERN)
_REF_IN_URL = re.compile(r"[?&]ref_id=(\d+)")
_TARGET_IN_URL = re.compile(r"target=[a-z]+_(\d+)|goto\.php/[a-z]+/(\d+)")


@dataclass
class ModuleForm:
    key: str = ""
    name: str = ""
    refs: str = ""
    errors: dict[str, str] = field(default_factory=dict[str, str])

    def parse_refs(self) -> list[int]:
        """Numbers separated by commas or spaces; an ILIAS URL counts as its `ref_id`."""
        refs = []
        for part in re.split(r"[\s,;]+", self.refs.strip()):
            if not part:
                continue
            match = _REF_IN_URL.search(part) or _TARGET_IN_URL.search(part)
            number = next(filter(None, match.groups())) if match else part
            if not number.isascii() or not number.isdigit() or int(number) <= 0:
                self.errors["refs"] = (
                    f"“{part[:60]}” is not an ILIAS course link (nor the number after ref_id=)."
                )
                return []
            refs.append(int(number))
        if not refs:
            self.errors["refs"] = "Enter at least one course link."
        elif len(refs) > MAX_REFS:
            self.errors["refs"] = f"At most {MAX_REFS} course links."
        return refs

    def validate(self) -> list[int]:
        if not self.key:
            self.errors["key"] = "Enter a short name."
        elif not _KEY.fullmatch(self.key):
            self.errors["key"] = (
                "Only lowercase letters, digits, - and _, starting with a letter or digit, "
                "at most 64 characters."
            )
        if len(self.name) > MAX_NAME:
            self.errors["name"] = f"At most {MAX_NAME} characters."
        return self.parse_refs()


async def modules_page(site: Site, request: Request) -> Response:
    async with site.sessions() as session:
        modules = await list_modules(session)
    return await site.render(request, "modules.html", {"active": "modules", "modules": modules})


async def form_page(site: Site, request: Request, form: ModuleForm | None = None) -> Response:
    form = form or ModuleForm()
    return await site.render(
        request,
        "module_new.html",
        {"active": "modules", "form": form},
        status_code=400 if form.errors else 200,
    )


async def add(site: Site, request: Request) -> Response:
    data = await site.form(request)
    form = ModuleForm(
        key=str(data.get("key") or "").strip().lower(),
        name=" ".join(str(data.get("name") or "").split()),
        refs=str(data.get("refs") or ""),
    )
    refs = form.validate()
    if not form.errors:
        async with site.sessions() as session:
            try:
                await add_module(session, form.key, refs, form.name or None, source=Source.WEB)
            except ModuleError as e:
                form.errors["key"] = str(e)
                if form.key in {m.key for m in await list_modules(session)}:
                    form.errors["key"] = f"“{form.key}” exists already."
    if form.errors:
        return await form_page(site, request, form)
    return redirect("/modules", done="module_added", key=form.key)


def _key(request: Request) -> str:
    key = request.path_params["key"]
    if not _KEY.fullmatch(key):
        raise not_found()
    return key


async def confirm_delete(site: Site, request: Request) -> Response:
    key = _key(request)
    async with site.sessions() as session:
        try:
            summary = await get_summary(session, key)
        except ModuleError:
            raise not_found() from None
        worker = (await heartbeats(session)).get("worker")
    error = None
    try:
        folder = str(module_dir(site.data_dir, key))
    except ModuleError as e:
        folder, error = "", str(e)
    crawling = worker is not None and worker.data.get("state") == "crawling"
    return await site.render(
        request,
        "module_delete.html",
        {
            "active": "modules",
            "module": summary,
            "folder": folder,
            "error": error,
            "crawling": crawling,
        },
        status_code=400 if error else 200,
    )


async def delete(site: Site, request: Request) -> Response:
    """Delete after the confirmation page: its form names the key again (`confirm`), so
    a POST that didn't come from that page deletes nothing."""
    form = await site.form(request)
    key = _key(request)
    async with site.sessions() as session:
        try:
            await get_summary(session, key)
        except ModuleError:
            raise not_found() from None
        if form.get("confirm") != key:
            return await site.render(
                request,
                "error.html",
                {
                    "status": 400,
                    "detail": "Not confirmed. Delete the module from the Modules page.",
                },
                status_code=400,
            )
        try:
            removal = await remove_module(session, key, site.data_dir, source=Source.WEB)
        except ModuleError:  # the folder is a symlink: the confirmation page explains it
            return redirect(f"/modules/{key}/delete")
    done = "module_removed_left_over" if removal.left_over else "module_removed"
    return redirect("/modules", done=done, key=key)
