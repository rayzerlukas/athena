"""End-to-end in a real browser: the web app clicked through with Chromium.

Playwright (Python) against the running compose stack of conftest.py, with the fake
ILIAS: first start, connector token (generate, rotate), modules (add, delete with the
confirmation page), "Sync now", open sheets, the semester map, ILIAS login and
"Test login", and a pass on a phone-sized viewport. Every page is watched for console
errors and uncaught exceptions, so a script or style blocked by the Content-Security-
Policy fails the test. No fixed sleeps: Playwright's `expect` waits for the page.

Marker `browser`: `uv run pytest tests/e2e -m browser` runs only these,
`-m "not browser"` the others. Chromium: `ATHENA_E2E_CHROMIUM` (path to the binary),
else `/opt/pw-browsers/chromium` if it exists, else Playwright's own
(`uv run playwright install chromium`).
"""

import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import (
    ILIAS_PASSWORD,
    ILIAS_TOTP_SECRET,
    ILIAS_USER,
    MCP_TOKEN,
    WEB_URL,
    athena_cli,
    mcp_status,
    remove_token,
    save_config,
    wait_for_interval,
)
from pdfgen import make_pdf
from playwright.sync_api import Browser, Page, Playwright, expect, sync_playwright

pytestmark = pytest.mark.browser

PREINSTALLED_CHROMIUM = Path("/opt/pw-browsers/chromium")
JOB_TIMEOUT_MS = 120_000
"""A job waits for the worker's next poll and may queue behind a scheduled crawl."""
LOGIN_KEYS = ("ATHENA_ILIAS_USERNAME", "ATHENA_ILIAS_PASSWORD", "ATHENA_ILIAS_TOTP_SECRET")
NAV_PAGES = ["/", "/semester", "/modules", "/settings"]
PAGES = [*NAV_PAGES, "/modules/new", "/modules/os/delete", "/ilias", "/connector", "/unreadable"]


def chromium_path() -> str | None:
    if path := os.environ.get("ATHENA_E2E_CHROMIUM"):
        return path
    return str(PREINSTALLED_CHROMIUM) if PREINSTALLED_CHROMIUM.exists() else None


@pytest.fixture(scope="module")
def playwright() -> Iterator[Playwright]:
    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="module")
def browser(playwright: Playwright) -> Iterator[Browser]:
    path = chromium_path()
    # full Chromium in new headless mode, not Playwright's headless shell: the shell
    # skips things a real browser does (e.g. it never asks for a favicon)
    browser = (
        playwright.chromium.launch(executable_path=path)
        if path
        else playwright.chromium.launch(channel="chromium")
    )
    yield browser
    browser.close()


def watched(page: Page) -> list[str]:
    """Console errors (a CSP violation is one) and uncaught exceptions of `page`."""
    errors: list[str] = []
    page.on(
        "console",
        lambda m: (
            errors.append(f"console: {m.text} ({m.location.get('url')})")
            if m.type == "error"
            else None
        ),
    )
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    return errors


@pytest.fixture
def page(browser: Browser, indexed) -> Iterator[Page]:
    context = browser.new_context(base_url=WEB_URL, locale="de-DE")
    page = context.new_page()
    errors = watched(page)
    yield page
    context.close()
    assert errors == [], errors


def message(page: Page):
    return page.locator("p.toast")


def job_box(page: Page):
    return page.locator("#job")


def nav(page: Page, name: str):
    return page.get_by_role("navigation").get_by_role("link", name=name, exact=True)


def test_first_start_and_connector_token(page: Page, indexed):
    """Without a token the setup steps list the connector; the token generated in
    the page opens `/mcp`; rotating it on the confirmation page locks the old one out."""
    env = indexed["env"]
    remove_token(env)
    try:
        page.goto("/")
        setup = page.get_by_role("region", name="Setup")
        # the stack has crawled already: only the open steps are listed
        expect(setup.locator("li")).to_contain_text(["ILIAS login", "Claude"])
        assert mcp_status(f"Bearer {MCP_TOKEN}") == 401

        setup.get_by_role("link", name="Claude").click()
        expect(page).to_have_url(f"{WEB_URL}/connector")
        page.get_by_role("button", name="Create token").click()
        first = page.locator("#new-token").inner_text()
        assert len(first) >= 32
        assert mcp_status(f"Bearer {first}") == 200

        nav(page, "Settings").click()
        page.get_by_role("main").get_by_role("link", name="Claude").click()
        expect(page.locator("#new-token")).to_have_count(0)  # shown once
        expect(page.get_by_text(f"••••{first[-4:]}")).to_be_visible()
        page.get_by_role("link", name="Replace").click()
        expect(page.get_by_role("heading", name="Replace token?")).to_be_visible()
        page.get_by_role("button", name="Replace").click()
        second = page.locator("#new-token").inner_text()
        assert second and second != first
        assert mcp_status(f"Bearer {first}") == 401
        assert mcp_status(f"Bearer {second}") == 200

        page.goto("/")
        expect(setup.locator("li")).to_contain_text(["ILIAS login"])
    finally:
        save_config({"ATHENA_MCP_TOKEN": MCP_TOKEN}, env)
    assert mcp_status(f"Bearer {MCP_TOKEN}") == 200


def test_module_crawl_sheets_and_delete(page: Page, indexed):
    """A module added in the page, "Sync now" until the job has finished in the
    page, its sheet open on the overview and the semester map, then the module deleted
    through its confirmation page. Crawls run without ILIAS credentials: they index what
    is in the module's folder (the fixture files written here). Scheduled crawls are
    switched off, so none starts between the crawl and the delete page (which warns
    while the worker crawls)."""
    env = indexed["env"]
    folder: Path = indexed["workdir"] / "data" / "bt"
    folder.mkdir(mode=0o777)
    folder.chmod(0o777)  # container user is uid 1000
    for name, text in [("Blatt01.pdf", "Aufgabe 1: Paging"), ("Skript.pdf", "Kapitel 1")]:
        (folder / name).write_bytes(make_pdf([text]))
        (folder / name).chmod(0o666)

    save_config({"ATHENA_CRAWL_INTERVAL_MINUTES": "0"}, env)
    try:
        wait_for_interval(env, "0")
        page.goto("/modules")
        page.get_by_role("link", name="Add").click()
        page.get_by_label("Short name").fill("bt")
        page.get_by_label("Name", exact=True).fill("Browsertest")
        page.get_by_label("ILIAS course link").fill(
            "https://ilias.invalid/goto.php?target=crs_34567"
        )
        page.get_by_role("button", name="Add").click()
        expect(message(page)).to_have_text("bt added")
        row = page.locator("main li", has_text="Browsertest")
        expect(row).to_contain_text("Waiting for sync")

        nav(page, "Overview").click()
        page.get_by_role("button", name="Sync now").click()
        expect(job_box(page)).to_be_visible()
        # the line polls /jobs/<id> (app.js), then the page reloads itself
        note = page.get_by_text("Nothing was downloaded: there is no ILIAS login.")
        expect(note).to_be_visible(timeout=JOB_TIMEOUT_MS)
        expect(page.locator("[data-poll]")).to_have_count(0)
        expect(page).to_have_url(f"{WEB_URL}/")
        expect(page.get_by_role("button", name="Sync now")).to_be_enabled()

        sheet = page.locator("ul.mods > li", has_text="Browsertest")
        expect(sheet).to_contain_text("Sheet 1")
        expect(sheet).to_contain_text("No date")  # no deadline from ILIAS
        expect(sheet).to_contain_text("0 of 1 finished")

        # a click on a sheet shows it without loading the page; the address follows
        nav(page, "Semester").click()
        page.evaluate("window.notReloaded = true")
        page.get_by_role("link", name="BT Sheet 1, No date, Open").click()
        expect(page.locator("#pick")).to_contain_text("BT Sheet 1")
        expect(page).to_have_url(re.compile(r"/semester\?sheet=\d+$"))
        assert page.evaluate("window.notReloaded") is True

        nav(page, "Modules").click()
        row = page.locator("main li", has_text="Browsertest")
        row.get_by_role("link", name="Delete Browsertest").click()
        expect(page.get_by_role("heading", name="Delete Browsertest?")).to_be_visible()
        expect(page.get_by_text("Removes 2 files, 1 sheet and")).to_be_visible()
        page.get_by_role("button", name="Delete").click()
        expect(message(page)).to_have_text("bt deleted")
        expect(page.locator("main li", has_text="Browsertest")).to_have_count(0)
        assert not folder.exists()
    finally:
        # the test failed before the delete: remove the module (a no-op if it is gone)
        athena_cli("modules", "remove", "bt", "--yes", env=env)
        shutil.rmtree(folder, ignore_errors=True)
        save_config({"ATHENA_CRAWL_INTERVAL_MINUTES": "1"}, env)
        wait_for_interval(env, "1")


def test_ilias_login_and_login_test(page: Page, indexed):
    """Crawling switched off in the settings page (and taken up by the worker) before the
    credentials are saved: a scheduled crawl would go to KIT's real ILIAS. Then the login
    for the fake ILIAS, and "Test login" until the result shows in the page."""
    env = indexed["env"]
    try:
        page.goto("/settings")
        page.get_by_label("Sync", exact=True).select_option("Off")  # saved on change
        expect(message(page)).to_have_text("Saved")
        # leaving the page at once still saves
        page.get_by_label("Sync", exact=True).select_option("Every 6 hours")
        nav(page, "Overview").click()
        expect(page).to_have_url(f"{WEB_URL}/")
        page.goto("/settings")
        expect(page.get_by_label("Sync", exact=True)).to_have_value("360")
        page.get_by_label("Sync", exact=True).select_option("Off")
        expect(message(page)).to_have_text("Saved")
        wait_for_interval(env, "0")

        page.goto("/")
        page.get_by_role("region", name="Setup").get_by_role("link", name="ILIAS login").click()
        expect(page.get_by_role("heading", name="ILIAS", level=1)).to_be_visible()
        expect(page.get_by_role("button", name="Test login")).to_be_disabled()
        page.get_by_label("KIT username").fill(ILIAS_USER)
        page.get_by_label("Password").fill(ILIAS_PASSWORD)
        # as copied from the portal: lower case, in blocks
        blocks = [ILIAS_TOTP_SECRET[i : i + 4] for i in range(0, len(ILIAS_TOTP_SECRET), 4)]
        page.get_by_label("TOTP secret").fill(" ".join(blocks).lower())
        page.get_by_role("button", name="Save").click()
        expect(page.locator("#password")).to_have_attribute("placeholder", "Saved")
        expect(page.locator("#totp")).to_have_attribute("placeholder", "Saved")
        for secret in (ILIAS_PASSWORD, ILIAS_TOTP_SECRET):
            assert secret not in page.content()

        page.get_by_role("button", name="Test login").click()
        expect(job_box(page)).to_contain_text("Login works", timeout=JOB_TIMEOUT_MS)
        expect(job_box(page)).not_to_have_attribute("data-poll", re.compile(".*"))

        nav(page, "Overview").click()  # all three steps done: none is listed
        expect(page.get_by_role("heading", name="open sheets")).to_be_visible()
        expect(page.get_by_role("region", name="Setup")).to_have_count(0)
    finally:
        save_config({**dict.fromkeys(LOGIN_KEYS), "ATHENA_CRAWL_INTERVAL_MINUTES": "1"}, env)
        wait_for_interval(env, "1")


def test_phone_viewport(browser: Browser, indexed):
    """Every page on a phone-sized screen: navigation reachable, nothing wider than the
    screen, no console errors."""
    context = browser.new_context(
        base_url=WEB_URL,
        locale="de-DE",
        viewport={"width": 360, "height": 740},
        device_scale_factor=3,
        is_mobile=True,
        has_touch=True,
    )
    try:
        page = context.new_page()
        errors = watched(page)
        page.goto("/settings")
        for path in NAV_PAGES:
            page.locator(f"nav a[href='{path}']").tap()
            expect(page).to_have_url(f"{WEB_URL}{path}")
            expect(page.locator("nav a[aria-current=page]")).to_have_attribute("href", path)
        for path in PAGES:
            page.goto(path)
            overflow = page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert overflow <= 0, f"{path} is {overflow}px wider than the screen"
        assert errors == [], errors
    finally:
        context.close()
