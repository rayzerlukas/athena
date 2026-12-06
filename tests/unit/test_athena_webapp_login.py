"""Web app pages for the ILIAS login and the connector token, the setup checklist and
the first start without a token (#89)."""

import datetime as dt
import re

import pytest
from conftest import SECRET, TOKEN, TZ, USERNAME
from sqlalchemy import select, update
from starlette.testclient import TestClient
from test_athena_web import ACCEPT, INITIALIZE, serving
from test_athena_webapp import ORIGIN, post, token, web_events

from athena import env_file, jobs, live_config
from athena.db.models import Job, JobState
from athena.modules import add_module
from athena.web import create_web_app
from athena.webapp.connector import PLACEHOLDER_URL
from athena.webapp.csrf import FIELD
from athena.webapp.ilias import normalize_totp

TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
"""A valid base32 secret (as in the fake ILIAS)."""


def remove(env, *keys: str) -> None:
    env_file.update(dict.fromkeys(keys), env, allowed=live_config.LIVE_KEYS)


def new_token_on(page: str) -> str:
    match = re.search(r'<code id="new-token" class="token"[^>]*>([A-Za-z0-9_-]+)</code>', page)
    assert match, page
    return match.group(1)


# --- ILIAS login ---------------------------------------------------------------------


async def test_ilias_page_shows_state_not_secrets(sessions, client, env):
    html = client().get("/ilias").text
    assert 'aria-current="page">ILIAS-Login' in html
    assert f'name="username" value="{USERNAME}"' in html
    assert re.search(r'Passwort <span class="state ok">gesetzt</span>', html)
    assert re.search(r'TOTP-Secret <span class="state muted">nicht gesetzt</span>', html)
    assert 'name="password" type="password"' in html and 'name="totp" type="password"' in html
    assert "clear_totp" not in html  # nothing to remove
    assert SECRET not in html
    assert "neuen TOTP-Token" in html and "unabhängig von dem auf deinem Handy" in html
    assert re.search(r'<button type="submit">Login testen</button>', html)
    # the card is named for what it checks; only its button says "Login testen"
    assert '<h2 id="h-test">Verbindung prüfen</h2>' in html and ">Login testen</h2>" not in html


async def test_ilias_save_and_keep_empty_fields(sessions, client, env):
    http = client()
    totp = "jbsw y3dp ehpk 3pxp jbsw y3dp ehpk 3pxp"
    form = {"username": "unew", "password": "neues $pass #'1", "totp": totp}
    response = post(http, "/ilias", form, page="/ilias")
    assert response.status_code == 303
    assert response.headers["location"] == "/ilias?done=login_saved"
    saved = env_file.read(env)
    assert saved["ATHENA_ILIAS_USERNAME"] == "unew"
    assert saved["ATHENA_ILIAS_PASSWORD"] == "neues $pass #'1"
    assert saved["ATHENA_ILIAS_TOTP_SECRET"] == TOTP_SECRET  # normalised
    (event,) = await web_events(sessions)
    assert event.action == "config_changed"
    assert event.data == {
        "keys": ["ATHENA_ILIAS_PASSWORD", "ATHENA_ILIAS_TOTP_SECRET", "ATHENA_ILIAS_USERNAME"],
        "values": {},
    }

    html = http.get("/ilias?done=login_saved").text
    assert "ILIAS-Login gespeichert" in html
    assert re.search(r'TOTP-Secret <span class="state ok">gesetzt</span>', html)
    assert "neues $pass" not in html and TOTP_SECRET not in html
    assert "clear_totp" in html

    # empty fields keep the current values; a password of spaces only counts as empty
    blank = {"username": "", "password": "   ", "totp": ""}
    unchanged = post(http, "/ilias", blank, page="/ilias")
    assert unchanged.headers["location"] == "/ilias?done=settings_unchanged"
    assert env_file.read(env) == saved
    assert len(await web_events(sessions)) == 1

    # removing the TOTP secret needs the checkbox
    cleared = post(http, "/ilias", {"username": "unew", "clear_totp": "on"}, page="/ilias")
    assert cleared.status_code == 303
    assert "ATHENA_ILIAS_TOTP_SECRET" not in env_file.read(env)
    assert env_file.read(env)["ATHENA_ILIAS_PASSWORD"] == "neues $pass #'1"
    again = post(http, "/ilias", {"clear_totp": "on"}, page="/ilias")  # nothing to remove
    assert again.headers["location"] == "/ilias?done=settings_unchanged"


@pytest.mark.parametrize(
    ("form", "field", "text"),
    [
        ({"totp": "123456"}, "totp", "Einmal-Code, nicht das Secret"),
        ({"totp": TOTP_SECRET[:-1] + "1"}, "totp", "Buchstaben A bis Z und die Ziffern 2 bis 7"),
        ({"totp": "Ä" + TOTP_SECRET[1:]}, "totp", "Kein gültiges TOTP-Secret"),
        ({"totp": TOTP_SECRET[:22]}, "totp", "Zu kurz"),
        ({"totp": TOTP_SECRET + "JBS"}, "totp", "die Länge passt nicht"),
        ({"totp": TOTP_SECRET, "clear_totp": "on"}, "totp", "Entweder ein neues Secret"),
        ({"username": "u abc"}, "username", "Leerzeichen"),
        ({"password": "a${HOME}b"}, "password", "kann athena nicht speichern"),
        ({"username": "u${HOME}"}, "username", "Einen Benutzernamen mit „${“"),
    ],
)
async def test_ilias_validation(sessions, client, env, form, field, text):
    before = env_file.read(env)
    response = post(client(), "/ilias", form, page="/ilias")
    assert response.status_code == 400
    assert f'id="{field}-error" class="error">' in response.text and text in response.text
    assert 'aria-invalid="true"' in response.text
    for secret in (form.get("totp"), form.get("password")):
        if secret:
            assert secret not in response.text  # not even the invalid input comes back
    assert env_file.read(env) == before
    assert await web_events(sessions) == []


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (TOTP_SECRET, TOTP_SECRET),
        ("jbsw y3dp ehpk 3pxp jbsw y3dp ehpk 3pxp", TOTP_SECRET),
        ("JBSW-Y3DP-EHPK-3PXP-JBSW-Y3DP-EHPK-3PXP", TOTP_SECRET),
        ("  jbswy3dpehpk3pxpjbswy3dpehpk3pxp\t", TOTP_SECRET),
        ("JBSWY3DPEHPK3PXPJBSWY3DPEH======", "JBSWY3DPEHPK3PXPJBSWY3DPEH"),
        ("JBSWY3DPEHPK3PXPJBSWY3D", "JBSWY3DPEHPK3PXPJBSWY3D"),  # 23: 112 bits
    ],
)
def test_normalize_totp(value, expected):
    assert normalize_totp(value) == expected


async def test_ilias_keys_fixed_in_compose(sessions, client, env, monkeypatch):
    monkeypatch.setenv("ATHENA_ILIAS_PASSWORD", "compose-passwort")
    http = client()
    html = http.get("/ilias").text
    assert "In Compose festgelegt" in html and "ILIAS-Passwort <code" in html
    assert "compose-passwort" not in html
    assert re.search(r'name="password"[^>]* disabled>', html)
    assert not re.search(r'name="username"[^>]* disabled>', html)
    response = post(http, "/ilias", {"password": "neu", "username": "uother"}, page="/ilias")
    assert response.status_code == 303  # the fixed key is left alone
    assert env_file.read(env)["ATHENA_ILIAS_PASSWORD"] == SECRET
    assert env_file.read(env)["ATHENA_ILIAS_USERNAME"] == "uother"

    monkeypatch.setenv("ATHENA_ILIAS_USERNAME", "ucompose")
    monkeypatch.setenv("ATHENA_ILIAS_TOTP_SECRET", TOTP_SECRET)
    html = http.get("/ilias").text
    assert re.search(r'<button type="submit" disabled>Speichern</button>', html)
    assert "clear_totp" not in html and TOTP_SECRET not in html


async def test_ilias_save_errors(sessions, client, env, monkeypatch):
    monkeypatch.delenv("ATHENA_ENV_FILE")
    http = client()
    html = http.get("/ilias").text
    assert "keine Einstellungsdatei eingerichtet" in html
    response = post(http, "/ilias", {"password": "x"}, page="/ilias")
    assert response.status_code == 400 and "Konnte nicht speichern" in response.text
    monkeypatch.setenv("ATHENA_ENV_FILE", str(env))

    def refuse(*_args, **_kwargs):
        raise live_config.ConfigError("ATHENA_ILIAS_USERNAME: invalid value")

    monkeypatch.setattr(live_config, "save", refuse)
    response = post(http, "/ilias", {"username": "uxyz"}, page="/ilias")
    assert response.status_code == 400
    assert "Konnte nicht speichern: ATHENA_ILIAS_USERNAME: invalid value" in response.text

    def broken():
        raise ValueError(SECRET)

    http = client(load_settings=broken)
    page = http.get("/ilias")
    assert page.status_code == 200 and "lassen sich nicht lesen" in page.text
    response = post(http, "/ilias", {"username": "uxyz"}, page="/")
    assert response.status_code == 400 and SECRET not in response.text


async def test_login_test_job(sessions, client, env):
    http = client()
    response = post(http, "/ilias/test", page="/ilias")
    assert response.status_code == 303
    assert response.headers["location"] == "/ilias?done=login_test_requested"
    async with sessions() as session:
        (job,) = await jobs.latest_jobs(session)
    assert job.kind == "test_login" and job.state == JobState.QUEUED

    html = http.get("/ilias?done=login_test_requested").text
    assert "Login-Test angefordert." in html
    assert f'data-poll="/jobs/{job.id}"' in html
    assert '<button type="submit" disabled>Login testen</button>' in html
    assert '<noscript><meta http-equiv="refresh" content="4; url=/ilias">' in html
    assert 'id="job"' not in http.get("/").text  # the dashboard shows crawl jobs only

    async def set_job(**values) -> str:
        if values:
            async with sessions() as session:
                await session.execute(update(Job).where(Job.id == job.id).values(**values))
                await session.commit()
        fragment = http.get(f"/jobs/{job.id}")
        assert fragment.status_code == 200
        return fragment.text

    assert "Login-Test angefordert</strong>: wartet auf den Worker" in await set_job()
    stuck = await set_job(requested_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=11))
    assert "Er startet den Login-Test, sobald er wieder läuft" in stuck
    assert "data-poll" not in stuck
    running = await set_job(state=JobState.RUNNING, progress="login")
    assert "Login-Test läuft</strong>: Anmeldung bei ILIAS" in running and "data-poll" in running
    done = await set_job(
        state=JobState.DONE,
        progress=None,
        finished_at=dt.datetime.now(dt.UTC),
        result={"ok": True, "message": "Anmeldung bei ILIAS erfolgreich."},
    )
    assert "Login erfolgreich" in done and "Anmeldung bei ILIAS erfolgreich." in done
    assert "data-poll" not in done
    failed = await set_job(
        state=JobState.FAILED, error="ILIAS hat die Anmeldung abgelehnt: Benutzername …"
    )
    assert "Login fehlgeschlagen" in failed and "Anmeldung abgelehnt" in failed
    assert "Login fehlgeschlagen" in http.get("/ilias").text


async def test_login_test_needs_credentials_and_a_queue(sessions, client, env, monkeypatch):
    remove(env, "ATHENA_ILIAS_PASSWORD")
    http = client()
    html = http.get("/ilias").text
    disabled = '<button type="submit" aria-describedby="login-test-hint" disabled>'
    assert f"{disabled}Login testen</button>" in html
    assert '<p id="login-test-hint" class="muted">Erst Benutzername und Passwort' in html

    async def refuse(*_args, **_kwargs):
        raise jobs.JobError("could not queue")

    monkeypatch.setattr(jobs, "request_job", refuse)
    response = post(http, "/ilias/test", page="/ilias")
    assert response.status_code == 503 and "Login-Test ließ sich gerade nicht" in response.text


# --- connector token ------------------------------------------------------------------


async def test_generate_the_first_token_shown_once(sessions, client, env):
    remove(env, "ATHENA_MCP_TOKEN")
    http = client()
    html = http.get("/connector").text
    assert "Noch kein Token gesetzt" in html and ">Token erzeugen</button>" in html
    assert PLACEHOLDER_URL.replace("<", "&lt;").replace(">", "&gt;") in html
    assert "Settings → Connectors → Add custom connector" in html
    assert "Authorization: Bearer &lt;Token&gt;" in html

    response = post(http, "/connector/token", page="/connector")
    assert response.status_code == 200  # shown in this answer, no redirect
    created = new_token_on(response.text)
    assert len(created) >= live_config.MIN_TOKEN_LENGTH
    assert "nur dieses eine Mal" in response.text
    # the token card says what every later page says: set, ending in …
    assert f"(endet auf <code>…{created[-4:]}</code>)" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert env_file.read(env)["ATHENA_MCP_TOKEN"] == created
    assert live_config.current_token() == created  # the web process uses it at once
    (event,) = await web_events(sessions)
    assert event.data == {"keys": ["ATHENA_MCP_TOKEN"], "values": {}}

    # afterwards only "gesetzt" and the last four characters, on every page
    for path in ("/connector", "/connector/rotate", "/", "/ilias", "/settings"):
        page = http.get(path).text
        assert created not in page, path
    page = http.get("/connector").text
    assert "Der Token ist <span" in page and f"…{created[-4:]}" in page
    assert 'id="new-token"' not in page


async def test_rotation_needs_confirmation(sessions, client, env):
    http = client()
    page = http.get("/connector").text
    assert 'href="/connector/rotate"' in page and ">Token erzeugen</button>" not in page
    assert TOKEN not in page and f"…{TOKEN[-4:]}" in page

    for data in ({}, {"confirm": ""}, {"confirm": "ja"}):
        refused = post(http, "/connector/token", data, page="/connector/rotate")
        assert refused.status_code == 400 and "Nicht bestätigt" in refused.text
        assert TOKEN not in refused.text and 'id="new-token"' not in refused.text
    assert env_file.read(env)["ATHENA_MCP_TOKEN"] == TOKEN

    confirm = http.get("/connector/rotate")
    assert confirm.status_code == 200 and "sofort ungültig" in confirm.text
    assert TOKEN not in confirm.text
    form = {FIELD: token(http, "/connector/rotate"), "confirm": confirm_value(http)}
    rotated = http.post("/connector/token", data=form, headers={"Origin": ORIGIN})
    assert rotated.status_code == 200
    created = new_token_on(rotated.text)
    assert created != TOKEN and TOKEN not in rotated.text
    assert env_file.read(env)["ATHENA_MCP_TOKEN"] == created
    assert live_config.current_token() == created

    # reloading the page with the new token re-sends the same form: refused, no new
    # rotation, the token shown stays valid
    again = http.post("/connector/token", data=form, headers={"Origin": ORIGIN})
    assert again.status_code == 400 and "Nicht bestätigt" in again.text
    assert 'id="new-token"' not in again.text and created not in again.text
    assert env_file.read(env)["ATHENA_MCP_TOKEN"] == created
    assert live_config.current_token() == created
    # the confirmation of an old token never fits the current one
    assert confirm_value(http) != form["confirm"]


def confirm_value(http: TestClient) -> str:
    page = http.get("/connector/rotate").text
    match = re.search(r'name="confirm" value="([0-9a-f]{64})"', page)
    assert match, page
    return match.group(1)


async def test_short_or_blank_token_counts_as_none(sessions, client, env, monkeypatch):
    """A token set by hand that is blank or shorter than MIN_TOKEN_LENGTH: `/mcp` refuses
    it (BearerAuth), so the page and the checklist treat it as missing."""
    async with sessions() as session:
        await add_module(session, "os", [1])
    http = client()
    short = "kurz-" + "x" * (live_config.MIN_TOKEN_LENGTH - 6)
    for value, hint in (("   ", "Noch kein Token gesetzt"), (short, "Token zu kurz")):
        env_file.update({"ATHENA_MCP_TOKEN": value}, env, allowed={"ATHENA_MCP_TOKEN"})
        page = http.get("/connector").text
        assert hint in page and ">Token erzeugen</button>" in page, value
        assert short not in page and "endet auf" not in page
        assert http.get("/connector/rotate").headers["location"] == "/connector"
        assert ("/connector", "todo") in checklist(http), value
    # replaced without a confirmation: there is nothing usable to lose
    response = post(http, "/connector/token", page="/connector")
    assert response.status_code == 200 and new_token_on(response.text)
    assert checklist(http) == []

    monkeypatch.setenv("ATHENA_MCP_TOKEN", short)
    page = http.get("/connector").text
    assert "Token zu kurz." in page and "environment:" in page and short not in page


def checklist(http: TestClient) -> list[tuple[str, str]]:
    html = http.get("/").text
    if "Einrichtung" not in html:
        return []
    found = re.findall(r'<li class="(done|todo)">.*?<a href="([^"]+)">', html, re.S)
    return [(href, state) for state, href in found]


async def test_connector_page_states(sessions, client, env, monkeypatch):
    http = client()
    # a Tailscale name gives the public URL (Funnel serves /mcp on 443)
    page = http.get("/connector", headers={"Host": "umbrel.tail1234.ts.net:8443"}).text
    assert "https://umbrel.tail1234.ts.net/mcp" in page and "Abgeleitet aus der Adresse" in page
    proxied = http.get("/connector", headers={"X-Forwarded-Host": "Box.Tail-9.TS.NET"}).text
    assert "https://box.tail-9.ts.net/mcp" in proxied
    for host in ("umbrel.local:8471", "evil.ts.net.example", "ts.net", "a..ts.net"):
        assert "https://&lt;dein-gerät&gt;" in http.get("/connector", headers={"Host": host}).text

    monkeypatch.setenv("ATHENA_MCP_TOKEN", "compose-token-0123456789abcdefghijkl")
    page = http.get("/connector").text
    assert "steht im <code>environment:</code>" in page and "compose-token" not in page
    assert 'href="/connector/rotate"' not in page
    refused = post(http, "/connector/token", {"confirm": "rotate"})
    assert refused.status_code == 400 and "Nicht bestätigt" in refused.text
    confirmed = post(
        http, "/connector/token", {"confirm": confirm_value(http)}, page="/connector/rotate"
    )
    assert confirmed.status_code == 400 and "set in the Compose environment" in confirmed.text
    monkeypatch.delenv("ATHENA_MCP_TOKEN")

    remove(env, "ATHENA_MCP_TOKEN")
    assert http.get("/connector/rotate").headers["location"] == "/connector"  # nothing to rotate
    monkeypatch.delenv("ATHENA_ENV_FILE")
    page = http.get("/connector").text
    assert "kein Token speichern" in page and '<button type="submit" disabled>' in page
    failed = post(http, "/connector/token", page="/connector")
    assert failed.status_code == 400 and "Konnte nicht speichern" in failed.text
    assert 'id="new-token"' not in failed.text

    def broken():
        raise ValueError(SECRET)

    http = client(load_settings=broken)
    assert "lassen sich nicht lesen" in http.get("/connector").text
    response = post(http, "/connector/token", page="/")
    assert response.status_code == 400 and SECRET not in response.text


# --- setup checklist ---------------------------------------------------------------------


async def test_setup_checklist(sessions, client, env):
    remove(env, "ATHENA_ILIAS_USERNAME", "ATHENA_ILIAS_PASSWORD", "ATHENA_MCP_TOKEN")
    http = client()

    def steps() -> list[tuple[str, str]]:
        html = http.get("/").text
        if "Einrichtung" not in html:
            return []
        found = re.findall(r'<li class="(done|todo)">.*?<a href="([^"]+)">', html, re.S)
        return [(href, state) for state, href in found]

    assert steps() == [("/ilias", "todo"), ("/modules", "todo"), ("/connector", "todo")]
    assert "Alles in Ordnung" not in http.get("/").text
    assert post(http, "/ilias", {"username": "u1", "password": "pw"}, page="/ilias").status_code
    assert steps() == [("/ilias", "done"), ("/modules", "todo"), ("/connector", "todo")]
    async with sessions() as session:
        await add_module(session, "os", [1])
    assert steps()[1] == ("/modules", "done")
    assert post(http, "/connector/token", page="/connector").status_code == 200
    assert steps() == []  # all done: no checklist


async def test_no_checklist_when_settings_are_unreadable(sessions, client):
    def broken():
        raise ValueError(SECRET)

    html = client(load_settings=broken).get("/").text
    assert "Einrichtung" not in html and SECRET not in html


async def test_no_secret_on_the_new_pages(sessions, client, env):
    env_file.update({"ATHENA_ILIAS_TOTP_SECRET": TOTP_SECRET}, env, allowed=live_config.LIVE_KEYS)
    http = client()
    for path in ("/", "/ilias", "/connector", "/connector/rotate", "/settings"):
        page = http.get(path).text
        for secret in (SECRET, TOTP_SECRET, TOKEN):
            assert secret not in page, (path, secret)


# --- first start: /mcp without a token, then one from the web app ------------------


async def test_first_start_mcp_closed_until_the_web_app_sets_a_token(sessions, tmp_path, env):
    """`athena web` as the process runs it (token read live from the env file): without
    a token every `/mcp` request is refused; a token generated in the web app opens it,
    without a restart, and only with that token."""
    remove(env, "ATHENA_MCP_TOKEN")
    assert live_config.current_token() is None
    app = create_web_app(sessions, tmp_path, token=live_config.current_token, tz=TZ)
    async with serving(app) as http:
        for value in (None, "", "Bearer ", "Bearer"):
            auth = {} if value is None else {"Authorization": value}
            response = await http.post("/mcp", json=INITIALIZE, headers={**ACCEPT, **auth})
            assert response.status_code == 401, auth

        page = await http.get("/connector")
        match = re.search(rf'name="{FIELD}" value="([0-9a-f]+)"', page.text)
        assert match
        origin = {"Origin": "http://test"}
        created_page = await http.post(
            "/connector/token", data={FIELD: match.group(1)}, headers=origin
        )
        assert created_page.status_code == 200
        created = new_token_on(created_page.text)

        bearer = {**ACCEPT, "Authorization": f"Bearer {created}"}
        ok = await http.post("/mcp", json=INITIALIZE, headers=bearer)
        assert ok.status_code == 200 and ok.json()["result"]["serverInfo"]["name"] == "athena"
        assert (await http.post("/mcp", json=INITIALIZE, headers=ACCEPT)).status_code == 401
        wrong = {**ACCEPT, "Authorization": f"Bearer {TOKEN}"}
        assert (await http.post("/mcp", json=INITIALIZE, headers=wrong)).status_code == 401


async def test_csrf_on_the_new_forms(client, env):
    http: TestClient = client()
    good = token(http)
    for path in ("/ilias", "/ilias/test", "/connector/token"):
        assert http.post(path, data={FIELD: good}).status_code == 403, path  # no Origin
        cross = http.post(path, data={FIELD: good}, headers={"Origin": "http://evil.example"})
        assert cross.status_code == 403, path
        wrong = http.post(path, data={FIELD: "0" * 64}, headers={"Origin": ORIGIN})
        assert wrong.status_code == 403, path
    assert env_file.read(env)["ATHENA_MCP_TOKEN"] == TOKEN


async def test_csrf_refusal_changes_nothing(sessions, client, env):
    http = client()
    http.post("/connector/token", data={"confirm": "rotate"}, headers={"Origin": ORIGIN})
    http.post("/ilias", data={"password": "x"}, headers={"Origin": ORIGIN})
    assert env_file.read(env)["ATHENA_MCP_TOKEN"] == TOKEN
    assert env_file.read(env)["ATHENA_ILIAS_PASSWORD"] == SECRET
    async with sessions() as session:
        assert (await session.scalars(select(Job))).all() == []
