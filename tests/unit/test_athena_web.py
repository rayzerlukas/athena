"""`athena web`: status page, connector and health check in one ASGI app."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo

import httpx
import pytest

from athena.config import Settings
from athena.connector.app import BearerAuth
from athena.extract import extract_pending
from athena.indexer import index_files
from athena.web import create_web_app, is_connector_path

TZ = ZoneInfo("Europe/Berlin")
TOKEN = "test-token-123"
ACCEPT = {"Accept": "application/json, text/event-stream"}
AUTH = {**ACCEPT, "Authorization": f"Bearer {TOKEN}"}


def rpc(method: str, params: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}


INITIALIZE = rpc(
    "initialize",
    {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
)


@asynccontextmanager
async def serving(app) -> AsyncIterator[httpx.AsyncClient]:
    """Run the app's lifespan (as uvicorn does) and talk to it over ASGI."""
    inbox: asyncio.Queue[dict] = asyncio.Queue()
    outbox: asyncio.Queue[dict] = asyncio.Queue()
    scope = {"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}
    task = asyncio.create_task(app(scope, inbox.get, outbox.put))
    await inbox.put({"type": "lifespan.startup"})
    assert (await outbox.get())["type"] == "lifespan.startup.complete"
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        await inbox.put({"type": "lifespan.shutdown"})
        assert (await outbox.get())["type"] == "lifespan.shutdown.complete"
        await task


def web_app(sessions, tmp_path, token: str | None = TOKEN):
    return create_web_app(sessions, tmp_path, token=token, tz=TZ)


async def test_token_guards_the_connector_only(sessions, tmp_path):
    async with serving(web_app(sessions, tmp_path)) as http:
        assert (await http.get("/health")).json() == {"status": "ok"}
        page = await http.get("/")
        assert page.status_code == 200 and "<h1>athena</h1>" in page.text
        assert (await http.get("/files/1")).status_code == 404  # page route, not 401

        for path in ("/mcp", "/mcp/", "/mcp/x", "/mcpx"):
            response = await http.post(path, json=INITIALIZE, headers=ACCEPT)
            assert response.status_code == 401, path
            assert response.headers["WWW-Authenticate"] == "Bearer"
        wrong = {**ACCEPT, "Authorization": "Bearer nope"}
        assert (await http.post("/mcp", json=INITIALIZE, headers=wrong)).status_code == 401
        # the token is no key to the status page and vice versa
        assert (await http.get("/", headers=AUTH)).status_code == 200


async def test_mcp_with_and_without_trailing_slash(sessions, tmp_path):
    """`/mcp/` is served like `/mcp`, not redirected (a redirect can lose the token)."""
    async with serving(web_app(sessions, tmp_path)) as http:
        for path in ("/mcp", "/mcp/"):
            ok = await http.post(path, json=INITIALIZE, headers=AUTH)
            assert ok.status_code == 200, (path, ok.text)
            assert ok.json()["result"]["serverInfo"]["name"] == "athena"
        assert (await http.post("/mcpx", json=INITIALIZE, headers=AUTH)).status_code == 404


async def test_tools_answer_through_the_web_app(sessions, tmp_path, pdf, add_modules):
    os_dir = tmp_path / "os"
    os_dir.mkdir()
    (os_dir / "VL01.pdf").write_bytes(pdf(["Seitentabellen und TLB"]))
    async with sessions() as session:
        await add_modules(session, {"os": "Betriebssysteme"})
        await index_files(session, tmp_path)
        await extract_pending(session, tmp_path)

    async with serving(web_app(sessions, tmp_path)) as http:
        tools = (await http.post("/mcp", json=rpc("tools/list"), headers=AUTH)).json()
        assert all(t["annotations"]["readOnlyHint"] for t in tools["result"]["tools"])
        call = rpc("tools/call", {"name": "search_documents", "arguments": {"query": "TLB"}})
        hits = (await http.post("/mcp", json=call, headers=AUTH)).json()
        assert hits["result"]["structuredContent"]["result"][0]["path"] == "os/VL01.pdf"
        page = await http.get("/", params={"q": "Seitentabelle"})
        assert "os/VL01.pdf" in page.text


def test_token_always_required(sessions, tmp_path):
    """Review of #86: Funnel proxies from localhost, so a local bind is no protection."""
    for token in (None, ""):
        with pytest.raises(ValueError, match="ATHENA_MCP_TOKEN is required"):
            web_app(sessions, tmp_path, token=token)
    with pytest.raises(ValueError):
        BearerAuth(web_app(sessions, tmp_path), "")


async def test_bearer_scheme_is_case_insensitive(sessions, tmp_path):
    """RFC 7235: the auth scheme is case-insensitive; the token itself is not."""
    async with serving(web_app(sessions, tmp_path)) as http:
        for scheme in ("bearer", "BEARER", "Bearer", "bEaReR"):
            headers = {**ACCEPT, "Authorization": f"{scheme} {TOKEN}"}
            response = await http.post("/mcp", json=INITIALIZE, headers=headers)
            assert response.status_code == 200, scheme
        for value in (TOKEN, f"Basic {TOKEN}", f"Bearer {TOKEN.upper()}", "Bearer", "Bearer "):
            headers = {**ACCEPT, "Authorization": value}
            response = await http.post("/mcp", json=INITIALIZE, headers=headers)
            assert response.status_code == 401, value


def test_connector_paths():
    """Exactly the paths an `app_proxy` whitelist `/mcp*` opens need the token."""
    assert all(map(is_connector_path, ["/mcp", "/mcp/", "/mcp/x", "/mcpx"]))
    assert not any(map(is_connector_path, ["/", "/health", "/files/1", "/x/mcp"]))


def test_web_command_refuses_to_start_without_token(monkeypatch, tmp_path, capsys):
    import uvicorn

    from athena import app

    monkeypatch.delenv("ATHENA_MCP_TOKEN", raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: pytest.fail("must not serve"))
    local = Settings(_env_file=None, data_dir=tmp_path)  # pyright: ignore[reportCallIssue]
    assert local.web_host == "127.0.0.1" and local.mcp_token is None
    with pytest.raises(SystemExit) as exit_info:
        app._serve_web(local)  # also on localhost
    assert exit_info.value.code == 1
    assert "ATHENA_MCP_TOKEN is required" in capsys.readouterr().err


def test_default_bind_address_is_local(monkeypatch):
    for name in ("ATHENA_WEB_HOST", "ATHENA_WEB_PORT"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert (settings.web_host, settings.web_port) == ("127.0.0.1", 8080)


def test_web_command_serves_the_app(monkeypatch, tmp_path):
    import uvicorn

    from athena import app

    served = {}
    monkeypatch.setattr(uvicorn, "run", lambda asgi, **kw: served.update(app=asgi, **kw))
    monkeypatch.setenv("ATHENA_MCP_TOKEN", TOKEN)  # the app reads it live
    settings = Settings(  # pyright: ignore[reportCallIssue]
        _env_file=None, web_host="0.0.0.0", web_port=18471, mcp_token=TOKEN, data_dir=tmp_path
    )
    app._serve_web(settings)
    assert (served["host"], served["port"]) == ("0.0.0.0", 18471)
    assert type(served["app"]).__name__ == "WebApp"

    monkeypatch.setenv("ATHENA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ATHENA_WEB_PORT", "18472")
    app.main(["web"])  # no migration: the worker migrates
    assert served["port"] == 18472
    for removed in ("mcp", "status"):
        with pytest.raises(SystemExit):
            app.build_parser().parse_args([removed])
