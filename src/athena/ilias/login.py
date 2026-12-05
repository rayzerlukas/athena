"""Log in to ILIAS once, without crawling (the `test_login` job, #87).

Uses PFERD's Shibboleth login (the same code a crawl uses) with athena's
non-interactive authenticators, in a fresh HTTP session without stored cookies, so the
current credentials are really checked. Afterwards it opens the ILIAS dashboard and
checks with PFERD's own test that ILIAS shows a logged-in page. Nothing is downloaded.

The outcome is a short message in plain German for the web app, never with a secret.
"""

import ssl
from dataclasses import dataclass

import aiohttp
import certifi
from PFERD.auth import Authenticator, AuthError
from PFERD.crawl import CrawlError
from PFERD.crawl.ilias.kit_ilias_html import IliasPage, IliasSoup
from PFERD.crawl.ilias.shibboleth_login import ShibbolethLogin
from PFERD.utils import soupify

from athena.common.logging import get_logger
from athena.config import Settings
from athena.ilias.auth import (
    CredentialsAuthenticator,
    CredentialsRejected,
    InvalidTotpSecret,
    NoTotpAuthenticator,
    TotpAuthenticator,
    TotpMissing,
)

log = get_logger("athena.ilias.login")

TIMEOUT_SECONDS = 30
DASHBOARD = "/ilias.php?baseClass=ilDashboardGUI&cmd=show"

OK = "Anmeldung bei ILIAS erfolgreich."
NOT_CONFIGURED = "ILIAS-Zugangsdaten fehlen: Benutzername und Passwort eintragen."
REJECTED = "ILIAS hat die Anmeldung abgelehnt: Benutzername, Passwort oder TOTP-Code falsch."
BAD_SECRET = "Das TOTP-Secret ist kein gültiger Base32-Schlüssel (nicht der 6-stellige Code)."
TOTP_MISSING = "ILIAS verlangt einen TOTP-Code, aber es ist kein TOTP-Secret eingetragen."
UNREACHABLE = "ILIAS ist nicht erreichbar ({error}). Später noch einmal versuchen."
NOT_LOGGED_IN = "Die Anmeldung lief durch, aber ILIAS zeigt keine angemeldete Seite."
ILIAS_ERROR = "ILIAS meldet einen Fehler: {error}"
UNEXPECTED = "Unerwarteter Fehler beim Anmelden ({error})."


@dataclass(frozen=True)
class LoginResult:
    ok: bool
    message: str
    """Plain words for the web app; never contains a secret."""


def _authenticators(settings: Settings) -> tuple[Authenticator, Authenticator]:
    password = settings.ilias_password.get_secret_value() if settings.ilias_password else ""
    auth = CredentialsAuthenticator("athena", settings.ilias_username or "", password)
    secret = settings.ilias_totp_secret
    tfa = (
        TotpAuthenticator("athena-tfa", secret.get_secret_value())
        if secret
        else NoTotpAuthenticator("athena-tfa")
    )
    return auth, tfa


def _session() -> aiohttp.ClientSession:
    """Like PFERD's crawler session (CA bundle, redirects left as Shibboleth sends them),
    with a fresh cookie jar."""
    return aiohttp.ClientSession(
        cookie_jar=aiohttp.CookieJar(),
        connector=aiohttp.TCPConnector(ssl=ssl.create_default_context(cafile=certifi.where())),
        timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS * 3, sock_read=TIMEOUT_SECONDS),
        requote_redirect_url=False,
    )


async def _login(settings: Settings) -> bool:
    base_url = settings.ilias_url.rstrip("/")
    auth, tfa = _authenticators(settings)
    async with _session() as session:
        await ShibbolethLogin(base_url, auth, tfa).login(session)
        async with session.get(base_url + DASHBOARD) as response:
            page = IliasSoup(soupify(await response.read()), str(response.url))
    return IliasPage.is_logged_in(page)


async def check_login(settings: Settings) -> LoginResult:
    """Log in once with the credentials in `settings`; never raises."""
    if not settings.ilias_configured:
        return LoginResult(False, NOT_CONFIGURED)
    try:
        logged_in = await _login(settings)
    except CredentialsRejected:
        return LoginResult(False, REJECTED)
    except InvalidTotpSecret:
        return LoginResult(False, BAD_SECRET)
    except TotpMissing:
        return LoginResult(False, TOTP_MISSING)
    except (aiohttp.ClientError, TimeoutError) as e:
        return LoginResult(False, UNREACHABLE.format(error=type(e).__name__))
    except (AuthError, CrawlError) as e:  # PFERD's own messages hold no credentials
        return LoginResult(False, ILIAS_ERROR.format(error=str(e)[:200]))
    except Exception as e:
        log.exception("ILIAS login test failed unexpectedly")
        return LoginResult(False, UNEXPECTED.format(error=type(e).__name__))
    return LoginResult(True, OK) if logged_in else LoginResult(False, NOT_LOGGED_IN)
