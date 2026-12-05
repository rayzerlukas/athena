"""A fake KIT ILIAS with its Shibboleth login (IdP with TOTP), for login tests.

Only what PFERD's `ShibbolethLogin` and `IliasPage.is_logged_in` look at:

    ILIAS  GET  /shib_login.php             -> redirect to the IdP (or the dashboard if
                                               already logged in)
    IdP    GET  /idp/profile/SAML2/Redirect/SSO        login form (csrf token)
    IdP    POST …?execution=e1s1  j_username, j_password  -> TOTP form (`fudiscr-form`),
                                               or the SAML form if no TOTP is required,
                                               or the login form again (rejected)
    IdP    POST …?execution=e1s2  fudis_otp_input        -> SAML form, or login form
    ILIAS  POST /Shibboleth.sso/SAML2/POST  SAMLResponse  -> session cookie, dashboard
    ILIAS  GET  /ilias.php                  dashboard: logged in with the cookie, else a
                                               page with a login link

ILIAS and the IdP need different origins (PFERD treats a redirect that stays on the
ILIAS origin as "already logged in"), so they listen on two ports. Used in-process by
the unit tests (`start`) and as a container by the E2E tests:

    FAKE_ILIAS_USERNAME=u FAKE_ILIAS_PASSWORD=p [FAKE_ILIAS_TOTP_SECRET=…] \\
    FAKE_ILIAS_HOST=fake-ilias python fake_ilias.py    # ILIAS :8000, IdP :8001
"""

import asyncio
import os
import secrets
from dataclasses import dataclass, field

import pyotp
from aiohttp import web

SSO = "/idp/profile/SAML2/Redirect/SSO"
DASHBOARD = "/ilias.php?baseClass=ilDashboardGUI&cmd=show"
COOKIE = "PHPSESSID"


def _page(body: str) -> web.Response:
    return web.Response(text=f"<html><body>{body}</body></html>", content_type="text/html")


@dataclass
class FakeIlias:
    username: str
    password: str
    totp_secret: str | None = None
    ilias_url: str = ""
    idp_url: str = ""
    logins: int = 0
    """Successful logins (a SAML response accepted by ILIAS)."""
    broken_sessions: bool = False
    """Accept the login but show the dashboard as logged out (ILIAS having a bad day)."""
    _assertions: set[str] = field(default_factory=set)
    _sessions: set[str] = field(default_factory=set)
    _runners: list[web.AppRunner] = field(default_factory=list)

    # --- ILIAS ---------------------------------------------------------------------

    async def shib_login(self, request: web.Request) -> web.Response:
        if request.cookies.get(COOKIE) in self._sessions:
            raise web.HTTPFound(self.ilias_url + DASHBOARD)
        raise web.HTTPFound(self.idp_url + SSO)

    async def saml_post(self, request: web.Request) -> web.Response:
        form = await request.post()
        assertion = str(form.get("SAMLResponse", ""))
        if assertion not in self._assertions:
            return _page("<p>Invalid SAML response</p>")
        self._assertions.discard(assertion)
        self.logins += 1
        session = secrets.token_hex(8)
        self._sessions.add(session)
        response = web.HTTPFound(self.ilias_url + DASHBOARD)
        response.set_cookie(COOKIE, session)
        raise response

    async def dashboard(self, request: web.Request) -> web.Response:
        if request.cookies.get(COOKIE) in self._sessions and not self.broken_sessions:
            return _page(
                '<div class="il-maincontrols-metabar"><a href="logout.php">Abmelden</a></div>'
                '<a href="ilias.php?block_type=pditems">Favoriten</a>'
            )
        return _page('<div class="il-maincontrols-metabar"><a href="login.php">Login</a></div>')

    # --- IdP -------------------------------------------------------------------------

    def _login_form(self, error: str = "") -> web.Response:
        return _page(
            f"<p>{error}</p>"
            f'<form method="post" action="{SSO}?execution=e1s1">'
            '<input name="csrf_token" value="csrf-1">'
            '<input name="j_username"><input name="j_password" type="password"></form>'
        )

    def _saml_form(self) -> web.Response:
        assertion = secrets.token_hex(16)
        self._assertions.add(assertion)
        return _page(
            f'<form method="post" action="{self.ilias_url}/Shibboleth.sso/SAML2/POST">'
            '<input name="RelayState" value="ss:mem:1">'
            f'<input name="SAMLResponse" value="{assertion}"></form>'
        )

    async def sso_get(self, _request: web.Request) -> web.Response:
        return self._login_form()

    async def sso_post(self, request: web.Request) -> web.Response:
        form = await request.post()
        if form.get("csrf_token") != "csrf-1":
            return self._login_form("CSRF token missing")
        if request.query.get("execution") == "e1s2":
            code = str(form.get("fudis_otp_input", ""))
            if self.totp_secret and pyotp.TOTP(self.totp_secret).verify(code, valid_window=1):
                return self._saml_form()
            return self._login_form("Falscher Code")
        if form.get("j_username") != self.username or form.get("j_password") != self.password:
            return self._login_form("Benutzername oder Passwort falsch")
        if self.totp_secret:
            return _page(
                f'<form id="fudiscr-form" method="post" action="{SSO}?execution=e1s2">'
                '<input name="csrf_token" value="csrf-1"><input name="fudis_otp_input"></form>'
            )
        return self._saml_form()

    # --- serving -----------------------------------------------------------------------

    def ilias_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/shib_login.php", self.shib_login)
        app.router.add_post("/Shibboleth.sso/SAML2/POST", self.saml_post)
        app.router.add_get("/ilias.php", self.dashboard)
        return app

    def idp_app(self) -> web.Application:
        app = web.Application()
        app.router.add_get(SSO, self.sso_get)
        app.router.add_post(SSO, self.sso_post)
        return app

    async def _serve(self, app: web.Application, host: str, port: int) -> int:
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        self._runners.append(runner)
        return runner.addresses[0][1]

    async def start(
        self, public_host: str = "localhost", bind: str = "127.0.0.1", ports: tuple = (0, 0)
    ) -> None:
        """Serve ILIAS and the IdP; `ilias_url` and `idp_url` use `public_host`.

        Tests use `localhost`, not an IP address: aiohttp keeps no cookies for IPs."""
        ilias_port = await self._serve(self.ilias_app(), bind, ports[0])
        idp_port = await self._serve(self.idp_app(), bind, ports[1])
        self.ilias_url = f"http://{public_host}:{ilias_port}"
        self.idp_url = f"http://{public_host}:{idp_port}"

    async def stop(self) -> None:
        for runner in self._runners:
            await runner.cleanup()


async def _main() -> None:
    fake = FakeIlias(
        os.environ["FAKE_ILIAS_USERNAME"],
        os.environ["FAKE_ILIAS_PASSWORD"],
        os.environ.get("FAKE_ILIAS_TOTP_SECRET") or None,
    )
    await fake.start(os.environ.get("FAKE_ILIAS_HOST", "localhost"), "0.0.0.0", (8000, 8001))
    print(f"fake ILIAS at {fake.ilias_url}, IdP at {fake.idp_url}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
