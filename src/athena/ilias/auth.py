"""Non-interactive PFERD authenticators backed by athena's settings.

PFERD's own TFA authenticator asks for the code on the terminal. These ones
read the KIT credentials from the settings and generate the TOTP code from the
token secret, so crawling works unattended. Invalid credentials raise instead
of prompting.
"""

from PFERD.auth import Authenticator, AuthError
from pyotp.totp import TOTP


class CredentialsAuthenticator(Authenticator):
    def __init__(self, name: str, username: str, password: str) -> None:
        super().__init__(name)
        self._username = username
        self._password = password

    async def credentials(self) -> tuple[str, str]:
        return self._username, self._password

    def invalidate_credentials(self) -> None:
        raise AuthError("ILIAS rejected the username or password (check ATHENA_ILIAS_*)")

    def invalidate_username(self) -> None:
        self.invalidate_credentials()

    def invalidate_password(self) -> None:
        self.invalidate_credentials()


class TotpAuthenticator(Authenticator):
    """Provides the current TOTP code as "password" (that's how PFERD asks for it)."""

    def __init__(self, name: str, secret: str) -> None:
        super().__init__(name)
        try:
            self._totp = TOTP(secret.replace(" ", "").upper())
            self._totp.now()
        except Exception as e:  # pyotp raises on invalid base32
            raise AuthError("ATHENA_ILIAS_TOTP_SECRET is not a valid base32 secret") from e

    async def password(self) -> str:
        return self._totp.now()

    async def username(self) -> str:
        raise AuthError("TOTP authenticator has no username")

    async def credentials(self) -> tuple[str, str]:
        raise AuthError("TOTP authenticator has no username")

    def invalidate_credentials(self) -> None:
        raise AuthError("ILIAS rejected the TOTP code (check ATHENA_ILIAS_TOTP_SECRET and clock)")

    def invalidate_username(self) -> None:
        self.invalidate_credentials()

    def invalidate_password(self) -> None:
        self.invalidate_credentials()
