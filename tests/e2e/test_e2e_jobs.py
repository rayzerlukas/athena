"""End-to-end: jobs of the web app run by the worker, live config from the env file (#87).

Like the web app will, the tests write the env file and queue jobs with the web process's
helpers (`live_config.save`, `jobs.request_job`) inside the web container; ILIAS is the
fake in docker-compose.e2e.yml.
"""

import stat
import time

import httpx
from conftest import (
    ILIAS_PASSWORD,
    ILIAS_TOTP_SECRET,
    ILIAS_USER,
    MCP_TOKEN,
    WEB_URL,
    request_job,
    save_config,
    sql,
    wait_for_job,
)

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "e2e", "version": "0"},
    },
}
ROTATED = "rotated-e2e-token-0123456789abcdefghij"
LOGIN_KEYS = ("ATHENA_ILIAS_USERNAME", "ATHENA_ILIAS_PASSWORD", "ATHENA_ILIAS_TOTP_SECRET")


def test_crawl_job_inserted_into_the_database(indexed):
    """A `crawl` job written straight into the table is picked up by the running worker
    and recorded like any crawl."""
    env = indexed["env"]
    job_id = int(sql("INSERT INTO jobs (kind, state) VALUES ('crawl', 'queued') RETURNING id", env))
    job = wait_for_job(job_id, env)
    assert job["state"] == "done", job
    assert job["result"]["status"] == "ok" and job["result"]["download_ok"] is None, job
    assert job["result"]["note"] == "no_credentials", job  # nothing came from ILIAS
    assert job["error"] is None and job["started_at"] and job["finished_at"]
    events = f"SELECT count(*) FROM events WHERE action = 'crawl' AND data->>'job_id' = '{job_id}'"
    assert sql(events, env) == "1"


def test_test_login_against_fake_ilias(indexed):
    """Credentials saved live reach the worker without a restart; the login test reports
    success and rejection in plain words; no secret ends up in the event log."""
    env = indexed["env"]
    requested = "SELECT count(*) FROM events WHERE action = 'job_requested' AND data->>'kind' = "
    tests_before = int(sql(requested + "'test_login'", env))
    login = {
        "ATHENA_ILIAS_USERNAME": ILIAS_USER,
        "ATHENA_ILIAS_PASSWORD": ILIAS_PASSWORD,
        "ATHENA_ILIAS_TOTP_SECRET": ILIAS_TOTP_SECRET,
        # no scheduled crawls while credentials are set: they would go to the real ILIAS
        "ATHENA_CRAWL_INTERVAL_MINUTES": "0",
    }
    try:
        save_config(login, env)
        config = indexed["workdir"] / "config" / "athena.env"
        assert stat.S_IMODE(config.stat().st_mode) == 0o600

        job = wait_for_job(request_job("test_login", env), env)
        assert job["state"] == "done", job
        assert job["result"] == {"ok": True, "message": "Anmeldung bei ILIAS erfolgreich."}

        save_config({"ATHENA_ILIAS_PASSWORD": "wrong-e2e-password"}, env)
        job = wait_for_job(request_job("test_login", env), env)
        assert job["state"] == "failed", job
        assert job["error"].startswith("ILIAS hat die Anmeldung abgelehnt"), job
    finally:
        save_config({**dict.fromkeys(LOGIN_KEYS), "ATHENA_CRAWL_INTERVAL_MINUTES": "1"}, env)
        # the worker picks it up within its poll interval and publishes it in its heartbeat
        # (crawl health in the connector reads it from there)
        beat = "SELECT data->>'crawl_interval_minutes' FROM heartbeats WHERE component = 'worker'"
        deadline = time.monotonic() + 30
        while sql(beat, env) != "1":
            assert time.monotonic() < deadline, "worker did not take up the interval again"
            time.sleep(0.5)

    events = sql("SELECT string_agg(data::text, ' ') FROM events WHERE source = 'web'", env)
    assert "ATHENA_ILIAS_PASSWORD" in events  # the key is logged, never the value
    for secret in (ILIAS_PASSWORD, "wrong-e2e-password", ILIAS_TOTP_SECRET):
        assert secret not in events
    assert int(sql(requested + "'test_login'", env)) == tests_before + 2


def mcp_status(token: str) -> int:
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}"}
    return httpx.post(f"{WEB_URL}/mcp", json=INITIALIZE, headers=headers).status_code


def test_rotated_token_applies_without_restart(stack):
    env = stack["env"]
    try:
        save_config({"ATHENA_MCP_TOKEN": ROTATED}, env)
        deadline = time.monotonic() + 30
        while mcp_status(ROTATED) != 200:
            assert time.monotonic() < deadline, "rotated token not accepted"
            time.sleep(0.5)
        assert mcp_status(MCP_TOKEN) == 401
    finally:
        save_config({"ATHENA_MCP_TOKEN": MCP_TOKEN}, env)
    assert mcp_status(MCP_TOKEN) == 200
