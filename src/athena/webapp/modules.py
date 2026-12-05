"""Modules (`/modules`): list, add, delete with a confirmation. The same functions as
`athena modules` (`athena.modules`), with events of source `web`."""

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
_TARGET_IN_URL = re.compile(r"target=[a-z]+_(\d+)")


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
            number = match.group(1) if match else part
            if not number.isascii() or not number.isdigit() or int(number) <= 0:
                self.errors["refs"] = (
                    f"„{part[:60]}“ ist keine ILIAS-Ref. Erwartet wird die Zahl hinter "
                    "ref_id= in der Kurs-URL (oder die ganze URL)."
                )
                return []
            refs.append(int(number))
        if not refs:
            self.errors["refs"] = "Mindestens eine ILIAS-Ref angeben."
        elif len(refs) > MAX_REFS:
            self.errors["refs"] = f"Höchstens {MAX_REFS} ILIAS-Refs."
        return refs

    def validate(self) -> list[int]:
        if not self.key:
            self.errors["key"] = "Bitte einen Schlüssel angeben."
        elif not _KEY.fullmatch(self.key):
            self.errors["key"] = (
                "Nur Kleinbuchstaben, Ziffern, - und _, beginnend mit Buchstabe oder Ziffer, "
                "höchstens 64 Zeichen (z. B. os oder la-2)."
            )
        if len(self.name) > MAX_NAME:
            self.errors["name"] = f"Höchstens {MAX_NAME} Zeichen."
        return self.parse_refs()


async def page(site: Site, request: Request, form: ModuleForm | None = None) -> Response:
    async with site.sessions() as session:
        modules = await list_modules(session)
    form = form or ModuleForm()
    return site.render(
        request,
        "modules.html",
        {"active": "modules", "modules": modules, "form": form},
        status_code=400 if form.errors else 200,
    )


async def modules_page(site: Site, request: Request) -> Response:
    return await page(site, request)


async def add(site: Site, request: Request) -> Response:
    data = await site.form(request)
    form = ModuleForm(
        key=str(data.get("key") or "").strip(),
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
                    form.errors["key"] = f"Ein Modul „{form.key}“ gibt es schon."
    if form.errors:
        return await page(site, request, form)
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
    return site.render(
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
            return site.render(
                request,
                "error.html",
                {
                    "status": 400,
                    "detail": "Das Löschen wurde nicht bestätigt. Bitte über „Löschen“ "
                    "auf der Modulseite gehen.",
                },
                status_code=400,
            )
        try:
            removal = await remove_module(session, key, site.data_dir, source=Source.WEB)
        except ModuleError:  # the folder is a symlink: the confirmation page explains it
            return redirect(f"/modules/{key}/delete")
    done = "module_removed_left_over" if removal.left_over else "module_removed"
    return redirect("/modules", done=done, key=key)
