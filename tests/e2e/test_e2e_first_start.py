"""End-to-end: the first start without SSH (#89).

The stack starts without a connector token (empty `ATHENA_MCP_TOKEN` in the env file
of the containers, none in `athena.env`); `conftest.first_start` probes `/mcp` and
generates the first token through the web app right after `up`. Then, through the web
app's forms only: rotating the token, saving the ILIAS login for the fake ILIAS and
"Login testen".
"""

import re
import time

import httpx
from conftest import (
    ILIAS_PASSWORD,
    ILIAS_TOTP_SECRET,
    ILIAS_USER,
    MCP_TOKEN,
    WEB_URL,
    csrf_token,
    mcp_status,
    new_token_on,
    save_config,
    sql,
    wait_for_job,
)

LOGIN_KEYS = ("ATHENA_ILIAS_USERNAME", "ATHENA_ILIAS_PASSWORD", "ATHENA_ILIAS_TOTP_SECRET")


def test_web_starts_without_a_token_and_mcp_stays_closed(stack):
    observed = stack["first_start"]
    assert set(observed["before"].values()) == {401}, observed["before"]
    # the dashboard guides through the setup; the connector is not done yet
    assert "Einrichtung" in observed["dashboard"]
    assert '<li class="todo">' in observed["dashboard"]
    assert 'href="/connector"' in observed["dashboard"]

    assert observed["status"] == 200  # shown in the answer to the POST
    assert observed["token"] and len(observed["token"]) >= 32
    assert observed["with_token"] == 200  # applies at once, without a restart
    assert set(observed["after"].values()) == {401}, observed["after"]  # still only with it
    logs = sql("SELECT count(*) FROM events WHERE action = 'config_changed'", stack["env"])
    assert int(logs) >= 1
    secrets = sql("SELECT string_agg(data::text, ' ') FROM events", stack["env"])
    assert observed["token"] not in secrets


def test_rotate_the_token_in_the_web_app(stack):
    env = stack["env"]
    assert mcp_status(f"Bearer {MCP_TOKEN}") == 200
    try:
        with httpx.Client(base_url=WEB_URL) as http:
            page = http.get("/connector").text
            assert "Token erzeugen</button>" not in page and MCP_TOKEN not in page
            unconfirmed = http.post(
                "/connector/token",
                data={"csrf_token": csrf_token(http, "/connector/rotate")},
                headers={"Origin": WEB_URL},
            )
            assert unconfirmed.status_code == 400 and new_token_on(unconfirmed.text) is None
            assert mcp_status(f"Bearer {MCP_TOKEN}") == 200

            confirm_page = http.get("/connector/rotate").text
            match = re.search(r'name="confirm" value="([0-9a-f]{64})"', confirm_page)
            assert match, confirm_page
            form = {"csrf_token": csrf_token(http, "/connector/rotate"), "confirm": match[1]}
            rotated = http.post("/connector/token", data=form, headers={"Origin": WEB_URL})
            assert rotated.status_code == 200
            token = new_token_on(rotated.text)
            assert token and token != MCP_TOKEN
            assert token not in http.get("/connector").text  # shown once
            # a reload of that page re-sends the form: refused, the token stays valid
            again = http.post("/connector/token", data=form, headers={"Origin": WEB_URL})
            assert again.status_code == 400 and new_token_on(again.text) is None
        assert mcp_status(f"Bearer {token}") == 200
        assert mcp_status(f"Bearer {MCP_TOKEN}") == 401
        assert mcp_status(None) == 401
    finally:
        save_config({"ATHENA_MCP_TOKEN": MCP_TOKEN}, env)
    assert mcp_status(f"Bearer {MCP_TOKEN}") == 200


def worker_interval(env: dict) -> str:
    return sql(
        "SELECT data->>'crawl_interval_minutes' FROM heartbeats WHERE component = 'worker'", env
    )


def wait_for_interval(env: dict, value: str) -> None:
    deadline = time.monotonic() + 30
    while worker_interval(env) != value:
        assert time.monotonic() < deadline, f"worker did not take up the interval {value}"
        time.sleep(0.5)


def test_ilias_login_and_login_test_in_the_web_app(indexed):
    """Saved through the forms, read live by the worker; "Login testen" logs in to the
    fake ILIAS. Crawling is switched off first and the worker has taken that up before
    the credentials are saved: a scheduled crawl would go to KIT's real ILIAS."""
    env = indexed["env"]
    try:
        with httpx.Client(base_url=WEB_URL) as http:
            origin = {"Origin": WEB_URL}
            off = http.post(
                "/settings",
                data={"csrf_token": csrf_token(http, "/settings"), "interval": "0"},
                headers=origin,
            )
            assert off.status_code == 303, off.text
            wait_for_interval(env, "0")

            page = http.get("/ilias").text
            assert '<button type="submit" disabled>Login testen</button>' in page
            saved = http.post(
                "/ilias",
                data={
                    "csrf_token": csrf_token(http, "/ilias"),
                    "username": ILIAS_USER,
                    "password": ILIAS_PASSWORD,
                    # as copied from the portal: lower case, in blocks
                    "totp": " ".join(
                        ILIAS_TOTP_SECRET[i : i + 4].lower()
                        for i in range(0, len(ILIAS_TOTP_SECRET), 4)
                    ),
                },
                headers=origin,
            )
            assert saved.status_code == 303, saved.text
            page = http.get("/ilias").text
            for secret in (ILIAS_PASSWORD, ILIAS_TOTP_SECRET):
                assert secret not in page

            before = int(sql("SELECT coalesce(max(id), 0) FROM jobs", env))
            requested = http.post(
                "/ilias/test", data={"csrf_token": csrf_token(http, "/ilias")}, headers=origin
            )
            assert requested.status_code == 303
            job_id = int(
                sql(f"SELECT id FROM jobs WHERE kind = 'test_login' AND id > {before}", env)
            )
            job = wait_for_job(job_id, env)
            assert job["state"] == "done", job
            fragment = http.get(f"/jobs/{job_id}").text
            assert "Login erfolgreich" in fragment and "data-poll" not in fragment
            assert "Login erfolgreich" in http.get("/ilias").text
    finally:
        save_config({**dict.fromkeys(LOGIN_KEYS), "ATHENA_CRAWL_INTERVAL_MINUTES": "1"}, env)
        wait_for_interval(env, "1")
    events = sql("SELECT string_agg(data::text, ' ') FROM events WHERE source = 'web'", env)
    for secret in (ILIAS_PASSWORD, ILIAS_TOTP_SECRET):
        assert secret not in events
