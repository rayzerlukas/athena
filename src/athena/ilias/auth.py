"""Non-interactive PFERD authenticators backed by athena's settings.

PFERD's own TFA authenticator asks for the code on the terminal. These ones
read the KIT credentials from the settings and generate the TOTP code from the
token secret, so crawling works unattended. Invalid credentials raise instead
of prompting.
"""

from PFERD.auth import Authenticator, AuthError
from pyotp.totp import TOTP


class CredentialsRejected(AuthError):
    """ILIAS (the KIT login) rejected the username and password, or the TOTP code."""


class InvalidTotpSecret(AuthError):
    """The configured TOTP secret is not valid base32."""


class TotpMissing(AuthError):
    """The KIT login asks for a TOTP code, but no TOTP secret is configured."""


class CredentialsAuthenticator(Authenticator):
    def __init__(self, name: str, username: str, password: str) -> None:
        super().__init__(name)
        self._username = username
        self._password = password

    async def credentials(self) -> tuple[str, str]:
        return self._username, self._password

    def invalidate_credentials(self) -> None:
        # PFERD also ends up here when the TOTP code was rejected
        raise CredentialsRejected("ILIAS rejected the username or password (check ATHENA_ILIAS_*)")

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
            raise InvalidTotpSecret("ATHENA_ILIAS_TOTP_SECRET is not a valid base32 secret") from e

    async def password(self) -> str:
        return self._totp.now()

    async def username(self) -> str:
        raise AuthError("TOTP authenticator has no username")

    async def credentials(self) -> tuple[str, str]:
        raise AuthError("TOTP authenticator has no username")

    def invalidate_credentials(self) -> None:
        raise CredentialsRejected(
            "ILIAS rejected the TOTP code (check ATHENA_ILIAS_TOTP_SECRET and clock)"
        )

    def invalidate_username(self) -> None:
        self.invalidate_credentials()

    def invalidate_password(self) -> None:
        self.invalidate_credentials()


class NoTotpAuthenticator(Authenticator):
    """Stands in when no TOTP secret is set, so PFERD never prompts on the terminal."""

    async def credentials(self) -> tuple[str, str]:
        raise TotpMissing("ILIAS asks for a TOTP code, but ATHENA_ILIAS_TOTP_SECRET is not set")
