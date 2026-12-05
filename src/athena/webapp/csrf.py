"""CSRF protection for the web app's forms: a same-origin check plus a signed token.

The web app has no login of its own; it relies on the Umbrel login (or the tailnet) in
front of it. A page on another site could still make the owner's browser send a POST to
it, with the Umbrel session attached. Every write is a POST form, and every POST must
pass both checks:

1. **Same origin:** the `Origin` header (or, if a browser sends none, the `Referer`) must
   name the host the request was sent to: the `Host` header or, behind a proxy that
   rewrites it, `X-Forwarded-Host`. A cross-site form can't set either header. A request
   with neither `Origin` nor `Referer` is refused.
2. **Token (signed double-submit cookie):** the browser gets a random nonce in the cookie
   `athena_csrf`; each form carries `HMAC(secret, nonce)` in the field `csrf_token`. The
   secret is random per process and never leaves it. Another site can't read the token,
   and another app on the same host (cookies don't separate ports) can set the cookie
   but can't sign it. After a restart of the web process old forms are refused; reloading
   the page gives a new token.
"""

import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import Response

COOKIE = "athena_csrf"
FIELD = "csrf_token"
_NONCE = re.compile(r"[A-Za-z0-9_-]{32,64}")
_DEFAULT_PORTS = (":80", ":443")


def _host(value: str) -> str:
    """`host[:port]` in lower case, without a default port."""
    value = value.strip().lower()
    for port in _DEFAULT_PORTS:
        if value.endswith(port):
            return value.removesuffix(port)
    return value


def same_origin(headers: Mapping[str, str]) -> bool:
    """True if `Origin` (else `Referer`) names the host the request was sent to."""
    source = headers.get("origin") or headers.get("referer")
    if not source or source == "null":
        return False
    netloc = urlsplit(source).netloc
    if not netloc:
        return False
    allowed = {_host(headers.get("host", ""))}
    if forwarded := headers.get("x-forwarded-host"):
        allowed.add(_host(forwarded.split(",")[0]))
    allowed.discard("")
    return _host(netloc) in allowed


class Csrf:
    def __init__(self, secret: bytes | None = None) -> None:
        self._secret = secret or secrets.token_bytes(32)

    def nonce(self, request: Request) -> tuple[str, bool]:
        """The browser's nonce, or a new one (`True`: set it with `set_cookie`)."""
        value = request.cookies.get(COOKIE, "")
        if _NONCE.fullmatch(value):
            return value, False
        return secrets.token_urlsafe(32), True

    def token(self, nonce: str) -> str:
        return hmac.new(self._secret, nonce.encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def set_cookie(response: Response, nonce: str) -> None:
        # HttpOnly: scripts never need it, the token is in the form; Lax: sent when the
        # owner follows a link to the app, never with a cross-site POST
        response.set_cookie(COOKIE, nonce, httponly=True, samesite="lax", path="/")

    def valid(self, request: Request, token: object) -> bool:
        """Both checks (module docstring) for a POST with the form field `token`."""
        if not same_origin(request.headers):
            return False
        nonce = request.cookies.get(COOKIE, "")
        if not _NONCE.fullmatch(nonce) or not isinstance(token, str):
            return False
        return hmac.compare_digest(token, self.token(nonce))
